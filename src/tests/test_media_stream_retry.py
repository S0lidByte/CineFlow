"""Regression tests for streaming reliability and retry behavior (PR 2.2 / D101).

Covers:
1. Bug A — Threshold-gated healthy progress reset for ``attempt_count`` in
   ``MediaStream.run()``: survives >4 cumulative recoverable errors separated by
   >= 16 MiB healthy transfers without infinite 0-byte reconnect storms.
2. Bug B — Mid-stream ``HTTP 503 SERVICE_UNAVAILABLE`` after refresh fallback:
   stays recoverable (``RecoverableMediaStreamException``) when bytes have
   already been transferred, while preserving cold-start/dead-URL 503 failure
   and one-shot URL refresh semantics in ``establish_connection()``.
3. Bug C — ``_is_transient_ready()`` filtering on ``ahead`` prefetch targets
   without spinning inside ``_run_opportunistic_prefetch()``, plus URL refresh
   propagation when prefetch stops on an empty-data response.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import trio
import trio_util
from kink import di
from ordered_set import OrderedSet

from program.services.filesystem.vfs import VFSDatabase
from program.services.filesystem.vfs.db import GetEntryByOriginalFilenameResult
from program.services.streaming.cache import Cache, CacheConfig
from program.services.streaming.chunker import ChunkCacheNotifier
from program.services.streaming.exceptions import (
    DebridServiceLinkUnavailable,
    DebridServiceUnableToConnectException,
    FatalMediaStreamException,
    RecoverableMediaStreamException,
)
from program.services.streaming.media_stream import MediaStream
from program.services.streaming.recent_reads import Read


@pytest.fixture(autouse=True)
def _restore_di():
    """Restore kink DI singletons touched by stream tests."""
    keys = (Cache, ChunkCacheNotifier, VFSDatabase)
    saved = {k: di[k] for k in keys if k in di}
    yield
    for k in keys:
        if k in saved:
            di[k] = saved[k]
        elif k in di:
            del di._services[k]  # type: ignore[attr-defined]


def _make_runnable_stream(
    tmp_path: Path,
    nursery: trio.Nursery,
    *,
    chunk_size: int = 4 * 1024 * 1024,
    file_size: int = 128 * 1024 * 1024,
) -> MediaStream:
    """Construct a MediaStream backed by a real disk Cache for Trio runtime tests."""
    di[Cache] = Cache(
        cfg=CacheConfig(
            cache_dir=tmp_path / "cache",
            max_size_bytes=256 * 1024 * 1024,
            metrics_enabled=False,
        )
    )
    di[ChunkCacheNotifier] = ChunkCacheNotifier()
    vfs_db = MagicMock(spec=VFSDatabase)
    vfs_db.get_entry_by_original_filename.return_value = (
        GetEntryByOriginalFilenameResult(
            original_filename="movie.mkv",
            download_url="https://provider.example/dl",
            unrestricted_url="https://cdn.example/a",
            provider="realdebrid",
            provider_download_id="dl-1",
            size=file_size,
            created="2026-01-01T00:00:00",
            modified="2026-01-01T00:00:00",
            entry_type="media",
        )
    )
    di[VFSDatabase] = vfs_db

    stream = MediaStream(
        fh=101,
        file_size=file_size,
        path="/movies/movie.mkv",
        original_filename="movie.mkv",
        nursery=nursery,
        provider="realdebrid",
        initial_url="https://cdn.example/a",
        bitrate=40_000_000,
    )
    from dataclasses import replace

    stream.config = replace(
        stream.config,
        chunk_size=chunk_size,
        prefetch_chunks=4,
        activity_timeout_seconds=60,
        chunk_wait_timeout_seconds=10,
    )
    stream.chunker.chunk_size = chunk_size
    stream.adaptive_prefetch.config.chunk_size_bytes = chunk_size
    return stream


# ---------------------------------------------------------------------------
# Bug A: healthy-progress threshold reset for attempt_count
# ---------------------------------------------------------------------------


def test_run_resets_attempt_count_after_16mib_healthy_progress(
    tmp_path: Path,
) -> None:
    """Stream survives 6 recoverable errors when >= 16 MiB separates each failure."""

    async def exercise() -> None:
        connections_opened = 0

        async with trio.open_nursery() as nursery:
            stream = _make_runnable_stream(tmp_path, nursery)
            stream._retry_with_backoff = AsyncMock(  # type: ignore[method-assign]
                side_effect=lambda attempt, max_attempts, _b: attempt < max_attempts - 1
            )

            @asynccontextmanager
            async def fake_manage_connection(*, position: int):
                nonlocal connections_opened
                connections_opened += 1
                # First 6 connections each deliver 16 MiB cleanly, then fail on the
                # response-body/connect boundary via RecoverableMediaStreamException.
                if connections_opened <= 6:
                    stream.session_statistics.bytes_transferred += 16 * 1024 * 1024
                    raise RecoverableMediaStreamException(
                        httpx.ReadError("transient CDN drop")
                    )
                # 7th connection succeeds and kills stream cleanly so run() exits.
                stream.is_killed.value = True
                yield SimpleNamespace(
                    current_read_position=position,
                    seek_range=None,
                    seek_required=trio_util.AsyncBool(False),
                    pending_body=b"",
                    response=SimpleNamespace(
                        request=SimpleNamespace(url=stream.target_url.value),
                        is_closed=False,
                    ),
                )

            stream.manage_connection = fake_manage_connection  # type: ignore[method-assign]

            with trio.fail_after(3):
                await stream.run(stream.config.header_size)

            assert connections_opened == 7
            assert stream._stream_error.value is None

    trio.run(exercise)


def test_run_stops_after_4_consecutive_errors_without_healthy_progress(
    tmp_path: Path,
) -> None:
    """Without >= 16 MiB healthy progress, 4 consecutive errors must terminate run()."""

    async def exercise() -> None:
        connections_opened = 0

        async with trio.open_nursery() as nursery:
            stream = _make_runnable_stream(tmp_path, nursery)
            stream._retry_with_backoff = AsyncMock(  # type: ignore[method-assign]
                side_effect=lambda attempt, max_attempts, _b: attempt < max_attempts - 1
            )
            stream._recover_transport_url = AsyncMock(return_value=False)  # type: ignore[method-assign]

            @asynccontextmanager
            async def failing_manage_connection(*, position: int):
                nonlocal connections_opened
                connections_opened += 1
                # Transfer only 1 MiB (< 16 MiB threshold) before failing.
                stream.session_statistics.bytes_transferred += 1024 * 1024
                raise RecoverableMediaStreamException(
                    httpx.ReadError("persistent dead host")
                )
                yield  # pragma: no cover

            stream.manage_connection = failing_manage_connection  # type: ignore[method-assign]

            with trio.fail_after(3):
                await stream.run(stream.config.header_size)

            # attempt 0, 1, 2 retry -> attempt 3 fails backoff and exits (4 connections total)
            assert connections_opened == 4
            assert isinstance(stream._stream_error.value, httpx.ReadError)

    trio.run(exercise)


# ---------------------------------------------------------------------------
# Bug B: Mid-stream HTTP 503 is recoverable; cold-start 503 remains fatal
# ---------------------------------------------------------------------------


def _make_503_unable_exception() -> DebridServiceUnableToConnectException:
    req = httpx.Request("GET", "https://cdn.example/a")
    resp = httpx.Response(HTTPStatus.SERVICE_UNAVAILABLE, request=req)
    status_err = httpx.HTTPStatusError("HTTP 503", request=req, response=resp)
    unable = DebridServiceUnableToConnectException(provider="realdebrid")
    unable.__cause__ = status_err
    return unable


def test_manage_connection_treats_midstream_503_as_recoverable(
    tmp_path: Path,
) -> None:
    """When bytes_transferred > 0, HTTP 503 after refresh raises RecoverableMediaStreamException."""

    async def exercise() -> None:
        async with trio.open_nursery() as nursery:
            stream = _make_runnable_stream(tmp_path, nursery)
            stream.session_statistics.bytes_transferred = 4 * 1024 * 1024

            @asynccontextmanager
            async def failing_connect(*, position: int):
                raise _make_503_unable_exception()
                yield  # pragma: no cover

            stream.connect = failing_connect  # type: ignore[method-assign]

            with pytest.raises(RecoverableMediaStreamException):
                async with stream.manage_connection(position=4 * 1024 * 1024):
                    pass

    trio.run(exercise)


def test_manage_connection_keeps_cold_start_503_fatal(tmp_path: Path) -> None:
    """At bytes_transferred == 0, unresolved HTTP 503 remains FatalMediaStreamException."""

    async def exercise() -> None:
        async with trio.open_nursery() as nursery:
            stream = _make_runnable_stream(tmp_path, nursery)
            stream.session_statistics.bytes_transferred = 0

            @asynccontextmanager
            async def failing_connect(*, position: int):
                raise _make_503_unable_exception()
                yield  # pragma: no cover

            stream.connect = failing_connect  # type: ignore[method-assign]

            with pytest.raises(FatalMediaStreamException):
                async with stream.manage_connection(position=0):
                    pass

    trio.run(exercise)


# ---------------------------------------------------------------------------
# Bug C: READY_TRANSIENT filtering on ahead prefetch + refresh propagation
# ---------------------------------------------------------------------------


def test_run_skips_ready_transient_ahead_chunks_without_reseeking(
    tmp_path: Path,
) -> None:
    """If ahead[0] is already READY_TRANSIENT, sequential prefetch skips it without re-fetching."""

    async def exercise() -> None:
        async with trio.open_nursery() as nursery:
            stream = _make_runnable_stream(tmp_path, nursery)
            start = stream.config.header_size
            first_prefetch = stream.chunker.get_chunk_range(
                position=start + stream.config.chunk_size
            ).first_chunk
            second_prefetch = stream.chunker.get_chunk_range(
                position=start + 2 * stream.config.chunk_size
            ).first_chunk
            # Pretend chunk 1 is cached, chunk 2 was transiently published in RAM,
            # and connection tip is already at chunk 3.
            await di[Cache].put(
                cache_key=stream.file_metadata.original_filename,
                start=start,
                data=b"a" * stream.config.chunk_size,
            )
            await stream._delivery_registry.publish(
                first_prefetch.start, b"b" * first_prefetch.size
            )

            assert not first_prefetch.is_cached.value
            assert stream._is_transient_ready(first_prefetch.start)

            raw_ahead = stream.chunker.get_prefetch_uncached(
                after_end=start + 128 * 1024 - 1,
                count=2,
            )
            assert first_prefetch in raw_ahead
            filtered = OrderedSet(
                c for c in raw_ahead if not stream._is_transient_ready(c.start)
            )
            assert first_prefetch not in filtered
            assert second_prefetch in filtered

            # Exercise _run_opportunistic_prefetch() directly with consumer_end right
            # before chunk B (`first_prefetch`) and connection tip already at chunk C
            # (`second_prefetch`): rebuilding candidates via get_prefetch_uncached()
            # must preserve the _is_transient_ready() filter so chunk B is skipped
            # and never triggers a backward reconnect.
            stream._consumer_end = first_prefetch.start - 1
            stream._active_stream_connection = SimpleNamespace(
                current_read_position=second_prefetch.start,
                seek_required=trio_util.AsyncBool(False),
            )
            fetched_starts: list[int] = []

            async def fake_process_chunks(
                batch: OrderedSet,
                *,
                is_prefetch: bool = False,
                prefetch_gen: int | None = None,
            ) -> None:
                assert is_prefetch
                for chunk in batch:
                    fetched_starts.append(chunk.start)
                    chunk.is_cached.value = True
                # Stop after verifying the first rebuilt selection.
                stream.is_killed.value = True

            ok = await stream._run_opportunistic_prefetch(
                filtered,
                fake_process_chunks,
                label="Prefetch",
                prefetch_gen=stream.adaptive_prefetch.current_generation,
            )
            assert ok is True
            assert fetched_starts == [second_prefetch.start]
            assert first_prefetch.start not in fetched_starts
            assert not stream._active_stream_connection.seek_required.value

            nursery.cancel_scope.cancel()

    trio.run(exercise)


def test_run_pre_reconnect_refresh_link_unavailable_publishes_stream_error(
    tmp_path: Path,
) -> None:
    """DebridServiceLinkUnavailable during pre-reconnect _refresh_download_url() must not crash the nursery."""

    async def exercise() -> None:
        async with trio.open_nursery() as nursery:
            stream = _make_runnable_stream(tmp_path, nursery)
            start = stream.config.header_size
            first_prefetch = stream.chunker.get_chunk_range(
                position=start + stream.config.chunk_size
            ).first_chunk
            # Prime header chunk and register a body demand read at chunk 1 so
            # the first connection serves chunk 1 and attempts prefetch of chunk 2.
            await di[Cache].put(
                cache_key=stream.file_metadata.original_filename,
                start=start,
                data=b"a" * stream.config.chunk_size,
            )

            async def failing_refresh(*_args, **_kwargs) -> bool:
                raise DebridServiceLinkUnavailable(
                    provider="realdebrid",
                    link="https://cdn.example/a",
                )

            stream._refresh_download_url = failing_refresh  # type: ignore[method-assign]

            async def empty_reader():
                if False:
                    yield b""

            connections = 0

            @asynccontextmanager
            async def empty_prefetch_manage_connection(*, position: int):
                nonlocal connections
                connections += 1
                yield SimpleNamespace(
                    current_read_position=first_prefetch.start,
                    seek_range=None,
                    seek_required=trio_util.AsyncBool(False),
                    pending_body=b"",
                    reader=empty_reader(),
                    response=SimpleNamespace(
                        request=SimpleNamespace(url=stream.target_url.value),
                        is_closed=False,
                    ),
                )

            stream.manage_connection = empty_prefetch_manage_connection  # type: ignore[method-assign]

            # Mark consumer_end just before first_prefetch so run() immediately
            # attempts prefetch on first_prefetch, gets empty bytes -> sets
            # needs_url_refresh = True, exits manage_connection() cleanly, and
            # calls _refresh_download_url() at the top of the next iteration.
            chunk1_range = stream.chunker.get_chunk_range(
                position=start, size=stream.config.chunk_size
            )
            chunk1_range.first_chunk.is_cached.value = True
            stream.recent_reads.current_read.value = Read(
                chunk_range=chunk1_range,
                read_type="body_read",
            )
            stream._consumer_end = first_prefetch.start - 1

            with trio.fail_after(3):
                await nursery.start(stream.run, first_prefetch.start)

            # Give the stream task a moment to process the prefetch EOF + refresh failure.
            for _ in range(50):
                if stream._stream_error.value is not None:
                    break
                await trio.sleep(0.01)

            assert connections == 1
            assert isinstance(stream._stream_error.value, DebridServiceLinkUnavailable)

    trio.run(exercise)
