"""A learning opt-out of a proposal's first proposer withdraws the proposal
(Consiliency/jevdrill#204, the owner's decision of 2026-12-03).

A is the first proposer and opts out; X is its proposal; B is another task of the scope,
live and not opted out. Stores are synthetic and live under `tmp_path`, as in
`test_evidence_proposal_limits.py`, whose fixtures and helpers these cases use. Runs are
admitted under a synthetic authority with `test_execution.Host`. No request leaves the
runner. Two rows are written directly, and no other: the opt-out row of the two "earlier
version" cases and of the build case (`opt_out_as_before`), as a store written before #204
holds it; and the run's row of the repeated-deletion cases (`canceled_before_212`), as a
deletion before Consiliency/jevdrill#212 left it.
"""

import copy
import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError
from jevdrill.experiments import Experiments
from tests.application import test_learning_limits as learn
from tests.application.test_learning_limits import (
    synthetic as synthetic,  # noqa: PLC0414 -- pytest fixture
)
from tests.experiments.test_evidence_proposal_limits import (
    NOTHING,
    NOW,
    build,
    caller_request,
    decision_of,
    entry,
    runnable,
    schema,
    sent,
    tables,
    through_import,
)
from tests.experiments.test_evidence_proposals import (
    analysis,
)
from tests.experiments.test_evidence_proposals import (
    store as store,  # noqa: PLC0414 -- pytest fixture
)
from tests.experiments.test_execution import Host, enabled_settings, opt_out_as_before

WRITERS = ["restrict_learning", "context", "import"]
# Where each of the four tables names a proposal's identity.
IDENTITY = {
    "experiment_proposals": 1,
    "experiment_occurrences": 1,
    "experiment_lineage": 1,
    "experiment_requests": 4,
}


def proposal_of(scope, group_id, task):
    """`task`'s request for the equal comparison, under its own ids and a new key. Two runs
    may hold a slot at once, so that B's run can be admitted beside A's."""
    request = runnable(caller_request(scope, group_id, task))
    request["proposal"]["experiment"]["limits"]["max_concurrency"] = 2
    return request


def identity_of(request):
    return request["proposal"]["experiment"]["comparison_experiment_id"]


def queue(scope, action, identity=None):
    return {
        "schema_version": "1",
        "scope": scope,
        "idempotency_key": str(uuid4()),
        "action": action,
        "comparison_experiment_id": identity,
        "proposal": None,
    }


def listed(app, scope):
    result = app.experiment(queue(scope, "inspect"))
    assert result["status"] == "listed"
    return [
        (e["proposal"]["experiment"]["comparison_experiment_id"], e["occurrence_count"])
        for e in result["experiments"]
    ]


def naming(app, identity):
    """Every row of the four tables that names `identity`."""
    return {
        table: [row for row in rows if row[IDENTITY[table]] == identity]
        for table, rows in tables(app).items()
    }


def executor(app, scope, tasks, limits):
    """An `Experiments` under a synthetic authority for `tasks`, and its `Host`."""
    authority = {
        "schema_version": "1",
        "authorization_revision": "owner-v1",
        "scope": scope,
        "enabled": True,
        "task_ids": list(tasks),
        "allowed_providers": ["fixture"],
        "allowed_harnesses": ["fixture"],
        "allowed_execution_paths": ["internal"],
        "allowed_isolation_refs": ["fixture"],
        "background_allowed": False,
        "local_only": True,
        "expires_at": "2099-01-01T00:00:00Z",
        "limits": copy.deepcopy(limits),
        "total_spend_microusd": 5_000_000,
    }
    host = Host()
    host.readiness_change["max_concurrency"] = 2
    service = Experiments(
        app.storage, lambda _: authority, host, lambda: NOW, settings=enabled_settings
    )
    return service, host


def execution(scope, identity, action="admit"):
    return {
        "schema_version": "1",
        "scope": scope,
        "comparison_experiment_id": identity,
        "action": action,
        "background": False,
    }


def finish(service, host, scope, identity, experiment):
    """Start the admitted run and complete it with a cleaned-up receipt."""
    started = service.execute(execution(scope, identity, "advance"))
    assert started["record"]["execution_status"] == "running"
    plans = experiment["candidate_plans"]
    host.receipt.update(
        host_status="completed",
        cleanup_verified=True,
        candidates=[
            {
                "execution_plan_id": p["execution_plan_id"],
                "status": "completed",
                "measurements": [],
                "acceptance_checks": {"correct": True},
                "evaluator_ref": experiment["evaluator_ref"],
                "rubric_revision": experiment["rubric_revision"],
            }
            for p in plans
        ],
        preferred_plan_id=plans[0]["execution_plan_id"],
        preference_reason="host selected",
    )
    finished = service.execute(execution(scope, identity, "advance"))
    assert finished["record"]["execution_status"] == "completed"


def opt_out(app, scope, tmp_path, task, writer):
    if writer == "restrict_learning":
        app.storage.restrict_learning(scope, task, False)
    elif writer == "context":
        context = learn.context_for(decision_of(app, scope, task), local_analysis_enabled=False)
        assert app.analyze(analysis(scope, "record", context))["status"] == "recorded"
    else:
        through_import(
            app, scope, tmp_path, lambda copied: copied.restrict_learning(scope, task, False)
        )


def proposed(app, scope, group_id, tasks):
    """A proposes X and B is counted toward it. Returns both requests and X."""
    first, other = proposal_of(scope, group_id, tasks[1]), proposal_of(scope, group_id, tasks[0])
    result = app.experiment(first)
    assert (result["status"], entry(result)) == ("recorded", (identity_of(first), 1))
    result = app.experiment(other)
    assert (result["status"], entry(result)) == ("duplicate", (identity_of(first), 2))
    return first, other, identity_of(first)


def recorded_afresh(app, scope, group_id, task):
    """B's equal request under a new key: recorded under B's own ids, counted once."""
    request = proposal_of(scope, group_id, task)
    result = app.experiment(request)
    assert result["status"] == "recorded"
    (found,) = result["experiments"]
    stated, stored = request["proposal"]["experiment"], found["proposal"]["experiment"]
    assert stored["comparison_experiment_id"] == stated["comparison_experiment_id"]
    assert stored["task_id"] == task
    assert [p["execution_plan_id"] for p in stored["candidate_plans"]] == [
        p["execution_plan_id"] for p in stated["candidate_plans"]
    ]
    assert found["occurrence_count"] == 1
    return identity_of(request)


@pytest.mark.parametrize("writer", WRITERS)
def test_each_writer_withdraws_the_first_proposers_proposal(synthetic, store, tmp_path, writer):
    app, scope, group_id, tasks, _ = store
    before = schema(app)
    first, _, identity = proposed(app, scope, group_id, tasks)
    opt_out(app, scope, tmp_path, tasks[1], writer)
    assert tables(app) == NOTHING
    assert listed(app, scope) == []
    service, host = executor(app, scope, tasks[:2], first["proposal"]["experiment"]["limits"])
    admitted = service.execute(execution(scope, identity))
    assert (admitted["status"], admitted["reasons"], admitted["record"]) == ("not_found", [], None)
    assert host.prepares == 0
    assert app.experiment(queue(scope, "cancel", identity))["status"] == "not_found"
    recorded_afresh(app, scope, group_id, tasks[0])
    assert schema(app) == before


def test_the_same_requests_again_after_a_withdrawal(store):
    app, scope, group_id, tasks, _ = store
    first, other, _ = proposed(app, scope, group_id, tasks)
    app.storage.restrict_learning(scope, tasks[1], False)
    again = app.experiment(other)
    assert again["status"] == "recorded"
    assert entry(again) == (identity_of(other), 1)
    with pytest.raises(ContractError, match="^experiment_context_deleted_or_opted_out$"):
        app.experiment(first)


@pytest.mark.parametrize("stage", ["accepted", "running"])
def test_an_unfinished_run_is_stopped_at_its_next_advance(store, stage):
    app, scope, group_id, tasks, _ = store
    first, _, identity = proposed(app, scope, group_id, tasks)
    service, host = executor(app, scope, tasks[:2], first["proposal"]["experiment"]["limits"])
    assert service.execute(execution(scope, identity))["status"] == "recorded"
    if stage == "running":
        started = service.execute(execution(scope, identity, "advance"))
        assert started["record"]["execution_status"] == "running"
    before = app.storage.experiment_execution(scope, identity)
    assert before["record"]["execution_status"] == stage
    app.storage.restrict_learning(scope, tasks[1], False)
    assert app.storage.experiment_execution(scope, identity) == before
    recorded_afresh(app, scope, group_id, tasks[0])
    assert app.storage.experiment_execution(scope, identity) == before
    # The host has not yet verified its cleanup, so the run waits in `cancel_pending`.
    host.cleaned = False
    advanced = service.execute(execution(scope, identity, "advance"))
    assert advanced["record"]["execution_status"] == "cancel_pending"
    assert advanced["reasons"] == ["experiment_context_changed"]
    assert host.cancels == 1
    assert host.starts == int(stage == "running")


def test_a_finished_run_keeps_its_record(store):
    app, scope, group_id, tasks, _ = store
    first, _, identity = proposed(app, scope, group_id, tasks)
    experiment = first["proposal"]["experiment"]
    service, host = executor(app, scope, tasks[:2], experiment["limits"])
    assert service.execute(execution(scope, identity))["status"] == "recorded"
    finish(service, host, scope, identity, app.storage.experiment_proposal(scope, identity))
    before = app.storage.experiment_execution(scope, identity)
    assert before["record"]["receipt"] is not None and before["receipts"]
    app.storage.restrict_learning(scope, tasks[1], False)
    assert app.storage.experiment_execution(scope, identity) == before
    for action in ("admit", "inspect"):
        answer = service.execute(execution(scope, identity, action))
        assert (answer["status"], answer["record"]) == ("recorded", before["record"])
    renewed = recorded_afresh(app, scope, group_id, tasks[0])
    admitted = service.execute(execution(scope, renewed))
    assert (admitted["status"], admitted["record"]["execution_status"]) == ("recorded", "accepted")
    assert admitted["record"]["task_id"] == tasks[0]
    assert app.storage.experiment_execution(scope, identity) == before


def test_a_queue_canceled_proposal_is_withdrawn_too(store):
    app, scope, group_id, tasks, _ = store
    first, _, identity = proposed(app, scope, group_id, tasks)
    assert app.experiment(queue(scope, "cancel", identity))["status"] == "canceled"
    app.storage.restrict_learning(scope, tasks[1], False)
    assert tables(app) == NOTHING
    recorded_afresh(app, scope, group_id, tasks[0])
    service, host = executor(app, scope, tasks[:2], first["proposal"]["experiment"]["limits"])
    admitted = service.execute(execution(scope, identity))
    assert (admitted["status"], admitted["record"]) == ("not_found", None)
    assert host.prepares == 0


@pytest.mark.parametrize("stage", ["admitted", "finished"])
@pytest.mark.parametrize("by", ["request", "import"])
def test_deleting_the_opted_out_task_still_strips_its_run(synthetic, store, tmp_path, by, stage):
    app, scope, group_id, tasks, _ = store
    first, _, identity = proposed(app, scope, group_id, tasks)
    service, host = executor(app, scope, tasks[:2], first["proposal"]["experiment"]["limits"])
    assert service.execute(execution(scope, identity))["status"] == "recorded"
    if stage == "finished":
        finish(service, host, scope, identity, app.storage.experiment_proposal(scope, identity))
    before = app.storage.experiment_execution(scope, identity)
    assert before["experiment"] is not None
    app.storage.restrict_learning(scope, tasks[1], False)
    renewed = recorded_afresh(app, scope, group_id, tasks[0])
    admitted = service.execute(execution(scope, renewed))
    assert admitted["record"]["execution_status"] == "accepted"
    kept = (tables(app), app.storage.experiment_execution(scope, renewed))
    if by == "request":
        assert app.delete_task(scope, tasks[1])["status"] == "deleted"
    else:
        through_import(app, scope, tmp_path, lambda copied: copied.delete_task(scope, tasks[1]))
    expected = copy.deepcopy(before)
    expected["experiment"] = None
    expected["receipts"] = []
    expected["record"].update(execution_status="cancel_pending", receipt=None)
    expected["released"] = True  # Both stages were `accepted` or `completed` (#227).
    assert app.storage.experiment_execution(scope, identity) == expected
    assert (tables(app), app.storage.experiment_execution(scope, renewed)) == kept


@pytest.mark.parametrize("request_by", ["equal", "different"])
def test_a_proposal_hidden_by_an_earlier_version_is_swept_at_the_next_proposal(store, request_by):
    app, scope, group_id, tasks, _ = store
    _, _, identity = proposed(app, scope, group_id, tasks)
    opt_out_as_before(app.storage, scope, tasks[1])
    held = naming(app, identity)
    assert all(held.values())
    assert listed(app, scope) == []
    assert naming(app, identity) == held
    if request_by == "equal":
        recorded_afresh(app, scope, group_id, tasks[0])
    else:
        request = proposal_of(scope, group_id, tasks[2])
        request["proposal"]["experiment"]["context_ref"] = "another-context"
        result = app.experiment(request)
        assert (result["status"], entry(result)) == ("recorded", (identity_of(request), 1))
    assert naming(app, identity) == NOTHING


def test_a_second_opt_out_of_the_same_task_touches_nothing(store):
    app, scope, group_id, tasks, _ = store
    proposed(app, scope, group_id, tasks)
    app.storage.restrict_learning(scope, tasks[1], False)
    renewed = recorded_afresh(app, scope, group_id, tasks[0])
    before = (tables(app), listed(app, scope))
    assert before[1] == [(renewed, 1)]
    app.storage.restrict_learning(scope, tasks[1], False)
    assert (tables(app), listed(app, scope)) == before


@pytest.mark.parametrize("stage", ["accepted", "running"])
def test_a_proposal_recorded_under_a_withdrawn_identity_does_not_start_its_run(store, stage):
    app, scope, group_id, tasks, _ = store
    first, _, identity = proposed(app, scope, group_id, tasks)
    service, host = executor(app, scope, tasks[:2], first["proposal"]["experiment"]["limits"])
    assert service.execute(execution(scope, identity))["status"] == "recorded"
    if stage == "running":
        started = service.execute(execution(scope, identity, "advance"))
        assert started["record"]["execution_status"] == "running"
    before = app.storage.experiment_execution(scope, identity)
    app.storage.restrict_learning(scope, tasks[1], False)
    reused = proposal_of(scope, group_id, tasks[0])
    reused["proposal"]["experiment"]["comparison_experiment_id"] = identity
    result = app.experiment(reused)
    assert (result["status"], entry(result)) == ("recorded", (identity, 1))
    assert result["experiments"][0]["proposal"]["experiment"]["task_id"] == tasks[0]
    assert app.storage.experiment_execution(scope, identity) == before
    assert not app.storage.experiment_context_current(scope, identity)
    if stage == "running":
        assert not service.authorize_dispatch(scope, before["record"])
    # The host has not yet verified its cleanup, so the run waits in `cancel_pending`.
    host.cleaned = False
    advanced = service.execute(execution(scope, identity, "advance"))
    assert advanced["record"]["execution_status"] == "cancel_pending"
    assert advanced["reasons"] == ["experiment_context_changed"]
    assert host.cancels == 1
    assert host.starts == int(stage == "running")
    admitted = service.execute(execution(scope, identity))
    assert admitted["status"] == "recorded"
    assert admitted["record"]["task_id"] == tasks[1]
    held = naming(app, identity)
    assert app.delete_task(scope, tasks[1])["status"] == "deleted"
    stripped = app.storage.experiment_execution(scope, identity)
    assert (stripped["experiment"], stripped["receipts"]) == (None, [])
    assert naming(app, identity) == held


def canceled_before_212(app, scope, identity, task, digest):
    """The run's row written directly, as a deletion before Consiliency/jevdrill#212 left a
    canceled run: the `task` column and the record's `task_id` are the deleted task's, and
    `experiment_digest` is the admitted one. Used only by
    `test_deleting_a_task_again_leaves_a_run_canceled_earlier_as_it_was`."""
    job = app.storage.experiment_execution(scope, identity)
    job["record"].update(task_id=task, experiment_digest=digest)
    with closing(sqlite3.connect(app.storage.path)) as connection, connection:
        connection.execute(
            "UPDATE experiment_executions SET task=?,payload=? WHERE scope=? AND identity=?",
            (
                task,
                json.dumps(job, sort_keys=True, separators=(",", ":")),
                app.storage._task_scope(scope),
                identity,
            ),
        )


@pytest.mark.parametrize("by", ["request", "import"])
def test_deleting_a_task_again_leaves_a_run_canceled_earlier_as_it_was(
    synthetic, store, tmp_path, by
):
    app, scope, group_id, tasks, _ = store
    first, _, identity = proposed(app, scope, group_id, tasks)
    service, _ = executor(app, scope, tasks[:2], first["proposal"]["experiment"]["limits"])
    admitted = service.execute(execution(scope, identity))
    assert admitted["record"]["execution_status"] == "accepted"
    assert app.delete_task(scope, tasks[1])["status"] == "deleted"
    canceled = service.execute(execution(scope, identity, "advance"))
    assert canceled["record"]["execution_status"] == "canceled"
    digest = admitted["record"]["experiment_digest"]
    canceled_before_212(app, scope, identity, tasks[1], digest)
    before = app.storage.experiment_execution(scope, identity)
    assert (before["record"]["task_id"], before["record"]["experiment_digest"]) == (
        tasks[1],
        digest,
    )
    if by == "request":
        assert app.delete_task(scope, tasks[1])["status"] == "deleted"
    else:
        through_import(app, scope, tmp_path, lambda copied: None)
    assert app.storage.experiment_execution(scope, identity) == before


def test_a_build_sweeps_a_proposal_hidden_by_an_earlier_version_and_no_other(store, monkeypatch):
    app, scope, group_id, tasks, outsider = store
    caller = caller_request(scope, group_id, outsider)
    assert app.experiment(caller)["status"] == "recorded"
    identity = identity_of(caller)
    different = proposal_of(scope, group_id, tasks[2])
    different["proposal"]["experiment"]["context_ref"] = "another-context"
    assert app.experiment(different)["status"] == "recorded"
    neighbor = naming(app, identity_of(different))
    opt_out_as_before(app.storage, scope, outsider)
    assert all(naming(app, identity).values())
    queue = sent(monkeypatch)
    result = build(app, scope, group_id, tasks[1])
    assert result["status"] == "recorded"
    (found,) = [
        e
        for e in result["experiments"]
        if e["proposal"]["experiment"]["comparison_experiment_id"]
        == queue[0]["proposal"]["experiment"]["comparison_experiment_id"]
    ]
    assert found["proposal"]["experiment"]["task_id"] == tasks[1]
    assert found["occurrence_count"] == 3
    assert naming(app, identity) == NOTHING
    assert naming(app, identity_of(different)) == neighbor
