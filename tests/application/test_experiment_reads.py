"""A queue read (`inspect`) through `Application.experiment`: it is neither looked up nor
recorded, while `propose` and `cancel` are recorded and checked as before.

Stores are synthetic and live under `tmp_path`. No case sends a request out of the process.
"Requests" are the rows of `experiment_requests`.
"""

import copy
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from jevdrill.application import Application
from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.storage import SQLiteStorage
from tests.application.test_experiments import BUILD_TABLES, proposal, rows
from tests.experiments.test_execution import seed_task

CONFLICT = "^experiment idempotency conflict$"


def queue(tmp_path):
    """A store and a proposal whose task is seeded, not yet sent."""
    app = Application(SQLiteStorage(tmp_path / "db"))
    request = proposal()
    seed_task(app.storage, request["scope"], request["proposal"]["experiment"]["task_id"])
    return app, request


def read(request, key=None):
    return copy.deepcopy(request) | {
        "idempotency_key": key or str(uuid4()),
        "action": "inspect",
        "comparison_experiment_id": None,
        "proposal": None,
    }


def cancel(request, key=None):
    return copy.deepcopy(request) | {
        "idempotency_key": key or str(uuid4()),
        "action": "cancel",
        "comparison_experiment_id": request["proposal"]["experiment"]["comparison_experiment_id"],
        "proposal": None,
    }


def requests(app):
    return rows(app, "experiment_requests")


def tables(app):
    return {table: rows(app, table) for table in BUILD_TABLES}


def stored_read_row(app, request):
    """A row as a read stored it before this change, written here: the scope of a propose's
    row, the producer, a new key, a digest that is not a read's, and no identity."""
    assert app.experiment(request)["status"] == "recorded"
    ((pair, _, _, _, _),) = requests(app)
    row = (pair, request["scope"]["producer"], str(uuid4()), canonical_digest({"a": "read"}), None)
    with closing(sqlite3.connect(app.storage.path)) as connection, connection:
        connection.execute("INSERT INTO experiment_requests VALUES (?,?,?,?,?)", row)
    return row


def test_a_read_stores_no_request_row(tmp_path):
    app, request = queue(tmp_path)
    for _ in range(3):
        assert app.experiment(read(request))["status"] == "listed"
    assert requests(app) == []


def test_a_read_sent_again_answers_listed_with_the_current_queue(tmp_path):
    app, request = queue(tmp_path)
    first = read(request)
    assert app.experiment(first)["status"] == "listed"
    assert app.experiment(request)["status"] == "recorded"
    again = app.experiment(first)
    assert again["status"] == "listed"
    assert [
        e["proposal"]["experiment"]["comparison_experiment_id"] for e in again["experiments"]
    ] == [request["proposal"]["experiment"]["comparison_experiment_id"]]
    ((_, _, key, _, _),) = requests(app)
    assert key == request["idempotency_key"]


@pytest.mark.parametrize("used_by", ["propose", "cancel"])
def test_a_read_under_a_key_already_used_answers_listed(tmp_path, used_by):
    app, request = queue(tmp_path)
    answered = app.experiment(request)
    used = request
    if used_by == "cancel":
        used = cancel(request)
        answered = app.experiment(used)
        assert answered["status"] == "canceled"
    before = requests(app)
    listed = app.experiment(read(request, used["idempotency_key"]))
    assert listed["status"] == "listed"
    assert listed["experiments"] == answered["experiments"]
    assert requests(app) == before


@pytest.mark.parametrize("action", ["propose", "cancel"])
def test_a_request_under_a_key_only_a_read_used_runs_as_a_first_request(tmp_path, action):
    app, request = queue(tmp_path)
    key = str(uuid4())
    if action == "propose":
        assert app.experiment(read(request, key))["status"] == "listed"
        assert app.experiment(request | {"idempotency_key": key})["status"] == "recorded"
    else:
        assert app.experiment(request)["status"] == "recorded"
        assert app.experiment(read(request, key))["status"] == "listed"
        assert app.experiment(cancel(request, key))["status"] == "canceled"
    identity = request["proposal"]["experiment"]["comparison_experiment_id"]
    assert [(row[2], row[4]) for row in requests(app) if row[2] == key] == [(key, identity)]


def test_a_read_row_already_stored_is_left_and_not_consulted_by_a_read(tmp_path):
    app, request = queue(tmp_path)
    row = stored_read_row(app, request)
    assert app.experiment(read(request, row[2]))["status"] == "listed"
    assert row in requests(app)


def test_a_propose_under_a_stored_read_rows_key_is_still_refused(tmp_path):
    app, request = queue(tmp_path)
    row = stored_read_row(app, request)
    before = tables(app)
    with pytest.raises(ContractError, match=CONFLICT):
        app.experiment(request | {"idempotency_key": row[2]})
    assert tables(app) == before


@pytest.mark.parametrize("action", ["propose", "cancel"])
def test_a_propose_or_a_cancel_sent_again_still_answers_duplicate(tmp_path, action):
    app, request = queue(tmp_path)
    assert app.experiment(request)["status"] == "recorded"
    sent = request
    if action == "cancel":
        sent = cancel(request)
        assert app.experiment(sent)["status"] == "canceled"
    before = tables(app)
    assert app.experiment(sent)["status"] == "duplicate"
    assert tables(app) == before


@pytest.mark.parametrize("other", ["proposal", "cancel"])
def test_a_different_request_under_a_used_key_is_still_refused(tmp_path, other):
    app, request = queue(tmp_path)
    assert app.experiment(request)["status"] == "recorded"
    before = tables(app)
    if other == "proposal":
        different = copy.deepcopy(request)
        different["proposal"]["experiment"]["rubric_revision"] = "changed"
    else:
        different = cancel(request, request["idempotency_key"])
    with pytest.raises(ContractError, match=CONFLICT):
        app.experiment(different)
    assert tables(app) == before


def test_a_cancel_that_names_an_unknown_experiment_still_stores_its_row(tmp_path):
    app, request = queue(tmp_path)
    unknown = cancel(request) | {"comparison_experiment_id": str(uuid4())}
    assert app.experiment(unknown)["status"] == "not_found"
    ((_, producer, key, _, identity),) = requests(app)
    assert (producer, key, identity) == (
        request["scope"]["producer"],
        unknown["idempotency_key"],
        unknown["comparison_experiment_id"],
    )
