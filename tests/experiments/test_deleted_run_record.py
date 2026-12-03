"""Consiliency/jevdrill#212 and point 3 of #227: what is kept of a run that a deletion removed.

Once such a run is `canceled`, the store's record has the nil UUID for `task_id` and 64 zeros
for `experiment_digest`, and the row's task column with them; until then both are kept, since
the host's cancel is bound to them. The development runner keeps the dispatch token and the
state of a canceled run and nothing else of the record, and answers `canceled` to a later
`start`, `run`, `poll` or `cancel` with that token.
All synthetic: the `development` fixture's stand-in container and local fake provider. Its task
id equals its comparison id, so the task id is read from the field, never from the file's bytes.
"""

import pytest

from jevdrill.contracts import ContractError
from jevdrill.storage import SQLiteStorage
from tests.experiments.test_deleted_run_slot import delete, finish, outcome, reserved, worker_job
from tests.experiments.test_development import development as development  # noqa: PLC0414
from tests.experiments.test_development import dispatch
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_development import setup as setup  # noqa: PLC0414

NIL_TASK_ID = "00000000-0000-0000-0000-000000000000"
NIL_DIGEST = "0" * 64
# The record's fields that bind a host's call to the run, beside the token.
BOUND = ("task_id", "experiment_digest", "authorization_digest", "harness_id")


class Unreachable:
    """A runner that fails the test at any call."""

    def __getattr__(self, name):
        raise AssertionError(f"the runner was called: {name}")


def task_column(development):
    service, _, request, _, _, _, _ = development
    with service.storage._connect() as connection:
        return connection.execute(
            "SELECT task FROM experiment_executions WHERE scope=? AND identity=?",
            (
                SQLiteStorage._task_scope(request["scope"]),
                request["comparison_experiment_id"],
            ),
        ).fetchone()[0]


def inspected(development):
    service, _, request, _, _, _, _ = development
    return service.execute(request | {"action": "inspect"})["record"]


def values(development, record):
    return record["task_id"], record["experiment_digest"], task_column(development)


def at_deletion(development, state):
    """Bring the run to `state` and return the record the runner was given."""
    service, _, request, _, _, _, _ = development
    if state == "accepted":
        record = service.execute(request)["record"]
        assert record["execution_status"] == "accepted"
        return record
    if state == "running":
        return dispatch(development)
    return finish(development)


def canceled_after_deletion(development, tmp_path):
    service, _, request, _, _, _, _ = development
    delete(development, tmp_path)
    result = service.execute(request | {"action": "cancel"})
    assert result["record"]["execution_status"] == "canceled"
    return result["record"]


@pytest.mark.parametrize("action", ["advance", "cancel"])
@pytest.mark.parametrize("state", ["accepted", "completed"])
def test_a_canceled_run_removed_by_a_deletion_names_no_task_and_no_experiment(
    development, tmp_path, state, action
):
    service, _, request, _, _, _, _ = development
    at_deletion(development, state)
    delete(development, tmp_path)
    result = service.execute(request | {"action": action})["record"]
    assert result["execution_status"] == "canceled"
    assert values(development, result) == (NIL_TASK_ID, NIL_DIGEST, NIL_TASK_ID)
    assert values(development, inspected(development)) == (NIL_TASK_ID, NIL_DIGEST, NIL_TASK_ID)


@pytest.mark.parametrize("by", ["request", "import"])
def test_a_run_already_canceled_is_rewritten_at_the_deletion(development, tmp_path, by):
    service, _, request, _, _, _, observed = development
    assert service.execute(request)["record"]["execution_status"] == "accepted"
    canceled = service.execute(request | {"action": "cancel"})["record"]
    assert canceled["execution_status"] == "canceled"
    service.runner = Unreachable()
    delete(development, tmp_path, by)
    stored = inspected(development)
    assert stored["execution_status"] == "canceled"
    assert values(development, stored) == (NIL_TASK_ID, NIL_DIGEST, NIL_TASK_ID)
    assert observed["requests"] == []


@pytest.mark.parametrize("state", ["accepted", "running", "completed"])
def test_the_runner_keeps_only_the_token_of_a_canceled_run(development, tmp_path, state):
    _, runner, _, _, _, _, _ = development
    record = at_deletion(development, state)
    canceled_after_deletion(development, tmp_path)
    job = worker_job(runner, record)
    assert job["state"] == "canceled"
    assert job["record"] == {"dispatch_token": record["dispatch_token"]}


@pytest.mark.parametrize("call", ["poll", "cancel"])
def test_a_call_with_the_stores_rewritten_record_is_answered_canceled(development, tmp_path, call):
    _, runner, _, _, _, _, observed = development
    finish(development)
    calls = len(observed["requests"])
    stored = canceled_after_deletion(development, tmp_path)
    assert (stored["task_id"], stored["experiment_digest"]) == (NIL_TASK_ID, NIL_DIGEST)
    receipt = runner.poll(stored) if call == "poll" else runner.cancel(stored)
    assert receipt["host_status"] == "canceled"
    assert len(observed["requests"]) == calls


@pytest.mark.parametrize("host", ["no_call", "no_runner"])
def test_both_values_stay_until_the_run_is_canceled(development, tmp_path, host):
    service, _, request, _, _, _, _ = development
    record = finish(development)
    delete(development, tmp_path)
    if host == "no_runner":
        service.runner = None
        result = service.execute(request | {"action": "advance"})
        assert result["reasons"] == ["experiment_runner_unavailable"]
    stored = inspected(development)
    assert stored["execution_status"] == "cancel_pending"
    assert values(development, stored) == (
        record["task_id"],
        record["experiment_digest"],
        record["task_id"],
    )


def test_a_canceled_run_of_a_live_task_keeps_both_values(development):
    service, _, request, _, _, _, _ = development
    admitted = service.execute(request)["record"]
    canceled = service.execute(request | {"action": "cancel"})["record"]
    assert canceled["execution_status"] == "canceled"
    assert values(development, canceled) == (
        admitted["task_id"],
        admitted["experiment_digest"],
        admitted["task_id"],
    )


@pytest.mark.parametrize("action", ["inspect", "advance", "cancel", "admit"])
def test_every_action_returns_the_canceled_record_without_a_host_call(
    development, tmp_path, action
):
    service, _, request, _, _, _, _ = development
    finish(development)
    canceled_after_deletion(development, tmp_path)
    service.runner = Unreachable()
    result = service.execute(request | {"action": action})
    assert outcome(result) == ("recorded", [], "canceled")


def test_the_other_fields_and_the_reservation_are_unchanged(development, tmp_path):
    service, _, request, _, _, _, _ = development
    finish(development)
    delete(development, tmp_path)
    before, budget = inspected(development), reserved(development)
    assert before["execution_status"] == "cancel_pending"
    after = service.execute(request | {"action": "cancel"})["record"]
    assert after["execution_status"] == "canceled"
    assert set(after) == set(before)
    kept = set(before) - {"task_id", "experiment_digest", "execution_status"}
    assert {key: after[key] for key in kept} == {key: before[key] for key in kept}
    assert reserved(development) == budget


@pytest.mark.parametrize("call", ["start", "run", "poll"])
def test_a_replay_with_the_original_record_is_answered_canceled(development, tmp_path, call):
    _, runner, _, proposal, _, _, observed = development
    record = finish(development)
    calls = len(observed["requests"])
    canceled_after_deletion(development, tmp_path)
    if call == "start":
        receipt = runner.start(proposal["proposal"]["experiment"], record)
    elif call == "run":
        receipt = runner.run(record)
    else:
        receipt = runner.poll(record)
    assert receipt["host_status"] == "canceled"
    assert len(observed["requests"]) == calls


def test_a_canceled_run_still_in_flight_keeps_its_record(development, tmp_path, monkeypatch):
    service, runner, request, _, _, _, _ = development
    record = dispatch(development)
    before = worker_job(runner, record)
    original, seen = runner._complete, []

    def in_flight(*args, **kwargs):
        if not seen:
            delete(development, tmp_path)
            result = service.execute(request | {"action": "cancel"})
            assert result["record"]["execution_status"] == "cancel_pending"
            seen.append(worker_job(runner, record))
        return original(*args, **kwargs)

    monkeypatch.setattr(runner, "_complete", in_flight)
    runner.run(record)
    (job,) = seen
    assert job["state"] == "executing" and job["canceled"] is True
    assert job["record"] == before["record"]
    assert not {"experiment", "frozen_inputs", "config"} & set(job)
    assert job["observations"] == [] and job["results"] == []


def test_observations_of_a_canceled_run_are_refused(development, tmp_path):
    _, runner, _, _, _, _, _ = development
    finish(development)
    completed = inspected(development)
    assert runner.retained_observations(completed)["observations"]
    canceled_after_deletion(development, tmp_path)
    with pytest.raises(ContractError, match="development_observations_not_terminal"):
        runner.retained_observations(completed)
