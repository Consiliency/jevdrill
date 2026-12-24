import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


def analysis_request(scope, context=None, action="analyze"):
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


def test_analysis_batch_interval_objective_history_and_immutable_replay(tmp_path, monkeypatch):
    from jevdrill.contracts import canonical_digest
    from tests.analysis.test_observations import case, measurement, report

    app, scope, context, decision = case(tmp_path)
    usage = {"kind": "usage", "measurements": [measurement()]}
    report(app, scope, context, str(uuid4()), usage)
    raw = app.storage.learning_observations(scope)
    assert [o["measurements"] for o in raw] == [[measurement()]]
    request = analysis_request(scope)
    request["objectives"] = [decision["details"]["optimization_objective"]]
    before = canonical_digest(app.replay(scope, context["routing_decision_id"]))
    monkeypatch.setattr("jevdrill.application.time", lambda: 100)
    assert app.analyze(dict(request, minimum_batch=5))["status"] == "not_due"
    assert app.storage.latest_evidence(scope) is None
    monkeypatch.setattr("jevdrill.application.time", lambda: 161)
    first = app.analyze(dict(request, minimum_batch=5))
    assert first["status"] == "updated"
    # The interval trigger saved exactly what it answered, and a call that is not due saves nothing.
    assert app.storage.latest_evidence(scope) == (161, first)
    monkeypatch.setattr("jevdrill.application.time", lambda: 162)
    assert app.analyze(request)["status"] == "not_due"
    assert app.storage.latest_evidence(scope) == (161, first)
    original = request["objectives"][0]
    changed = dict(original, version="reclassified-v2", direction="maximize")
    request["objectives"] = [changed]
    second = app.analyze(request)
    assert second["status"] == "updated" and len(second["objective_history"]) == 2
    assert app.storage.latest_evidence(scope) == (162, second)
    # Reclassifying keeps both definitions as they were given, and the raw measurements.
    for history in (second["objective_history"], app.storage.objective_versions(scope)):
        assert sorted(history, key=canonical_digest) == sorted(
            [original, changed], key=canonical_digest
        )
    assert [a["objective"] for a in first["assessments"]] == [original]
    assert [a["objective"] for a in second["assessments"]] == [changed]
    assert app.storage.learning_observations(scope) == raw
    assert second["groups"] == first["groups"]
    assert all(a["classification"] == "insufficient_evidence" for a in second["assessments"])
    assert canonical_digest(app.replay(scope, context["routing_decision_id"])) == before


def test_analysis_credits_nothing_to_a_sibling_task_or_domain_that_was_not_observed(tmp_path):
    """Valid observations of one task say nothing of a sibling whose run was never reported, of
    another domain, or of a task analysis was never told of."""
    from tests.analysis.test_observations import case, measurement, report
    from tests.experiments.test_execution import seed_task

    app, scope, observed, decision = case(tmp_path)
    run = str(uuid4())
    finished = {"kind": "lifecycle", "event_type": "completed", "reason": None}
    finished["applied_plan_id"] = decision["execution_plan"]["execution_plan_id"]
    report(app, scope, observed, run, finished)
    report(app, scope, observed, run, {"kind": "usage", "measurements": [measurement()]}, 2)
    checks = {"kind": "evaluation", "check_results": {"test": True}, "measurements": []}
    checks.update(evaluator_ref=observed["evaluator_ref"], rubric_revision="v1")
    report(app, scope, observed, run, checks, 3)
    # Two siblings in the same scope, with a decision and no report: one of the same family, one
    # of another. A third task has a decision and was never given to analysis.
    unobserved = {}
    for family in ("implementation", "documentation"):
        app, sibling_scope, sibling, _ = case(tmp_path)
        assert sibling_scope == scope
        sibling["task_family"] = family
        with app.storage._connect(True) as connection:
            connection.execute(
                "UPDATE learning_context SET payload=? WHERE task=?",
                (app.storage._encode(sibling), sibling["task_id"]),
            )
        unobserved[sibling["task_id"]] = family
    unknown = str(uuid4())
    seed_task(app.storage, scope, unknown)

    request = analysis_request(scope)
    request["objectives"] = [decision["details"]["optimization_objective"]]
    result = app.analyze(request)
    assert result["status"] == "updated"
    credited = [
        g
        for g in result["groups"]
        if g["completed_count"] or g["accepted_count"] or g["retained_count"] or g["metrics"]
    ]
    assert len(credited) == 1
    assert [s["task_id"] for s in credited[0]["sources"]] == [observed["task_id"]]
    assert credited[0]["run_count"] == credited[0]["completed_count"] == 1
    others = [g for g in result["groups"] if g != credited[0]]
    assert {
        s["task_id"]: g["conditions"]["task_family"] for g in others for s in g["sources"]
    } == unobserved
    for group in others:
        assert group["incomplete_count"] == group["run_count"] == len(group["sources"])
        assert group["acceptance_unknown_count"] == group["run_count"]
        assert all(source["execution_run_id"] is None for source in group["sources"])
    assert all(g["evidence_scope"] == "observed_task_group" for g in result["groups"])
    assert unknown not in json.dumps(result)
    assert [a["classification"] for a in result["assessments"]] == ["insufficient_evidence"]


def test_settings_optout_exclusions_and_disabled_model_analysis_enter_application(
    tmp_path, monkeypatch
):
    import pytest

    from jevdrill.contracts import ContractError
    from tests.analysis.test_observations import case

    app, scope, context, _ = case(tmp_path)
    monkeypatch.setattr(app, "route", lambda *_: pytest.fail("analysis recursively routed"))
    request = analysis_request(scope)
    assert app.analyze(dict(request, settings_layers=[]))["status"] == "denied"
    excluded = copy.deepcopy(request)
    excluded["settings_layers"][0]["values"]["excluded_paths"] = ["private"]
    assert app.analyze(excluded)["groups"] == []
    model = copy.deepcopy(request)
    model["settings_layers"][0]["values"]["model_analysis_enabled"] = True
    assert app.analyze(model)["status"] == "updated"
    with pytest.raises(ContractError):
        app.analyze(dict(model, model_budget=10, analysis_mode="model_assisted"))
    context["local_analysis_enabled"] = False
    app.analyze(analysis_request(scope, context, "record"))
    assert app.analyze(request)["groups"] == []


def _installed_worker(root, tmp, jevpython):
    import pytest
    import test_jevdrill_discovery as flow

    artifacts = tmp / "artifacts"
    artifacts.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("JEVDRILL_TEST_PYTHON", jevpython)
        patch.setenv(
            "JEVDRILL_TEST_CLI",
            str(Path(jevpython).parent / ("jevdrill.exe" if os.name == "nt" else "jevdrill")),
        )
        patch.setenv("JEVDRILL_TEST_ARTIFACTS", str(artifacts))
        original = flow.linked_task

        def consenting(*args):
            value = original(*args)
            value["route_inputs"]["settings_layers"] = [
                {"source": "request", "values": {"local_analysis_enabled": True}}
            ]
            return value

        patch.setattr(flow, "linked_task", consenting)
        generator = flow.installed_discovery.__wrapped__(tmp, patch)
        fixture = next(generator)
        try:
            flow.test_installed_discovery_decomposition_two_task_launch(fixture, tmp, "alpha")
            _adapter, inputs, _base, *_ = fixture
            envelope = inputs["envelope"]
            scope = {
                "project_id": envelope["project_id"],
                "workspace_id": envelope["workspace_id"],
                "producer": envelope["harness_id"],
                "operation": "route",
            }
            record = json.loads((artifacts / "discovery-alpha.json").read_text())
            command = [jevpython, "-m", "jevdrill.cli", "--storage", str(tmp / "jev.sqlite")]
            commands = []

            def call(name, payload, *flags, expected=0, control="record_task"):
                argv = command + [name, *flags]
                result = subprocess.run(
                    argv,
                    input=json.dumps(payload) if payload is not None else None,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                assert result.returncode == expected, result.stdout + result.stderr
                context = payload.get("context") if payload else None
                commands.append(
                    {
                        "command": argv,
                        "exit_code": result.returncode,
                        "response_status": json.loads(result.stdout)["status"],
                        "control": control,
                        "lineage": {
                            key: context[key]
                            for key in ("task_id", "routing_decision_id", "discovery_ref")
                        }
                        if context
                        else None,
                        "claim_scope": payload.get("evidence_scope") if payload else None,
                    }
                )
                return json.loads(result.stdout)

            contexts = []
            for run in record["runs"]:
                context = {
                    "task_id": run["task_id"],
                    "routing_decision_id": run["decision_id"],
                    "discovery_ref": run["discovery_ref"],
                    "task_family": "implementation",
                    "task_group": "native-host",
                    "environment_revision": "synthetic-host-v1",
                    "isolation_revision": "isolated-v1",
                    "evaluator_ref": "checks-v1",
                    "rubric_revision": "v1",
                    "local_analysis_enabled": True,
                    "share_user_wide": False,
                }
                contexts.append(context)
                assert (
                    call("analyze", analysis_request(scope, context, "record"))["status"]
                    == "recorded"
                )
            observed = call("analyze", analysis_request(scope), control="analyze_observations")
            assert observed["status"] == "updated"
            assert (
                len(observed["groups"]) == 2
                and sum(g["completed_count"] for g in observed["groups"]) == 2
            )
            assert len({g["conditions"]["selected_model"] for g in observed["groups"]}) == 2
            assert all(
                g["sources"][0]["discovery_ref"] == contexts[0]["discovery_ref"]
                for g in observed["groups"]
            )
            run_observations = []
            for group in observed["groups"]:
                source = group["sources"][0]
                inspected = subprocess.run(
                    command
                    + [
                        "inspect",
                        "--decision-id",
                        source["routing_decision_id"],
                        "--scope",
                        json.dumps(scope),
                        "--replay",
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                )
                replay = json.loads(inspected.stdout)
                report_command = [
                    jevpython,
                    "-c",
                    "import json,sys;from pathlib import Path;from jevdrill.storage import SQLiteStorage;print(json.dumps(SQLiteStorage(Path(sys.argv[1])).project_run(json.loads(sys.argv[2]),sys.argv[3])))",
                    str(tmp / "jev.sqlite"),
                    json.dumps(scope),
                    source["execution_run_id"],
                ]
                reported = subprocess.run(
                    report_command, capture_output=True, text=True, check=True, timeout=10
                )
                lifecycle = [
                    e
                    for e in json.loads(reported.stdout)["events"]
                    if e["execution_run_id"] == source["execution_run_id"]
                    and e["task_id"] == source["task_id"]
                    and e["routing_decision_id"] == source["routing_decision_id"]
                    and e["payload"]["kind"] == "lifecycle"
                ]
                run_observations.append(
                    {
                        "source": source,
                        "selected_plan_id": replay["execution_plan"]["execution_plan_id"],
                        "lifecycle": [
                            {
                                k: e[k]
                                for k in (
                                    "event_id",
                                    "task_id",
                                    "routing_decision_id",
                                    "execution_run_id",
                                    "payload",
                                )
                            }
                            for e in lifecycle
                        ],
                        "inspection_command": command
                        + [
                            "inspect",
                            "--decision-id",
                            source["routing_decision_id"],
                            "--scope",
                            json.dumps(scope),
                            "--replay",
                        ],
                        "inspection_exit_code": inspected.returncode,
                        "report_command": report_command,
                        "report_exit_code": reported.returncode,
                    }
                )
            for control, context in (
                ("missing_discovery_ref", dict(contexts[0], discovery_ref=None)),
                (
                    "forged_discovery_ref",
                    dict(
                        contexts[0],
                        discovery_ref=dict(contexts[0]["discovery_ref"], trace_digest="0" * 64),
                    ),
                ),
            ):
                assert (
                    call(
                        "analyze",
                        analysis_request(scope, context, "record"),
                        expected=2,
                        control=control,
                    )["status"]
                    == "invalid"
                )
            assert (
                call(
                    "analyze",
                    dict(analysis_request(scope), evidence_scope="whole_skill"),
                    expected=2,
                    control="whole_skill_claim",
                )["status"]
                == "invalid"
            )
            call(
                "delete-discovery",
                None,
                "--work-objective-id",
                contexts[0]["discovery_ref"]["work_objective_id"],
                "--scope",
                json.dumps(dict(scope, producer="other", operation="discover")),
                control="delete_objective",
            )
            assert (
                call("analyze", analysis_request(scope), control="deleted_objective_analysis")[
                    "groups"
                ]
                == []
            )
            return {
                "origin": "installed_discovery_host_tasks_reports_analysis",
                "commands": commands,
                "construction_events": record["construction_events"],
                "observed_groups": observed["groups"],
                "run_observations": run_observations,
                "deleted_groups": [],
                "performance_claims": "insufficient_evidence",
            }
        finally:
            generator.close()


def test_installed_discovery_host_tasks_reports_analysis_and_entered_denials(tmp_path):
    configured = os.environ.get("JEVDRILL_AGENT_HARNESS_ROOT")
    assert configured, "Explicit installed companion is required"
    runtime = Path(configured) / "phase-loop-runtime"
    python = os.environ.get(
        "JEVDRILL_AGENT_HARNESS_PYTHON",
        str(runtime / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
    )
    assert Path(python).is_file()
    env = dict(
        os.environ, PYTHONPATH=os.pathsep.join([str(runtime / "src"), str(runtime / "tests")])
    )
    result = subprocess.run(
        [
            python,
            str(Path(__file__).resolve()),
            "--worker",
            str(Path(__file__).parents[2]),
            str(tmp_path),
            sys.executable,
        ],
        cwd=runtime,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    witness = json.loads(result.stdout)
    assert len(witness["observed_groups"]) == 2 and witness["deleted_groups"] == []
    if output := os.environ.get("JEVDRILL_LEARN_WITNESS"):
        Path(output).write_text(json.dumps(witness, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    print(json.dumps(_installed_worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])))
