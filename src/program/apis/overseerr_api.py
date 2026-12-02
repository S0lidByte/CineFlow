"""Overseerr API client"""

import math
from typing import TYPE_CHECKING, Any, Literal, cast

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

        from program.media.item import MediaItem, Movie, Show

        url = f"api/v1/request?take={take}&sort=added"

        if filter:
            url += f"&filter={filter}"

        try:
            response = self.session.get(url)

            if not response.ok:
                logger.error(f"Failed to get response from overseerr: {response.data}")

                return []

            from schemas.overseerr import UserUserIdRequestsGet200Response

            raw_payload: object = response.json()
            raw_payload_dict: dict[str, Any] = (
                cast(dict[str, Any], raw_payload)
                if isinstance(raw_payload, dict)
                else {}
            )
            response_data = UserUserIdRequestsGet200Response.from_dict(
                raw_payload_dict or None
            )

            assert response_data

            if not response_data.results:
                logger.debug("No user approved requests found from overseerr")

                return []

        except Exception as e:
            logger.error(f"Failed to get response from overseerr: {str(e)}")

            return []

        raw_results_obj = raw_payload_dict.get("results")
        raw_results: list[object] = (
            cast(list[object], raw_results_obj)
            if isinstance(raw_results_obj, list)
            else []
        )
        paired_items: list[tuple[Any, dict[str, Any]]] = [
            (
                item,
                (
                    cast(dict[str, Any], raw_results[idx])
                    if idx < len(raw_results) and isinstance(raw_results[idx], dict)
                    else {}
                ),
            )
            for idx, item in enumerate(response_data.results)
        ]

        # Lets look at approved items only that are only in the pending state
        pending_pairs: list[tuple[Any, dict[str, Any]]] = paired_items

        if filter_pending_items and filter == "approved":
            pending_pairs = [
                (item, raw_item)
                for item, raw_item in paired_items
                if item.status == 2 and item.media and item.media.status == 3
            ]

        media_items: list[MediaItem] = []

        def _coerce_id_str(value: Any) -> str | None:
            if value is None or isinstance(value, bool):
                return None
            if isinstance(value, int):
                return str(value) if value > 0 else None
            if isinstance(value, float):
                if math.isfinite(value) and value > 0 and value.is_integer():
                    return str(int(value))
                return None
            if isinstance(value, str):
                text = value.strip()
                if text.isdigit() and int(text) > 0:
                    return str(int(text))
            return None

        def _extract_request_type(raw_entry: dict[str, Any]) -> str | None:
            req_type = raw_entry.get("type")
            if isinstance(req_type, str):
                return req_type
            raw_media_obj = raw_entry.get("media")
            if isinstance(raw_media_obj, dict):
                media_dict = cast(dict[str, Any], raw_media_obj)
                media_type = media_dict.get("mediaType")
                if isinstance(media_type, str):
                    return media_type
            return None

        for item, raw_item in pending_pairs:
            raw_tmdb_id = item.media and item.media.tmdb_id
            raw_tvdb_id = item.media and item.media.tvdb_id
            tmdb_id = _coerce_id_str(raw_tmdb_id)
            tvdb_id = _coerce_id_str(raw_tvdb_id)
            request_type = _extract_request_type(raw_item)

            if tvdb_id is not None or tmdb_id is not None:
                payload: dict[str, str] = {"requested_by": service_key}
                if tvdb_id is not None:
                    payload["tvdb_id"] = tvdb_id
                if tmdb_id is not None:
                    payload["tmdb_id"] = tmdb_id

                if request_type == "tv" or tvdb_id is not None:
                    media_items.append(Show(payload))
                elif request_type == "movie":
                    media_items.append(Movie(payload))
                else:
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
