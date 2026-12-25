"""A proposal built from saved evidence (EXPERIMENT SL-7b): one stored proposal and one
occurrence row for each local task the evidence names, in one storage transaction."""

import copy
import json
import sqlite3
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.storage import SQLiteStorage
from tests.clock import still_clock

FIXTURES = Path(__file__).parents[1] / "contracts/fixtures"
BUILD_TABLES = (
    "experiment_proposals",
    "experiment_occurrences",
    "experiment_lineage",
    "experiment_requests",
)


def route(app, task):
    payload = json.loads((FIXTURES / "route-application.json").read_text())[0]["payload"]
    payload["request"]["active_guidance"] = []
    payload["request"]["task_id"] = task
    identity = str(uuid4())
    payload["request"]["envelope"].update(request_id=identity, idempotency_key=identity)
    payload["settings_layers"] = [{"source": "request", "values": {"local_analysis_enabled": True}}]
    payload["inventory"]["candidates"][0]["guidance_options"] = []
    try:
        with still_clock():
            decision = app.route(payload)
    finally:
        app.storage.deadline = None
    assert decision["status"] == "ready"
    envelope = payload["request"]["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "route",
    }
    return scope, decision


def analysis(scope, action, context=None):
    return {
        "schema_version": "1",
        "scope": scope,
        "action": action,
        "context": context,
        "objectives": [],
        "minimum_batch": 1,
        "interval_seconds": 60,
        "include_user_wide": False,
        "settings_layers": [{"source": "request", "values": {"local_analysis_enabled": True}}],
    }


@pytest.fixture
def store(tmp_path):
    """Three local tasks saved as one evidence group, and a fourth routed task outside it."""
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    tasks = sorted(str(uuid4()) for _ in range(3))
    for task in tasks:
        scope, decision = route(app, task)
        context = {
            "task_id": task,
            "routing_decision_id": decision["details"]["routing_decision_id"],
            "discovery_ref": None,
            "task_family": "implementation",
            "task_group": "parser",
            "environment_revision": "native-v1",
            "isolation_revision": "temp-v1",
            "evaluator_ref": "checks-v1",
            "rubric_revision": "v1",
            "local_analysis_enabled": True,
            "share_user_wide": False,
        }
        assert app.analyze(analysis(scope, "record", context))["status"] == "recorded"
    assert app.analyze(analysis(scope, "analyze"))["status"] == "updated"
    outsider = str(uuid4())
    route(app, outsider)
    (group,) = app.storage.latest_evidence(scope)[1]["groups"]
    assert sorted(s["task_id"] for s in group["sources"]) == tasks
    assert {s["origin"] for s in group["sources"]} == {"local"}
    return app, scope, group["group_id"], tasks, outsider


def build_request(scope, group_id, task, experiments=True):
    rows = json.loads((FIXTURES / "boundary.json").read_text())
    experiment = copy.deepcopy(
        next(
            r["payload"] for r in rows if r["contract"] == "ComparisonExperiment" and r["accepted"]
        )
    )
    experiment.update(task_id=task, evaluator_ref="checks-v1", rubric_revision="v1")
    return {
        "scope": scope,
        "settings_layers": [
            {
                "source": "request",
                "values": {"local_analysis_enabled": True, "experiment_enabled": experiments},
            }
        ],
        "group_id": group_id,
        "proposal": {
            "experiment": experiment,
            "task_group": "parser",
            "uncertainty_rank": 2,
            "benefit_rank": 3,
            "estimated_cost_microusd": 1,
        },
    }


def rows(app, table):
    with sqlite3.connect(app.storage.path) as connection:
        return connection.execute(f"SELECT * FROM {table}").fetchall()


def user_version(app):
    with sqlite3.connect(app.storage.path) as connection:
        return connection.execute("PRAGMA user_version").fetchone()[0]


def test_builds_one_proposal_with_one_row_for_each_contributor(store):
    app, scope, group_id, tasks, _ = store
    version = user_version(app)
    named = tasks[1]
    result = app.propose_from_evidence(build_request(scope, group_id, named))
    assert result["status"] == "recorded"
    (entry,) = result["experiments"]
    assert entry["occurrence_count"] == 3
    proposal = entry["proposal"]
    assert proposal["experiment"]["task_id"] == named
    assert (proposal["uncertainty_rank"], proposal["benefit_rank"]) == (2, 3)
    assert proposal["estimated_cost_microusd"] == 1
    assert entry["priority_score"] == "9"  # 3 x 2 x 3 / (1 + 1)
    assert sorted(row[2] for row in rows(app, "experiment_occurrences")) == tasks
    assert len(rows(app, "experiment_proposals")) == 1
    assert user_version(app) == version


def test_the_same_request_again_adds_no_proposal_and_no_row(store):
    app, scope, group_id, tasks, _ = store
    request = build_request(scope, group_id, tasks[1])
    assert app.propose_from_evidence(request)["status"] == "recorded"
    again = app.propose_from_evidence(request)
    assert again["status"] == "duplicate"
    (entry,) = again["experiments"]
    assert entry["occurrence_count"] == 3
    assert len(rows(app, "experiment_proposals")) == 1
    assert len(rows(app, "experiment_occurrences")) == 3


def test_a_refusal_at_the_last_contributor_leaves_nothing_of_the_build(store, monkeypatch):
    app, scope, group_id, tasks, _ = store
    original, seen = SQLiteStorage._experiment_source, []

    def refuse_the_third(self, connection, pair, task):
        seen.append(task)
        if len(seen) == 3:
            raise ContractError("experiment_context_deleted_or_opted_out")
        return original(self, connection, pair, task)

    monkeypatch.setattr(SQLiteStorage, "_experiment_source", refuse_the_third)
    with pytest.raises(ContractError, match="^experiment_context_deleted_or_opted_out$"):
        app.propose_from_evidence(build_request(scope, group_id, tasks[1]))
    assert seen == [tasks[1], tasks[0], tasks[2]]
    for table in BUILD_TABLES:
        assert rows(app, table) == []


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("experiments_off", "experiment_settings_disabled"),
        ("not_a_contributor", "evidence_proposal_task_not_contributor"),
        ("task_group_differs", "evidence_proposal_conditions_differ"),
        ("evaluator_differs", "evidence_proposal_conditions_differ"),
        ("rubric_differs", "evidence_proposal_conditions_differ"),
    ],
)
def test_refused_and_nothing_written(store, case, reason):
    app, scope, group_id, tasks, outsider = store
    request = build_request(scope, group_id, tasks[1], experiments=case != "experiments_off")
    proposal = request["proposal"]
    if case == "not_a_contributor":
        request = build_request(scope, group_id, outsider)
    elif case == "task_group_differs":
        proposal["task_group"] = "lexer"
    elif case == "evaluator_differs":
        proposal["experiment"]["evaluator_ref"] = "checks-v2"
    elif case == "rubric_differs":
        proposal["experiment"]["rubric_revision"] = "v2"
    with pytest.raises(ContractError, match=f"^{reason}$"):
        app.propose_from_evidence(request)
    for table in BUILD_TABLES:
        assert rows(app, table) == []


@pytest.mark.parametrize("field", ["uncertainty_rank", "benefit_rank", "estimated_cost_microusd"])
def test_a_rank_or_cost_that_is_not_an_integer_is_refused_and_nothing_written(store, field):
    app, scope, group_id, tasks, _ = store
    request = build_request(scope, group_id, tasks[1])
    request["proposal"][field] = 2.0
    with pytest.raises(ContractError, match="^evidence_proposal_input_required$"):
        app.propose_from_evidence(request)
    for table in BUILD_TABLES:
        assert rows(app, table) == []


def test_an_experiment_request_with_an_invalid_scope_is_still_refused_before_storage_opens(store):
    app, scope, group_id, tasks, _ = store
    request = {
        "schema_version": "1",
        "scope": {**scope, "producer": ""},
        "idempotency_key": str(uuid4()),
        "action": "propose",
        "comparison_experiment_id": None,
        "proposal": build_request(scope, group_id, tasks[1])["proposal"],
    }
    app.storage.deadline = monotonic() - 1
    try:
        with pytest.raises(ContractError, match="^invalid scope$"):
            app.experiment(request)
    finally:
        app.storage.deadline = None
    for table in BUILD_TABLES:
        assert rows(app, table) == []
