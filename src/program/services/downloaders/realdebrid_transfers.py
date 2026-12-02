"""Real-Debrid transfer monitoring, correlation, and safe management service.

Provides cached access to Real-Debrid transfer lists and active counts, correlates transfers
with CineFlow MediaItems, Streams, and OperationLedger outbox records, distinguishes
Real-Debrid downloaded from CineFlow VFS-ingested status, and provides fenced cancellation
and retry for CineFlow-managed operations.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from RTN import Torrent, parse
from sqlalchemy import func, select, update

from program.contracts.dispatcher import (
    DeferredOperationResult,
    notify_outbox_dispatcher,
    publish_outbox_lifecycle_event,
)
from program.contracts.errors import (
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from program.contracts.operation_ledger import OperationLedger, enqueue_operation
from program.db.db import db_session
from program.media.item import MediaItem, ProcessedItemType, Season, Show
from program.media.models import ActiveStream
from program.media.state import States
from program.media.stream import Stream
from program.services.downloaders.models import DownloadedTorrent
from program.services.downloaders.realdebrid import (
    RealDebridDownloader,
    RealDebridError,
    RealDebridTransientError,
)
from program.settings import settings_manager
from program.types import Event
from program.utils.request import CircuitBreakerOpen
from program.utils.title_normalizer import normalize_title
from program.utils.torrent import extract_infohash

_ITEM_INGEST_LOCKS_GUARD = threading.Lock()
_ITEM_INGEST_LOCKS: dict[int, tuple[threading.Lock, int]] = {}


@contextmanager
def _item_ingest_lock(media_item_id: int | None) -> Generator[None]:
    """Serialize concurrent readiness checks and DB writes per media item."""
    if not media_item_id:
        yield
        return

    with _ITEM_INGEST_LOCKS_GUARD:
        lock, count = _ITEM_INGEST_LOCKS.get(media_item_id, (threading.Lock(), 0))
        _ITEM_INGEST_LOCKS[media_item_id] = (lock, count + 1)

    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _ITEM_INGEST_LOCKS_GUARD:
            current_lock, current_count = _ITEM_INGEST_LOCKS.get(
                media_item_id, (lock, 1)
            )
            if current_count <= 1:
                _ITEM_INGEST_LOCKS.pop(media_item_id, None)
            else:
                _ITEM_INGEST_LOCKS[media_item_id] = (current_lock, current_count - 1)


class RealDebridTransferFile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    path: str
    bytes: int
    selected: int


class RealDebridTransferItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    parsed_title: str | None = None
    year: int | None = None
    hash: str
    bytes: int
    progress: float
    status: str
    added: str
    ended: str | None = None
    speed: int | None = None
    seeders: int | None = None
    links: list[str] = Field(default_factory=lambda: cast(list[str], []))

    # CineFlow correlation fields
    is_cineflow_managed: bool = False
    is_attached: bool = False
    media_item_id: int | None = None
    media_title: str | None = None
    media_type: str | None = None
    media_state: str | None = None
    media_external_id: str | None = None
    ready_in_cineflow: bool = False
    operation_id: str | None = None
    can_cancel: bool = False
    can_retry: bool = False


class RealDebridTransferDetail(RealDebridTransferItem):
    original_filename: str = ""
    split: int = 0
    files: list[RealDebridTransferFile] = Field(
        default_factory=lambda: cast(list[RealDebridTransferFile], [])
    )


class RealDebridTransferStats(BaseModel):
    total: int = 0
    active: int = 0
    queued: int = 0
    downloaded: int = 0
    failed: int = 0
    active_slots_used: int = 0
    active_slots_limit: int = 20


class RealDebridTransfersResponse(BaseModel):
    transfers: list[RealDebridTransferItem] = Field(
        default_factory=lambda: cast(list[RealDebridTransferItem], [])
    )
    stats: RealDebridTransferStats = Field(default_factory=RealDebridTransferStats)
    rd_enabled: bool = True
    error: str | None = None
    cached_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class TransferActionResponse(BaseModel):
    success: bool
    message: str
    transfer_id: str
    torrent_info: Any | None = None


def _parse_transfer_metadata(
    filename: str,
) -> tuple[str | None, int | None, tuple[int, ...] | None]:
    """Extract a clean display title and release year from a transfer filename."""
    try:
        parsed = parse(filename)
    except Exception:
        return None, None, None

    title = getattr(parsed, "parsed_title", None)
    clean_title = title.strip() if isinstance(title, str) else ""
    raw_year = getattr(parsed, "year", None)
    try:
        year = int(raw_year) if raw_year is not None else None
    except (TypeError, ValueError):
        year = None

    raw_seasons = cast(list[Any], getattr(parsed, "seasons", []))
    try:
        seasons = tuple(sorted({int(season) for season in raw_seasons}))
    except (TypeError, ValueError):
        seasons = None

    return clean_title or None, year, seasons


def _parse_transfer_metadata_with_fallback(
    filename: str, original_filename: str | None
) -> tuple[str | None, int | None]:
    """Recover a missing year from a same-title Real-Debrid original filename."""
    parsed_title, transfer_year, seasons = _parse_transfer_metadata(filename)
    if transfer_year is not None or not parsed_title or not original_filename:
        return parsed_title, transfer_year

    original_title, original_year, original_seasons = _parse_transfer_metadata(
        original_filename
    )
    if (
        original_year is None
        or not original_title
        or normalize_title(parsed_title) != normalize_title(original_title)
        or seasons is None
        or original_seasons is None
        or seasons != original_seasons
    ):
        return parsed_title, transfer_year

    return parsed_title, original_year


def _get_rd_downloader() -> RealDebridDownloader | None:
    """Retrieve initialized RealDebridDownloader from DI or settings."""
    rd_settings = settings_manager.settings.downloaders.real_debrid
    if not rd_settings.enabled or not rd_settings.api_key:
        return None

    try:
        from kink import di

        from program.program import Program

        if Program in di:
            program = di[Program]
            if (
                program
                and program.services
                and program.services.downloader
                and program.services.downloader.services
            ):
                rd = program.services.downloader.services.get(RealDebridDownloader)
                if isinstance(rd, RealDebridDownloader) and rd.initialized:
                    return rd
    except Exception as e:
        logger.debug(f"DI lookup for RealDebridDownloader failed: {e}")

    # Fallback to standalone validated instance
    try:
        rd = RealDebridDownloader()
        if rd.initialized:
            return rd
    except Exception as e:
        logger.debug(f"Fallback RealDebridDownloader creation failed: {e}")

    return None


get_rd_downloader = _get_rd_downloader


class RealDebridTransfersService:
    """Service providing cached, correlated monitoring and management of Real-Debrid transfers."""

    CACHE_TTL_SECONDS: float = 5.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: (
            tuple[
                list[RealDebridTransferItem],
                RealDebridTransferStats,
                str | None,
                datetime,
            ]
            | None
        ) = None
        self._cache_timestamp: float = 0.0

    def invalidate_cache(self) -> None:
        """Invalidate the in-memory cache to force an immediate refresh on next call."""
        with self._lock:
            self._cache = None
            self._cache_timestamp = 0.0

    def get_transfers(
        self,
        force_refresh: bool = False,
        status: str | None = None,
        search: str | None = None,
    ) -> RealDebridTransfersResponse:
        """
        Fetch transfer items and summary statistics, respecting short TTL cache and rate limits.
        """
        rd_settings = settings_manager.settings.downloaders.real_debrid
        if not rd_settings.enabled:
            return RealDebridTransfersResponse(
                transfers=[],
                stats=RealDebridTransferStats(),
                rd_enabled=False,
                error="Real-Debrid downloader is not enabled in settings.",
                cached_at=datetime.now(UTC),
            )
        if not rd_settings.api_key:
            return RealDebridTransfersResponse(
                transfers=[],
                stats=RealDebridTransferStats(),
                rd_enabled=False,
                error="Real-Debrid API key is not configured.",
                cached_at=datetime.now(UTC),
            )

        cached_err: str | None = None
        cached_at: datetime = datetime.now(UTC)

        with self._lock:
            now_mono = time.monotonic()
            if (
                not force_refresh
                and self._cache is not None
                and (now_mono - self._cache_timestamp) < self.CACHE_TTL_SECONDS
            ):
                all_items, stats, cached_err, cached_at = self._cache
            else:
                rd = _get_rd_downloader()
                if not rd:
                    return RealDebridTransfersResponse(
                        transfers=[],
                        stats=RealDebridTransferStats(),
                        rd_enabled=True,
                        error="Real-Debrid downloader is not initialized or invalid credentials.",
                        cached_at=datetime.now(UTC),
                    )

                try:
                    raw_torrents = rd.get_torrents(limit=100)
                    try:
                        active_info = rd.get_active_count()
                    except Exception as e:
                        logger.debug(f"Failed to fetch activeCount: {e}")
                        active_info = {"nb": 0, "limit": 20}

                    all_items, stats = self._correlate_and_build(
                        raw_torrents, active_info
                    )
                    cached_err = None
                    cached_at = datetime.now(UTC)
                    self._cache = (all_items, stats, cached_err, cached_at)
                    self._cache_timestamp = now_mono
                except CircuitBreakerOpen:
                    if self._cache is not None:
                        all_items, stats, _, cached_at = self._cache
                        cached_err = "Real-Debrid circuit breaker is OPEN; serving cached transfers."
                    else:
                        return RealDebridTransfersResponse(
                            transfers=[],
                            stats=RealDebridTransferStats(),
                            rd_enabled=True,
                            error="Real-Debrid circuit breaker is OPEN. Please retry in a few moments.",
                            cached_at=datetime.now(UTC),
                        )
                except RealDebridTransientError as e:
                    if self._cache is not None:
                        all_items, stats, _, cached_at = self._cache
                        cached_err = f"Real-Debrid transient failure ({e}); serving cached transfers."
                    else:
                        return RealDebridTransfersResponse(
                            transfers=[],
                            stats=RealDebridTransferStats(),
                            rd_enabled=True,
                            error=f"Real-Debrid service temporarily unavailable: {e}",
                            cached_at=datetime.now(UTC),
                        )
                except Exception as e:
                    logger.error(f"Error fetching Real-Debrid transfers: {e}")
                    if self._cache is not None:
                        all_items, stats, _, cached_at = self._cache
                        cached_err = f"Failed to refresh transfers ({e}); serving cached transfers."
                    else:
                        return RealDebridTransfersResponse(
                            transfers=[],
                            stats=RealDebridTransferStats(),
                            rd_enabled=True,
                            error=f"Failed to fetch Real-Debrid transfers: {e}",
                            cached_at=datetime.now(UTC),
                        )

        # Apply status filtering in-memory
        filtered = all_items
        if status:
            s = status.lower().strip()
            if s in ("active", "downloading"):
                filtered = [
                    i
                    for i in filtered
                    if i.status in ("downloading", "compressing", "uploading")
                    or (i.speed is not None and i.speed > 0)
                ]
            elif s == "queued":
                filtered = [
                    i
                    for i in filtered
                    if i.status in ("queued", "waiting_files_selection")
                ]
            elif s in ("downloaded", "completed"):
                filtered = [i for i in filtered if i.status == "downloaded"]
            elif s in ("failed", "error"):
                filtered = [
                    i
                    for i in filtered
                    if i.status in ("error", "magnet_error", "virus", "dead")
                ]

        # Apply search filtering in-memory
        if search:
            q = search.lower().strip()
            filtered = [
                i
                for i in filtered
                if (q in i.filename.lower())
                or (i.parsed_title and q in i.parsed_title.lower())
                or (i.hash and q in i.hash.lower())
                or (i.media_title and q in i.media_title.lower())
                or (q in i.id.lower())
            ]

        return RealDebridTransfersResponse(
            transfers=filtered,
            stats=stats,
            rd_enabled=True,
            error=cached_err,
            cached_at=cached_at,
        )

    def _correlate_and_build(
        self,
        raw_torrents: list[dict[str, Any]],
        active_info: dict[str, int],
    ) -> tuple[list[RealDebridTransferItem], RealDebridTransferStats]:
        """Correlate Real-Debrid torrent records with database entities and build DTOs."""
        hashes = {str(t.get("hash", "")).lower() for t in raw_torrents if t.get("hash")}
        tids = {str(t.get("id", "")) for t in raw_torrents if t.get("id")}

        item_map_by_hash: dict[str, MediaItem] = {}
        item_map_by_tid: dict[str, MediaItem] = {}
        op_map: dict[int, tuple[str, str]] = {}

        with db_session() as session:
            # Query Stream records matching these torrent infohashes
            if hashes:
                streams_stmt = select(Stream).filter(
                    func.lower(Stream.infohash).in_(hashes)
                )
                db_streams = session.execute(streams_stmt).scalars().all()
                for s in db_streams:
                    shash = s.infohash.lower()
                    if s.parents:
                        for p in s.parents:
                            if (
                                p.active_stream
                                and p.active_stream.infohash.lower() == shash
                            ):
                                item_map_by_hash[shash] = p
                                if p.active_stream.id:
                                    item_map_by_tid[str(p.active_stream.id)] = p
                                break
                        if shash not in item_map_by_hash and s.parents:
                            item_map_by_hash[shash] = s.parents[0]

            # Also query MediaItems directly with active streams to correlate by active_stream ID or hash
            active_items = (
                session.execute(
                    select(MediaItem).filter(MediaItem.active_stream.is_not(None))
                )
                .scalars()
                .all()
            )
            for m_item in active_items:
                if m_item.active_stream:
                    ashash = str(getattr(m_item.active_stream, "infohash", "")).lower()
                    asid = str(getattr(m_item.active_stream, "id", ""))
                    if ashash and (ashash in hashes or ashash not in item_map_by_hash):
                        item_map_by_hash[ashash] = m_item
                    if asid and (asid in tids or asid not in item_map_by_tid):
                        item_map_by_tid[asid] = m_item

            # Query operation ledger for any linked media item IDs
            media_item_ids = {
                item.id
                for item in set(item_map_by_hash.values())
                | set(item_map_by_tid.values())
            }
            if media_item_ids:
                ops_stmt = (
                    select(
                        OperationLedger.id,
                        OperationLedger.media_item_id,
                        OperationLedger.status,
                    )
                    .filter(
                        OperationLedger.operation_type == "realdebrid.poll_transfer",
                        OperationLedger.media_item_id.in_(media_item_ids),
                    )
                    .order_by(OperationLedger.created_at.desc())
                )
                ops_rows = session.execute(ops_stmt).all()
                for op_id_row, op_media_id, op_status in ops_rows:
                    if op_media_id is not None and op_media_id not in op_map:
                        op_map[op_media_id] = (str(op_id_row), str(op_status))

            items: list[RealDebridTransferItem] = []
            for t in raw_torrents:
                tid = str(t.get("id", ""))
                thash = str(t.get("hash", "")).lower()
                status = str(t.get("status", "")).lower()
                speed = t.get("speed")
                seeders = t.get("seeders")

                matched_item = item_map_by_tid.get(tid) or item_map_by_hash.get(thash)
                is_external = False
                if matched_item and matched_item.active_stream:
                    is_external = bool(
                        getattr(matched_item.active_stream, "is_external", False)
                    )

                is_managed = matched_item is not None and not is_external
                is_attached = matched_item is not None and is_external
                media_id = matched_item.id if matched_item else None

                title = None
                m_type = None
                m_state = None
                media_ext_id = None
                ready_in_cf = False

                if matched_item:
                    title = (
                        getattr(matched_item, "title", None)
                        or getattr(matched_item, "parsed_title", None)
                        or getattr(matched_item, "name", None)
                        or f"Media #{matched_item.id}"
                    )
                    m_type = getattr(matched_item, "type", None)
                    if m_type == "movie":
                        media_ext_id = getattr(matched_item, "tmdb_id", None)
                    elif m_type in ("show", "season", "episode"):
                        media_ext_id = getattr(matched_item, "tvdb_id", None)
                        if not media_ext_id and hasattr(matched_item, "parent"):
                            parent = getattr(matched_item, "parent", None)
                            if parent:
                                media_ext_id = getattr(parent, "tvdb_id", None) or (
                                    getattr(parent.parent, "tvdb_id", None)
                                    if hasattr(parent, "parent") and parent.parent
                                    else None
                                )

                    raw_state = getattr(matched_item, "state", None)
                    m_state = None
                    if raw_state is not None:
                        state_val = (
                            raw_state.value
                            if hasattr(raw_state, "value")
                            else str(raw_state)
                        )
                        m_state = state_val
                        # Distinguish RD Downloaded vs Ready in CineFlow:
                        # An item is Ready in CineFlow ONLY when RD download is complete AND
                        # CineFlow has ingested it into VFS (Downloaded, Completed, or Symlinked state)
                        if status == "downloaded":
                            if (
                                state_val
                                in (
                                    States.Downloaded.value,
                                    States.Completed.value,
                                    States.Symlinked.value,
                                )
                                or len(getattr(matched_item, "filesystem_entries", []))
                                > 0
                            ):
                                ready_in_cf = True

                linked_op = op_map.get(media_id) if media_id else None
                op_id = linked_op[0] if linked_op else None
                op_status = linked_op[1] if linked_op else None

                # Safe controls:
                # 1. Cancellation: active CineFlow-managed transfers only, NOT external, attached, or downloaded
                can_cancel = (
                    is_managed
                    and not is_attached
                    and status
                    not in (
                        "downloaded",
                        "error",
                        "magnet_error",
                        "virus",
                        "dead",
                    )
                )
                # 2. Retry: failed CineFlow-managed transfers or failed operation outbox
                can_retry = (
                    is_managed
                    and not is_attached
                    and (
                        status in ("error", "magnet_error", "virus", "dead")
                        or (op_status == "failed")
                    )
                )

                filename = str(t.get("filename", "") or "Unknown")
                parsed_title, transfer_year, _ = _parse_transfer_metadata(filename)
                item_dto = RealDebridTransferItem(
                    id=tid,
                    filename=filename,
                    parsed_title=parsed_title,
                    year=transfer_year,
                    hash=thash,
                    bytes=int(t.get("bytes", 0) or 0),
                    progress=float(t.get("progress", 0.0) or 0.0),
                    status=status,
                    added=str(t.get("added", "") or ""),
                    ended=t.get("ended"),
                    speed=speed,
                    seeders=seeders,
                    links=list(t.get("links", []) or []),
                    is_cineflow_managed=is_managed,
                    is_attached=is_attached,
                    media_item_id=media_id,
                    media_title=title,
                    media_type=m_type,
                    media_state=m_state,
                    media_external_id=media_ext_id,
                    ready_in_cineflow=ready_in_cf,
                    operation_id=op_id,
                    can_cancel=can_cancel,
                    can_retry=can_retry,
                )
                items.append(item_dto)

        # Calculate statistics
        total = len(items)
        active = sum(
            1
            for i in items
            if i.status in ("downloading", "compressing", "uploading")
            or (i.speed is not None and i.speed > 0)
        )
        queued = sum(
            1 for i in items if i.status in ("queued", "waiting_files_selection")
        )
        downloaded = sum(1 for i in items if i.status == "downloaded")
        failed = sum(
            1 for i in items if i.status in ("error", "magnet_error", "virus", "dead")
        )

        slots_used = active_info.get("nb", active)
        slots_limit = active_info.get("limit", 20)

        stats = RealDebridTransferStats(
            total=total,
            active=active,
            queued=queued,
            downloaded=downloaded,
            failed=failed,
            active_slots_used=slots_used,
            active_slots_limit=slots_limit,
        )

        return items, stats

    def get_transfer_detail(self, transfer_id: str) -> RealDebridTransferDetail:
        """Fetch complete details for a single transfer including file list."""
        rd = _get_rd_downloader()
        if not rd:
            raise HTTPException(
                status_code=503,
                detail="Real-Debrid downloader is not configured or unavailable",
            )

        try:
            info = rd.get_torrent_info(transfer_id)
        except RealDebridError as e:
            raise HTTPException(
                status_code=404, detail=f"Transfer not found on Real-Debrid: {e}"
            )
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"Failed to fetch transfer info: {e}"
            )

        # Correlate with database
        files = [
            RealDebridTransferFile(
                id=f.id,
                path=f.path,
                bytes=f.bytes,
                selected=f.selected,
            )
            for f in info.files.values()
        ]

        # Use transfers list correlation
        summary = self.get_transfers()
        item_match = next((t for t in summary.transfers if t.id == transfer_id), None)
        filename = str(info.name or "Unknown")
        original_filename = str(info.alternative_filename or "")
        parsed_title, transfer_year = _parse_transfer_metadata_with_fallback(
            filename, original_filename
        )

        return RealDebridTransferDetail(
            id=str(info.id),
            filename=filename,
            parsed_title=parsed_title,
            year=transfer_year,
            original_filename=original_filename,
            hash=str(info.infohash or ""),
            bytes=int(info.bytes or 0),
            progress=float(info.progress or 0.0),
            status=str(info.status or "unknown"),
            added=info.created_at.isoformat() if info.created_at else "",
            ended=item_match.ended if item_match else None,
            speed=item_match.speed if item_match else None,
            seeders=item_match.seeders if item_match else None,
            links=list(info.links or []),
            files=files,
            is_cineflow_managed=item_match.is_cineflow_managed if item_match else False,
            is_attached=item_match.is_attached if item_match else False,
            media_item_id=item_match.media_item_id if item_match else None,
            media_title=item_match.media_title if item_match else None,
            media_type=item_match.media_type if item_match else None,
            media_state=item_match.media_state if item_match else None,
            media_external_id=item_match.media_external_id if item_match else None,
            ready_in_cineflow=item_match.ready_in_cineflow if item_match else False,
            operation_id=item_match.operation_id if item_match else None,
            can_cancel=item_match.can_cancel if item_match else False,
            can_retry=item_match.can_retry if item_match else False,
        )

    def cancel_transfer(self, transfer_id: str) -> TransferActionResponse:
        """
        Safely cancel an active CineFlow-managed transfer.

        Deletes the torrent from Real-Debrid, marks associated outbox operations cancelled,
        cleans up MediaItem active stream reference, and cancels in-flight jobs.
        """
        # 1. Fetch current status & correlation
        detail = self.get_transfer_detail(transfer_id)

        # 2. Safety: only CineFlow-managed transfers may be cancelled (not external or attached)
        if detail.is_attached or not detail.is_cineflow_managed:
            raise HTTPException(
                status_code=403,
                detail="Cannot cancel unmanaged or external Real-Debrid transfer.",
            )

        # 3. Safety: do not automatically delete completed Real-Debrid torrents
        if detail.status == "downloaded":
            raise HTTPException(
                status_code=400,
                detail="Cannot cancel a completed Real-Debrid transfer. Deletion of completed torrents is prohibited.",
            )

        rd = _get_rd_downloader()
        if not rd:
            raise HTTPException(
                status_code=503, detail="Real-Debrid downloader unavailable."
            )

        try:
            rd.delete_torrent(transfer_id)
        except Exception as e:
            logger.warning(f"Real-Debrid delete_torrent failed for {transfer_id}: {e}")
            raise HTTPException(
                status_code=502,
                detail=f"Real-Debrid could not delete this transfer: {e}",
            ) from e

        # Fence outbox operations and reset media state
        now = datetime.now(UTC)
        media_item_id = detail.media_item_id
        should_cancel_em_job = True
        with db_session() as session:
            if media_item_id:
                query = select(OperationLedger).where(
                    OperationLedger.media_item_id == media_item_id,
                    OperationLedger.status.in_(["pending", "processing"]),
                )
                candidate_operations = session.execute(query).scalars().all()

                matched_operations = [
                    op
                    for op in candidate_operations
                    if str((op.payload or {}).get("torrent_id", "")) == str(transfer_id)
                ]
                if not matched_operations and detail.operation_id:
                    matched_operations = [
                        op
                        for op in candidate_operations
                        if str(op.id) == str(detail.operation_id)
                        and (op.payload or {}).get("torrent_id") is None
                    ]

                for operation in matched_operations:
                    operation.status = "failed"
                    operation.error_classification = "CANCELLED"
                    operation.error_message = f"Transfer {transfer_id} cancelled by user via Transfers Activity"
                    operation.completed_at = now
                    operation.updated_at = now

                other_pending_poll = any(
                    op.operation_type == "realdebrid.poll_transfer"
                    and op not in matched_operations
                    for op in candidate_operations
                )

                # Reset media active stream only if it still references this transfer.
                item = session.get(MediaItem, media_item_id)
                active_stream_points_elsewhere = False
                if item and item.active_stream:
                    active_stream_id = getattr(item.active_stream, "id", None)
                    active_infohash = str(
                        getattr(item.active_stream, "infohash", "") or ""
                    ).lower()
                    matches_active = (
                        str(active_stream_id) == str(transfer_id)
                        if active_stream_id
                        else active_infohash == detail.hash.lower()
                    )
                    if matches_active:
                        item.active_stream = None
                        if item.last_state in (States.Scraped, States.Failed):
                            item.last_state = States.Indexed
                    else:
                        active_stream_points_elsewhere = True

                should_cancel_em_job = (
                    not other_pending_poll and not active_stream_points_elsewhere
                )

            session.commit()

        # 6. Cancel in-flight jobs in EventManager only if item has no newer transfer active
        try:
            from kink import di

            from program.program import Program

            if Program in di and media_item_id and should_cancel_em_job:
                di[Program].em.cancel_job(media_item_id)
        except Exception as e:
            logger.debug(f"Failed to cancel em job for item {media_item_id}: {e}")

        # 7. Notify dispatcher and publish lifecycle event
        notify_outbox_dispatcher()
        publish_outbox_lifecycle_event(
            "operation_cancelled",
            {
                "transfer_id": transfer_id,
                "media_item_id": media_item_id,
                "reason": "Cancelled by user via Transfers Activity",
            },
        )

        # 8. Invalidate cache
        self.invalidate_cache()

        return TransferActionResponse(
            success=True,
            message=f"Transfer {transfer_id} cancelled successfully.",
            transfer_id=transfer_id,
        )

    def retry_transfer(self, transfer_id: str) -> TransferActionResponse:
        """
        Safely retry a failed CineFlow-managed transfer.
        """
        detail = self.get_transfer_detail(transfer_id)

        if detail.is_attached or not detail.is_cineflow_managed:
            raise HTTPException(
                status_code=403,
                detail="Cannot retry unmanaged or external Real-Debrid transfer.",
            )

        if detail.status == "downloaded":
            raise HTTPException(
                status_code=400,
                detail="Transfer has already completed.",
            )

        media_item_id = detail.media_item_id
        now = datetime.now(UTC)

        # 1. If an outbox operation failed, retry it
        with db_session() as session:
            if media_item_id:
                retry_stmt = (
                    update(OperationLedger)
                    .where(
                        OperationLedger.media_item_id == media_item_id,
                        OperationLedger.status == "failed",
                    )
                    .values(
                        status="pending",
                        scheduled_at=now,
                        lease_expires_at=None,
                        worker_id=None,
                        claim_token=None,
                        started_at=None,
                        completed_at=None,
                        error_classification=None,
                        error_message=None,
                        updated_at=now,
                    )
                )
                session.execute(retry_stmt)
                session.commit()

        # 2. Trigger EventManager retry for media item
        try:
            from kink import di

            from program.program import Program

            if Program in di and media_item_id:
                di[Program].em.add_event(Event("RetryItem", media_item_id))
        except Exception as e:
            logger.debug(f"Failed to emit RetryItem for #{media_item_id}: {e}")

        notify_outbox_dispatcher()
        publish_outbox_lifecycle_event(
            "operation_retrying",
            {"transfer_id": transfer_id, "media_item_id": media_item_id},
        )

        self.invalidate_cache()

        return TransferActionResponse(
            success=True,
            message=f"Transfer {transfer_id} re-queued for processing.",
            transfer_id=transfer_id,
        )

    def submit_transfer(
        self,
        magnet_or_infohash: str,
        media_item_id: int | None = None,
        rd: RealDebridDownloader | None = None,
    ) -> TransferActionResponse:
        """
        Submit a magnet or infohash to Real-Debrid for cloud caching, and associate with CineFlow.
        """
        if rd is None:
            rd = _get_rd_downloader()
        if not rd or not getattr(rd, "initialized", False):
            raise HTTPException(
                status_code=503,
                detail="Real-Debrid downloader is not configured or unavailable.",
            )

        clean_hash = extract_infohash(magnet_or_infohash)
        if not clean_hash:
            raw = magnet_or_infohash.strip().lower()
            if len(raw) == 40 and all(c in "0123456789abcdef" for c in raw):
                clean_hash = raw

        if not clean_hash:
            raise HTTPException(
                status_code=400,
                detail="Invalid magnet URI or infohash provided.",
            )

        target_magnet = (
            magnet_or_infohash.strip()
            if magnet_or_infohash.strip().lower().startswith("magnet:")
            else clean_hash
        )

        api_obj: Any = getattr(rd, "api", None)
        session_obj: Any = getattr(api_obj, "session", None)
        breakers: Any = getattr(session_obj, "breakers", None)
        if isinstance(breakers, dict):
            for breaker in cast(dict[str, Any], breakers).values():
                check_fn = getattr(breaker, "check_available", None)
                if callable(check_fn):
                    try:
                        check_fn()
                    except CircuitBreakerOpen as e:
                        headers: dict[str, str] = {}
                        ra: Any = getattr(e, "retry_after_seconds", None)
                        if isinstance(ra, (int, float)):
                            headers["Retry-After"] = str(int(math.ceil(float(ra))))
                        raise HTTPException(
                            status_code=503,
                            detail=f"Real-Debrid circuit breaker is OPEN: {e}",
                            headers=headers,
                        ) from e

        fair_fn = getattr(rd, "_fair_usage_remaining", None)
        if callable(fair_fn):
            rem = fair_fn()
            if isinstance(rem, (int, float)) and rem > 0:
                raise HTTPException(
                    status_code=429,
                    detail="Real-Debrid rate limit (fair usage) active",
                    headers={"Retry-After": str(int(math.ceil(rem)))},
                )

        created_tid: str | None = None
        try:
            created_tid = rd.add_torrent(target_magnet)
            tid = created_tid
            info = rd.get_torrent_info(tid)
            if info.status == "waiting_files_selection":
                from program.services.downloaders.models import VALID_VIDEO_EXTENSIONS

                video_exts = tuple(ext.lower() for ext in VALID_VIDEO_EXTENSIONS)
                video_ids = [
                    file_id
                    for file_id, metadata in info.files.items()
                    if metadata.filename.lower().endswith(video_exts)
                ]
                if not video_ids:
                    raise HTTPException(
                        status_code=400,
                        detail="No supported video files were found in this torrent.",
                    )
                rd.select_files(tid, video_ids)
                info = rd.get_torrent_info(tid)
        except CircuitBreakerOpen as e:
            if created_tid:
                try:
                    rd.delete_torrent(created_tid)
                except Exception:
                    pass
            headers: dict[str, str] = {}
            ra_cb: Any = getattr(e, "retry_after_seconds", None)
            if isinstance(ra_cb, (int, float)):
                headers["Retry-After"] = str(int(math.ceil(float(ra_cb))))
            raise HTTPException(
                status_code=503,
                detail=f"Real-Debrid service is currently unavailable: {e}",
                headers=headers,
            ) from e
        except RealDebridTransientError as e:
            if created_tid:
                try:
                    rd.delete_torrent(created_tid)
                except Exception:
                    pass
            headers: dict[str, str] = {}
            ra_tr: Any = getattr(e, "retry_after_seconds", None)
            if isinstance(ra_tr, (int, float)):
                headers["Retry-After"] = str(int(math.ceil(float(ra_tr))))
            raise HTTPException(
                status_code=e.status_code if e.status_code in (429, 503) else 503,
                detail=f"Real-Debrid temporary error: {e}",
                headers=headers,
            ) from e
        except HTTPException:
            if created_tid:
                try:
                    rd.delete_torrent(created_tid)
                except Exception:
                    pass
            raise
        except RealDebridError as e:
            if created_tid:
                try:
                    rd.delete_torrent(created_tid)
                except Exception:
                    pass
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            if created_tid:
                try:
                    rd.delete_torrent(created_tid)
                except Exception:
                    pass
            raise HTTPException(
                status_code=500, detail=f"Failed to submit transfer to Real-Debrid: {e}"
            ) from e

        if media_item_id:
            try:
                with db_session() as session:
                    item = session.get(MediaItem, media_item_id)
                    if item:
                        item.active_stream = ActiveStream(infohash=clean_hash, id=tid)
                        if item.last_state in (
                            States.Unknown,
                            States.Requested,
                            States.Indexed,
                        ):
                            item.last_state = States.Scraped

                        # Ensure Stream record exists
                        stream = (
                            session.execute(
                                select(Stream).filter(
                                    func.lower(Stream.infohash) == clean_hash.lower()
                                )
                            )
                            .scalars()
                            .first()
                        )
                        if not stream:
                            raw_title = (
                                (info.name or "").strip()
                                or getattr(info, "alternative_filename", None)
                                or getattr(item, "title", None)
                                or clean_hash
                            ).strip()
                            parsed_data = parse(raw_title or clean_hash)
                            stream = Stream(
                                Torrent(
                                    raw_title=raw_title or clean_hash,
                                    infohash=clean_hash,
                                    data=parsed_data,
                                    rank=0,
                                    lev_ratio=1.0,
                                )
                            )
                            session.add(stream)
                            session.flush()

                        if stream not in item.streams:
                            item.streams.append(stream)

                        enqueue_operation(
                            session=session,
                            operation_type="realdebrid.poll_transfer",
                            media_item_id=media_item_id,
                            payload={"torrent_id": tid, "infohash": clean_hash},
                            idempotency_key=f"rd_poll_{tid}",
                        )
                        session.commit()
                        notify_outbox_dispatcher()
                        publish_outbox_lifecycle_event(
                            "operation_enqueued",
                            {
                                "transfer_id": tid,
                                "media_item_id": media_item_id,
                                "infohash": clean_hash,
                            },
                        )
            except Exception as e:
                if created_tid:
                    try:
                        rd.delete_torrent(created_tid)
                    except Exception:
                        pass
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to associate transfer {tid} with media item: {e}",
                ) from e

        # If already downloaded on Real-Debrid, immediately trigger ingestion
        if info.status == "downloaded" and media_item_id:
            self.poll_and_ingest_transfers(rd)

        self.invalidate_cache()
        return TransferActionResponse(
            success=True,
            message=f"Transfer {tid} successfully submitted to Real-Debrid (status: {info.status}).",
            transfer_id=tid,
            torrent_info=info,
        )

    def attach_transfer(
        self,
        transfer_id: str,
        media_item_id: int,
    ) -> TransferActionResponse:
        """
        Attach an existing Real-Debrid transfer to a MediaItem without resubmitting or duplicating.
        Validates media compatibility and triggers immediate ingestion (if completed) or durable
        outbox polling (if active). Preserves external ownership (is_external=True).
        """
        rd = _get_rd_downloader()
        if not rd:
            raise HTTPException(
                status_code=503,
                detail="Real-Debrid downloader is not configured or unavailable.",
            )

        try:
            info = rd.get_torrent_info(transfer_id)
        except RealDebridError as e:
            raise HTTPException(
                status_code=404, detail=f"Transfer not found on Real-Debrid: {e}"
            )
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to fetch transfer info from Real-Debrid: {e}",
            )

        clean_hash = str(info.infohash or "").lower()
        if not clean_hash:
            raise HTTPException(
                status_code=400,
                detail="Transfer does not contain a valid infohash.",
            )

        with db_session() as session:
            item = session.get(MediaItem, media_item_id)
            if not item:
                raise HTTPException(
                    status_code=404, detail=f"MediaItem #{media_item_id} not found."
                )

            # Idempotency check: if this media item is already attached to this transfer
            if item.active_stream and (
                str(item.active_stream.id) == str(transfer_id)
                or str(item.active_stream.infohash).lower() == clean_hash
            ):
                return TransferActionResponse(
                    success=True,
                    message=f"Transfer {transfer_id} is already attached to '{item.title}'.",
                    transfer_id=transfer_id,
                )

            # Prevent accidental replacement of active media
            if item.active_stream is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"MediaItem #{media_item_id} ('{item.title}') already has an active stream ({item.active_stream.id}). Reset or remove it first.",
                )

            # Prevent replacement of completed media with existing filesystem entries
            state_val = getattr(item.state, "value", str(item.state))
            if (
                state_val
                in (
                    States.Downloaded.value,
                    States.Completed.value,
                    States.Symlinked.value,
                )
                and len(getattr(item, "filesystem_entries", [])) > 0
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"MediaItem #{media_item_id} ('{item.title}') is already completed in CineFlow.",
                )

            # Validate media compatibility
            parsed = parse(info.name)
            item_type = getattr(item, "type", "movie")

            if item_type == "movie":
                if parsed.seasons or parsed.episodes:
                    raise HTTPException(
                        status_code=400,
                        detail="Cannot attach a TV series or episode torrent to a Movie.",
                    )
                # Year compatibility validation (allow +/- 1 year tolerance)
                item_year = getattr(item, "year", None)
                parsed_year = getattr(parsed, "year", None)
                if item_year is not None and parsed_year is not None:
                    try:
                        i_year = int(item_year)
                        p_year = int(parsed_year)
                        if abs(i_year - p_year) > 1:
                            raise HTTPException(
                                status_code=400,
                                detail=f"Torrent year ({p_year}) does not match movie year ({i_year}).",
                            )
                    except ValueError:
                        pass
            elif item_type in ("show", "season", "episode"):
                if (
                    item_type == "show"
                    and getattr(parsed, "type", "") == "movie"
                    and not (parsed.seasons or parsed.episodes)
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="Cannot attach a Movie torrent to a TV show.",
                    )
                if item_type == "episode":
                    ep_num = getattr(item, "number", None)
                    parent_season = getattr(item, "parent", None)
                    season_num = (
                        getattr(parent_season, "number", None)
                        if parent_season
                        else None
                    )
                    abs_num = getattr(item, "absolute_number", None)
                    if (
                        parsed.episodes
                        and ep_num is not None
                        and ep_num not in parsed.episodes
                        and (abs_num is None or abs_num not in parsed.episodes)
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail=f"Torrent episodes ({parsed.episodes}) do not match episode #{ep_num}.",
                        )
                    if (
                        parsed.seasons
                        and season_num is not None
                        and season_num not in parsed.seasons
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail=f"Torrent seasons ({parsed.seasons}) do not match season #{season_num}.",
                        )
                elif item_type == "season":
                    season_num = getattr(item, "number", None)
                    if (
                        parsed.seasons
                        and season_num is not None
                        and season_num not in parsed.seasons
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail=f"Torrent seasons ({parsed.seasons}) do not match season #{season_num}.",
                        )

            # Ensure Stream record exists
            stream = (
                session.execute(
                    select(Stream).filter(func.lower(Stream.infohash) == clean_hash)
                )
                .scalars()
                .first()
            )
            if not stream:
                stream = Stream(
                    Torrent(
                        raw_title=info.name,
                        infohash=clean_hash,
                        data=parsed,
                        rank=0,
                        lev_ratio=1.0,
                    )
                )
                session.add(stream)
                session.flush()

            if stream not in item.streams:
                item.streams.append(stream)

            # Mark active stream with is_external=True to preserve external ownership
            item.active_stream = ActiveStream(
                infohash=clean_hash,
                id=transfer_id,
                is_external=True,
            )

            if item.last_state in (
                States.Unknown,
                States.Requested,
                States.Indexed,
            ):
                item.last_state = States.Scraped

            item_title = getattr(
                item, "log_string", str(item.title or f"Media #{item.id}")
            )
            session.commit()

        # If already downloaded on Real-Debrid, immediately trigger ingestion
        if info.status == "downloaded":
            self.poll_and_ingest_transfers(rd)
            self.invalidate_cache()
            return TransferActionResponse(
                success=True,
                message=f"Transfer {transfer_id} attached and ingested into CineFlow for '{item_title}'.",
                transfer_id=transfer_id,
            )
        else:
            # Active transfer: enqueue durable outbox polling
            with db_session() as session:
                enqueue_operation(
                    session=session,
                    operation_type="realdebrid.poll_transfer",
                    media_item_id=media_item_id,
                    payload={"torrent_id": transfer_id, "infohash": clean_hash},
                    idempotency_key=f"rd_poll_{transfer_id}",
                )
                session.commit()
                notify_outbox_dispatcher()
                publish_outbox_lifecycle_event(
                    "transfer_attached",
                    {
                        "transfer_id": transfer_id,
                        "media_item_id": media_item_id,
                        "status": "monitoring",
                    },
                )
            self.invalidate_cache()
            return TransferActionResponse(
                success=True,
                message=f"Transfer {transfer_id} attached to '{item_title}' and scheduled for monitoring.",
                transfer_id=transfer_id,
            )

    @staticmethod
    def _item_has_filesystem_entries(item: MediaItem) -> bool:
        """Return whether the target movie/episode or full show/season hierarchy already has files."""
        if isinstance(item, Show):
            episodes = [
                ep
                for season in getattr(item, "seasons", [])
                if getattr(season, "number", 0) != 0
                and getattr(season, "last_state", None) != States.Unreleased
                for ep in getattr(season, "episodes", [])
                if getattr(ep, "last_state", None) != States.Unreleased
            ]
            if not episodes:
                return False
            return all(bool(getattr(ep, "filesystem_entries", [])) for ep in episodes)
        if isinstance(item, Season):
            episodes = [
                ep
                for ep in getattr(item, "episodes", [])
                if getattr(ep, "last_state", None) != States.Unreleased
            ]
            if not episodes:
                return False
            return all(bool(getattr(ep, "filesystem_entries", [])) for ep in episodes)
        return len(getattr(item, "filesystem_entries", [])) > 0

    @classmethod
    def _is_item_already_ingested(cls, item: MediaItem) -> bool:
        """
        Return True if item is completely ingested and requires no further action.

        Partial Show/Season containers can derive Downloaded when one episode has
        files while sibling episodes still lack filesystem entries; those must be
        checked strictly by child filesystem coverage, not container state alone.
        """
        if isinstance(item, (Show, Season)):
            return cls._item_has_filesystem_entries(item)
        state_val = getattr(item.state, "value", str(item.state))
        return state_val in (
            States.Downloaded.value,
            States.Completed.value,
            States.Symlinked.value,
        ) or cls._item_has_filesystem_entries(item)

    @staticmethod
    def _transfer_matches_item_binding(item: MediaItem, tid: str, thash: str) -> bool:
        """Return True when the item's active_stream is still bound to tid/thash."""
        active = getattr(item, "active_stream", None)
        if active is None:
            return True
        as_id = str(getattr(active, "id", "") or "")
        as_hash = str(getattr(active, "infohash", "") or "").lower()
        if as_id:
            return as_id == tid
        if as_hash and thash:
            return as_hash == thash
        return True

    @staticmethod
    def _apply_ingested_state(item: MediaItem) -> None:
        """Transition ingested items (and Show/Season children/parents) safely."""
        if isinstance(item, Show):
            for season in getattr(item, "seasons", []):
                if getattr(season, "last_state", None) == States.Unreleased:
                    continue
                season_changed = False
                for ep in getattr(season, "episodes", []):
                    if getattr(ep, "last_state", None) == States.Unreleased:
                        continue
                    if getattr(ep, "filesystem_entries", []) and getattr(
                        ep, "last_state", getattr(ep, "state", None)
                    ) not in (
                        States.Downloaded,
                        States.Symlinked,
                        States.Completed,
                    ):
                        ep.store_state(States.Downloaded)
                        season_changed = True
                if season_changed and hasattr(season, "store_state"):
                    season.store_state(None)
            item.store_state(None)
            return

        if isinstance(item, Season):
            for ep in getattr(item, "episodes", []):
                if getattr(ep, "last_state", None) == States.Unreleased:
                    continue
                if getattr(ep, "filesystem_entries", []) and getattr(
                    ep, "last_state", getattr(ep, "state", None)
                ) not in (
                    States.Downloaded,
                    States.Symlinked,
                    States.Completed,
                ):
                    ep.store_state(States.Downloaded)
            item.store_state(None)
            parent = getattr(item, "parent", None)
            if parent is not None and hasattr(parent, "store_state"):
                parent.store_state(None)
            return

        item.store_state(States.Downloaded)
        parent = getattr(item, "parent", None)
        if parent is not None and hasattr(parent, "store_state"):
            parent_state = getattr(
                parent,
                "last_state",
                getattr(parent, "state", None),
            )
            if parent_state in (
                States.Unknown,
                States.Requested,
                States.Indexed,
                States.Scraped,
            ):
                # Transition parent/show without calling Season.store_state / Show.store_state
                # so Downloaded is not cascaded down to unrelated sibling episodes or seasons.
                MediaItem.store_state(parent, States.Downloaded)
        top_parent = getattr(parent, "parent", None) if parent else None
        if top_parent is not None and hasattr(top_parent, "store_state"):
            top_state = getattr(
                top_parent,
                "last_state",
                getattr(top_parent, "state", None),
            )
            if top_state in (
                States.Unknown,
                States.Requested,
                States.Indexed,
                States.Scraped,
            ):
                MediaItem.store_state(top_parent, States.Downloaded)

    def _ingest_completed_transfer(
        self,
        session: Any,
        rd: RealDebridDownloader,
        *,
        tid: str,
        thash: str,
        raw_filename: str,
        matched_item: MediaItem,
        torrent_info: Any = None,
    ) -> bool:
        """Ingest one downloaded Real-Debrid transfer into CineFlow and apply states."""
        stream = (
            session.execute(select(Stream).filter(func.lower(Stream.infohash) == thash))
            .scalars()
            .first()
        )
        if not stream:
            raw_title = raw_filename or "Media"
            parsed_data = parse(raw_title)
            stream = Stream(
                Torrent(
                    raw_title=raw_title,
                    infohash=thash,
                    data=parsed_data,
                    rank=0,
                    lev_ratio=1.0,
                )
            )
            session.add(stream)
            session.flush()

        if stream not in matched_item.streams:
            matched_item.streams.append(stream)

        downloader = None
        try:
            from kink import di

            from program.program import Program

            if Program in di:
                prog = di[Program]
                if prog and prog.services is not None:
                    downloader = prog.services.downloader
        except Exception:
            pass

        if not downloader:
            return False

        container = None
        c_info = None
        try:
            item_type: ProcessedItemType = (
                matched_item.type if matched_item.type != "mediaitem" else "movie"
            )
            torrent_result = rd._process_torrent(  # pyright: ignore[reportPrivateUsage]
                tid, thash, item_type
            )
            container, _, c_info = torrent_result
        except Exception:
            container = None

        if container and container.files:
            download_result = DownloadedTorrent(
                id=tid,
                info=c_info or torrent_info or rd.get_torrent_info(tid),
                infohash=thash,
                container=container,
            )
            ok = downloader.update_item_attributes(matched_item, download_result, rd)
        else:
            ok = downloader.start_manual_download(
                item=matched_item,
                stream=stream,
                service=rd,
            )

        if not ok:
            return False

        self._apply_ingested_state(matched_item)
        return True

    @staticmethod
    def _complete_pending_poll_ops(
        session: Any,
        *,
        media_item_id: int | None,
        tid: str | None = None,
        status: str,
        error_classification: str | None = None,
        error_message: str | None = None,
    ) -> int:
        """Complete or fail matching pending realdebrid.poll_transfer rows without stealing processing leases."""
        if not media_item_id:
            return 0

        candidates = (
            session.execute(
                select(OperationLedger).where(
                    OperationLedger.media_item_id == media_item_id,
                    OperationLedger.operation_type == "realdebrid.poll_transfer",
                    OperationLedger.status == "pending",
                )
            )
            .scalars()
            .all()
        )
        matching_ids: list[str] = []
        for row in candidates:
            raw_payload = cast(dict[str, Any], getattr(row, "payload", None) or {})
            row_tid = str(raw_payload.get("torrent_id") or "")
            if tid and row_tid and row_tid != tid:
                continue
            matching_ids.append(row.id)

        if not matching_ids:
            return 0

        now = datetime.now(UTC)
        values: dict[str, Any] = {
            "status": status,
            "completed_at": now,
            "updated_at": now,
        }
        if status == "completed":
            values["error_classification"] = None
            values["error_message"] = None
        else:
            if error_classification is not None:
                values["error_classification"] = error_classification
            if error_message is not None:
                values["error_message"] = error_message

        session.execute(
            update(OperationLedger)
            .where(OperationLedger.id.in_(matching_ids))
            .values(**values)
        )
        session.commit()
        return len(matching_ids)

    @staticmethod
    def _emit_post_ingest_events(
        matched_item: MediaItem,
        tid: str,
        *,
        emit_operation_completed: bool = True,
    ) -> None:
        try:
            from kink import di

            from program.program import Program

            if Program in di and matched_item.id:
                di[Program].em.add_event(Event("Downloader", matched_item.id))
        except Exception as e:
            logger.debug(f"Failed to emit Downloader event for #{matched_item.id}: {e}")
        if emit_operation_completed:
            publish_outbox_lifecycle_event(
                "operation_completed",
                {
                    "transfer_id": tid,
                    "media_item_id": matched_item.id,
                },
            )

    def _reload_item_for_ingest(
        self, session: Any, item_id: int | None, fallback_item: MediaItem
    ) -> MediaItem | None:
        """Expire cached session attributes under lock and return fresh item state."""
        if item_id is None:
            return fallback_item
        session.expire_all()
        reloaded = session.get(MediaItem, item_id)
        if isinstance(reloaded, MediaItem):
            return reloaded
        if reloaded is None:
            return None
        return fallback_item

    def _ingest_sweep_candidate(
        self,
        session: Any,
        rd: RealDebridDownloader,
        *,
        item_id: int | None,
        fallback_item: MediaItem,
        tid: str,
        thash: str,
        raw_filename: str,
        torrent_info: Any = None,
        log_prefix: str = "Completed",
    ) -> bool:
        """
        Validate binding/ingestion readiness under per-item lock and commit or roll back cleanly.
        """
        if (
            not session.dirty
            and not session.new
            and not session.deleted
            and hasattr(session, "rollback")
        ):
            session.rollback()

        with _item_ingest_lock(item_id):
            fresh_item = self._reload_item_for_ingest(session, item_id, fallback_item)
            if fresh_item is None:
                session.rollback()
                return False
            if not self._transfer_matches_item_binding(fresh_item, tid, thash):
                session.rollback()
                return False
            if self._is_item_already_ingested(fresh_item):
                session.rollback()
                return False

            ok = self._ingest_completed_transfer(
                session,
                rd,
                tid=tid,
                thash=thash,
                raw_filename=raw_filename,
                matched_item=fresh_item,
                torrent_info=torrent_info,
            )
            if not ok:
                session.rollback()
                return False

            session.commit()
            logger.success(
                f"Successfully ingested {log_prefix} Real-Debrid transfer {tid} for {fresh_item.log_string}"
            )
            completed_count = self._complete_pending_poll_ops(
                session,
                media_item_id=fresh_item.id,
                tid=tid,
                status="completed",
            )
            self._emit_post_ingest_events(
                fresh_item,
                tid,
                emit_operation_completed=completed_count > 0,
            )
            return True

    def poll_transfer_operation(
        self,
        op: OperationLedger,
        payload: dict[str, Any],
        rd: RealDebridDownloader | None = None,
    ) -> DeferredOperationResult | None:
        """
        Execute one durable outbox poll cycle for a specific Real-Debrid transfer.

        Returns DeferredOperationResult while the transfer is still active so the
        outbox reschedules instead of falsely completing; raises non-transient ProviderError
        on terminal failure/deletion; returns None once downloaded and ingested.
        """
        tid = str(payload.get("torrent_id") or "")
        if not tid:
            self.poll_and_ingest_transfers(rd)
            return None

        if rd is None:
            rd = _get_rd_downloader()
        if not rd:
            raise ProviderUnavailableError(
                "Real-Debrid downloader is not configured or unavailable",
                provider_name="realdebrid",
            )

        try:
            info = rd.get_torrent_info(tid)
        except CircuitBreakerOpen:
            raise
        except RealDebridError as err:
            msg = str(err)
            lower_msg = msg.lower()
            if "[404]" in lower_msg or "not found" in lower_msg:
                raise ProviderError(
                    f"Real-Debrid torrent {tid} was not found: {msg}",
                    provider_name="realdebrid",
                    status_code=404,
                    is_transient=False,
                    raw_error=err,
                ) from err
            if "[429]" in lower_msg or "rate limit" in lower_msg:
                retry_after = getattr(err, "retry_after_seconds", None)
                if retry_after is None:
                    retry_after = getattr(err, "retry_after", None)
                raise ProviderRateLimitError(
                    msg,
                    provider_name="realdebrid",
                    retry_after_seconds=retry_after,
                    status_code=429,
                    raw_error=err,
                ) from err
            raise ProviderUnavailableError(
                msg,
                provider_name="realdebrid",
                raw_error=err,
            ) from err

        status = str(info.status or "").lower()
        if status in ("error", "magnet_error", "virus", "dead"):
            raise ProviderError(
                f"Real-Debrid torrent {tid} failed with status: {status}",
                provider_name="realdebrid",
                is_transient=False,
            )

        if status != "downloaded":
            return DeferredOperationResult(
                delay_seconds=15.0,
                reason=f"Real-Debrid transfer {tid} is {status} ({info.progress:.1f}%)",
                reset_attempts=True,
            )

        thash = str(info.infohash or payload.get("infohash") or "").lower()
        with db_session() as session:
            matched_item: MediaItem | None = None
            if op.media_item_id:
                matched_item = session.get(MediaItem, op.media_item_id)
            if matched_item is None:
                active_items = (
                    session.execute(
                        select(MediaItem).filter(MediaItem.active_stream.is_not(None))
                    )
                    .scalars()
                    .all()
                )
                for candidate in active_items:
                    as_id = str(getattr(candidate.active_stream, "id", "") or "")
                    as_hash = str(
                        getattr(candidate.active_stream, "infohash", "") or ""
                    ).lower()
                    if as_id == tid or (not as_id and thash and as_hash == thash):
                        matched_item = candidate
                        break

            if matched_item is None:
                logger.debug(
                    f"Real-Debrid transfer {tid} completed, but target item is no longer tracked"
                )
                return None

            target_id = matched_item.id or op.media_item_id
            if not self._transfer_matches_item_binding(matched_item, tid, thash):
                logger.info(
                    f"Skipping Real-Debrid transfer {tid}: item #{target_id} is now bound to a different transfer"
                )
                return None

            # Release read snapshot before acquiring per-item serialization lock.
            if hasattr(session, "rollback"):
                session.rollback()

            with _item_ingest_lock(target_id):
                fresh_item = self._reload_item_for_ingest(
                    session, target_id, matched_item
                )
                if fresh_item is None:
                    session.rollback()
                    return None
                if not self._transfer_matches_item_binding(fresh_item, tid, thash):
                    session.rollback()
                    return None
                if self._is_item_already_ingested(fresh_item):
                    session.rollback()
                    return None

                ingested = self._ingest_completed_transfer(
                    session,
                    rd,
                    tid=tid,
                    thash=thash,
                    raw_filename=str(info.name or "Media"),
                    matched_item=fresh_item,
                    torrent_info=info,
                )
                if not ingested:
                    session.rollback()
                    raise ProviderUnavailableError(
                        f"Real-Debrid transfer {tid} is downloaded but ingestion returned False",
                        provider_name="realdebrid",
                    )
                session.commit()
                item_to_notify = fresh_item

        # Leave canonical operation_completed event emission to OutboxDispatcher
        # after it performs fenced completion on OperationLedger.
        self._emit_post_ingest_events(
            item_to_notify,
            tid,
            emit_operation_completed=False,
        )
        self.invalidate_cache()
        return None

    def poll_and_ingest_transfers(
        self, rd: RealDebridDownloader | None = None
    ) -> dict[str, int]:
        """
        Poll active Real-Debrid transfers and automatically ingest completed items into CineFlow.
        """
        if rd is None:
            rd = _get_rd_downloader()
        if not rd:
            return {"polled": 0, "ingested": 0}

        try:
            raw_torrents = rd.get_torrents(limit=100)
        except Exception as e:
            logger.debug(f"Failed to fetch torrents for polling: {e}")
            return {"polled": 0, "ingested": 0}

        polled_count = len(raw_torrents)
        ingested_count = 0

        # Find any CineFlow-managed items that are downloaded on RD but not yet ingested
        with db_session() as session:
            active_items = (
                session.execute(
                    select(MediaItem).filter(MediaItem.active_stream.is_not(None))
                )
                .scalars()
                .all()
            )
            active_snapshots: list[tuple[int | None, MediaItem, str, str]] = []
            item_map: dict[str, tuple[int | None, MediaItem, str, str]] = {}
            for item in active_items:
                if item.active_stream:
                    as_id = str(getattr(item.active_stream, "id", "") or "")
                    as_hash = str(
                        getattr(item.active_stream, "infohash", "") or ""
                    ).lower()
                    entry = (item.id, item, as_id, as_hash)
                    active_snapshots.append(entry)
                    if as_id:
                        item_map[as_id] = entry
                    if as_hash and as_hash not in item_map:
                        item_map[as_hash] = entry

            for t in raw_torrents:
                tid = str(t.get("id", ""))
                thash = str(t.get("hash", "")).lower()
                status = str(t.get("status", "")).lower()

                matched_entry = item_map.get(tid) or item_map.get(thash)
                if not matched_entry:
                    continue
                item_id, matched_item, _, _ = matched_entry

                if status == "downloaded":
                    try:
                        if self._ingest_sweep_candidate(
                            session,
                            rd,
                            item_id=item_id,
                            fallback_item=matched_item,
                            tid=tid,
                            thash=thash,
                            raw_filename=str(t.get("filename", "") or "Media"),
                            log_prefix="completed",
                        ):
                            ingested_count += 1
                    except Exception as err:
                        session.rollback()
                        logger.warning(
                            f"Ingestion failed for transfer {tid} and item {item_id}: {err}"
                        )
                elif status in ("error", "magnet_error", "virus", "dead"):
                    self._complete_pending_poll_ops(
                        session,
                        media_item_id=item_id,
                        tid=tid,
                        status="failed",
                        error_classification="TorrentFailed",
                        error_message=f"Real-Debrid torrent {tid} failed with status: {status}",
                    )

            # Direct lookup for any active items whose transfer was not in the first 100 batch
            polled_tids = {str(t.get("id", "")) for t in raw_torrents}
            polled_hashes = {str(t.get("hash", "")).lower() for t in raw_torrents}
            unseen_entries = [
                entry
                for entry in active_snapshots
                if entry[2] not in polled_tids and entry[3] not in polled_hashes
            ]
            for item_id, unseen_item, as_id, _ in unseen_entries:
                if not as_id:
                    continue
                try:
                    info = rd.get_torrent_info(as_id)
                    polled_count += 1
                    t_status = str(info.status or "").lower()
                    t_hash = str(info.infohash or "").lower()
                    if t_status == "downloaded":
                        try:
                            if self._ingest_sweep_candidate(
                                session,
                                rd,
                                item_id=item_id,
                                fallback_item=unseen_item,
                                tid=as_id,
                                thash=t_hash,
                                raw_filename=str(info.name or "Media"),
                                torrent_info=info,
                                log_prefix="completed direct-polled",
                            ):
                                ingested_count += 1
                        except Exception as err:
                            session.rollback()
                            logger.warning(
                                f"Direct ingestion failed for transfer {as_id} and item {item_id}: {err}"
                            )
                    elif t_status in ("error", "magnet_error", "virus", "dead"):
                        self._complete_pending_poll_ops(
                            session,
                            media_item_id=item_id,
                            tid=as_id,
                            status="failed",
                            error_classification="TorrentFailed",
                            error_message=f"Real-Debrid torrent {as_id} failed with status: {t_status}",
                        )
                except Exception as e:
                    logger.debug(f"Direct polling for transfer {as_id} failed: {e}")

        if ingested_count > 0:
            self.invalidate_cache()

        return {"polled": polled_count, "ingested": ingested_count}


# Global singleton instance
rd_transfers_service = RealDebridTransfersService()
