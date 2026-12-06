"""Regression tests for Real-Debrid 429 burst pacing and CircuitBreaker stability."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pytest
from loguru import logger

from program.media.item import Movie
from program.media.stream import Stream
from program.services.downloaders import Downloader
from program.services.downloaders.realdebrid import RealDebridAPI, RealDebridDownloader
from program.utils.request import (
    CircuitBreaker,
    CircuitBreakerOpen,
    SmartSession,
    TokenBucket,
)
from tests.test_requests import FakeClock


def test_circuit_breaker_expires_stale_failures_and_resets_after_healthy_streak(
    monkeypatch,
):
    """Isolated transient failures far apart or followed by healthy calls must not accumulate to trip OPEN."""
    import program.utils.request as request_mod

    clock = FakeClock(start=100.0)
    monkeypatch.setattr(request_mod.time, "monotonic", clock.monotonic, raising=True)

    breaker = CircuitBreaker(
        failure_threshold=5,
        recovery_time=30,
        name="api.real-debrid.com",
    )

    # 4 isolated failures spaced 120s apart (with healthy traffic in between) must NOT
    # stay sticky forever and trip on a 5th failure hours later.
    for _ in range(4):
        permit = breaker.before_request()
        breaker.after_request(False, permit)
        clock.t += 120.0
        ok_permit = breaker.before_request()
        breaker.after_request(True, ok_permit)

    # A single later failure after healthy intervals must remain CLOSED
    late_permit = breaker.before_request()
    breaker.after_request(False, late_permit)
    assert breaker.state == "CLOSED"
    assert breaker.failures == 1

    # An interrupted healthy streak (4 ok -> 1 fail -> 4 ok) must NOT wipe failures
    for _ in range(4):
        breaker.after_request(True, breaker.before_request())
    assert breaker.failures == 1
    breaker.after_request(False, breaker.before_request())
    assert breaker.failures == 2
    for _ in range(4):
        breaker.after_request(True, breaker.before_request())
    assert breaker.failures == 2

    # 5 consecutive healthy successes reset remaining closed failures cleanly
    breaker.after_request(True, breaker.before_request())
    assert breaker.failures == 0
    assert breaker.state == "CLOSED"


def test_circuit_breaker_burst_within_window_still_trips_open(monkeypatch):
    """5 failures within failure_window with fewer than threshold consecutive successes still trip OPEN."""
    import program.utils.request as request_mod

    clock = FakeClock(start=200.0)
    monkeypatch.setattr(request_mod.time, "monotonic", clock.monotonic, raising=True)

    breaker = CircuitBreaker(
        failure_threshold=5,
        recovery_time=30,
        name="api.real-debrid.com",
    )

    for i in range(4):
        breaker.after_request(False, breaker.before_request())
        clock.t += 5.0
        if i % 2 == 0:
            breaker.after_request(True, breaker.before_request())

    assert breaker.state == "CLOSED"
    assert breaker.failures == 4

    breaker.after_request(False, breaker.before_request())
    assert breaker.state == "OPEN"


def test_token_bucket_penalize_pauses_and_drains_on_zero_delay(monkeypatch):
    """429 penalty must drain burst tokens even on delay=0 and pause subsequent waiters when delay>0."""
    import program.utils.request as request_mod

    clock = FakeClock(start=50.0)
    monkeypatch.setattr(request_mod.time, "monotonic", clock.monotonic, raising=True)
    monkeypatch.setattr(request_mod.time, "sleep", clock.sleep, raising=True)

    bucket = TokenBucket(rate=10.0, capacity=10.0, name="api.real-debrid.com")
    assert bucket.consume(1) is True
    assert bucket.tokens == pytest.approx(9.0)

    # Retry-After: 0 must still drain remaining burst tokens
    bucket.penalize(0.0)
    assert bucket.tokens == 0.0
    assert bucket.consume(1) is False

    bucket.penalize(5.0)
    assert bucket.consume(1) is False

    acquired = bucket.wait()
    assert acquired is True
    assert clock.monotonic() >= 55.0


def test_429_penalizes_shared_limiter_and_reacquires_token_on_retry(monkeypatch):
    """pace_retries=True must penalize shared TokenBucket and re-acquire a fresh token on retry."""
    import program.utils.request as request_mod

    clock = FakeClock(start=10.0)
    monkeypatch.setattr(request_mod.time, "monotonic", clock.monotonic, raising=True)
    monkeypatch.setattr(request_mod.time, "sleep", clock.sleep, raising=True)

    session = SmartSession(
        rate_limits={"api.real-debrid.com": {"rate": 5.0, "capacity": 5}},
        retries=1,
        backoff_factor=1.0,
        pace_retries=True,
    )

    limiter = session.limiters["api.real-debrid.com"]
    wait_calls = Mock(wraps=limiter.wait)
    monkeypatch.setattr(limiter, "wait", wait_calls)

    attempts: list[float] = []

    class RateLimitedClient:
        timeout = httpx.Timeout(5.0)

        def request(self, *args, **kwargs):
            attempts.append(clock.monotonic())
            if len(attempts) == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "4"},
                    request=httpx.Request("GET", args[1]),
                )
            return httpx.Response(
                200,
                json={"ok": True},
                request=httpx.Request("GET", args[1]),
            )

    session._client.close()
    session._client = RateLimitedClient()  # type: ignore[assignment]

    res = session.get("https://api.real-debrid.com/rest/1.0/torrents")
    assert res.status_code == 200
    assert len(attempts) == 2
    assert wait_calls.call_count == 2
    assert attempts[1] - attempts[0] > 4.0
    assert limiter.tokens <= 1.0


def test_realdebrid_api_bounds_burst_capacity_and_isolates_torrent_session():
    """RealDebridAPI bounds torrent probe burst capacity and isolates unrestrict_link."""
    api = RealDebridAPI(api_key="test-key")
    try:
        torrent_session = getattr(api, "torrent_session", None)
        assert isinstance(torrent_session, SmartSession)
        assert torrent_session is not api.session
        assert torrent_session._pace_retries is True

        limiter = torrent_session.limiters["api.real-debrid.com"]
        shared_limiter = api.session.limiters["api.real-debrid.com"]
        assert limiter.capacity <= 10
        assert limiter.rate < 4.2
        assert limiter._parent is shared_limiter
        assert limiter._parent_min_reserve >= 20.0

        # Shared account quota must never exceed 250/min combined: torrent_session stops
        # when shared_limiter drops below its reserve, while interactive session proceeds.
        shared_limiter.tokens = limiter._parent_min_reserve
        assert limiter.wait(tokens=1, deadline=limiter.last_refill + 0.001) is False
        assert shared_limiter.wait(tokens=1) is True

        # Tripping background torrent probing breaker must not block unrestrict_link
        bg_breaker = torrent_session.breakers["api.real-debrid.com"]
        bg_breaker.failure_threshold = 1
        bg_breaker.after_request(False)
        assert bg_breaker.state == "OPEN"

        with patch.object(RealDebridDownloader, "__init__", lambda *_: None):
            downloader = RealDebridDownloader()
            downloader.key = "realdebrid"
            downloader.api = api
            downloader._fair_usage_until = 0.0
            downloader._fair_usage_warned = False

        smart_ok = Mock()
        smart_ok.ok = True
        smart_ok.status_code = 200
        smart_ok.json.return_value = {
            "id": "u1",
            "filename": "movie.mkv",
            "mimeType": "video/x-matroska",
            "filesize": 123456,
            "link": "https://real-debrid.com/d/abc",
            "host": "rd",
            "chunks": 16,
            "download": "https://cdn.example/movie.mkv",
            "streamable": 1,
        }

        with patch.object(api.session, "post", return_value=smart_ok) as mock_post:
            with pytest.raises(CircuitBreakerOpen):
                downloader.get_torrent_info("torrent-123")

            unrestricted = downloader.unrestrict_link("https://real-debrid.com/d/abc")
            assert unrestricted is not None
            assert unrestricted.download == "https://cdn.example/movie.mkv"
            mock_post.assert_called_once()
    finally:
        api.close()


def test_downloader_cooldown_zero_retry_after_and_thread_safe_pop():
    """retry_after_seconds=0.0 stays near 0s (not 60s) and concurrent cooldown pops never crash."""
    try:
        logger.level("DEBRID")
    except ValueError:
        logger.level("DEBRID", no=20)

    with patch.object(Downloader, "__init__", lambda *_: None):
        dl = Downloader()
        dl.initialized = True
        mock_service = Mock()
        mock_service.key = "realdebrid"
        mock_service.initialized = True
        dl.services = {type(mock_service): mock_service}
        dl.initialized_services = [mock_service]
        dl.service = mock_service
        dl._service_cooldowns = {}
        dl.subtitles_enabled = False
        dl._excluded_stream_hashes = {}

    item = Mock(spec=Movie)
    item.id = 999
    item.type = "movie"
    item.log_string = "Test Movie (2026)"
    item.active_stream = None
    item.scraped_at = None
    item.scraped_times = 1
    item.store_state = Mock()
    stream = Mock(spec=Stream)
    stream.infohash = "deadbeef" * 5
    stream.raw_title = "Test.Movie.2026"
    stream.rank = 10
    stream.resolution = "1080p"
    item.streams = [stream]
    item.blacklisted_streams = []
    item.blacklist_stream = Mock()

    # Zero retry_after_seconds must remain within [0, 3.5]s jitter, not jump to 60s
    with patch.object(
        dl,
        "validate_stream_on_service",
        side_effect=CircuitBreakerOpen("api.real-debrid.com", retry_after_seconds=0.0),
    ):
        before = datetime.now()
        results = list(dl.run(item))

    assert len(results) == 1
    cooldown_delta = (dl._service_cooldowns["realdebrid"] - before).total_seconds()
    assert 0.0 <= cooldown_delta <= 4.5

    # Concurrent success pops vs cooldown reads must never raise ValueError/RuntimeError
    def reader_worker():
        with patch.object(
            dl,
            "validate_stream_on_service",
            side_effect=CircuitBreakerOpen(
                "api.real-debrid.com", retry_after_seconds=1.0
            ),
        ):
            for _ in range(10):
                list(dl.run(item))

    def clearer_worker():
        for _ in range(25):
            with dl._get_cooldown_lock():
                dl._service_cooldowns.pop("realdebrid", None)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(reader_worker), pool.submit(clearer_worker)]
        for fut in futures:
            fut.result(timeout=10)
        assert dl._service_cooldowns.get(
            "realdebrid", datetime.now()
        ) >= datetime.now() - timedelta(seconds=5)
