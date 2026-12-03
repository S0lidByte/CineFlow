import base64
import hashlib
import json
import os
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any, Literal, Self, cast

from cachetools import TTLCache
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, status
from kink import di
from loguru import logger
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, object_session, selectinload

from auth import require_role
from program.db import db_functions
from program.db.db import db_session
from program.media.item import Episode, MediaItem, Movie, Season, Show
from program.media.models import MediaMetadata
from program.media.state import States
from program.media.stream import Stream
from program.program import Program
from program.types import Event

from ..models.shared import IdListPayload, MessageResponse


class MediaTypeEnum(str, Enum):
    MOVIE = "movie"
    SHOW = "show"
    SEASON = "season"
    EPISODE = "episode"
    ANIME = "anime"


class SortOrderEnum(str, Enum):
    TITLE_ASC = "title_asc"
    TITLE_DESC = "title_desc"
    DATE_ASC = "date_asc"
    DATE_DESC = "date_desc"

    @property
    def sort_type(self) -> str:
        return "title" if self.value.startswith("title") else "date"


router = APIRouter(
    prefix="/items",
    tags=["items"],
    responses={404: {"description": "Not found"}},
)

_get_items_count_cache: TTLCache[str, int] = TTLCache[str, int](maxsize=1024, ttl=5)

_RETRY_SKIP_RESET_STATES = frozenset(
    {
        States.Completed,
        States.Unreleased,
        States.Downloaded,
        States.Symlinked,
    }
)

_ADD_SKIP_REQUEUE_STATES = frozenset(
    {
        States.Completed,
        States.Unreleased,
    }
)


def _reset_scrape_state_for_retry(item: MediaItem) -> None:
    """Reset scrape blockers recursively for retry/requeue operations.

    Skips items in terminal states where scrape reset is not appropriate.
    """

    if item.last_state in _RETRY_SKIP_RESET_STATES:
        return

    item.state_before_pause = None
    item.scraped_at = None
    item.scraped_times = 1
    item.failed_attempts = 0
    item.streams.clear()
    item.active_stream = None

    if isinstance(item, Show):
        for season in item.seasons:
            _reset_scrape_state_for_retry(season)
    elif isinstance(item, Season):
        for episode in item.episodes:
            _reset_scrape_state_for_retry(episode)

    item.store_state(States.Indexed)


def handle_ids(ids: Sequence[str | int]) -> list[int]:
    try:
        id_list = [int(id) for id in ids]

        if not id_list:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No item ID provided",
            )

        return id_list
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid item ID(s) provided",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error processing item ID(s): {str(e)}",
        ) from e


def save_state_before_pause(item: MediaItem) -> None:
    """Persist the effective state needed to resume a paused item."""

    item.state_before_pause = item.state
    MediaItem.store_state(item, States.Paused)


def restore_state_after_pause(item: MediaItem) -> None:
    """Restore a paused item's saved state, with a safe legacy fallback."""

    resume_state = item.state_before_pause or States.Requested
    item.state_before_pause = None
    MediaItem.store_state(item, resume_state)


def _pause_item_and_descendants(item: MediaItem) -> None:
    """Recursively pause an item and its active/non-terminal children."""
    if item.last_state not in (
        States.Paused,
        States.Failed,
        States.Completed,
        States.Unreleased,
    ):
        save_state_before_pause(item)

    if isinstance(item, Show):
        for season in item.seasons:
            _pause_item_and_descendants(season)
    elif isinstance(item, Season):
        for episode in item.episodes:
            _pause_item_and_descendants(episode)


def _unpause_item_and_descendants(item: MediaItem, unpaused_ids: set[int]) -> None:
    """Recursively unpause an item and its paused children, and unblock paused ancestors."""
    if item.last_state == States.Paused:
        restore_state_after_pause(item)
        if item.id:
            unpaused_ids.add(item.id)

    if isinstance(item, Show):
        for season in item.seasons:
            _unpause_item_and_descendants(season, unpaused_ids)
    elif isinstance(item, Season):
        for episode in item.episodes:
            _unpause_item_and_descendants(episode, unpaused_ids)
        if item.parent and item.parent.last_state == States.Paused:
            restore_state_after_pause(item.parent)
            if item.parent.id:
                unpaused_ids.add(item.parent.id)
    elif isinstance(item, Episode):
        if item.parent and item.parent.last_state == States.Paused:
            restore_state_after_pause(item.parent)
            if item.parent.id:
                unpaused_ids.add(item.parent.id)
            if item.parent.parent and item.parent.parent.last_state == States.Paused:
                restore_state_after_pause(item.parent.parent)
                if item.parent.parent.id:
                    unpaused_ids.add(item.parent.parent.id)


# Convenience helper to mutate an item and update states consistently
def apply_item_mutation(
    program: Program,
    session: Session,
    item: MediaItem,
    mutation_fn: "Callable[[MediaItem, Session], None]",
    bubble_parents: bool = True,
) -> None:
    """Cancel jobs, apply mutation, then update item and ancestor states.
    - Uses base MediaItem.store_state to avoid recursive child updates for seasons/shows.
    - Caller is responsible for session.commit().
    """

    try:
        program.em.cancel_job(item.id)
    except Exception:
        logger.debug(f"No active job to cancel for item {getattr(item, 'id', None)}")

    # Ensure attached instance
    if object_session(item) is not session:
        item = session.merge(item)

    # Apply mutation
    mutation_fn(item, session)

    # Update self state (non-recursive)
    try:
        MediaItem.store_state(item)
    except Exception as e:
        logger.warning(f"Failed to store state for {item.id}: {e}")

    try:
        from program.contracts.operation_ledger import enqueue_operation

        enqueue_operation(
            session=session,
            operation_type="mutation.item_update",
            media_item_id=getattr(item, "id", None),
            payload={
                "item_id": getattr(item, "id", None),
                "last_state": str(getattr(item, "last_state", None)),
            },
        )
    except Exception as outbox_err:
        logger.debug(f"Outbox enqueue skipped for item mutation: {outbox_err}")

    if not bubble_parents:
        return

    # Update parent states (non-recursive)
    try:
        if isinstance(item, Episode):
            season = session.get(Season, item.parent_id)

            if season:
                MediaItem.store_state(season)
                show = session.get(Show, season.parent_id)

                if show:
                    MediaItem.store_state(show)
        elif isinstance(item, Season):
            show = session.get(Show, item.parent_id)

            if show:
                MediaItem.store_state(show)
    except Exception as e:
        logger.warning(f"Failed to update parent state(s) for item {item.id}: {e}")


class StateResponse(BaseModel):
    success: Annotated[
        bool,
        Field(description="Boolean signifying whether the request was successful"),
    ]
    states: Annotated[
        list[str],
        Field(description="The list of states"),
    ]


@router.get(
    "/states",
    operation_id="get_states",
    response_model=StateResponse,
)
async def get_states() -> StateResponse:
    return StateResponse(states=[state._name_ for state in States], success=True)


class ItemsResponse(BaseModel):
    success: Annotated[
        bool,
        Field(description="Boolean signifying whether the request was successful"),
    ]
    items: Annotated[
        list[dict[str, Any]],
        Field(description="The list of media items"),
    ]
    page: Annotated[
        int,
        Field(
            description="Current page number (null or inferred in pure cursor pagination)"
        ),
    ] = 1
    limit: Annotated[
        int,
        Field(description="Number of items per page"),
    ]
    total_items: Annotated[
        int,
        Field(description="Total number of items"),
    ]
    total_pages: Annotated[
        int,
        Field(description="Total number of pages"),
    ]
    next_cursor: Annotated[
        str | None,
        Field(
            default=None,
            description="Opaque cursor to fetch the next page of results",
        ),
    ] = None
    prev_cursor: Annotated[
        str | None,
        Field(
            default=None,
            description="Opaque cursor to fetch the previous page of results",
        ),
    ] = None
    has_more: Annotated[
        bool,
        Field(
            default=False,
            description="Indicates whether more items exist beyond the current cursor",
        ),
    ] = False


def _encode_cursor(sort_key: str, sort_value: Any, item_id: int) -> str:
    """Encode keyset attributes into a safe base64 opaque cursor token."""
    if isinstance(sort_value, datetime):
        val_str = sort_value.isoformat()
    elif sort_value is None:
        val_str = ""
    else:
        val_str = str(sort_value)

    payload = {
        "k": sort_key,
        "v": val_str,
        "id": item_id,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor_str: str) -> dict[str, Any]:
    """Decode and validate a base64 opaque cursor token."""
    try:
        raw = base64.urlsafe_b64decode(cursor_str.encode("ascii"))
        payload: Any = json.loads(raw.decode("utf-8"))
        if (
            not isinstance(payload, dict)
            or "k" not in payload
            or "v" not in payload
            or "id" not in payload
        ):
            raise ValueError("Malformed cursor payload")
        result: dict[str, Any] = cast(dict[str, Any], payload)
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid pagination cursor: {e}",
        ) from e


class DirectionEnum(str, Enum):
    NEXT = "next"
    PREV = "prev"


class StatesFilter(str, Enum):
    All = "All"


@router.get(
    "",
    summary="Search Media Items",
    description="Fetch media items with optional filters, offset pagination, or high-performance cursor pagination",
    operation_id="get_items",
    response_model=ItemsResponse,
)
async def get_items(
    limit: Annotated[
        int,
        Query(
            description="Number of items per page",
            ge=1,
        ),
    ] = 50,
    page: Annotated[
        int,
        Query(
            description="Page number (used for offset pagination when cursor is not provided)",
            ge=1,
        ),
    ] = 1,
    cursor: Annotated[
        str | None,
        Query(
            description="Opaque cursor token for keyset pagination",
        ),
    ] = None,
    direction: Annotated[
        DirectionEnum,
        Query(
            description="Pagination traversal direction ('next' or 'prev')",
        ),
    ] = DirectionEnum.NEXT,
    type: Annotated[
        list[MediaTypeEnum] | None,
        Query(description="Filter by media type(s)"),
    ] = None,
    states: Annotated[
        list[States | StatesFilter] | None,
        Query(description="Filter by state(s)"),
    ] = None,
    sort: Annotated[
        list[SortOrderEnum] | None,
        Query(
            description="Sort order(s). Multiple sorts allowed but only one per type (title or date)"
        ),
    ] = None,
    search: Annotated[
        str | None,
        Query(
            description="Search by title or IMDB/TVDB/TMDB ID",
            min_length=1,
        ),
    ] = None,
    extended: Annotated[
        bool,
        Query(description="Include extended item details"),
    ] = False,
) -> ItemsResponse:
    query = select(MediaItem)

    if extended:
        query = query.options(
            selectinload(MediaItem.filesystem_entries),
            selectinload(MediaItem.streams),
            selectinload(MediaItem.subtitles),
            selectinload(Show.seasons)
            .selectinload(Season.episodes)
            .selectinload(Episode.filesystem_entries),
            selectinload(Show.seasons)
            .selectinload(Season.episodes)
            .selectinload(Episode.streams),
            selectinload(Show.seasons)
            .selectinload(Season.episodes)
            .selectinload(Episode.subtitles),
            selectinload(Season.episodes).selectinload(Episode.filesystem_entries),
            selectinload(Season.episodes).selectinload(Episode.streams),
            selectinload(Season.episodes).selectinload(Episode.subtitles),
        )

    if search:
        search_lower = search.lower()

        if search_lower.startswith("tt"):
            query = query.where(MediaItem.imdb_id == search_lower)
        elif search_lower.startswith("tmdb_"):
            tmdb_id = search_lower.replace("tmdb_", "")
            query = query.where(MediaItem.tmdb_id == tmdb_id)
        elif search_lower.startswith("tvdb_"):
            tvdb_id = search_lower.replace("tvdb_", "")
            query = query.where(MediaItem.tvdb_id == tvdb_id)
        else:
            query = query.where(func.lower(MediaItem.title).like(f"%{search_lower}%"))

    if states and StatesFilter.All not in states:
        query = query.where(
            MediaItem.last_state.in_([s for s in states if isinstance(s, States)])
        )

    if type:
        media_types = {t.value for t in type}

        if MediaTypeEnum.ANIME in type:
            media_types.remove(MediaTypeEnum.ANIME.value)

            if not media_types:
                query = query.where(MediaItem.is_anime.is_(True))
            else:
                query = query.where(
                    and_(
                        MediaItem.type.in_(
                            media_types if media_types else ["movie", "show"]
                        ),
                        MediaItem.is_anime.is_(True),
                    )
                )

        elif media_types:
            query = query.where(MediaItem.type.in_(media_types))

    primary_sort = SortOrderEnum.DATE_DESC
    if sort:
        # Verify we don't have multiple sorts of the same type
        sort_types = set[str]()

        for sort_criterion in sort:
            sort_type = sort_criterion.sort_type

            if sort_type in sort_types:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Multiple {sort_type} sort criteria provided. Only one sort per type is allowed.",
                )

            sort_types.add(sort_type)
        primary_sort = sort[0]

    # Keyset order column definition
    # Sort order determine order clauses and comparison operator for cursor
    is_date_sort = primary_sort in (SortOrderEnum.DATE_ASC, SortOrderEnum.DATE_DESC)
    is_descending = primary_sort in (SortOrderEnum.DATE_DESC, SortOrderEnum.TITLE_DESC)
    sort_key = "date" if is_date_sort else "title"

    # Base query for counting before cursor predicates are attached
    count_query = query

    if cursor is not None:
        cursor_data = _decode_cursor(cursor)
        c_k = cursor_data.get("k")
        c_v = cursor_data.get("v")
        c_id = cursor_data.get("id")

        if c_k != sort_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cursor sort key '{c_k}' does not match requested sort '{sort_key}'",
            )

        if is_date_sort:
            try:
                parsed_dt = (
                    datetime.fromisoformat(c_v)
                    if c_v
                    else datetime.min.replace(tzinfo=UTC)
                )
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid date cursor value: {e}",
                ) from e

            # Forward (next) with DESC order: item.requested_at < c_dt OR (item.requested_at == c_dt AND item.id < c_id)
            # Backward (prev) with DESC order: item.requested_at > c_dt OR (item.requested_at == c_dt AND item.id > c_id)
            # Forward (next) with ASC order: item.requested_at > c_dt OR (item.requested_at == c_dt AND item.id > c_id)
            # Backward (prev) with ASC order: item.requested_at < c_dt OR (item.requested_at == c_dt AND item.id < c_id)
            forward_condition = (
                is_descending if direction == DirectionEnum.NEXT else not is_descending
            )
            if forward_condition:
                query = query.where(
                    (MediaItem.requested_at < parsed_dt)
                    | ((MediaItem.requested_at == parsed_dt) & (MediaItem.id < c_id))
                )
            else:
                query = query.where(
                    (MediaItem.requested_at > parsed_dt)
                    | ((MediaItem.requested_at == parsed_dt) & (MediaItem.id > c_id))
                )
        else:
            title_val = str(c_v or "")
            forward_condition = (
                is_descending if direction == DirectionEnum.NEXT else not is_descending
            )
            if forward_condition:
                query = query.where(
                    (MediaItem.title < title_val)
                    | ((MediaItem.title == title_val) & (MediaItem.id < c_id))
                )
            else:
                query = query.where(
                    (MediaItem.title > title_val)
                    | ((MediaItem.title == title_val) & (MediaItem.id > c_id))
                )

    # Apply ordering with primary key tiebreaker
    effective_desc = (
        is_descending if direction == DirectionEnum.NEXT else not is_descending
    )
    if is_date_sort:
        if effective_desc:
            query = query.order_by(MediaItem.requested_at.desc(), MediaItem.id.desc())
        else:
            query = query.order_by(MediaItem.requested_at.asc(), MediaItem.id.asc())
    elif effective_desc:
        query = query.order_by(MediaItem.title.desc(), MediaItem.id.desc())
    else:
        query = query.order_by(MediaItem.title.asc(), MediaItem.id.asc())

    with db_session() as session:
        count_cache_payload = json.dumps(
            {
                "search": search.lower() if search else None,
                "states": (
                    sorted({s.value for s in states if isinstance(s, States)})
                    if states and StatesFilter.All not in states
                    else None
                ),
                "types": sorted({t.value for t in type}) if type else None,
            },
            sort_keys=True,
        )
        cache_key = hashlib.sha256(count_cache_payload.encode("utf-8")).hexdigest()

        if cache_key in _get_items_count_cache:
            total_items = _get_items_count_cache[cache_key]
        else:
            total_items = int(
                session.execute(
                    select(func.count()).select_from(count_query.subquery())
                ).scalar_one()
            )
            _get_items_count_cache[cache_key] = total_items

        total_pages = (total_items + limit - 1) // limit if limit > 0 else 1

        raw_items: Sequence[MediaItem]
        if cursor is not None or limit > 0:
            # Fetch limit + 1 items to determine if has_more is true
            fetch_limit = limit + 1
            if cursor is None:
                # Standard offset pagination fallback
                offset_val = (page - 1) * limit
                raw_items = (
                    session.execute(query.offset(offset_val).limit(fetch_limit))
                    .unique()
                    .scalars()
                    .all()
                )
            else:
                raw_items = (
                    session.execute(query.limit(fetch_limit)).unique().scalars().all()
                )
        else:
            raw_items = []

        has_more = len(raw_items) > limit
        result_items: list[MediaItem] = list(raw_items[:limit])

        # If we fetched backwards for PREV direction, reverse the slice back to standard order
        if direction == DirectionEnum.PREV and cursor is not None:
            result_items.reverse()

        next_cursor = None
        prev_cursor = None

        if result_items:
            first_item = result_items[0]
            last_item = result_items[-1]

            first_val = first_item.requested_at if is_date_sort else first_item.title
            last_val = last_item.requested_at if is_date_sort else last_item.title

            prev_cursor = _encode_cursor(sort_key, first_val, first_item.id)
            if has_more or cursor is not None:
                next_cursor = _encode_cursor(sort_key, last_val, last_item.id)

        return ItemsResponse(
            success=True,
            items=[
                item.to_extended_dict() if extended else item.to_dict()
                for item in result_items
            ],
            page=page,
            limit=limit,
            total_items=total_items,
            total_pages=total_pages,
            next_cursor=next_cursor if has_more else None,
            prev_cursor=prev_cursor if cursor is not None else None,
            has_more=has_more,
        )


class AddMediaItemPayload(BaseModel):
    tmdb_ids: Annotated[
        list[str] | None,
        Field(
            default=None,
            description="Comma-separated list of TMDB IDs",
        ),
    ]
    tvdb_ids: Annotated[
        list[str] | None,
        Field(
            default=None,
            description="Comma-separated list of TVDB IDs",
        ),
    ]
    media_type: Annotated[
        Literal["movie", "tv"],
        Field(description="Media type"),
    ]


@router.post(
    "/add",
    summary="Add Media Items",
    description="""
        Add media items with bases on TMDB ID or TVDB ID,
        you can add multiple IDs by comma separating them.
    """,
    operation_id="add_items",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("media:request"))],
)
async def add_items(
    payload: Annotated[
        AddMediaItemPayload,
        Body(description="Add media items payload"),
    ],
) -> MessageResponse:
    if not payload.tmdb_ids and not payload.tvdb_ids:
        raise HTTPException(status_code=400, detail="No ID(s) provided")

    all_tmdb_ids = (
        [id.strip() for id in payload.tmdb_ids if id]
        if payload.tmdb_ids and payload.media_type == "movie"
        else None
    )

    all_tvdb_ids = (
        [id.strip() for id in payload.tvdb_ids if id]
        if payload.tvdb_ids and payload.media_type == "tv"
        else None
    )

    added_count = 0
    requeued_count = 0
    skipped_existing_count = 0
    failed_ids: list[str] = []
    items = list[MediaItem]()
    existing_ids_to_requeue = set[int]()
    existing_mutated = False

    with db_session() as session:
        if all_tmdb_ids:
            for id in all_tmdb_ids:
                # Check if item exists using ORM
                existing = session.execute(
                    select(MediaItem).where(MediaItem.tmdb_id == id)
                ).scalar_one_or_none()

                if not existing:
                    item = MediaItem(
                        {
                            "tmdb_id": id,
                            "requested_by": "riven",
                            "requested_at": datetime.now(),
                        }
                    )

                    if item:
                        items.append(item)
                else:
                    logger.debug(f"Item with TMDB ID {id} already exists")

                    if existing.last_state in _ADD_SKIP_REQUEUE_STATES:
                        skipped_existing_count += 1
                        continue

                    if existing.last_state not in _RETRY_SKIP_RESET_STATES:

                        def mutation(i: MediaItem, _: Session):
                            _reset_scrape_state_for_retry(i)

                        apply_item_mutation(
                            program=di[Program],
                            session=session,
                            item=existing,
                            mutation_fn=mutation,
                            bubble_parents=True,
                        )
                        existing_mutated = True

                    existing_ids_to_requeue.add(existing.id)

        if all_tvdb_ids:
            import asyncio

            from program.apis.tvdb_api import TVDBApi

            try:
                tvdb_api = di[TVDBApi]
            except Exception:
                tvdb_api = None
                logger.warning("TVDBApi not available via DI, skipping TVDB validation")

            for id in all_tvdb_ids:
                # Check if item exists using ORM
                existing = session.execute(
                    select(MediaItem).where(MediaItem.tvdb_id == id)
                ).scalar_one_or_none()

                if not existing:
                    # Validate the TVDB ID before enqueuing
                    if tvdb_api:
                        try:
                            loop = asyncio.get_event_loop()
                            valid = await loop.run_in_executor(
                                None, tvdb_api.get_series, id
                            )
                            if not valid:
                                logger.warning(
                                    f"TVDB ID {id} not found (404), skipping"
                                )
                                failed_ids.append(id)
                                continue
                        except Exception as e:
                            logger.warning(
                                f"Could not validate TVDB ID {id}: {e}. Adding anyway."
                            )

                    item = MediaItem(
                        {
                            "tvdb_id": id,
                            "requested_by": "riven",
                            "requested_at": datetime.now(),
                        }
                    )
                    if item:
                        items.append(item)
                else:
                    logger.debug(f"Item with TVDB ID {id} already exists")

                    if existing.last_state in _ADD_SKIP_REQUEUE_STATES:
                        skipped_existing_count += 1
                        continue

                    if existing.last_state not in _RETRY_SKIP_RESET_STATES:

                        def mutation(i: MediaItem, _: Session):
                            _reset_scrape_state_for_retry(i)

                        apply_item_mutation(
                            program=di[Program],
                            session=session,
                            item=existing,
                            mutation_fn=mutation,
                            bubble_parents=True,
                        )
                        existing_mutated = True

                    existing_ids_to_requeue.add(existing.id)

        if existing_mutated:
            session.commit()

        for existing_id in existing_ids_to_requeue:
            if di[Program].em.add_event(Event("AddItemsExisting", existing_id)):
                requeued_count += 1

        if items:
            for item in items:
                if di[Program].em.add_item(item):
                    added_count += 1

    message_parts = [f"Added {added_count} new item(s)"]

    if requeued_count > 0:
        message_parts.append(f"requeued {requeued_count} existing item(s)")

    if skipped_existing_count > 0:
        message_parts.append(
            f"skipped {skipped_existing_count} existing item(s) in terminal/paused states"
        )

    if failed_ids:
        return MessageResponse(
            message=f"{'. '.join(message_parts)}. {len(failed_ids)} TVDB ID(s) not found: {', '.join(failed_ids)}"
        )

    return MessageResponse(message=f"{'. '.join(message_parts)}")


@router.get(
    "/{id}",
    summary="Get Media Item by ID",
    description="Fetch a single media item by item ID",
    operation_id="get_item",
)
async def get_item(
    id: Annotated[
        str,
        Path(
            description="""
                The ID of the media item. For 'item' type, use the numeric item ID;
                for 'movie' or 'tv' types, use the TMDB or TVDB ID respectively.
            """,
        ),
    ],
    media_type: Annotated[
        Literal["movie", "tv", "item"],
        Query(description="The type of media item"),
    ],
    extended: Annotated[
        bool,
        Query(description="Whether to include extended information"),
    ] = False,
) -> dict[str, Any]:
    if not id:
        raise HTTPException(status_code=400, detail="No ID or media type provided")

    with db_session() as session:
        match media_type:
            case "movie":
                # needs to be a string
                query = select(MediaItem).where(
                    MediaItem.tmdb_id == id,
                )
            case "tv":
                # needs to be a string
                query = select(MediaItem).where(
                    MediaItem.tvdb_id == id,
                )
            case "item":
                # needs to be an integer
                _id = int(id)
                query = select(MediaItem).where(
                    MediaItem.id == _id,
                )

        if extended:
            query = query.options(
                selectinload(MediaItem.filesystem_entries),
                selectinload(MediaItem.streams),
                selectinload(MediaItem.subtitles),
                selectinload(Show.seasons)
                .selectinload(Season.episodes)
                .selectinload(Episode.filesystem_entries),
                selectinload(Show.seasons)
                .selectinload(Season.episodes)
                .selectinload(Episode.streams),
                selectinload(Show.seasons)
                .selectinload(Season.episodes)
                .selectinload(Episode.subtitles),
                selectinload(Season.episodes).selectinload(Episode.filesystem_entries),
                selectinload(Season.episodes).selectinload(Episode.streams),
                selectinload(Season.episodes).selectinload(Episode.subtitles),
            )

        try:
            item = session.execute(query).unique().scalar_one_or_none()

            if not item:
                logger.debug(
                    f"Item not found in database: id={id!r} media_type={media_type!r}"
                )
                raise HTTPException(status_code=404, detail="Item not found")

            if extended:
                return item.to_extended_dict()

            return item.to_dict()
        except HTTPException:
            raise
        except Exception as e:
            # Handle multiple results
            if "Multiple rows were found when one or none was required" in str(e):
                items = session.execute(query).unique().scalars().all()
                duplicate_ids = {item.id for item in items}
                logger.debug(f"Multiple items found with ID {id}: {duplicate_ids}")

                raise HTTPException(
                    status_code=500,
                    detail=f"Multiple items found with ID {id}: {duplicate_ids}",
                )

            logger.error(f"Error fetching item with ID {id}: {str(e)}")

            raise HTTPException(status_code=500, detail=str(e)) from e


class ResetResponse(MessageResponse):
    ids: list[int]


@router.post(
    "/reset",
    summary="Reset Media Items",
    description="Reset media items with bases on item IDs",
    operation_id="reset_items",
    response_model=ResetResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def reset_items(
    payload: Annotated[
        IdListPayload,
        Body(description="Reset items payload"),
    ],
) -> ResetResponse:
    """
    Reset the specified media items to their initial state and trigger a media-server library refresh when applicable.

    Parameters:
        request (Request): FastAPI request object used to access application services.
        ids (str): Comma-separated list of item IDs (e.g., "1,2,3") to reset.

    Returns:
        ResetResponse: Dictionary with a human-readable message and the list of processed item IDs:
            - message (str): Summary of the performed reset.
            - ids (list[int]): The numeric IDs that were processed.

    Raises:
        HTTPException: Raised with status 400 when the provided `ids` string cannot be parsed into valid IDs.
    """

    parsed_ids = handle_ids(payload.ids)

    services = di[Program].services
    if services is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Program services are not initialized",
        )

    # Get updater service for media server refresh
    updater = services.updater

    try:
        # Load items using ORM
        with db_session() as session:
            items = (
                session.execute(select(MediaItem).where(MediaItem.id.in_(parsed_ids)))
                .scalars()
                .all()
            )

            for media_item in items:
                try:
                    # Gather all refresh paths before reset (entry may appear at multiple VFS paths)
                    refresh_paths = list[str]()

                    media_entry = media_item.media_entry

                    if updater and media_entry:
                        vfs_paths = media_entry.get_all_vfs_paths()

                        for vfs_path in vfs_paths:
                            abs_path = os.path.join(
                                updater.library_path, vfs_path.lstrip("/")
                            )

                            if isinstance(media_item, Movie):
                                refresh_path = os.path.dirname(
                                    os.path.dirname(abs_path)
                                )
                            else:  # show
                                refresh_path = os.path.dirname(
                                    os.path.dirname(os.path.dirname(abs_path))
                                )
                            if refresh_path not in refresh_paths:
                                refresh_paths.append(refresh_path)

                    def mutation(i: MediaItem, _: Session):
                        """
                        Blacklist the MediaItem's currently active stream and reset the item's state.

                        Parameters:
                            i (MediaItem): The item to mutate.
                            s (Session): Database session (provided for caller context; not used directly here).
                        """

                        # Reset clears local blacklists; blacklisting first would
                        # needlessly mutate an ancestor-owned active stream.
                        i.reset()

                    apply_item_mutation(
                        di[Program],
                        session,
                        media_item,
                        mutation,
                        bubble_parents=False,
                    )

                    session.commit()
                    di[Program].em.add_event(Event("RetryItem", media_item.id))

                    # Trigger media server refresh for all paths where this item appeared
                    if updater and updater.initialized:
                        for refresh_path in refresh_paths:
                            updater.refresh_path(refresh_path)
                            logger.debug(
                                f"Triggered media server refresh for {refresh_path}"
                            )

                except ValueError as e:
                    logger.error(
                        f"Failed to reset item with id {media_item.id}: {str(e)}"
                    )
                    continue
                except Exception as e:
                    logger.error(
                        f"Unexpected error while resetting item with id {media_item.id}: {str(e)}"
                    )
                    continue
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    return ResetResponse(
        message=f"Reset items with id {parsed_ids}",
        ids=parsed_ids,
    )


class RetryResponse(MessageResponse):
    ids: Annotated[
        Sequence[int],
        Field(description="The IDs to retry", min_length=0),
    ]


@router.post(
    "/retry",
    summary="Retry Media Items",
    description="Retry media items with bases on item IDs",
    operation_id="retry_items",
    response_model=RetryResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def retry_items(
    payload: Annotated[
        IdListPayload,
        Body(description="Retry items payload"),
    ],
) -> RetryResponse:
    """Re-add items to the queue"""

    parsed_ids = handle_ids(payload.ids)

    with db_session() as session:
        for id in parsed_ids:
            try:
                # Load item using ORM
                item = session.get(MediaItem, id)

                if item:

                    def mutation(i: MediaItem, _: Session):
                        _reset_scrape_state_for_retry(i)

                    apply_item_mutation(
                        program=di[Program],
                        session=session,
                        item=item,
                        mutation_fn=mutation,
                        bubble_parents=True,
                    )

                    session.commit()

                    di[Program].em.add_event(Event("RetryItem", id))
            except ValueError as e:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)
                )

    return RetryResponse(
        message=f"Retried items with ids {parsed_ids}",
        ids=parsed_ids,
    )


@router.post(
    "/retry_library",
    summary="Retry Library Items",
    description="Retry items in the library that failed to download",
    operation_id="retry_library_items",
    response_model=RetryResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def retry_library_items() -> RetryResponse:
    import time

    started = time.perf_counter()
    # Mirror the scheduler's behaviour: exclude items already active in the
    # event queue so we don't spam add_event with duplicates (which was
    # causing 50/97 skips and ~4 s elapsed time in logs).
    active_ids = di[Program].em.get_active_item_ids()
    item_ids = db_functions.retry_library(exclude_ids=active_ids)

    enqueued_ids: list[int] = []
    for item_id in item_ids:
        if di[Program].em.add_event(
            Event(
                emitted_by="RetryLibrary",
                item_id=item_id,
            )
        ):
            enqueued_ids.append(item_id)

    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.debug(
        f"retry_library API: candidates={len(item_ids)} enqueued={len(enqueued_ids)} "
        f"queue_depth={di[Program].em.queue_depth()} excluded_active={len(active_ids)} "
        f"elapsed_ms={elapsed_ms:.1f}"
    )

    return RetryResponse(
        message=f"Retried {len(enqueued_ids)} items",
        ids=enqueued_ids,
    )


class RemoveResponse(BaseModel):
    message: str
    ids: Annotated[
        list[int],
        Field(description="The IDs to remove"),
    ]


@router.delete(
    "/remove",
    summary="Remove Media Items",
    description="Remove media items based on item IDs",
    operation_id="remove_item",
    response_model=RemoveResponse,
    dependencies=[Depends(require_role("platform:admin"))],
)
async def remove_item(
    payload: Annotated[
        IdListPayload,
        Body(description="Remove items payload"),
    ],
) -> RemoveResponse:
    """
    Remove one or more media items identified by their IDs.

    Deletes the MediaItem rows and their related data (joined-table rows, hierarchical children, subtitles, and stream relations) and coordinates related side effects: cancels active jobs for the item, deletes an associated Overseerr request when present, and triggers a media server library refresh for the item's library path when an Updater service is available and initialized.

    Parameters:
        request (Request): FastAPI request object (used to access application services).
        ids (str): Comma-separated string of one or more numeric item IDs.

    Returns:
        dict: Response containing a human-readable message and the list of removed item IDs, e.g. {"message": "...", "ids": [1,2]}.

    Raises:
        HTTPException: If no IDs are provided or if an item type is not removable (only "movie" and "show" are allowed).
    """

    parsed_ids = handle_ids(payload.ids)

    if not parsed_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No IDs provided"
        )

    services = di[Program].services
    if services is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Program services are not initialized",
        )

    # Get services
    overseerr = services.overseerr
    updater = services.updater
    removed_ids = list[int]()

    with db_session() as session:
        for item_id in parsed_ids:
            # Load item using ORM
            item = session.get(MediaItem, item_id)

            if not item:
                logger.warning(f"Item {item_id} not found, skipping")
                continue

            # Only allow movies and shows to be removed
            if not isinstance(item, (Movie, Show)):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Only movies and shows can be removed. Item {item_id} is a {item.type}",
                )

            logger.debug(f"Removing item with ID {item.id}")

            # 1. Cancel active jobs (EventManager cancels children too)
            di[Program].em.cancel_job(item.id)

            # 2. Gather all refresh paths before deletion (entry may appear at multiple VFS paths)
            refresh_paths = list[str]()

            if updater and item.filesystem_entry and (media_entry := item.media_entry):
                for vfs_path in media_entry.get_all_vfs_paths():
                    # Check if VFS path is already absolute (filesystem path)
                    # VFS paths are normally VFS-relative (e.g., /movies/...) but could be
                    # absolute filesystem paths in some configurations
                    if os.path.isabs(vfs_path) and not vfs_path.startswith(
                        str(updater.library_path)
                    ):
                        # VFS path is absolute but not under library_path - use as-is
                        abs_path = vfs_path
                    elif os.path.isabs(vfs_path) and vfs_path.startswith(
                        str(updater.library_path)
                    ):
                        # VFS path is already an absolute path under library_path - use as-is
                        abs_path = vfs_path
                    else:
                        # VFS path is VFS-relative - join with library_path
                        abs_path = os.path.join(
                            updater.library_path, vfs_path.lstrip("/")
                        )

                    if isinstance(item, Movie):
                        refresh_path = os.path.dirname(os.path.dirname(abs_path))
                    else:  # show
                        refresh_path = os.path.dirname(
                            os.path.dirname(os.path.dirname(abs_path))
                        )
                    if refresh_path not in refresh_paths:
                        refresh_paths.append(refresh_path)

            # 3. Delete from Overseerr
            if item.overseerr_id and overseerr:
                try:
                    overseerr.api.delete_request(item.overseerr_id)

                    logger.debug(
                        f"Deleted Overseerr request {item.overseerr_id} for {item.id}"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to delete Overseerr request {item.overseerr_id}: {e}"
                    )

            # 4. Remove from VFS
            if services.filesystem.riven_vfs:
                services.filesystem.riven_vfs.remove(item)

            # 5. Delete from database using ORM
            session.delete(item)
            session.commit()

            removed_ids.append(item_id)

            logger.debug(f"Deleted item {item_id} from database")

            # 6. Trigger media server refresh for all paths where this item appeared
            if updater and updater.initialized:
                for refresh_path in refresh_paths:
                    updater.refresh_path(refresh_path)
                    logger.debug(f"Triggered media server refresh for {refresh_path}")

    logger.info(f"Successfully removed items: {removed_ids}")

    return RemoveResponse(
        message=f"Removed items with ids {removed_ids}",
        ids=removed_ids,
    )


class StreamsResponse(MessageResponse):
    streams: Annotated[
        list[dict[str, Any]],
        Field(description="The list of streams"),
    ]
    blacklisted_streams: Annotated[
        list[dict[str, Any]],
        Field(description="The list of blacklisted streams"),
    ]


@router.get(
    "/{item_id}/streams",
    summary="Get Media Item Streams",
    description="Get streams for a media item",
    operation_id="get_item_streams",
    response_model=StreamsResponse,
)
async def get_item_streams(
    item_id: Annotated[
        int,
        Path(description="The ID of the media item", ge=1),
    ],
) -> StreamsResponse:
    with db_session() as session:
        item = (
            session.execute(select(MediaItem).where(MediaItem.id == item_id))
            .unique()
            .scalar_one_or_none()
        )

    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Item not found"
        )

    return StreamsResponse(
        message=f"Retrieved streams for item {item_id}",
        streams=[stream.to_dict() for stream in item.streams],
        blacklisted_streams=[stream.to_dict() for stream in item.blacklisted_streams],
    )


def _is_active_stream(item: MediaItem, stream: Stream) -> bool:
    """Check active-stream identity, preferring the persisted stream ID."""
    active = item.active_stream
    if active is None:
        return False

    active_id = cast(int | str | None, active.id)
    stream_id = cast(int | None, stream.id)
    if active_id is not None and stream_id is not None:
        return active_id == stream_id

    return bool(active.infohash) and active.infohash == stream.infohash


def _item_has_available_candidates(item: MediaItem) -> bool:
    """Check if an item has candidate streams available for download/evaluation,
    including parent season packs for episodes without copying streams to episode.
    """
    item_streams: list[Stream] = getattr(item, "streams", None) or []
    item_blacklisted: list[Stream] = getattr(item, "blacklisted_streams", None) or []
    if any(s not in item_blacklisted for s in item_streams):
        return True

    parent = getattr(item, "parent", None)
    if isinstance(item, Episode) and parent is not None:
        parent_streams: list[Stream] = getattr(parent, "streams", None) or []
        parent_blacklisted: list[Stream] = (
            getattr(parent, "blacklisted_streams", None) or []
        )
        if any(s not in parent_blacklisted for s in parent_streams):
            return True

    return False


@router.post(
    "/{item_id}/streams/{stream_id}/blacklist",
    summary="Blacklist Media Item Stream",
    description="Blacklist a stream for a media item",
    operation_id="blacklist_item_stream",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def blacklist_stream(
    item_id: Annotated[
        int,
        Path(
            description="The ID of the media item",
            ge=1,
        ),
    ],
    stream_id: Annotated[
        int,
        Path(
            description="The ID of the stream",
            ge=1,
        ),
    ],
) -> MessageResponse:
    with db_session() as session:
        item = (
            session.execute(select(MediaItem).where(MediaItem.id == item_id))
            .unique()
            .scalar_one_or_none()
        )

        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Item not found",
            )

        owner = MediaItem.get_stream_owner(item, stream_id=stream_id)
        if not owner:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Stream not found",
            )

        stream = next(
            (
                candidate
                for candidate in (*owner.streams, *owner.blacklisted_streams)
                if candidate.id == stream_id
            ),
            None,
        )

        if not stream:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Stream not found",
            )

        is_active = _is_active_stream(item, stream)

        if not is_active:
            # Metadata-only blacklist is applied to the stream owner.
            MediaItem.blacklist_stream(owner, stream)
            session.commit()

            return MessageResponse(
                message=f"Blacklisted stream {stream_id} for item {item_id}",
            )

        # Active stream blacklisting lifecycle
        # Step 1: Capture refresh paths before ORM cleanup
        refresh_paths: list[str] = []
        program = di[Program]
        updater = getattr(getattr(program, "services", None), "updater", None)
        library_path: Any = getattr(updater, "library_path", None)
        library_path_str: str | None = (
            os.fspath(cast(os.PathLike[str] | str, library_path))
            if isinstance(library_path, (str, os.PathLike))
            else None
        )

        media_entry: Any = getattr(item, "media_entry", None)
        if media_entry:
            get_paths = getattr(media_entry, "get_all_vfs_paths", None)
            if callable(get_paths):
                raw_paths: Any = get_paths()
                if isinstance(raw_paths, (list, tuple, set)):
                    for vfs_path in cast(
                        list[Any] | tuple[Any, ...] | set[Any], raw_paths
                    ):
                        if not vfs_path:
                            continue
                        vfs_path_str = str(vfs_path)
                        if library_path_str and not vfs_path_str.startswith(
                            library_path_str
                        ):
                            abs_path = os.path.join(
                                library_path_str, vfs_path_str.lstrip("/")
                            ).replace("\\", "/")
                        else:
                            abs_path = vfs_path_str.replace("\\", "/")
                        refresh_path = os.path.dirname(abs_path).replace("\\", "/")
                        if refresh_path and refresh_path not in refresh_paths:
                            refresh_paths.append(refresh_path)

            if not refresh_paths and isinstance(
                getattr(media_entry, "path", None), str
            ):
                refresh_paths.append(str(media_entry.path))

        # Step 2: Mutate the stream owner and reset the active playback consumer.

        def reset_consumer_after_blacklist(
            consumer: MediaItem, _session: Session
        ) -> None:
            MediaItem.blacklist_stream(owner, stream)
            consumer.active_stream = None
            consumer.scraped_at = None
            consumer.scraped_times = 0
            consumer.failed_attempts = 0
            consumer.store_state(States.Indexed)

        apply_item_mutation(
            program,
            session,
            item,
            reset_consumer_after_blacklist,
            bubble_parents=False,
        )
        session.commit()

        # Step 3: VFS teardown BEFORE clearing filesystem_entries / subtitles
        try:
            riven_vfs = getattr(program, "riven_vfs", None) or getattr(
                getattr(getattr(program, "services", None), "filesystem", None),
                "riven_vfs",
                None,
            )
            if riven_vfs:
                riven_vfs.remove(item)
        except Exception as e:
            logger.error(
                f"Failed VFS teardown for blacklisted active stream on item {item.id}: {e}"
            )

        # Step 4: Clear persisted filesystem state after VFS teardown attempt
        try:
            item.filesystem_entries.clear()
            item.subtitles.clear()
            session.commit()
        except Exception as e:
            logger.error(
                f"Failed clearing filesystem/subtitle relations for item {item.id}: {e}"
            )

        # Step 5 & 6: Targeted media server path refresh and section trash cleanup
        try:
            program = di[Program]
            if (
                hasattr(program, "services")
                and program.services
                and program.services.updater
            ):
                updater = program.services.updater
                for path in refresh_paths:
                    try:
                        updater.refresh_path(path)
                    except Exception as e:
                        logger.error(f"Failed updater refresh for path {path}: {e}")
                    try:
                        updater.empty_trash(path)
                    except Exception as e:
                        logger.error(f"Failed Plex trash cleanup for path {path}: {e}")
        except Exception as e:
            logger.error(
                f"Failed media server refresh for path(s) {refresh_paths}: {e}"
            )

        # Step 7: Trigger re-scraping via RetryItem event
        try:
            di[Program].em.add_event(Event("RetryItem", item.id))
        except Exception as e:
            logger.error(f"Failed to emit RetryItem event for item {item.id}: {e}")

        return MessageResponse(
            message=f"Blacklisted active stream {stream_id} for item {item_id}; teardown completed and re-scrape enqueued",
        )


@router.post(
    "/{item_id}/streams/{stream_id}/unblacklist",
    summary="Unblacklist Media Item Stream",
    description="Unblacklist a stream for a media item",
    operation_id="unblacklist_item_stream",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def unblacklist_stream(
    item_id: Annotated[
        int,
        Path(
            description="The ID of the media item",
            ge=1,
        ),
    ],
    stream_id: Annotated[
        int,
        Path(
            description="The ID of the stream",
            ge=1,
        ),
    ],
) -> MessageResponse:
    with db_session() as db:
        item = (
            db.execute(select(MediaItem).where(MediaItem.id == item_id))
            .unique()
            .scalar_one_or_none()
        )

        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Item not found"
            )

        owner = MediaItem.get_stream_owner(item, stream_id=stream_id)
        stream = (
            next(
                (
                    candidate
                    for candidate in owner.blacklisted_streams
                    if candidate.id == stream_id
                ),
                None,
            )
            if owner
            else None
        )

        if not stream or not owner:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Stream not found"
            )

        MediaItem.unblacklist_stream(owner, stream)
        db.commit()

        return MessageResponse(
            message=f"Unblacklisted stream {stream_id} for item {item_id}",
        )


@router.post(
    path="/{item_id}/streams/reset",
    summary="Reset Media Item Streams",
    description="Reset blacklisted streams for a media item",
    operation_id="reset_item_streams",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def reset_item_streams(
    item_id: Annotated[
        int,
        Path(
            description="The ID of the media item",
            ge=1,
        ),
    ],
) -> MessageResponse:
    with db_session() as session:
        item = (
            session.execute(select(MediaItem).where(MediaItem.id == item_id))
            .unique()
            .scalar_one_or_none()
        )

        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Item not found"
            )

        # Collect candidate streams to unblacklist across item's visible blacklists.
        # Preserve active playback and existing candidate streams without destructive clearing.
        blacklisted_candidates = list(item.blacklisted_streams)

        # Also check parent-owned blacklisted streams that belong to this item's stream hierarchy
        parent = getattr(item, "parent", None)
        while parent is not None:
            for p_stream in getattr(parent, "blacklisted_streams", []):
                if p_stream not in blacklisted_candidates:
                    blacklisted_candidates.append(p_stream)
            parent = getattr(parent, "parent", None)

        unblacklisted_count = 0
        if isinstance(item, Episode):
            from program.services.scrapers.shared import parse_results

            # Run ordinary episode identity/content filters and ranking without
            # the blacklist being restored suppressing its own candidates.
            local_blacklist = list(item.blacklisted_streams)
            item.blacklisted_streams.clear()
            try:
                restored = parse_results(
                    item,
                    {s.infohash: s.raw_title for s in blacklisted_candidates},
                )
            finally:
                item.blacklisted_streams.extend(local_blacklist)

            existing_by_hash = {
                s.infohash: s for s in item.streams if getattr(s, "infohash", None)
            }
            for candidate in restored.values():
                target_hash = candidate.infohash
                removed_local = None
                for stream in list(item.blacklisted_streams):
                    if stream.infohash == target_hash:
                        item.blacklisted_streams.remove(stream)
                        if removed_local is None:
                            removed_local = stream

                stream_to_keep = (
                    removed_local if removed_local is not None else candidate
                )
                added_to_streams = False
                if target_hash not in existing_by_hash:
                    item.streams.append(stream_to_keep)
                    existing_by_hash[target_hash] = stream_to_keep
                    added_to_streams = True

                if removed_local is not None or added_to_streams:
                    unblacklisted_count += 1
        else:
            for stream in list(item.blacklisted_streams):
                MediaItem.unblacklist_stream(item, stream)
                unblacklisted_count += 1

        # Automatically re-evaluate restored candidate streams if there is no active playback,
        # without enqueuing parent items or triggering new scrapers.
        should_re_evaluate = False
        if (
            unblacklisted_count > 0
            and getattr(item, "active_stream", None) is None
            and getattr(item, "last_state", None) not in (States.Paused, States.Failed)
            and _item_has_available_candidates(item)
        ):
            # Transition item to Scraped so process_event routes directly to services.downloader
            item.store_state(States.Scraped)
            should_re_evaluate = True

        session.commit()

        # Dispatch RetryItem only after successful commit to guarantee durability
        if should_re_evaluate and getattr(item, "id", None):
            try:
                enqueued = di[Program].em.add_event(Event("RetryItem", item.id))
                if not enqueued:
                    logger.warning(
                        f"Failed to enqueue RetryItem event for re-evaluated item {item.id}"
                    )
            except Exception as e:
                logger.error(
                    f"Exception emitting RetryItem event for re-evaluated item {item.id}: {e}"
                )

        return MessageResponse(
            message=f"Successfully reset streams for item {item_id}",
        )


class PauseResponse(MessageResponse):
    ids: Annotated[
        list[int],
        Field(description="The IDs to pause", min_length=1),
    ]


@router.post(
    "/pause",
    summary="Pause Media Items",
    description="Pause media items based on item IDs",
    operation_id="pause_items",
    response_model=PauseResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def pause_items(
    payload: Annotated[
        IdListPayload,
        Body(description="Pause items payload"),
    ],
) -> PauseResponse:
    """Pause items and their children from being processed"""

    parsed_ids = handle_ids(payload.ids)

    try:
        with db_session() as session:
            # Load items using ORM
            items = (
                session.execute(select(MediaItem).where(MediaItem.id.in_(parsed_ids)))
                .scalars()
                .all()
            )

            for media_item in items:
                try:
                    item_id, related_ids = db_functions.get_item_ids(
                        session, media_item.id
                    )
                    all_ids = [item_id] + related_ids

                    # Cancel all related jobs
                    for id in all_ids:
                        di[Program].em.cancel_job(id)
                        di[Program].em.remove_id_from_queues(id)

                    def mutation(i: MediaItem, _: Session):
                        _pause_item_and_descendants(i)

                    apply_item_mutation(
                        di[Program],
                        session,
                        media_item,
                        mutation,
                        bubble_parents=True,
                    )
                    session.commit()

                    logger.info(f"Successfully paused {media_item.log_string}")
                except Exception as e:
                    logger.error(f"Failed to pause {media_item.log_string}: {str(e)}")
                    continue
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    return PauseResponse(
        message="Successfully paused items.",
        ids=parsed_ids,
    )


@router.post(
    "/unpause",
    summary="Unpause Media Items",
    description="Unpause media items based on item IDs",
    operation_id="unpause_items",
    response_model=PauseResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def unpause_items(
    payload: Annotated[
        IdListPayload,
        Body(description="Unpause items payload"),
    ],
) -> PauseResponse:
    """Unpause items and their children to resume processing"""

    parsed_ids = handle_ids(payload.ids)

    try:
        with db_session() as session:
            # Load items using ORM
            items = (
                session.execute(select(MediaItem).where(MediaItem.id.in_(parsed_ids)))
                .scalars()
                .all()
            )

            for media_item in items:
                try:
                    unpaused_ids: set[int] = set()

                    def mutation(i: MediaItem, _: Session):
                        _unpause_item_and_descendants(i, unpaused_ids)

                    apply_item_mutation(
                        di[Program],
                        session,
                        media_item,
                        mutation,
                        bubble_parents=True,
                    )

                    session.commit()

                    dispatched_ids = unpaused_ids if unpaused_ids else {media_item.id}
                    for unpaused_id in dispatched_ids:
                        di[Program].em.add_event(Event("RetryItem", unpaused_id))

                    logger.info(
                        f"Successfully unpaused {media_item.log_string} (dispatched {len(dispatched_ids)} items)"
                    )
                except Exception as e:
                    logger.error(f"Failed to unpause {media_item.log_string}: {str(e)}")
                    continue
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return PauseResponse(
        message="Successfully unpaused items.",
        ids=parsed_ids,
    )


class ReindexPayload(BaseModel):
    item_id: Annotated[
        int | None,
        Field(
            default=None,
            description="The ID of the media item",
        ),
    ]
    tvdb_id: Annotated[
        str | None,
        Field(
            default=None,
            description="The TVDB ID of the media item",
        ),
    ]
    tmdb_id: Annotated[
        str | None,
        Field(
            default=None,
            description="The TMDB ID of the media item",
        ),
    ]
    imdb_id: Annotated[
        str | None,
        Field(
            default=None,
            description="The IMDB ID of the media item",
        ),
    ]

    @model_validator(mode="after")
    def check_at_least_one_id_provided(self) -> Self:
        if not any([self.item_id, self.tvdb_id, self.tmdb_id, self.imdb_id]):
            raise ValueError("At least one ID must be provided")

        return self


@router.post(
    path="/reindex",
    summary="Reindex item to pick up new season & episode releases.",
    description="""
        Submits an item to be re-indexed through the indexer to manually fix shows that don't have release dates.
        Only works for movies and shows. Requires item id as a parameter.
    """,
    operation_id="composite_reindexer",
    response_model=MessageResponse,
    dependencies=[Depends(require_role("playback:operator"))],
)
async def reindex_item(
    payload: Annotated[
        ReindexPayload,
        Body(description="Reindex item payload"),
    ],
) -> MessageResponse:
    """Reindex item through Composite Indexer manually"""

    with db_session() as session:
        # Load item using ORM based on provided ID
        item: MediaItem | None = None

        if payload.item_id:
            item = session.get(MediaItem, payload.item_id)
        elif payload.tvdb_id:
            item = (
                session.execute(
                    select(MediaItem)
                    .where(
                        MediaItem.type.in_(["movie", "show"]),
                        MediaItem.tvdb_id == payload.tvdb_id,
                    )
                    .order_by(MediaItem.id)
                )
                .unique()
                .scalars()
                .first()
            )
        elif payload.tmdb_id:
            item = (
                session.execute(
                    select(MediaItem)
                    .where(
                        MediaItem.type.in_(["movie", "show"]),
                        MediaItem.tmdb_id == payload.tmdb_id,
                    )
                    .order_by(MediaItem.id)
                )
                .unique()
                .scalars()
                .first()
            )
        elif payload.imdb_id:
            item = (
                session.execute(
                    select(MediaItem)
                    .where(
                        MediaItem.type.in_(["movie", "show"]),
                        MediaItem.imdb_id == payload.imdb_id,
                    )
                    .order_by(MediaItem.id)
                )
                .unique()
                .scalars()
                .first()
            )

        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Item not found"
            )

        if not isinstance(item, Movie | Show):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Item must be a movie or show",
            )

        try:
            services = di[Program].services
            if services is None:
                raise RuntimeError("Program services are not initialized")

            indexer_service = services.indexer

            def mutation(i: MediaItem, s: Session):
                # Reset indexed_at to trigger reindexing
                i.indexed_at = None

                # Run the indexer within the session context
                runner_result = next(indexer_service.run(i, log_msg=True))

                if not runner_result.media_items:
                    raise ValueError(
                        "Failed to reindex item - no data returned from indexer"
                    )

                # Merge the reindexed item back into the session
                # Use no_autoflush to prevent SQLAlchemy from trying to flush
                # the new Season/Episode objects before the merge is complete
                with s.no_autoflush:
                    s.merge(runner_result.media_items[0])

            apply_item_mutation(
                program=di[Program],
                session=session,
                item=item,
                mutation_fn=mutation,
                bubble_parents=True,
            )
            session.commit()

            logger.info(f"Successfully re-indexed {item.log_string}")

            di[Program].em.add_event(Event("RetryItem", item.id))

            return MessageResponse(message=f"Successfully re-indexed {item.log_string}")
        except Exception as e:
            logger.error(f"Failed to re-index {item.log_string}: {str(e)}")

            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to re-index item: {str(e)}",
            )


class ItemAliasesResponse(BaseModel):
    aliases: Annotated[
        dict[str, list[str]] | None,
        Field(description="The item aliases"),
    ]


@router.get(
    "/{item_id}/aliases",
    summary="Get Media Item Aliases",
    description="Get aliases for a media item",
    operation_id="get_item_aliases",
    response_model=ItemAliasesResponse,
)
async def get_item_aliases(
    item_id: Annotated[
        int,
        Path(
            description="The ID of the media item",
            ge=1,
        ),
    ],
) -> ItemAliasesResponse:
    """Get aliases for a media item"""

    with db_session() as session:
        item = (
            session.execute(select(MediaItem).where(MediaItem.id == item_id))
            .unique()
            .scalar_one_or_none()
        )

    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Item not found"
        )

    return ItemAliasesResponse(aliases=item.aliases)


@router.get(
    "/{item_id}/metadata",
    summary="Get Media Item Metadata",
    description="Get metadata for a media item using item ID",
    operation_id="get_item_metadata",
    response_model=MediaMetadata,
)
async def get_item_metadata(
    item_id: Annotated[
        int,
        Path(
            description="The ID of the media item",
            ge=1,
        ),
    ],
) -> MediaMetadata:
    """Get all metadata for a media item using item ID"""

    with db_session() as session:
        item = (
            session.execute(select(MediaItem).where(MediaItem.id == item_id))
            .unique()
            .scalar_one_or_none()
        )

        if not item:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Item not found"
            )

        media_entry = item.media_entry

        if not media_entry or not media_entry.media_metadata:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No metadata available for this item",
            )

        return media_entry.media_metadata
