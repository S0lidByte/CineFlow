"""Regression tests for Cache fallback probe locking and metrics-independent trimming."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import trio

from program.services.streaming.cache import Cache, CacheConfig


def test_get_fallback_miss_evicts_by_path_and_updates_totals(tmp_path: Path) -> None:
    """Fallback miss cleanup removes stale _index and _by_path entries safely."""
    cache = Cache(
        cfg=CacheConfig(
            cache_dir=tmp_path / "cache",
            max_size_bytes=32 * 1024 * 1024,
            metrics_enabled=False,
        )
    )

    async def exercise() -> None:
        key_start = 4096
        await cache.put("movie.mkv", key_start, b"abcd" * 256)
        assert cache.has("movie.mkv", key_start, key_start + 10)
        k = cache._key("movie.mkv", key_start)
        assert key_start in cache._by_path["movie.mkv"]

        # Prime a fresh warm free-space sample; a probe miss must invalidate it
        # rather than crediting prev.size (since a shorter chunk may still exist on disk).
        with cache._thread_lock:
            cache._disk_usage_cache = (time.monotonic(), 100 * 1024 * 1024)

        # Remove backing payload externally so fallback probe misses.
        cache._file_for(k, tier="warm").unlink(missing_ok=True)
        cache._evict_memory_chunk(k)

        result = await cache.get("movie.mkv", key_start, key_start + 3)
        assert result == b""
        assert k not in cache._index
        assert "movie.mkv" not in cache._by_path
        assert cache.sync_size_snapshot() == (0, 0)
        with cache._thread_lock:
            assert cache._disk_usage_cache == (0.0, 0)

    trio.run(exercise)


def test_get_fallback_rebuild_populates_memory_chunk_and_by_path(
    tmp_path: Path,
) -> None:
    """Fallback disk probe rebuilds _index, _by_path, and memory slice cache consistently."""
    cache = Cache(
        cfg=CacheConfig(
            cache_dir=tmp_path / "cache",
            max_size_bytes=32 * 1024 * 1024,
            metrics_enabled=False,
        )
    )

    async def exercise() -> None:
        payload = b"z" * 4096
        await cache.put("movie.mkv", 0, payload)
        k = cache._key("movie.mkv", 0)
        # Drop in-memory index while preserving on-disk payload + meta.
        with cache._thread_lock:
            cache._index.clear()
            cache._by_path.clear()
            cache._total_bytes = 0
            cache._disk_usage_cache = (time.monotonic(), 70 * 1024 * 1024)
            cache._evict_memory_chunk_locked(k)

        got = await cache.get("movie.mkv", 0, 127)
        assert got == payload[:128]
        assert k in cache._index
        assert cache._by_path["movie.mkv"] == [0]
        assert cache.sync_size_snapshot() == (len(payload), 1)
        assert k in cache._memory_chunks
        with cache._thread_lock:
            assert cache._disk_usage_cache == (0.0, 0)

    trio.run(exercise)


def test_maybe_log_stats_still_trims_when_metrics_disabled(tmp_path: Path) -> None:
    """Disabling cache_metrics skips Prometheus/logging without disabling periodic trim()."""
    cache = Cache(
        cfg=CacheConfig(
            cache_dir=tmp_path / "cache",
            max_size_bytes=32 * 1024 * 1024,
            metrics_enabled=False,
        )
    )
    trim_calls = 0
    orig_trim = cache.trim

    async def counting_trim() -> None:
        nonlocal trim_calls
        trim_calls += 1
        await orig_trim()

    cache.trim = counting_trim  # type: ignore[method-assign]

    async def exercise() -> None:
        with patch(
            "program.services.streaming.prom_cache_metrics.set_size_gauges"
        ) as prom_spy:
            await cache.maybe_log_stats()
            prom_spy.assert_not_called()
        assert trim_calls == 1

    trio.run(exercise)


def test_maybe_log_stats_rate_limits_failed_trim(tmp_path: Path) -> None:
    """A failing trim() advances the maintenance cooldown so subsequent reads do not hammer trim()."""
    cache = Cache(
        cfg=CacheConfig(
            cache_dir=tmp_path / "cache",
            max_size_bytes=32 * 1024 * 1024,
            metrics_enabled=False,
        )
    )
    trim_calls = 0

    async def failing_trim() -> None:
        nonlocal trim_calls
        trim_calls += 1
        raise OSError("disk error during demotion")

    cache.trim = failing_trim  # type: ignore[method-assign]

    async def exercise() -> None:
        assert cache.should_run_maintenance()
        await cache.maybe_log_stats()
        assert trim_calls == 1
        assert cache._last_log == 0.0
        assert cache._last_maintenance_attempt > 0.0
        assert not cache.should_run_maintenance()

        await cache.maybe_log_stats()
        assert trim_calls == 1
        assert cache.should_run_maintenance(now=cache._last_maintenance_attempt + 30.0)

    trio.run(exercise)
