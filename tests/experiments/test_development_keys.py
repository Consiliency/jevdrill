"""EXPERIMENT SL-1: the host's credential, before a judgment call and in stored output.

`DevelopmentJudge` refuses a credential it cannot send before it reserves a call
(Consiliency/jevdrill#79). `DevelopmentRunner` stores no observation whose text holds the
credential it was called with (Consiliency/jevdrill#47). Requests go to stand-ins on an explicit
127.0.0.1 address and every credential is synthetic. No provider is called.
"""

import copy
import json
import sqlite3
import time
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.evaluation import grade_development_artifact
from tests.experiments.test_development import development as development  # noqa: PLC0414
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_development_judge import judge as judge  # noqa: PLC0414
from tests.experiments.test_execution import setup as setup  # noqa: PLC0414


def _raises():
    raise KeyError("TYPESAFE_API_KEY")


BAD_CREDENTIALS = {
    "empty": lambda: "",
    "whitespace_only": lambda: " \t ",
    "none": lambda: None,
    "callback_raises": _raises,
}


def _rows(path):
    with sqlite3.connect(path) as db:
        return db.execute("SELECT COUNT(*) FROM judgment_calls").fetchone()[0]


@pytest.mark.parametrize("purpose", ["discover", "route"])
@pytest.mark.parametrize("credential", sorted(BAD_CREDENTIALS))
def test_judge_refuses_a_bad_credential_before_reserving(judge, credential, purpose):
    service, state, _ = judge

    def call():
        if purpose == "discover":
            return service.observe_option(
                "public task", "option", "0" * 64, "offered", time.monotonic() + 30
            )
        return service.judge("public task", ({"candidate_id": "offered"},), time.monotonic() + 30)

    service.credential = BAD_CREDENTIALS[credential]
    with pytest.raises(ContractError) as refused:
        call()
    assert str(refused.value) == "development_judgment_credential_unavailable"
    assert state["requests"] == []
    assert _rows(service.path) == 0
    # The refusal reserved nothing, so the same call with a good credential goes through.
    service.credential = lambda: "synthetic-secret"
    assert call()["judgments"] == {"offered": True}
    assert len(state["requests"]) == 1
    assert _rows(service.path) == 1


ARTIFACTS = {
    "review": {"findings": {"bounds": {"severity": "critical", "action": "reject invalid index"}}},
    "documentation": {
        "facts": {"argument": "index"},
        "requirements": ["bounds"],
        "references": ["public-spec-v1"],
        "examples": [{"index": 0, "answer": 3}],
    },
}


@pytest.mark.parametrize("family", ["implementation", "review", "documentation"])
def test_no_stored_observation_holds_the_key(development, family):
    service, runner, request, proposal, _, _, observed = development
    key = runner.credential()
    assert key == "synthetic-secret"
    if family == "implementation":
        output = f"function solve(a, b) {{ return a + b; }} // {key}"
    else:
        changed = copy.deepcopy(proposal)
        changed["idempotency_key"] = str(uuid4())
        experiment = changed["proposal"]["experiment"]
        experiment.update(comparison_experiment_id=str(uuid4()), context_ref=family)
        case = {
            "prompt": "Return the requested structured " + family + " artifact.",
            "task_family": family,
            "expected": ARTIFACTS[family],
            "evaluator_ref": experiment["evaluator_ref"],
            "rubric_revision": experiment["rubric_revision"],
        }
        experiment["context_hash"] = canonical_digest(case)
        runner.cases[family] = case
        service.handle(changed)
        request = request | {"comparison_experiment_id": experiment["comparison_experiment_id"]}
        artifact = copy.deepcopy(ARTIFACTS[family])
        if family == "review":
            artifact["findings"]["bounds"]["action"] += " " + key
        else:
            artifact["facts"]["argument"] += " " + key
        output = json.dumps(artifact)
        # Valid for the family: it parses, with exactly the family's fields.
        assert grade_development_artifact(family, output, ARTIFACTS[family])["critical"][
            "format_valid"
        ]
    assert key in output
    observed["body"]["choices"][0]["message"]["content"] = output
    assert service.execute(request)["status"] == "recorded"
    record = service.execute(request | {"action": "advance"})["record"]
    with runner._db() as db:
        plans = runner._load(db, record["dispatch_token"])["experiment"]["candidate_plans"]
    assert len(plans) >= 2
    receipt = runner.run(record)
    final = service.execute(request | {"action": "advance"})["record"]
    holding = [
        path.name
        for path in runner.path.parent.iterdir()
        if path.is_file() and key.encode() in path.read_bytes()
    ]
    assert holding == []
    retained = runner.retained_observations(final)["observations"]
    assert all(row["execution_plan_id"] != plans[0]["execution_plan_id"] for row in retained)
    assert receipt["host_status"] == "failed"
    assert len(observed["requests"]) == 1
