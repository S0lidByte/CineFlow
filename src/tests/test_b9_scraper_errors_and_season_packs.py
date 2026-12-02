from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from requests import HTTPError

from program.media.item import Episode, Movie, Season, Show
from program.services.scrapers import Scraping
from program.services.scrapers.comet import Comet
from program.services.scrapers.jackett import Jackett
from program.services.scrapers.mediafusion import Mediafusion
from program.services.scrapers.orionoid import Orionoid
from program.services.scrapers.prowlarr import (
    Capabilities,
    Indexer,
    Prowlarr,
    SearchParams,
)
from program.services.scrapers.rarbg import Rarbg
from program.services.scrapers.shared import parse_results
from program.services.scrapers.stremthru import StremThru
from program.utils.exceptions import RateLimitError

VALID_HASH = "00112233445566778899aabbccddeeff00112233"


def _mock_http_response(
    status_code: int,
    *,
    headers: dict[str, str] | None = None,
    text: str = "<html><body>502 Bad Gateway</body></html>",
    json_payload: object = None,
    json_error: Exception | None = None,
):
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = status_code < 400
    resp.headers = headers or {}
    resp.text = text
    resp.data = None
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = json_payload

    def _raise_for_status():
        if not resp.ok:
            err = HTTPError(f"HTTP {status_code}")
            err.response = resp
            raise err

    resp.raise_for_status.side_effect = _raise_for_status
    return resp


def _build_scraper(cls):
    svc = cls.__new__(cls)
    svc.initialized = True
    svc.timeout = 5
    svc.session = MagicMock()
    if cls is Comet:
        svc.key = "comet"
        svc.encoded_string = "cfg"
    elif cls is Mediafusion:
        svc.key = "mediafusion"
        svc.encrypted_string = "enc"
    elif cls is StremThru:
        svc.key = "stremthru"
    elif cls is Jackett:
        svc.key = "jackett"
        svc.api_key = "key"
        svc.settings = SimpleNamespace(timeout=5)
    elif cls is Rarbg:
        svc.key = "rarbg"
    elif cls is Orionoid:
        svc.key = "orionoid"
        svc.is_unlimited = True
        svc.settings = SimpleNamespace(
            api_key="12345678901234567890123456789012",
            cached_results_only=False,
            parameters=[],
        )
    return svc


@pytest.mark.parametrize(
    "scraper_cls",
    [Comet, Mediafusion, StremThru, Jackett, Rarbg, Orionoid],
)
@pytest.mark.parametrize(
    ("retry_header", "expected_retry_after"),
    [("42", 42.0), ("later", None)],
)
def test_scrapers_propagate_429_rate_limit_instead_of_swallowing(
    scraper_cls, retry_header, expected_retry_after
):
    svc = _build_scraper(scraper_cls)
    svc.session.get.return_value = _mock_http_response(
        429,
        headers={"Retry-After": retry_header},
        json_error=ValueError("not json"),
    )
    movie = Movie({"title": "The Matrix", "imdb_id": "tt0133093", "tmdb_id": "603"})

    with pytest.raises(RateLimitError) as exc_info:
        svc.run(movie)

    assert exc_info.value.retry_after == expected_retry_after


@pytest.mark.parametrize(
    "scraper_cls",
    [Comet, Mediafusion, StremThru, Jackett, Rarbg, Orionoid],
)
def test_scrapers_5xx_raises_http_error_in_scrape_and_survives_non_json_html(
    scraper_cls,
):
    svc = _build_scraper(scraper_cls)
    svc.session.get.return_value = _mock_http_response(
        502,
        text="<html>502 Bad Gateway</html>",
        json_error=ValueError("invalid json"),
    )
    movie = Movie({"title": "The Matrix", "imdb_id": "tt0133093", "tmdb_id": "603"})

    with pytest.raises(HTTPError):
        svc.scrape(movie)

    # .run() catches non-429 upstream errors cleanly after logging
    assert svc.run(movie) == {}


def test_prowlarr_transient_429_and_502_html_preserve_indexers_and_raise_429():
    import threading

    prowlarr = Prowlarr.__new__(Prowlarr)
    prowlarr.key = "prowlarr"
    prowlarr.timeout = 5
    prowlarr.headers = {"X-Api-Key": "secret"}
    prowlarr._indexers_lock = threading.Lock()
    prowlarr._infohash_semaphore = threading.BoundedSemaphore(2)
    prowlarr._periodic_indexer_scan = MagicMock()
    prowlarr.session = MagicMock()

    caps = Capabilities(
        supports_raw_search=True,
        categories=[],
        search_params=SearchParams(search=["q"], movie=["q"], tv=["q"]),
    )
    idx_a = Indexer(
        id=1,
        name="IndexerA",
        enable=True,
        protocol="torrent",
        capabilities=caps,
    )
    idx_b = Indexer(
        id=2,
        name="IndexerB",
        enable=True,
        protocol="torrent",
        capabilities=caps,
    )
    prowlarr.indexers = [idx_a, idx_b]

    # 1. 502 HTML response from idx_a must NOT remove idx_a or crash with JSONDecodeError
    prowlarr.session.get.return_value = _mock_http_response(
        502,
        text="<html>502 Bad Gateway</html>",
        json_error=ValueError("invalid json"),
    )
    assert prowlarr.scrape_indexer(idx_a, Movie({"title": "Inception"}), 1e12) == {}
    assert idx_a in prowlarr.indexers

    # 2. 429 must keep indexer and propagate RateLimitError when no indexer returns torrents
    prowlarr.session.get.return_value = _mock_http_response(
        429,
        headers={"Retry-After": "15"},
        json_error=ValueError("not json"),
    )
    with pytest.raises(RateLimitError) as err:
        prowlarr.scrape(Movie({"title": "Inception"}))
    assert err.value.retry_after == 15.0
    assert idx_a in prowlarr.indexers and idx_b in prowlarr.indexers

    # 3. Partial success: if one indexer is rate-limited and sibling returns streams, streams win
    ok_resp = _mock_http_response(
        200,
        json_payload=[{"title": "Inception.2010.1080p.BluRay", "infoHash": VALID_HASH}],
    )
    rate_resp = _mock_http_response(429, headers={"Retry-After": "15"})
    prowlarr.session.get.side_effect = [rate_resp, ok_resp]
    torrents = prowlarr.scrape(Movie({"title": "Inception"}))
    assert VALID_HASH in torrents
    assert idx_a in prowlarr.indexers and idx_b in prowlarr.indexers

    # 4. Permanent 404 still removes dead indexer cleanly
    prowlarr.session.get.side_effect = None
    prowlarr.session.get.return_value = _mock_http_response(
        404,
        json_payload={"message": "Indexer not found"},
    )
    assert prowlarr.scrape_indexer(idx_b, Movie({"title": "Inception"}), 1e12) == {}
    assert idx_b not in prowlarr.indexers


def test_scraping_manager_isolates_partial_rate_limit_and_propagates_total_rate_limit():
    movie = Movie({"title": "The Matrix", "imdb_id": "tt0133093", "year": 1999})

    rl_svc = MagicMock()
    rl_svc.key = "comet"
    rl_svc.run.side_effect = RateLimitError("limited", retry_after=25.0)

    empty_svc = MagicMock()
    empty_svc.key = "zilean"
    empty_svc.run.return_value = {}

    scraping = Scraping.__new__(Scraping)
    scraping.initialized_services = [rl_svc, empty_svc]

    # Total starvation under rate limit must re-raise RateLimitError
    with pytest.raises(RateLimitError) as exc_info:
        scraping.scrape(movie, verbose_logging=False, manual=True)
    assert exc_info.value.retry_after == 25.0

    # Partial availability: sibling returns a valid torrent -> streams win
    healthy_svc = MagicMock()
    healthy_svc.key = "torrentio"
    healthy_svc.run.return_value = {VALID_HASH: "The.Matrix.1999.1080p.BluRay"}
    scraping.initialized_services = [rl_svc, healthy_svc]

    parsed = scraping.scrape(movie, verbose_logging=False, manual=True)
    assert VALID_HASH in parsed


def test_parse_results_show_ignores_specials_and_unreleased_seasons_for_packs():
    from sqlalchemy.orm.attributes import set_committed_value

    past = datetime.now() - timedelta(days=30)
    future = datetime.now() + timedelta(days=30)

    show = Show({"title": "Severance", "year": 2022})

    specials = Season({"number": 1, "aired_at": past})
    set_committed_value(specials, "number", 0)
    specials.episodes = [Episode({"number": 1, "aired_at": past})]

    s1 = Season({"number": 1, "aired_at": past})
    s1.episodes = [
        Episode({"number": 1, "aired_at": past}),
        Episode({"number": 2, "aired_at": past}),
        Episode({"number": 3, "aired_at": past}),
        Episode({"number": 4, "aired_at": future}),  # unaired finale
    ]

    s2_unreleased = Season({"number": 2, "aired_at": future})
    s2_unreleased.episodes = [Episode({"number": 1, "aired_at": future})]

    show.add_season(specials)
    show.add_season(s1)
    show.add_season(s2_unreleased)

    season_pack = parse_results(
        show,
        {VALID_HASH: "Severance.S01.1080p.WEB-DL.DDP5.1.H264"},
    )
    assert VALID_HASH in season_pack

    seasonless_aired_pack = parse_results(
        show,
        {VALID_HASH: "Severance.E01-E03.1080p.WEB-DL"},
    )
    assert VALID_HASH in seasonless_aired_pack


def test_parse_results_season_accepts_aired_only_pack_when_future_episodes_exist():
    past = datetime.now() - timedelta(days=10)
    future = datetime.now() + timedelta(days=10)

    show = Show({"title": "Andor", "year": 2022})
    season = Season({"number": 2, "aired_at": past})
    season.episodes = [
        Episode({"number": 1, "aired_at": past}),
        Episode({"number": 2, "aired_at": past}),
        Episode({"number": 3, "aired_at": past}),
        Episode({"number": 4, "aired_at": future}),
        Episode({"number": 5, "aired_at": None}),
    ]
    show.add_season(season)

    streams = parse_results(
        season,
        {VALID_HASH: "Andor.S02E01-E03.1080p.WEB-DL.H264"},
    )
    assert VALID_HASH in streams
