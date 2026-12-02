from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from program.apis.listrr_api import ListrrAPI
from program.apis.mdblist_api import MdblistAPI
from program.apis.trakt_api import TraktAPI
from program.media.item import MediaItem, Movie, Show
from program.services.content.listrr import Listrr
from program.services.content.mdblist import Mdblist
from program.services.content.overseerr import Overseerr
from program.services.content.trakt import TraktContent
from program.settings.models import (
    ListrrModel,
    MdblistModel,
    OverseerrModel,
    TraktModel,
)


def test_listrr_api_skips_none_ids_and_handles_null_data(monkeypatch):
    api = ListrrAPI.__new__(ListrrAPI)
    api.session = MagicMock()

    show_resp = SimpleNamespace(
        ok=True,
        json=lambda: {
            "pages": 1,
            "items": [
                {"imDbId": "tt1111111", "tvDbId": None},
                {"imDbId": None, "tvDbId": None},
                {"imDbId": "tt2222222", "tvDbId": 81189},
            ],
        },
    )
    movie_resp = SimpleNamespace(
        ok=True,
        json=lambda: {
            "pages": 1,
            "items": [
                {"imDbId": "tt3333333", "tmDbId": None},
                {"imDbId": None, "tmDbId": None},
                {"imDbId": "tt4444444", "tmDbId": 603},
            ],
        },
    )
    empty_resp = SimpleNamespace(ok=True, json=lambda: None)

    api.session.get.side_effect = [show_resp, empty_resp, movie_resp, empty_resp]
    list_a = "a" * 24
    list_b = "b" * 24

    shows = api.get_shows([list_a, list_b])
    movies = api.get_movies([list_a, list_b])

    assert set(shows) == {("tt1111111", None), ("tt2222222", "81189")}
    assert all(tvdb != "None" for _, tvdb in shows)
    assert set(movies) == {("tt3333333", None), ("tt4444444", "603")}
    assert all(tmdb != "None" for _, tmdb in movies)


def test_listrr_content_filters_missing_ids_preserves_imdb_and_scopes_item_type():
    service = Listrr.__new__(Listrr)
    service.key = "listrr"
    service.settings = ListrrModel(
        enabled=True,
        api_key="test",
        movie_lists=["a" * 24],
        show_lists=["b" * 24],
    )
    service.api = MagicMock()
    service.api.get_movies.return_value = [
        ("tt3333333", None),
        (None, None),
        ("tt0133093", "603"),
    ]
    service.api.get_shows.return_value = [
        ("tt0903747", None),
        (None, None),
        ("tt0944947", "121361"),
    ]

    recorded_calls: list[dict] = []

    def _fake_exists(**kwargs):
        recorded_calls.append(kwargs)
        return False

    with patch("program.services.content.listrr.item_exists_by_any_id", _fake_exists):
        results = list(service.run(MediaItem({})))

    assert len(results) == 1
    items = results[0].media_items
    assert len(items) == 4
    assert all(
        call.get("tmdb_id") != "None" and call.get("tvdb_id") != "None"
        for call in recorded_calls
    )
    assert any(
        call.get("item_type") == "movie" and call.get("imdb_id") == "tt0133093"
        for call in recorded_calls
    )
    assert any(
        call.get("item_type") == "show" and call.get("imdb_id") == "tt0903747"
        for call in recorded_calls
    )
    movies = [i for i in items if isinstance(i, Movie)]
    shows = [i for i in items if isinstance(i, Show)]
    assert {m.imdb_id for m in movies} == {"tt3333333", "tt0133093"}
    assert {s.imdb_id for s in shows} == {"tt0903747", "tt0944947"}


def test_mdblist_api_allows_movie_only_and_show_only_lists():
    api = MdblistAPI.__new__(MdblistAPI)
    api.session = MagicMock()
    api.common_query_params = {"apikey": "test"}

    movie_only_payload = {
        "movies": [
            {
                "id": 603,
                "rank": 1,
                "adult": 0,
                "title": "The Matrix",
                "imdb_id": "tt0133093",
                "language": "en",
                "mediatype": "movie",
                "release_year": 1999,
                "spoken_language": "en",
            }
        ],
        "shows": [],
    }
    show_only_payload = {
        "movies": [],
        "shows": [
            {
                "id": 1396,
                "rank": 1,
                "adult": 0,
                "title": "Breaking Bad",
                "imdb_id": "tt0903747",
                "tvdb_id": 81189,
                "language": "en",
                "mediatype": "show",
                "release_year": 2008,
                "spoken_language": "en",
            }
        ],
    }

    api.session.get.side_effect = [
        SimpleNamespace(ok=True, json=lambda: movie_only_payload),
        SimpleNamespace(ok=True, json=lambda: show_only_payload),
        SimpleNamespace(ok=True, json=lambda: None),
    ]

    movies_only = api.list_items_by_id(1)
    shows_only = api.list_items_by_id(2)
    null_data = api.list_items_by_id(3)

    assert movies_only is not None and len(movies_only) == 1
    assert movies_only[0].id == 603
    assert shows_only is not None and len(shows_only) == 1
    assert shows_only[0].tvdb_id == 81189
    assert null_data == []


def test_mdblist_content_handles_none_list_items_missing_limits_and_passes_show_ids():
    service = Mdblist.__new__(Mdblist)
    service.key = "mdblist"
    service.settings = MdblistModel(enabled=True, api_key="x" * 25, lists=[1, 2])
    service.api = MagicMock()
    service.api.my_limits.return_value = None

    # Must not raise AssertionError when limits payload is absent
    rate = service._calculate_request_time()
    assert rate > 0

    show_without_tvdb = SimpleNamespace(
        id=1396, imdb_id="tt0903747", tvdb_id=None, mediatype="show"
    )
    movie_item = SimpleNamespace(
        id=603, imdb_id="tt0133093", tvdb_id=None, mediatype="movie"
    )
    service.api.list_items_by_id.side_effect = [
        None,
        [show_without_tvdb, movie_item],
    ]

    recorded_calls: list[dict] = []

    def _fake_exists(**kwargs):
        recorded_calls.append(kwargs)
        return False

    with patch("program.services.content.mdblist.item_exists_by_any_id", _fake_exists):
        results = list(service.run(MediaItem({})))

    assert len(results) == 1
    items = results[0].media_items
    assert len(items) == 2

    show_item = next(i for i in items if isinstance(i, Show))
    movie = next(i for i in items if isinstance(i, Movie))
    assert show_item.tmdb_id == "1396"
    assert show_item.imdb_id == "tt0903747"
    assert movie.tmdb_id == "603"
    assert movie.imdb_id == "tt0133093"
    assert any(
        c.get("item_type") == "show"
        and c.get("tmdb_id") == "1396"
        and c.get("imdb_id") == "tt0903747"
        for c in recorded_calls
    )
    assert any(
        c.get("item_type") == "movie"
        and c.get("tmdb_id") == "603"
        and c.get("imdb_id") == "tt0133093"
        for c in recorded_calls
    )


def test_trakt_api_missing_pagination_headers_does_not_raise_assertion():
    from pydantic import BaseModel

    class _DummyRow(BaseModel):
        ids: dict[str, int]

    api = TraktAPI.__new__(TraktAPI)
    api.oauth = None
    api.session = MagicMock()
    api.session.get.return_value = SimpleNamespace(
        ok=True,
        status_code=200,
        headers={},
        json=lambda: [{"ids": {"trakt": 1, "tmdb": 603}}],
    )

    data = api._fetch_data(
        "movies/popular",
        model_validator=lambda raw: _DummyRow(**raw),
        limit=10,
    )

    assert len(data) == 1
    assert data[0].ids == {"trakt": 1, "tmdb": 603}


def test_trakt_content_dedups_by_imdb_and_avoids_phantom_popular_movies():
    content = TraktContent.__new__(TraktContent)
    content.key = "trakt"
    content.last_update = None
    content.settings = TraktModel(
        enabled=True,
        fetch_trending=False,
        fetch_popular=True,
        fetch_most_watched=False,
        popular_count=5,
    )
    content.api = MagicMock()
    content.api.get_popular_movies.return_value = [
        SimpleNamespace(ids=SimpleNamespace(tmdb=603, tvdb=None, imdb="tt0133093"))
    ]
    content.api.get_popular_shows.return_value = [
        SimpleNamespace(ids=SimpleNamespace(tmdb=1396, tvdb=81189, imdb="tt0903747"))
    ]

    recorded_calls: list[dict] = []

    def _fake_exists(**kwargs):
        recorded_calls.append(kwargs)
        # Simulate movie already present only by IMDb ID
        return kwargs.get("imdb_id") == "tt0133093"

    with patch("program.services.content.trakt.item_exists_by_any_id", _fake_exists):
        results = list(content.run(MediaItem({})))

    assert len(results) == 1
    items = results[0].media_items
    # Only the show should remain (movie filtered by imdb_id, no phantom movie from show's tmdb=1396)
    assert len(items) == 1
    assert isinstance(items[0], Show)
    assert items[0].tvdb_id == "81189"
    assert items[0].tmdb_id == "1396"
    assert items[0].imdb_id == "tt0903747"
    assert not any(
        c.get("item_type") == "movie" and c.get("tmdb_id") == "1396"
        for c in recorded_calls
    )


def test_overseerr_content_passes_imdb_id_to_item_exists_by_any_id():
    service = Overseerr.__new__(Overseerr)
    service.key = "overseerr"
    service.run_once = False
    service.settings = OverseerrModel(enabled=True, use_webhook=False)
    service.api = MagicMock()
    service.api.get_media_requests.return_value = [
        Movie({"tmdb_id": "603", "imdb_id": "tt0133093", "requested_by": "overseerr"})
    ]

    recorded_calls: list[dict] = []

    def _fake_exists(**kwargs):
        recorded_calls.append(kwargs)
        return True

    with patch(
        "program.services.content.overseerr.item_exists_by_any_id", _fake_exists
    ):
        results = list(service.run(MediaItem({})))

    assert len(results) == 1
    assert results[0].media_items == []
    assert recorded_calls == [
        {
            "tvdb_id": None,
            "tmdb_id": "603",
            "imdb_id": "tt0133093",
            "item_type": "movie",
        }
    ]
