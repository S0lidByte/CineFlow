"""Trakt content module"""

from datetime import datetime, timedelta
from typing import Any, Literal, TypeIs

from kink import di
from loguru import logger
from requests import RequestException

from program.apis.trakt_api import TraktAPI, Watchlist
from program.core.runner import MediaItemGenerator, Runner, RunnerResult
from program.db.db_functions import item_exists_by_any_id
from program.media.item import MediaItem, Movie, Show
from program.settings import settings_manager
from program.settings.models import TraktModel
from program.utils.url_sanitizer import sanitize_url_for_logs
from schemas.trakt import (
    GetCollection200ResponseInner,
    GetMovies200ResponseInnerMovie,
    GetMovies200ResponseInnerMovieIds,
    GetPopularMovies200ResponseInner,
    GetPopularShows200ResponseInner,
    GetShows200ResponseInnerShow,
    GetShows200ResponseInnerShowIds,
    GetTheMostPlayedMovies200ResponseInner,
    GetTheMostPlayedShows200ResponseInner,
    GetTrendingMovies200ResponseInner,
    GetTrendingShows200ResponseInner,
)


class TraktContent(Runner[TraktModel]):
    """Content class for Trakt"""

    is_content_service = True

    def __init__(self):
        super().__init__()

        self.settings = settings_manager.settings.content.trakt

        if not self.enabled:
            return

        self.api = di[TraktAPI]
        self.initialized = self.validate()

        if not self.initialized:
            return

        self.last_update = None
        logger.success("Trakt initialized!")

    @classmethod
    def get_key(cls) -> str:
        return "trakt"

    def validate(self) -> bool:
        """Validate Trakt settings."""

        try:
            if not self.settings.enabled:
                return False

            if not self.settings.api_key:
                logger.error("Trakt API key is not set.")
                return False

            return self.api.validate()
        except ConnectionError:
            logger.error("Connection error during Trakt validation.")
        except TimeoutError:
            logger.error("Timeout error during Trakt validation.")
        except RequestException as e:
            logger.error(f"Request exception during Trakt validation: {str(e)}")
        except Exception as e:
            logger.error(f"Exception during Trakt validation: {str(e)}")

        return False

    @staticmethod
    def _coerce_id_str(value: object) -> str | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return str(value) if value > 0 else None
        text = str(value).strip()
        return text if text and text != "None" else None

    def _extract_media_candidates(
        self,
        items: Any,
        *,
        forced_type: Literal["movie", "show"] | None = None,
    ) -> list[tuple[Literal["movie", "show"], str | None, str | None, str | None]]:
        """Extract `(media_type, imdb_id, tmdb_id, tvdb_id)` tuples from Trakt payloads."""
        candidates: list[
            tuple[Literal["movie", "show"], str | None, str | None, str | None]
        ] = []
        for item in items:
            if hasattr(item, "show") and item.show and getattr(item.show, "ids", None):
                ids = item.show.ids
                imdb_id = getattr(ids, "imdb", None) or None
                tmdb_id = self._coerce_id_str(getattr(ids, "tmdb", None))
                tvdb_id = self._coerce_id_str(getattr(ids, "tvdb", None))
                if tvdb_id or tmdb_id or imdb_id:
                    candidates.append(("show", imdb_id, tmdb_id, tvdb_id))
            elif (
                hasattr(item, "movie")
                and item.movie
                and getattr(item.movie, "ids", None)
            ):
                ids = item.movie.ids
                imdb_id = getattr(ids, "imdb", None) or None
                tmdb_id = self._coerce_id_str(getattr(ids, "tmdb", None))
                if tmdb_id or imdb_id:
                    candidates.append(("movie", imdb_id, tmdb_id, None))
            elif hasattr(item, "ids") and item.ids:
                ids = item.ids
                imdb_id = getattr(ids, "imdb", None) or None
                tmdb_id = self._coerce_id_str(getattr(ids, "tmdb", None))
                tvdb_id = self._coerce_id_str(getattr(ids, "tvdb", None))
                if forced_type == "movie":
                    if tmdb_id or imdb_id:
                        candidates.append(("movie", imdb_id, tmdb_id, None))
                elif forced_type == "show" or tvdb_id is not None:
                    if tvdb_id or tmdb_id or imdb_id:
                        candidates.append(("show", imdb_id, tmdb_id, tvdb_id))
                elif tmdb_id or imdb_id:
                    candidates.append(("movie", imdb_id, tmdb_id, None))
        return candidates

    def run(self, item: MediaItem) -> MediaItemGenerator:
        """Fetch media from Trakt and yield Movie or Show instances."""
        candidates: list[
            tuple[Literal["movie", "show"], str | None, str | None, str | None]
        ] = []

        if self.settings.watchlist:
            for user in self.settings.watchlist:
                candidates.extend(
                    self._extract_media_candidates(self.api.get_watchlist_items(user))
                )

        if self.settings.collection:
            for user in self.settings.collection:
                candidates.extend(
                    self._extract_media_candidates(
                        self.api.get_collection_items(user, "movies"),
                        forced_type="movie",
                    )
                )
                candidates.extend(
                    self._extract_media_candidates(
                        self.api.get_collection_items(user, "shows"),
                        forced_type="show",
                    )
                )

        if self.settings.user_lists and any(self.settings.user_lists):
            for url in self.settings.user_lists:
                user, list_name = self.api.extract_user_list_from_url(url)
                if not user or not list_name:
                    logger.error(f"Invalid list URL: {sanitize_url_for_logs(url)}")
                    continue
                candidates.extend(
                    self._extract_media_candidates(
                        self.api.get_user_list(user, list_name)
                    )
                )

        current_time = datetime.now()
        if self.last_update is None or (current_time - self.last_update) > timedelta(
            days=1
        ):
            if self.settings.fetch_trending:
                trending_movies = self.api.get_trending_movies(
                    self.settings.trending_count
                )[: self.settings.trending_count]
                trending_shows = self.api.get_trending_shows(
                    self.settings.trending_count
                )[: self.settings.trending_count]
                candidates.extend(
                    self._extract_media_candidates(trending_movies, forced_type="movie")
                )
                candidates.extend(
                    self._extract_media_candidates(trending_shows, forced_type="show")
                )

            if self.settings.fetch_popular:
                popular_movies = self.api.get_popular_movies(
                    self.settings.popular_count
                )[: self.settings.popular_count]
                popular_shows = self.api.get_popular_shows(self.settings.popular_count)[
                    : self.settings.popular_count
                ]
                candidates.extend(
                    self._extract_media_candidates(popular_movies, forced_type="movie")
                )
                candidates.extend(
                    self._extract_media_candidates(popular_shows, forced_type="show")
                )

            if self.settings.fetch_most_watched:
                most_played_movies = self.api.get_most_played_movies(
                    self.settings.most_watched_period,
                    self.settings.most_watched_count,
                )[: self.settings.most_watched_count]
                most_played_shows = self.api.get_most_played_shows(
                    self.settings.most_watched_period,
                    self.settings.most_watched_count,
                )[: self.settings.most_watched_count]
                candidates.extend(
                    self._extract_media_candidates(
                        most_played_movies, forced_type="movie"
                    )
                )
                candidates.extend(
                    self._extract_media_candidates(
                        most_played_shows, forced_type="show"
                    )
                )

            self.last_update = current_time
            logger.log("TRAKT", "Updated trending, popular, and most watched items.")
        else:
            logger.log(
                "TRAKT",
                "Skipped updating trending, popular, and most watched items (last update was less than a day ago).",
            )

        items_to_yield = list[MediaItem]()
        seen_keys: set[tuple[str, str | None, str | None, str | None]] = set()

        for media_type, imdb_id, tmdb_id, tvdb_id in candidates:
            dedup_key = (media_type, imdb_id, tmdb_id, tvdb_id)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            if item_exists_by_any_id(
                imdb_id=imdb_id,
                tvdb_id=tvdb_id,
                tmdb_id=tmdb_id,
                item_type=media_type,
            ):
                continue

            payload: dict[str, str] = {"requested_by": self.key}
            if imdb_id:
                payload["imdb_id"] = imdb_id
            if tmdb_id:
                payload["tmdb_id"] = tmdb_id
            if tvdb_id and media_type == "show":
                payload["tvdb_id"] = tvdb_id

            if media_type == "movie":
                items_to_yield.append(Movie(payload))
            else:
                items_to_yield.append(Show(payload))

        if not items_to_yield:
            return

        logger.info(f"Fetched {len(items_to_yield)} new items from trakt")

        yield RunnerResult(media_items=items_to_yield)

    def _get_watchlist(self, watchlist_users: list[str]) -> list[tuple[int, str]]:
        """Get IDs and types from Trakt watchlist"""

        if not watchlist_users:
            return []

        ids = list[tuple[int, str]]()

        for user in watchlist_users:
            items = self.api.get_watchlist_items(user)
            ids.extend(self._extract_ids(items))

        return ids

    def _get_collection(self, collection_users: list[str]) -> list[tuple[int, str]]:
        """Get IDs and types from Trakt collection"""

        if not collection_users:
            return []

        ids = list[tuple[int, str]]()

        for user in collection_users:
            items = self.api.get_collection_items(user, "movies")
            items.extend(self.api.get_collection_items(user, "shows"))
            ids.extend(self._extract_ids(items))

        return ids

    def _get_list(self, list_items: list[str]) -> list[tuple[str, str]]:
        """Get IDs and types from Trakt user list"""

        if not list_items or not any(list_items):
            return []

        ids = list[tuple[str, str]]()

        for url in list_items:
            user, list_name = self.api.extract_user_list_from_url(url)

            if not user or not list_name:
                logger.error(f"Invalid list URL: {sanitize_url_for_logs(url)}")
                continue

            items = self.api.get_user_list(user, list_name)

            for item in items:
                if item.movie:
                    tmdb_id = str(item.movie.ids.tmdb) if item.movie.ids else None

                    if tmdb_id:
                        ids.append((tmdb_id, "movie"))
                elif item.show:
                    tvdb_id = str(item.show.ids.tvdb) if item.show.ids else None

                    if tvdb_id:
                        ids.append((tvdb_id, "show"))

        return ids

    def _get_trending_items(self) -> list[tuple[int, Literal["show", "movie"]]]:
        """Get IDs and types from Trakt trending items"""

        trending_movies = self.api.get_trending_movies(self.settings.trending_count)
        trending_shows = self.api.get_trending_shows(self.settings.trending_count)

        return self._extract_ids(
            trending_movies[: self.settings.trending_count]
            + trending_shows[: self.settings.trending_count]
        )

    def _get_popular_items(self) -> list[tuple[int, Literal["show", "movie"]]]:
        """Get IDs and types from Trakt popular items"""

        popular_movies = self.api.get_popular_movies(self.settings.popular_count)
        popular_shows = self.api.get_popular_shows(self.settings.popular_count)

        return self._extract_ids(
            popular_movies[: self.settings.popular_count]
            + popular_shows[: self.settings.popular_count]
        )

    def _get_most_watched_items(self):
        """Get IDs and types from Trakt popular items"""

        most_played_movies = self.api.get_most_played_movies(
            self.settings.most_watched_period,
            self.settings.most_watched_count,
        )
        most_played_shows = self.api.get_most_played_shows(
            self.settings.most_watched_period,
            self.settings.most_watched_count,
        )

        return self._extract_ids(
            most_played_movies[: self.settings.most_watched_count]
            + most_played_shows[: self.settings.most_watched_count]
        )

    def _extract_ids(
        self,
        items: (
            list[
                GetTheMostPlayedMovies200ResponseInner
                | GetTheMostPlayedShows200ResponseInner
            ]
            | list[Watchlist]
            | list[GetCollection200ResponseInner]
            | list[GetTrendingShows200ResponseInner | GetTrendingMovies200ResponseInner]
            | list[GetPopularShows200ResponseInner | GetPopularMovies200ResponseInner]
        ),
    ) -> list[tuple[int, Literal["show", "movie"]]]:
        """Extract IDs and types from a list of items"""

        class ItemWithShow:
            show: GetShows200ResponseInnerShow

            @staticmethod
            def is_type_of(item: Any) -> TypeIs["ItemWithShow"]:
                return hasattr(item, "show")

        class ItemWithMovie:
            movie: GetMovies200ResponseInnerMovie

            @staticmethod
            def is_type_of(item: Any) -> TypeIs["ItemWithMovie"]:
                return hasattr(item, "movie")

        class ItemWithIDs:
            ids: GetShows200ResponseInnerShowIds | GetMovies200ResponseInnerMovieIds

            @staticmethod
            def is_type_of(item: Any) -> TypeIs["ItemWithIDs"]:
                return hasattr(item, "ids")

        _ids = list[tuple[int, Literal["show", "movie"]]]()
        skipped_no_show = 0
        skipped_no_movie = 0

        for item in items:
            if ItemWithShow.is_type_of(item):
                if not item.show:
                    # Expected for movie collection rows (show-only schema) and
                    # empty season/episode wrappers — count once, don't spam.
                    skipped_no_show += 1
                    continue

                ids = item.show.ids

                if ids and ids.tvdb:
                    _ids.append((int(ids.tvdb), "show"))

            elif ItemWithMovie.is_type_of(item):
                if not item.movie:
                    skipped_no_movie += 1
                    continue

                ids = item.movie.ids

                if ids and ids.tmdb:
                    _ids.append((int(ids.tmdb), "movie"))

            # namespace doesn't have type, so we need to infer it from the ids
            elif ItemWithIDs.is_type_of(item):
                ids = item.ids

                if ids:
                    tvdb_id = getattr(ids, "tvdb", None)

                    if tvdb_id:
                        _ids.append((int(tvdb_id), "show"))

                    tmdb_id = getattr(ids, "tmdb", None)

                    if tmdb_id:
                        _ids.append((int(tmdb_id), "movie"))
            else:
                logger.error(f"Unknown item type: {item}")

                continue

        if skipped_no_show or skipped_no_movie:
            logger.debug(
                "Skipped Trakt items lacking media payload: "
                f"no_show={skipped_no_show} no_movie={skipped_no_movie}"
            )

        return _ids
