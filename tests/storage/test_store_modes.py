"""Older stores are made private when they are opened (#23).

In a file of its own: the ROUTE verifier runs test_storage.py and accepts no skipped test there.
"""

import os
import sqlite3
import stat

import pytest

from jevdrill.storage import SQLiteStorage

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")


def scope():
    return {
        "project_id": "project",
        "workspace_id": "workspace",
        "producer": "host",
        "operation": "route",
    }


def modes(*paths):
    return [stat.S_IMODE(path.stat().st_mode) for path in paths]


@pytest.fixture
def older(tmp_path):
    """A store with kept material as a version before private modes left it, and its paths.

    The files, then the folders. An open connection keeps the log files in place.
    """
    parent = tmp_path / "data"
    parent.mkdir()
    store = SQLiteStorage(parent / "route.db")
    store.stage_artifact(
        scope(), "task", b"synthetic", kind="context", retention="active", encryption="none"
    )
    files = [parent / name for name in ("route.db", "route.db-wal", "route.db-shm")]
    folders = [store._artifact_directory(store._task_scope(scope())), parent / "artifacts"]
    connection = sqlite3.connect(store.path)
    try:
        connection.execute("SELECT count(*) FROM tasks").fetchone()
        for path in files:
            path.chmod(0o664)
        for path in (*folders, parent):
            path.chmod(0o775)
        yield files, folders
    finally:
        connection.close()


LOOSE = [0o664] * 3, [0o775] * 2


def test_an_older_store_is_made_private_when_opened(older):
    files, folders = older
    parent = files[0].parent
    SQLiteStorage(files[0])
    assert (modes(*files), modes(*folders)) == ([0o600] * 3, [0o700] * 2)
    assert modes(parent) == [0o775]  # never the folder the store is in


def test_an_older_store_is_not_tightened_through_a_link(older, tmp_path):
    files, folders = older
    link = tmp_path / "link.db"
    link.symlink_to(files[0])
    SQLiteStorage(link)
    assert (modes(*files), modes(*folders)) == LOOSE
    moved = tmp_path / "moved"
    folders[1].rename(moved)
    folders[1].symlink_to(moved)
    SQLiteStorage(files[0])
    assert (modes(*files), modes(*folders)) == ([0o600] * 3, LOOSE[1])


@pytest.mark.parametrize("reason", ["another account's", "refused", "unsupported"])
def test_an_older_store_that_cannot_be_tightened_still_opens(older, monkeypatch, reason):
    files, folders = older
    if reason == "another account's":
        account = os.geteuid()
        monkeypatch.setattr(os, "geteuid", lambda: account + 1)
    else:
        error = PermissionError if reason == "refused" else NotImplementedError

        def chmod(*arguments, **options):
            raise error(reason)

        monkeypatch.setattr(os, "chmod", chmod)
    store = SQLiteStorage(files[0])
    assert (modes(*files), modes(*folders)) == LOOSE
    assert store.delete_task(scope(), "task")["status"] == "deleted"


def test_another_programs_artifacts_folder_keeps_its_mode(tmp_path):
    SQLiteStorage(tmp_path / "route.db").delete_task(scope(), "task")
    other = tmp_path / "artifacts"
    other.mkdir()
    other.chmod(0o775)
    SQLiteStorage(tmp_path / "route.db")
    assert modes(other) == [0o775]
