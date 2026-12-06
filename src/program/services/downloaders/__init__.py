import random
import re
import threading
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timedelta

from loguru import logger
from RTN import ParsedData

from program.core.runner import MediaItemGenerator, Runner, RunnerResult
from program.media.item import (
    Episode,
    MediaItem,
    Movie,
    ProcessedItemType,
    Season,
    Show,
)
from program.media.media_entry import MediaEntry
from program.media.models import ActiveStream, MediaMetadata
from program.media.state import States
from program.media.stream import Stream
from program.services.downloaders.models import (
    DebridFile,
    DownloadedTorrent,
    NoMatchingFilesException,
    NotCachedException,
    TorrentContainer,
    TorrentContentMismatchException,
    TorrentInfo,
    UserInfo,
)
from program.services.downloaders.shared import (
    DebridInfringingError,
    DownloaderBase,
    TorrentDeadOrCorruptError,
    parse_filename,
    sort_streams_by_quality,
)
from program.settings import settings_manager
from program.utils.logging import (
    format_blacklisted,
    format_excluded,
)
from program.utils.request import CircuitBreakerOpen

from .alldebrid import AllDebridDownloader
from .debridlink import DebridLinkDownloader
from .realdebrid import RealDebridDownloader


class Downloader(Runner[None, DownloaderBase]):
    _excluded_stream_hashes: dict[int, set[str]] = {}

    def __init__(self):
        super().__init__()

        self.initialized = False
        self.services: dict[type[DownloaderBase], DownloaderBase] = {
            RealDebridDownloader: RealDebridDownloader(),
            DebridLinkDownloader: DebridLinkDownloader(),
            AllDebridDownloader: AllDebridDownloader(),
        }

        # Get all initialized services instead of just the first one
        self.initialized_services: list[DownloaderBase] = [
            service for service in self.services.values() if service.initialized
        ]

        # Keep backward compatibility - primary service is the first initialized one
        self.service: DownloaderBase | None = (
            self.initialized_services[0] if self.initialized_services else None
        )

        self.initialized = self.validate()

        # Track per-service cooldowns when circuit breaker is open
        self._service_cooldowns = dict[str, datetime]()
        self._cooldown_lock = threading.Lock()
        # Execution-local stream candidate exclusion cache: maps item key -> set of infohashes
        # that failed non-permanently in this evaluation cycle, avoiding mutating the persistent
        # SQLAlchemy relationship (item.streams) across database transactions.
        self._excluded_stream_hashes: dict[int, set[str]] = {}
        self.subtitles_enabled = (
            settings_manager.settings.post_processing.subtitle.enabled
        )

    def _get_cooldown_lock(self) -> threading.Lock:
        lock = getattr(self, "_cooldown_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._cooldown_lock = lock
        return lock

    def close(self) -> None:
        """Close all registered downloader service clients."""
        for service in getattr(self, "services", {}).values():
            close_fn = getattr(service, "close", None)
            if callable(close_fn):
                close_fn()

    def _get_item_key(self, item: MediaItem) -> int:
        return item.id if getattr(item, "id", None) is not None else id(item)

    def validate(self):
        if not self.initialized_services:
            logger.error(
                "No downloader service is initialized. Please initialize a downloader service."
            )
            return False

        logger.info(
            f"Initialized {len(self.initialized_services)} downloader service(s): {', '.join(s.key for s in self.initialized_services)}"
        )

        return True

    def run(
        self,
        item: MediaItem,
    ) -> MediaItemGenerator:
        logger.debug(f"Starting download process for {item.log_string} ({item.id})")

        # Check if all services are in cooldown due to circuit breaker
        now = datetime.now()

        with self._get_cooldown_lock():
            cooldown_snapshot = dict(self._service_cooldowns)

        available_services = [
            service
            for service in self.initialized_services
            if service.key not in cooldown_snapshot
            or cooldown_snapshot[service.key] <= now
        ]

        if not available_services:
            # All services are in cooldown, reschedule for the earliest available time
            next_attempt = min(
                cooldown_snapshot.values(),
                default=now + timedelta(seconds=1),
            )

            logger.warning(
                f"All downloader services in cooldown for {item.log_string} ({item.id}), rescheduling for {next_attempt.strftime('%m/%d/%y %H:%M:%S')}"
            )

            yield RunnerResult(media_items=[item], run_at=next_attempt)
            return

        download_success = False
        successful_service: DownloaderBase | None = None

        # Track if we hit circuit breaker on any service
        hit_circuit_breaker = False
        item_key = self._get_item_key(item)

        try:
            # Sort streams by resolution and rank (highest first) using simple, fast sorting
            sorted_streams = sort_streams_by_quality(item.streams)

            # Filter candidate streams against execution-local exclusion cache so non-permanently
            # failed streams are skipped within the active run cycle without mutating the persistent
            # SQLAlchemy relationship (item.streams).
            excluded_hashes = self._excluded_stream_hashes.get(item_key, set())
            candidate_streams = [
                s for s in sorted_streams if s.infohash not in excluded_hashes
            ]

            tried_streams = 0
            # run_thread_with_db_item uses next() so only the first yield is consumed.
            # Keep the per-run stream budget small so one item cannot monopolize
            # a worker thread and increase queue latency for newly indexed items.
            # Blacklisted streams are skipped on the next invocation.
            MAX_STREAMS_PER_RUN = 3

            for stream in candidate_streams:
                # Try each available service for this stream before blacklisting
                stream_failed_on_all_services = True
                stream_hit_circuit_breaker = False
                stream_permanent_rejections: list[Exception] = []
                stream_infringing_rejections: list[Exception] = []

                for service in available_services:
                    with self._get_cooldown_lock():
                        cooldown_until = self._service_cooldowns.get(service.key)
                    if cooldown_until is not None and cooldown_until > datetime.now():
                        continue

                    logger.debug(
                        f"Trying stream {stream.infohash} on {service.key} for {item.log_string}"
                    )

                    download_result: DownloadedTorrent | None = None

                    try:
                        # Validate stream on this specific service
                        container = self.validate_stream_on_service(
                            stream,
                            item,
                            service,
                        )

                        if not container:
                            logger.debug(
                                f"Stream {stream.infohash} not available on {service.key}"
                            )
                            continue

                        # Try to download using this service
                        download_result = self.download_cached_stream_on_service(
                            stream,
                            container,
                            service,
                        )

                        if self.update_item_attributes(item, download_result, service):
                            # True includes noop success when matched episode(s)
                            # already have filesystem_entry (do not blacklist).
                            logger.log(
                                "DEBRID",
                                f"Downloaded {item.log_string} from '{stream.raw_title}' [{stream.infohash}] using {service.key}",
                            )

                            download_success = True
                            successful_service = service
                            stream_failed_on_all_services = False

                            break
                        else:
                            raise NoMatchingFilesException(
                                f"No valid files found for {item.log_string} ({item.id})"
                            )
                    except CircuitBreakerOpen as e:
                        # This specific service hit circuit breaker, set cooldown with slight jitter
                        # to desynchronize queued items, and try next service
                        cooldown_seconds = (
                            e.retry_after_seconds
                            if e.retry_after_seconds is not None
                            else 60
                        ) + random.uniform(0.0, 3.5)
                        cooldown_duration = timedelta(seconds=cooldown_seconds)
                        with self._get_cooldown_lock():
                            self._service_cooldowns[service.key] = (
                                datetime.now() + cooldown_duration
                            )
                        logger.opt(colors=True).warning(
                            "Circuit breaker <fg #FBBF24>OPEN</fg #FBBF24> for {}, trying next service for stream {}",
                            service.key,
                            stream.infohash,
                        )
                        stream_hit_circuit_breaker = True
                        hit_circuit_breaker = True

                        # If this is the only initialized service, don't mark stream as failed
                        # We want to retry this stream after cooldown
                        if len(self.initialized_services) == 1:
                            stream_failed_on_all_services = False
                        # Continue to other initialized services for this stream.
                        continue

                    except TorrentDeadOrCorruptError as e:
                        logger.opt(colors=True).warning(
                            f"Stream {{}} confirmed {format_blacklisted('permanently invalid/dead')} on {{}}: {{}}",
                            stream.infohash,
                            service.key,
                            str(e),
                        )
                        stream_permanent_rejections.append(e)

                        if download_result and download_result.id:
                            try:
                                service.delete_torrent(download_result.id)
                            except Exception as del_e:
                                logger.debug(
                                    f"Failed to delete failed torrent {stream.infohash} on {service.key}: {del_e}"
                                )
                        continue

                    except DebridInfringingError as e:
                        logger.opt(colors=True).warning(
                            f"Stream {{}} {format_excluded('blocked as infringing')} on {{}}: {{}}",
                            stream.infohash,
                            service.key,
                            str(e),
                        )
                        stream_infringing_rejections.append(e)

                        if download_result and download_result.id:
                            try:
                                service.delete_torrent(download_result.id)
                            except Exception as del_e:
                                logger.debug(
                                    f"Failed to delete failed torrent {stream.infohash} on {service.key}: {del_e}"
                                )
                        continue

                    except NoMatchingFilesException as e:
                        logger.debug(
                            f"Stream {stream.infohash} has no matching files for {item.log_string} on {service.key}: {e}"
                        )
                        if isinstance(e, TorrentContentMismatchException):
                            stream_permanent_rejections.append(e)
                            if download_result and download_result.id:
                                try:
                                    service.delete_torrent(download_result.id)
                                except Exception as del_e:
                                    logger.debug(
                                        f"Failed to delete wrong-content torrent "
                                        f"{stream.infohash} on {service.key}: {del_e}"
                                    )
                            continue

                        if download_result and download_result.id:
                            try:
                                service.delete_torrent(download_result.id)
                            except Exception as del_e:
                                logger.debug(
                                    f"Failed to delete failed torrent {stream.infohash} on {service.key}: {del_e}"
                                )
                        continue

                    except Exception as e:
                        logger.debug(
                            f"Stream {stream.infohash} failed on {service.key}: {e}"
                        )

                        if download_result and download_result.id:
                            try:
                                service.delete_torrent(download_result.id)

                                logger.debug(
                                    f"Deleted failed torrent {stream.infohash} for {item.log_string} ({item.id}) on {service.key}."
                                )
                            except Exception as del_e:
                                logger.debug(
                                    f"Failed to delete torrent {stream.infohash} for {item.log_string} ({item.id}) on {service.key}: {del_e}"
                                )
                        continue

                # If stream succeeded on any service, stop candidate selection.
                if download_success:
                    self._excluded_stream_hashes.pop(item_key, None)
                    # Add probed data if required; analysis failure must not cause
                    # a later candidate to overwrite the successful media entry.
                    if self.subtitles_enabled:
                        from program.services.media_analysis import (
                            media_analysis_service,
                        )

                        if media_analysis_service.should_submit(item):
                            if media_analysis_service.run(item):
                                logger.debug(
                                    f"Media analysis completed for {item.log_string}"
                                )
                            else:
                                logger.error(
                                    f"Failed to analyze media file for {item.log_string}"
                                )
                    break

                # Classification of stream failure outcome:
                # Only blacklist when every initialized provider explicitly confirms
                # the torrent itself is dead/corrupt. Infringing/DMCA, uncached,
                # preference, no matching file, timeout, and rate-limit outcomes are
                # provider- or item-specific and must not poison the global candidate.
                if stream_hit_circuit_breaker and len(self.initialized_services) == 1:
                    logger.opt(colors=True).debug(
                        f"Stream {{}} hit circuit breaker on single provider, will retry after {format_excluded('cooldown')}",
                        stream.infohash,
                    )
                elif stream_failed_on_all_services:
                    if (
                        available_services
                        and len(available_services) == len(self.initialized_services)
                        and len(stream_permanent_rejections) == len(available_services)
                    ):
                        logger.opt(colors=True).debug(
                            f"Stream {{}} confirmed permanently invalid on all "
                            f"{len(available_services)} available service(s), {format_blacklisted('blacklisting')}",
                            stream.infohash,
                        )
                        item.blacklist_stream(stream)
                        if item_key in self._excluded_stream_hashes:
                            self._excluded_stream_hashes[item_key].discard(
                                stream.infohash
                            )
                    else:
                        reason = (
                            "infringing"
                            if stream_infringing_rejections
                            else "uncached, preference, or non-matching files"
                        )
                        logger.opt(colors=True).debug(
                            f"Stream {{}} failed non-permanently on available service(s) "
                            f"({reason}); {format_excluded('excluding locally')} without mutating persistent relationship",
                            stream.infohash,
                        )
                        empty_set: set[str] = set()
                        self._excluded_stream_hashes.setdefault(
                            item_key, empty_set
                        ).add(stream.infohash)

                tried_streams += 1

                if tried_streams >= MAX_STREAMS_PER_RUN:
                    # Yield early only when more un-excluded streams remain for a later run.
                    # blacklist_stream() removes from item.streams; non-permanently failed
                    # streams are excluded locally in self._excluded_stream_hashes without
                    # mutating the persistent SQLAlchemy relationship (item.streams).
                    remaining_streams = [
                        s
                        for s in item.streams
                        if s.infohash
                        not in self._excluded_stream_hashes.get(item_key, set())
                    ]
                    if remaining_streams:
                        yield RunnerResult(media_items=[item])
                        return
                    break

                # If all services hit circuit breaker, stop trying more streams
                now_cb = datetime.now()
                with self._get_cooldown_lock():
                    cooldown_snapshot = dict(self._service_cooldowns)
                if hit_circuit_breaker and not any(
                    s.key not in cooldown_snapshot or cooldown_snapshot[s.key] <= now_cb
                    for s in self.initialized_services
                ):
                    break

        except Exception as e:
            logger.error(
                f"Unexpected error in downloader for {item.log_string} ({item.id}): {e}"
            )

        if not download_success:
            # Check if we hit circuit breaker in single-provider mode
            if hit_circuit_breaker and len(self.initialized_services) == 1:
                # Reschedule for after cooldown instead of failing
                with self._get_cooldown_lock():
                    next_attempt = min(
                        self._service_cooldowns.values(),
                        default=datetime.now() + timedelta(seconds=1),
                    )

                logger.warning(
                    f"Single provider hit circuit breaker for {item.log_string} ({item.id}), rescheduling for {next_attempt.strftime('%m/%d/%y %H:%M:%S')}"
                )
                self._excluded_stream_hashes.pop(item_key, None)

                yield RunnerResult(media_items=[item], run_at=next_attempt)

                return
            else:
                logger.debug(
                    f"Failed to download any streams for {item.log_string} ({item.id})"
                )
                self._excluded_stream_hashes.pop(item_key, None)
                # All streams exhausted: fall back to Indexed so the Scraper can
                # search for new streams instead of looping in the Downloader forever.
                #
                # Keep blacklisted_streams and scraped_at cooldown. Clearing either
                # caused a scrape→download→451→reset hot loop: the same RD-rejected
                # hashes were rediscovered immediately and retried forever.
                # Scrapers already skip blacklisted hashes; after cooldown they only
                # add truly new ones (or increment failed_attempts when none appear).
                from program.services.scrapers import Scraping

                blacklist_count = len(item.blacklisted_streams)
                item.streams.clear()
                now = datetime.now()
                item.scraped_at = now
                item.scraped_times = max(int(getattr(item, "scraped_times", 0) or 0), 1)
                cooldown = Scraping.scrape_cooldown_seconds(item.scraped_times)
                next_attempt = now + timedelta(seconds=cooldown)
                item.store_state(States.Indexed)
                logger.debug(
                    f"All streams exhausted for {item.log_string} ({item.id}), "
                    f"preserving {blacklist_count} blacklisted streams, "
                    f"resetting to Indexed; next scrape at "
                    f"{next_attempt.strftime('%m/%d/%y %H:%M:%S')}"
                )
                yield RunnerResult(media_items=[item], run_at=next_attempt)
        else:
            # A provider succeeding does not reset cooldowns for other providers.
            # Expired entries are ignored when available_services is computed.
            if successful_service is not None:
                with self._get_cooldown_lock():
                    self._service_cooldowns.pop(successful_service.key, None)

            yield RunnerResult(media_items=[item])

    def validate_stream(
        self,
        stream: Stream,
        item: MediaItem,
    ) -> TorrentContainer | None:
        """
        Validate a single stream by ensuring its files match the item's requirements.
        Uses the primary service for backward compatibility.
        """

        assert self.service, "No primary downloader service initialized."

        return self.validate_stream_on_service(stream, item, self.service)

    def validate_stream_on_service(
        self,
        stream: Stream,
        item: MediaItem,
        service: "DownloaderBase",
    ) -> TorrentContainer | None:
        """
        Validate a single stream on a specific service by ensuring its files match the item's requirements.
        """

        if item.type == "mediaitem":
            logger.debug(
                f"Item {item.log_string} has generic type 'mediaitem', cannot validate stream {stream.infohash}."
            )

            return None

        runtime_minutes = getattr(item, "runtime", None)
        override_kwargs: dict[str, object] = {}
        if runtime_minutes is not None:
            try:
                runtime_val = float(runtime_minutes)
                if runtime_val > 0:
                    override_kwargs["runtime_minutes"] = runtime_val
            except (TypeError, ValueError):
                pass

        if override_kwargs:
            with settings_manager.override(**override_kwargs):
                container = service.get_instant_availability(stream.infohash, item.type)
        else:
            container = service.get_instant_availability(stream.infohash, item.type)

        if not container:
            logger.debug(
                f"Stream {stream.infohash} is not cached or valid on {service.key}."
            )
            return None

        if container.files:
            return container

        return None

    @staticmethod
    def _lookup_file_overrides(
        file_overrides: (
            Mapping[tuple[int | None, str], Sequence[tuple[int, int]]] | None
        ),
        file: DebridFile,
    ) -> Sequence[tuple[int, int]] | None:
        if not file_overrides or not file.filename:
            return None
        exact = file_overrides.get((file.file_id, file.filename))
        if exact is not None:
            return exact
        idless = file_overrides.get((None, file.filename))
        if idless is not None:
            return idless
        if file.file_id is None:
            matches = [
                targets
                for (_fid, fname), targets in file_overrides.items()
                if fname == file.filename
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def update_item_attributes(
        self,
        item: MediaItem,
        download_result: DownloadedTorrent,
        service: DownloaderBase | None = None,
        file_overrides: (
            Mapping[tuple[int | None, str], Sequence[tuple[int, int]]] | None
        ) = None,
    ) -> bool:
        """Update the item attributes with the downloaded files and active stream."""

        if service is None:
            service = self.service

        try:
            if not download_result.container:
                raise NotCachedException(
                    f"No container found for {item.log_string} ({item.id})"
                )

            episode_cap: int | None = None
            show: Show | None = None

            if isinstance(item, (Show, Season, Episode)):
                show = item.top_parent

                try:
                    method_1 = sum(len(season.episodes) for season in show.seasons)

                    try:
                        method_2 = show.seasons[-1].episodes[-1].number
                    except IndexError:
                        # happens if there's a new season with no episodes yet
                        method_2 = show.seasons[-2].episodes[-1].number

                    episode_cap = max([method_1, method_2])
                except Exception:
                    pass

            found = False
            identity_mismatch = False
            files = download_result.container.files
            parsed_files: list[tuple[DebridFile, ParsedData]] = []
            for file in files:
                try:
                    assert file.filename
                    parsed_files.append((file, parse_filename(file.filename)))
                except Exception:
                    continue

            if isinstance(item, Movie):
                movie_files = [pair for pair in parsed_files if pair[1].type == "movie"]
                identity_results = [
                    self._file_matches_item_identity(item, data)
                    for _, data in movie_files
                ]
                movie_candidates = [
                    pair
                    for pair, matches in zip(movie_files, identity_results, strict=True)
                    if matches is True
                ]
                has_unknown_identity = any(
                    matches is None for matches in identity_results
                )
                if not movie_files and parsed_files:
                    non_movie_identities = [
                        self._file_matches_item_identity(item, data)
                        for _, data in parsed_files
                    ]
                    identity_mismatch = any(
                        matches is False for matches in non_movie_identities
                    ) and not any(matches is True for matches in non_movie_identities)
                else:
                    identity_mismatch = bool(
                        movie_files
                        and not movie_candidates
                        and not has_unknown_identity
                    )
                item_year = getattr(item, "year", None)

                if item_year and movie_candidates:
                    dated_candidates = [
                        pair for pair in movie_candidates if pair[1].year is not None
                    ]
                    yearless_candidates = [
                        pair for pair in movie_candidates if pair[1].year is None
                    ]
                    within_tolerance = [
                        pair
                        for pair in dated_candidates
                        if abs(pair[1].year - item_year) <= 1
                    ]
                    if within_tolerance:
                        best_distance = min(
                            abs(pair[1].year - item_year) for pair in within_tolerance
                        )
                        movie_candidates = [
                            pair
                            for pair in within_tolerance
                            if abs(pair[1].year - item_year) == best_distance
                        ]
                    elif dated_candidates and yearless_candidates:
                        # A title-matching yearless file cannot prove which
                        # same-title edition it contains; keep it non-permanent.
                        movie_candidates = yearless_candidates
                    elif dated_candidates:
                        identity_mismatch = True
                        movie_candidates = []
                    else:
                        movie_candidates = movie_candidates[:1]

                # Exact/closest-year candidates have priority; never let a later
                # sequel/remaster overwrite the file already matched to this movie.
                parsed_files = movie_candidates[:1]
            elif isinstance(item, (Show, Season, Episode)):
                parsed_files = [
                    (file, data)
                    for file, data in parsed_files
                    if self._lookup_file_overrides(file_overrides, file)
                    or (
                        data.episodes
                        and not (0 in data.episodes and len(data.episodes) == 1)
                        and not (data.seasons and data.seasons[0] == 0)
                    )
                ]

            # Resolve parent torrent pack identity once as fallback for titleless pack files (e.g. S01E01.mkv)
            pack_identity_match: bool | None = None
            if (
                isinstance(item, (Show, Season, Episode))
                and download_result.info
                and download_result.info.name
            ):
                try:
                    pack_identity_match = self._file_matches_item_identity(
                        item, parse_filename(download_result.info.name)
                    )
                except Exception:
                    pack_identity_match = None

            # Track episodes we've already processed to avoid duplicates
            processed_episode_ids = set[str]()

            for file, file_data in parsed_files:
                manual_targets = self._lookup_file_overrides(file_overrides, file)
                if isinstance(item, (Show, Season, Episode)) and not manual_targets:
                    if (
                        not file_data.episodes
                        or 0 in file_data.episodes
                        and len(file_data.episodes) == 1
                        or file_data.seasons
                        and file_data.seasons[0] == 0
                    ):
                        continue

                if not isinstance(item, Movie) and not manual_targets:
                    file_match = self._file_matches_item_identity(item, file_data)
                    if file_match is False or (
                        file_match is None and pack_identity_match is False
                    ):
                        identity_mismatch = True
                        logger.debug(
                            "Skipping debrid file that does not match media identity: "
                            f"item={item.log_string!r} year={getattr(item, 'year', None)!r} "
                            f"file={file.filename!r} parsed_title={file_data.parsed_title!r} "
                            f"parsed_year={file_data.year!r}"
                        )
                        continue

                if self.match_file_to_item(
                    item,
                    file_data,
                    file,
                    download_result,
                    show,
                    episode_cap,
                    processed_episode_ids,
                    service,
                    manual_targets=manual_targets,
                ):
                    found = True

            if not found and identity_mismatch:
                raise TorrentContentMismatchException(
                    f"Provider files do not match requested media identity for "
                    f"{item.log_string} ({item.id})"
                )

            return found
        except Exception as e:
            logger.debug(f"update_item_attributes: exception for item {item.id}: {e}")
            raise

    @staticmethod
    def _file_matches_item_identity(
        item: MediaItem, file_data: ParsedData
    ) -> bool | None:
        """Return title identity match, mismatch, or unknown when title metadata is absent."""
        parsed_title = getattr(file_data, "parsed_title", None)
        expected_title = getattr(item, "top_title", None) or getattr(item, "title", "")
        if not parsed_title or not expected_title:
            return None

        from program.utils.title_normalizer import (
            generate_title_alias_variants,
            normalize_title,
        )

        parsed_normalized = normalize_title(parsed_title, lower=True)
        parsed_identity = re.sub(r"^(?:the|a|an)\s+", "", parsed_normalized)

        expected_names = [expected_title]
        expected_names.extend(generate_title_alias_variants(expected_title))
        try:
            expected_names.extend(
                name
                for aliases in (item.get_aliases() or {}).values()
                for name in aliases
            )
        except (AttributeError, TypeError):
            pass

        expected_normalized = {
            normalize_title(name, lower=True) for name in expected_names if name
        }
        expected_identities = {
            re.sub(r"^(?:the|a|an)\s+", "", title)
            for title in expected_normalized
            if title
        }
        if not parsed_identity or not expected_identities:
            return None

        if parsed_identity in expected_identities:
            return True

        # Treat generic container extensions and bare pack/episode markers (e.g.
        # "mkv", "S01E01", "1x01", "Season 01/01") as unknown title metadata for
        # TV items so multi-file season packs can fall back to the parent torrent
        # name. Leave Movie items (including sample-only torrents) and numeric
        # standalone titles ("1917", "1883", "24") strict so mismatches trigger.
        is_tv_item = isinstance(item, (Show, Season, Episode))
        has_tv_numbers = bool(
            getattr(file_data, "episodes", None) or getattr(file_data, "seasons", None)
        )
        if is_tv_item and (
            parsed_normalized
            in {"mkv", "mp4", "avi", "mov", "wmv", "ts", "m2ts", "sample"}
            or re.fullmatch(
                r"(?:season|series|specials|ep|episode)\s*\d+(?:\s+\d+)*",
                parsed_normalized,
            )
            or re.fullmatch(
                r"(?:s\d+(?:\s*e\d+|\s+\d+)*|(?:e\d+\s*)+|\d+x\d+(?:x\d+)*)",
                parsed_normalized,
            )
            or (
                not has_tv_numbers
                and re.fullmatch(r"\d+(?:\s+\d+)*", parsed_normalized) is not None
            )
        ):
            return None

        is_anime_show = bool(
            getattr(item, "is_anime", False)
            or getattr(getattr(item, "top_parent", None), "is_anime", False)
        )
        if (
            is_tv_item
            and is_anime_show
            and any(
                len(eid.split()) >= 2
                and len(eid) >= 8
                and parsed_identity.startswith(f"{eid} ")
                for eid in expected_identities
            )
        ):
            return True

        return False

    def match_file_to_item(
        self,
        item: MediaItem,
        file_data: ParsedData,
        file: DebridFile,
        download_result: DownloadedTorrent,
        show: Show | None = None,
        episode_cap: int | None = None,
        processed_episode_ids: set[str] | None = None,
        service: DownloaderBase | None = None,
        manual_targets: Sequence[tuple[int, int]] | None = None,
    ) -> bool:
        """
        Determine whether a parsed file corresponds to the given media item (movie, show, season, or episode) and update the item's attributes when matches are found.

        Checks movie matches for movie items and episode-level matches for shows/seasons/episodes. For each matched episode or movie file, calls _update_attributes to attach filesystem metadata and marks the item.active_stream when appropriate.

        Parameters:
            item (MediaItem): The target media item to match against.
            file_data (ParsedData): Parsed metadata from RTN (item type, season, episode list, etc.).
            file (DebridFile): The debrid file candidate containing filename, download URL, and size.
            download_result (DownloadedTorrent): The download context containing infohash and torrent id.
            show (Show | None): The show object used to resolve absolute episode numbers when matching episodes.
            episode_cap (int, optional): Maximum episode number allowed for matching; episodes greater than this are skipped.
            processed_episode_ids (set[str] | None): Set of episode IDs already processed in this container to avoid duplicate updates.
            service (optional): Service instance used for attribute updates; defaults to the Downloader's primary service.

        Returns:
            bool: `true` if at least one file-to-item match was found and attributes were updated, `false` otherwise.
        """

        if service is None:
            service = self.service

        logger.debug(
            f"match_file_to_item: item={item.id} type={item.type} file='{file.filename}'"
        )

        found = False

        if isinstance(item, Movie) and file_data.type == "movie":
            logger.debug("match_file_to_item: movie match -> updating attributes")

            self._update_attributes(
                item,
                file,
                download_result,
                service,
                file_data,
            )

            return True

        if isinstance(item, (Show, Season, Episode)):
            season_number = file_data.seasons[0] if file_data.seasons else None

            if manual_targets and show is not None:
                resolved_manual: list[Episode] = []
                for target_season, target_ep in manual_targets:
                    matched_ep = next(
                        (
                            ep
                            for season in show.seasons
                            if season.number == target_season
                            for ep in season.episodes
                            if ep.number == target_ep
                        ),
                        None,
                    )
                    if matched_ep is not None:
                        resolved_manual.append(matched_ep)
                for episode in resolved_manual:
                    if isinstance(item, Episode) and episode.id != item.id:
                        continue
                    if episode.filesystem_entry:
                        found = True
                        continue
                    if episode.state not in [
                        States.Completed,
                        States.Symlinked,
                        States.Downloaded,
                    ]:
                        ep_key = str(episode.id or id(episode))
                        if (
                            processed_episode_ids is not None
                            and ep_key in processed_episode_ids
                        ):
                            continue
                        self._update_attributes(
                            episode,
                            file,
                            download_result,
                            service,
                            file_data,
                        )
                        if processed_episode_ids is not None:
                            processed_episode_ids.add(ep_key)
                        found = True
            else:
                # Direct episode match fallback if file_data has no episodes parsed
                if isinstance(item, Episode) and not file_data.episodes:
                    logger.debug(
                        f"match_file_to_item: direct episode match for {item.log_string} -> updating attributes"
                    )
                    self._update_attributes(
                        item,
                        file,
                        download_result,
                        service,
                        file_data,
                    )
                    return True

                for file_episode in file_data.episodes:
                    if episode_cap and file_episode > episode_cap:
                        logger.debug(
                            f"Invalid episode number {file_episode} for {show.log_string if show else 'show?'} Skipping '{file.filename}'"
                        )

                        continue

                    assert show

                    episode = show.get_absolute_episode(
                        file_episode,
                        season_number,
                        allow_absolute_fallback=bool(
                            show.is_anime and season_number == 1
                        ),
                    )

                    if episode is None:
                        logger.debug(
                            f"Episode {file_episode} from file does not match any episode in {show.log_string if show else 'show?'}"
                        )

                        continue

                    # Episode work must never accept a sibling, including the
                    # already-linked no-op path below, or mutate sibling metadata.
                    if isinstance(item, Episode) and episode.id != item.id:
                        continue

                    if episode.filesystem_entry:
                        # Already linked — treat as matched (noop). Returning False
                        # here used to raise NoMatchingFilesException and blacklist
                        # otherwise-good streams (e.g. pack download when one episode
                        # was already completed).
                        logger.debug(
                            f"Episode {episode.log_string} already has filesystem_entry; treating as matched"
                        )
                        found = True
                        continue

                    if episode.state not in [
                        States.Completed,
                        States.Symlinked,
                        States.Downloaded,
                    ]:
                        # Skip if we've already processed this episode in this container
                        if (
                            processed_episode_ids is not None
                            and str(episode.id) in processed_episode_ids
                        ):
                            continue

                        logger.debug(
                            f"match_file_to_item: updating episode {episode.id} from file '{file.filename}'"
                        )

                        self._update_attributes(
                            episode,
                            file,
                            download_result,
                            service,
                            file_data,
                        )

                        if processed_episode_ids is not None:
                            processed_episode_ids.add(str(episode.id))

                        logger.debug(
                            f"Matched episode {episode.log_string} to file {file.filename}"
                        )

                        found = True

        if found and isinstance(item, (Show, Season)):
            existing_ext = (
                bool(getattr(item.active_stream, "is_external", False))
                if item.active_stream
                else False
            )
            item.active_stream = ActiveStream(
                infohash=download_result.infohash,
                id=download_result.info.id,
                is_external=existing_ext,
            )

        return found

    def download_cached_stream_on_service(
        self,
        stream: Stream,
        container: TorrentContainer,
        service: DownloaderBase,
    ) -> DownloadedTorrent:
        """
        Prepare and return a DownloadedTorrent for a stream using the given service.

        Uses values already present on `container` when available (e.g., `torrent_id`, `torrent_info`); otherwise adds the torrent and/or fetches its info from the service.

        Returns:
            DownloadedTorrent: An object containing the torrent id, torrent info, the stream's infohash, and the (possibly updated) container.
        """

        torrent_id = None

        # Check if we already have a torrent_id from validation (Real-Debrid optimization)
        if container.torrent_id:
            torrent_id = container.torrent_id

            logger.debug(
                f"Reusing torrent_id {torrent_id} from validation for {stream.infohash}"
            )

        assert torrent_id

        # Check if we already have torrent_info from validation (Real-Debrid optimization)
        if container.torrent_info:
            info = container.torrent_info
            logger.debug(f"Reusing cached torrent_info for {stream.infohash}")
        else:
            # Fallback: fetch info if not cached
            info = service.get_torrent_info(torrent_id)

        if container.file_ids:
            service.select_files(torrent_id, container.file_ids)

        return DownloadedTorrent(
            id=torrent_id,
            info=info,
            infohash=stream.infohash,
            container=container,
        )

    def _update_attributes(
        self,
        item: Movie | Episode,
        debrid_file: DebridFile,
        download_result: DownloadedTorrent,
        service: DownloaderBase | None = None,
        file_data: ParsedData | None = None,
    ) -> None:
        """
        Update the media item's active stream and filesystem entries using a debrid file from a completed download.

        Sets item.active_stream from the download_result and, if the debrid file exposes a download URL,
        creates a MediaEntry with the original filename, download URL, and provider information.
        Path generation is now handled by RivenVFS when the entry is registered.

        Parameters:
            item (Movie|Episode): The media item to update.
            debrid_file (DebridFile): Debrid file metadata (must include filename and optionally download_url and filesize).
            download_result (DownloadedTorrent): Result of the download containing id and infohash.
            service: Optional debrid service instance; defaults to the downloader's configured service.
            file_data (ParsedData, optional): Parsed filename metadata from RTN to cache in MediaEntry.
        """

        if service is None:
            service = self.service

        if file_data:
            existing_ext = (
                bool(getattr(item.active_stream, "is_external", False))
                if item.active_stream
                else False
            )
            item.active_stream = ActiveStream(
                infohash=download_result.infohash,
                id=download_result.info.id,
                is_external=existing_ext,
            )

        # Create MediaEntry for virtual file if download URL is available
        if debrid_file.download_url:
            from program.services.library_profile_matcher import LibraryProfileMatcher

            # Match library profiles for this item
            matcher = LibraryProfileMatcher()
            library_profiles = matcher.get_matching_profiles(item)

            # Create MediaEntry with original_filename as source of truth
            # Path generation is now handled by RivenVFS during registration
            # Convert parsed file_data to MediaMetadata if available
            media_metadata = None

            if file_data:
                media_metadata = MediaMetadata.from_parsed_data(
                    parsed_data=file_data,
                    filename=debrid_file.filename,
                )

            assert debrid_file.filename
            assert service

            entry = MediaEntry.create_virtual_entry(
                original_filename=debrid_file.filename,
                download_url=debrid_file.download_url,
                provider=service.key,
                provider_download_id=str(download_result.info.id),
                file_size=debrid_file.filesize,
                media_metadata=media_metadata,
            )

            # Populate library profiles
            entry.library_profiles = library_profiles

            # Clear existing entries and add the new one
            item.filesystem_entries.clear()
            item.filesystem_entries.append(entry)

            logger.debug(
                f"Created MediaEntry for {item.log_string} with original_filename={debrid_file.filename}"
            )
            if library_profiles:
                logger.debug(
                    f"Matched library profiles for {item.log_string}: {library_profiles}"
                )

    def get_instant_availability(
        self,
        infohash: str,
        item_type: ProcessedItemType,
    ) -> TorrentContainer | None:
        """
        Retrieve cached availability information for a torrent identified by its infohash and item type.

        Queries the active downloader service for instant availability and returns any matching cached torrent containers.

        Returns:
            list[TorrentContainer]: A list of TorrentContainer objects representing available cached torrents; empty list if none are found.
        """

        assert self.service

        return self.service.get_instant_availability(infohash, item_type)

    def add_torrent(self, infohash: str) -> int | str:
        """Add a torrent by infohash"""

        assert self.service

        return self.service.add_torrent(infohash)

    def get_torrent_info(
        self,
        torrent_id: int | str,
    ) -> TorrentInfo:
        """Get information about a torrent"""

        assert self.service

        return self.service.get_torrent_info(
            torrent_id,
        )

    def select_files(self, torrent_id: int | str, container: list[int]) -> None:
        """Select files from a torrent"""

        assert self.service

        self.service.select_files(torrent_id, container)

    def delete_torrent(self, torrent_id: int | str) -> None:
        """Delete a torrent"""

        assert self.service

        self.service.delete_torrent(torrent_id)

    def get_user_info(self, service: "DownloaderBase") -> UserInfo | None:
        """Get user information"""

        return service.get_user_info()

    def start_manual_download(
        self,
        item: MediaItem,
        stream: Stream,
        service: DownloaderBase,
        file_ids: list[int] | None = None,
        selected_filenames: Collection[str] | None = None,
        file_overrides: (
            Mapping[tuple[int | None, str], Sequence[tuple[int, int]]] | None
        ) = None,
        idless_filenames: Collection[str] | None = None,
    ) -> bool:
        """
        Manually start a download for a specific stream.
        Uses the same pipeline as the standard automated download flow:
        1. validate_stream_on_service (validates and gets TorrentContainer)
        2. download_cached_stream_on_service (adds torrent and gets info)
        3. update_item_attributes (matches files and sets active_stream)
        """

        # 1. Ensure stream is persisted on item (relationship)
        if stream not in item.streams:
            item.streams.append(stream)
            # Session commit is expected to be handled by caller

        # 2. Validate stream and get container (same as standard flow)
        container = self.validate_stream_on_service(
            stream,
            item,
            service,
        )

        if not container:
            logger.warning(
                f"START_MANUAL_DOWNLOAD: Stream {stream.infohash} not available on {service.key}"
            )
            return False

        has_explicit_ids = file_ids is not None and len(file_ids) > 0
        allowed_idless_names: set[str]
        if idless_filenames is not None:
            allowed_idless_names = set(idless_filenames)
        elif not has_explicit_ids and selected_filenames:
            allowed_idless_names = set(selected_filenames)
        else:
            allowed_idless_names = set()
        has_idless_names = bool(allowed_idless_names)
        if container and container.files and (has_explicit_ids or has_idless_names):
            allowed_ids = set(file_ids or [])
            # Reject ambiguous duplicate filenames before linking when selection had no file_id
            idless_match_counts: dict[str, int] = {}
            for f in container.files:
                if f.filename in allowed_idless_names and (
                    f.file_id is None or f.file_id not in allowed_ids
                ):
                    idless_match_counts[f.filename] = (
                        idless_match_counts.get(f.filename, 0) + 1
                    )
            ambiguous = sorted(
                fname for fname, count in idless_match_counts.items() if count > 1
            )
            if ambiguous:
                raise ValueError(
                    "Ambiguous manual file selection for duplicate filenames without file_id: "
                    + ", ".join(ambiguous)
                )

            # Match by explicit ID when selection supplied an ID, and by filename when selection
            # had no ID (even if the provider now assigns a numeric file_id to that file).
            container.files = [
                f
                for f in container.files
                if (f.file_id is not None and f.file_id in allowed_ids)
                or (f.filename in allowed_idless_names)
            ]

        logger.info(
            f"START_MANUAL_DOWNLOAD: Validated stream {stream.infohash} on {service.key}"
        )

        # 3. Download using standard method (same as standard flow)
        try:
            result = self.download_cached_stream_on_service(stream, container, service)
        except Exception as e:
            logger.error(
                f"START_MANUAL_DOWNLOAD: download_cached_stream_on_service raised: {e}"
            )
            return False

        if not result:
            logger.warning(
                "START_MANUAL_DOWNLOAD: download_cached_stream_on_service returned None"
            )
            return False

        # 4. Update item attributes (same as standard flow)
        try:
            matched = self.update_item_attributes(
                item,
                result,
                service,
                file_overrides=file_overrides,
            )
        except NoMatchingFilesException as e:
            logger.warning(
                f"START_MANUAL_DOWNLOAD: selected files do not match "
                f"{item.log_string}: {e}"
            )
            return False

        if matched:
            # Store state - Manual download completes the 'Downloader' phase, so we are now Downloaded
            item.store_state(States.Downloaded)
            logger.info(
                f"START_MANUAL_DOWNLOAD: Successfully downloaded {item.log_string} from '{stream.raw_title}'"
            )
            return True
        else:
            logger.warning(
                f"START_MANUAL_DOWNLOAD: update_item_attributes failed for {item.log_string}"
            )
            return False
