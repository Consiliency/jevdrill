import copy
import hashlib
import itertools
import json
import uuid
from pathlib import Path

import pytest

from jevdrill.application import Application
from jevdrill.context import redact
from jevdrill.contracts import ContractError, canonical_digest, parse_contract
from jevdrill.integrations.jev import JUDGMENT_CANDIDATE_FIELDS, JevAdapter, candidate_request_shape
from jevdrill.storage import SQLiteStorage


def inputs():
    return json.loads(
        (Path(__file__).parents[1] / "contracts/fixtures/route-application.json").read_text()
    )[0]["payload"]


def policy():
    return {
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


def test_local_authority_bypasses_enabled_judgment_through_application(tmp_path):
    value = inputs()
    value["judgment_policy"] = policy()
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    value["request"]["hard_constraints"]["local_only"] = True

    class Forbidden:
        def judge(self, *args):
            raise AssertionError("forbidden cloud call")

    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=Forbidden()).route(value)
    assert result["status"] == "no_compatible_plan"


@pytest.mark.parametrize("ceiling,allowed", [("0", False), ("1", True)])
def test_builtin_task_judgment_keeps_verified_spending_bounds(
    tmp_path, monkeypatch, ceiling, allowed
):
    value = inputs()
    value["judgment_policy"] = policy() | {
        "spending_ceiling": {"amount": ceiling, "currency": "USD"},
        "rates": {
            "revision": "synthetic-fixture",
            "currency": "USD",
            "input_rate": "0.000001",
            "output_rate": "0",
            "subscription_multiplier": None,
            "verified_at": "2020-01-01T00:00:00Z",
            "expires_at": "2100-01-01T00:00:00Z",
        },
    }
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    calls = []
    monkeypatch.setattr(
        "jevdrill.integrations.jev.JudgeCandidate",
        lambda *args, **kwargs: calls.append(True) or True,
    )
    result = Application(SQLiteStorage(tmp_path / "route.db")).route(value)
    assert result["status"] == ("ready" if allowed else "routing_failed")
    assert len(calls) == int(allowed)


@pytest.mark.parametrize("injected", [False, True])
@pytest.mark.parametrize("providers", [[], ["local"], ["local", "typesafeai"]])
def test_judgment_provider_allowlist_is_checked_before_dispatch(
    tmp_path, monkeypatch, injected, providers
):
    value = inputs()
    value["judgment_policy"] = policy()
    value["request"]["hard_constraints"]["allowed_providers"] = providers
    value["inventory"]["candidates"][0].update(
        provider="local", local=True, quality_sufficient=None
    )
    calls = []

    class Judge:
        def judge(self, task, candidates, deadline):
            calls.append(task)
            return {
                "schema_version": "1",
                "function_revision": "JudgeCandidate-v2",
                "model_revision": "jev-latest",
                "candidate_digest": canonical_digest(list(candidates)),
                "judgments": {row["candidate_id"]: True for row in candidates},
                "measurements": [],
            }

    monkeypatch.setattr("jevdrill.integrations.jev.JevAdapter.judge", Judge.judge)
    result = Application(
        SQLiteStorage(tmp_path / "route.db"), judgments=Judge() if injected else None
    ).route(value)
    allowed = not providers or "typesafeai" in providers
    assert len(calls) == int(allowed)
    assert result["status"] == ("ready" if allowed else "no_compatible_plan")


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer SYNTHETIC_SENTINEL",
        "Bearer SYNTHETIC_SENTINEL",
        '[["X-API-Key", "SYNTHETIC_SENTINEL"]]',
        "the password is SYNTHETIC_SENTINEL",
    ],
)
@pytest.mark.parametrize("attachment", [False, True])
def test_route_refuses_what_the_check_refuses_and_passes_the_rest_unchanged(
    privacy_case_path, privacy_storage, text, attachment
):
    tmp_path = privacy_case_path
    value = inputs()
    value["judgment_policy"] = policy()
    value["request"]["task_representation"] = text
    if attachment:
        value["request"]["task_representation"] = "Ordinary task"
        value["request"]["attachment_refs"] = [
            {
                "reference": "public.txt",
                "authorized": True,
                "modality": "document",
                "representation_source": "supplied",
                "text_representation": text,
            }
        ]
    value["settings_layers"] = [{"source": "request", "values": {"retain_raw_tasks": True}}]
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    calls = []

    class Judge:
        def judge(self, task, candidates, deadline):
            calls.append(task)
            return {
                "schema_version": "1",
                "function_revision": "JudgeCandidate-v2",
                "model_revision": "jev-latest",
                "candidate_digest": canonical_digest(list(candidates)),
                "judgments": {row["candidate_id"]: True for row in candidates},
                "measurements": [],
            }

    app = Application(privacy_storage, judgments=Judge())
    try:
        redact(text)
    except ContractError:
        # The check is the oracle: what it refuses, the application refuses before any effect.
        with pytest.raises(ContractError, match="^credential-like material$"):
            app.route(value)
        assert not calls
        assert b"SYNTHETIC_SENTINEL" not in (tmp_path / "route.db").read_bytes()
        assert not [p for p in (tmp_path / "artifacts").rglob("*") if p.is_file()]
        return
    # What the check returns is passed on unchanged; the contract lists it as not detected.
    result = app.route(value)
    assert result["status"] == "ready"
    assert len(calls) == 1
    sent = json.loads(calls[0])
    assert (sent["context"][0]["text_representation"] if attachment else sent["task"]) == text
    artifacts = [p for p in (tmp_path / "artifacts").rglob("*") if p.is_file()]
    assert [p.read_bytes() for p in artifacts] == [value["request"]["task_representation"].encode()]


def test_recorded_judgments_are_replayed_without_a_new_call(tmp_path):
    value = inputs()
    value["judgment_policy"] = policy()
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    calls = []

    class Judge:
        def judge(self, task, candidates, deadline):
            calls.append(candidates)
            return {
                "schema_version": "1",
                "function_revision": "JudgeCandidate-v2",
                "model_revision": "jev-latest",
                "candidate_digest": canonical_digest(list(candidates)),
                "judgments": {row["candidate_id"]: True for row in candidates},
                "measurements": [],
            }

    app = Application(SQLiteStorage(tmp_path / "route.db"), judgments=Judge())
    response = app.route(value)
    assert response["status"] == "ready"
    assert app.route(value) == response
    assert len(calls) == 1
    envelope = value["request"]["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "route",
    }
    assert app.replay(scope, response["details"]["routing_decision_id"]) == response
    assert len(calls) == 1


def test_exact_catalog_frontier_and_admission_enter_application(tmp_path, monkeypatch):
    value = inputs()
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
    import jevdrill.application as module

    entered = []
    original = module.narrow

    def observe(*args):
        result = original(*args)
        entered.append(len(result))
        return result

    monkeypatch.setattr(module, "narrow", observe)
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    assert app.route(value)["status"] == "ready"
    assert entered == [1]
    value["request"]["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key="changed")
    value["catalog"]["resources"][0]["admission"] = "unadmitted"
    assert app.route(value)["status"] == "no_compatible_plan"


def test_retry_requires_recorded_run_and_remaining_attempt_authority(tmp_path):
    value = inputs()
    value["request"]["hard_constraints"]["max_attempts"] = 2
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    decision = app.route(value)
    run_id = str(uuid.uuid4())
    retry = copy.deepcopy(value)
    retry["request"]["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key="retry")
    retry["request"]["retry_context"] = {
        "prior_routing_decision_id": decision["details"]["routing_decision_id"],
        "prior_execution_run_id": run_id,
        "failure_class": "infrastructure",
        "failure_summary": "synthetic",
        "remaining_attempts": 1,
        "remaining_time_ms": 5000,
        "remaining_spend": None,
    }
    retry["inventory"]["candidates"][0]["addresses_failures"] = ["infrastructure"]
    assert app.route(retry)["status"] == "no_compatible_plan"
    envelope = dict(value["request"]["envelope"], operation="report", idempotency_key="event")
    event = {
        "schema_version": "1",
        "event_id": str(uuid.uuid4()),
        "task_id": value["request"]["task_id"],
        "routing_decision_id": decision["details"]["routing_decision_id"],
        "execution_run_id": run_id,
        "source_id": "fixture",
        "source_sequence": 1,
        "occurred_at": "2026-09-28T00:00:00Z",
        "supersedes_event_id": None,
        "payload": {
            "kind": "lifecycle",
            "event_type": "failed",
            "applied_plan_id": None,
            "reason": "synthetic",
        },
    }
    assert app.report({"envelope": envelope, "event": event})["status"] == "accepted"
    retry["request"]["envelope"].update(
        request_id=str(uuid.uuid4()), idempotency_key="verified-retry"
    )
    response = app.route(retry)
    assert response["status"] == "ready"
    assert (
        response["execution_plan"]["predecessor_plan_id"]
        == decision["execution_plan"]["execution_plan_id"]
    )


@pytest.mark.parametrize("answer", [False, True])
def test_suitability_receives_exact_offered_guidance_and_authorized_task_context(
    tmp_path, discovery_inputs, answer
):
    value = inputs()
    value["judgment_policy"] = policy() | {"max_calls": 4, "max_candidates": 4}
    candidate = value["inventory"]["candidates"][0]
    candidate.update(
        quality_sufficient=None,
        evidence_strength="unknown",
        evidence_refs=[],
        execution_token_limits={"input_tokens": 32768, "output_tokens": 1024},
    )
    template = discovery_inputs["catalog"]["resources"][0]
    resources, refs = [], []
    for name in ("required", "first", "second", "unoffered"):
        text = "Authorized instruction for " + name
        resource = template | {
            "resource_id": name,
            "revision": name + "-revision",
            "instructions": text,
            "content_hash": hashlib.sha256(text.encode()).hexdigest(),
            "conflicts": [],
        }
        resources.append(resource)
        refs.append(
            {key: resource[key] for key in ("resource_id", "revision", "content_hash", "admission")}
            | {
                "role": "role-" + name,
                "authority": "synthetic",
                "task_id": value["request"]["task_id"],
                "token_count": None,
            }
        )
    value["catalog"] = {"schema_version": "1", "revision": "fixture", "resources": resources}
    value["request"]["active_guidance"] = refs[:1]
    value["request"]["hard_constraints"]["governing_instruction_refs"] = ["authorized-policy"]
    requirements = [
        {
            "requirement_id": "preserve-inputs",
            "description": "Preserve inputs",
            "evaluator_ref": "synthetic-integrity",
            "source": "user",
        }
    ]
    value["request"]["optimization_objective"]["acceptance_requirements"] = requirements
    candidate["satisfied_requirements"] = ["preserve-inputs"]
    candidate["guidance_options"] = refs[1:3]
    calls = []

    class Judge:
        def judge(self, task, candidates, deadline):
            calls.append((json.loads(task), candidates))
            return {
                "schema_version": "1",
                "function_revision": "JudgeCandidate-v2",
                "model_revision": "jev-latest",
                "candidate_digest": canonical_digest(list(candidates)),
                "judgments": {row["candidate_id"]: answer for row in candidates},
                "measurements": [],
            }

    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=Judge()).route(value)
    assert result["status"] == ("ready" if answer else "no_compatible_plan")
    if not answer:
        assert len(result["details"]["exclusions"]) == 4
        assert all(
            row["reasons"] == ["quality_unknown_or_insufficient"]
            for row in result["details"]["exclusions"]
        )
    task, offered = calls[0]
    assert task == {
        "task": value["request"]["task_representation"],
        "acceptance": requirements,
        "context": value["request"]["attachment_refs"],
        "governing": ["authorized-policy"],
    }
    assert len(offered) == 4
    assert JUDGMENT_CANDIDATE_FIELDS.isdisjoint(
        {
            "rates",
            "cost",
            "default",
            "source",
            "token_counter_revision",
            "supported_efforts",
            "guidance_options",
            "addresses_failures",
        }
    )
    for row in offered:
        assert set(row) == JUDGMENT_CANDIDATE_FIELDS
        assert row["execution_token_limits"] == candidate["execution_token_limits"]
        selected = row["required_guidance"] + row["optional_guidance"]
        assert row["guidance_instructions"] == [
            next(
                resource["instructions"]
                for resource in resources
                if resource["resource_id"] == ref["resource_id"]
            )
            for ref in selected
        ]
        assert row["quality_sufficient"] is None and row["evidence_refs"] == []
        assert "Authorized instruction for unoffered" not in json.dumps(row)
        selected_ids = {ref["resource_id"] for ref in selected}
        for ref in refs[1:3]:
            if ref["resource_id"] not in selected_ids:
                assert ref["resource_id"] not in json.dumps(row)
                assert ref["revision"] not in json.dumps(row)
                assert ref["content_hash"] not in json.dumps(row)
                assert ref["role"] not in json.dumps(row)
    assert len({tuple(row["guidance_instructions"]) for row in offered}) == 4
    value["request"]["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key="no-options")
    candidate["guidance_options"] = []
    cleared = Application(SQLiteStorage(tmp_path / "cleared.db"), judgments=Judge()).route(value)
    assert cleared["status"] == result["status"]
    assert calls[1][1] == tuple(row for row in offered if not row["optional_guidance"])


def test_legacy_policy_can_replay_immutable_v1_bundle_but_cannot_dispatch(tmp_path):
    value = inputs()
    value["judgment_policy"] = policy() | {"function_revision": "JudgeCandidate-v1"}
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    decision = Application(SQLiteStorage(tmp_path / "seed.db")).route(inputs())
    scope = {
        "project_id": value["request"]["envelope"]["project_id"],
        "workspace_id": value["request"]["envelope"]["workspace_id"],
        "producer": value["request"]["envelope"]["harness_id"],
        "operation": "route",
    }
    bundle = {
        "schema_version": "1",
        "routing_decision_id": decision["details"]["routing_decision_id"],
        "task_id": value["request"]["task_id"],
        "request_digest": canonical_digest(value),
        "cache_digest": "0" * 64,
        "decision": decision,
        "judgments": {
            "schema_version": "1",
            "function_revision": "JudgeCandidate-v1",
            "model_revision": "jev-latest",
            "candidate_digest": "0" * 64,
            "judgments": {"historical": True},
            "measurements": [],
        },
    }
    assert parse_contract("ReplayBundle", bundle).payload() == bundle
    recovered = {"scope": scope, "bundle": bundle}
    assert parse_contract("RecoveryDecision", recovered).payload() == recovered
    recovery = {
        "schema_version": "1",
        "scope": "synthetic",
        "tasks": {},
        "objectives": {},
        "learning_policy": {},
        "decisions": [recovered],
        "events": [],
        "contexts": [],
        "discoveries": [],
        "artifacts": [],
    }
    assert parse_contract("RecoveryBundle", recovery).payload() == recovery

    class Forbidden:
        def judge(self, *args):
            raise AssertionError("legacy policy dispatched")

    store = SQLiteStorage(tmp_path / "legacy.db")
    store.commit_decision(
        scope,
        value["request"]["envelope"]["idempotency_key"],
        canonical_digest(value),
        bundle,
    )
    app = Application(store, judgments=Forbidden())
    assert app.route(value) == decision
    assert app.replay(scope, bundle["routing_decision_id"]) == decision
    assert store.load_replay(scope, bundle["routing_decision_id"]) == bundle
    value["request"]["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key="new-v1")
    assert app.route(value)["status"] == "routing_failed"
    assert store.load_replay(scope, bundle["routing_decision_id"]) == bundle


@pytest.mark.parametrize("mutation", ["template", "projection", "fields"])
def test_cache_reuses_same_binding_and_invalidates_changed_judgment_template(
    tmp_path, monkeypatch, mutation
):
    from jevdrill.integrations import jev

    value = inputs()
    value["judgment_policy"] = policy()
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    calls = []

    class Judge:
        def judge(self, task, candidates, deadline):
            calls.append(candidates)
            return {
                "schema_version": "1",
                "function_revision": "JudgeCandidate-v2",
                "model_revision": "jev-latest",
                "candidate_digest": canonical_digest(list(candidates)),
                "judgments": {row["candidate_id"]: True for row in candidates},
                "measurements": [],
            }

    app = Application(SQLiteStorage(tmp_path / "cache.db"), judgments=Judge())
    first = app.route(value)
    assert first["status"] == "ready"
    value["request"]["envelope"].update(
        request_id=str(uuid.uuid4()), idempotency_key="same-template"
    )
    reused = app.route(value)
    assert reused["details"]["reused_decision_id"] == first["details"]["routing_decision_id"]
    assert len(calls) == 1
    if mutation == "template":
        original = jev.candidate_request_shape
        monkeypatch.setattr(
            jev,
            "candidate_request_shape",
            lambda task, candidate: original(task + " amended", candidate),
        )
    elif mutation == "projection":
        monkeypatch.setattr(jev, "JUDGMENT_PROJECTION_VERSION", "synthetic-new-projection")
    else:
        monkeypatch.setattr(
            jev, "JUDGMENT_CANDIDATE_FIELDS", JUDGMENT_CANDIDATE_FIELDS - {"verified_at"}
        )
    value["request"]["envelope"].update(
        request_id=str(uuid.uuid4()), idempotency_key="changed-template"
    )
    changed = app.route(value)
    assert changed["status"] == "ready"
    assert changed["details"]["reused_decision_id"] is None
    assert len(calls) == 2


class RecordingJudge:
    """Answer True unless told otherwise and keep the host candidate ids it was sent."""

    def __init__(self, answers=None, error=None):
        self.answers, self.error = answers or {}, error
        self.sent, self.rows, self.task = [], [], None

    def judge(self, task, candidates, deadline):
        self.task = task
        self.rows += candidates
        names = {row["candidate_id"]: row["candidate_id"].split(":")[0] for row in candidates}
        self.sent += names.values()
        if self.error is not None:
            raise self.error
        return {
            "schema_version": "1",
            "function_revision": "JudgeCandidate-v2",
            "model_revision": "jev-latest",
            "candidate_digest": canonical_digest(list(candidates)),
            "judgments": {key: self.answers.get(name, True) for key, name in names.items()},
            "measurements": [],
        }


EXCLUDED = {"completion_time_ms": 9000}


def offers(policy_changes=None, **rows):
    """Route inputs whose rows have unknown quality and a 5 s completion limit."""
    value = inputs()
    value["judgment_policy"] = policy() | (policy_changes or {})
    value["completion_time_limit_ms"] = 5000
    template = value["inventory"]["candidates"][0] | {"quality_sufficient": None}
    value["inventory"]["candidates"] = [
        copy.deepcopy(template) | {"candidate_id": name, "model_id": "model-" + name} | changes
        for name, changes in rows.items()
    ]
    return value


def wire_size(judge, row):
    wire = candidate_request_shape(judge.task, json.dumps(dict(row), sort_keys=True))
    return len(wire.encode())


def rates(input_rate):
    return inputs()["inventory"]["candidates"][0]["rates"] | {"input_rate": input_rate}


def excluded_reasons(result):
    return {
        row["candidate_id"].split(":")[0]: row["reasons"] for row in result["details"]["exclusions"]
    }


@pytest.mark.parametrize(
    "constraints,feasible,changes,reason",
    [
        (
            {"allowed_providers": ["local", "typesafeai"]},
            {},
            {"provider": "other"},
            "provider_not_allowed",
        ),
        ({}, {}, EXCLUDED, "completion_time_limit"),
        ({}, {}, {"completion_time_ms": None}, "completion_time_unknown"),
        ({}, {}, {"expires_at": "2026-01-02T00:00:00Z"}, "unavailable"),
        ({}, {"rates": rates("1") | {"subscription_multiplier": "1"}}, {}, "adjustment_unknown"),
        (
            {"execution_token_limits": {"input_tokens": 100, "output_tokens": 100}},
            {"execution_token_limits": {"input_tokens": 100, "output_tokens": 100}},
            {"execution_token_limits": {"input_tokens": 101, "output_tokens": 100}},
            "execution_token_limits",
        ),
        ({}, {"satisfied_requirements": ["proof"]}, {}, "acceptance_unproven"),
        (
            {"spending_ceiling": {"amount": "1", "currency": "USD"}},
            {"execution_token_limits": {"input_tokens": 100, "output_tokens": 100}},
            {
                "execution_token_limits": {"input_tokens": 100, "output_tokens": 100},
                "rates": rates("1"),
            },
            "cost_cap",
        ),
    ],
)
def test_fixed_exclusion_is_not_judged(tmp_path, constraints, feasible, changes, reason):
    value = offers(a=changes, b=feasible)
    value["request"]["hard_constraints"].update(constraints)
    if reason == "adjustment_unknown":
        value["request"]["optimization_objective"]["routing_cost_basis"] = "adjusted"
        value["settings_layers"] = [
            {"source": "user", "values": {"routing_cost_basis": "adjusted"}}
        ]
    if reason == "acceptance_unproven":
        value["request"]["optimization_objective"]["acceptance_requirements"] = [
            {
                "requirement_id": "proof",
                "description": "Proof",
                "evaluator_ref": "synthetic",
                "source": "user",
            }
        ]
    judge = RecordingJudge()
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(value)
    assert judge.sent == ["b"]
    assert result["execution_plan"]["model_id"] == "model-b"
    assert excluded_reasons(result) == {"a": sorted([reason, "quality_unknown_or_insufficient"])}


@pytest.mark.parametrize("known", [False, True])
def test_no_judgment_when_every_offered_row_is_excluded(tmp_path, known):
    value = offers(a=EXCLUDED, b=EXCLUDED, **({"c": {"quality_sufficient": True}} if known else {}))
    judge = RecordingJudge(error=AssertionError("judged an excluded row"))
    store = SQLiteStorage(tmp_path / "route.db")
    result = Application(store, judgments=judge).route(value)
    assert result["status"] == ("ready" if known else "no_compatible_plan")
    assert not result.get("fallback_used", False)
    assert set(excluded_reasons(result)) == {"a", "b"}
    envelope = value["request"]["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "route",
    }
    bundle = store.load_replay(scope, result["details"]["routing_decision_id"])
    assert bundle["judgments"] is None


@pytest.mark.parametrize("bound", ["count", "bytes"])
def test_capacity_freed_by_an_excluded_row_is_not_refilled(tmp_path, bound):
    rows = {"a": EXCLUDED, "b": {}, "c": {"rates": rates("0")}}
    # Uncapped, the cheaper c is judged and wins.
    probe = RecordingJudge()
    wide = {"max_calls": 3, "max_candidates": 3}
    result = Application(SQLiteStorage(tmp_path / "wide.db"), judgments=probe).route(
        offers(wide, **rows)
    )
    assert result["execution_plan"]["model_id"] == "model-c"
    if bound == "bytes":
        # a has the same wire size as b, so this fits a and b but not c.
        limits = wide | {"max_input_tokens": 2 * wire_size(probe, probe.rows[-2])}
    else:
        limits = {"max_calls": 2, "max_candidates": 2}
    judge = RecordingJudge()
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(
        offers(limits, **rows)
    )
    assert judge.sent == ["b"]
    assert result["execution_plan"]["model_id"] == "model-b"
    assert excluded_reasons(result)["c"] == ["quality_unknown_or_insufficient"]


@pytest.mark.parametrize("adapter", ["builtin", "injected", "custom"])
@pytest.mark.parametrize("mixed", [False, True])
def test_exclusion_does_not_hide_duplicate_judgment_candidates(
    tmp_path, discovery_inputs, monkeypatch, adapter, mixed
):
    value = offers(
        {"max_candidates": 4, "max_calls": 4}, a=EXCLUDED, **({"b": {}} if mixed else {})
    )
    value["catalog"] = discovery_inputs["catalog"]
    resource = value["catalog"]["resources"][0]
    option = {
        key: resource[key] for key in ("resource_id", "revision", "content_hash", "admission")
    } | {
        "role": "optional",
        "authority": "synthetic",
        "task_id": value["request"]["task_id"],
        "token_count": None,
    }
    value["inventory"]["candidates"][0]["guidance_options"] = [option, option]
    judge = None
    if adapter == "injected":
        judge = JevAdapter(value["judgment_policy"])
    elif adapter == "custom":
        judge = RecordingJudge(error=AssertionError("unexpected call"))
    monkeypatch.setattr(
        "jevdrill.integrations.jev.JudgeCandidate", lambda *a, **kw: pytest.fail("unexpected call")
    )
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(value)
    assert result["status"] == "routing_failed"
    assert result["error_code"] == "judgment failed without verified fallback"


@pytest.mark.parametrize(
    "limits,second", [({"max_calls": 1}, {}), ({"cloud_allowed": False}, EXCLUDED)]
)
def test_injected_adapter_still_checks_its_own_policy(tmp_path, monkeypatch, limits, second):
    value = offers(a=EXCLUDED, b=second)
    judge = JevAdapter(value["judgment_policy"] | limits)
    monkeypatch.setattr(
        "jevdrill.integrations.jev.JudgeCandidate", lambda *a, **kw: pytest.fail("unexpected call")
    )
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(value)
    assert result["status"] == "routing_failed"
    assert result["error_code"] == "judgment failed without verified fallback"


@pytest.mark.parametrize("default", [False, True])
def test_spend_ceiling_still_covers_the_unfiltered_batch(tmp_path, monkeypatch, default):
    calls = []
    monkeypatch.setattr(
        "jevdrill.integrations.jev.JudgeCandidate",
        lambda *args, **kwargs: calls.append(True) or True,
    )
    rows = {"a": EXCLUDED, "b": {}}
    if default:
        rows["d"] = {"quality_sufficient": True, "default": True}
    probe = RecordingJudge()
    Application(SQLiteStorage(tmp_path / "probe.db"), judgments=probe).route(offers(**rows))
    size = wire_size(probe, probe.rows[-1])

    def route(name, amount):
        limits = {
            "spending_ceiling": {"amount": str(amount), "currency": "USD"},
            "rates": rates("1") | {"output_rate": "0"},
        }
        return Application(SQLiteStorage(tmp_path / name)).route(offers(limits, **rows))

    result = route("refused.db", 2 * size - 1)
    assert calls == []
    assert result["status"] == ("ready" if default else "routing_failed")
    if default:
        assert result["execution_plan"]["model_id"] == "model-d"
        assert result["fallback_used"] is True
    assert route("allowed.db", 2 * size)["status"] == "ready"
    assert calls == [True]


@pytest.mark.parametrize("answers", list(itertools.product([True, False], repeat=2)))
def test_selection_matches_judging_every_offered_row(tmp_path, monkeypatch, answers):
    value = offers(
        {"max_calls": 4, "max_candidates": 4},
        a=EXCLUDED,
        b={},
        c={"rates": rates("0")},
        d=EXCLUDED | {"rates": rates("0")},
        e={"rates": rates("0")},
        k={"quality_sufficient": True, "default": True, "rates": rates("0.1")},
    )

    def outcome(name):
        judge = RecordingJudge(dict(zip("bc", answers, strict=True)))
        result = Application(SQLiteStorage(tmp_path / name), judgments=judge).route(
            copy.deepcopy(value)
        )
        return judge.sent, (
            result["status"],
            result["execution_plan"],
            result["fallback_used"],
            result["details"]["alternatives"],
            set(excluded_reasons(result)),
        )

    sent, filtered = outcome("filtered.db")
    monkeypatch.setattr("jevdrill.application.fixed_exclusion_reasons", lambda *args: [])
    sent_unfiltered, unfiltered = outcome("unfiltered.db")
    assert filtered == unfiltered
    assert (sent, sent_unfiltered) == (["b", "c"], ["a", "b", "c", "d"])


@pytest.mark.parametrize("guard", ["revision", "rates"])
def test_policy_guards_apply_when_every_offered_row_is_excluded(tmp_path, guard):
    changes = (
        {"function_revision": "JudgeCandidate-v1"}
        if guard == "revision"
        else {"rates": rates("0") | {"expires_at": "2026-01-02T00:00:00Z"}}
    )
    judge = RecordingJudge()
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(
        offers(changes, a=EXCLUDED)
    )
    assert result["status"] == "routing_failed"
    assert judge.sent == []


def test_invalid_execution_limit_does_not_trigger_judgment_fallback(tmp_path):
    value = offers(
        a={"execution_token_limits": {"input_tokens": 100.0, "output_tokens": 100}},
        d={"quality_sufficient": True, "default": True},
    )
    judge = RecordingJudge()
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(value)
    assert result["status"] == "routing_failed"
    assert result["error_code"] == "invalid token bound"
    assert judge.sent == []


def test_judge_failure_still_uses_the_verified_default(tmp_path):
    value = offers(a=EXCLUDED, b={}, d={"quality_sufficient": True, "default": True})
    judge = RecordingJudge(error=ContractError("synthetic failure"))
    result = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judge).route(value)
    assert judge.sent == ["b"]
    assert result["execution_plan"]["model_id"] == "model-d"
    assert result["fallback_used"] is True
