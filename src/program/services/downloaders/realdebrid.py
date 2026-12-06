from __future__ import annotations

import time

# Trigger release-please re-evaluation
from datetime import datetime
from enum import IntEnum
from typing import Any, Literal, Self, cast

from loguru import logger
from pydantic import BaseModel, ConfigDict
from requests import exceptions

from program.media.item import ProcessedItemType
from program.services.downloaders.models import (
    VALID_VIDEO_EXTENSIONS,
    DebridFile,
    InvalidDebridFileException,
    TorrentContainer,
    TorrentFile,
    TorrentInfo,
    UnrestrictedLink,
    UserInfo,
)
from program.services.streaming.exceptions.debrid_service_exception import (
    DebridServiceFairUsageLimitException,
    DebridServiceLinkUnavailable,
)
from program.settings import settings_manager
from program.utils.request import (
    CircuitBreakerOpen,
    SmartResponse,
    SmartSession,
    TokenBucket,
)

from .shared import (
    DebridInfringingError,
    DownloaderBase,
    TorrentDeadOrCorruptError,
    premium_days_left,
)


class RealDebridErrorCode(IntEnum):
    INTERNAL_ERROR = -1
    MISSING_PARAMETER = 1
    BAD_PARAMETER_VALUE = 2
    UNKNOWN_METHOD = 3
    METHOD_NOT_ALLOWED = 4
    SLOW_DOWN = 5
    RESOURCE_UNREACHABLE = 6
    RESOURCE_NOT_FOUND = 7
    BAD_TOKEN = 8
    PERMISSION_DENIED = 9
    TWO_FACTOR_AUTH_REQUIRED = 10
    TWO_FACTOR_AUTH_PENDING = 11
    INVALID_LOGIN = 12
    INVALID_PASSWORD = 13
    ACCOUNT_LOCKED = 14
    ACCOUNT_NOT_ACTIVATED = 15
    UNSUPPORTED_HOSTER = 16
    HOSTER_IN_MAINTENANCE = 17
    HOSTER_LIMIT_REACHED = 18
    HOSTER_TEMPORARY_UNAVAILABLE = 19
    HOSTER_NOT_AVAILABLE_FOR_FREE_USERS = 20
    TOO_MANY_ACTIVE_DOWNLOADS = 21
    IP_ADDRESS_NOT_ALLOWED = 22
    TRAFFIC_EXHAUSTED = 23
    FILE_UNAVAILABLE = 24
    SERVICE_UNAVAILABLE = 25
    UPLOAD_TOO_BIG = 26
    UPLOAD_ERROR = 27
    FILE_NOT_ALLOWED = 28
    TORRENT_TOO_BIG = 29
    TORRENT_FILE_INVALID = 30
    ACTION_ALREADY_DONE = 31
    IMAGE_RESOLUTION_ERROR = 32
    TORRENT_ALREADY_ACTIVE = 33
    TOO_MANY_REQUESTS = 34
    INFRINGING_FILE = 35
    FAIR_USAGE_LIMIT = 36
    DISABLED_ENDPOINT = 37


# Permanent link death → DebridServiceLinkUnavailable → VFS dead-link re-scrape.
_PERMANENT_LINK_UNAVAILABLE_CODES: frozenset[RealDebridErrorCode] = frozenset(
    {
        RealDebridErrorCode.RESOURCE_NOT_FOUND,
        RealDebridErrorCode.UNSUPPORTED_HOSTER,
        RealDebridErrorCode.FILE_UNAVAILABLE,
        RealDebridErrorCode.TORRENT_FILE_INVALID,
        RealDebridErrorCode.INFRINGING_FILE,
        RealDebridErrorCode.FILE_NOT_ALLOWED,
    }
)

# Provider/hoster blips — fail open without blacklisting or removing VFS nodes.
_TRANSIENT_UNRESTRICT_CODES: frozenset[RealDebridErrorCode] = frozenset(
    {
        RealDebridErrorCode.RESOURCE_UNREACHABLE,
        RealDebridErrorCode.HOSTER_IN_MAINTENANCE,
        RealDebridErrorCode.HOSTER_LIMIT_REACHED,
        RealDebridErrorCode.HOSTER_TEMPORARY_UNAVAILABLE,
        RealDebridErrorCode.TOO_MANY_ACTIVE_DOWNLOADS,
        RealDebridErrorCode.TRAFFIC_EXHAUSTED,
        RealDebridErrorCode.SERVICE_UNAVAILABLE,
        RealDebridErrorCode.TOO_MANY_REQUESTS,
    }
)


class RealDebridErrorResponse(BaseModel):
    error: str
    error_code: RealDebridErrorCode


class RealDebridUserInfoResponse(BaseModel):
    id: int
    username: str
    email: str
    premium: int
    expiration: str
    points: int


class RealDebridDownload(BaseModel):
    id: str
    filename: str
    mimeType: str
    filesize: int
    link: str
    host: str
    chunks: int
    download: str
    generated: str


class RealDebridFile(BaseModel):
    id: int
    path: str
    bytes: int
    selected: Literal[0, 1]


class RealDebridTorrentInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    filename: str
    original_filename: str = ""
    hash: str = ""
    bytes: int = 0
    progress: float = 0.0
    status: str = ""
    added: str = ""
    ended: str | None = None
    speed: int | None = None
    seeders: int | None = None
    files: list[RealDebridFile] = []
    links: list[str] = []


class RealDebridError(Exception):
    """Base exception for Real-Debrid related errors."""


class RealDebridTransientError(RealDebridError):
    """Provider-side 429/5xx — cooldown/retry, do not blacklist streams."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        retry_after_seconds: float = 60.0,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


class RealDebridCircuitBreakerOpenError(RealDebridError):
    """Raised when Real-Debrid circuit breaker is OPEN and requests are fail-fast."""

    def __init__(self, *, retry_after_seconds: float | None = None):
        msg = "Real-Debrid circuit breaker is OPEN"

        if retry_after_seconds is not None:
            msg += f"; retry after approximately {retry_after_seconds:.1f}s"

        super().__init__(msg)
        self.retry_after_seconds = retry_after_seconds


class RealDebridAPI:
    """
    Minimal Real-Debrid API client using SmartSession for retries, rate limits, and circuit breaker.
    """

    BASE_URL = "https://api.real-debrid.com/rest/1.0"

    def __init__(self, api_key: str, proxy_url: str | None = None) -> None:
        """
        Args:
            api_key: Real-Debrid API key.
            proxy_url: Optional proxy URL used for both HTTP and HTTPS.
        """
        self.api_key = api_key
        self.proxy_url = proxy_url

        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None

        self.session = SmartSession(
            base_url=self.BASE_URL,
            rate_limits={
                # 250 req/min ~= 4.17 rps with capacity 250 (interactive/VFS/user session)
                "api.real-debrid.com": {
                    "rate": 250 / 60,
                    "capacity": 250,
                },
            },
            proxies=proxies,
            retries=2,
            backoff_factor=0.5,
        )
        self.session.headers.update({"Authorization": f"Bearer {api_key}"})

        # Isolated, burst-bounded session for high-volume torrent probing/selection.
        # Shares the single 250 req/min account quota from self.session while
        # reserving 25 burst tokens for interactive playback unrestrict_link() calls,
        # and maintains an independent circuit breaker.
        shared_account_limiter = self.session.limiters["api.real-debrid.com"]
        self.torrent_session = SmartSession(
            base_url=self.BASE_URL,
            rate_limits={
                "api.real-debrid.com": {
                    "rate": 2.5,
                    "capacity": 5,
                },
            },
            proxies=proxies,
            retries=3,
            backoff_factor=1.0,
            pace_retries=True,
        )
        self.torrent_session.limiters["api.real-debrid.com"] = TokenBucket(
            rate=2.5,
            capacity=5,
            name="api.real-debrid.com:torrent",
            parent=shared_account_limiter,
            parent_min_reserve=25.0,
        )
        self.torrent_session.headers.update({"Authorization": f"Bearer {api_key}"})

    def close(self) -> None:
        """Close underlying Real-Debrid HTTP sessions cleanly."""
        self.session.close()
        self.torrent_session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()


class RealDebridDownloader(DownloaderBase):
    """
    Real-Debrid downloader with lean exception handling.

    Notes on failure & breaker behaviour:
    - Network/transport failures are retried by SmartSession, then counted against the per-domain
      CircuitBreaker; once OPEN, SmartSession raises CircuitBreakerOpen before the request.
    - HTTP status codes are not exceptions; we check response.ok and map to messages via _handle_error(...).
    """

    def __init__(self) -> None:
        self.key = "realdebrid"
        self.settings = settings_manager.settings.downloaders.real_debrid
        self.api: RealDebridAPI | None = None
        self.initialized = self.validate()

    def close(self) -> None:
        """Close the active Real-Debrid API client sessions if initialized."""
        if self.api is not None:
            close_fn = getattr(self.api, "close", None)
            if callable(close_fn):
                close_fn()
            else:
                sess = getattr(self.api, "session", None)
                if sess is not None and callable(getattr(sess, "close", None)):
                    sess.close()
            self.api = None

    def validate(self) -> bool:
        """
        Validate settings and current premium status.

        Returns:
            True if ready, else False.
        """
        if not self._validate_settings():
            self.close()
            return False

        self.close()
        proxy_url = self.PROXY_URL or None
        self.api = RealDebridAPI(api_key=self.settings.api_key, proxy_url=proxy_url)

        if not self._validate_premium():
            self.close()
            return False

        return True

    def _torrent_session(self) -> SmartSession:
        """Return the dedicated burst-bounded torrent session when available."""
        assert self.api
        torrent_session = getattr(self.api, "torrent_session", None)
        if isinstance(torrent_session, SmartSession):
            return torrent_session
        return self.api.session

    def _validate_settings(self) -> bool:
        """
        Returns:
            True when enabled and API key present; otherwise False.
        """

        if not self.settings.enabled:
            return False

        if not self.settings.api_key:
            logger.warning("Real-Debrid API key is not set")
            return False

        return True

    def _validate_premium(self) -> bool:
        """
        Returns:
            True if premium membership is active; otherwise False.
        """

        user_info = self.get_user_info()

        if not user_info:
            logger.error("Failed to retrieve Real-Debrid user info")
            return False

        if user_info.premium_status != "premium":
            logger.error("Premium membership required")
            return False

        if user_info.premium_expires_at:
            logger.info(premium_days_left(user_info.premium_expires_at))

        return True

    def get_instant_availability(
        self,
        infohash: str,
        item_type: ProcessedItemType,
    ) -> TorrentContainer | None:
        """
        Attempt a quick availability check by adding the torrent, selecting video files (if required),
        and returning a TorrentContainer when the status is 'downloaded'.
        """

        container: TorrentContainer | None = None
        torrent_id: str | None = None

        try:
            torrent_id = self.add_torrent(infohash)
            container, reason, info = self._process_torrent(
                torrent_id, infohash, item_type
            )

            if container is None and reason:
                # Failed validation - delete the torrent

                logger.debug(f"Availability check failed [{infohash}]: {reason}")

                if torrent_id:
                    try:
                        self.delete_torrent(torrent_id)
                    except Exception as e:
                        logger.debug(
                            f"Failed to delete failed torrent {torrent_id}: {e}"
                        )

                return None

            # Success - cache torrent_id AND info in container to avoid re-adding/re-fetching during download
            # This eliminates 2 API calls per stream (add_torrent + get_torrent_info in download phase)
            if container:
                container.torrent_id = torrent_id
                container.torrent_info = info

            return container

        except CircuitBreakerOpen:
            # Don't swallow the breaker; upstream orchestration decides backoff policy.
            logger.debug(f"Circuit breaker OPEN for Real-Debrid; skipping {infohash}")

            # Clean up on circuit breaker
            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            raise
        except RealDebridTransientError as e:
            # 429/5xx must not become "not cached" → blacklist. Surface as CB so
            # Downloader sets a service cooldown and retries the same streams.
            logger.warning(
                f"Availability check transient failure [{infohash}]: {e}; "
                "raising circuit breaker for cooldown (stream not blacklisted)"
            )

            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            raise CircuitBreakerOpen(
                "api.real-debrid.com",
                retry_after_seconds=e.retry_after_seconds,
            ) from e
        except (DebridInfringingError, TorrentDeadOrCorruptError):
            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            raise
        except RealDebridError as e:
            # add_torrent/select_files/delete_torrent surface HTTP error context via _handle_error
            logger.warning(f"Availability check failed [{infohash}]: {e}")

            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            return None
        except InvalidDebridFileException as e:
            logger.debug(
                f"Availability check failed [{infohash}]: Invalid debrid file(s) - {e}"
            )

            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            return None
        except exceptions.ReadTimeout as e:
            logger.debug(f"Availability check failed [{infohash}]: Timeout - {e}")

            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            return None
        except Exception as e:
            logger.error(
                f"Availability check failed [{infohash}]: Unexpected error - {e}"
            )

            if torrent_id:
                try:
                    self.delete_torrent(torrent_id)
                except Exception:
                    pass

            return None

    def _process_torrent(
        self,
        torrent_id: str,
        infohash: str,
        item_type: ProcessedItemType,
    ) -> tuple[TorrentContainer | None, str | None, TorrentInfo | None]:
        """
        Process a single torrent and return (container, reason, info).

        Returns:
            (TorrentContainer or None, human-readable reason string if None, TorrentInfo or None)
        """

        info = self.get_torrent_info(torrent_id)

        if not info:
            return None, "no torrent info returned by Real-Debrid", None

        if not info.files:
            return None, "no files present in the torrent", None

        if info.status == "waiting_files_selection":
            video_exts = tuple(ext.lower() for ext in VALID_VIDEO_EXTENSIONS)
            video_ids = list[int](
                [
                    file_id
                    for file_id, meta in info.files.items()
                    if meta.filename.lower().endswith(video_exts)
                ]
            )

            if not video_ids:
                return None, "no video files found to select", None

            # Select only video files
            self.select_files(torrent_id, video_ids)

            # Refresh info - REQUIRED to verify torrent is actually downloaded after selection
            # Real-Debrid may still be processing, so we need to check the actual status
            info = self.get_torrent_info(torrent_id)

            if not info:
                return None, "failed to refresh torrent info after selection", None

        if info.status == "downloaded":
            files = list[DebridFile]()

            for file_id, meta in info.files.items():
                if meta.selected != 1:
                    continue

                try:
                    df = DebridFile.create(
                        path=meta.path,
                        filename=meta.filename,
                        filesize_bytes=meta.bytes,
                        filetype=item_type,
                        file_id=file_id,
                    )

                    # Download URL is already available from get_torrent_info()
                    if (
                        download_url := meta.download_url
                    ):  # Empty string is falsy, so this works
                        df.download_url = download_url
                        logger.debug(
                            f"Using correlated download URL for {meta.filename}"
                        )
                    else:
                        logger.warning(f"No download URL available for {meta.filename}")

                    files.append(df)
                except InvalidDebridFileException as e:
                    # noisy per-file details kept at debug
                    logger.debug(f"{infohash}: {e}")

            if not files:
                return None, "no valid files after validation", None

            # Return container WITH the TorrentInfo to avoid re-fetching in download phase
            return TorrentContainer(infohash=infohash, files=files), None, info

        if info.status in ("downloading", "queued", "compressing", "uploading"):
            return None, f"Not instantly available (status={info.status})", None

        # Confirmed corrupted / dead torrent states:
        if info.status in (
            "magnet_error",
            "virus",
            "dead",
        ):
            raise TorrentDeadOrCorruptError(
                f"Invalid on Real-Debrid (status={info.status})"
            )

        # Generic transfer / provider error is non-permanent:
        if info.status == "error":
            return None, f"Real-Debrid transfer error (status={info.status})", None

        return None, f"unsupported torrent status: {info.status}", None

    def add_torrent(self, infohash: str) -> str:
        """
        Add a torrent by infohash.

        Returns:
            Real-Debrid torrent id.

        Raises:
            CircuitBreakerOpen: If the per-domain breaker is OPEN.
            DebridInfringingError: If the content is blocked/infringing.
            TorrentDeadOrCorruptError: If the torrent file or magnet is invalid.
            RealDebridError: If the API returns a failing status.
        """

        assert self.api

        if infohash.lower().startswith("magnet:"):
            magnet = infohash
        else:
            clean_hash = infohash.strip().lower()
            magnet = f"magnet:?xt=urn:btih:{clean_hash}"

        response = self._torrent_session().post(
            "torrents/addMagnet", data={"magnet": magnet}
        )
        self._maybe_backoff(response)

        if not response.ok:
            if response.status_code == 451 or self._response_has_error_code(
                response, RealDebridErrorCode.INFRINGING_FILE
            ):
                raise DebridInfringingError(self._handle_error(response))
            if self._response_has_error_code(
                response, RealDebridErrorCode.TORRENT_FILE_INVALID
            ):
                raise TorrentDeadOrCorruptError(self._handle_error(response))
            raise RealDebridError(self._handle_error(response))

        class RealDebridAddMagnetResponse(BaseModel):
            id: str

        tid = RealDebridAddMagnetResponse.model_validate(response.json()).id

        if not tid:
            raise RealDebridError("No torrent ID returned by Real-Debrid.")

        return tid

    def select_files(
        self,
        torrent_id: int | str,
        file_ids: list[int] | None = None,
    ) -> None:
        """
        Select files within a torrent. If ids is None/empty, selects all files.
        """

        assert self.api

        selection = ",".join(str(x) for x in file_ids) if file_ids else "all"
        response = self._torrent_session().post(
            f"torrents/selectFiles/{torrent_id}",
            data={"files": selection},
        )
        self._maybe_backoff(response)

        if not response.ok:
            raise RealDebridError(self._handle_error(response))

    def get_torrent_info(self, torrent_id: int | str) -> TorrentInfo:
        """
        Retrieve torrent information and normalize into TorrentInfo.
        """

        assert self.api

        response = self._torrent_session().get(f"torrents/info/{torrent_id}")
        self._maybe_backoff(response)

        if not response.ok:
            logger.debug(
                f"Failed to get torrent info for {torrent_id}: {self._handle_error(response)}"
            )
            raise RealDebridError(self._handle_error(response))

        torrent_info = RealDebridTorrentInfo.model_validate(response.json())

        # Build initial files dict
        files = {
            file.id: TorrentFile(
                id=file.id,
                path=file.path,  # we're gonna need this to weed out the junk files
                bytes=file.bytes,
                selected=file.selected,
                download_url="",  # Will be populated by correlation, empty string instead of None
            )
            for file in torrent_info.files
        }

        # Correlate files to torrent links if torrent is downloaded
        links = torrent_info.links

        if torrent_info.status == "downloaded" and links:
            try:
                # Get selected files in order (these correspond to links by index)
                selected_files = [
                    (file.id, file) for file in torrent_info.files if file.selected == 1
                ]

                logger.debug(
                    f"Correlating {len(selected_files)} selected files with {len(links)} links for torrent {torrent_id}"
                )

                # Correlate selected files to links by index - use torrent links directly
                for i in range(min(len(selected_files), len(links))):
                    file_id, file_data = selected_files[i]
                    torrent_link = links[i]

                    # Use the torrent link directly as download_url - VFS will handle unrestricting
                    if file_id in files:
                        files[file_id].download_url = torrent_link
                        logger.trace("Added torrent link for file {}", file_data.path)
                    else:
                        logger.warning(f"File key {file_id} not found in files dict")

            except Exception as e:
                logger.warning(
                    f"Failed to correlate torrent links for torrent {torrent_id}: {e}"
                )
                # Continue without download URLs - files will have download_url=""

        return TorrentInfo(
            id=torrent_info.id,
            name=torrent_info.filename,
            status=torrent_info.status,
            infohash=torrent_info.hash,
            bytes=torrent_info.bytes,
            created_at=datetime.fromisoformat(torrent_info.added),
            alternative_filename=torrent_info.original_filename,
            progress=torrent_info.progress,
            files=files,
            links=links,
        )

    def delete_torrent(self, torrent_id: int | str) -> None:
        """
        Delete a torrent on Real-Debrid.

        Raises:
            CircuitBreakerOpen: If the per-domain breaker is OPEN.
            RealDebridError: If the API returns a failing status.
        """

        assert self.api

        response = self._torrent_session().delete(f"torrents/delete/{torrent_id}")
        self._maybe_backoff(response)

        if not response.ok:
            raise RealDebridError(self._handle_error(response))

    def get_torrents(
        self,
        offset: int = 0,
        page: int = 1,
        limit: int = 100,
        filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        List user torrents on Real-Debrid.

        Returns:
            List of raw torrent dictionaries from Real-Debrid.
        """
        assert self.api

        params: dict[str, Any] = {"page": page, "limit": min(limit, 100)}
        if offset > 0:
            params["offset"] = offset
        if filter:
            params["filter"] = filter

        response = self.api.session.get("torrents", params=params)
        self._maybe_backoff(response)

        if not response.ok:
            raise RealDebridError(self._handle_error(response))

        data = response.json()
        if isinstance(data, list):
            return cast(list[dict[str, Any]], data)
        return []

    def get_active_count(self) -> dict[str, int]:
        """
        Get active torrents count and active-slot limit from Real-Debrid.

        Returns:
            Dict containing 'nb' (active count) and 'limit' (total allowed slots).
        """
        assert self.api

        response = self.api.session.get("torrents/activeCount")
        self._maybe_backoff(response)

        if not response.ok:
            raise RealDebridError(self._handle_error(response))

        data = response.json()
        if isinstance(data, dict):
            return cast(dict[str, int], data)
        return {"nb": 0, "limit": 20}

    def _maybe_backoff(self, response: SmartResponse) -> None:
        """
        Raise on Real-Debrid 429/5xx so the caller surfaces a transient error.

        Note: SmartSession's circuit breaker already tracks 429/5xx failures
        via after_request(success=False) and will trip OPEN after
        failure_threshold (default 5) consecutive failures. We must NOT
        raise CircuitBreakerOpen here because that bypasses the breaker's
        failure counting, causing it to never enter OPEN state properly.
        Callers (e.g. get_instant_availability) convert RealDebridTransientError
        into CircuitBreakerOpen for Downloader cooldown without blacklisting.
        """

        code = response.status_code

        if code == 429 or (500 <= code < 600):
            raise RealDebridTransientError(
                self._handle_error(response),
                status_code=code,
                retry_after_seconds=60.0,
            )

    def _handle_error(self, response: SmartResponse) -> str:
        """
        Map HTTP status codes to normalized error messages for logs/exceptions.
        """

        code = response.status_code

        if code == 451:
            return "[451] Infringing Torrent"

        if code == 503:
            return "[503] Service Unavailable"

        if code == 429:
            return "[429] Rate Limit Exceeded"

        if code == 404:
            return "[404] Torrent Not Found or Service Unavailable"

        if code == 400:
            return "[400] Torrent file is not valid"

        if code == 502:
            return "[502] Bad Gateway"

        return response.reason or f"HTTP {code}"

    def _response_has_error_code(
        self,
        response: SmartResponse,
        error_code: RealDebridErrorCode,
    ) -> bool:
        """Return whether a provider error response contains the given error code."""

        try:
            return (
                RealDebridErrorResponse.model_validate(response.json()).error_code
                == error_code
            )
        except Exception:
            return False

    def get_downloads(self) -> list[RealDebridDownload]:
        """Get all downloads from Real-Debrid"""

        assert self.api

        response = self.api.session.get("downloads")
        self._maybe_backoff(response)

        if not response.ok:
            raise RealDebridError(self._handle_error(response))

        class DownloadList(BaseModel):
            data: list[RealDebridDownload]

        return DownloadList.model_validate({"data": response.json()}).data

    def _fair_usage_remaining(self) -> float:
        """Seconds remaining on the fair-usage cooldown, or 0 if inactive."""

        until = float(getattr(self, "_fair_usage_until", 0) or 0)
        return max(0.0, until - time.time())

    def _raise_fair_usage(self, *, from_api: bool = False) -> None:
        """
        Raise FairUsage with retry_after, logging WARNING only once per cooldown window.

        Plex/clients often retry open() every ~2s while blocked; without rate-limiting
        this floods logs even though the RD API call is already skipped.
        """

        remaining = self._fair_usage_remaining()
        until = float(getattr(self, "_fair_usage_until", 0) or 0)
        until_iso = (
            datetime.fromtimestamp(until).isoformat() if until > 0 else "unknown"
        )

        if not getattr(self, "_fair_usage_warned", False):
            self._fair_usage_warned = True
            if from_api:
                logger.warning(
                    f"Fair usage limit reached for {self.key}: cooling down until "
                    f"{until_iso} (~{remaining:.0f}s). Further unrestrict attempts "
                    f"will be skipped until then."
                )
            else:
                logger.warning(
                    f"Skipping unrestrict: Fair usage limit active for {self.key} "
                    f"until {until_iso} (~{remaining:.0f}s)"
                )

        raise DebridServiceFairUsageLimitException(
            provider=self.key,
            retry_after_seconds=remaining or 300.0,
        )

    def unrestrict_link(
        self,
        link: str,
        operation_deadline: float | None = None,
    ) -> UnrestrictedLink | None:
        """
        Unrestrict a link using direct requests library, bypassing SmartSession rate limiting.

        This is used by VFS for frequent file access where rate limiting would cause issues
        (e.g., Plex scanning 100+ files). The VFS already caches unrestricted URLs in the
        database, so this is only called on cache misses or URL expiration.

        Returns:
            Response data dict with 'download', 'filename', 'filesize' fields, or None on error
        """

        try:
            assert self.api

            # Check if we are currently rate-limited by fair usage
            if self._fair_usage_remaining() > 0:
                self._raise_fair_usage(from_api=False)

            if operation_deadline is not None:
                response = self.api.session.post(
                    f"{self.api.BASE_URL}/unrestrict/link",
                    data={"link": link},
                    timeout=10,
                    operation_deadline=operation_deadline,
                )
            else:
                response = self.api.session.post(
                    f"{self.api.BASE_URL}/unrestrict/link",
                    data={"link": link},
                    timeout=10,
                )

            if not response.ok:
                # FIX-10: Cloudflare/gateway HTML error bodies cause JSONDecodeError,
                # crashing the entire unrestrict_link flow. Gracefully handle non-JSON responses.
                data = None
                try:
                    data = RealDebridErrorResponse.model_validate(response.json())
                    if data.error_code == RealDebridErrorCode.FAIR_USAGE_LIMIT:
                        self._fair_usage_until = time.time() + 300
                        self._fair_usage_warned = False
                        self._raise_fair_usage(from_api=True)
                except (DebridServiceFairUsageLimitException, Exception) as e:
                    if isinstance(e, DebridServiceFairUsageLimitException):
                        raise
                    logger.warning(
                        f"Non-JSON error response from RealDebrid unrestrict: "
                        f"HTTP {response.status_code} — treating as transient failure"
                    )
                    return None

                self._maybe_backoff(response)

                if data:
                    if data.error_code in _PERMANENT_LINK_UNAVAILABLE_CODES:
                        logger.warning(
                            f"Link unavailable: {data.error} [error_code: {data.error_code}]"
                        )
                        raise DebridServiceLinkUnavailable(provider=self.key, link=link)
                    if data.error_code in _TRANSIENT_UNRESTRICT_CODES:
                        logger.warning(
                            f"Link temporarily unavailable: {data.error} "
                            f"[error_code: {data.error_code}]; keeping VFS entry"
                        )
                        return None
                    logger.warning(
                        f"Direct unrestrict failed with status {response.status_code}: {data.error} [{data.error_code}]"
                    )
                return None

            return UnrestrictedLink.model_validate(response.json())
        except DebridServiceLinkUnavailable:
            raise
        except DebridServiceFairUsageLimitException:
            raise
        except CircuitBreakerOpen as e:
            logger.warning(
                f"Real-Debrid unrestrict skipped: circuit breaker OPEN ({e})"
            )

            raise RealDebridCircuitBreakerOpenError(
                retry_after_seconds=e.retry_after_seconds,
            ) from e
        except Exception as e:
            logger.debug(f"Direct unrestrict_link failed for {link}: {e}")

        return None

    def get_user_info(self) -> UserInfo | None:
        """
        Get normalized user information from Real-Debrid.

        Returns:
            UserInfo: Normalized user information including premium status and expiration
        """

        try:
            assert self.api

            response = self.api.session.get("user")
            self._maybe_backoff(response)

            if not response.ok:
                logger.error(f"Failed to get user info: {self._handle_error(response)}")
                return None

            data = RealDebridUserInfoResponse.model_validate(response.json())

            # Parse expiration datetime
            expiration = None
            premium_days = None

            if data.expiration:
                try:
                    expiration = datetime.fromisoformat(
                        data.expiration.replace("Z", "+00:00")
                    )
                    time_left = expiration - datetime.now(expiration.tzinfo)
                    premium_days = time_left.days
                except Exception as e:
                    logger.debug(f"Failed to parse expiration date: {e}")

            return UserInfo(
                service="realdebrid",
                username=data.username,
                email=data.email,
                user_id=data.id,
                premium_status="premium" if data.premium > 0 else "free",
                premium_expires_at=(
                    expiration.replace(tzinfo=None) if expiration else None
                ),
                premium_days_left=premium_days,
                points=data.points,
            )
        except CircuitBreakerOpen as e:
            logger.warning(f"Circuit breaker OPEN while getting user info: {e}")
            return None
        except Exception as e:
            logger.error(f"Failed to get user info: {e}")
            return None
