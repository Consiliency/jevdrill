"""The LEARN verifier. Receipts are built here from the verifiers' constants; no committed
receipt, list or verdict is read (declared change 4)."""

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location(
    "learn_verification", ROOT / "scripts/verify_learn_phase.py"
)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)
host = verifier.host

HANDOFF = json.loads((ROOT / "evidence/HOST/adapter-handoff.json").read_text())
RUN = {"run_id": "2002", "run_attempt": "1", "repository": "Consiliency/jevdrill"}
JEVDRILL_COMMIT = "c" * 40
GIT_CONFIG = "d" * 64
PLATFORMS = sorted(verifier.MATRIX)
HOST_CALL = verifier.HOST_CALL
INHERITED_CONTROLS = sorted(
    node for node in verifier.ALL_CONTROL_COUNTS if verifier.control_source(node) == HOST_CALL
)


def rows_for(counts):
    """Passing rows meeting each control's exact count."""
    return [
        {"node_id": node if count == 1 else f"{node}[case{index}]", "outcome": "passed"}
        for node, count in counts.items()
        for index in range(count)
    ]


def names(kind):
    """A child's recorded environment as the collector builds it on Linux."""
    return sorted({"PATH", *verifier._HOME_VARIABLES, *verifier.CHILD_VARIABLES[kind]})


def record(kind, rows, seconds, os_name):
    command = verifier.expected_commands(os_name)[kind]
    return {
        "command": command,
        "command_sha256": host.digest_value(command),
        "exit_code": 0,
        "deadline_expired": False,
        "output_sha256": "a" * 64,
        "assertions": rows,
        "assertions_sha256": host.digest_value(rows),
        "duration_seconds": seconds,
        "environment": names(kind),
    }


def by_source(source):
    return rows_for(
        {
            node: count
            for node, count in verifier.ALL_CONTROL_COUNTS.items()
            if verifier.control_source(node) == source
        }
    )


def extras_rows(os_name):
    files = verifier.extra_arguments(os_name)[3:]
    return [{"node_id": f"{name}::test_proof", "outcome": "passed"} for name in files]


def witness(tmp_path, discovery_inputs):
    """The installed control's witness, from real evidence groups of a synthetic store."""
    from jevdrill.analysis import aggregate_observations
    from tests.analysis.test_observations import case

    app, scope, context, _ = case(tmp_path, discovery_inputs)
    groups = aggregate_observations(app.storage.learning_observations(scope))
    first = groups[0]
    first.update(completed_count=1, incomplete_count=0)
    first["conditions"]["applied_configuration"] = first["conditions"]["selected_configuration"]
    first["conditions"]["applied_configuration_reason"] = "reported_selected_plan"
    first["applied_unknown_count"] = 0
    first["sources"][0]["execution_run_id"] = "00000000-0000-4000-8000-000000000009"
    second = copy.deepcopy(first)
    second["conditions"]["selected_model"] = "other"
    second["sources"][0].update(
        task_id="00000000-0000-4000-8000-000000000011",
        routing_decision_id="00000000-0000-4000-8000-000000000012",
        execution_run_id="00000000-0000-4000-8000-000000000013",
    )
    statuses = ["recorded", "recorded", "updated", "invalid", "invalid", "invalid"]
    statuses += ["deleted", "not_due"]
    controls = ["record_task", "record_task", "analyze_observations", "missing_discovery_ref"]
    controls += ["forged_discovery_ref", "whole_skill_claim", "delete_objective"]
    controls += ["deleted_objective_analysis"]
    base = ["<python>", "-m", "jevdrill.cli", "--storage", "<temporary>/jev.sqlite"]
    commands = [
        {
            "command": [*base, "delete-discovery" if i == 6 else "analyze"],
            "exit_code": 2 if 3 <= i <= 5 else 0,
            "response_status": status,
            "control": controls[i],
            "lineage": None,
            "claim_scope": None,
        }
        for i, status in enumerate(statuses)
    ]
    for index, group in enumerate((first, second)):
        commands[index]["lineage"] = {
            k: group["sources"][0][k] for k in ("task_id", "routing_decision_id", "discovery_ref")
        }
    commands[3]["lineage"] = dict(commands[0]["lineage"], discovery_ref=None)
    commands[4]["lineage"] = dict(
        commands[0]["lineage"],
        discovery_ref=dict(context["discovery_ref"], trace_digest="0" * 64),
    )
    commands[5]["claim_scope"] = "whole_skill"
    commands[6]["command"].extend(
        ["--work-objective-id", context["discovery_ref"]["work_objective_id"]]
    )
    runs = []
    for group in (first, second):
        source = group["sources"][0]
        plan = "00000000-0000-4000-8000-000000000015"
        runs.append(
            {
                "source": copy.deepcopy(source),
                "selected_plan_id": plan,
                "lifecycle": [
                    {
                        "event_id": "00000000-0000-4000-8000-000000000016",
                        **{
                            k: source[k]
                            for k in ("task_id", "routing_decision_id", "execution_run_id")
                        },
                        "payload": {
                            "kind": "lifecycle",
                            "event_type": "completed",
                            "applied_plan_id": plan,
                            "reason": None,
                        },
                    }
                ],
                "inspection_command": [
                    *base,
                    "inspect",
                    "--decision-id",
                    source["routing_decision_id"],
                    "--scope",
                    "{}",
                    "--replay",
                ],
                "inspection_exit_code": 0,
                "report_command": [
                    "<python>",
                    "-c",
                    "import json,sys;from pathlib import Path;from jevdrill.storage import SQLiteStorage;print(json.dumps(SQLiteStorage(Path(sys.argv[1])).project_run(json.loads(sys.argv[2]),sys.argv[3])))",
                    "<temporary>/jev.sqlite",
                    "{}",
                    source["execution_run_id"],
                ],
                "report_exit_code": 0,
            }
        )
    return {
        "origin": verifier.WITNESS_ORIGIN,
        "commands": commands,
        "construction_events": [
            "planning.build_launch_request",
            "planning.build_launch_spec",
            "planning.executor",
            "task.SL-0.route-v2",
            "task.build_launch_request",
            "task.build_launch_spec",
            "task.executor",
        ],
        "observed_groups": [first, second],
        "run_observations": runs,
        "deleted_groups": [],
        "performance_claims": "insufficient_evidence",
    }


def inherited_receipt(os_name):
    """What the LEARN reducer reads of a HOST receipt itself; HOST's reducer checks the rest."""
    rows = by_source(HOST_CALL)
    in_host = [r for r in rows if r["node_id"].split("::")[0] in host.HOST_TEST_PATHS]
    return {
        "os": os_name,
        "python_minor": "3.14",
        "duration_seconds": 555.0,
        "route_regressions": {"assertions": [r for r in rows if r not in in_host]},
        "host_controls": {"assertions": in_host},
    }


def receipt(os_name, observed):
    learn_rows = sorted(
        by_source(verifier.LEARN)
        + [{"node_id": "tests/cli/test_learning.py::test_not_a_control", "outcome": "passed"}],
        key=lambda row: row["node_id"],
    )
    return {
        "schema_version": verifier.SCHEMA_VERSION,
        "phase": "LEARN",
        "execution_kind": "native",
        "os": os_name,
        "architecture": "X64",
        "python_minor": "3.14",
        "python_version": "3.14.0",
        "runner_identity": RUN["run_id"],
        "workflow_run": dict(RUN),
        "jevdrill": {
            "repository": RUN["repository"],
            "commit": JEVDRILL_COMMIT,
            "clean": True,
            "git_config_sha256": GIT_CONFIG,
        },
        "companion": {
            "repository": HANDOFF["repository"],
            "commit": HANDOFF["commit"],
            "clean": True,
            "git_config_sha256": GIT_CONFIG,
            "digest": "companion",
            "source_stable": True,
        },
        "input_digest": "fixture",
        "source_stable": True,
        "host_call": {
            "command": list(verifier.HOST_CALL_COMMAND),
            "source_sha256": hashlib.sha256(verifier.HOST_CALL_SOURCE.encode()).hexdigest(),
            "exit_code": 0,
            "deadline_expired": False,
            "environment_unchanged": True,
            "seconds": 560.0,
        },
        "inherited_host": inherited_receipt(os_name),
        "learn_controls": record("learn", learn_rows, 100.0, os_name),
        "installed_control": record("installed", by_source(verifier.INSTALLED), 20.0, os_name),
        "witness": copy.deepcopy(observed),
        "witness_sha256": host.digest_value(observed),
        "companion_extras": record("extras", extras_rows(os_name), 15.0, os_name),
        "learn_static": {
            "command": ["<python>", *verifier.LEARN_STATIC],
            "exit_code": 0,
            "output_sha256": "b" * 64,
            "environment": names("static"),
        },
        "module_provenance": {
            "modules": {
                name: hashlib.sha256(
                    host._text_bytes(ROOT / "src/jevdrill" / (name.replace(".", "/") + ".py"))
                ).hexdigest()
                for name in verifier.PROVENANCE_MODULES
            },
            "source_root_matches": True,
            "environment": names("probe"),
        },
        "checkouts_after": {
            "jevdrill": {
                "repository": RUN["repository"],
                "commit": JEVDRILL_COMMIT,
                "clean": True,
                "git_config_sha256": GIT_CONFIG,
            },
            "companion": {
                "repository": HANDOFF["repository"],
                "commit": HANDOFF["commit"],
                "clean": True,
                "git_config_sha256": GIT_CONFIG,
            },
        },
        "parts": {
            "host_call_seconds": 560.0,
            "learn_seconds": 140.0,
            "learn_command_seconds": 100.0,
            "installed_seconds": 20.0,
            "extras_seconds": 15.0,
        },
        "duration_seconds": 700.0,
        "proof_cost_target_exceeded": True,
    }


@pytest.fixture
def evidence(tmp_path, discovery_inputs, monkeypatch):
    """Three valid receipts of one run, and the reducer's own state for that run. HOST's own
    reducer is replaced by a recorder: what it is given is checked by its own test below.

    The list reader is held at "missing" for every platform, so that no test reads the lists at
    the repository root (declared change 4). A test that needs a list replaces the reader."""
    calls = []

    def inherited_reduction(manifests, reference, root, *, required_platforms):
        calls.append((manifests, reference, required_platforms))
        return []

    monkeypatch.setattr(host, "receipt_errors", inherited_reduction)
    monkeypatch.setattr(verifier, "extra_list_or_error", lambda _root, _name: "missing")
    observed = witness(tmp_path, discovery_inputs)
    reference = {
        "input_digest": "fixture",
        "jevdrill": {"repository": RUN["repository"], "commit": JEVDRILL_COMMIT, "clean": True},
        "companion": {
            "repository": HANDOFF["repository"],
            "commit": HANDOFF["commit"],
            "clean": True,
            "digest": "companion",
        },
        "run": dict(RUN),
        "host": {"reference": "HOST's own"},
    }
    receipts = [receipt(name, observed) for name, _ in PLATFORMS]
    return receipts, reference, calls


def linux(receipts):
    return next(r for r in receipts if r["os"] == "Linux")


def refresh(manifest):
    """Recompute what a collector derives, so that only the broken fact is wrong."""
    manifest["witness_sha256"] = host.digest_value(manifest["witness"])
    for key in ("learn_controls", "installed_control", "companion_extras"):
        item = manifest.get(key)
        if isinstance(item, dict) and isinstance(item.get("assertions"), list):
            item["assertions_sha256"] = host.digest_value(item["assertions"])


def errors_of(receipts, reference, **kwargs):
    errors, inherited = verifier.receipt_errors(receipts, reference, ROOT, **kwargs)
    return errors + inherited


def _set(path, value):
    def apply(manifest):
        target = manifest
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return apply


def _witness(change):
    def apply(manifest):
        change(manifest["witness"])

    return apply


def _part(**values):
    def apply(manifest):
        manifest["parts"].update(values)
        if "host_call_seconds" in values:
            manifest["host_call"]["seconds"] = values["host_call_seconds"]

    return apply


_OBS = verifier._O + "test_missing_failed_canceled_corrected_and_unknown_observations"
_RESTORE = verifier._LIM + "test_restored_bytes_equal_the_original"


def _host_call_over(manifest):
    _part(host_call_seconds=host.TOTAL_LIMIT_SECONDS + 1.0, learn_seconds=140.0)(manifest)
    manifest["duration_seconds"] = host.TOTAL_LIMIT_SECONDS + 141.0


def _forged_origin(manifest):
    row = next(
        r for r in manifest["learn_controls"]["assertions"] if r["node_id"].startswith(_RESTORE)
    )
    row["node_id"] = "tests/other.py::forged"


def _two_sources(manifest):
    manifest["learn_controls"]["assertions"].append({"node_id": _OBS, "outcome": "passed"})


def _skipped(manifest):
    next(r for r in manifest["learn_controls"]["assertions"] if r["node_id"].startswith(_RESTORE))[
        "outcome"
    ] = "skipped"


def _unrelated_run(witness):
    group = witness["observed_groups"][0]
    group["conditions"].update(
        applied_configuration="unknown", applied_configuration_reason="not_reported"
    )
    group["applied_unknown_count"] = 1
    witness["run_observations"][0]["lifecycle"][0]["execution_run_id"] = "other-run"


def _unsupported_unknown(witness):
    group = witness["observed_groups"][0]
    group["conditions"].update(
        applied_configuration="unknown", applied_configuration_reason="not_reported"
    )
    group["applied_unknown_count"] = 1


def _learn_time_in_the_host_call(manifest):
    # 100 seconds of LEARN's time reported inside the HOST call: the parts still sum, each is
    # within its bound, and the HOST receipt's own collection (555 s) is as it was.
    _part(host_call_seconds=660.0)(manifest)
    manifest["duration_seconds"] = 800.0


def _under_the_other_command(manifest):
    # One case of a control HOST's command selects, recorded under the ROUTE collector's.
    inherited = manifest["inherited_host"]
    rows = inherited["host_controls"]["assertions"]
    row = next(r for r in rows if r["node_id"].startswith(verifier._INCOMPATIBLE + "["))
    rows.remove(row)
    inherited["route_regressions"]["assertions"].append(row)


def _extras_file_uncollected(manifest):
    rows = manifest["companion_extras"]["assertions"]
    rows[:] = [r for r in rows if not r["node_id"].startswith(verifier.EXTRA_FILES[1] + "::")]


# (fault, change, the error it must raise). The first 21 are the held instrument's, re-made for
# this receipt; each later one is a rejection this re-cut adds.
FAULTS = [
    ("missing", None, "missing Linux/Python 3.14"),
    ("duplicate", None, "unexpected or duplicate platform"),
    ("stale", _set(["input_digest"], "0" * 64), "stale LEARN input digest"),
    ("changed", _set(["source_stable"], False), "LEARN inputs changed during collection"),
    (
        "command",
        _witness(lambda w: w["commands"][0]["command"].__setitem__(5, "route")),
        "wrong installed command or outcome",
    ),
    ("assertion_origin", _forged_origin, "LEARN control count not exact: " + _RESTORE),
    ("skipped", _skipped, "failed or skipped LEARN control: " + _RESTORE),
    (
        "module_origin",
        _set(["module_provenance", "modules", "analysis"], "0" * 64),
        "wrong installed module origin: analysis",
    ),
    (
        "unlinked",
        _witness(lambda w: w["observed_groups"][0]["sources"][0].update(discovery_ref=None)),
        "unlinked or reused task identities",
    ),
    ("boolean", _set(["witness"], {"passed": True, "tasks": 2}), "missing installed LEARN"),
    (
        "wrong_witness_origin",
        _witness(lambda w: w.update(origin="route_v1_only")),
        "missing installed LEARN lineage observation",
    ),
    (
        "metric_only",
        _witness(lambda w: w["observed_groups"][0].pop("sources")),
        "malformed installed lineage observations",
    ),
    ("missing_extras", _set(["companion_extras"], {}), "missing LEARN extras record"),
    ("cost", _part(learn_seconds=601.0, host_call_seconds=99.0), "LEARN part over 600 seconds"),
    ("digest", None, "learning observation digest mismatch"),
    ("malformed", _set(["os"], {"simulated": "Linux"}), "malformed platform identity"),
    (
        "omitted_fault",
        _witness(lambda w: w["commands"][3].pop("control")),
        "malformed installed lineage observations",
    ),
    (
        "wrong_fault",
        _witness(
            lambda w: w["commands"][4]["lineage"].update(
                discovery_ref=w["observed_groups"][0]["sources"][0]["discovery_ref"]
            )
        ),
        "missing entered forged-link fault",
    ),
    (
        "missing_run_records",
        _witness(lambda w: w.pop("run_observations")),
        "malformed installed lineage observations",
    ),
    (
        "unrelated_run_unknown",
        _witness(_unrelated_run),
        "missing or unrelated lifecycle reports",
    ),
    (
        "unsupported_unknown",
        _witness(_unsupported_unknown),
        "unsupported applied configuration alternative",
    ),
    # Declared change 3: a foreign commit or an unclean checkout.
    ("foreign_companion", _set(["companion", "commit"], "e" * 40), "not the handoff's clean"),
    ("dirty_checkout", _set(["checkouts_after", "jevdrill", "clean"], False), "left unclean"),
    # Declared change 7: a receipt of another run.
    ("other_run", _set(["workflow_run", "run_id"], "1"), "receipt is not from this workflow run"),
    ("old_schema", _set(["schema_version"], 1), "LEARN receipt of an old shape (schema 1)"),
    # SL-4 Delivers: each failure has its own error.
    ("host_call_over", _host_call_over, f"HOST call over {host.TOTAL_LIMIT_SECONDS} seconds"),
    ("parts_unsummed", _part(learn_seconds=150.0), "parts do not sum to the total"),
    ("no_parts", _set(["parts"], {}), "missing or malformed part time"),
    ("two_sources", _two_sources, "control counted from two sources: " + _OBS),
    (
        "call_differs",
        _set(["host_call", "command"], ["<python>", "-c", "<host-call>", "<jevdrill>"]),
        "the HOST call differs from HOST's own collector call",
    ),
    (
        "interval_not_the_calls",
        _set(["inherited_host", "duration_seconds"], 561.0),
        "HOST call shorter than the HOST receipt's own collection",
    ),
    (
        "child_sees_more",
        _set(["learn_controls", "environment"], [*names("learn"), "GITHUB_TOKEN"]),
        "learn: child saw a name outside the allowlist and its named values",
    ),
    (
        "child_keeps_home",
        _set(["installed_control", "environment"], ["PATH"]),
        "installed: child lacked its empty home or a named value",
    ),
    (
        "changed_environment",
        _set(["host_call", "environment_unchanged"], False),
        "the HOST call started from a changed environment",
    ),
    (
        "watchdog",
        _set(["host_call", "deadline_expired"], True),
        "HOST call failed or was stopped by the collector's watchdog",
    ),
    (
        "installed_runs_more",
        lambda m: m["installed_control"]["assertions"].append(
            {"node_id": "tests/application/test_learning.py::test_other", "outcome": "passed"}
        ),
        "the installed command ran other than the installed control",
    ),
    ("extras_failed", _set(["companion_extras", "exit_code"], 1), "LEARN extras command failed"),
    (
        "extras_skipped",
        lambda m: m["companion_extras"]["assertions"][0].update(outcome="skipped"),
        "failed or skipped test in LEARN's extras command",
    ),
    (
        "archive_origin",
        _set(["module_provenance", "modules", "integrations.archive"], "0" * 64),
        "wrong installed module origin: integrations.archive",
    ),
    (
        "collection_error",
        lambda m: m.update(collection_error="the companion checkout is missing"),
        "Linux: collection failed: the companion checkout is missing",
    ),
    # LEARN SL-4 round 1: three receipts the vendor seat bent, and the pre-round condition 3.
    (
        "learn_time_in_the_host_call",
        _learn_time_in_the_host_call,
        (
            "the HOST call outlasts the HOST receipt's own collection by more than "
            f"{verifier.HOST_CALL_OVERHEAD_SECONDS} seconds"
        ),
    ),
    (
        "under_the_other_command",
        _under_the_other_command,
        "HOST-call control recorded under the command that does not select its file: "
        + verifier._INCOMPATIBLE,
    ),
    (
        "extras_file_uncollected",
        _extras_file_uncollected,
        "the extras collected no test from " + verifier.EXTRA_FILES[1],
    ),
    (
        "extras_given_the_key_store_name",
        _set(
            ["companion_extras", "environment"], [*names("extras"), *verifier.KEY_STORE_VARIABLES]
        ),
        "extras: child saw a name outside the allowlist and its named values",
    ),
]


@pytest.mark.parametrize(("fault", "change", "error"), FAULTS, ids=[f[0] for f in FAULTS])
def test_reducer_rejects_missing_stale_wrong_origin_and_boolean_substitutes(
    evidence, fault, change, error
):
    receipts, reference, _ = evidence
    assert errors_of(receipts, reference) == []
    if fault == "missing":
        receipts = [r for r in receipts if r["os"] != "Linux"]
    elif fault == "duplicate":
        receipts.append(copy.deepcopy(linux(receipts)))
    else:
        manifest = linux(receipts)
        if change is not None:
            change(manifest)
        if fault != "digest":
            refresh(manifest)
        else:
            manifest["witness_sha256"] = "0" * 64
    found = errors_of(receipts, reference)
    assert any(error in item for item in found), found


def test_reducer_accepts_complete_synthetic_input(evidence):
    receipts, reference, calls = evidence
    assert verifier.receipt_errors(receipts, reference, ROOT) == ([], [])
    report = verifier.verdict(receipts, reference, ROOT)
    # The run has no lists: it produces no gate. The deferred clause is named and does not block.
    assert report["status"] == "blocked" and report["produced_if_gates"] == []
    assert report["controls_passed"] is True and report["errors"] == []
    assert report["missing_lists"] == ["Darwin", "Linux", "Windows"]
    assert report["not_covered"] == [] and report["deferred"] == [verifier.DEFERRED_CLAUSE]
    assert report["proof_cost_over_five_minutes"] == ["Darwin", "Linux", "Windows"]
    inherited = report["inherited_host_reduction"]
    assert set(inherited) == {"errors", "not_covered", "companion"} and inherited["errors"] == []
    assert "IF-0-HOST-1" not in json.dumps(report) and "status" not in inherited
    assert len(calls) == 6


def test_inherited_reduction_is_hosts_own_and_blocks(evidence, monkeypatch):
    receipts, reference, calls = evidence
    verifier.receipt_errors(receipts, reference, ROOT)
    for (manifests, given, platforms), manifest in zip(calls, receipts, strict=True):
        assert manifests == [manifest["inherited_host"]]
        assert given is reference["host"]
        assert platforms == {(manifest["os"], "3.14")}
    monkeypatch.setattr(host, "receipt_errors", lambda *_a, **_k: ["HOST control count not exact"])
    report = verifier.verdict(receipts, reference, ROOT)
    assert report["errors"] == [] and report["controls_passed"] is False
    assert report["inherited_host_reduction"]["errors"][0] == "Darwin: HOST control count not exact"
    monkeypatch.setattr(host, "receipt_errors", lambda *_a, **_k: [])
    monkeypatch.setattr(host, "not_covered", lambda: ["EC-HOST-9/a-clause"])
    report = verifier.verdict(receipts, reference, ROOT)
    assert report["inherited_host_reduction"]["not_covered"] == ["EC-HOST-9/a-clause"]
    assert report["produced_if_gates"] == [] and report["controls_passed"] is True


def test_verdict_keeps_a_failed_control_a_missing_list_and_a_clause_apart(evidence, monkeypatch):
    receipts, reference, _ = evidence
    monkeypatch.setattr(verifier, "missing_lists", lambda _root: [])
    monkeypatch.setattr(verifier, "not_covered", list)
    monkeypatch.setattr(verifier, "clause_errors", list)
    # With every list present, no clause not covered and nothing failed, the gate is produced...
    lists = {name: sorted(r["node_id"] for r in extras_rows(name)) for name, _ in PLATFORMS}
    monkeypatch.setattr(verifier, "extra_list_or_error", lambda _root, name: lists[name])
    assert verifier.verdict(receipts, reference, ROOT)["produced_if_gates"] == ["IF-0-LEARN-1"]
    # ...and each of the three, alone, blocks it under its own key.
    monkeypatch.setattr(verifier, "missing_lists", lambda _root: ["Windows"])
    report = verifier.verdict(receipts, reference, ROOT)
    assert report["controls_passed"] and report["errors"] == [] and not report["produced_if_gates"]
    monkeypatch.setattr(verifier, "missing_lists", lambda _root: [])
    monkeypatch.setattr(verifier, "not_covered", lambda: ["EC-LEARN-5/a-clause"])
    report = verifier.verdict(receipts, reference, ROOT)
    assert report["controls_passed"] and report["not_covered"] and not report["produced_if_gates"]
    monkeypatch.setattr(verifier, "not_covered", list)
    linux(receipts)["learn_controls"]["exit_code"] = 1
    report = verifier.verdict(receipts, reference, ROOT)
    assert not report["controls_passed"] and report["missing_lists"] == []
    assert report["errors"] == ["Linux: LEARN learn command failed"]


@pytest.fixture
def at_root(evidence, tmp_path, monkeypatch):
    """The fixture's receipts with every list present, and a root of copies that a test may
    change: the records, the roadmap, the handoff and the product's modules."""
    receipts, reference, _ = evidence
    lists = {name: sorted(r["node_id"] for r in extras_rows(name)) for name, _ in PLATFORMS}
    monkeypatch.setattr(verifier, "missing_lists", lambda _root: [])
    monkeypatch.setattr(verifier, "extra_list_or_error", lambda _root, name: lists[name])
    root = tmp_path / "root"
    for name in (
        "evidence/HOST/adapter-handoff.json",
        "evidence/LEARN/coverage.json",
        "evidence/LEARN/spec-delta.json",
        "specs/phase-plans-v1.md",
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    shutil.copytree(
        ROOT / "src/jevdrill",
        root / "src/jevdrill",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return receipts, reference, root


def in_fields(value, name):
    """The top-level fields of a verdict that hold `name`."""
    return sorted(key for key, item in value.items() if name in json.dumps(item))


def test_a_verdict_that_lists_the_gate_names_the_deferred_clause_and_nothing_else_does(at_root):
    receipts, reference, root = at_root
    report = verifier.verdict(receipts, reference, root)
    assert report["status"] == "passed" and report["produced_if_gates"] == ["IF-0-LEARN-1"]
    assert report["errors"] == [] and report["not_covered"] == []
    assert report["deferred"] == [verifier.DEFERRED_CLAUSE]
    assert in_fields(report, verifier.DEFERRED_CLAUSE) == ["deferred"]


def test_a_verdict_blocked_for_another_reason_still_names_the_deferred_clause(at_root, monkeypatch):
    receipts, reference, root = at_root
    monkeypatch.setattr(verifier, "missing_lists", lambda _root: ["Windows"])
    report = verifier.verdict(receipts, reference, root)
    assert report["status"] == "blocked" and report["produced_if_gates"] == []
    assert report["deferred"] == [verifier.DEFERRED_CLAUSE]
    monkeypatch.setattr(verifier, "missing_lists", lambda _root: [])
    linux(receipts)["learn_controls"]["exit_code"] = 1
    report = verifier.verdict(receipts, reference, root)
    assert not report["controls_passed"] and report["produced_if_gates"] == []
    assert report["deferred"] == [verifier.DEFERRED_CLAUSE]


# The amendment's passage, as this file states it: nothing here is read from the verifier.
OPENING = "**Runner-stamped amendment for HOST and LEARN.**"
PASSAGE_SHA256 = "058df0641eb9f64a2e7a72b3931c099ee1fa9244edc2303f1b2c12582454dd84"
DEFERRAL = (
    '"Comparable evidence can inform later discovery and task selection" is deferred and not '
    "covered. It is not required for IF-0-LEARN-1 and stays an open requirement"
)


def passage_of(text):
    """(the lines before the passage, its eight lines, the lines after it)."""
    lines = text.split("\n")
    (start,) = [index for index, line in enumerate(lines) if line.startswith(OPENING)]
    return lines[:start], lines[start : start + 8], lines[start + 8 :]


def joined(*parts):
    return "\n".join(line for part in parts for line in part)


def replaced(lines, old, new):
    """The lines with one occurrence of `old`, the only one, replaced."""
    text = "\n".join(lines)
    assert text.count(old) == 1
    return text.replace(old, new).split("\n")


def test_the_verifier_holds_the_passage_that_defers_this_clause_by_name():
    assert verifier.AMENDMENT_OPENING == OPENING
    assert verifier.AMENDMENT_SHA256 == PASSAGE_SHA256
    lines = (ROOT / "specs/phase-plans-v1.md").read_text(encoding="utf-8").split("\n")[355:363]
    passage = "\n".join(lines) + "\n"
    assert lines[0].startswith(OPENING)
    assert hashlib.sha256(passage.encode("utf-8")).hexdigest() == PASSAGE_SHA256
    assert passage.count(DEFERRAL) == 1


def _quoted(old, new):
    return lambda before, passage, after: joined(before, replaced(passage, old, new), after)


def _restated(before, passage, after):
    (line,) = [line for line in passage if DEFERRAL in line]
    kept = [item for item in passage if item != line]
    return joined(before, kept, after, ["It is no longer true that " + line[2:]])


def _moved(before, passage, after):
    # `before` ends with the passage's blank line; `after` is its blank line and the rest.
    rest = after[1:]
    at = rest.index("## Verification") + 1
    return joined(before, rest[:at], ["", *passage, ""], rest[at:])


REFUSED = {
    "absent": lambda before, passage, after: joined(before, after),
    "no_roadmap": None,
    "gate_token": _quoted("IF-0-LEARN-1 and stays", "IF-0-LEARN-10 and stays"),
    "quoted_clause": _quoted("Comparable evidence can inform", "Comparable evidence can infirm"),
    "other_line": _quoted("run 46477551406", "run 46477551407"),
    "wrapped": _quoted("covered. It is not required", "covered.\nIt is not required"),
    "restated": _restated,
    "twice": lambda before, passage, after: joined(before, passage, after, ["", *passage, ""]),
    "line_before": lambda before, passage, after: joined(before, ["Not so:"], passage, after),
    "line_after": lambda before, passage, after: joined(
        before, passage, ["- It is no longer true that the clause is deferred."], after
    ),
    "moved": _moved,
    "in_comment": lambda before, passage, after: joined(
        before[:-1], ["<!--", ""], passage, ["", "-->"], after[1:]
    ),
    "comment_left_open": lambda before, passage, after: joined(["<!--"], before, passage, after),
}
# The cases that leave the passage's eight lines as they are: refused for where they stand.
WHOLE = ("twice", "line_before", "line_after", "moved", "in_comment", "comment_left_open")


@pytest.mark.parametrize("change", sorted(REFUSED))
def test_a_clause_is_deferred_only_while_the_roadmap_holds_the_passage(at_root, change):
    receipts, reference, root = at_root
    path = root / "specs/phase-plans-v1.md"
    parts = passage_of(path.read_text(encoding="utf-8"))
    if change == "no_roadmap":
        path.unlink()
    else:
        text = REFUSED[change](*parts)
        assert (joined(parts[1]) in text) == (change in WHOLE)
        path.write_text(text, encoding="utf-8")
    report = verifier.verdict(receipts, reference, root)
    assert report["errors"] == [
        "clause deferred without the roadmap's words: " + verifier.DEFERRED_CLAUSE
    ]
    assert report["status"] == "blocked" and report["produced_if_gates"] == []
    assert report["deferred"] == [verifier.DEFERRED_CLAUSE]


@pytest.mark.parametrize("change", ["closed_comment", "paragraph_after"])
def test_text_elsewhere_in_the_roadmap_does_not_disturb_the_passage(at_root, change):
    receipts, reference, root = at_root
    path = root / "specs/phase-plans-v1.md"
    before, passage, after = passage_of(path.read_text(encoding="utf-8"))
    if change == "closed_comment":
        text = joined(["<!-- closed -->"], before, passage, after)
    else:
        text = joined(before, passage, ["", "A new paragraph."], after)
    path.write_text(text, encoding="utf-8")
    report = verifier.verdict(receipts, reference, root)
    assert report["errors"] == [] and report["produced_if_gates"] == ["IF-0-LEARN-1"]
    assert report["deferred"] == [verifier.DEFERRED_CLAUSE]


@pytest.mark.parametrize("held", [True, False])
def test_the_clause_put_back_to_not_covered_blocks_with_no_error(at_root, monkeypatch, held):
    receipts, reference, root = at_root
    name = verifier.DEFERRED_CLAUSE
    monkeypatch.setitem(verifier.CLAUSES, name, ("EC-LEARN-5", verifier.NOT_COVERED, ()))
    path = root / "evidence/LEARN/coverage.json"
    coverage = json.loads(path.read_text(encoding="utf-8"))
    coverage["clauses"][name]["status"] = "not_covered"
    path.write_text(json.dumps(coverage), encoding="utf-8")
    if not held:
        roadmap = root / "specs/phase-plans-v1.md"
        before, _, after = passage_of(roadmap.read_text(encoding="utf-8"))
        roadmap.write_text(joined(before, after), encoding="utf-8")
    report = verifier.verdict(receipts, reference, root)
    assert report["errors"] == [] and report["controls_passed"] is True
    assert report["not_covered"] == [name] and report["deferred"] == []
    assert report["status"] == "blocked" and report["produced_if_gates"] == []


def test_no_other_clause_may_be_deferred(at_root, monkeypatch):
    receipts, reference, root = at_root
    others = [name for name in sorted(verifier.CLAUSES) if name != verifier.DEFERRED_CLAUSE]
    assert len(others) == 32
    for name in others:
        criterion = verifier.CLAUSES[name][0]
        with monkeypatch.context() as patch:
            patch.setitem(verifier.CLAUSES, name, (criterion, verifier.DEFERRED, ()))
            assert "clause that may not be deferred: " + name in verifier.clause_errors()
    name = "EC-LEARN-4/persistent-local-notices"
    monkeypatch.setitem(verifier.CLAUSES, name, ("EC-LEARN-4", verifier.DEFERRED, ()))
    report = verifier.verdict(receipts, reference, root)
    assert "clause that may not be deferred: " + name in report["errors"]
    assert report["deferred"] == [name, verifier.DEFERRED_CLAUSE]
    assert report["status"] == "blocked" and report["produced_if_gates"] == []


def test_a_deferred_clause_binds_no_control(monkeypatch):
    name = verifier.DEFERRED_CLAUSE
    monkeypatch.setitem(
        verifier.CLAUSES, name, ("EC-LEARN-5", verifier.DEFERRED, (verifier._BATCH,))
    )
    assert verifier.clause_errors() == ["clause deferred but bound to a control: " + name]


@pytest.mark.parametrize(
    "row",
    [{"status": "not_covered"}, {"status": "covered"}, {"controls": [verifier._BATCH]}],
)
def test_a_record_that_disagrees_on_the_deferred_clause_is_an_error(at_root, row):
    receipts, reference, root = at_root
    path = root / "evidence/LEARN/coverage.json"
    coverage = json.loads(path.read_text(encoding="utf-8"))
    coverage["clauses"][verifier.DEFERRED_CLAUSE].update(row)
    path.write_text(json.dumps(coverage), encoding="utf-8")
    report = verifier.verdict(receipts, reference, root)
    assert report["errors"] == [
        "LEARN clause coverage disagrees with the verifier: " + verifier.DEFERRED_CLAUSE
    ]
    assert report["produced_if_gates"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"roadmap_text_amended": False},
        {"roadmap_text_amended_for": ["EC-LEARN-2", "EC-LEARN-3", "EC-LEARN-5"]},
        {"roadmap_text_amended_for": None},
    ],
)
def test_a_closeout_record_must_say_what_roadmap_text_was_amended_for(at_root, change):
    _, _, root = at_root
    assert verifier.coverage_errors(root) == []
    path = root / "evidence/LEARN/spec-delta.json"
    delta = json.loads(path.read_text(encoding="utf-8"))
    delta.update(change)
    path.write_text(
        json.dumps({key: value for key, value in delta.items() if value is not None}),
        encoding="utf-8",
    )
    assert verifier.coverage_errors(root) == ["malformed LEARN spec-delta"]


def test_a_list_binds_the_extras_ids_and_a_missing_one_is_no_error(evidence, monkeypatch):
    receipts, reference, _ = evidence
    ids = sorted(r["node_id"] for r in extras_rows("Linux"))
    for listed, expected in (
        ("missing", []),
        (ids, []),
        ([*ids, "tests/test_windows_locking.py::test_more"], ["the extras' ids differ"]),
        (ids[:1], ["the extras' ids differ"]),
        ("malformed", ["malformed expected-test list"]),
    ):
        monkeypatch.setattr(
            verifier,
            "extra_list_or_error",
            lambda _root, name, listed=listed: listed if name == "Linux" else "missing",
        )
        found = errors_of(receipts, reference)
        assert len(found) == len(expected) and all(any(x in e for e in found) for x in expected), (
            found
        )


@pytest.mark.parametrize(
    ("node_id", "expected"),
    [
        ("/abs/tests/test_windows_locking.py::test_a", ["malformed id in LEARN's extras command"]),
        ("tests/test_windows_locking.py::test_a[]", []),
    ],
    ids=["wrong_shape", "empty_parameter"],
)
def test_the_extras_ids_are_checked_for_the_shape_the_list_reader_accepts(
    evidence, monkeypatch, node_id, expected
):
    receipts, reference, _ = evidence
    monkeypatch.setattr(verifier, "extra_list_or_error", lambda _root, _name: "missing")
    manifest = linux(receipts)
    manifest["companion_extras"]["assertions"].append({"node_id": node_id, "outcome": "passed"})
    refresh(manifest)
    assert errors_of(receipts, reference) == [f"Linux: {e}" for e in expected]


def test_a_windows_receipt_must_collect_from_each_of_its_four_extras_files(evidence):
    receipts, reference, _ = evidence
    manifest = next(r for r in receipts if r["os"] == "Windows")
    files = verifier.extra_files("Windows")
    assert len(files) == 4
    manifest["companion_extras"]["assertions"] = [
        {
            "node_id": files[0] + "::test_contention_preserves_bytes_and_offset[]",
            "outcome": "passed",
        }
    ]
    refresh(manifest)
    assert errors_of(receipts, reference) == [
        f"Windows: the extras collected no test from {name}" for name in files[1:]
    ]


def test_a_list_must_name_the_handoffs_repository_commit_and_platform(tmp_path):
    (tmp_path / "evidence/HOST/companion").mkdir(parents=True)
    (tmp_path / "evidence/HOST/adapter-handoff.json").write_text(json.dumps(HANDOFF))
    good = {
        "repository": HANDOFF["repository"],
        "commit": HANDOFF["commit"],
        "platform": "Linux",
        "ids": [
            "tests/test_launcher_liveness.py::LauncherLivenessTest::test_b",
            "tests/test_windows_locking.py::test_a[]",
            "tests/test_windows_locking.py::test_a[lease]",
        ],
    }
    path = tmp_path / "evidence/HOST/companion/extra-Linux.json"
    assert verifier.extra_list_or_error(tmp_path, "Linux") == "missing"
    path.write_text(json.dumps(good))
    assert verifier.extra_list_or_error(tmp_path, "Linux") == sorted(good["ids"])
    for change in (
        {"commit": "e" * 40},
        {"platform": "Windows"},
        {"ids": [good["ids"][0]] * 2},
        {"ids": []},
        {"ids": ["/abs/tests/x.py::test_a"]},
        {"path": "phase-loop-runtime"},
    ):
        path.write_text(json.dumps({**good, **change}))
        assert verifier.extra_list_or_error(tmp_path, "Linux") == "malformed", change


@pytest.mark.parametrize(
    "alternative", ["not_reported", "different_plan", "reported_selected_plan"]
)
def test_reducer_binds_sorted_groups_and_applied_alternatives_to_authoritative_runs(
    evidence, alternative
):
    receipts, reference, _ = evidence
    manifest = linux(receipts)
    observed = manifest["witness"]
    group = observed["observed_groups"][0]
    if alternative != "reported_selected_plan":
        group["conditions"].update(
            applied_configuration="unknown", applied_configuration_reason=alternative
        )
        group["applied_unknown_count"] = 1
        observed["run_observations"][0]["lifecycle"][0]["payload"]["applied_plan_id"] = (
            None if alternative == "not_reported" else "00000000-0000-4000-8000-000000000098"
        )
    observed["observed_groups"].reverse()
    refresh(manifest)
    assert errors_of(receipts, reference) == []


def test_windows_extra_command_requires_process_and_storage_controls():
    windows = verifier.extra_arguments("Windows")
    assert windows[-2:] == ["tests/test_windows_processes.py", "tests/test_windows_storage.py"]
    assert verifier.extra_arguments("Darwin") == verifier.extra_arguments("Linux")
    assert verifier.extra_arguments("Linux") == list(verifier.EXTRA_COMMAND)
    for name, _ in PLATFORMS:
        command = verifier.expected_commands(name)["extras"]
        assert command == [
            "<python>",
            *verifier.extra_arguments(name),
            "--junitxml=<temporary>/extras.xml",
        ]


@pytest.mark.parametrize("control", INHERITED_CONTROLS)
def test_reducer_rejects_missing_inherited_route_parameter(evidence, control):
    """Each control counted from the HOST call, missing from it, is rejected by name."""
    receipts, reference, _ = evidence
    inherited = linux(receipts)["inherited_host"]
    for key in ("route_regressions", "host_controls"):
        rows = inherited[key]["assertions"]
        rows[:] = [
            r
            for r in rows
            if not (r["node_id"] == control or r["node_id"].startswith(control + "["))
        ]
    assert "Linux: LEARN control count not exact: " + control in errors_of(receipts, reference)


def test_gate_control_counts_are_this_files_own():
    counts = verifier.GATE_CONTROL_COUNTS
    assert counts[
        verifier._V + "test_reducer_rejects_missing_stale_wrong_origin_and_boolean_substitutes"
    ] == len(FAULTS)
    assert counts[verifier._V + "test_reducer_rejects_missing_inherited_route_parameter"] == len(
        INHERITED_CONTROLS
    )
    assert (
        counts[
            verifier._V
            + "test_reducer_binds_sorted_groups_and_applied_alternatives_to_authoritative_runs"
        ]
        == 3
    )
    assert len(FAULTS) >= 21 and [f[0] for f in FAULTS][:21] == [
        "missing",
        "duplicate",
        "stale",
        "changed",
        "command",
        "assertion_origin",
        "skipped",
        "module_origin",
        "unlinked",
        "boolean",
        "wrong_witness_origin",
        "metric_only",
        "missing_extras",
        "cost",
        "digest",
        "malformed",
        "omitted_fault",
        "wrong_fault",
        "missing_run_records",
        "unrelated_run_unknown",
        "unsupported_unknown",
    ]


def test_controls_bind_the_plans_rows_once_and_no_test_runs_in_two_commands():
    assert verifier.clause_errors() == []
    assert verifier.not_covered() == []
    assert verifier.deferred() == [verifier.DEFERRED_CLAUSE]
    learn, host_paths = verifier.learn_test_paths(), verifier.host_call_paths()
    assert not any(verifier._selected(path, host_paths) for path in learn)
    for node in verifier.ALL_CONTROL_COUNTS:
        source = verifier.control_source(node)
        file = node.split("::")[0]
        assert (source == HOST_CALL) == verifier._selected(file, host_paths)
        assert (source == verifier.LEARN) == (file in learn and node != verifier.INSTALLED_CONTROL)
    command = verifier.learn_command("python", Path("tmp"))
    assert command[command.index("--deselect") + 1] == verifier.INSTALLED_CONTROL
    assert verifier.installed_command("python", Path("tmp"))[6] == verifier.INSTALLED_CONTROL


def test_learns_two_test_commands_hold_the_dump_limit_written_out():
    # The dump limit and the installed control's id are written out here, not read from the
    # verifier, so that a change to either in the verifier fails this test.
    flags = ["<python>", "-m", "pytest", "-q", "-o", "faulthandler_timeout=180"]
    installed = (
        "tests/application/test_learning.py::"
        "test_installed_discovery_host_tasks_reports_analysis_and_entered_denials"
    )
    for name, _ in PLATFORMS:
        commands = verifier.expected_commands(name)
        assert commands["learn"][:6] == flags
        assert commands["learn"][6:-4] == list(verifier.learn_test_paths())
        assert commands["learn"][-4:] == [
            "--deselect",
            installed,
            "--junitxml=<temporary>/learn.xml",
            "--basetemp=<temporary>/learn-tests",
        ]
        assert commands["installed"] == [
            *flags,
            installed,
            "--junitxml=<temporary>/installed.xml",
            "--basetemp=<temporary>/installed-tests",
        ]


@pytest.mark.parametrize(
    ("key", "kind"), [("learn_controls", "learn"), ("installed_control", "installed")]
)
def test_reducer_rejects_a_command_recorded_with_another_dump_limit(evidence, key, kind):
    receipts, reference, _ = evidence
    assert errors_of(receipts, reference) == []
    item = linux(receipts)[key]
    command = list(item["command"])
    command[5] = "faulthandler_timeout=30"
    item["command"] = command
    item["command_sha256"] = host.digest_value(command)
    refresh(linux(receipts))
    found = errors_of(receipts, reference)
    assert any(f"LEARN {kind} command differs from the verifier's" in error for error in found)


def test_a_host_pin_step_moves_every_host_figure_with_no_learn_edit(evidence, monkeypatch):
    """Requirement 1: HOST's limit, its proof-cost target and its command's paths are loaded."""
    receipts, reference, _ = evidence
    manifest = linux(receipts)
    over = host.TOTAL_LIMIT_SECONDS + 10.0
    _part(host_call_seconds=over, learn_seconds=700.0 - over)(manifest)
    manifest["parts"]["learn_seconds"] = 100.0
    manifest["duration_seconds"] = over + 100.0
    found = errors_of(receipts, reference)
    assert f"Linux: HOST call over {host.TOTAL_LIMIT_SECONDS} seconds" in found
    monkeypatch.setattr(host, "TOTAL_LIMIT_SECONDS", host.TOTAL_LIMIT_SECONDS + 20)
    assert not any("HOST call over" in error for error in errors_of(receipts, reference))
    monkeypatch.setattr(host, "PROOF_COST_TARGET_SECONDS", 10**5)
    assert "Linux: misreported five-minute proof-cost flag" in errors_of(receipts, reference)
    moved = verifier._O + "test_metric_revisions_units_methods_remain_separate"
    assert verifier.control_source(moved) == HOST_CALL
    monkeypatch.setattr(
        host, "HOST_TEST_PATHS", tuple(p for p in host.HOST_TEST_PATHS if not moved.startswith(p))
    )
    assert verifier.control_source(moved) == verifier.LEARN
    assert "tests/analysis/test_observations.py" in verifier.learn_test_paths()


def test_no_host_figure_is_copied():
    source = (ROOT / "scripts/verify_learn_phase.py").read_text(encoding="utf-8")
    figures = {
        *map(str, host.COMPANION_TOTALS.values()),
        str(host.DISCOVERY_TOTAL),
        str(host.HOST_BOUND_SECONDS),
        str(host.TOTAL_LIMIT_SECONDS),
        str(host.INHERITED_BOUND_SECONDS + host.INHERITED_WATCHDOG_GRACE_SECONDS),
        str(host.PROOF_COST_TARGET_SECONDS),
    }
    import re

    literals = set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", source))
    assert not literals & figures, literals & figures


def test_the_watchdog_grace_is_hosts_own_wait_and_reads_and_at_most_120():
    grace = verifier.HOST_CALL_WATCHDOG_GRACE_SECONDS
    assert grace == 2 * host.KILLED_CHILD_WAIT_SECONDS + verifier.HOST_AFTER_DEADLINE_READS_SECONDS
    assert grace <= verifier.MAX_HOST_CALL_WATCHDOG_GRACE_SECONDS == 120


@pytest.mark.parametrize(
    "value",
    [None, [], "Linux", {"os": "Linux"}, {"os": "Linux", "python_minor": "3.14", "parts": 1}],
)
def test_a_malformed_receipt_gives_a_verdict_not_a_traceback(evidence, value):
    receipts, reference, _ = evidence
    report = verifier.verdict([*receipts[:2], value], reference, ROOT)
    assert report["status"] == "blocked" and report["errors"]


def test_records_must_agree_with_the_verifier(tmp_path):
    for name in ("coverage.json", "spec-delta.json"):
        (tmp_path / "evidence/LEARN").mkdir(parents=True, exist_ok=True)
        (tmp_path / "evidence/LEARN" / name).write_bytes(
            (ROOT / "evidence/LEARN" / name).read_bytes()
        )
    (tmp_path / "specs").mkdir()
    shutil.copyfile(ROOT / "specs/phase-plans-v1.md", tmp_path / "specs/phase-plans-v1.md")
    assert verifier.coverage_errors(tmp_path) == []
    coverage = json.loads((ROOT / "evidence/LEARN/coverage.json").read_text())
    path = tmp_path / "evidence/LEARN/coverage.json"
    for mutate, error in (
        (lambda c: c["clauses"]["EC-LEARN-3/deletion-propagation"].pop("limits"), "limits"),
        (
            lambda c: c["clauses"]["EC-LEARN-2/yields-to-interactive-work"]["limits"][0].update(
                issues=[]
            ),
            "limits",
        ),
        (
            lambda c: c["clauses"][
                "EC-LEARN-5/evidence-informs-later-discovery-and-selection"
            ].update(status="covered"),
            "disagrees",
        ),
        (lambda c: c["controls"][verifier._KEY_FAILURES]["counts"].update(Linux=1), "disagrees"),
        (lambda c: c["controls"][_OBS].update(source="learn"), "disagrees"),
    ):
        changed = copy.deepcopy(coverage)
        mutate(changed)
        path.write_text(json.dumps(changed))
        assert any(error in e for e in verifier.coverage_errors(tmp_path))
    path.write_text(json.dumps(coverage))
    delta = tmp_path / "evidence/LEARN/spec-delta.json"
    delta.write_text(json.dumps({**json.loads(delta.read_text()), "decision": "roadmap_amendment"}))
    assert verifier.coverage_errors(tmp_path) == ["malformed LEARN spec-delta"]


def test_verifier_outputs_are_ignored_by_git():
    for path in ("evidence/LEARN/platforms/Linux-3.14.json", "evidence/LEARN/verification.json"):
        result = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT, check=False
        )
        assert result.returncode == 0, path


# ---- The collector ----------------------------------------------------------------------------


class Children:
    """Stands in for host._run: records each child's command, environment and bound."""

    def __init__(self, tmp_path, seconds=None, clock=None):
        self.calls, self.tmp_path, self.seconds, self.clock = [], tmp_path, seconds or {}, clock

    def kind(self, command):
        joined = " ".join(map(str, command))
        if verifier.HOST_CALL_SOURCE in command:
            return "host_call"
        if verifier.PROVENANCE_PROBE in command:
            return "probe"
        if "ruff" in command:
            return "static"
        if "extras.xml" in joined:
            return "extras"
        return "installed" if "installed.xml" in joined else "learn"

    def __call__(self, command, *, cwd, env, timeout, capture=True, launched=None):
        kind = self.kind(command)
        home = Path(env.get("HOME", "")) if env.get("HOME") else None
        self.calls.append(
            {
                "kind": kind,
                "command": list(command),
                "env": dict(env),
                "timeout": timeout,
                "cwd": cwd,
                # Read while the child would run: the collection's home is removed afterwards.
                "home_empty": home is not None and home.is_dir() and not any(home.iterdir()),
            }
        )
        if launched is not None:
            launched.append(list(command))
        if self.clock is not None:
            self.clock.now += self.seconds.get(kind, 0.0)
        if kind == "host_call":
            Path(command[-1]).write_text(json.dumps({"os": "Linux", "duration_seconds": 1.0}))
        if kind == "probe":
            return 0, json.dumps({"modules": {}, "source_root_matches": True}).encode(), False
        return 0, b"", False


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def collection(tmp_path, monkeypatch):
    companion = tmp_path / "companion"
    (companion / "phase-loop-runtime").mkdir(parents=True)
    python = tmp_path / "python"
    python.write_text("")
    for name in list(os.environ):
        monkeypatch.delenv(name)
    step = {
        "PATH": "/usr/bin",
        "HOME": str(tmp_path / "runner-home"),
        # Path.home() reads this one on Windows, where a runner's step always has it.
        "USERPROFILE": str(tmp_path / "runner-home"),
        "GITHUB_RUN_ID": "2002",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REPOSITORY": RUN["repository"],
        "GITHUB_TOKEN": "not-a-secret",
        "RUNNER_TEMP": str(tmp_path / "runner-temp"),
        "BAML_CLI": "/opt/baml",
        "JEVDRILL_AGENT_HARNESS_PYTHON": str(python),
        "UNRELATED_SETTING": "kept for the HOST call only",
    }
    (tmp_path / "runner-temp").mkdir()
    for name, value in step.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(verifier, "input_digest", lambda _root: "fixture")
    monkeypatch.setattr(host, "source_digest", lambda _root: "companion")
    monkeypatch.setattr(
        host,
        "checkout_state",
        lambda root, env, expected_config=None: {
            "repository": "r",
            "commit": "c" * 40,
            "clean": True,
            "git_config_sha256": GIT_CONFIG,
        },
    )
    return companion, step


def test_the_host_call_starts_from_the_steps_environment_and_learn_children_get_the_allowlist(
    collection, tmp_path, monkeypatch
):
    companion, step = collection
    children = Children(tmp_path)
    monkeypatch.setattr(host, "_run", children)
    manifest = verifier.collect(ROOT, companion)
    kinds = [c["kind"] for c in children.calls]
    assert kinds == ["host_call", "learn", "installed", "extras", "static", "probe"]
    call = children.calls[0]
    # pytest names the running test in the environment; the step gave everything else.
    given = {k: v for k, v in call["env"].items() if k != "PYTEST_CURRENT_TEST"}
    assert given == step and manifest["host_call"]["environment_unchanged"] is True
    assert manifest["host_call"]["command"] == list(verifier.HOST_CALL_COMMAND)
    assert call["timeout"] == host.TOTAL_LIMIT_SECONDS + verifier.HOST_CALL_WATCHDOG_GRACE_SECONDS
    for child in children.calls[1:]:
        env, kind = child["env"], child["kind"]
        assert not any(n.startswith(verifier.FORBIDDEN_PREFIXES) for n in env)
        assert set(env) <= {
            *host.INHERITED_VARIABLES,
            *verifier._HOME_VARIABLES,
            *verifier.CHILD_VARIABLES[kind],
        }
        assert env["HOME"] == env["USERPROFILE"] and child["home_empty"]
        assert env["HOME"] != step["HOME"] and "BAML_CLI" not in env
        assert verifier.environment_errors(sorted(env), kind) == []
    learn_env = children.calls[1]["env"]
    assert learn_env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"
    assert children.calls[2]["env"]["JEVDRILL_AGENT_HARNESS_PYTHON"] == str(tmp_path / "python")
    assert "PYTHON_KEYRING_BACKEND" not in children.calls[3]["env"]
    assert manifest["learn_controls"]["environment"] == sorted(learn_env)


LINKED_HOME = str(Path("/linked/planted-account"))
RESOLVED_HOME = str(Path("/private/linked/planted-account"))


@pytest.mark.parametrize(
    ("home", "text", "expected"),
    [
        ("D:\\a\\planted-account", "at 'D:\\\\a\\\\planted-account'", "at '<home>'"),
        (LINKED_HOME, f"at {RESOLVED_HOME}/x", "at <home>/x"),
        (LINKED_HOME, "bind /private/tmp/jd8-a_9zq81x/s", "bind <macos-case>/s"),
    ],
    ids=["windows_repr", "resolved", "macos_case"],
)
def test_every_path_form_in_the_witness_is_redacted(
    collection, tmp_path, monkeypatch, home, text, expected
):
    """Consiliency/jevdrill#174: LEARN's witness is redacted by HOST's rule, over the same forms
    (tests/verification/test_host_phase.py holds each form). `realpath` is stood in for, since a
    link needs a privilege on Windows."""
    companion, _ = collection
    real_realpath = os.path.realpath

    def realpath(path, **kwargs):
        return RESOLVED_HOME if str(path) == LINKED_HOME else real_realpath(path, **kwargs)

    monkeypatch.setattr(os.path, "realpath", realpath)
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    children = Children(tmp_path)

    def run(command, **kwargs):
        if children.kind(command) == "installed":
            witness = {"value": text, "keys": {text: 1}}
            Path(kwargs["env"]["JEVDRILL_LEARN_WITNESS"]).write_text(json.dumps(witness))
        return children(command, **kwargs)

    monkeypatch.setattr(host, "_run", run)
    manifest = verifier.collect(ROOT, companion)
    assert manifest["witness"] == {"value": expected, "keys": {expected: 1}}


def test_a_collector_that_changed_the_environment_before_the_host_call_is_seen(
    collection, tmp_path, monkeypatch
):
    companion, _ = collection
    monkeypatch.setattr(host, "_run", Children(tmp_path))
    real = host.checkout_state

    def leaking(root, env, expected_config=None):
        os.environ["JEVDRILL_TEST_PYTHON"] = "added before the HOST call"
        return real(root, env, expected_config)

    monkeypatch.setattr(host, "checkout_state", leaking)
    manifest = verifier.collect(ROOT, companion)
    assert manifest["host_call"]["environment_unchanged"] is False


def test_the_host_calls_interval_is_its_own_and_learn_children_get_learns_remaining_time(
    collection, tmp_path, monkeypatch
):
    companion, _ = collection
    clock = Clock()
    seconds = {"host_call": 700.0, "learn": 300.0, "installed": 50.0, "extras": 40.0, "static": 5.0}
    children = Children(tmp_path, seconds, clock)
    monkeypatch.setattr(host, "_run", children)
    monkeypatch.setattr(verifier, "_now", clock)

    def read(root, env, expected_config=None):
        # Each git read takes a second of LEARN's part: two before the HOST call, two after it.
        # A timer started before the first two, or stopped after the last, is not the call's.
        clock.now += 1.0
        return {"repository": "r", "commit": "c" * 40, "clean": True, "git_config_sha256": "d" * 64}

    monkeypatch.setattr(host, "checkout_state", read)
    manifest = verifier.collect(ROOT, companion)
    parts = manifest["parts"]
    assert parts["host_call_seconds"] == manifest["host_call"]["seconds"] == 700.0
    assert parts["learn_seconds"] == manifest["duration_seconds"] - 700.0 == 399.0
    timeouts = {c["kind"]: c["timeout"] for c in children.calls}
    assert timeouts["learn"] == verifier.LEARN_BOUND_SECONDS - 2.0
    assert timeouts["installed"] == verifier.LEARN_BOUND_SECONDS - 302.0
    assert timeouts["extras"] == verifier.LEARN_BOUND_SECONDS - 352.0
    assert timeouts["probe"] == min(30, verifier.LEARN_BOUND_SECONDS - 397.0)
    assert manifest["proof_cost_target_exceeded"] is True


def test_the_native_jobs_timeout_holds_hosts_call_learns_part_and_the_other_steps():
    """LEARN SL-4 scope note, section 5: from the bounds both verifiers load, never from a
    measured time. A HOST pin step that raises a bound past this fails here, in its own CI."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/learn.yml").read_text())
    timeout = workflow["jobs"]["native"]["timeout-minutes"]
    # Twice the largest time a hosted job has spent outside its collection (59 s), rounded up.
    other_steps = 120
    needed = (
        host.TOTAL_LIMIT_SECONDS
        + verifier.HOST_CALL_WATCHDOG_GRACE_SECONDS
        + verifier.LEARN_BOUND_SECONDS
        + host.KILLED_CHILD_WAIT_SECONDS
        + other_steps
    )
    assert timeout * 60 >= needed, (timeout, needed)
    assert timeout == 45 and workflow["jobs"]["reduce"]["timeout-minutes"] == 15


def test_learn_yml_is_host_yml_with_only_the_declared_differences():
    """Requirement 9: the same steps and action commits; only the name, the comments, the
    verifier, the artifact names and paths, and the native job's timeout differ."""
    import yaml

    host_text = (ROOT / ".github/workflows/host.yml").read_text()
    learn = yaml.safe_load((ROOT / ".github/workflows/learn.yml").read_text())
    for old, new in (
        ("verify_host_phase.py", "verify_learn_phase.py"),
        ("host-native-", "learn-native-"),
        ("evidence/HOST/platforms", "evidence/LEARN/platforms"),
        ("host-verification", "learn-verification"),
        ("evidence/HOST/verification.json", "evidence/LEARN/verification.json"),
    ):
        host_text = host_text.replace(old, new)
    expected = yaml.safe_load(host_text)
    expected["name"] = "LEARN verification"
    expected["jobs"]["native"]["timeout-minutes"] = 45
    assert learn == expected
