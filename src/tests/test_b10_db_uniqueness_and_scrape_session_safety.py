from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from alembic import command
from program.db.base_model import get_base_metadata
from program.media.item import Episode, MediaItem, Movie, Season, Show
from program.media.state import States
from program.program import Program
from program.utils.locking import ItemLock


@pytest.fixture
def temp_sqlite_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    yield path
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _alembic_cfg(db_url: str) -> Config:
    backend_src = Path(__file__).resolve().parent.parent
    cfg = Config(str(backend_src / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_src / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_b10_alembic_upgrade_dedups_and_enforces_partial_unique_indexes(
    temp_sqlite_db,
):
    db_url = f"sqlite:///{temp_sqlite_db}"
    engine = create_engine(db_url)
    get_base_metadata().create_all(engine)

    # Simulate legacy schema stamped at a7b2c3d4e5f6 without the new partial unique indexes
    with engine.begin() as conn:
        for idx_name in (
            "ux_mediaitem_type_tmdb_id",
            "ux_mediaitem_type_tvdb_id",
            "ux_mediaitem_type_imdb_id",
        ):
            conn.execute(text(f"DROP INDEX IF EXISTS {idx_name}"))

    cfg = _alembic_cfg(db_url)
    command.stamp(cfg, "a7b2c3d4e5f6")

    # Insert pre-existing duplicate rows + legitimate shared-TMDB movie/show pair
    with Session(engine) as s:
        # Duplicate movies sharing tmdb_id=603 (Completed winner vs Requested loser)
        m_loser = Movie({"title": "Matrix Dup Requested", "tmdb_id": "603"})
        m_winner = Movie(
            {"title": "Matrix Completed", "tmdb_id": "603", "imdb_id": "tt0133093"}
        )
        m_winner.last_state = States.Completed
        # Another duplicate sharing imdb_id=tt0133093 only
        m_imdb_loser = Movie({"title": "Matrix IMDb Dup", "imdb_id": "tt0133093"})
        # Duplicate shows sharing tvdb_id=81189
        s_loser = Show({"title": "BB Unindexed", "tvdb_id": "81189"})
        s_winner = Show({"title": "BB Indexed", "tvdb_id": "81189", "tmdb_id": "1396"})
        s_winner.last_state = States.Indexed
        # Legitimate cross-type TMDB collision: Movie tmdb_id=1396 alongside Show tmdb_id=1396
        m_shared = Movie({"title": "Movie 1396", "tmdb_id": "1396"})
        s.add_all([m_loser, m_winner, m_imdb_loser, s_loser, s_winner, m_shared])
        s.commit()

    # Run upgrade to head (must succeed without IntegrityError!)
    command.upgrade(cfg, "head")

    with Session(engine) as s:
        movies = list(s.scalars(select(Movie)))
        shows = list(s.scalars(select(Show)))
        assert any(m.title == "Matrix Completed" for m in movies)
        assert not any(m.title == "Matrix Dup Requested" for m in movies)
        assert not any(m.title == "Matrix IMDb Dup" for m in movies)
        assert any(m.title == "Movie 1396" for m in movies)
        assert any(sh.title == "BB Indexed" for sh in shows)
        assert not any(sh.title == "BB Unindexed" for sh in shows)

        # Duplicate Movie(tmdb_id="1396") must now fail at DB level
        s.add(Movie({"title": "Dup Movie 1396", "tmdb_id": "1396"}))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

        # Cross-type pair (Movie tmdb_id=5555 + Show tmdb_id=5555) must succeed
        s.add(Movie({"title": "Movie 5555", "tmdb_id": "5555"}))
        s.add(Show({"title": "Show 5555", "tvdb_id": "55550", "tmdb_id": "5555"}))
        s.commit()

    # Verify downgrade + re-upgrade cycle cleanly drops and restores indexes
    command.downgrade(cfg, "a7b2c3d4e5f6")
    idx_after_down = {
        idx["name"] for idx in sa_inspect(engine).get_indexes("MediaItem")
    }
    assert "ux_mediaitem_type_tmdb_id" not in idx_after_down

    command.upgrade(cfg, "head")
    idx_after_up = {idx["name"] for idx in sa_inspect(engine).get_indexes("MediaItem")}
    assert {
        "ux_mediaitem_type_tmdb_id",
        "ux_mediaitem_type_tvdb_id",
        "ux_mediaitem_type_imdb_id",
    }.issubset(idx_after_up)

    # Check PostgreSQL partial unique DDL generation
    pg_ddl = [
        str(CreateIndex(idx).compile(dialect=postgresql.dialect()))
        for idx in MediaItem.__table__.indexes
        if idx.name and idx.name.startswith("ux_mediaitem_type_")
    ]
    assert len(pg_ddl) == 3
    assert all("CREATE UNIQUE INDEX" in sql and "WHERE" in sql for sql in pg_ddl)
    engine.dispose()


def test_b10_run_thread_with_db_item_flushes_before_outbox_and_handles_integrity_error():
    from threading import Event as ThreadEvent

    from program.db.db_functions import run_thread_with_db_item
    from program.types import Event

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)

    @contextmanager
    def _mem_session():
        with Session(engine) as s:
            yield s

    program = MagicMock()
    captured_outbox: list[dict] = []

    class DummyService:
        pass

    def _enqueue(**kwargs):
        captured_outbox.append(kwargs)

    movie_a = Movie({"title": "The Matrix", "tmdb_id": "603", "imdb_id": "tt0133093"})
    ev_a = Event(emitted_by="Overseerr", content_item=movie_a)

    def _runner_a(_item):
        yield SimpleNamespace(media_items=[movie_a])

    with (
        patch("program.db.db_functions.db_session", _mem_session),
        patch(
            "program.contracts.operation_ledger.enqueue_operation",
            side_effect=_enqueue,
        ),
    ):
        res_id = run_thread_with_db_item(
            _runner_a, DummyService(), program, ev_a, ThreadEvent()
        )

    assert res_id is not None
    assert len(captured_outbox) == 1
    assert captured_outbox[0]["media_item_id"] == res_id
    assert captured_outbox[0]["payload"]["item_id"] == res_id

    # Simulate a concurrent race bypassing pre-check and hitting SQLite IntegrityError
    movie_dup = Movie({"title": "The Matrix Race", "tmdb_id": "603"})
    ev_dup = Event(emitted_by="Trakt", content_item=movie_dup)

    def _runner_dup(_item):
        yield SimpleNamespace(media_items=[movie_dup])

    with (
        patch("program.db.db_functions.db_session", _mem_session),
        patch("program.db.db_functions.item_exists_by_any_id", return_value=False),
        patch("program.contracts.operation_ledger.enqueue_operation"),
    ):
        dup_res = run_thread_with_db_item(
            _runner_dup, DummyService(), program, ev_dup, ThreadEvent()
        )

    assert dup_res is None


@pytest.mark.asyncio
async def test_b10_reindex_item_filters_movie_show_and_survives_shared_tmdb_id():
    from routers.secure.items import ReindexPayload, reindex_item

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)

    with Session(engine) as s:
        movie = Movie({"title": "Movie 1396", "tmdb_id": "1396"})
        show = Show({"title": "Breaking Bad", "tvdb_id": "81189", "tmdb_id": "1396"})
        season = Season({"number": 1})
        ep = Episode({"number": 1, "tvdb_id": "777"})
        season.episodes = [ep]
        show.add_season(season)
        s.add_all([movie, show])
        s.commit()

    @contextmanager
    def _mem_session():
        with Session(engine) as s:
            yield s

    mock_program = MagicMock()
    mock_indexer = MagicMock()

    def _reindex_run(item, log_msg=True):
        yield SimpleNamespace(media_items=[item])

    mock_indexer.run.side_effect = _reindex_run
    mock_program.services = SimpleNamespace(indexer=mock_indexer)
    mock_program.em = MagicMock()

    with (
        patch("routers.secure.items.db_session", _mem_session),
        patch("routers.secure.items.di", {Program: mock_program}),
    ):
        # 1. Shared tmdb_id between Movie & Show must not raise MultipleResultsFound
        res = await reindex_item(ReindexPayload(tmdb_id="1396"))
        assert "Successfully re-indexed" in res.message

        # 2. Child episode tvdb_id must NOT match as a top-level reindex target (returns 404)
        with pytest.raises(HTTPException) as exc:
            await reindex_item(ReindexPayload(tvdb_id="777"))
        assert exc.value.status_code == 404


def test_b10_scrape_item_sync_returns_404_and_expunges_before_scrape():
    from routers.secure.scrape import scrape_item

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)

    with Session(engine) as s:
        movie = Movie({"title": "The Matrix", "tmdb_id": "603", "imdb_id": "tt0133093"})
        s.add(movie)
        s.commit()
        movie_id = movie.id

    @contextmanager
    def _mem_session():
        with Session(engine) as s:
            yield s

    # 1. Missing item must raise HTTP 404, not AssertionError 500
    with (
        patch("routers.secure.scrape.db_session", _mem_session),
        patch("routers.secure.scrape.resolve_media_item", return_value=None),
        patch("routers.secure.scrape.di", {Program: MagicMock()}),
    ):
        with pytest.raises(HTTPException) as exc:
            scrape_item(item_id=999999, stream=False)
        assert exc.value.status_code == 404

    # 2. Item passed to scraper.scrape must be detached from session
    seen_detached: list[bool] = []
    mock_scraper = MagicMock()
    mock_scraper.initialized_services = []

    def _fake_scrape(item, manual=True, funnel=None):
        seen_detached.append(sa_inspect(item).detached)
        return {}

    mock_scraper.scrape.side_effect = _fake_scrape
    mock_program = MagicMock()
    mock_program.services = SimpleNamespace(scraping=mock_scraper)

    with (
        patch("routers.secure.scrape.db_session", _mem_session),
        patch("routers.secure.scrape.di", {Program: mock_program}),
    ):
        resp = scrape_item(item_id=movie_id, stream=False)

    assert "Manually scraped" in resp.message
    assert seen_detached == [True]


@pytest.mark.asyncio
async def test_b10_auto_scrape_detaches_show_before_worker_and_persists_new_season():
    from routers.secure.scrape import AutoScrapeRequest, auto_scrape

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)

    with Session(engine) as s:
        show = Show({"title": "Test Show", "tvdb_id": "359914"})
        s.add(show)
        s.commit()
        show_id = show.id

    ItemLock.release(show_id)

    @contextmanager
    def _mem_session():
        with Session(engine) as s:
            yield s

    worker_detached: list[bool] = []
    mock_tvdb_indexer = MagicMock()

    def _update_show(detached_show):
        worker_detached.append(sa_inspect(detached_show).detached)
        new_season = Season({"number": 1})
        detached_show.add_season(new_season)
        return True

    mock_tvdb_indexer._update_show_metadata.side_effect = _update_show
    mock_services = SimpleNamespace(
        indexer=SimpleNamespace(tvdb_indexer=mock_tvdb_indexer)
    )
    mock_program = MagicMock()
    mock_program.em = MagicMock()

    request = AutoScrapeRequest(media_type="tv", tvdb_id="359914", season_numbers=[1])

    with (
        patch("routers.secure.scrape.db_session", _mem_session),
        patch("routers.secure.scrape.di", {Program: mock_program}),
        patch("program.program.riven.services", mock_services),
        patch("routers.secure.scrape.get_ranking_overrides", return_value={}),
    ):
        resp = await auto_scrape(request)

    assert "Started scrape" in resp.message
    assert worker_detached == [True]
    with Session(engine) as verify_s:
        persisted = verify_s.scalar(select(Show).where(Show.id == show_id))
        assert persisted is not None
        assert [season.number for season in persisted.seasons] == [1]
