"""Limits that reach a slice are refused as whole floats before anything is stored (#208)."""

import copy
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from jevdrill.application import Application
from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.maintenance import Maintenance
from jevdrill.storage import SQLiteStorage

DISCOVERY_REFUSAL = "^discovery width and candidate limits must be integers$"
ROUTE_REFUSAL = "^route judgment and catalog limits must be integers$"
MAINTENANCE_REFUSAL = "^maintenance max_items must be an integer$"


def rows(storage):
    """The row count of every table in the store."""
    with closing(sqlite3.connect(storage.path)) as connection:
        tables = [
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        return {
            table: connection.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }


def route_inputs():
    return json.loads(
        (Path(__file__).parents[1] / "contracts/fixtures/route-application.json").read_text()
    )[0]["payload"]


def judged():
    value = route_inputs()
    value["judgment_policy"] = {
        "enabled": True,
        "cloud_allowed": True,
        "max_calls": 2,
        "max_candidates": 2,
        "max_input_tokens": 30000,
        "max_output_tokens": 10,
        "spending_ceiling": None,
        "rates": None,
        "model_revision": "jev-latest",
        "function_revision": "JudgeCandidate-v2",
        "token_counter_revision": "utf8-bytes-upper-bound-v1",
    }
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    return value


def catalogued():
    value = route_inputs()
    text = "Synthetic required instruction."
    digest = hashlib.sha256(text.encode()).hexdigest()
    resource = {
        "resource_id": "resource",
        "revision": "v1",
        "content_hash": digest,
        "rights": "synthetic-owned",
        "admission": "explicitly_enabled",
        "source_occurrences": ["synthetic"],
        "aliases": [],
        "domain": "test",
        "specialty": "test",
        "task_family": "test",
        "facets": [],
        "benchmark_protocol": None,
        "benchmark_split": None,
        "benchmark_effort": None,
        "instructions": text,
        "conflicts": [],
    }
    value["catalog"] = {
        "schema_version": "1",
        "revision": "fixture",
        "resources": [resource, resource | {"resource_id": "other", "domain": "other"}],
    }
    value["catalog_query"] = {
        "domain": "test",
        "specialty": "test",
        "task_family": "test",
        "facets": [],
        "max_branches": 1,
    }
    value["request"]["active_guidance"] = [
        {
            "resource_id": "resource",
            "revision": "v1",
            "content_hash": digest,
            "role": "required",
            "admission": "explicitly_enabled",
            "authority": "synthetic",
            "task_id": value["request"]["task_id"],
            "token_count": None,
        }
    ]
    return value


class Judge:
    def judge(self, task, candidates, deadline):
        return {
            "schema_version": "1",
            "function_revision": "JudgeCandidate-v2",
            "model_revision": "jev-latest",
            "candidate_digest": canonical_digest(list(candidates)),
            "judgments": {row["candidate_id"]: True for row in candidates},
            "measurements": [],
        }


def maintenance_scope():
    return {
        "project_id": str(uuid4()),
        "workspace_id": str(uuid4()),
        "producer": "fixture",
        "operation": "route",
    }


def maintenance_request(scope, action, max_items, path=None):
    return {
        "schema_version": "1",
        "scope": scope,
        "action": action,
        "interactive_busy": False,
        "max_items": max_items,
        "archive_retention_days": 365,
        "request_path": None if path is None else str(path),
    }


@pytest.mark.parametrize(
    "section,field,value",
    [
        ("limits", "active_branch_width", 2.0),
        ("limits", "max_candidates", 1.0),
        ("judgment_policy", "max_candidates", 1.0),
    ],
    ids=[
        "limits.active_branch_width",
        "limits.max_candidates",
        "judgment_policy.max_candidates",
    ],
)
def test_a_discovery_limit_that_reaches_a_slice_is_refused_as_a_float_and_nothing_is_stored(
    tmp_path, discovery_inputs, discovery_observer, section, field, value
):
    discovery_inputs["limits"]["active_branch_width"] = 2
    corrected = copy.deepcopy(discovery_inputs)
    corrected[section][field] = int(value)
    expected = Application(
        SQLiteStorage(tmp_path / "fresh.db"), discovery_judgments=discovery_observer
    ).discover(copy.deepcopy(corrected))["status"]
    refused = copy.deepcopy(discovery_inputs)
    refused[section][field] = value
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    before = rows(app.storage)
    with pytest.raises(ContractError, match=DISCOVERY_REFUSAL):
        app.discover(refused)
    assert rows(app.storage) == before
    status = app.discover(corrected)["status"]
    assert status == expected
    assert status != "discovery_failed"


@pytest.mark.parametrize("field", ["max_calls", "max_rounds", "max_input_tokens"])
def test_a_discovery_limit_that_is_only_compared_is_not_refused_by_this_change(
    tmp_path, discovery_inputs, discovery_observer, field
):
    expected = Application(
        SQLiteStorage(tmp_path / "integer.db"), discovery_judgments=discovery_observer
    ).discover(copy.deepcopy(discovery_inputs))["status"]
    value = copy.deepcopy(discovery_inputs)
    value["limits"][field] = float(value["limits"][field])
    app = Application(SQLiteStorage(tmp_path / "float.db"), discovery_judgments=discovery_observer)
    assert app.discover(value)["status"] == expected


@pytest.mark.parametrize(
    "build,section,field",
    [
        (judged, "judgment_policy", "max_candidates"),
        (judged, "judgment_policy", "max_calls"),
        (catalogued, "catalog_query", "max_branches"),
    ],
    ids=[
        "judgment_policy.max_candidates",
        "judgment_policy.max_calls",
        "catalog_query.max_branches",
    ],
)
def test_a_route_limit_that_reaches_a_slice_is_refused_as_a_float_and_nothing_is_stored(
    tmp_path, build, section, field
):
    corrected = build()
    corrected[section][field] = 1
    expected = Application(SQLiteStorage(tmp_path / "fresh.db"), judgments=Judge()).route(
        copy.deepcopy(corrected)
    )["status"]
    refused = copy.deepcopy(corrected)
    refused[section][field] = 1.0
    app = Application(SQLiteStorage(tmp_path / "route.db"), judgments=Judge())
    before = rows(app.storage)
    with pytest.raises(ContractError, match=ROUTE_REFUSAL):
        app.route(refused)
    assert rows(app.storage) == before
    assert app.route(corrected)["status"] == expected


@pytest.mark.parametrize("entry", ["application", "maintenance"])
def test_a_maintenance_run_with_max_items_as_a_float_is_refused_and_nothing_is_stored(
    tmp_path, entry
):
    storage = SQLiteStorage(tmp_path / "jev.db")
    run = Application(storage).maintain if entry == "application" else Maintenance(storage).run
    scope = maintenance_scope()
    before = rows(storage)
    with pytest.raises(ContractError, match=MAINTENANCE_REFUSAL):
        run(maintenance_request(scope, "run", 2.0))
    assert rows(storage) == before
    assert before["maintenance_control"] == 0
    assert run(maintenance_request(scope, "run", 2))["status"] == "completed"


@pytest.mark.parametrize(
    "action,status",
    [
        ("pause", "paused"),
        ("resume", "completed"),
        ("cancel", "canceled"),
        ("schedule", "schedule_proposed"),
    ],
)
def test_a_maintenance_action_that_does_not_use_max_items_is_answered_as_before(
    tmp_path, action, status
):
    storage = SQLiteStorage(tmp_path / "jev.db")
    scope = maintenance_scope()
    path = (tmp_path / "maintenance.json").resolve()
    path.write_text(json.dumps(maintenance_request(scope, "run", 2, path)), encoding="utf-8")
    request = maintenance_request(scope, action, 2.0, path if action == "schedule" else None)
    assert Application(storage).maintain(request)["status"] == status
