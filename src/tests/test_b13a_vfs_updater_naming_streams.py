"""Gate 1 regression tests for Wave 3 Batch B13a (NEW-M1 & NEW-M3-BE)."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.test_rivenvfs import _ensure_pyfuse3

_ensure_pyfuse3()

from program.media.item import Episode, Season, Show, States
from program.media.media_entry import MediaEntry
from program.media.models import MediaMetadata
from program.services.filesystem.vfs.naming import NamingService
from program.services.filesystem.vfs.rivenvfs import RivenVFS
from program.services.updaters import Updater
from program.services.updaters.emby import EmbyUpdater
from program.services.updaters.jellyfin import JellyfinUpdater


def test_vfs_sync_full_skips_concurrently_deleted_items(tmp_path) -> None:
    """NEW-M1: Concurrently deleted items during _sync_full must be skipped cleanly."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    with (
        patch("pyfuse3.init"),
        patch("threading.Thread"),
        patch("program.services.filesystem.vfs.rivenvfs.settings_manager") as mock_sm,
        patch("program.services.filesystem.vfs.rivenvfs.VFSDatabase"),
        patch.object(RivenVFS, "_prepare_mountpoint"),
        patch.object(RivenVFS, "sync", return_value=None),
    ):
        mock_sm.settings.filesystem.cache_dir = cache_dir
        mock_sm.settings.filesystem.cache_hot_dir = None
        mock_sm.settings.filesystem.cache_max_size_mb = 100
        mock_sm.settings.filesystem.tmpfs_cache_max_mb = 1024
        mock_sm.settings.filesystem.cache_ttl_seconds = 3600
        mock_sm.settings.filesystem.cache_eviction = "LRU"
        mock_sm.settings.filesystem.cache_metrics = False
        mock_sm.settings.filesystem.library_profiles = {}

        vfs = RivenVFS(mountpoint=str(tmp_path / "mtpt"), downloader=MagicMock())
        vfs._last_profile_hash = None

        live_item = MagicMock()
        live_item.id = 101
        deleted_item = MagicMock()
        deleted_item.id = 999

        entry_live = MagicMock(id=1, library_profiles=[], media_item=live_item)
        entry_deleted = MagicMock(id=2, library_profiles=[], media_item=deleted_item)

        def _query_side_effect(model):
            q = MagicMock()
            if model.__name__ == "MediaEntry":
                q.filter.return_value.all.return_value = [entry_live, entry_deleted]
            else:
                # Simulate item 999 concurrently deleted before Step 3 loads MediaItems
                q.filter.return_value.all.return_value = [live_item]
            return q

        session = MagicMock()
        session.query.side_effect = _query_side_effect

        @contextmanager
        def _fake_db_session():
            yield session

        vfs.add = MagicMock(return_value=True)
        vfs._flush_pending_invalidations = MagicMock()

        with (
            patch(
                "program.services.filesystem.vfs.rivenvfs.db_session", _fake_db_session
            ),
            patch(
                "program.services.filesystem.vfs.rivenvfs.settings_manager"
            ) as mock_sm_inner,
        ):
            mock_sm_inner.settings.filesystem.library_profiles = {}
            vfs._sync_full()

        vfs.add.assert_called_once_with(live_item)
        session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_blacklist_stream_resolves_get_all_vfs_paths(monkeypatch) -> None:
    """NEW-M1: blacklist_stream must resolve MediaEntry.get_all_vfs_paths(), not missing .path."""
    from program.program import Program
    from routers.secure.items import blacklist_stream

    stream = SimpleNamespace(
        id=55,
        infohash="d" * 40,
        raw_title="Show.S01E01.1080p.mkv",
        parents=[],
        blacklisted_parents=[],
    )
    media_entry = SimpleNamespace(
        original_filename="Show.S01E01.1080p.mkv",
        get_all_vfs_paths=MagicMock(
            return_value=["/shows/Test Show/Season 01/Test Show - s01e01.mkv"]
        ),
    )
    episode = MagicMock(spec=Episode)
    episode.id = 42
    episode.log_string = "Test Show S01E01"
    episode.active_stream = stream
    episode.streams = [stream]
    episode.blacklisted_streams = []
    episode.filesystem_entries = [media_entry]
    episode.subtitles = []
    episode.media_entry = media_entry
    episode.parent = None

    session = MagicMock()
    session.execute.return_value.unique.return_value.scalar_one_or_none.return_value = (
        episode
    )
    session.query.return_value.filter_by.return_value.first.return_value = None

    @contextmanager
    def _fake_db_session():
        yield session

    updater = MagicMock()
    updater.library_path = "/mnt/rivenfs"
    vfs = MagicMock()
    program = MagicMock()
    program.services.updater = updater
    program.services.filesystem.riven_vfs = vfs
    program.em = MagicMock()

    monkeypatch.setattr("routers.secure.items.db_session", _fake_db_session)
    monkeypatch.setattr(
        "routers.secure.items.apply_item_mutation",
        lambda _prog, sess, target, fn, bubble_parents=True: fn(target, sess),
    )
    monkeypatch.setattr("routers.secure.items.di", {Program: program})
    monkeypatch.setattr("program.media.item.object_session", lambda _obj: session)
    monkeypatch.setattr("sqlalchemy.orm.object_session", lambda _obj: session)

    await blacklist_stream(item_id=42, stream_id=55)

    updater.refresh_path.assert_called_once_with(
        "/mnt/rivenfs/shows/Test Show/Season 01"
    )
    updater.empty_trash.assert_called_once_with(
        "/mnt/rivenfs/shows/Test Show/Season 01"
    )


def test_updater_run_does_not_mark_updated_when_refresh_fails(monkeypatch) -> None:
    """NEW-M1: Updater.run must only set item.updated = True when refresh_path succeeds."""
    with patch("program.services.updaters.settings_manager") as mock_sm:
        mock_sm.settings.updaters.library_path = "/mnt/library"
        with (
            patch.object(Updater, "validate", return_value=True),
            patch("program.services.updaters.PlexUpdater"),
            patch("program.services.updaters.JellyfinUpdater"),
            patch("program.services.updaters.EmbyUpdater"),
        ):
            updater = Updater()

    movie = MagicMock()
    movie.id = 1
    movie.log_string = "Movie (2024)"
    movie.updated = False
    movie.media_entry = MagicMock()
    movie.media_entry.get_all_vfs_paths.return_value = [
        "/movies/Movie (2024)/Movie (2024).mkv"
    ]

    with (
        patch.object(updater, "get_items_to_update", return_value=[movie]),
        patch.object(updater, "refresh_path", return_value=False),
    ):
        results = list(updater.run(movie))

    assert movie.updated is False
    assert results == []


def test_jellyfin_and_emby_strip_trailing_slash_on_refresh(monkeypatch) -> None:
    """NEW-M1: JellyfinUpdater and EmbyUpdater must strip trailing slashes in refresh_path URLs."""
    with patch("program.services.updaters.jellyfin.settings_manager") as mock_jf_sm:
        mock_jf_sm.settings.updaters.jellyfin.enabled = True
        mock_jf_sm.settings.updaters.jellyfin.url = "http://localhost:8097/"
        mock_jf_sm.settings.updaters.jellyfin.api_key = "jf-key"
        with patch.object(JellyfinUpdater, "validate", return_value=True):
            jf = JellyfinUpdater()
        resp = MagicMock(ok=True)
        with patch.object(jf.session, "post", return_value=resp) as post_jf:
            assert jf.refresh_path("/mnt/library/movies/Test") is True
            assert post_jf.call_args.args[0] == "http://localhost:8097/Library/Refresh"

    with patch("program.services.updaters.emby.settings_manager") as mock_emby_sm:
        mock_emby_sm.settings.updaters.emby.enabled = True
        mock_emby_sm.settings.updaters.emby.url = "http://localhost:8096/"
        mock_emby_sm.settings.updaters.emby.api_key = "emby-key"
        with patch.object(EmbyUpdater, "validate", return_value=True):
            emby = EmbyUpdater()
        resp = MagicMock(ok=True)
        with patch.object(emby.session, "post", return_value=resp) as post_emby:
            assert emby.refresh_path("/mnt/library/movies/Test") is True
            assert (
                post_emby.call_args.args[0]
                == "http://localhost:8096/Library/Media/Updated"
            )


def test_naming_multi_episode_preserved_when_media_metadata_exists() -> None:
    """NEW-M3-BE: _generate_episode_filename must keep e01-02 range when media_metadata is present."""
    show = Show({"title": "Test Show", "year": 2024, "tvdb_id": "12345"})
    season = Season({"number": 1})
    episode = Episode({"number": 1})
    show.seasons.append(season)
    season.episodes.append(episode)

    # Case 1: media_metadata already populated with episodes=[1, 2]
    entry_with_eps = MediaEntry(
        original_filename="Test.Show.S01E01E02.1080p.WEB-DL.mkv",
        file_size=1024,
        media_metadata=MediaMetadata(
            filename="Test.Show.S01E01E02.1080p.WEB-DL.mkv",
            episodes=[1, 2],
        ),
    )
    episode.filesystem_entries.append(entry_with_eps)
    with patch("program.services.filesystem.vfs.naming.settings_manager") as mock_sm:
        mock_sm.settings.filesystem.episode_file_template = (
            "{show[title]} - s{season:02d}e{episode:02d}"
        )
        name1 = NamingService()._generate_episode_filename(episode)
    assert "e01-02" in name1.lower()

    # Case 2: media_metadata populated (e.g. ffprobe) without episodes populated yet
    entry_without_eps = MediaEntry(
        original_filename="Test.Show.S01E01E02.1080p.WEB-DL.mkv",
        file_size=1024,
        media_metadata=MediaMetadata(
            filename="Test.Show.S01E01E02.1080p.WEB-DL.mkv",
            episodes=[],
        ),
    )
    episode.filesystem_entries.clear()
    episode.filesystem_entries.append(entry_without_eps)
    with patch("program.services.filesystem.vfs.naming.settings_manager") as mock_sm:
        mock_sm.settings.filesystem.episode_file_template = (
            "{show[title]} - s{season:02d}e{episode:02d}"
        )
        name2 = NamingService()._generate_episode_filename(episode)
    assert "e01-02" in name2.lower()


@pytest.mark.asyncio
async def test_reset_item_streams_episode_no_duplicate_stream_rows() -> None:
    """NEW-M3-BE: Episode reset_item_streams must restore without creating duplicate Stream rows."""
    from RTN import ParsedData, Torrent
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import routers.secure.items as items_mod
    from program.db.base_model import get_base_metadata
    from program.media.stream import Stream
    from program.program import Program

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    infohash = "e" * 40
    with Session() as session:
        show = Show({"title": "Reset Show", "year": 2025, "tvdb_id": "55555"})
        season = Season({"number": 1})
        ep = Episode({"number": 1})
        ep.last_state = States.Indexed
        show.seasons.append(season)
        season.episodes.append(ep)

        pd = ParsedData(parsed_title="Reset Show", raw_title="Reset.Show.S01E01.1080p")
        torrent = Torrent(
            raw_title="Reset.Show.S01E01.1080p",
            infohash=infohash,
            data=pd,
            fetch=True,
            rank=100,
            lev_ratio=1.0,
        )
        stream = Stream(torrent)
        session.add(show)
        session.add(stream)
        session.flush()
        ep.blacklisted_streams.append(stream)
        session.commit()
        ep_id = ep.id

    @contextmanager
    def sqlite_db_session():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    orig_session = items_mod.db_session
    items_mod.db_session = sqlite_db_session
    program = MagicMock()
    program.em = MagicMock()
    program.em.add_event.return_value = True

    try:
        with patch("routers.secure.items.di", {Program: program}):
            await items_mod.reset_item_streams(item_id=ep_id)
            await items_mod.reset_item_streams(item_id=ep_id)
    finally:
        items_mod.db_session = orig_session

    with Session() as verify_session:
        refreshed_ep = verify_session.get(Episode, ep_id)
        assert refreshed_ep is not None
        assert len(refreshed_ep.blacklisted_streams) == 0
        assert len(refreshed_ep.streams) == 1
        assert refreshed_ep.streams[0].infohash == infohash
        assert verify_session.query(Stream).filter_by(infohash=infohash).count() == 1

    engine.dispose()


@pytest.mark.asyncio
async def test_blacklist_stream_joins_library_path_even_when_vfs_prefix_matches(
    monkeypatch,
) -> None:
    """blacklist_stream must unconditionally join updater.library_path with VFS paths."""
    from program.program import Program
    from routers.secure.items import blacklist_stream

    stream = SimpleNamespace(
        id=56,
        infohash="c" * 40,
        raw_title="Show.S01E01.1080p.mkv",
        parents=[],
        blacklisted_parents=[],
    )
    media_entry = SimpleNamespace(
        original_filename="Show.S01E01.1080p.mkv",
        get_all_vfs_paths=MagicMock(
            return_value=["/shows/Test Show/Season 01/Test Show - s01e01.mkv"]
        ),
    )
    episode = MagicMock(spec=Episode)
    episode.id = 43
    episode.log_string = "Test Show S01E01"
    episode.active_stream = stream
    episode.streams = [stream]
    episode.blacklisted_streams = []
    episode.filesystem_entries = [media_entry]
    episode.subtitles = []
    episode.media_entry = media_entry
    episode.parent = None

    session = MagicMock()
    session.execute.return_value.unique.return_value.scalar_one_or_none.return_value = (
        episode
    )
    session.query.return_value.filter_by.return_value.first.return_value = None

    @contextmanager
    def _fake_db_session():
        yield session

    updater = MagicMock()
    updater.library_path = "/shows"
    program = MagicMock()
    program.services.updater = updater
    program.services.filesystem.riven_vfs = MagicMock()
    program.em = MagicMock()

    monkeypatch.setattr("routers.secure.items.db_session", _fake_db_session)
    monkeypatch.setattr(
        "routers.secure.items.apply_item_mutation",
        lambda _prog, sess, target, fn, bubble_parents=True: fn(target, sess),
    )
    monkeypatch.setattr("routers.secure.items.di", {Program: program})
    monkeypatch.setattr("program.media.item.object_session", lambda _obj: session)
    monkeypatch.setattr("sqlalchemy.orm.object_session", lambda _obj: session)

    await blacklist_stream(item_id=43, stream_id=56)

    updater.refresh_path.assert_called_once_with("/shows/shows/Test Show/Season 01")
    updater.empty_trash.assert_called_once_with("/shows/shows/Test Show/Season 01")


@pytest.mark.asyncio
async def test_reset_item_streams_episode_repeat_recovers_retry_without_duplicates() -> (
    None
):
    """Repeated episode reset after a failed RetryItem enqueue must re-dispatch without dupes."""
    from RTN import ParsedData, Torrent
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import routers.secure.items as items_mod
    from program.db.base_model import get_base_metadata
    from program.media.stream import Stream
    from program.program import Program

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    pack_hash = "b" * 40
    with Session() as session:
        show = Show({"title": "Retry Show", "year": 2025, "tvdb_id": "55556"})
        season = Season({"number": 1})
        ep = Episode({"number": 1})
        ep.last_state = States.Indexed
        show.seasons.append(season)
        season.episodes.append(ep)

        pd = ParsedData(
            parsed_title="Retry Show", raw_title="Retry.Show.S01E01.1080p.WEB-DL"
        )
        torrent = Torrent(
            raw_title="Retry.Show.S01E01.1080p.WEB-DL",
            infohash=pack_hash,
            data=pd,
            fetch=True,
            rank=100,
            lev_ratio=1.0,
        )
        pack_stream = Stream(torrent)
        session.add(show)
        session.add(pack_stream)
        session.flush()
        season.blacklisted_streams.append(pack_stream)
        session.commit()
        ep_id = ep.id

    @contextmanager
    def sqlite_db_session():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    orig_session = items_mod.db_session
    items_mod.db_session = sqlite_db_session
    program = MagicMock()
    program.em = MagicMock()
    # First enqueue fails; second enqueue succeeds
    program.em.add_event.side_effect = [False, True]

    try:
        with patch("routers.secure.items.di", {Program: program}):
            await items_mod.reset_item_streams(item_id=ep_id)
            await items_mod.reset_item_streams(item_id=ep_id)
    finally:
        items_mod.db_session = orig_session

    assert program.em.add_event.call_count == 2
    with Session() as verify_session:
        refreshed_ep = verify_session.get(Episode, ep_id)
        assert refreshed_ep is not None
        assert len(refreshed_ep.streams) == 1
        assert refreshed_ep.streams[0].infohash == pack_hash

    engine.dispose()
