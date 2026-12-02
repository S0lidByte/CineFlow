"""Mdblist content module"""

import math

from kink import di
from loguru import logger

from program.apis.mdblist_api import MdblistAPI
from program.core.runner import MediaItemGenerator, Runner, RunnerResult
from program.db.db_functions import item_exists_by_any_id
from program.media.item import MediaItem, Movie, Show
from program.settings import settings_manager
from program.settings.models import MdblistModel


class Mdblist(Runner[MdblistModel]):
    """Content class for mdblist"""

    is_content_service = True

    def __init__(self):
        super().__init__()

        self.settings = settings_manager.settings.content.mdblist

        if not self.enabled:
            return

        self.api = di[MdblistAPI]
        self.initialized = self.validate()

        if not self.initialized:
            return

        self.requests_per_2_minutes = self._calculate_request_time()

        logger.success("mdblist initialized")

    def validate(self):
        if not self.settings.enabled:
            return False

        if self.settings.api_key == "" or len(self.settings.api_key) != 25:
            logger.error("Mdblist api key is not set.")
            return False

        if not self.settings.lists:
            logger.error("Mdblist is enabled, but you haven't added any lists.")
            return False

        return self.api.validate()

    def run(self, item: MediaItem) -> MediaItemGenerator:
        """Fetch media from mdblist and add them to media_items attribute"""

        def _coerce_id(val: object) -> str | None:
            if val is None or isinstance(val, bool):
                return None
            if isinstance(val, int):
                return str(val) if val > 0 else None
            if isinstance(val, float):
                if math.isfinite(val) and val > 0 and val.is_integer():
                    return str(int(val))
                return None
            if isinstance(val, str):
                text = val.strip()
                if text.isdigit() and int(text) > 0:
                    return str(int(text))
            return None

        items_to_yield = list[MediaItem]()
        seen_keys: set[tuple[str, str | None, str | None, str | None]] = set()

        try:
            for list_id in self.settings.lists:
                if not list_id:
                    continue

                if isinstance(list_id, int):
                    list_items = self.api.list_items_by_id(list_id)
                else:
                    list_items = self.api.list_items_by_url(list_id)

                if not list_items:
                    continue

                for list_item in list_items:
                    mediatype = getattr(list_item, "mediatype", None)
                    imdb_id = getattr(list_item, "imdb_id", None) or None
                    tmdb_id = _coerce_id(getattr(list_item, "id", None))
                    tvdb_id = _coerce_id(getattr(list_item, "tvdb_id", None))

                    if mediatype == "movie":
                        if not (tmdb_id or imdb_id):
                            continue
                        dedup_key = ("movie", imdb_id, tmdb_id, None)
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)
                        if item_exists_by_any_id(
                            imdb_id=imdb_id, tmdb_id=tmdb_id, item_type="movie"
                        ):
                            continue
                        payload: dict[str, str] = {"requested_by": self.key}
                        if tmdb_id:
                            payload["tmdb_id"] = tmdb_id
                        if imdb_id:
                            payload["imdb_id"] = imdb_id
                        items_to_yield.append(Movie(payload))

                    elif mediatype == "show":
                        if not (tvdb_id or tmdb_id or imdb_id):
                            continue
                        dedup_key = ("show", imdb_id, tmdb_id, tvdb_id)
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)
                        if item_exists_by_any_id(
                            imdb_id=imdb_id,
                            tvdb_id=tvdb_id,
                            tmdb_id=tmdb_id,
                            item_type="show",
                        ):
                            continue
                        payload = {"requested_by": self.key}
                        if tvdb_id:
                            payload["tvdb_id"] = tvdb_id
                        if tmdb_id:
                            payload["tmdb_id"] = tmdb_id
                        if imdb_id:
                            payload["imdb_id"] = imdb_id
                        items_to_yield.append(Show(payload))

        except Exception as e:
            if "rate limit" in str(e).lower() or "429" in str(e):
                pass
            else:
                logger.error(f"Mdblist error: {e}")

        logger.info(f"Fetched {len(items_to_yield)} new items from Mdblist")

        yield RunnerResult(media_items=items_to_yield)

    def _calculate_request_time(self):
        """Calculate requests per 2 minutes based on mdblist limits"""

        default_daily_requests = 1000
        try:
            limits = self.api.my_limits()
            daily_requests = (
                limits.api_requests
                if limits and limits.api_requests and limits.api_requests > 0
                else None
            )
        except Exception as e:
            logger.warning(f"Failed to fetch Mdblist limits, using default: {e}")
            daily_requests = None

        if daily_requests is None:
            logger.warning(
                "Mdblist limits response did not include api_requests; using safe fallback limit"
            )
            daily_requests = default_daily_requests

        return daily_requests / 24 / 60 * 2
