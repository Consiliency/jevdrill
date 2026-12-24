"""Kept task text is stored with the decision or discovery it belongs to, or not at all (#59)."""

import json
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

import pytest
from cryptography.fernet import Fernet

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.maintenance import DAY, Maintenance
from jevdrill.storage import SQLiteStorage
from tests.retention.test_retention import request as maintenance_request

TEXT = "synthetic kept task text"
RETAIN = {"source": "request", "values": {"retain_raw_tasks": True}}
MAINTAINER = {"producer": "maintenance", "operation": "route"}


def route_payload(retain=True):
    path = Path(__file__).parents[1] / "contracts/fixtures/route-application.json"
    payload = json.loads(path.read_text())[0]["payload"]
    payload["request"]["task_representation"] = TEXT
    payload["settings_layers"] = [RETAIN] if retain else []
    return payload


def scope_of(envelope, operation):
    return {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": operation,
    }


@pytest.fixture(params=("route", "discover"))
def operation(request, discovery_inputs, discovery_observer):
    """One of the two operations that keep task text: its payload, its call and its table."""
    if request.param == "route":
        payload = route_payload()
        return (
            payload,
            lambda store: Application(store).route(payload),
            "decisions_v1",
            scope_of(payload["request"]["envelope"], "route"),
        )
    discovery_inputs["work_objective_text"] += " " + TEXT
    discovery_inputs["settings_layers"].append(RETAIN)
    return (
        discovery_inputs,
        lambda store: Application(store, discovery_judgments=discovery_observer).discover(
            discovery_inputs
        ),
        "discoveries",
        scope_of(discovery_inputs["envelope"], "discover"),
    )


def expire_after_commit(monkeypatch, store, table):
    """Let the deadline pass as soon as a transaction that added a row to `table` commits."""
    original = store._connect

    @contextmanager
    def connect(write=False):
        with original(write) as connection:
            yield connection
            added = write and connection.execute(f"SELECT 1 FROM {table}").fetchone()
        if added:
            store.deadline = monotonic() - 1

    monkeypatch.setattr(store, "_connect", connect)


def rows(store):
    store.deadline = None
    with store._connect() as connection:
        return connection.execute(
            "SELECT a.artifact_id,a.kind,a.retention,l.created FROM artifacts a "
            "JOIN artifact_lifecycle l ON a.scope=l.scope AND a.artifact_id=l.artifact_id "
            "ORDER BY a.artifact_id"
        ).fetchall()


def files(tmp_path):
    return [path for path in (tmp_path / "artifacts").rglob("*") if path.is_file()]


def test_text_survives_a_deadline_right_after_the_commit(tmp_path, monkeypatch, operation):
    _payload, call, table, _scope = operation
    monkeypatch.setattr("jevdrill.storage.time", lambda: 100)
    store = SQLiteStorage(tmp_path / "route.db")
    expire_after_commit(monkeypatch, store, table)
    with pytest.raises(TimeoutError):
        call(store)
    assert files(tmp_path) == []

    # The next command opens the store again, much later, and retries with the same key.
    monkeypatch.setattr("jevdrill.storage.time", lambda: 100 + DAY)
    store = SQLiteStorage(tmp_path / "route.db")
    call(store)
    (kept,) = rows(store)
    assert kept[1:] == ("raw_task", "active", 100)
    (path,) = files(tmp_path)
    assert path.name == kept[0] and TEXT.encode() in path.read_bytes()


def test_a_retry_after_archival_adds_no_plain_copy(tmp_path, monkeypatch, operation):
    _payload, call, _table, scope = operation
    monkeypatch.setattr("jevdrill.storage.time", lambda: 100)
    store = SQLiteStorage(tmp_path / "route.db")
    call(store)
    key, now = Fernet.generate_key(), [100 + 30 * DAY]
    maintenance = Maintenance(store, lambda _: key, lambda: now[0])
    store.deadline = None
    maintenance.run(maintenance_request(scope | MAINTAINER))
    now[0] += 7 * DAY
    assert maintenance.run(maintenance_request(scope | MAINTAINER))["processed"] == 1
    archived = rows(store)
    assert [row[1] for row in archived] == ["archive"]

    store = SQLiteStorage(tmp_path / "route.db")
    call(store)
    assert rows(store) == archived
    assert all(TEXT.encode() not in path.read_bytes() for path in files(tmp_path))


def test_a_commit_that_finds_its_key_already_stored_keeps_no_text(tmp_path):
    """A retry that passed the first lookup before the other call committed ends here."""
    payload = route_payload(retain=False)
    store = SQLiteStorage(tmp_path / "route.db")
    decision = Application(store).route(payload)
    store.deadline = None
    scope = scope_of(payload["request"]["envelope"], "route")
    bundle = store.load_replay(scope, decision["details"]["routing_decision_id"])
    key = payload["request"]["envelope"]["idempotency_key"]
    again = store.commit_decision(scope, key, bundle["request_digest"], bundle, TEXT.encode())
    assert again["status"] == "duplicate"
    assert rows(store) == [] and files(tmp_path) == []


def test_a_retry_after_deletion_keeps_no_text(tmp_path, operation):
    payload, call, _table, scope = operation
    store = SQLiteStorage(tmp_path / "route.db")
    call(store)
    assert len(files(tmp_path)) == 1
    store.deadline = None
    if scope["operation"] == "route":
        store.delete_task(scope, payload["request"]["task_id"])
    else:
        store.delete_discovery(scope, payload["work_objective_id"])
    store = SQLiteStorage(tmp_path / "route.db")
    with pytest.raises(ContractError, match="deleted"):
        call(store)
    assert rows(store) == [] and files(tmp_path) == []


def test_text_waiting_to_be_written_goes_with_its_deletion(tmp_path, monkeypatch, operation):
    payload, call, table, scope = operation
    store = SQLiteStorage(tmp_path / "route.db")
    with monkeypatch.context() as patch:
        expire_after_commit(patch, store, table)
        with pytest.raises(TimeoutError):
            call(store)
    store.deadline = None
    if scope["operation"] == "route":
        store.delete_task(scope, payload["request"]["task_id"])
    else:
        store.delete_discovery(scope, payload["work_objective_id"])
    assert rows(store) == [] and files(tmp_path) == []
    assert all(TEXT.encode() not in p.read_bytes() for p in tmp_path.iterdir() if p.is_file())


def test_retention_off_stores_no_text(tmp_path, operation):
    payload, call, _table, _scope = operation
    payload["settings_layers"].remove(RETAIN)
    store = SQLiteStorage(tmp_path / "route.db")
    call(store)
    call(store)
    assert rows(store) == [] and files(tmp_path) == []
    assert all(TEXT.encode() not in p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
