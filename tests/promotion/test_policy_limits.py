"""Controls for two EXPERIMENT plan rows: the release holdout, and policies made stale by deletion and the new revision after one.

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


def fresh(service, request):
    """A new revision of the policy: revision "two", each case a new task and a new related group.
    The same task group, objective, candidate order, calibration and dataset revision."""
    two = copy.deepcopy(request)
    two["policy_revision"] = two["definition"]["policy_revision"] = "two"
    for case in two["definition"]["cases"]:
        case["task_id"] = str(uuid4())
        seed_task(service.storage, request["scope"], case["task_id"])
        case["related_group"] += "-fresh"
    return two


def made_stale(setup):
    """Revision "one" evaluated, active and ordered, then made stale by deleting its first task."""
    service, request, _, _, _ = setup
    assert evaluate(setup)["status"] == "recorded"
    assert action(service, request, "promote")["record"]["policy_status"] == "active"
    assert ordering(service, request)["status"] == "ready"
    service.storage.delete_task(request["scope"], request["definition"]["cases"][0]["task_id"])
    stale = action(service, request, "inspect")["record"]
    assert stale["policy_status"] == "stale"
    assert stale["reasons"] == ["supporting_data_deleted"]
    assert stale["evaluation"] is None
    assert ordering(service, request)["status"] == "blocked"
    return stale


def denied(result, reason):
    assert result["status"] == "denied"
    assert result["reasons"] == [reason]
    return result


def test_a_new_revision_is_registered_evaluated_and_activated_after_a_policy_went_stale(setup):
    service, request, _, evidence, now = setup
    stale = made_stale(setup)
    two = fresh(service, request)
    registered = service.handle(two)
    assert registered["status"] == "recorded"
    assert registered["record"]["policy_status"] == "registered"
    now[0] += timedelta(seconds=1)
    evaluated = action(service, two, "evaluate")
    assert evaluated["status"] == "recorded"
    assert evaluated["record"]["policy_status"] == "evaluated"
    assert evaluated["record"]["reasons"] == []
    assert evidence.calls == 2
    promoted = action(service, two, "promote")["record"]
    assert promoted["policy_status"] == "active"
    assert promoted["previous_policy_revision"] is None
    assert promoted["authorization"] is not None
    selected = ordering(service, two)
    assert selected["status"] == "ready" and selected["policy_revision"] == "two"
    assert action(service, request, "inspect")["record"] == stale
    cases = action(service, two, "inspect")["record"]["definition"]["cases"]
    assert request["definition"]["cases"][0]["task_id"] not in {c["task_id"] for c in cases}
    used = {c["related_group"] for c in request["definition"]["cases"]}
    assert not used & {c["related_group"] for c in cases}


def names_the_deleted_task(setup, two):
    service, request, _, evidence, _ = setup
    two["definition"]["cases"][0]["task_id"] = request["definition"]["cases"][0]["task_id"]
    assert denied(service.handle(two), "policy_task_deleted")["record"] is None
    assert action(service, two, "inspect")["status"] == "not_found"
    assert evidence.calls == 1


def held_out_data_already_exposed(setup, two):
    service, request, _, evidence, now = setup
    for case, spent in zip(two["definition"]["cases"], request["definition"]["cases"], strict=True):
        case["related_group"] = spent["related_group"]
    assert service.handle(two)["status"] == "recorded"
    now[0] += timedelta(seconds=1)
    refused = denied(action(service, two, "evaluate"), "policy_holdout_already_exposed")
    assert refused["record"]["policy_status"] == "registered"
    assert action(service, two, "inspect")["record"]["policy_status"] == "registered"
    assert evidence.calls == 1
    denied(action(service, two, "promote"), "policy_evidence_not_eligible")


def not_evaluated(setup, two):
    service, _, _, evidence, _ = setup
    assert service.handle(two)["status"] == "recorded"
    denied(action(service, two, "promote"), "policy_evidence_not_eligible")
    assert evidence.calls == 1


def revision_not_authorized(setup, two):
    service, _, authority, evidence, now = setup
    authority["allowed_policy_revisions"] = ["one"]
    assert service.handle(two)["status"] == "recorded"
    now[0] += timedelta(seconds=1)
    assert action(service, two, "evaluate")["status"] == "recorded"
    assert evidence.calls == 2
    refused = denied(action(service, two, "promote"), "policy_promotion_scope_mismatch")
    assert refused["record"]["policy_status"] == "evaluated"
    assert refused["record"]["authorization"] is None


# The ways a new revision is refused the stale policy's place.
NEW_REVISIONS = {
    case.__name__: case
    for case in (
        names_the_deleted_task,
        held_out_data_already_exposed,
        not_evaluated,
        revision_not_authorized,
    )
}


@pytest.mark.parametrize("case", NEW_REVISIONS)
def test_a_new_revision_does_not_take_a_stale_policys_place(setup, case):
    service, request, _, _, _ = setup
    stale = made_stale(setup)
    two = fresh(service, request)
    NEW_REVISIONS[case](setup, two)
    assert ordering(service, two)["status"] == "blocked"
    assert action(service, request, "inspect")["record"] == stale
