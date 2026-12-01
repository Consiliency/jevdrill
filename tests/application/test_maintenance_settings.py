"""A completed `Application.maintain` run reads no observation and saves no analysis
(Consiliency/jevdrill#192).

A maintenance request carries no settings, so evidence is updated only by an `analyze`
request, under that request's settings. The store, its keys and its clock are synthetic,
as in `test_learning_limits.py`; no provider is called and nothing is spent.
"""

from uuid import uuid4

import pytest

from tests.application.test_learning_limits import (
    analysis,
    application,
    inputs,
    maintenance,
    record,
    report_outcome,
    route_task,
)
from tests.application.test_learning_limits import (
    synthetic as synthetic,  # noqa: PLC0414 -- pytest fixture
)

# What saving evidence writes: the evidence, its objectives, its dependencies and the clock.
TABLES = ("learning_evidence", "objective_history", "learning_dependencies", "analysis_clock")
# The values of the request layer that refuses analysis before the run; `None`: no refusal.
REFUSALS = {
    "never-refused": None,
    "analysis-off": {"local_analysis_enabled": False},
    "excluded-path": {"local_analysis_enabled": True, "excluded_paths": ["private"]},
}


def saved(app):
    """Every row of every table that saving evidence writes, as stored."""
    with app.storage._connect() as c:
        return {t: sorted(map(repr, c.execute(f"SELECT * FROM {t}"))) for t in TABLES}


@pytest.mark.parametrize("refusal", REFUSALS.values(), ids=REFUSALS.keys())
def test_completed_maintenance_saves_no_analysis(tmp_path, synthetic, monkeypatch, refusal):
    """Whether the store was never refused, or `analyze` answered `denied` with analysis
    off or with a path excluded.

    Five tasks are recorded with analysis on and have reported outcomes, as many as the
    follow-up's batch count, and nothing is saved, so an analysis that could read and save
    would be due.
    """
    _, route, scope = inputs()
    app = application(tmp_path / "route.db", scope, synthetic)
    for number in range(5):
        decision = route_task(app, route, str(uuid4()), str(uuid4()))
        record(app, scope, decision)
        report_outcome(app, route, decision, succeeded=number % 2 == 0)
    if refusal is not None:
        refused = dict(
            analysis(scope, objectives=[route["request"]["optimization_objective"]]),
            settings_layers=[{"source": "request", "values": refusal}],
        )
        assert app.analyze(refused)["status"] == "denied"
    assert app.storage.latest_evidence(scope) is None
    before = saved(app)

    # Every read of the observations from here on.
    reads = []
    read = app.storage.learning_observations
    monkeypatch.setattr(
        app.storage, "learning_observations", lambda *a, **k: reads.append(a) or read(*a, **k)
    )
    synthetic.now += 1
    assert app.maintain(maintenance(scope))["status"] == "completed"
    assert app.storage.latest_evidence(scope) is None
    assert saved(app) == before
    assert reads == []

    # The store could be analysed all along: a request whose settings enable it saves.
    synthetic.now += 1
    allowed = app.analyze(analysis(scope, objectives=[route["request"]["optimization_objective"]]))
    assert allowed["status"] == "updated"
    assert app.storage.latest_evidence(scope) is not None
    assert reads
