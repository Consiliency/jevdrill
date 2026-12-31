"""What the store says of an artifact's file when a removal fails or the power is lost."""

import errno
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

import pytest

from jevdrill.storage import SQLiteStorage

SCOPE = {
    "project_id": "project",
    "workspace_id": "workspace",
    "producer": "host",
    "operation": "route",
}


def stage(store, task):
    return store.stage_artifact(
        SCOPE, task, task.encode(), kind="context", retention="active", encryption="none"
    )


def rows(store):
    with closing(sqlite3.connect(store.path)) as connection:
        return dict(connection.execute("SELECT artifact_id,pending FROM artifacts"))


def files(store):
    folder = store._artifact_directory(store._task_scope(SCOPE))
    return {path.name for path in folder.iterdir()}


@pytest.fixture
def lock(monkeypatch):
    """Files that cannot be removed, as one that another program holds open on Windows."""
    locked = set()
    unlink = Path.unlink

    def refuse(path, missing_ok=False):
        if path.name in locked:
            raise PermissionError("synthetic sharing violation")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    return locked


def test_one_file_that_cannot_be_removed_does_not_hold_up_the_others(tmp_path, lock):
    store = SQLiteStorage(tmp_path / "route.db")
    held = stage(store, "held")
    stage(store, "other")
    lock.add(held)
    with pytest.raises(PermissionError):
        store.delete_task(SCOPE, "held")
    with pytest.raises(PermissionError):
        store.delete_task(SCOPE, "other")
    assert set(rows(store)) == files(store) == {held}
    with pytest.raises(PermissionError):
        stage(store, "new")
    new = (files(store) - {held}).pop()
    assert rows(store) == {held: None, new: None}
    # The deletion is never answered as finished, and the store is not opened, until it is.
    with pytest.raises(PermissionError):
        store.delete_task(SCOPE, "held")
    with pytest.raises(PermissionError):
        SQLiteStorage(store.path)
    lock.clear()
    store = SQLiteStorage(store.path)
    assert set(rows(store)) == files(store) == {new}
    assert store.delete_task(SCOPE, "held")["status"] == "deleted"


def test_deleted_content_still_held_in_the_store_is_not_written_out(tmp_path, monkeypatch, lock):
    store = SQLiteStorage(tmp_path / "route.db")
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("synthetic")))
        with pytest.raises(OSError, match="synthetic"):
            stage(store, "held")
    ((identity, pending),) = rows(store).items()
    assert pending == b"held"
    lock.add(identity)
    with pytest.raises(PermissionError):
        store.delete_task(SCOPE, "held")
    assert rows(store) == {identity: None}
    assert identity not in files(store)


@pytest.fixture
def folder_sync(monkeypatch):
    """Record each folder that is synced, and fail it with the error number given."""
    synced, failure = [], []
    fsync = os.fsync

    def record(descriptor):
        info = os.fstat(descriptor)
        if stat.S_ISDIR(info.st_mode):
            synced.append(info.st_ino)
            if failure:
                raise OSError(failure[0], "synthetic")
        fsync(descriptor)

    monkeypatch.setattr(os, "fsync", record)
    return synced, failure


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot sync a folder")
def test_content_stays_in_the_store_until_its_files_name_is_on_disk(tmp_path, folder_sync):
    synced, failure = folder_sync
    store = SQLiteStorage(tmp_path / "route.db")
    assert not synced  # Nothing was written, so nothing is synced.
    failure.append(errno.EIO)
    with pytest.raises(OSError, match="synthetic"):
        stage(store, "task")
    ((identity, pending),) = rows(store).items()
    assert pending == b"task"
    failure.clear()
    synced.clear()
    store = SQLiteStorage(store.path)
    assert rows(store) == {identity: None} and files(store) == {identity}
    folder = store._artifact_directory(store._task_scope(SCOPE))
    assert sorted(synced) == sorted(
        path.stat().st_ino for path in (folder, folder.parent, tmp_path)
    )


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot sync a folder")
@pytest.mark.parametrize(
    "number", sorted({errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EBADF})
)
def test_a_file_system_that_cannot_sync_a_folder_still_keeps_artifacts(
    tmp_path, folder_sync, number
):
    folder_sync[1].append(number)
    store = SQLiteStorage(tmp_path / "route.db")
    identity = stage(store, "task")
    assert folder_sync[0]
    assert rows(store) == {identity: None} and files(store) == {identity}
