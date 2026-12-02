import asyncio
import json
import math
from datetime import datetime, timedelta
from threading import RLock
from typing import Annotated, Any, Literal, TypeAlias, cast
from uuid import uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
)
from fastapi.responses import StreamingResponse
from kink import di
from loguru import logger
from PTT import parse_title  # pyright: ignore[reportUnknownVariableType]
from pydantic import BaseModel, RootModel
from RTN import ParsedData, Torrent, parse
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from auth import require_role
from program.db import db_functions
from program.db.db import db_session
from program.media.item import Episode, MediaItem, ProcessedItemType, Season, Show
from program.media.state import States
from program.media.stream import Stream as ItemStream
from program.program import Program
from program.services.downloaders import Downloader
from program.services.downloaders.models import (
    VALID_VIDEO_EXTENSIONS,
    DebridFile,
    TorrentContainer,
    TorrentInfo,
)
from program.services.downloaders.shared import (
    DebridInfringingError,
    DebridPermanentError,
    DebridVpnBlockedError,
    DownloaderBase,
)
from program.services.scrapers import Scraping
from program.services.scrapers.funnel import ScrapeFunnelStats, remember_funnel_summary
from program.services.scrapers.shared import (
    get_ranking_overrides,
    item_uses_anime_ranking,
)
from program.settings import settings_manager
from program.types import Event
from program.utils.locking import ItemLock
from program.utils.request import CircuitBreakerOpen
from program.utils.torrent import extract_infohash
from routers.secure.items import restore_state_after_pause, save_state_before_pause

from ..models.shared import MessageResponse


class Stream(BaseModel):
    infohash: str
    raw_title: str
    parsed_title: str
    parsed_data: ParsedData
    rank: int
    lev_ratio: float
    is_cached: bool | None = None


class ScrapeStreamEvent(BaseModel):
    """Event model for SSE streaming scrape results."""

    event: Literal["start", "progress", "streams", "complete", "error"]
    service: str | None = None
    message: str | None = None
    streams: dict[str, Stream] | None = None
    total_streams: int = 0
    services_completed: int = 0
    total_services: int = 0
    funnel: dict[str, Any] | None = None


class ScrapeItemResponse(MessageResponse):
    streams: dict[str, Stream]
    funnel: dict[str, Any] | None = None


class ParsedFile(BaseModel):
    file_id: int
    filename: str
    filesize: int
    download_url: str | None = None
    parsed_metadata: dict[str, Any]


class StartSessionResponse(MessageResponse):
    session_id: str
    item_id: int
    media_type: Literal["movie", "tv"] | None = None
    tmdb_id: str | None = None
    tvdb_id: str | None = None
    imdb_id: str | None = None
    torrent_id: str | int
    torrent_info: TorrentInfo
    containers: TorrentContainer | None
    parsed_files: list[ParsedFile] | None = None
    expires_at: str


class SelectFilesResponse(MessageResponse):
    download_type: Literal["cached", "uncached"]


ContainerMap: TypeAlias = dict[str, DebridFile]


class Container(RootModel[ContainerMap]):
    """
    Root model for container mapping file IDs to file information.

    Example:
    {
        "4": {
            "filename": "show.s01e01.mkv",
            "filesize": 30791392598
        },
        "5": {
            "filename": "show.s01e02.mkv",
            "filesize": 25573181861
        }
    }
    """

    root: ContainerMap


SeasonEpisodeMap: TypeAlias = dict[int, dict[int, DebridFile]]


class ShowFileData(RootModel[SeasonEpisodeMap]):
    """
    Root model for show file data that maps seasons to episodes to file data.

    Example:
    {
        1: {  # Season 1
            1: {"filename": "path/to/s01e01.mkv"},  # Episode 1
            2: {"filename": "path/to/s01e02.mkv"}   # Episode 2
        },
        2: {  # Season 2
            1: {"filename": "path/to/s02e01.mkv"}   # Episode 1
        }
    }
    """

    root: SeasonEpisodeMap


class SessionActionRequest(BaseModel):
    """Unified request body for session actions."""

    action: Literal["select_files", "update_attributes", "abort", "complete"]
    files: Container | None = None  # For select_files action
    file_data: DebridFile | ShowFileData | None = None  # For update_attributes action


class ScrapingSession:
    def __init__(
        self,
        id: str,
        item_id: int,
        media_type: Literal["movie", "tv"] | None = None,
        imdb_id: str | None = None,
        tmdb_id: str | None = None,
        tvdb_id: str | None = None,
        magnet: str | None = None,
        min_filesize_override: int | None = None,
        max_filesize_override: int | None = None,
        is_queued_uncached: bool = False,
    ):
        self.id = id
        self.item_id = item_id
        self.media_type = media_type
        self.imdb_id = imdb_id
        self.tmdb_id = tmdb_id
        self.tvdb_id = tvdb_id
        self.magnet = magnet
        self.min_filesize_override = min_filesize_override
        self.max_filesize_override = max_filesize_override
        self.is_queued_uncached = is_queued_uncached
        self.torrent_id: int | str | None = None
        self.torrent_info: TorrentInfo | None = None
        self.containers: TorrentContainer | None = None
        self.downloader_service: str | None = None
        self.selected_files: dict[str, dict[str, str | int]] | None = None
        self.created_at: datetime = datetime.now()
        self.expires_at: datetime = datetime.now() + timedelta(minutes=5)


class ScrapingSessionManager:
    def __init__(self):
        self.sessions = dict[str, ScrapingSession]()
        self.downloader: Downloader | None = None
        self._lock = RLock()

    def set_downloader(self, downloader: Downloader):
        """Set the downloader for the session manager"""
        self.downloader = downloader

    def create_session(
        self,
        item_id: int,
        magnet: str,
        media_type: Literal["movie", "tv"] | None = None,
        imdb_id: str | None = None,
        tmdb_id: str | None = None,
        tvdb_id: str | None = None,
        min_filesize_override: int | None = None,
        max_filesize_override: int | None = None,
        downloader_service: str | None = None,
        is_queued_uncached: bool = False,
        register: bool = True,
    ) -> ScrapingSession:
        """Create a new scraping session"""
        session_id = str(uuid4())
        session = ScrapingSession(
            session_id,
            item_id,
            media_type,
            imdb_id,
            tmdb_id,
            tvdb_id,
            magnet,
            min_filesize_override,
            max_filesize_override,
            is_queued_uncached=is_queued_uncached,
        )
        session.downloader_service = downloader_service
        if register:
            with self._lock:
                self.sessions[session_id] = session
        return session

    @staticmethod
    def get_session_service(
        downloader: Downloader | None,
        service_key: str | None,
    ) -> DownloaderBase | None:
        if not downloader or not downloader.initialized_services:
            return downloader.service if downloader else None

        if service_key:
            for service in downloader.initialized_services:
                if service.key == service_key:
                    return service

        return downloader.service

    def get_session(self, session_id: str) -> ScrapingSession | None:
        """Get a scraping session by ID"""

        with self._lock:
            session = self.sessions.get(session_id)

            if not session:
                return None

            is_expired = datetime.now() > session.expires_at

        if is_expired:
            self.expire_session(session_id)
            return None

        return session

    def update_session(self, session_id: str, **kwargs: Any) -> ScrapingSession | None:
        """Update a scraping session"""

        session = self.get_session(session_id)

        if not session:
            return None

        for key, value in kwargs.items():
            if hasattr(session, key):
                setattr(session, key, value)

        return session

    def _delete_session_torrent(self, session: ScrapingSession, reason: str) -> None:
        """Delete remote torrent for an interactive session unless handed off to cloud queuing."""

        if not session.torrent_id or session.is_queued_uncached or not self.downloader:
            return

        service = self.get_session_service(self.downloader, session.downloader_service)
        if not service:
            return

        try:
            service.delete_torrent(session.torrent_id)
            logger.debug(f"Deleted torrent for {reason} session {session.id}")
        except Exception as e:
            logger.error(
                f"Failed to delete torrent for {reason} session {session.id}: {e}"
            )

    def expire_session(self, session_id: str) -> None:
        """Expire a scraping session without deleting handed-off queued cloud transfers."""

        with self._lock:
            session = self.sessions.pop(session_id, None)

        if not session:
            return

        if session.is_queued_uncached:
            logger.debug(
                f"Expired queued uncached session {session_id} for item {session.item_id}; preserving remote transfer {session.torrent_id}"
            )
            return

        self._delete_session_torrent(session, "expired")
        logger.debug(f"Expired session {session_id} for item {session.item_id}")

    def abort_session(self, session_id: str):
        """Abort a scraping session"""

        with self._lock:
            session = self.sessions.pop(session_id, None)

        if not session:
            return

        self._delete_session_torrent(session, "aborted")
        logger.debug(f"Aborted session {session_id} for item {session.item_id}")

    def complete_session(self, session_id: str):
        """Complete a scraping session"""

        session = self.get_session(session_id)
        if not session:
            return

        logger.debug(f"Completing session {session_id} for item {session.item_id}")
        with self._lock:
            self.sessions.pop(session_id, None)

    def cleanup_expired(self, background_tasks: BackgroundTasks):
        """Cleanup expired scraping sessions"""

        current_time = datetime.now()
        with self._lock:
            expired = [
                session_id
                for session_id, session in list(self.sessions.items())
                if current_time > session.expires_at
            ]
        for session_id in expired:
            background_tasks.add_task(self.expire_session, session_id)


scraping_session_manager = ScrapingSessionManager()

router = APIRouter(prefix="/scrape", tags=["scrape"])


def initialize_downloader(downloader: Downloader):
    """Initialize downloader if not already set"""

    if not scraping_session_manager.downloader:
        scraping_session_manager.set_downloader(downloader)


async def resolve_torrent_container(
    infohash: str,
    downloader: Downloader,
    item_type: ProcessedItemType = "movie",
    min_filesize_override: int | None = None,
    max_filesize_override: int | None = None,
) -> tuple[TorrentContainer | None, str | None, DownloaderBase | None]:
    """
    Resolve a magnet infohash to a TorrentContainer.

    First tries instant availability check. Falls back to adding/probing
    the torrent temporarily if not cached.

    Args:
        infohash: The torrent infohash
        downloader: The downloader service to use
        item_type: "movie", "show", "season", or "episode" for file validation
        min_filesize_override: Optional min filesize override
        max_filesize_override: Optional max filesize override

    Returns:
        Tuple of (container, error_message, service). If container is None,
        error_message explains why.
    """
    import asyncio

    from program.services.downloaders.models import InvalidDebridFileException

    service_errors: list[tuple[str, str]] = []
    permanent_errors: list[DebridPermanentError] = []

    overrides = {}
    if min_filesize_override is not None:
        overrides["min_filesize"] = min_filesize_override
    if max_filesize_override is not None:
        overrides["max_filesize"] = max_filesize_override

    services = (
        downloader.initialized_services
        if getattr(downloader, "initialized_services", None)
        else ([downloader.service] if downloader.service else [])
    )

    if not services:
        return None, "No downloader services available", None

    with settings_manager.override(**overrides):
        for service in services:
            service_key = service.key
            service_name = service.key
            service_container: TorrentContainer | None = None

            try:
                # Try instant availability check first
                service_container = await asyncio.to_thread(
                    service.get_instant_availability, infohash, item_type
                )
                if service_container and service_container.files:
                    return service_container, None, service

            except DebridPermanentError as e:
                permanent_errors.append(e)
                logger.info(
                    f"Permanent availability rejection from {service_key} for {infohash}: {e}"
                )
                continue
            except InvalidDebridFileException as e:
                service_errors.append(
                    (service_name, f"Invalid debrid file from {service_key}: {e}")
                )
                logger.debug(
                    f"Invalid debrid file from {service_key} for {infohash}: {e}"
                )
            except CircuitBreakerOpen as e:
                service_errors.append(
                    (service_name, f"{service_key} circuit breaker open: {e}")
                )
                logger.warning(
                    f"Circuit breaker OPEN for {service_key} while checking {infohash}: {e}"
                )
                continue
            except Exception as e:
                service_errors.append(
                    (service_name, f"{service_key} service error: {e}")
                )
                logger.debug(f"Error checking instant availability: {e}")

            # Fallback: probe torrent by adding temporarily
            if not service_container or not service_container.files:
                try:
                    tid = await asyncio.to_thread(service.add_torrent, infohash)
                    try:
                        info = await asyncio.to_thread(service.get_torrent_info, tid)
                        if info and info.files:
                            # CRITICAL: Verify whether the torrent is actually downloaded and ready
                            is_downloaded = False
                            info_status = getattr(info, "status", None)
                            if info_status == "downloaded":
                                is_downloaded = True
                            elif info_status == "waiting_files_selection" and hasattr(
                                service, "select_files"
                            ):
                                try:
                                    video_exts: tuple[str, ...] = tuple(
                                        str(ext).lower()
                                        for ext in VALID_VIDEO_EXTENSIONS
                                    )
                                    video_ids: list[int] = [
                                        int(fid)
                                        for fid, fmeta in info.files.items()
                                        if getattr(fmeta, "filename", "")
                                        .lower()
                                        .endswith(video_exts)
                                    ]
                                    if video_ids:
                                        await asyncio.to_thread(
                                            service.select_files, tid, video_ids
                                        )
                                        refreshed = await asyncio.to_thread(
                                            service.get_torrent_info, tid
                                        )
                                        if (
                                            refreshed
                                            and getattr(refreshed, "status", None)
                                            == "downloaded"
                                        ):
                                            info = refreshed
                                            is_downloaded = True
                                        elif refreshed:
                                            info = refreshed
                                except Exception as sel_err:
                                    logger.debug(
                                        f"Failed to probe file selection on {service_key}: {sel_err}"
                                    )
                            elif service_key == "alldebrid":
                                is_downloaded = (
                                    info_status in ("Ready", "downloaded")
                                    or getattr(info, "status_code", 0) == 4
                                    or info_status is None
                                )
                            elif service_key == "torbox":
                                is_downloaded = (
                                    getattr(info, "download_state", "") == "completed"
                                    or getattr(info, "cached", False) is True
                                    or info_status is None
                                )
                            elif service_key == "premiumize":
                                is_downloaded = info_status in ("finished", None)
                            elif info_status in (
                                "downloaded",
                                "ready",
                                "finished",
                                "completed",
                            ) or (info_status is None and service_key != "realdebrid"):
                                is_downloaded = True

                            if not is_downloaded:
                                service_errors.append(
                                    (
                                        service_name,
                                        f"Torrent is not cached on {service_key} (status={info_status or 'unknown'})",
                                    )
                                )
                                continue

                            valid_files = list[DebridFile]()
                            for f in info.files.values():
                                try:
                                    df = DebridFile.create(
                                        path=f.path,
                                        filename=f.filename,
                                        filesize_bytes=f.bytes,
                                        filetype=item_type,
                                        file_id=f.id,
                                    )
                                    valid_files.append(df)
                                except InvalidDebridFileException as e:
                                    logger.debug(
                                        f"Skipping file {f.filename} from {service_key}: {e}"
                                    )
                                    continue

                            if valid_files:
                                service_container = TorrentContainer(
                                    infohash=infohash,
                                    files=valid_files,
                                    torrent_id=tid,
                                    torrent_info=info,
                                )
                                return service_container, None, service
                            else:
                                service_errors.append(
                                    (
                                        service_name,
                                        "No valid video files found (all files filtered by type or size)",
                                    )
                                )
                    except CircuitBreakerOpen as e:
                        service_errors.append(
                            (
                                service_name,
                                f"Unable to get torrent info: {service_key} circuit breaker open ({e})",
                            )
                        )
                        logger.error(
                            f"Circuit breaker OPEN while getting torrent info for {infohash} on {service_key}: {e}"
                        )
                    except Exception as e:
                        logger.error(
                            f"Error getting torrent info from {service_key}: {e}"
                        )
                        service_errors.append(
                            (
                                service_name,
                                f"Unable to get torrent info from {service_key}: {str(e)}",
                            )
                        )
                    finally:
                        # Clean up temporary torrent if we're just probing
                        if not service_container or not service_container.files:
                            try:
                                await asyncio.to_thread(service.delete_torrent, tid)
                            except Exception:
                                pass
                except CircuitBreakerOpen as e:
                    service_errors.append(
                        (
                            service_name,
                            f"Unable to resolve magnet on {service_key}: circuit breaker open ({e})",
                        )
                    )
                    logger.error(
                        f"Circuit breaker OPEN while resolving magnet {infohash} on {service_key}: {e}"
                    )
                except DebridPermanentError as e:
                    permanent_errors.append(e)
                    logger.info(
                        f"Permanent resolution rejection from {service_key} for {infohash}: {e}"
                    )
                except Exception as e:
                    logger.error(f"Magnet resolution error on {service_key}: {e}")
                    service_errors.append(
                        (
                            service_name,
                            f"Unable to resolve magnet on {service_key}: {str(e)}",
                        )
                    )

    if permanent_errors:
        for error_type in (DebridInfringingError, DebridVpnBlockedError):
            if prioritized_error := next(
                (error for error in permanent_errors if isinstance(error, error_type)),
                None,
            ):
                raise prioritized_error

        raise permanent_errors[0]

    if service_errors:
        sorted_errors = ", ".join([f"{svc}: {msg}" for svc, msg in service_errors])
        breaker_only = all("circuit breaker open" in msg for _, msg in service_errors)
        if breaker_only:
            return (
                None,
                (
                    "All enabled downloader services are currently in circuit breaker mode: "
                    f"{sorted_errors}"
                ),
                None,
            )
        return None, sorted_errors, None

    return None, "No files found in torrent", None


def resolve_media_item(
    session: Session,
    item_id: int | None = None,
    tmdb_id: str | None = None,
    tvdb_id: str | None = None,
    imdb_id: str | None = None,
    media_type: Literal["movie", "tv"] | None = None,
    raise_on_not_found: bool = True,
) -> MediaItem | None:
    """
    Resolve or create a media item with common validation.

    Args:
        session: DB session
        item_id, tmdb_id, tvdb_id, imdb_id, media_type: Identifiers
        raise_on_not_found: If True, raise HTTPException on None result

    Returns:
        MediaItem or None (if raise_on_not_found=False)
    """
    item = None
    if item_id:
        item = db_functions.get_item_by_id(item_id, session=session)

    if not item and (tmdb_id or tvdb_id or imdb_id):
        try:
            item = db_functions.get_item_by_external_id(
                imdb_id=imdb_id,
                tvdb_id=tvdb_id,
                tmdb_id=tmdb_id,
                session=session,
                media_type=media_type,
            )
        except ValueError:
            pass

    # If item not found locally, try to create it via Indexer if external IDs are provided
    if not item and (tmdb_id or tvdb_id or imdb_id):
        if services := di[Program].services:
            indexer = services.indexer
            prepared_item = None

            if tmdb_id and media_type == "movie":
                prepared_item = MediaItem(
                    {
                        "tmdb_id": tmdb_id,
                        "requested_by": "riven",
                        "requested_at": datetime.now(),
                    }
                )
            elif tvdb_id and media_type == "tv":
                prepared_item = MediaItem(
                    {
                        "tvdb_id": tvdb_id,
                        "requested_by": "riven",
                        "requested_at": datetime.now(),
                    }
                )
            elif imdb_id:
                prepared_item = MediaItem(
                    {
                        "imdb_id": imdb_id,
                        "tvdb_id": tvdb_id,
                        "requested_by": "riven",
                        "requested_at": datetime.now(),
                    }
                )

            if prepared_item:
                # Run indexer to fetch metadata
                indexer_result = next(indexer.run(prepared_item), None)
                if indexer_result and indexer_result.media_items:
                    item = indexer_result.media_items[0]
                    item.store_state()
                    # Persist new item
                    item = session.merge(item)
                    session.commit()

    if not item and raise_on_not_found:
        raise HTTPException(status_code=404, detail="Item not found")

    if item and item.type == "mediaitem":
        raise HTTPException(status_code=400, detail="Unresolved mediaitem type")

    return item


@router.get(
    "",
    summary="Get streams for an item",
    operation_id="scrape_item",
    dependencies=[Depends(require_role("media:request"))],
)
def scrape_item(
    item_id: Annotated[
        int | None,
        Query(description="The ID of the media item"),
    ] = None,
    tmdb_id: Annotated[
        str | None,
        Query(description="The TMDB ID of the media item"),
    ] = None,
    tvdb_id: Annotated[
        str | None,
        Query(description="The TVDB ID of the media item"),
    ] = None,
    imdb_id: Annotated[
        str | None,
        Query(description="The IMDB ID of the media item"),
    ] = None,
    media_type: Annotated[
        Literal["movie", "tv"] | None,
        Query(description="The media type"),
    ] = None,
    custom_title: Annotated[
        str | None,
        Query(description="Custom title to use for scraping (not persisted)"),
    ] = None,
    custom_imdb_id: Annotated[
        str | None,
        Query(description="Custom IMDB ID to use for scraping (not persisted)"),
    ] = None,
    ranking_overrides: Annotated[
        str | None,
        Query(
            description='JSON-encoded ranking overrides, e.g. {"resolutions": ["1080p"]}'
        ),
    ] = None,
    stream: Annotated[
        bool,
        Query(description="If true, stream results via SSE as scrapers complete"),
    ] = False,
    min_filesize_override: Annotated[
        int | None,
        Query(description="Minimum filesize in MB"),
    ] = None,
    max_filesize_override: Annotated[
        int | None,
        Query(description="Maximum filesize in MB"),
    ] = None,
):
    """Get streams for an item. Set stream=true for SSE streaming as scrapers complete."""

    services = di[Program].services
    if not services:
        raise HTTPException(status_code=412, detail="Scraping services not initialized")
    scraper = services.scraping

    # Prepare overrides dictionary
    target_media_type: Literal["movie", "tv"] | None = (
        media_type if media_type in ("movie", "tv") else None
    )

    parsed_ranking_overrides: dict[str, list[str]] | None = None
    if ranking_overrides:
        try:
            parsed_ranking_overrides = json.loads(ranking_overrides)
        except (json.JSONDecodeError, ValueError) as e:
            raise HTTPException(
                status_code=422, detail=f"Invalid ranking_overrides JSON: {e}"
            ) from e

    def build_scrape_overrides(*, for_anime: bool) -> dict[str, Any]:
        rtn_settings_override_model = get_ranking_overrides(
            parsed_ranking_overrides, for_anime=for_anime
        )
        built: dict[str, Any] = (
            rtn_settings_override_model.model_dump()
            if rtn_settings_override_model
            else {}
        )
        if min_filesize_override is not None:
            built["min_filesize"] = min_filesize_override
        if max_filesize_override is not None:
            built["max_filesize"] = max_filesize_override
        return built

    def apply_custom_params(item: MediaItem) -> None:
        """Apply custom scrape parameters (not persisted to DB)"""
        # If any custom param is used, clear strict metadata to allow overrides
        if custom_title or custom_imdb_id:
            item.tmdb_id = None
            item.tvdb_id = None
            item.year = None
            item.aired_at = None

        if custom_title:
            item.title = custom_title
            # If no custom IMDB ID provided, clear original IMDB ID to force text search
            if not custom_imdb_id:
                item.imdb_id = None

        if custom_imdb_id:
            item.imdb_id = custom_imdb_id

    if stream:
        # SSE streaming mode
        if not any(
            [
                item_id,
                tmdb_id and media_type == "movie",
                tvdb_id and media_type == "tv",
                imdb_id,
            ]
        ):
            raise HTTPException(status_code=400, detail="No valid ID provided")

        async def generate_events(scraper: Scraping):
            with db_session() as session:
                item = resolve_media_item(
                    session, item_id, tmdb_id, tvdb_id, imdb_id, target_media_type
                )

                if not item:
                    error_event = ScrapeStreamEvent(
                        event="error", message="Item not found"
                    )
                    yield f"data: {error_event.model_dump_json()}\n\n"
                    return

                # Detach item from session to avoid threading issues in scraper
                try:
                    session.expunge(item)
                except InvalidRequestError:
                    pass

                # Apply custom params to the detached item
                apply_custom_params(item)
                overrides = build_scrape_overrides(
                    for_anime=item_uses_anime_ranking(item)
                )

                all_streams: dict[str, Stream] = {}
                total_services = len(scraper.initialized_services)
                services_completed = 0
                funnel = ScrapeFunnelStats()

                start_event = ScrapeStreamEvent(
                    event="start",
                    message=f"Starting scrape for {item.log_string}",
                    total_services=total_services,
                )
                yield f"data: {start_event.model_dump_json()}\n\n"

                with settings_manager.override(**overrides):
                    for service_name, parsed_streams in scraper.scrape_streaming(
                        item, manual=True, funnel=funnel
                    ):
                        services_completed += 1
                        new_streams: dict[str, Stream] = {}

                        for infohash, s in parsed_streams.items():
                            if infohash not in all_streams:
                                stream_obj = Stream(
                                    infohash=s.infohash,
                                    raw_title=s.raw_title,
                                    parsed_title=s.parsed_title,
                                    parsed_data=s.parsed_data,
                                    rank=s.rank,
                                    lev_ratio=s.lev_ratio,
                                    is_cached=getattr(s, "is_cached", None),
                                )
                                all_streams[infohash] = stream_obj
                                new_streams[infohash] = stream_obj

                        event = ScrapeStreamEvent(
                            event="streams" if new_streams else "progress",
                            service=service_name,
                            message=(
                                f"{service_name} found {len(new_streams)} new streams"
                                if new_streams
                                else f"{service_name} completed"
                            ),
                            streams=new_streams if new_streams else None,
                            total_streams=len(all_streams),
                            services_completed=services_completed,
                            total_services=total_services,
                        )
                        yield f"data: {event.model_dump_json()}\n\n"

                funnel.ranked = len(all_streams)
                funnel_summary = funnel.to_summary(
                    item_id=getattr(item, "id", None),
                    item_log=item.log_string,
                )
                remember_funnel_summary(getattr(item, "id", None), funnel_summary)

                complete_event = ScrapeStreamEvent(
                    event="complete",
                    message=f"Scraping complete. Found {len(all_streams)} total streams.",
                    streams=all_streams,
                    total_streams=len(all_streams),
                    services_completed=services_completed,
                    total_services=total_services,
                    funnel=funnel_summary,
                )
                yield f"data: {complete_event.model_dump_json()}\n\n"

        scraper_mgr = scraper  # capture for closure
        return StreamingResponse(
            generate_events(scraper_mgr),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    # Standard JSON response mode
    with db_session() as session:
        item = resolve_media_item(
            session, item_id, tmdb_id, tvdb_id, imdb_id, target_media_type
        )
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        existing_streams = list(item.streams)
        blacklisted_streams = list(item.blacklisted_streams)
        apply_custom_params(item)
        overrides = build_scrape_overrides(for_anime=item_uses_anime_ranking(item))

        # Detach item from session before scraper threads inspect/filter it
        try:
            session.expunge(item)
        except InvalidRequestError:
            pass

        with settings_manager.override(**overrides):
            funnel = ScrapeFunnelStats()
            streams = scraper.scrape(item, manual=True, funnel=funnel)
            funnel.classify_ranked_against_item(
                streams, existing_streams, blacklisted_streams
            )
            funnel_summary = funnel.to_summary(
                item_id=getattr(item, "id", None),
                item_log=item.log_string,
            )
            remember_funnel_summary(getattr(item, "id", None), funnel_summary)

        return ScrapeItemResponse(
            message=f"Manually scraped streams for item {item.log_string}",
            streams={
                s.infohash: Stream(
                    infohash=s.infohash,
                    raw_title=s.raw_title,
                    parsed_title=s.parsed_title,
                    parsed_data=s.parsed_data,
                    rank=s.rank,
                    lev_ratio=s.lev_ratio,
                    is_cached=s.is_cached,
                )
                for s in streams.values()
            },
            funnel=funnel_summary,
        )


@router.post(
    "/start_session",
    summary="Start a manual scraping session",
    operation_id="start_manual_session",
    response_model=StartSessionResponse,
    dependencies=[Depends(require_role("media:request"))],
)
async def start_manual_session(
    background_tasks: BackgroundTasks,
    magnet: str,
    min_filesize_override: int | None = Query(
        None, description="Minimum filesize in MB"
    ),
    max_filesize_override: int | None = Query(
        None, description="Maximum filesize in MB"
    ),
    item_id: Annotated[
        int | None,
        Query(description="The ID of the media item"),
    ] = None,
    tmdb_id: Annotated[
        str | None,
        Query(description="The TMDB ID of the media item"),
    ] = None,
    tvdb_id: Annotated[
        str | None,
        Query(description="The TVDB ID of the media item"),
    ] = None,
    imdb_id: Annotated[
        str | None,
        Query(description="The IMDB ID of the media item"),
    ] = None,
    media_type: Annotated[
        Literal["movie", "tv"] | None,
        Query(description="The media type"),
    ] = None,
    allow_uncached: Annotated[
        bool,
        Query(
            description="Allow queuing uncached torrents for Real-Debrid cloud download"
        ),
    ] = False,
) -> StartSessionResponse:
    scraping_session_manager.cleanup_expired(background_tasks)

    info_hash = extract_infohash(magnet)

    if not info_hash:
        raise HTTPException(status_code=400, detail="Invalid magnet URI")

    if services := di[Program].services:
        downloader = services.downloader
    else:
        raise HTTPException(status_code=412, detail="Required services not initialized")

    initialize_downloader(downloader)

    # Prepare overrides dictionary
    target_media_type: Literal["movie", "tv"] | None = (
        media_type if media_type in ("movie", "tv") else None
    )

    item = None

    with db_session() as session:
        item = resolve_media_item(
            session, item_id, tmdb_id, tvdb_id, imdb_id, target_media_type
        )

        # ensure item is present
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        # Use async container resolution with fallback
        # Cast type to ProcessedItemType if it's not 'mediaitem'
        item_type: ProcessedItemType = (
            item.type if item.type != "mediaitem" else "movie"
        )
        try:
            container, error, used_service = await resolve_torrent_container(
                info_hash,
                downloader,
                item_type=item_type,
                min_filesize_override=min_filesize_override,
                max_filesize_override=max_filesize_override,
            )
        except DebridInfringingError as e:
            raise HTTPException(
                status_code=451,
                detail="Torrent resolution was blocked by the provider due to content restrictions.",
            ) from e
        except DebridVpnBlockedError as e:
            raise HTTPException(
                status_code=403,
                detail="Torrent resolution was rejected by the provider because this server or network is not permitted to use this feature.",
            ) from e
        except DebridPermanentError as e:
            raise HTTPException(
                status_code=400,
                detail=f"Torrent resolution rejected by provider: {e}",
            ) from e

        if not container or not container.cached:
            # Check for transient provider failures / circuit breaker across services
            is_breaker = error is not None and (
                "circuit breaker mode" in error.lower()
                or "circuit breaker open" in error.lower()
            )
            is_429 = error is not None and (
                "429" in error
                or "rate limit" in error.lower()
                or "too many requests" in error.lower()
            )
            is_503 = error is not None and (
                "503" in error or "service unavailable" in error.lower()
            )

            if is_breaker or is_429 or is_503:
                status_code = 429 if is_429 else 503
                headers: dict[str, str] = {}
                if error:
                    import re

                    match = re.search(
                        r"retry after (?:approximately )?([0-9]+(?:\.[0-9]+)?)s?",
                        error,
                        re.IGNORECASE,
                    )
                    if match:
                        headers["Retry-After"] = str(
                            int(math.ceil(float(match.group(1))))
                        )
                raise HTTPException(
                    status_code=status_code,
                    detail=error,
                    headers=headers,
                )

            if allow_uncached:
                from program.services.downloaders.realdebrid import (
                    RealDebridDownloader,
                    RealDebridTransientError,
                )
                from program.services.downloaders.realdebrid_transfers import (
                    get_rd_downloader,
                    rd_transfers_service,
                )

                # Requirement 1, 2, 3: Select an initialized Real-Debrid downloader specifically
                rd_service: RealDebridDownloader | None = None
                if (
                    hasattr(downloader, "services")
                    and RealDebridDownloader in downloader.services
                ):
                    candidate = downloader.services[RealDebridDownloader]
                    if (
                        isinstance(candidate, RealDebridDownloader)
                        and candidate.initialized
                    ):
                        rd_service = candidate

                if not rd_service:
                    for s in getattr(downloader, "initialized_services", []):
                        if getattr(s, "key", None) == "realdebrid" and getattr(
                            s, "initialized", False
                        ):
                            rd_service = cast(RealDebridDownloader, s)
                            break

                if not rd_service:
                    rd_service = get_rd_downloader()

                if not rd_service or not rd_service.initialized:
                    raise HTTPException(
                        status_code=503,
                        detail="Real-Debrid downloader is not configured or unavailable for uncached submission.",
                    )

                # Requirement 5: Prevent submission when Real-Debrid service is in cooldown or circuit breaker
                cooldowns_attr = "_service_cooldowns"
                cooldowns: Any = getattr(downloader, cooldowns_attr, None)
                if isinstance(cooldowns, dict):
                    cd = cast(datetime | None, cooldowns.get(rd_service.key))
                    now = datetime.now()
                    if cd and cd > now:
                        retry_seconds = float((cd - now).total_seconds())
                        retry_int = int(math.ceil(retry_seconds))
                        headers: dict[str, str] = {"Retry-After": str(retry_int)}
                        raise HTTPException(
                            status_code=503,
                            detail=f"Real-Debrid service is in cooldown (retry after {retry_int}s)",
                            headers=headers,
                        )

                api_inst: Any = getattr(rd_service, "api", None)
                sess_inst: Any = getattr(api_inst, "session", None)
                breakers: Any = getattr(sess_inst, "breakers", None)
                if isinstance(breakers, dict):
                    for breaker in cast(dict[str, Any], breakers).values():
                        chk_fn = getattr(breaker, "check_available", None)
                        if callable(chk_fn):
                            try:
                                chk_fn()
                            except CircuitBreakerOpen as exc:
                                headers: dict[str, str] = {}
                                ra_exc: Any = getattr(exc, "retry_after_seconds", None)
                                if isinstance(ra_exc, (int, float)):
                                    headers["Retry-After"] = str(
                                        int(math.ceil(float(ra_exc)))
                                    )
                                raise HTTPException(
                                    status_code=503,
                                    detail=f"Real-Debrid circuit breaker is OPEN: {exc}",
                                    headers=headers,
                                ) from exc

                fair_fn = getattr(rd_service, "_fair_usage_remaining", None)
                if callable(fair_fn):
                    rem = fair_fn()
                    if isinstance(rem, (int, float)) and rem > 0:
                        raise HTTPException(
                            status_code=429,
                            detail="Real-Debrid rate limit (fair usage) active",
                            headers={"Retry-After": str(int(math.ceil(rem)))},
                        )

                # Submit uncached transfer to Real-Debrid
                submit_res = rd_transfers_service.submit_transfer(
                    magnet_or_infohash=magnet,
                    media_item_id=item.id,
                    rd=rd_service,
                )
                tid = submit_res.transfer_id

                # Requirement 3: Ensure metadata retrieval refers to the same Real-Debrid transfer and provider
                info = getattr(submit_res, "torrent_info", None)
                if not info:
                    try:
                        info = rd_service.get_torrent_info(tid)
                    except CircuitBreakerOpen as exc:
                        headers: dict[str, str] = {}
                        ra_cb: Any = getattr(exc, "retry_after_seconds", None)
                        if isinstance(ra_cb, (int, float)):
                            headers["Retry-After"] = str(int(math.ceil(float(ra_cb))))
                        raise HTTPException(
                            status_code=503,
                            detail=f"Real-Debrid circuit breaker open retrieving torrent info: {exc}",
                            headers=headers,
                        ) from exc
                    except RealDebridTransientError as exc:
                        headers: dict[str, str] = {}
                        ra_tr: Any = getattr(exc, "retry_after_seconds", None)
                        if isinstance(ra_tr, (int, float)):
                            headers["Retry-After"] = str(int(math.ceil(float(ra_tr))))
                        raise HTTPException(
                            status_code=(
                                exc.status_code
                                if exc.status_code in (429, 503)
                                else 503
                            ),
                            detail=f"Real-Debrid transient error retrieving torrent info: {exc}",
                            headers=headers,
                        ) from exc
                    except Exception as exc:
                        raise HTTPException(
                            status_code=500,
                            detail=f"Failed to retrieve torrent info from Real-Debrid for transfer {tid}: {exc}",
                        ) from exc

                # Uncached transfers are handed off to rd_transfers_service / OperationLedger;
                # register the session for explicit abort/action contract clarity while exempting
                # 5-minute TTL expiry cleanup from deleting the active remote transfer.
                session_obj = scraping_session_manager.create_session(
                    item.id,
                    info_hash,
                    media_type=media_type,
                    imdb_id=imdb_id,
                    tmdb_id=tmdb_id,
                    tvdb_id=tvdb_id,
                    downloader_service=rd_service.key,
                    is_queued_uncached=True,
                )
                scraping_session_manager.update_session(
                    session_id=session_obj.id,
                    torrent_id=tid,
                    torrent_info=info,
                    containers=None,
                )
                return StartSessionResponse(
                    message=f"Uncached torrent queued for cloud download (status: {info.status})",
                    session_id=session_obj.id,
                    item_id=item.id,
                    media_type=media_type,
                    tmdb_id=tmdb_id,
                    tvdb_id=tvdb_id,
                    imdb_id=imdb_id,
                    torrent_id=tid,
                    torrent_info=info,
                    containers=None,
                    parsed_files=[],
                    expires_at=session_obj.expires_at.isoformat(),
                )

            raise HTTPException(
                status_code=400,
                detail=error or "Torrent is not cached, please try another stream",
            )

        session_obj = scraping_session_manager.create_session(
            item.id,
            info_hash,
            media_type=media_type,
            imdb_id=imdb_id,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            downloader_service=used_service.key if used_service else None,
        )

        try:
            # Use torrent_id from container if available (from fallback probing)
            if container.torrent_id:
                torrent_id = container.torrent_id
                if container.torrent_info:
                    torrent_info = container.torrent_info
                elif used_service:
                    torrent_info = used_service.get_torrent_info(torrent_id)
                else:
                    torrent_info = downloader.get_torrent_info(torrent_id)
            else:
                if not used_service:
                    raise HTTPException(
                        status_code=500,
                        detail="No available downloader service to resolve torrent",
                    )
                torrent_id = used_service.add_torrent(info_hash)
                torrent_info = used_service.get_torrent_info(torrent_id)

            scraping_session_manager.update_session(
                session_id=session_obj.id,
                torrent_id=torrent_id,
                torrent_info=torrent_info,
                containers=container,
            )
        except DebridInfringingError as e:
            background_tasks.add_task(
                scraping_session_manager.abort_session, session_obj.id
            )
            raise HTTPException(
                status_code=451,
                detail="Torrent resolution was blocked by the provider due to content restrictions.",
            ) from e
        except DebridVpnBlockedError as e:
            background_tasks.add_task(
                scraping_session_manager.abort_session, session_obj.id
            )
            raise HTTPException(
                status_code=403,
                detail="Torrent resolution was rejected by the provider because this server or network is not permitted to use this feature.",
            ) from e
        except DebridPermanentError as e:
            background_tasks.add_task(
                scraping_session_manager.abort_session, session_obj.id
            )
            raise HTTPException(
                status_code=400,
                detail=f"Torrent resolution rejected by provider: {e}",
            ) from e
        except Exception as e:
            background_tasks.add_task(
                scraping_session_manager.abort_session, session_obj.id
            )
            raise HTTPException(status_code=500, detail=str(e))

        parsed_files = list[ParsedFile]()

        if container:
            for file in container.files:
                if file.file_id is None:
                    continue

                try:
                    parsed_data = cast(dict[str, Any], parse_title(file.filename))
                    parsed_files.append(
                        ParsedFile(
                            file_id=file.file_id,
                            filename=file.filename,
                            filesize=file.filesize,
                            download_url=file.download_url,
                            parsed_metadata=parsed_data,
                        )
                    )
                except Exception as e:
                    logger.warning(f"Failed to parse title for {file.filename}: {e}")
                    continue

        return StartSessionResponse(
            message="Started manual scraping session",
            session_id=session_obj.id,
            item_id=item.id,
            media_type=media_type,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            torrent_id=torrent_id,
            torrent_info=torrent_info,
            containers=container,
            parsed_files=parsed_files,
            expires_at=session_obj.expires_at.isoformat(),
        )


@router.post(
    "/session/{session_id}",
    summary="Perform an action on a scraping session",
    operation_id="session_action",
    dependencies=[Depends(require_role("media:request"))],
)
async def session_action(
    background_tasks: BackgroundTasks,
    session_id: Annotated[
        str,
        Path(description="Identifier of the scraping session"),
    ],
    request: Annotated[
        SessionActionRequest,
        Body(description="Session action request"),
    ],
) -> MessageResponse | SelectFilesResponse:
    """
    Perform an action on a scraping session.

    Actions:
    - select_files: Select files from the torrent (requires `files` in body)
    - update_attributes: Apply file attributes to media item (requires `file_data` in body)
    - abort: Cancel the session and clean up
    - complete: Finalize the session
    """
    scraping_session = scraping_session_manager.get_session(session_id)

    if not scraping_session:
        raise HTTPException(status_code=404, detail="Session not found or expired")

    if scraping_session.is_queued_uncached:
        if request.action == "abort":
            if scraping_session.torrent_id:
                from program.services.downloaders.realdebrid_transfers import (
                    rd_transfers_service,
                )

                await asyncio.to_thread(
                    rd_transfers_service.cancel_transfer,
                    str(scraping_session.torrent_id),
                )
            scraping_session_manager.abort_session(session_id)
            return MessageResponse(
                message=f"Cancelled queued transfer session {session_id}"
            )

        raise HTTPException(
            status_code=400,
            detail=(
                "Queued uncached transfers are monitored automatically and do not "
                "accept manual file selection actions."
            ),
        )

    # === SELECT FILES ===
    if request.action == "select_files":
        if not request.files or not request.files.root:
            raise HTTPException(
                status_code=400,
                detail="At least one file must be selected for select_files action",
            )

        if services := di[Program].services:
            downloader = services.downloader
        else:
            raise HTTPException(
                status_code=412, detail="Required services not initialized"
            )

        if not scraping_session.torrent_id:
            scraping_session_manager.abort_session(session_id)
            raise HTTPException(status_code=500, detail="No torrent ID found")

        session_service = scraping_session_manager.get_session_service(
            downloader,
            scraping_session.downloader_service,
        )
        if not session_service:
            raise HTTPException(
                status_code=500,
                detail="Could not resolve downloader service for session",
            )

        requires_numeric_ids = getattr(session_service, "key", None) != "alldebrid"
        file_ids: list[int] = []
        for fid, debrid_file in request.files.root.items():
            if fid.isascii() and fid.isdigit():
                parsed_id = int(fid)
                if debrid_file.file_id is not None and debrid_file.file_id != parsed_id:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Mismatched file ID {debrid_file.file_id} for key {fid!r}",
                    )
                file_ids.append(parsed_id)
            elif requires_numeric_ids or debrid_file.file_id is not None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid file ID key {fid!r} for select_files action",
                )

        if scraping_session.containers and not requires_numeric_ids:
            is_cached = scraping_session.containers.contains_files(
                request.files.root.values()
            )
        elif scraping_session.containers:
            is_cached = scraping_session.containers.contains_file_ids(file_ids)
        else:
            is_cached = False

        download_type: Literal["cached", "uncached"] = (
            "cached" if is_cached else "uncached"
        )

        try:
            session_service.select_files(scraping_session.torrent_id, file_ids)
            scraping_session.selected_files = request.files.model_dump()
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

        return SelectFilesResponse(
            message=f"Selected files for {scraping_session.item_id}",
            download_type=download_type,
        )

    # === UPDATE ATTRIBUTES ===
    if request.action == "update_attributes":
        if not request.file_data:
            raise HTTPException(
                status_code=400,
                detail="file_data required for update_attributes action",
            )

        if not scraping_session.item_id:
            scraping_session_manager.abort_session(session_id)
            raise HTTPException(status_code=500, detail="No item ID found")

        data = request.file_data

        if services := di[Program].services:
            downloader = services.downloader
        else:
            raise HTTPException(
                status_code=500, detail="Downloader service not available"
            )

        with db_session() as session:
            item = resolve_media_item(
                session=session,
                tmdb_id=scraping_session.tmdb_id,
                tvdb_id=scraping_session.tvdb_id,
                imdb_id=scraping_session.imdb_id,
                media_type=cast(
                    Literal["movie", "tv"] | None, scraping_session.media_type
                ),
            )

            if not item:
                raise HTTPException(status_code=404, detail="Item not found")

            # Ensure attached to session
            item = session.merge(item)

            # Extract selected file IDs, filenames, overrides, and active seasons from payload
            file_ids = list[int]()
            selected_filenames = set[str]()
            idless_filenames = set[str]()
            file_overrides: dict[tuple[int | None, str], list[tuple[int, int]]] = {}
            active_seasons = set[int]()

            if isinstance(data, DebridFile):
                if data.file_id is not None:
                    file_ids.append(data.file_id)
                elif data.filename:
                    idless_filenames.add(data.filename)
                if data.filename:
                    selected_filenames.add(data.filename)
            else:
                # Extract file IDs, overrides, and Season numbers
                root_data = data.root
                for season_num, episodes in root_data.items():
                    active_seasons.add(season_num)
                    for episode_num, ep_data in episodes.items():
                        if ep_data.file_id is not None:
                            file_ids.append(ep_data.file_id)
                        elif ep_data.filename:
                            idless_filenames.add(ep_data.filename)
                        if ep_data.filename:
                            selected_filenames.add(ep_data.filename)
                            key = (ep_data.file_id, ep_data.filename)
                            file_overrides.setdefault(key, []).append(
                                (season_num, episode_num)
                            )

            # Construct synthetic Stream object for the downloader
            # We use RTN to parse the release title to satisfy Stream requirements
            assert scraping_session.torrent_info
            parsed_data = parse(scraping_session.torrent_info.name)
            assert scraping_session.magnet
            torrent = Torrent(
                raw_title=scraping_session.torrent_info.name,
                infohash=extract_infohash(scraping_session.magnet)
                or scraping_session.magnet,
                data=parsed_data,
                rank=0,
                lev_ratio=1.0,
            )
            stream = ItemStream(torrent)

            session_service = scraping_session_manager.get_session_service(
                downloader,
                scraping_session.downloader_service,
            )

            if not session_service:
                raise HTTPException(
                    status_code=500,
                    detail="Could not resolve downloader service for session",
                )

            # Start Manual Download via Downloader Service
            # This handles validation, downloading, and attribute updates in one go
            try:
                success = downloader.start_manual_download(
                    item=item,
                    stream=stream,
                    service=session_service,  # Use service selected in session
                    file_ids=file_ids,
                    selected_filenames=selected_filenames,
                    file_overrides=file_overrides or None,
                    idless_filenames=idless_filenames,
                )
            except ValueError as err:
                raise HTTPException(status_code=400, detail=str(err)) from err

            if not success:
                logger.error(f"Manual download failed for {item.log_string}")
                raise HTTPException(
                    status_code=500, detail="Failed to start manual download"
                )

            # Update Season States (Pause unselected / Unpause selected)
            if isinstance(item, Show) and active_seasons:
                logger.info(
                    f"Updating season states for {item.log_string}. Active seasons: {active_seasons}"
                )

                for season in item.seasons:
                    if season.number in active_seasons:
                        if season.last_state == States.Paused:
                            restore_state_after_pause(season)
                        # Ensure episodes are also unpaused
                        for episode in season.episodes:
                            if episode.last_state == States.Paused:
                                restore_state_after_pause(episode)
                    else:
                        if season.last_state not in (
                            States.Paused,
                            States.Failed,
                            States.Completed,
                            States.Unreleased,
                        ):
                            save_state_before_pause(season)
                        # Ensure episodes are also paused
                        for episode in season.episodes:
                            if episode.last_state not in (
                                States.Paused,
                                States.Failed,
                                States.Completed,
                                States.Unreleased,
                            ):
                                save_state_before_pause(episode)

            session.commit()

            # Emit event as if Downloader just finished, to trigger Symlinker/Filesystem
            di[Program].em.add_event(Event("Downloader", item.id))

            return MessageResponse(message=f"Updated given data to {item.log_string}")

    # === ABORT ===
    if request.action == "abort":
        background_tasks.add_task(scraping_session_manager.abort_session, session_id)
        return MessageResponse(message=f"Aborted session {session_id}")

    # === COMPLETE ===
    if request.action == "complete":
        if not all([scraping_session.torrent_id, scraping_session.selected_files]):
            raise HTTPException(status_code=400, detail="Session is incomplete")
        scraping_session_manager.complete_session(session_id)
        return MessageResponse(message=f"Completed session {session_id}")

    raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")


class ParseTorrentTitleResponse(BaseModel):
    message: str
    data: list[dict[str, Any]]


class AutoScrapeRequest(BaseModel):
    media_type: Literal["movie", "tv"]
    item_id: int | None = None
    tmdb_id: str | None = None
    tvdb_id: str | None = None
    imdb_id: str | None = None
    ranking_overrides: dict[str, list[str]] | None = None
    season_numbers: list[int] | None = (
        None  # If provided for TV, scrape specific seasons
    )
    episode_numbers: dict[int, list[int]] | None = (
        None  # If provided for TV, scrape specific episodes by season
    )
    min_filesize_override: int | None = None
    max_filesize_override: int | None = None


def _normalize_episode_numbers(
    episode_numbers: dict[int, list[int]] | None,
) -> dict[int, set[int]]:
    if not episode_numbers:
        return {}

    normalized: dict[int, set[int]] = {}
    for season_number, numbers in episode_numbers.items():
        if season_number <= 0:
            continue

        cleaned = {episode_number for episode_number in numbers if episode_number > 0}
        if cleaned:
            normalized[season_number] = cleaned

    return normalized


def _requested_season_numbers(request: AutoScrapeRequest) -> set[int]:
    season_numbers = {
        season_number
        for season_number in (request.season_numbers or [])
        if season_number > 0
    }
    return season_numbers | set(_normalize_episode_numbers(request.episode_numbers))


def _matching_targeted_episodes(
    season: Season,
    episode_numbers_by_season: dict[int, set[int]],
) -> list[Episode] | None:
    requested_episode_numbers = episode_numbers_by_season.get(season.number)
    if requested_episode_numbers is None:
        return None

    return [
        episode
        for episode in season.episodes
        if episode.number in requested_episode_numbers
    ]


class StatelessSelectFilesRequest(BaseModel):
    magnet: str
    items: Container
    item_id: int | None = None
    tmdb_id: str | None = None
    tvdb_id: str | None = None
    imdb_id: str | None = None
    media_type: Literal["movie", "tv"] | None = None


@router.post(
    "/auto",
    summary="Trigger auto scraping for an item or specific seasons",
    operation_id="auto_scrape",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("media:request"))],
)
async def auto_scrape(
    request: Annotated[AutoScrapeRequest, Body(description="Auto scrape request")],
) -> MessageResponse:
    """Trigger auto scraping. For TV shows, optionally provide season_numbers to scrape specific seasons."""

    with db_session() as session:
        item = resolve_media_item(
            session,
            request.item_id,
            request.tmdb_id,
            request.tvdb_id,
            request.imdb_id,
            request.media_type,
        )

        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        # Only inject RTN overrides when the client sent ranking_overrides.
        # Empty overrides leave pack selection to get_effective_rtn_model(item).
        rtn_settings_override_model = get_ranking_overrides(
            request.ranking_overrides,
            for_anime=item_uses_anime_ranking(item),
        )
        overrides: dict[str, Any] = (
            rtn_settings_override_model.model_dump()
            if rtn_settings_override_model
            else {}
        )
        if request.min_filesize_override is not None:
            overrides["min_filesize"] = request.min_filesize_override
        if request.max_filesize_override is not None:
            overrides["max_filesize"] = request.max_filesize_override

        requested_season_numbers = _requested_season_numbers(request)
        episode_numbers_by_season = _normalize_episode_numbers(request.episode_numbers)

        if request.media_type != "tv" and (
            request.season_numbers or request.episode_numbers
        ):
            raise HTTPException(
                status_code=400,
                detail="Season and episode selection is only supported for TV shows",
            )

        # If season or episode numbers are provided for TV, scrape only that selection.
        if requested_season_numbers and request.media_type == "tv":
            if not isinstance(item, Show):
                raise HTTPException(status_code=400, detail="Item is not a TV show")

            # Re-query with eager loading to ensure seasons and episodes are available
            from sqlalchemy import select
            from sqlalchemy.orm import selectinload

            item = session.execute(
                select(Show)
                .options(selectinload(Show.seasons).selectinload(Season.episodes))
                .where(Show.id == item.id)
            ).scalar_one()

            seasons_to_scrape: list[Season] = []
            seasons_to_pause: list[Season] = []

            # Check if any requested seasons are missing from DB
            available_season_numbers = [s.number for s in item.seasons]
            missing_seasons = [
                n for n in requested_season_numbers if n not in available_season_numbers
            ]

            if missing_seasons:
                logger.info(
                    f"Requested seasons {missing_seasons} missing for {item.log_string}. Triggering on-demand sync."
                )

                # Attempt to acquire lock to prevent double-indexing
                if not await ItemLock.acquire(item.id, timeout=1):
                    logger.info(
                        f"Sync already in progress for {item.log_string}. Returning 202."
                    )
                    return MessageResponse(
                        message=f"Sync already in progress for {item.log_string}. Please retry in a few moments."
                    )

                try:
                    # Use the TVDB indexer directly to update the show metadata
                    # This calls the TVDB API, updates the Show in-place, and adds new seasons
                    from program.program import riven

                    assert riven.services and riven.services.indexer
                    tvdb_indexer = riven.services.indexer.tvdb_indexer

                    # Track existing seasons and detach item before worker thread mutation
                    existing_season_numbers_before = {s.number for s in item.seasons}
                    for s_obj in item.seasons:
                        _ = list(s_obj.episodes)
                    try:
                        session.expunge(item)
                    except InvalidRequestError:
                        pass

                    success = await asyncio.to_thread(
                        tvdb_indexer._update_show_metadata,  # type: ignore[reportPrivateUsage]
                        item,
                    )

                    if success:
                        # Add newly discovered transient seasons/episodes before merging scalar changes
                        with session.no_autoflush:
                            for season_obj in item.seasons:
                                if (
                                    season_obj.number
                                    not in existing_season_numbers_before
                                ):
                                    session.add(season_obj)
                                    for ep in season_obj.episodes:
                                        session.add(ep)
                            session.merge(item)

                        session.commit()
                        logger.info(f"On-demand sync completed for {item.log_string}")

                        # Re-query the item to pick up committed data
                        item = session.execute(
                            select(Show)
                            .options(
                                selectinload(Show.seasons).selectinload(Season.episodes)
                            )
                            .where(Show.id == item.id)
                        ).scalar_one()
                    else:
                        logger.warning(
                            f"TVDB metadata update returned failure for {item.log_string}"
                        )

                except TimeoutError:
                    logger.warning(f"Metadata sync timed out for {item.log_string}")
                    raise HTTPException(
                        status_code=504, detail="Metadata sync timed out"
                    )
                except Exception as e:
                    logger.exception(f"Metadata sync failed for {item.log_string}: {e}")
                    raise HTTPException(
                        status_code=503,
                        detail="Failed to sync metadata from TVDB. Please try again later.",
                    )
                finally:
                    ItemLock.release(item.id)

            for season in item.seasons:
                if season.number in requested_season_numbers:
                    seasons_to_scrape.append(season)
                else:
                    seasons_to_pause.append(season)

            if not seasons_to_scrape:
                logger.warning("No matching seasons found in DB for requested numbers")
                raise HTTPException(status_code=404, detail="No matching seasons found")

            # 1. Update states first (Unpause/reset selected, Pause unselected)
            for season in seasons_to_scrape:
                if season.last_state == States.Paused:
                    logger.info(f"Unpausing season {season.number}")
                    season.last_state = States.Unknown
                    session.merge(season)
                elif season.last_state == States.Failed:
                    logger.info(f"Resetting failed season {season.number}")
                    season.failed_attempts = 0
                    season.last_state = States.Unknown
                    session.merge(season)

                targeted_episodes = _matching_targeted_episodes(
                    season, episode_numbers_by_season
                )
                targeted_episode_numbers = (
                    {episode.number for episode in targeted_episodes}
                    if targeted_episodes is not None
                    else None
                )

                if targeted_episodes is not None and not targeted_episodes:
                    logger.warning(
                        f"No matching episodes found in season {season.number} for requested numbers"
                    )
                    raise HTTPException(
                        status_code=404, detail="No matching episodes found"
                    )

                # Unpause or reset the selected episodes. For whole-season requests, every episode
                # in the selected season remains eligible.
                for episode in season.episodes:
                    if (
                        targeted_episode_numbers is None
                        or episode.number in targeted_episode_numbers
                    ):
                        if episode.last_state == States.Paused:
                            restore_state_after_pause(episode)
                            session.merge(episode)
                        elif episode.last_state == States.Failed:
                            logger.info(f"Resetting failed episode {episode.number}")
                            episode.failed_attempts = 0
                            episode.last_state = States.Unknown
                            session.merge(episode)
                    elif episode.state not in (
                        States.Downloaded,
                        States.Symlinked,
                        States.Completed,
                        States.PartiallyCompleted,
                        States.Paused,
                    ):
                        save_state_before_pause(episode)
                        session.merge(episode)

            for season in seasons_to_pause:
                if season.state not in (
                    States.Downloaded,
                    States.Symlinked,
                    States.Completed,
                    States.PartiallyCompleted,
                    States.Paused,
                ):
                    save_state_before_pause(season)
                    session.merge(season)

                for episode in season.episodes:
                    if episode.state not in (
                        States.Downloaded,
                        States.Symlinked,
                        States.Completed,
                        States.PartiallyCompleted,
                        States.Paused,
                    ):
                        save_state_before_pause(episode)
                        session.merge(episode)

            # Commit state changes so Event Manager sees them
            session.commit()

            # 2. Dispatch events
            dispatched_seasons = 0
            dispatched_episodes = 0

            for season in seasons_to_scrape:
                targeted_episodes = _matching_targeted_episodes(
                    season, episode_numbers_by_season
                )

                if targeted_episodes is None:
                    # Dispatch for Season (Packs)
                    di[Program].em.add_event(
                        Event(
                            "API",
                            season.id,
                            overrides=overrides,
                        )
                    )
                    dispatched_seasons += 1
                    episodes_to_dispatch = season.episodes
                else:
                    episodes_to_dispatch = targeted_episodes

                # Dispatch for Episodes (Individual files)
                for episode in episodes_to_dispatch:
                    di[Program].em.add_event(
                        Event("API", episode.id, overrides=overrides)
                    )
                    dispatched_episodes += 1

            if episode_numbers_by_season:
                return MessageResponse(
                    message=f"Started scrape for {dispatched_episodes} episodes across {len(seasons_to_scrape)} seasons of {item.log_string} (paused {len(seasons_to_pause)} others)"
                )

            return MessageResponse(
                message=f"Started scrape for {dispatched_seasons} seasons of {item.log_string} (paused {len(seasons_to_pause)} others)"
            )

        if request.media_type == "tv" and (
            request.season_numbers or request.episode_numbers
        ):
            raise HTTPException(
                status_code=400, detail="No valid season or episode numbers provided"
            )

        # Scrape entire item
        di[Program].em.add_event(
            Event(
                "API",
                item.id,
                overrides=overrides,
            )
        )
        return MessageResponse(message=f"Started auto scrape for {item.log_string}")


@router.post(
    "/parse",
    summary="Parse an array of torrent titles",
    operation_id="parse_torrent_titles",
    response_model=ParseTorrentTitleResponse,
)
async def parse_torrent_titles(
    titles: Annotated[
        list[str],
        Body(description="List of torrent titles to parse"),
    ],
) -> ParseTorrentTitleResponse:
    parsed_titles = list[dict[str, Any]]()

    if titles:
        for title in titles:
            parsed_titles.append(
                {
                    "raw_title": title,
                    **parse_title(title),
                }
            )

        if parsed_titles:
            return ParseTorrentTitleResponse(
                message="Parsed torrent titles",
                data=parsed_titles,
            )

        return ParseTorrentTitleResponse(message="No titles could be parsed", data=[])
    else:
        return ParseTorrentTitleResponse(message="No titles provided", data=[])


@router.post(
    "/overseerr/requests",
    summary="Fetch Overseerr Requests",
    operation_id="fetch_overseerr_requests",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("media:request"))],
)
async def overseerr_requests(
    filter: Annotated[
        Literal[
            "all",
            "approved",
            "available",
            "pending",
            "processing",
            "unavailable",
            "failed",
            "deleted",
            "completed",
        ]
        | None,
        Query(description="Filter for Overseerr requests"),
    ] = None,
    take: Annotated[
        int,
        Query(description="Number of requests to fetch"),
    ] = 100000,
) -> MessageResponse:
    """Get all overseerr requests and make sure they exist in the database"""

    from kink import di

    from program.db.db_functions import item_exists_by_any_id

    if services := di[Program].services:
        if not services.overseerr.enabled:
            raise HTTPException(
                status_code=412,
                detail="Overseerr service not enabled",
            )

        overseerr_api = services.overseerr.api
    else:
        raise HTTPException(
            status_code=412,
            detail="Overseerr service not initialized",
        )

    overseerr_media_requests = overseerr_api.get_media_requests(
        "overseerr",
        filter,
        take,
    )

    if not overseerr_media_requests:
        return MessageResponse(message="No new overseerr requests to process")

    with db_session() as session:
        overseerr_items = [
            item
            for item in overseerr_media_requests
            if not item_exists_by_any_id(
                tvdb_id=item.tvdb_id,
                tmdb_id=item.tmdb_id,
                session=session,
            )
        ]

        logger.info(f"Found {len(overseerr_items)} new overseerr requests")

        if overseerr_items:
            # Persist first, then enqueue
            persisted_items = list[MediaItem]()

            for item in overseerr_items:
                persisted = session.merge(item)
                persisted_items.append(persisted)

            session.commit()

            from program.services.content.overseerr import Overseerr

            for persisted in persisted_items:
                di[Program].em.add_item(persisted, service=Overseerr.__class__.__name__)

            return MessageResponse(
                message=f"Submitted {len(overseerr_items)} overseerr requests to the queue"
            )

    return MessageResponse(message="No new overseerr requests to process")
