import copy
import importlib.util
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location(
    "discovery_development_checks", ROOT / "scripts/verify_discovery_calibration.py"
)
checks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checks)

NO_AUTHORITY = "no study authority is accepted by this tree"


def synthetic_authority(root, expires_at):
    # October's terms, kept here as test data only, under ids that name no real study. The script
    # holds no authority; a test puts this one in place of its empty one.
    project = str(checks.uuid5(checks.NAMESPACE_URL, "jevdrill-public-development-20261009-v1"))
    return {
        "schema_version": 1,
        "authorization_revision": "synthetic-loopback-only",
        "enabled": True,
        "study_id": "synthetic-loopback-only",
        "source_digest": checks.source_digest(root),
        "protocol_digest": checks.canonical_digest(checks.read_protocol(root)),
        "scope": {"project_id": project, "workspace_id": project, "producer": "jevdrill"},
        "operations": ["discover", "route", "experiment"],
        "expires_at": expires_at,
        "candidate_revisions": ["gpt-4.1-mini-2025-04-14", "gpt-4.1-nano-2025-04-14"],
        "judgment_revision": "jev-1.13.0",
        "max_candidate_calls": 60,
        "max_judgment_calls": 768,
        "candidate_spend_microusd": 26000000,
        "judgment_spend_microusd": 2200000,
        "total_spend_microusd": 28200000,
        "whole_study_deadline_ms": 2400000,
        "candidate_output_tokens": 512,
        "request_bytes": 8192,
        "receive_bytes": 65536,
        "attempts": 1,
        "concurrency": 1,
        "cpu": 2,
        "memory_bytes": 2147483648,
        "pids": 64,
        "image_id": "sha256:70af8b01bcbd3a008522f36ea07b679f14f9ad3fb721868cf0cc3f80b7e3f958",
        "promotion_authorized": False,
        "holdouts_opened": False,
        "calibration_collection_only": True,
    }


@pytest.fixture(scope="module")
def diagnostic(tmp_path_factory):
    # offline() keeps its store in a temporary directory. Put that under pytest's base directory.
    # On the Windows runner the default location is the slow system disk, and one discovery call
    # there ran past the product's five-second deadline.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(checks.tempfile, "tempdir", str(tmp_path_factory.mktemp("offline")))
        return checks.offline(ROOT)


@pytest.mark.parametrize("durations", [(0.0, 0.1, 0.7, 1.0), (0.001, 0.001, 0.02, 0.003)])
def test_produced_duration_accepts_complete_overhead_and_rejects_omission(durations):
    measurements = dict(
        zip(("discovery", "routing", "execution", "grading"), durations, strict=True)
    )
    measurements.update(
        total=checks.objective_duration(*durations),
        raw_cost=0.1,
        tokens={key: {"value": 1} for key in ("input", "output", "cached_input")},
    )
    assert checks.telemetry_errors(measurements) == []
    measurements["total"] -= durations[-1]
    assert checks.telemetry_errors(measurements) == ["omitted overhead"]


def test_actual_offline_navigation_and_task_configuration_reject_unsuitable_controls(diagnostic):
    assert diagnostic["status"] == "passed"
    assert all(diagnostic["controls"].values())
    assert diagnostic["produced_if_gates"] == []
    assert len(diagnostic["cases"]) == 12
    chosen = {row["decision"]["execution_plan"]["model_id"] for row in diagnostic["cases"]}
    assert chosen == {"model-cheap", "model-fast"}
    assert all(
        row["scripted_judgment_calls"] > 0 and row["actual_outcome"] is None
        for row in diagnostic["cases"]
    )


def test_software_only_cannot_become_authorized_empirical_study(diagnostic):
    assert checks.validate_study(diagnostic, checks.read_protocol()) == [
        "new study authority missing"
    ]
    assert set(checks.validate_study(diagnostic, checks.read_protocol(), {"enabled": True})) == {
        "Q12/Q13 family-specific empirical calibration unresolved",
        "malformed or incomplete linked study",
        NO_AUTHORITY,
    }


@pytest.fixture(scope="module")
def complete_record(tmp_path_factory):
    # A complete synthetic record, made once by the driver against a loopback stand-in. The setup
    # is copied from the loopback driver test below, for case 0 and no fault. Every replacement is
    # undone before the fixture returns.
    import threading
    from http.server import BaseHTTPRequestHandler

    from jevdrill.integrations import development, experiments
    from tests.loopback import ThreadingLoopbackHTTPServer

    root = tmp_path_factory.mktemp("complete-record")
    protocol = copy.deepcopy(checks.read_protocol())
    protocol["cases"] = [protocol["cases"][0]]
    for name in ("discovery.json", "route-application.json"):
        destination = root / "tests/contracts/fixtures" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "tests/contracts/fixtures" / name, destination)
    expires_at = (
        checks.datetime.fromtimestamp(time.time() + 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(checks, "read_protocol", lambda root=ROOT: copy.deepcopy(protocol))
        patch.setattr(
            checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, expires_at)
        )
        state = {"candidate_calls": 0, "judgment_calls": 0, "prompts": []}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("systemone"):
                    state["judgment_calls"] += 1
                    body = {
                        "model": "jev-1.13.0",
                        "answers": {"result": {"type": "noul", "noul": 0.9}},
                        "usage": {"input_tokens": 100, "output_tokens": 1},
                    }
                else:
                    state["candidate_calls"] += 1
                    state["prompts"].append(request["messages"])
                    body = {
                        "id": "synthetic",
                        "model": request["model"],
                        "object": "chat.completion",
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": protocol["cases"][0]["reference_program"],
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 100,
                            "completion_tokens": 10,
                            "total_tokens": 110,
                        },
                    }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

        server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/v1"
        original_judge = development.DevelopmentJudge
        original_runner = development.DevelopmentRunner
        original_grader = development.IndependentDevelopmentGrader

        def local_judge(*args, **kwargs):
            return original_judge(*args, **kwargs, base_url=url)

        def local_runner(*args, **kwargs):
            runner = original_runner(*args, **kwargs, base_url=url)
            runner._runtime = lambda: None
            return runner

        class FixtureContainer(experiments.RestrictedContainerRunner):
            def evaluate(self, source, inputs, deadline, **kwargs):
                return {
                    "status": "completed",
                    "answers": protocol["cases"][0]["expected"]["results"],
                    "inputs_unchanged": True,
                }

            def cleanup(self, run_id):
                pass

        class FixtureGrader(original_grader):
            def grade(self, key, outputs):
                from types import SimpleNamespace

                with pytest.MonkeyPatch.context() as context:
                    context.setattr(development, "sys", SimpleNamespace(platform="linux"))
                    return super().grade(key, outputs)

        patch.setattr(development, "DevelopmentJudge", local_judge)
        patch.setattr(development, "DevelopmentRunner", local_runner)
        patch.setattr(experiments, "RestrictedContainerRunner", FixtureContainer)
        patch.setattr(development, "IndependentDevelopmentGrader", FixtureGrader)
        authority = checks.trusted_authority(root) | {"enabled": True}
        path = root / "new-synthetic-grant.json"
        path.write_text(json.dumps(authority))
        try:
            study = checks.run_authorized_study(
                path,
                root,
                candidate_credential=lambda: "synthetic",
                judgment_credential=lambda: "synthetic",
            )
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()
    assert study["failure"] is None, study
    return root, study, protocol, authority, expires_at


@pytest.fixture
def complete_study(complete_record, monkeypatch):
    # The two replacements the validator needs, put back for one case, and copies of the record.
    root, study, protocol, authority, expires_at = complete_record
    monkeypatch.setattr(checks, "read_protocol", lambda root=ROOT: copy.deepcopy(protocol))
    monkeypatch.setattr(
        checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, expires_at)
    )
    return copy.deepcopy(study), copy.deepcopy(protocol), copy.deepcopy(authority), root


CALIBRATION = "Q12/Q13 family-specific empirical calibration unresolved"
EXECUTION = "execution endpoint/configuration differs from trusted official adapter"
NAVIGATION = "navigation endpoint/configuration differs from trusted official adapter"
MALFORMED = "malformed or incomplete linked study"
PROVENANCE = "study provenance or authority mismatch"
OUTCOME = "missing independent execution/outcome provenance"
UNAUTHENTICATED = "provider receipts are not authenticated: nothing proves a provider wrote them"
BASE = {CALIBRATION, EXECUTION, NAVIGATION, UNAUTHENTICATED}
# The whole set of reasons the validator gives today for each case on the complete record.
EXPECTED = {
    None: BASE,
    "origin": BASE | {PROVENANCE},
    "authority": BASE | {PROVENANCE},
    "membership": {
        CALIBRATION,
        NAVIGATION,
        UNAUTHENTICATED,
        "study membership mismatch",
        "candidate calls omitted from paired outcomes",
        "uncertainty differs from independently derived paired groups",
        "navigation calls omitted from total objective overhead/cost",
    },
    "lineage": BASE
    | {
        "missing authoritative discovery/task lineage",
        "actual navigation/task record differs from frozen authoritative lineage",
    },
    "configuration": BASE | {"executed configuration differs from actual route"},
    "baseline": BASE
    | {
        "missing applicable paired baseline",
        "candidate calls omitted from paired outcomes",
        "uncertainty differs from independently derived paired groups",
    },
    "grader": BASE | {OUTCOME},
    "output": BASE | {OUTCOME},
    "overhead": BASE | {"omitted overhead"},
    "unknown": BASE
    | {
        "objective cost/time differs from actual recorded measurements",
        "required objective telemetry unknown or invalid",
        "required objective telemetry unknown",
    },
    "scripted": BASE | {"unverified actual navigation or exposure"},
    "reservation": BASE | {"unbound whole-study durable ledger"},
    "refund": BASE | {"invalid whole-study reservation or uncertainty"},
    "holdout": BASE | {OUTCOME},
    "unblinded": BASE | {PROVENANCE},
    "executor_only": {CALIBRATION, NAVIGATION, UNAUTHENTICATED, MALFORMED},
    "authority_field": BASE
    | {
        "new trusted study authority differs from bounded preview",
        "immutable exposure/source/grant mismatch",
        PROVENANCE,
        "invalid whole-study reservation or uncertainty",
    },
    "directory_outside": {CALIBRATION, "study directory outside authoritative grant"},
    "artifact_bytes": {CALIBRATION, NAVIGATION, "changed immutable artifact"},
    "artifact_path_outside": {CALIBRATION, NAVIGATION, "artifact outside immutable study"},
    "actual_arm_omitted": BASE
    | {
        "missing applicable paired baseline",
        "candidate calls omitted from paired outcomes",
        "navigation calls omitted from total objective overhead/cost",
        MALFORMED,
    },
}


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "origin",
        "authority",
        "membership",
        "lineage",
        "configuration",
        "baseline",
        "grader",
        "output",
        "overhead",
        "unknown",
        "scripted",
        "reservation",
        "refund",
        "holdout",
        "unblinded",
        "executor_only",
    ],
)
def test_linked_study_rejects_provenance_configuration_overhead_and_executor_substitutes(
    complete_study, fault
):
    study, protocol, authority, root = complete_study
    row = study["cases"][0]
    arm = row["arms"]["actual_discovery_route"]
    if fault == "origin":
        study["origin"] = "software_only_scripted_observer"
    elif fault == "authority":
        study["authority_digest"] = "wrong"
    elif fault == "membership":
        study["cases"].pop()
    elif fault == "lineage":
        row["decision"]["details"]["discovery_ref"] = None
    elif fault == "configuration":
        row["applied_configuration_digest"] = "wrong"
    elif fault == "baseline":
        row["arms"].pop("no_guidance")
    elif fault == "grader":
        arm["independent_grader_revision"] = "candidate-self-report"
    elif fault == "output":
        arm["output_digest"] = "wrong"
    elif fault == "overhead":
        arm["measurements"]["total"] = 0
    elif fault == "unknown":
        arm["measurements"]["raw_cost"] = None
    elif fault == "scripted":
        row["judgment_origin"] = "scripted"
    elif fault == "reservation":
        study["reservation_ledger"]["judgment_attempts"] += 1
    elif fault == "refund":
        study["reservation_ledger"]["uncertain_refunded"] = True
    elif fault == "holdout":
        arm["split"] = "release_holdout"
    elif fault == "unblinded":
        study["identities_blinded"] = False
    elif fault == "executor_only":
        row.pop("discovery")
    assert set(checks.validate_study(study, protocol, authority, root)) == EXPECTED[fault]


@pytest.mark.parametrize(
    "refusal",
    [
        "authority_field",
        "directory_outside",
        "artifact_bytes",
        "artifact_path_outside",
        "actual_arm_omitted",
    ],
)
def test_each_refusal_of_a_complete_record_gives_todays_reasons(complete_study, refusal):
    study, protocol, authority, root = complete_study
    studies = root / "evidence/EXPERIMENT/studies"
    if refusal == "authority_field":
        changed = authority | {"total_spend_microusd": authority["total_spend_microusd"] + 1}
        errors = checks.validate_study(study, protocol, changed, root)
    elif refusal == "directory_outside":
        # Nothing is at the outside path: the directory is refused before anything is read.
        study["study_id"] = "../elsewhere/" + study["study_id"]
        errors = checks.validate_study(study, protocol, authority, root)
    elif refusal == "artifact_bytes":
        artifact = studies / study["study_id"] / study["artifacts"]["lineage"]["path"]
        original = artifact.read_bytes()
        try:
            artifact.write_bytes(original + b"\n")
            errors = checks.validate_study(study, protocol, authority, root)
        finally:
            artifact.write_bytes(original)
    elif refusal == "artifact_path_outside":
        reference = study["artifacts"]["lineage"]
        reference["path"] = "../" + reference["path"]
        errors = checks.validate_study(study, protocol, authority, root)
    else:
        study["cases"][0]["arms"].pop("actual_discovery_route")
        errors = checks.validate_study(study, protocol, authority, root)
    assert set(errors) == EXPECTED[refusal]


@pytest.mark.parametrize(
    "field,value",
    [
        ("quality_floor", -1),
        ("confidence", float("nan")),
        ("minimum_pairs", True),
        ("practical_equivalence", 2),
        ("quality_floor", 10**400),
    ],
)
def test_calibration_rejects_invalid_non_null_values(field, value):
    protocol = copy.deepcopy(checks.read_protocol())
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
    protocol["calibration"]["implementation"][field] = value
    assert "invalid preregistered calibration: implementation" in checks.calibration_errors(
        protocol
    )


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), True, None, 10**400])
def test_required_telemetry_cannot_be_negative_nonfinite_boolean_or_unknown(value):
    measured = {
        "discovery": 1,
        "routing": 1,
        "execution": 1,
        "grading": 1,
        "total": 4,
        "raw_cost": value,
        "tokens": {key: {"value": 0} for key in ("input", "output", "cached_input")},
    }
    assert checks.telemetry_errors(measured)


def test_critical_regression_is_observed_but_missing_outcome_remains_unknown():
    protocol = checks.read_protocol()
    actual = {
        "quality": 0,
        "critical_checks": {"critical": False},
        "measurements": {"raw_cost": 0.1, "total": 1},
    }
    baseline = {
        "quality": 1,
        "critical_checks": {"critical": True},
        "measurements": {"raw_cost": 0.1, "total": 1},
    }
    rows = [
        {
            "family": "review",
            "related_group": "one",
            "arms": {"actual_discovery_route": actual, "fixed_default": baseline},
        }
    ]
    assert any(
        "additional measured critical failure" in error
        for error in checks.paired_analysis(rows, protocol)[1]
    )
    actual.update(quality=None, critical_checks={})
    errors = checks.paired_analysis(rows, protocol)[1]
    assert "paired outcome unknown" in errors
    assert not any("additional measured critical failure" in error for error in errors)


@pytest.mark.parametrize(
    "case", ["october_enabled", "future_expiry", "disabled", "not_json", "no_file"]
)
def test_the_driver_refuses_every_authority_before_a_credential_a_directory_or_a_request(
    tmp_path, monkeypatch, case
):
    # Nothing in checks is replaced. The script accepts no authority, whatever the file holds.
    import socket

    future = (
        checks.datetime.fromtimestamp(time.time() + 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    october = synthetic_authority(ROOT, "2026-10-15T00:00:00Z") | {
        "authorization_revision": "discovery-development-new-20261009-v1",
        "study_id": "discovery-development-proposed-20261009-v1",
    }
    path = tmp_path / "authority.json"
    if case == "october_enabled":
        path.write_text(json.dumps(october))
    elif case == "future_expiry":
        path.write_text(json.dumps(synthetic_authority(ROOT, future)))
    elif case == "disabled":
        path.write_text(json.dumps(october | {"enabled": False}))
    elif case == "not_json":
        path.write_text("not json {")

    def forbidden():
        pytest.fail("credential callback must not run while no authority is accepted")

    def no_connection(*args, **kwargs):
        pytest.fail("no connection may be opened while no authority is accepted")

    monkeypatch.setattr(socket.socket, "connect", no_connection)
    with pytest.raises(ValueError, match="^" + NO_AUTHORITY + "$"):
        checks.run_authorized_study(
            path, tmp_path, candidate_credential=forbidden, judgment_credential=forbidden
        )
    assert not (tmp_path / "evidence").exists()


def test_nothing_of_an_authority_is_written_in_the_script():
    assert checks.trusted_authority(ROOT) is None
    assert not hasattr(checks, "authority_preview")
    text = (ROOT / "scripts/verify_discovery_calibration.py").read_text()
    for value in (
        "2026-10-15T00:00:00Z",
        "jevdrill-public-development-20261009-v1",
        "discovery-development-new-20261009-v1",
        "discovery-development-proposed-20261009-v1",
        "sha256:70af8b01bcbd3a008522f36ea07b679f14f9ad3fb721868cf0cc3f80b7e3f958",
        '"max_candidate_calls": 60',
        '"max_judgment_calls": 768',
        '"candidate_spend_microusd": 26000000',
        '"judgment_spend_microusd": 2200000',
        '"total_spend_microusd": 28200000',
    ):
        assert value not in text, value


def test_an_expired_test_authority_is_refused_before_a_credential_or_a_directory(
    tmp_path, monkeypatch
):
    import socket

    for name in (
        checks.PROTOCOL,
        "tests/contracts/fixtures/discovery.json",
        "tests/contracts/fixtures/route-application.json",
    ):
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    expired = (
        checks.datetime.fromtimestamp(time.time() - 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    monkeypatch.setattr(
        checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, expired)
    )
    authority = checks.trusted_authority(tmp_path)
    assert checks.authority_errors(authority, tmp_path) == []
    assert checks.authority_errors(authority, tmp_path, dispatch=True) == [
        "new study authority expired"
    ]
    path = tmp_path / "expired-test-authority.json"
    path.write_text(json.dumps(authority))

    def forbidden():
        pytest.fail("credential callback must not run under an expired authority")

    def no_connection(*args, **kwargs):
        pytest.fail("no connection may be opened under an expired authority")

    monkeypatch.setattr(socket.socket, "connect", no_connection)
    with pytest.raises(ValueError, match="^new study authority expired$"):
        checks.run_authorized_study(
            path, tmp_path, candidate_credential=forbidden, judgment_credential=forbidden
        )
    assert not (tmp_path / "evidence").exists()


def test_no_record_validates_while_no_authority_is_accepted(complete_record):
    root, study, protocol, authority, _ = complete_record
    errors = checks.validate_study(copy.deepcopy(study), protocol, authority, root)
    assert set(errors) == BASE | {NO_AUTHORITY}


@pytest.mark.parametrize(
    "value", [10**400, float("nan")], ids=["integer_too_large", "not_a_number"]
)
def test_a_malformed_authority_is_reported_and_does_not_raise(complete_study, value):
    study, protocol, authority, root = complete_study
    authority["max_judgment_calls"] = value
    errors = checks.validate_study(study, protocol, authority, root)
    assert set(errors) == {CALIBRATION, MALFORMED}


def test_a_deeply_nested_accepted_authority_is_reported_and_does_not_raise(
    complete_study, monkeypatch
):
    study, protocol, authority, root = complete_study
    nested = []
    for _ in range(100_000):
        nested = [nested]
    authority["nested"] = nested
    monkeypatch.setattr(checks, "trusted_authority", lambda root=ROOT: authority)
    errors = checks.validate_study(study, protocol, authority, root)
    assert set(errors) == {CALIBRATION, MALFORMED}


@pytest.fixture
def private_study(complete_study, tmp_path):
    # The complete record in a directory of its own, for tests that rewrite its artifacts.
    study, protocol, authority, root = complete_study
    return study, protocol, authority, shutil.copytree(root, tmp_path / "record")


def rewrite_artifact(root, study, name, change):
    """Change one artifact and recompute its digest, as a forger can."""
    reference = study["artifacts"][name]
    path = root / "evidence/EXPERIMENT/studies" / study["study_id"] / reference["path"]
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value))
    reference["sha256"] = checks.hashlib.sha256(path.read_bytes()).hexdigest()
    if name == "exposure":
        for row in study["cases"]:
            row["exposure_receipt_digest"] = checks.canonical_digest(value)
    return value


def test_a_loopback_record_with_recomputed_digests_is_refused_as_unauthenticated(
    private_study, tmp_path
):
    from jevdrill.integrations.development import DevelopmentJudge

    study, protocol, authority, root = private_study
    exposure = rewrite_artifact(root, study, "exposure", lambda value: None)
    official = DevelopmentJudge(
        tmp_path / "official-profile.db",
        scope=authority["scope"] | {"operation": "route"},
        authorization_revision=authority["authorization_revision"],
        max_calls=authority["max_judgment_calls"],
        total_spend_microusd=authority["judgment_spend_microusd"],
        deadline_ms=exposure["deadline_ms"],
        credential=lambda: pytest.fail("a forged digest needs no credential"),
        authorize=lambda _: False,
    ).revision

    def official_navigation(judgments):
        judgments["revision"] = official
        for call in judgments["calls"].values():
            call["configuration_digest"] = official

    resources = {resource["id"]: resource for resource in protocol["resources"]}

    def official_execution(worker):
        for job in worker.values():
            case = job["frozen_inputs"]["case"]
            prompts = []
            for plan in job["experiment"]["candidate_plans"]:
                texts = [
                    resources[ref["resource_id"]]["instructions"]
                    for ref in plan["required_guidance"] + plan["optional_guidance"]
                ]
                guidance = "\nAuthorized guidance:\n" + "\n".join(texts) if texts else ""
                prompts.append(case["prompt"] + guidance)
            job["config"] = checks.canonical_digest(
                {
                    "case": case,
                    "profiles": job["frozen_inputs"]["models"],
                    "image": authority["image_id"],
                    "url": "https://api.openai.com/v1",
                    "execution_mode": "deferred",
                    "prompts": prompts,
                }
            )

    rewrite_artifact(root, study, "judgments", official_navigation)
    rewrite_artifact(root, study, "worker", official_execution)
    for row in study["cases"]:
        row["judgment_configuration_digest"] = official
    # Everything the record names and hashes now agrees. Only the missing proof refuses it.
    assert set(checks.validate_study(study, protocol, authority, root)) == {
        CALIBRATION,
        UNAUTHENTICATED,
    }


def test_a_deeply_nested_artifact_is_reported_and_does_not_raise(private_study):
    study, protocol, authority, root = private_study
    reference = study["artifacts"]["lineage"]
    content = b"[" * 200_000
    directory = root / "evidence/EXPERIMENT/studies" / study["study_id"]
    (directory / reference["path"]).write_bytes(content)
    reference["sha256"] = checks.hashlib.sha256(content).hexdigest()
    errors = checks.validate_study(study, protocol, authority, root)
    assert set(errors) == {CALIBRATION, NAVIGATION, MALFORMED}


def test_a_rate_too_large_to_multiply_is_reported_and_does_not_raise(private_study):
    study, protocol, authority, root = private_study

    def huge_rate(worker):
        for job in worker.values():
            for profile in job["frozen_inputs"]["models"]:
                profile["input_rate"] = "1e999999999"

    rewrite_artifact(root, study, "worker", huge_rate)
    errors = checks.validate_study(study, protocol, authority, root)
    assert set(errors) == {CALIBRATION, NAVIGATION, UNAUTHENTICATED, MALFORMED}


EXPIRED = "study exposed after its authority expired"
FUTURE = "study exposure is later than the clock"
DEADLINE = "study deadline does not follow from its exposure and authority"
RESERVATION = "provider reservation outside the study's authorized time"


def admitted_at_ms(root, study):
    """When the record's one provider reservation was made."""
    directory = root / "evidence/EXPERIMENT/studies" / study["study_id"]
    [job] = checks.read_artifact(directory, study["artifacts"]["controller"]).values()
    return job["record"]["admitted_at_ms"]


def stop_clock(monkeypatch, seconds):
    class Stopped(checks.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(seconds, tz)

    monkeypatch.setattr(checks, "datetime", Stopped)


@pytest.mark.parametrize(
    "fault,reasons",
    [
        ("exposed_in_the_future", {FUTURE, RESERVATION}),
        ("exposed_long_before_its_reservations", {RESERVATION}),
        ("deadline_extended", {DEADLINE}),
        ("deadline_before_a_reservation", {RESERVATION}),
    ],
)
def test_a_record_whose_times_do_not_fit_its_authority_says_so(private_study, fault, reasons):
    study, protocol, authority, root = private_study

    def change(exposure):
        if fault == "deadline_extended":
            exposure["deadline_ms"] += 60_000
            return
        if fault == "deadline_before_a_reservation":
            exposure["deadline_ms"] = admitted_at_ms(root, study)
            return
        seconds = 1800 if fault == "exposed_in_the_future" else -7200
        exposed = checks.datetime.fromisoformat(exposure["exposed_at"])
        exposure["exposed_at"] = checks.datetime.fromtimestamp(
            exposed.timestamp() + seconds, checks.UTC
        ).isoformat()
        exposure["deadline_ms"] += seconds * 1000

    rewrite_artifact(root, study, "exposure", change)
    assert set(checks.validate_study(study, protocol, authority, root)) == BASE | reasons


def test_a_record_made_after_its_authority_expired_says_so(private_study, monkeypatch):
    study, protocol, _, root = private_study
    expired = (
        checks.datetime.fromtimestamp(time.time() - 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    monkeypatch.setattr(
        checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, expired)
    )
    authority = checks.trusted_authority(root)
    rewrite_artifact(root, study, "exposure", lambda value: value.update(authority=authority))
    digest = checks.canonical_digest(authority)
    study["authority_digest"] = study["reservation_ledger"]["authority_digest"] = digest
    assert set(checks.validate_study(study, protocol, authority, root)) == BASE | {
        EXPIRED,
        RESERVATION,
    }


def test_a_record_stays_checkable_after_its_authority_expires(complete_study, monkeypatch):
    # The study ran inside its authority's time; only the check runs later.
    study, protocol, authority, root = complete_study
    stop_clock(monkeypatch, checks.datetime.fromisoformat(authority["expires_at"]).timestamp() + 60)
    assert set(checks.validate_study(study, protocol, authority, root)) == BASE


@pytest.mark.parametrize("offset_ms,reasons", [(-2, {RESERVATION}), (2, set())])
def test_a_reservation_later_than_the_clock_says_so(
    complete_study, monkeypatch, offset_ms, reasons
):
    # Exposure comes before discovery and routing, so the clock stands after it in both cases.
    study, protocol, authority, root = complete_study
    stop_clock(monkeypatch, (admitted_at_ms(root, study) + offset_ms) / 1000)
    assert set(checks.validate_study(study, protocol, authority, root)) == BASE | reasons


def tracked(root):
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "tests"], check=True)


@pytest.mark.parametrize("literal_pathspecs", [False, True])
def test_an_untracked_source_file_is_named_when_the_source_differs(
    private_study, monkeypatch, literal_pathspecs
):
    study, protocol, authority, root = private_study
    if literal_pathspecs:
        monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    tracked(root)
    (root / "src").mkdir()
    (root / ".gitignore").write_text("src/ignored.py\n")
    (root / "src/ignored.py").write_text("ignored = True\n")
    (root / "src/local.py").write_text("local = True\n")
    (root / "notes.txt").write_text("not a source file\n")
    # A repository of its own inside this one: its index holds the file, this one's does not.
    nested = root / "src/nested"
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    (nested / "inner.py").write_text("inner = True\n")
    subprocess.run(["git", "-C", str(nested), "add", "inner.py"], check=True)
    names = "src/ignored.py, src/local.py, src/nested/inner.py"
    assert set(checks.validate_study(study, protocol, authority, root)) == BASE | {
        "study source changed",
        "immutable exposure/source/grant mismatch",
        "new trusted study authority differs from bounded preview",
        "untracked files counted in the source digest: " + names,
    }


@pytest.fixture
def ready_driver(tmp_path, monkeypatch):
    """The driver with a current test authority. Building the judge, the first thing that could
    call a provider, fails the test, and the container check is a stand-in: no Docker runs."""
    from jevdrill.integrations import development

    root = tmp_path / "tree"
    for name in (
        checks.PROTOCOL,
        "tests/contracts/fixtures/discovery.json",
        "tests/contracts/fixtures/route-application.json",
    ):
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    current = (
        checks.datetime.fromtimestamp(time.time() + 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    monkeypatch.setattr(
        checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, current)
    )
    monkeypatch.setattr(
        development, "DevelopmentJudge", lambda *a, **k: pytest.fail("the driver went on")
    )
    monkeypatch.setattr(development.DevelopmentRunner, "_runtime", lambda self: None)

    def run(candidate=lambda: "synthetic", judgment=lambda: "synthetic"):
        path = tmp_path / "test-authority.json"
        path.write_text(json.dumps(checks.trusted_authority(root)))
        try:
            return checks.run_authorized_study(
                path, root, candidate_credential=candidate, judgment_credential=judgment
            )
        finally:
            # A refusal here leaves the grant unused.
            assert not (root / "evidence").exists()

    return run, root


@pytest.mark.parametrize(
    "error,reason",
    [
        ("contract", "development_container_unavailable"),
        ("missing_docker", "FileNotFoundError"),
        ("timeout", "TimeoutExpired"),
    ],
)
def test_the_driver_checks_the_container_before_the_first_provider_call(
    ready_driver, monkeypatch, error, reason
):
    from jevdrill.contracts import ContractError
    from jevdrill.integrations import development

    raised = {
        "contract": ContractError("development_container_unavailable"),
        "missing_docker": FileNotFoundError("docker"),
        "timeout": subprocess.TimeoutExpired("docker", 2),
    }[error]

    def unavailable(self):
        raise raised

    monkeypatch.setattr(development.DevelopmentRunner, "_runtime", unavailable)
    with pytest.raises(ValueError, match="^study container unavailable: " + reason + "$"):
        ready_driver[0]()


@pytest.mark.parametrize("name", ["candidate", "judgment"])
@pytest.mark.parametrize("value", ["", "  ", None, KeyError("private text")])
def test_the_driver_needs_both_credentials_before_the_first_provider_call(
    ready_driver, name, value
):
    def credential():
        if isinstance(value, Exception):
            raise value
        return value

    with pytest.raises(ValueError, match="^study " + name + " credential missing or empty$"):
        ready_driver[0](**{name: credential})


def test_an_authority_that_expires_during_the_checks_makes_no_directory(ready_driver, monkeypatch):
    from jevdrill.integrations import development

    later = time.time() + 7200
    monkeypatch.setattr(
        development.DevelopmentRunner, "_runtime", lambda self: stop_clock(monkeypatch, later)
    )
    with pytest.raises(ValueError, match="^new study authority expired$"):
        ready_driver[0]()


def test_the_driver_refuses_an_untracked_source_file_by_name(ready_driver):
    run, root = ready_driver
    tracked(root)
    subprocess.run(["git", "-C", str(root), "add", "research"], check=True)
    (root / "src").mkdir()
    (root / "src/local.py").write_text("local = True\n")

    def forbidden():
        pytest.fail("credential callback must not run for a source nobody else can check")

    with pytest.raises(
        ValueError, match="^untracked files counted in the source digest: src/local.py$"
    ):
        run(forbidden, forbidden)


@pytest.mark.parametrize("which", ["record", "authority"])
@pytest.mark.parametrize(
    "content",
    [b"not json {", b"\xff\xfe", b"[" * 200_000, None],
    ids=["not_json", "not_utf8", "nested", "absent"],
)
def test_an_unreadable_file_is_reported_blocked_and_does_not_raise(
    tmp_path, monkeypatch, capsys, which, content
):
    record = tmp_path / "study.json"
    authority = tmp_path / "evidence/EXPERIMENT/study-authorization.json"
    authority.parent.mkdir(parents=True)
    record.write_text("{}")
    authority.write_text("{}")
    target = record if which == "record" else authority
    if content is not None:
        target.write_bytes(content)
    elif which == "record":
        target.unlink()
    else:
        target.write_text("null")
    monkeypatch.setattr(checks, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["verify", "--study", str(record)])
    assert checks.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "blocked"
    expected = "study " + which + " file cannot be read as JSON"
    if which == "authority" and content is None:
        expected = "new study authority missing"
    assert expected in report["errors"]


def test_recorded_database_uri_encodes_delimiters_and_closes_reader(tmp_path):
    import sqlite3

    path = tmp_path / "records # % &.db"
    database = sqlite3.connect(path)
    database.execute("CREATE TABLE records (identity TEXT, payload TEXT)")
    database.execute("INSERT INTO records VALUES (?,?)", ("observed", '{"known":1}'))
    database.commit()
    database.close()
    assert checks.database_payloads(path, "records", "identity", "payload") == {
        "observed": {"known": 1}
    }
    path.rename(path.with_name("reader-closed.db"))


def record_raising_calls(monkeypatch, *calls):
    """Wrap each (owner, name) and list what it raised, for this test's own output (#288).

    The driver stores only an exception's class name, so its record cannot say which call ran past
    its deadline. That rule stands: this list is never written to the study."""
    raised = []

    def wrap(owner, name):
        original = getattr(owner, name)

        def call(*args, **kwargs):
            started = time.monotonic()
            try:
                return original(*args, **kwargs)
            except Exception as error:
                seconds = round(time.monotonic() - started, 2)
                raised.append(f"{owner.__name__}.{name} after {seconds} s: {error!r}")
                raise

        monkeypatch.setattr(owner, name, call)

    for owner, name in calls:
        wrap(owner, name)
    return raised


@pytest.mark.parametrize(
    "case_index,fault",
    [
        (0, None),
        (3, None),
        (3, "omitted"),
        (3, "substituted"),
        (3, "extra"),
        (3, "optional"),
        (3, "no_guidance"),
        (3, "fixed_default"),
        (3, "cheapest_feasible"),
    ],
)
def test_guarded_driver_records_five_distinct_arms_with_loopback_and_explicit_fixture_runtime(
    tmp_path, monkeypatch, case_index, fault
):
    import threading
    from http.server import BaseHTTPRequestHandler

    from jevdrill.integrations import development, experiments
    from tests.loopback import ThreadingLoopbackHTTPServer

    protocol = copy.deepcopy(checks.read_protocol())
    protocol["cases"] = [protocol["cases"][case_index]]
    for name in ("discovery.json", "route-application.json"):
        destination = tmp_path / "tests/contracts/fixtures" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "tests/contracts/fixtures" / name, destination)
    monkeypatch.setattr(checks, "read_protocol", lambda root=ROOT: copy.deepcopy(protocol))
    expires_at = (
        checks.datetime.fromtimestamp(time.time() + 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    monkeypatch.setattr(
        checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, expires_at)
    )
    state = {"candidate_calls": 0, "judgment_calls": 0, "prompts": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("systemone"):
                state["judgment_calls"] += 1
                body = {
                    "model": "jev-1.13.0",
                    "answers": {"result": {"type": "noul", "noul": 0.9}},
                    "usage": {"input_tokens": 100, "output_tokens": 1},
                }
            else:
                state["candidate_calls"] += 1
                state["prompts"].append(request["messages"])
                body = {
                    "id": "synthetic",
                    "model": request["model"],
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": protocol["cases"][0]["reference_program"],
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
                }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

    server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    original_judge, original_runner = development.DevelopmentJudge, development.DevelopmentRunner
    original_grader = development.IndependentDevelopmentGrader

    def local_judge(*args, **kwargs):
        return original_judge(*args, **kwargs, base_url=url)

    def local_runner(*args, **kwargs):
        runner = original_runner(*args, **kwargs, base_url=url)
        runner._runtime = lambda: None
        return runner

    class FixtureContainer(experiments.RestrictedContainerRunner):
        def evaluate(self, source, inputs, deadline, **kwargs):
            return {
                "status": "completed",
                "answers": protocol["cases"][0]["expected"]["results"],
                "inputs_unchanged": True,
            }

        def cleanup(self, run_id):
            pass

    class FixtureGrader(original_grader):
        def grade(self, key, outputs):
            from types import SimpleNamespace

            with monkeypatch.context() as context:
                context.setattr(development, "sys", SimpleNamespace(platform="linux"))
                return super().grade(key, outputs)

    monkeypatch.setattr(development, "DevelopmentJudge", local_judge)
    monkeypatch.setattr(development, "DevelopmentRunner", local_runner)
    monkeypatch.setattr(experiments, "RestrictedContainerRunner", FixtureContainer)
    monkeypatch.setattr(development, "IndependentDevelopmentGrader", FixtureGrader)
    if fault:
        original_route = checks.Application.route

        def alter_guidance(app, payload):
            arm = (
                payload.get("request", {})
                .get("envelope", {})
                .get("idempotency_key", "")
                .split(":")[-1]
            )
            if arm == (
                fault
                if fault in {"no_guidance", "fixed_default", "cheapest_feasible"}
                else "simple_retrieval"
            ):
                payload = copy.deepcopy(payload)
                if fault == "omitted":
                    payload["request"]["active_guidance"] = []
                elif fault == "optional":
                    resource = payload["catalog"]["resources"][1]
                    extra = checks.reference(resource) | {
                        "role": "unexpected-optional",
                        "admission": resource["admission"],
                        "authority": "public-development-explicit-admission",
                        "task_id": payload["request"]["task_id"],
                        "token_count": None,
                    }
                    for candidate in payload["inventory"]["candidates"]:
                        candidate.update(guidance_options=[extra], quality_sufficient=None)
                else:
                    resource = payload["catalog"]["resources"][1]
                    ref = checks.reference(resource) | {
                        "role": "unexpected-required",
                        "admission": resource["admission"],
                        "authority": "public-development-explicit-admission",
                        "task_id": payload["request"]["task_id"],
                        "token_count": None,
                    }
                    if fault == "extra":
                        payload["request"]["active_guidance"].append(ref)
                    else:
                        payload["request"]["active_guidance"] = [ref]
            return original_route(app, payload)

        monkeypatch.setattr(checks.Application, "route", alter_guidance)
        if fault == "optional":
            original_prepare = checks.Application._prepare

            def require_optional(app, request, *args):
                prepared = original_prepare(app, request, *args)
                if request["envelope"]["idempotency_key"].endswith(":simple_retrieval"):
                    return [row for row in prepared if row["optional_guidance"]]
                return prepared

            monkeypatch.setattr(checks.Application, "_prepare", require_optional)
    from jevdrill.experiments import Experiments

    # Every product call the driver makes for a case, wrapped last so that a fault above is inside.
    raised = record_raising_calls(
        monkeypatch,
        (checks.Application, "discover"),
        (checks.Application, "route"),
        (Experiments, "handle"),
        (Experiments, "execute"),
        (original_judge, "_call"),
        (original_runner, "run"),
        (original_runner, "_complete"),
        (original_runner, "retained_observations"),
        (FixtureGrader, "grade"),
        (checks, "database_payloads"),
    )
    authority = checks.trusted_authority(tmp_path) | {"enabled": True}
    path = tmp_path / "new-synthetic-grant.json"
    path.write_text(json.dumps(authority))
    try:
        study = checks.run_authorized_study(
            path,
            tmp_path,
            candidate_credential=lambda: "synthetic",
            judgment_credential=lambda: "synthetic",
        )
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
    assert study["failure"] is None, (raised, study)
    assert raised == []
    assert len(study["cases"]) == 1
    assert len(study["cases"][0]["arms"]) == state["candidate_calls"] == 5
    assert study["reservation_ledger"]["candidate_attempts"] == 5
    assert study["reservation_ledger"]["judgment_attempts"] == state["judgment_calls"]
    assert study["reservation_ledger"]["reserved_microusd"] >= 5 * 104963
    errors = checks.validate_study(study, protocol, authority, tmp_path)
    baseline_error = "baseline does not implement its preregistered selection condition"
    expected_errors = {
        "Q12/Q13 family-specific empirical calibration unresolved",
        "execution endpoint/configuration differs from trusted official adapter",
        "navigation endpoint/configuration differs from trusted official adapter",
        UNAUTHENTICATED,
    }
    if fault:
        expected_errors.add(baseline_error)
    assert set(errors) == expected_errors
    case = protocol["cases"][0]
    directory = tmp_path / "evidence/EXPERIMENT/studies" / authority["study_id"]
    retrieval = study["cases"][0]["arms"]["simple_retrieval"]
    evidence = checks.read_artifact(directory, retrieval["artifact"])
    plan = evidence["decision"]["execution_plan"]
    selected = plan["required_guidance"] + plan["optional_guidance"]
    expected_ids = [
        resource["id"] for resource in protocol["resources"] if resource["id"] in case["objective"]
    ][:2]
    if fault == "substituted":
        assert [ref["resource_id"] for ref in selected] == [protocol["resources"][1]["id"]]
    elif fault == "extra":
        assert [ref["resource_id"] for ref in selected] == expected_ids + [
            protocol["resources"][1]["id"]
        ]
    elif fault == "optional":
        assert [ref["resource_id"] for ref in plan["required_guidance"]] == expected_ids
        assert [ref["resource_id"] for ref in plan["optional_guidance"]] == [
            protocol["resources"][1]["id"]
        ]
    else:
        assert [ref["resource_id"] for ref in selected] == (
            [] if fault == "omitted" else expected_ids
        )
    if not fault:
        assert bool(retrieval["judgment_call_ids"]) == bool(expected_ids)
        assert study["cases"][0]["arms"]["no_guidance"]["judgment_call_ids"] == []
        assert study["cases"][0]["arms"]["fixed_default"]["judgment_call_ids"] == []
        assert study["cases"][0]["arms"]["cheapest_feasible"]["judgment_call_ids"] == []
    if selected and not fault:
        instructions = [
            resource["instructions"]
            for resource in protocol["resources"]
            if resource["id"] in expected_ids
        ]
        assert any(
            all(text in json.dumps(prompt) for text in instructions) for prompt in state["prompts"]
        )
    for arm in study["cases"][0]["arms"].values():
        count = len(arm["judgment_call_ids"])
        assert arm["measurements"]["tokens"] == {
            "input": {"value": 100 + 100 * count},
            "output": {"value": 10 + count},
            "cached_input": {"missing_reason": "not_reported"},
        }
    if case_index == 0 and fault is None:
        for name in ("discovery.json", "route-application.json"):
            fixture = tmp_path / "tests/contracts/fixtures" / name
            original = fixture.read_bytes()
            fixture.write_bytes(original + b"\n")
            assert set(checks.validate_study(study, protocol, authority, tmp_path)) == (
                expected_errors
                | {
                    "study source changed",
                    "immutable exposure/source/grant mismatch",
                    "new trusted study authority differs from bounded preview",
                }
            )
            fixture.write_bytes(original)
        assert set(checks.validate_study(study, protocol, authority, tmp_path)) == expected_errors
    # A record whose numbers cannot be summed as floats, or that holds a list where a mapping
    # belongs, is reported as malformed. Neither raises out of the validator.
    for damage in (
        lambda arm: arm["measurements"].update(discovery=10**308, routing=10**308),
        lambda arm: arm.update(critical_checks=["not a mapping"]),
    ):
        damaged = copy.deepcopy(study)
        damage(damaged["cases"][0]["arms"]["no_guidance"])
        assert "malformed or incomplete linked study" in checks.validate_study(
            damaged, protocol, authority, tmp_path
        )
    genuine = set(checks.validate_study(study, protocol, authority, tmp_path))
    arm = study["cases"][0]["arms"]["actual_discovery_route"]
    arm["configuration_digest"] = "forged"
    # A digest that matches no stored plan keeps its own reasons; it is not read as malformed.
    assert set(checks.validate_study(study, protocol, authority, tmp_path)) == genuine | {
        "actual arm configuration unlinked",
        "immutable configuration/provider/grading mismatch",
        "candidate calls omitted from paired outcomes",
        "navigation calls omitted from total objective overhead/cost",
    }


def test_study_validator_rejects_changed_judgment_template_configuration(tmp_path, monkeypatch):
    from jevdrill.integrations import jev
    from jevdrill.integrations.development import DevelopmentJudge

    expires_at = (
        checks.datetime.fromtimestamp(time.time() + 3600, checks.UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    monkeypatch.setattr(
        checks, "trusted_authority", lambda root=ROOT: synthetic_authority(root, expires_at)
    )
    authority = checks.trusted_authority(ROOT)
    frozen = {"deadline_ms": int(time.time() * 1000) + 10000}
    judge = DevelopmentJudge(
        tmp_path / "official-profile.db",
        scope=authority["scope"] | {"operation": "route"},
        authorization_revision=authority["authorization_revision"],
        max_calls=authority["max_judgment_calls"],
        total_spend_microusd=authority["judgment_spend_microusd"],
        deadline_ms=frozen["deadline_ms"],
        credential=lambda: pytest.fail("offline profile check requested credentials"),
        authorize=lambda _: True,
    )
    artifacts = {
        "exposure": frozen,
        "worker": {},
        "controller": {},
        "judgments": {"revision": judge.revision},
        "lineage": {},
    }
    study = {"study_id": authority["study_id"], "artifacts": {key: key for key in artifacts}}
    monkeypatch.setattr(checks, "read_artifact", lambda directory, name: artifacts[name])
    error = "navigation endpoint/configuration differs from trusted official adapter"
    original_errors = checks.validate_study(study, checks.read_protocol(), authority)
    assert "malformed or incomplete linked study" in original_errors
    assert error not in original_errors
    original = jev.candidate_request_shape
    monkeypatch.setattr(
        jev,
        "candidate_request_shape",
        lambda task, candidate: original(task + " amended", candidate),
    )
    changed_errors = checks.validate_study(study, checks.read_protocol(), authority)
    assert set(changed_errors) == set(original_errors) | {error}


@pytest.mark.parametrize("judgment_output", [10, 0, None])
def test_objective_tokens_maps_navigation_counters_without_inventing_cached_usage(judgment_output):
    def measurement(name, value):
        return {"metric_id": name, "measurement_value": {"kind": "known", "value": value}}

    candidate = [
        measurement("input_tokens", 50),
        measurement("output_tokens", 5),
        measurement("cached_input_tokens", 2),
    ]
    judgment = [measurement("routing_input_tokens", 100)]
    judgment.append(
        measurement("routing_output_tokens", judgment_output)
        if judgment_output is not None
        else {
            "metric_id": "routing_output_tokens",
            "measurement_value": {"kind": "unknown", "reason": "not_reported"},
        }
    )
    assert checks.objective_tokens(candidate, [judgment]) == {
        "input": {"value": 150},
        "output": {"value": 5 + judgment_output}
        if judgment_output is not None
        else {"missing_reason": "not_reported"},
        "cached_input": {"missing_reason": "not_reported"},
    }


@pytest.mark.parametrize("value", [10**400, -(10**400)])
def test_an_integer_too_large_for_a_float_is_invalid_and_does_not_raise(value):
    assert checks.finite(value) is False
    assert checks.finite(value, 0, 1) is False


def test_source_digest_is_the_same_for_either_line_ending(tmp_path):
    digests = []
    for name, ending in (("lf", b"\n"), ("crlf", b"\r\n")):
        path = tmp_path / name / checks.PROTOCOL
        path.parent.mkdir(parents=True)
        path.write_bytes(ending.join([b"{", b'  "cases": []', b"}", b""]))
        digests.append(checks.source_digest(tmp_path / name))
    assert digests[0] == digests[1]


def test_source_digest_keys_use_forward_slashes():
    from pathlib import PureWindowsPath

    relative = PureWindowsPath("src", "jevdrill", "contracts.py")
    assert checks.source_key(relative) == "src/jevdrill/contracts.py"


def test_durations_too_large_to_add_are_invalid_and_do_not_raise():
    # Each value is finite, but their sum is too large for a float.
    measured = {
        "discovery": 10**308,
        "routing": 10**308,
        "execution": 1.0,
        "grading": 0,
        "total": 1,
        "raw_cost": 0.1,
        "tokens": {key: {"value": 0} for key in ("input", "output", "cached_input")},
    }
    assert checks.telemetry_errors(measured) == ["required objective telemetry unknown or invalid"]


def test_token_counts_too_large_to_add_are_refused_as_a_value_error():
    def measurement(name, value):
        return {"metric_id": name, "measurement_value": {"kind": "known", "value": value}}

    candidate = [measurement("input_tokens", 10**400)]
    judgment = [measurement("routing_input_tokens", 0.5)]
    with pytest.raises(ValueError, match="^token counts too large to add$"):
        checks.objective_tokens(candidate, [judgment])


def test_offline_reports_failed_when_a_call_runs_past_its_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(checks.tempfile, "tempdir", str(tmp_path))
    late = checks.read_protocol()["cases"][1]["id"]
    original = checks.Application.discover

    def discover(app, payload, *args, **kwargs):
        if payload["envelope"]["idempotency_key"] == late:
            raise TimeoutError("storage deadline expired")
        return original(app, payload, *args, **kwargs)

    monkeypatch.setattr(checks.Application, "discover", discover)
    report = checks.offline(ROOT)
    assert report["status"] == "failed"
    assert set(report) == {
        "schema_version",
        "origin",
        "status",
        "protocol_digest",
        "performance_claims",
        "produced_if_gates",
        "controls",
        "cases",
    }
    rows = {row["case_id"]: row for row in report["cases"]}
    assert len(rows) == 12
    assert rows[late]["selection_acceptable"] is False
    assert rows[late]["missing_reason"] == "a discovery or route call ran past its deadline"
    assert all(row["selection_acceptable"] for key, row in rows.items() if key != late)


def test_local_outputs_are_ignored_by_git():
    # Git ends a rule at a line feed and drops one carriage return before it. Read the same way.
    content = (ROOT / ".gitignore").read_bytes().decode()
    rules = [line.removesuffix("\r") for line in content.split("\n")]
    for rule in (
        "evidence/EXPERIMENT/discovery-offline.json",
        "evidence/EXPERIMENT/calibration-offline.json",
        "evidence/EXPERIMENT/studies/",
    ):
        assert rule in rules
    # A later "!" rule would take a path out of the ignore list again.
    assert not any(rule.startswith("!") for rule in rules)


def test_the_offline_workflow_is_pinned_read_only_and_uploads_only_its_own_reports():
    import yaml

    text = (ROOT / ".github/workflows/experiment.yml").read_text()
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"}
    # A job-level block would replace the read-only token for that job.
    assert list(workflow["jobs"]) == ["offline"]
    assert "permissions" not in workflow["jobs"]["offline"]
    assert "secrets." not in text and "_API_KEY" not in text
    assert "pull_request_target" not in text
    # A default or a step setting could run the removal somewhere other than the checkout's root.
    assert "working-directory" not in text
    steps = workflow["jobs"]["offline"]["steps"]
    for step in steps:
        if "uses" in step:
            action, _, revision = step["uses"].partition("@")
            assert len(revision) == 40 and set(revision) <= set("0123456789abcdef"), action
    commands = [step.get("run", "") for step in steps]
    reports = (
        "evidence/EXPERIMENT/discovery-offline.json evidence/EXPERIMENT/calibration-offline.json"
    )
    # The removal is the first thing after the checkout, and it is exactly this step.
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[1] == {"id": "clean", "run": "rm -f " + reports}
    offline = commands.index("uv run python scripts/verify_discovery_calibration.py --offline-only")
    benchmark = commands.index("uv run python scripts/verify_calibration_benchmark.py")
    assert 1 < offline < benchmark
    upload = next(i for i, step in enumerate(steps) if "upload-artifact@" in step.get("uses", ""))
    assert upload > benchmark
    # Only the upload has a condition. A condition on the removal or on a script could skip it.
    # The upload runs after a failed script, and never unless the removal succeeded.
    assert [index for index, step in enumerate(steps) if "if" in step] == [upload]
    assert steps[upload]["if"] == "always() && steps.clean.outcome == 'success'"
    assert steps[upload]["with"]["path"].split() == reports.split()
    assert steps[upload]["with"]["if-no-files-found"] == "error"
