"""Thread-safe in-memory collector and ring-buffer for real-time playback telemetry."""

from __future__ import annotations

import collections
import posixpath
import threading
import time
import uuid
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from loguru import logger

from program.contracts.telemetry import redact_sensitive_data
from program.services.streaming.adaptive_prefetch import AdaptivePrefetchManager
from program.services.streaming.cache_sizing import CacheSizeResolution
from schemas.playback_telemetry import (
    AggregatePlaybackMetrics,
    CacheTierLimit,
    PlaybackTelemetryEvent,
    PlaybackTelemetrySnapshot,
    PrefetchWindow,
    StreamSessionMetric,
)


@dataclass(frozen=True, slots=True)
class PlexPlaybackIdentity:
    server_uuid: str | None
    player_uuid: str | None
    rating_key: str | None
    media_path: str | None
    last_seen: float = 0.0


class StreamSessionTracker:
    """Tracks byte counters and rolling throughput for a single active stream."""

    def __init__(
        self,
        stream_id: str,
        title: str,
        media_item_id: int | None = None,
        client_ip: str | None = None,
        client_user_agent: str | None = None,
        provider: str | None = None,
        user_name: str | None = None,
        player_device: str | None = None,
        playback_state: str = "playing",
        decision: str | None = None,
        video_decision: str | None = None,
        audio_decision: str | None = None,
        quality_profile: str | None = None,
        media_resolution: str | None = None,
        media_bitrate_kbps: int | None = None,
        *,
        parallel_prefetch_workers: int = 1,
        prefetch: AdaptivePrefetchManager | None = None,
    ) -> None:
        self.stream_id = stream_id
        self.title = title
        self.media_item_id = media_item_id
        self.client_ip = client_ip
        self.client_user_agent = client_user_agent
        self.provider = provider
        self.user_name = user_name
        self.player_device = player_device
        self.playback_state = playback_state
        self.decision = decision
        self.video_decision = video_decision
        self.audio_decision = audio_decision
        self.quality_profile = quality_profile
        self.media_resolution = media_resolution
        self.media_bitrate_kbps = media_bitrate_kbps
        self.started_at = datetime.now(UTC)
        self.last_read_at = self.started_at
        self.bytes_transferred = 0
        self.bytes_from_cache = 0
        self.upstream_bytes = 0
        self.upstream_transfer_seconds = 0.0
        self.total_session_connections = 0
        self.active_body_responses = 0
        self.peak_body_responses = 0
        self.speculative_bytes = 0
        self.speculative_failures = 0
        self.parallel_prefetch_workers = parallel_prefetch_workers
        # Completed sessions can outlive a file handle in the telemetry ring.
        self._prefetch = (
            weakref.ref(prefetch)
            if isinstance(prefetch, AdaptivePrefetchManager)
            else None
        )
        self.is_active = True
        self.cdn_url_refreshed = False
        self._lock = threading.Lock()

        # Rolling windows: deques of (timestamp, byte_count) for throughput calculation
        self._window: collections.deque[tuple[float, int]] = collections.deque()
        self._upstream_window: collections.deque[tuple[float, int]] = (
            collections.deque()
        )
        self._window_duration = 5.0  # 5-second window

    def update_attribution(
        self,
        *,
        user_name: str | None = None,
        player_device: str | None = None,
        playback_state: str | None = None,
        decision: str | None = None,
        video_decision: str | None = None,
        audio_decision: str | None = None,
        quality_profile: str | None = None,
        media_resolution: str | None = None,
        media_bitrate_kbps: int | None = None,
    ) -> None:
        """Update Plex/Tautulli attribution details on the active tracker."""
        with self._lock:
            if user_name is not None:
                self.user_name = user_name
            if player_device is not None:
                self.player_device = player_device
            if playback_state is not None:
                norm_state = playback_state.lower().strip()
                if norm_state in {"playing", "paused", "buffering", "stopped"}:
                    self.playback_state = norm_state
                elif norm_state in {"play", "resume"}:
                    self.playback_state = "playing"
                elif norm_state in {"pause"}:
                    self.playback_state = "paused"
                elif norm_state in {"stop", "scrobble"}:
                    self.playback_state = "stopped"
                else:
                    self.playback_state = "playing"

                if self.playback_state == "stopped":
                    self.is_active = False
            if decision is not None:
                norm_decision = (
                    decision.lower().strip().replace(" ", "").replace("-", "_")
                )
                if norm_decision in {"direct_play", "directplay", "direct"}:
                    self.decision = "direct_play"
                elif norm_decision in {"direct_stream", "directstream"}:
                    self.decision = "direct_stream"
                elif norm_decision in {"transcode", "transcoding"}:
                    self.decision = "transcode"
                elif norm_decision in {"unknown"}:
                    self.decision = "unknown"
                else:
                    self.decision = "unknown"
            if video_decision is not None:
                self.video_decision = video_decision
            if audio_decision is not None:
                self.audio_decision = audio_decision
            if quality_profile is not None:
                self.quality_profile = quality_profile
            if media_resolution is not None:
                self.media_resolution = media_resolution
                if not self.quality_profile:
                    res_upper = media_resolution.upper()
                    self.quality_profile = (
                        f"{res_upper}p" if res_upper.isdigit() else res_upper
                    )
            if media_bitrate_kbps is not None:
                self.media_bitrate_kbps = media_bitrate_kbps

    def _format_session_badge_locked(
        self, throughput_mbps: float, cache_rate: float
    ) -> str:
        """Format live session badge: e.g. 'Alice · 4K Direct Play · 42 Mbps · RD Cache'."""
        parts: list[str] = []

        # 1. User / Player
        user_part = self.user_name or ""
        if self.player_device:
            user_part = (
                f"{user_part} ({self.player_device})"
                if user_part
                else self.player_device
            )
        if user_part:
            parts.append(user_part)

        # 2. Quality & Decision
        decision_label = ""
        if self.decision in {"direct_play", "direct"}:
            decision_label = "Direct Play"
        elif self.decision == "direct_stream":
            decision_label = "Direct Stream"
        elif self.decision == "transcode":
            decision_label = "Transcode"

        quality_label = self.quality_profile or ""
        if not quality_label and self.media_resolution:
            res = self.media_resolution.upper()
            quality_label = f"{res}p" if res.isdigit() else res

        if quality_label and decision_label:
            parts.append(f"{quality_label} {decision_label}")
        elif quality_label:
            parts.append(quality_label)
        elif decision_label:
            parts.append(decision_label)

        # 3. Bitrate / Speed
        if throughput_mbps > 0.0:
            # The legacy *_mbps counters are MiB/s; the badge uses decimal Mbps.
            speed_mbps = round(throughput_mbps * 8 * 1024**2 / 1_000_000, 1)
            parts.append(f"{speed_mbps} Mbps")
        elif self.media_bitrate_kbps and self.media_bitrate_kbps > 0:
            speed_mbps = round(self.media_bitrate_kbps / 1000.0, 1)
            parts.append(f"{speed_mbps} Mbps")

        # 4. Storage / Cache source
        prov = (self.provider or "Debrid").upper()
        if prov.startswith("REAL"):
            prov = "RD"
        elif prov.startswith("ALL"):
            prov = "AD"
        elif prov.startswith("TORBOX"):
            prov = "TB"

        if cache_rate >= 50.0:
            parts.append(f"{prov} Cache")
        else:
            parts.append(f"{prov} Stream")

        return " · ".join(parts)

    def record_read(self, nbytes: int, from_cache: bool = False) -> None:
        """Record bytes read in this session."""
        now_mono = time.monotonic()
        with self._lock:
            self.bytes_transferred += nbytes
            if from_cache:
                self.bytes_from_cache += nbytes
            self.last_read_at = datetime.now(UTC)
            self._window.append((now_mono, nbytes))
            self._prune_window(now_mono)

    def record_upstream_delta(self, nbytes: int) -> None:
        """Record incremental upstream CDN bytes received over the rolling window."""
        if nbytes <= 0:
            return
        now_mono = time.monotonic()
        with self._lock:
            self.upstream_bytes += nbytes
            self.last_read_at = datetime.now(UTC)
            self._upstream_window.append((now_mono, nbytes))
            self._prune_window_deque(self._upstream_window, now_mono)

    def update_upstream_metrics(
        self,
        *,
        upstream_bytes: int | None = None,
        upstream_transfer_seconds: float | None = None,
        total_session_connections: int | None = None,
        active_body_responses: int | None = None,
        peak_body_responses: int | None = None,
        speculative_bytes: int | None = None,
        speculative_failures: int | None = None,
        parallel_prefetch_workers: int | None = None,
    ) -> None:
        """Update upstream transport accounting counters."""
        now_mono = time.monotonic()
        with self._lock:
            if upstream_bytes is not None:
                delta = upstream_bytes - self.upstream_bytes
                self.upstream_bytes = upstream_bytes
                if delta > 0:
                    self._upstream_window.append((now_mono, delta))
                    self._prune_window_deque(self._upstream_window, now_mono)
            if upstream_transfer_seconds is not None:
                self.upstream_transfer_seconds = upstream_transfer_seconds
            if total_session_connections is not None:
                self.total_session_connections = total_session_connections
            if active_body_responses is not None:
                self.active_body_responses = active_body_responses
            if peak_body_responses is not None:
                self.peak_body_responses = max(
                    self.peak_body_responses, peak_body_responses
                )
            if speculative_bytes is not None:
                self.speculative_bytes = speculative_bytes
            if speculative_failures is not None:
                self.speculative_failures = speculative_failures
            if parallel_prefetch_workers is not None:
                self.parallel_prefetch_workers = parallel_prefetch_workers

    def mark_cdn_refreshed(self) -> None:
        with self._lock:
            self.cdn_url_refreshed = True

    def mark_completed(self) -> None:
        with self._lock:
            self.is_active = False

    def _prune_window_deque(
        self, window: collections.deque[tuple[float, int]], now_mono: float
    ) -> None:
        cutoff = now_mono - self._window_duration
        while window and window[0][0] < cutoff:
            window.popleft()

    def _prune_window(self, now_mono: float) -> None:
        self._prune_window_deque(self._window, now_mono)

    def _compute_window_throughput_mbps_locked(
        self, window: collections.deque[tuple[float, int]], now_mono: float
    ) -> float:
        """Calculate throughput in MiB/s over a rolling window without re-locking."""
        self._prune_window_deque(window, now_mono)
        if not window:
            return 0.0
        total_bytes = sum(b for _, b in window)
        time_span = max(0.5, now_mono - window[0][0])
        mb_transferred = total_bytes / (1024 * 1024)
        return round(mb_transferred / time_span, 2)

    def _get_current_throughput_mbps_locked(self, now_mono: float) -> float:
        """Calculate throughput in MiB/s over rolling window without re-locking."""
        return self._compute_window_throughput_mbps_locked(self._window, now_mono)

    def get_current_throughput_mbps(self) -> float:
        """Calculate throughput in MiB/s over rolling window."""
        now_mono = time.monotonic()
        with self._lock:
            return self._get_current_throughput_mbps_locked(now_mono)

    def to_metric(self) -> StreamSessionMetric:
        now_mono = time.monotonic()
        with self._lock:
            cache_rate = 0.0
            if self.bytes_transferred > 0:
                cache_rate = round(
                    (self.bytes_from_cache / self.bytes_transferred) * 100.0, 1
                )
            throughput = self._get_current_throughput_mbps_locked(now_mono)
            upstream_throughput = self._compute_window_throughput_mbps_locked(
                self._upstream_window, now_mono
            )
            badge = self._format_session_badge_locked(throughput, cache_rate)
            # Observe the existing target only. Never invoke the scheduler here.
            manager = self._prefetch() if self._prefetch is not None else None
            prefetch = None
            if manager is not None:
                base = manager.config.default_fallback_chunks
                prefetch = PrefetchWindow(
                    chunk_size_bytes=manager.config.chunk_size_bytes,
                    configured_chunks=base,
                    window_chunks=manager.last_calculated_window if base else 0,
                )
            return StreamSessionMetric(
                stream_id=self.stream_id,
                media_item_id=self.media_item_id,
                title=self.title,
                client_ip=self.client_ip,
                client_user_agent=self.client_user_agent,
                bytes_transferred=self.bytes_transferred,
                bytes_from_cache=self.bytes_from_cache,
                cache_hit_rate_pct=cache_rate,
                upstream_bytes=self.upstream_bytes,
                upstream_transfer_seconds=round(self.upstream_transfer_seconds, 3),
                total_session_connections=self.total_session_connections,
                active_body_responses=self.active_body_responses,
                peak_body_responses=self.peak_body_responses,
                speculative_bytes=self.speculative_bytes,
                speculative_failures=self.speculative_failures,
                parallel_prefetch_workers=self.parallel_prefetch_workers,
                prefetch=prefetch,
                current_throughput_mbps=throughput,
                upstream_throughput_mbps=upstream_throughput,
                started_at=self.started_at,
                last_read_at=self.last_read_at,
                is_active=self.is_active,
                provider=self.provider,
                cdn_url_refreshed=self.cdn_url_refreshed,
                user_name=self.user_name,
                player_device=self.player_device,
                playback_state=self.playback_state,  # type: ignore[arg-type]
                decision=self.decision,  # type: ignore[arg-type]
                video_decision=self.video_decision,
                audio_decision=self.audio_decision,
                quality_profile=self.quality_profile,
                media_resolution=self.media_resolution,
                media_bitrate_kbps=self.media_bitrate_kbps,
                session_badge=badge if badge else None,
            )


class PlaybackTelemetryCollector:
    """Thread-safe singleton collector for playback observability and live telemetry."""

    _instance: PlaybackTelemetryCollector | None = None
    _singleton_lock = threading.Lock()

    def __new__(cls) -> Any:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._lock = threading.Lock()
        self._sessions: dict[str, StreamSessionTracker] = {}
        self._cache_limits: list[CacheTierLimit] = []
        self._plex_playbacks: dict[tuple[str, str, str], PlexPlaybackIdentity] = {}
        self._events: collections.deque[PlaybackTelemetryEvent] = collections.deque(
            maxlen=50
        )

        # Cumulative atomic counters
        self._total_streams_count = 0
        self._total_bytes_transferred = 0
        self._total_cache_hits = 0
        self._total_cache_misses = 0
        self._cdn_refresh_count = 0
        self._stream_error_count = 0
        self._cached_chunks_in_memory = 0
        self._cached_chunks_on_disk = 0
        self._active_pool_connections = 0
        self.plex_playback_ttl_seconds = 1800.0

        self._initialized = True
        logger.info("PlaybackTelemetryCollector initialized")

    def _prune_plex_playbacks_locked(self, now_mono: float | None = None) -> None:
        if not self._plex_playbacks:
            return
        now = now_mono if now_mono is not None else time.monotonic()
        expired = [
            k
            for k, v in self._plex_playbacks.items()
            if (now - v.last_seen) > self.plex_playback_ttl_seconds
        ]
        for k in expired:
            del self._plex_playbacks[k]

    @staticmethod
    def _normalize_media_path(path: str | None) -> str | None:
        if not path:
            return None
        normalized = posixpath.normpath(path.replace("\\", "/"))
        if not normalized or normalized == ".":
            return None

        # Check configured mount_path and strip prefix in a path-aware manner
        try:
            from program.settings import settings_manager

            mount_cfg = str(settings_manager.settings.filesystem.mount_path or "")
            if mount_cfg:
                norm_mount = posixpath.normpath(mount_cfg.replace("\\", "/"))
                if norm_mount and norm_mount != "/":
                    if normalized == norm_mount:
                        return "/"
                    if normalized.startswith(norm_mount + "/"):
                        normalized = normalized[len(norm_mount) :]
                        normalized = posixpath.normpath(normalized)
        except Exception:
            pass

        if not normalized.startswith("/"):
            normalized = "/" + normalized
        return normalized

    def update_plex_playback(
        self,
        *,
        event: str,
        server_uuid: str | None,
        player_uuid: str | None,
        rating_key: str | None,
        media_path: str | None,
    ) -> None:
        """Track Plex playback intent without assigning intent to FUSE handles."""
        server = (server_uuid or "").strip()
        player = (player_uuid or "").strip()
        rating = (rating_key or "").strip()
        if not server or not player or not rating:
            return
        key = (server, player, rating)
        now_mono = time.monotonic()
        identity = PlexPlaybackIdentity(
            server_uuid=server,
            player_uuid=player,
            rating_key=rating,
            media_path=self._normalize_media_path(media_path),
            last_seen=now_mono,
        )
        normalized_event = event.strip().lower()
        with self._lock:
            self._prune_plex_playbacks_locked(now_mono)
            if normalized_event in {"media.play", "media.resume"}:
                self._plex_playbacks[key] = identity
            elif normalized_event in {"media.pause", "media.stop", "media.scrobble"}:
                self._plex_playbacks.pop(key, None)

    def is_media_foreground(self, media_path: str | None) -> bool:
        normalized = self._normalize_media_path(media_path)
        if normalized is None:
            return False
        with self._lock:
            self._prune_plex_playbacks_locked()
            return any(
                item.media_path == normalized for item in self._plex_playbacks.values()
            )

    @property
    def active_plex_playback_count(self) -> int:
        with self._lock:
            self._prune_plex_playbacks_locked()
            return len(self._plex_playbacks)

    def record_cache_limits(
        self, warm: CacheSizeResolution, hot: CacheSizeResolution | None
    ) -> None:
        """Replace both tiers together on mount. Never query storage on refresh."""

        def metric(
            tier: Literal["warm", "hot"], size: CacheSizeResolution
        ) -> CacheTierLimit:
            return CacheTierLimit(
                tier=tier,
                is_tmpfs=size.is_tmpfs,
                configured_bytes=size.configured_bytes,
                effective_bytes=size.effective_max_bytes,
                limited_by=size.limit_code,
            )

        limits = [metric("warm", warm)]
        if hot is not None:
            limits.append(metric("hot", hot))
        with self._lock:
            self._cache_limits = limits

    def register_stream_start(
        self,
        stream_id: str,
        title: str,
        media_item_id: int | None = None,
        client_ip: str | None = None,
        client_user_agent: str | None = None,
        provider: str | None = None,
        *,
        parallel_prefetch_workers: int = 1,
        prefetch: AdaptivePrefetchManager | None = None,
    ) -> StreamSessionTracker:
        """Register commencement of a new media stream session."""
        with self._lock:
            self._total_streams_count += 1
            tracker = StreamSessionTracker(
                stream_id=stream_id,
                title=title,
                media_item_id=media_item_id,
                client_ip=client_ip,
                client_user_agent=client_user_agent,
                provider=provider,
                parallel_prefetch_workers=parallel_prefetch_workers,
                prefetch=prefetch,
            )
            self._sessions[stream_id] = tracker
            self._add_event_locked(
                stream_id=stream_id,
                event_type="STREAM_START",
                title=title,
                details={
                    "client_ip": client_ip,
                    "client_user_agent": client_user_agent,
                    "provider": provider,
                    "media_item_id": media_item_id,
                },
            )
            return tracker

    def get_session(self, stream_id: str) -> StreamSessionTracker | None:
        """Retrieve a specific session tracker by stream_id."""
        with self._lock:
            return self._sessions.get(stream_id)

    def record_stream_read(
        self, stream_id: str, nbytes: int, from_cache: bool = False
    ) -> None:
        """Record a data chunk transferred to a client."""
        with self._lock:
            self._total_bytes_transferred += nbytes
            tracker = self._sessions.get(stream_id)
            if tracker:
                tracker.record_read(nbytes, from_cache=from_cache)

    def record_upstream_delta(self, stream_id: str, nbytes: int) -> None:
        """Record incremental upstream CDN bytes received for a direct HTTP stream."""
        with self._lock:
            tracker = self._sessions.get(stream_id)
            if tracker:
                tracker.record_upstream_delta(nbytes)

    def record_upstream_statistics(
        self, stream_id: str, snapshot: dict[str, int | float]
    ) -> None:
        """Publish updated upstream metrics from a stream session."""
        with self._lock:
            tracker = self._sessions.get(stream_id)
            if tracker:
                workers = snapshot.get("parallel_prefetch_workers")
                tracker.update_upstream_metrics(
                    upstream_bytes=int(snapshot.get("upstream_bytes", 0)),
                    upstream_transfer_seconds=float(
                        snapshot.get("upstream_transfer_seconds", 0.0)
                    ),
                    total_session_connections=int(
                        snapshot.get("total_session_connections", 0)
                    ),
                    active_body_responses=int(snapshot.get("active_body_responses", 0)),
                    peak_body_responses=int(snapshot.get("peak_body_responses", 0)),
                    speculative_bytes=int(snapshot.get("speculative_bytes", 0)),
                    speculative_failures=int(snapshot.get("speculative_failures", 0)),
                    parallel_prefetch_workers=(
                        int(workers) if workers is not None else None
                    ),
                )

    def correlate_plex_session(
        self,
        *,
        event: str,
        user_name: str | None = None,
        player_device: str | None = None,
        client_ip: str | None = None,
        file_path: str | None = None,
        title: str | None = None,
        decision: str | None = None,
        video_decision: str | None = None,
        audio_decision: str | None = None,
        quality_profile: str | None = None,
        media_resolution: str | None = None,
        media_bitrate_kbps: int | None = None,
        guids: list[str] | None = None,
    ) -> int:
        """Correlate incoming Plex/Tautulli webhook event with active VFS/HTTP stream sessions.

        Returns number of active stream sessions updated.
        """
        # Map Plex webhook event to normalized playback_state
        state = "playing"
        if "pause" in event.lower():
            state = "paused"
        elif "stop" in event.lower() or "scrobble" in event.lower():
            state = "stopped"
        elif "buffer" in event.lower():
            state = "buffering"

        matched_count = 0
        with self._lock:
            clean_file = (file_path or "").strip().lower()
            file_name = clean_file.split("/")[-1].split("\\")[-1] if clean_file else ""
            clean_title = (title or "").strip().lower()

            candidate_trackers = [
                tracker
                for tracker in self._sessions.values()
                if tracker.is_active or state == "stopped"
            ]

            strong_matches: list[StreamSessionTracker] = []
            for tracker in candidate_trackers:
                stream_title_lower = tracker.title.lower()
                stream_id_lower = tracker.stream_id.lower()
                matches_path = bool(
                    (
                        file_name
                        and (
                            file_name in stream_title_lower
                            or file_name in stream_id_lower
                        )
                    )
                    or (
                        clean_file
                        and (
                            clean_file in stream_title_lower
                            or clean_file in stream_id_lower
                        )
                    )
                    or (
                        clean_title
                        and (
                            clean_title in stream_title_lower
                            or stream_title_lower in clean_title
                        )
                    )
                )
                if matches_path:
                    strong_matches.append(tracker)

            targets: list[StreamSessionTracker] = []
            if strong_matches:
                if client_ip:
                    ip_subset = [t for t in strong_matches if t.client_ip == client_ip]
                    targets = ip_subset if ip_subset else strong_matches
                else:
                    targets = strong_matches
            elif client_ip:
                ip_matches = [t for t in candidate_trackers if t.client_ip == client_ip]
                if len(ip_matches) == 1:
                    targets = ip_matches

            for tracker in targets:
                tracker.update_attribution(
                    user_name=user_name,
                    player_device=player_device,
                    playback_state=state,
                    decision=decision,
                    video_decision=video_decision,
                    audio_decision=audio_decision,
                    quality_profile=quality_profile,
                    media_resolution=media_resolution,
                    media_bitrate_kbps=media_bitrate_kbps,
                )
                matched_count += 1

            # Also log discrete telemetry event for visibility
            self._add_event_locked(
                stream_id=f"plex:{user_name or 'user'}:{event}",
                event_type=(
                    "STREAM_START"
                    if state == "playing"
                    else ("STREAM_COMPLETE" if state == "stopped" else "STREAM_READ")
                ),
                title=title or file_name or "Plex Media",
                details={
                    "event": event,
                    "user": user_name,
                    "player": player_device,
                    "decision": decision,
                    "matched_streams": matched_count,
                    "guids": guids or [],
                },
            )

        return matched_count

    def record_cache_hit(
        self, stream_id: str | None = None, title: str | None = None, nbytes: int = 0
    ) -> None:
        """Record a chunk cache hit."""
        with self._lock:
            self._total_cache_hits += 1
            if stream_id and title:
                self._add_event_locked(
                    stream_id=stream_id,
                    event_type="CACHE_HIT",
                    title=title,
                    details={"bytes": nbytes},
                )

    def record_cache_miss(
        self, stream_id: str | None = None, title: str | None = None, nbytes: int = 0
    ) -> None:
        """Record a chunk cache miss."""
        with self._lock:
            self._total_cache_misses += 1
            if stream_id and title:
                self._add_event_locked(
                    stream_id=stream_id,
                    event_type="CACHE_MISS",
                    title=title,
                    details={"bytes": nbytes},
                )

    def record_cdn_refresh(
        self, stream_id: str, title: str, details: dict[str, Any] | None = None
    ) -> None:
        """Record a CDN link refresh event."""
        with self._lock:
            self._cdn_refresh_count += 1
            tracker = self._sessions.get(stream_id)
            if tracker:
                tracker.mark_cdn_refreshed()
            self._add_event_locked(
                stream_id=stream_id,
                event_type="CDN_REFRESH",
                title=title,
                details=details or {},
            )

    def record_stream_error(
        self,
        stream_id: str,
        title: str,
        error_msg: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Record a stream failure/error event."""
        with self._lock:
            self._stream_error_count += 1
            event_details = details.copy() if details else {}
            event_details["error"] = error_msg
            self._add_event_locked(
                stream_id=stream_id,
                event_type="STREAM_ERROR",
                title=title,
                details=event_details,
            )

    def register_stream_complete(
        self, stream_id: str, title: str, details: dict[str, Any] | None = None
    ) -> None:
        """Mark a stream session as terminated/released."""
        with self._lock:
            tracker = self._sessions.get(stream_id)
            if tracker:
                tracker.mark_completed()
            self._add_event_locked(
                stream_id=stream_id,
                event_type="STREAM_COMPLETE",
                title=title,
                details=details or {},
            )

    def update_pool_connections(self, active_count: int) -> None:
        """Update active HTTP pool connection count."""
        with self._lock:
            self._active_pool_connections = max(0, active_count)

    def update_cache_counts(self, memory_chunks: int, disk_chunks: int) -> None:
        """Update cached chunk counts."""
        with self._lock:
            self._cached_chunks_in_memory = max(0, memory_chunks)
            self._cached_chunks_on_disk = max(0, disk_chunks)

    def _add_event_locked(
        self,
        stream_id: str,
        event_type: Any,
        title: str,
        details: dict[str, Any],
    ) -> None:
        event = PlaybackTelemetryEvent(
            event_id=str(uuid.uuid4()),
            stream_id=stream_id,
            event_type=event_type,
            title=title,
            timestamp=datetime.now(UTC),
            details=redact_sensitive_data(details),
        )
        self._events.append(event)

    def get_snapshot(self) -> PlaybackTelemetrySnapshot:
        """Generate a complete telemetry snapshot with active streams, metrics, and events."""
        with self._lock:
            self._prune_plex_playbacks_locked()
            active_list: list[StreamSessionMetric] = []
            total_active_throughput = 0.0
            total_upstream_throughput = 0.0

            # Prune completed or ancient inactive sessions older than 1 hour
            now_dt = datetime.now(UTC)
            stale_keys = [
                k
                for k, v in self._sessions.items()
                if (not v.is_active)
                and (now_dt - v.last_read_at).total_seconds() > 3600
            ]
            for k in stale_keys:
                del self._sessions[k]

            for tracker in self._sessions.values():
                metric = tracker.to_metric()
                if metric.is_active:
                    active_list.append(metric)
                    total_active_throughput += metric.current_throughput_mbps
                    total_upstream_throughput += metric.upstream_throughput_mbps

            total_chunks = self._total_cache_hits + self._total_cache_misses
            aggregate_hit_rate = 0.0
            if total_chunks > 0:
                aggregate_hit_rate = round(
                    (self._total_cache_hits / total_chunks) * 100.0, 1
                )

            aggregate = AggregatePlaybackMetrics(
                cache_limits=self._cache_limits,
                active_streams_count=len(active_list),
                total_streams_count=self._total_streams_count,
                total_bytes_transferred=self._total_bytes_transferred,
                total_cache_hits=self._total_cache_hits,
                total_cache_misses=self._total_cache_misses,
                total_chunk_requests=total_chunks,
                aggregate_cache_hit_rate_pct=aggregate_hit_rate,
                current_total_throughput_mbps=round(total_active_throughput, 2),
                current_total_upstream_throughput_mbps=round(
                    total_upstream_throughput, 2
                ),
                cached_chunks_in_memory=self._cached_chunks_in_memory,
                cached_chunks_on_disk=self._cached_chunks_on_disk,
                active_pool_connections=self._active_pool_connections,
                cdn_refresh_count=self._cdn_refresh_count,
                stream_error_count=self._stream_error_count,
            )

            # Return list of events in reverse chronological order (newest first)
            events_list = list(reversed(self._events))

            return PlaybackTelemetrySnapshot(
                timestamp=datetime.now(UTC),
                aggregate=aggregate,
                active_streams=active_list,
                recent_events=events_list,
            )


playback_telemetry_collector = PlaybackTelemetryCollector()
