"""Pydantic models and schemas for CineFlow Playback Telemetry & Observability."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CacheTierLimit(BaseModel):
    """Budget resolved at the last VFS mount, not current occupancy."""

    tier: Literal["warm", "hot"]
    is_tmpfs: bool
    configured_bytes: int
    effective_bytes: int
    limited_by: str | None = None


class PrefetchWindow(BaseModel):
    """Adaptive target (initially the configured fallback), not downloaded data."""

    chunk_size_bytes: int
    configured_chunks: int
    window_chunks: int


class StreamSessionMetric(BaseModel):
    """Real-time metric snapshot for an active VFS or HTTP media stream."""

    model_config = ConfigDict(extra="ignore")

    stream_id: str = Field(..., description="Unique identifier for the stream session")
    media_item_id: int | None = Field(
        None, description="Optional media item ID if mapped"
    )
    title: str = Field(..., description="Sanitized media title or file path")
    client_ip: str | None = Field(
        None, description="Client IP address or host if available"
    )
    client_user_agent: str | None = Field(
        None, description="Client user agent string (e.g. Plex, VLC, ExoPlayer)"
    )
    bytes_transferred: int = Field(
        0, ge=0, description="Total bytes streamed to the client in this session"
    )
    bytes_from_cache: int = Field(
        0, ge=0, description="Total bytes served directly from the chunk cache"
    )
    cache_hit_rate_pct: float = Field(
        0.0, ge=0.0, le=100.0, description="Percentage of bytes served from cache"
    )
    upstream_bytes: int = Field(
        0,
        ge=0,
        description="Total raw payload bytes fetched from the upstream provider",
    )
    upstream_transfer_seconds: float = Field(
        0.0,
        ge=0.0,
        description="Summed transport service seconds across body responses",
    )
    total_session_connections: int = Field(
        0,
        ge=0,
        description="Total HTTP response connections established in this session",
    )
    active_body_responses: int = Field(
        0, ge=0, description="Currently open upstream HTTP body responses"
    )
    peak_body_responses: int = Field(
        0, ge=0, description="Peak concurrent upstream HTTP body responses observed"
    )
    speculative_bytes: int = Field(
        0, ge=0, description="Raw payload bytes fetched by parallel prefetch workers"
    )
    speculative_failures: int = Field(
        0,
        ge=0,
        description="Count of failed or abandoned speculative prefetch attempts",
    )
    prefetch: PrefetchWindow | None = None
    parallel_prefetch_workers: int = Field(
        1, ge=1, description="Configured parallel prefetch worker count for this stream"
    )
    current_throughput_mbps: float = Field(
        0.0,
        ge=0.0,
        description="Rolling rate delivered to the reader (MiB/s; legacy field name)",
    )
    upstream_throughput_mbps: float = Field(
        0.0,
        ge=0.0,
        description="Rolling upstream CDN download rate (MiB/s; legacy field name)",
    )
    started_at: datetime = Field(
        ..., description="Timestamp when stream session commenced"
    )
    last_read_at: datetime = Field(
        ..., description="Timestamp of the most recent read chunk/request"
    )
    is_active: bool = Field(
        True, description="Whether the stream is actively reading or connected"
    )
    provider: str | None = Field(
        None, description="Debrid / upstream provider name (e.g. realdebrid, alldebrid)"
    )
    cdn_url_refreshed: bool = Field(
        False, description="Whether CDN link refresh was triggered during playback"
    )
    # Plex & Tautulli session attribution (Phase 4.9 ECO-001)
    user_name: str | None = Field(None, description="Plex/client username (e.g. Alice)")
    player_device: str | None = Field(
        None, description="Plex client device/player name (e.g. Apple TV 4K, Shield)"
    )
    playback_state: Literal["playing", "paused", "buffering", "stopped", "unknown"] = (
        Field(
            "playing",
            description="Current playback state (playing, paused, buffering, stopped)",
        )
    )
    decision: (
        Literal["direct_play", "direct_stream", "transcode", "direct", "unknown"] | None
    ) = Field(
        None,
        description="Playback streaming decision (direct_play, direct_stream, transcode)",
    )
    video_decision: str | None = Field(
        None, description="Video stream transcode/direct decision"
    )
    audio_decision: str | None = Field(
        None, description="Audio stream transcode/direct decision"
    )
    quality_profile: str | None = Field(
        None, description="Playback quality label (e.g. 4K, 1080p, 720p, Original)"
    )
    media_resolution: str | None = Field(
        None, description="Media resolution string (e.g. 4k, 1080, 720)"
    )
    media_bitrate_kbps: int | None = Field(
        None, description="Media stream bitrate in kbps"
    )
    session_badge: str | None = Field(
        None,
        description="Formatted live session badge (e.g. 'Alice · 4K Direct Play · 42 Mbps · RD Cache')",
    )


class AggregatePlaybackMetrics(BaseModel):
    """System-wide aggregated playback and VFS cache metrics."""

    model_config = ConfigDict(extra="ignore")

    cache_limits: list[CacheTierLimit] = Field(default_factory=list)
    active_streams_count: int = Field(
        0, ge=0, description="Number of currently active media streams"
    )
    total_streams_count: int = Field(
        0, ge=0, description="Cumulative count of stream sessions since startup"
    )
    total_bytes_transferred: int = Field(
        0, ge=0, description="Cumulative bytes transferred across all streams"
    )
    total_cache_hits: int = Field(
        0, ge=0, description="Cumulative cache hits in chunks"
    )
    total_cache_misses: int = Field(
        0, ge=0, description="Cumulative cache misses in chunks"
    )
    total_chunk_requests: int = Field(
        0, ge=0, description="Cumulative chunk requests (hits + misses)"
    )
    aggregate_cache_hit_rate_pct: float = Field(
        0.0,
        ge=0.0,
        le=100.0,
        description="Global cache hit rate percentage across all chunk requests",
    )
    current_total_throughput_mbps: float = Field(
        0.0,
        ge=0.0,
        description="Total rate delivered to active readers (MiB/s; legacy field name)",
    )
    current_total_upstream_throughput_mbps: float = Field(
        0.0,
        ge=0.0,
        description="Total upstream CDN download rate (MiB/s; legacy field name)",
    )
    cached_chunks_in_memory: int = Field(
        0, ge=0, description="Current number of chunks in memory LRU cache"
    )
    cached_chunks_on_disk: int = Field(
        0, ge=0, description="Current number of chunks in disk/tmpfs cache"
    )
    active_pool_connections: int = Field(
        0, ge=0, description="Active upstream HTTP connections in Trio/async pool"
    )
    cdn_refresh_count: int = Field(
        0, ge=0, description="Total number of CDN link refreshes performed"
    )
    stream_error_count: int = Field(
        0, ge=0, description="Total number of stream errors recorded"
    )


class PlaybackTelemetryEvent(BaseModel):
    """Discrete operational event emitted during streaming lifecycle."""

    model_config = ConfigDict(extra="ignore")

    event_id: str = Field(..., description="Unique event identifier (UUID)")
    stream_id: str = Field(..., description="Associated stream session ID")
    event_type: Literal[
        "STREAM_START",
        "STREAM_READ",
        "CACHE_HIT",
        "CACHE_MISS",
        "CDN_REFRESH",
        "STREAM_ERROR",
        "STREAM_COMPLETE",
    ] = Field(..., description="Categorized playback event type")
    title: str = Field(..., description="Sanitized media title or file path")
    timestamp: datetime = Field(
        ..., description="UTC timestamp when the event occurred"
    )
    details: dict[str, Any] = Field(
        default_factory=dict,
        description="Sanitized contextual metadata and parameters",
    )


class PlaybackTelemetrySnapshot(BaseModel):
    """Complete real-time playback telemetry snapshot delivered via REST and 1Hz SSE."""

    model_config = ConfigDict(extra="ignore")

    timestamp: datetime = Field(
        ..., description="UTC timestamp of the telemetry sample"
    )
    aggregate: AggregatePlaybackMetrics = Field(
        ..., description="System-wide aggregate playback metrics"
    )
    active_streams: list[StreamSessionMetric] = Field(
        default_factory=list, description="List of currently active stream sessions"
    )
    recent_events: list[PlaybackTelemetryEvent] = Field(
        default_factory=list,
        description="Chronological ring-buffer of recent playback events (latest 50)",
    )
