"""The checks made last before a run is given to the runner, and a runner that fails.

Each enters through `Experiments` with the stand-in host of `test_execution.py`; nothing is
started. What the runner itself does with a deadline or a second run is not shown here.
"""

import copy
import json
import sqlite3
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError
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


def test_an_opt_out_during_readiness_stops_the_start(setup):
    """Written after the first check of the context and before the start (#240)."""
    service, request, _, host, _, _ = setup
    task = service.execute(request)["record"]["task_id"]
    prepare = host.prepare

    def prepare_while_the_task_opts_out(experiment, deadline_ms):
        answer = prepare(experiment, deadline_ms)
        SQLiteStorage(service.storage.path).restrict_learning(request["scope"], task, False)
        return answer

    host.prepare = prepare_while_the_task_opts_out
    result = advance(service, request)
    assert (result["status"], result["reasons"]) == ("denied", ["experiment_context_changed"])
    assert result["record"]["execution_status"] == "canceled"
    assert (host.starts, host.cancels) == (0, 1)


# --- `absent` from a runner that has not taken the start in yet (#294).


def test_a_second_advance_during_the_start_does_not_cancel_the_run(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    overtaking = []
    host.on_start = lambda: overtaking.append(advance(second_caller(service), request))
    first = advance(service, request)
    assert overtaking[0]["record"]["receipt"]["host_status"] == "absent"
    assert overtaking[0]["record"]["execution_status"] == "running"
    # The second call stored its receipt, so the first one's is not stored; the next poll has it.
    assert first["reasons"] == ["experiment_concurrent_update"]
    following = advance(service, request)
    assert (following["status"], following["reasons"]) == ("recorded", [])
    assert following["record"]["execution_status"] == "running"
    assert following["record"]["receipt"]["host_status"] == "running"
    assert (host.starts, host.cancels) == (1, 0)


def test_a_run_that_the_runner_has_shown_and_then_lost_is_canceled_at_once(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    assert advance(service, request)["record"]["receipt"]["host_status"] == "running"
    host.receipt = None
    assert advance(service, request)["record"]["execution_status"] == "cancel_pending"
    assert advance(service, request)["record"]["execution_status"] == "canceled"
    assert host.starts == 1


# --- A runner that fails is a refusal (#218).

LOCKED = sqlite3.OperationalError("database is locked")


def test_a_storage_error_in_the_runner_at_admission_is_a_refusal(setup):
    service, request, _, host, _, _ = setup
    host.refusals["prepare"] = LOCKED
    result = service.execute(request)
    assert (result["status"], result["reasons"]) == ("denied", ["experiment_host_unavailable"])
    assert stored(service, request) is None


@pytest.mark.parametrize(
    "method,left",
    [
        ("prepare", "canceled"),
        ("start", "running"),
        ("poll", "running"),
        ("cancel", "cancel_pending"),
    ],
)
def test_a_storage_error_in_the_runner_reads_as_an_unavailable_host(setup, method, left):
    service, request, _, host, _, _ = setup
    service.execute(request)
    if method in {"poll", "cancel"}:
        advance(service, request)
    host.refusals[method] = LOCKED
    result = service.execute(request | {"action": "cancel" if method == "cancel" else "advance"})
    assert (result["status"], result["reasons"]) == ("denied", ["experiment_host_unavailable"])
    assert result["record"]["execution_status"] == stored_status(service, request) == left


def test_a_storage_error_in_the_cancel_after_a_refused_start_is_tried_again(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    host.refusals.update(start=ContractError("development_worker_busy"), cancel=LOCKED)
    result = advance(service, request)
    assert result["reasons"] == ["development_worker_busy"]
    assert result["record"]["execution_status"] == "cancel_pending"
    del host.refusals["cancel"]
    assert advance(service, request)["record"]["execution_status"] == "canceled"


def test_a_storage_error_of_the_store_itself_is_not_the_runners(setup, monkeypatch):
    service, request, _, _, _, _ = setup
    service.execute(request)
    advance(service, request)

    def fails(*args):
        raise LOCKED

    monkeypatch.setattr(service.storage, "update_experiment_execution", fails)
    with pytest.raises(sqlite3.OperationalError):
        advance(service, request)


@pytest.mark.parametrize("step", ["admission", "first_advance"])
@pytest.mark.parametrize(
    "text",
    [
        "token sk-fixture was refused",
        "ExperimentReadiness: schema violation (type) token sk-fixture",
        "a" * 65,
    ],
)
def test_text_of_prepare_that_is_no_reason_is_not_returned(setup, step, text):
    service, request, _, host, _, _ = setup
    if step == "first_advance":
        service.execute(request)
    host.refusals["prepare"] = ContractError(text)
    result = service.execute(
        request | {"action": "advance" if step == "first_advance" else "admit"}
    )
    assert (result["status"], result["reasons"]) == ("denied", ["experiment_runner_text_refused"])
    assert text not in json.dumps(result)
    if step == "admission":
        assert stored(service, request) is None
    else:
        assert result["record"]["execution_status"] == "canceled"


@pytest.mark.parametrize(
    "text",
    [
        "development_runtime_unavailable",
        "container cleanup unverified; stop experiments",
        "container output collection did not stop",
        "experiment deadline expired",
        "ExperimentReadiness: schema violation (additionalProperties)",
        "integer exceeds portable exact range",
        "invalid Unicode scalar",
    ],
)
def test_a_reason_of_prepare_that_the_product_states_is_returned(setup, text):
    service, request, _, host, _, _ = setup
    host.refusals["prepare"] = ContractError(text)
    assert service.execute(request)["reasons"] == [text]


def test_a_refused_start_is_canceled_though_another_call_wrote_the_record(setup):
    service, request, _, host, now, _ = setup
    service.execute(request)
    busy = ContractError("development_worker_busy")
    host.refusals.update(start=busy, poll=busy)

    def poll_from_another_call():
        now[0] += 1
        assert advance(second_caller(service), request)["reasons"] == ["development_worker_busy"]

    host.on_start = poll_from_another_call
    result = advance(service, request)
    assert result["reasons"] == ["development_worker_busy"]
    assert result["record"]["execution_status"] == stored_status(service, request) == "canceled"
    assert result["record"]["observed_at_ms"] == now[0]
    assert (host.starts, host.cancels) == (1, 1)


def test_a_refused_start_of_a_run_that_another_call_finished_leaves_it(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    host.refusals["start"] = ContractError("development_worker_busy")
    host.on_start = lambda: second_caller(service).execute(request | {"action": "cancel"})
    result = advance(service, request)
    assert result["reasons"] == ["experiment_concurrent_update"]
    assert result["record"]["execution_status"] == "canceled"
    assert host.cancels == 1
