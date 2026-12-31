"""Point 1 of Consiliency/jevdrill#227: a finished run is cleared 30 days after its deadline.

A run that is `completed` or `failed` at the runner, with cleanup done and not canceled, loses
its experiment, configuration, frozen case with the model profiles and outputs once the
runner's clock is at or after its `deadline_ms` plus 30 days. That happens when a runner is
opened on the file and at each `start`. The execution record, the state and the results stay,
and `retained_observations` refuses such a run with `development_observations_expired`.
A run that was started and never ran is cleared by the same rule and is then `failed` at the
runner.
All synthetic: the `development` fixture's stand-in container and local fake provider.
"""

import copy
import sqlite3
from contextlib import closing
from dataclasses import replace
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.integrations.development import DevelopmentRunner
from tests.experiments.test_deleted_run_slot import delete, finish, reserved, worker_job
from tests.experiments.test_development import development as development  # noqa: PLC0414
from tests.experiments.test_development import dispatch
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_development import setup as setup  # noqa: PLC0414
from tests.experiments.test_execution import seed_task

DAY_MS = 86_400_000
PERIOD_MS = 30 * DAY_MS
PROMPT = b"Define solve(a, b) returning their sum."
OUTPUT = "function solve(a, b) { return a + b; } // SYNTHETIC_EXPIRY_OUTPUT"
# Another comparison's case, so that its row holds none of the first run's prompt.
OTHER_CASE = {
    "prompt": "Define solve(a, b) returning a plus b.",
    "inputs": [[1, 2]],
    "expected_answers": [3],
    "evaluator_ref": "development-js-v1",
    "rubric_revision": "1",
}
KEPT = ("record", "state", "canceled", "cleanup", "results")
# A host admitting a run 30 days on holds renewed model profiles.
RENEWED_PROFILE_EXPIRY_MS = 1000 * DAY_MS


def file_bytes(runner):
    return b"".join(
        path.read_bytes() for path in sorted(runner.path.parent.glob(runner.path.name + "*"))
    )


def reopen(runner):
    """A new runner on the same file, with the same clock."""
    opened = DevelopmentRunner(
        runner.path,
        models=runner.models,
        cases=runner.cases,
        container=runner.container,
        credential=runner.credential,
        authorize=runner.authorize,
        base_url=runner.base_url,
        clock=runner.clock,
    )
    if "_runtime" in vars(runner):
        opened._runtime = runner._runtime
    return opened


def start_another(development):
    """Admit another comparison, on its own case, and start it with the same runner."""
    service, runner, request, proposal, authority, _, _ = development
    runner.cases["other-v1"] = copy.deepcopy(OTHER_CASE)
    runner.models = {
        name: replace(model, expires_at_ms=RENEWED_PROFILE_EXPIRY_MS)
        for name, model in runner.models.items()
    }
    other = copy.deepcopy(proposal)
    other["idempotency_key"] = str(uuid4())
    other["proposal"]["task_group"] = "another"
    experiment = other["proposal"]["experiment"]
    experiment.update(
        comparison_experiment_id=str(uuid4()),
        task_id=str(uuid4()),
        context_ref="other-v1",
        context_hash=canonical_digest(OTHER_CASE),
    )
    seed_task(service.storage, request["scope"], experiment["task_id"])
    authority["task_ids"] = [*authority["task_ids"], experiment["task_id"]]
    assert service.handle(other)["status"] == "recorded"
    admit = request | {"comparison_experiment_id": experiment["comparison_experiment_id"]}
    assert service.execute(admit)["record"]["execution_status"] == "accepted"
    started = service.execute(admit | {"action": "advance"})["record"]
    assert started["execution_status"] == "running", started


def use(development, by):
    """Use the runner as a host would: open a new one on the file, or start another run."""
    _, runner, _, _, _, _, _ = development
    if by == "opening":
        reopen(runner)
    else:
        start_another(development)


def finished(development, state="completed"):
    """Finish the run at `state` at the runner; the dispatch and the store's records."""
    service, runner, request, _, _, _, observed = development
    observed["body"]["choices"][0]["message"]["content"] = OUTPUT
    record = finish(development, "completed" if state == "completed" else "incomplete")
    job = worker_job(runner, record)
    assert job["state"] == state and job["cleanup"] and not job["canceled"]
    return record, service.execute(request | {"action": "inspect"})["record"]


@pytest.mark.parametrize("by", ["opening", "start"])
@pytest.mark.parametrize("state", ["completed", "failed"])
def test_a_finished_run_is_cleared_30_days_after_its_deadline(development, state, by):
    _, runner, _, _, _, now, _ = development
    record, _ = finished(development, state)
    before = worker_job(runner, record)
    assert PROMPT in file_bytes(runner)
    if state == "completed":
        assert OUTPUT.encode() in file_bytes(runner)
    now[0] = record["deadline_ms"] + PERIOD_MS
    use(development, by)
    job = worker_job(runner, record)
    assert set(job) == {*KEPT, "observations"}
    assert job == {key: before[key] for key in KEPT} | {"observations": []}
    content = file_bytes(runner)
    assert PROMPT not in content
    assert OUTPUT.encode() not in content


@pytest.mark.parametrize("cleared", [True, False])
def test_observations_of_a_run_past_its_period_are_refused_as_expired(development, cleared):
    _, runner, _, _, _, now, _ = development
    record, completed = finished(development)
    assert runner.retained_observations(completed)["observations"]
    now[0] = record["deadline_ms"] + PERIOD_MS
    if cleared:
        reopen(runner)
    with pytest.raises(ContractError, match="development_observations_expired"):
        runner.retained_observations(completed)
    assert ("experiment" in worker_job(runner, record)) is not cleared


@pytest.mark.parametrize("call", ["start", "run", "poll"])
def test_a_cleared_run_answers_a_replay_as_before(development, call):
    _, runner, _, proposal, _, now, observed = development
    record, _ = finished(development)
    before = runner.poll(record)
    calls = len(observed["requests"])
    now[0] = record["deadline_ms"] + PERIOD_MS
    opened = reopen(runner)
    if call == "start":
        receipt = opened.start(proposal["proposal"]["experiment"], record)
    elif call == "run":
        receipt = opened.run(record)
    else:
        receipt = opened.poll(record)
    assert receipt == before
    assert len(observed["requests"]) == calls


@pytest.mark.parametrize("by", ["opening", "start"])
def test_a_run_inside_its_period_is_kept_whole(development, by):
    _, runner, _, _, _, now, _ = development
    record, completed = finished(development)
    before = worker_job(runner, record)
    now[0] = record["deadline_ms"] + PERIOD_MS - 1
    use(development, by)
    assert worker_job(runner, record) == before
    observations = runner.retained_observations(completed)["observations"]
    assert observations and observations == before["observations"]


@pytest.mark.parametrize("state", ["executing", "canceled"])
def test_an_executing_or_a_canceled_run_is_not_cleared(development, state):
    _, runner, _, _, _, now, _ = development
    if state == "canceled":
        record, _ = finished(development)
        assert runner.cancel(record)["host_status"] == "canceled"
    else:
        record = dispatch(development)
        if state == "executing":
            runner.container.cleanup_fails = True
            runner.run(record)
    before = worker_job(runner, record)
    assert before["state"] == state
    now[0] = record["deadline_ms"] + 400 * DAY_MS
    reopen(runner)
    assert worker_job(runner, record) == before


@pytest.mark.parametrize("by", ["cancel", "deletion"])
def test_a_cleared_run_is_canceled_like_any_other(development, tmp_path, by):
    service, runner, request, _, _, now, _ = development
    record, _ = finished(development)
    now[0] = record["deadline_ms"] + PERIOD_MS
    reopen(runner)
    if by == "cancel":
        assert runner.cancel(record)["host_status"] == "canceled"
    else:
        delete(development, tmp_path)
        result = service.execute(request | {"action": "advance"})
        assert result["record"]["execution_status"] == "canceled"
    assert worker_job(runner, record) == {
        "record": {"dispatch_token": record["dispatch_token"]},
        "state": "canceled",
        "canceled": True,
        "cleanup": True,
        "results": [],
        "observations": [],
    }


def test_the_store_is_unchanged_by_a_clearing(development):
    service, runner, request, _, _, now, _ = development
    record, completed = finished(development)
    inspect = request | {"action": "inspect"}
    before, budget = service.execute(inspect), reserved(development)
    assert before["record"] == completed and completed["receipt"]
    assert budget == record["reserved_microusd"]
    now[0] = record["deadline_ms"] + PERIOD_MS
    reopen(runner)
    assert service.execute(inspect) == before
    assert reserved(development) == budget


def test_a_cleared_run_is_not_written_again(development):
    _, runner, _, _, _, now, _ = development
    record, _ = finished(development)
    now[0] = record["deadline_ms"] + PERIOD_MS
    reopen(runner)
    content = file_bytes(runner)
    reopen(runner)
    assert file_bytes(runner) == content


def test_a_runner_opens_on_a_busy_file(development):
    _, runner, _, _, _, now, _ = development
    record, _ = finished(development)
    before = worker_job(runner, record)
    now[0] = record["deadline_ms"] + PERIOD_MS
    with closing(sqlite3.connect(runner.path, isolation_level=None)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        try:
            reopen(runner)
            assert worker_job(runner, record) == before
        finally:
            holder.execute("ROLLBACK")
    reopen(runner)
    assert "experiment" not in worker_job(runner, record)


@pytest.mark.parametrize("by", ["opening", "start"])
def test_a_run_that_never_ran_is_cleared_30_days_after_its_deadline(development, by):
    _, runner, _, proposal, _, now, observed = development
    record = dispatch(development)
    before = worker_job(runner, record)
    assert before["state"] == "queued"
    assert PROMPT in file_bytes(runner)
    now[0] = record["deadline_ms"] + PERIOD_MS
    if by == "opening":
        reopen(runner)
    else:
        runner.start(proposal["proposal"]["experiment"], record)
    assert worker_job(runner, record) == {
        "record": before["record"],
        "state": "failed",
        "canceled": False,
        "cleanup": True,
        "results": [],
        "observations": [],
    }
    assert PROMPT not in file_bytes(runner)
    assert observed["requests"] == []


@pytest.mark.parametrize("call", ["poll", "start"])
def test_a_cleared_run_that_never_ran_answers_failed(development, call):
    _, runner, _, proposal, _, now, observed = development
    record = dispatch(development)
    now[0] = record["deadline_ms"] + PERIOD_MS
    opened = reopen(runner)
    if call == "poll":
        receipt = opened.poll(record)
    else:
        receipt = opened.start(proposal["proposal"]["experiment"], record)
    assert receipt["host_status"] == "failed"
    assert receipt["cleanup_verified"] is True
    assert receipt["candidates"] == []
    assert observed["requests"] == []


def test_a_late_worker_finds_a_cleared_run_failed(development):
    _, runner, _, _, _, now, observed = development
    record = dispatch(development)
    before = worker_job(runner, record)
    now[0] = record["deadline_ms"] + PERIOD_MS
    opened = reopen(runner)
    assert opened.run(record)["host_status"] == "failed"
    assert worker_job(opened, record) == {
        "record": before["record"],
        "state": "failed",
        "canceled": False,
        "cleanup": True,
        "results": [],
        "observations": [],
    }
    assert observed["requests"] == []


def test_observations_of_a_cleared_run_that_never_ran_are_refused_as_expired(development):
    service, runner, request, _, _, now, _ = development
    record = dispatch(development)
    now[0] = record["deadline_ms"] + PERIOD_MS
    opened = reopen(runner)
    stored = service.execute(request | {"action": "inspect"})["record"]
    with pytest.raises(ContractError, match="development_observations_expired"):
        opened.retained_observations(stored)


@pytest.mark.parametrize("by", ["opening", "start"])
def test_a_run_that_never_ran_is_kept_whole_inside_its_period(development, by):
    _, runner, _, proposal, _, now, _ = development
    record = dispatch(development)
    before = worker_job(runner, record)
    now[0] = record["deadline_ms"] + PERIOD_MS - 1
    if by == "opening":
        reopen(runner)
    else:
        receipt = runner.start(proposal["proposal"]["experiment"], record)
        assert receipt["host_status"] == "running"
    assert worker_job(runner, record) == before


@pytest.mark.parametrize("action", ["advance", "cancel"])
def test_a_host_ends_a_cleared_run_that_never_ran(development, action):
    """The runner marked it `failed` and cleaned up. Its receipt is that of a run that finished
    with no candidate, so an `advance` collects it like one; a `cancel` cancels it."""
    service, runner, request, _, _, now, _ = development
    record = dispatch(development)
    now[0] = record["deadline_ms"] + PERIOD_MS
    service.runner = reopen(runner)
    cleared = worker_job(runner, record)
    result = service.execute(request | {"action": action})
    stored = service.execute(request | {"action": "inspect"})["record"]["execution_status"]
    if action == "advance":
        assert result["reasons"] == ["experiment_deadline_or_clock_invalid"]
        assert stored == "incomplete" and result["record"]["receipt"]["candidates"] == []
        assert worker_job(runner, record) == cleared and "experiment" not in cleared
        return
    assert stored == "canceled"
    assert worker_job(runner, record) == {
        "record": {"dispatch_token": record["dispatch_token"]},
        "state": "canceled",
        "canceled": True,
        "cleanup": True,
        "results": [],
        "observations": [],
    }


def test_a_cleared_run_that_never_ran_is_not_written_again(development):
    _, runner, _, _, _, now, _ = development
    record = dispatch(development)
    now[0] = record["deadline_ms"] + PERIOD_MS
    reopen(runner)
    content = file_bytes(runner)
    reopen(runner)
    assert file_bytes(runner) == content
