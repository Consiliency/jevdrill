import copy
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from jevdrill.experiments import Experiments
from jevdrill.settings import resolve_settings
from tests.analysis.test_observations import case
from tests.experiments.test_execution import setup as setup  # noqa: PLC0414


@pytest.mark.parametrize("field", ["producer", "operation", "project_id", "workspace_id"])
def test_all_grant_scope_fields_bind_admission(setup, field):
    service, request, authority, host, _, _ = setup
    authority["scope"] = dict(
        authority["scope"], **{field: "report" if field == "operation" else str(uuid4())}
    )
    assert service.execute(request)["reasons"] == ["experiment_authority_scope_mismatch"]
    assert host.starts == 0


def test_resolved_settings_disable_even_an_enabled_grant(setup):
    service, request, _, host, _, _ = setup
    service.settings = lambda _: resolve_settings(
        [("user", {"experiment_enabled": False}), ("request", {"experiment_enabled": True})]
    )
    assert service.execute(request)["reasons"] == ["experiment_settings_disabled"]
    assert host.starts == 0


def test_settings_opt_out_after_admission_prevents_dispatch(setup):
    service, request, _, host, _, _ = setup
    reservation = service.execute(request)["record"]["reserved_microusd"]
    service.settings = lambda _: resolve_settings([])
    result = service.execute(request | {"action": "advance"})
    assert result["record"]["execution_status"] == "canceled"
    assert result["record"]["reserved_microusd"] == reservation
    assert host.starts == 0


def test_unregistered_task_cannot_populate_proposal_content_or_recurrence(setup):
    service, request, _authority, host, _, proposal = setup
    changed = copy.deepcopy(proposal)
    task, identity = str(uuid4()), str(uuid4())
    changed["proposal"]["experiment"].update(
        task_id=task, comparison_experiment_id=identity, context_hash="unregistered"
    )
    changed["idempotency_key"] = str(uuid4())
    from jevdrill.contracts import ContractError

    with pytest.raises(ContractError):
        service.handle(changed)
    assert service.storage.experiment_proposal(request["scope"], identity) is None
    assert host.starts == 0


def test_changed_authoritative_source_invalidates_context(setup):
    service, request, _, host, _, proposal = setup
    service.execute(request)
    from tests.experiments.test_execution import seed_task

    seed_task(service.storage, request["scope"], proposal["proposal"]["experiment"]["task_id"])
    assert service.execute(request | {"action": "advance"})["reasons"] == [
        "experiment_context_changed"
    ]
    assert host.starts == 0


def test_opted_out_equivalent_recurrence_cannot_increase_priority(setup):
    service, request, _, host, _, proposal = setup
    identity = request["comparison_experiment_id"]
    task = proposal["proposal"]["experiment"]["task_id"]
    service.storage.restrict_learning(proposal["scope"], task, False)
    changed = copy.deepcopy(proposal)
    changed["idempotency_key"] = str(uuid4())
    changed["proposal"]["experiment"]["comparison_experiment_id"] = str(uuid4())
    from jevdrill.contracts import ContractError

    with pytest.raises(ContractError):
        service.handle(changed)
    inspected = service.handle(
        proposal | {"action": "inspect", "proposal": None, "idempotency_key": str(uuid4())}
    )
    assert inspected["experiments"] == []
    result = service.execute(request)
    assert result["status"] == "not_found"
    assert result["reasons"] == []
    assert service.storage.experiment_execution(request["scope"], identity) is None
    assert host.starts == 0


def equal_proposal(service, proposal):
    """Another seeded task's request for the equal experiment under a new id, and that task."""
    from tests.experiments.test_execution import seed_task

    changed = copy.deepcopy(proposal)
    experiment = changed["proposal"]["experiment"]
    task = str(uuid4())
    seed_task(service.storage, changed["scope"], task)
    changed["idempotency_key"] = str(uuid4())
    experiment.update(task_id=task, comparison_experiment_id=str(uuid4()))
    for plan in experiment["candidate_plans"]:
        for guidance in plan["required_guidance"] + plan["optional_guidance"]:
            guidance["task_id"] = task
    return changed, task


def propose_equal(service, proposal):
    """Another seeded task proposes the equal experiment under a new id; returns that task."""
    changed, task = equal_proposal(service, proposal)
    assert service.handle(changed)["status"] == "duplicate"
    return task


def occurrence_rows(service, identity):
    with sqlite3.connect(service.storage.path) as connection:
        return connection.execute(
            "SELECT count(*) FROM experiment_occurrences WHERE identity=?", (identity,)
        ).fetchone()[0]


def test_task_opting_out_after_it_was_counted_leaves_the_count_and_the_score(setup):
    service, request, _, _, _, proposal = setup
    scope, identity = proposal["scope"], request["comparison_experiment_id"]
    service.storage.restrict_learning(scope, proposal["proposal"]["experiment"]["task_id"], True)
    other = propose_equal(service, proposal)
    inspect = proposal | {"action": "inspect", "proposal": None}
    listed = service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"]
    assert [(row["occurrence_count"], row["priority_score"]) for row in listed] == [(2, "6")]
    service.storage.restrict_learning(scope, other, False)
    listed = service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"]
    assert [(row["occurrence_count"], row["priority_score"]) for row in listed] == [(1, "3")]
    with sqlite3.connect(service.storage.path) as connection:
        rows = connection.execute(
            "SELECT count(*) FROM experiment_occurrences WHERE identity=?", (identity,)
        ).fetchone()
    assert rows == (2,)
    assert service.execute(request)["status"] == "recorded"


def test_first_proposer_opting_out_takes_the_proposal_off_the_list(setup):
    service, request, _, host, _, proposal = setup
    scope, identity = proposal["scope"], request["comparison_experiment_id"]
    propose_equal(service, proposal)
    service.storage.restrict_learning(scope, proposal["proposal"]["experiment"]["task_id"], False)
    listed = service.handle(
        proposal | {"action": "inspect", "proposal": None, "idempotency_key": str(uuid4())}
    )["experiments"]
    assert listed == []
    assert occurrence_rows(service, identity) == 0
    result = service.execute(request)
    assert result["status"] == "not_found"
    assert result["reasons"] == []
    assert service.storage.experiment_execution(scope, identity) is None
    assert host.starts == 0


def test_equal_proposal_is_recorded_afresh_when_the_first_proposer_opted_out(setup):
    service, request, _, _, _, proposal = setup
    scope, identity = proposal["scope"], request["comparison_experiment_id"]
    propose_equal(service, proposal)
    service.storage.restrict_learning(scope, proposal["proposal"]["experiment"]["task_id"], False)
    changed, task = equal_proposal(service, proposal)
    result = service.handle(changed)
    assert result["status"] == "recorded"
    (entry,) = result["experiments"]
    renewed = changed["proposal"]["experiment"]["comparison_experiment_id"]
    assert entry["proposal"]["experiment"]["comparison_experiment_id"] == renewed
    assert entry["proposal"]["experiment"]["task_id"] == task
    assert entry["occurrence_count"] == 1
    assert occurrence_rows(service, identity) == 0


def test_withdrawn_proposal_does_not_return_through_an_equal_proposal(setup):
    service, request, _, _, _, proposal = setup
    scope, identity = proposal["scope"], request["comparison_experiment_id"]
    other = propose_equal(service, proposal)
    for task in (proposal["proposal"]["experiment"]["task_id"], other):
        service.storage.restrict_learning(scope, task, False)
    inspect = proposal | {"action": "inspect", "proposal": None}
    assert service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"] == []
    changed, task = equal_proposal(service, proposal)
    assert service.handle(changed)["status"] == "recorded"
    listed = service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"]
    renewed = changed["proposal"]["experiment"]["comparison_experiment_id"]
    assert [
        (row["proposal"]["experiment"]["comparison_experiment_id"], row["occurrence_count"])
        for row in listed
    ] == [(renewed, 1)]
    assert listed[0]["proposal"]["experiment"]["task_id"] == task
    assert identity not in {
        row["proposal"]["experiment"]["comparison_experiment_id"] for row in listed
    }


def test_opt_out_lowers_a_proposal_in_the_order(setup):
    service, _, _, _, _, proposal = setup
    earlier = proposal["proposal"]["experiment"]["comparison_experiment_id"]
    later = "f" + earlier[1:]  # Sorts last, so a tie on priority lists it second.
    different = copy.deepcopy(proposal)
    different["idempotency_key"] = str(uuid4())
    # A distinct context keeps the two from being one proposal; it has no rank.
    different["proposal"]["experiment"].update(
        comparison_experiment_id=later, context_ref="another-context"
    )
    assert service.handle(different)["status"] == "recorded"
    other = propose_equal(service, different)
    inspect = proposal | {"action": "inspect", "proposal": None}
    listed = service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"]
    assert [
        (row["proposal"]["experiment"]["comparison_experiment_id"], row["occurrence_count"])
        for row in listed
    ] == [(later, 2), (earlier, 1)]
    service.storage.restrict_learning(proposal["scope"], other, False)
    listed = service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"]
    assert [
        (row["proposal"]["experiment"]["comparison_experiment_id"], row["occurrence_count"])
        for row in listed
    ] == [(earlier, 1), (later, 1)]


def test_proposal_leaves_the_list_when_every_counted_task_opted_out(setup):
    service, _, _, _, _, proposal = setup
    scope = proposal["scope"]
    other = propose_equal(service, proposal)
    inspect = proposal | {"action": "inspect", "proposal": None}
    listed = service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"]
    assert [row["occurrence_count"] for row in listed] == [2]
    for task in (proposal["proposal"]["experiment"]["task_id"], other):
        service.storage.restrict_learning(scope, task, False)
    assert service.handle(inspect | {"idempotency_key": str(uuid4())})["experiments"] == []


def test_cross_producer_objective_delete_denies_existing_proposal(tmp_path, discovery_inputs):
    app, scope, context, _ = case(tmp_path, discovery_inputs)
    from tests.experiments.test_execution import Host, enabled_settings

    rows = json.loads((Path(__file__).parents[1] / "contracts/fixtures/boundary.json").read_text())
    experiment = copy.deepcopy(
        next(
            row["payload"]
            for row in rows
            if row["contract"] == "ComparisonExperiment" and row["accepted"]
        )
    )
    experiment["task_id"] = context["task_id"]
    payload = {
        "schema_version": "1",
        "scope": scope,
        "idempotency_key": str(uuid4()),
        "action": "propose",
        "comparison_experiment_id": None,
        "proposal": {
            "experiment": experiment,
            "task_group": "fixture",
            "uncertainty_rank": 1,
            "benefit_rank": 1,
            "estimated_cost_microusd": None,
        },
    }
    service = Experiments(app.storage, settings=enabled_settings, runner=Host())
    service.handle(payload)
    identity = payload["proposal"]["experiment"]["comparison_experiment_id"]
    assert app.storage.experiment_context_current(scope, identity)
    app.storage.delete_discovery(
        dict(scope, operation="discover", producer="other"),
        context["discovery_ref"]["work_objective_id"],
    )
    assert not app.storage.experiment_context_current(scope, identity)
    assert app.storage.load_replay(scope, context["routing_decision_id"]) is not None
