"""Discovery over a small catalog asks about its resources only (Consiliency/jevdrill#347)."""

import importlib.util
from pathlib import Path

import pytest

from jevdrill.application import Application
from jevdrill.discovery import replay_trace
from jevdrill.storage import SQLiteStorage

ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location(
    "small_catalog_checks", ROOT / "scripts/verify_discovery_calibration.py"
)
checks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checks)
PROTOCOL = checks.read_protocol(ROOT)


@pytest.mark.parametrize("case", PROTOCOL["cases"], ids=lambda case: case["id"])
def test_the_public_tasks_finish_when_answers_are_slow(tmp_path, still_clock, case):
    # 285 ms for an answer, as in the one real run, and 90 ms for what the program adds.
    class Slow(checks.ScriptedObserver):
        def observe_option(self, task, offered, question_digest, option_id, deadline):
            answer = super().observe_option(task, offered, question_digest, option_id, deadline)
            still_clock.now += 0.375
            if still_clock.now > deadline:  # like the adapter, it gives up and has no answer
                still_clock.now = deadline
                answer["judgments"] = {}
            return answer

    observer = Slow(case["acceptable_guidance"][0])
    storage = SQLiteStorage(tmp_path / "route.db")
    inputs, _ = checks.inputs(ROOT, PROTOCOL, case)
    result = Application(storage, discovery_judgments=observer).discover(inputs)
    details = result["details"]
    assert details["termination_reason"] == "complete" and not details["uncertainty"]
    assert sorted(row["resource_id"] for row in details["guidance_refs"]) == sorted(
        case["acceptable_guidance"][0]
    )
    assert observer.calls == len(PROTOCOL["resources"]) == 4
    envelope = inputs["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }
    recorded = storage.load_discovery(scope, details["discovery_id"])
    assert replay_trace(recorded["trace"]) == result
