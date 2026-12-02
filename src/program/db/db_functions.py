from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, inspect, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, lazyload, selectinload

from program.core.runner import MediaItemGenerator
from program.db.base_model import get_base_metadata
from program.media.state import States
from program.utils.logging import logger

from .db import db, db_session

if TYPE_CHECKING:
    from program.media.item import MediaItem
    from program.program import Program
    from program.types import Event, Service


@contextmanager
def _maybe_session(
    session: Session | None,
) -> Generator[tuple[Session, bool], None, None]:
    """
    Yield a (session, owns_session) pair.

    If `session` is None, create a new db.Session() and close it on exit.
    Otherwise, yield the caller-provided session and do not close it.
    """

    if session:
        yield session, False
        return

    with db_session() as s:
        yield s, True


def get_item_by_id(
    item_id: int,
    item_types: list[str] | None = None,
    session: Session | None = None,
) -> "MediaItem | None":
    """
    Retrieve a MediaItem by its database ID.

    Parameters:
        item_id (int): The numeric primary key of the MediaItem to retrieve.
        item_types (list[str] | None): If provided, restricts the lookup to items whose `type` is one of these values (e.g., "movie", "show").
        session (Session | None): Database session to use; if omitted, a new session will be created for the query.

    Returns:
        MediaItem | None: The matching MediaItem detached from the session, or `None` if no matching item exists.
    """

    from program.media.item import MediaItem

    with _maybe_session(session) as (_s, _):
        query = select(MediaItem).where(MediaItem.id == item_id)

        if item_types:
            query = query.where(MediaItem.type.in_(item_types))

        item = _s.execute(query).unique().scalar_one_or_none()

        if item:
            _s.expunge(item)

        return item


def _tmdb_match_clause(
    media_item_cls: type[Any], tmdb_id: str, item_type: str | None
) -> Any:
    """Scope TMDB ID queries by media namespace so movie and TV IDs do not collide."""
    from sqlalchemy import and_

    tmdb_id_str = str(tmdb_id)
    if item_type == "movie":
        return and_(
            media_item_cls.tmdb_id == tmdb_id_str,
            media_item_cls.type == "movie",
        )
    if item_type in ("tv", "show", "season", "episode"):
        return and_(
            media_item_cls.tmdb_id == tmdb_id_str,
            media_item_cls.type.in_(["show", "season", "episode"]),
        )
    return media_item_cls.tmdb_id == tmdb_id_str


def get_item_by_external_id(
    imdb_id: str | None = None,
    tvdb_id: str | None = None,
    tmdb_id: str | None = None,
    session: Session | None = None,
    media_type: str | None = None,
) -> "MediaItem | None":
    """
    Retrieve a movie or show by one of its external identifiers.

    If a matching show is returned, its seasons and episodes are also loaded. At least one of `imdb_id`, `tvdb_id`, or `tmdb_id` must be provided.
    When `media_type` is supplied (`"movie"`, `"tv"`, `"show"`), matching is scoped to that media namespace so shared movie/TV TMDB IDs remain unambiguous.

    Parameters:
        imdb_id (str | None): IMDb identifier to match.
        tvdb_id (str | None): TVDB identifier to match.
        tmdb_id (str | None): TMDB identifier to match.
        session (Session | None): Optional SQLAlchemy session to reuse.
        media_type (str | None): Optional media type scope (`"movie"`, `"tv"`, `"show"`).

    Returns:
        MediaItem: The matched movie or show, or `None` if no match is found.

    Raises:
        ValueError: If none of `imdb_id`, `tvdb_id`, or `tmdb_id` are provided.
    """
    from program.media.item import MediaItem, Season, Show

    conditions = list[Any]()

    if imdb_id:
        conditions.append(MediaItem.imdb_id == imdb_id)

    if tvdb_id:
        conditions.append(MediaItem.tvdb_id == tvdb_id)

    if tmdb_id:
        conditions.append(_tmdb_match_clause(MediaItem, tmdb_id, media_type))

    if not conditions:
        raise ValueError("At least one external ID must be provided")

    with _maybe_session(session) as (_s, _owns):
        query = (
            select(MediaItem)
            .options(selectinload(Show.seasons).selectinload(Season.episodes))
            .where(MediaItem.type.in_(["movie", "show"]))
            .where(or_(*conditions))
        )
        if media_type == "movie":
            query = query.where(MediaItem.type == "movie")
        elif media_type in ("tv", "show"):
            query = query.where(MediaItem.type == "show")

        item = _s.execute(query.order_by(MediaItem.id)).unique().scalars().first()

        if item:
            _s.expunge(item)

        return item


def item_exists_by_any_id(
    item_id: int | None = None,
    tvdb_id: str | None = None,
    tmdb_id: str | None = None,
    imdb_id: str | None = None,
    session: Session | None = None,
    item_type: str | None = None,
) -> bool:
    """
    Check whether any provided identifier corresponds to an existing MediaItem.

    At least one of `item_id`, `tvdb_id`, `tmdb_id`, or `imdb_id` must be supplied; otherwise a ValueError is raised.
    When `item_type` is `"movie"` or a TV type (`"show"`, `"season"`, `"episode"`), `tmdb_id` matching is scoped
    to that TMDB namespace because TMDB movie and TV IDs are independent sequences.

    Returns:
        `true` if at least one matching MediaItem exists, `false` otherwise.

    Raises:
        ValueError: If no identifier is provided.
    """

    from program.media.item import MediaItem

    if not any([item_id, tvdb_id, tmdb_id, imdb_id]):
        raise ValueError("At least one ID must be provided")

    clauses = list[Any]()

    if item_id is not None:
        clauses.append(MediaItem.id == item_id)

    if tvdb_id is not None:
        clauses.append(MediaItem.tvdb_id == str(tvdb_id))

    if tmdb_id is not None:
        clauses.append(_tmdb_match_clause(MediaItem, str(tmdb_id), item_type))

    if imdb_id is not None:
        clauses.append(MediaItem.imdb_id == str(imdb_id))

    with _maybe_session(session) as (_s, _owns):
        count = _s.execute(
            select(func.count()).select_from(MediaItem).where(or_(*clauses)).limit(1)
        ).scalar_one()

        return count > 0


def get_item_ids(session: Session, item_id: int) -> tuple[int, list[int]]:
    """
    Return the root media item ID and a list of its descendant item IDs.

    For a show, `related_ids` contains season IDs followed by episode IDs for those seasons.
    For a season, `related_ids` contains episode IDs for that season.
    For other item types, `related_ids` is an empty list.

    Returns:
        tuple: `(root_id, related_ids)` where `related_ids` is a list of descendant media item IDs.
    """

    from program.media.item import Episode, MediaItem, Season

    item_type = session.execute(
        select(MediaItem.type).where(MediaItem.id == item_id)
    ).scalar_one_or_none()

    related_ids = list[int]()

    if item_type == "show":
        season_ids = (
            session.execute(select(Season.id).where(Season.parent_id == item_id))
            .scalars()
            .all()
        )

        if season_ids:
            episode_ids = (
                session.execute(
                    select(Episode.id).where(Episode.parent_id.in_(season_ids))
                )
                .scalars()
                .all()
            )

            related_ids.extend(episode_ids)

        related_ids.extend(season_ids)
    elif item_type == "season":
        episode_ids = (
            session.execute(select(Episode.id).where(Episode.parent_id == item_id))
            .scalars()
            .all()
        )
        related_ids.extend(episode_ids)

    return item_id, related_ids


# --------------------------------------------------------------------------- #
# State-Machine Adjacent Helpers
# --------------------------------------------------------------------------- #


def retry_library(
    session: Session | None = None,
    *,
    limit: int | None = None,
    exclude_ids: Collection[int] | None = None,
) -> Sequence[int]:
    """
    Return IDs of incomplete movie/show items that should be retried.

    Args:
        session: Optional existing SQLAlchemy session.
        limit: Optional max number of IDs to return (newest requested_at first).
        exclude_ids: Optional IDs to skip (already queued/running).
    """

    from program.media.item import MediaItem

    if limit is not None and limit < 1:
        raise ValueError("retry_library limit must be >= 1 when provided")

    started = time.perf_counter()

    with _maybe_session(session) as (s, _owns):
        query = (
            select(MediaItem.id)
            .where(
                MediaItem.last_state.not_in(
                    [
                        States.Completed,
                        States.Unreleased,
                        States.Paused,
                        States.Failed,
                    ]
                )
            )
            .where(MediaItem.type.in_(["movie", "show"]))
            .order_by(MediaItem.requested_at.desc())
        )

        if exclude_ids:
            query = query.where(MediaItem.id.not_in(list(exclude_ids)))

        if limit is not None:
            query = query.limit(limit)

        ids = s.execute(query).scalars().all()

        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.debug(
            f"retry_library query returned {len(ids)} id(s) "
            f"(limit={limit}, excluded={len(exclude_ids or [])}) in {elapsed_ms:.1f}ms"
        )

        return ids


def create_calendar(
    session: Session | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> dict[int, dict[str, Any]]:
    """
    Create a calendar of all upcoming/ongoing items in the library.
    Returns a dict keyed by item.id with minimal metadata for scheduling.

    V6 optimizations:
    - Bounded query window (not full-table scan)
    - or_() + NULLIF for safe JSON date filtering on Shows
    - O(1) set-based deduplication (child airings supersede Show fallback)
    - tmdb_id clickability fallback from parent Show
    - WARNING-level logging for malformed release_data dates
    """

    from datetime import datetime, timedelta, timezone

    from program.media.item import Episode, MediaItem, Season, Show

    start = start_date if start_date else datetime.now() - timedelta(days=30)
    end = end_date if end_date else datetime.now() + timedelta(days=30)

    # Ensure start and end are converted to UTC then offset-naive for safe comparison against DB naive dates (FIX-22)
    if start.tzinfo is not None:
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    if end.tzinfo is not None:
        end = end.astimezone(timezone.utc).replace(tzinfo=None)

    media_lazy_opts = [
        lazyload(MediaItem.streams),
        lazyload(MediaItem.blacklisted_streams),
        lazyload(MediaItem.filesystem_entries),
        lazyload(MediaItem.subtitles),
    ]
    ep_parent_show = joinedload(Episode.parent).joinedload(Season.parent)
    season_show = joinedload(Season.parent)

    query1_opts = [
        *media_lazy_opts,
        lazyload(Show.seasons),
        lazyload(Season.episodes),
        joinedload(Episode.parent).lazyload(MediaItem.streams),
        joinedload(Episode.parent).lazyload(MediaItem.blacklisted_streams),
        joinedload(Episode.parent).lazyload(MediaItem.filesystem_entries),
        joinedload(Episode.parent).lazyload(MediaItem.subtitles),
        joinedload(Episode.parent).lazyload(Season.episodes),
        ep_parent_show.lazyload(MediaItem.streams),
        ep_parent_show.lazyload(MediaItem.blacklisted_streams),
        ep_parent_show.lazyload(MediaItem.filesystem_entries),
        ep_parent_show.lazyload(MediaItem.subtitles),
        ep_parent_show.lazyload(Show.seasons),
        season_show.lazyload(MediaItem.streams),
        season_show.lazyload(MediaItem.blacklisted_streams),
        season_show.lazyload(MediaItem.filesystem_entries),
        season_show.lazyload(MediaItem.subtitles),
        season_show.lazyload(Show.seasons),
    ]

    with _maybe_session(session) as (s, _owns):
        # Query 1: All MediaItems with aired_at in the bounded window
        result = s.execute(
            select(MediaItem)
            .options(*query1_opts)
            .where(MediaItem.aired_at.is_not(None))
            .where(MediaItem.aired_at >= start)
            .where(MediaItem.aired_at <= end)
        ).unique()

        calendar_items = list(result.scalars().all())

        # Collect parent Show IDs from child airings to exclude from Query 2
        child_show_ids: set[int] = set()
        for item in calendar_items:
            if isinstance(item, Season) and item.parent_id:
                child_show_ids.add(item.parent_id)
            elif isinstance(item, Episode) and item.parent and item.parent.parent_id:
                child_show_ids.add(item.parent.parent_id)

        exclude_ids = child_show_ids.union(
            {it.id for it in calendar_items if isinstance(it, Show)}
        )

        # Query 2: Shows with release_data that might have upcoming airings.
        # Exclude shows already represented by child airings, and lazyload all relations
        # to avoid N+1 queries across large libraries.
        query2_opts = [
            *media_lazy_opts,
            lazyload(Show.seasons),
        ]
        shows_stmt = (
            select(Show).options(*query2_opts).where(Show.release_data.is_not(None))
        )
        if exclude_ids:
            shows_stmt = shows_stmt.where(Show.id.not_in(exclude_ids))

        shows_result = s.execute(shows_stmt).unique()
        potential_shows = list(shows_result.scalars().all())

    calendar = dict[int, dict[str, Any]]()

    def build_calendar_dict(item: MediaItem) -> dict[str, Any]:
        tmdb_id = item.tmdb_id
        tvdb_id = item.tvdb_id

        # For TV items, we MUST use the top-level Show's ID for linking,
        # otherwise the frontend will try to load episode details as if they were a show.
        if isinstance(item, (Season, Episode)):
            top = item.top_parent
            if top:
                tmdb_id = top.tmdb_id or tmdb_id
                tvdb_id = top.tvdb_id or tvdb_id

        data: dict[str, Any] = {
            "item_id": item.id,
            "tvdb_id": tvdb_id,
            "tmdb_id": tmdb_id,
            "show_title": item.top_title,
            "item_type": item.type,
            "aired_at": item.aired_at,
            "last_state": item.last_state,
        }
        if isinstance(item, Show):
            data["release_data"] = item.release_data
        if isinstance(item, Season):
            data["season"] = item.number
        if isinstance(item, Episode):
            data["season"] = item.parent.number if item.parent else None
            data["episode"] = item.number
        return data

    for item in calendar_items:
        calendar[item.id] = build_calendar_dict(item)

    # Shows with child airings are already represented — skip them.
    # Only add Show fallback entries when no specific child is present.
    for show in potential_shows:
        if show.id in calendar or show.id in child_show_ids:
            continue

        if not show.release_data:
            continue

        next_aired_str = show.release_data.next_aired or show.release_data.last_aired
        if not next_aired_str:
            continue

        try:
            next_aired_date = datetime.fromisoformat(
                next_aired_str.replace("Z", "+00:00")
            ).replace(tzinfo=None)
        except Exception:
            try:
                next_aired_date = datetime.strptime(
                    next_aired_str.split("T")[0], "%Y-%m-%d"
                ).replace(tzinfo=None)
            except Exception:
                logger.warning(
                    f"Calendar: Skipping show id={show.id} — malformed release_data date fields"
                )
                continue

        if start <= next_aired_date <= end:
            calendar[show.id] = build_calendar_dict(show)

    return calendar


def run_thread_with_db_item(
    fn: Callable[..., MediaItemGenerator],
    service: "Service",
    program: "Program",
    event: Event | None,
    cancellation_event: threading.Event,
) -> int | tuple[int, datetime] | None:
    """
    Run a worker function against a database-backed MediaItem or enqueue items produced by a content service.

    Depending on the provided event, this function executes one of three flows:
    - event.item_id: load the existing MediaItem, pass it into `fn`, and if `fn` produces an item update related parent/item state and commit the session (unless cancelled).
    - event.content_item: index a new item produced by `fn` and perform an idempotent insert (skip if any known external ID already exists); handle race conditions that result in duplicate inserts.
    - no event: iterate over values yielded by `fn()` and enqueue produced MediaItem instances into program.em for later processing.

    Parameters:
        fn: A callable or generator used to process or produce MediaItem objects.
        service: The calling service (used for logging/queueing context).
        program: The program runtime which exposes the event manager/queue (program.em).
        event: An Event object that may contain `item_id` or `content_item`, selecting the processing path.
        cancellation_event: An Event used to short-circuit commits/updates if set.

    Returns:
        The produced item identifier as a string, a tuple `(item_id, run_at)` when the worker returned scheduling info, or `None` when no item was produced or processing was skipped.
    """

    from program.media.item import Episode, Season

    if event:
        with db_session() as session:
            if event.item_id:
                from program.media.item import MediaItem as MediaItemModel

                _svc = service.__class__.__name__
                _t0 = time.monotonic()
                logger.trace(f"{_svc} item={event.item_id}: session.get START")

                input_item = session.get(MediaItemModel, event.item_id)

                _t1 = time.monotonic()
                logger.trace(
                    f"{_svc} item={event.item_id}: session.get END ({_t1 - _t0:.2f}s) found={input_item is not None}"
                )

                if input_item:
                    from program.settings import settings_manager

                    # Execute service within the settings context if overrides exist
                    overrides = event.overrides or {}
                    logger.trace(f"{_svc} item={event.item_id}: next(fn()) START")
                    _t2 = time.monotonic()

                    with settings_manager.override(**overrides):
                        runner_result = next(fn(input_item), None)

                    _t3 = time.monotonic()
                    logger.trace(
                        f"{_svc} item={event.item_id}: next(fn()) END ({_t3 - _t2:.2f}s) result={runner_result is not None}"
                    )

                    if runner_result:
                        if len(runner_result.media_items) > 1:
                            logger.warning(
                                f"Service {_svc} emitted multiple items for input item {input_item}, only the first will be processed."
                            )

                        item = runner_result.media_items[0]
                        run_at = runner_result.run_at

                        if not cancellation_event.is_set():
                            # Update parent item based on type
                            # Use propagate_down=False to prevent recursive show->season->episode updates
                            # which cause Postgres deadlocks when many episodes finish concurrently
                            if isinstance(input_item, Episode):
                                input_item.parent.parent.store_state(
                                    propagate_down=False
                                )
                                input_item.parent.store_state(propagate_down=False)
                                item.store_state(propagate_down=False)
                            elif isinstance(input_item, Season):
                                input_item.parent.store_state(propagate_down=False)
                                item.store_state(propagate_down=False)
                            else:
                                item.store_state(propagate_down=False)

                            try:
                                from program.contracts.operation_ledger import (
                                    enqueue_operation,
                                )

                                enqueue_operation(
                                    session=session,
                                    operation_type=f"service.{_svc.lower()}",
                                    media_item_id=item.id,
                                    payload={
                                        "service": _svc,
                                        "state": str(getattr(item, "state", None)),
                                        "item_id": item.id,
                                    },
                                )
                            except Exception as outbox_err:
                                logger.debug(
                                    f"Outbox enqueue skipped for item {item.id}: {outbox_err}"
                                )

                            logger.trace(
                                f"{_svc} item={event.item_id}: session.commit START"
                            )
                            _t4 = time.monotonic()
                            session.commit()
                            _t5 = time.monotonic()
                            logger.trace(
                                f"{_svc} item={event.item_id}: session.commit END ({_t5 - _t4:.2f}s)"
                            )

                        if run_at:
                            return (item.id, run_at)

                        return item.id

            if event.content_item:
                runner_result = next(fn(event.content_item), None)

                if runner_result is None:
                    msg = event.content_item.log_string or event.content_item.imdb_id

                    logger.debug(f"Unable to index {msg}")

                    return None

                if len(runner_result.media_items) > 1:
                    logger.warning(
                        f"Service {service.__class__.__name__} emitted multiple items for input item {event.content_item}, only the first will be processed."
                    )

                indexed_item = runner_result.media_items[0]

                # Idempotent insert: skip if any known ID already exists
                if item_exists_by_any_id(
                    item_id=indexed_item.id,
                    tvdb_id=indexed_item.tvdb_id,
                    tmdb_id=indexed_item.tmdb_id,
                    imdb_id=indexed_item.imdb_id,
                    session=session,
                    item_type=indexed_item.type,
                ):
                    logger.debug(
                        f"Item with ID {indexed_item.id} already exists, skipping save"
                    )

                    return indexed_item.id

                def _is_unique_violation(exc: IntegrityError) -> bool:
                    pgcode = getattr(exc.orig, "pgcode", None)
                    if pgcode == "23505":
                        return True
                    err_text = str(exc).lower()
                    return (
                        "unique constraint" in err_text or "duplicate key" in err_text
                    )

                indexed_item.store_state()

                session.add(indexed_item)
                try:
                    # Flush before outbox enqueue so indexed_item.id is populated and unique races abort early
                    session.flush()
                except IntegrityError as e:
                    if _is_unique_violation(e):
                        logger.debug(
                            f"Item ({indexed_item.log_string}) already exists during flush, skipping"
                        )
                        session.rollback()
                        return None
                    raise

                if not cancellation_event.is_set():
                    try:
                        from program.contracts.operation_ledger import enqueue_operation

                        enqueue_operation(
                            session=session,
                            operation_type=f"service.{service.__class__.__name__.lower()}",
                            media_item_id=indexed_item.id,
                            payload={
                                "service": service.__class__.__name__,
                                "state": str(getattr(indexed_item, "state", None)),
                                "item_id": indexed_item.id,
                            },
                        )
                    except Exception as outbox_err:
                        logger.debug(
                            f"Outbox enqueue skipped for content item {indexed_item.id}: {outbox_err}"
                        )

                    try:
                        session.commit()
                    except IntegrityError as e:
                        if _is_unique_violation(e):
                            logger.debug(
                                f"Item with ID {event.item_id} was added by another process, skipping"
                            )

                            session.rollback()

                            return None

                        raise

                return indexed_item.id
    else:
        # Content services dont pass events
        runner_result = next(fn(None), None)

        if runner_result:
            for item in runner_result.media_items:
                program.em.add_item(item, service=service.__class__.__name__)

    return None


def hard_reset_database() -> None:
    """Resets the database to a fresh state while maintaining migration capability."""

    logger.log("DATABASE", "Starting Hard Reset of Database")

    # Store current alembic version before reset
    current_version = None

    try:
        with db.engine.connect() as connection:
            result = connection.execute(text("SELECT version_num FROM alembic_version"))
            current_version = result.scalar()
    except Exception:
        pass

    with db.engine.connect() as connection:
        # Ensure we're in AUTOCOMMIT mode for PostgreSQL schema operations
        connection = connection.execution_options(isolation_level="AUTOCOMMIT")

        try:
            # Terminate existing connections for PostgreSQL
            if db.engine.name == "postgresql":
                connection.execute(
                    text(
                        """
                            SELECT pg_terminate_backend(pid)
                            FROM pg_stat_activity
                            WHERE datname = current_database()
                            AND pid <> pg_backend_pid()
                        """
                    )
                )

                # Drop and recreate schema
                connection.execute(text("DROP SCHEMA public CASCADE"))
                connection.execute(text("CREATE SCHEMA public"))
                connection.execute(text("GRANT ALL ON SCHEMA public TO public"))
                logger.log("DATABASE", "Schema reset complete")

            # For SQLite, drop all tables
            elif db.engine.name == "sqlite":
                connection.execute(text("PRAGMA foreign_keys = OFF"))

                tables = (
                    connection.execute(
                        text("SELECT name FROM sqlite_master WHERE type='table'")
                    )
                    .scalars()
                    .all()
                )

                for table in tables:
                    connection.execute(text(f"DROP TABLE IF EXISTS {table}"))

                connection.execute(text("PRAGMA foreign_keys = ON"))
                logger.log("DATABASE", "All tables dropped")

            # Recreate all tables
            get_base_metadata().create_all(connection)

            logger.log("DATABASE", "All tables recreated")

            # If we had a previous version, restore it
            if current_version:
                connection.execute(
                    text(
                        "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"
                    )
                )
                connection.execute(
                    text("INSERT INTO alembic_version (version_num) VALUES (:version)"),
                    {"version": current_version},
                )
                logger.log(
                    "DATABASE", f"Restored alembic version to: {current_version}"
                )
            else:
                # Stamp with head version if no previous version
                import alembic.command
                import alembic.config

                from program.utils import root_dir

                alembic_cfg = alembic.config.Config(root_dir / "src" / "alembic.ini")
                alembic.command.stamp(alembic_cfg, "head")

                logger.log("DATABASE", "Database stamped with head revision")

        except Exception as e:
            logger.error(f"Error during database reset: {str(e)}")
            raise

    logger.log("DATABASE", "Hard Reset Complete")

    # Verify database state
    try:
        with db.engine.connect() as connection:
            inspector = inspect(db.engine)
            all_tables = inspector.get_table_names()
            logger.log("DATABASE", f"Verified tables: {', '.join(all_tables)}")

            result = connection.execute(text("SELECT version_num FROM alembic_version"))
            version = result.scalar()
            logger.log("DATABASE", f"Verified alembic version: {version}")

    except Exception as e:
        logger.error(f"Error verifying database state: {str(e)}")
        raise


# Hard Reset Database
reset = os.getenv("HARD_RESET", None)

if reset is not None and reset.lower() in ["true", "1"]:
    hard_reset_database()
    import sys

    sys.exit(0)
