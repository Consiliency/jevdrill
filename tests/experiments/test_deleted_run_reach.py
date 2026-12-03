"""Point 2 of Consiliency/jevdrill#227: a deletion reaches a runner attached to the application.

Once a task's deletion, or an import that brings one in, is committed, an `Application` whose
`experiments.runner` is set advances each run of the request's scope that a deletion left
`cancel_pending`, by the path a host's `advance` takes. The runner strips its copy and the run
ends `canceled`. The first runner or store that raises ends that step and leaves the rest
`cancel_pending`; it never fails the deletion, whose answer is unchanged. With no runner
attached nothing is read or written. All synthetic: the `development` fixture's stand-in
container and local fake provider.
"""

import sqlite3
from contextlib import closing

import pytest
from cryptography.fernet import Fernet

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.storage import SQLiteStorage
from tests.experiments.test_deleted_run_record import NIL_DIGEST, NIL_TASK_ID
from tests.experiments.test_deleted_run_slot import another, other_project, reserved, worker_job
from tests.experiments.test_development import development as development  # noqa: PLC0414
from tests.experiments.test_development import dispatch
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_development import setup as setup  # noqa: PLC0414
from tests.experiments.test_finished_run_expiry import PERIOD_MS, file_bytes, reopen
from tests.storage.test_wal_erasure import reader

PROMPT = b"Define solve(a, b) returning their sum."
OUTPUT = "function solve(a, b) { return a + b; } // SYNTHETIC_REACH_OUTPUT"
CANCELED = ("canceled", NIL_TASK_ID, NIL_DIGEST, NIL_TASK_ID)
ERRORS = {
    "RuntimeError": lambda: RuntimeError("synthetic runner failure"),
    "sqlite3.OperationalError": lambda: sqlite3.OperationalError("database is locked"),
    "OSError": lambda: OSError("synthetic host failure"),
    "ContractError": lambda: ContractError("synthetic_runner_refusal"),
}


def attached(development):
    """An application whose experiments hold the fixture's runner, as a host attaches it."""
    service, runner, _, _, _, _, _ = development
    app = Application(service.storage)
    app.experiments = service
    assert app.experiments.runner is runner
    return app


def task_of(development, request):
    service = development[0]
    return service.storage.experiment_proposal(
        request["scope"], request["comparison_experiment_id"]
    )["task_id"]


def deleted(task):
    return {"schema_version": "1", "status": "deleted", "task_id": task}


def stored(development, request):
    """The run's status, its two values and the row's task column in the store."""
    service = development[0]
    scope, identity = request["scope"], request["comparison_experiment_id"]
    record = service.storage.experiment_execution(scope, identity)["record"]
    with service.storage._connect() as connection:
        column = connection.execute(
            "SELECT task FROM experiment_executions WHERE scope=? AND identity=?",
            (SQLiteStorage._task_scope(scope), identity),
        ).fetchone()[0]
    return record["execution_status"], record["task_id"], record["experiment_digest"], column


def waiting(record):
    return ("cancel_pending", record["task_id"], record["experiment_digest"], record["task_id"])


def token_only(record):
    """B2's row of a canceled run: its token and its state, and nothing else."""
    return {
        "record": {"dispatch_token": record["dispatch_token"]},
        "state": "canceled",
        "canceled": True,
        "cleanup": True,
        "observations": [],
        "results": [],
    }


def counted(runner, error=None, times=None):
    """Record the token of each `cancel`; raise `error()` at the first `times` (all if None)."""
    calls, real = [], runner.cancel

    def cancel(record):
        calls.append(record["dispatch_token"])
        if error is not None and (times is None or len(calls) <= times):
            raise error()
        return real(record)

    runner.cancel = cancel
    return calls


def bring(development, state):
    """Bring the run to `state` and return the record the runner was given."""
    service, runner, request, _, _, now, observed = development
    observed["body"]["choices"][0]["message"]["content"] = OUTPUT
    if state == "accepted":
        record = service.execute(request)["record"]
        assert record["execution_status"] == "accepted"
        return record
    record = dispatch(development)
    if state == "started_not_run":
        return record
    assert runner.run(record)["host_status"] == "completed"
    if state == "worker_done":
        return record
    completed = service.execute(request | {"action": "advance"})["record"]
    assert completed["execution_status"] == "completed"
    if state == "cleared":
        now[0] = record["deadline_ms"] + PERIOD_MS
        reopen(runner)
        assert "experiment" not in worker_job(runner, record)
    return record


def imported(app, scope, tmp_path, task):
    """The task is deleted in a copy of the store, whose backup `app` imports.

    Copied from `through_import` in test_evidence_proposal_limits.py, which this file may not
    import; this one returns the import's result.
    """
    path = tmp_path / "copy" / "route.db"
    path.parent.mkdir()
    with (
        closing(sqlite3.connect(app.storage.path)) as source,
        closing(sqlite3.connect(path)) as target,
    ):
        source.backup(target)
    copied = Application(SQLiteStorage(path))
    copied.storage.delete_task(scope, task)
    key = Fernet.generate_key().decode()

    def recovery(action, bundle=None):
        return {
            "schema_version": "1",
            "scope": scope,
            "action": action,
            "artifact_id": None,
            "encrypted_bundle": bundle,
            "recovery_key": key,
        }

    bundle = copied.recover(recovery("backup"))["encrypted_bundle"]
    return app.recover(recovery("import", bundle))


def reached(development, request, record, calls):
    """The store's run is `canceled`, the runner's row token-only, with no provider call."""
    _, runner, _, _, _, _, observed = development
    assert stored(development, request) == CANCELED
    assert worker_job(runner, record) == token_only(record)
    content = file_bytes(runner)
    assert PROMPT not in content
    assert OUTPUT.encode() not in content
    assert len(observed["requests"]) == calls


@pytest.mark.parametrize(
    "state", ["accepted", "started_not_run", "worker_done", "completed", "cleared"]
)
def test_a_deletion_cancels_the_run_at_an_attached_runner(development, state):
    _, runner, request, proposal, _, _, observed = development
    record = bring(development, state)
    if state == "completed":
        content = file_bytes(runner)
        assert PROMPT in content
        assert OUTPUT.encode() in content
    task = proposal["proposal"]["experiment"]["task_id"]
    calls = len(observed["requests"])
    assert attached(development).delete_task(request["scope"], task) == deleted(task)
    reached(development, request, record, calls)


@pytest.mark.parametrize("state", ["completed", "started_not_run"])
def test_an_imported_deletion_cancels_the_run_at_an_attached_runner(development, tmp_path, state):
    _, _, request, proposal, _, _, observed = development
    record = bring(development, state)
    task = proposal["proposal"]["experiment"]["task_id"]
    calls = len(observed["requests"])
    result = imported(attached(development), request["scope"], tmp_path, task)
    assert result["status"] == "imported"
    reached(development, request, record, calls)


def test_a_deletion_finishes_a_run_an_earlier_deletion_left_waiting(development):
    service, runner, request, proposal, _, _, _ = development
    first = bring(development, "completed")
    scope = request["scope"]
    task = proposal["proposal"]["experiment"]["task_id"]
    assert Application(service.storage).delete_task(scope, task) == deleted(task)
    assert stored(development, request) == waiting(first)
    other = another(development)
    assert service.execute(other)["record"]["execution_status"] == "accepted"
    second = service.execute(other | {"action": "advance"})["record"]
    assert second["execution_status"] == "running"
    other_task = task_of(development, other)
    assert attached(development).delete_task(scope, other_task) == deleted(other_task)
    for done, record in ((request, first), (other, second)):
        assert stored(development, done) == CANCELED
        assert worker_job(runner, record) == token_only(record)


def test_a_repeated_deletion_finishes_a_cancel_the_runner_failed(development):
    _, runner, request, proposal, _, _, _ = development
    record = bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    calls = counted(runner, ERRORS["RuntimeError"], times=1)
    app = attached(development)
    assert app.delete_task(scope, task) == deleted(task)
    assert stored(development, request) == waiting(record)
    assert app.delete_task(scope, task) == deleted(task)
    assert stored(development, request) == CANCELED
    assert calls == [record["dispatch_token"]] * 2


@pytest.mark.parametrize("error", list(ERRORS))
def test_a_failing_runner_never_fails_the_deletion(development, error):
    service, runner, request, proposal, _, _, _ = development
    record = bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    counted(runner, ERRORS[error])
    assert attached(development).delete_task(scope, task) == deleted(task)
    assert service.storage.is_deleted(scope, task)
    assert stored(development, request) == waiting(record)


def test_a_runner_that_raises_is_asked_once(development):
    service, runner, request, proposal, _, _, _ = development
    first = bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    assert Application(service.storage).delete_task(scope, task) == deleted(task)
    other = another(development)
    second = service.execute(other)["record"]
    assert second["execution_status"] == "accepted"
    other_task = task_of(development, other)
    calls = counted(runner, ERRORS["RuntimeError"])
    assert attached(development).delete_task(scope, other_task) == deleted(other_task)
    assert calls == [first["dispatch_token"]]
    assert stored(development, request) == waiting(first)
    assert stored(development, other) == waiting(second)


def test_a_running_worker_is_stopped_and_its_run_waits(development, monkeypatch):
    service, runner, request, proposal, _, _, observed = development
    assert len(proposal["proposal"]["experiment"]["candidate_plans"]) == 2
    observed["body"]["choices"][0]["message"]["content"] = OUTPUT
    other = another(development)
    record = dispatch(development)
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    app, original, seen = attached(development), runner._complete, {}

    def in_flight(*args, **kwargs):
        observation = original(*args, **kwargs)
        if not seen:
            # The first request has been answered; the worker has not yet saved its output.
            seen["before"] = worker_job(runner, record)
            seen["response"] = app.delete_task(scope, task)
            seen["after"] = worker_job(runner, record)
            seen["stored"] = stored(development, request)
            seen["other"] = service.execute(other)
        return observation

    monkeypatch.setattr(runner, "_complete", in_flight)
    runner.run(record)
    assert seen["response"] == deleted(task)
    job = seen["after"]
    assert job["state"] == "executing"
    assert job["canceled"] is True
    assert not {"experiment", "frozen_inputs", "config"} & set(job)
    assert job["observations"] == []
    assert job["results"] == []
    assert job["record"] == seen["before"]["record"]
    assert seen["stored"] == waiting(record)
    assert seen["other"]["status"] == "denied"
    assert seen["other"]["reasons"] == ["experiment_concurrency_exhausted"]
    assert len(observed["requests"]) == 1
    assert worker_job(runner, record) == token_only(record)
    assert OUTPUT.encode() not in file_bytes(runner)
    assert stored(development, request) == waiting(record)
    other_task = task_of(development, other)
    assert app.delete_task(scope, other_task) == deleted(other_task)
    assert stored(development, request) == CANCELED
    assert len(observed["requests"]) == 1


@pytest.mark.parametrize("by", ["request", "import"])
def test_a_deletion_with_no_runner_attached_is_as_before(development, tmp_path, by):
    service, runner, request, proposal, _, _, _ = development
    record = bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    row = worker_job(runner, record)
    before = service.storage.experiment_execution(scope, request["comparison_experiment_id"])
    # The fixture's runner works on the same file, but this application holds none. Its
    # clock is the real one, later than the fixture's, so an `advance` would move
    # `observed_at_ms`.
    app = Application(service.storage)
    assert app.experiments.runner is None
    if by == "request":
        assert app.delete_task(scope, task) == deleted(task)
    else:
        assert imported(app, scope, tmp_path, task)["status"] == "imported"
    after = service.storage.experiment_execution(scope, request["comparison_experiment_id"])
    assert after["record"] == before["record"] | {
        "execution_status": "cancel_pending",
        "receipt": None,
    }
    assert worker_job(runner, record) == row


def test_a_live_tasks_pending_cancel_is_not_swept(development):
    service, runner, request, _, _, _, _ = development
    live = service.execute(request)["record"]
    service.runner = None
    canceled = service.execute(request | {"action": "cancel"})
    assert canceled["record"]["execution_status"] == "cancel_pending"
    service.runner = runner
    scope, identity = request["scope"], request["comparison_experiment_id"]
    before = service.storage.experiment_execution(scope, identity)
    assert before["experiment"] is not None
    other = another(development)
    other_task = task_of(development, other)
    calls = counted(runner)
    assert attached(development).delete_task(scope, other_task) == deleted(other_task)
    assert service.storage.experiment_execution(scope, identity) == before
    assert live["dispatch_token"] not in calls


def test_another_scopes_waiting_run_is_not_swept(development):
    service, runner, request, proposal, _, _, _ = development
    bring(development, "completed")
    second = another(development, other_project(development))
    record = service.execute(second)["record"]
    assert record["execution_status"] == "accepted"
    second_task = task_of(development, second)
    assert Application(service.storage).delete_task(second["scope"], second_task) == deleted(
        second_task
    )
    identity = second["comparison_experiment_id"]
    before = service.storage.experiment_execution(second["scope"], identity)
    assert before["record"]["execution_status"] == "cancel_pending"
    assert before["experiment"] is None
    assert worker_job(runner, record) is None
    calls = counted(runner)
    task = proposal["proposal"]["experiment"]["task_id"]
    assert attached(development).delete_task(request["scope"], task) == deleted(task)
    assert service.storage.experiment_execution(second["scope"], identity) == before
    assert record["dispatch_token"] not in calls
    assert worker_job(runner, record) is None


def test_a_busy_checkpoint_leaves_the_run_to_the_repeated_request(development):
    service, runner, request, proposal, _, _, _ = development
    record = bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    calls = counted(runner)
    app = attached(development)
    holder = reader(service.storage)
    try:
        with pytest.raises(sqlite3.OperationalError, match="not yet erased"):
            app.delete_task(scope, task)
    finally:
        holder.close()
    assert calls == []
    assert stored(development, request) == waiting(record)
    assert app.delete_task(scope, task) == deleted(task)
    assert stored(development, request) == CANCELED


def test_the_reservation_and_the_other_fields_are_unchanged(development):
    service, _, request, proposal, _, _, _ = development
    bring(development, "completed")
    scope, identity = request["scope"], request["comparison_experiment_id"]
    task = proposal["proposal"]["experiment"]["task_id"]
    before = service.storage.experiment_execution(scope, identity)["record"]
    budget = reserved(development)
    assert attached(development).delete_task(scope, task) == deleted(task)
    after = service.storage.experiment_execution(scope, identity)["record"]
    assert reserved(development) == budget
    assert set(after) == set(before)
    kept = set(before) - {
        "execution_status",
        "receipt",
        "observed_at_ms",
        "task_id",
        "experiment_digest",
    }
    assert {key: after[key] for key in kept} == {key: before[key] for key in kept}


def test_a_later_deletion_does_not_call_the_runner_again(development):
    _, runner, request, proposal, _, _, _ = development
    bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    other = another(development)
    other_task = task_of(development, other)
    app = attached(development)
    assert app.delete_task(scope, task) == deleted(task)
    content = file_bytes(runner)
    calls = counted(runner)
    assert app.delete_task(scope, other_task) == deleted(other_task)
    assert calls == []
    assert file_bytes(runner) == content


def test_the_step_keeps_the_scope_it_was_called_with(development):
    service, runner, request, proposal, _, _, _ = development
    first = bring(development, "completed")
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    assert Application(service.storage).delete_task(scope, task) == deleted(task)
    other = another(development)
    second = service.execute(other)["record"]
    assert second["execution_status"] == "accepted"
    other_task = task_of(development, other)
    elsewhere = other_project(development)["project_id"]
    called, calls, real = dict(scope), [], runner.cancel

    def cancel(record):
        calls.append(record["dispatch_token"])
        called["project_id"] = elsewhere  # The caller changes its scope object meanwhile.
        return real(record)

    runner.cancel = cancel
    assert attached(development).delete_task(called, other_task) == deleted(other_task)
    assert calls == [first["dispatch_token"], second["dispatch_token"]]
    assert stored(development, request) == CANCELED
    assert stored(development, other) == CANCELED
