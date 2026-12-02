"""A request whose settings do not enable analysis is given no stored objective version
(Consiliency/jevdrill#191).

"Not enabled": the request's settings exclude a path or do not enable local analysis. Such
a request gets back, in `objective_history`, its own objectives only, whether it answers
`denied` or, for a record request, `recorded`; the stored versions stay as they were. An
enabled request still gets the stored versions beside its own.

V1 is an objective version stored by an enabled, due `analyze`. V2 differs from V1 in a
requirement description and is the request's own. The store, its keys and its clock are
synthetic, as in `test_learning_limits.py`; no provider is called and nothing is spent.
"""

from uuid import uuid4

import pytest

from jevdrill.contracts import canonical_digest
from tests.application.test_learning_limits import (
    analysis,
    application,
    context_for,
    inputs,
    record,
    route_task,
)
from tests.application.test_learning_limits import (
    synthetic as synthetic,  # noqa: PLC0414 -- pytest fixture
)

# The values of the request layer that leave analysis not enabled.
NOT_ENABLED = {
    "analysis-off": {"local_analysis_enabled": False},
    "excluded-path": {"local_analysis_enabled": True, "excluded_paths": ["private"]},
}


def objective(route, description):
    """The route's objective with one acceptance requirement, described by `description`."""
    return dict(
        route["request"]["optimization_objective"],
        acceptance_requirements=[
            {
                "requirement_id": "synthetic-requirement",
                "description": description,
                "source": "user",
                "evaluator_ref": "checks-v1",
            }
        ],
    )


def stored(app):
    """Every row of the `objective_history` table, as stored."""
    with app.storage._connect() as c:
        return sorted(map(repr, c.execute("SELECT * FROM objective_history")))


def both(*objectives):
    """Objectives in the order a result returns them: by digest."""
    return sorted(objectives, key=canonical_digest)


def with_v1(tmp_path, synthetic):
    """A store holding V1: one recorded routed task, then an enabled, due `analyze`."""
    _, route, scope = inputs()
    app = application(tmp_path / "route.db", scope, synthetic)
    record(app, scope, route_task(app, route, str(uuid4()), str(uuid4())))
    v1 = objective(route, "synthetic requirement, first wording")
    v2 = objective(route, "synthetic requirement, second wording")
    synthetic.now += 1
    assert app.analyze(analysis(scope, objectives=[v1]))["status"] == "updated"
    assert app.storage.objective_versions(scope) == [v1]
    return app, route, scope, v1, v2


def not_enabled(request, values):
    return dict(request, settings_layers=[{"source": "request", "values": values}])


@pytest.mark.parametrize("action", ["analyze", "inspect"])
@pytest.mark.parametrize("values", NOT_ENABLED.values(), ids=NOT_ENABLED.keys())
def test_a_request_that_does_not_enable_analysis_returns_no_stored_objective_version(
    tmp_path, synthetic, values, action
):
    app, _, scope, v1, v2 = with_v1(tmp_path, synthetic)
    before = stored(app)

    synthetic.now += 1
    result = app.analyze(not_enabled(analysis(scope, action, objectives=[v2]), values))
    assert result["status"] == "denied"
    assert result["objective_history"] == [v2]
    assert result["groups"] == []
    assert stored(app) == before

    # The stored version is still there for a request that enables analysis.
    enabled = app.analyze(analysis(scope, "inspect", objectives=[v2]))
    assert enabled["status"] == "inspected"
    assert enabled["objective_history"] == both(v1, v2)


@pytest.mark.parametrize("values", NOT_ENABLED.values(), ids=NOT_ENABLED.keys())
def test_a_record_request_that_does_not_enable_analysis_returns_no_stored_objective_version(
    tmp_path, synthetic, values
):
    app, route, scope, _, v2 = with_v1(tmp_path, synthetic)
    before = stored(app)
    decision = route_task(app, route, str(uuid4()), str(uuid4()))

    synthetic.now += 1
    result = app.analyze(
        not_enabled(analysis(scope, "record", context_for(decision), objectives=[v2]), values)
    )
    assert result["status"] == "recorded"
    assert result["objective_history"] == [v2]
    assert stored(app) == before


def test_an_enabled_record_request_still_returns_stored_objective_versions(tmp_path, synthetic):
    """A guard: it passes before and after the change."""
    app, route, scope, v1, v2 = with_v1(tmp_path, synthetic)
    decision = route_task(app, route, str(uuid4()), str(uuid4()))

    synthetic.now += 1
    result = app.analyze(analysis(scope, "record", context_for(decision), objectives=[v2]))
    assert result["status"] == "recorded"
    assert result["objective_history"] == both(v1, v2)


def test_task_deletion_leaves_the_scope_its_objective_versions(tmp_path, synthetic):
    """Pins a limit as built (Consiliency/jevdrill#191): an objective version is kept for
    the project and workspace and names no task, so deleting the task whose decision
    objective was stored as a version leaves that version in the scope's history."""
    _, route, scope = inputs()
    app = application(tmp_path / "route.db", scope, synthetic)
    v1 = objective(route, "synthetic requirement, copied from the task")
    route["request"]["optimization_objective"] = v1
    # A candidate is routed to only if it satisfies every acceptance requirement.
    for candidate in route["inventory"]["candidates"]:
        candidate["satisfied_requirements"] = ["synthetic-requirement"]
    decision = route_task(app, route, str(uuid4()), str(uuid4()))
    assert decision["status"] == "ready"
    assert decision["details"]["optimization_objective"] == v1
    record(app, scope, decision)
    synthetic.now += 1
    assert app.analyze(analysis(scope, objectives=[v1]))["status"] == "updated"
    assert app.storage.objective_versions(scope) == [v1]

    task = decision["details"]["task_id"]
    assert app.delete_task(scope, task)["status"] == "deleted"
    assert app.storage.is_deleted(scope, task)
    assert app.storage.latest_evidence(scope) is None
    assert app.storage.objective_versions(scope) == [v1]
