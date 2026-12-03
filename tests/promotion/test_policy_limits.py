"""Controls for two EXPERIMENT plan rows: the release holdout, and policies made stale by deletion.

Each case enters through `PolicyLifecycle` and `SQLiteStorage` with the lifecycle fixture's
synthetic definition and stand-in evaluator, and tests `main` as it is. Nothing leaves the runner.
"""

import copy
from datetime import timedelta
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError
from tests.experiments.test_execution import seed_task
from tests.promotion.test_lifecycle import action, evaluate, ordering
from tests.promotion.test_lifecycle import setup as setup  # noqa: PLC0414 -- pytest fixture

# The two ways a task's data leaves the policies that use it.
EVENTS = {
    "deleted": lambda storage, scope, task: storage.delete_task(scope, task),
    "opted_out": lambda storage, scope, task: storage.restrict_learning(scope, task, False),
}


def test_a_release_holdout_case_is_not_registered_or_graded(setup):
    service, request, _, evidence, _ = setup
    held = copy.deepcopy(request)
    held["definition"]["cases"][0]["split"] = "release_holdout"
    with pytest.raises(ContractError, match=r"^PolicyRequest: schema violation \(anyOf\)$"):
        service.handle(held)
    assert evidence.calls == 0
    assert action(service, request, "inspect")["status"] == "not_found"


def test_an_evaluators_release_holdout_case_is_not_assessed(setup):
    service, request, _, evidence, _ = setup
    evidence.change = lambda e: e["cases"][0].update(split="release_holdout")
    result = evaluate(setup)
    assert result["status"] == "denied"
    assert result["reasons"] == ["policy_exposure_binding_mismatch"]
    record = action(service, request, "inspect")["record"]
    assert record["policy_status"] == "exposed"
    assert record["evaluation"] is None and record["assessment"] is None
    assert action(service, request, "promote")["status"] == "denied"


@pytest.mark.parametrize("event", EVENTS)
def test_an_unrelated_active_policy_stays_active_and_ordered(setup, event):
    service, request, authority, _, now = setup
    scope = request["scope"]
    other = copy.deepcopy(request)
    other["policy_revision"] = other["definition"]["policy_revision"] = "two"
    other["definition"]["task_group"] = "another-group"
    # Its own related groups and its own tasks: nothing of the first policy is shared.
    for case in other["definition"]["cases"]:
        case["related_group"] += "-another"
        case["task_id"] = str(uuid4())
        seed_task(service.storage, scope, case["task_id"])
    authority["allowed_task_groups"] = [
        request["definition"]["task_group"],
        other["definition"]["task_group"],
    ]
    assert evaluate(setup)["status"] == "recorded"
    assert action(service, request, "promote")["record"]["policy_status"] == "active"
    assert service.handle(other)["status"] == "recorded"
    now[0] += timedelta(seconds=1)
    assert action(service, other, "evaluate")["status"] == "recorded"
    assert action(service, other, "promote")["record"]["policy_status"] == "active"
    unaffected = action(service, other, "inspect")["record"]
    EVENTS[event](service.storage, scope, request["definition"]["cases"][0]["task_id"])
    assert action(service, request, "inspect")["record"]["policy_status"] == "stale"
    after = action(service, other, "inspect")["record"]
    assert after == unaffected
    assert after["policy_status"] == "active"
    selected = ordering(service, other)
    assert selected["status"] == "ready" and selected["policy_revision"] == "two"
