from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import threading
import time
import uuid
from bisect import bisect_right, insort
from collections import OrderedDict
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal, NamedTuple, NotRequired, Required, TypedDict

import trio
from kink import di
from loguru import logger


class CacheSnapshot(TypedDict):
    hits: Required[int]
    misses: Required[int]
    bytes_from_cache: Required[int]
    bytes_written: Required[int]
    evictions: Required[int]
    total_bytes: NotRequired[int]
    entries: NotRequired[int]


class CacheIndexInconsistencyError(RuntimeError):
    """Raised when internal cache index encounters an inconsistent or missing entry during eviction."""


@dataclass
class CacheConfig:
    cache_dir: Path
    max_size_bytes: int = 10 * 1024 * 1024 * 1024  # 10 GiB
    ttl_seconds: int = 2 * 60 * 60  # 2 hours
    eviction: Literal["LRU", "TTL"] = "LRU"
    metrics_enabled: bool = True
    # Optional hot tier (typically tmpfs). When set, puts go hot-first and
    # LRU overflow is demoted to cache_dir (warm).
    hot_dir: Path | None = None
    hot_max_size_bytes: int = 0
    # Two-tier watermark reclaim settings. When None, auto-tunes:
    # 85.0/70.0 for standard production caches (>=50MB), 100.0/100.0 for micro-test caches (<50MB).
    hot_watermark_high_pct: float | None = None
    hot_watermark_low_pct: float | None = None
    warm_watermark_high_pct: float | None = None
    warm_watermark_low_pct: float | None = None
    warm_min_free_mb: int = 0

    @property
    def two_tier(self) -> bool:
        return self.hot_dir is not None and self.hot_max_size_bytes > 0


CACHE_META_SUFFIX = ".meta"


@dataclass(frozen=True)
class CacheEntry:
    key: str
    cache_key: str
    start: int
    size: int
    mtime: float
    tier: Literal["hot", "warm"] = "warm"

    @property
    def chunk_state(self) -> ChunkState:
        return ChunkState.HOT if self.tier == "hot" else ChunkState.WARM


class CachePutResult(str, Enum):
    """Result of attempting to admit a media chunk into cache."""

    STORED_HOT = "stored_hot"
    STORED_WARM = "stored_warm"
    SKIPPED_PREFETCH_PRESSURE = "skipped_prefetch_pressure"
    REFUSED_PHYSICAL_PRESSURE = "refused_physical_pressure"


class ChunkState(str, Enum):
    """Lifecycle state of a media chunk in cache."""

    HOT = "hot"  # In fast RAM/tmpfs tier
    WARM = "warm"  # In persistent disk tier
    EVICTED = "evicted"  # Removed from disk and index


@dataclass
class StreamLease:
    """Active playback lease protecting a chunk from eviction."""

    stream_id: str
    cache_key: str
    start: int
    size: int
    expires_at: float  # monotonic timestamp
    acquired_at: float
    last_touched_at: float


@dataclass(frozen=True)
class ChunkInfo:
    chunk_key: str
    chunk_ts: float
    chunk_tier: Literal["hot", "warm"]
    copy_start: int
    bytes_to_read: int
    chunk_end: int


class TimedSliceResult(NamedTuple):
    data: bytes
    sched_delay_s: float
    exec_s: float
    full_payload: bytes | None = None


@dataclass
class TierProbeTiming:
    tier: Literal["hot", "warm"]
    success: bool
    limiter_wait_s: float = 0.0
    sched_delay_s: float = 0.0
    exec_s: float = 0.0
    elapsed_s: float = 0.0


@dataclass
class CacheReadSliceBreakdown:
    key_prefix: str = ""
    preferred_tier: Literal["hot", "warm"] = "warm"
    probes: list[TierProbeTiming] = field(
        default_factory=lambda: list[TierProbeTiming]()
    )
    limiter_wait_s: float = 0.0
    sched_delay_s: float = 0.0
    exec_s: float = 0.0
    total_slice_s: float = 0.0


@dataclass
class CacheReadLatencyBreakdown:
    key_prefix: str = ""
    range_bytes: int = 0
    stream_id_set: bool = False
    path: Literal["fast_single", "slow_stitched", "fallback_probe", "miss"] = "miss"
    hit: bool = False
    index_lock_wait_s: float = 0.0
    limiter_wait_s: float = 0.0
    worker_sched_delay_s: float = 0.0
    slice_exec_s: float = 0.0
    fallback_probe_s: float = 0.0
    lru_update_s: float = 0.0
    slices: list[CacheReadSliceBreakdown] = field(
        default_factory=lambda: list[CacheReadSliceBreakdown]()
    )
    total_get_s: float = 0.0


@dataclass
class CachePutLatencyBreakdown:
    key_prefix: str = ""
    need_bytes: int = 0
    target_tier: Literal["hot", "warm"] = "warm"
    result: CachePutResult = CachePutResult.REFUSED_PHYSICAL_PRESSURE
    stream_id_set: bool = False
    shard_lock_wait_s: float = 0.0
    existing_check_s: float = 0.0
    hot_reservation_s: float = 0.0
    hot_demotion_s: float = 0.0
    eviction_s: float = 0.0
    payload_write_s: float = 0.0
    meta_write_s: float = 0.0
    index_lock_wait_s: float = 0.0
    index_publish_s: float = 0.0
    lease_publish_s: float = 0.0
    total_put_s: float = 0.0


_read_timing: ContextVar[CacheReadLatencyBreakdown | None] = ContextVar(
    "cache_read_timing", default=None
)
_put_timing: ContextVar[CachePutLatencyBreakdown | None] = ContextVar(
    "cache_put_timing", default=None
)


class InstrumentedReadLimiter:
    """Wrapper around trio.CapacityLimiter preserving all limiter methods and tracking acquisition wait."""

    def __init__(self, capacity: int = 40) -> None:
        self._limiter = trio.CapacityLimiter(capacity)
        self._task_wait_times: dict[int, float] = {}
        self._lock = threading.Lock()

    @property
    def underlying_limiter(self) -> trio.CapacityLimiter:
        return self._limiter

    @property
    def total_tokens(self) -> int:
        return int(self._limiter.total_tokens)

    @total_tokens.setter
    def total_tokens(self, val: int) -> None:
        self._limiter.total_tokens = val

    @property
    def available_tokens(self) -> int:
        return int(self._limiter.available_tokens)

    @property
    def borrowed_tokens(self) -> int:
        return int(self._limiter.borrowed_tokens)

    def statistics(self) -> Any:
        return self._limiter.statistics()

    async def acquire_on_behalf_of(self, borrower: Any) -> None:
        t0 = time.perf_counter()
        await self._limiter.acquire_on_behalf_of(borrower)
        t_wait = max(0.0, time.perf_counter() - t0)
        with self._lock:
            self._task_wait_times[id(trio.lowlevel.current_task())] = t_wait

    def release_on_behalf_of(self, borrower: Any) -> None:
        self._limiter.release_on_behalf_of(borrower)

    def acquire_on_behalf_of_nowait(self, borrower: Any) -> None:
        self._limiter.acquire_on_behalf_of_nowait(borrower)

    async def acquire(self) -> None:
        await self._limiter.acquire()

    def release(self) -> None:
        self._limiter.release()

    def acquire_nowait(self) -> None:
        self._limiter.acquire_nowait()

    async def __aenter__(self) -> None:
        await self._limiter.__aenter__()

    async def __aexit__(self, *args: Any) -> None:
        await self._limiter.__aexit__(*args)

    def pop_borrower_wait(self, borrower_id: int) -> float:
        with self._lock:
            return self._task_wait_times.pop(borrower_id, 0.0)


class Metrics:
    def __init__(self, *, prom_enabled: bool = True) -> None:
        self.hits = 0
        self.misses = 0
        self.bytes_from_cache = 0
        self.bytes_written = 0
        self.evictions = 0
        self.prom_enabled = prom_enabled
        self.lock = threading.Lock()

    def snapshot(self) -> CacheSnapshot:
        with self.lock:
            return CacheSnapshot(
                hits=self.hits,
                misses=self.misses,
                bytes_from_cache=self.bytes_from_cache,
                bytes_written=self.bytes_written,
                evictions=self.evictions,
            )

    def record_hit(self, nbytes: int) -> None:
        with self.lock:
            self.hits += 1
            self.bytes_from_cache += nbytes
        if self.prom_enabled:
            from program.services.streaming import prom_cache_metrics as prom

            prom.record_hit(nbytes)
        else:
            try:
                from program.services.streaming.telemetry import (
                    playback_telemetry_collector,
                )

                playback_telemetry_collector.record_cache_hit(nbytes=nbytes)
            except Exception:
                pass

    def record_miss(self) -> None:
        with self.lock:
            self.misses += 1
        if self.prom_enabled:
            from program.services.streaming import prom_cache_metrics as prom

            prom.record_miss()
        else:
            try:
                from program.services.streaming.telemetry import (
                    playback_telemetry_collector,
                )

                playback_telemetry_collector.record_cache_miss()
            except Exception:
                pass

    def record_bytes_written(self, nbytes: int) -> None:
        with self.lock:
            self.bytes_written += nbytes
        if self.prom_enabled:
            from program.services.streaming import prom_cache_metrics as prom

            prom.record_bytes_written(nbytes)

    def record_evictions(self, count: int = 1) -> None:
        if count <= 0:
            return
        with self.lock:
            self.evictions += count
        if self.prom_enabled:
            from program.services.streaming import prom_cache_metrics as prom

            prom.record_evictions(count)


class Cache:
    """
    Simple file-based block cache on disk with cross-chunk boundary support.
    We maintain a small in-memory LRU index for eviction decisions.

    Concurrency model (multi-title playback):
    - Brief global index lock for ``_index`` / ``_by_path`` / ``_total_bytes`` only.
    - Per-``cache_key`` shard locks serialize writers (``put``) for the same title.
    - ``get`` never holds a shard across disk I/O so duplicate-path opens overlap.
    - Disk I/O runs in ``trio.to_thread`` so the FUSE/trio loop is never blocked
      on ``open``/``read``/``write`` (critical with disk-backed ``cache_dir``).
    """

    _SHARD_COUNT = 32
    _HOT_RESERVATION_TIMEOUT_SECONDS = 5.0

    def __init__(self, cfg: CacheConfig) -> None:
        self.cfg = cfg
        self._index = OrderedDict[str, CacheEntry]()
        self._by_path: dict[str, list[int]] = {}
        self._total_bytes = 0
        self._hot_bytes = 0
        # Brief global lock for index / eviction accounting only — never across I/O.
        self._index_lock = trio.Lock()
        # Thread lock for synchronizing _index/_by_path with sync has() callers.
        self._thread_lock = threading.Lock()
        # Per-cache_key shards so concurrent titles do not wait on each other.
        self._shard_locks = [trio.Lock() for _ in range(self._SHARD_COUNT)]
        # Hybrid-cache capacity decisions are serialized, but payload writes are
        # not. Pending reservations keep concurrent titles within the hot budget.
        self._hot_write_lock = trio.Lock()
        self._hot_demotion_lock = trio.Lock()
        self._hot_reserved_bytes = 0
        self._hot_capacity_changed = trio.Event()
        self._hot_demotion_in_progress = False
        self._ensured_dirs: set[Path] = set()
        self._metrics = Metrics(prom_enabled=cfg.metrics_enabled)
        self._last_log = 0.0  # Initialize last log timestamp
        self._last_maintenance_attempt = 0.0  # Rate-limits both ok and failed trims
        # FUSE reads may arrive concurrently at the 30-second maintenance
        # boundary. Only one may trim and collect metrics; the rest must keep
        # serving reads rather than queueing behind eviction I/O.
        self._metrics_maintenance_lock = trio.Lock()

        # Dedicated read thread limiter so FUSE cache hits never queue behind
        # background chunk writes, demotions, or maintenance disk operations.
        self._read_limiter = InstrumentedReadLimiter(40)

        # Telemetry & slow-path hooks
        self._on_read_latency: Callable[[CacheReadLatencyBreakdown], None] | None = None
        self._on_put_latency: Callable[[CachePutLatencyBreakdown], None] | None = None
        self._slow_read_threshold_s: float = 0.05  # 50ms
        self._slow_get_threshold_s: float = 0.10  # 100ms
        self._slow_put_threshold_s: float = 0.10  # 100ms
        self._latency_sample_rate: float = 0.05  # 5% sample rate

        # Active Playback Protection:
        # key (composite chunk_key e.g. "hash_start") -> dict[stream_id, StreamLease]
        self._leases_by_key: dict[str, dict[str, StreamLease]] = {}
        # stream_id -> dict[key, StreamLease]
        self._leases_by_stream: dict[str, dict[str, StreamLease]] = {}
        # key -> active reader refcount (incremented in reading_chunk context manager)
        self._active_readers: dict[str, int] = {}
        # Count of refused evictions when all candidates are protected
        self.eviction_refusals: int = 0

        # FIX-3: TTL cache for shutil.disk_usage() inside _evict_lru.
        # Under heavy disk I/O wait, statfs(2) can stall for tens/hundreds of ms;
        # checking once every 5s off the event loop and outside _index_lock keeps
        # the min-free guard effective without starving concurrent FUSE/stream tasks.
        self._disk_usage_cache: tuple[float, int] = (0.0, 0)  # (timestamp, free_bytes)
        self._DISK_USAGE_TTL_SECONDS: float = 5.0
        self._disk_usage_lock = trio.Lock()

        # In-memory chunk payload cache (MRU/LRU of recently accessed chunk bytes).
        # Eliminates redundant disk I/O and threadpool hops when FUSE slices a chunk into 128 KiB blocks.
        self._memory_chunks = OrderedDict[str, bytes]()
        self._memory_chunks_max_bytes: int = 256 * 1024 * 1024  # 256 MiB RAM ceiling
        self._memory_chunks_bytes: int = 0

        try:
            os.makedirs(self.cfg.cache_dir, exist_ok=True)
        except Exception as e:
            # Do not raise here; CacheManager may have attempted to validate and fall back.
            logger.warning(
                f"Disk cache directory init warning for {self.cfg.cache_dir}: {e}"
            )

        if self.cfg.two_tier and self.cfg.hot_dir is not None:
            try:
                os.makedirs(self.cfg.hot_dir, exist_ok=True)
            except Exception as e:
                logger.warning(
                    f"Hot cache directory init warning for {self.cfg.hot_dir}: {e}"
                )

        try:
            self._sync_initial_scan()
        except Exception as e:
            logger.debug(f"Disk cache initial scan skipped: {e}")

    def _shard_bucket(self, key: str) -> int:
        # Stable across process lifetime; collisions only map unrelated keys together.
        return int(hashlib.sha1(key.encode()).hexdigest(), 16) % self._SHARD_COUNT

    def _shard_for(self, cache_key: str) -> trio.Lock:
        return self._shard_locks[self._shard_bucket(cache_key)]

    @asynccontextmanager
    async def _shard(self, key: str) -> AsyncGenerator[None, None]:
        """Serialize writes for one chunk key so distinct offsets overlap."""
        async with self._shard_for(key):
            yield

    @asynccontextmanager
    async def locks(self) -> AsyncGenerator[None, None]:
        """Async index lock for LRU mutations. Never hold across disk I/O.

        _thread_lock is decoupled: sync callers (has, sync_size_snapshot) use it
        directly without blocking on this trio lock. Index writes (put, _initial_scan)
        acquire _thread_lock explicitly inside this context.
        """

        async with self._index_lock:
            yield

    def _probe_candidate_sync(
        self,
        cache_key: str,
        candidate_starts: list[int],
        start: int,
        end: int,
    ) -> tuple[bytes, Literal["hot", "warm"], str, int] | None:
        """Synchronously check candidate chunk files on disk in a single thread execution

        to eliminate threadpool starvation storms (avoiding up to 16 separate run_sync dispatches).
        """
        tiers: tuple[Literal["hot", "warm"], ...] = (
            ("hot", "warm") if self.cfg.two_tier else ("warm",)
        )
        for cand_start in candidate_starts:
            cand_k = self._key(cache_key, cand_start)
            for probe_tier in tiers:
                fp = self._file_for(cand_k, tier=probe_tier)
                try:
                    if not fp.is_file():
                        continue
                except OSError:
                    continue

                # Verify metadata sidecar if present
                meta = self._read_metadata(cand_k, tier=probe_tier)
                if meta is not None:
                    meta_ck, meta_start = meta
                    if meta_ck != cache_key or meta_start != cand_start:
                        continue

                cand_data = self._read_file_all(fp)
                if cand_data is not None:
                    cand_end = cand_start + len(cand_data) - 1
                    if cand_start <= start and cand_end >= end:
                        return cand_data, probe_tier, cand_k, cand_start
        return None

    def _get_memory_slice(self, key: str, offset: int, size: int) -> bytes | None:
        """Fetch slice directly from RAM if chunk payload is in the in-memory cache."""
        with self._thread_lock:
            data = self._memory_chunks.get(key)
            if data is not None:
                self._memory_chunks.move_to_end(key)
                if len(data) >= offset + size:
                    return data[offset : offset + size]
                entry = self._index.get(key)
                if entry is not None and len(data) >= entry.size:
                    if len(data) > offset:
                        return data[offset:]
                    return b""
        return None

    def _store_memory_chunk_locked(self, key: str, data: bytes) -> None:
        """Store chunk payload in RAM cache. Must be called under self._thread_lock."""
        if not data:
            return
        existing = self._memory_chunks.get(key)
        if existing is not None:
            if len(existing) > len(data):
                # Do not replace a larger/complete payload with a smaller partial payload
                return
            self._memory_chunks.pop(key, None)
            self._memory_chunks_bytes -= len(existing)
        self._memory_chunks[key] = data
        self._memory_chunks_bytes += len(data)
        while (
            self._memory_chunks_bytes > self._memory_chunks_max_bytes
            and len(self._memory_chunks) > 1
        ):
            _, evicted = self._memory_chunks.popitem(last=False)
            self._memory_chunks_bytes -= len(evicted)

    def _store_memory_chunk(self, key: str, data: bytes) -> None:
        """Store chunk payload in the bounded in-memory MRU/LRU cache (256 MiB cap)."""
        with self._thread_lock:
            self._store_memory_chunk_locked(key, data)

    def _evict_memory_chunk_locked(self, key: str) -> None:
        """Evict a chunk from RAM cache. Must be called under self._thread_lock."""
        existing = self._memory_chunks.pop(key, None)
        if existing is not None:
            self._memory_chunks_bytes -= len(existing)

    def _evict_memory_chunk(self, key: str) -> None:
        """Evict a chunk from RAM cache."""
        with self._thread_lock:
            self._evict_memory_chunk_locked(key)

    @staticmethod
    def _read_file_slice(path: Path, offset: int, size: int) -> bytes:
        with path.open("rb") as f:
            f.seek(offset)
            return f.read(size)

    def _read_file_slice_timed(
        self, path: Path, offset: int, size: int, sched_time: float
    ) -> TimedSliceResult:
        t_enter = time.perf_counter()
        sched_delay = max(0.0, t_enter - sched_time)
        full_payload: bytes | None = None
        try:
            # Read full chunk file if <= 16 MiB to accelerate subsequent FUSE slice reads from RAM
            try:
                with path.open("rb") as f:
                    content = f.read()
                if len(content) >= offset + size:
                    data = content[offset : offset + size]
                    full_payload = content
                elif len(content) > offset:
                    data = content[offset:]
                else:
                    data = b""
            except OSError:
                data = self._read_file_slice(path, offset, size)
        except (FileNotFoundError, OSError):
            data = b""
        t_exit = time.perf_counter()
        return TimedSliceResult(
            data=data,
            sched_delay_s=sched_delay,
            exec_s=max(0.0, t_exit - t_enter),
            full_payload=full_payload,
        )

    @staticmethod
    def _read_file_all(path: Path) -> bytes | None:
        try:
            with path.open("rb") as f:
                return f.read()
        except OSError:
            return None

    @staticmethod
    def _file_has_size(path: Path, expected_size: int) -> bool:
        try:
            return path.stat().st_size >= expected_size
        except OSError:
            return False

    @staticmethod
    def _write_file_bytes(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("wb") as f:
                f.write(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _write_chunk_and_metadata(
        self,
        path: Path,
        data: bytes,
        key: str,
        cache_key: str,
        start: int,
        tier: Literal["hot", "warm"],
    ) -> tuple[float, float]:
        """Persist payload bytes and metadata sidecar in one worker thread hop."""
        payload_started = time.perf_counter()
        self._write_file_bytes(path, data)
        payload_s = time.perf_counter() - payload_started
        meta_started = time.perf_counter()
        self._write_metadata(key, cache_key, start, tier=tier)
        meta_s = time.perf_counter() - meta_started
        return payload_s, meta_s

    @staticmethod
    def _is_cache_payload_file(root: Path, path: Path) -> bool:
        """Only identify payloads written in Riven's SHA-1 fanout layout."""
        key = path.name
        return (
            len(key) == 40
            and all(character in "0123456789abcdef" for character in key)
            and path.parent == root / key[:2]
        )

    def _sync_initial_scan(self) -> None:
        # Build index from on-disk files, ordered by mtime ascending for LRU correctness
        entries: list[CacheEntry] = []

        roots: list[tuple[Path, Literal["hot", "warm"]]] = [
            (self.cfg.cache_dir, "warm"),
        ]
        if self.cfg.two_tier and self.cfg.hot_dir is not None:
            roots.insert(0, (self.cfg.hot_dir, "hot"))

        try:
            for root, tier in roots:
                try:
                    if not root.exists():
                        continue
                    for sub in root.iterdir():
                        try:
                            if sub.is_dir():
                                for fp in sub.iterdir():
                                    try:
                                        if (
                                            not fp.is_file()
                                            or fp.suffix == CACHE_META_SUFFIX
                                        ):
                                            continue

                                        if not self._is_cache_payload_file(root, fp):
                                            continue

                                        key = fp.name
                                        st = fp.stat()
                                        metadata = self._read_metadata(key, tier=tier)

                                        if metadata:
                                            cache_key, start = metadata
                                            entries.append(
                                                CacheEntry(
                                                    key=key,
                                                    cache_key=cache_key,
                                                    start=start,
                                                    size=int(st.st_size),
                                                    mtime=float(st.st_mtime),
                                                    tier=tier,
                                                )
                                            )
                                        else:
                                            logger.warning(
                                                f"Removing orphaned cache file without metadata: {fp}"
                                            )
                                            try:
                                                fp.unlink()
                                                self._remove_metadata(key, tier=tier)
                                            except Exception as e:
                                                logger.warning(
                                                    f"Failed to remove orphaned cache file {fp}: {e}"
                                                )
                                    except Exception:
                                        continue
                            elif (
                                sub.is_file()
                                and sub.suffix != CACHE_META_SUFFIX
                                and self._is_cache_payload_file(root, sub)
                            ):
                                key = sub.name
                                st = sub.stat()
                                metadata = self._read_metadata(key, tier=tier)
                                if metadata:
                                    cache_key, start = metadata
                                    entries.append(
                                        CacheEntry(
                                            key=key,
                                            cache_key=cache_key,
                                            start=start,
                                            size=int(st.st_size),
                                            mtime=float(st.st_mtime),
                                            tier=tier,
                                        )
                                    )
                                else:
                                    logger.warning(
                                        f"Removing orphaned cache file without metadata: {sub}"
                                    )
                                    try:
                                        sub.unlink()
                                        self._remove_metadata(key, tier=tier)
                                    except Exception as e:
                                        logger.warning(
                                            f"Failed to remove orphaned cache file {sub}: {e}"
                                        )
                        except Exception:
                            continue
                except Exception:
                    continue
        finally:
            entries.sort(key=lambda t: t.mtime)  # by mtime asc

            with self._thread_lock:
                self._index.clear()
                self._by_path.clear()
                self._total_bytes = 0
                self._hot_bytes = 0

                for cache_entry in entries:
                    # Prefer hot if the same key appears in both (shouldn't normally)
                    existing = self._index.get(cache_entry.key)
                    if (
                        existing
                        and existing.tier == "hot"
                        and cache_entry.tier == "warm"
                    ):
                        continue
                    if existing:
                        self._total_bytes -= existing.size
                        if existing.tier == "hot":
                            self._hot_bytes -= existing.size

                    self._index[cache_entry.key] = cache_entry
                    self._total_bytes += cache_entry.size
                    if cache_entry.tier == "hot":
                        self._hot_bytes += cache_entry.size

                    lst = self._by_path.setdefault(cache_entry.cache_key, [])
                    if cache_entry.start not in lst:
                        insort(lst, cache_entry.start)

    async def _initialize(self) -> None:
        try:
            await self._initial_scan()
        except Exception as e:
            logger.debug(f"Disk cache initial scan skipped: {e}")

    async def _initial_scan(self) -> None:
        async with self.locks():
            self._sync_initial_scan()
        try:
            await self.trim()
        except Exception:
            pass

    def _key(self, path: str, start: int) -> str:
        h = hashlib.sha1(f"{path}|{start}".encode()).hexdigest()
        return h

    def _file_for(self, key: str, *, tier: Literal["hot", "warm"] = "warm") -> Path:
        """Return cache file path without creating directories.

        Read paths (``get`` / ``has``) must not mkdir under the global lock —
        fanout dirs are created only on write via ``_ensure_parent``.
        """
        sub = key[:2]
        if tier == "hot" and self.cfg.hot_dir is not None:
            return self.cfg.hot_dir / sub / key
        return self.cfg.cache_dir / sub / key

    def _tier_probe_order(
        self, preferred: Literal["hot", "warm"]
    ) -> tuple[Literal["hot", "warm"], ...]:
        """Probe both tiers during a hot/warm handoff, retrying the preferred tier."""
        if not self.cfg.two_tier:
            return (preferred,)
        alternate: Literal["hot", "warm"] = "warm" if preferred == "hot" else "hot"
        return (preferred, alternate, preferred)

    async def _read_slice_from_tiers(
        self,
        key: str,
        *,
        preferred: Literal["hot", "warm"],
        offset: int,
        size: int,
        slice_breakdown: CacheReadSliceBreakdown | None = None,
    ) -> bytes:
        """Read a complete slice while an entry may be moving between tiers."""
        t_slice_start = time.perf_counter()
        read_breakdown = _read_timing.get()
        if slice_breakdown is None and read_breakdown is not None:
            slice_breakdown = CacheReadSliceBreakdown()
            read_breakdown.slices.append(slice_breakdown)
        if slice_breakdown is not None:
            slice_breakdown.key_prefix = key[:8]
            slice_breakdown.preferred_tier = preferred

        # Fast path: check in-memory chunk slice first (0ms disk I/O, zero threadpool wait)
        mem_slice = self._get_memory_slice(key, offset, size)
        if mem_slice is not None:
            if slice_breakdown is not None:
                probe_timing = TierProbeTiming(tier=preferred, success=True)
                probe_timing.elapsed_s = max(0.0, time.perf_counter() - t_slice_start)
                slice_breakdown.probes.append(probe_timing)
                slice_breakdown.total_slice_s = probe_timing.elapsed_s
            return mem_slice

        for tier in self._tier_probe_order(preferred):
            t_probe_start = time.perf_counter()
            probe_timing = TierProbeTiming(tier=tier, success=False)
            t_sched = time.perf_counter()
            limiter_wait = 0.0
            borrower_obj = trio.lowlevel.current_task()
            borrower_id = id(borrower_obj)
            try:
                timed_res: TimedSliceResult = await trio.to_thread.run_sync(
                    self._read_file_slice_timed,
                    self._file_for(key, tier=tier),
                    offset,
                    size,
                    t_sched,
                    limiter=self._read_limiter,  # type: ignore[arg-type]
                )
                limiter_wait = self._read_limiter.pop_borrower_wait(borrower_id)
                data = timed_res.data
                if timed_res.full_payload is not None:
                    self._store_memory_chunk(key, timed_res.full_payload)
                probe_timing.limiter_wait_s = limiter_wait
                probe_timing.sched_delay_s = max(
                    0.0, timed_res.sched_delay_s - limiter_wait
                )
                probe_timing.exec_s = timed_res.exec_s
            except FileNotFoundError:
                limiter_wait = self._read_limiter.pop_borrower_wait(borrower_id)
                probe_timing.limiter_wait_s = limiter_wait
                probe_timing.elapsed_s = max(0.0, time.perf_counter() - t_probe_start)
                if slice_breakdown is not None:
                    slice_breakdown.probes.append(probe_timing)
                continue
            except BaseException:
                self._read_limiter.pop_borrower_wait(borrower_id)
                raise

            probe_timing.elapsed_s = max(0.0, time.perf_counter() - t_probe_start)
            if len(data) == size:
                probe_timing.success = True
                if slice_breakdown is not None:
                    slice_breakdown.probes.append(probe_timing)
                    slice_breakdown.limiter_wait_s = sum(
                        p.limiter_wait_s for p in slice_breakdown.probes
                    )
                    slice_breakdown.sched_delay_s = sum(
                        p.sched_delay_s for p in slice_breakdown.probes
                    )
                    slice_breakdown.exec_s = sum(
                        p.exec_s for p in slice_breakdown.probes
                    )
                    slice_breakdown.total_slice_s = max(
                        0.0, time.perf_counter() - t_slice_start
                    )
                return data
            elif slice_breakdown is not None:
                slice_breakdown.probes.append(probe_timing)

        if slice_breakdown is not None:
            slice_breakdown.limiter_wait_s = sum(
                p.limiter_wait_s for p in slice_breakdown.probes
            )
            slice_breakdown.sched_delay_s = sum(
                p.sched_delay_s for p in slice_breakdown.probes
            )
            slice_breakdown.exec_s = sum(p.exec_s for p in slice_breakdown.probes)
            slice_breakdown.total_slice_s = max(
                0.0, time.perf_counter() - t_slice_start
            )
        return b""

    def _ensure_parent(self, path: Path) -> None:
        """Create the two-level fanout directory for a cache file (writes only)."""
        parent = path.parent
        with self._thread_lock:
            if parent in self._ensured_dirs:
                return
        parent.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            self._ensured_dirs.add(parent)

    def _metadata_file_for(
        self, key: str, *, tier: Literal["hot", "warm"] = "warm"
    ) -> Path:
        """Get the metadata sidecar file path for a cache entry."""

        return self._file_for(key, tier=tier).with_suffix(CACHE_META_SUFFIX)

    def _write_metadata(
        self,
        key: str,
        cache_key: str,
        start: int,
        *,
        tier: Literal["hot", "warm"] = "warm",
    ) -> None:
        """Write metadata for a cache entry to a sidecar file."""

        metadata = {"cache_key": cache_key, "start": start}

        try:
            meta_path = self._metadata_file_for(key, tier=tier)
            self._ensure_parent(meta_path)
            try:
                with meta_path.open("w") as f:
                    f.write(json.dumps(metadata))
            except FileNotFoundError:
                with self._thread_lock:
                    self._ensured_dirs.discard(meta_path.parent)
                self._ensure_parent(meta_path)
                with meta_path.open("w") as f:
                    f.write(json.dumps(metadata))
        except Exception as e:
            logger.warning(f"Failed to write cache metadata for {key}: {e}")

    def _read_metadata(
        self, key: str, *, tier: Literal["hot", "warm"] = "warm"
    ) -> tuple[str, int] | None:
        """Read metadata for a cache entry from its sidecar file."""

        metadata_file = self._metadata_file_for(key, tier=tier)

        if not metadata_file.exists():
            return None

        try:
            with metadata_file.open("r") as f:
                metadata = json.load(f)
                return metadata["cache_key"], metadata["start"]
        except Exception as e:
            logger.warning(f"Failed to read cache metadata for {key}: {e}")
            return None

    def _remove_metadata(
        self, key: str, *, tier: Literal["hot", "warm"] = "warm"
    ) -> None:
        """Remove metadata file for a cache entry."""

        try:
            metadata_file = self._metadata_file_for(key, tier=tier)

            if metadata_file.exists():
                metadata_file.unlink()
        except Exception as e:
            logger.warning(f"Failed to remove cache metadata for {key}: {e}")

    def _unlink_cache_files(
        self,
        keys: list[str],
        *,
        tiers: dict[str, Literal["hot", "warm"]] | None = None,
    ) -> None:
        """Delete cache payload + metadata files outside the index lock."""
        for k in keys:
            with self._thread_lock:
                if k in self._index:
                    # Key was re-admitted / re-written concurrently; do not unlink new file!
                    continue
                self._evict_memory_chunk_locked(k)
            tier = (tiers or {}).get(k, "warm")
            fp = self._file_for(k, tier=tier)
            try:
                if fp.exists():
                    fp.unlink()
            except Exception:
                pass
            self._remove_metadata(k, tier=tier)

    def _stage_demote_hot_to_warm_temp(
        self, key: str
    ) -> tuple[Path | None, Path | None]:
        """Copy payload and metadata from hot tier to warm temporary files without touching hot tier."""
        hot_fp = self._file_for(key, tier="hot")
        warm_fp = self._file_for(key, tier="warm")
        hot_meta = self._metadata_file_for(key, tier="hot")
        warm_meta = self._metadata_file_for(key, tier="warm")

        staged_payload: Path | None = None
        staged_meta: Path | None = None

        try:
            # A missing source must abort demotion, not commit an empty destination.
            warm_fp.parent.mkdir(parents=True, exist_ok=True)
            staged_payload = warm_fp.with_suffix(
                warm_fp.suffix + f".demote.{uuid.uuid4().hex}.tmp"
            )
            shutil.copyfile(hot_fp, staged_payload)

            if hot_meta.exists():
                warm_meta.parent.mkdir(parents=True, exist_ok=True)
                staged_meta = warm_meta.with_suffix(
                    warm_meta.suffix + f".demote.{uuid.uuid4().hex}.tmp"
                )
                shutil.copyfile(hot_meta, staged_meta)
        except BaseException:
            # Record paths before copying so partially written files are removed.
            self._cleanup_staged_demotion(staged_payload, staged_meta)
            raise

        return staged_payload, staged_meta

    def _place_staged_demotion(
        self,
        key: str,
        staged_payload: Path | None,
        staged_meta: Path | None,
    ) -> bool:
        """Replace staged warm temps into final warm paths.

        Returns True only when the warm payload is verifiably in place.
        Does NOT touch hot files — call _remove_hot_after_demotion() separately
        after the index has been updated to point at warm.

        Invariant: if this returns False the hot file is still the sole
        authoritative copy and the index must NOT be updated.
        """
        warm_fp = self._file_for(key, tier="warm")
        warm_meta = self._metadata_file_for(key, tier="warm")

        if staged_payload is None or not staged_payload.exists():
            # Nothing to place — staged copy was never created or was cleaned up.
            return False

        os.replace(staged_payload, warm_fp)

        # Verify the warm payload is readable and has non-zero size.
        try:
            if not warm_fp.exists() or warm_fp.stat().st_size == 0:
                return False
        except OSError:
            return False

        if staged_meta is not None and staged_meta.exists():
            os.replace(staged_meta, warm_meta)

        return True

    def _remove_hot_after_demotion(self, key: str) -> None:
        """Unlink the obsolete hot payload and metadata after warm is authoritative.

        A failure here leaves a stale hot duplicate on disk but does NOT
        compromise correctness — the index already points at warm.
        """
        hot_fp = self._file_for(key, tier="hot")
        hot_meta = self._metadata_file_for(key, tier="hot")
        hot_fp.unlink(missing_ok=True)
        hot_meta.unlink(missing_ok=True)

    def _commit_staged_demotion(
        self,
        key: str,
        staged_payload: Path | None,
        staged_meta: Path | None,
    ) -> None:
        """Legacy single-call helper kept for callers that do not need split phases.

        Prefer _place_staged_demotion + index update + _remove_hot_after_demotion
        for atomic publication ordering.
        """
        if self._place_staged_demotion(key, staged_payload, staged_meta):
            self._remove_hot_after_demotion(key)

    @staticmethod
    def _cleanup_staged_demotion(
        staged_payload: Path | None,
        staged_meta: Path | None,
    ) -> None:
        """Discard temporary staged files if demotion was aborted or invalidated."""
        if staged_payload is not None:
            staged_payload.unlink(missing_ok=True)
        if staged_meta is not None:
            staged_meta.unlink(missing_ok=True)

    @contextmanager
    def reading_chunk(self, chunk_key: str):
        """Context manager tracking active readers to prevent eviction races."""
        with self._thread_lock:
            self._active_readers[chunk_key] = self._active_readers.get(chunk_key, 0) + 1
        try:
            yield
        finally:
            with self._thread_lock:
                cnt = self._active_readers.get(chunk_key, 1) - 1
                if cnt <= 0:
                    self._active_readers.pop(chunk_key, None)
                else:
                    self._active_readers[chunk_key] = cnt

    def _is_entry_protected(self, key: str, entry: CacheEntry | None = None) -> bool:
        """Check if cache entry is protected by active readers or valid stream leases.

        Must be called while holding self._thread_lock.
        """
        if self._active_readers.get(key, 0) > 0:
            return True

        leases = self._leases_by_key.get(key)
        if not leases:
            return False

        now = time.monotonic()
        active = False
        expired_streams: list[str] = []
        for stream_id, lease in leases.items():
            if lease.expires_at > now:
                active = True
            else:
                expired_streams.append(stream_id)

        # Cleanup expired leases
        for stream_id in expired_streams:
            leases.pop(stream_id, None)
            if stream_id in self._leases_by_stream:
                self._leases_by_stream[stream_id].pop(key, None)
                if not self._leases_by_stream[stream_id]:
                    self._leases_by_stream.pop(stream_id, None)

        if not leases:
            self._leases_by_key.pop(key, None)

        return active

    def acquire_lease(
        self,
        *,
        stream_id: str,
        cache_key: str,
        start: int,
        size: int,
        lease_seconds: float = 60.0,
    ) -> StreamLease:
        """Acquire or renew an active playback lease on a chunk."""
        k = self._key(cache_key, start)
        now = time.monotonic()
        expires_at = now + lease_seconds

        with self._thread_lock:
            lease_dict = self._leases_by_key.setdefault(k, {})
            existing = lease_dict.get(stream_id)
            if existing:
                lease = StreamLease(
                    stream_id=stream_id,
                    cache_key=cache_key,
                    start=start,
                    size=size,
                    expires_at=expires_at,
                    acquired_at=existing.acquired_at,
                    last_touched_at=now,
                )
            else:
                lease = StreamLease(
                    stream_id=stream_id,
                    cache_key=cache_key,
                    start=start,
                    size=size,
                    expires_at=expires_at,
                    acquired_at=now,
                    last_touched_at=now,
                )

            lease_dict[stream_id] = lease
            stream_dict = self._leases_by_stream.setdefault(stream_id, {})
            stream_dict[k] = lease

            if k in self._index:
                self._index.move_to_end(k, last=True)

            return lease

    def release_lease(
        self,
        *,
        stream_id: str,
        cache_key: str,
        start: int,
    ) -> None:
        """Release an active playback lease on a chunk."""
        k = self._key(cache_key, start)
        with self._thread_lock:
            if k in self._leases_by_key:
                self._leases_by_key[k].pop(stream_id, None)
                if not self._leases_by_key[k]:
                    self._leases_by_key.pop(k, None)

            if stream_id in self._leases_by_stream:
                self._leases_by_stream[stream_id].pop(k, None)
                if not self._leases_by_stream[stream_id]:
                    self._leases_by_stream.pop(stream_id, None)

    def release_stream(self, stream_id: str) -> int:
        """Release all active leases held by stream_id. Returns count of released leases."""
        with self._thread_lock:
            leases = self._leases_by_stream.pop(stream_id, {})
            count = len(leases)
            for k in leases:
                if k in self._leases_by_key:
                    self._leases_by_key[k].pop(stream_id, None)
                    if not self._leases_by_key[k]:
                        self._leases_by_key.pop(k, None)
            return count

    def reconcile_stream_playhead(
        self,
        *,
        stream_id: str,
        cache_key: str,
        playhead_byte: int,
        lookback_bytes: int = 16 * 1024 * 1024,
        lookahead_bytes: int = 384 * 1024 * 1024,
        lease_seconds: float = 60.0,
        header_bytes: int = 0,
    ) -> int:
        """Protect chunks within [playhead - lookback, playhead + lookahead] for stream_id.

        If header_bytes > 0, cached container header chunks with start < header_bytes
        are also protected from eviction for the active stream.
        Releases obsolete leases for chunks outside this window.
        Returns count of protected chunks for this stream.
        """
        min_pos = max(0, playhead_byte - lookback_bytes)
        max_pos = playhead_byte + lookahead_bytes
        now = time.monotonic()

        with self._thread_lock:
            # 1. Release existing leases for this stream that are outside [min_pos, max_pos]
            # (preserving header chunks within [0, header_bytes) when header_bytes > 0)
            active_leases = self._leases_by_stream.get(stream_id, {})
            obsolete_keys = [
                k
                for k, lease in active_leases.items()
                if lease.cache_key == cache_key
                and (lease.start < min_pos or lease.start > max_pos)
                and (header_bytes <= 0 or lease.start >= header_bytes)
            ]
            for k in obsolete_keys:
                active_leases.pop(k, None)
                if k in self._leases_by_key:
                    self._leases_by_key[k].pop(stream_id, None)
                    if not self._leases_by_key[k]:
                        self._leases_by_key.pop(k, None)

            # 2. Acquire/renew leases for all chunks within the window for this cache_key
            cached_starts = self._by_path.get(cache_key, [])
            if not cached_starts:
                return len(self._leases_by_stream.get(stream_id, {}))

            def _lease_chunk(chunk_start: int) -> None:
                chunk_key = self._key(cache_key, chunk_start)
                entry = self._index.get(chunk_key)
                if not entry:
                    return
                lease = StreamLease(
                    stream_id=stream_id,
                    cache_key=cache_key,
                    start=chunk_start,
                    size=entry.size,
                    expires_at=now + lease_seconds,
                    acquired_at=now,
                    last_touched_at=now,
                )
                self._leases_by_key.setdefault(chunk_key, {})[stream_id] = lease
                self._leases_by_stream.setdefault(stream_id, {})[chunk_key] = lease
                self._index.move_to_end(chunk_key, last=True)

            # Protect container header chunks if configured
            if header_bytes > 0:
                header_end_idx = bisect_right(cached_starts, header_bytes - 1)
                for i in range(header_end_idx):
                    _lease_chunk(cached_starts[i])

            start_idx = bisect_right(cached_starts, min_pos) - 1
            start_idx = max(start_idx, 0)
            end_idx = bisect_right(cached_starts, max_pos)

            for i in range(start_idx, min(end_idx + 1, len(cached_starts))):
                chunk_start = cached_starts[i]
                chunk_key = self._key(cache_key, chunk_start)
                entry = self._index.get(chunk_key)
                if not entry:
                    continue
                chunk_end = chunk_start + entry.size - 1
                if chunk_end >= min_pos and chunk_start <= max_pos:
                    _lease_chunk(chunk_start)

            return len(self._leases_by_stream.get(stream_id, {}))

    def is_protected(self, cache_key: str, start: int) -> bool:
        """Inspect if a chunk at cache_key/start is currently protected."""
        k = self._key(cache_key, start)
        with self._thread_lock:
            return self._is_entry_protected(k)

    def is_chunk_lease_protected(self, cache_key: str, start: int) -> bool:
        """Alias for is_protected checking if chunk is lease or reader protected."""
        return self.is_protected(cache_key, start)

    @property
    def eviction_refusal_counter(self) -> int:
        """Alias for eviction_refusals counter."""
        return self.eviction_refusals

    @property
    def on_put_latency(self) -> Callable[[CachePutLatencyBreakdown], None] | None:
        """Callback invoked on cache put completion for latency telemetry."""
        return self._on_put_latency

    @on_put_latency.setter
    def on_put_latency(
        self, callback: Callable[[CachePutLatencyBreakdown], None] | None
    ) -> None:
        self._on_put_latency = callback

    def _protected_bytes_locked(self) -> int:
        """Compute total protected bytes while caller holds ``self._thread_lock``.

        Iterates only entries referenced by ``_active_readers`` or
        ``_leases_by_key`` (`O(|active_protected|)`) instead of scanning all
        entries in ``self._index``.
        """
        now = time.monotonic()
        protected = 0
        counted: set[str] = set()
        for k, readers in self._active_readers.items():
            if readers > 0:
                entry = self._index.get(k)
                if entry is not None:
                    protected += entry.size
                    counted.add(k)
        for k, leases in self._leases_by_key.items():
            if k in counted or not leases:
                continue
            if any(lease.expires_at > now for lease in leases.values()):
                entry = self._index.get(k)
                if entry is not None:
                    protected += entry.size
        return protected

    def protected_bytes(self) -> int:
        """Return total bytes of currently protected chunks."""
        with self._thread_lock:
            return self._protected_bytes_locked()

    def protected_usage_percentage(self) -> float:
        """Return percentage of total cache capacity currently protected by active playback (0.0 to 100.0)."""
        if self.cfg.max_size_bytes <= 0:
            return 0.0
        return (self.protected_bytes() / self.cfg.max_size_bytes) * 100.0

    def _effective_hot_watermarks(self) -> tuple[float, float]:
        """Compute effective (high, low) percentage watermarks for hot tier.

        Production defaults: 85 % high / 70 % low unless explicitly configured.
        """
        high = (
            self.cfg.hot_watermark_high_pct
            if self.cfg.hot_watermark_high_pct is not None
            else 85.0
        )
        low = (
            self.cfg.hot_watermark_low_pct
            if self.cfg.hot_watermark_low_pct is not None
            else 70.0
        )
        return high, low

    def _effective_warm_watermarks(self) -> tuple[float, float]:
        """Compute effective (high, low) percentage watermarks for warm tier.

        Production defaults: 85 % high / 70 % low unless explicitly configured.
        """
        high = (
            self.cfg.warm_watermark_high_pct
            if self.cfg.warm_watermark_high_pct is not None
            else 85.0
        )
        low = (
            self.cfg.warm_watermark_low_pct
            if self.cfg.warm_watermark_low_pct is not None
            else 70.0
        )
        return high, low

    def _unlink_tier_files_sync(self, key: str, tier: Literal["hot", "warm"]) -> None:
        """Delete payload and metadata files for a single cache tier (off-loop helper)."""
        try:
            self._file_for(key, tier=tier).unlink(missing_ok=True)
        except Exception:
            pass
        self._remove_metadata(key, tier=tier)

    async def _ensure_hot_capacity(
        self,
        need_bytes: int,
        put_breakdown: CachePutLatencyBreakdown | None = None,
        *,
        incremental: bool = True,
    ) -> None:
        """Demote LRU hot entries to warm until hot tier can accept need_bytes and respects watermarks."""
        if not self.cfg.two_tier:
            return

        hard_cap = self.cfg.hot_max_size_bytes
        hot_high_pct, hot_low_pct = self._effective_hot_watermarks()
        high_watermark_bytes = int(hard_cap * (hot_high_pct / 100.0))
        low_watermark_bytes = int(hard_cap * (hot_low_pct / 100.0))

        with self._thread_lock:
            projected_fast = self._hot_bytes + self._hot_reserved_bytes + need_bytes
            if projected_fast <= high_watermark_bytes and projected_fast <= hard_cap:
                return

        if need_bytes > 0 and self._hot_demotion_in_progress:
            return

        to_demote: list[CacheEntry] = []
        demoted_any = False
        t_demote_start = time.perf_counter()

        if need_bytes > 0:
            try:
                self._hot_demotion_lock.acquire_nowait()
            except trio.WouldBlock:
                return
        else:
            await self._hot_demotion_lock.acquire()
        try:
            if need_bytes > 0 and self._hot_demotion_in_progress:
                return
            self._hot_demotion_in_progress = True

            async with self.locks():
                projected = self._hot_bytes + self._hot_reserved_bytes + need_bytes

                target = 0
                if projected > high_watermark_bytes:
                    target = max(target, projected - low_watermark_bytes)
                if projected > hard_cap:
                    target = max(target, projected - hard_cap)

                if target <= 0:
                    return

                if incremental and hard_cap >= 50 * 1024 * 1024:
                    over_hard = max(0, projected - hard_cap)
                    if over_hard <= 16 * 1024 * 1024:
                        # Cap steady-state hot->warm demotion sweeps on large tmpfs caches
                        # so crossing the high watermark does not stall playback writers
                        # behind a multi-hundred-MB synchronous copy burst.
                        target = min(target, max(need_bytes, 16 * 1024 * 1024))

                with self._thread_lock:
                    # Conservative D80 playback lease protection:
                    # Never demote active readers.
                    # Do not demote chunks protected by active, valid playback leases under ordinary pressure.
                    # Only unleased / expired entries are eligible for hot-to-warm demotion.
                    for cache_entry in self._index.values():
                        if target <= 0:
                            break
                        if cache_entry.tier != "hot":
                            continue
                        if self._active_readers.get(cache_entry.key, 0) > 0:
                            continue
                        if self._is_entry_protected(cache_entry.key, cache_entry):
                            continue
                        to_demote.append(cache_entry)
                        target -= cache_entry.size

            if not to_demote:
                return

            for entry in to_demote:
                # Selection and disk I/O are separated, so fence the candidate again
                # immediately before staging it. A read or lease acquired while another candidate
                # is being staged must make this candidate ineligible.
                async with self.locks():
                    with self._thread_lock:
                        current = self._index.get(entry.key)
                        if (
                            current is None
                            or current.tier != "hot"
                            or current.size != entry.size
                            or current.mtime != entry.mtime
                            or self._active_readers.get(entry.key, 0) > 0
                            or self._is_entry_protected(entry.key, current)
                        ):
                            continue

                staged_payload: Path | None = None
                staged_meta: Path | None = None
                try:
                    staged_payload, staged_meta = await trio.to_thread.run_sync(
                        self._stage_demote_hot_to_warm_temp, entry.key
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to stage hot cache demotion for {entry.key}: {e}"
                    )
                    await trio.to_thread.run_sync(
                        self._cleanup_staged_demotion, staged_payload, staged_meta
                    )
                    continue

                # Revalidate and run Phase 2..4 under the per-chunk shard so concurrent
                # writes or evictions for this key cannot interleave with warm
                # placement, index publication, or stale file cleanup.
                async with self._shard(entry.key):
                    revalidated = False
                    async with self.locks():
                        with self._thread_lock:
                            current = self._index.get(entry.key)
                            if (
                                current is not None
                                and current.tier == "hot"
                                and current.size == entry.size
                                and current.mtime == entry.mtime
                                and self._active_readers.get(entry.key, 0) == 0
                                and not self._is_entry_protected(entry.key, current)
                            ):
                                revalidated = True

                    if not revalidated:
                        # Entry acquired an active reader, lease, or was invalidated during staging — discard temps.
                        await trio.to_thread.run_sync(
                            self._cleanup_staged_demotion,
                            staged_payload,
                            staged_meta,
                        )
                        continue

                    # Phase 2: place warm files on disk under per-chunk shard.
                    # If this fails, hot remains authoritative; do NOT update the index.
                    placed = await trio.to_thread.run_sync(
                        self._place_staged_demotion,
                        entry.key,
                        staged_payload,
                        staged_meta,
                    )
                    if not placed:
                        logger.warning(
                            f"Failed to place staged demotion for {entry.key}; hot preserved"
                        )
                        await trio.to_thread.run_sync(
                            self._cleanup_staged_demotion,
                            staged_payload,
                            staged_meta,
                        )
                        continue

                    # Phase 3: publish index update under locks — warm is now authoritative.
                    # A second revalidation fence here catches readers or leases that arrived
                    # between Phase 1 revalidation and Phase 2 disk placement.
                    published = False
                    warm_is_authoritative = False
                    try:
                        async with self.locks():
                            with self._thread_lock:
                                current = self._index.get(entry.key)
                                if (
                                    current is not None
                                    and current.tier == "hot"
                                    and current.size == entry.size
                                    and current.mtime == entry.mtime
                                    and self._active_readers.get(entry.key, 0) == 0
                                    and not self._is_entry_protected(entry.key, current)
                                ):
                                    self._index[entry.key] = CacheEntry(
                                        key=current.key,
                                        cache_key=current.cache_key,
                                        start=current.start,
                                        size=current.size,
                                        mtime=current.mtime,
                                        tier="warm",
                                    )
                                    # NOTE: Do NOT do self._index.move_to_end(entry.key, last=False)!
                                    # Demoted chunks must NOT be pushed to the head of the LRU queue,
                                    # which caused active playback chunks to be immediately evicted.
                                    self._hot_bytes = max(
                                        0, self._hot_bytes - current.size
                                    )
                                    self._adjust_cached_disk_free_locked(-current.size)
                                    published = True
                                    demoted_any = True
                                elif current is not None and current.tier == "warm":
                                    warm_is_authoritative = True
                    finally:
                        if published:
                            # Phase 4: remove stale hot files under the same shard —
                            # warm is already authoritative.
                            try:
                                with trio.CancelScope(shield=True):
                                    await trio.to_thread.run_sync(
                                        self._remove_hot_after_demotion, entry.key
                                    )
                            except Exception as e:
                                logger.warning(
                                    f"Failed to remove hot files after demotion for {entry.key}: {e}; "
                                    "warm is authoritative — stale hot duplicate will be cleaned on next scan"
                                )
                        elif not warm_is_authoritative:
                            # Entry was protected or cancelled between Phase 2 and Phase 3 (hot still authoritative).
                            # Clean up the warm file under the shard so hot remains the sole authoritative copy.
                            logger.debug(
                                f"Demotion of {entry.key} aborted after disk placement (new reader/lease); "
                                "removing warm file to restore hot-only state"
                            )
                            try:
                                with trio.CancelScope(shield=True):
                                    await trio.to_thread.run_sync(
                                        self._unlink_tier_files_sync,
                                        entry.key,
                                        "warm",
                                    )
                            except Exception as e:
                                logger.warning(
                                    f"Failed to clean warm file after aborted demotion for {entry.key}: {e}"
                                )
        finally:
            self._hot_demotion_in_progress = False
            self._hot_demotion_lock.release()

        # Warm may now be over budget
        if demoted_any:
            await self._evict_lru(0)

        if put_breakdown is not None and to_demote:
            put_breakdown.hot_demotion_s += max(
                0.0, time.perf_counter() - t_demote_start
            )

    async def _reserve_hot_capacity(
        self,
        need_bytes: int,
        put_breakdown: CachePutLatencyBreakdown | None = None,
    ) -> bool:
        """Reserve hot-tier bytes, immediately returning false for warm fallback if congested."""
        if self._hot_demotion_in_progress:
            return False
        try:
            self._hot_write_lock.acquire_nowait()
        except trio.WouldBlock:
            # Another writer holds _hot_write_lock (e.g. awaiting hot->warm demotion);
            # fall back immediately to warm tier instead of queueing for seconds.
            return False
        try:
            if self._hot_demotion_in_progress:
                return False
            await self._ensure_hot_capacity(need_bytes, put_breakdown=put_breakdown)
            with self._thread_lock:
                available = (
                    self.cfg.hot_max_size_bytes
                    - self._hot_bytes
                    - self._hot_reserved_bytes
                )
                if need_bytes <= available:
                    self._hot_reserved_bytes += need_bytes
                    return True

            # If hot tier space cannot be immediately satisfied after demotion,
            # avoid queuing writers behind trio.Event waits (which stalls prefetchers).
            # Fast-fallback immediately to warm tier.
            return False
        finally:
            self._hot_write_lock.release()

    async def _release_hot_capacity(self, reserved_bytes: int) -> None:
        """Release a pending hot-tier reservation without queueing behind demotion I/O."""
        await trio.lowlevel.checkpoint()
        with self._thread_lock:
            self._hot_reserved_bytes = max(0, self._hot_reserved_bytes - reserved_bytes)
        self._hot_capacity_changed.set()
        self._hot_capacity_changed = trio.Event()

    async def _unlink_evicted_files(
        self,
        entries: list[tuple[str, int]],
        tiers: dict[str, Literal["hot", "warm"]],
    ) -> None:
        if not entries:
            return

        # Group evicted keys by cache_key so all chunks for a shard are unlinked
        # in a single worker thread call rather than flooding the threadpool.
        by_cache_key: dict[str, list[str]] = {}
        for cache_key, start in entries:
            key = self._key(cache_key, start)
            by_cache_key.setdefault(cache_key, []).append(key)

        for _cache_key, keys in by_cache_key.items():
            # Never wait for a shard while holding the index or hot-capacity
            # lock. Acquire chunk shard locks in canonical bucket order so
            # concurrent writers for distinct chunks of the same title stay parallel.
            buckets = sorted({self._shard_bucket(k) for k in keys})
            async with AsyncExitStack() as stack:
                for bucket in buckets:
                    await stack.enter_async_context(self._shard_locks[bucket])
                await trio.to_thread.run_sync(
                    lambda keys=keys: self._unlink_cache_files(keys, tiers=tiers)
                )

    def _invalidate_cached_disk_free_locked(self) -> None:
        """Invalidate the TTL-cached warm free-space sample while caller holds ``_thread_lock``."""
        self._disk_usage_cache = (0.0, 0)

    def _adjust_cached_disk_free_locked(self, delta_free_bytes: int) -> None:
        """Reconcile cached warm free-space estimate after local writes/reclaims.

        Caller holds ``_thread_lock``. Preserves invalidated ``(0.0, 0)`` state
        and reconciles an active sample so sequential puts do not over-evict
        from a stale shortfall or let separate hot writes re-evict warm data.
        """
        if delta_free_bytes == 0:
            return
        cached_ts, cached_free = self._disk_usage_cache
        if cached_ts > 0.0:
            self._disk_usage_cache = (cached_ts, max(0, cached_free + delta_free_bytes))

    async def _get_warm_free_bytes_cached(self) -> int | None:
        """Return cached warm ``cache_dir`` free bytes, coalescing TTL refreshes."""
        now_mono = time.monotonic()
        with self._thread_lock:
            cached_ts, cached_free = self._disk_usage_cache
        if cached_ts > 0.0 and (now_mono - cached_ts) < self._DISK_USAGE_TTL_SECONDS:
            return cached_free

        async with self._disk_usage_lock:
            now_mono = time.monotonic()
            with self._thread_lock:
                cached_ts, cached_free = self._disk_usage_cache
            if (
                cached_ts > 0.0
                and (now_mono - cached_ts) < self._DISK_USAGE_TTL_SECONDS
            ):
                return cached_free
            try:
                usage = await trio.to_thread.run_sync(
                    shutil.disk_usage, self.cfg.cache_dir
                )
                free_bytes = int(usage.free)
                with self._thread_lock:
                    self._disk_usage_cache = (time.monotonic(), free_bytes)
                return free_bytes
            except Exception:
                return None

    def _compute_lru_eviction_target_locked(
        self, need_bytes: int, prefetched_free_bytes: int | None
    ) -> int:
        """Compute warm eviction deficit while caller holds ``_thread_lock``."""
        warm_bytes = max(0, self._total_bytes - self._hot_bytes)
        cached_ts, cached_free = self._disk_usage_cache
        projected = warm_bytes + need_bytes
        hard_cap = self.cfg.max_size_bytes
        warm_high_pct, warm_low_pct = self._effective_warm_watermarks()
        high_watermark_bytes = int(hard_cap * (warm_high_pct / 100.0))
        low_watermark_bytes = int(hard_cap * (warm_low_pct / 100.0))

        target = 0
        if projected > high_watermark_bytes:
            target = max(target, projected - low_watermark_bytes)
        if projected > hard_cap:
            target = max(target, projected - hard_cap)

        # Check minimum free disk space constraint (sampled outside lock,
        # then reconciled with any concurrent in-lock adjustment before deciding).
        if self.cfg.warm_min_free_mb > 0 and prefetched_free_bytes is not None:
            effective_free_bytes = (
                cached_free if cached_ts > 0.0 else prefetched_free_bytes
            )
            min_free_bytes = self.cfg.warm_min_free_mb * 1024 * 1024
            if effective_free_bytes < min_free_bytes:
                target = max(target, min_free_bytes - effective_free_bytes)
        return target

    async def _evict_lru(
        self,
        need_bytes: int = 0,
        put_breakdown: CachePutLatencyBreakdown | None = None,
    ) -> bool:
        # Index updates under both _index_lock (via locks()) AND _thread_lock
        # so that sync callers (has(), sync_size_snapshot()) never observe an
        # entry that is mid-eviction.  _thread_lock is held only around the
        # brief in-memory mutations; no I/O takes place under it (disk unlink
        # happens after both locks are released).
        # This mirrors the pattern used by put() which also takes _thread_lock
        # around _index writes to coordinate with has().
        t_evict_start = time.perf_counter()
        to_unlink: list[str] = []
        tiers: dict[str, Literal["hot", "warm"]] = {}
        evicted = 0
        evicted_entries: list[tuple[str, int]] = []
        eviction_succeeded = True

        prefetched_free_bytes: int | None = None
        if self.cfg.warm_min_free_mb > 0:
            prefetched_free_bytes = await self._get_warm_free_bytes_cached()

        try:
            with self._thread_lock:
                if (
                    self._compute_lru_eviction_target_locked(
                        need_bytes, prefetched_free_bytes
                    )
                    <= 0
                ):
                    return True

            async with self.locks():
                with self._thread_lock:
                    target = self._compute_lru_eviction_target_locked(
                        need_bytes, prefetched_free_bytes
                    )

                if target <= 0:
                    return True

                reclaimed_warm_bytes = 0
                with self._thread_lock:
                    # O(N) single pass: collect all unprotected candidates in LRU order.
                    # This avoids the O(N²) re-scan that occurs when most entries are
                    # protected by active playback leases (BUG-7).
                    if self.cfg.two_tier:
                        candidates = [
                            (k, entry)
                            for k, entry in self._index.items()
                            if getattr(entry, "tier", None) == "warm"
                            and not self._is_entry_protected(k, entry)
                        ]
                    else:
                        candidates = [
                            (k, entry)
                            for k, entry in self._index.items()
                            if not self._is_entry_protected(k, entry)
                        ]

                    if not candidates and target > 0:
                        # ALL entries in cache are currently protected by active playback leases/readers.
                        # ACTIVE PLAYBACK DATA > CACHE RETENTION: Refuse eviction to prevent buffer drops.
                        self.eviction_refusals += 1
                        eviction_succeeded = False
                        logger.warning(
                            "Cache LRU eviction refused: all {} entries ({:.1f} MB) are protected by active playback leases/readers. Target was {} bytes.",
                            len(self._index),
                            self._total_bytes / (1024 * 1024),
                            target,
                        )

                    for victim_key, victim_entry in candidates:
                        if target <= 0:
                            break

                        # Re-check protection status: a lease may have been acquired
                        # between pre-collection and eviction (still under _thread_lock,
                        # so this is a same-lock re-validation, not a race).
                        if self._is_entry_protected(victim_key, victim_entry):
                            continue

                        if victim_key not in self._index:
                            # Concurrently evicted
                            continue

                        current = self._index.get(victim_key)
                        if current is None or current is not victim_entry:
                            # Corrupted or replaced index entry during eviction
                            logger.error(
                                "Cache index inconsistency during eviction: "
                                "victim_key={}, victim_entry={}, "
                                "index_len={}, target={}",
                                victim_key,
                                victim_entry,
                                len(self._index),
                                target,
                            )
                            self._index.pop(victim_key, None)
                            raise CacheIndexInconsistencyError(
                                f"Cache index inconsistency during eviction: "
                                f"victim_key={victim_key}, victim_entry={victim_entry}"
                            )

                        self._index.pop(victim_key, None)
                        self._leases_by_key.pop(victim_key, None)
                        self._active_readers.pop(victim_key, None)
                        self._evict_memory_chunk_locked(victim_key)

                        lst = self._by_path.get(victim_entry.cache_key)
                        if lst:
                            idx = bisect_right(lst, victim_entry.start) - 1
                            if idx >= 0 and lst[idx] == victim_entry.start:
                                del lst[idx]
                            if not lst:
                                self._by_path.pop(victim_entry.cache_key, None)

                        to_unlink.append(victim_key)
                        tiers[victim_key] = victim_entry.tier
                        evicted_entries.append(
                            (victim_entry.cache_key, victim_entry.start)
                        )
                        self._total_bytes -= victim_entry.size
                        if victim_entry.tier == "hot":
                            self._hot_bytes -= victim_entry.size
                        else:
                            reclaimed_warm_bytes += victim_entry.size
                        target -= victim_entry.size
                        evicted += 1

                    if reclaimed_warm_bytes > 0:
                        self._adjust_cached_disk_free_locked(reclaimed_warm_bytes)

                    if target > 0 and eviction_succeeded:
                        # Unprotected candidates were exhausted before satisfying the eviction target.
                        # Remaining entries are protected by active playback leases/readers (BUG-POST-1).
                        self.eviction_refusals += 1
                        eviction_succeeded = False
                        logger.warning(
                            "Cache LRU eviction shortfall: evicted {} entries, but target deficit of {} bytes remains (remaining {} entries protected).",
                            evicted,
                            target,
                            len(self._index),
                        )
        finally:
            if to_unlink:
                with trio.CancelScope(shield=True):
                    await self._unlink_evicted_files(evicted_entries, tiers)
            if evicted:
                self._metrics.record_evictions(evicted)
            for ck, st in evicted_entries:
                try:
                    from .chunker import ChunkCacheNotifier

                    if ChunkCacheNotifier in di:
                        di[ChunkCacheNotifier].on_chunk_evicted(cache_key=ck, start=st)
                except Exception:
                    pass
            if put_breakdown is not None:
                put_breakdown.eviction_s += max(
                    0.0, time.perf_counter() - t_evict_start
                )
        return eviction_succeeded

    async def _evict_ttl(
        self, put_breakdown: CachePutLatencyBreakdown | None = None
    ) -> None:
        t_evict_start = time.perf_counter()
        ttl = self.cfg.ttl_seconds
        now = time.time()
        to_unlink: list[str] = []
        tiers: dict[str, Literal["hot", "warm"]] = {}
        evicted_entries: list[tuple[str, int]] = []

        async with self.locks():
            for k in list(self._index.keys()):
                cache_entry = self._index.get(k)

                if not cache_entry:
                    continue

                if now - cache_entry.mtime > ttl:
                    with self._thread_lock:
                        if self._is_entry_protected(k, cache_entry):
                            continue

                        self._index.pop(k, None)
                        self._leases_by_key.pop(k, None)
                        self._active_readers.pop(k, None)
                        self._evict_memory_chunk_locked(k)
                        lst = self._by_path.get(cache_entry.cache_key)

                        if lst:
                            idx = bisect_right(lst, cache_entry.start) - 1

                            if idx >= 0 and lst[idx] == cache_entry.start:
                                del lst[idx]

                            if not lst:
                                self._by_path.pop(cache_entry.cache_key, None)

                        self._total_bytes -= cache_entry.size
                        if cache_entry.tier == "hot":
                            self._hot_bytes -= cache_entry.size
                        else:
                            self._adjust_cached_disk_free_locked(cache_entry.size)
                    to_unlink.append(k)
                    tiers[k] = cache_entry.tier
                    evicted_entries.append((cache_entry.cache_key, cache_entry.start))

        if to_unlink:
            with trio.CancelScope(shield=True):
                await self._unlink_evicted_files(evicted_entries, tiers)
            self._metrics.record_evictions(len(to_unlink))
            for ck, st in evicted_entries:
                try:
                    from .chunker import ChunkCacheNotifier

                    if ChunkCacheNotifier in di:
                        di[ChunkCacheNotifier].on_chunk_evicted(cache_key=ck, start=st)
                except Exception:
                    pass
        if put_breakdown is not None:
            put_breakdown.eviction_s += max(0.0, time.perf_counter() - t_evict_start)

    async def get(
        self,
        cache_key: str,
        start: int,
        end: int,
        *,
        stream_id: str | None = None,
    ) -> bytes:
        timing = CacheReadLatencyBreakdown(
            key_prefix=self._key(cache_key, start)[:8],
            range_bytes=max(0, end - start + 1),
            stream_id_set=stream_id is not None,
        )
        token = _read_timing.set(timing)
        began = time.perf_counter()
        try:
            result = await self._get(cache_key, start, end, stream_id=stream_id)
            timing.hit = bool(result)
            return result
        finally:
            timing.total_get_s = time.perf_counter() - began
            timing.limiter_wait_s = sum(s.limiter_wait_s for s in timing.slices)
            timing.worker_sched_delay_s = sum(s.sched_delay_s for s in timing.slices)
            timing.slice_exec_s = sum(s.exec_s for s in timing.slices)
            _read_timing.reset(token)
            if timing.total_get_s >= self._slow_get_threshold_s:
                logger.warning(f"Cache read timing: {timing}")
            if self._on_read_latency is not None:
                try:
                    self._on_read_latency(timing)
                except Exception:
                    logger.debug("Cache read telemetry callback failed")

    async def _get(
        self,
        cache_key: str,
        start: int,
        end: int,
        *,
        stream_id: str | None = None,
    ) -> bytes:
        needed_len = max(0, end - start + 1)

        if needed_len == 0:
            return b""

        get_start_time = time.time()
        lock_wait_s = 0.0
        timing = _read_timing.get()

        # Do not hold the per-key shard across disk I/O — same title may be
        # opened via multiple VFS paths (library profiles); readers must overlap.
        # Writers serialize via ``put``'s shard lock.

        # Fast path: Try to find a single chunk that contains the entire request
        # This avoids holding the lock during file I/O for the common case
        chunk_key = None
        chunk_start_offset = 0
        chunk_tier: Literal["hot", "warm"] = "warm"

        with self._thread_lock:
            s_list = self._by_path.get(cache_key)

            if s_list:
                # Find chunk that might contain start position
                idx = bisect_right(s_list, start) - 1

                if idx >= 0:
                    # Overlapping discrete fallback ranges may start after a
                    # larger media chunk without covering this request. Walk
                    # backwards until an entry that actually covers the full
                    # request is found instead of letting the newest short
                    # range shadow an older complete chunk.
                    for candidate_idx in range(idx, -1, -1):
                        chunk_start = s_list[candidate_idx]
                        cache_entry = self._index.get(self._key(cache_key, chunk_start))
                        if not cache_entry:
                            continue
                        chunk_end = chunk_start + cache_entry.size - 1

                        # Check if this single chunk covers the entire request
                        if start >= chunk_start and end <= chunk_end:
                            # Fast path: single chunk covers entire request
                            chunk_key = self._key(cache_key, chunk_start)
                            chunk_tier = cache_entry.tier
                            chunk_start_offset = chunk_start
                            # Don't update timestamps yet - do it after successful read
                            break

        if timing is not None:
            timing.index_lock_wait_s = lock_wait_s
        # Fast path: read single chunk outside the index lock (off trio thread)
        if chunk_key:
            if timing is not None:
                timing.path = "fast_single"
            try:
                read_start = time.time()

                # Calculate slice within chunk
                copy_start = start - chunk_start_offset
                copy_end = end - chunk_start_offset
                bytes_to_read = copy_end - copy_start + 1

                with self.reading_chunk(chunk_key):
                    result = await self._read_slice_from_tiers(
                        chunk_key,
                        preferred=chunk_tier,
                        offset=copy_start,
                        size=bytes_to_read,
                    )

                read_time = time.time() - read_start

                if read_time > 0.05:  # Log slow reads (>50ms)
                    logger.warning(
                        f"Slow cache read: {len(result) / (1024 * 1024):.2f}MB in "
                        f"{read_time * 1000:.0f}ms for {chunk_key} ({chunk_tier} preferred)"
                    )

                if len(result) == needed_len:
                    if stream_id is not None:
                        self.acquire_lease(
                            stream_id=stream_id,
                            cache_key=cache_key,
                            start=chunk_start_offset,
                            size=needed_len,
                        )

                    # Priority 2: Probabilistic LRU update.
                    # Acquiring the global index lock on *every* cache hit serialises
                    # all concurrent stream reads. Under 6+ simultaneous titles this
                    # causes 100–500ms lock_wait even for /dev/shm reads.
                    # We skip the LRU bookkeeping 90% of the time — LRU ordering
                    # degrades gracefully and the 10s mtime gate already limits
                    # write pressure. Hot entries remain hot; cold entries still
                    # age out on the LRU pass.
                    if random.random() < 0.1:
                        lock_acquire = time.time()
                        lru_started = time.perf_counter()
                        async with self.locks():
                            waited = time.time() - lock_acquire
                            lock_wait_s += waited
                            if timing is not None:
                                timing.index_lock_wait_s += waited
                            with self._thread_lock:
                                if chunk_key in self._index:
                                    cache_entry = self._index[chunk_key]
                                    self._index.move_to_end(chunk_key, last=True)

                                    now = time.time()
                                    if now - cache_entry.mtime > 10.0:
                                        self._index[chunk_key] = CacheEntry(
                                            key=cache_entry.key,
                                            cache_key=cache_entry.cache_key,
                                            mtime=now,
                                            start=cache_entry.start,
                                            size=cache_entry.size,
                                            tier=cache_entry.tier,
                                        )
                        if timing is not None:
                            timing.lru_update_s += time.perf_counter() - lru_started

                    self._metrics.record_hit(needed_len)

                    total_time = time.time() - get_start_time

                    if total_time > 0.1:  # Log if cache.get() takes >100ms
                        logger.warning(
                            f"Slow cache.get(): {total_time * 1000:.0f}ms for "
                            f"{needed_len / (1024 * 1024):.2f}MB "
                            f"(read: {read_time * 1000:.0f}ms, "
                            f"lock_wait: {lock_wait_s * 1000:.0f}ms "
                            f"[sampled ~10%])"
                        )

                    return result
            except FileNotFoundError:
                # Chunk file missing, fall through to slow path
                pass

        # Slow path: multi-chunk stitching for cross-chunk boundary requests
        # Plan the read operations while holding the thread lock, then release it for I/O
        chunks_to_read = list[ChunkInfo]()

        with self._thread_lock:
            s_list = self._by_path.get(cache_key)

            if s_list:
                current_pos = start

                while current_pos <= end:
                    # Find chunk that contains current_pos
                    idx = bisect_right(s_list, current_pos) - 1
                    if idx < 0:
                        break  # No chunk starts at or before current_pos

                    covering: tuple[int, str, CacheEntry, int] | None = None
                    for candidate_idx in range(idx, -1, -1):
                        chunk_start = s_list[candidate_idx]
                        chunk_key = self._key(cache_key, chunk_start)
                        cache_entry = self._index.get(chunk_key)
                        if not cache_entry:
                            continue
                        chunk_end = chunk_start + cache_entry.size - 1
                        if chunk_start <= current_pos <= chunk_end and (
                            covering is None or chunk_end > covering[3]
                        ):
                            covering = (
                                chunk_start,
                                chunk_key,
                                cache_entry,
                                chunk_end,
                            )

                    if covering is None:
                        break  # Gap in coverage

                    chunk_start, chunk_key, cache_entry, chunk_end = covering

                    # Calculate what portion of this chunk we need
                    copy_start = max(current_pos, chunk_start) - chunk_start
                    copy_end = min(end, chunk_end) - chunk_start
                    bytes_to_read = copy_end - copy_start + 1

                    # Plan this read operation
                    chunks_to_read.append(
                        ChunkInfo(
                            chunk_key=chunk_key,
                            chunk_ts=cache_entry.mtime,
                            chunk_tier=cache_entry.tier,
                            copy_start=copy_start,
                            bytes_to_read=bytes_to_read,
                            chunk_end=chunk_end,
                        )
                    )

                    current_pos = chunk_end + 1

        # Execute reads outside the index lock (off trio thread)
        if timing is not None:
            timing.index_lock_wait_s = lock_wait_s
        if chunks_to_read:
            if timing is not None:
                timing.path = "slow_stitched"
            result_data = bytearray()
            chunks_used = list[tuple[str, float]]()

            for chunk_info in chunks_to_read:
                with self.reading_chunk(chunk_info.chunk_key):
                    chunk_slice = await self._read_slice_from_tiers(
                        chunk_info.chunk_key,
                        preferred=chunk_info.chunk_tier,
                        offset=chunk_info.copy_start,
                        size=chunk_info.bytes_to_read,
                    )

                if len(chunk_slice) == chunk_info.bytes_to_read:
                    result_data.extend(chunk_slice)
                    chunks_used.append((chunk_info.chunk_key, chunk_info.chunk_ts))
                    if stream_id is not None:
                        entry = self._index.get(chunk_info.chunk_key)
                        if entry:
                            self.acquire_lease(
                                stream_id=stream_id,
                                cache_key=cache_key,
                                start=entry.start,
                                size=entry.size,
                            )
                else:
                    # Incomplete read, abort slow path
                    break
            else:
                # All chunks read successfully (no break occurred)
                if len(result_data) == needed_len:
                    # Probabilistic LRU: same 10% policy as fast path.
                    if random.random() < 0.1:
                        lru_started = time.perf_counter()
                        lock_acquire = time.perf_counter()
                        async with self.locks():
                            waited = time.perf_counter() - lock_acquire
                            if timing is not None:
                                timing.index_lock_wait_s += waited
                            with self._thread_lock:
                                now = time.time()

                                for chunk_key, chunk_ts in chunks_used:
                                    if chunk_key in self._index:
                                        self._index.move_to_end(chunk_key, last=True)

                                        if now - chunk_ts > 10.0:
                                            cache_entry = self._index[chunk_key]
                                            self._index[chunk_key] = CacheEntry(
                                                key=cache_entry.key,
                                                mtime=now,
                                                cache_key=cache_entry.cache_key,
                                                start=cache_entry.start,
                                                size=cache_entry.size,
                                                tier=cache_entry.tier,
                                            )
                        if timing is not None:
                            timing.lru_update_s += time.perf_counter() - lru_started

                    self._metrics.record_hit(needed_len)

                    return bytes(result_data)

        # Fallback timing is aggregate (worker queue + full-file I/O), not physical I/O.
        fallback_started = time.perf_counter()
        if timing is not None:
            timing.path = "fallback_probe"
        # Fallback: Direct probe for chunk files on filesystem and rebuild index
        found_data: bytes | None = None
        found_tier: Literal["hot", "warm"] = "warm"
        found_key: str = ""
        found_start: int = start

        # Probe candidate chunk start boundaries: exact start, common alignments, or header (0)
        candidate_starts = [start]
        if start > 0:
            for cand_chunk_sz in (
                8 * 1024 * 1024,
                16 * 1024 * 1024,
                4 * 1024 * 1024,
                32 * 1024 * 1024,
                1 * 1024 * 1024,
                2 * 1024 * 1024,
            ):
                aligned_start = start - (start % cand_chunk_sz)
                if aligned_start not in candidate_starts:
                    candidate_starts.append(aligned_start)
            if 0 not in candidate_starts and start < 64 * 1024 * 1024:
                candidate_starts.append(0)

        found = await trio.to_thread.run_sync(
            self._probe_candidate_sync,
            cache_key,
            candidate_starts,
            start,
            end,
        )
        if found is not None:
            found_data, found_tier, found_key, found_start = found

        if timing is not None:
            timing.fallback_probe_s = time.perf_counter() - fallback_started
        if found_data is None:
            if timing is not None:
                timing.path = "miss"
            miss_key = self._key(cache_key, start)
            async with self.locks():
                with self._thread_lock:
                    prev = self._index.pop(miss_key, None)
                    if prev:
                        if prev.tier == "hot":
                            self._hot_bytes = max(0, self._hot_bytes - prev.size)
                        else:
                            # A probe miss does not prove the backing file was deleted (e.g. a
                            # shorter chunk may still exist on disk), so force a fresh sample
                            # rather than crediting prev.size.
                            self._invalidate_cached_disk_free_locked()
                        self._total_bytes = max(0, self._total_bytes - prev.size)
                        lst_prev = self._by_path.get(cache_key)
                        if lst_prev:
                            idx_prev = bisect_right(lst_prev, prev.start) - 1
                            if idx_prev >= 0 and lst_prev[idx_prev] == prev.start:
                                del lst_prev[idx_prev]
                            if not lst_prev:
                                self._by_path.pop(cache_key, None)
                    self._evict_memory_chunk_locked(miss_key)

            self._metrics.record_miss()
            return b""

        # Rebuild index entry from discovered chunk
        async with self.locks():
            with self._thread_lock:
                if found_key not in self._index:
                    sz = len(found_data)
                    self._index[found_key] = CacheEntry(
                        key=found_key,
                        cache_key=cache_key,
                        start=found_start,
                        size=sz,
                        mtime=time.time(),
                        tier=found_tier,
                    )
                    lst = self._by_path.setdefault(cache_key, [])
                    idx_ins = bisect_right(lst, found_start)
                    if idx_ins == 0 or lst[idx_ins - 1] != found_start:
                        lst.insert(idx_ins, found_start)
                    self._total_bytes += sz
                    if found_tier == "hot":
                        self._hot_bytes += sz
                    else:
                        # Reconstructing an index entry does not allocate new disk blocks;
                        # invalidate rather than subtracting sz from a sample that may
                        # already reflect the file.
                        self._invalidate_cached_disk_free_locked()
                    if (
                        self._memory_chunks_max_bytes > 0
                        and sz <= self._memory_chunks_max_bytes
                    ):
                        self._store_memory_chunk_locked(found_key, found_data)

        if stream_id is not None:
            self.acquire_lease(
                stream_id=stream_id,
                cache_key=cache_key,
                start=found_start,
                size=len(found_data),
            )

        if end < start:
            return b""

        chunk_end = found_start + len(found_data) - 1
        copy_start = start - found_start
        copy_end = min(end, chunk_end) - found_start
        slice_len = copy_end - copy_start + 1

        if slice_len == needed_len and len(found_data) >= copy_start + slice_len:
            self._metrics.record_hit(slice_len)
            return found_data[copy_start : copy_start + slice_len]

        self._metrics.record_miss()

        return b""

    async def put(
        self,
        cache_key: str,
        start: int,
        data: bytes,
        *,
        stream_id: str | None = None,
        lease_seconds: float = 60.0,
        admission: Literal["demand", "prefetch"] = "demand",
    ) -> CachePutResult:
        timing = CachePutLatencyBreakdown(
            key_prefix=self._key(cache_key, start)[:8],
            need_bytes=len(data),
            stream_id_set=stream_id is not None,
        )
        token = _put_timing.set(timing)
        began = time.perf_counter()
        try:
            timing.result = await self._put(
                cache_key,
                start,
                data,
                stream_id=stream_id,
                lease_seconds=lease_seconds,
                admission=admission,
            )
            return timing.result
        finally:
            timing.total_put_s = time.perf_counter() - began
            _put_timing.reset(token)
            if timing.total_put_s >= self._slow_put_threshold_s:
                logger.warning(f"Cache write timing: {timing}")
            if self._on_put_latency is not None:
                try:
                    self._on_put_latency(timing)
                except Exception:
                    logger.debug("Cache write telemetry callback failed")

    async def _put(
        self,
        cache_key: str,
        start: int,
        data: bytes,
        *,
        stream_id: str | None = None,
        lease_seconds: float = 60.0,
        admission: Literal["demand", "prefetch"] = "demand",
    ) -> CachePutResult:
        if not data:
            return CachePutResult.REFUSED_PHYSICAL_PRESSURE

        k = self._key(cache_key, start)
        need = len(data)
        write_tier: Literal["hot", "warm"] = (
            "hot"
            if self.cfg.two_tier and need <= self.cfg.hot_max_size_bytes
            else "warm"
        )

        timing = _put_timing.get()
        shard_started = time.perf_counter()
        # Shard serializes writers for the same chunk key; distinct offsets overlap.
        async with self._shard(k):
            if timing is not None:
                timing.shard_lock_wait_s = time.perf_counter() - shard_started
            # A discrete scan/fallback can begin at the same offset as a full
            # media chunk. Never replace a complete payload with a shorter
            # overlapping payload: that would turn a ready chunk into a miss.
            with self._thread_lock:
                existing = self._index.get(k)
                existing_size = existing.size if existing else 0
                existing_tier = existing.tier if existing else write_tier

            existing_started = time.perf_counter()
            existing_is_complete = False
            if existing_size >= need:
                for probe_tier in self._tier_probe_order(existing_tier):
                    if await trio.to_thread.run_sync(
                        self._file_has_size,
                        self._file_for(k, tier=probe_tier),
                        existing_size,
                    ):
                        existing_is_complete = True
                        break

            if timing is not None:
                timing.existing_check_s = time.perf_counter() - existing_started
            if existing_is_complete:
                if timing is not None:
                    timing.target_tier = existing_tier
                if stream_id is not None:
                    self.acquire_lease(
                        stream_id=stream_id,
                        cache_key=cache_key,
                        start=start,
                        size=existing_size,
                        lease_seconds=lease_seconds,
                    )
                return (
                    CachePutResult.STORED_HOT
                    if existing_tier == "hot"
                    else CachePutResult.STORED_WARM
                )

        # Check admission under pressure:
        # If admission is prefetch and cache is under tight watermark pressure,
        # drop speculative prefetch caching early (warm tier only; hot tier has separate reservation).
        if admission == "prefetch" and write_tier == "warm":
            with self._thread_lock:
                warm_bytes = max(0, self._total_bytes - self._hot_bytes)
            warm_hard_cap = self.cfg.max_size_bytes
            effective_warm_high, _ = self._effective_warm_watermarks()
            warm_high_pct = effective_warm_high / 100.0
            if warm_hard_cap > 0 and (warm_bytes + need) > int(
                warm_hard_cap * warm_high_pct
            ):
                # Check if all or most is protected
                with self._thread_lock:
                    has_unprotected = any(
                        getattr(e, "tier", None) == "warm"
                        and not self._is_entry_protected(ck, e)
                        for ck, e in self._index.items()
                    )
                if not has_unprotected:
                    return CachePutResult.SKIPPED_PREFETCH_PRESSURE

        hot_reservation = 0
        reservation_started = time.perf_counter()
        if write_tier == "hot":
            if await self._reserve_hot_capacity(need, put_breakdown=timing):
                hot_reservation = need
            else:
                write_tier = "warm"

        if timing is not None:
            timing.hot_reservation_s = time.perf_counter() - reservation_started
            timing.target_tier = write_tier
        try:
            if self.cfg.eviction == "TTL":
                await self._evict_ttl(put_breakdown=timing)
            else:
                # The warm budget describes persistent-tier retention. A hot
                # write must not evict warm history merely because the total
                # two-tier footprint temporarily grows.
                eviction_ok = await self._evict_lru(
                    need if write_tier == "warm" else 0, put_breakdown=timing
                )
                if not eviction_ok and write_tier == "warm":
                    # Eviction could not reach the low-watermark target because all
                    # remaining entries are protected by active playback leases.
                    # ACTIVE PLAYBACK DATA > CACHE RETENTION:
                    # - If this chunk itself is active playback (stream_id set), always
                    #   admit it even if the hard cap is breached. Dropping active
                    #   playback data causes buffer stalls; cap overflow is preferable.
                    # - If this is an unprotected/demand chunk, only refuse when the
                    #   hard cap itself would be exceeded (not just the watermark).
                    if stream_id is None or admission == "prefetch":
                        with self._thread_lock:
                            warm_after = max(0, self._total_bytes - self._hot_bytes)
                        if warm_after + need > self.cfg.max_size_bytes:
                            # Hard cap would be breached and we cannot evict anything.
                            return CachePutResult.REFUSED_PHYSICAL_PRESSURE

            # A concurrent writer can publish while eviction waits; recheck under
            # the chunk shard before replacing payload or publishing a new entry.
            async with self._shard(k):
                with self._thread_lock:
                    current = self._index.get(k)
                if current is not None and current.size >= need:
                    for probe_tier in self._tier_probe_order(current.tier):
                        if await trio.to_thread.run_sync(
                            self._file_has_size,
                            self._file_for(k, tier=probe_tier),
                            current.size,
                        ):
                            if stream_id is not None:
                                self.acquire_lease(
                                    stream_id=stream_id,
                                    cache_key=cache_key,
                                    start=start,
                                    size=current.size,
                                    lease_seconds=lease_seconds,
                                )
                            return (
                                CachePutResult.STORED_HOT
                                if current.tier == "hot"
                                else CachePutResult.STORED_WARM
                            )
                fp = self._file_for(k, tier=write_tier)

                try:
                    payload_s, meta_s = await trio.to_thread.run_sync(
                        self._write_chunk_and_metadata,
                        fp,
                        data,
                        k,
                        cache_key,
                        start,
                        write_tier,
                    )
                    if timing is not None:
                        timing.payload_write_s = payload_s
                        timing.meta_write_s = meta_s
                except Exception as e:
                    logger.warning(f"Disk cache write failed: {e}")
                    return CachePutResult.REFUSED_PHYSICAL_PRESSURE

                # Priority 3: _thread_lock guards _index writes so sync readers
                # (has(), sync_size_snapshot()) see a consistent snapshot without
                # having to wait on the async _index_lock.
                stale_tier_to_unlink: Literal["hot", "warm"] | None = None
                index_started = time.perf_counter()
                async with self.locks():
                    if timing is not None:
                        timing.index_lock_wait_s = time.perf_counter() - index_started
                    publish_started = time.perf_counter()
                    with self._thread_lock:
                        prev = self._index.pop(k, None)

                        if prev:
                            if prev.tier != write_tier:
                                stale_tier_to_unlink = prev.tier
                            self._total_bytes -= prev.size
                            if prev.tier == "hot":
                                self._hot_bytes -= prev.size
                            lst_prev = self._by_path.get(cache_key)

                            if lst_prev:
                                idx_prev = bisect_right(lst_prev, start) - 1

                                if idx_prev >= 0 and lst_prev[idx_prev] == start:
                                    del lst_prev[idx_prev]

                                if not lst_prev:
                                    self._by_path.pop(cache_key, None)

                        self._index[k] = CacheEntry(
                            key=k,
                            cache_key=cache_key,
                            start=start,
                            size=need,
                            mtime=time.time(),
                            tier=write_tier,
                        )
                        lst = self._by_path.setdefault(cache_key, [])
                        insort(lst, start)
                        self._total_bytes += need
                        if write_tier == "hot":
                            self._hot_bytes += need
                        prev_warm = prev.size if (prev and prev.tier == "warm") else 0
                        new_warm = need if write_tier == "warm" else 0
                        self._adjust_cached_disk_free_locked(prev_warm - new_warm)
                        if (
                            self._memory_chunks_max_bytes > 0
                            and need <= self._memory_chunks_max_bytes
                        ):
                            self._store_memory_chunk_locked(k, bytes(data))
                        self._metrics.record_bytes_written(need)
                    if timing is not None:
                        timing.index_publish_s = time.perf_counter() - publish_started

                if stale_tier_to_unlink is not None:
                    with trio.CancelScope(shield=True):
                        await trio.to_thread.run_sync(
                            self._unlink_tier_files_sync, k, stale_tier_to_unlink
                        )

                lease_started = time.perf_counter()
                if stream_id is not None:
                    self.acquire_lease(
                        stream_id=stream_id,
                        cache_key=cache_key,
                        start=start,
                        size=need,
                        lease_seconds=lease_seconds,
                    )
                if timing is not None:
                    timing.lease_publish_s = time.perf_counter() - lease_started
                return (
                    CachePutResult.STORED_HOT
                    if write_tier == "hot"
                    else CachePutResult.STORED_WARM
                )
        finally:
            if hot_reservation:
                with trio.CancelScope(shield=True):
                    await self._release_hot_capacity(hot_reservation)

    def has(self, cache_key: str, start: int, end: int) -> bool:
        """
        Check if the cache contains the full range [start, end] for the given cache_key.

        This uses a thread-safe approach to prevent data races with concurrent writers.
        """
        if start < 0 or end < start:
            return False

        # Use a separate thread lock to protect _index and _by_path reads from async writers
        # This avoids the need to make this method async
        with self._thread_lock:
            s_list = self._by_path.get(cache_key)
            if not s_list:
                return False

            idx = bisect_right(s_list, start) - 1
            if idx < 0:
                return False

            found_entry: CacheEntry | None = None
            found_key: str | None = None
            for candidate_idx in range(idx, -1, -1):
                chunk_start = s_list[candidate_idx]
                k = self._key(cache_key, chunk_start)
                entry = self._index.get(k)
                if not entry:
                    continue
                chunk_end = chunk_start + entry.size - 1
                if start >= chunk_start and end <= chunk_end:
                    found_entry = entry
                    found_key = k
                    break

            if not found_entry or not found_key:
                return False

            tier = found_entry.tier
            entry_size = found_entry.size

        # Check complete payload visibility outside the lock. Existence alone
        # is insufficient while recovering old non-atomic writes or external
        # cache damage; readers must never classify a truncated chunk as ready.
        has_valid_file = any(
            self._file_has_size(self._file_for(found_key, tier=probe_tier), entry_size)
            for probe_tier in self._tier_probe_order(tier)
        )
        if not has_valid_file:
            self._evict_memory_chunk(found_key)
        return has_valid_file

    async def trim(self) -> None:
        # Invalidate the TTL-cached disk_usage so an explicit trim() always reads
        # fresh free-space from the OS rather than a potentially stale cached value.
        # (The TTL guard in _evict_lru is an optimisation for rapid put() hot paths,
        # not for deliberate administrative trim calls.)
        with self._thread_lock:
            self._disk_usage_cache = (0.0, 0)
        # Primary policy-based trimming
        if self.cfg.two_tier:
            await self._ensure_hot_capacity(0, incremental=False)
        if self.cfg.eviction == "TTL":
            await self._evict_ttl()
        else:
            await self._evict_lru(0)

    def sync_size_snapshot(self) -> tuple[int, int]:
        """Thread-safe size/entry snapshot for asyncio callers (e.g. /metrics).

        Must not use ``trio.Lock`` — FastAPI runs under asyncio, while VFS
        cache ops run under trio. Reading under ``_thread_lock`` alone is safe
        for metrics (same inner critical section as ``locks()``).
        """
        with self._thread_lock:
            return int(self._total_bytes), int(len(self._index))

    def update_watermarks(
        self,
        *,
        max_size_bytes: int | None = None,
        hot_max_size_bytes: int | None = None,
        hot_watermark_high_pct: float | None = None,
        hot_watermark_low_pct: float | None = None,
        warm_watermark_high_pct: float | None = None,
        warm_watermark_low_pct: float | None = None,
        warm_min_free_mb: int | None = None,
    ) -> None:
        """Update live watermark and size configurations thread-safely."""
        with self._thread_lock:
            if max_size_bytes is not None and max_size_bytes > 0:
                self.cfg.max_size_bytes = max_size_bytes
            if hot_max_size_bytes is not None:
                self.cfg.hot_max_size_bytes = hot_max_size_bytes
            raw_hot_high = (
                hot_watermark_high_pct
                if hot_watermark_high_pct is not None
                else self.cfg.hot_watermark_high_pct
            )
            raw_hot_low = (
                hot_watermark_low_pct
                if hot_watermark_low_pct is not None
                else self.cfg.hot_watermark_low_pct
            )
            raw_warm_high = (
                warm_watermark_high_pct
                if warm_watermark_high_pct is not None
                else self.cfg.warm_watermark_high_pct
            )
            raw_warm_low = (
                warm_watermark_low_pct
                if warm_watermark_low_pct is not None
                else self.cfg.warm_watermark_low_pct
            )

            if (
                raw_hot_high is None
                or raw_hot_low is None
                or raw_warm_high is None
                or raw_warm_low is None
            ):
                raise ValueError("Cache watermarks cannot be None")

            hot_high = float(raw_hot_high)
            hot_low = float(raw_hot_low)
            warm_high = float(raw_warm_high)
            warm_low = float(raw_warm_low)
            if not (
                0.0 < hot_low < hot_high < 100.0 and 0.0 < warm_low < warm_high < 100.0
            ):
                raise ValueError("Invalid cache watermarks")
            self.cfg.hot_watermark_high_pct = hot_high
            self.cfg.hot_watermark_low_pct = hot_low
            self.cfg.warm_watermark_high_pct = warm_high
            self.cfg.warm_watermark_low_pct = warm_low
            if warm_min_free_mb is not None:
                if warm_min_free_mb < 0:
                    raise ValueError("warm_min_free_mb must be nonnegative")
                self.cfg.warm_min_free_mb = warm_min_free_mb

    def watermark_status(self) -> dict[str, Any]:
        """Return current status of hot and warm cache watermarks and usage."""
        with self._thread_lock:
            hot_bytes = self._hot_bytes
            total_bytes = self._total_bytes
            warm_bytes = max(0, total_bytes - hot_bytes)

            hot_max = self.cfg.hot_max_size_bytes
            warm_max = self.cfg.max_size_bytes

            hot_pct = (hot_bytes / hot_max * 100.0) if hot_max > 0 else 0.0
            warm_pct = (warm_bytes / warm_max * 100.0) if warm_max > 0 else 0.0

            free_disk_mb = 0
            try:
                free_disk_mb = int(
                    shutil.disk_usage(self.cfg.cache_dir).free / (1024 * 1024)
                )
            except Exception:
                pass

            hot_high_pct, hot_low_pct = self._effective_hot_watermarks()
            warm_high_pct, warm_low_pct = self._effective_warm_watermarks()

            return {
                "hot_bytes": hot_bytes,
                "hot_max_bytes": hot_max,
                "hot_usage_pct": round(hot_pct, 2),
                "hot_watermark_high_pct": hot_high_pct,
                "hot_watermark_low_pct": hot_low_pct,
                "warm_bytes": warm_bytes,
                "total_bytes": total_bytes,
                "warm_max_bytes": warm_max,
                "warm_usage_pct": round(warm_pct, 2),
                "warm_watermark_high_pct": warm_high_pct,
                "warm_watermark_low_pct": warm_low_pct,
                "warm_min_free_mb": self.cfg.warm_min_free_mb,
                "free_disk_mb": free_disk_mb,
                "protected_bytes": self._protected_bytes_locked(),
                "eviction_refusals": self.eviction_refusals,
            }

    @property
    def usage_percentage(self) -> float:
        """Percentage of warm/sole cache capacity currently used."""
        if not self.cfg or self.cfg.max_size_bytes <= 0:
            return 0.0
        with self._thread_lock:
            warm_bytes = max(0, self._total_bytes - self._hot_bytes)
        return min(100.0, (warm_bytes / self.cfg.max_size_bytes) * 100.0)

    @property
    def hot_usage_percentage(self) -> float:
        """Percentage of hot-tier capacity currently used."""
        if not self.cfg or self.cfg.hot_max_size_bytes <= 0:
            return 0.0
        with self._thread_lock:
            hot_bytes = self._hot_bytes
        return min(100.0, (hot_bytes / self.cfg.hot_max_size_bytes) * 100.0)

    @property
    def hot_protected_percentage(self) -> float:
        """Percentage of hot-tier capacity held by active playback data."""
        if not self.cfg or self.cfg.hot_max_size_bytes <= 0:
            return 0.0
        with self._thread_lock:
            protected = sum(
                entry.size
                for key, entry in self._index.items()
                if entry.tier == "hot" and self._is_entry_protected(key, entry)
            )
        return min(100.0, (protected / self.cfg.hot_max_size_bytes) * 100.0)

    async def stats(self) -> CacheSnapshot:
        s = self._metrics.snapshot()

        async with self.locks():
            s["total_bytes"] = self._total_bytes
            s["entries"] = len(self._index)

        return s

    def should_run_maintenance(self, now: float | None = None) -> bool:
        """Return True when the 30-second maintenance/trim cooldown has elapsed."""
        current = time.time() if now is None else now
        last_maintenance_ts = max(
            self._last_log, getattr(self, "_last_maintenance_attempt", 0.0)
        )
        return current - last_maintenance_ts >= 30

    async def maybe_log_stats(self) -> None:
        if not self.should_run_maintenance():  # maintain/log at most every 30s
            return

        # Do not make ordinary FUSE reads wait for periodic eviction or stats.
        # ``acquire_nowait`` has no checkpoint, so concurrent callers either
        # become the sole maintenance worker or return immediately.
        try:
            self._metrics_maintenance_lock.acquire_nowait()
        except trio.WouldBlock:
            return

        try:
            # A prior caller may have completed while this task was scheduled.
            if not self.should_run_maintenance():
                return

            # Rate-limit failed maintenance attempts separately so a failing
            # trim() (e.g. transient OSError) waits for the 30s cadence instead of
            # retrying on every subsequent VFS read; keep _last_log tied to success.
            self._last_maintenance_attempt = time.time()

            # Proactive safe trim runs even when cache_metrics is disabled so LRU/TTL
            # caps remain enforced during reads; telemetry logging remains gated below.
            trim_ok = True
            try:
                await self.trim()
            except Exception as exc:
                trim_ok = False
                logger.debug(f"Periodic cache trim skipped: {exc}")

            if trim_ok:
                self._last_log = time.time()
            if not self.cfg.metrics_enabled:
                return

            stats = await self.stats()
            from program.services.streaming import prom_cache_metrics as prom

            prom.set_size_gauges(
                total_bytes=int(stats.get("total_bytes") or 0),
                entries=int(stats.get("entries") or 0),
            )

            logger.log("VFS", f"Cache stats: {stats}")
        finally:
            self._metrics_maintenance_lock.release()
