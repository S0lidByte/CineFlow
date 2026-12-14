"""
Riven Virtual File System (RivenVFS)

A high-performance FUSE-based virtual filesystem designed for streaming media content
from various providers like Real-Debrid, Premiumize, and AllDebrid. Built with pyfuse3
and featuring:

- HTTP range request support for efficient streaming
- Provider-based URL resolution and caching
- Automatic FUSE cache invalidation for consistency
- Persistent SQLite storage with SQLAlchemy
- Robust error handling and retry logic
- Support for seeking during playback

The VFS automatically handles:
- Mount lifecycle management (mounting, unmounting, cleanup)
- Process detection and cleanup for mountpoints
- Parent directory creation when adding files
- URL caching with automatic expiration
- FUSE kernel cache invalidation for directory changes

Usage:
    from rivenvfs import RivenVFS

    vfs = RivenVFS("/mnt/riven", db_path="./cineflow.db", providers=providers)
    vfs.add_file("/movies/example.mp4", "https://real-debrid.com/d/ABC123", size=1073741824)
    # VFS is now mounted and ready for use

    # Clean up when done
    vfs.close()
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Concatenate,
    Literal,
    NoReturn,
    TypedDict,
    cast,
)

import pyfuse3
import trio
import trio_util
from kink import di

from program.db.db import db_session
from program.services.downloaders import Downloader
from program.services.filesystem.vfs.db import VFSDatabase
from program.services.filesystem.vfs.vfs_node import (
    VFSDirectory,
    VFSFile,
    VFSNode,
    VFSRoot,
)
from program.services.streaming.exceptions import (
    DebridServiceClosedConnectionException,
    DebridServiceException,
    DebridServiceFairUsageLimitException,
    DebridServiceForbiddenException,
    DebridServiceLinkUnavailable,
    DebridServiceRangeNotSatisfiableException,
    DebridServiceRateLimitedException,
    DebridServiceRefusedRangeRequestException,
    DebridServiceUnableToConnectException,
    MediaStreamDataException,
    MediaStreamKilledException,
)
from program.settings import settings_manager
from program.utils.debrid_cdn_url import DebridCDNUrl
from program.utils.logging import logger

from ...streaming import (
    Cache,
    CacheConfig,
    ChunkCacheNotifier,
    ChunksTooSlowException,
    MediaStream,
)

if TYPE_CHECKING:
    from program.media.filesystem_entry import FilesystemEntry
    from program.media.item import MediaItem
    from program.services.streaming.http_pool import TrioStreamingHttpPool


class VFSState(str, Enum):
    """Explicit lifecycle states for RivenVFS."""

    CREATED = "CREATED"
    MOUNTING = "MOUNTING"
    MOUNTED = "MOUNTED"
    SYNCING = "SYNCING"
    READY = "READY"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class FileHandle(TypedDict):
    inode: pyfuse3.InodeT
    path: str | None
    last_read_end: int
    subtitle_content: bytes | None
    stream: MediaStream | None


@dataclass(frozen=True)
class VfsMediaHandleState:
    has_open_handles: bool
    total_handles: int
    open_paths: list[str]


class CachedDirectoryEntry(TypedDict):
    name: str
    is_directory: bool


_MOUNTINFO_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


def _unescape_mountinfo_path(raw: str) -> str:
    """Decode octal escape sequences (e.g. ``\\040``) in ``/proc/self/mountinfo``."""
    return _MOUNTINFO_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), raw)


def _resolve_mount_device_ids(
    mountpoint: str | Path,
    *,
    mountinfo_path: Path = Path("/proc/self/mountinfo"),
) -> tuple[int, int] | None:
    """Resolve ``(major, minor)`` for ``mountpoint`` from ``/proc/self/mountinfo``.

    Reads procfs directly without touching ``mountpoint`` (no ``os.stat`` or
    ``Path.resolve`` on the FUSE root), preventing pre-loop FUSE deadlocks.
    """
    abs_path = os.path.normpath(os.path.abspath(str(mountpoint)))
    targets = {abs_path}
    try:
        parent_real = os.path.realpath(os.path.dirname(abs_path))
        targets.add(
            os.path.normpath(os.path.join(parent_real, os.path.basename(abs_path)))
        )
    except OSError:
        pass

    try:
        content = mountinfo_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.debug(f"FUSE sysctl tuning: could not read {mountinfo_path}: {exc}")
        return None

    matched: tuple[int, int] | None = None
    for line in content.splitlines():
        left, sep, right = line.partition(" - ")
        if not sep:
            continue
        left_fields = left.split()
        right_fields = right.split()
        if len(left_fields) < 5 or not right_fields:
            continue
        fs_type = right_fields[0]
        if not (fs_type == "fuse" or fs_type.startswith("fuse.")):
            continue
        mount_path = os.path.normpath(_unescape_mountinfo_path(left_fields[4]))
        if mount_path not in targets:
            continue
        dev_id = left_fields[2]
        if ":" not in dev_id:
            continue
        major_s, minor_s = dev_id.split(":", 1)
        try:
            matched = (int(major_s), int(minor_s))
        except ValueError:
            continue
    return matched


def _apply_fuse_sysctl_tuning(
    mountpoint: str | Path | None = None,
    *,
    sysfs_root: Path = Path("/sys/fs/fuse/connections"),
    bdi_root: Path = Path("/sys/class/bdi"),
    mountinfo_path: Path = Path("/proc/self/mountinfo"),
) -> None:
    """Apply FUSE kernel queue / readahead tuning post-mount via sysfs.

    Resolves the mount's ``major:minor`` device identity solely via
    ``/proc/self/mountinfo`` (never ``os.stat(mountpoint)``) and applies:
    1. ``/sys/class/bdi/<major>:<minor>/read_ahead_kb = 1024`` (1 MiB kernel
       sequential readahead)
    2. ``/sys/fs/fuse/connections/<minor>/max_background = 64`` and
       ``congestion_threshold = 48``

    Skips unrelated FUSE connections if the mount's connection cannot be
    identified, and contains all ``OSError`` failures at DEBUG level so
    optional sysfs tuning never blocks VFS mount readiness.
    """
    dev_ids = (
        _resolve_mount_device_ids(mountpoint, mountinfo_path=mountinfo_path)
        if mountpoint is not None
        else None
    )
    if dev_ids is None:
        logger.debug(
            f"FUSE sysctl tuning skipped: mount device identity unavailable for {mountpoint!r}"
        )
        return

    dev_major, dev_minor = dev_ids
    applied: list[str] = []
    skipped: list[str] = []

    try:
        if bdi_root.exists():
            bdi_id = f"{dev_major}:{dev_minor}"
            ra_path = bdi_root / bdi_id / "read_ahead_kb"
            try:
                if ra_path.exists():
                    ra_path.write_text("1024\n")
                    applied.append(f"bdi/{bdi_id}/read_ahead_kb=1024")
                else:
                    skipped.append(f"bdi/{bdi_id}/read_ahead_kb")
            except OSError as exc:
                logger.debug(f"FUSE sysctl tuning: could not write {ra_path}: {exc}")
                skipped.append(f"bdi/{bdi_id}/read_ahead_kb")
    except OSError as exc:
        logger.debug(f"FUSE sysctl tuning: could not probe {bdi_root}: {exc}")

    try:
        if sysfs_root.exists():
            conn_dir = sysfs_root / str(dev_minor)
            try:
                is_conn_dir = conn_dir.is_dir()
            except OSError as exc:
                logger.debug(f"FUSE sysctl tuning: could not inspect {conn_dir}: {exc}")
                is_conn_dir = False

            if not is_conn_dir:
                logger.debug(
                    f"FUSE sysctl tuning: connection {conn_dir} not found; skipping"
                )
            else:
                tuning: dict[str, str] = {
                    "max_background": "64",
                    "congestion_threshold": "48",
                }
                for knob, value in tuning.items():
                    knob_path = conn_dir / knob
                    try:
                        if not knob_path.exists():
                            skipped.append(f"{conn_dir.name}/{knob}")
                            continue
                        knob_path.write_text(value + "\n")
                        applied.append(f"{conn_dir.name}/{knob}={value}")
                    except OSError as exc:
                        logger.debug(
                            f"FUSE sysctl tuning: could not write {knob_path}: {exc}"
                        )
                        skipped.append(f"{conn_dir.name}/{knob}")
        else:
            logger.debug(f"FUSE sysctl tuning: {sysfs_root} not found")
    except OSError as exc:
        logger.debug(f"FUSE sysctl tuning: could not probe {sysfs_root}: {exc}")

    if applied:
        logger.log(
            "VFS",
            f"FUSE sysctl tuning applied: {', '.join(applied)}"
            + (f" (skipped: {', '.join(skipped)})" if skipped else ""),
        )
    else:
        logger.debug(
            "FUSE sysctl tuning: no knobs written"
            + (f" (skipped: {', '.join(skipped)})" if skipped else "")
        )


def _serialize_tree_update[R, **P](
    method: Callable[Concatenate[RivenVFS, P], R],
) -> Callable[Concatenate[RivenVFS, P], R]:
    @wraps(method)
    def wrapped(self: RivenVFS, *args: P.args, **kwargs: P.kwargs) -> R:
        # FUSE readers never acquire this lock. Nested registration is reentrant.
        with self._update_lock:  # pyright: ignore[reportPrivateUsage]
            return method(self, *args, **kwargs)

    return wrapped


class RivenVFS(pyfuse3.Operations):
    """
    Riven Virtual File System - A FUSE-based VFS for streaming media content.

    This class provides a complete virtual filesystem implementation optimized for
    streaming large media files from various debrid providers. It features:

    - Efficient HTTP range request handling for seeking
    - Provider-based URL resolution with caching
    - Automatic FUSE cache invalidation
    - Persistent metadata storage
    - Robust error handling and recovery

    The VFS manages its own mount lifecycle and provides a clean API for adding,
    removing, and managing virtual files and directories.
    """

    def __init__(self, mountpoint: str, downloader: Downloader) -> None:
        """
        Initialize the Riven Virtual File System.

        Args:
            mountpoint: Directory where the VFS will be mounted
            downloader: Downloader service instance

        Raises:
            OSError: If mountpoint cannot be prepared or FUSE initialization fails
        """

        super().__init__()

        # Initialize VFS cache from settings
        self.fs = settings_manager.settings.filesystem

        cache_dir = self.fs.cache_dir
        size_mb = self.fs.cache_max_size_mb

        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

        try:
            usage = shutil.disk_usage(
                str(cache_dir if cache_dir.exists() else cache_dir.parent)
            )
            free_bytes = int(usage.free)
            total_bytes = int(usage.total)
        except Exception:
            free_bytes = 0
            total_bytes = 0

        from program.services.streaming.cache_sizing import (
            is_tmpfs_path,
            measure_directory_bytes,
            resolve_cache_max_bytes,
        )

        tmpfs_cap_bytes = max(0, int(self.fs.tmpfs_cache_max_mb)) * 1024 * 1024
        existing_bytes = (
            0 if is_tmpfs_path(cache_dir) else measure_directory_bytes(cache_dir)
        )

        sizing = resolve_cache_max_bytes(
            cache_dir,
            size_mb,
            free_bytes=free_bytes,
            total_bytes=total_bytes,
            existing_bytes=existing_bytes,
            tmpfs_hard_cap_bytes=tmpfs_cap_bytes,
        )

        if sizing.clamped and sizing.reason:
            # tmpfs over-budget is CRITICAL: bare Linux "Killed" / OOM follows.
            level = "CRITICAL" if sizing.is_tmpfs else "WARNING"
            logger.bind(component="RivenVFS").log(level, sizing.reason)

        hot_dir = self.fs.cache_hot_dir
        hot_max_bytes = 0
        hot_sizing = None
        if hot_dir is not None:
            hot_dir = Path(hot_dir)
            try:
                hot_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            try:
                hot_usage = shutil.disk_usage(
                    str(hot_dir if hot_dir.exists() else hot_dir.parent)
                )
                hot_free = int(hot_usage.free)
            except Exception:
                hot_free = 0
            # Hot tier budget: configured tmpfs cap, resolved against hot mount.
            hot_configured_mb = (
                self.fs.tmpfs_cache_max_mb
                if is_tmpfs_path(hot_dir)
                else min(self.fs.tmpfs_cache_max_mb, self.fs.cache_max_size_mb)
            )
            hot_sizing = resolve_cache_max_bytes(
                hot_dir,
                hot_configured_mb,
                free_bytes=hot_free,
                tmpfs_hard_cap_bytes=tmpfs_cap_bytes,
            )
            hot_max_bytes = hot_sizing.effective_max_bytes
            if hot_sizing.clamped and hot_sizing.reason:
                level = "CRITICAL" if hot_sizing.is_tmpfs else "WARNING"
                logger.bind(component="RivenVFS").log(
                    level, f"cache_hot_dir: {hot_sizing.reason}"
                )

        di[Cache] = Cache(
            cfg=CacheConfig(
                cache_dir=cache_dir,
                max_size_bytes=sizing.effective_max_bytes,
                ttl_seconds=self.fs.cache_ttl_seconds,
                eviction=self.fs.cache_eviction,
                metrics_enabled=self.fs.cache_metrics,
                hot_dir=hot_dir,
                hot_max_size_bytes=hot_max_bytes,
                hot_watermark_high_pct=getattr(
                    self.fs, "hot_cache_watermark_high_pct", 85.0
                ),
                hot_watermark_low_pct=self.fs.hot_cache_watermark_low_pct,
                warm_watermark_high_pct=self.fs.warm_cache_watermark_high_pct,
                warm_watermark_low_pct=self.fs.warm_cache_watermark_low_pct,
                warm_min_free_mb=self.fs.warm_cache_min_free_mb,
            )
        )

        try:
            from program.services.streaming.telemetry import (
                playback_telemetry_collector,
            )

            playback_telemetry_collector.record_cache_limits(sizing, hot_sizing)
        except Exception:
            logger.debug("Cache limit telemetry unavailable at mount")

        di[VFSDatabase] = self.vfs_db = VFSDatabase(downloader=downloader)

        di[ChunkCacheNotifier] = ChunkCacheNotifier()

        # VFS Tree: In-memory tree structure for O(1) path lookups
        # This replaces _path_to_inode, _path_aliases, and _dir_tree
        self._root = VFSRoot()
        self._inode_to_node: dict[int, VFSNode] = {pyfuse3.ROOT_INODE: self._root}
        self._next_inode = pyfuse3.InodeT(pyfuse3.ROOT_INODE + 1)

        # Private staging tree for zero-downtime atomic full sync rebuilds:
        # (staging_root, staging_inode_to_node)
        self._staging_context = threading.local()
        self._update_lock = threading.RLock()
        self._lookup_counts: dict[int, int] = {}
        self._directory_handles: dict[int, int] = {}
        self._retired_inodes: set[int] = set()

        # Tree lock to prevent race conditions between FUSE operations and tree rebuilds
        # pyfuse3 runs FUSE operations in threads, so we use threading.RLock()
        self._tree_lock = threading.RLock()

        # Pending invalidations for batching (optimization: collect during sync, invalidate at end)
        self._pending_invalidations: set[pyfuse3.InodeT] = set()

        # Profile hash for detecting changes (optimization: skip re-matching if unchanged)
        self._last_profile_hash: int | None = None

        # Set of paths currently being streamed
        self._active_streams: dict[str, MediaStream] = {}
        # Sync-readable active count for Downloader backpressure (updated with dict).
        self._active_stream_count = 0

        # Dead-link open recovery: single-flight + log rate-limit per original_filename
        # (Plex + duplicate library profiles used to stampede FUSE into unmount).
        self._dead_link_recovery_inflight: set[str] = set()
        self._dead_link_recovery_cooldown_until: dict[str, float] = {}
        self._dead_link_log_until: dict[str, float] = {}

        # Rate-limit the one-time chunk-size warning so it doesn't fire on every
        # MediaStream construction during Plex scans.
        self._chunk_size_warning_emitted: bool = False

        # Rate-limit the fair-usage warning inside open().
        self._fair_usage_open_log_until: float = 0.0

        # Lock for managing active streams dict.
        # NOTE: This is (re-)initialized inside _fuse_runner before each trio.run() call
        # to avoid "AssertionError: task._runner is self" when the FUSE loop restarts.
        # Initialize with a dummy lock so close() is safe before the thread starts.
        self._active_streams_lock: trio.Lock

        # Open file handles: fh -> handle info
        self._file_handles: dict[pyfuse3.FileHandleT, FileHandle] = {}
        self._next_fh = pyfuse3.FileHandleT(1)

        # Opener statistics
        self.opener_stats: dict[str, dict[str, Any]] = {}

        # Mount and lifecycle management
        self.lifecycle_id = uuid.uuid4().hex[:8]
        self.state: VFSState = VFSState.CREATED
        self.mounted = False
        self._mountpoint = os.path.abspath(mountpoint)
        self._thread: threading.Thread | None = None
        self._close_lock = threading.Lock()
        self._closed: bool = False
        self._stop_event = threading.Event()
        self._mount_ready_event = threading.Event()
        self._ready_event = threading.Event()
        self._sync_thread: threading.Thread | None = None
        self._trio_token: trio.lowlevel.TrioToken | None = None

        # NOTE: _unmount_requested is (re-)initialized inside _fuse_runner before each trio.run()
        # to avoid stale Trio primitives from a dead runner causing AssertionError on restart.
        # We use a threading.Event as a pre-flight placeholder so close() is safe before thread start.
        self._unmount_requested_preflight: threading.Event = threading.Event()
        self._unmount_requested: trio_util.AsyncBool
        self.stream_nursery: trio.Nursery
        self.http_pool: TrioStreamingHttpPool | None = None

        def _fuse_runner():
            unmount_requested: bool = False

            async def _async_main() -> NoReturn:
                self._trio_token = trio.lowlevel.current_trio_token()
                async with self.mountpoint_lifecycle():
                    async with trio_util.move_on_when(
                        lambda: self._unmount_requested.wait_value(True)
                    ):
                        await trio.sleep_forever()

            while not unmount_requested and not self._stop_event.is_set():
                # Re-create Trio primitives fresh for each new runner.
                self._active_streams_lock = trio.Lock()
                self._unmount_requested = trio_util.AsyncBool(
                    self._stop_event.is_set()
                    or self._unmount_requested_preflight.is_set()
                )

                logger.trace(
                    f"[{self.lifecycle_id}] Starting FUSE main loop (stop_requested={self._stop_event.is_set()})"
                )

                try:
                    # pyfuse3.main is a coroutine that needs to run in its own trio event loop
                    trio.run(_async_main)
                except Exception as exc:
                    if self._stop_event.is_set():
                        logger.debug(
                            f"[{self.lifecycle_id}] FUSE main loop exited during intentional stop: {exc}"
                        )
                        break
                    logger.exception(
                        f"[{self.lifecycle_id}] FUSE main loop error, restarting"
                    )
                    self._set_state(VFSState.FAILED)

                unmount_requested = self._stop_event.is_set() or cast(
                    bool, getattr(self._unmount_requested, "value", False)
                )

            logger.trace(f"[{self.lifecycle_id}] FUSE main loop exited")
            self._set_state(VFSState.STOPPED)

        self._set_state(VFSState.MOUNTING)
        self._thread = threading.Thread(
            target=_fuse_runner, name=f"RivenVFS-{self.lifecycle_id}", daemon=True
        )
        self._thread.start()

        logger.log(
            "VFS",
            f"[{self.lifecycle_id}] Starting RivenVFS for {self._mountpoint}",
        )

        # Synchronize library profiles with VFS structure in background
        self._sync_thread = threading.Thread(
            target=self.sync,
            name=f"RivenVFS-sync-{self.lifecycle_id}",
            daemon=True,
        )
        self._sync_thread.start()

    def _set_state(self, new_state: VFSState) -> None:
        """Atomically transition VFS lifecycle state and signal synchronization events."""
        old_state = getattr(self, "state", None)
        self.state = new_state
        if new_state in (VFSState.MOUNTED, VFSState.SYNCING, VFSState.READY):
            self.mounted = True
        elif new_state in (VFSState.STOPPING, VFSState.STOPPED, VFSState.FAILED):
            self.mounted = False

        logger.debug(
            f"[{getattr(self, 'lifecycle_id', 'init')}] VFS lifecycle state transition: {old_state} -> {new_state}"
        )
        if new_state == VFSState.MOUNTED:
            self._mount_ready_event.set()
        elif new_state in (
            VFSState.READY,
            VFSState.STOPPING,
            VFSState.STOPPED,
            VFSState.FAILED,
        ):
            self._mount_ready_event.set()
            self._ready_event.set()

    def wait_until_ready(self, timeout: float | None = 30.0) -> bool:
        """Wait until VFS reaches READY (or terminal failure) state."""
        self._ready_event.wait(timeout=timeout)
        return self.state == VFSState.READY

    def wait_until_mounted(self, timeout: float | None = 10.0) -> bool:
        """Wait until VFS completes pyfuse3.init() and enters MOUNTED state."""
        self._mount_ready_event.wait(timeout=timeout)
        return bool(getattr(self, "mounted", False)) and self.state in (
            VFSState.MOUNTED,
            VFSState.SYNCING,
            VFSState.READY,
        )

    @asynccontextmanager
    async def mountpoint_lifecycle(self) -> AsyncGenerator[None]:
        """Context manager for mountpoint lifecycle management."""

        try:
            self._prepare_mountpoint(self._mountpoint)

            # Initialize pyfuse3 and start main loop in background thread
            fuse_options = set(pyfuse3.default_options)
            fuse_options |= {
                "fsname=rivenvfs",
                "allow_other",
                # PERF-1: Kernel readahead and background I/O queue tuning.
                # max_readahead=1 MiB: allow kernel to coalesce adjacent reads into
                #   a single large request, reducing per-syscall overhead on sequential
                #   4K Remux streams (~40 MB/s).
                # max_background=64 / congestion_threshold=48: widen the kernel's
                #   in-flight FUSE request queue so the FUSE loop is never stalled
                #   waiting for a request slot during burst prefetch phases.
                # These are Linux FUSE mount options; pyfuse3 is Linux-only so the
                # option set is always correct.  If an older kernel ignores unknown
                # options silently they are no-ops; if pyfuse3.init() rejects them
                # the except block below retries without the hints.
                "max_readahead=1048576",
                "max_background=64",
                "congestion_threshold=48",
            }

            try:
                pyfuse3.init(self, self._mountpoint, fuse_options)
            except RuntimeError:
                # Older kernels may not recognise the tuning options.  Retry with the
                # minimal option set so the mount still succeeds.
                logger.warning(
                    "pyfuse3.init() rejected extended FUSE options; "
                    "retrying with baseline options (no readahead/background tuning)"
                )
                fuse_options_fallback = set(pyfuse3.default_options)
                fuse_options_fallback |= {"fsname=rivenvfs", "allow_other"}
                pyfuse3.init(self, self._mountpoint, fuse_options_fallback)

            self.mounted = True
            self._set_state(VFSState.MOUNTED)
            logger.log(
                "VFS", f"[{self.lifecycle_id}] RivenVFS mounted at {self._mountpoint}"
            )

            # Open stream nursery for handling streaming operations.
            # This is separate from the main FUSE loop,
            # to prevent stream errors from crashing the entire filesystem.
            async with trio_util.run_and_cancelling(pyfuse3.main):
                async with trio_util.run_and_cancelling(self._monitor_stream_timeouts):
                    async with trio.open_nursery() as nursery:
                        self.stream_nursery = nursery
                        # Defer sysfs/bdi tuning until pyfuse3.main() is running so
                        # FUSE_INIT finishes first and the mount never blocks pre-loop.
                        nursery.start_soon(self._apply_post_mount_tuning)

                        from program.services.streaming.http_pool import (
                            TrioStreamingHttpPool,
                            register_stream_shed_callback,
                        )

                        proxy_url = settings_manager.settings.downloaders.proxy_url
                        pool = TrioStreamingHttpPool(proxy_url=proxy_url)
                        pool.register_stream_shed_callback(self._shed_stalled_streams)
                        pool.register_foreground_pressure_callback(
                            self._foreground_pressure_active
                        )
                        self.http_pool = pool

                        register_stream_shed_callback(self._shed_stalled_streams)

                        try:
                            # Keep the stream nursery alive and ready to spawn tasks
                            yield
                        finally:
                            logger.debug(
                                f"[{self.lifecycle_id}] Cancelling active stream tasks before exiting nursery"
                            )
                            nursery.cancel_scope.cancel()
                            register_stream_shed_callback(None)
                            self.http_pool = None
                            with trio.CancelScope(shield=True):
                                try:
                                    await pool.teardown()
                                except Exception:
                                    logger.exception(
                                        f"[{self.lifecycle_id}] Error tearing down HTTP pool"
                                    )
        finally:
            self._cleanup_mountpoint(self._mountpoint)
            self.mounted = False
            if not self._stop_event.is_set():
                self._set_state(VFSState.FAILED)

    async def _apply_post_mount_tuning(self) -> None:
        """Apply FUSE sysfs/BDI tuning once ``pyfuse3.main()`` is serving requests."""
        await trio.sleep(0.1)
        await trio.to_thread.run_sync(_apply_fuse_sysctl_tuning, self._mountpoint)

    async def _shed_stalled_streams(self) -> None:
        """Close timed-out or zero-progress streams to free httpx pool slots."""

        candidates: dict[str, MediaStream] = {}

        async with self._active_streams_lock:
            for stream_key, stream in self._active_streams.items():
                fh = getattr(stream, "fh", None)
                if fh is None:
                    try:
                        fh = int(stream_key.rsplit(":", 1)[-1])
                    except (ValueError, IndexError):
                        fh = None

                with self._tree_lock:
                    handle_still_open = (
                        (fh in self._file_handles) if fh is not None else False
                    )

                is_streaming = cast(bool, stream.is_streaming.value)
                # Give newly-started streams 5 s before considering them
                # zero-progress: the very first body_read chunk (up to
                # chunk_size_mb) takes several seconds to receive its first
                # bytes, and premature shedding causes a reconnect storm that
                # worsens the pool pressure we're trying to relieve.
                stream_age = (
                    trio.current_time() - stream.created_at
                    if abs(stream.created_at) > 1e-6
                    else 0.0
                )
                zero_progress = (
                    stream.session_statistics.bytes_transferred == 0
                    and is_streaming
                    and stream_age > 5.0
                )
                # Do not shed streams whose FUSE handle is still open by the OS / player,
                # even if idle (>timeout), to protect playback buffers and D74 cache leases.
                if not handle_still_open and (stream.is_timed_out or zero_progress):
                    candidates[stream_key] = stream

        if not candidates:
            return

        logger.warning(
            f"Shedding {len(candidates)} stalled stream(s) during HTTP pool heal"
        )

        for stream_key, stream in candidates.items():
            try:
                await stream.close()
                async with self._active_streams_lock:
                    if self._active_streams.pop(stream_key, None):
                        self._active_stream_count = len(self._active_streams)
            except Exception:
                logger.exception(f"Error shedding stalled stream {stream_key}")

    def _foreground_pressure_active(self) -> bool:
        """Return true only when a confirmed foreground stream lacks runway."""
        for stream in tuple(self._active_streams.values()):
            try:
                from program.services.streaming.telemetry import (
                    playback_telemetry_collector,
                )

                if (
                    playback_telemetry_collector.is_media_foreground(
                        stream.file_metadata.path
                    )
                    and stream.adaptive_prefetch.should_prefetch_now()
                ):
                    return True
            except Exception:
                continue
        return False

    async def _monitor_stream_timeouts(self) -> None:
        """Background task to monitor and close timed-out streams to clean up resources."""

        while True:
            logger.trace(
                f"Checking for timed-out streams. Active streams: {self._active_streams.values()}"
            )

            # Snapshot the dict *inside* the lock so we don't iterate a dict
            # that another coroutine may mutate concurrently.
            async with self._active_streams_lock:
                stream_snapshot = dict(self._active_streams)

            active_stream_count = len(stream_snapshot)

            if active_stream_count == 0:
                logger.trace("No active streams to monitor")
            else:
                timed_out_streams = {
                    stream_key: stream
                    for stream_key, stream in stream_snapshot.items()
                    if stream.is_timed_out
                }

                if len(timed_out_streams) > 0:
                    logger.debug(
                        f"Found {len(timed_out_streams)} timed-out stream candidate(s)"
                    )

                    for stream_key, stream in timed_out_streams.items():
                        try:
                            if not stream.is_timed_out:
                                continue

                            fh = getattr(stream, "fh", None)
                            if fh is None:
                                try:
                                    fh = int(stream_key.rsplit(":", 1)[-1])
                                except (ValueError, IndexError):
                                    fh = None

                            with self._tree_lock:
                                handle_still_open = (
                                    (fh in self._file_handles)
                                    if fh is not None
                                    else False
                                )

                            if handle_still_open:
                                # FUSE file handle is still open by the operating system / player
                                # (e.g. Plex Direct Play read-ahead buffer gap or playback pause).
                                # Under the FUSE handle > MediaStream > HTTP connection hierarchy,
                                # the logical MediaStream and its D74 cache leases MUST remain intact.
                                logger.debug(
                                    f"Preserving idle stream {stream_key}: FUSE handle {fh} is still open "
                                    f"(player buffered/paused); retaining stream and D74 cache leases."
                                )
                                continue

                            # FUSE handle is no longer in _file_handles (orphaned stream).
                            logger.debug(
                                f"Closing orphaned timed-out stream: {stream_key} (handle {fh} not open)"
                            )

                            await stream.close()

                            async with self._active_streams_lock:
                                if self._active_streams.pop(stream_key, None):
                                    self._active_stream_count = len(
                                        self._active_streams
                                    )
                        except Exception:
                            logger.exception("Error during stream timeout check")
                else:
                    logger.trace("All streams appear to be active")

            logger.trace("Stream timeout check complete, sleeping for 15 seconds")

            await trio.sleep(15)

    def _stream_key(self, path: str, fh: int) -> str:
        """Generate unique key for stream tracking."""
        return f"{path}:{fh}"

    # ========== VFS Tree Helper Methods ==========

    @property
    def _staging_tree(self) -> tuple[VFSRoot, dict[int, VFSNode]] | None:
        return getattr(self._staging_context, "tree", None)

    @_staging_tree.setter
    def _staging_tree(self, value: tuple[VFSRoot, dict[int, VFSNode]] | None) -> None:
        self._staging_context.tree = value

    def _collect_retired_inodes(self) -> None:
        """Retain detached nodes until kernel references and handles are released."""
        retained = set(self._lookup_counts) | set(self._directory_handles)
        retained.update(
            int(h["inode"]) for h in self._file_handles.values() if h.get("inode")
        )
        pending = list(retained)
        while pending:
            node = self._inode_to_node.get(pending.pop())
            if node is None:
                continue
            related: list[VFSNode] = [node.parent] if node.parent else []
            if isinstance(node, VFSDirectory) and node.inode in self._retired_inodes:
                related.extend(node.children.values())
            for other in related:
                if other.inode not in retained:
                    retained.add(other.inode)
                    pending.append(other.inode)
        for inode in self._retired_inodes - retained:
            self._inode_to_node.pop(inode, None)
        self._retired_inodes.intersection_update(retained)

    def _get_node_by_path(self, path: str) -> VFSNode | None:
        """
        Get a VFSNode by walking the tree from root (or staging root if rebuild is active).

        This is O(depth) instead of O(n) like the old path iteration approach.

        Args:
            path: NORMALIZED VFS path (e.g., "/movies/Frozen.mkv")
                  Caller must normalize before calling this method.

        Returns:
            VFSNode if found, None otherwise
        """
        target_root = (
            self._staging_tree[0] if self._staging_tree is not None else self._root
        )

        if path == "/":
            return target_root

        # Split path and walk tree
        parts = [p for p in path.split("/") if p]
        current = target_root

        for part in parts:
            if isinstance(current, VFSDirectory):
                current = current.get_child(part)

            if current is None:
                return None

        return current

    def _get_or_create_node(
        self,
        path: str,
        is_directory: bool,
        original_filename: str | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
        file_size: int | None = None,
        entry_type: Literal["media", "subtitle"] | None = None,
    ) -> VFSNode:
        """
        Get or create a node at the given path, creating parent directories as needed.
        Targets self._staging_tree if a full rebuild is in progress, otherwise self._root.

        Args:
            path: NORMALIZED VFS path (caller must normalize)
            is_directory: Whether this is a directory
            original_filename: Original filename from debrid provider (for files)

        Returns:
            The VFSNode at the path
        """
        target_root = (
            self._staging_tree[0] if self._staging_tree is not None else self._root
        )
        target_inode_map = (
            self._staging_tree[1]
            if self._staging_tree is not None
            else self._inode_to_node
        )

        if path == "/":
            return target_root

        # Split path and walk/create tree
        parts = [p for p in path.split("/") if p]
        current = target_root

        for i, part in enumerate(parts):
            if isinstance(current, VFSDirectory):
                child = current.get_child(part)

                if child is None:
                    # Create the node
                    is_last = i == len(parts) - 1

                    if is_last and not is_directory:
                        if not original_filename:
                            raise ValueError(
                                "original_filename must be provided for file nodes"
                            )

                        if not file_size:
                            raise ValueError(
                                f"file_size must be > 0 for file node at {path!r}"
                            )
                        if not created_at:
                            raise ValueError(
                                f"created_at required for file node at {path!r}"
                            )
                        if not updated_at:
                            raise ValueError(
                                f"updated_at required for file node at {path!r}"
                            )
                        if not entry_type:
                            raise ValueError(
                                f"entry_type required for file node at {path!r}"
                            )

                        child = VFSFile(
                            name=part,
                            original_filename=original_filename,
                            inode=self._assign_inode(),
                            parent=current,
                            file_size=file_size,
                            created_at=created_at,
                            updated_at=updated_at,
                            entry_type=entry_type,
                        )
                    else:
                        child = VFSDirectory(
                            name=part,
                            inode=self._assign_inode(),
                            parent=current,
                        )

                    current.add_child(child)

                    target_inode_map[child.inode] = child

                current = child

        return current

    def _remove_node(self, path: str) -> bool:
        """
        Remove a node from the tree.

        Args:
            path: NORMALIZED VFS path to remove (caller must normalize)

        Returns:
            True if removed, False if not found
        """
        if path == "/":
            return False  # Can't remove root

        node = self._get_node_by_path(path)

        if not node:
            return False

        # Remove from parent
        if isinstance(node.parent, VFSDirectory):
            node.parent.remove_child(node.name)

        # Remove from inode map
        if node.inode:
            self._inode_to_node.pop(node.inode, None)

        # Recursively remove all children from inode map
        if isinstance(node, VFSDirectory):
            self._remove_node_recursive(node)

        return True

    def _remove_node_recursive(self, node: VFSDirectory) -> None:
        """Recursively remove all children from inode map."""
        for child in tuple(node.children.values()):
            if child.inode:
                self._inode_to_node.pop(child.inode, None)

            if isinstance(child, VFSDirectory):
                self._remove_node_recursive(child)

    def _assign_inode(self) -> pyfuse3.InodeT:
        """Assign a new inode number."""
        inode = self._next_inode
        self._next_inode = pyfuse3.InodeT(inode + 1)
        return inode

    def _get_parent_inodes(self, node: VFSNode) -> list[pyfuse3.InodeT]:
        """
        Get all parent inodes from node up to root.

        This is useful for collecting parent directories that need cache invalidation.

        Args:
            node: Starting node

        Returns:
            List of parent inodes (excluding root)
        """
        target_root = (
            self._staging_tree[0] if self._staging_tree is not None else self._root
        )

        inodes = list[pyfuse3.InodeT]()
        current = node.parent

        while current and current != target_root:
            if current.inode:
                inodes.append(current.inode)

            current = current.parent

        return inodes

    # Public API methods

    def sync(self, item: MediaItem | None = None) -> None:
        """
        Synchronize VFS with database state.

        Two modes:
        1. Full sync (item=None): Re-match all entries and rebuild entire VFS tree
        2. Individual sync (item provided): Re-register this specific item (unregister + register)

        Args:
            item: If provided, only sync this item. If None, full sync.

        Called:
        - During RivenVFS initialization (full sync)
        - When settings change (full sync)
        - After adding subtitles to an item (individual sync)
        - After item metadata changes (individual sync)
        """
        if item is None:
            self._set_state(VFSState.SYNCING)
            try:
                self._sync_full()
                self._set_state(VFSState.READY)
            except Exception as e:
                logger.exception(
                    f"[{getattr(self, 'lifecycle_id', 'init')}] Error during VFS full sync: {e}"
                )
                if not self._stop_event.is_set():
                    self._set_state(VFSState.FAILED)
        else:
            self._sync_individual(item)

    @_serialize_tree_update
    def add(self, item: MediaItem) -> bool:
        """
        Add a MediaItem to the VFS.

        Registers the item's MediaEntry (video file) and all associated SubtitleEntry
        objects in the VFS tree.

        Args:
            item: MediaItem to add to VFS

        Returns:
            True if successfully added, False otherwise
        """

        # Only process if this item has a media entry
        if not (entry := item.media_entry):
            logger.debug(f"Item {item.id} has no media entry, skipping VFS add")
            return False

        # Register the MediaEntry (video file)
        video_paths = self._register_filesystem_entry(entry)

        if not video_paths:
            return False

        # Mark as available in VFS
        entry.available_in_vfs = True

        # Register all subtitles for this video
        for subtitle in item.subtitles:
            self._register_filesystem_entry(subtitle, video_paths=video_paths)
            subtitle.available_in_vfs = True

        return True

    @_serialize_tree_update
    def remove(self, item: MediaItem) -> bool:
        """
        Remove a MediaItem from the VFS.

        Removes the item's MediaEntry (video file) and all associated SubtitleEntry
        objects from the VFS tree, and prunes empty parent directories.

        Args:
            item: MediaItem to remove from VFS

        Returns:
            True if successfully removed, False otherwise
        """

        from program.media.item import Season, Show
        from program.media.media_entry import MediaEntry

        if isinstance(item, Show):
            results = [self.remove(season) for season in item.seasons]
            return any(results)

        if isinstance(item, Season):
            results = [self.remove(episode) for episode in item.episodes]
            return any(results)

        # Only process leaf media items with a filesystem entry.
        if not item.filesystem_entry:
            logger.debug(f"Item {item.id} has no filesystem_entry, skipping VFS remove")
            return False

        entry = item.filesystem_entry

        if not isinstance(entry, MediaEntry):
            logger.debug(f"Item {item.id} filesystem_entry is not a MediaEntry")
            return False

        logger.debug(f"Removing VFS nodes for item {item.id}")

        # Unregister the MediaEntry (video file)
        video_paths = self._unregister_filesystem_entry(entry)

        # Mark as not available in VFS
        entry.available_in_vfs = False

        # Unregister all subtitles for this video
        for subtitle in item.subtitles:
            self._unregister_filesystem_entry(subtitle, video_paths=video_paths)
            subtitle.available_in_vfs = False

        if video_paths:
            logger.debug(
                f"Removed item {item.id} from VFS ({len(video_paths)} path(s))"
            )

            return True

        return False

    def close(self) -> None:
        """Clean up and unmount the filesystem."""
        with self._close_lock:
            if (
                getattr(self, "_closed", False)
                or getattr(self, "state", None) == VFSState.STOPPED
            ):
                logger.debug(
                    f"[{getattr(self, 'lifecycle_id', 'init')}] RivenVFS is already closed/stopped; ignoring repeat close"
                )
                return
            self._closed = True

            logger.log(
                "VFS",
                f"[{getattr(self, 'lifecycle_id', 'init')}] Closing RivenVFS at {self._mountpoint}",
            )
            self._stop_event.set()
            self._set_state(VFSState.STOPPING)

            if (
                self._sync_thread
                and self._sync_thread is not self._thread
                and self._sync_thread.is_alive()
            ):
                try:
                    self._sync_thread.join(timeout=3.0)
                except Exception:
                    pass

            # If FUSE thread already terminated and path is not mounted, we are clean
            if (
                self._thread is not None
                and not self._thread.is_alive()
                and not self._is_mountpoint_mounted(self._mountpoint)
            ):
                self._set_state(VFSState.STOPPED)
                return

            async def _request_unmount():
                logger.log(
                    "VFS",
                    f"[{getattr(self, 'lifecycle_id', 'init')}] Unmounting RivenVFS from {self._mountpoint}",
                )

                self._unmount_requested.value = True
                await self._terminate_async()

            # Signal the preflight event so close() is safe before the FUSE thread
            # has a chance to initialize self._unmount_requested.
            if hasattr(self, "_unmount_requested_preflight"):
                self._unmount_requested_preflight.set()

            trio_token = getattr(self, "_trio_token", None) or getattr(
                pyfuse3, "trio_token", None
            )

            if trio_token is not None:
                try:
                    # Only call if _unmount_requested has been initialized by _fuse_runner
                    if getattr(self, "_unmount_requested", None) is not None:
                        trio.from_thread.run(_request_unmount, trio_token=trio_token)
                except Exception:
                    logger.exception(
                        f"[{getattr(self, 'lifecycle_id', 'init')}] Failed to request graceful FUSE unmount"
                    )
            else:
                logger.warning(
                    f"[{getattr(self, 'lifecycle_id', 'init')}] pyfuse3 trio token unavailable during close; forcing unmount"
                )

            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=10)

            if self._thread and self._thread.is_alive():
                logger.warning(
                    f"[{getattr(self, 'lifecycle_id', 'init')}] FUSE thread did not stop in time for {self._mountpoint}; forcing unmount"
                )

            if self._is_mountpoint_mounted(self._mountpoint):
                self._force_unmount_mountpoint(self._mountpoint)

            self._set_state(VFSState.STOPPED)

    def __del__(self):
        """Ensure cleanup on garbage collection."""
        try:
            self.close()
        except Exception:
            pass

    # Helper methods

    def _prepare_mountpoint(self, mountpoint: str) -> None:
        """Prepare mountpoint by verifying state and unmounting existing stale layers if necessary."""
        # Fast exit if clean
        if not self._is_mountpoint_mounted(mountpoint):
            try:
                os.makedirs(mountpoint, exist_ok=True)
            except Exception:
                pass
            return

        # Attempt to unmount if already mounted or in a stale state
        max_attempts = 5
        attempts = 0

        while attempts < max_attempts:
            attempts += 1
            try:
                if not self._is_mountpoint_mounted(
                    mountpoint, assume_mounted_on_failure=attempts == 1
                ):
                    break

                logger.info(
                    f"[{getattr(self, 'lifecycle_id', 'init')}] Detected existing mount at {mountpoint} (layer {attempts}), attempting to unmount..."
                )

                self._force_unmount_mountpoint(mountpoint)

                # Short sleep to give the kernel time to update /proc/mounts
                time.sleep(0.1)
            except Exception as e:
                logger.error(
                    f"[{getattr(self, 'lifecycle_id', 'init')}] Error during mountpoint preparation: {e}"
                )
                break

        if attempts >= max_attempts and self._is_mountpoint_mounted(mountpoint):
            logger.warning(
                f"[{getattr(self, 'lifecycle_id', 'init')}] Reached maximum unmount attempts ({max_attempts}) for {mountpoint}. Some stale mounts may remain."
            )

        # Ensure mountpoint directory exists (recreate if necessary)
        try:
            os.makedirs(mountpoint, exist_ok=True)
        except OSError:
            try:
                os.rmdir(mountpoint)
            except Exception:
                pass
            os.makedirs(mountpoint, exist_ok=True)

    def _cleanup_mountpoint(self, mountpoint: str) -> None:
        """Clean up mountpoint after unmounting."""

        try:
            # Close FUSE session after main loop has exited
            pyfuse3.close(unmount=True)
        except Exception:
            logger.debug(
                f"[{getattr(self, 'lifecycle_id', 'init')}] pyfuse3.close() completed or session already closed"
            )

        self._force_unmount_mountpoint(mountpoint)

    def _is_mountpoint_mounted(
        self, mountpoint: str, assume_mounted_on_failure: bool = False
    ) -> bool:
        """Return whether the kernel still reports a mount on the target path."""

        try:
            with open("/proc/mounts", "r", encoding="utf-8") as mounts_file:
                for line in mounts_file:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].replace("\\040", " ") == mountpoint:
                        return True
            return False
        except Exception:
            return assume_mounted_on_failure

    def _force_unmount_mountpoint(self, mountpoint: str) -> None:
        """Try the common Linux unmount commands until the mount disappears."""

        for cmd in (
            ["fusermount3", "-u", "-z", mountpoint],
            ["fusermount", "-u", "-z", mountpoint],
            ["umount", "-l", mountpoint],
        ):
            try:
                subprocess.run(cmd, capture_output=True, timeout=10, check=False)
            except (subprocess.TimeoutExpired, FileNotFoundError):
                continue

    async def _terminate_async(self) -> None:
        """Async helper to call pyfuse3.terminate() within the Trio loop."""

        try:
            pyfuse3.terminate()
        except Exception:
            logger.exception("pyfuse3.terminate() failed")

    @_serialize_tree_update
    def _sync_full(self) -> None:
        """
        Full VFS sync: Re-match all entries and rebuild entire VFS tree.

        Steps:
        1. Check if profiles changed (skip if not)
        2. Re-match all entries against current library profiles
        3. Clear VFS tree
        4. Re-register all entries using add()
        5. Batch invalidate all collected inodes
        """

        from program.media.media_entry import MediaEntry
        from program.services.library_profile_matcher import LibraryProfileMatcher

        logger.log("VFS", "Full sync: re-matching library profiles")

        try:
            profiles = settings_manager.settings.filesystem.library_profiles or {}
            current_profile_hash = hash(
                frozenset(
                    (k, hash(v.filter_rules.model_dump_json()))
                    for k, v in profiles.items()
                )
            )
        except Exception:
            current_profile_hash = None

        skip_rematch = (
            current_profile_hash is not None
            and current_profile_hash == self._last_profile_hash
        )

        matcher = LibraryProfileMatcher()

        # Step 1: Re-match all entries against current library profiles and collect item IDs
        item_ids = list[int]()
        rematched_count = 0

        with db_session() as session:
            entries = (
                session.query(MediaEntry).filter(MediaEntry.is_directory == False).all()
            )

            for entry in entries:
                # Get the MediaItem for this entry to re-match profiles
                item = entry.media_item

                if not item:
                    logger.warning(
                        f"MediaEntry {entry.id} has no associated MediaItem, skipping"
                    )
                    continue

                if not skip_rematch:
                    # Re-match library profiles based on current settings
                    new_profiles = matcher.get_matching_profiles(item)
                    old_profiles = entry.library_profiles or []

                    # Update if profiles changed
                    if set(new_profiles) != set(old_profiles):
                        entry.library_profiles = new_profiles
                        rematched_count += 1

                # Store item ID for later registration (avoid duplicates)
                if item.id not in item_ids:
                    item_ids.append(item.id)

            if rematched_count > 0:
                session.commit()

            logger.debug(f"Re-matched {rematched_count} entries with updated profiles")

        # Step 2: Build new VFS tree in an isolated staging structure.
        # Concurrent FUSE operations continue to read from self._root and self._inode_to_node
        # without seeing an empty or partially populated tree.
        logger.debug("Building new VFS tree in staging structure")

        staged_root = VFSRoot()
        staged_inode_map: dict[int, VFSNode] = {pyfuse3.ROOT_INODE: staged_root}
        self._staging_tree = (staged_root, staged_inode_map)
        previous_invalidations = self._pending_invalidations.copy()

        try:
            # Clear pending invalidations for this sync
            self._pending_invalidations.clear()

            # Ensure persistent library profile directories exist in staging
            # This creates /movies, /shows, and /{profile}/movies, /{profile}/shows
            # These directories are never pruned, even when empty
            self._ensure_library_profile_directories()

            # Step 3: Register all items into staging tree
            logger.debug(f"Registering {len(item_ids)} items into staging tree")

            registered_count = 0

            with db_session() as session:
                from program.media.item import MediaItem

                items = (
                    session.query(MediaItem).filter(MediaItem.id.in_(item_ids)).all()
                )
                item_map = {item.id: item for item in items}

                for idx, item_id in enumerate(item_ids, 1):
                    try:
                        item = item_map.get(item_id)

                        if not item:
                            logger.warning(
                                f"Media item {item_id} disappeared during full sync; skipping"
                            )
                            continue

                        # Use add() to register the item (handles both media and subtitles)
                        if self.add(item):
                            registered_count += 1

                        if idx % 1000 == 0 or idx == len(item_ids):
                            logger.info(
                                f"VFS full sync progress: {idx}/{len(item_ids)} items processed ({registered_count} registered)"
                            )
                    except Exception as e:
                        logger.exception(f"Failed to register item {item_id}: {e}")
                        raise
                if registered_count > 0:
                    session.commit()

            # Match live paths only; detached identities must never be resurrected.
            with self._tree_lock:
                old_nodes = self._inode_to_node
                live_by_path = {
                    node.path: node
                    for inode, node in old_nodes.items()
                    if inode not in self._retired_inodes
                }
                published: dict[int, VFSNode] = {}
                for node in staged_inode_map.values():
                    old = live_by_path.get(node.path)
                    if (
                        old is not None
                        and type(old) is type(node)
                        and (
                            not isinstance(node, VFSFile)
                            or (
                                isinstance(old, VFSFile)
                                and old.original_filename == node.original_filename
                                and old.entry_type == node.entry_type
                            )
                        )
                    ):
                        node.inode = old.inode
                    published[node.inode] = node
                changed_entries = [
                    (node.parent.inode, node.name, inode)
                    for inode, node in old_nodes.items()
                    if inode not in self._retired_inodes
                    and inode not in published
                    and node.parent is not None
                ]
                removed = set(old_nodes) - set(published)
                self._retired_inodes.update(removed)
                published.update((inode, old_nodes[inode]) for inode in removed)
                self._root = staged_root
                self._inode_to_node = published
                self._collect_retired_inodes()
                self._pending_invalidations = previous_invalidations | {
                    pyfuse3.InodeT(inode)
                    for inode, node in published.items()
                    if isinstance(node, VFSDirectory)
                }
                self._last_profile_hash = current_profile_hash

            logger.log(
                "VFS",
                f"Full sync complete: published {registered_count}/{len(item_ids)} items",
            )
        except Exception:
            self._pending_invalidations = previous_invalidations
            raise
        finally:
            # Always tear down staging pointer so normal path operations revert to self._root
            self._staging_tree = None

        # If all add() calls failed (e.g. debrid URLs not yet refreshed after restart),
        # reset the profile hash so the next sync() is not short-circuited by the
        # "profiles unchanged" early-return. This ensures the VFS retries population
        # rather than remaining empty for the entire session.
        if registered_count == 0 and len(item_ids) > 0:
            logger.warning(
                f"Full sync: 0/{len(item_ids)} items registered — "
                "likely a transient debrid URL issue. "
                "Resetting profile hash to force retry on next sync."
            )
            self._last_profile_hash = None

        # Dentry notifications must run outside the handler/tree lock.
        for parent_inode, name, inode in changed_entries:
            try:
                pyfuse3.invalidate_entry_async(
                    pyfuse3.InodeT(parent_inode),
                    pyfuse3.FileNameT(name.encode("utf-8")),
                    deleted=pyfuse3.InodeT(inode),
                    ignore_enoent=True,
                )
            except Exception as exc:
                logger.trace(f"Could not invalidate removed entry {name}: {exc}")

        # Step 5: Batch invalidate all collected inodes
        # This is critical: reduces syscalls from O(n) to O(1)
        self._flush_pending_invalidations()

        # Always invalidate root after a full sync — the tree was rebuilt from scratch
        # regardless of registered_count. Skipping this when registered_count == 0
        # leaves Plex holding a stale kernel dentry cache of an empty directory,
        # so media appears missing until Plex's cache TTL expires (~minutes).
        try:
            pyfuse3.invalidate_inode(pyfuse3.ROOT_INODE, attr_only=False)
            logger.debug(
                f"Invalidated root directory cache after sync ({registered_count} items)"
            )
        except Exception as e:
            logger.trace(f"Could not invalidate root directory: {e}")

    def _flush_pending_invalidations(self) -> None:
        """Flush collected parent inode invalidations to the FUSE kernel cache.

        Safe to call when the set is empty. ENOENT is expected when the kernel
        has already dropped an inode from its cache.
        """

        if not self._pending_invalidations:
            return

        invalidated_count = 0
        pending_count = len(self._pending_invalidations)

        try:
            for inode in self._pending_invalidations:
                try:
                    pyfuse3.invalidate_inode(inode, attr_only=False)
                    invalidated_count += 1
                except OSError as e:
                    # Expected: some inodes may not be in kernel cache
                    if e.errno != errno.ENOENT:
                        logger.trace(f"Could not invalidate inode {inode}: {e}")

            if invalidated_count > 0:
                logger.trace(
                    f"Batch invalidated {invalidated_count}/{pending_count} inodes"
                )
        finally:
            self._pending_invalidations.clear()

    @_serialize_tree_update
    def _sync_individual(self, item: "MediaItem") -> None:
        """
        Individual sync: Re-register a specific item (unregister + register).

        This is used when an item's VFS representation needs to be updated without
        doing a full rebuild. For example:
        - After adding subtitles to an existing item
        - After metadata changes that affect paths

        Args:
            item: MediaItem to re-sync
        """

        from sqlalchemy.orm import object_session

        from program.db.db import db_session

        logger.debug(f"Individual sync: re-registering item {item.id}")

        # FIX-21: Preserve inodes currently pinned by open file handles so active
        # media streams do not receive ENOENT if individual sync runs during playback.
        with self._tree_lock:
            pinned_inodes = {
                int(h["inode"]) for h in self._file_handles.values() if h.get("inode")
            }
            pinned_nodes = {
                inode: node
                for inode, node in self._inode_to_node.items()
                if inode in pinned_inodes
            }

        # Check if item is already in a session
        existing_session = object_session(item)

        if existing_session:
            # Item is in an active session - refresh relationships to get latest data
            existing_session.refresh(
                item, attribute_names=["subtitles", "filesystem_entries"]
            )

            # Step 1: Remove existing VFS nodes for this item
            self.remove(item)

            # Step 2: Re-add the item with current state (including new subtitles/metadata)
            self.add(item)
        else:
            # Item is detached - fetch it in a new session
            with db_session() as session:
                from program.media.item import MediaItem

                fresh_item = (
                    session.query(MediaItem).filter(MediaItem.id == item.id).first()
                )
                if not fresh_item:
                    logger.warning(f"Item {item.id} not found in database, cannot sync")
                    return

                # Step 1: Remove existing VFS nodes for this item
                self.remove(fresh_item)

                # Step 2: Re-add the item with current state (including new subtitles)
                self.add(fresh_item)
                session.commit()

        # Re-insert pinned nodes if they were removed during step 1
        with self._tree_lock:
            for inode, node in pinned_nodes.items():
                if inode not in self._inode_to_node:
                    self._inode_to_node[inode] = node

        # Flush parent invalidations collected during re-add (same path as full sync).
        self._flush_pending_invalidations()

        logger.debug(f"Individual sync complete for item {item.id}")

    @_serialize_tree_update
    def _ensure_library_profile_directories(self) -> None:
        """
        Ensure persistent /movies and /shows directories exist for each library profile.

        This creates the base directory structure that should always be present,
        even when no media files are registered. This provides a consistent
        structure for media players and users.

        Directory structure created:
        - /movies (always present)
        - /shows (always present)
        - /{profile}/movies (for each enabled library profile)
        - /{profile}/shows (for each enabled library profile)

        These directories are never pruned, even when empty.
        """
        with self._tree_lock:
            # Always create base /movies and /shows directories
            for base_dir in ["/movies", "/shows"]:
                node = self._get_node_by_path(base_dir)
                if node is None:
                    # Create the directory node
                    self._get_or_create_node(path=base_dir, is_directory=True)
                    logger.debug(f"Created persistent directory: {base_dir}")

            # Create /movies and /shows for each enabled library profile
            try:
                profiles = settings_manager.settings.filesystem.library_profiles or {}
            except Exception:
                profiles = {}

            for profile in profiles.values():
                if not profile.enabled:
                    continue

                # Create profile root directory
                profile_root = profile.library_path
                if not profile_root.startswith("/"):
                    profile_root = f"/{profile_root}"

                # Create /profile/movies and /profile/shows
                for content_type in ["movies", "shows"]:
                    profile_dir = f"{profile_root}/{content_type}"
                    node = self._get_node_by_path(profile_dir)
                    if node is None:
                        # Create the directory node
                        self._get_or_create_node(path=profile_dir, is_directory=True)
                        logger.debug(f"Created persistent directory: {profile_dir}")

    def _register_filesystem_entry(
        self,
        entry: FilesystemEntry,
        video_paths: list[str] | None = None,
    ) -> list[str]:
        """
        Register a FilesystemEntry (MediaEntry or SubtitleEntry) in the VFS.

        Args:
            entry: FilesystemEntry to register (MediaEntry or SubtitleEntry)
            video_paths: For SubtitleEntry, the video paths to register subtitles alongside

        Returns:
            List of registered VFS paths
        """

        import os

        from program.media.media_entry import MediaEntry
        from program.media.subtitle_entry import SubtitleEntry

        if isinstance(entry, MediaEntry):
            # Register MediaEntry (video file)

            all_paths = entry.get_all_vfs_paths()
            registered_paths = list[str]()

            for path in all_paths:
                if self._register_clean_path(
                    clean_path=path,
                    original_filename=entry.original_filename,
                    file_size=entry.file_size,
                    created_at=(entry.created_at.isoformat()),
                    updated_at=(entry.updated_at.isoformat()),
                    entry_type="media",
                ):
                    registered_paths.append(path)

            return registered_paths

        elif isinstance(entry, SubtitleEntry):
            # Register SubtitleEntry (subtitle file)
            if not video_paths:
                logger.warning(
                    f"Cannot register subtitle {entry.id} without video_paths"
                )
                return []

            registered_paths = list[str]()
            language = entry.language

            for video_path in video_paths:
                # Generate subtitle path alongside video
                directory = os.path.dirname(video_path)
                filename = os.path.basename(video_path)
                name_without_ext = os.path.splitext(filename)[0]
                subtitle_path = os.path.join(
                    directory, f"{name_without_ext}.{language}.srt"
                )

                if self._register_clean_path(
                    clean_path=subtitle_path,
                    original_filename=f"subtitle:{entry.parent_original_filename}:{language}",
                    file_size=entry.file_size,
                    created_at=(entry.created_at.isoformat()),
                    updated_at=(entry.updated_at.isoformat()),
                    entry_type="subtitle",
                ):
                    registered_paths.append(subtitle_path)

            return registered_paths

        else:
            logger.warning(f"Unknown FilesystemEntry type: {type(entry)}")

            return []

    def _unregister_filesystem_entry(
        self,
        entry: FilesystemEntry,
        video_paths: list[str] | None = None,
    ) -> list[str]:
        """
        Unregister a FilesystemEntry (MediaEntry or SubtitleEntry) from the VFS.

        Args:
            entry: FilesystemEntry to unregister (MediaEntry or SubtitleEntry)
            item: Associated MediaItem
            video_paths: For SubtitleEntry, the video paths to unregister subtitles from

        Returns:
            List of unregistered VFS paths
        """
        import os

        from program.media.media_entry import MediaEntry
        from program.media.subtitle_entry import SubtitleEntry

        if isinstance(entry, MediaEntry):
            # Unregister MediaEntry (video file) by original_filename
            unregistered_paths = self._unregister_by_original_filename(
                entry.original_filename
            )
            return unregistered_paths

        elif isinstance(entry, SubtitleEntry):
            # Unregister SubtitleEntry (subtitle file)
            if not video_paths:
                logger.warning(
                    f"Cannot unregister subtitle {entry.id} without video_paths"
                )
                return []

            unregistered_paths = list[str]()
            language = entry.language

            for video_path in video_paths:
                # Generate subtitle path alongside video
                directory = os.path.dirname(video_path)
                filename = os.path.basename(video_path)
                name_without_ext = os.path.splitext(filename)[0]
                subtitle_path = os.path.join(
                    directory, f"{name_without_ext}.{language}.srt"
                )

                if self._unregister_clean_path(subtitle_path):
                    unregistered_paths.append(subtitle_path)

            return unregistered_paths

        else:
            logger.warning(f"Unknown FilesystemEntry type: {type(entry)}")
            return []

    @_serialize_tree_update
    def _register_clean_path(
        self,
        clean_path: str,
        original_filename: str,
        file_size: int,
        created_at: str,
        updated_at: str,
        entry_type: Literal["media", "subtitle"] = "media",
    ) -> bool:
        """
        Register a clean VFS path with original_filename mapping.

        Creates VFSNode with original_filename reference for later resolution.

        Note: Invalidations are collected in _pending_invalidations and batched
        at the end of _sync_full() for better performance with large libraries.
        """
        clean_path = self._normalize_path(clean_path)

        with self._tree_lock:
            # Check if already registered
            existing_node = self._get_node_by_path(clean_path)

            if existing_node:
                logger.trace(f"Path already registered: {clean_path}")
                return True

            # Create node in tree
            node = self._get_or_create_node(
                path=clean_path,
                is_directory=False,
                original_filename=original_filename,
                file_size=file_size,
                created_at=created_at,
                updated_at=updated_at,
                entry_type=entry_type,
            )

            # Get parent inodes for invalidation (collect for batching)
            parent_inodes = self._get_parent_inodes(node)

            # Collect invalidations for batching instead of invalidating immediately
            # This is a critical optimization: reduces syscalls from O(n) to O(1)
            self._pending_invalidations.update(parent_inodes)

        return True

    def _is_persistent_directory(self, path: str) -> bool:
        """
        Check if a directory is a persistent library profile directory.

        Persistent directories are never pruned, even when empty:
        - /movies
        - /shows
        - /{profile}/movies
        - /{profile}/shows

        Args:
            path: NORMALIZED VFS path to check

        Returns:
            True if this is a persistent directory that should never be removed
        """
        # Base directories are always persistent
        if path in ["/movies", "/shows"]:
            return True

        # Check if this is a library profile directory
        # Format: /{profile}/movies or /{profile}/shows
        parts = [p for p in path.split("/") if p]

        if len(parts) == 2:
            # Could be /{profile}/movies or /{profile}/shows
            profile_name = parts[0]
            content_type = parts[1]

            if content_type in ["movies", "shows"]:
                # Check if this profile exists and is enabled
                try:
                    profiles = (
                        settings_manager.settings.filesystem.library_profiles or {}
                    )
                    for profile in profiles.values():
                        if (
                            profile.enabled
                            and profile.library_path.strip("/") == profile_name
                        ):
                            return True
                except Exception:
                    pass

        return False

    def _get_nodes_by_original_filename(self, original_filename: str) -> list[VFSFile]:
        """
        Find all VFS nodes with matching original_filename.
        """

        with self._tree_lock:
            return [
                node
                for node in self._inode_to_node.values()
                if isinstance(node, VFSFile)
                and node.inode not in self._retired_inodes
                and node.original_filename == original_filename
            ]

    def _unregister_by_original_filename(self, original_filename: str) -> list[str]:
        """
        Find and unregister all VFS nodes with matching original_filename.

        This is more reliable than path-based lookup because paths can change
        when metadata is updated (e.g., after ffprobe updates resolution).

        Args:
            original_filename: Original filename to search for

        Returns:
            List of unregistered VFS paths
        """

        unregistered_paths = list[str]()

        # Find all nodes with matching original_filename
        nodes_to_remove = self._get_nodes_by_original_filename(original_filename)

        # Unregister each matching node (outside the lock to avoid deadlock)
        for node in nodes_to_remove:
            if self._unregister_clean_path(node.path):
                unregistered_paths.append(node.path)

        return unregistered_paths

    @_serialize_tree_update
    def _unregister_clean_path(self, path: str) -> bool:
        """
        Unregister a VFS path and prune empty parent directories.

        Args:
            path: VFS path to unregister

        Returns:
            True if successfully unregistered
        """
        normalized_path = self._normalize_path(path)
        inodes_to_invalidate = set[pyfuse3.InodeT]()

        # M-3: Build the persistent-directory set once per call so we don't
        # hit settings_manager (pydantic deserialization) on every prune step.
        try:
            profiles = settings_manager.settings.filesystem.library_profiles or {}
            persistent_dirs: set[str] = {"/movies", "/shows"} | {
                f"/{p.library_path.strip('/')}/{t}"
                for p in profiles.values()
                if p.enabled
                for t in ("movies", "shows")
            }
        except Exception:
            persistent_dirs = {"/movies", "/shows"}

        with self._tree_lock:
            node = self._get_node_by_path(normalized_path)

            if not node:
                return False

            # Remove the file node
            parent = node.parent

            if not parent:
                return False

            parent.children.pop(node.name, None)
            self._retired_inodes.add(node.inode)

            # Walk up and remove empty parent directories
            # Skip persistent library profile directories (/movies, /shows, /{profile}/movies, /{profile}/shows)
            current = parent
            while current and current.parent:  # Don't remove root
                # Get the full path for this directory
                current_path = current.path

                # Check if this is a persistent directory that should never be removed
                if current_path in persistent_dirs:
                    # This is a persistent directory - don't remove it, but invalidate cache
                    inodes_to_invalidate.add(current.inode)
                    break

                # Check if directory is now empty
                if len(current.children) == 0:
                    # Remove empty directory
                    grandparent = current.parent
                    inodes_to_invalidate.add(current.inode)
                    grandparent.children.pop(current.name, None)
                    self._retired_inodes.add(current.inode)

                    # Move up to check grandparent
                    current = grandparent
                else:
                    # Directory not empty, stop walking up
                    # But still invalidate this directory's cache
                    inodes_to_invalidate.add(current.inode)
                    break

            self._collect_retired_inodes()

        # Invalidate directory caches
        for inode in inodes_to_invalidate:
            try:
                pyfuse3.invalidate_inode(inode, attr_only=False)
            except Exception:
                pass

        return True

    def _normalize_path(self, path: str) -> str:
        """Normalize a virtual path to canonical form."""
        path = (path or "/").strip()
        if not path.startswith("/"):
            path = "/" + path
        # Remove trailing slashes except for root
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        return path

    def _get_parent_path(self, path: str) -> str:
        """Get the parent directory path."""
        if path == "/":
            return "/"
        return "/".join(path.rstrip("/").split("/")[:-1]) or "/"

    def _list_directory_cached(self, path: str) -> list["CachedDirectoryEntry"] | None:
        """
        List directory contents using VFS tree for O(1) lookups.

        The VFS tree is built during sync() and provides
        instant directory listings without any database queries.

        Args:
            path: NORMALIZED VFS path (caller must normalize)
        """

        with self._tree_lock:
            # Get node from tree
            node = self._get_node_by_path(path)

            if node is None or not isinstance(node, VFSDirectory):
                return None

            # Build result list from node's children - no database queries!
            children = list[CachedDirectoryEntry]()

            for name, child in node.children.items():
                children.append(
                    CachedDirectoryEntry(
                        name=name,
                        is_directory=isinstance(child, VFSDirectory),
                    )
                )

            return children

    def _get_path_from_inode(self, inode: int) -> str:
        """Get path from inode number using the VFS tree."""
        with self._tree_lock:
            node = self._inode_to_node.get(inode)

            if node is None:
                raise pyfuse3.FUSEError(errno.ENOENT)

            return node.path

    @staticmethod
    def _current_time_ns() -> int:
        """Get current time in nanoseconds."""
        import time

        return int(time.time() * 1e9)

    def _invalidate_entry(
        self,
        parent_path: str,
        entry_name: str,
        deleted_inode: pyfuse3.InodeT | None = None,
        operation: str = "modify",
    ) -> None:
        """
        Helper to invalidate a directory entry in the kernel cache.

        Args:
            parent_path: Path to the parent directory
            entry_name: Name of the entry to invalidate
            deleted_inode: If provided, marks the entry as deleted with this inode
            operation: Description of operation for logging (add/remove/rename)
        """
        try:
            parent_node = self._get_node_by_path(parent_path)
            if parent_node and parent_node.inode:
                pyfuse3.invalidate_entry_async(
                    pyfuse3.InodeT(parent_node.inode),
                    pyfuse3.FileNameT(entry_name.encode("utf-8")),
                    deleted=pyfuse3.InodeT(deleted_inode or 0),
                    ignore_enoent=True,
                )
        except OSError as e:
            if e.errno != errno.ENOENT:
                logger.warning(
                    f"Failed to invalidate entry '{entry_name}' in {parent_path}: {e}"
                )

    def _invalidate_inode_list(
        self,
        inodes: list[pyfuse3.InodeT],
        attr_only: bool = True,
        operation: str = "modify",
    ) -> None:
        """
        Helper to invalidate a list of inodes.

        Args:
            inodes: List of inode numbers to invalidate
            attr_only: If True, only invalidate attributes; if False, invalidate content too
            operation: Description of operation for logging
        """
        for ino in inodes:
            try:
                pyfuse3.invalidate_inode(ino, attr_only=attr_only)
            except OSError as e:
                if e.errno == errno.ENOENT:
                    # Expected - inode not cached by kernel yet
                    pass
                else:
                    logger.warning(f"Failed to invalidate inode {ino}: {e}")

    def _invalidate_directory_cache(
        self, file_path: str, parent_inodes: list[pyfuse3.InodeT]
    ) -> None:
        """
        Invalidate FUSE cache when adding files.

        Args:
            file_path: NORMALIZED file path (caller must normalize)
            parent_inodes: List of parent inodes to invalidate
        """
        # Invalidate the immediate parent directory entry
        immediate_parent = self._get_parent_path(file_path)
        self._invalidate_entry(
            immediate_parent,
            os.path.basename(file_path),
            operation="add",
        )

        # Invalidate any newly created parent directories
        self._invalidate_inode_list(
            parent_inodes, attr_only=True, operation="add parent"
        )

    # FUSE Operations
    async def getattr(
        self,
        inode: pyfuse3.InodeT,
        ctx: pyfuse3.RequestContext | None = None,
    ) -> pyfuse3.EntryAttributes:
        """Get file/directory attributes."""
        try:
            with self._tree_lock:
                node = self._inode_to_node.get(inode)
                if node is None:
                    raise pyfuse3.FUSEError(errno.ENOENT)
                path = node.path

            attrs = pyfuse3.EntryAttributes()
            attrs.st_ino = inode
            attrs.generation = 0
            attrs.entry_timeout = 300
            attrs.attr_timeout = 300
            getuid = cast(Callable[[], int] | None, getattr(os, "getuid", None))
            getgid = cast(Callable[[], int] | None, getattr(os, "getgid", None))
            attrs.st_uid = getuid() if getuid is not None else 0
            attrs.st_gid = getgid() if getgid is not None else 0
            # Hint larger block size to kernel
            attrs.st_blksize = 128 * 1024
            attrs.st_blocks = 1

            import stat

            # Special case for root directory
            if path == "/":
                attrs.st_mode = pyfuse3.ModeT(stat.S_IFDIR | 0o755)
                attrs.st_nlink = 2
                attrs.st_size = 0
                # Use current time for root directory
                now_ns = self._current_time_ns()
                attrs.st_atime_ns = now_ns
                attrs.st_mtime_ns = now_ns
                attrs.st_ctime_ns = now_ns
                return attrs

            # For other paths, get node from tree

            # Check if it's a directory
            if isinstance(node, VFSDirectory):
                # This is a virtual directory (e.g., /kids, /anime, /movies)
                attrs.st_mode = pyfuse3.ModeT(stat.S_IFDIR | 0o755)
                attrs.st_nlink = 2
                attrs.st_size = 0
                now_ns = self._current_time_ns()
                attrs.st_atime_ns = now_ns
                attrs.st_mtime_ns = now_ns
                attrs.st_ctime_ns = now_ns
                return attrs

            # It's a file - use cached metadata from node (NO DATABASE QUERY!)
            # Metadata was populated during sync()

            if not isinstance(node, VFSFile):
                logger.error(
                    f"Node type mismatch for inode={inode} path={path}. Expected VFSFile, got {type(node).__name__}"
                )
                raise pyfuse3.FUSEError(errno.ENOENT)

            # Parse timestamps from cached metadata
            if node.created_at:
                from datetime import datetime

                try:
                    created_dt = datetime.fromisoformat(node.created_at)
                    created_ns = int(created_dt.timestamp() * 1_000_000_000)
                except Exception:
                    created_ns = self._current_time_ns()
            else:
                created_ns = self._current_time_ns()

            if node.updated_at:
                from datetime import datetime

                try:
                    updated_dt = datetime.fromisoformat(node.updated_at)
                    updated_ns = int(updated_dt.timestamp() * 1_000_000_000)
                except Exception:
                    updated_ns = created_ns
            else:
                updated_ns = created_ns

            # Set timestamps: ctime = creation, mtime = modification, atime = access (use mtime)
            attrs.st_ctime_ns = created_ns
            attrs.st_mtime_ns = updated_ns
            attrs.st_atime_ns = (
                updated_ns  # Use mtime for atime to avoid constant updates
            )

            # We already know it's a file from the VFSDirectory check above
            attrs.st_mode = pyfuse3.ModeT(stat.S_IFREG | 0o644)
            attrs.st_nlink = 1
            size = node.file_size

            if size == 0:
                size = 1337 * 1024 * 1024  # Default size when unknown

            attrs.st_size = size

            return attrs
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"getattr error for inode={inode}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def lookup(
        self,
        parent_inode: pyfuse3.InodeT,
        name: bytes,
        ctx: pyfuse3.RequestContext | None = None,
    ) -> pyfuse3.EntryAttributes:
        """Look up a directory entry using VFS tree."""
        try:
            with self._tree_lock:
                # Get parent node from tree
                parent_node = self._inode_to_node.get(parent_inode)

                if parent_node is None:
                    raise pyfuse3.FUSEError(errno.ENOENT)

                if not isinstance(parent_node, VFSDirectory):
                    raise pyfuse3.FUSEError(errno.ENOTDIR)

                name_str = name.decode("utf-8")

                if name_str == ".":
                    child_inode = parent_inode
                elif name_str == "..":
                    # Get parent's parent
                    if parent_node.parent:
                        child_inode = parent_node.parent.inode
                    else:
                        child_inode = pyfuse3.ROOT_INODE
                else:
                    # Look up child in parent's children
                    child_node = parent_node.get_child(name_str)

                    if child_node is None:
                        raise pyfuse3.FUSEError(errno.ENOENT)

                    child_inode = child_node.inode

                attrs = await self.getattr(child_inode, ctx)
                self._lookup_counts[child_inode] = (
                    self._lookup_counts.get(child_inode, 0) + 1
                )
                return attrs
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"lookup error: parent={parent_inode} name={name}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def opendir(
        self,
        inode: pyfuse3.InodeT,
        ctx: pyfuse3.RequestContext,
    ) -> pyfuse3.FileHandleT:
        """Open a directory for reading."""
        try:
            with self._tree_lock:
                # Get node from tree
                node = self._inode_to_node.get(inode)
                if node is None:
                    raise pyfuse3.FUSEError(errno.ENOENT)

                # Check if it's a directory
                if not isinstance(node, VFSDirectory):
                    raise pyfuse3.FUSEError(errno.ENOTDIR)

                self._directory_handles[inode] = (
                    self._directory_handles.get(inode, 0) + 1
                )

            # Return the inode as file handle for directories
            return pyfuse3.FileHandleT(inode)
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"opendir error for inode={inode}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def forget(self, inode_list: list[tuple[pyfuse3.InodeT, int]]) -> None:
        with self._tree_lock:
            for inode, count in inode_list:
                remaining = self._lookup_counts.get(inode, 0) - count
                if remaining > 0:
                    self._lookup_counts[inode] = remaining
                else:
                    self._lookup_counts.pop(inode, None)
            self._collect_retired_inodes()

    async def releasedir(self, fh: pyfuse3.FileHandleT) -> None:
        with self._tree_lock:
            remaining = self._directory_handles.get(fh, 0) - 1
            if remaining > 0:
                self._directory_handles[fh] = remaining
            else:
                self._directory_handles.pop(fh, None)
            self._collect_retired_inodes()

    async def readdir(
        self,
        fh: pyfuse3.FileHandleT,
        start_id: int,
        token: pyfuse3.ReaddirToken,
    ) -> None:
        """Read directory entries."""
        try:
            # Build directory listing under lock (no awaits inside)
            with self._tree_lock:
                node = self._inode_to_node.get(fh)
                parent_inode = (
                    node.parent.inode if node and node.parent else pyfuse3.ROOT_INODE
                )

                items = [(b".", pyfuse3.InodeT(fh)), (b"..", parent_inode)]

                if not isinstance(node, VFSDirectory):
                    raise pyfuse3.FUSEError(errno.ENOTDIR)
                for child_node in node.children.values():
                    items.append((child_node.name.encode("utf-8"), child_node.inode))

            # Send directory entries outside the lock — getattr acquires _tree_lock
            # briefly itself; holding it here across 500+ async checkpoints blocks
            # concurrent _sync_full and other VFS operations for seconds (BUG-1).
            for idx in range(start_id, len(items)):
                name_bytes, child_ino = items[idx]

                if child_ino:
                    try:
                        attrs = await self.getattr(child_ino)
                    except pyfuse3.FUSEError as err:
                        if err.errno == errno.ENOENT:
                            # Child entry was concurrently unlinked between snapshot and getattr.
                            # Skip this entry so the rest of the directory can still be read (BUG-POST-2).
                            continue
                        raise
                else:
                    attrs = pyfuse3.EntryAttributes()

                with self._tree_lock:
                    if (
                        name_bytes not in (b".", b"..")
                        and child_ino
                        and child_ino not in self._inode_to_node
                    ):
                        continue
                    if not pyfuse3.readdir_reply(
                        token, pyfuse3.FileNameT(name_bytes), attrs, idx + 1
                    ):
                        break
                    if name_bytes not in (b".", b".."):
                        self._lookup_counts[child_ino] = (
                            self._lookup_counts.get(child_ino, 0) + 1
                        )
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"readdir error for inode={fh}")
            raise pyfuse3.FUSEError(errno.EIO)

    # Cap dead-link redownload → open() retries. Without this, a replacement
    # inode that is also LinkUnavailable recurses until RecursionError and can
    # take down the FUSE session (seen when NXDOMAIN/ghost entries churn).
    _MAX_DEAD_LINK_OPEN_ATTEMPTS = 2
    _DEAD_LINK_LOG_COOLDOWN_S = 30.0
    _DEAD_LINK_WAIT_S = 15.0

    def _should_log_dead_link(self, filename: str) -> bool:
        """Rate-limit dead-link warnings (Plex opens the same file via many paths)."""
        now = time.monotonic()
        until = self._dead_link_log_until.get(filename, 0.0)
        if now < until:
            return False
        self._dead_link_log_until[filename] = now + self._DEAD_LINK_LOG_COOLDOWN_S
        return True

    def _try_begin_dead_link_recovery(self, filename: str) -> bool:
        """
        Single-flight dead-link wait per original_filename.

        Concurrent opens (duplicate library profiles + Plex retries) used to each
        block the FUSE loop for up to 30s and unmount the session.
        """
        now = time.monotonic()
        if filename in self._dead_link_recovery_inflight:
            return False
        # Brief cooldown after a failed wait so open storms don't immediately re-enter.
        if self._dead_link_recovery_cooldown_until.get(filename, 0.0) > now:
            return False
        self._dead_link_recovery_inflight.add(filename)
        return True

    def _end_dead_link_recovery(self, filename: str, *, failed: bool) -> None:
        self._dead_link_recovery_inflight.discard(filename)
        if failed:
            self._dead_link_recovery_cooldown_until[filename] = (
                time.monotonic() + self._DEAD_LINK_LOG_COOLDOWN_S
            )

    async def open(
        self,
        inode: pyfuse3.InodeT,
        flags: int,
        ctx: pyfuse3.RequestContext,
        *,
        _dead_link_attempts: int = 0,
    ) -> pyfuse3.FileInfo:
        """Open a file for reading."""

        try:
            with self._tree_lock:
                # Get node from tree and verify it's a file
                node = self._inode_to_node.get(inode)

                if node is None:
                    raise pyfuse3.FUSEError(errno.ENOENT)

                if not isinstance(node, VFSFile):
                    raise pyfuse3.FUSEError(errno.EISDIR)

                path = node.path
                entry_type = node.entry_type
                original_filename = node.original_filename

            # Only validate the CDN URL for media entries; subtitles are read directly from the database
            if entry_type == "media":
                try:
                    logger.trace(f"Validating CDN URL for {node.path}...")

                    validate_started = time.perf_counter()
                    validated_url = None
                    try:
                        # CDN validate does sync HTTP / DB work — keep it off the
                        # FUSE/trio loop (same pattern as _get_stream).
                        validated_url = await trio.to_thread.run_sync(
                            lambda: DebridCDNUrl.from_filename(
                                original_filename
                            ).validate()
                        )
                    finally:
                        validate_ms = (time.perf_counter() - validate_started) * 1000
                        logger.trace(
                            f"VFS.open CDN validate: path={node.path} "
                            f"ok={validated_url is not None} elapsed_ms={validate_ms:.1f}"
                        )

                    if validated_url is None:
                        logger.error(
                            f"Failed to validate CDN URL for {node.path}; no valid link available."
                        )
                        raise pyfuse3.FUSEError(errno.EIO)
                except DebridServiceLinkUnavailable:
                    if _dead_link_attempts >= self._MAX_DEAD_LINK_OPEN_ATTEMPTS:
                        logger.error(
                            f"Dead-link recovery exhausted for {node.path} after "
                            f"{_dead_link_attempts} open attempts; refusing further recursion"
                        )
                        raise pyfuse3.FUSEError(errno.EIO)

                    if not self._try_begin_dead_link_recovery(original_filename):
                        # Another open is already waiting / recently failed — ask the
                        # kernel/client to retry soon instead of hard EIO (Plex marks
                        # Video/Audio as None after analyze EIO).
                        raise pyfuse3.FUSEError(errno.EAGAIN)

                    if self._should_log_dead_link(original_filename):
                        logger.warning(
                            f"Dead link for {node.path}; attempting to download a "
                            f"working one (further opens for this file fail fast "
                            f"until recovery finishes)..."
                        )

                    new_nodes: list[VFSFile] = []
                    # Default False so trio.Cancelled clears inflight without cooldown;
                    # timeout / Exception set True to preserve storm protection.
                    recovery_failed = False
                    try:
                        original_inode = node.inode

                        with trio.fail_after(self._DEAD_LINK_WAIT_S):
                            while True:
                                new_nodes = [
                                    candidate
                                    for candidate in self._get_nodes_by_original_filename(
                                        original_filename
                                    )
                                    # _get_nodes_by_original_filename can yield multiple distinct
                                    # stream source nodes with the exact same original_filename but
                                    # uniquely identified by their inode.
                                    if candidate.inode != original_inode
                                ]

                                if new_nodes:
                                    logger.trace(
                                        f"Found new file for {original_filename}"
                                    )

                                    break

                                await trio.sleep(1)
                    except trio.TooSlowError:
                        recovery_failed = True
                        logger.error(
                            f"Timeout waiting for new link to become available for path={node.path}"
                        )

                        raise pyfuse3.FUSEError(errno.ENOENT) from None
                    except Exception:
                        recovery_failed = True
                        raise
                    else:
                        # Cleared before recursive open so the next attempt can wait again.
                        recovery_failed = not new_nodes
                    finally:
                        self._end_dead_link_recovery(
                            original_filename, failed=recovery_failed
                        )

                    if not new_nodes:
                        raise pyfuse3.FUSEError(errno.ENOENT)

                    logger.trace(f"Found new nodes after redownload: {new_nodes}")

                    inode = new_nodes[0].inode

                    return await self.open(
                        inode,
                        flags,
                        ctx,
                        _dead_link_attempts=_dead_link_attempts + 1,
                    )
                except pyfuse3.FUSEError:
                    raise
                except DebridServiceFairUsageLimitException as e:
                    # Rate-limit: Plex/clients retry open every ~2s during cooldown.
                    retry_after = getattr(e, "retry_after_seconds", None)
                    retry_after_s = (
                        float(retry_after)
                        if isinstance(retry_after, (int, float))
                        else 300.0
                    )
                    now = time.time()
                    if now >= getattr(self, "_fair_usage_open_log_until", 0.0):
                        self._fair_usage_open_log_until = now + max(
                            30.0, min(retry_after_s, 300.0)
                        )
                        logger.warning(
                            f"Fair usage limit reached for {node.path}; unable to "
                            f"validate CDN URL (retry after ~{retry_after_s:.0f}s). "
                            f"This is Real-Debrid account policy — wait out the "
                            f"cooldown; avoid simultaneous streams."
                        )
                    raise pyfuse3.FUSEError(errno.EIO)
                except RecursionError:
                    # logger.exception formats huge recursive stacks and can RecursionError again.
                    logger.error(
                        f"Recursion limit while validating CDN URL for {path}; "
                        f"aborting open"
                    )
                    raise pyfuse3.FUSEError(errno.EIO) from None
                except Exception as e:
                    logger.exception(f"Unexpected error whilst validating CDN URL: {e}")

                    raise pyfuse3.FUSEError(errno.EIO)

            logger.trace(f"open: path={path} inode={inode} fh_pending flags={flags}")

            # Only allow read access
            if flags & os.O_RDWR or flags & os.O_WRONLY:
                raise pyfuse3.FUSEError(errno.EACCES)

            # H-2: Assign the file handle number under _tree_lock so concurrent
            # open() coroutines cannot read the same counter value and produce
            # duplicate file handles that clobber each other's _file_handles entry.
            # SAFETY: No await inside this block — _tree_lock is a threading.RLock
            # which must not be held across a trio checkpoint.
            with self._tree_lock:
                fh = self._next_fh
                self._next_fh = pyfuse3.FileHandleT(self._next_fh + 1)
                self._file_handles[fh] = {
                    "inode": inode,  # Store inode to resolve node/metadata later
                    "path": path,  # Store path so release() can close the stream
                    # even if the VFS node has been deleted (sync/remove).
                    "last_read_end": 0,
                    "subtitle_content": None,
                    # PERF-3: Cached MediaStream pointer so read() bypasses
                    # _get_stream()'s dict lookup + is_killed check on every call.
                    # Cleared in release() and invalidated when is_killed fires.
                    "stream": None,
                }

            logger.trace(f"open: path={path} fh={fh}")

            return pyfuse3.FileInfo(fh=pyfuse3.FileHandleT(fh), keep_cache=True)
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"open error: inode={inode}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def read(self, fh: pyfuse3.FileHandleT, off: int, size: int) -> bytes:
        """
        Read data from file at offset.

        Streaming is on-demand via MediaStream:
        - Fixed-size chunk fetching (default ``chunk_size_mb`` = 1 MiB)
        - Read-type classification (header/footer scan, sequential, seek, body)
        - Disk/shm block cache with per-title shard locks + thread-offloaded I/O
        - Sequential playhead prefetch (``stream.prefetch_chunks``, default 12)

        Args:
            fh: File handle from open()
            off: Byte offset to start reading from
            size: Number of bytes to read

        Returns:
            Bytes read from file (may be less than size at EOF)
        """

        try:
            # PERF-2: Gate cache maintenance on a 30-second interval so we do NOT
            # spawn a nursery task on *every* read() call.
            # At 128 KiB FUSE blocks a 4K Remux stream triggers ~300 reads/second;
            # spawning a Trio task each time adds measurable task-scheduler overhead.
            # Cache.maybe_log_stats() is single-flight (it re-checks the 30s guard
            # internally), so we just mirror that guard here to skip the nursery
            # task entirely when nothing would happen anyway.
            try:
                cache = di[Cache]
                _now = time.time()
                should_run = (
                    cache.should_run_maintenance(_now)
                    if callable(getattr(cache, "should_run_maintenance", None))
                    else (
                        _now
                        - max(
                            getattr(cache, "_last_log", 0.0),
                            getattr(cache, "_last_maintenance_attempt", 0.0),
                        )
                        >= 30
                    )
                )
                if should_run:
                    if self.mounted:
                        self.stream_nursery.start_soon(cache.maybe_log_stats)
                    else:
                        # Mount-free unit tests do not have a stream nursery.
                        await cache.maybe_log_stats()
            except Exception:
                pass

            handle_info = self._file_handles.get(fh)

            if not handle_info:
                raise pyfuse3.FUSEError(errno.EBADF)

            # Resolve node from inode to get current metadata
            inode = handle_info.get("inode")

            if not inode:
                raise pyfuse3.FUSEError(errno.EBADF)

            with self._tree_lock:
                node = self._inode_to_node.get(inode)

                if not node:
                    raise pyfuse3.FUSEError(errno.ENOENT)

                if not isinstance(node, VFSFile):
                    raise pyfuse3.FUSEError(errno.EISDIR)

                file_size = node.file_size
                path = node.path
                entry_type = node.entry_type
                original_filename = node.original_filename

            if size == 0:
                return b""

            # Check if this is a subtitle entry - if so, read from database instead of HTTP
            if entry_type == "subtitle":
                # Subtitles are stored in the database, not fetched via HTTP
                # Parse subtitle identifier from original_filename (resolved from node above)
                # Format: "subtitle:{parent_original_filename}:{language}"
                if not original_filename or not original_filename.startswith(
                    "subtitle:"
                ):
                    logger.error(f"Invalid subtitle identifier: {original_filename}")
                    raise pyfuse3.FUSEError(errno.ENOENT)

                suffix = original_filename.removeprefix("subtitle:")
                parent_original_filename, sep, language = suffix.rpartition(":")

                if not sep or not parent_original_filename or not language:
                    logger.error(f"Malformed subtitle identifier: {original_filename}")
                    raise pyfuse3.FUSEError(errno.ENOENT)

                # Fetch subtitle content from database (subtitles are small, read once)
                subtitle_content = handle_info.get("subtitle_content")
                if subtitle_content is None:
                    subtitle_content = await trio.to_thread.run_sync(
                        lambda: self.vfs_db.get_subtitle_content(
                            parent_original_filename,
                            language,
                        )
                    )

                    if subtitle_content is None:
                        logger.error(
                            f"Subtitle content not found for {parent_original_filename} ({language})"
                        )

                        raise pyfuse3.FUSEError(errno.ENOENT)

                    # Cache on the open file handle to prevent querying the DB on every chunk read
                    # Note: There is no active invalidation. If the subtitle is updated externally
                    # while streaming, the stream will serve stale content until the file handle closes.
                    handle_info["subtitle_content"] = subtitle_content

                # Slice subtitle content inline — Python bytes slicing is GIL-held
                # pure Python; spawning a thread just adds overhead with no benefit.
                end_offset = min(off + size, len(subtitle_content))
                return subtitle_content[off:end_offset]

            # For media entries, continue with normal HTTP streaming logic

            # Fetch URL from database using original_filename from node
            if not original_filename:
                logger.error(f"No original_filename for {path}")
                raise pyfuse3.FUSEError(errno.ENOENT)

            # Calculate request range
            request_range = (off, min(off + size - 1, file_size - 1))

            request_start, request_end = request_range
            request_size = request_end - request_start + 1

            if request_end < request_start:
                return b""

            # PERF-3: Fast-path stream resolution from the file handle's cached pointer.
            # _get_stream() does a dict lookup + is_killed check on every call; at
            # 300 reads/second for 4K Remux that dict access serialises under Python's
            # GIL.  Storing the pointer on the handle avoids the lookup for the common
            # (sequential, non-killed) case.
            _cached_stream: MediaStream | None = handle_info.get("stream")  # type: ignore[assignment]
            if _cached_stream is not None and not (
                getattr(_cached_stream, "is_killed", None)
                and _cached_stream.is_killed.value
            ):
                stream = _cached_stream
            else:
                stream = await self._get_stream(
                    path=path,
                    fh=fh,
                    file_size=file_size,
                    original_filename=original_filename,
                )
                # Store back for subsequent reads on the same handle.
                handle_info["stream"] = stream

            try:
                return await stream.read(
                    request_start=request_start,
                    request_end=request_end,
                    request_size=request_size,
                )
            except* ChunksTooSlowException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.ETIMEDOUT) from e
            except* DebridServiceLinkUnavailable as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.ENOENT) from e
            except* DebridServiceUnableToConnectException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.EIO) from e
            except* DebridServiceFairUsageLimitException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                # H-3: Returning b"" here silently truncates playback (kernel
                # interprets empty bytes as EOF). EAGAIN tells the client to retry
                # after the cooldown, which is the correct POSIX semantic.
                raise pyfuse3.FUSEError(errno.EAGAIN) from e
            except* DebridServiceForbiddenException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.EACCES) from e
            except* DebridServiceRangeNotSatisfiableException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.EINVAL) from e
            except* DebridServiceRefusedRangeRequestException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.ERANGE) from e
            except* DebridServiceRateLimitedException as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.EAGAIN) from e
            except* (
                DebridServiceClosedConnectionException,
                MediaStreamKilledException,
            ) as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.ECONNABORTED) from e
            except* (
                DebridServiceException,
                MediaStreamDataException,
            ) as e:
                for exc in e.exceptions:
                    logger.error(
                        stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                    )

                raise pyfuse3.FUSEError(errno.EIO) from e
            except* Exception as e:
                for exc in e.exceptions:
                    if stream:
                        logger.error(
                            stream.build_log_message(f"{exc.__class__.__name__}: {exc}")
                        )
                    else:
                        logger.error(f"{exc.__class__.__name__}: {exc}")

                raise pyfuse3.FUSEError(errno.EIO)

        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"read error fh={fh} off={off} size={size}")

            raise pyfuse3.FUSEError(errno.EIO)

    async def release(self, fh: pyfuse3.FileHandleT) -> None:
        """Release/close a file handle."""

        try:
            with self._tree_lock:
                handle_info = self._file_handles.pop(fh, None)

            path = None

            if handle_info:
                # PERF-3: Clear the cached stream pointer before closing so there is
                # no dangling reference to a MediaStream that is about to be torn down.
                handle_info["stream"] = None

                # Prefer the path stored at open() time — this survives VFS node
                # deletion (sync/remove) so the stream is always closed correctly,
                # preventing permanent MediaStream leaks in _active_streams.
                path = handle_info.get("path")

                if not path:
                    # Fallback: resolve path from inode (older handles before this fix)
                    inode = handle_info.get("inode")

                    if inode:
                        with self._tree_lock:
                            node = self._inode_to_node.get(inode)

                            if node:
                                path = node.path

            streams_to_close: list[MediaStream] = []
            if path:
                stream_key = self._stream_key(path, fh)
                async with self._active_streams_lock:
                    active_stream = self._active_streams.pop(stream_key, None)
                    if active_stream is not None:
                        self._active_stream_count = len(self._active_streams)
                        streams_to_close.append(active_stream)

            if not streams_to_close:
                # Robust fallback: find any stream registered for this fh
                async with self._active_streams_lock:
                    for k, s in tuple(self._active_streams.items()):
                        s_fh = getattr(s, "fh", None)
                        if s_fh == fh or (s_fh is None and k.endswith(f":{fh}")):
                            self._active_streams.pop(k, None)
                            streams_to_close.append(s)
                    self._active_stream_count = len(self._active_streams)

            for active_stream in streams_to_close:
                await active_stream.close()
                try:
                    from program.services.streaming.telemetry import (
                        playback_telemetry_collector,
                    )

                    stream_path = getattr(active_stream, "path", path) or ""
                    playback_telemetry_collector.register_stream_complete(
                        stream_id=f"{stream_path}:{fh}",
                        title=Path(stream_path).name,
                    )
                except Exception:
                    pass

            with self._tree_lock:
                self._collect_retired_inodes()
            logger.trace(f"release: fh={fh} path={path}")
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"release error fh={fh}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def flush(self, fh: int) -> None:
        """Flush file data (no-op for read-only filesystem)."""

    async def fsync(self, fh: int, datasync: bool) -> None:
        """Sync file data (no-op for read-only filesystem)."""

    async def access(
        self, inode: pyfuse3.InodeT, mode: int, ctx: pyfuse3.RequestContext
    ) -> bool:
        """Check file access permissions.
        Be permissive for write checks to avoid client false negatives; actual writes still fail with EROFS.
        """
        try:
            with self._tree_lock:
                # Check existence in tree (no database query needed!)
                node = self._inode_to_node.get(inode)
                if node is None:
                    raise pyfuse3.FUSEError(errno.ENOENT)

            return False
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"access error inode={inode} mode={mode}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def unlink(self, parent_inode: int, name: bytes, ctx: pyfuse3.RequestContext):
        """Remove a file."""
        try:
            # Deny user-initiated deletes; managed via provider interfaces only
            logger.debug(
                f"Denied unlink via FUSE: parent_inode={parent_inode}, name={name!r}"
            )
            raise pyfuse3.FUSEError(errno.EROFS)
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"unlink error: parent={parent_inode} name={name}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def rmdir(self, parent_inode: int, name: bytes, ctx: pyfuse3.RequestContext):
        """Remove a directory."""
        try:
            # Deny user-initiated directory deletes; managed via provider interfaces only
            logger.debug(
                f"Denied rmdir via FUSE: parent_inode={parent_inode}, name={name!r}"
            )
            raise pyfuse3.FUSEError(errno.EROFS)
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(f"rmdir error: parent={parent_inode} name={name}")
            raise pyfuse3.FUSEError(errno.EIO)

    async def rename(
        self,
        parent_inode_old: int,
        name_old: str,
        parent_inode_new: int,
        name_new: str,
        flags: int,
        ctx: pyfuse3.RequestContext,
    ):
        """Rename/move a file or directory."""
        try:
            # Allow only internal/provider-driven renames; deny user-initiated via FUSE
            logger.debug(
                f"Denied rename via FUSE: old_parent={parent_inode_old}, new_parent={parent_inode_new}, "
                f"name_old={name_old!r}, name_new={name_new!r}, flags={flags}"
            )
            raise pyfuse3.FUSEError(errno.EROFS)
        except pyfuse3.FUSEError:
            raise
        except Exception:
            logger.exception(
                f"rename error: old_parent={parent_inode_old} new_parent={parent_inode_new} name_old={name_old} name_new={name_new}"
            )
            raise pyfuse3.FUSEError(errno.EIO)

    async def _get_stream(
        self,
        path: str,
        fh: pyfuse3.FileHandleT,
        file_size: int,
        original_filename: str,
    ) -> MediaStream:
        """
        Get the file handle's stream. If no stream exists, initialise it.

        Args:
            path: The path to stream.
            fh: The file handle associated with the stream.
            file_size: The size of the file to stream.
            original_filename: The original filename in the backend.
        Returns:
            The MediaStream for the specified path and file handle.
        """

        stream_key = self._stream_key(path, fh)

        # C-1: Fast-path check without the lock to avoid serialising every read().
        # A second check inside the lock below guards against the TOCTOU window
        # where two concurrent read() coroutines both see stream_key absent and
        # both proceed to create a MediaStream, orphaning one connection.
        if stream_key in self._active_streams:
            stream = self._active_streams[stream_key]
            if not getattr(stream, "is_killed", None) or not stream.is_killed.value:
                return stream

        async with self._active_streams_lock:
            # Re-check inside the lock (double-checked locking).
            if stream_key in self._active_streams:
                stream = self._active_streams[stream_key]
                if not getattr(stream, "is_killed", None) or not stream.is_killed.value:
                    return stream
                self._active_streams.pop(stream_key, None)

            # Get provider info and URL from database
            entry_info = await trio.to_thread.run_sync(
                lambda: self.vfs_db.get_entry_by_original_filename(
                    original_filename=original_filename,
                )
            )

            if not entry_info or not entry_info.url or not entry_info.provider:
                raise pyfuse3.FUSEError(errno.ENOENT)

            raw_bitrate = getattr(entry_info, "bitrate", None)
            stream_bitrate = (
                raw_bitrate
                if isinstance(raw_bitrate, int)
                and not isinstance(raw_bitrate, bool)
                and raw_bitrate > 0
                else None
            )

            stream = MediaStream(
                fh=fh,
                file_size=file_size,
                path=path,
                original_filename=original_filename,
                provider=entry_info.provider,
                initial_url=entry_info.url,
                bitrate=stream_bitrate,
                nursery=self.stream_nursery,
                http_pool=self.http_pool,
                require_mount_http_pool=True,
            )
            self._active_streams[stream_key] = stream
            self._active_stream_count = len(self._active_streams)

            try:
                from program.services.streaming.telemetry import (
                    playback_telemetry_collector,
                )

                playback_telemetry_collector.register_stream_start(
                    stream_id=f"{path}:{fh}",
                    title=Path(path).name,
                    provider=entry_info.provider,
                    parallel_prefetch_workers=stream.parallel_prefetch_workers,
                    prefetch=getattr(stream, "adaptive_prefetch", None),
                )
            except Exception:
                pass

        return self._active_streams[stream_key]

    @property
    def active_stream_count(self) -> int:
        """Number of open MediaStream sessions (for Downloader backpressure)."""
        return self._active_stream_count

    def has_active_streams(self) -> bool:
        """True only when active sequential HTTP playback is in progress.

        A stream is counted as 'active playback' only when:
        1. Its body_read_count is 2 or more.
        2. A body_read occurred within the last 10 seconds (time.monotonic).

        This filters out:
        - Pure cache-hit reads (body_read_count stays 0).
        - Plex intro/credit detection: after a scan finishes its short burst of reads,
          its last_body_read_timestamp quickly exceeds 10s so downloads resume.
        - Paused or finished streams waiting for activity_timeout_seconds cleanup.
        """
        try:
            streams = list(self._active_streams.values())
        except RuntimeError:
            return False

        now = time.monotonic()
        return any(
            s.session_statistics.body_read_count >= 2
            and (now - s.session_statistics.last_body_read_timestamp <= 10.0)
            for s in streams
        )

    def has_open_media_handles(self) -> bool:
        """Check whether there are currently open file handles under VFS tree lock."""
        with self._tree_lock:
            return bool(self._file_handles)

    def get_media_handle_state(self) -> VfsMediaHandleState:
        """Snapshot open file handles under VFS tree lock for safe maintenance/tuning checks."""
        with self._tree_lock:
            open_paths = [
                h.get("path") or f"inode:{h.get('inode')}"
                for h in self._file_handles.values()
            ]
            return VfsMediaHandleState(
                has_open_handles=bool(self._file_handles),
                total_handles=len(self._file_handles),
                open_paths=open_paths,
            )
