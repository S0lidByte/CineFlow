"""Listrr API"""

from typing import Any

from program.utils.request import SmartSession


class ListrrAPIError(Exception):
    """Base exception for ListrrAPI related errors"""


class ListrrAPI:
    """Handles Listrr API communication"""

    def __init__(self, api_key: str):
        self.BASE_URL = "https://listrr.pro/api"
        self.api_key = api_key
        self.headers = {"X-Api-Key": self.api_key}
        self.session = SmartSession(
            base_url=self.BASE_URL,
            rate_limits={
                "listrr.pro": {
                    "rate": 10,
                    "capacity": 50,
                },
            },
            retries=3,
            backoff_factor=0.3,
        )
        self.session.headers.update(self.headers)

    def validate(self):
        return self.session.get("/List/My")

    def _fetch_list_ids(
        self,
        endpoint_prefix: str,
        content_lists: list[str],
        response_cls: Any,
        external_attr: str,
    ) -> list[tuple[str | None, str | None]]:
        """Fetch deduplicated `(imdb_id, external_id)` pairs from Listrr lists."""
        unique_ids = set[tuple[str | None, str | None]]()

        if not content_lists:
            return list(unique_ids)

        for list_id in content_lists:
            if not list_id or len(list_id) != 24:
                continue

            page, total_pages = 1, 1

            while page <= total_pages:
                url = f"{endpoint_prefix}/{list_id}/ReleaseDate/Descending/{page}"
                response = self.session.get(url)
                if not response.ok:
                    break

                data = response_cls.from_dict(response.json())
                if not data:
                    break

                total_pages = data.pages or 1

                if data.items:
                    for item in data.items:
                        imdb_id = item.im_db_id or None
                        raw_external_id = getattr(item, external_attr, None)
                        external_id = (
                            str(raw_external_id)
                            if raw_external_id is not None
                            else None
                        )
                        if imdb_id or external_id:
                            unique_ids.add((imdb_id, external_id))

                page += 1

        return list(unique_ids)

    def get_shows(
        self,
        content_lists: list[str],
    ) -> list[tuple[str | None, str | None]]:
        """Fetch unique show IDs from Listrr for a given list of content."""

        from schemas.listrr import (
            ListrrContractsModelsAPIPagedResponse1ListrrContractsModelsAPIShowDto as APIResponse,
        )

        return self._fetch_list_ids(
            "/List/Shows", content_lists, APIResponse, "tv_db_id"
        )

    def get_movies(
        self,
        content_lists: list[str],
    ) -> list[tuple[str | None, str | None]]:
        """Fetch unique movie IDs from Listrr for a given list of content."""

        from schemas.listrr import (
            ListrrContractsModelsAPIPagedResponse1ListrrContractsModelsAPIMovieDto as APIResponse,
        )

        return self._fetch_list_ids(
            "/List/Movies", content_lists, APIResponse, "tm_db_id"
        )
