"""EXPERIMENT SL-1: the host's credential, before a judgment call and in stored output.

`DevelopmentJudge` refuses a credential it cannot send before it reserves a call
(Consiliency/jevdrill#79). `DevelopmentRunner` ends the run as failed before it sends one
(Consiliency/jevdrill#202), and stores no observation whose text holds the credential it was
called with (Consiliency/jevdrill#47). Requests go to stand-ins on an explicit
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
from tests.experiments.test_development import dispatch, immediate_request
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_development_judge import judge as judge  # noqa: PLC0414
from tests.experiments.test_execution import setup as setup  # noqa: PLC0414


def _raises():
    raise KeyError("TYPESAFE_API_KEY")


BAD_CREDENTIALS = {
    "empty": lambda: "",
    "whitespace_only": lambda: " \t ",
    "none": lambda: None,
    "not_text": lambda: 12345,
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


def test_judge_returns_a_completed_judgment_when_the_callback_raises(judge):
    service, state, _ = judge

    def call():
        return service.judge("public task", ({"candidate_id": "offered"},), time.monotonic() + 30)

    answered = call()
    assert answered["judgments"] == {"offered": True}
    service.credential = _raises
    assert call() == answered
    assert len(state["requests"]) == 1
    assert _rows(service.path) == 1


def _later_request(development):
    service, runner, request, proposal, _, _, _ = development
    changed = copy.deepcopy(proposal)
    changed["idempotency_key"] = str(uuid4())
    experiment = changed["proposal"]["experiment"]
    # Another context: the same one would be a duplicate proposal.
    case = runner.cases["sum-v1"] | {"prompt": "Define solve(a, b), which adds them."}
    runner.cases["later"] = case
    experiment.update(
        comparison_experiment_id=str(uuid4()),
        context_ref="later",
        context_hash=canonical_digest(case),
    )
    service.handle(changed)
    return request | {"comparison_experiment_id": experiment["comparison_experiment_id"]}


@pytest.mark.parametrize("credential", sorted(BAD_CREDENTIALS))
def test_runner_ends_the_run_as_failed_before_sending_a_bad_credential(
    development, credential, capfd, caplog, monkeypatch
):
    service, runner, request, _, _, _, observed = development
    # Given only whitespace, the client sends this key of the environment instead.
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-environment-key")
    good = runner.credential
    record = dispatch(development)
    runner.credential = BAD_CREDENTIALS[credential]
    receipt = runner.run(record)
    assert (receipt["host_status"], receipt["cleanup_verified"]) == ("failed", True)
    assert receipt["candidates"] == []
    assert observed["requests"] == []
    # Stored as failed by the run itself, so no poll is needed before another dispatch.
    with runner._db() as db:
        assert runner._load(db, record["dispatch_token"])["state"] == "failed"
    final = service.execute(request | {"action": "advance"})["record"]
    assert runner.retained_observations(final)["observations"] == []
    shown = json.dumps([receipt, final]) + "".join(capfd.readouterr()) + caplog.text
    assert "TYPESAFE_API_KEY" not in shown
    assert b"TYPESAFE_API_KEY" not in runner.path.read_bytes()
    # A later dispatch is not blocked by the failed one.
    runner.credential = good
    later = _later_request(development)
    assert service.execute(later)["status"] == "recorded"
    record = service.execute(later | {"action": "advance"})["record"]
    assert runner.run(record)["host_status"] == "completed"


def test_runner_keeps_the_first_answer_when_the_callback_then_raises(development):
    service, runner, request, proposal, _, _, observed = development
    plans = proposal["proposal"]["experiment"]["candidate_plans"]
    record = dispatch(development)
    answers = iter([runner.credential, _raises])
    runner.credential = lambda: next(answers)()
    assert runner.run(record)["host_status"] == "failed"
    assert len(observed["requests"]) == 1
    final = service.execute(request | {"action": "advance"})["record"]
    retained = runner.retained_observations(final)["observations"]
    assert [row["execution_plan_id"] for row in retained] == [plans[0]["execution_plan_id"]]


def test_a_raising_callback_ends_an_immediate_run_as_incomplete(development):
    service, runner, _, _, _, _, observed = development
    request = immediate_request(development)
    runner.credential = _raises
    assert service.execute(request)["status"] == "recorded"
    result = service.execute(request | {"action": "advance"})
    assert result["record"]["execution_status"] == "incomplete"
    assert "TYPESAFE_API_KEY" not in json.dumps(result)
    assert observed["requests"] == []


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
