"""VFS characterization tests (mount-free; stubs pyfuse3 when unavailable)."""

from __future__ import annotations

import errno
import sys
import types
from datetime import datetime
from threading import Event
from threading import Thread as RealThread
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import trio


def _ensure_pyfuse3() -> None:
    """Install a minimal pyfuse3 stub when Operations is unavailable.

    Real pyfuse3 is Linux-only. Unit tests never mount FUSE; they only need
    helpers and the Operations base class used by RivenVFS.
    """
    existing = sys.modules.get("pyfuse3")
    if existing is not None and hasattr(existing, "Operations"):
        return
    try:
        import pyfuse3 as installed

        if hasattr(installed, "Operations"):
            return
    except ImportError:
        pass

    errno_mod = types.ModuleType("pyfuse3.errno")
    for name in ("ENOENT", "EIO", "EACCES", "EINVAL", "EPERM", "EBADF", "ENOTDIR"):
        setattr(errno_mod, name, getattr(errno, name, 2))

    stub = types.ModuleType("pyfuse3")

    class InodeT(int):
        pass

    class FileHandleT(int):
        pass

    class ModeT(int):
        pass

    class FileInfo:
        def __init__(self, fh=0, keep_cache: bool = False, direct_io: bool = False):
            self.fh = fh
            self.keep_cache = keep_cache
            self.direct_io = direct_io

    class EntryAttributes:
        pass

    class FUSEError(OSError):
        def __init__(self, err: int):
            super().__init__(err, "fuse error")
            self.errno = err

    class RequestContext:
        pass

    stub.Operations = object
    stub.default_options = frozenset()
    stub.InodeT = InodeT
    stub.FileNameT = bytes
    stub.FileHandleT = FileHandleT
    stub.ModeT = ModeT
    stub.FileInfo = FileInfo
    stub.EntryAttributes = EntryAttributes
    stub.StatvfsData = type("StatvfsData", (), {})
    stub.FUSEError = FUSEError
    stub.RequestContext = RequestContext
    stub.ROOT_INODE = InodeT(1)
    stub.errno = errno_mod

    def _noop(*_args, **_kwargs):
        return None

    stub.readdir_reply = _noop
    stub.init = _noop
    stub.main = _noop
    stub.terminate = _noop
    stub.invalidate_inode = _noop
    stub.invalidate_entry_async = _noop
    stub.trio_token = None
    sys.modules["pyfuse3"] = stub
    sys.modules["pyfuse3.errno"] = errno_mod


_ensure_pyfuse3()

import pyfuse3

from program.services.filesystem.vfs.rivenvfs import RivenVFS
from program.services.filesystem.vfs.vfs_node import VFSDirectory, VFSFile


@pytest.fixture
def mock_vfs(tmp_path):
    cache_dir = tmp_path / "riven-cache"
    cache_dir.mkdir()

    with (
        patch("pyfuse3.init"),
        patch("threading.Thread"),
        patch("kink.di"),
        patch(
            "program.services.filesystem.vfs.rivenvfs.settings_manager"
        ) as mock_settings,
        patch.object(RivenVFS, "sync", return_value=None),
    ):
        mock_settings.settings.filesystem.cache_dir = cache_dir
        mock_settings.settings.filesystem.cache_hot_dir = None
        mock_settings.settings.filesystem.cache_max_size_mb = 100
        mock_settings.settings.filesystem.tmpfs_cache_max_mb = 1024
        mock_settings.settings.filesystem.cache_ttl_seconds = 3600
        mock_settings.settings.filesystem.cache_eviction = "LRU"
        mock_settings.settings.filesystem.cache_metrics = False
        mock_settings.settings.filesystem.library_profiles = {}

        vfs = RivenVFS(mountpoint=str(tmp_path / "mock_mtpt"), downloader=MagicMock())
        vfs._thread.is_alive.return_value = False
        vfs._is_mountpoint_mounted = MagicMock(return_value=False)
        vfs._force_unmount_mountpoint = MagicMock()
        vfs.vfs_db = MagicMock()
        vfs.vfs_db.get_subtitle_content = MagicMock(return_value=b"subtitle data")
        # FUSE thread is mocked, so the Trio lock never gets created in _fuse_runner.
        vfs._active_streams_lock = MagicMock()
        vfs._active_streams_lock.__aenter__ = AsyncMock(return_value=None)
        vfs._active_streams_lock.__aexit__ = AsyncMock(return_value=None)
        yield vfs


@pytest.mark.parametrize(
    ("getuid", "getgid", "expected_uid", "expected_gid"),
    [
        (None, None, 0, 0),
        (lambda: 1000, lambda: 1001, 1000, 1001),
    ],
)
def test_getattr_uses_platform_owner_functions_when_available(
    mock_vfs, monkeypatch, getuid, getgid, expected_uid, expected_gid
):
    root = mock_vfs._root

    async def _run() -> None:
        monkeypatch.setattr(
            "program.services.filesystem.vfs.rivenvfs.os.getuid",
            getuid,
            raising=False,
        )
        monkeypatch.setattr(
            "program.services.filesystem.vfs.rivenvfs.os.getgid",
            getgid,
            raising=False,
        )
        attrs = await mock_vfs.getattr(root.inode)
        assert (attrs.st_uid, attrs.st_gid) == (expected_uid, expected_gid)

    trio.run(_run)


def test_subtitle_caching(mock_vfs):
    """Reading a subtitle file multiple times only queries the DB once."""

    async def _run() -> None:
        fh = pyfuse3.FileHandleT(1)
        mock_vfs._file_handles[fh] = {
            "inode": 100,
            "last_read_end": 0,
            "subtitle_content": None,
        }

        mock_node = VFSFile(
            name="sub.srt",
            inode=pyfuse3.InodeT(100),
            parent=mock_vfs._root,
            original_filename="subtitle:parent:en",
            file_size=100,
            created_at="2020-01-01T00:00:00",
            updated_at="2020-01-01T00:00:00",
            entry_type="subtitle",
        )
        mock_vfs._inode_to_node[100] = mock_node

        with patch("program.services.filesystem.vfs.rivenvfs.di") as di_mock:
            di_mock.__getitem__.return_value = AsyncMock()

            data1 = await mock_vfs.read(fh, 0, 5)
            assert data1 == b"subti"

            data2 = await mock_vfs.read(fh, 5, 4)
            assert data2 == b"tle "

            mock_vfs.vfs_db.get_subtitle_content.assert_called_once_with("parent", "en")

    trio.run(_run)


def test_readdir_empty_directory(mock_vfs):
    """readdir on an empty directory returns . and .. without ENOENT."""

    async def _run() -> None:
        # readdir treats fh as the directory inode.
        fh = pyfuse3.FileHandleT(200)

        mock_node = VFSDirectory(
            name="empty_dir",
            inode=pyfuse3.InodeT(200),
            parent=mock_vfs._root,
        )
        mock_vfs._inode_to_node[200] = mock_node

        mock_vfs._get_path_from_inode = MagicMock(return_value="/empty_dir")
        mock_vfs._list_directory_cached = MagicMock(return_value=[])
        mock_vfs.getattr = AsyncMock()

        try:
            await mock_vfs.readdir(fh, 0, MagicMock())
        except pyfuse3.FUSEError as e:
            if e.errno == getattr(errno, "ENOENT", 2):
                pytest.fail("readdir raised ENOENT on empty directory")

    trio.run(_run)


def test_readdir_skips_concurrently_unlinked_child_without_enoent(mock_vfs):
    """readdir must skip entries that raise ENOENT during getattr without failing the listing (BUG-POST-2)."""

    async def _run() -> None:
        fh = pyfuse3.FileHandleT(300)
        dir_node = VFSDirectory(
            name="test_dir",
            inode=pyfuse3.InodeT(300),
            parent=mock_vfs._root,
        )
        child_deleted = VFSFile(
            name="deleted.mkv",
            inode=pyfuse3.InodeT(301),
            parent=dir_node,
            original_filename="deleted.mkv",
            file_size=1000,
            created_at="2020-01-01T00:00:00",
            updated_at="2020-01-01T00:00:00",
            entry_type="file",
        )
        child_active = VFSFile(
            name="active.mkv",
            inode=pyfuse3.InodeT(302),
            parent=dir_node,
            original_filename="active.mkv",
            file_size=2000,
            created_at="2020-01-01T00:00:00",
            updated_at="2020-01-01T00:00:00",
            entry_type="file",
        )
        dir_node.children["deleted.mkv"] = child_deleted
        dir_node.children["active.mkv"] = child_active
        mock_vfs._inode_to_node[300] = dir_node
        mock_vfs._inode_to_node[302] = child_active
        # Node 301 is omitted from _inode_to_node, so getattr(301) will raise FUSEError(ENOENT)

        emitted_names: list[bytes] = []

        with patch(
            "pyfuse3.readdir_reply",
            side_effect=lambda token, name, attrs, offset: (
                emitted_names.append(name) or True
            ),
        ):
            await mock_vfs.readdir(fh, 0, MagicMock())

        # Assert active.mkv and dot entries were emitted, while deleted.mkv was skipped
        assert b"active.mkv" in emitted_names
        assert b"." in emitted_names
        assert b".." in emitted_names
        assert b"deleted.mkv" not in emitted_names

    trio.run(_run)


def test_readdir_skips_child_unlinked_between_getattr_and_reply(mock_vfs):
    """readdir must skip a child unlinked after getattr returns without recording lookup_counts."""

    async def _run() -> None:
        fh = pyfuse3.FileHandleT(305)
        dir_node = VFSDirectory(
            name="race_dir",
            inode=pyfuse3.InodeT(305),
            parent=mock_vfs._root,
        )
        child_raced = VFSFile(
            name="raced.mkv",
            inode=pyfuse3.InodeT(306),
            parent=dir_node,
            original_filename="raced.mkv",
            file_size=1000,
            created_at="2020-01-01T00:00:00",
            updated_at="2020-01-01T00:00:00",
            entry_type="file",
        )
        child_kept = VFSFile(
            name="kept.mkv",
            inode=pyfuse3.InodeT(307),
            parent=dir_node,
            original_filename="kept.mkv",
            file_size=2000,
            created_at="2020-01-01T00:00:00",
            updated_at="2020-01-01T00:00:00",
            entry_type="file",
        )
        dir_node.children["raced.mkv"] = child_raced
        dir_node.children["kept.mkv"] = child_kept
        mock_vfs._inode_to_node[305] = dir_node
        mock_vfs._inode_to_node[306] = child_raced
        mock_vfs._inode_to_node[307] = child_kept

        orig_getattr = mock_vfs.getattr

        async def getattr_with_concurrent_unlink(inode, ctx=None):
            attrs = await orig_getattr(inode, ctx)
            if inode == 306:
                mock_vfs._inode_to_node.pop(306, None)
            return attrs

        emitted_names: list[bytes] = []
        with (
            patch.object(
                mock_vfs, "getattr", side_effect=getattr_with_concurrent_unlink
            ),
            patch(
                "pyfuse3.readdir_reply",
                side_effect=lambda token, name, attrs, offset: (
                    emitted_names.append(name) or True
                ),
            ),
        ):
            await mock_vfs.readdir(fh, 0, MagicMock())

        assert b"." in emitted_names
        assert b".." in emitted_names
        assert b"kept.mkv" in emitted_names
        assert b"raced.mkv" not in emitted_names
        assert 306 not in mock_vfs._lookup_counts
        assert mock_vfs._lookup_counts[307] == 1

    trio.run(_run)


def test_stream_timeout_concurrency(mock_vfs):
    """_monitor_stream_timeouts and release() must not race on _active_streams."""

    class MockStream:
        def __init__(self):
            self.is_timed_out = True

        async def close(self):
            await trio.sleep(0.01)

    async def _run() -> None:
        mock_vfs._active_streams_lock = trio.Lock()
        mock_vfs._active_streams["test_path:1"] = MockStream()

        async def run_monitor():
            try:
                with trio.fail_after(0.05):
                    await mock_vfs._monitor_stream_timeouts()
            except trio.TooSlowError:
                pass

        async def run_release():
            mock_vfs._inode_to_node[300] = MagicMock(path="test_path")
            mock_vfs._file_handles[1] = {"inode": 300}
            await trio.sleep(0.005)
            await mock_vfs.release(1)

        try:
            async with trio.open_nursery() as nursery:
                nursery.start_soon(run_monitor)
                nursery.start_soon(run_release)
        except Exception as e:
            pytest.fail(f"Concurrency test failed with exception: {e}")

        assert "test_path:1" not in mock_vfs._active_streams

    trio.run(_run)


def test_close_waits_for_fuse_thread_and_unmounts(mock_vfs):
    """close() should wait for the background thread and force cleanup if needed."""

    mock_vfs._thread.is_alive.side_effect = [True, True, False]

    with (
        patch.object(pyfuse3, "trio_token", object(), create=True),
        patch("program.services.filesystem.vfs.rivenvfs.trio.from_thread.run"),
        patch.object(mock_vfs, "_is_mountpoint_mounted", return_value=True),
        patch.object(mock_vfs, "_force_unmount_mountpoint") as force_unmount,
    ):
        mock_vfs.close()

    mock_vfs._thread.join.assert_called_once_with(timeout=10)
    force_unmount.assert_called_once_with(mock_vfs._mountpoint)


def test_close_is_noop_after_instance_is_fully_unmounted(mock_vfs):
    """A stale instance must not use pyfuse3 globals owned by a newer mount."""

    mock_vfs._thread.is_alive.return_value = False

    with (
        patch.object(pyfuse3, "trio_token", object(), create=True),
        patch(
            "program.services.filesystem.vfs.rivenvfs.trio.from_thread.run"
        ) as request_unmount,
        patch.object(mock_vfs, "_is_mountpoint_mounted", return_value=False),
        patch.object(mock_vfs, "_force_unmount_mountpoint") as force_unmount,
    ):
        mock_vfs.close()

    request_unmount.assert_not_called()
    mock_vfs._thread.join.assert_not_called()
    force_unmount.assert_not_called()


def test_get_parent_inodes_collects_ancestors(mock_vfs):
    """Ancestor inodes from a file node up to (but not including) root are collected."""

    root = mock_vfs._root
    movies = VFSDirectory(name="movies", inode=pyfuse3.InodeT(2), parent=root)
    nested = VFSDirectory(name="Action", inode=pyfuse3.InodeT(3), parent=movies)
    file_node = VFSFile(
        name="movie.mkv",
        inode=pyfuse3.InodeT(4),
        parent=nested,
        original_filename="movie.mkv",
        file_size=100,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )

    parents = mock_vfs._get_parent_inodes(file_node)
    assert parents == [pyfuse3.InodeT(3), pyfuse3.InodeT(2)]


def test_sync_full_preserves_pinned_file_without_replacing_new_root(mock_vfs):
    """Pinned nodes retain their old ancestry, but never replace ROOT_INODE."""

    old_root = mock_vfs._root
    parent = VFSDirectory(name="movies", inode=pyfuse3.InodeT(10), parent=old_root)
    old_root.add_child(parent)
    pinned_file = VFSFile(
        name="movie.mkv",
        inode=pyfuse3.InodeT(11),
        parent=parent,
        original_filename="movie.mkv",
        file_size=100,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )
    parent.add_child(pinned_file)
    mock_vfs._inode_to_node = {
        pyfuse3.ROOT_INODE: old_root,
        parent.inode: parent,
        pinned_file.inode: pinned_file,
    }
    mock_vfs._file_handles = {pyfuse3.FileHandleT(1): {"inode": pinned_file.inode}}

    session = MagicMock()
    session.query.return_value.filter.return_value.all.return_value = []
    with patch(
        "program.services.filesystem.vfs.rivenvfs.db_session"
    ) as mock_db_session:
        mock_db_session.return_value.__enter__.return_value = session
        mock_vfs._sync_full()

    assert mock_vfs._inode_to_node[pyfuse3.ROOT_INODE] is mock_vfs._root
    assert mock_vfs._root is not old_root
    assert mock_vfs._inode_to_node[parent.inode] is mock_vfs._root.get_child("movies")
    assert pinned_file.parent is parent
    assert mock_vfs._inode_to_node[pinned_file.inode] is pinned_file


def test_sync_full_concurrent_readers_see_published_tree_until_atomic_swap(mock_vfs):
    """During _sync_full(), active readers continue seeing the published tree without disruption."""

    initial_root = mock_vfs._root
    movies_dir = VFSDirectory(
        name="movies", inode=pyfuse3.InodeT(101), parent=initial_root
    )
    initial_root.add_child(movies_dir)
    existing_file = VFSFile(
        name="existing_movie.mkv",
        inode=pyfuse3.InodeT(102),
        parent=movies_dir,
        original_filename="existing_movie.mkv",
        file_size=500,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )
    movies_dir.add_child(existing_file)
    mock_vfs._inode_to_node = {
        pyfuse3.ROOT_INODE: initial_root,
        movies_dir.inode: movies_dir,
        existing_file.inode: existing_file,
    }

    # Verify initial state via published tree lookup / node
    dirents = mock_vfs._inode_to_node.get(movies_dir.inode)
    assert dirents is not None
    assert "existing_movie.mkv" in dirents.children

    # Track reader view halfway through sync
    reader_saw_file_during_sync = False
    staging_was_active_during_sync = False

    def mock_add(item):
        nonlocal reader_saw_file_during_sync, staging_was_active_during_sync
        # Check that staging is active
        if mock_vfs._staging_tree is not None:
            staging_was_active_during_sync = True
        # Check that concurrent reader querying self._inode_to_node still sees existing_file
        node_during = mock_vfs._inode_to_node.get(movies_dir.inode)
        if node_during is not None and "existing_movie.mkv" in node_during.children:
            reader_saw_file_during_sync = True
        return True

    item_mock = MagicMock()
    item_mock.id = 999
    entry_mock = MagicMock()
    entry_mock.media_item = item_mock
    entry_mock.library_profiles = []

    def mock_query(model):
        q = MagicMock()
        if "MediaEntry" in str(model):
            q.filter.return_value.all.return_value = [entry_mock]
        else:
            q.filter.return_value.all.return_value = [item_mock]
        return q

    session = MagicMock()
    session.query.side_effect = mock_query

    with (
        patch("program.services.filesystem.vfs.rivenvfs.db_session") as mock_db_session,
        patch.object(mock_vfs, "add", side_effect=mock_add),
    ):
        mock_db_session.return_value.__enter__.return_value = session
        mock_vfs._sync_full()

    assert staging_was_active_during_sync is True
    assert reader_saw_file_during_sync is True
    assert mock_vfs._staging_tree is None
    # Swapped to new tree
    assert mock_vfs._root is not initial_root


def test_sync_full_error_preserves_published_tree_rollback(mock_vfs):
    """When an unhandled exception occurs in _sync_full(), the published tree is untouched."""

    initial_root = mock_vfs._root
    movies_dir = VFSDirectory(
        name="movies", inode=pyfuse3.InodeT(201), parent=initial_root
    )
    initial_root.add_child(movies_dir)
    existing_file = VFSFile(
        name="safe_movie.mkv",
        inode=pyfuse3.InodeT(202),
        parent=movies_dir,
        original_filename="safe_movie.mkv",
        file_size=1000,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )
    movies_dir.add_child(existing_file)
    mock_vfs._inode_to_node = {
        pyfuse3.ROOT_INODE: initial_root,
        movies_dir.inode: movies_dir,
        existing_file.inode: existing_file,
    }

    item_mock = MagicMock()
    item_mock.id = 888
    session = MagicMock()
    session.query.side_effect = RuntimeError("Fatal DB failure")

    with (
        patch("program.services.filesystem.vfs.rivenvfs.db_session") as mock_db_session,
    ):
        mock_db_session.return_value.__enter__.return_value = session
        with pytest.raises(RuntimeError, match="Fatal DB failure"):
            mock_vfs._sync_full()

    # Verify staging was cleanly cleaned up
    assert mock_vfs._staging_tree is None
    # Verify the published tree was NEVER replaced
    assert mock_vfs._root is initial_root
    assert mock_vfs._inode_to_node[existing_file.inode] is existing_file
    dirents = mock_vfs._list_directory_cached("/movies")
    assert dirents is not None
    assert len(dirents) == 1
    assert dirents[0]["name"] == "safe_movie.mkv"
    assert dirents[0]["is_directory"] is False


def test_remove_parent_recursively_removes_children_only(mock_vfs):
    """Show and Season parents recurse into leaves without processing themselves."""

    from program.media.item import Season, Show

    show = MagicMock(spec=Show)
    first_season = MagicMock(spec=Season)
    second_season = MagicMock(spec=Season)
    first_episode = MagicMock()
    second_episode = MagicMock()
    show.seasons = [first_season, second_season]
    first_season.episodes = [first_episode]
    second_season.episodes = [second_episode]

    with patch.object(mock_vfs, "remove", wraps=mock_vfs.remove) as remove:
        assert mock_vfs.remove(show) is False

    assert [call.args[0] for call in remove.call_args_list] == [
        show,
        first_season,
        first_episode,
        second_season,
        second_episode,
    ]


def test_flush_pending_invalidations_clears_and_calls_kernel(mock_vfs):
    """Pending inode invalidations are flushed to pyfuse3 and then cleared."""

    parent_a = pyfuse3.InodeT(10)
    parent_b = pyfuse3.InodeT(11)
    mock_vfs._pending_invalidations = {parent_a, parent_b}

    with patch(
        "program.services.filesystem.vfs.rivenvfs.pyfuse3.invalidate_inode"
    ) as invalidate:
        mock_vfs._flush_pending_invalidations()

        assert invalidate.call_count == 2
        called_inodes = {call.args[0] for call in invalidate.call_args_list}
        assert called_inodes == {parent_a, parent_b}
        assert mock_vfs._pending_invalidations == set()


def test_flush_pending_invalidations_ignores_enoent(mock_vfs):
    """ENOENT from kernel invalidate is expected and must not raise."""

    mock_vfs._pending_invalidations = {pyfuse3.InodeT(42)}

    def _raise_enoent(*_args, **_kwargs):
        raise OSError(errno.ENOENT, "not cached")

    with patch(
        "program.services.filesystem.vfs.rivenvfs.pyfuse3.invalidate_inode",
        side_effect=_raise_enoent,
    ):
        mock_vfs._flush_pending_invalidations()

    assert mock_vfs._pending_invalidations == set()


def test_flush_pending_invalidations_noop_when_empty(mock_vfs):
    """Empty pending set is a no-op and does not call the kernel."""

    mock_vfs._pending_invalidations = set()

    with patch(
        "program.services.filesystem.vfs.rivenvfs.pyfuse3.invalidate_inode"
    ) as invalidate:
        mock_vfs._flush_pending_invalidations()
        invalidate.assert_not_called()


def test_sync_individual_flushes_pending_invalidations(mock_vfs):
    """Individual sync must flush collected parent invalidations after re-add."""

    item = MagicMock()
    item.id = 7
    session = MagicMock()

    with (
        patch("sqlalchemy.orm.object_session", return_value=session),
        patch.object(mock_vfs, "remove") as remove,
        patch.object(mock_vfs, "add") as add,
        patch.object(mock_vfs, "_flush_pending_invalidations") as flush,
    ):
        mock_vfs._sync_individual(item)

    session.refresh.assert_called_once()
    remove.assert_called_once_with(item)
    add.assert_called_once_with(item)
    flush.assert_called_once_with()


def test_dead_link_recovery_clears_inflight_on_cancel(mock_vfs):
    """Cancel during dead-link wait must clear inflight (no leak / no cooldown)."""

    from program.services.streaming.exceptions import DebridServiceLinkUnavailable

    filename = "dead.mkv"
    inode = pyfuse3.InodeT(500)
    mock_node = VFSFile(
        name="dead.mkv",
        inode=inode,
        parent=mock_vfs._root,
        original_filename=filename,
        file_size=100,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )
    mock_vfs._inode_to_node[inode] = mock_node
    mock_vfs._DEAD_LINK_WAIT_S = 30.0

    async def _run() -> None:
        started = trio.Event()

        def _empty_nodes(_fn: str):
            started.set()
            return []

        cdn_mock = MagicMock()
        cdn_mock.validate = MagicMock(
            side_effect=DebridServiceLinkUnavailable("rd", "https://cdn.example/dead")
        )

        with patch(
            "program.services.filesystem.vfs.rivenvfs.DebridCDNUrl.from_filename",
            return_value=cdn_mock,
        ):
            mock_vfs._get_nodes_by_original_filename = _empty_nodes

            async with trio.open_nursery() as nursery:

                async def _open_and_expect_cancel():
                    with pytest.raises(trio.Cancelled):
                        await mock_vfs.open(inode, 0, MagicMock())

                nursery.start_soon(_open_and_expect_cancel)
                await started.wait()
                # Give open a chance to add inflight + enter sleep.
                await trio.sleep(0.05)
                assert filename in mock_vfs._dead_link_recovery_inflight
                nursery.cancel_scope.cancel()

            assert filename not in mock_vfs._dead_link_recovery_inflight
            assert filename not in mock_vfs._dead_link_recovery_cooldown_until

    trio.run(_run)


def test_dead_link_recovery_cooldown_on_timeout(mock_vfs):
    """TooSlowError during wait must clear inflight and apply cooldown."""

    from program.services.streaming.exceptions import DebridServiceLinkUnavailable

    filename = "timeout.mkv"
    inode = pyfuse3.InodeT(501)
    mock_node = VFSFile(
        name="timeout.mkv",
        inode=inode,
        parent=mock_vfs._root,
        original_filename=filename,
        file_size=100,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )
    mock_vfs._inode_to_node[inode] = mock_node
    mock_vfs._DEAD_LINK_WAIT_S = 0.05

    cdn_mock = MagicMock()
    cdn_mock.validate = MagicMock(
        side_effect=DebridServiceLinkUnavailable("rd", "https://cdn.example/dead")
    )

    async def _run() -> None:
        with (
            patch(
                "program.services.filesystem.vfs.rivenvfs.DebridCDNUrl.from_filename",
                return_value=cdn_mock,
            ),
            patch.object(mock_vfs, "_get_nodes_by_original_filename", return_value=[]),
        ):
            with pytest.raises(pyfuse3.FUSEError) as exc_info:
                await mock_vfs.open(inode, 0, MagicMock())
            assert exc_info.value.errno == errno.ENOENT

        assert filename not in mock_vfs._dead_link_recovery_inflight
        assert filename in mock_vfs._dead_link_recovery_cooldown_until

    trio.run(_run)


def test_dead_link_non_owner_open_returns_eagain(mock_vfs):
    """Concurrent opens while recovery is inflight must get EAGAIN, not EIO."""

    from program.services.streaming.exceptions import DebridServiceLinkUnavailable

    filename = "busy.mkv"
    inode = pyfuse3.InodeT(502)
    mock_node = VFSFile(
        name="busy.mkv",
        inode=inode,
        parent=mock_vfs._root,
        original_filename=filename,
        file_size=100,
        created_at="2020-01-01T00:00:00",
        updated_at="2020-01-01T00:00:00",
        entry_type="media",
    )
    mock_vfs._inode_to_node[inode] = mock_node
    mock_vfs._dead_link_recovery_inflight.add(filename)

    cdn_mock = MagicMock()
    cdn_mock.validate = MagicMock(
        side_effect=DebridServiceLinkUnavailable("rd", "https://cdn.example/dead")
    )

    async def _run() -> None:
        with patch(
            "program.services.filesystem.vfs.rivenvfs.DebridCDNUrl.from_filename",
            return_value=cdn_mock,
        ):
            with pytest.raises(pyfuse3.FUSEError) as exc_info:
                await mock_vfs.open(inode, 0, MagicMock())
            assert exc_info.value.errno == errno.EAGAIN


def test_vfs_initializes_http_pool_none(mock_vfs):
    """RivenVFS defines http_pool initialized to None prior to mount."""
    assert hasattr(mock_vfs, "http_pool")
    assert mock_vfs.http_pool is None


def test_vfs_get_stream_passes_http_pool(mock_vfs):
    """RivenVFS._get_stream injects self.http_pool into created MediaStream."""
    mock_pool = MagicMock()
    mock_vfs.http_pool = mock_pool

    mock_entry = MagicMock()
    mock_entry.url = "https://cdn.example/file.mkv"
    mock_entry.provider = "realdebrid"
    mock_vfs.vfs_db.get_entry_by_original_filename = MagicMock(return_value=mock_entry)

    async def _run():
        async with trio.open_nursery() as nursery:
            mock_vfs.stream_nursery = nursery
            stream = await mock_vfs._get_stream(
                path="/test.mkv",
                fh=10,
                file_size=1024,
                original_filename="orig.mkv",
            )
            assert stream._http_pool is mock_pool
            nursery.cancel_scope.cancel()

    trio.run(_run)


@pytest.mark.parametrize("workers", [2, 4])
def test_vfs_reports_worker_count_before_the_first_upstream_response(
    mock_vfs, monkeypatch, workers
):
    from program.services.streaming import telemetry
    from program.settings import settings_manager
    from program.settings.models import StreamModel

    with patch.object(telemetry.PlaybackTelemetryCollector, "_instance", None):
        collector = telemetry.PlaybackTelemetryCollector()
    monkeypatch.setattr(telemetry, "playback_telemetry_collector", collector)
    monkeypatch.setattr(
        settings_manager,
        "settings",
        settings_manager.settings.model_copy(
            update={"stream": StreamModel(parallel_prefetch_workers=workers)}
        ),
    )
    mock_vfs.http_pool = MagicMock()
    mock_vfs.vfs_db.get_entry_by_original_filename = MagicMock(
        return_value=types.SimpleNamespace(
            url="https://cdn.example/file.mkv", provider="realdebrid", bitrate=None
        )
    )

    async def _run():
        async with trio.open_nursery() as nursery:
            mock_vfs.stream_nursery = nursery
            stream = await mock_vfs._get_stream(
                path="/new-stream.mkv",
                fh=11,
                file_size=1024,
                original_filename="new.mkv",
            )
            assert stream.parallel_prefetch_workers == workers
            [metric] = collector.get_snapshot().active_streams
            assert metric.active_body_responses == 0
            assert metric.upstream_bytes == 0
            assert metric.parallel_prefetch_workers == workers
            collector.record_upstream_statistics(
                metric.stream_id, {"upstream_bytes": 1024}
            )
            assert (
                collector.get_snapshot().active_streams[0].parallel_prefetch_workers
                == workers
            )

    trio.run(_run)


def test_vfs_get_stream_rejects_missing_mount_http_pool(mock_vfs):
    """A VFS stream must not fall back to a global DI HTTP client."""
    mock_entry = MagicMock()
    mock_entry.url = "https://cdn.example/file.mkv"
    mock_entry.provider = "realdebrid"
    mock_vfs.vfs_db.get_entry_by_original_filename = MagicMock(return_value=mock_entry)

    async def _run():
        async with trio.open_nursery() as nursery:
            mock_vfs.stream_nursery = nursery
            with pytest.raises(RuntimeError, match="mount-scoped Trio HTTP pool"):
                await mock_vfs._get_stream(
                    path="/test.mkv",
                    fh=10,
                    file_size=1024,
                    original_filename="orig.mkv",
                )
            nursery.cancel_scope.cancel()

    trio.run(_run)


@pytest.mark.parametrize(
    "created,expected", [(0.0, False), (1e-7, False), (10.0, True)]
)
def test_shed_iteration_holds_lock_and_preserves_timestamp_guard(
    mock_vfs, created, expected
):
    from types import SimpleNamespace

    async def exercise():
        stream = SimpleNamespace(
            fh=77,
            created_at=created,
            is_streaming=SimpleNamespace(value=True),
            session_statistics=SimpleNamespace(bytes_transferred=0),
            is_timed_out=False,
            close=AsyncMock(),
        )

        class LockedItems(dict):
            def items(self):
                assert mock_vfs._active_streams_lock.locked()
                for item in super().items():
                    assert mock_vfs._active_streams_lock.locked()
                    yield item
                assert mock_vfs._active_streams_lock.locked()

        mock_vfs._active_streams = LockedItems({"movie:77": stream})
        with patch("trio.current_time", return_value=100.0):
            await mock_vfs._shed_stalled_streams()
        assert stream.close.await_count == int(expected)
        assert bool(mock_vfs._active_streams) is (not expected)

    trio.run(exercise)


def test_open_unexpected_error_logs_inode_and_returns_eio(mock_vfs):
    async def exercise():
        nodes = MagicMock()
        nodes.get.side_effect = RuntimeError("injected")
        with (
            patch.object(mock_vfs, "_inode_to_node", nodes),
            patch("program.services.filesystem.vfs.rivenvfs.logger") as log,
        ):
            with pytest.raises(pyfuse3.FUSEError) as caught:
                await mock_vfs.open(pyfuse3.InodeT(123), 0, MagicMock())
            assert caught.value.errno == errno.EIO
            log.exception.assert_called_once_with("open error: inode=123")

    trio.run(exercise)


def test_read_transient_transport_failure_maps_to_eio(mock_vfs):
    """Case A: Transient transport failure (UnableToConnect) must map to EIO, not ENOENT.

    Protects against misleading FileNotFoundError when remote network/DNS drops out.
    The file and inode remain addressable.
    """
    from program.services.streaming.exceptions import (
        DebridServiceUnableToConnectException,
    )

    fh = 1001
    inode = pyfuse3.InodeT(777)
    node = VFSFile(
        name="movie.mkv",
        inode=inode,
        parent=mock_vfs._root,
        original_filename="movie.mkv",
        file_size=10_000_000,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        entry_type="media",
    )
    mock_vfs._file_handles[fh] = {"inode": inode, "stream": None}
    mock_vfs._inode_to_node[inode] = node

    mock_stream = MagicMock()
    mock_stream.read = AsyncMock(
        side_effect=ExceptionGroup(
            "stream read failure",
            [DebridServiceUnableToConnectException("rd")],
        )
    )
    mock_stream.build_log_message = MagicMock(return_value="mock log msg")

    async def exercise():
        with patch.object(mock_vfs, "_get_stream", AsyncMock(return_value=mock_stream)):
            with pytest.raises(pyfuse3.FUSEError) as exc_info:
                await mock_vfs.read(fh, 0, 131072)
            assert exc_info.value.errno == errno.EIO
            assert exc_info.value.errno != errno.ENOENT

    trio.run(exercise)
    # Verify inode and handle mapping remain intact and valid
    assert inode in mock_vfs._inode_to_node
    assert mock_vfs._inode_to_node[inode].name == "movie.mkv"


def test_read_link_unavailable_maps_to_enoent(mock_vfs):
    """Case B: Genuine missing backing link must map to ENOENT."""
    from program.services.streaming.exceptions import (
        DebridServiceLinkUnavailable,
    )

    fh = 1002
    inode = pyfuse3.InodeT(778)
    node = VFSFile(
        name="deleted.mkv",
        inode=inode,
        parent=mock_vfs._root,
        original_filename="deleted.mkv",
        file_size=10_000_000,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        entry_type="media",
    )
    mock_vfs._file_handles[fh] = {"inode": inode, "stream": None}
    mock_vfs._inode_to_node[inode] = node

    mock_stream = MagicMock()
    mock_stream.read = AsyncMock(
        side_effect=ExceptionGroup(
            "stream read failure",
            [DebridServiceLinkUnavailable("rd", "https://cdn.example/dead")],
        )
    )
    mock_stream.build_log_message = MagicMock(return_value="mock log msg")

    async def exercise():
        with patch.object(mock_vfs, "_get_stream", AsyncMock(return_value=mock_stream)):
            with pytest.raises(pyfuse3.FUSEError) as exc_info:
                await mock_vfs.read(fh, 0, 131072)
            assert exc_info.value.errno == errno.ENOENT

    trio.run(exercise)


def test_read_missing_inode_or_handle_maps_to_enoent_or_ebadf(mock_vfs):
    """Case C: Genuine missing handle returns EBADF, missing node returns ENOENT."""

    # Unknown handle
    async def test_bad_fh():
        with pytest.raises(pyfuse3.FUSEError) as exc_info:
            await mock_vfs.read(9999, 0, 131072)
        assert exc_info.value.errno == errno.EBADF

    trio.run(test_bad_fh)

    # Handle with missing node
    fh = 1003
    mock_vfs._file_handles[fh] = {"inode": pyfuse3.InodeT(9999), "stream": None}

    async def test_missing_node():
        with pytest.raises(pyfuse3.FUSEError) as exc_info:
            await mock_vfs.read(fh, 0, 131072)
        assert exc_info.value.errno == errno.ENOENT

    trio.run(test_missing_node)


def test_read_successful_after_transient_failure_on_new_handle(mock_vfs):
    """Case D: Namespace remains usable and reads succeed once transport recovers."""
    from program.services.streaming.exceptions import (
        DebridServiceUnableToConnectException,
    )

    fh1 = 1004
    fh2 = 1005
    inode = pyfuse3.InodeT(779)
    node = VFSFile(
        name="recovering.mkv",
        inode=inode,
        parent=mock_vfs._root,
        original_filename="recovering.mkv",
        file_size=10_000_000,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        entry_type="media",
    )
    mock_vfs._file_handles[fh1] = {"inode": inode, "stream": None}
    mock_vfs._file_handles[fh2] = {"inode": inode, "stream": None}
    mock_vfs._inode_to_node[inode] = node

    failing_stream = MagicMock()
    failing_stream.read = AsyncMock(
        side_effect=ExceptionGroup(
            "stream read failure",
            [DebridServiceUnableToConnectException("rd")],
        )
    )
    failing_stream.build_log_message = MagicMock(return_value="mock log msg")

    recovered_stream = MagicMock()
    recovered_stream.read = AsyncMock(return_value=b"RECOVERED_MEDIA_DATA")

    async def exercise():
        # First handle fails with transport error -> EIO
        with patch.object(
            mock_vfs, "_get_stream", AsyncMock(return_value=failing_stream)
        ):
            with pytest.raises(pyfuse3.FUSEError) as exc_info:
                await mock_vfs.read(fh1, 0, 131072)
            assert exc_info.value.errno == errno.EIO

        # Second handle succeeds on same inode/path
        with patch.object(
            mock_vfs, "_get_stream", AsyncMock(return_value=recovered_stream)
        ):
            data = await mock_vfs.read(fh2, 0, 131072)
            assert data == b"RECOVERED_MEDIA_DATA"

    trio.run(exercise)


def _stage_item(item_id, paths):
    from program.media.media_entry import MediaEntry

    entry = MagicMock(spec=MediaEntry)
    entry.get_all_vfs_paths.return_value = paths
    entry.original_filename = f"source-{item_id}.mkv"
    entry.file_size = 100
    entry.created_at = entry.updated_at = datetime(2020, 1, 1)
    entry.library_profiles = []
    item = MagicMock(id=item_id, media_entry=entry, subtitles=[])
    entry.media_item = item
    return item


def _stage_session(items):
    session = MagicMock()
    session.query.return_value.filter.return_value.all.side_effect = [
        [item.media_entry for item in items],
        items,
    ]
    return session


def _register_test_path(vfs, path, original="source-1.mkv"):
    vfs._register_clean_path(path, original, 100, "2020-01-01", "2020-01-01")
    return vfs._get_node_by_path(path)


def test_full_sync_registration_failure_rolls_back_partial_tree(mock_vfs):
    old = _register_test_path(mock_vfs, "/movies/old.mkv")
    root, inode_map = mock_vfs._root, mock_vfs._inode_to_node
    pending = mock_vfs._pending_invalidations.copy()
    old_hash = mock_vfs._last_profile_hash
    item = _stage_item(1, ["/movies/partial.mkv", "/movies/fail.mkv"])
    original = mock_vfs._get_or_create_node

    def fail_second(*args, **kwargs):
        if kwargs.get("path") == "/movies/fail.mkv":
            raise RuntimeError("registration failed")
        return original(*args, **kwargs)

    with (
        patch("program.services.filesystem.vfs.rivenvfs.db_session") as db,
        patch.object(mock_vfs, "_get_or_create_node", side_effect=fail_second),
    ):
        db.return_value.__enter__.return_value = _stage_session([item])
        with pytest.raises(RuntimeError, match="registration failed"):
            mock_vfs._sync_full()
    assert mock_vfs._root is root
    assert mock_vfs._inode_to_node is inode_map
    assert mock_vfs._get_node_by_path(old.path) is old
    assert mock_vfs._get_node_by_path("/movies/partial.mkv") is None
    assert mock_vfs._last_profile_hash == old_hash
    assert mock_vfs._pending_invalidations == pending
    assert mock_vfs._staging_tree is None


def test_full_sync_live_handlers_stable_ids_and_serialized_writer(mock_vfs):
    old = _register_test_path(mock_vfs, "/movies/stable.mkv")
    removed = _register_test_path(mock_vfs, "/movies/removed.mkv", "removed")
    movies = old.parent
    mock_vfs._file_handles[pyfuse3.FileHandleT(99)] = {
        "inode": old.inode,
        "path": old.path,
    }
    item = _stage_item(1, ["/movies/stable.mkv", "/movies/new.mkv"])
    entered, resume, writer_started, writer_done = Event(), Event(), Event(), Event()
    errors = []
    original = mock_vfs._register_clean_path

    def paused(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("clean_path") == "/movies/stable.mkv":
            entered.set()
            assert resume.wait(5)
        return result

    def rebuild():
        try:
            mock_vfs._sync_full()
        except BaseException as exc:
            errors.append(exc)

    def writer():
        writer_started.set()
        _register_test_path(mock_vfs, "/movies/concurrent.mkv", "concurrent")
        writer_done.set()

    async def readers():
        attrs = await mock_vfs.lookup(movies.inode, b"stable.mkv")
        assert attrs.st_ino == old.inode
        assert (await mock_vfs.getattr(old.inode)).st_size == 100
        await mock_vfs.lookup(movies.inode, b"removed.mkv")
        return await mock_vfs.opendir(movies.inode, None)

    with (
        patch("program.services.filesystem.vfs.rivenvfs.db_session") as db,
        patch.object(mock_vfs, "_register_clean_path", side_effect=paused),
    ):
        db.return_value.__enter__.return_value = _stage_session([item])
        worker = RealThread(target=rebuild)
        worker.start()
        concurrent = None
        try:
            assert entered.wait(5)
            assert mock_vfs._staging_tree is None
            assert mock_vfs._get_node_by_path(old.path) is old
            handle = trio.run(readers)
            names = []
            with patch(
                "pyfuse3.readdir_reply",
                side_effect=lambda token, name, attrs, offset: (
                    names.append(name) or True
                ),
            ):
                trio.run(mock_vfs.readdir, handle, 0, None)
            assert b"stable.mkv" in names and b"new.mkv" not in names
            concurrent = RealThread(target=writer)
            concurrent.start()
            assert writer_started.wait(5)
            assert not writer_done.wait(0.05)
        finally:
            resume.set()
            worker.join(5)
            if concurrent is not None:
                concurrent.join(5)
    assert not worker.is_alive() and not errors
    assert writer_done.is_set()
    assert mock_vfs._get_node_by_path(old.path).inode == old.inode
    assert mock_vfs._file_handles[pyfuse3.FileHandleT(99)]["inode"] == old.inode
    assert mock_vfs._get_node_by_path("/movies").inode == handle
    assert mock_vfs._get_node_by_path("/movies/new.mkv") is not None
    assert mock_vfs._get_node_by_path("/movies/concurrent.mkv") is not None
    assert mock_vfs._get_node_by_path(removed.path) is None
    assert (trio.run(mock_vfs.getattr, removed.inode)).st_size == 100
    names = []
    with patch(
        "pyfuse3.readdir_reply",
        side_effect=lambda token, name, attrs, offset: names.append(name) or True,
    ):
        trio.run(mock_vfs.readdir, handle, 0, None)
    assert b"new.mkv" in names and b"removed.mkv" not in names
    trio.run(mock_vfs.forget, [(removed.inode, 2)])
    assert removed.inode not in mock_vfs._inode_to_node
    trio.run(mock_vfs.releasedir, handle)


def test_full_sync_removed_open_directory_survives_until_release(mock_vfs):
    child = _register_test_path(mock_vfs, "/movies/deleted/child.mkv")
    directory = child.parent
    handle = trio.run(mock_vfs.opendir, directory.inode, None)
    with patch("program.services.filesystem.vfs.rivenvfs.db_session") as db:
        db.return_value.__enter__.return_value = _stage_session([])
        mock_vfs._sync_full()
    names = []
    with patch(
        "pyfuse3.readdir_reply",
        side_effect=lambda token, name, attrs, offset: names.append(name) or True,
    ):
        trio.run(mock_vfs.readdir, handle, 0, None)
    assert b"child.mkv" in names
    trio.run(mock_vfs.forget, [(child.inode, 1)])
    assert child.inode in mock_vfs._inode_to_node
    trio.run(mock_vfs.releasedir, handle)
    assert child.inode not in mock_vfs._inode_to_node
    assert directory.inode not in mock_vfs._inode_to_node


def test_apply_fuse_sysctl_tuning_writes_bdi_and_matching_connection(
    tmp_path, monkeypatch
):
    """FIX-1: Post-mount sysfs tuning uses mountinfo (never stats FUSE mount) and tunes only matching conn."""
    import os

    from program.services.filesystem.vfs.rivenvfs import _apply_fuse_sysctl_tuning

    mount_dir = tmp_path / "mnt"
    mount_dir.mkdir()
    bdi_dir = tmp_path / "bdi" / "0_42"
    bdi_dir.mkdir(parents=True)
    ra_file = bdi_dir / "read_ahead_kb"
    ra_file.write_text("128\n")

    class _FakeBdiRoot:
        def exists(self) -> bool:
            return True

        def __truediv__(self, name: str):
            assert name == "0:42"
            return bdi_dir

    sysfs_root = tmp_path / "fuse_connections"
    target_conn = sysfs_root / "42"
    other_conn = sysfs_root / "99"
    target_conn.mkdir(parents=True)
    other_conn.mkdir(parents=True)
    (target_conn / "max_background").write_text("12\n")
    (target_conn / "congestion_threshold").write_text("9\n")
    (other_conn / "max_background").write_text("12\n")

    escaped_mount = str(os.path.normpath(os.path.abspath(str(mount_dir)))).replace(
        " ", "\\040"
    )
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        f"142 35 0:42 / {escaped_mount} rw,relatime shared:1 - fuse.rivenvfs rivenvfs rw\n",
        encoding="utf-8",
    )

    real_stat = os.stat

    def _forbid_mount_stat(path, *args, **kwargs):
        if os.path.normpath(str(path)) == os.path.normpath(str(mount_dir)):
            raise AssertionError("os.stat(mountpoint) must never be called pre-loop")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _forbid_mount_stat)

    _apply_fuse_sysctl_tuning(
        mount_dir,
        sysfs_root=sysfs_root,
        bdi_root=_FakeBdiRoot(),  # type: ignore[arg-type]
        mountinfo_path=mountinfo,
    )

    assert ra_file.read_text().strip() == "1024"
    assert (target_conn / "max_background").read_text().strip() == "64"
    assert (target_conn / "congestion_threshold").read_text().strip() == "48"
    assert (other_conn / "max_background").read_text().strip() == "12"


def test_apply_fuse_sysctl_tuning_skips_unknown_connection_and_contains_oserror(
    tmp_path,
):
    """FIX-1: Unidentified mounts skip tuning instead of modifying other mounts; OSError never escapes."""
    from pathlib import Path

    from program.services.filesystem.vfs.rivenvfs import _apply_fuse_sysctl_tuning

    mount_dir = tmp_path / "mnt"
    mount_dir.mkdir()

    sysfs_root = tmp_path / "fuse_connections"
    other_conn = sysfs_root / "99"
    other_conn.mkdir(parents=True)
    (other_conn / "max_background").write_text("12\n")

    # Case 1: mountinfo lacks entry -> must NOT touch conn 99
    empty_mountinfo = tmp_path / "mountinfo_empty"
    empty_mountinfo.write_text("", encoding="utf-8")
    _apply_fuse_sysctl_tuning(
        mount_dir,
        sysfs_root=sysfs_root,
        bdi_root=tmp_path / "missing_bdi",
        mountinfo_path=empty_mountinfo,
    )
    assert (other_conn / "max_background").read_text().strip() == "12"

    # Case 2: mountinfo resolves conn 42, but conn 42 does not exist -> must NOT touch conn 99
    mountinfo_42 = tmp_path / "mountinfo_42"
    mountinfo_42.write_text(
        f"142 35 0:42 / {mount_dir} rw - fuse.rivenvfs rivenvfs rw\n",
        encoding="utf-8",
    )
    _apply_fuse_sysctl_tuning(
        mount_dir,
        sysfs_root=sysfs_root,
        bdi_root=tmp_path / "missing_bdi",
        mountinfo_path=mountinfo_42,
    )
    assert (other_conn / "max_background").read_text().strip() == "12"

    # Case 3: sysfs probes raise PermissionError -> must return silently without raising
    class _RestrictedPath:
        def exists(self) -> bool:
            raise PermissionError("restricted sysfs")

        def __truediv__(self, _name: str):
            return self

        def is_dir(self) -> bool:
            raise PermissionError("restricted sysfs")

    _apply_fuse_sysctl_tuning(
        mount_dir,
        sysfs_root=_RestrictedPath(),  # type: ignore[arg-type]
        bdi_root=_RestrictedPath(),  # type: ignore[arg-type]
        mountinfo_path=mountinfo_42,
    )
    assert isinstance(Path(mountinfo_42), Path)


def test_mountpoint_lifecycle_defers_sysctl_until_pyfuse3_main_starts(
    mock_vfs, monkeypatch
):
    """FIX-1: Tuning must only run after pyfuse3.main() starts serving FUSE requests."""
    import program.services.filesystem.vfs.rivenvfs as vfs_mod

    events: list[str] = []
    main_started = trio.Event()
    tuning_done = trio.Event()
    received_mountpoint: str | None = None
    trio_token: trio.lowlevel.TrioToken | None = None

    async def fake_main() -> None:
        events.append("main_start")
        main_started.set()
        await trio.sleep_forever()

    def _record_tuning(mountpoint: str) -> None:
        nonlocal received_mountpoint
        assert (
            main_started.is_set()
        ), "post-mount tuning ran before pyfuse3.main started"
        received_mountpoint = mountpoint
        events.append("tuning")
        tuning_done.set()

    def fake_apply_sysctl(mountpoint: str) -> None:
        assert trio_token is not None
        trio.from_thread.run_sync(_record_tuning, mountpoint, trio_token=trio_token)

    monkeypatch.setattr(mock_vfs, "_prepare_mountpoint", lambda _m: None)
    monkeypatch.setattr(mock_vfs, "_cleanup_mountpoint", lambda _m: None)
    monkeypatch.setattr(
        vfs_mod.settings_manager.settings.downloaders, "proxy_url", None
    )
    monkeypatch.setattr(vfs_mod.pyfuse3, "init", lambda *a, **kw: events.append("init"))
    monkeypatch.setattr(vfs_mod.pyfuse3, "main", fake_main)
    monkeypatch.setattr(vfs_mod, "_apply_fuse_sysctl_tuning", fake_apply_sysctl)

    async def _run() -> None:
        nonlocal trio_token
        trio_token = trio.lowlevel.current_trio_token()
        async with mock_vfs.mountpoint_lifecycle():
            with trio.fail_after(2.0):
                await tuning_done.wait()

    trio.run(_run)
    assert events == ["init", "main_start", "tuning"]
    assert received_mountpoint == mock_vfs._mountpoint


def test_rivenvfs_read_skips_maintenance_spawn_during_failed_trim_cooldown(
    mock_vfs, tmp_path, monkeypatch
):
    """VFS read guard must mirror failed-trim cooldown and allow retry after 30s."""
    import time

    import pyfuse3

    import program.services.filesystem.vfs.rivenvfs as vfs_mod
    from program.services.streaming.cache import Cache, CacheConfig

    cache = Cache(
        cfg=CacheConfig(
            cache_dir=tmp_path / "cache",
            max_size_bytes=32 * 1024 * 1024,
            metrics_enabled=False,
        )
    )

    async def failing_trim() -> None:
        raise OSError("transient trim failure")

    cache.trim = failing_trim  # type: ignore[method-assign]
    monkeypatch.setitem(vfs_mod.di._services, Cache, cache)  # type: ignore[attr-defined]

    mock_vfs.mounted = True
    mock_vfs.stream_nursery = MagicMock()

    async def _run() -> None:
        # First maintenance run fails: _last_log stays 0.0, cooldown is active.
        await cache.maybe_log_stats()
        assert cache._last_log == 0.0
        assert not cache.should_run_maintenance()

        # Subsequent mounted VFS read must NOT spawn a maintenance task during cooldown.
        with pytest.raises(pyfuse3.FUSEError):
            await mock_vfs.read(pyfuse3.FileHandleT(999), 0, 128)
        mock_vfs.stream_nursery.start_soon.assert_not_called()

        # After 30s cooldown expires, maintenance is eligible and scheduled again.
        cache._last_maintenance_attempt = time.time() - 31.0
        with pytest.raises(pyfuse3.FUSEError):
            await mock_vfs.read(pyfuse3.FileHandleT(999), 0, 128)
        mock_vfs.stream_nursery.start_soon.assert_called_once_with(
            cache.maybe_log_stats
        )

    trio.run(_run)
