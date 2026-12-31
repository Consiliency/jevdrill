"""A run that finished is collected once when a pause or its deadline would cancel it.

A pause is the setting `experiment_enabled` turned off. The runner is a stand-in, except in the
cases that take the `development` fixture, whose provider is a listener on 127.0.0.1. No request
leaves the computer.
"""

import copy
import sqlite3
import subprocess
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError
from jevdrill.experiments import Experiments
from tests.experiments.test_development import (
    development as development,  # noqa: PLC0414 -- pytest fixture
)
from tests.experiments.test_development import (
    dispatch,
)
from tests.experiments.test_development import (
    provider as provider,  # noqa: PLC0414 -- pytest fixture
)
from tests.experiments.test_execution import advance, enabled_settings, seed_task
from tests.experiments.test_execution import (
    setup as setup,  # noqa: PLC0414 -- pytest fixture
)

REASONS = {
    "pause": "experiment_settings_disabled",
    "deadline": "experiment_deadline_or_clock_invalid",
}


def paused(scope):
    return enabled_settings(scope) | {"experiment_enabled": False}


class Run:
    """One started run, its stand-in runner and the order in which that runner is asked."""

    def __init__(self, setup):
        self.service, self.request, self.authority, self.host, self.now, proposal = setup
        self.proposal = proposal
        self.experiment = proposal["proposal"]["experiment"]
        self.asked = []
        self.during_poll = lambda: None
        poll, cancel = self.host.poll, self.host.cancel

        def asked_poll(record):
            self.asked.append(("poll", record["execution_status"]))
            self.during_poll()
            return poll(record)

        def asked_cancel(record):
            self.asked.append(("cancel", record["execution_status"]))
            return cancel(record)

        self.host.poll, self.host.cancel = asked_poll, asked_cancel

    def start(self):
        self.service.execute(self.request)
        assert advance(self.service, self.request)["record"]["execution_status"] == "running"

    def finish(self, status="completed", count=None, verified=True):
        plans = self.experiment["candidate_plans"][:count]
        self.host.receipt.update(
            host_status=status,
            cleanup_verified=verified,
            candidates=[
                {
                    "execution_plan_id": plan["execution_plan_id"],
                    "status": "completed",
                    "measurements": [],
                    "acceptance_checks": {"correct": True},
                    "evaluator_ref": self.experiment["evaluator_ref"],
                    "rubric_revision": self.experiment["rubric_revision"],
                }
                for plan in plans
            ],
        )
        return copy.deepcopy(self.host.receipt)

    def stop_by(self, trigger):
        if trigger == "pause":
            self.service.settings = paused
        else:
            self.now[0] = self.job()["record"]["deadline_ms"]

    def job(self):
        return self.service.storage.experiment_execution(
            self.request["scope"], self.request["comparison_experiment_id"]
        )

    def steps(self):
        return [step for step, _ in self.asked]


@pytest.fixture
def run(setup):
    return Run(setup)


def outcome(result):
    return result["status"], result["reasons"], result["record"]["execution_status"]


@pytest.mark.parametrize("trigger", REASONS)
@pytest.mark.parametrize(
    ("status", "count", "stored"), [("completed", None, "completed"), ("failed", 1, "incomplete")]
)
def test_a_finished_run_is_collected_and_not_canceled(run, trigger, status, count, stored):
    run.start()
    receipt = run.finish(status, count)
    assert receipt["candidates"]
    run.stop_by(trigger)
    result = advance(run.service, run.request)
    assert outcome(result) == ("denied", [REASONS[trigger]], stored)
    assert result["record"]["receipt"] == receipt
    # The runner sees the record of an ordinary poll.
    assert run.asked == [("poll", "running")]
    assert run.host.starts == 1
    following = advance(run.service, run.request)
    assert outcome(following) == ("recorded", [], stored)
    assert following["record"] == result["record"] == run.job()["record"]
    assert run.steps() == ["poll"]


@pytest.mark.parametrize("trigger", REASONS)
@pytest.mark.parametrize("answer", ["running", "absent", "unverified"])
def test_a_run_that_has_not_finished_is_canceled_as_before(run, trigger, answer):
    run.start()
    if answer == "unverified":
        run.finish(verified=False)
    else:
        run.host.receipt["host_status"] = answer
    run.stop_by(trigger)
    result = advance(run.service, run.request)
    assert outcome(result) == ("denied", [REASONS[trigger]], "canceled")
    assert result["record"]["receipt"]["host_status"] == "canceled"
    assert run.steps() == ["poll", "cancel"]


@pytest.mark.parametrize(
    "failure",
    [
        ContractError("runner_busy"),
        OSError("no answer"),
        sqlite3.OperationalError("busy"),
        subprocess.TimeoutExpired("docker", 1),
        "invalid",
    ],
    ids=["refusal", "no_answer", "store", "other", "invalid"],
)
def test_a_poll_that_fails_still_ends_in_the_cancel(run, failure):
    run.start()
    run.finish()
    if failure == "invalid":
        run.host.receipt["experiment_digest"] = "a" * 64
    else:
        run.host.refusals["poll"] = failure
    run.stop_by("pause")
    assert outcome(advance(run.service, run.request)) == (
        "denied",
        [REASONS["pause"]],
        "canceled",
    )
    assert run.steps() == ["poll", "cancel"]


@pytest.mark.parametrize("ending", ["cancel_fails", "killed"])
def test_a_run_is_collected_at_most_once(run, ending):
    """The run is `cancel_pending` in the store before the poll, so no later call polls it."""
    run.start()
    run.finish()
    if ending == "killed":
        run.host.refusals["poll"] = KeyboardInterrupt()
    else:
        run.host.refusals.update(poll=OSError("no answer"), cancel=OSError("no answer"))
    run.stop_by("pause")
    if ending == "killed":
        with pytest.raises(KeyboardInterrupt):
            advance(run.service, run.request)
    else:
        result = advance(run.service, run.request)
        assert outcome(result) == ("denied", ["experiment_host_unavailable"], "cancel_pending")
    assert run.job()["record"]["execution_status"] == "cancel_pending"
    run.host.refusals.clear()
    run.service.settings = enabled_settings  # Not even once the pause is over.
    assert outcome(advance(run.service, run.request)) == ("recorded", [], "canceled")
    assert run.steps().count("poll") == 1


@pytest.mark.parametrize("trigger", REASONS)
def test_an_accepted_run_has_nothing_to_collect(run, trigger):
    run.service.execute(run.request)
    run.stop_by(trigger)
    assert outcome(advance(run.service, run.request))[1:] == ([REASONS[trigger]], "canceled")
    assert run.steps() == ["cancel"] and run.host.starts == 0


def test_a_clock_that_went_back_collects_nothing(run):
    run.start()
    run.finish()
    run.now[0] -= 1
    assert outcome(advance(run.service, run.request))[1:] == ([REASONS["deadline"]], "canceled")
    assert run.steps() == ["cancel"]


def test_the_users_cancel_collects_nothing(run):
    run.start()
    run.finish()
    run.stop_by("pause")
    result = run.service.execute(run.request | {"action": "cancel"})
    assert outcome(result) == ("recorded", [], "canceled")
    assert run.steps() == ["cancel"]


def withdraw(run, change):
    if change == "withdrawn":
        run.service.authority = None
    elif change == "disabled":
        run.authority["enabled"] = False
    elif change == "changed":
        run.authority["total_spend_microusd"] -= 1
    elif change == "expired":
        run.authority["expires_at"] = "1970-01-01T00:00:01Z"
    elif change == "context":
        seed_task(run.service.storage, run.request["scope"], run.experiment["task_id"])
    elif change == "opt_out":
        opt_out(run)
    else:
        run.service.authority = lambda _: 1 / 0


def opt_out(run):
    run.service.storage.restrict_learning(run.request["scope"], run.experiment["task_id"], False)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("withdrawn", "experiment_authority_unavailable"),
        ("disabled", "experiment_disabled"),
        ("changed", "experiment_authority_changed"),
        ("expired", "experiment_authority_expired"),
        ("context", "experiment_context_changed"),
        ("opt_out", "experiment_context_changed"),
    ],
)
@pytest.mark.parametrize("trigger", [None, *REASONS])
def test_another_failed_check_collects_nothing(run, trigger, change, reason):
    """Alone, or hidden behind the pause's or the deadline's reason."""
    run.start()
    run.finish()
    if trigger:
        run.stop_by(trigger)
    withdraw(run, change)
    result = advance(run.service, run.request)
    assert outcome(result)[::2] == ("denied", "canceled")
    if trigger is None:
        assert result["reasons"] == [reason]
    assert run.steps() == ["cancel"]


def test_an_authority_that_fails_after_the_deadline_does_not_stop_the_cancel(run):
    run.start()
    run.finish()
    run.stop_by("deadline")
    withdraw(run, "broken")
    assert outcome(advance(run.service, run.request))[1:] == ([REASONS["deadline"]], "canceled")
    assert run.steps() == ["cancel"]


@pytest.mark.parametrize("trigger", REASONS)
def test_a_deletion_during_the_collection_wins(run, trigger):
    run.start()
    run.finish()
    run.stop_by(trigger)
    run.during_poll = lambda: run.service.storage.delete_task(
        run.request["scope"], run.experiment["task_id"]
    )
    result = advance(run.service, run.request)
    assert outcome(result) == ("denied", ["experiment_concurrent_update"], "cancel_pending")
    job = run.job()
    assert job["experiment"] is None and job["record"]["receipt"] is None and not job["receipts"]
    assert run.steps() == ["poll", "cancel"]
    assert outcome(advance(run.service, run.request)) == ("recorded", [], "canceled")
    assert run.steps() == ["poll", "cancel", "cancel"]


@pytest.mark.parametrize("trigger", REASONS)
@pytest.mark.parametrize("by", ["opt_out", "queue_cancel"])
def test_an_opt_out_or_a_cancel_during_the_collection_wins(run, trigger, by):
    """Neither changes the stored run, so the comparison of the run's row alone misses both."""
    run.start()
    run.finish()
    run.stop_by(trigger)
    stored = []

    def during():
        before = run.job()
        if by == "opt_out":
            opt_out(run)
        else:
            run.service.handle(
                run.proposal
                | {
                    "idempotency_key": str(uuid4()),
                    "action": "cancel",
                    "proposal": None,
                    "comparison_experiment_id": run.request["comparison_experiment_id"],
                }
            )
        stored.append(run.job() == before)

    run.during_poll = during
    result = advance(run.service, run.request)
    assert stored == [True]
    assert outcome(result) == ("denied", [REASONS[trigger]], "canceled")
    assert result["record"]["receipt"]["candidates"] == []
    assert run.steps() == ["poll", "cancel"]


def test_the_cancel_of_another_process_during_the_collection_wins(run):
    """A process with no runner marks the run and asks nobody."""
    run.start()
    run.finish()
    run.stop_by("pause")
    other = Experiments(run.service.storage, clock=lambda: run.now[0] + 1)
    run.during_poll = lambda: other.execute(run.request | {"action": "cancel"})
    result = advance(run.service, run.request)
    assert outcome(result) == ("denied", ["experiment_concurrent_update"], "cancel_pending")
    assert result["record"]["receipt"]["host_status"] == "running"
    assert run.steps() == ["poll", "cancel"]


@pytest.mark.parametrize("trigger", REASONS)
def test_the_development_runners_finished_run_is_collected(development, trigger):
    service, runner, request, _, _, now, observed = development
    record = dispatch(development)
    receipt = runner.run(record)
    assert receipt["host_status"] == "completed" and receipt["candidates"]
    calls = len(observed["requests"])
    if trigger == "pause":
        service.settings = paused
    else:
        now[0] = record["deadline_ms"]
    result = service.execute(request | {"action": "advance"})
    assert outcome(result) == ("denied", [REASONS[trigger]], "completed")
    assert result["record"]["receipt"] == receipt
    assert runner.retained_observations(result["record"])["observations"]
    assert len(observed["requests"]) == calls
