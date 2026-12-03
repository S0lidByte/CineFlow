"""
SubDL subtitle provider.

Ports the riven-ts ``plugin-subdl`` search + ZIP download flow into CineFlow's
``SubtitleProvider`` interface. SubDL prefers TMDB IDs and returns ISO 639-1
language codes; downloads are ZIP archives containing ``.srt`` files.
"""

from __future__ import annotations

import io
import os
import re
import zipfile
from typing import Any, cast
from urllib.parse import urljoin

import httpx
from babelfish import Error as BabelfishError
from babelfish import Language
from loguru import logger

from program.contracts.telemetry import redact_text

from .base import SubtitleItem, SubtitleProvider
from .opensubtitles import normalize_language_to_alpha3

SUBDL_API_BASE = "https://api.subdl.com/api/v1/"
SUBDL_DOWNLOAD_BASE = "https://dl.subdl.com"
SUBDL_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def alpha3_to_alpha2(language: str) -> str:
    """Convert ISO 639-3 (or similar) to ISO 639-1 for SubDL queries."""
    try:
        language_str = str(language).strip().lower()
        if not language_str:
            return "en"
        if len(language_str) == 2:
            return language_str
        lang_obj = Language(language_str)
        alpha2 = getattr(lang_obj, "alpha2", None)
        if alpha2:
            return cast(str, alpha2)
    except (BabelfishError, ValueError, KeyError, AttributeError):
        pass
    return "en"


def _coerce_int(value: Any) -> int | None:
    """Coerce ints and numeric strings (excluding booleans) into integers."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.isdigit():
            try:
                return int(cleaned)
            except ValueError:
                return None
    return None


def _decode_srt_bytes(raw: bytes) -> str:
    """Decode subtitle bytes trying common UTF-8 / Latin-1 encodings."""
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _zip_entry_matches_episode(
    entry_name: str, *, season: int | None, episode: int
) -> int:
    """
    Score how strongly a ZIP entry filename matches the target episode.

    Returns:
        3 = exact (season + episode) match (e.g. S01E02 / 1x02)
        2 = episode marker match without a conflicting season (e.g. E02 / Episode 2)
        1 = ambiguous (no recognizable episode marker in entry filename)
        0 = explicitly belongs to a different season or episode
    """
    full_norm = entry_name.replace("\\", "/").lower()
    norm = os.path.basename(full_norm)

    # Check explicit SxxEyy or Sxx x Eyy pairs (basename first, then full entry path)
    se_pattern = r"(?:^|[^a-z0-9])s0*(\d+)[\s._-]*e0*(\d+)(?:[^0-9]|$)"
    x_pattern = r"(?:^|[^0-9])0*(\d+)x0*(\d+)(?:[^0-9]|$)"
    for target in (norm, full_norm):
        se_pairs = [
            (int(m.group(1)), int(m.group(2))) for m in re.finditer(se_pattern, target)
        ] + [(int(m.group(1)), int(m.group(2))) for m in re.finditer(x_pattern, target)]
        if se_pairs:
            for s_num, e_num in se_pairs:
                if e_num == episode and (season is None or s_num == season):
                    return 3
            return 0

    # Check standalone season marker without episode in pair; reject wrong season
    season_nums = [
        int(m.group(1))
        for m in re.finditer(
            r"(?:^|[^a-z0-9])(?:s|season)[\s._-]*0*(\d+)(?:[^0-9]|$)",
            full_norm,
        )
    ]
    if season is not None and season_nums and season not in season_nums:
        return 0

    # Check standalone episode marker (E02, Ep02, Episode 2), basename first then full path;
    # fall back to bare numeric stem (e.g. 02.srt) only if no explicit marker exists.
    ep_pattern = r"(?:^|[^a-z0-9])(?:e|ep|episode)[\s._-]*0*(\d+)(?:[^0-9]|$)"
    for target in (norm, full_norm):
        ep_markers = [int(m.group(1)) for m in re.finditer(ep_pattern, target)]
        if ep_markers:
            return 2 if episode in ep_markers else 0

    stem_match = re.match(r"^0*(\d+)(?:[._\-\s].*)?\.srt$", norm)
    if stem_match:
        return 2 if int(stem_match.group(1)) == episode else 0

    return 1


def extract_srt_from_zip(
    buffer: bytes,
    *,
    season: int | None = None,
    episode: int | None = None,
) -> str | None:
    """Extract the matching ``.srt`` file from a SubDL ZIP archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(buffer)) as zf:
            candidates: list[str] = []
            for name in zf.namelist():
                norm_name = name.replace("\\", "/")
                parts = [p for p in norm_name.split("/") if p]
                if (
                    norm_name.lower().endswith(".srt")
                    and not norm_name.endswith("/")
                    and "__MACOSX" not in parts
                    and bool(parts)
                    and not parts[-1].startswith("._")
                ):
                    candidates.append(name)
            if not candidates:
                return None

            if episode is None:
                return _decode_srt_bytes(zf.read(candidates[0]))

            best_name: str | None = None
            best_rank = 0
            for name in candidates:
                rank = _zip_entry_matches_episode(name, season=season, episode=episode)
                if rank > best_rank:
                    best_rank = rank
                    best_name = name
                    if rank == 3:
                        break

            # Allow ambiguous/untagged file only when the ZIP has a single .srt file
            if best_rank >= 2 or (best_rank == 1 and len(candidates) == 1):
                if best_name is not None:
                    return _decode_srt_bytes(zf.read(best_name))
            return None
    except zipfile.BadZipFile as exc:
        logger.warning(f"SubDL ZIP extract failed: {exc}")
    return None


def _score_subdl_candidate(
    sub: dict[str, Any],
    *,
    tmdb_id: str | None,
    requested_filename: str | None,
) -> float:
    """
    Score SubDL candidates on the same 0-10000 scale used by OpenSubtitles.

    IMDb/TMDB matches start at 2500 (matching OpenSubtitles IMDb level), with a
    bonus for matching TMDB ID and overlapping release tokens while remaining below
    OpenSubtitles exact hash (10000) and tag (5000) matches.
    """
    score = 2500.0
    if tmdb_id:
        score += 100.0

    if requested_filename:
        req_tokens = {
            tok
            for tok in re.findall(r"[a-z0-9]+", requested_filename.lower())
            if len(tok) >= 3 and tok not in {"mkv", "mp4", "avi", "srt"}
        }
        release_text = str(sub.get("release_name") or sub.get("name") or "").lower()
        rel_tokens = {
            tok
            for tok in re.findall(r"[a-z0-9]+", release_text)
            if len(tok) >= 3 and tok not in {"mkv", "mp4", "avi", "srt"}
        }
        if req_tokens and rel_tokens:
            overlap = len(req_tokens & rel_tokens) / max(1, len(req_tokens))
            score += round(min(1200.0, overlap * 1200.0), 1)

    return score


class SubDLProvider(SubtitleProvider):
    """SubDL REST provider (search + ZIP download)."""

    def __init__(self, api_key: str):
        self.api_key = api_key.strip()
        self._client = httpx.Client(
            base_url=SUBDL_API_BASE,
            timeout=SUBDL_TIMEOUT,
            follow_redirects=True,
        )

    @property
    def name(self) -> str:
        return "subdl"

    def initialize(self) -> None:
        if not self.api_key:
            raise ValueError("SubDL API key is required")

    def close(self) -> None:
        self._client.close()

    def search_subtitles(
        self,
        imdb_id: str,
        video_hash: str | None = None,
        file_size: int | None = None,
        filename: str | None = None,
        search_tags: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        language: str = "en",
        tmdb_id: str | None = None,
    ) -> list[SubtitleItem]:

        if not tmdb_id and not imdb_id:
            logger.debug("SubDL search skipped: no TMDB or IMDB ID")
            return []

        media_type = "tv" if season is not None and episode is not None else "movie"
        lang_alpha2 = alpha3_to_alpha2(language)
        target_alpha3 = normalize_language_to_alpha3(language)

        params: dict[str, Any] = {
            "api_key": self.api_key,
            "type": media_type,
            "subs_per_page": "30",
            "languages": lang_alpha2,
        }
        if tmdb_id:
            params["tmdb_id"] = str(tmdb_id).removeprefix("tmdb:")
        elif imdb_id:
            raw = str(imdb_id).strip()
            if not raw.startswith("tt"):
                raw = f"tt{raw}" if raw.isdigit() else raw
            params["imdb_id"] = raw

        if media_type == "tv":
            params["season_number"] = str(season)
            params["episode_number"] = str(episode)

        try:
            response = self._client.get("subtitles", params=params)
            response.raise_for_status()
            payload_raw: Any = response.json()
        except Exception as exc:
            logger.error(f"SubDL search failed: {redact_text(str(exc))}")
            return []

        if not isinstance(payload_raw, dict):
            return []
        payload = cast(dict[str, Any], payload_raw)

        if not payload.get("status"):
            logger.warning(
                f"SubDL search error: {payload.get('error', 'unknown error')}"
            )
            return []

        results: list[SubtitleItem] = []
        raw_subs_any: Any = payload.get("subtitles") or []
        if not isinstance(raw_subs_any, list):
            return []
        raw_subs = cast(list[Any], raw_subs_any)

        for entry_any in raw_subs:
            if not isinstance(entry_any, dict):
                continue
            sub = cast(dict[str, Any], entry_any)
            if media_type == "tv" and season is not None and episode is not None:
                sub_season = _coerce_int(sub.get("season"))
                sub_episode = _coerce_int(sub.get("episode"))
                ep_from = _coerce_int(sub.get("episode_from"))
                ep_to = _coerce_int(sub.get("episode_end"))

                if sub_season is not None and sub_season != season:
                    continue
                if sub_episode is not None:
                    if sub_episode != episode:
                        continue
                else:
                    if ep_from is not None and episode < ep_from:
                        continue
                    if ep_to is not None and episode > ep_to:
                        continue

            sub_lang = str(sub.get("lang") or "").lower()
            if sub_lang and alpha3_to_alpha2(sub_lang) != lang_alpha2:
                # API may still return other langs; keep exact match when present
                if normalize_language_to_alpha3(sub_lang) != target_alpha3:
                    continue

            url = str(sub.get("url") or "")
            if not url:
                continue
            release = str(sub.get("release_name") or sub.get("name") or "subtitle.srt")
            movie_name_raw = sub.get("name")
            movie_name = str(movie_name_raw) if movie_name_raw else None
            results.append(
                SubtitleItem(
                    id=url,
                    language=target_alpha3,
                    filename=(
                        release
                        if release.lower().endswith(".srt")
                        else f"{release}.srt"
                    ),
                    download_count=0,
                    rating=0.0,
                    matched_by="tmdb" if tmdb_id else "imdb",
                    movie_hash=None,
                    movie_name=movie_name,
                    provider=self.name,
                    score=_score_subdl_candidate(
                        sub,
                        tmdb_id=tmdb_id,
                        requested_filename=filename,
                    ),
                    season=season if media_type == "tv" else None,
                    episode=episode if media_type == "tv" else None,
                )
            )

        return results

    def download_subtitle(self, subtitle_info: SubtitleItem) -> str | None:
        url = subtitle_info.id
        if not url:
            return None
        download_url = (
            url
            if url.startswith("http")
            else urljoin(SUBDL_DOWNLOAD_BASE + "/", url.lstrip("/"))
        )
        safe_download_url = redact_text(download_url)
        try:
            response = self._client.get(download_url, timeout=httpx.Timeout(60.0))
            response.raise_for_status()
            content = extract_srt_from_zip(
                response.content,
                season=subtitle_info.season,
                episode=subtitle_info.episode,
            )
            if content is None:
                logger.warning(
                    f"SubDL download had no .srt in ZIP: {safe_download_url}"
                )
            return content
        except Exception as exc:
            logger.error(
                f"SubDL download failed ({safe_download_url}): {redact_text(str(exc))}"
            )
            return None
