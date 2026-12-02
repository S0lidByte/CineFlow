"""Regression tests for Wave 3 Batch B11 (H4, H6, and manual download overrides)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from kink import di
from RTN import ParsedData, Torrent
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from program.contracts.dispatcher import OutboxDispatcher
from program.contracts.errors import (
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from program.contracts.operation_ledger import OperationLedger, enqueue_operation
from program.db.base_model import get_base_metadata
from program.media.item import Episode, Movie, Season, Show
from program.media.models import ActiveStream
from program.media.state import States
from program.media.stream import Stream
from program.program import Program
from program.services.downloaders import Downloader
from program.services.downloaders.alldebrid import AllDebridDownloader
from program.services.downloaders.models import (
    DebridFile,
    DownloadedTorrent,
    TorrentContainer,
    TorrentInfo,
)
from program.services.downloaders.realdebrid_transfers import RealDebridTransfersService
from program.services.downloaders.shared import DebridVpnBlockedError
from program.utils.request import CircuitBreakerOpen
from routers.secure.scrape import (
    SessionActionRequest,
    ShowFileData,
    scraping_session_manager,
    session_action,
)

# H4: AllDebrid _get_magnet_files explicit error propagation
# ---------------------------------------------------------------------------


def _make_ad_downloader() -> AllDebridDownloader:
    downloader = AllDebridDownloader.__new__(AllDebridDownloader)
    downloader.key = "alldebrid"
    downloader.api = MagicMock()
    downloader._maybe_backoff = MagicMock()
    return downloader


def test_alldebrid_get_magnet_files_raises_on_http_errors() -> None:
    downloader = _make_ad_downloader()
    for status_code, expected_exc in (
        (401, ProviderAuthError),
        (429, ProviderRateLimitError),
        (503, ProviderUnavailableError),
    ):
        resp = MagicMock()
        resp.ok = False
        resp.status_code = status_code
        resp.headers = {"Retry-After": "12"} if status_code == 429 else {}
        resp.json.side_effect = ValueError("non-json")
        resp.text = "error"
        downloader.api.session.post.return_value = resp

        with pytest.raises(expected_exc):
            downloader._get_magnet_files(123)


def test_alldebrid_get_magnet_files_raises_on_error_envelope_and_magnet_error() -> None:
    downloader = _make_ad_downloader()

    err_resp = MagicMock()
    err_resp.ok = True
    err_resp.status_code = 200
    err_resp.headers = {}
    err_resp.json.return_value = {
        "status": "error",
        "error": {"code": "AUTH_BAD_APIKEY", "message": "Invalid key"},
    }
    downloader.api.session.post.return_value = err_resp

    with pytest.raises(ProviderAuthError):
        downloader._get_magnet_files(123)

    magnet_err_resp = MagicMock()
    magnet_err_resp.ok = True
    magnet_err_resp.status_code = 200
    magnet_err_resp.headers = {}
    magnet_err_resp.json.return_value = {
        "status": "success",
        "data": {
            "magnets": [
                {
                    "id": 123,
                    "error": {"code": "MAGNET_NO_SERVER", "message": "VPN blocked"},
                }
            ]
        },
    }
    downloader.api.session.post.return_value = magnet_err_resp

    with pytest.raises(DebridVpnBlockedError):
        downloader._get_magnet_files(123)


def test_alldebrid_get_magnet_files_propagates_circuit_breaker_open() -> None:
    downloader = _make_ad_downloader()
    downloader.api.session.post.side_effect = CircuitBreakerOpen("api.alldebrid.com")

    with pytest.raises(CircuitBreakerOpen):
        downloader._get_magnet_files(123)


# ---------------------------------------------------------------------------
# H6: Real-Debrid Poller Ledger Deferral & Show Ingestion
# ---------------------------------------------------------------------------


def _sqlite_session_factory(tmp_path):
    db_file = tmp_path / "b11_test.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    get_base_metadata().create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False), engine


def test_rd_poll_transfer_reschedules_while_downloading_beyond_max_retries(
    tmp_path,
) -> None:
    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        with session_factory() as s:
            op = enqueue_operation(
                session=s,
                operation_type="realdebrid.poll_transfer",
                media_item_id=42,
                payload={"torrent_id": "RD_TOR_1", "infohash": "abc123"},
                idempotency_key="rd_poll_RD_TOR_1",
            )
            op.attempt_count = (
                6  # exceed max_retries=2 to prove healthy polls don't dead-letter
            )
            op_id = op.id
            s.commit()

        rd_mock = MagicMock()
        rd_mock.get_torrent_info.return_value = TorrentInfo(
            id="RD_TOR_1",
            name="Test Movie",
            status="downloading",
            infohash="abc123",
            bytes=1024,
            progress=42.5,
        )

        prog = Program.__new__(Program)
        with patch(
            "program.services.downloaders.realdebrid_transfers._get_rd_downloader",
            return_value=rd_mock,
        ):
            dispatcher = OutboxDispatcher(
                prog,
                max_retries=2,
                poll_interval_seconds=0.1,
                db_session_cm=session_factory,
            )
            dispatcher.register_handler(
                "realdebrid.poll_transfer",
                prog._handle_realdebrid_poll_transfer,
            )
            dispatcher._executor = ThreadPoolExecutor(max_workers=2)
            dispatcher._dispatch_due_operations()
            dispatcher.stop(wait=True)

        with session_factory() as s:
            updated = s.get(OperationLedger, op_id)
            assert updated is not None
            assert updated.status == "pending"
            assert updated.completed_at is None
            assert updated.worker_id is None
            assert updated.claim_token is None
            assert updated.attempt_count == 0
            sched = (
                updated.scheduled_at.replace(tzinfo=UTC)
                if updated.scheduled_at.tzinfo is None
                else updated.scheduled_at
            )
            assert sched > datetime.now(UTC) - timedelta(seconds=1)
    finally:
        engine.dispose()


def test_rd_poll_transfer_fails_non_transiently_on_terminal_torrent_error(
    tmp_path,
) -> None:
    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        with session_factory() as s:
            op = enqueue_operation(
                session=s,
                operation_type="realdebrid.poll_transfer",
                media_item_id=99,
                payload={"torrent_id": "RD_ERR_1", "infohash": "deadbeef"},
                idempotency_key="rd_poll_RD_ERR_1",
            )
            op_id = op.id
            s.commit()

        rd_mock = MagicMock()
        rd_mock.get_torrent_info.return_value = TorrentInfo(
            id="RD_ERR_1",
            name="Broken Release",
            status="magnet_error",
            infohash="deadbeef",
            bytes=0,
        )

        prog = Program.__new__(Program)
        with patch(
            "program.services.downloaders.realdebrid_transfers._get_rd_downloader",
            return_value=rd_mock,
        ):
            dispatcher = OutboxDispatcher(
                prog,
                max_retries=5,
                db_session_cm=session_factory,
            )
            dispatcher.register_handler(
                "realdebrid.poll_transfer",
                prog._handle_realdebrid_poll_transfer,
            )
            dispatcher._executor = ThreadPoolExecutor(max_workers=2)
            dispatcher._dispatch_due_operations()
            dispatcher.stop(wait=True)

        with session_factory() as s:
            updated = s.get(OperationLedger, op_id)
            assert updated is not None
            assert updated.status == "failed"
            assert updated.completed_at is not None
            assert "magnet_error" in (updated.error_message or "")
    finally:
        engine.dispose()


def test_poll_and_ingest_transfers_ingests_show_and_updates_child_states(
    tmp_path,
) -> None:
    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        with session_factory() as s:
            show = Show({"title": "Severance", "tvdb_id": "371980"})
            s1 = Season({"number": 1})
            ep1 = Episode({"number": 1})
            s1.episodes = [ep1]
            s_unreleased = Season({"number": 2})
            ep2 = Episode({"number": 1})
            ep2.last_state = States.Unreleased
            s_unreleased.last_state = States.Unreleased
            s_unreleased.episodes = [ep2]
            show.seasons = [s1, s_unreleased]
            show.last_state = States.Scraped
            s1.last_state = States.Scraped
            ep1.last_state = States.Scraped
            show_hash = "c" * 40
            show.active_stream = ActiveStream(
                id="RD_SHOW_1", infohash=show_hash, is_external=True
            )
            s.add(show)
            s.flush()
            show_id = show.id
            ep1_id = ep1.id
            ep2_id = ep2.id
            s.commit()

        # Verify _item_has_filesystem_entries and show state handling via mock downloader
        rd_mock = MagicMock()
        rd_mock.key = "realdebrid"
        rd_mock.get_torrents.return_value = [
            {
                "id": "RD_SHOW_1",
                "hash": show_hash,
                "status": "downloaded",
                "filename": "Severance.S01E01.mkv",
            }
        ]
        debrid_file = DebridFile(
            file_id=1,
            filename="Severance.S01E01.1080p.mkv",
            filesize=500_000,
            download_url="https://rd.example/ep1.mkv",
        )
        container = TorrentContainer(infohash=show_hash, files=[debrid_file])
        t_info = TorrentInfo(
            id="RD_SHOW_1",
            name="Severance S01E01",
            status="downloaded",
            infohash=show_hash,
            bytes=500_000,
        )
        rd_mock._process_torrent.return_value = (container, None, t_info)

        real_downloader = Downloader.__new__(Downloader)
        real_downloader.key = "realdebrid"
        real_downloader.service = rd_mock

        fake_prog = MagicMock()
        fake_prog.services = SimpleNamespace(downloader=real_downloader)
        fake_prog.em = MagicMock()
        prev_prog = di._services.get(Program)
        di[Program] = fake_prog

        svc = RealDebridTransfersService()
        with (
            patch(
                "program.services.downloaders.realdebrid_transfers.db_session",
                session_factory,
            ),
            patch(
                "program.services.downloaders.realdebrid_transfers.publish_outbox_lifecycle_event"
            ),
            patch(
                "program.services.library_profile_matcher.LibraryProfileMatcher.get_matching_profiles",
                return_value=[],
            ),
        ):
            result = svc.poll_and_ingest_transfers(rd_mock)

        if prev_prog is not None:
            di[Program] = prev_prog
        else:
            di._services.pop(Program, None)

        assert result["ingested"] == 1
        with session_factory() as s:
            refreshed_ep1 = s.get(Episode, ep1_id)
            refreshed_ep2 = s.get(Episode, ep2_id)
            refreshed_show = s.get(Show, show_id)
            assert (
                refreshed_ep1 is not None and len(refreshed_ep1.filesystem_entries) == 1
            )
            assert refreshed_ep1.last_state == States.Downloaded
            # Unreleased season/episode must NOT be overwritten to Downloaded
            assert (
                refreshed_ep2 is not None
                and refreshed_ep2.last_state == States.Unreleased
            )
            assert refreshed_show is not None
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# PR #155 BE Follow-up: file_id == 0, ID-less filenames, and ShowFileData overrides
# ---------------------------------------------------------------------------


def test_start_manual_download_preserves_zero_id_and_idless_filename_selection() -> (
    None
):
    downloader = Downloader.__new__(Downloader)
    downloader.key = "alldebrid"
    service = MagicMock()
    service.key = "alldebrid"

    f0 = DebridFile(
        file_id=0, filename="ep1.mkv", filesize=100, download_url="https://x/1"
    )
    f1 = DebridFile(
        file_id=1, filename="ep2.mkv", filesize=100, download_url="https://x/2"
    )
    sha1_hash = "a" * 40
    container_zero = TorrentContainer(infohash=sha1_hash, files=[f0, f1])

    movie = Movie({"title": "Zero Movie"})
    stream = Stream(
        Torrent(
            raw_title="Zero Movie",
            infohash=sha1_hash,
            data=ParsedData(raw_title="Zero Movie", parsed_title="Zero Movie"),
            rank=0,
            lev_ratio=1.0,
        )
    )

    captured_containers: list[TorrentContainer] = []

    def _capture_dl(_stream, cont, _svc):
        captured_containers.append(cont)
        return DownloadedTorrent(
            id="t1",
            info=TorrentInfo(
                id="t1",
                name="Zero Movie",
                status="downloaded",
                infohash="h1",
                bytes=200,
            ),
            infohash="h1",
            container=cont,
        )

    downloader.validate_stream_on_service = MagicMock(return_value=container_zero)
    downloader.download_cached_stream_on_service = MagicMock(side_effect=_capture_dl)
    downloader.update_item_attributes = MagicMock(return_value=True)

    ok = downloader.start_manual_download(
        item=movie,
        stream=stream,
        service=service,
        file_ids=[0],
    )
    assert ok is True
    assert [f.file_id for f in captured_containers[0].files] == [0]

    # ID-less AllDebrid container: filter via selected_filenames
    ad_f1 = DebridFile(
        file_id=None, filename="KeepMe.mkv", filesize=100, download_url="https://x/k"
    )
    ad_f2 = DebridFile(
        file_id=None, filename="SkipMe.mkv", filesize=100, download_url="https://x/s"
    )
    container_idless = TorrentContainer(infohash="h2", files=[ad_f1, ad_f2])
    downloader.validate_stream_on_service = MagicMock(return_value=container_idless)
    captured_containers.clear()

    ok_idless = downloader.start_manual_download(
        item=movie,
        stream=stream,
        service=service,
        file_ids=[],
        selected_filenames={"KeepMe.mkv"},
    )
    assert ok_idless is True
    assert [f.filename for f in captured_containers[0].files] == ["KeepMe.mkv"]


def test_update_item_attributes_applies_manual_show_file_overrides() -> None:
    show = Show({"title": "Override Show"})
    s1 = Season({"number": 1})
    s2 = Season({"number": 2})
    ep1 = Episode({"number": 1})
    ep2 = Episode({"number": 3})
    s1.episodes = [ep1]
    s2.episodes = [ep2]
    s1.parent = show
    s2.parent = show
    ep1.parent = s1
    ep2.parent = s2
    show.seasons = [s1, s2]

    # Filename has unparseable episode/season metadata (e.g. generic bonus/override filename)
    manual_file = DebridFile(
        file_id=None,
        filename="Override Show - Bonus Cut.mkv",
        filesize=500_000,
        download_url="https://cdn.example/bonus.mkv",
    )
    dl_result = DownloadedTorrent(
        id="t_ovr",
        info=TorrentInfo(
            id="t_ovr",
            name="Override Show",
            status="downloaded",
            infohash="ovrhash",
            bytes=500_000,
        ),
        infohash="ovrhash",
        container=TorrentContainer(infohash="ovrhash", files=[manual_file]),
    )
    service = MagicMock()
    service.key = "alldebrid"

    downloader = Downloader.__new__(Downloader)
    downloader.key = "alldebrid"
    downloader.service = service

    with patch(
        "program.services.library_profile_matcher.LibraryProfileMatcher.get_matching_profiles",
        return_value=[],
    ):
        found = downloader.update_item_attributes(
            show,
            dl_result,
            service,
            file_overrides={(None, "Override Show - Bonus Cut.mkv"): [(2, 3)]},
        )

    assert found is True
    assert len(ep2.filesystem_entries) == 1
    assert len(ep1.filesystem_entries) == 0


@pytest.mark.asyncio
async def test_scrape_session_update_attributes_forwards_zero_id_and_overrides(
    tmp_path,
) -> None:
    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        sha1 = "b" * 40
        show = Show({"title": "Session Override Show", "tvdb_id": "999999"})
        s2 = Season({"number": 2})
        ep3 = Episode({"number": 3})
        s2.episodes = [ep3]
        show.seasons = [s2]
        with session_factory() as s:
            s.add(show)
            s.commit()
            show_id = show.id

        sess = scraping_session_manager.create_session(
            item_id=show_id,
            magnet=f"magnet:?xt=urn:btih:{sha1}",
            media_type="tv",
            tvdb_id="999999",
            downloader_service="alldebrid",
        )
        sess.torrent_id = "ad_tid_1"
        sess.torrent_info = TorrentInfo(
            id="ad_tid_1",
            name="Session Override Show",
            status="Ready",
            infohash=sha1,
            bytes=100,
        )

        captured: dict[str, object] = {}
        fake_ad_svc = MagicMock()
        fake_ad_svc.key = "alldebrid"
        fake_downloader = MagicMock()

        def _capture_start(**kwargs):
            captured.update(kwargs)
            return True

        fake_downloader.start_manual_download.side_effect = _capture_start
        fake_prog = MagicMock()
        fake_prog.services = SimpleNamespace(downloader=fake_downloader)
        fake_prog.em = MagicMock()
        prev_prog = di._services.get(Program)
        di[Program] = fake_prog

        try:
            with (
                patch("routers.secure.scrape.db_session", session_factory),
                patch.object(
                    scraping_session_manager,
                    "get_session_service",
                    return_value=fake_ad_svc,
                ),
            ):
                resp = await session_action(
                    background_tasks=MagicMock(),
                    session_id=sess.id,
                    request=SessionActionRequest(
                        action="update_attributes",
                        file_data=ShowFileData(
                            root={
                                2: {
                                    3: DebridFile(
                                        file_id=0,
                                        filename="BonusFile.mkv",
                                        filesize=100,
                                        download_url="https://cdn.example/bonus.mkv",
                                    )
                                }
                            }
                        ),
                    ),
                )
        finally:
            scraping_session_manager.sessions.pop(sess.id, None)
            if prev_prog is not None:
                di[Program] = prev_prog
            else:
                di._services.pop(Program, None)

        assert "Updated given data" in resp.message
        assert captured["file_ids"] == [0]
        assert captured["selected_filenames"] == {"BonusFile.mkv"}
        assert captured["file_overrides"] == {(0, "BonusFile.mkv"): [(2, 3)]}
    finally:
        engine.dispose()
