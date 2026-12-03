import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from jevdrill.evaluation import evaluate_host_artifact

ROOT = Path(__file__).parents[2]


def test_protocol_families_and_reference_artifacts_are_independent():
    protocol = json.loads(
        (
            Path(__file__).parents[2] / "research/evaluation/discovery-calibration/protocol.json"
        ).read_text()
    )
    assert set(protocol["calibration"]) == {"implementation", "review", "documentation"}
    for case in protocol["cases"]:
        assert all(
            evaluate_host_artifact(
                case["task_family"], case["expected"], case["reference_artifact"]
            ).values()
        )
        assert not all(
            evaluate_host_artifact(
                case["task_family"], case["expected"], case["unacceptable_artifact"]
            ).values()
        )
    assert (
        protocol["exposed"]
        and not protocol["holdouts_opened"]
        and not protocol["promotion_eligible"]
    )


@pytest.mark.parametrize(
    "state",
    [
        "pending",
        "values_set",
        "invalid",
        "no_families",
        "family_missing",
        "settings_not_a_mapping",
    ],
)
def test_the_wrapper_reports_calibration_from_the_protocol(tmp_path, monkeypatch, state):
    # The wrapper imports the study script by its module name; load both from their files.
    def load(name):
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    checks = load("verify_discovery_calibration")
    wrapper = load("verify_calibration_benchmark")
    protocol = copy.deepcopy(checks.read_protocol())
    if state != "pending":
        settings = {
            "quality_floor": 0.8,
            "maximum_quality_loss": 0.1,
            "practical_equivalence": 0.1,
            "minimum_pairs": 4,
            "confidence": 0.95,
            "revision": "synthetic",
            "frozen_at": "2026-10-01T00:00:00Z",
        }
        protocol["calibration"] = {
            family: copy.deepcopy(settings) for family in protocol["calibration"]
        }
        if state == "invalid":
            protocol["calibration"]["review"]["quality_floor"] = 2
        elif state == "no_families":
            protocol["calibration"] = {}
        elif state == "family_missing":
            del protocol["calibration"]["review"]
        elif state == "settings_not_a_mapping":
            protocol["calibration"]["review"] = None
    report = {"status": "passed", "protocol_digest": "synthetic", "controls": {}}
    monkeypatch.setattr(wrapper, "offline", lambda: report)
    monkeypatch.setattr(wrapper, "read_protocol", lambda: copy.deepcopy(protocol))
    monkeypatch.setattr(wrapper, "ROOT", tmp_path)
    assert wrapper.main() == 0
    written = json.loads((tmp_path / "evidence/EXPERIMENT/calibration-offline.json").read_text())
    assert (
        written["empirical_calibration"]
        == {
            "pending": "pending_Q12_Q13",
            "values_set": "values_set",
            "invalid": "invalid",
            "no_families": "invalid",
            "family_missing": "invalid",
            "settings_not_a_mapping": "invalid",
        }[state]
    )
