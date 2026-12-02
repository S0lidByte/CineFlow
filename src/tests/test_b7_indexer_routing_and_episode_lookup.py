"""Regression tests for Wave 2 Batch B7 (C3 & H2)."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import Request

from program.apis.overseerr_api import OverseerrAPI
from program.apis.tmdb_api import TMDBApi
from program.core.runner import RunnerResult
from program.media.item import Episode, MediaItem, Movie, Season, Show
from program.program import Program
from program.services.indexers import IndexerService
from program.services.indexers.tvdb_indexer import TVDBIndexer
from routers.secure.webhooks import overseerr


def _make_episode(number: int, title: str | None = None) -> Episode:
    return Episode(
        {
            "title": title or f"Episode {number}",
            "number": number,
            "type": "episode",
        }
    )


def _make_season(number: int, episode_numbers: list[int]) -> Season:
    season = Season({"title": f"Season {number}", "number": number, "type": "season"})
    season.number = number
    for ep_num in episode_numbers:
        ep = _make_episode(ep_num, f"S{number:02d}E{ep_num:02d}")
        ep.number = ep_num
        ep.parent = season
    return season


def _make_show() -> Show:
    show = Show({"title": "Test Show", "tvdb_id": "100", "type": "show"})
    s1 = _make_season(1, [1, 2, 3, 4, 5])
    s2 = _make_season(2, [1, 2])
    for season in (s1, s2):
        show.add_season(season)
    return show


def test_h2_explicit_season_does_not_fallback_to_absolute_count():
    show = _make_show()

    # Season 2 only has episodes 1..2; requesting S02E05 must return None, not S01E05
    assert show.get_absolute_episode(5, season_number=2) is None
    # Non-existent Season 9 must return None
    assert show.get_absolute_episode(1, season_number=9) is None
    # Valid explicit season lookup works
    ep = show.get_absolute_episode(2, season_number=2)
    assert ep is not None and ep.title == "S02E02"
    # Zero / negative episode numbers return None
    assert show.get_absolute_episode(0, season_number=1) is None
    assert show.get_absolute_episode(-1) is None


def test_h2_flat_absolute_lookup_skips_season_zero_specials():
    from sqlalchemy.orm.attributes import set_committed_value

    show = _make_show()
    s0 = Season({"title": "Specials", "type": "season"})
    set_committed_value(s0, "number", 0)
    special_ep = _make_episode(1, "S00E01")
    special_ep.parent = s0
    show.seasons = [s0, *show.seasons]

    ep2 = show.get_absolute_episode(2)
    assert ep2 is not None and ep2.title == "S01E02"

    ep6 = show.get_absolute_episode(6)
    assert ep6 is not None and ep6.title == "S02E01"

    # Explicit season_number=0 lookup still finds explicit special if present
    assert show.get_absolute_episode(1, season_number=0) is special_ep


def test_c3_indexer_service_routes_tmdb_only_show_and_dual_id_item_to_tvdb():
    indexer = IndexerService.__new__(IndexerService)
    indexer.tmdb_indexer = MagicMock()
    indexer.tvdb_indexer = MagicMock()
    expected_show = Show(
        {"title": "Breaking Bad", "tvdb_id": "81189", "tmdb_id": "1396"}
    )
    indexer.tvdb_indexer.run.return_value = iter(
        [RunnerResult(media_items=[expected_show])]
    )

    tmdb_only_show = Show({"tmdb_id": "1396"})
    results = list(indexer.run(tmdb_only_show))

    assert len(results) == 1
    assert results[0].media_items[0] is expected_show
    indexer.tvdb_indexer.run.assert_called_once()
    indexer.tmdb_indexer.run.assert_not_called()

    indexer.tvdb_indexer.reset_mock()
    indexer.tmdb_indexer.reset_mock()
    indexer.tvdb_indexer.run.return_value = iter(
        [RunnerResult(media_items=[expected_show])]
    )

    dual_id_media = MediaItem({"tvdb_id": "81189", "tmdb_id": "1396"})
    dual_results = list(indexer.run(dual_id_media))

    assert len(dual_results) == 1
    indexer.tvdb_indexer.run.assert_called_once()
    indexer.tmdb_indexer.run.assert_not_called()


def test_c3_indexer_service_movie_still_routes_to_tmdb_even_if_tvdb_absent():
    indexer = IndexerService.__new__(IndexerService)
    indexer.tmdb_indexer = MagicMock()
    indexer.tvdb_indexer = MagicMock()
    expected_movie = Movie({"title": "Inception", "tmdb_id": "27205"})
    indexer.tmdb_indexer.run.return_value = iter(
        [RunnerResult(media_items=[expected_movie])]
    )

    movie = Movie({"tmdb_id": "27205"})
    results = list(indexer.run(movie))

    assert len(results) == 1
    indexer.tmdb_indexer.run.assert_called_once()
    indexer.tvdb_indexer.run.assert_not_called()


def test_c3_tvdb_indexer_resolves_tmdb_only_show_via_tmdb_external_ids():
    tvdb_indexer = TVDBIndexer.__new__(TVDBIndexer)
    tvdb_indexer.initialized = True
    tvdb_indexer.api = MagicMock()
    tvdb_indexer.trakt_api = MagicMock(is_enabled=False)
    tvdb_indexer.tmdb_api = MagicMock()
    tvdb_indexer.tmdb_api.get_tv_external_ids.return_value = SimpleNamespace(
        tvdb_id=81189,
        imdb_id="tt0903747",
    )

    show_data = SimpleNamespace(
        id=81189,
        name="Breaking Bad",
        first_aired="2008-01-20",
        latest_network=None,
        original_network=None,
        slug="breaking-bad",
        image="https://artworks.thetvdb.com/bb.jpg",
        original_language="eng",
        original_country="usa",
        genres=[],
        content_ratings=[],
        release_status="Ended",
        average_runtime=47,
        remote_ids=[],
        seasons=[],
    )
    tvdb_indexer.api.get_series.return_value = show_data
    tvdb_indexer._add_seasons_to_show = MagicMock()

    show = Show({"tmdb_id": "1396"})
    results = list(tvdb_indexer.run(show))

    assert len(results) == 1
    indexed = results[0].media_items[0]
    assert indexed.tvdb_id == "81189"
    assert indexed.imdb_id == "tt0903747"
    assert indexed.tmdb_id == "1396"
    assert isinstance(indexed.indexed_at, datetime)
    tvdb_indexer.tmdb_api.get_tv_external_ids.assert_called_once_with("1396")
    tvdb_indexer.api.get_series.assert_called_once_with("81189")


def test_c3_tvdb_indexer_create_show_from_tmdb_mediaitem_preserves_tmdb_id():
    from program.apis.tvdb_api import SeriesRelease

    tvdb_indexer = TVDBIndexer.__new__(TVDBIndexer)
    tvdb_indexer.initialized = True
    tvdb_indexer.api = MagicMock()
    tvdb_indexer.trakt_api = MagicMock(is_enabled=False)
    tvdb_indexer.tmdb_api = MagicMock()
    tvdb_indexer.tmdb_api.get_tv_external_ids.return_value = SimpleNamespace(
        tvdb_id=81189,
        imdb_id="tt0903747",
    )

    show_data = SeriesRelease.model_validate(
        {
            "id": 81189,
            "name": "Breaking Bad",
            "firstAired": "2008-01-20",
            "slug": "breaking-bad",
            "image": "https://artworks.thetvdb.com/bb.jpg",
            "originalLanguage": "eng",
            "originalCountry": "usa",
            "averageRuntime": 47,
            "status": {"id": 2, "name": "Ended", "keepUpdated": False},
        }
    )
    tvdb_indexer.api.get_series.return_value = show_data
    tvdb_indexer._add_seasons_to_show = MagicMock()

    raw_item = MediaItem({"tmdb_id": "1396"})
    results = list(tvdb_indexer.run(raw_item))

    assert len(results) == 1
    created = results[0].media_items[0]
    assert isinstance(created, Show)
    assert created.tvdb_id == "81189"
    assert created.imdb_id == "tt0903747"
    assert created.tmdb_id == "1396"


def test_c3_tmdb_api_get_tv_external_ids_parses_response():
    api = TMDBApi()
    api.session = MagicMock()
    api.session.get.return_value = SimpleNamespace(
        ok=True,
        json=lambda: {
            "id": 1396,
            "imdb_id": "tt0903747",
            "tvdb_id": 81189,
        },
    )

    ext = api.get_tv_external_ids("1396")
    assert ext is not None
    assert ext.tvdb_id == 81189
    assert ext.imdb_id == "tt0903747"
    api.session.get.assert_called_once_with("tv/1396/external_ids")


def test_c3_overseerr_api_preserves_both_tvdb_and_tmdb_ids():
    api = OverseerrAPI("test-key", "http://localhost:5055")
    api.session = MagicMock()
    api.session.get.return_value = SimpleNamespace(
        ok=True,
        json=lambda: {
            "pageInfo": {"pages": 1, "pageSize": 10, "results": 1, "page": 1},
            "results": [
                {
                    "id": 10,
                    "status": 2,
                    "media": {
                        "id": 1,
                        "tmdbId": 1396,
                        "tvdbId": 81189,
                        "status": 3,
                    },
                }
            ],
        },
    )

    items = api.get_media_requests("Overseerr")
    assert len(items) == 1
    assert items[0].tvdb_id == "81189"
    assert items[0].tmdb_id == "1396"


@pytest.mark.asyncio
async def test_c3_overseerr_webhook_tv_creates_show_and_preserves_tmdb_and_tvdb(
    monkeypatch,
):
    from program.settings import settings_manager
    from routers.secure import webhooks

    monkeypatch.setattr(
        settings_manager.settings.content.overseerr,
        "webhook_secret",
        "",
    )

    mock_em = MagicMock()
    mock_program = MagicMock()
    mock_program.services = SimpleNamespace(overseerr=SimpleNamespace(initialized=True))
    mock_program.em = mock_em
    monkeypatch.setattr(webhooks, "di", {Program: mock_program})

    async def _fake_request(payload: dict) -> Request:
        async def _receive():
            import json

            return {
                "type": "http.request",
                "body": json.dumps(payload).encode("utf-8"),
                "more_body": False,
            }

        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/webhook/overseerr",
                "headers": [],
            },
            _receive,
        )

    req_tmdb_only = await _fake_request(
        {
            "notification_type": "MEDIA_APPROVED",
            "event": "Media Request Automatically Approved",
            "subject": "Breaking Bad",
            "media": {
                "media_type": "tv",
                "status": "PROCESSING",
                "tmdbId": "1396",
                "tvdbId": "",
            },
            "request": {
                "request_id": "42",
                "requestedBy_email": "u@example.com",
                "requestedBy_username": "user",
                "requestedBy_avatar": None,
            },
        }
    )

    resp = await overseerr(req_tmdb_only)
    assert resp.success is True
    added = mock_em.add_item.call_args.args[0]
    assert isinstance(added, Show)
    assert added.tmdb_id == "1396"
    assert added.tvdb_id is None

    mock_em.reset_mock()
    req_movie = await _fake_request(
        {
            "notification_type": "MEDIA_APPROVED",
            "event": "Media Request Automatically Approved",
            "subject": "Movie 1396",
            "media": {
                "media_type": "movie",
                "status": "PROCESSING",
                "tmdbId": "1396",
            },
            "request": {
                "request_id": "43",
                "requestedBy_email": "u@example.com",
                "requestedBy_username": "user",
                "requestedBy_avatar": None,
            },
        }
    )
    resp_movie = await overseerr(req_movie)
    assert resp_movie.success is True
    added_movie = mock_em.add_item.call_args.args[0]
    assert isinstance(added_movie, Movie)
    assert added_movie.type == "movie"
    assert added_movie.tmdb_id == "1396"

    mock_em.reset_mock()
    req_both = await _fake_request(
        {
            "notification_type": "MEDIA_APPROVED",
            "event": "Media Request Automatically Approved",
            "subject": "Breaking Bad",
            "media": {
                "media_type": "tv",
                "status": "PROCESSING",
                "tmdbId": "1396",
                "tvdbId": "81189",
            },
            "request": {
                "request_id": "43",
                "requestedBy_email": "u@example.com",
                "requestedBy_username": "user",
                "requestedBy_avatar": None,
            },
        }
    )

    resp2 = await overseerr(req_both)
    assert resp2.success is True
    added2 = mock_em.add_item.call_args.args[0]
    assert isinstance(added2, Show)
    assert added2.tmdb_id == "1396"
    assert added2.tvdb_id == "81189"


def test_c3_overseerr_api_rejects_fractional_ids_and_builds_show_for_tmdb_only_tv():
    api = OverseerrAPI("test-key", "http://localhost:5055")
    api.session = MagicMock()
    api.session.get.return_value = SimpleNamespace(
        ok=True,
        json=lambda: {
            "pageInfo": {"pages": 1, "pageSize": 10, "results": 2, "page": 1},
            "results": [
                {
                    "id": 11,
                    "type": "tv",
                    "status": 2,
                    "media": {
                        "id": 1,
                        "mediaType": "tv",
                        "tmdbId": 1396,
                        "tvdbId": None,
                        "status": 3,
                    },
                },
                {
                    "id": 12,
                    "type": "movie",
                    "status": 2,
                    "media": {
                        "id": 2,
                        "mediaType": "movie",
                        "tmdbId": 27205.5,
                        "tvdbId": 999.25,
                        "status": 3,
                    },
                },
            ],
        },
    )

    items = api.get_media_requests("Overseerr")
    assert len(items) == 1
    assert isinstance(items[0], Show)
    assert items[0].tmdb_id == "1396"
    assert items[0].tvdb_id is None


def test_c3_tvdb_indexer_preserves_requested_by_on_generic_mediaitem():
    from program.apis.tvdb_api import SeriesRelease

    tvdb_indexer = TVDBIndexer.__new__(TVDBIndexer)
    tvdb_indexer.initialized = True
    tvdb_indexer.api = MagicMock()
    tvdb_indexer.trakt_api = MagicMock(is_enabled=False)
    tvdb_indexer.tmdb_api = MagicMock()
    tvdb_indexer.tmdb_api.get_tv_external_ids.return_value = SimpleNamespace(
        tvdb_id=81189,
        imdb_id="tt0903747",
    )
    tvdb_indexer.api.get_series.return_value = SeriesRelease.model_validate(
        {
            "id": 81189,
            "name": "Breaking Bad",
            "firstAired": "2008-01-20",
            "slug": "breaking-bad",
            "originalLanguage": "eng",
            "originalCountry": "usa",
            "status": {"id": 2, "name": "Ended", "keepUpdated": False},
        }
    )
    tvdb_indexer._add_seasons_to_show = MagicMock()

    raw_item = MediaItem(
        {"tmdb_id": "1396", "requested_by": "overseerr", "overseerr_id": 77}
    )
    results = list(tvdb_indexer.run(raw_item))

    assert len(results) == 1
    created = results[0].media_items[0]
    assert isinstance(created, Show)
    assert created.requested_by == "overseerr"
    assert created.overseerr_id == 77


def test_c3_item_exists_by_any_id_isolates_movie_and_tv_tmdb_namespaces():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from program.db.base_model import get_base_metadata
    from program.db.db_functions import item_exists_by_any_id

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)

    with Session(engine) as session:
        session.add(Movie({"title": "Movie 1396", "tmdb_id": "1396"}))
        session.commit()

        assert (
            item_exists_by_any_id(tmdb_id="1396", session=session, item_type="movie")
            is True
        )
        assert (
            item_exists_by_any_id(
                tvdb_id="81189", tmdb_id="1396", session=session, item_type="show"
            )
            is False
        )

        session.add(
            Show({"title": "Breaking Bad", "tvdb_id": "81189", "tmdb_id": "1396"})
        )
        session.commit()

        assert (
            item_exists_by_any_id(tmdb_id="1396", session=session, item_type="show")
            is True
        )


def test_h2_flat_lookup_skips_unnumbered_seasons_and_episodes():
    from sqlalchemy.orm.attributes import set_committed_value

    show = _make_show()
    unnumbered_season = Season({"title": "Broken Season", "type": "season"})
    set_committed_value(unnumbered_season, "number", None)
    unnumbered_ep = Episode({"title": "Broken Ep", "type": "episode"})
    set_committed_value(unnumbered_ep, "number", None)
    unnumbered_ep.parent = unnumbered_season
    show.seasons = [unnumbered_season, *show.seasons]

    ep2 = show.get_absolute_episode(2)
    assert ep2 is not None and ep2.title == "S01E02"


def test_h2_anime_s01_overflow_allows_explicit_absolute_fallback_when_opted_in():
    anime = Show({"title": "Anime Show", "tvdb_id": "200", "is_anime": True})
    s1 = _make_season(1, list(range(1, 13)))
    s2 = _make_season(2, list(range(1, 15)))
    anime.add_season(s1)
    anime.add_season(s2)

    # Strict default rejects mismatched season
    assert anime.get_absolute_episode(25, season_number=1) is None
    # Downloader anime S01 fallback resolves 25 -> S02E13
    resolved = anime.get_absolute_episode(
        25, season_number=1, allow_absolute_fallback=True
    )
    assert resolved is not None and resolved.title == "S02E13"
    # Season 2+ never falls back even when flag is set unless S2 misses
    assert anime.get_absolute_episode(5, season_number=2) is not None
    assert anime.get_absolute_episode(99, season_number=2) is None


def test_c3_event_manager_queue_isolates_movie_and_tv_tmdb_namespaces():
    from program.managers.event_manager import EventManager
    from program.types import Event

    em = EventManager.__new__(EventManager)
    movie_event = Event(
        emitted_by="Overseerr",
        content_item=Movie({"title": "Movie 1396", "tmdb_id": "1396"}),
    )
    tv_candidate = Show({"title": "Breaking Bad", "tmdb_id": "1396"})
    same_show_candidate = Show({"title": "Breaking Bad", "tmdb_id": "1396"})

    assert em.item_exists_in_queue(tv_candidate, [movie_event]) is False
    assert (
        em.item_exists_in_queue(
            same_show_candidate,
            [Event(emitted_by="Overseerr", content_item=tv_candidate)],
        )
        is True
    )


def test_c3_overseerr_movie_requests_set_movie_type_for_queue_isolation():
    from program.apis.overseerr_api import OverseerrAPI
    from program.managers.event_manager import EventManager
    from program.types import Event

    api = OverseerrAPI.__new__(OverseerrAPI)
    api.session = MagicMock()
    api.session.get.return_value = SimpleNamespace(
        ok=True,
        json=lambda: {
            "results": [
                {
                    "id": 15,
                    "type": "movie",
                    "status": 2,
                    "media": {
                        "id": 15,
                        "mediaType": "movie",
                        "tmdbId": 1396,
                        "tvdbId": None,
                        "status": 3,
                    },
                }
            ]
        },
    )

    items = api.get_media_requests("Overseerr")
    assert len(items) == 1
    assert isinstance(items[0], Movie)
    assert items[0].type == "movie"

    em = EventManager.__new__(EventManager)
    movie_event = Event(emitted_by="Overseerr", content_item=items[0])
    tv_candidate = Show({"title": "Breaking Bad", "tmdb_id": "1396"})
    assert em.item_exists_in_queue(tv_candidate, [movie_event]) is False


def test_c3_get_item_by_external_id_handles_shared_tmdb_id_between_movie_and_show():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from program.db.base_model import get_base_metadata
    from program.db.db_functions import get_item_by_external_id

    engine = create_engine("sqlite:///:memory:")
    get_base_metadata().create_all(engine)

    with Session(engine) as session:
        session.add(Movie({"title": "Movie 1396", "tmdb_id": "1396"}))
        session.add(
            Show({"title": "Breaking Bad", "tvdb_id": "81189", "tmdb_id": "1396"})
        )
        session.commit()

        matched_movie = get_item_by_external_id(
            tmdb_id="1396", session=session, media_type="movie"
        )
        matched_show = get_item_by_external_id(
            tmdb_id="1396", session=session, media_type="tv"
        )
        untyped_match = get_item_by_external_id(tmdb_id="1396", session=session)

        assert isinstance(matched_movie, Movie)
        assert isinstance(matched_show, Show)
        assert untyped_match is not None
