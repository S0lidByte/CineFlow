"""Regression tests for Wave 3 Batch B12 (NEW-H3 subtitle providers & NEW-H4 VFS subtitle colons)."""

from __future__ import annotations

import base64
import errno
import io
import zipfile
import zlib
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import trio
from loguru import logger

from tests.test_rivenvfs import _ensure_pyfuse3

_ensure_pyfuse3()
import pyfuse3

from program.services.filesystem.vfs.rivenvfs import RivenVFS
from program.services.filesystem.vfs.vfs_node import VFSFile
from program.services.post_processing.subtitles.providers.base import (
    SubtitleItem,
)
from program.services.post_processing.subtitles.providers.opensubtitles import (
    OpenSubtitlesProvider,
)
from program.services.post_processing.subtitles.providers.subdl import (
    SubDLProvider,
    extract_srt_from_zip,
)


def _compress_os_sub(text: str) -> str:
    compressed = zlib.compress(text.encode("utf-8"))
    return base64.b64encode(compressed).decode("ascii")


def _build_zip(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, body in entries.items():
            raw = body.encode("utf-8") if isinstance(body, str) else body
            zf.writestr(name, raw)
    return buf.getvalue()


def _make_mock_vfs(tmp_path):
    cache_dir = tmp_path / "riven-cache"
    cache_dir.mkdir()
    with (
        patch("pyfuse3.init"),
        patch("threading.Thread"),
        patch("kink.di"),
        patch(
            "program.services.filesystem.vfs.rivenvfs.settings_manager"
        ) as mock_settings,
        patch.object(RivenVFS, "sync", return_value=None),
    ):
        mock_settings.settings.filesystem.cache_dir = cache_dir
        mock_settings.settings.filesystem.cache_hot_dir = None
        mock_settings.settings.filesystem.cache_max_size_mb = 100
        mock_settings.settings.filesystem.tmpfs_cache_max_mb = 1024
        mock_settings.settings.filesystem.cache_ttl_seconds = 3600
        mock_settings.settings.filesystem.cache_eviction = "LRU"
        mock_settings.settings.filesystem.cache_metrics = False
        mock_settings.settings.filesystem.library_profiles = {}

        vfs = RivenVFS(mountpoint=str(tmp_path / "mock_mtpt"), downloader=MagicMock())
        vfs.vfs_db = MagicMock()
        vfs.vfs_db.get_subtitle_content = MagicMock(
            return_value=b"1\n00:00:01,000\nHi\n"
        )
        vfs._active_streams_lock = MagicMock()
        vfs._active_streams_lock.__aenter__ = AsyncMock(return_value=None)
        vfs._active_streams_lock.__aexit__ = AsyncMock(return_value=None)
        return vfs


def test_subtitle_service_falls_back_when_opensubtitles_returns_vip_stub(
    monkeypatch, tmp_path
) -> None:
    """NEW-H3: SubtitleService must skip VIP stub from OpenSubtitles and save SubDL fallback."""
    from types import SimpleNamespace

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from program.db.base_model import get_base_metadata
    from program.media.item import Movie
    from program.media.media_entry import MediaEntry
    from program.media.subtitle_entry import SubtitleEntry
    from program.services.post_processing.subtitles.subtitle import SubtitleService

    db_file = tmp_path / "b12_sub.db"
    engine = create_engine(f"sqlite:///{db_file}")
    get_base_metadata().create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with session_factory() as session:
            movie = Movie({"title": "Arrival", "year": 2016, "imdb_id": "tt2543164"})
            movie.filesystem_entries.append(
                MediaEntry(
                    original_filename="Arrival.2016.1080p.WEB-DL.mkv",
                    file_size=123456,
                )
            )
            session.add(movie)
            session.commit()

            os_provider = OpenSubtitlesProvider.__new__(OpenSubtitlesProvider)
            os_provider.token = "tok"
            os_provider._ensure_authenticated = MagicMock(return_value=True)
            os_provider.server = MagicMock()
            os_provider.server.DownloadSubtitles.return_value = {
                "status": "200 OK",
                "data": [
                    {
                        "idsubtitlefile": "os-vip-1",
                        "data": _compress_os_sub(
                            "This subtitle is only available for OpenSubtitles VIP"
                        ),
                    }
                ],
            }
            os_provider.search_subtitles = MagicMock(  # type: ignore[method-assign]
                return_value=[
                    SubtitleItem(
                        id="os-vip-1",
                        language="eng",
                        filename="Arrival.2016.1080p.WEB-DL.srt",
                        download_count=500,
                        rating=9.0,
                        matched_by="tag",
                        movie_hash=None,
                        movie_name="Arrival",
                        provider="opensubtitles",
                        score=5000.0,
                    )
                ]
            )

            subdl_provider = MagicMock()
            subdl_provider.name = "subdl"
            subdl_provider.search_subtitles.return_value = [
                SubtitleItem(
                    id="/subtitle/arrival.zip",
                    language="eng",
                    filename="Arrival.2016.1080p.WEB-DL.srt",
                    download_count=0,
                    rating=0.0,
                    matched_by="imdb",
                    movie_hash=None,
                    movie_name="Arrival",
                    provider="subdl",
                    score=3200.0,
                )
            ]
            subdl_provider.download_subtitle.return_value = (
                "1\n00:00:01,000 --> 00:00:03,000\nReal SubDL Subtitle\n"
            )

            svc = SubtitleService.__new__(SubtitleService)
            svc.providers = [os_provider, subdl_provider]
            svc._get_existing_subtitle = MagicMock(return_value=None)  # type: ignore[method-assign]

            fake_riven = SimpleNamespace(
                services=SimpleNamespace(filesystem=SimpleNamespace(riven_vfs=None))
            )
            monkeypatch.setattr("program.program.riven", fake_riven)

            svc._fetch_subtitle_for_language(
                item=movie,
                language="eng",
                video_path="/movies/Arrival.2016.mkv",
                video_hash=None,
                file_size=123456,
                original_filename="Arrival.2016.1080p.WEB-DL.mkv",
                search_tags=None,
                imdb_id="tt2543164",
                season=None,
                episode=None,
                tmdb_id=None,
            )
            session.commit()

            stored = session.execute(select(SubtitleEntry)).scalars().all()
            assert len(stored) == 1
            assert "OpenSubtitles VIP" not in (stored[0].content or "")
            assert "Real SubDL Subtitle" in (stored[0].content or "")
    finally:
        engine.dispose()


def test_opensubtitles_download_rejects_vip_only_stub() -> None:
    """NEW-H3: OpenSubtitles VIP stub nag text must return None so fallback providers can run."""
    provider = OpenSubtitlesProvider.__new__(OpenSubtitlesProvider)
    provider.token = "tok"
    provider._ensure_authenticated = MagicMock(return_value=True)
    provider.server = MagicMock()
    provider.server.DownloadSubtitles.return_value = {
        "status": "200 OK",
        "data": [
            {
                "idsubtitlefile": "999",
                "data": _compress_os_sub(
                    "1\n00:00:00,000 --> 00:00:10,000\n"
                    "This subtitle is only available for OpenSubtitles VIP members.\n"
                ),
            }
        ],
    }

    item = SubtitleItem(
        id="999",
        language="eng",
        filename="Movie.2024.srt",
        download_count=10,
        rating=5.0,
        matched_by="imdbid",
        movie_hash=None,
        movie_name="Movie",
        provider="opensubtitles",
        score=2550.0,
    )
    assert provider.download_subtitle(item) is None


def test_subdl_search_redacts_api_key_in_error_log() -> None:
    """NEW-H3: Failed SubDL search_subtitles requests must never log raw api_key query params."""
    secret_key = "subdl_super_secret_token_98765"
    provider = SubDLProvider(api_key=secret_key)
    secret_url = (
        f"https://api.subdl.com/api/v1/subtitles?api_key={secret_key}&tmdb_id=1"
    )
    req = httpx.Request("GET", secret_url)
    resp = httpx.Response(status_code=500, request=req)
    provider._client.get = MagicMock(  # type: ignore[method-assign]
        side_effect=httpx.HTTPStatusError(
            f"Server Error '500 Internal Server Error' for url '{secret_url}'",
            request=req,
            response=resp,
        )
    )

    logged: list[str] = []
    sink_id = logger.add(lambda msg: logged.append(str(msg)), level="ERROR")
    try:
        res = provider.search_subtitles(imdb_id="", tmdb_id="1", language="eng")
    finally:
        logger.remove(sink_id)
        provider.close()

    assert res == []
    assert logged
    combined = "\n".join(logged)
    assert secret_key not in combined
    assert "[REDACTED]" in combined


def test_subdl_tv_search_coerces_string_season_episode_and_season_packs() -> None:
    """NEW-H3: TV filtering coerces numeric strings and keeps matching season packs."""
    provider = SubDLProvider(api_key="test-key")
    payload = {
        "status": True,
        "subtitles": [
            {
                "release_name": "Severance.S01E02.1080p",
                "name": "Severance",
                "lang": "en",
                "url": "/subtitle/ep2.zip",
                "season": "1",
                "episode": "2",
            },
            {
                "release_name": "Severance.S01.Complete.Pack",
                "name": "Severance",
                "lang": "en",
                "url": "/subtitle/s1pack.zip",
                "season": "1",
                "episode": None,
                "episode_from": "1",
                "episode_end": "9",
            },
            {
                "release_name": "Severance.S01E03.1080p",
                "name": "Severance",
                "lang": "en",
                "url": "/subtitle/ep3.zip",
                "season": "1",
                "episode": "3",
            },
            {
                "release_name": "Severance.S02E02.1080p",
                "name": "Severance",
                "lang": "en",
                "url": "/subtitle/s2e2.zip",
                "season": "2",
                "episode": "2",
            },
            {
                "release_name": "Severance.S01.LatePack",
                "name": "Severance",
                "lang": "en",
                "url": "/subtitle/s1late.zip",
                "season": 1,
                "episode": None,
                "episode_from": 5,
                "episode_end": 9,
            },
        ],
    }
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = payload
    provider._client.get = MagicMock(return_value=resp)  # type: ignore[method-assign]

    results = provider.search_subtitles(
        imdb_id="",
        tmdb_id="95396",
        season=1,
        episode=2,
        language="eng",
        filename="Severance.S01E02.1080p.WEB-DL.mkv",
    )
    provider.close()

    urls = [item.id for item in results]
    assert urls == ["/subtitle/ep2.zip", "/subtitle/s1pack.zip"]


def test_subdl_zip_extract_selects_matching_episode_from_pack() -> None:
    """NEW-H3: Multi-episode SubDL ZIPs must pick the requested episode and skip macOS metadata."""
    zip_bytes = _build_zip(
        {
            "__MACOSX/._Show.S01E01.srt": "CORRUPT RESOURCE FORK",
            "Pack/Show.S01E01.srt": "EPISODE 1",
            "Pack/Show.S01E02.srt": "EPISODE 2",
            "Pack/Show.1x03.srt": "EPISODE 3",
        }
    )

    assert extract_srt_from_zip(zip_bytes, season=1, episode=2) == "EPISODE 2"
    assert extract_srt_from_zip(zip_bytes, season=1, episode=3) == "EPISODE 3"
    assert extract_srt_from_zip(zip_bytes, season=1, episode=9) is None


def test_subdl_download_passes_season_and_episode_to_zip_extractor() -> None:
    """NEW-H3: SubDLProvider.download_subtitle selects the matching episode from pack ZIPs."""
    provider = SubDLProvider(api_key="test-key")
    search_payload = {
        "status": True,
        "subtitles": [
            {
                "release_name": "Andor.S01.Complete.Pack",
                "name": "Andor",
                "lang": "en",
                "url": "/subtitle/andor_pack.zip",
                "season": "1",
                "episode": None,
            }
        ],
    }
    search_resp = MagicMock()
    search_resp.raise_for_status = MagicMock()
    search_resp.json.return_value = search_payload

    dl_resp = MagicMock()
    dl_resp.raise_for_status = MagicMock()
    dl_resp.content = _build_zip(
        {
            "Andor.S01E01.srt": "ANDOR E01",
            "Andor.S01E04.srt": "ANDOR E04",
        }
    )

    def _fake_get(url, params=None, timeout=None):
        if params is not None:
            return search_resp
        return dl_resp

    provider._client.get = _fake_get  # type: ignore[method-assign]
    items = provider.search_subtitles(
        imdb_id="tt9253284", season=1, episode=4, language="eng"
    )
    assert len(items) == 1
    assert provider.download_subtitle(items[0]) == "ANDOR E04"
    provider.close()


def test_subdl_scoring_competes_with_opensubtitles_and_prefers_release_match() -> None:
    """NEW-H3: SubDL scores on the 0-10000 OpenSubtitles scale and boosts release matches."""
    provider = SubDLProvider(api_key="test-key")
    payload = {
        "status": True,
        "subtitles": [
            {
                "release_name": "Dune.Part.Two.2024.2160p.WEB-DL.DDP5.1.H265-FLUX",
                "name": "Dune: Part Two",
                "lang": "en",
                "url": "/subtitle/release.zip",
            },
            {
                "release_name": "Dune.Part.Two.2024.720p.CAM-OTHER",
                "name": "Dune: Part Two",
                "lang": "en",
                "url": "/subtitle/other.zip",
            },
        ],
    }
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = payload
    provider._client.get = MagicMock(return_value=resp)  # type: ignore[method-assign]

    results = provider.search_subtitles(
        imdb_id="",
        tmdb_id="693134",
        language="eng",
        filename="Dune.Part.Two.2024.2160p.WEB-DL.DDP5.1.H265-FLUX.mkv",
    )
    provider.close()

    by_id = {item.id: item.score for item in results}
    assert by_id["/subtitle/other.zip"] >= 2500.0
    assert by_id["/subtitle/release.zip"] > by_id["/subtitle/other.zip"]
    assert by_id["/subtitle/release.zip"] < 5000.0


def test_rivenvfs_subtitle_read_supports_colons_in_parent_filename(tmp_path) -> None:
    """NEW-H4: Colons in parent_original_filename must not break subtitle reading."""
    vfs = _make_mock_vfs(tmp_path)

    async def _run() -> None:
        fh = pyfuse3.FileHandleT(10)
        vfs._file_handles[fh] = {
            "inode": 500,
            "last_read_end": 0,
            "subtitle_content": None,
        }
        vfs._inode_to_node[500] = VFSFile(
            name="Star.Trek.Picard.S01E01.eng.srt",
            inode=pyfuse3.InodeT(500),
            parent=vfs._root,
            original_filename="subtitle:Star.Trek:Picard:Part.1.1080p.mkv:eng",
            file_size=100,
            created_at="2026-01-01T00:00:00",
            updated_at="2026-01-01T00:00:00",
            entry_type="subtitle",
        )

        with patch("program.services.filesystem.vfs.rivenvfs.di") as di_mock:
            di_mock.__getitem__.return_value = MagicMock()
            chunk = await vfs.read(fh, 0, 5)
            assert chunk == b"1\n00:"
            vfs.vfs_db.get_subtitle_content.assert_called_once_with(
                "Star.Trek:Picard:Part.1.1080p.mkv",
                "eng",
            )

        # Malformed identifiers must still raise ENOENT cleanly
        for idx, bad_id in enumerate(
            ("subtitle:missing_language", "subtitle::eng", "subtitle:movie:"),
            start=501,
        ):
            bad_fh = pyfuse3.FileHandleT(idx)
            vfs._file_handles[bad_fh] = {
                "inode": idx,
                "last_read_end": 0,
                "subtitle_content": None,
            }
            vfs._inode_to_node[idx] = VFSFile(
                name="bad.srt",
                inode=pyfuse3.InodeT(idx),
                parent=vfs._root,
                original_filename=bad_id,
                file_size=100,
                created_at="2026-01-01T00:00:00",
                updated_at="2026-01-01T00:00:00",
                entry_type="subtitle",
            )
            with patch("program.services.filesystem.vfs.rivenvfs.di") as di_mock:
                di_mock.__getitem__.return_value = MagicMock()
                with pytest.raises(pyfuse3.FUSEError) as exc_info:
                    await vfs.read(bad_fh, 0, 5)
                assert exc_info.value.errno == errno.ENOENT

    trio.run(_run)


def test_opensubtitles_preserves_complete_subtitle_with_vip_credit() -> None:
    """Complete multi-cue SRT files mentioning OpenSubtitles VIP in credits must not be dropped."""
    cues = "\n".join(
        f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\nLine {i}\n"
        for i in range(1, 10)
    )
    full_srt = f"{cues}\n10\n00:01:00,000 --> 00:01:05,000\nSupport OpenSubtitles VIP\n"

    provider = OpenSubtitlesProvider.__new__(OpenSubtitlesProvider)
    provider.token = "tok"
    provider._ensure_authenticated = MagicMock(return_value=True)
    provider.server = MagicMock()
    provider.server.DownloadSubtitles.return_value = {
        "status": "200 OK",
        "data": [{"idsubtitlefile": "888", "data": _compress_os_sub(full_srt)}],
    }

    item = SubtitleItem(
        id="888",
        language="eng",
        filename="Movie.2024.srt",
        download_count=10,
        rating=5.0,
        matched_by="imdbid",
        movie_hash=None,
        movie_name="Movie",
        provider="opensubtitles",
        score=2550.0,
    )
    result = provider.download_subtitle(item)
    assert result is not None
    assert "Support OpenSubtitles VIP" in result


def test_subtitle_service_three_vip_notices_do_not_starve_subdl_fallback(
    monkeypatch, tmp_path
) -> None:
    """3 OpenSubtitles VIP stubs must not exhaust the download budget before SubDL is tried."""
    from types import SimpleNamespace

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from program.db.base_model import get_base_metadata
    from program.media.item import Movie
    from program.media.media_entry import MediaEntry
    from program.media.subtitle_entry import SubtitleEntry
    from program.services.post_processing.subtitles.subtitle import SubtitleService

    db_file = tmp_path / "b12_budget.db"
    engine = create_engine(f"sqlite:///{db_file}")
    get_base_metadata().create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with session_factory() as session:
            movie = Movie({"title": "Arrival", "year": 2016, "imdb_id": "tt2543164"})
            movie.filesystem_entries.append(
                MediaEntry(
                    original_filename="Arrival.2016.1080p.WEB-DL.mkv",
                    file_size=123456,
                )
            )
            session.add(movie)
            session.commit()

            os_provider = OpenSubtitlesProvider.__new__(OpenSubtitlesProvider)
            os_provider.token = "tok"
            os_provider._ensure_authenticated = MagicMock(return_value=True)
            os_provider.server = MagicMock()
            os_provider.server.DownloadSubtitles.return_value = {
                "status": "200 OK",
                "data": [
                    {
                        "idsubtitlefile": "os-vip",
                        "data": _compress_os_sub(
                            "This subtitle is only available for OpenSubtitles VIP"
                        ),
                    }
                ],
            }
            os_provider.search_subtitles = MagicMock(  # type: ignore[method-assign]
                return_value=[
                    SubtitleItem(
                        id=f"os-vip-{idx}",
                        language="eng",
                        filename="Arrival.2016.1080p.WEB-DL.srt",
                        download_count=500 - idx,
                        rating=9.0,
                        matched_by="tag",
                        movie_hash=None,
                        movie_name="Arrival",
                        provider="opensubtitles",
                        score=5000.0 - idx,
                    )
                    for idx in range(3)
                ]
            )

            subdl_provider = MagicMock()
            subdl_provider.name = "subdl"
            subdl_provider.search_subtitles.return_value = [
                SubtitleItem(
                    id="/subtitle/arrival-fallback.zip",
                    language="eng",
                    filename="Arrival.2016.1080p.WEB-DL.srt",
                    download_count=0,
                    rating=0.0,
                    matched_by="imdb",
                    movie_hash=None,
                    movie_name="Arrival",
                    provider="subdl",
                    score=3200.0,
                )
            ]
            subdl_provider.download_subtitle.return_value = (
                "1\n00:00:01,000 --> 00:00:03,000\nSubDL Fallback Worked\n"
            )

            svc = SubtitleService.__new__(SubtitleService)
            svc.providers = [os_provider, subdl_provider]
            svc._get_existing_subtitle = MagicMock(return_value=None)  # type: ignore[method-assign]

            fake_riven = SimpleNamespace(
                services=SimpleNamespace(filesystem=SimpleNamespace(riven_vfs=None))
            )
            monkeypatch.setattr("program.program.riven", fake_riven)

            svc._fetch_subtitle_for_language(
                item=movie,
                language="eng",
                video_path="/movies/Arrival.2016.mkv",
                video_hash=None,
                file_size=123456,
                original_filename="Arrival.2016.1080p.WEB-DL.mkv",
                search_tags=None,
                imdb_id="tt2543164",
                season=None,
                episode=None,
                tmdb_id=None,
            )
            session.commit()

            stored = session.execute(select(SubtitleEntry)).scalars().all()
            assert len(stored) == 1
            assert "SubDL Fallback Worked" in (stored[0].content or "")
    finally:
        engine.dispose()


def test_subdl_coerce_int_handles_unicode_superscript_safely() -> None:
    """Unicode digit characters like superscript '2' must return None instead of crashing search."""
    from program.services.post_processing.subtitles.providers.subdl import _coerce_int

    assert _coerce_int("²") is None
    assert _coerce_int(" 12 ") == 12
    assert _coerce_int(True) is None


def test_subdl_zip_extract_inspects_directory_episode_markers() -> None:
    """Episode markers in parent ZIP directory names must disambiguate English.srt packs."""
    pack = _build_zip(
        {
            "Show.S01E02/English.srt": "1\n00:00:01,000 --> 00:00:02,000\nDir Episode Two\n",
            "Show.S01E03/English.srt": "1\n00:00:01,000 --> 00:00:02,000\nDir Episode Three\n",
        }
    )
    extracted = extract_srt_from_zip(pack, season=1, episode=2)
    assert extracted is not None
    assert "Dir Episode Two" in extracted

    single_wrong = _build_zip(
        {
            "Show.S01E01/English.srt": "1\n00:00:01,000 --> 00:00:02,000\nDir Episode One\n"
        }
    )
    assert extract_srt_from_zip(single_wrong, season=1, episode=2) is None

    dir_ep_with_res_stem = _build_zip(
        {
            "Episode 02/1080p.srt": "1\n00:00:01,000 --> 00:00:02,000\nDir Episode Two\n",
            "Episode 03/1080p.srt": "1\n00:00:01,000 --> 00:00:02,000\nDir Episode Three\n",
        }
    )
    extracted_res = extract_srt_from_zip(dir_ep_with_res_stem, season=1, episode=2)
    assert extracted_res is not None
    assert "Dir Episode Two" in extracted_res
