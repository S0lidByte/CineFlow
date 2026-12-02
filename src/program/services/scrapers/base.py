import hashlib
import math
from abc import abstractmethod
from collections.abc import Mapping
from typing import Any, Literal, TypeVar, cast

import bencodepy
from loguru import logger
from requests import HTTPError

from program.core.runner import Runner
from program.media.item import Episode, MediaItem, Movie, Season, Show
from program.settings.models import Observable
from program.utils.exceptions import RateLimitError
from program.utils.request import SmartSession
from program.utils.torrent import extract_infohash
from program.utils.url_sanitizer import sanitize_url_for_logs

T = TypeVar("T", bound=Observable, covariant=True)


class ScraperService(Runner[T, "ScraperService", dict[str, str]]):
    """Base class for all scraper services.

    Implementations should set:
    - key: short identifier for the service (e.g., "torrentio")
    - initialized: bool set by validate()
    - timeout/settings as needed

    Optional attributes:
    - requires_imdb_id: whether the scraper needs an IMDb id to function
    """

    requires_imdb_id = False

    def _initialize(self) -> None:
        try:
            if self.validate():
                self.initialized = True
                logger.success(f"{self.__class__.__name__} scraper initialized")
        except Exception:
            pass

    @abstractmethod
    def validate(self) -> bool: ...

    @abstractmethod
    def scrape(self, item: MediaItem) -> dict[str, str]: ...

    @staticmethod
    def get_stremio_identifier(
        item: MediaItem,
    ) -> tuple[str | None, Literal["series", "movie"], str | None]:
        """
        Get the Stremio identifier for a given item.

        Returns:
            Tuple[str | None, str, str]: (identifier, scrape_type, imdb_id)
        """

        if isinstance(item, Show):
            identifier, scrape_type, imdb_id = ":1:1", "series", item.imdb_id
        elif isinstance(item, Season):
            identifier, scrape_type, imdb_id = (
                f":{item.number}:1",
                "series",
                item.parent.imdb_id,
            )
        elif isinstance(item, Episode):
            identifier, scrape_type, imdb_id = (
                f":{item.parent.number}:{item.number}",
                "series",
                item.parent.parent.imdb_id,
            )
        elif isinstance(item, Movie):
            identifier, scrape_type, imdb_id = None, "movie", item.imdb_id
        else:
            raise ValueError("Unsupported MediaItem type")

        return identifier, scrape_type, imdb_id

    @staticmethod
    def _sanitize_logged_url(url: str) -> str:
        """
        Redact sensitive query params before logging URLs.
        """
        return sanitize_url_for_logs(url)

    @staticmethod
    def parse_retry_after(value: str | None) -> float | None:
        """Parse an HTTP Retry-After header as a non-negative finite number of seconds."""
        if value is None:
            return None
        try:
            retry_after = float(value)
        except (TypeError, ValueError):
            return None
        return retry_after if math.isfinite(retry_after) and retry_after >= 0 else None

    @staticmethod
    def _raise_for_http_error(
        response: Any,
        provider_name: str,
    ) -> None:
        """Raise RateLimitError on 429 or HTTPError on non-OK HTTP status codes."""
        if getattr(response, "ok", False):
            return
        status_code_obj: object = getattr(response, "status_code", None)
        status_code = status_code_obj if isinstance(status_code_obj, int) else None
        headers_obj: object = getattr(response, "headers", None)
        raw_retry_after: object = (
            cast(Mapping[str, object], headers_obj).get("Retry-After")
            if isinstance(headers_obj, Mapping)
            else None
        )
        retry_after_header = (
            raw_retry_after
            if isinstance(raw_retry_after, str) or raw_retry_after is None
            else str(raw_retry_after)
        )
        if status_code == 429:
            raise RateLimitError(
                f"{provider_name} rate limit exceeded",
                retry_after=ScraperService.parse_retry_after(retry_after_header),
            )
        logger.warning(f"{provider_name} returned HTTP {status_code}")
        raise_fn = getattr(response, "raise_for_status", None)
        if callable(raise_fn):
            raise_fn()
        err = HTTPError(f"{provider_name} HTTP {status_code}")
        err.response = response
        raise err

    @staticmethod
    def _reraise_if_rate_limit(exc: Exception, provider_name: str) -> None:
        """Re-raise RateLimitError directly or translate 429 HTTP/message errors."""
        if isinstance(exc, RateLimitError):
            raise exc
        if (
            isinstance(exc, HTTPError)
            and exc.response is not None
            and exc.response.status_code == 429
        ):
            retry_after = ScraperService.parse_retry_after(
                exc.response.headers.get("Retry-After")
            )
            raise RateLimitError(
                f"{provider_name} rate limit exceeded",
                retry_after=retry_after,
            ) from exc
        err_text = str(exc).lower()
        if "rate limit" in err_text or "rate-limit" in err_text or "429" in err_text:
            raise RateLimitError(f"{provider_name} rate limit exceeded") from exc

    @staticmethod
    def get_infohash_from_url(
        url: str,
        session: SmartSession | None = None,
        timeout: float = 10.0,
    ) -> str | None:
        """
        Get infohash from a URL that could be:
        1. A direct torrent file download
        2. A redirect to a magnet link
        3. A URL containing the infohash

        Args:
            url: The download URL to resolve.
            session: A pre-built SmartSession to reuse. If None, a temporary one is
                created. Callers that dispatch many concurrent requests should share
                a single session to avoid recreating an httpx.Client on every call.
            timeout: Per-request timeout in seconds (default: 10). Should be set well
                below the caller's overall batch-wait timeout so that cancelled futures
                actually stop making network requests promptly.

        Returns:
            The infohash as a lowercase hex string, or None if it cannot be extracted.
        """
        if not url:
            return None

        _session = session or SmartSession()
        try:
            # Try to download with redirects disabled to check for magnet redirects
            r = _session.get(url, allow_redirects=False, timeout=timeout)

            # If it's a redirect (3xx status code)
            if 300 <= r.status_code < 400:
                location = r.headers.get("Location", "")
                if location:
                    # Check if the redirect is a magnet link and extract infohash
                    infohash = extract_infohash(location)
                    if infohash:
                        return infohash

            # If it's a successful response, try to parse as torrent file
            if r.status_code == 200:
                try:
                    torrent_dict = cast(dict[bytes, bytes], bencodepy.decode(r.content))
                    info = torrent_dict[b"info"]
                    infohash = hashlib.sha1(bencodepy.encode(info)).hexdigest()

                    return infohash.lower()
                except Exception:
                    # Not a valid torrent file, try to extract from URL
                    pass

            # Try to extract infohash from the URL itself (handles magnets and bare hashes)
            infohash = extract_infohash(url)
            if infohash:
                return infohash

        except Exception as e:
            logger.debug(
                "Failed to get infohash from URL "
                f"{ScraperService._sanitize_logged_url(url)}: {e}",
            )

        return None
