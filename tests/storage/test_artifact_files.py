"""What the store says of an artifact's file when a removal fails or the power is lost."""

import os
import sqlite3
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
