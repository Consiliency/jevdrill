import json
import os
import sqlite3
import stat
import subprocess
import sys
from time import monotonic

import pytest

from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.storage import SQLiteStorage


def scope():
    return {
        "project_id": "project",
        "workspace_id": "workspace",
        "producer": "host",
        "operation": "route",
    }


def test_decision_is_scoped_idempotent_and_replayable(tmp_path):
    store = SQLiteStorage(tmp_path / "route.db")
    bundle = {"routing_decision_id": "decision", "task_id": "task", "status": "ready"}
    digest = canonical_digest(bundle)
    assert store.commit_decision(scope(), "key", digest, bundle)["status"] == "committed"
    assert store.commit_decision(scope(), "key", digest, bundle)["status"] == "duplicate"
    assert store.load_replay(scope(), "decision") == bundle
    changed = {"routing_decision_id": "another", "task_id": "task", "status": "ready"}
    with pytest.raises(ContractError, match="idempotency conflict"):
        store.commit_decision(scope(), "key", canonical_digest(changed), changed)


def test_delete_prevents_delayed_event_resurrection(tmp_path):
    store = SQLiteStorage(tmp_path / "route.db")
    event = {"event_id": "event", "task_id": "task"}
    assert store.delete_task(scope(), "task")["status"] == "deleted"
    assert (
        store.ingest_report(scope(), "event", canonical_digest(event), event)["status"]
        == "rejected"
    )


def test_deletion_covers_producers_operations_but_isolates_workspaces(tmp_path):
    store = SQLiteStorage(tmp_path / "route.db")
    bundle = {"routing_decision_id": "decision", "task_id": "task"}
    store.commit_decision(scope(), "key", canonical_digest(bundle), bundle)
    store.delete_task(scope() | {"producer": "other", "operation": "report"}, "task")
    assert store.load_replay(scope(), "decision") is None
    with pytest.raises(ContractError, match="deleted"):
        store.commit_decision(scope(), "key", canonical_digest(bundle), bundle)
    event = {"event_id": "event", "task_id": "task"}
    assert (
        store.ingest_report(
            scope() | {"producer": "third", "operation": "report"},
            "key",
            canonical_digest(event),
            event,
        )["status"]
        == "rejected"
    )
    assert (
        store.commit_decision(
            scope() | {"workspace_id": "other"}, "key", canonical_digest(bundle), bundle
        )["status"]
        == "committed"
    )


def test_immutable_decision_identity_and_operation_scoped_keys(tmp_path):
    store = SQLiteStorage(tmp_path / "route.db")
    bundle = {"routing_decision_id": "decision", "task_id": "task"}
    store.commit_decision(scope(), "key", canonical_digest(bundle), bundle)
    with pytest.raises(ContractError, match="identity conflict"):
        store.commit_decision(scope(), "new-key", canonical_digest(bundle), bundle)
    event = {"event_id": "event", "task_id": "task"}
    assert (
        store.ingest_report(
            scope() | {"operation": "report"}, "key", canonical_digest(event), event
        )["status"]
        == "accepted"
    )
    changed = event | {"event_id": "different"}
    assert (
        store.ingest_report(
            scope() | {"operation": "report"}, "key", canonical_digest(changed), changed
        )["status"]
        == "conflict"
    )


def test_projection_preserves_originals_and_rejects_invalid_corrections(tmp_path):
    store = SQLiteStorage(tmp_path / "route.db")
    events = [
        {
            "event_id": "done",
            "task_id": "task",
            "execution_run_id": "run",
            "source_sequence": 2,
            "payload": {"event_type": "completed"},
        },
        {
            "event_id": "start",
            "task_id": "task",
            "execution_run_id": "run",
            "source_sequence": 1,
            "payload": {"event_type": "started"},
        },
    ]
    for event in events:
        assert (
            store.ingest_report(scope(), event["event_id"], canonical_digest(event), event)[
                "status"
            ]
            == "accepted"
        )
    assert store.project_run(scope(), "run")["status"] == "completed"
    correction = events[0] | {
        "event_id": "correction",
        "supersedes_event_id": "done",
        "payload": {"event_type": "failed"},
    }
    assert (
        store.ingest_report(
            scope() | {"producer": "different"}, "bad", canonical_digest(correction), correction
        )["status"]
        == "rejected"
    )
    assert (
        store.ingest_report(scope(), "correction", canonical_digest(correction), correction)[
            "status"
        ]
        == "accepted"
    )
    assert store.project_run(scope(), "run")["status"] == "failed"
    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT count(*) FROM events_v1").fetchone()[0] == 3


@pytest.mark.parametrize("committed", [False, True])
def test_process_exit_at_transaction_boundary(tmp_path, committed):
    path = tmp_path / "route.db"
    store = SQLiteStorage(path)
    script = """
import json, os, sys
from pathlib import Path
from jevdrill.storage import SQLiteStorage
from jevdrill.contracts import canonical_digest
store = SQLiteStorage(Path(sys.argv[1]))
scope = json.loads(sys.argv[2])
bundle = {'routing_decision_id':'decision','task_id':'task'}
if sys.argv[3] == 'True':
    store.commit_decision(scope,'key',canonical_digest(bundle),bundle)
else:
    with store._connect(True) as connection:
        connection.execute('INSERT INTO tasks VALUES (?,?,0)', (store._task_scope(scope),'task'))
        os._exit(0)
os._exit(0)
"""
    subprocess.run(
        [sys.executable, "-c", script, str(path), json.dumps(scope()), str(committed)], check=True
    )
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == int(committed)
    finally:
        connection.close()
    assert (store.load_replay(scope(), "decision") is not None) == committed
    bundle = {"routing_decision_id": "decision", "task_id": "task"}
    assert store.commit_decision(scope(), "key", canonical_digest(bundle), bundle)["status"] == (
        "duplicate" if committed else "committed"
    )


def test_contention_uses_remaining_deadline(tmp_path):
    store = SQLiteStorage(tmp_path / "route.db")
    with sqlite3.connect(store.path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        store.deadline = monotonic() + 0.05
        started = monotonic()
        with pytest.raises((sqlite3.OperationalError, TimeoutError)):
            store.delete_task(scope(), "task")
        assert monotonic() - started < 0.5


def test_artifact_recovery_after_failed_replace_and_deletion(tmp_path, monkeypatch):
    store = SQLiteStorage(tmp_path / "route.db")
    original = os.replace

    def fail(*args):
        raise OSError("synthetic crash")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.stage_artifact(
            scope(), "task", b"synthetic", kind="measurement", retention="active", encryption="none"
        )
    monkeypatch.setattr(os, "replace", original)
    store.recover_artifacts()
    files = list(store._artifact_directory(store._task_scope(scope())).rglob("*"))
    assert any(path.is_file() and path.read_bytes() == b"synthetic" for path in files)
    store.delete_task(scope(), "task")
    store.recover_artifacts()
    assert not any(
        path.is_file() for path in store._artifact_directory(store._task_scope(scope())).rglob("*")
    )


def test_migration_failure_is_atomic(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE decisions(scope,key,digest,decision_id,bundle)")
        bundle = json.dumps({"routing_decision_id": "duplicate", "task_id": "task"})
        for key in ("one", "two"):
            connection.execute(
                "INSERT INTO decisions VALUES (?,?,?,?,?)",
                (json.dumps(scope()), key, "digest", "duplicate", bundle),
            )
    with pytest.raises(sqlite3.IntegrityError):
        SQLiteStorage(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM decisions").fetchone()[0] == 2
        assert (
            connection.execute("SELECT count(*) FROM sqlite_master WHERE name='tasks'").fetchone()[
                0
            ]
            == 0
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_new_store_files_are_private(tmp_path):
    previous = os.umask(0o022)
    try:
        store = SQLiteStorage(tmp_path / "route.db")
        reader = sqlite3.connect(store.path)
        try:
            reader.execute("SELECT count(*) FROM tasks").fetchone()
            store.stage_artifact(
                scope(), "task", b"synthetic", kind="context", retention="active", encryption="none"
            )
            for name in ("route.db", "route.db-wal", "route.db-shm"):
                assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600
            artifacts = tmp_path / "artifacts"
            created = [artifacts, *artifacts.rglob("*")]
            assert any(path.is_file() for path in created)
            for path in created:
                expected = 0o700 if path.is_dir() else 0o600
                assert stat.S_IMODE(path.stat().st_mode) == expected
        finally:
            reader.close()
    finally:
        os.umask(previous)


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


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_an_older_store_is_made_private_when_opened(older):
    files, folders = older
    parent = files[0].parent
    SQLiteStorage(files[0])
    assert (modes(*files), modes(*folders)) == ([0o600] * 3, [0o700] * 2)
    assert modes(parent) == [0o775]  # never the folder the store is in


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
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


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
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


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_another_programs_artifacts_folder_keeps_its_mode(tmp_path):
    SQLiteStorage(tmp_path / "route.db").delete_task(scope(), "task")
    other = tmp_path / "artifacts"
    other.mkdir()
    other.chmod(0o775)
    SQLiteStorage(tmp_path / "route.db")
    assert modes(other) == [0o775]


def test_private_creation_keeps_constructor_failures(tmp_path):
    with pytest.raises(TimeoutError):
        SQLiteStorage(tmp_path / "expired.db", monotonic() - 1)
    assert not (tmp_path / "expired.db").exists()
    with pytest.raises(sqlite3.OperationalError):
        SQLiteStorage(tmp_path / "missing" / "route.db")
    with pytest.raises(TimeoutError):
        SQLiteStorage(tmp_path / "missing" / "route.db", monotonic() - 1)
