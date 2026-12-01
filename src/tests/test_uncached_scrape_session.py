"""Focused regression tests for uncached manual scraping provider selection and circuit breaker handling."""

from __future__ import annotations

import hashlib
import hmac
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from program.contracts.operation_ledger import OperationLedger
from program.db.base_model import get_base_metadata
from program.media.item import Movie
from program.services.downloaders.alldebrid import AllDebridDownloader
from program.services.downloaders.models import (
    DebridFile,
    TorrentContainer,
    TorrentFile,
    TorrentInfo,
)
from program.services.downloaders.realdebrid import (
    RealDebridDownloader,
    RealDebridTransientError,
)
from program.services.downloaders.realdebrid_transfers import rd_transfers_service
from program.utils.request import CircuitBreakerOpen
from routers import app_router

TEST_BFF_API_KEY = "test-bff-service-key"
TEST_ACTOR_SECRET = "test-actor-context-secret"


def _signed_bff_headers(roles: str = "library:read,media:request") -> dict[str, str]:
    actor_id = "scrape-session-tester"
    actor_client = "cineflow-web-bff"
    timestamp = str(int(datetime.now(UTC).timestamp()))
    payload = json.dumps(
        {
            "actor_id": actor_id,
            "actor_roles": roles,
            "actor_client": actor_client,
            "actor_timestamp": timestamp,
        },
        separators=(",", ":"),
    ).encode()
    signature = hmac.new(
        TEST_ACTOR_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()
    return {
        "x-api-key": TEST_BFF_API_KEY,
        "x-actor-id": actor_id,
        "x-actor-roles": roles,
        "x-actor-client": actor_client,
        "x-actor-timestamp": timestamp,
        "x-actor-signature": signature,
    }


class FakeDownloaderHolder:
    def __init__(self, services_dict, initialized_services):
        self.services = services_dict
        self.initialized_services = initialized_services
        self.service = initialized_services[0] if initialized_services else None
        self._service_cooldowns = {}


@pytest.fixture
def scrape_client(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    get_base_metadata().create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    @contextmanager
    def _test_session():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr("routers.secure.scrape.db_session", _test_session)
    monkeypatch.setattr(
        "program.services.downloaders.realdebrid_transfers.db_session", _test_session
    )
    monkeypatch.setattr("program.contracts.dispatcher.db_session", _test_session)
    monkeypatch.setenv("BFF_API_KEY", TEST_BFF_API_KEY)
    monkeypatch.setenv("ACTOR_CONTEXT_SECRET", TEST_ACTOR_SECRET)

    from routers.secure.scrape import scraping_session_manager

    scraping_session_manager.sessions.clear()
    scraping_session_manager.downloader = None
    rd_transfers_service.invalidate_cache()

    app = FastAPI()
    app.include_router(app_router)
    client = TestClient(app)
    return client, TestingSession


def _make_torrent_info(
    tid: str, name: str = "Test.Movie.2026.mkv", status: str = "downloading"
):
    return TorrentInfo(
        id=tid,
        name=name,
        status=status,
        infohash="1122334455667788990011223344556677889900",
        bytes=1000000000,
        created_at=datetime.now(UTC),
        alternative_filename=name,
        progress=25.0,
        files={
            1: TorrentFile(
                id=1,
                path=f"/{name}",
                bytes=1000000000,
                selected=1,
                download_url="",
            )
        },
        links=[],
    )


def test_uncached_multiple_services_submits_and_retrieves_via_realdebrid(
    scrape_client, monkeypatch
):
    """Uncached result with multiple configured downloaders submits and retrieves metadata using Real-Debrid."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Multi Service Movie", "year": 2026})
        movie.id = 701
        session.add(movie)
        session.commit()

    # Mock AllDebrid as primary service, RealDebrid as secondary
    mock_ad = MagicMock()
    mock_ad.key = "alldebrid"
    mock_ad.initialized = True

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.add_torrent.return_value = "rd-uncached-701"
    mock_rd.get_torrent_info.return_value = _make_torrent_info("rd-uncached-701")
    mock_rd._fair_usage_remaining.return_value = 0.0
    mock_rd.api.session.breakers = {}

    downloader = FakeDownloaderHolder(
        services_dict={AllDebridDownloader: mock_ad, RealDebridDownloader: mock_rd},
        initialized_services=[mock_ad, mock_rd],
    )

    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    # Uncached availability miss
    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(None, "No files found in torrent", None)),
    )

    test_hash = "1122334455667788990011223344556677889900"
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Multi.Service.Movie.mkv"

    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 701, "allow_uncached": True, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["torrent_id"] == "rd-uncached-701"

    # Verify Real-Debrid was called with preserved original magnet URI
    mock_rd.add_torrent.assert_called_once_with(magnet)
    # AllDebrid must NOT be touched for RD uncached submission or metadata
    mock_ad.add_torrent.assert_not_called()
    mock_ad.get_torrent_info.assert_not_called()


def test_open_realdebrid_breaker_no_additional_submission(scrape_client, monkeypatch):
    """OPEN Real-Debrid breaker prevents additional submissions and returns retryable 503."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Breaker Movie", "year": 2026})
        movie.id = 702
        session.add(movie)
        session.commit()

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True

    # Breaker is OPEN
    mock_breaker = MagicMock()
    mock_breaker.check_available.side_effect = CircuitBreakerOpen(
        "api.real-debrid.com", retry_after_seconds=42.0
    )
    mock_rd.api.session.breakers = {"api.real-debrid.com": mock_breaker}

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )

    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(None, "No files found in torrent", None)),
    )

    test_hash = "2233445566778899001122334455667788990011"
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Breaker.Movie.mkv"

    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 702, "allow_uncached": True, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 503
    assert res.headers.get("retry-after") == "42"
    assert "circuit breaker is open" in res.json()["detail"].lower()

    # Crucial: NO submission attempted
    mock_rd.add_torrent.assert_not_called()


def test_transient_429_503_classified_without_blacklisting(scrape_client, monkeypatch):
    """HTTP 429/503 from Real-Debrid is classified as transient retryable without blacklisting."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Rate Limit Movie", "year": 2026})
        movie.id = 703
        session.add(movie)
        session.commit()

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.api.session.breakers = {}
    mock_rd._fair_usage_remaining.return_value = 0.0

    # Simulate 429 during add_torrent
    mock_rd.add_torrent.side_effect = RealDebridTransientError(
        "[429] Too Many Requests", status_code=429, retry_after_seconds=60.0
    )

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(None, "No files found in torrent", None)),
    )

    test_hash = "3344556677889900112233445566778899001122"
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Rate.Limit.Movie.mkv"

    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 703, "allow_uncached": True, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 429
    assert res.headers.get("retry-after") == "60"

    # Verify movie has NO blacklisted streams
    with session_factory() as session:
        item = session.get(Movie, 703)
        assert len(item.blacklisted_streams) == 0


def test_successful_uncached_submission_creates_durable_monitoring(
    scrape_client, monkeypatch
):
    """Successful uncached submission returns correct transfer ID and enqueues outbox polling."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Durable Movie", "year": 2026})
        movie.id = 704
        session.add(movie)
        session.commit()

    test_hash = "4455667788990011223344556677889900112233"
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Durable.Movie.mkv"

    mock_info = _make_torrent_info(
        "rd-durable-704", name="Durable.Movie.mkv", status="waiting_files_selection"
    )

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.api.session.breakers = {}
    mock_rd._fair_usage_remaining.return_value = 0.0
    mock_rd.add_torrent.return_value = "rd-durable-704"
    mock_rd.get_torrent_info.return_value = mock_info

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(None, "No files found in torrent", None)),
    )

    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 704, "allow_uncached": True, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["torrent_id"] == "rd-durable-704"

    # Verify durable monitoring in database
    with session_factory() as session:
        item = session.get(Movie, 704)
        assert item.active_stream is not None
        assert item.active_stream.id == "rd-durable-704"
        assert item.active_stream.infohash == test_hash

        op = (
            session.query(OperationLedger)
            .filter(OperationLedger.media_item_id == 704)
            .first()
        )
        assert op is not None
        assert op.operation_type == "realdebrid.poll_transfer"
        assert op.status == "pending"
        assert op.payload["torrent_id"] == "rd-durable-704"


def test_cached_manual_session_workflow_preserved(scrape_client, monkeypatch):
    """Cached manual-session workflow behaviour is preserved and bypasses cloud submission."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Cached Movie", "year": 2026})
        movie.id = 705
        session.add(movie)
        session.commit()

    test_hash = "5566778899001122334455667788990011223344"
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Cached.Movie.mkv"

    cached_file = DebridFile.create(
        path="/Cached.Movie.mkv",
        filename="Cached.Movie.mkv",
        filesize_bytes=2000000000,
        filetype="movie",
        file_id=1,
    )
    cached_container = TorrentContainer(
        infohash=test_hash,
        files=[cached_file],
        torrent_id="cached-container-id",
        torrent_info=None,
    )

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.get_torrent_info.return_value = _make_torrent_info(
        "cached-container-id", name="Cached.Movie.mkv"
    )

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(cached_container, None, mock_rd)),
    )

    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 705, "allow_uncached": False, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["session_id"] is not None
    assert len(data["parsed_files"]) > 0

    # Crucial: NO uncached submission called
    mock_rd.add_torrent.assert_not_called()


def test_failure_after_remote_creation_cleans_up_created_transfer_only(
    scrape_client, monkeypatch
):
    """Failure during database persistence deletes only the newly created remote transfer and returns 500."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Rollback Movie", "year": 2026})
        movie.id = 706
        session.add(movie)
        session.commit()

    test_hash = "6677889900112233445566778899001122334455"
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Rollback.Movie.mkv"

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.api.session.breakers = {}
    mock_rd._fair_usage_remaining.return_value = 0.0
    mock_rd.add_torrent.return_value = "rd-cleanup-706"
    mock_rd.get_torrent_info.return_value = _make_torrent_info("rd-cleanup-706")

    # Simulate database failure during submit_transfer association
    original_get = session_factory().get

    def fail_get(model, ident):
        if ident == 706 and model == Movie:
            raise RuntimeError("Database failure after remote transfer created")
        return original_get(model, ident)

    with patch("sqlalchemy.orm.Session.get", side_effect=fail_get):
        downloader = FakeDownloaderHolder(
            services_dict={RealDebridDownloader: mock_rd},
            initialized_services=[mock_rd],
        )
        mock_prog = MagicMock()
        mock_prog.services.downloader = downloader
        monkeypatch.setattr(
            "routers.secure.scrape.di",
            {__import__("program.program").program.Program: mock_prog},
        )

        monkeypatch.setattr(
            "routers.secure.scrape.resolve_torrent_container",
            AsyncMock(return_value=(None, "No files found in torrent", None)),
        )

        res = client.post(
            "/api/v1/scrape/start_session",
            params={"item_id": 706, "allow_uncached": True, "magnet": magnet},
            headers=_signed_bff_headers(),
        )
        assert res.status_code == 500
        # The created transfer was deleted to avoid leaving orphaned remote transfers
        mock_rd.delete_torrent.assert_called_once_with("rd-cleanup-706")


@pytest.mark.asyncio
async def test_resolve_torrent_container_fallback_rejects_uncached_and_cleans_up():
    """Fallback probe in resolve_torrent_container rejects uncached status and cleans up probe torrent."""
    from routers.secure.scrape import resolve_torrent_container

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    # Instant availability returns None (cache miss)
    mock_rd.get_instant_availability.return_value = None
    # Fallback probe adds torrent temporarily
    mock_rd.add_torrent.return_value = "probe-tid-999"
    # Info has files but status is "downloading" (NOT "downloaded")
    mock_rd.get_torrent_info.return_value = _make_torrent_info(
        "probe-tid-999", name="Uncached.Probe.2026.mkv", status="downloading"
    )

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )

    test_hash = "a" * 40
    container, error, used_service = await resolve_torrent_container(
        test_hash, downloader, item_type="movie"
    )

    assert container is None
    assert error is not None
    assert "not cached on realdebrid" in error.lower()
    # Ensure probe torrent was deleted immediately
    mock_rd.delete_torrent.assert_called_once_with("probe-tid-999")


def test_submit_transfer_empty_title_fallback(scrape_client):
    """submit_transfer handles empty or None title from Real-Debrid during magnet conversion without TypeError."""
    _, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Fallback Title Movie", "year": 2026})
        movie.id = 801
        session.add(movie)
        session.commit()

    test_hash = "b" * 40
    magnet = f"magnet:?xt=urn:btih:{test_hash}"

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.add_torrent.return_value = "rd-empty-title-801"
    # Simulate torrent info during early magnet conversion: name is empty string
    info_empty_name = _make_torrent_info(
        "rd-empty-title-801", name="", status="magnet_conversion"
    )
    mock_rd.get_torrent_info.return_value = info_empty_name
    mock_rd.select_files = MagicMock()

    res = rd_transfers_service.submit_transfer(
        magnet_or_infohash=magnet,
        media_item_id=801,
        rd=mock_rd,
    )

    assert res.success is True
    assert res.transfer_id == "rd-empty-title-801"
    assert res.torrent_info.status == "magnet_conversion"


def test_real_resolve_torrent_container_integrated_with_start_session_uncached(
    scrape_client, monkeypatch
):
    """End-to-end integration: unmocked resolve_torrent_container correctly rejects uncached and routes to submit_transfer."""
    client, session_factory = scrape_client

    with session_factory() as session:
        movie = Movie({"title": "Uncached Integration Movie", "year": 2026})
        movie.id = 901
        session.add(movie)
        session.commit()

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.get_instant_availability.return_value = None
    # For probe and submit
    mock_rd.add_torrent.side_effect = ["probe-tid-901", "submit-tid-901"]
    mock_rd.get_torrent_info.side_effect = [
        _make_torrent_info("probe-tid-901", status="downloading"),  # probe check
        _make_torrent_info("submit-tid-901", status="downloading"),  # submit info
    ]
    mock_rd._fair_usage_remaining.return_value = 0.0
    mock_rd.api.session.breakers = {}

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )

    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    test_hash = "c" * 40
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Uncached.Integration.Movie.mkv"

    # NOTE: resolve_torrent_container is NOT mocked here!
    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 901, "allow_uncached": True, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["containers"] is None
    assert data["parsed_files"] == []
    assert data["torrent_id"] == "submit-tid-901"
    assert "queued for cloud download" in data["message"].lower()


def test_uncached_queued_transfer_not_deleted_after_session_expiry(
    scrape_client, monkeypatch
):
    """Queued uncached cloud transfers must not be deleted when manual session TTL expires (NEW-C1)."""
    from datetime import timedelta

    from routers.secure.scrape import scraping_session_manager

    client, session_factory = scrape_client
    scraping_session_manager.sessions.clear()

    with session_factory() as session:
        movie = Movie({"title": "Expiry Safe Movie", "year": 2026})
        movie.id = 707
        session.add(movie)
        session.commit()

    test_hash = "d" * 40
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Expiry.Safe.Movie.mkv"

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.api.session.breakers = {}
    mock_rd._fair_usage_remaining.return_value = 0.0
    mock_rd.add_torrent.return_value = "rd-keep-707"
    mock_rd.get_torrent_info.return_value = _make_torrent_info(
        "rd-keep-707", name="Expiry.Safe.Movie.mkv", status="downloading"
    )

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )
    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(None, "No files found in torrent", None)),
    )

    res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 707, "allow_uncached": True, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert res.status_code == 200, res.text
    queued_session_id = res.json()["session_id"]

    # Handed-off cloud transfer session is registered, rejects manual selection
    # actions cleanly with 400, and survives 5-minute TTL expiry without deletion.
    assert queued_session_id in scraping_session_manager.sessions

    invalid_action_res = client.post(
        f"/api/v1/scrape/session/{queued_session_id}",
        json={"action": "complete"},
        headers=_signed_bff_headers(),
    )
    assert invalid_action_res.status_code == 400

    # Expire the queued uncached session and trigger Starlette BackgroundTasks via 200 OK
    past = datetime.now() - timedelta(minutes=10)
    scraping_session_manager.sessions[queued_session_id].expires_at = past

    with session_factory() as session:
        movie2 = Movie({"title": "Second Movie", "year": 2026})
        movie2.id = 708
        session.add(movie2)
        session.commit()

    second_hash = "e" * 40
    mock_rd.add_torrent.return_value = "rd-second-708"
    mock_rd.get_torrent_info.return_value = _make_torrent_info(
        "rd-second-708", name="Second.Movie.mkv", status="downloading"
    )
    second_res = client.post(
        "/api/v1/scrape/start_session",
        params={
            "item_id": 708,
            "allow_uncached": True,
            "magnet": f"magnet:?xt=urn:btih:{second_hash}&dn=Second.Movie.mkv",
        },
        headers=_signed_bff_headers(),
    )
    assert second_res.status_code == 200, second_res.text
    assert queued_session_id not in scraping_session_manager.sessions

    # Direct synchronous expiry via get_session must also preserve remote torrent
    sync_defense = scraping_session_manager.create_session(
        707,
        test_hash,
        downloader_service=mock_rd.key,
        is_queued_uncached=True,
        register=True,
    )
    sync_defense.torrent_id = "rd-keep-707"
    sync_defense.expires_at = past
    assert scraping_session_manager.get_session(sync_defense.id) is None

    mock_rd.delete_torrent.assert_not_called()

    # Explicit abort by media:request user on active queued session delegates cleanly to cancel_transfer
    active_second_session_id = second_res.json()["session_id"]
    with patch.object(
        rd_transfers_service,
        "cancel_transfer",
        return_value=MagicMock(success=True, message="Cancelled"),
    ) as mock_cancel:
        abort_res = client.post(
            f"/api/v1/scrape/session/{active_second_session_id}",
            json={"action": "abort"},
            headers=_signed_bff_headers(),
        )
    assert abort_res.status_code == 200, abort_res.text
    mock_cancel.assert_called_once_with("rd-second-708")
    assert active_second_session_id not in scraping_session_manager.sessions


def test_cached_select_files_returns_cached_download_type(scrape_client, monkeypatch):
    """Selecting file IDs present in session cached container returns download_type='cached' (H5)."""
    from routers.secure.scrape import scraping_session_manager

    client, session_factory = scrape_client
    scraping_session_manager.sessions.clear()

    with session_factory() as session:
        movie = Movie({"title": "Cached Select Movie", "year": 2026})
        movie.id = 709
        session.add(movie)
        session.commit()

    test_hash = "f" * 40
    magnet = f"magnet:?xt=urn:btih:{test_hash}&dn=Cached.Select.Movie.mkv"

    cached_file_1 = DebridFile.create(
        path="/Cached.Select.Movie.mkv",
        filename="Cached.Select.Movie.mkv",
        filesize_bytes=2_000_000_000,
        filetype="movie",
        file_id=1,
    )
    cached_file_2 = DebridFile.create(
        path="/Cached.Select.Movie.Extras.mkv",
        filename="Cached.Select.Movie.Extras.mkv",
        filesize_bytes=1_200_000_000,
        filetype="movie",
        file_id=2,
    )
    cached_container = TorrentContainer(
        infohash=test_hash,
        files=[cached_file_1, cached_file_2],
        torrent_id="cached-select-709",
        torrent_info=None,
    )

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.get_torrent_info.return_value = _make_torrent_info(
        "cached-select-709", name="Cached.Select.Movie.mkv", status="downloaded"
    )
    mock_rd.select_files = MagicMock()

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )
    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(cached_container, None, mock_rd)),
    )

    start_res = client.post(
        "/api/v1/scrape/start_session",
        params={"item_id": 709, "allow_uncached": False, "magnet": magnet},
        headers=_signed_bff_headers(),
    )
    assert start_res.status_code == 200, start_res.text
    session_id = start_res.json()["session_id"]

    # Subset of cached file IDs reports cached
    select_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={
            "action": "select_files",
            "files": {
                "1": {
                    "file_id": 1,
                    "filename": "Cached.Select.Movie.mkv",
                    "filesize": 2_000_000_000,
                }
            },
        },
        headers=_signed_bff_headers(),
    )
    assert select_res.status_code == 200, select_res.text
    assert select_res.json()["download_type"] == "cached"

    # Empty selection must return 400 and avoid RealDebrid select_files(..., []) == "all"
    empty_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={"action": "select_files", "files": {}},
        headers=_signed_bff_headers(),
    )
    assert empty_res.status_code == 400

    # Non-digit keys and key/file_id mismatches must return 400
    invalid_key_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={
            "action": "select_files",
            "files": {
                "abc": {
                    "file_id": 1,
                    "filename": "Cached.Select.Movie.mkv",
                    "filesize": 2_000_000_000,
                }
            },
        },
        headers=_signed_bff_headers(),
    )
    assert invalid_key_res.status_code == 400

    mismatch_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={
            "action": "select_files",
            "files": {
                "1": {
                    "file_id": 99,
                    "filename": "Other.mkv",
                    "filesize": 1_500_000_000,
                }
            },
        },
        headers=_signed_bff_headers(),
    )
    assert mismatch_res.status_code == 400

    # Unknown or mixed valid+unknown file IDs report uncached
    miss_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={
            "action": "select_files",
            "files": {
                "1": {
                    "file_id": 1,
                    "filename": "Cached.Select.Movie.mkv",
                    "filesize": 2_000_000_000,
                },
                "99": {
                    "file_id": 99,
                    "filename": "Other.mkv",
                    "filesize": 1_500_000_000,
                },
            },
        },
        headers=_signed_bff_headers(),
    )
    assert miss_res.status_code == 200, miss_res.text
    assert miss_res.json()["download_type"] == "uncached"

    assert cached_container.contains_file_ids([1]) is True
    assert cached_container.contains_file_ids([1, 2]) is True
    assert cached_container.contains_file_ids([]) is False
    assert cached_container.contains_file_ids([1, 99]) is False
    empty_container = TorrentContainer(infohash=test_hash, files=[])
    assert empty_container.contains_file_ids([1]) is False
    alldebrid_none_ids = TorrentContainer(
        infohash=test_hash,
        files=[
            DebridFile.create(
                path="/NoId.mkv",
                filename="NoId.mkv",
                filesize_bytes=2_000_000_000,
                filetype="movie",
                file_id=None,
            )
        ],
    )
    assert alldebrid_none_ids.contains_file_ids([1]) is False
    zero_id_container = TorrentContainer(
        infohash=test_hash,
        files=[
            DebridFile.create(
                path="/ZeroId.mkv",
                filename="ZeroId.mkv",
                filesize_bytes=2_000_000_000,
                filetype="movie",
                file_id=0,
            )
        ],
    )
    assert zero_id_container.contains_file_ids([0]) is True


def test_expired_cached_session_still_cleans_up_torrent(scrape_client, monkeypatch):
    """Regular cached manual sessions continue deleting orphaned torrents on expiry."""
    from datetime import timedelta

    from routers.secure.scrape import scraping_session_manager

    client, session_factory = scrape_client
    with session_factory() as session:
        movie = Movie({"title": "Normal Cached Expiry", "year": 2026})
        movie.id = 710
        session.add(movie)
        session.commit()

    mock_rd = MagicMock()
    mock_rd.key = "realdebrid"
    mock_rd.initialized = True
    mock_rd.delete_torrent = MagicMock()

    downloader = FakeDownloaderHolder(
        services_dict={RealDebridDownloader: mock_rd},
        initialized_services=[mock_rd],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )

    from routers.secure.scrape import initialize_downloader

    initialize_downloader(downloader)
    normal_session = scraping_session_manager.create_session(
        710, "0" * 40, downloader_service="realdebrid"
    )
    normal_session.torrent_id = "rd-normal-710"
    normal_session.expires_at = datetime.now() - timedelta(minutes=6)
    assert scraping_session_manager.get_session(normal_session.id) is None
    mock_rd.delete_torrent.assert_called_once_with("rd-normal-710")


def test_alldebrid_idless_select_files_succeeds_and_reports_cached(
    scrape_client, monkeypatch
):
    """AllDebrid cached files have file_id=None and support filename-keyed selection without HTTP 400."""
    from routers.secure.scrape import scraping_session_manager

    client, session_factory = scrape_client
    with session_factory() as session:
        movie = Movie({"title": "AllDebrid Cached Movie", "year": 2026})
        movie.id = 711
        session.add(movie)
        session.commit()

    test_hash = "9" * 40
    ad_file = DebridFile.create(
        path="/AllDebrid.Cached.Movie.mkv",
        filename="AllDebrid.Cached.Movie.mkv",
        filesize_bytes=2_100_000_000,
        filetype="movie",
        file_id=None,
    )
    ad_container = TorrentContainer(
        infohash=test_hash,
        files=[ad_file],
        torrent_id=71101,
        torrent_info=None,
    )

    mock_ad = MagicMock()
    mock_ad.key = "alldebrid"
    mock_ad.initialized = True
    mock_ad.get_torrent_info.return_value = _make_torrent_info(
        "71101", name="AllDebrid.Cached.Movie.mkv", status="ready"
    )
    mock_ad.select_files = MagicMock()

    downloader = FakeDownloaderHolder(
        services_dict={AllDebridDownloader: mock_ad},
        initialized_services=[mock_ad],
    )
    mock_prog = MagicMock()
    mock_prog.services.downloader = downloader
    monkeypatch.setattr(
        "routers.secure.scrape.di",
        {__import__("program.program").program.Program: mock_prog},
    )
    monkeypatch.setattr(
        "routers.secure.scrape.resolve_torrent_container",
        AsyncMock(return_value=(ad_container, None, mock_ad)),
    )

    start_res = client.post(
        "/api/v1/scrape/start_session",
        params={
            "item_id": 711,
            "allow_uncached": False,
            "magnet": f"magnet:?xt=urn:btih:{test_hash}&dn=AllDebrid.Cached.Movie.mkv",
        },
        headers=_signed_bff_headers(),
    )
    assert start_res.status_code == 200, start_res.text
    session_id = start_res.json()["session_id"]

    select_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={
            "action": "select_files",
            "files": {
                "AllDebrid.Cached.Movie.mkv": {
                    "file_id": None,
                    "filename": "AllDebrid.Cached.Movie.mkv",
                    "filesize": 2_100_000_000,
                }
            },
        },
        headers=_signed_bff_headers(),
    )
    assert select_res.status_code == 200, select_res.text
    assert select_res.json()["download_type"] == "cached"
    mock_ad.select_files.assert_called_once_with(71101, [])

    miss_res = client.post(
        f"/api/v1/scrape/session/{session_id}",
        json={
            "action": "select_files",
            "files": {
                "Other.Movie.mkv": {
                    "file_id": None,
                    "filename": "Other.Movie.mkv",
                    "filesize": 1_000_000_000,
                }
            },
        },
        headers=_signed_bff_headers(),
    )
    assert miss_res.status_code == 200, miss_res.text
    assert miss_res.json()["download_type"] == "uncached"
    assert scraping_session_manager.get_session(session_id) is not None
