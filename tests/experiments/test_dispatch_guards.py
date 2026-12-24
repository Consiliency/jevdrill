"""The checks made last before a run is given to the runner, and a runner that fails.

Each enters through `Experiments` with the stand-in host of `test_execution.py`; nothing is
started. What the runner itself does with a deadline or a second run is not shown here.
"""

import pytest

from jevdrill.experiments import Experiments
from jevdrill.storage import SQLiteStorage
from tests.experiments.test_execution import advance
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
