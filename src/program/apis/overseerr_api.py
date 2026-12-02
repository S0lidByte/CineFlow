"""Overseerr API client"""

from typing import TYPE_CHECKING, Literal

from loguru import logger
from requests.exceptions import ConnectionError, RetryError
from urllib3.exceptions import MaxRetryError, NewConnectionError

from program.utils.request import SmartSession, get_hostname_from_url

if TYPE_CHECKING:
    from program.media.item import MediaItem

type ItemType = Literal["tv", "movie"]


class OverseerrAPIError(Exception):
    """Base exception for OverseerrAPI related errors"""


class OverseerrAPI:
    """Handles Overseerr API communication"""

    def __init__(self, api_key: str, base_url: str):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

        self.session = SmartSession(
            base_url=base_url,
            rate_limits={
                # 1000 calls per 5 minutes, retries=3, backoff_factor=0.3
                get_hostname_from_url(self.base_url): {
                    "rate": 1000 / 300,
                    "capacity": 1000,
                }
            },
        )

        self.session.headers.update(
            {
                "X-Api-Key": self.api_key,
            }
        )

    def validate(self):
        """Validate API connection"""

        try:
            return self.session.get("api/v1/auth/me", timeout=15).ok
        except (ConnectionError, RetryError, MaxRetryError, NewConnectionError):
            logger.error("Overseerr URL is not reachable, or it timed out")
        except Exception as e:
            logger.error(f"Unexpected error during Overseerr validation: {str(e)}")

        return False

    def get_media_requests(
        self,
        service_key: str,
        filter: (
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
            | None
        ) = "approved",
        take: int = 10000,
        filter_pending_items: bool = True,
    ) -> list["MediaItem"]:
        """Get media requests from `Overseerr`"""

        from program.media.item import MediaItem

        url = f"api/v1/request?take={take}&sort=added"

        if filter:
            url += f"&filter={filter}"

        try:
            response = self.session.get(url)

            if not response.ok:
                logger.error(f"Failed to get response from overseerr: {response.data}")

                return []

            from schemas.overseerr import UserUserIdRequestsGet200Response

            response_data = UserUserIdRequestsGet200Response.from_dict(response.json())

            assert response_data

            if not response_data.results:
                logger.debug("No user approved requests found from overseerr")

                return []

        except Exception as e:
            logger.error(f"Failed to get response from overseerr: {str(e)}")

            return []

        # Lets look at approved items only that are only in the pending state
        pending_items = response_data.results

        if filter_pending_items and filter == "approved":
            pending_items = [
                item
                for item in response_data.results
                if item.status == 2 and item.media and item.media.status == 3
            ]

        media_items: list[MediaItem] = []

        def _coerce_id_str(value: float | str | None) -> str | None:
            if not value:
                return None
            if isinstance(value, (int, float)):
                return str(int(value)) if value > 0 else None
            text = str(value).strip()
            return text or None

        for item in pending_items:
            raw_tmdb_id = item.media and item.media.tmdb_id
            raw_tvdb_id = item.media and item.media.tvdb_id
            tmdb_id = _coerce_id_str(raw_tmdb_id)
            tvdb_id = _coerce_id_str(raw_tvdb_id)

            if tvdb_id is not None or tmdb_id is not None:
                payload: dict[str, str] = {"requested_by": service_key}
                if tvdb_id is not None:
                    payload["tvdb_id"] = tvdb_id
                if tmdb_id is not None:
                    payload["tmdb_id"] = tmdb_id

                media_items.append(MediaItem(payload))

                continue

            logger.error(f"Could not determine ID for overseerr item: {item.id}")

        return media_items

    def delete_request(self, mediaId: int) -> bool:
        """Delete request from Overseerr"""

        try:
            response = self.session.delete(f"api/v1/request/{mediaId}")

            logger.debug(f"Deleted request {mediaId} from Overseerr")

            return response.ok
        except Exception as e:
            logger.error(f"Failed to delete request from Overseerr: {str(e)}")

            return False


# Statuses for Media Requests endpoint /api/v1/request:
# item.status:
# 1 = PENDING APPROVAL,
# 2 = APPROVED,
# 3 = DECLINED

# Statuses for Media Info endpoint /api/v1/media:
# item.media.status:
# 1 = UNKNOWN,
# 2 = PENDING,
# 3 = PROCESSING,
# 4 = PARTIALLY_AVAILABLE,
# 5 = AVAILABLE
