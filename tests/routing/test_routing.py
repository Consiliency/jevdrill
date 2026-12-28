import copy
import itertools
import json
from decimal import Decimal
from pathlib import Path

from jevdrill.costing import AttemptCost
from jevdrill.routing import candidate_fingerprint, fixed_exclusion_reasons, select_plan

ROOT = Path(__file__).resolve().parents[2]


def request():
    rows = json.loads((ROOT / "tests/contracts/fixtures/boundary.json").read_text(encoding="utf-8"))
    value = copy.deepcopy(next(row["payload"] for row in rows if row["id"] == "RouteRequest-0"))
    value["optimization_objective"]["metric_id"] = "raw_token_cost"
    return value


def candidate():
    rows = json.loads((ROOT / "tests/contracts/fixtures/route-inputs.json").read_text())
    return copy.deepcopy(rows[0]["payload"]["candidates"][0]) | {
        "candidate_id": "candidate",
        "available": True,
        "effective_capabilities": ["text"],
    }


def test_unknown_cost_cannot_satisfy_hard_cap():
    known = candidate() | {
        "execution_token_limits": {"input_tokens": 10, "output_tokens": 10},
        "rates": candidate()["rates"] | {"input_rate": "0.1", "output_rate": "0.1"},
    }
    # A known estimate must not stand in for an unknown bound.
    estimate = AttemptCost(Decimal(0), None, None, "USD", "rates")
    excluded = [{"candidate_id": "candidate", "reasons": ["cost_cap"]}]

    def route(amount, row):
        payload = request()
        payload["hard_constraints"]["spending_ceiling"] = {"amount": amount, "currency": "USD"}
        return select_plan(payload, [row], estimate)

    assert route("2", known)["status"] == "ready"
    for amount, row in (
        ("1.99", known),
        ("2", known | {"rates": None}),
        ("2", known | {"execution_token_limits": None}),
    ):
        result = route(amount, row)
        assert result["status"] == "no_compatible_plan"
        assert result["details"]["exclusions"] == excluded


def test_stable_model_id_breaks_ties():
    payload = request()
    second = candidate() | {"candidate_id": "second", "model_id": "model-z"}
    result = select_plan(
        payload, [second, candidate()], AttemptCost(Decimal(0), None, None, "USD", "rates")
    )
    assert result["execution_plan"]["model_id"] == "model-a"


def test_costs_quality_time_and_boolean_default_are_permutation_invariant():
    payload = request()
    rows = [
        candidate()
        | {"candidate_id": "expensive", "cost": AttemptCost(Decimal(3), None, None, "USD", "r")},
        candidate()
        | {
            "candidate_id": "cheap",
            "model_id": "z",
            "cost": AttemptCost(Decimal(1), None, None, "USD", "r"),
        },
        candidate()
        | {
            "candidate_id": "bad",
            "quality_sufficient": False,
            "cost": AttemptCost(Decimal(0), None, None, "USD", "r"),
        },
        candidate()
        | {
            "candidate_id": "slow",
            "completion_time_limit_ms": 1,
            "cost": AttemptCost(Decimal(0), None, None, "USD", "r"),
        },
    ]
    for permutation in itertools.permutations(rows):
        result = select_plan(payload, permutation)
        assert result["execution_plan"]["model_id"] == "z"
        assert result["details"]["cost_estimate"]["raw_token_cost"]["amount"] == "1"
    rows[0]["cost"] = rows[1]["cost"]
    rows[1]["default"] = True
    assert select_plan(payload, rows)["execution_plan"]["model_id"] == "z"


def test_foreign_currency_cannot_prove_a_hard_cap():
    payload = request()
    payload["hard_constraints"]["spending_ceiling"] = {"amount": "1", "currency": "EUR"}
    assert (
        select_plan(payload, [candidate()], AttemptCost(Decimal(0), None, None, "USD", "r"))[
            "status"
        ]
        == "no_compatible_plan"
    )


def test_policy_ordering_cannot_override_eligibility_and_pins_model_revision():
    payload = request()
    ordinary = candidate() | {"cost": AttemptCost(Decimal(1), None, None, "USD", "r")}
    preferred = candidate() | {
        "candidate_id": "preferred",
        "model_id": "preferred",
        "cost": AttemptCost(Decimal(2), None, None, "USD", "r"),
    }
    policy = {
        "policy_revision": "learned",
        "evidence_digest": "proof",
        "candidate_order": [
            {
                "candidate_id": row["candidate_id"],
                "candidate_fingerprint": candidate_fingerprint(row),
            }
            for row in (preferred, ordinary)
        ],
    }
    selected = select_plan(payload, [ordinary, preferred], policy=policy)
    assert selected["execution_plan"]["model_id"] == "preferred"
    assert selected["details"]["versions"]["policy_revision"] == "learned"
    assert "proof" in selected["details"]["evidence_refs"]
    for change in (
        {"quality_sufficient": False},
        {"available": False},
        {"completion_time_limit_ms": 0},
    ):
        selected = select_plan(payload, [ordinary, preferred | change], policy=policy)
        assert selected["execution_plan"]["model_id"] == "model-a"
    preferred["resolved_model_revision"] = "changed"
    assert (
        select_plan(payload, [ordinary, preferred], policy=policy)["error_code"]
        == "policy_candidate_changed"
    )


def test_fixed_exclusions_do_not_depend_on_judged_quality():
    payload = request()
    estimate = AttemptCost(Decimal(0), None, None, "USD", "r")
    for changes, fixed in (({}, []), ({"available": False}, ["unavailable"])):
        for quality in (None, False, True):
            row = candidate() | changes | {"quality_sufficient": quality}
            assert fixed_exclusion_reasons(payload, row, estimate) == fixed
            reasons = fixed + ([] if quality else ["quality_unknown_or_insufficient"])
            exclusions = select_plan(payload, [row], estimate)["details"]["exclusions"]
            assert [item["reasons"] for item in exclusions] == (
                [sorted(reasons)] if reasons else []
            )


def test_a_completion_time_objective_ranks_by_time_before_a_known_cost():
    """Consiliency/jevdrill#24. Between equal times a known cost still goes first, and with a
    cost objective it does whatever the times are. An unknown cost is never called cheapest."""

    def row(name, milliseconds, cost):
        return candidate() | {
            "candidate_id": name,
            "completion_time_ms": milliseconds,
            "cost": AttemptCost(cost, None, None, "USD", "synthetic"),
        }

    rows = [
        row("slow_known", 200, Decimal(1)),
        row("fast_unknown", 20, None),
        row("middle_unknown", 100, None),
        row("middle_known", 100, Decimal(9)),
    ]
    by_time = ["fast_unknown", "middle_known", "middle_unknown", "slow_known"]
    by_cost = ["slow_known", "middle_known", "fast_unknown", "middle_unknown"]
    for metric, expected in (("completion_time_ms", by_time), ("raw_token_cost", by_cost)):
        payload = request()
        payload["optimization_objective"]["metric_id"] = metric
        for order in itertools.permutations(rows):
            result = select_plan(payload, list(order))
            assert result["status"] == "ready"
            (close,) = result["details"]["close_calls"]
            assert close["candidate_ids"] == expected
            assert result["details"]["alternatives"] == expected[1:]
            assert close["uncertainty_reason"].endswith("no cheapest claim")
    # Measured evidence still goes before the time.
    payload["optimization_objective"]["metric_id"] = "completion_time_ms"
    rows[0]["evidence_strength"] = "measured"
    rows[1]["evidence_strength"] = "judgment"
    result = select_plan(payload, rows[:2])
    assert result["details"]["alternatives"] == ["fast_unknown"]
