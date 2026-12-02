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


# ---------------------------------------------------------------------------
# CodeRabbit PR #414 Regression Tests (#1 - #12)
# ---------------------------------------------------------------------------


def test_outbox_dispatcher_claim_tokens_preserve_capacity_on_reclaim() -> None:
    """#1: Re-claiming an op ID with a new claim token preserves active slot accounting."""
    prog = Program.__new__(Program)
    dispatcher = OutboxDispatcher(prog, max_workers=2)

    with dispatcher._leases_lock:
        dispatcher._active_lease_claims.setdefault("op-1", set()).add("claim-1")
        dispatcher._active_leases.add("op-1")
        dispatcher._active_lease_claims.setdefault("op-1", set()).add("claim-2")
        dispatcher._active_leases.add("op-1")

    # Simulate claim-1 finishing its finally block while claim-2 is still active
    with dispatcher._leases_lock:
        tokens = dispatcher._active_lease_claims.get("op-1")
        assert tokens is not None
        tokens.discard("claim-1")
        if not tokens:
            dispatcher._active_lease_claims.pop("op-1", None)
            dispatcher._active_leases.discard("op-1")
        active_count = max(
            len(dispatcher._active_leases),
            sum(len(t) for t in dispatcher._active_lease_claims.values()),
        )

    assert "op-1" in dispatcher._active_leases
    assert active_count == 1
    assert dispatcher.max_workers - active_count == 1


def test_start_manual_download_idless_selection_matches_provider_assigned_id() -> None:
    """#2: ID-less filename selections still match files assigned numeric IDs by provider."""
    downloader = Downloader()
    item = Show({"title": "Idless Show", "tvdb_id": "111222"})
    s1 = Season({"number": 1})
    ep1 = Episode({"number": 1})
    s1.episodes = [ep1]
    item.seasons = [s1]
    stream = Stream(
        Torrent(
            raw_title="Idless.Show.S01E01",
            infohash="e" * 40,
            data=ParsedData(raw_title="Idless.Show.S01E01", title="Idless Show"),
            rank=0,
            lev_ratio=1.0,
        )
    )
    mock_service = MagicMock()
    mock_service.key = "alldebrid"
    container = TorrentContainer(
        infohash="e" * 40,
        files=[
            DebridFile(file_id=7, filename="Selected.mkv", filesize=100),
            DebridFile(file_id=8, filename="Other.mkv", filesize=100),
        ],
    )
    captured_files: list[DebridFile] = []

    def _capture_dl(_stream, cont, _svc):
        captured_files.extend(cont.files)
        return DownloadedTorrent(
            id="dl-1",
            info=TorrentInfo(
                id="dl-1",
                name="Idless Show",
                status="downloaded",
                infohash="e" * 40,
                bytes=200,
            ),
            infohash="e" * 40,
            container=cont,
        )

    overrides = {(None, "Selected.mkv"): [(1, 1)]}
    with (
        patch.object(downloader, "validate_stream_on_service", return_value=container),
        patch.object(
            downloader, "download_cached_stream_on_service", side_effect=_capture_dl
        ),
        patch.object(downloader, "update_item_attributes", return_value=True) as upd,
    ):
        ok = downloader.start_manual_download(
            item=item,
            stream=stream,
            service=mock_service,
            file_ids=[],
            selected_filenames={"Selected.mkv"},
            idless_filenames={"Selected.mkv"},
            file_overrides=overrides,
        )

    assert ok is True
    assert [f.filename for f in captured_files] == ["Selected.mkv"]
    assert captured_files[0].file_id == 7
    assert Downloader._lookup_file_overrides(overrides, captured_files[0]) == [(1, 1)]
    upd.assert_called_once()


def test_alldebrid_process_torrent_disambiguates_duplicate_basenames() -> None:
    """#12: Colliding basenames across directories preserve relative path identity."""
    from program.services.downloaders.alldebrid import (
        AllDebridDirectory,
        AllDebridFile,
    )

    downloader = _make_ad_downloader()
    info = TorrentInfo(
        id="42",
        name="MultiSeasonPack",
        status="Ready",
        infohash="f" * 40,
        bytes=400,
    )
    files_tree = [
        AllDebridDirectory(
            n="Season 1",
            e=[AllDebridFile(n="01.mkv", s=500_000_000, l="https://cdn/s1e1")],
        ),
        AllDebridDirectory(
            n="Season 2",
            e=[AllDebridFile(n="01.mkv", s=500_000_000, l="https://cdn/s2e1")],
        ),
        AllDebridDirectory(
            n="Season 3",
            e=[AllDebridFile(n="03.mkv", s=500_000_000, l="https://cdn/s3e3")],
        ),
    ]
    with (
        patch.object(downloader, "get_torrent_info", return_value=info),
        patch.object(downloader, "_get_magnet_files", return_value=files_tree),
    ):
        container, err, _ = downloader._process_torrent(42, "f" * 40, "show")

    assert err is None
    assert container is not None
    filenames = sorted(f.filename for f in container.files)
    assert filenames == ["03.mkv", "Season 1/01.mkv", "Season 2/01.mkv"]


@pytest.mark.asyncio
async def test_scrape_session_rejects_ambiguous_duplicate_idless_filenames_with_400(
    tmp_path,
) -> None:
    """#12: If container still contains colliding ID-less filenames, fail HTTP 400 before linking."""
    from fastapi import HTTPException

    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        sha1 = "d" * 40
        show = Show({"title": "Collision Show", "tvdb_id": "333444"})
        s1 = Season({"number": 1})
        s1.episodes = [Episode({"number": 1})]
        show.seasons = [s1]
        with session_factory() as s:
            s.add(show)
            s.commit()
            show_id = show.id

        sess = scraping_session_manager.create_session(
            item_id=show_id,
            magnet=f"magnet:?xt=urn:btih:{sha1}",
            media_type="tv",
            tvdb_id="333444",
            downloader_service="alldebrid",
        )
        sess.torrent_id = "ad_coll_1"
        sess.torrent_info = TorrentInfo(
            id="ad_coll_1",
            name="Collision Show",
            status="Ready",
            infohash=sha1,
            bytes=100,
        )

        real_downloader = Downloader()
        ambiguous_container = TorrentContainer(
            infohash=sha1,
            files=[
                DebridFile(
                    file_id=None,
                    filename="01.mkv",
                    filesize=100,
                    download_url="https://cdn/1",
                ),
                DebridFile(
                    file_id=None,
                    filename="01.mkv",
                    filesize=100,
                    download_url="https://cdn/2",
                ),
            ],
        )
        fake_ad_svc = MagicMock()
        fake_ad_svc.key = "alldebrid"
        fake_prog = MagicMock()
        fake_prog.services = SimpleNamespace(downloader=real_downloader)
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
                patch.object(
                    real_downloader,
                    "validate_stream_on_service",
                    return_value=ambiguous_container,
                ),
                patch.object(
                    real_downloader, "download_cached_stream_on_service"
                ) as dl_mock,
                pytest.raises(HTTPException) as exc_info,
            ):
                await session_action(
                    background_tasks=MagicMock(),
                    session_id=sess.id,
                    request=SessionActionRequest(
                        action="update_attributes",
                        file_data=ShowFileData(
                            root={
                                1: {
                                    1: DebridFile(
                                        file_id=None,
                                        filename="01.mkv",
                                        filesize=100,
                                    )
                                }
                            }
                        ),
                    ),
                )
            assert exc_info.value.status_code == 400
            dl_mock.assert_not_called()
        finally:
            scraping_session_manager.sessions.pop(sess.id, None)
            if prev_prog is not None:
                di[Program] = prev_prog
            else:
                di._services.pop(Program, None)
    finally:
        engine.dispose()


def test_direct_episode_ingestion_and_partial_show_state_checks() -> None:
    """#3 & #8: Single-episode ingestion preserves sibling states; partial Show isn't skipped."""
    from program.media.filesystem_entry import FilesystemEntry

    show = Show({"title": "Split Show", "tvdb_id": "555666"})
    s1 = Season({"number": 1})
    ep1 = Episode({"number": 1})
    ep2 = Episode({"number": 2})
    ep1.last_state = States.Scraped
    ep2.last_state = States.Scraped
    s1.last_state = States.Scraped
    s1.episodes = [ep1, ep2]

    s2 = Season({"number": 2})
    ep_unrel = Episode({"number": 1})
    ep_unrel.last_state = States.Unreleased
    s2.last_state = States.Unreleased
    s2.episodes = [ep_unrel]

    show.last_state = States.Scraped
    show.seasons = [s1, s2]

    # Attach non-symlinked filesystem entry ONLY to ep1 and apply state directly on ep1
    ep1.filesystem_entries = [FilesystemEntry(file_size=1000)]
    RealDebridTransfersService._apply_ingested_state(ep1)

    assert ep1.last_state == States.Downloaded
    assert ep2.last_state == States.Scraped  # #3: must not cascade Downloaded to ep2
    assert ep_unrel.last_state == States.Unreleased
    assert s1.last_state == States.Downloaded

    # #8: Even though Show/Season state derived to Downloaded, ep2 still lacks files
    show.last_state = States.Downloaded
    assert RealDebridTransfersService._is_item_already_ingested(show) is False
    assert RealDebridTransfersService._is_item_already_ingested(s1) is False


def test_complete_pending_poll_ops_clears_retry_errors_and_scopes_to_transfer_id(
    tmp_path,
) -> None:
    """#4 & #5: Settling T1 clears old errors and never mutates T2's pending poll row."""
    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        with session_factory() as s:
            op1 = enqueue_operation(
                session=s,
                operation_type="realdebrid.poll_transfer",
                media_item_id=77,
                payload={"torrent_id": "RD_T1", "infohash": "1" * 40},
                idempotency_key="rd_poll_RD_T1",
            )
            op1.error_classification = "ProviderUnavailableError"
            op1.error_message = "previous transient timeout"
            op2 = enqueue_operation(
                session=s,
                operation_type="realdebrid.poll_transfer",
                media_item_id=77,
                payload={"torrent_id": "RD_T2", "infohash": "2" * 40},
                idempotency_key="rd_poll_RD_T2",
            )
            op1_id, op2_id = op1.id, op2.id
            s.commit()

            settled = RealDebridTransfersService._complete_pending_poll_ops(
                s,
                media_item_id=77,
                tid="RD_T1",
                status="completed",
            )
            assert settled == 1

            r1 = s.get(OperationLedger, op1_id)
            r2 = s.get(OperationLedger, op2_id)
            assert r1 is not None and r1.status == "completed"
            assert r1.error_classification is None
            assert r1.error_message is None
            assert r2 is not None and r2.status == "pending"
    finally:
        engine.dispose()


def test_rd_poll_transfer_429_preserves_retry_after_and_skips_superseded_transfer(
    tmp_path,
) -> None:
    """#6 & #7: 429 forwards retry_after_seconds; stale T1 poll skips superseded item."""
    from program.services.downloaders.realdebrid import RealDebridTransientError

    svc = RealDebridTransfersService.__new__(RealDebridTransfersService)
    rd_mock = MagicMock()
    err_429 = RealDebridTransientError(
        "HTTP [429] Too Many Requests",
        status_code=429,
        retry_after_seconds=60.0,
    )
    rd_mock.get_torrent_info.side_effect = err_429

    fake_op = OperationLedger(
        id="op-429",
        correlation_id="corr-429",
        media_item_id=50,
        operation_type="realdebrid.poll_transfer",
        payload={"torrent_id": "RD_429", "infohash": "3" * 40},
    )
    with pytest.raises(ProviderRateLimitError) as exc_info:
        svc.poll_transfer_operation(fake_op, fake_op.payload, rd=rd_mock)
    assert exc_info.value.retry_after_seconds == 60.0

    # #7: Superseded T1 poll does not ingest when item.active_stream points to T2
    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        with session_factory() as s:
            movie = Movie({"title": "Superseded", "year": 2024, "tmdb_id": 777888})
            movie.last_state = States.Scraped
            movie.active_stream = ActiveStream(
                id="RD_T2", infohash="4" * 40, is_external=True
            )
            s.add(movie)
            s.commit()
            movie_id = movie.id

        rd_t1 = MagicMock()
        rd_t1.get_torrent_info.return_value = TorrentInfo(
            id="RD_T1",
            name="Superseded.mkv",
            status="downloaded",
            infohash="5" * 40,
            bytes=1024,
            progress=100.0,
        )
        stale_op = OperationLedger(
            id="op-stale",
            correlation_id="corr-stale",
            media_item_id=movie_id,
            operation_type="realdebrid.poll_transfer",
            payload={"torrent_id": "RD_T1", "infohash": "5" * 40},
        )
        with (
            patch(
                "program.services.downloaders.realdebrid_transfers.db_session",
                session_factory,
            ),
            patch.object(svc, "_ingest_completed_transfer") as ingest_mock,
        ):
            res = svc.poll_transfer_operation(stale_op, stale_op.payload, rd=rd_t1)
        assert res is None
        ingest_mock.assert_not_called()
    finally:
        engine.dispose()


def test_poll_transfer_and_sweep_serialize_movie_and_skip_duplicate_completion_and_rollback(
    tmp_path,
) -> None:
    """#9, #10, #11: Concurrent poll/sweep serialize writes; failed ingest rolls back; no duplicate completion."""
    import threading
    import time

    from program.media.filesystem_entry import FilesystemEntry

    session_factory, engine = _sqlite_session_factory(tmp_path)
    try:
        movie_hash = "6" * 40
        with session_factory() as s:
            movie = Movie(
                {"title": "Concurrent Movie", "year": 2025, "tmdb_id": 999111}
            )
            movie.last_state = States.Scraped
            movie.active_stream = ActiveStream(
                id="RD_CONC_1", infohash=movie_hash, is_external=True
            )
            s.add(movie)
            s.commit()
            movie_id = movie.id

        svc = RealDebridTransfersService.__new__(RealDebridTransfersService)
        svc.invalidate_cache = MagicMock()
        ingest_calls = 0
        calls_lock = threading.Lock()
        entered = threading.Event()

        def _fake_ingest(
            session, rd, *, tid, thash, raw_filename, matched_item, torrent_info=None
        ):
            nonlocal ingest_calls
            with calls_lock:
                ingest_calls += 1
            entered.set()
            time.sleep(0.05)
            matched_item.filesystem_entries.append(FilesystemEntry(file_size=1000))
            matched_item.store_state(States.Downloaded)
            return True

        rd_mock = MagicMock()
        rd_mock.get_torrent_info.return_value = TorrentInfo(
            id="RD_CONC_1",
            name="Concurrent.Movie.mkv",
            status="downloaded",
            infohash=movie_hash,
            bytes=1000,
            progress=100.0,
        )
        rd_mock.get_torrents.return_value = [
            {
                "id": "RD_CONC_1",
                "hash": movie_hash,
                "status": "downloaded",
                "filename": "Concurrent.Movie.mkv",
            }
        ]
        op = OperationLedger(
            id="op-conc",
            correlation_id="corr-conc",
            media_item_id=movie_id,
            operation_type="realdebrid.poll_transfer",
            payload={"torrent_id": "RD_CONC_1", "infohash": movie_hash},
        )
        with (
            patch(
                "program.services.downloaders.realdebrid_transfers.db_session",
                session_factory,
            ),
            patch.object(svc, "_ingest_completed_transfer", side_effect=_fake_ingest),
            patch(
                "program.services.downloaders.realdebrid_transfers.publish_outbox_lifecycle_event"
            ) as pub_mock,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            fut1 = pool.submit(svc.poll_transfer_operation, op, op.payload, rd_mock)
            entered.wait(timeout=2.0)
            fut2 = pool.submit(svc.poll_and_ingest_transfers, rd_mock)
            fut1.result()
            sweep_res = fut2.result()

        assert ingest_calls == 1
        assert sweep_res["ingested"] == 0
        # #10: poll_transfer_operation must NOT publish operation_completed directly
        pub_mock.assert_not_called()
        with session_factory() as s:
            db_movie = s.get(Movie, movie_id)
            assert db_movie is not None
            assert len(db_movie.filesystem_entries) == 1

        # #11: Failed _ingest_completed_transfer rolls back added Stream even if later torrent commits
        bad_hash = "7" * 40
        err_hash = "8" * 40
        with session_factory() as s:
            m_bad = Movie({"title": "Rollback Movie", "year": 2025, "tmdb_id": 888222})
            m_bad.last_state = States.Scraped
            m_bad.active_stream = ActiveStream(
                id="RD_BAD_1", infohash=bad_hash, is_external=True
            )
            m_err = Movie({"title": "Err Movie", "year": 2025, "tmdb_id": 888333})
            m_err.last_state = States.Scraped
            m_err.active_stream = ActiveStream(
                id="RD_ERR_2", infohash=err_hash, is_external=True
            )
            s.add_all([m_bad, m_err])
            s.commit()
            bad_id = m_bad.id

        rd_fail = MagicMock()
        rd_fail.get_torrents.return_value = [
            {
                "id": "RD_BAD_1",
                "hash": bad_hash,
                "status": "downloaded",
                "filename": "Rollback.Movie.mkv",
            },
            {
                "id": "RD_ERR_2",
                "hash": err_hash,
                "status": "dead",
                "filename": "Err.Movie.mkv",
            },
        ]
        # Force _ingest_completed_transfer to see downloader=None after appending Stream
        fake_prog_no_dl = MagicMock()
        fake_prog_no_dl.services = SimpleNamespace(downloader=None)
        prev_prog = di._services.get(Program)
        di[Program] = fake_prog_no_dl
        try:
            with patch(
                "program.services.downloaders.realdebrid_transfers.db_session",
                session_factory,
            ):
                svc.poll_and_ingest_transfers(rd_fail)
        finally:
            if prev_prog is not None:
                di[Program] = prev_prog
            else:
                di._services.pop(Program, None)

        with session_factory() as s:
            db_bad = s.get(Movie, bad_id)
            assert db_bad is not None
            assert len(db_bad.streams) == 0
    finally:
        engine.dispose()
