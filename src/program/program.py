import linecache
import os
import threading
import time
from dataclasses import dataclass
from queue import Empty
from tracemalloc import Snapshot
from typing import Any

from sqlalchemy import func, select, text

from program.apis import bootstrap_apis
from program.contracts.dispatcher import OutboxDispatcher
from program.contracts.operation_ledger import OperationLedger
from program.core.runner import Runner
from program.db import db_functions
from program.db.db import (
    create_database_if_not_exists,
    db_session,
    is_database_missing_error,
    run_migrations,
    wait_for_database,
)
from program.managers.event_manager import EventManager
from program.media.filesystem_entry import FilesystemEntry
from program.media.item import Episode, MediaItem, Movie, Season, Show
from program.media.state import States
from program.scheduling import ProgramScheduler
from program.services.content import (
    Listrr,
    Mdblist,
    Overseerr,
    PlexWatchlist,
    TraktContent,
)
from program.services.downloaders import Downloader
from program.services.indexers import IndexerService
from program.services.notifications import NotificationService
from program.services.post_processing import PostProcessing
from program.services.scrapers import Scraping
from program.services.updaters import Updater
from program.settings import settings_manager
from program.settings.models import get_version
from program.utils import data_dir_path
from program.utils.logging import logger, setup_logger

from .services.filesystem import FilesystemService
from .state_transition import process_event
from .types import Event


@dataclass
class Services:
    overseerr: Overseerr
    plex_watchlist: PlexWatchlist
    listrr: Listrr
    mdblist: Mdblist
    trakt: TraktContent
    indexer: IndexerService
    scraping: Scraping
    updater: Updater
    downloader: Downloader
    filesystem: FilesystemService
    post_processing: PostProcessing
    notifications: NotificationService

    @property
    def enabled_services(self) -> list[Runner]:
        """Get a list of enabled services."""

        return [service for service in self.to_dict().values() if service.enabled]

    @property
    def initialized_services(self) -> list[Runner]:
        """Get a list of initialized services."""

        return [service for service in self.enabled_services if service.initialized]

    @property
    def content_services(self) -> list[Runner]:
        """Get all services that are content services."""

        return [
            service
            for service in self.enabled_services
            if service.initialized and service.is_content_service
        ]

    def to_dict(self) -> dict[str, Runner]:
        return {
            field.name: getattr(self, field.name)
            for field in self.__dataclass_fields__.values()
        }

    def __getitem__(self, key: str) -> Runner:
        return getattr(self, key)


class Program(threading.Thread):
    """Program class"""

    def __init__(self):
        super().__init__(name="Riven")

        self.initialized = False
        self.running = False
        self.services: Services | None = None
        self._reconfig_lock = threading.Lock()
        self.enable_trace = settings_manager.settings.tracemalloc
        self.em = EventManager()
        self.scheduler_manager = ProgramScheduler(self)
        self.outbox_dispatcher = OutboxDispatcher(self)
        self.outbox_dispatcher.register_handler(
            "retry_library_item", self._handle_retry_library_item
        )
        self.outbox_dispatcher.register_handler(
            "realdebrid.poll_transfer", self._handle_realdebrid_poll_transfer
        )

        if self.enable_trace:
            import tracemalloc

            tracemalloc.start()
            self.malloc_time = time.monotonic() - 50
            self.last_snapshot: Snapshot | None = None

    def initialize_apis(self):
        changed = settings_manager.last_changed_top_keys
        if (
            self.initialized
            and changed is not None
            and changed.isdisjoint({"content", "updaters"})
        ):
            logger.debug(
                "Skipping API client rebuild; changed settings do not affect "
                f"content/updaters: {sorted(changed)}"
            )
            return

        bootstrap_apis()

    # Top-level settings keys that require closing and remounting RivenVFS.
    # Content / ranking / scraping / notifications / etc. only rebuild services.
    _VFS_REINIT_TOP_KEYS = frozenset({"filesystem", "downloaders"})
    # These values are read dynamically or snapshotted by each new MediaStream.
    # Rebuilding every service for them blocks the settings request and can stall
    # active FUSE reads even though the mount itself remains open.
    _RUNTIME_ONLY_TOP_KEYS = frozenset(
        {
            "stream",
            "logging",
            "log_level",
            "enable_network_tracing",
            "enable_stream_tracing",
            "stream_tracing_sample_every",
        }
    )

    def initialize_services(self):
        """Initialize all services.

        Skips filesystem.close() + VFS remount when the last settings load only
        changed non-VFS keys (e.g. content.trakt lists). Unknown / full reloads
        (startup, setattr path) still remount.
        """
        with self._reconfig_lock:
            changed = settings_manager.last_changed_top_keys
            previous = self.services

            if previous is not None and changed and changed & {"logging", "log_level"}:
                setup_logger(settings_manager.settings.log_level)

            if (
                previous is not None
                and changed is not None
                and changed.issubset(self._RUNTIME_ONLY_TOP_KEYS)
            ):
                logger.debug(
                    f"No service rebuild required for settings keys: {sorted(changed)}"
                )
                return

            remount_filesystem = changed is None or bool(
                changed & self._VFS_REINIT_TOP_KEYS
            )

            if previous and remount_filesystem:
                try:
                    shutdown_svc = getattr(self.em, "shutdown_service_executor", None)
                    if callable(shutdown_svc):
                        shutdown_svc("Downloader", wait=True)
                except Exception:
                    logger.exception("Failed to drain Downloader jobs before remount")
                try:
                    previous.filesystem.close()
                except Exception:
                    logger.exception("Failed to close previous filesystem service")
                try:
                    close_dl = getattr(previous.downloader, "close", None)
                    if callable(close_dl):
                        close_dl()
                except Exception:
                    logger.exception("Failed to close previous downloader service")
            elif previous and not remount_filesystem:
                logger.debug(
                    "Skipping VFS remount; changed settings keys do not affect "
                    f"filesystem/downloaders: {sorted(changed) if changed else []}"
                )

            # Instantiate services fresh on each settings change; settings_manager observers handle reinit
            if remount_filesystem or previous is None:
                _downloader = Downloader()
                _filesystem = FilesystemService(_downloader)
            else:
                # Keep mounted VFS + its downloader; rebuild everything else.
                _downloader = previous.downloader
                _filesystem = previous.filesystem

            self.services = Services(
                overseerr=Overseerr(),
                plex_watchlist=PlexWatchlist(),
                listrr=Listrr(),
                mdblist=Mdblist(),
                trakt=TraktContent(),
                indexer=IndexerService(),
                scraping=Scraping(),
                updater=Updater(),
                downloader=_downloader,
                filesystem=_filesystem,
                post_processing=PostProcessing(),
                notifications=NotificationService(),
            )

            if (
                len(
                    [
                        service
                        for service in self.services.enabled_services
                        if service.initialized
                    ]
                )
                == 0
            ):
                logger.warning(
                    "No content services initialized, items need to be added manually."
                )

            if not self.services.scraping.initialized:
                logger.error(
                    "No Scraping service initialized, you must enable at least one."
                )

            if not self.services.downloader.initialized:
                logger.error(
                    "No Downloader service initialized, you must enable at least one."
                )

            if not self.services.filesystem.initialized:
                logger.error(
                    "Filesystem service failed to initialize, check your settings."
                )

            if not self.services.updater.initialized:
                logger.info(
                    "No library updater initialized; manual request processing remains enabled."
                )

            # Warn about optional content that failed init without blocking the pipeline
            failed_content = [
                s.key
                for s in self.services.enabled_services
                if s.is_content_service and not s.initialized
            ]
            if failed_content:
                logger.warning(
                    "Content services failed to initialize and will be skipped: "
                    f"{', '.join(failed_content)}"
                )

            if self.enable_trace:
                import tracemalloc

                self.last_snapshot = tracemalloc.take_snapshot()

    @property
    def is_valid(self) -> bool:
        """Validate that core pipeline services are initialized.

        Optional content sources (Trakt, Overseerr, Mdblist, etc.) must not
        block scraping/download when they fail to initialize while remaining
        enabled in settings.
        """

        if not self.services:
            return True

        # Updaters are post-processing integrations. They must not block the
        # request/download pipeline when no provider is configured; manual
        # requests still need to reach persistence and the filesystem.
        core = (
            self.services.indexer,
            self.services.scraping,
            self.services.downloader,
            self.services.filesystem,
        )
        return all(s.initialized for s in core if s.enabled)

    def _log_pipeline_blockers(self) -> None:
        """Log once which services are preventing the main loop from draining."""

        if not self.services:
            return

        failed_core = [
            s.key
            for s in (
                self.services.indexer,
                self.services.scraping,
                self.services.downloader,
                self.services.filesystem,
            )
            if s.enabled and not s.initialized
        ]
        failed_content = [
            s.key
            for s in self.services.enabled_services
            if s.is_content_service and not s.initialized
        ]
        if failed_core:
            logger.error(
                f"Pipeline paused; core services not ready: {', '.join(failed_core)}"
            )
        if failed_content:
            logger.warning(
                "Content services failed to initialize and will be skipped: "
                f"{', '.join(failed_content)}"
            )

    def _recover_core_services(self) -> None:
        """Retry startup-unavailable core integrations without rebuilding the VFS."""

        if not self.services or self.services.scraping.initialized:
            return

        if self.services.scraping.reinitialize():
            logger.success("Scraping service recovered after a startup retry")

    def validate_database(self) -> bool:
        """Validate that the database is accessible (single probe, no retry)."""

        try:
            with db_session() as session:
                session.execute(text("SELECT 1"))
                return True
        except Exception:
            logger.error("Database connection failed. Is the database running?")
            return False

    def _ensure_database_ready(self) -> bool:
        """Wait for Postgres readiness; create the DB only when it is truly missing.

        Returns False when startup should abort (exhausted retries or create failed).
        """

        try:
            wait_for_database()
            return True
        except Exception as exc:
            if not is_database_missing_error(exc):
                logger.error(
                    "Database connection failed. Is the database running and reachable "
                    f"on the Compose network (service name riven_postgres / alias riven-db)? "
                    f"Last error: {exc}"
                )
                return False

        # TODO: We should really make this configurable via frontend...
        logger.log("PROGRAM", "Database not found, trying to create database")
        if not create_database_if_not_exists():
            logger.error("Failed to create database, exiting")
            return False
        logger.success("Database created successfully")

        try:
            wait_for_database(timeout_seconds=30.0)
            return True
        except Exception as exc:
            logger.error(
                f"Database still unavailable after create, exiting. Last error: {exc}"
            )
            return False

    def _wait_for_initial_filesystem_sync(self) -> bool:
        """Keep startup unready until the initial VFS tree is fully published."""
        if not self.services:
            logger.error("Cannot complete startup: filesystem services are unavailable")
            return False

        logger.info("Waiting for initial RivenVFS full sync to complete")
        if self.services.filesystem.wait_until_ready(timeout=None):
            return True

        logger.error(
            "Cannot complete startup: RivenVFS did not reach READY after initial sync"
        )
        return False

    def start(self):
        """
        Start the Riven program: ensure configuration and database readiness, initialize APIs and services, wait for initial VFS synchronization, schedule background jobs, and start the main thread and scheduler.

        This method prepares runtime state and external integrations by registering settings observers, creating the data directory and default settings if missing, initializing APIs and services after database migrations, waiting until the initial VFS tree is fully published, computing and logging item counts (including filesystem-backed items), configuring executors and the background scheduler, scheduling periodic service and maintenance tasks, starting the thread and scheduler, and marking the program as initialized.
        """

        latest_version = get_version()

        logger.log("PROGRAM", f"Riven v{latest_version} starting!")

        settings_manager.register_observer(self.initialize_apis)
        settings_manager.register_observer(self.initialize_services)

        os.makedirs(data_dir_path, exist_ok=True)

        if not settings_manager.settings_file.exists():
            logger.log("PROGRAM", "Settings file not found, creating default settings")
            settings_manager.save()

        self.initialize_apis()

        if not self._ensure_database_ready():
            return

        run_migrations()

        self.initialize_services()

        if not self._wait_for_initial_filesystem_sync():
            return

        with db_session() as session:
            from sqlalchemy import exists

            movies_with_fs = session.execute(
                select(func.count(Movie.id)).where(
                    exists().where(FilesystemEntry.media_item_id == Movie.id)
                )
            ).scalar_one()
            episodes_with_fs = session.execute(
                select(func.count(Episode.id)).where(
                    exists().where(FilesystemEntry.media_item_id == Episode.id)
                )
            ).scalar_one()
            total_with_fs = movies_with_fs + episodes_with_fs
            total_movies = session.execute(select(func.count(Movie.id))).scalar_one()
            total_shows = session.execute(select(func.count(Show.id))).scalar_one()
            total_seasons = session.execute(select(func.count(Season.id))).scalar_one()
            total_episodes = session.execute(
                select(func.count(Episode.id))
            ).scalar_one()
            total_items = session.execute(select(func.count(MediaItem.id))).scalar_one()

            logger.log(
                "ITEM", f"Movies: {total_movies} (With filesystem: {movies_with_fs})"
            )
            logger.log("ITEM", f"Shows: {total_shows}")
            logger.log("ITEM", f"Seasons: {total_seasons}")
            logger.log(
                "ITEM",
                f"Episodes: {total_episodes} (With filesystem: {episodes_with_fs})",
            )
            logger.log(
                "ITEM", f"Total Items: {total_items} (With filesystem: {total_with_fs})"
            )

        self.scheduler_manager.start()
        self.outbox_dispatcher.start()

        self.initialized = True
        super().start()
        logger.success("Riven is running!")

    def display_top_allocators(
        self,
        snapshot: Snapshot,
        limit: int = 10,
    ):
        import psutil

        process = psutil.Process(os.getpid())

        if self.last_snapshot:
            top_stats = snapshot.compare_to(self.last_snapshot, "lineno")
        else:
            top_stats = snapshot.statistics("lineno")

        logger.debug("Top %s lines" % limit)

        for index, stat in enumerate(top_stats[:limit], 1):
            frame = stat.traceback[0]
            # replace "/path/to/module/file.py" with "module/file.py"
            filename = os.sep.join(frame.filename.split(os.sep)[-2:])
            logger.debug(
                "#%s: %s:%s: %.1f KiB"
                % (index, filename, frame.lineno, stat.size / 1024)
            )
            line = linecache.getline(frame.filename, frame.lineno).strip()

            if line:
                logger.debug("    %s" % line)

        other = top_stats[limit:]

        if other:
            size = sum(stat.size for stat in other)
            logger.debug("%s other: %.1f MiB" % (len(other), size / (1024 * 1024)))

        total = sum(stat.size for stat in top_stats)
        logger.debug("Total allocated size: %.1f MiB" % (total / (1024 * 1024)))
        logger.debug(
            f"Process memory: {process.memory_info().rss / (1024 * 1024):.2f} MiB"
        )

    def dump_tracemalloc(self):
        import tracemalloc

        if time.monotonic() - self.malloc_time > 60:
            self.malloc_time = time.monotonic()
            snapshot = tracemalloc.take_snapshot()
            self.display_top_allocators(snapshot)

    def run(self):
        logged_invalid = False
        last_recovery_attempt = 0.0
        recovery_interval_seconds = 10.0
        while self.initialized:
            if not self.is_valid:
                if not logged_invalid:
                    self._log_pipeline_blockers()
                    logged_invalid = True

                if (
                    time.monotonic() - last_recovery_attempt
                    >= recovery_interval_seconds
                ):
                    last_recovery_attempt = time.monotonic()
                    self._recover_core_services()

                time.sleep(1)
                continue
            logged_invalid = False

            try:
                event = self.em.next()

                if self.enable_trace:
                    self.dump_tracemalloc()
            except Empty:
                if self.enable_trace:
                    self.dump_tracemalloc()

                time.sleep(0.1)
                continue

            try:
                if event.item_id:
                    existing_item = db_functions.get_item_by_id(event.item_id)
                else:
                    existing_item = None

                processed_event = process_event(
                    event.emitted_by,
                    existing_item,
                    event.content_item,
                    event.overrides,
                )

                next_service = processed_event.service
                items_to_submit = processed_event.related_media_items

                if items_to_submit:
                    for item_to_submit in items_to_submit:
                        if not next_service:
                            self.em.add_event_to_queue(
                                Event(
                                    emitted_by="StateTransition",
                                    item_id=item_to_submit.id,
                                )
                            )
                        else:
                            # We are in the database, pass on id.
                            if item_to_submit.id:
                                event = Event(
                                    next_service,
                                    item_id=item_to_submit.id,
                                    overrides=processed_event.overrides,
                                )
                            # We are not, lets pass the MediaItem
                            else:
                                event = Event(
                                    next_service,
                                    content_item=item_to_submit,
                                    overrides=processed_event.overrides,
                                )

                            # Event will be added to running when job actually starts in submit_job
                            self.em.submit_job(next_service, self, event)
            except Exception:
                logger.exception("Unhandled exception in main event loop; continuing")

    def _handle_retry_library_item(
        self, op: OperationLedger, payload: dict[str, Any]
    ) -> None:
        """
        Durable outbox worker handler for 'retry_library_item' operations.

        Validates media item existence and state eligibility before re-entering
        the canonical EventManager processing pipeline.
        """
        raw_item_id = payload.get("item_id")
        item_id = raw_item_id if isinstance(raw_item_id, int) else op.media_item_id
        if not item_id:
            logger.warning(
                f"RetryLibrary outbox operation {op.id} missing valid item_id in payload: {payload}"
            )
            return

        with db_session() as session:
            item = session.get(MediaItem, item_id)
            if not item:
                logger.info(
                    f"RetryLibrary: MediaItem ID {item_id} no longer exists, skipping retry."
                )
                return

            if item.type not in ("movie", "show"):
                logger.info(
                    f"RetryLibrary: MediaItem {item.log_string} is type '{item.type}' (not movie/show), skipping retry."
                )
                return

            if item.last_state in (
                States.Completed,
                States.Unreleased,
                States.Paused,
                States.Failed,
            ):
                logger.info(
                    f"RetryLibrary: MediaItem {item.log_string} is in non-retryable state '{item.last_state}', skipping retry."
                )
                return

            if item.is_parent_blocked():
                logger.info(
                    f"RetryLibrary: MediaItem {item.log_string} is parent blocked, skipping retry."
                )
                return

        active_em_ids = self.em.get_active_item_ids()
        if item_id in active_em_ids:
            logger.info(
                f"RetryLibrary: MediaItem ID {item_id} is already active in EventManager queue/running, skipping duplicate event."
            )
            return

        queued = self.em.add_event(Event(emitted_by="RetryLibrary", item_id=item_id))
        if queued:
            logger.info(
                f"RetryLibrary: Successfully enqueued event for MediaItem ID {item_id} via EventManager"
            )
        else:
            logger.info(
                f"RetryLibrary: EventManager skipped/deduped retry event for MediaItem ID {item_id}"
            )

    def _handle_realdebrid_poll_transfer(
        self, op: OperationLedger, payload: dict[str, Any]
    ) -> Any:
        """
        Durable outbox worker handler for 'realdebrid.poll_transfer' operations.
        Polls active transfer and reschedules if still downloading, or ingests when ready.
        """
        from program.services.downloaders.realdebrid_transfers import (
            rd_transfers_service,
        )

        return rd_transfers_service.poll_transfer_operation(op, payload)

    def stop(self):
        if not self.initialized:
            return

        self.initialized = False
        self.outbox_dispatcher.stop()
        self.scheduler_manager.stop()
        self.em.shutdown(wait=True)

        if self.services:
            self.services.filesystem.close()
            close_dl = getattr(self.services.downloader, "close", None)
            if callable(close_dl):
                close_dl()

        logger.log("PROGRAM", "Riven has been stopped.")


riven = Program()
