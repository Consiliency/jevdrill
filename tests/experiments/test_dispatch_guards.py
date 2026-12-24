"""The checks made last before a run is given to the runner, and a runner that fails.

Each enters through `Experiments` with the stand-in host of `test_execution.py`; nothing is
started. What the runner itself does with a deadline or a second run is not shown here.
"""

import copy
from uuid import uuid4

import pytest

from jevdrill.experiments import Experiments
from jevdrill.storage import SQLiteStorage
from tests.experiments.test_execution import advance, stored_status
from tests.experiments.test_execution import setup as setup  # noqa: PLC0414

DURATION_MS = 120_000


def second_caller(service):
    """Another process on the same store, with the same authority, runner and clock."""
    return Experiments(
        SQLiteStorage(service.storage.path),
        service.authority,
        service.runner,
        service.clock,
        service.settings,
    )


def stored(service, request):
    return service.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )


# --- The clock is read again after the lookups (#48).


@pytest.mark.parametrize("elapsed", [DURATION_MS, -1], ids=["deadline", "clock_went_back"])
@pytest.mark.parametrize("lookup", ["authority", "readiness"])
def test_a_run_is_not_started_when_its_deadline_comes_during_a_lookup(setup, lookup, elapsed):
    service, request, authority, host, now, _ = setup
    service.execute(request)
    prepare = host.prepare

    def slow_authority(_):
        now[0] = 1_000_000 + elapsed
        return authority

    def slow_prepare(experiment, deadline_ms):
        now[0] = 1_000_000 + elapsed
        return prepare(experiment, deadline_ms)

    if lookup == "authority":
        service.authority = slow_authority
    else:
        host.prepare = slow_prepare
    result = advance(service, request)
    assert result["reasons"] == ["experiment_deadline_or_clock_invalid"]
    assert result["record"]["execution_status"] == "canceled"
    assert result["record"]["observed_at_ms"] == 1_000_000 + max(elapsed, 0)
    assert (host.starts, host.cancels) == (0, 1)


def test_a_dispatch_is_not_authorized_when_its_deadline_comes_during_the_lookup(setup):
    service, request, authority, _, now, _ = setup
    service.execute(request)
    record = advance(service, request)["record"]
    assert service.authorize_dispatch(request["scope"], record)

    def slow_authority(_):
        now[0] = record["deadline_ms"]
        return authority

    service.authority = slow_authority
    assert not service.authorize_dispatch(request["scope"], record)


def test_a_poll_begun_before_the_deadline_still_reads_the_run(setup):
    """Only a start is held back: a run that finished in time is not lost to a slow lookup."""
    service, request, authority, host, now, _ = setup
    service.execute(request)
    record = advance(service, request)["record"]

    def slow_authority(_):
        now[0] = record["deadline_ms"]
        return authority

    service.authority = slow_authority
    result = advance(service, request)
    assert (result["status"], result["record"]["execution_status"]) == ("recorded", "running")
    assert host.cancels == 0


# --- The runner's present concurrency is held against what it may be running (#49).


def admitted_pair(setup, harness="fixture"):
    """Two admitted runs of one runner that says it takes two at once. The second may be of
    another harness."""
    service, request, authority, host, _, proposal = setup
    authority["limits"]["max_concurrency"] = 2
    authority["allowed_harnesses"] = ["fixture", harness]
    host.readiness_change = {"max_concurrency": 2}
    requests = []
    for label, name in (("first", "fixture"), ("second", harness)):
        value = copy.deepcopy(proposal)
        value["idempotency_key"] = str(uuid4())
        experiment = value["proposal"]["experiment"]
        experiment.update(comparison_experiment_id=str(uuid4()), context_ref=label)
        experiment["limits"]["max_concurrency"] = 2
        for plan in experiment["candidate_plans"]:
            plan["harness_id"] = name
        service.handle(value)
        requests.append(
            request | {"comparison_experiment_id": experiment["comparison_experiment_id"]}
        )
        host.readiness_change["harness_id"] = name
        assert service.execute(requests[-1])["status"] == "recorded"
    return requests


@pytest.mark.parametrize("held_by", ["running", "cancel_pending"])
def test_a_run_is_not_started_over_the_runners_present_concurrency(setup, held_by):
    service, _, _, host, _, _ = setup
    first, second = admitted_pair(setup)
    assert advance(service, first)["record"]["execution_status"] == "running"
    if held_by == "cancel_pending":
        host.cleaned = False
        service.execute(first | {"action": "cancel"})
        host.cleaned = True
    assert stored_status(service, first) == held_by
    host.readiness_change["max_concurrency"] = 1
    host.cancels = 0
    result = advance(service, second)
    assert result["status"] == "denied"
    assert result["reasons"] == ["experiment_concurrency_exhausted"]
    assert result["record"]["execution_status"] == "canceled"
    assert (host.starts, host.cancels) == (1, 1)
    assert stored_status(service, first) == held_by


def test_a_run_that_another_caller_starts_during_readiness_is_counted(setup):
    service, _, _, host, _, _ = setup
    first, second = admitted_pair(setup)
    host.readiness_change["max_concurrency"] = 1
    prepare = host.prepare

    def prepare_while_the_first_starts(experiment, deadline_ms):
        host.prepare = prepare
        assert advance(second_caller(service), first)["record"]["execution_status"] == "running"
        return prepare(experiment, deadline_ms)

    host.prepare = prepare_while_the_first_starts
    assert advance(service, second)["reasons"] == ["experiment_concurrency_exhausted"]
    assert host.starts == 1


@pytest.mark.parametrize("room", ["none_running", "unchanged", "another_harness"])
def test_a_run_within_the_runners_present_concurrency_is_started(setup, room):
    """A run that only waits takes no place, and a runner is not charged with another's runs."""
    service, _, _, host, _, _ = setup
    first, second = admitted_pair(setup, "other" if room == "another_harness" else "fixture")
    if room != "none_running":
        host.readiness_change["harness_id"] = "fixture"
        advance(service, first)
        host.receipt = None
    if room != "unchanged":
        host.readiness_change["max_concurrency"] = 1
    if room == "another_harness":
        host.readiness_change["harness_id"] = "other"
    result = advance(service, second)
    assert (result["reasons"], result["record"]["execution_status"]) == ([], "running")


def test_a_start_whose_record_another_call_changed_is_not_made(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    prepare = host.prepare

    def prepare_while_it_is_canceled(experiment, deadline_ms):
        host.prepare = prepare
        second_caller(service).execute(request | {"action": "cancel"})
        return prepare(experiment, deadline_ms)

    host.prepare = prepare_while_it_is_canceled
    result = advance(service, request)
    assert result["reasons"] == ["experiment_concurrent_update"]
    assert result["record"]["execution_status"] == "canceled"
    assert host.starts == 0
