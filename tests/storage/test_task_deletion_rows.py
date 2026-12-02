"""A task's deletion and the rows that name it (Consiliency/jevdrill#216).

`learning_dependencies` and `policy_dependencies` record which tasks an analysis or a policy
drew on; `policy_support` holds digests for each case of a policy. Rows are read with
`sqlite3`. Stores are synthetic, under `tmp_path`.
"""

import copy
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from time import time
from uuid import uuid4

import pytest

from jevdrill.analysis import aggregate_observations
from jevdrill.contracts import canonical_digest
from tests.privacy.test_round41_learning import case
from tests.promotion.test_lifecycle import action, evaluate, ordering, seed_task
from tests.promotion.test_lifecycle import setup as setup  # noqa: PLC0414 -- pytest fixture

TABLES = ("learning_dependencies", "policy_dependencies", "policy_support")


def rows(path, table):
    with closing(sqlite3.connect(path)) as connection:
        return sorted(connection.execute(f"SELECT * FROM {table}").fetchall())


def names(table, row, task):
    if table == "policy_support":
        return task in json.loads(row[2])
    return row[3] == task


def named(path, task):
    """The rows of the three tables that name the task."""
    return {table: [r for r in rows(path, table) if names(table, r, task)] for table in TABLES}


def plant(path, *statements):
    with closing(sqlite3.connect(path)) as connection, connection:
        for statement, parameters in statements:
            connection.execute(statement, parameters)


def first_task(policy):
    return policy["definition"]["cases"][0]["task_id"]


def inspect(service, policy):
    return action(service, policy, "inspect")["record"]


def registered(setup):
    service, policy, _, _, _ = setup
    assert service.handle(policy)["status"] == "recorded"
    return service, policy


def save_evidence(app, scope, decision, include_user_wide=False):
    observations = app.storage.learning_observations(scope, include_user_wide)
    digest = canonical_digest(observations)
    evidence = {
        "schema_version": "1",
        "status": "updated",
        "source_digest": digest,
        "evidence_revision": "v1",
        "groups": aggregate_observations(observations),
        "assessments": [],
        "objective_history": [decision["details"]["optimization_objective"]],
    }
    app.storage.save_evidence(scope, evidence, 100, digest, include_user_wide)


@pytest.mark.parametrize("table", ["policy_dependencies", "learning_dependencies"])
def test_deletion_removes_the_dependency_rows_that_name_the_task(tmp_path, request, table):
    if table == "policy_dependencies":
        service, policy = registered(request.getfixturevalue("setup"))
        storage, scope, task = service.storage, policy["scope"], first_task(policy)
    else:
        app, scope, context, decision = case(tmp_path)
        app, other_scope, _, other_decision = case(tmp_path, project=str(uuid4()))
        save_evidence(app, scope, decision)
        save_evidence(app, other_scope, other_decision)
        storage, task = app.storage, context["task_id"]
    before = rows(storage.path, table)
    assert any(r[3] == task for r in before)
    assert any(r[3] != task for r in before)
    storage.delete_task(scope, task)
    after = rows(storage.path, table)
    assert [r for r in after if r[3] == task] == []
    assert after == [r for r in before if r[3] != task]


def test_deletion_removes_the_support_row_of_a_policy_with_a_case_of_the_task(setup):
    service, policy = registered(setup)
    another = copy.deepcopy(policy)
    another["policy_revision"] = another["definition"]["policy_revision"] = "unrelated"
    another["definition"]["task_group"] = "unrelated"
    for item in another["definition"]["cases"]:
        item["task_id"] = str(uuid4())
        seed_task(service.storage, policy["scope"], item["task_id"])
    assert service.handle(another)["status"] == "recorded"
    support = {r[1]: r for r in rows(service.storage.path, "policy_support")}
    assert set(support) == {"one", "unrelated"}
    service.storage.delete_task(policy["scope"], first_task(policy))
    after = {r[1]: r for r in rows(service.storage.path, "policy_support")}
    assert after == {"unrelated": support["unrelated"]}
    assert inspect(service, another)["policy_status"] == "registered"


def test_deletion_removes_the_row_in_a_scope_that_shared_the_tasks_evidence(tmp_path):
    app, scope, context, _ = case(tmp_path)
    app.storage.record_learning_context(scope, dict(context, share_user_wide=True))
    app, other_scope, _, other_decision = case(tmp_path, project=str(uuid4()))
    save_evidence(app, other_scope, other_decision, include_user_wide=True)
    pair, other_pair = (app.storage._task_scope(s) for s in (scope, other_scope))
    task = context["task_id"]
    before = rows(app.storage.path, "learning_dependencies")
    assert (other_pair, "v1", pair, task, "") in before
    assert app.storage.latest_evidence(other_scope) is not None
    app.storage.delete_task(scope, task)
    after = rows(app.storage.path, "learning_dependencies")
    assert after == [r for r in before if r[3] != task]
    assert [r for r in after if r[0] == other_pair] != []
    assert app.storage.latest_evidence(other_scope) is None


def test_a_later_write_of_the_stale_record_writes_no_row_for_the_deleted_task(setup):
    service, policy = registered(setup)
    task = first_task(policy)
    service.storage.delete_task(policy["scope"], task)
    assert inspect(service, policy)["policy_status"] == "stale"
    suspended = action(service, policy, "suspend")
    assert suspended["status"] == "recorded"
    assert suspended["record"]["policy_status"] == "suspended"
    dependencies = rows(service.storage.path, "policy_dependencies")
    assert [r for r in dependencies if r[3] == task] == []
    assert {r[3] for r in dependencies} == {c["task_id"] for c in policy["definition"]["cases"][1:]}


@pytest.mark.parametrize("repeat", ["request", "import"])
def test_a_repeated_deletion_removes_rows_left_in_an_existing_store(setup, repeat):
    service, policy = registered(setup)
    storage, scope, task = service.storage, policy["scope"], first_task(policy)
    pair = storage._task_scope(scope)
    (support,) = rows(storage.path, "policy_support")
    storage.delete_task(scope, task)
    # Rows as a version before #216 left them.
    plant(
        storage.path,
        (
            "INSERT OR IGNORE INTO learning_dependencies VALUES (?,?,?,?,?)",
            (pair, "planted", pair, task, ""),
        ),
        (
            "INSERT OR IGNORE INTO policy_dependencies VALUES (?,?,?,?,?)",
            (pair, "one", pair, task, ""),
        ),
        ("INSERT OR IGNORE INTO policy_support VALUES (?,?,?)", support),
    )
    assert all(named(storage.path, task).values())
    if repeat == "request":
        assert storage.delete_task(scope, task)["status"] == "deleted"
    else:
        bundle = {
            "schema_version": "1",
            "scope": pair,
            "tasks": {task: True},
            "objectives": {},
            "learning_policy": {},
            "decisions": [],
            "events": [],
            "contexts": [],
            "discoveries": [],
            "artifacts": [],
        }
        storage.import_recovery(scope, bundle, time())
    assert named(storage.path, task) == {table: [] for table in TABLES}
    assert inspect(service, policy)["policy_status"] == "stale"


@pytest.mark.parametrize("status", ["active", "evaluated"])
def test_the_policy_is_made_stale_before_its_rows_go(setup, status):
    service, policy, _, _, _ = setup
    evaluate(setup)
    if status == "active":
        action(service, policy, "promote")
    assert inspect(service, policy)["policy_status"] == status
    service.storage.delete_task(policy["scope"], first_task(policy))
    record = inspect(service, policy)
    assert record["policy_status"] == "stale"
    assert record["reasons"] == ["supporting_data_deleted"]
    assert record["evaluation"] is None


def test_exposures_and_uses_are_kept_and_the_holdout_stays_spent(setup):
    service, policy, _, evidence, now = setup
    evaluate(setup)
    action(service, policy, "promote")
    assert ordering(service, policy)["status"] == "ready"
    path = service.storage.path
    exposures, uses = rows(path, "policy_exposures"), rows(path, "policy_uses")
    assert (len(exposures), len(uses)) == (200, 1)
    service.storage.delete_task(policy["scope"], first_task(policy))
    assert rows(path, "policy_exposures") == exposures
    assert rows(path, "policy_uses") == uses
    second = copy.deepcopy(policy)
    second["policy_revision"] = second["definition"]["policy_revision"] = "two"
    second["definition"]["cases"] = second["definition"]["cases"][1:]
    assert service.handle(second)["status"] == "recorded"
    now[0] += timedelta(seconds=1)
    assert action(service, second, "evaluate")["reasons"] == ["policy_holdout_already_exposed"]
    assert evidence.calls == 1


def test_the_stale_record_still_names_its_cases_and_a_repeated_register_answers_it(setup):
    """A limit as built: the stale record keeps the deleted task's identifier among its
    cases, so that a repeated `register` still matches the stored definition
    (Consiliency/jevdrill#216)."""
    service, policy = registered(setup)
    before = inspect(service, policy)
    task = first_task(policy)
    service.storage.delete_task(policy["scope"], task)
    stale = inspect(service, policy)
    assert stale["policy_status"] == "stale"
    assert stale["definition"] == before["definition"]
    assert stale["definition_digest"] == before["definition_digest"]
    assert task in {c["task_id"] for c in stale["definition"]["cases"]}
    repeated = service.handle(policy)
    assert repeated["status"] == "recorded"
    assert repeated["record"] == stale


@pytest.mark.parametrize(
    "name,reason",
    [
        ("evaluate", "policy_exposure_cannot_be_repeated"),
        ("promote", "policy_evidence_not_eligible"),
    ],
)
def test_a_stale_record_cannot_be_evaluated_or_promoted(setup, name, reason):
    service, policy, _, _, _ = setup
    evaluate(setup)
    service.storage.delete_task(policy["scope"], first_task(policy))
    stale = inspect(service, policy)
    assert stale["policy_status"] == "stale"
    answer = action(service, policy, name)
    assert answer["status"] == "denied"
    assert answer["reasons"] == [reason]
    assert inspect(service, policy) == stale


def test_an_opt_out_leaves_the_rows(setup):
    service, policy = registered(setup)
    storage, scope, task = service.storage, policy["scope"], first_task(policy)
    pair = storage._task_scope(scope)
    # A row of the task in the third table too; the policy fixture records no analysis.
    plant(
        storage.path,
        (
            "INSERT INTO learning_dependencies VALUES (?,?,?,?,?)",
            (pair, "planted", pair, task, ""),
        ),
    )
    assert all(named(storage.path, task).values())
    before = {table: rows(storage.path, table) for table in TABLES}
    storage.restrict_learning(scope, task, False)
    assert {table: rows(storage.path, table) for table in TABLES} == before
    assert inspect(service, policy)["policy_status"] == "stale"
