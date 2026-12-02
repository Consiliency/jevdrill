"""Consiliency/jevdrill#227: a deleted run that is not at the host holds no concurrency slot.

A run that had finished (`completed` or `incomplete`), or had never been given to the host
(`accepted`), when its task was deleted is left out of the count. One that was `running` still
holds its slot until it is `canceled`. The reservation is unchanged. All synthetic: the
`development` fixture's stand-in container and local fake provider.
"""

import copy
from uuid import uuid4

import pytest

from jevdrill.application import Application
from jevdrill.storage import SQLiteStorage
from tests.experiments.test_development import development as development  # noqa: PLC0414
from tests.experiments.test_development import dispatch
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_development import setup as setup  # noqa: PLC0414
from tests.experiments.test_evidence_proposal_limits import through_import
from tests.experiments.test_execution import seed_task


def finish(development, status="completed"):
    """Dispatch the run, let the worker run and advance it to `status`."""
    service, runner, request, _, _, _, observed = development
    record = dispatch(development)
    if status == "incomplete":
        observed.update(status=500, body={})
    runner.run(record)
    finished = service.execute(request | {"action": "advance"})["record"]
    assert finished["execution_status"] == status
    return record


def delete(development, tmp_path, by="request"):
    service, _, request, proposal, _, _, _ = development
    scope, task = request["scope"], proposal["proposal"]["experiment"]["task_id"]
    if by == "request":
        assert service.storage.delete_task(scope, task)["status"] == "deleted"
    else:
        through_import(
            Application(service.storage),
            scope,
            tmp_path,
            lambda copied: copied.delete_task(scope, task),
        )


def other_project(development):
    """A second project of the same workspace and producer; its runs use the same harness."""
    service, _, request, _, authority, _, _ = development
    service.authority = lambda scope: authority | {"scope": dict(scope)}
    return request["scope"] | {"project_id": str(uuid4())}


def another(development, scope=None):
    """Propose another comparison, by another task, for the same harness; its admit request."""
    service, _, request, proposal, authority, _, _ = development
    scope = scope or request["scope"]
    other = copy.deepcopy(proposal)
    other.update(scope=scope, idempotency_key=str(uuid4()))
    other["proposal"]["task_group"] = "another"
    experiment = other["proposal"]["experiment"]
    experiment.update(comparison_experiment_id=str(uuid4()), task_id=str(uuid4()))
    seed_task(service.storage, scope, experiment["task_id"])
    authority["task_ids"] = [*authority["task_ids"], experiment["task_id"]]
    assert service.handle(other)["status"] == "recorded"
    return request | {
        "scope": scope,
        "comparison_experiment_id": experiment["comparison_experiment_id"],
    }


ADMITTED = ("recorded", [], "accepted")


def outcome(result):
    return (result["status"], result["reasons"], (result["record"] or {}).get("execution_status"))


def status(development):
    service, _, request, _, _, _, _ = development
    return service.execute(request | {"action": "inspect"})["record"]["execution_status"]


def reserved(development):
    service, _, request, _, _, _, _ = development
    with service.storage._connect() as connection:
        return connection.execute(
            "SELECT coalesce(sum(reserved),0) FROM experiment_executions WHERE scope=?",
            (SQLiteStorage._task_scope(request["scope"]),),
        ).fetchone()[0]


def worker_job(runner, record):
    with runner._db() as db:
        return runner._load(db, record["dispatch_token"])


@pytest.mark.parametrize(
    "finished,by",
    [("completed", "request"), ("completed", "import"), ("incomplete", "request")],
)
def test_a_deleted_finished_run_holds_no_slot(development, tmp_path, finished, by):
    service, _, _, _, _, _, observed = development
    finish(development, finished)
    calls = len(observed["requests"])
    delete(development, tmp_path, by)
    # An import blocks new admissions in its own project (docs/experiment-interfaces.md:3),
    # so after an import the other comparison is proposed in a second project on the harness.
    request = another(development, other_project(development) if by == "import" else None)
    assert outcome(service.execute(request)) == ADMITTED
    assert status(development) == "cancel_pending"
    assert len(observed["requests"]) == calls


def test_a_deleted_finished_run_holds_no_slot_in_another_project_on_the_harness(
    development, tmp_path
):
    service, _, _, _, _, _, observed = development
    finish(development)
    calls = len(observed["requests"])
    delete(development, tmp_path)
    request = another(development, other_project(development))
    assert outcome(service.execute(request)) == ADMITTED
    assert status(development) == "cancel_pending"
    assert len(observed["requests"]) == calls


def test_a_deleted_run_that_was_never_started_holds_no_slot(development, tmp_path):
    service, runner, request, _, _, _, observed = development
    record = service.execute(request)["record"]
    assert record["execution_status"] == "accepted"
    delete(development, tmp_path)
    assert outcome(service.execute(another(development))) == ADMITTED
    assert status(development) == "cancel_pending"
    assert worker_job(runner, record) is None
    assert observed["requests"] == []


def test_a_released_run_stays_released_when_the_host_cannot_be_reached(development, tmp_path):
    service, runner, request, _, _, _, _ = development
    finish(development)
    delete(development, tmp_path)
    service.runner = None
    result = service.execute(request | {"action": "advance"})
    assert result["reasons"] == ["experiment_runner_unavailable"]
    assert result["record"]["execution_status"] == "cancel_pending"
    service.runner = runner  # Admission asks the runner for readiness.
    assert status(development) == "cancel_pending"
    assert outcome(service.execute(another(development))) == ADMITTED


@pytest.mark.parametrize("worker", ["not_run", "done"])
def test_a_deleted_run_that_was_running_holds_the_slot_until_it_is_canceled(
    development, tmp_path, worker
):
    service, runner, request, _, _, _, _ = development
    record = dispatch(development)
    if worker == "done":
        assert runner.run(record)["host_status"] == "completed"
    delete(development, tmp_path)
    other = another(development)
    refused = service.execute(other)
    assert refused["status"] == "denied"
    assert refused["reasons"] == ["experiment_concurrency_exhausted"]
    assert service.execute(request | {"action": "advance"})["record"]["execution_status"] == (
        "canceled"
    )
    assert outcome(service.execute(other)) == ADMITTED


def test_a_canceled_request_for_a_live_task_holds_the_slot_as_before(development):
    service, runner, request, _, _, _, _ = development
    assert service.execute(request)["record"]["execution_status"] == "accepted"
    service.runner = None
    canceled = service.execute(request | {"action": "cancel"})
    assert canceled["reasons"] == ["experiment_runner_unavailable"]
    assert canceled["record"]["execution_status"] == "cancel_pending"
    service.runner = runner  # Admission asks the runner for readiness.
    assert status(development) == "cancel_pending"
    refused = service.execute(another(development))
    assert refused["status"] == "denied"
    assert refused["reasons"] == ["experiment_concurrency_exhausted"]


def test_the_reservation_of_a_deleted_run_still_counts(development, tmp_path):
    service, _, request, _, _, _, _ = development
    record = finish(development)
    before = reserved(development)
    assert before == record["reserved_microusd"] == 2128
    delete(development, tmp_path)
    assert reserved(development) == before
    assert service.execute(request | {"action": "cancel"})["record"]["execution_status"] == (
        "canceled"
    )
    assert reserved(development) == before


@pytest.mark.parametrize("action", ["advance", "cancel"])
def test_a_released_run_is_canceled_and_stripped_at_the_next_host_call(
    development, tmp_path, action
):
    service, runner, request, _, _, _, observed = development
    record = finish(development)
    assert worker_job(runner, record)["observations"]
    calls = len(observed["requests"])
    delete(development, tmp_path)
    result = service.execute(request | {"action": action})
    assert result["record"]["execution_status"] == "canceled"
    job = worker_job(runner, record)
    assert "experiment" not in job and "frozen_inputs" not in job and "config" not in job
    assert job["observations"] == [] and job["results"] == []
    assert len(observed["requests"]) == calls
