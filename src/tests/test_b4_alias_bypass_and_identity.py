"""Regression and Gate-1 repro tests for Batch B4 (NEW-H1 alias bypass + C4 inner-file identity)."""

from unittest.mock import Mock, patch

import pytest
from RTN import RTN, DefaultRanking, ParsedData
from RTN.exceptions import GarbageTorrent
from RTN.models import SettingsModel

from program.media.item import Episode, Movie, Season, Show
from program.services.downloaders import Downloader
from program.services.downloaders.models import (
    DebridFile,
    DownloadedTorrent,
    TorrentContainer,
    TorrentContentMismatchException,
    TorrentInfo,
)
from program.services.scrapers.shared import _rank_with_language_compat, parse_results

INFOHASH = "b" * 40


@pytest.fixture
def downloader():
    with patch.object(Downloader, "__init__", lambda *_: None):
        instance = Downloader()
        instance.service = Mock(name="service")
        instance._service_cooldowns = {}
        return instance


def _show(
    title: str = "Breaking Bad", year: int | None = 2008
) -> tuple[Show, Season, Episode]:
    data: dict = {"imdb_id": "tt0903747", "requested_by": "user", "title": title}
    if year is not None:
        data["year"] = year
    show = Show(data)
    season = Season({"number": 1})
    ep = Episode({"number": 1})
    season.add_episode(ep)
    show.add_season(season)
    ep.parent = season
    season.parent = show
    return show, season, ep


def _download(filename: str, *, torrent_name: str | None = None) -> DownloadedTorrent:
    file = DebridFile(
        file_id=1,
        filename=filename,
        filesize=1_000_000_000,
        download_url="https://example.com/file",
    )
    return DownloadedTorrent(
        id=1,
        infohash=INFOHASH,
        container=TorrentContainer(infohash=INFOHASH, files=[file]),
        info=TorrentInfo(id=1, name=torrent_name or filename),
    )


def test_single_word_show_rejects_unrelated_superstring_via_alias_retry():
    """NEW-H1: 'Lost' must never match 'Lost in Space' and 'Dark' must never match 'Dark Matter'."""
    settings = SettingsModel()
    settings.options.title_similarity = 0.85
    settings.languages.required = []

    lost_show = Show({"title": "Lost", "year": 2004})
    with pytest.raises(GarbageTorrent):
        _rank_with_language_compat(
            RTN(settings, DefaultRanking()),
            settings,
            raw_title="Lost.in.Space.S01E01.1080p.WEB-DL-GRP",
            infohash=INFOHASH,
            correct_title="Lost",
            remove_trash=True,
            aliases={},
            item=lost_show,
        )

    dark_show = Show({"title": "Dark", "year": 2017})
    with pytest.raises(GarbageTorrent):
        _rank_with_language_compat(
            RTN(settings, DefaultRanking()),
            settings,
            raw_title="Dark.Matter.S01E01.1080p.WEB-DL-GRP",
            infohash=INFOHASH,
            correct_title="Dark",
            remove_trash=True,
            aliases={},
            item=dark_show,
        )


def test_reverse_substring_rejects_shorter_title_inside_longer_show_title():
    """NEW-H1: 'Band of Brothers' must not accept a release parsed as 'Brothers'."""
    settings = SettingsModel()
    settings.options.title_similarity = 0.85
    settings.languages.required = []
    show = Show({"title": "Band of Brothers", "year": 2001})

    with pytest.raises(GarbageTorrent):
        _rank_with_language_compat(
            RTN(settings, DefaultRanking()),
            settings,
            raw_title="Brothers.S01E01.1080p.WEB-DL-GRP",
            infohash=INFOHASH,
            correct_title="Band of Brothers",
            remove_trash=True,
            aliases={},
            item=show,
        )


def test_trailing_token_substring_rejected_when_not_prefix():
    """NEW-H1: A title appearing only at the end of an unrelated title must be rejected."""
    settings = SettingsModel()
    settings.options.title_similarity = 0.85
    settings.languages.required = []
    show = Show({"title": "Bloodlust"})

    with pytest.raises(GarbageTorrent):
        _rank_with_language_compat(
            RTN(settings, DefaultRanking()),
            settings,
            raw_title="Lost.Bloodlust.S01E01.1080p.WEB-DL-GRP",
            infohash=INFOHASH,
            correct_title="Bloodlust",
            remove_trash=True,
            aliases={},
            item=show,
        )


def test_legitimate_arc_subtitle_preserves_true_lev_ratio_instead_of_laundering_to_1():
    """NEW-H1: Valid arc retry must preserve real similarity (< 1.0) and manual <0.70 gate."""
    settings = SettingsModel()
    settings.options.title_similarity = 0.85
    settings.languages.required = []
    settings.custom_ranks.extras.dubbed.fetch = True

    show = Show({"title": "Super Dragon Ball Heroes"})
    raw_title = "[Grupa Mirai] Super Dragon Ball Heroes Big Bang Mission - 19 [WEB 1080p AAC] [PL]"

    torrent = _rank_with_language_compat(
        RTN(settings, DefaultRanking()),
        settings,
        raw_title=raw_title,
        infohash=INFOHASH,
        correct_title="Super Dragon Ball Heroes",
        remove_trash=True,
        aliases={},
        item=show,
    )
    assert torrent.lev_ratio < 0.85

    # Manual mode uses lev_ratio < 0.7 guard; a bloated suffix (~0.62 similarity) must not launder to 1.0
    bloated_title = (
        "Super.Dragon.Ball.Heroes.Galactic.Space.Station.Chronicles.S01E01.1080p"
    )
    streams = parse_results(show, {INFOHASH: bloated_title}, manual=True)
    assert streams == {}
    assert (
        parse_results(
            Show({"title": "Lost"}),
            {INFOHASH: "Lost.in.Space.S01E01.1080p"},
            manual=True,
        )
        == {}
    )


def test_multi_word_anime_arc_accepted_and_single_word_requires_indexer_alias():
    """NEW-H1: Multi-word arc continuation works, while single-word titles require an indexer alias."""
    settings = SettingsModel()
    settings.options.title_similarity = 0.85
    settings.languages.required = []
    settings.custom_ranks.extras.dubbed.fetch = True

    sao = Show({"title": "Sword Art Online", "is_anime": True})
    torrent = _rank_with_language_compat(
        RTN(settings, DefaultRanking()),
        settings,
        raw_title="[SubsPlease] Sword Art Online Alicization - 01 [1080p].mkv",
        infohash=INFOHASH,
        correct_title="Sword Art Online",
        remove_trash=True,
        aliases={},
        item=sao,
    )
    assert torrent.infohash == INFOHASH
    assert torrent.lev_ratio < 0.85

    with pytest.raises(GarbageTorrent):
        _rank_with_language_compat(
            RTN(settings, DefaultRanking()),
            settings,
            raw_title="Hunter.X.Hunter.Midnight.Sun.S01E01.1080p.mkv",
            infohash=INFOHASH,
            correct_title="Hunter",
            remove_trash=True,
            aliases={},
            item=Show({"title": "Hunter", "is_anime": True}),
        )


def test_tv_update_item_attributes_rejects_wrong_show_inner_file(downloader):
    """C4: Show, Season, and Episode must validate inner debrid file identity."""
    show, season, ep = _show("Breaking Bad", year=2008)

    for target in (show, season, ep):
        result = _download("Wrong.Show.S01E01.1080p.mkv")
        with pytest.raises(TorrentContentMismatchException):
            downloader.update_item_attributes(target, result)


def test_file_matches_item_identity_checks_movie_against_non_movie_parsed_type(
    downloader,
):
    """C4: Mis-parsed non-movie files must still fail identity check for unrelated movies."""
    movie = Movie(
        {
            "imdb_id": "tt0133093",
            "requested_by": "user",
            "title": "The Matrix",
            "year": 1999,
        }
    )
    wrong_parsed = ParsedData(
        raw_title="Wrong.Show.S01E01.1080p.mkv",
        parsed_title="Wrong Show",
        seasons=[1],
        episodes=[1],
        type="show",
    )
    assert downloader._file_matches_item_identity(movie, wrong_parsed) is False

    result = _download("Wrong.Show.S01E01.1080p.mkv")
    with pytest.raises(TorrentContentMismatchException):
        downloader.update_item_attributes(movie, result)


def test_tv_pack_titleless_file_uses_torrent_name_identity(downloader):
    """C4: Titleless inner pack file like S01E01.mkv follows pack root identity safely."""
    show, _, _ = _show("Breaking Bad", year=2008)

    good_result = _download(
        "S01E01.mkv", torrent_name="Breaking.Bad.S01.Complete.1080p"
    )
    with patch.object(downloader, "_update_attributes") as update:
        assert downloader.update_item_attributes(show, good_result) is True
    update.assert_called_once()

    bad_result = _download("S01E01.mkv", torrent_name="Wrong.Show.S01.Complete.1080p")
    with pytest.raises(TorrentContentMismatchException):
        downloader.update_item_attributes(show, bad_result)


def test_tv_anime_arc_inner_file_accepted(downloader):
    """C4: Legitimate anime arc subtitle in inner filename remains accepted for anime Shows."""
    show, _, _ = _show("Super Dragon Ball Heroes", year=2018)
    show.is_anime = True
    result = _download(
        "[Grupa Mirai] Super Dragon Ball Heroes Big Bang Mission - 01 [1080p].mkv"
    )
    with patch.object(downloader, "_update_attributes") as update:
        assert downloader.update_item_attributes(show, result) is True
    update.assert_called_once()


def test_live_action_spinoff_prefix_and_movie_sample_only_rejected(downloader):
    """Qodo PR #404 follow-up: non-anime spin-offs and sample-only movie torrents raise mismatch."""
    walking_dead, _, _ = _show("The Walking Dead", year=2010)
    with pytest.raises(TorrentContentMismatchException):
        downloader.update_item_attributes(
            walking_dead, _download("The.Walking.Dead.World.Beyond.S01E01.1080p.mkv")
        )

    law_and_order, _, _ = _show("Law & Order", year=1990)
    with pytest.raises(TorrentContentMismatchException):
        downloader.update_item_attributes(
            law_and_order,
            _download("Law.and.Order.Special.Victims.Unit.S01E01.1080p.mkv"),
        )

    matrix = Movie(
        {
            "imdb_id": "tt0133093",
            "requested_by": "user",
            "title": "The Matrix",
            "year": 1999,
        }
    )
    with pytest.raises(TorrentContentMismatchException):
        downloader.update_item_attributes(matrix, _download("sample.mkv"))


def test_numeric_titles_and_pack_1x01_patterns(downloader):
    """C4: Numeric titles ('1917', '300', '1883', '24') and '1x01.mkv' pack files behave accurately."""
    movie_1917 = Movie(
        {"imdb_id": "tt8579674", "requested_by": "user", "title": "1917", "year": 2019}
    )
    with patch.object(downloader, "_update_attributes") as update:
        assert (
            downloader.update_item_attributes(
                movie_1917, _download("1917.2019.1080p.BluRay.mkv")
            )
            is True
        )
    update.assert_called_once()

    matrix = Movie(
        {
            "imdb_id": "tt0133093",
            "requested_by": "user",
            "title": "The Matrix",
            "year": 1999,
        }
    )
    with pytest.raises(TorrentContentMismatchException):
        downloader.update_item_attributes(matrix, _download("1917.2019.1080p.mkv"))

    breaking_bad, _, _ = _show("Breaking Bad", year=2008)
    for wrong_show_file in ("1883.S01E01.1080p.mkv", "24.S01E01.1080p.mkv"):
        with pytest.raises(TorrentContentMismatchException):
            downloader.update_item_attributes(breaking_bad, _download(wrong_show_file))

    for titleless_file in ("1x01.mkv", "S01/E01.mkv", "S01E01-E02.mkv", "E01-E02.mkv"):
        ep_pack, ep_season = _show("Breaking Bad", year=2008)[:2]
        ep_season.add_episode(Episode({"number": 2}))
        with patch.object(downloader, "_update_attributes") as update:
            assert (
                downloader.update_item_attributes(
                    ep_pack,
                    _download(
                        titleless_file, torrent_name="Breaking.Bad.S01.Complete.1080p"
                    ),
                )
                is True
            )
        update.assert_called()

    with pytest.raises(GarbageTorrent):
        settings = SettingsModel()
        settings.options.title_similarity = 0.85
        settings.languages.required = []
        _rank_with_language_compat(
            RTN(settings, DefaultRanking()),
            settings,
            raw_title="The.Dark.Crystal.S01E01.1080p.WEB-DL-GRP",
            infohash=INFOHASH,
            correct_title="The Dark",
            remove_trash=True,
            aliases={},
            item=Show({"title": "The Dark"}),
        )
