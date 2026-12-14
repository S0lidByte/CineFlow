"""Phase 1: observing a stream must not schedule work or re-size storage."""

import gc
import weakref
from unittest.mock import patch

import pytest

from program.services.streaming import cache_sizing
from program.services.streaming.adaptive_prefetch import (
    AdaptivePrefetchConfig,
    AdaptivePrefetchManager,
)
from program.services.streaming.telemetry import (
    PlaybackTelemetryCollector,
    StreamSessionTracker,
)
from schemas.playback_telemetry import AggregatePlaybackMetrics, StreamSessionMetric

MIB = 1024**2


@pytest.fixture
def collector():
    # Do not mutate the application's singleton sessions or totals.
    instance = object.__new__(PlaybackTelemetryCollector)
    instance.__init__()
    return instance


def test_rates_keep_legacy_values_and_badge_uses_decimal_mbps(collector):
    with patch("program.services.streaming.telemetry.time.monotonic", return_value=10):
        tracker = collector.register_stream_start("id", "example")
        tracker.record_read(6_250_000, from_cache=True)
        tracker.record_upstream_delta(MIB)
        snapshot = collector.get_snapshot()
    stream = snapshot.active_streams[0]
    assert stream.current_throughput_mbps == 11.92
    assert snapshot.aggregate.current_total_throughput_mbps == 11.92
    assert snapshot.aggregate.current_total_upstream_throughput_mbps == 2.0
    assert "100.0 Mbps" in stream.session_badge
    assert stream.prefetch is None
    assert (
        StreamSessionMetric(**stream.model_dump(exclude={"prefetch"})).prefetch is None
    )
    assert AggregatePlaybackMetrics().cache_limits == []


def test_snapshot_observes_existing_window_without_scheduling(collector):
    manager = AdaptivePrefetchManager(
        config=AdaptivePrefetchConfig(chunk_size_bytes=8 * MIB),
        initial_bitrate=120_000_000,
    )
    collector.register_stream_start("id", "example", prefetch=manager)
    target = manager.calculate_window()
    assert target != 12
    with patch.object(manager, "calculate_window", side_effect=AssertionError):
        for expected in (target, 4):
            metric = collector.get_snapshot().active_streams[0].prefetch
            assert metric.configured_chunks == 12
            assert metric.chunk_size_bytes == 8 * MIB
            assert metric.window_chunks == expected
            manager.last_calculated_window = 4
    ref = weakref.ref(manager)
    del manager
    gc.collect()
    assert ref() is None
    assert collector.get_snapshot().active_streams[0].prefetch is None


def test_disabled_prefetch_does_not_report_adaptive_floor():
    manager = AdaptivePrefetchManager(AdaptivePrefetchConfig(default_fallback_chunks=0))
    manager.calculate_window()
    metric = StreamSessionTracker("id", "example", prefetch=manager).to_metric()
    assert metric.prefetch.configured_chunks == metric.prefetch.window_chunks == 0


@pytest.mark.parametrize(
    "tmpfs,free,total,existing,cgroup,expected,reason",
    [
        (True, 8000, 0, 0, None, 1024, "tmpfs_cap"),
        (True, 8000, 0, 0, 2048, 512, "memory_headroom"),
        (True, 500, 0, 0, None, 250, "tmpfs_free"),
        (True, 0, 0, 0, None, 0, "tmpfs_free"),
        (False, 1000, 5000, 100, None, 1000, "disk_free"),
        (False, 1000, 2000, 1000, None, 1800, "disk_total"),
        (False, 4000, 5000, 0, None, 2048, None),
    ],
)
def test_mount_limits_are_reused_without_io(
    collector, tmp_path, tmpfs, free, total, existing, cgroup, expected, reason
):
    with patch.object(
        cache_sizing, "get_cgroup_memory_limit", return_value=cgroup and cgroup * MIB
    ):
        result = cache_sizing.resolve_cache_max_bytes(
            tmp_path,
            2048,
            tmpfs=tmpfs,
            free_bytes=free * MIB,
            total_bytes=total * MIB,
            existing_bytes=existing * MIB,
        )
    with (
        patch("shutil.disk_usage", side_effect=AssertionError),
        patch.object(
            cache_sizing, "get_cgroup_memory_limit", side_effect=AssertionError
        ),
    ):
        collector.record_cache_limits(result, result)
        snapshot = collector.get_snapshot()
        warm, hot = snapshot.aggregate.cache_limits
        assert warm.tier == "warm" and hot.tier == "hot"
        assert hot.is_tmpfs is tmpfs
        assert hot.configured_bytes == 2048 * MIB
        assert hot.effective_bytes == expected * MIB
        assert hot.limited_by == reason
        assert str(tmp_path) not in snapshot.model_dump_json()
        collector.record_cache_limits(result, None)
        assert collector.get_snapshot().aggregate.cache_limits == [warm]
