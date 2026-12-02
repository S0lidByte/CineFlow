"""MediaItem class"""

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Self, TypeVar, cast

import sqlalchemy
from kink import di
from loguru import logger
from sqlalchemy import Dialect, Index, TypeDecorator, text
from sqlalchemy.orm import (
    Mapped,
    MappedAsDataclass,
    mapped_column,
    object_session,
    relationship,
    validates,
)
from sqlalchemy.orm.exc import DetachedInstanceError

from program.apis.tvdb_api import SeriesRelease
from program.db.base_model import Base
from program.db.db import db_session
from program.media.media_entry import MediaEntry
from program.media.models import ActiveStream
from program.media.state import States
from program.media.subtitle_entry import SubtitleEntry

from .stream import Stream, StreamBlacklistRelation

if TYPE_CHECKING:
    from program.media.filesystem_entry import FilesystemEntry


TMediaItem = TypeVar("TMediaItem", bound="MediaItem")


def _dedupe_stream_list_in_place(items: list[Stream]) -> None:
    """Deduplicate stream objects in-place by stream id/infohash while preserving order."""

    seen_ids = set[int]()
    seen_hashes = set[str]()
    unique_items: list[Stream] = []

    for stream in items:
        stream_id = getattr(stream, "id", None)
        infohash = getattr(stream, "infohash", None)

        if stream_id is not None:
            if stream_id in seen_ids:
                continue
            seen_ids.add(stream_id)

        if infohash:
            if infohash in seen_hashes:
                continue
            seen_hashes.add(infohash)

        unique_items.append(stream)

    if len(unique_items) != len(items):
        items[:] = unique_items


class MediaItem(MappedAsDataclass, Base, kw_only=True):
    """MediaItem class"""

    class ActiveStreamDecorator(TypeDecorator[ActiveStream]):
        """Custom SQLAlchemy type decorator for ActiveStream JSON serialization"""

        impl = sqlalchemy.JSON
        cache_ok = True

        def process_bind_param(self, value: ActiveStream | None, dialect: Dialect):
            if value is None:
                return None

            return value.model_dump()

        def process_result_value(self, value: dict[str, Any] | None, dialect: Dialect):
            if value is None:
                return None

            return ActiveStream.model_validate(value)

    __tablename__ = "MediaItem"

    id: Mapped[int] = mapped_column(sqlalchemy.Integer, primary_key=True)
    imdb_id: Mapped[str | None]
    tvdb_id: Mapped[str | None]
    tmdb_id: Mapped[str | None]
    title: Mapped[str]
    poster_path: Mapped[str | None]
    type: Mapped[Literal["episode", "season", "show", "movie", "mediaitem"]] = (
        mapped_column(nullable=False)
    )
    requested_at: Mapped[datetime | None] = mapped_column(
        sqlalchemy.DateTime,
        default_factory=datetime.now,
    )
    requested_by: Mapped[str | None]
    requested_id: Mapped[int | None]
    indexed_at: Mapped[datetime | None]
    scraped_at: Mapped[datetime | None]
    scraped_times: Mapped[int] = mapped_column(sqlalchemy.Integer, default=0)
    active_stream: Mapped[ActiveStream | None] = mapped_column(
        ActiveStreamDecorator,
        default=None,
    )
    streams: Mapped[list[Stream]] = relationship(
        secondary="StreamRelation",
        back_populates="parents",
        lazy="selectin",
        cascade="all",
    )
    blacklisted_streams: Mapped[list[Stream]] = relationship(
        secondary="StreamBlacklistRelation",
        back_populates="blacklisted_parents",
        lazy="selectin",
        cascade="all",
    )

    aliases: Mapped[dict[str, list[str]] | None] = mapped_column(
        sqlalchemy.JSON,
        default=None,
    )
    is_anime: Mapped[bool | None] = mapped_column(sqlalchemy.Boolean, default=False)
    network: Mapped[str | None]
    country: Mapped[str | None]
    language: Mapped[str | None]
    aired_at: Mapped[datetime | None]
    year: Mapped[int | None]
    genres: Mapped[list[str] | None] = mapped_column(sqlalchemy.JSON, nullable=True)

    # Rating metadata (normalized for filtering)

    ## 0.0-10.0 scale (TMDB vote_average)
    rating: Mapped[float | None]

    ## US content rating (G, PG, PG-13, R, NC-17, TV-Y, TV-PG, TV-14, TV-MA, etc.)
    content_rating: Mapped[str | None]

    ## Runtime in minutes (TMDB movie runtime / TVDB episode or series average).
    ## Used by optional debrid average-bitrate floors.
    runtime: Mapped[float | None] = mapped_column(sqlalchemy.Float, default=None)

    updated: Mapped[bool | None] = mapped_column(sqlalchemy.Boolean, default=False)
    guid: Mapped[str | None]
    overseerr_id: Mapped[int | None]
    last_state: Mapped[States | None] = mapped_column(
        sqlalchemy.Enum(States), default=States.Unknown
    )
    state_before_pause: Mapped[States | None] = mapped_column(
        sqlalchemy.Enum(States), default=None
    )
    filesystem_entries: Mapped[list["FilesystemEntry"]] = relationship(
        "FilesystemEntry",
        back_populates="media_item",
        lazy="selectin",
        cascade="all, delete-orphan",
    )
    subtitles: Mapped[list[SubtitleEntry]] = relationship(
        SubtitleEntry,
        back_populates="media_item",
        lazy="selectin",
        cascade="all, delete-orphan",
        overlaps="filesystem_entries",
    )
    failed_attempts: Mapped[int] = mapped_column(sqlalchemy.Integer, default=0)

    __mapper_args__ = {
        "polymorphic_identity": "mediaitem",
        "polymorphic_on": "type",
    }

    __table_args__ = (
        Index("ix_mediaitem_type", "type"),
        Index("ix_mediaitem_requested_by", "requested_by"),
        Index("ix_mediaitem_title", "title"),
        Index("ix_mediaitem_poster_path", "poster_path"),
        Index("ix_mediaitem_imdb_id", "imdb_id"),
        Index("ix_mediaitem_tvdb_id", "tvdb_id"),
        Index("ix_mediaitem_tmdb_id", "tmdb_id"),
        Index("ix_mediaitem_network", "network"),
        Index("ix_mediaitem_country", "country"),
        Index("ix_mediaitem_language", "language"),
        Index("ix_mediaitem_aired_at", "aired_at"),
        Index("ix_mediaitem_year", "year"),
        Index("ix_mediaitem_rating", "rating"),
        Index("ix_mediaitem_content_rating", "content_rating"),
        Index("ix_mediaitem_overseerr_id", "overseerr_id"),
        Index("ix_mediaitem_type_aired_at", "type", "aired_at"),  # Composite index
        Index(
            "ux_mediaitem_type_tmdb_id",
            "type",
            "tmdb_id",
            unique=True,
            postgresql_where=text(
                "tmdb_id IS NOT NULL AND tmdb_id != '' AND type IN ('movie', 'show')"
            ),
            sqlite_where=text(
                "tmdb_id IS NOT NULL AND tmdb_id != '' AND type IN ('movie', 'show')"
            ),
        ),
        Index(
            "ux_mediaitem_type_tvdb_id",
            "type",
            "tvdb_id",
            unique=True,
            postgresql_where=text(
                "tvdb_id IS NOT NULL AND tvdb_id != '' AND type IN ('movie', 'show')"
            ),
            sqlite_where=text(
                "tvdb_id IS NOT NULL AND tvdb_id != '' AND type IN ('movie', 'show')"
            ),
        ),
        Index(
            "ux_mediaitem_type_imdb_id",
            "type",
            "imdb_id",
            unique=True,
            postgresql_where=text(
                "imdb_id IS NOT NULL AND imdb_id != '' AND type IN ('movie', 'show')"
            ),
            sqlite_where=text(
                "imdb_id IS NOT NULL AND imdb_id != '' AND type IN ('movie', 'show')"
            ),
        ),
    )

    def __init__(self, item: dict[str, Any] | None) -> None:
        if item is None:
            return

        self.requested_at = item.get("requested_at", datetime.now())
        self.requested_by = item.get("requested_by")
        self.requested_id = item.get("requested_id")

        self.indexed_at = None

        self.scraped_at = None
        self.scraped_times = 0
        self.streams = []
        self.blacklisted_streams = []

        # Media related
        self.title = item.get("title", "")
        self.poster_path = item.get("poster_path")
        self.imdb_id = item.get("imdb_id")
        self.tvdb_id = item.get("tvdb_id")
        self.tmdb_id = item.get("tmdb_id")
        self.network = item.get("network")
        self.country = item.get("country")
        self.language = item.get("language")
        self.aired_at = item.get("aired_at")
        self.year = item.get("year")
        self.genres = item.get("genres", None)
        self.aliases = item.get("aliases", {})
        self.is_anime = item.get("is_anime", False)
        self.rating = item.get("rating")
        self.content_rating = item.get("content_rating")
        self.runtime = item.get("runtime")

        # Media server related
        self.updated = item.get("updated", False)
        self.guid = item.get("guid")

        # Overseerr related
        self.overseerr_id = item.get("overseerr_id")

        # Post-processing
        self.subtitles = item.get("subtitles", [])

    def store_state(
        self,
        given_state: States | None = None,
        propagate_down: bool = False,
    ) -> tuple[States | None, States]:
        """Store the state of the item and notify about state changes."""

        previous_state = self.last_state
        new_state = given_state or self.state
        self.last_state = new_state

        # Check transition matrix validity and log diagnostic warning if non-standard
        if previous_state and previous_state != new_state:
            from program.media.state_matrix import can_transition

            if not can_transition(previous_state, new_state):
                from program.utils.logging import format_state

                logger.opt(colors=True).warning(
                    f"Non-standard state transition detected: {format_state(previous_state)} -> {format_state(new_state)} for {{}}",
                    self.log_string,
                )

            try:
                from program.program import Program

                services = di[Program].services

                if services and hasattr(services, "notifications"):
                    services.notifications.run(
                        item=self,
                        previous_state=previous_state,
                        new_state=new_state,
                    )
            except Exception as e:
                # Fallback: log error but don't break state storage
                logger.debug(f"Failed to send state change notification: {e}")

        return (previous_state, new_state)

    def blacklist_active_stream(self) -> bool:
        """Blacklist the currently active stream for this item."""

        if not self.active_stream:
            logger.debug(f"No active stream for {self.log_string}, will not blacklist")
            return False

        def find_and_blacklist_stream(streams: list[Stream]) -> bool:
            stream = next(
                (
                    s
                    for s in streams
                    if self.active_stream and s.infohash == self.active_stream.infohash
                ),
                None,
            )

            if stream:
                self.blacklist_stream(stream)

                from program.utils.logging import format_blacklisted

                logger.opt(colors=True).debug(
                    f"{format_blacklisted('Blacklisted')} stream {{}} for {{}}",
                    stream.infohash,
                    self.log_string,
                )

                return True

            return False

        if find_and_blacklist_stream(self.streams):
            return True

        if isinstance(self, Episode) or getattr(self, "type", None) == "episode":
            parent = getattr(self, "parent", None)
            if parent:
                parent_streams = cast(list[Stream], getattr(parent, "streams", []))
                if find_and_blacklist_stream(parent_streams):
                    return True

                grandparent = getattr(parent, "parent", None)
                if grandparent:
                    grandparent_streams = cast(
                        list[Stream], getattr(grandparent, "streams", [])
                    )
                    if find_and_blacklist_stream(grandparent_streams):
                        return True

        logger.debug(
            f"Unable to find stream from item hierarchy for {self.log_string}, will not blacklist"
        )
        return False

    def get_all_streams(self, include_blacklisted: bool = False) -> list[Stream]:
        """Return streams owned by this item and each of its ancestors."""

        streams: list[Stream] = []
        item: "MediaItem | None" = self
        while item is not None:
            streams.extend(item.streams)
            if include_blacklisted:
                streams.extend(item.blacklisted_streams)
            item = getattr(item, "parent", None)
        return streams

    def get_stream_owner(
        self,
        stream_id: int | None = None,
        infohash: str | None = None,
    ) -> "MediaItem | None":
        """Resolve the hierarchy item that owns a stream by ID or infohash."""

        if stream_id is None and infohash is None:
            raise ValueError("stream_id or infohash is required")

        item: "MediaItem | None" = self
        while item is not None:
            if any(
                (stream_id is not None and stream.id == stream_id)
                or (infohash is not None and stream.infohash == infohash)
                for stream in (*item.streams, *item.blacklisted_streams)
            ):
                return item
            item = getattr(item, "parent", None)
        return None

    def blacklist_stream(self, stream: Stream) -> bool:
        """Blacklist a stream on this item or its hierarchy owner.

        Episode blacklists are strictly scoped to the episode itself, ensuring
        parent season packs and sibling episodes are never tainted by an episode failure.
        """
        if isinstance(self, Episode) or getattr(self, "type", None) == "episode":
            target = self
        else:
            owner = MediaItem.get_stream_owner(
                self, stream_id=stream.id, infohash=stream.infohash
            )
            target = owner if owner is not None else self

        _dedupe_stream_list_in_place(target.streams)
        _dedupe_stream_list_in_place(target.blacklisted_streams)

        if stream in target.streams:
            target.streams.remove(stream)

        if stream in target.blacklisted_streams:
            return True

        session = object_session(target)
        stream_id = getattr(stream, "id", None)
        item_id = getattr(target, "id", None)
        if session is not None and stream_id is not None and item_id is not None:
            existing = (
                session.query(StreamBlacklistRelation.id)
                .filter_by(media_item_id=item_id, stream_id=stream_id)
                .first()
            )
            if existing is not None:
                session.expire(target, ["blacklisted_streams"])
                return True

        target.blacklisted_streams.append(stream)
        from program.utils.logging import format_blacklisted

        logger.opt(colors=True).debug(
            f"{format_blacklisted('Blacklisted')} stream {{}} for {{}}",
            stream.infohash,
            target.log_string,
        )
        return True

    def unblacklist_stream(self, stream: Stream) -> None:
        """Unblacklist a stream on this item or its hierarchy owner."""

        if stream in self.blacklisted_streams:
            target = self
        else:
            owner = MediaItem.get_stream_owner(
                self, stream_id=stream.id, infohash=stream.infohash
            )
            target = owner if owner is not None else self

        _dedupe_stream_list_in_place(target.streams)
        _dedupe_stream_list_in_place(target.blacklisted_streams)

        if stream in target.blacklisted_streams:
            target.blacklisted_streams.remove(stream)

            if stream not in target.streams:
                target.streams.append(stream)

            logger.opt(colors=True).debug(
                "<fg #34D399>Unblacklisted</fg #34D399> stream {} for {}",
                stream.infohash,
                target.log_string,
            )

    def schedule(
        self,
        run_at: datetime,
        task_type: str = "episode_release",
        *,
        offset_seconds: int | None = None,
        reason: str | None = None,
    ) -> bool:
        """
        Schedule a task for this item at a specific time.

        Creates a ScheduledTask row (idempotent via unique index).
        Opens its own session (session-per-request).
        """

        from sqlalchemy.exc import IntegrityError

        from program.scheduling.models import ScheduledStatus, ScheduledTask

        if not self.id:
            logger.error("Cannot schedule task for unsaved item (missing id)")
            return False

        try:
            # Defensive: avoid scheduling in the past
            if run_at <= datetime.now():
                logger.debug(
                    f"Refusing to schedule past/now task for {self.log_string} at {run_at.isoformat()} [{task_type}]"
                )
                return False
        except Exception:
            pass

        payload = {
            "item_id": int(self.id),
            "task_type": task_type,
            "scheduled_for": run_at,
            "status": ScheduledStatus.Pending,
            "offset_seconds": offset_seconds,
            "reason": reason,
        }

        try:
            with db_session() as session:
                st = ScheduledTask(**payload)
                session.add(st)
                session.commit()
                logger.info(
                    f"Scheduled {task_type} for {self.log_string} at {run_at.isoformat()} (offset={offset_seconds})"
                )
                return True
        except IntegrityError:
            logger.debug(
                f"Schedule already exists for item {self.id} at {run_at.isoformat()} [{task_type}]"
            )
            return False
        except Exception as e:
            logger.error(f"Failed to schedule task for {self.log_string}: {e}")
            return False

    @property
    def is_released(self) -> bool:
        """Check if an item has been released."""

        if not self.aired_at:
            return False

        return self.aired_at and self.aired_at <= datetime.now()

    @property
    def state(self) -> States:
        return self._determine_state()

    def _determine_state(self) -> States:
        if self.last_state == States.Paused:
            return States.Paused

        if self.last_state == States.Failed:
            return States.Failed

        if self.updated:
            return States.Completed
        elif self.available_in_vfs:
            # Consider Symlinked (available) when VFS has the entry mounted
            return States.Symlinked
        elif self.filesystem_entry:
            # Downloaded if we have filesystem_entry (from downloader)
            return States.Downloaded
        elif self.is_scraped():
            return States.Scraped
        elif self.title and self.is_released:
            return States.Indexed
        elif self.title:
            return States.Unreleased
        elif (self.imdb_id or self.tmdb_id or self.tvdb_id) and self.requested_by:
            return States.Requested

        return States.Unknown

    def is_scraped(self) -> bool:
        """Check if the item has been scraped."""

        try:
            return len(self.streams) > 0 and any(
                stream not in self.blacklisted_streams for stream in self.streams
            )
        except DetachedInstanceError:
            return False
        except Exception:
            return False

    def to_dict(self) -> dict[str, Any]:
        """Convert item to dictionary (API response)"""

        # Pre-cache type to avoid repeated isinstance/type checks
        my_type = self.type
        parent_title = self.title
        season_number = None
        episode_number = None

        # Avoid repeated attribute access by taking locals
        imdb_id = self.imdb_id
        tvdb_id = self.tvdb_id
        tmdb_id = self.tmdb_id

        parent_ids = {
            "imdb_id": imdb_id,
            "tvdb_id": tvdb_id,
            "tmdb_id": tmdb_id,
        }

        if my_type == "season":
            season = cast("Season", self)
            parent = season.parent
            parent_title = parent.title
            season_number = season.number
            parent_ids = {
                "imdb_id": parent.imdb_id,
                "tvdb_id": parent.tvdb_id,
                "tmdb_id": parent.tmdb_id,
            }
        elif my_type == "episode":
            episode = cast("Episode", self)
            parent_season = episode.parent
            parent_show = parent_season.parent
            parent_title = parent_show.title
            season_number = parent_season.number
            episode_number = episode.number
            parent_ids = {
                "imdb_id": parent_show.imdb_id,
                "tvdb_id": parent_show.tvdb_id,
                "tmdb_id": parent_show.tmdb_id,
            }

        data = {
            "id": str(self.id),
            "title": self.title,
            "poster_path": self.poster_path,
            "type": my_type,
            "parent_title": parent_title,
            "season_number": season_number,
            "episode_number": episode_number,
            "imdb_id": imdb_id,
            "tvdb_id": tvdb_id,
            "tmdb_id": tmdb_id,
            "parent_ids": parent_ids,
            "state": (self.last_state.name if self.last_state else self.state.name),
            "aired_at": str(self.aired_at) if self.aired_at else None,
            "genres": self.genres,
            "is_anime": bool(self.is_anime),
            "guid": self.guid,
            "rating": self.rating,
            "content_rating": self.content_rating,
            "requested_at": str(self.requested_at) if self.requested_at else None,
            "requested_by": self.requested_by,
            "scraped_at": str(self.scraped_at) if self.scraped_at else None,
            "scraped_times": self.scraped_times,
        }

        return data

    def to_extended_dict(
        self,
        with_streams: bool = False,
    ) -> dict[str, Any]:
        """Convert item to extended dictionary (API response)"""

        extended_dict = self.to_dict()
        my_type = self.type

        if my_type == "show":
            extended_dict["seasons"] = [
                season.to_extended_dict(with_streams=with_streams)
                for season in cast("Show", self).seasons
            ]
        elif my_type == "season":
            extended_dict["episodes"] = [
                episode.to_extended_dict(with_streams=with_streams)
                for episode in cast("Season", self).episodes
            ]

        extended_dict["language"] = self.language
        extended_dict["country"] = self.country
        extended_dict["network"] = self.network

        if with_streams:
            extended_dict["streams"] = [stream.to_dict() for stream in self.streams]
            extended_dict["blacklisted_streams"] = [
                stream.to_dict() for stream in self.blacklisted_streams
            ]
            extended_dict["active_stream"] = self.active_stream

        extended_dict["number"] = (
            getattr(self, "number", None) if my_type in ("episode", "season") else None
        )
        extended_dict["is_anime"] = bool(self.is_anime)

        # Optimize filesystem/media entry access
        m_entry = self.media_entry
        if m_entry:
            extended_dict["filesystem_entry"] = m_entry.to_dict()
            # Cache model_dump to avoid expensive re-serialization of Pydantic model
            # if multiple parts of the frontend/API try to access it
            extended_dict["media_metadata"] = m_entry.media_metadata
        else:
            extended_dict["filesystem_entry"] = None
            extended_dict["media_metadata"] = None

        # Efficiently collect subtitles
        sub_list = [subtitle.to_dict() for subtitle in self.subtitles]

        # Include embedded subtitles from media_metadata if available
        if m_entry and m_entry.media_metadata:
            embedded_subs = m_entry.media_metadata.subtitle_tracks
            if embedded_subs:
                # model_dump() is expensive, but here we only do it for entries that actually have them
                sub_list.extend([sub.model_dump() for sub in embedded_subs])

        extended_dict["subtitles"] = sub_list

        return extended_dict

    def __iter__(self):
        for attr, _ in vars(self).items():
            yield attr

    def __eq__(self, other: object):
        if type(other) == type(self):
            return self.id == other.id

        return False

    def _copy_common_attributes(self, other: "MediaItem") -> None:
        """Copy common attributes from another MediaItem."""

        self.id = other.id

    def get(self, key: str, default: Any = None):
        """Get item attribute"""

        return getattr(self, key, default)

    def set(self, key: str, value: Any):
        """Set item attribute"""

        _set_nested_attr(self, key, value)

    @property
    def top_title(self) -> str:
        """
        Return the top-level title for this media item.

        Returns:
            str: The show's title for seasons and episodes (parent for season, grandparent for episode); otherwise the item's own title.
        """

        my_type = self.type
        if my_type == "season":
            return cast("Season", self).parent.title
        elif my_type == "episode":
            return cast("Episode", self).parent.parent.title
        else:
            return self.title

    # Filesystem entry properties
    @property
    def filesystem_entry(self) -> "FilesystemEntry | None":
        """
        Return the first filesystem entry for this media item to preserve backward compatibility.

        Returns:
            The first `FilesystemEntry` instance if any exist, otherwise `None`.
        """

        entries = self.filesystem_entries
        return entries[0] if entries else None

    @property
    def media_entry(self) -> "MediaEntry | None":
        """
        Return the first MediaEntry for this media item, if any.

        Returns:
            The first `MediaEntry` instance if any exist, otherwise `None`.
        """

        # Avoid repeated filtering if possible (though we don't have a good place for a long-lived cache here)
        # Optimized list comprehension/generator
        for entry in self.filesystem_entries:
            if isinstance(entry, MediaEntry):
                return entry
        return None

    @property
    def available_in_vfs(self) -> bool:
        """
        Indicates whether any filesystem entry for this media item is available in the mounted VFS.

        Returns:
            `true` if at least one associated filesystem entry is available in the mounted VFS, `false` otherwise.
        """

        return (
            any(fe.available_in_vfs for fe in self.filesystem_entries)
            if self.filesystem_entries
            else False
        )

    def get_top_imdb_id(self) -> str | None:
        """
        Return the IMDb identifier for the top-level item in the hierarchy.

        Returns:
            imdb_id (str | None): IMDb identifier string from the show (top-level) when this item is a season or episode; otherwise the item's own `imdb_id`. May be `None` if no identifier is set.
        """

        if isinstance(self, Season):
            return self.parent.imdb_id
        elif isinstance(self, Episode):
            return self.parent.parent.imdb_id

        return self.imdb_id

    def get_aliases(self) -> dict[str, list[str]] | None:
        """Get the aliases of the item."""

        if isinstance(self, Season):
            return self.parent.aliases
        elif isinstance(self, Episode):
            return self.parent.parent.aliases
        else:
            return self.aliases

    def __hash__(self):
        return hash(self.id)

    def reset(self):
        """
        Reset this item's internal state and recursively reset child items when applicable.

        For a show, resets all seasons and their episodes; for a season, resets its episodes. After child resets, resets this item and updates its stored state.
        """

        if isinstance(self, Show):
            for season in self.seasons:
                for episode in season.episodes:
                    episode._reset()

                season._reset()
        elif isinstance(self, Season):
            for episode in self.episodes:
                episode._reset()

        self._reset()
        self.store_state()

    def prepare_for_automatic_rescrape(self, blacklist: bool = True) -> None:
        """
        Tear down VFS/download state after an automatic dead-link removal.

        When ``blacklist`` is True, blacklists the active stream and keeps existing
        ``blacklisted_streams`` so scrapers and the downloader do not immediately retry
        the same dead torrent. When False (soft/inconclusive validate failures), clears
        the active stream without blacklisting.
        Unlike :meth:`reset`, this does not recurse into child seasons/episodes.
        """
        if blacklist:
            self.blacklist_active_stream()

        from program.program import riven

        if riven and riven.services:
            filesystem_service = riven.services.filesystem

            if filesystem_service and filesystem_service.riven_vfs:
                filesystem_service.riven_vfs.remove(self)

        self.filesystem_entries.clear()
        self.subtitles.clear()
        self.streams.clear()
        self.active_stream = None
        self.updated = False
        self.scraped_at = None
        self.scraped_times = 0
        self.failed_attempts = 0

        logger.info(
            f"Prepared {self.log_string} for automatic re-scrape after dead link "
            f"(blacklist={blacklist}, {len(self.blacklisted_streams)} stream(s) blacklisted)"
        )

    def _reset(self):
        """
        Reset the media item and its related associations to prepare for rescraping.

        Clears filesystem entries, subtitles, active and related streams, and resets
        scraping-related metadata (updated, scraped_at, scraped_times, failed_attempts).

        ORM cascade handles deletion of associated records. VFS sync is called to remove
        this item's nodes from the VFS tree (targeted removal, not full rebuild).

        Note: VFS sync is called BEFORE clearing entries so it can still access them
        to generate the paths to remove. The entries aren't committed yet, so they're
        still accessible in the session.
        """

        # Remove VFS nodes BEFORE clearing entries (so we can still access them)
        from program.program import riven

        if riven and riven.services:
            filesystem_service = riven.services.filesystem

            if filesystem_service and filesystem_service.riven_vfs:
                filesystem_service.riven_vfs.remove(self)

        # Clear filesystem entries - ORM automatically deletes orphaned entries
        self.filesystem_entries.clear()

        # Clear subtitles (event listener deletes files from disk on commit)
        self.subtitles.clear()

        # Clear streams using ORM relationship operations (database CASCADE handles orphans)
        self.streams.clear()
        self.blacklisted_streams.clear()
        self.active_stream = None

        # Reset scraping metadata and release sticky paused/failed states,
        # including descendants of an explicitly reset show or season.
        self.last_state = States.Unknown
        self.updated = False
        self.scraped_at = None
        self.scraped_times = 0
        self.failed_attempts = 0

        logger.debug(f"Item {self.log_string} has been reset")

    @property
    def log_string(self) -> str:
        if self.title:
            return self.title
        elif self.id:
            return f"Item ID {self.id}"
        elif self.tmdb_id and not self.imdb_id:
            return f"TMDB ID {self.tmdb_id}"
        elif self.tvdb_id and not self.tmdb_id:
            return f"TVDB ID {self.tvdb_id}"
        elif self.imdb_id and (not self.tmdb_id and not self.tvdb_id):
            return f"IMDB ID {self.imdb_id}"

        return "Unknown"

    def is_parent_blocked(self) -> bool:
        """Return True if self or any parent is paused using targeted lookups (no relationship refresh)."""

        if self.last_state == States.Paused:
            return True

        session = object_session(self)

        if session and session.is_active and isinstance(self, (Season, Episode)):
            session.refresh(self, ["parent"])

            if self.parent:
                return self.parent.is_parent_blocked()

        return False


class Movie(MediaItem):
    """Movie class"""

    __tablename__ = "Movie"

    id: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("MediaItem.id", ondelete="CASCADE"), primary_key=True
    )

    __mapper_args__ = {
        "polymorphic_identity": "movie",
        "polymorphic_load": "selectin",
    }

    def copy(self, other: "Self") -> Self:
        super()._copy_common_attributes(other)

        return self

    def __init__(self, item: dict[str, Any] | None = None):
        self.type = "movie"

        super().__init__(item)

    def __repr__(self):
        return f"Movie:{self.log_string}:{self.state.name}"

    def __hash__(self):
        return super().__hash__()


class Show(MediaItem):
    """Show class"""

    class SeriesReleaseDecorator(TypeDecorator[SeriesRelease]):
        """Custom SQLAlchemy type decorator for SeriesRelease JSON serialization"""

        impl = sqlalchemy.JSON
        cache_ok = True

        def process_bind_param(self, value: SeriesRelease | None, dialect: Dialect):
            if value is None:
                return None

            return value.model_dump()

        def process_result_value(self, value: dict[str, Any] | None, dialect: Dialect):
            if value is None:
                return None

            return SeriesRelease.model_validate(value)

    __tablename__ = "Show"

    id: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("MediaItem.id", ondelete="CASCADE"), primary_key=True
    )
    seasons: Mapped[list["Season"]] = relationship(
        back_populates="parent",
        foreign_keys="Season.parent_id",
        lazy="selectin",
        cascade="all, delete-orphan",
        order_by="Season.number",
    )
    tvdb_status: Mapped[str | None]
    release_data: Mapped[SeriesRelease] = mapped_column(SeriesReleaseDecorator)

    __mapper_args__ = {
        "polymorphic_identity": "show",
        "polymorphic_load": "selectin",
    }

    @property
    def top_parent(self) -> "Show":
        """Return the top-level parent"""

        return self

    def __init__(self, item: dict[str, Any] | None = None):
        self.type = "show"

        if item:
            self.locations = item.get("locations", [])
            self.seasons = item.get("seasons", [])

            release_data = item.get("release_data")

            if release_data:
                self.release_data = SeriesRelease.model_validate(release_data)

            self.tvdb_status = item.get("tvdb_status")

        super().__init__(item)

    def _determine_state(self):
        # An explicit pause on the show is authoritative over child-derived state.
        if self.last_state == States.Paused:
            return States.Paused

        if all(season.state == States.Paused for season in self.seasons):
            return States.Paused

        if all(season.state == States.Failed for season in self.seasons):
            return States.Failed

        if all(season.state == States.Completed for season in self.seasons):
            # Check TVDB status - only mark as Completed if the show has ended
            # If status is "Continuing" or "Upcoming", the show is still ongoing
            if self.tvdb_status and self.tvdb_status.lower() in [
                "continuing",
                "upcoming",
            ]:
                return States.Ongoing

            return States.Completed

        if any(
            season.state in [States.Ongoing, States.Unreleased]
            for season in self.seasons
        ):
            return States.Ongoing

        if any(
            season.state in (States.Completed, States.PartiallyCompleted)
            for season in self.seasons
        ):
            return States.PartiallyCompleted

        if any(season.state == States.Symlinked for season in self.seasons):
            return States.Symlinked

        if any(season.state == States.Downloaded for season in self.seasons):
            return States.Downloaded

        if self.is_scraped():
            return States.Scraped

        if any(season.state == States.Indexed for season in self.seasons):
            return States.Indexed

        if all(not season.is_released for season in self.seasons):
            return States.Unreleased

        if any(season.state == States.Requested for season in self.seasons):
            return States.Requested

        return States.Unknown

    def store_state(
        self,
        given_state: States | None = None,
        propagate_down: bool = False,
    ) -> tuple[States | None, States]:
        if given_state is not None or propagate_down:
            for season in self.seasons:
                season.store_state(given_state, propagate_down=propagate_down)

        return super().store_state(given_state, propagate_down=propagate_down)

    def __repr__(self):
        return f"Show:{self.log_string}:{self.state.name}"

    def __hash__(self):
        return super().__hash__()

    def copy(self, other: "Self") -> Self:
        super()._copy_common_attributes(other)

        self.seasons = []

        for season in other.seasons:
            new_season = Season().copy(season, False)
            new_season.parent = self
            self.seasons.append(new_season)

        return self

    def add_season(self, season: "Season"):
        """Add season to show"""

        if season.number not in [s.number for s in self.seasons]:
            self.seasons.append(season)
            season.parent = self
            self.seasons = sorted(self.seasons, key=lambda s: s.number)

    def get_absolute_episode(
        self,
        episode_number: int,
        season_number: int | None = None,
        *,
        allow_absolute_fallback: bool = False,
    ) -> "Episode | None":
        """Get the absolute episode number based on season and episode."""

        if not episode_number or episode_number <= 0:
            return None

        if season_number is not None:
            season = next((s for s in self.seasons if s.number == season_number), None)

            if season:
                episode = next(
                    (e for e in season.episodes if e.number == episode_number), None
                )
                if episode:
                    return episode

            if not allow_absolute_fallback:
                return None

        episode_count = 0

        numbered_seasons = [
            (s_num, s)
            for s in self.seasons
            if isinstance((s_num := cast("int | None", s.number)), int) and s_num > 0
        ]
        for _, season in sorted(numbered_seasons, key=lambda pair: pair[0]):
            numbered_episodes = [
                (e_num, e)
                for e in season.episodes
                if isinstance((e_num := cast("int | None", e.number)), int)
            ]
            for _, episode in sorted(numbered_episodes, key=lambda pair: pair[0]):
                episode_count += 1

                if episode_count == episode_number:
                    return episode

        return None


class Season(MediaItem):
    """Season class"""

    __tablename__ = "Season"

    id: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("MediaItem.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(
        sqlalchemy.Integer,
    )
    parent_id: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("Show.id", ondelete="CASCADE"), use_existing_column=True
    )
    parent: Mapped["Show"] = relationship(
        lazy="selectin",
        back_populates="seasons",
        foreign_keys="Season.parent_id",
    )
    episodes: Mapped[list["Episode"]] = relationship(
        back_populates="parent",
        foreign_keys="Episode.parent_id",
        lazy="selectin",
        cascade="all, delete-orphan",
        order_by="Episode.number",
    )
    __mapper_args__ = {
        "polymorphic_identity": "season",
        "polymorphic_load": "selectin",
    }

    @property
    def top_parent(self) -> "Show":
        """Return the top-level parent"""

        return self.parent

    def store_state(
        self,
        given_state: States | None = None,
        propagate_down: bool = False,
    ) -> tuple[States | None, States]:
        if given_state is not None or propagate_down:
            for episode in self.episodes:
                episode.store_state(given_state, propagate_down=propagate_down)

        return super().store_state(given_state, propagate_down=propagate_down)

    def __init__(self, item: dict[str, Any] | None = None):
        self.type = "season"

        if item:
            if number := item.get("number", None):
                self.number = number

            self.episodes = item.get("episodes", [])

        super().__init__(item)

    def _determine_state(self):
        # An explicit pause on the season is authoritative over child-derived state.
        if self.last_state == States.Paused:
            return States.Paused

        if len(self.episodes) > 0:
            if all(episode.state == States.Paused for episode in self.episodes):
                return States.Paused

            if all(episode.state == States.Failed for episode in self.episodes):
                return States.Failed

            if all(episode.state == States.Completed for episode in self.episodes):
                return States.Completed

            if any(episode.state == States.Unreleased for episode in self.episodes):
                if any(episode.state != States.Unreleased for episode in self.episodes):
                    return States.Ongoing

            if any(episode.state == States.Completed for episode in self.episodes):
                return States.PartiallyCompleted

            if any(episode.state == States.Symlinked for episode in self.episodes):
                return States.Symlinked

            if any(episode.state == States.Downloaded for episode in self.episodes):
                return States.Downloaded

            if self.is_scraped():
                return States.Scraped

            if any(episode.state == States.Indexed for episode in self.episodes):
                return States.Indexed

            if any(episode.state == States.Unreleased for episode in self.episodes):
                return States.Unreleased

            if any(episode.state == States.Requested for episode in self.episodes):
                return States.Requested

            return States.Unknown
        else:
            return States.Unreleased

    @property
    def is_released(self) -> bool:
        return any(episode.is_released for episode in self.episodes)

    def __getattribute__(self, name: str):
        """Override attribute access to inherit from parent show if not set"""

        # List of attributes that should be inherited from parent
        inherited_attrs = {
            "genres",
            "country",
            "network",
            "language",
            "is_anime",
            "rating",
            "content_rating",
            "poster_path",
            "runtime",
        }

        # Get the value normally first
        value = object.__getattribute__(self, name)

        # If it's an inherited attribute and the value is empty/None, try to get from parent
        if name in inherited_attrs and not value:
            try:
                return getattr(self.parent, name, value)
            except AttributeError:
                pass

        return value

    def __repr__(self):
        return f"Season:{self.number}:{self.state.name}"

    def __hash__(self):
        return super().__hash__()

    @validates("number")
    def validate_number(self, _: str, value: int) -> int:
        if value <= 0:
            raise ValueError("Season number must be a positive integer")

        return value

    def copy(self, other: "Self", copy_parent: bool = True) -> Self:
        super()._copy_common_attributes(other)

        for episode in other.episodes:
            new_episode = Episode().copy(episode, False)
            new_episode.parent = self
            self.episodes.append(new_episode)

        self.number = other.number

        if copy_parent and other.parent:
            self.parent = Show().copy(other.parent)

        return self

    def add_episode(self, episode: "Episode"):
        """Add episode to season"""

        if episode.number in [e.number for e in self.episodes]:
            return

        self.episodes.append(episode)
        episode.parent = self
        self.episodes = sorted(self.episodes, key=lambda e: e.number)

    @property
    def log_string(self):
        try:
            return self.parent.log_string + " S" + str(self.number).zfill(2)
        except DetachedInstanceError:
            return f"Season {self.number}"

    @property
    def top_title(self) -> str:
        """Get the top title of the season."""

        return self.parent.title


class Episode(MediaItem):
    """Episode class"""

    __tablename__ = "Episode"
    id: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("MediaItem.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int]
    parent_id: Mapped[int] = mapped_column(
        sqlalchemy.ForeignKey("Season.id", ondelete="CASCADE"), use_existing_column=True
    )
    parent: Mapped["Season"] = relationship(
        back_populates="episodes",
        foreign_keys="Episode.parent_id",
        lazy="selectin",
    )
    absolute_number: Mapped[int | None]

    __mapper_args__ = {
        "polymorphic_identity": "episode",
        "polymorphic_load": "selectin",
    }

    @validates("number")
    def validate_number(self, _: str, value: int) -> int:
        if value <= 0:
            raise ValueError("Episode number must be a positive integer")

        return value

    @property
    def top_parent(self) -> "Show":
        """Return the top-level parent"""

        return self.parent.parent

    def __init__(self, item: dict[str, Any] | None = None):
        self.type = "episode"

        if item:
            if number := item.get("number", None):
                self.number = number

        super().__init__(item)

    def __repr__(self):
        return f"Episode:{self.number}:{self.state.name}"

    def __hash__(self):
        return super().__hash__()

    def copy(self, other: "Self", copy_parent: bool = True) -> Self:
        super()._copy_common_attributes(other)

        self.number = other.number

        if copy_parent and other.parent:
            self.parent = Season().copy(other.parent)

        return self

    def __getattribute__(self, name: str):
        """Override attribute access to inherit from parent show (through season) if not set"""

        # List of attributes that should be inherited from parent show
        inherited_attrs = {
            "genres",
            "country",
            "network",
            "language",
            "is_anime",
            "rating",
            "content_rating",
            "poster_path",
            "runtime",
        }

        # Get the value normally first
        value = object.__getattribute__(self, name)

        # If it's an inherited attribute and the value is empty/None, try to get from parent show
        if name in inherited_attrs and not value:
            try:
                return getattr(self.parent.parent, name, value)
            except AttributeError:
                pass

        return value

    @property
    def log_string(self):
        try:
            return f"{self.parent.log_string}E{self.number:02}"
        except DetachedInstanceError:
            return f"Episode {self.number}"

    @property
    def top_title(self) -> str:
        return self.top_parent.title


def _set_nested_attr(obj: object, key: str, value: Any):
    if "." in key:
        current_key, rest_of_keys = key.split(".", 1)

        if not hasattr(obj, current_key):
            raise AttributeError(f"Object does not have the attribute '{current_key}'.")

        current_obj = getattr(obj, current_key)

        _set_nested_attr(current_obj, rest_of_keys, value)
    elif isinstance(obj, dict):
        obj[key] = value
    else:
        setattr(obj, key, value)


ProcessedItemType = Literal["movie", "show", "season", "episode"]
