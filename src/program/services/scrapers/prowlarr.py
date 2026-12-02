"""Prowlarr scraper module"""

import concurrent.futures
import threading
import time
from datetime import datetime, timedelta, timezone

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from requests import ReadTimeout, RequestException

from program.media.item import Episode, MediaItem, Movie, Season, Show
from program.services.scrapers.base import ScraperService
from program.settings import settings_manager
from program.settings.models import ProwlarrConfig
from program.utils.exceptions import RateLimitError
from program.utils.request import SmartSession
from program.utils.title_normalizer import sanitize_search_query_title
from program.utils.torrent import extract_infohash, normalize_infohash
from schemas.prowlarr import (
    IndexerResource,
    IndexerStatusResource,
    MovieSearchParam,
    ReleaseResource,
    SearchParam,
    TvSearchParam,
)


class GetIndexersResponse(BaseModel):
    indexers: list[IndexerResource]


class GetIndexerStatusResponse(BaseModel):
    statuses: list[IndexerStatusResource]


class Category(BaseModel):
    name: str
    type: str
    ids: list[int]


class SearchParams(BaseModel):
    search: list[SearchParam]
    movie: list[MovieSearchParam]
    tv: list[TvSearchParam]


class Capabilities(BaseModel):
    supports_raw_search: bool | None
    categories: list[Category]
    search_params: SearchParams


class Indexer(BaseModel):
    id: int | None
    name: str | None
    enable: bool
    protocol: str
    capabilities: Capabilities


class Params(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)

    query: str | None = None
    type: str | None = None
    indexer_ids: int | None = Field(serialization_alias="indexerIds", default=None)
    categories: list[int]
    limit: int | None = None
    season: int | None = None
    ep: int | None = None


class ScrapeResponse(BaseModel):
    items: list[ReleaseResource]


class ScrapeErrorResponse(BaseModel):
    message: str | None = None


ANIME_ONLY_INDEXERS = ("Nyaa.si", "SubsPlease", "Anidub", "Anidex")

# File extensions that are definitely not video torrents. Entries whose
# download_url filename ends with one of these are skipped during infohash
# URL-fetching to avoid wasting threads on manga/comic indexers.
_NON_VIDEO_EXTENSIONS = frozenset(
    [".zip", ".cbz", ".cbr", ".rar", ".7z", ".epub", ".pdf"]
)


def _has_non_video_extension(url: str) -> bool:
    """
    Return True if *url* (or its ``file=`` query parameter) ends with a
    non-video extension, indicating the entry is unlikely to be a video torrent.
    """
    from urllib.parse import parse_qs, unquote, urlparse

    try:
        parsed = urlparse(url)
        # Prefer the ``file`` query parameter — Prowlarr proxy URLs expose the
        # original filename there (e.g. ``?file=Some+Title.zip``).
        filename = parse_qs(parsed.query).get("file", [""])[0]
        if not filename:
            filename = parsed.path
        filename = unquote(filename).lower()
        return any(filename.endswith(ext) for ext in _NON_VIDEO_EXTENSIONS)
    except Exception:
        return False


class Prowlarr(ScraperService[ProwlarrConfig]):
    """Scraper for `Prowlarr`"""

    def __init__(self):
        super().__init__()

        self.settings = settings_manager.settings.scraping.prowlarr
        self.api_key = self.settings.api_key
        self.indexers = []
        self.headers = {
            "Content-Type": "application/json",
            "X-Api-Key": self.api_key,
        }
        self.timeout = self.settings.timeout
        self.session = None
        # Shared session for infohash URL resolution — avoids creating a new
        # httpx.Client per URL when hundreds of torrents are fetched in parallel.
        self._infohash_session: SmartSession | None = None
        self._infohash_semaphore: threading.BoundedSemaphore | None = None
        self._indexers_lock = threading.Lock()
        self.last_indexer_scan = None
        self._initialize()

    def _get_infohash_semaphore(self) -> threading.BoundedSemaphore:
        """Lazily initialize and return the global bounded semaphore for URL infohash resolution."""
        if self._infohash_semaphore is None:
            cap = max(1, getattr(self.settings, "max_concurrent_infohash_fetches", 10))
            self._infohash_semaphore = threading.BoundedSemaphore(cap)
        return self._infohash_semaphore

    def _fetch_infohash_bounded(
        self,
        url: str,
        session: SmartSession | None = None,
        timeout: float = 10.0,
        deadline: float | None = None,
    ) -> str | None:
        """Fetch an infohash under the global cap without exceeding *deadline*."""
        sem = self._get_infohash_semaphore()
        acquire_timeout = timeout
        if deadline is not None:
            acquire_timeout = min(
                acquire_timeout, max(0.0, deadline - time.monotonic())
            )

        if acquire_timeout <= 0 or not sem.acquire(timeout=acquire_timeout):
            return None

        try:
            request_timeout = timeout
            if deadline is not None:
                request_timeout = min(
                    request_timeout, max(0.0, deadline - time.monotonic())
                )
            if request_timeout <= 0:
                return None
            return self.get_infohash_from_url(
                url, session=session, timeout=request_timeout
            )
        finally:
            sem.release()

    def _create_session(self) -> SmartSession:
        """Create a session for Prowlarr"""

        return SmartSession(
            base_url=f"{self.settings.url.rstrip('/')}/api/v1",
            retries=self.settings.retries,
            backoff_factor=0.3,
        )

    def validate(self) -> bool:
        """Validate Prowlarr settings."""

        if not self.settings.enabled:
            return False

        if self.settings.url and self.settings.api_key:
            self.api_key = self.settings.api_key

            try:
                if self.timeout <= 0:
                    logger.error("Prowlarr timeout must be a positive integer.")
                    return False

                self.session = self._create_session()
                # Dedicated lightweight session for resolving infohash from download URLs.
                # Uses a short read timeout so individual URL fetches fail fast rather
                # than blocking for the full 30 s SmartSession default.
                self._infohash_session = SmartSession(retries=0)
                cap = max(
                    1, getattr(self.settings, "max_concurrent_infohash_fetches", 10)
                )
                self._infohash_semaphore = threading.BoundedSemaphore(cap)
                self.indexers = self.get_indexers()

                if not self.indexers:
                    logger.error("No Prowlarr indexers configured.")
                    return False

                return True
            except ReadTimeout:
                logger.error(
                    "Prowlarr request timed out. Check your indexers, they may be too slow to respond."
                )
                return False
            except Exception as e:
                logger.error(f"Prowlarr failed to initialize with API Key: {e}")
                return False
        logger.warning("Prowlarr is not configured and will not be used.")
        return False

    def get_indexers(self) -> list[Indexer]:
        if not self.session:
            self.session = self._create_session()

        statuses = self.session.get("/indexerstatus", timeout=15, headers=self.headers)
        response = self.session.get("/indexer", timeout=15, headers=self.headers)

        data = GetIndexersResponse.model_validate(
            {
                "indexers": response.json(),
            }
        ).indexers
        statuses = GetIndexerStatusResponse.model_validate(
            {
                "statuses": statuses.json(),
            }
        ).statuses

        indexers = list[Indexer]()

        for indexer_data in data:
            id = indexer_data.id

            if statuses:
                status = next(
                    (x for x in statuses if x.indexer_id == id),
                    None,
                )

                if (
                    status
                    and status.disabled_till
                    and status.disabled_till > datetime.now(timezone.utc)
                ):
                    disabled_until = status.disabled_till.strftime("%Y-%m-%d %H:%M")

                    logger.debug(
                        f"Indexer {indexer_data.name} is disabled until {disabled_until}, skipping"
                    )

                    continue

            name = indexer_data.name
            enable = indexer_data.enable

            if not enable:
                logger.debug(f"Indexer {name} is disabled, skipping")
                continue

            protocol = indexer_data.protocol

            if protocol != "torrent":
                logger.debug(f"Indexer {name} is not a torrent indexer, skipping")
                continue

            categories = list[Category]()

            if not indexer_data.capabilities:
                logger.warning(
                    f"No capabilities found for indexer {name}. Consider removing this indexer."
                )
                continue

            if indexer_data.capabilities and indexer_data.capabilities.categories:
                for cap in indexer_data.capabilities.categories:
                    if cap.name:
                        if "TV" in cap.name:
                            category = next(
                                (x for x in categories if "TV" in x.name), None
                            )

                            if cap.id:
                                if category:
                                    category.ids.append(cap.id)
                                else:
                                    categories.append(
                                        Category(name="TV", type="tv", ids=[cap.id])
                                    )
                        elif "Movies" in cap.name:
                            category = next(
                                (x for x in categories if "Movies" in x.name), None
                            )

                            if cap.id:
                                if category:
                                    category.ids.append(cap.id)
                                else:
                                    categories.append(
                                        Category(
                                            name="Movies", type="movie", ids=[cap.id]
                                        )
                                    )
                        elif "Anime" in cap.name:
                            category = next(
                                (x for x in categories if "Anime" in x.name), None
                            )

                            if cap.id:
                                if category:
                                    category.ids.append(cap.id)
                                else:
                                    categories.append(
                                        Category(
                                            name="Anime", type="anime", ids=[cap.id]
                                        )
                                    )

            if not categories:
                logger.warning(
                    f"No valid capabilities found for indexer {name}. Consider removing this indexer."
                )
                continue

            search_params = SearchParams(
                search=list(set(indexer_data.capabilities.search_params or [])),
                movie=list(set(indexer_data.capabilities.movie_search_params or [])),
                tv=list(set(indexer_data.capabilities.tv_search_params or [])),
            )

            capabilities = Capabilities(
                supports_raw_search=indexer_data.capabilities.supports_raw_search,
                categories=categories,
                search_params=search_params,
            )

            indexers.append(
                Indexer(
                    id=id,
                    name=name,
                    enable=enable,
                    protocol=protocol,
                    capabilities=capabilities,
                )
            )

        self.last_indexer_scan = datetime.now(timezone.utc)

        return indexers

    def _periodic_indexer_scan(self):
        """Scan indexers every 30 minutes"""

        previous_count = len(self.indexers)

        if (
            self.last_indexer_scan is None
            or (datetime.now(timezone.utc) - self.last_indexer_scan).total_seconds()
            > 1800
        ):
            new_indexers = self.get_indexers()
            with self._indexers_lock:
                self.indexers = new_indexers
                self.last_indexer_scan = datetime.now(timezone.utc)

            if len(self.indexers) != previous_count:
                logger.info(
                    f"Indexers count changed from {previous_count} to {len(self.indexers)}"
                )

                next_scan_time = self.last_indexer_scan + timedelta(seconds=1800)

                logger.info(
                    f"Next scan will be at {next_scan_time.strftime('%Y-%m-%d %H:%M')}"
                )

    def run(self, item: MediaItem) -> dict[str, str]:
        """
        Scrape the Prowlarr site for the given media items
        and update the object with scraped streams
        """

        try:
            return self.scrape(item)
        except Exception as e:
            self._reraise_if_rate_limit(e, "Prowlarr")
            if isinstance(e, RequestException):
                logger.error(f"Prowlarr request exception: {e}")
            else:
                logger.exception(f"Prowlarr failed to scrape item with error: {e}")
        return {}

    def scrape(self, item: MediaItem) -> dict[str, str]:
        """Scrape all indexers concurrently, giving each one a single time budget."""

        self._periodic_indexer_scan()

        torrents = dict[str, str]()
        start_time = time.monotonic()
        indexers = tuple(self.indexers)
        if not indexers:
            logger.log("NOT_FOUND", f"No streams found for {item.log_string}")
            return torrents

        executor = concurrent.futures.ThreadPoolExecutor(
            thread_name_prefix="ProwlarrScraper", max_workers=len(indexers)
        )
        future_to_indexer = {
            executor.submit(
                self.scrape_indexer,
                indexer,
                item,
                time.monotonic() + self.timeout,
            ): indexer
            for indexer in indexers
        }

        rate_limit_error: RateLimitError | None = None

        try:
            for future in concurrent.futures.as_completed(
                future_to_indexer, timeout=self.timeout
            ):
                indexer = future_to_indexer[future]
                try:
                    torrents.update(future.result())
                except RateLimitError as e:
                    if rate_limit_error is None:
                        rate_limit_error = e
                    logger.warning(f"Indexer {indexer.name} rate limited: {e}")
                except Exception as e:
                    logger.error(f"Error processing indexer {indexer.name}: {e}")
        except concurrent.futures.TimeoutError:
            pass
        finally:
            for future, indexer in future_to_indexer.items():
                if not future.done():
                    future.cancel()
                    logger.debug(f"Timeout for indexer {indexer.name}, skipping.")
            # Do not wait on network calls that have passed their useful deadline.
            executor.shutdown(wait=False, cancel_futures=True)

        if not torrents and rate_limit_error is not None:
            raise rate_limit_error

        elapsed = time.monotonic() - start_time

        if torrents:
            logger.log(
                "SCRAPER", f"Found {len(torrents)} streams for {item.log_string}"
            )
            logger.debug(f"Total time taken: {elapsed:.2f} seconds")
        else:
            logger.log("NOT_FOUND", f"No streams found for {item.log_string}")

        return torrents

    def build_search_params(self, indexer: Indexer, item: MediaItem) -> Params:
        """Build a search query for a single indexer."""

        search_query = None
        search_type = None
        season = None
        episode = None

        item_title = sanitize_search_query_title(item.top_title)

        search_params = indexer.capabilities.search_params

        def set_query_and_type(_query: str, _type: str):
            nonlocal search_query, search_type

            search_query = _query
            search_type = _type

        if isinstance(item, Movie):
            if "imdbId" in search_params.movie and item.imdb_id:
                set_query_and_type(item.imdb_id, "movie-search")
            elif "q" in search_params.movie:
                set_query_and_type(item_title, "movie-search")
            elif "q" in search_params.search:
                set_query_and_type(item_title, "search")
            else:
                raise ValueError(
                    f"Indexer {indexer.name} does not support movie search"
                )

        elif isinstance(item, Show):
            if "imdbId" in search_params.tv and item.imdb_id:
                set_query_and_type(item.imdb_id, "tv-search")
            elif "q" in search_params.tv:
                set_query_and_type(item_title, "tv-search")
            elif "q" in search_params.search:
                set_query_and_type(item_title, "search")
            else:
                raise ValueError(f"Indexer {indexer.name} does not support show search")

        elif isinstance(item, Season):
            if "q" in search_params.tv:
                set_query_and_type(f"{item_title} S{item.number}", "tv-search")

                if "season" in search_params.tv:
                    season = item.number
            elif "q" in search_params.search:
                query = f"{item_title} S{item.number}"

                set_query_and_type(query, "search")
            else:
                raise ValueError(
                    f"Indexer {indexer.name} does not support season search"
                )

        elif isinstance(item, Episode):
            if "q" in search_params.tv:
                if "ep" in search_params.tv:
                    query = f"{item_title}"
                    season = item.parent.number
                    episode = item.number
                else:
                    query = f"{item.log_string}"

                set_query_and_type(query, "tv-search")
            elif "q" in search_params.search:
                query = f"{item.log_string}"

                set_query_and_type(query, "search")
            else:
                raise ValueError(
                    f"Indexer {indexer.name} does not support episode search"
                )

        categories = {
            cat_id
            for category in indexer.capabilities.categories
            if category.type == item.type
            or (category.type == "anime" and item.is_anime)
            for cat_id in category.ids
        }

        indexer_ids = indexer.id
        limit = 1000

        return Params(
            season=season,
            ep=episode,
            query=search_query,
            type=search_type,
            categories=list(categories),
            indexer_ids=indexer_ids,
            limit=limit,
        )

    def scrape_indexer(
        self,
        indexer: Indexer,
        item: MediaItem,
        deadline: float | None = None,
    ) -> dict[str, str]:
        """Scrape one indexer within its optional monotonic deadline."""

        if (
            indexer.name in ANIME_ONLY_INDEXERS
            or "anime" in (indexer.name or "").lower()
        ):
            if not item.is_anime:
                logger.debug(f"Indexer {indexer.name} is anime only, skipping")
                return {}

        try:
            params = self.build_search_params(indexer, item)
        except ValueError as e:
            logger.error(f"Failed to build search params for {indexer.name}: {e}")
            return {}

        start_time = time.monotonic()
        if deadline is None:
            deadline = start_time + self.timeout

        def remaining_budget() -> float:
            return max(0.0, deadline - time.monotonic())

        search_timeout = min(float(self.timeout), remaining_budget())
        if search_timeout <= 0:
            logger.debug(f"Timeout for indexer {indexer.name}, skipping.")
            return {}

        if not self.session:
            self.session = self._create_session()

        response = self.session.get(
            "/search",
            params=params.model_dump(),
            timeout=search_timeout,
            headers=self.headers,
        )

        if not response.ok:
            if response.status_code == 429:
                raise RateLimitError(
                    f"Prowlarr indexer {indexer.name} rate limit exceeded",
                    retry_after=self.parse_retry_after(
                        response.headers.get("Retry-After")
                    ),
                )

            parsed_error: ScrapeErrorResponse | None = None
            try:
                parsed_error = ScrapeErrorResponse.model_validate(response.json())
            except (ValueError, ValidationError):
                logger.warning(
                    f"Non-JSON HTTP {response.status_code} from indexer {indexer.name}; keeping indexer enabled"
                )
                return {}

            message = parsed_error.message or "Unknown error"

            logger.debug(
                f"Failed to scrape {indexer.name}: [{response.status_code}] {message}"
            )

            with self._indexers_lock:
                if indexer in self.indexers:
                    self.indexers.remove(indexer)
                    logger.debug(
                        f"Removed indexer {indexer.name} from the list of usable indexers"
                    )

            return {}

        try:
            data = ScrapeResponse.model_validate({"items": response.json()}).items
        except (ValueError, ValidationError) as e:
            logger.warning(f"Invalid Prowlarr response from {indexer.name}: {e}")
            return {}
        streams = dict[str, str]()

        # List of (torrent, title) tuples that need URL fetching
        urls_to_fetch = list[tuple[ReleaseResource, str]]()
        seen_urls = set[str]()

        # First pass: extract infohashes from available fields and collect URLs that need fetching
        for torrent in data:
            title = torrent.title
            infohash = None

            # Priority 1: Use infoHash field directly if available (normalize to handle base32)
            if torrent.info_hash:
                infohash = normalize_infohash(torrent.info_hash)

            # Priority 2: Try to extract from guid (handles magnets and bare hashes)
            if not infohash and torrent.guid:
                infohash = extract_infohash(torrent.guid)

            # Priority 3: Collect URLs that need fetching, but skip entries
            # whose filename clearly indicates a non-video archive (e.g. .zip
            # from manga/comic indexers) — they will never yield a torrent infohash.
            if not infohash and torrent.download_url and title:
                if _has_non_video_extension(torrent.download_url):
                    logger.debug(
                        f"Skipping infohash URL fetch for non-video entry: {title}"
                    )
                elif torrent.download_url not in seen_urls:
                    seen_urls.add(torrent.download_url)
                    urls_to_fetch.append((torrent, title))
            elif infohash and title:
                # We already have an infohash, add it directly
                streams[infohash] = title

        # Fetch URLs in parallel under global concurrency cap
        if urls_to_fetch:
            max_concurrent = max(
                1, getattr(self.settings, "max_concurrent_infohash_fetches", 10)
            )
            workers = min(max(1, len(urls_to_fetch)), max_concurrent)
            batch_start = time.monotonic()
            resolved_count = 0
            failed_count = 0
            timed_out_count = 0

            resolver_deadline = min(
                deadline,
                batch_start + float(self.settings.infohash_fetch_timeout),
            )
            executor = concurrent.futures.ThreadPoolExecutor(
                thread_name_prefix="ProwlarrHashExtract", max_workers=workers
            )
            future_to_torrent = {
                executor.submit(
                    self._fetch_infohash_bounded,
                    torrent.download_url,
                    self._infohash_session,  # shared session — no new httpx.Client per URL
                    min(20.0, max(0.0, resolver_deadline - time.monotonic())),
                    resolver_deadline,
                ): (
                    torrent,
                    title,
                )
                for torrent, title in urls_to_fetch
                if torrent.download_url
            }

            try:
                done, pending = concurrent.futures.wait(
                    future_to_torrent.keys(),
                    timeout=max(0.0, resolver_deadline - time.monotonic()),
                )

                # Process completed futures.
                for future in done:
                    torrent, title = future_to_torrent[future]

                    try:
                        infohash = future.result()
                        if infohash:
                            streams[infohash] = title
                            resolved_count += 1
                        else:
                            failed_count += 1
                    except Exception as e:
                        failed_count += 1
                        logger.debug(
                            f"Failed to get infohash from downloadUrl for {title}: {e}"
                        )

                # Report pending work but never wait for it during executor teardown.
                for future in pending:
                    torrent, title = future_to_torrent[future]
                    future.cancel()
                    timed_out_count += 1
                    logger.debug(
                        f"Timeout getting infohash from downloadUrl for {title}"
                    )
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

            batch_duration_ms = (time.monotonic() - batch_start) * 1000
            logger.debug(
                f"Prowlarr indexer '{indexer.name}' infohash resolution complete: "
                f"urls_fetched={len(urls_to_fetch)}, resolved={resolved_count}, "
                f"failed={failed_count}, timed_out={timed_out_count}, "
                f"duration_ms={batch_duration_ms:.1f}"
            )

        logger.debug(
            f"Indexer {indexer.name} found {len(streams)} streams for {item.log_string} in {time.monotonic() - start_time:.2f} seconds"
        )

        return streams
