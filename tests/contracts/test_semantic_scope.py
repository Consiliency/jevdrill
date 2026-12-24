"""Where the semantic rules apply, checked the same way in the Python and Node consumers."""

import copy
import json
import subprocess
from pathlib import Path

import pytest

from jevdrill.contracts import ContractError, parse_contract

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/contracts/fixtures"
# Each object is schema-valid text or boolean data that has the key names of one rule.
RULE_NAMED_TEXT = {
    "request-operation": {"envelope": "yes"},
    "capabilities": {"code": "capability_mismatch", "effective": "x"},
    "guidance": {"optional_guidance": "x"},
    "measurement": {"counting_semantics": "subset"},
    "learning-consent": {"share_user_wide": "yes"},
    "learning-action": {"minimum_batch": "1"},
    "experiment": {"experiment_state": "accepted"},
    "event-correction": {"event_id": "same", "supersedes_event_id": "same"},
    "linked-route": {"schema_version": "2", "route_inputs": "x"},
    "discovery-guidance": {"guidance_refs": "ab"},
}


def payload(file, contract):
    rows = json.loads((FIXTURES / file).read_text(encoding="utf-8"))
    return copy.deepcopy(
        next(r["payload"] for r in rows if r["contract"] == contract and r["accepted"])
    )


def check_both(tmp_path, contract, value, accepted):
    row = {"id": "case", "contract": contract, "payload": value, "accepted": accepted}
    (tmp_path / "case.json").write_text(json.dumps([row]), encoding="utf-8")
    result = subprocess.run(
        ["node", "scripts/contract_consumer.mjs", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert [r["accepted"] for r in json.loads(result.stdout)] == [accepted]
    if accepted:
        assert parse_contract(contract, value).payload() == value
    else:
        with pytest.raises(ContractError):
            parse_contract(contract, value)


@pytest.mark.parametrize("name", RULE_NAMED_TEXT)
def test_free_form_text_keys_do_not_trigger_a_rule(tmp_path, name):
    value = payload("discovery.json", "DiscoveryInputs")
    value["envelope"]["extensions"] = RULE_NAMED_TEXT[name]
    check_both(tmp_path, "DiscoveryInputs", value, True)


def test_free_form_judgment_keys_do_not_trigger_a_rule(tmp_path):
    value = payload("route-inputs.json", "JudgmentRecord")
    value["judgments"] = {"envelope": True, "share_user_wide": True, "minimum_batch": False}
    check_both(tmp_path, "JudgmentRecord", value, True)


def test_a_rule_still_applies_beside_a_free_form_map(tmp_path):
    value = payload("route-inputs.json", "JudgmentRecord")
    value["judgments"] = {"envelope": True}
    value["measurements"] = [payload("boundary.json", "Measurement")]
    check_both(tmp_path, "JudgmentRecord", value, True)
    value["measurements"][0].update(counting_semantics="subset", parent_metric_id=None)
    check_both(tmp_path, "JudgmentRecord", value, False)


@pytest.mark.parametrize("nonportable", [2**53, "\ud800"], ids=["integer", "surrogate"])
def test_free_form_values_stay_portable(tmp_path, nonportable):
    value = payload("discovery.json", "DiscoveryInputs")
    value["envelope"]["extensions"] = {"envelope": nonportable}
    check_both(tmp_path, "DiscoveryInputs", value, False)


def recovery_discovery(status, count):
    result = payload("discovery-links.json", "DiscoveryResult")
    details = result["details"]
    refs = details["guidance_refs"][:1]
    assert len(refs) == 1
    return {
        "scope": payload("route-inputs.json", "InspectRequest")["scope"],
        "discovery_ref": {
            key: details[key] for key in ("discovery_id", "work_objective_id", "trace_digest")
        },
        "status": status,
        "revisions": details["revisions"],
        "guidance_refs": refs * count,
        "domains": ["software"],
    }


@pytest.mark.parametrize("bundled", [False, True], ids=["alone", "in_a_bundle"])
@pytest.mark.parametrize(
    ("status", "count", "accepted"),
    [
        ("selected_guidance", 1, True),
        ("selected_guidance", 0, False),
        ("no_optional_guidance", 0, True),
        ("no_optional_guidance", 1, False),
    ],
)
def test_a_recovered_discovery_has_guidance_exactly_when_its_status_says_so(
    tmp_path, status, count, accepted, bundled
):
    contract, value = "RecoveryDiscovery", recovery_discovery(status, count)
    if bundled:
        contract = "RecoveryBundle"
        value = {
            "schema_version": "1",
            "scope": "synthetic",
            "tasks": {},
            "objectives": {value["discovery_ref"]["work_objective_id"]: False},
            "learning_policy": {},
            "decisions": [],
            "events": [],
            "contexts": [],
            "discoveries": [value],
            "artifacts": [],
        }
    check_both(tmp_path, contract, value, accepted)


def test_a_receipts_acceptance_checks_may_have_any_names(tmp_path):
    result = {
        "execution_plan_id": "11111111-1111-4111-8111-111111111111",
        "status": "completed",
        "measurements": [],
        "acceptance_checks": {"envelope": True, "guidance_refs": True, "share_user_wide": True},
        "evaluator_ref": "evaluator",
        "rubric_revision": "1",
    }
    value = {
        "schema_version": "1",
        "dispatch_token": "22222222-2222-4222-8222-222222222222",
        "experiment_digest": "0" * 64,
        "host_status": "completed",
        "cleanup_verified": True,
        "candidates": [result],
        "preferred_plan_id": None,
        "preference_reason": None,
    }
    check_both(tmp_path, "ExperimentHostReceipt", value, True)
