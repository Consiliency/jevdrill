"""The EXPERIMENT verifier. Receipts are built here from the verifiers' constants; no committed
receipt or verdict is read (declared change 5)."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location(
    "experiment_verification", ROOT / "scripts/verify_experiment_phase.py"
)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)
# The instances this verifier loaded: a test patches these, never another test's.
learn = verifier.learn
host = verifier.host
runtime = verifier.runtime_verifier

HANDOFF = json.loads((ROOT / "evidence/HOST/adapter-handoff.json").read_text())
RUN = {"run_id": "3003", "run_attempt": "1", "repository": "Consiliency/jevdrill"}
MAIN = verifier.MAIN_REF
JEVDRILL_COMMIT = "c" * 40
GIT_CONFIG = "d" * 64
IMAGE_ID = "sha256:" + "e" * 64
PLATFORMS = sorted(verifier.MATRIX)
LEARN_CALL = verifier.LEARN_CALL
EXPERIMENT = verifier.EXPERIMENT
# The paths the LEARN call's three commands select, read once here from their verifiers.
SELECTED = verifier.selection()
LEARN_CALL_CONTROLS = sorted(
    node
    for node in verifier.ALL_CONTROL_COUNTS
    if verifier.control_source(node, SELECTED) == LEARN_CALL
)
# The clauses reported not covered, as the plan's tables word them.
NOT_COVERED = [
    "EC-EXPERIMENT-2/immediate-host-accepted-path/host-side",
    "EC-EXPERIMENT-2/observed-work-retains-host-isolation",
    "EC-EXPERIMENT-2/respect-contention",
    "EC-EXPERIMENT-2/shadow-runs-never-duplicate-external-side-effects",
    "EC-EXPERIMENT-3/blinded-evaluation-on-held-out-and-regression-cases/as-evidence",
    "EC-EXPERIMENT-3/predefined-quality-floors-and-tolerances/values",
    "EC-EXPERIMENT-4/ambiguous-cross-domain-no-guidance-objective-change-differing-needs",
    "EC-EXPERIMENT-4/executor-scores-alone-cannot-close",
    "EC-EXPERIMENT-4/null-results-justify-no-benefit-or-promotion-claim",
    "EC-EXPERIMENT-4/predeclared-choices-and-independent-outcome-checks",
    "EC-EXPERIMENT-4/preregistered-evaluation-against-contract-baselines",
    "EC-EXPERIMENT-4/report-errors-outcomes-overhead-and-cost-with-uncertainty",
    "EC-EXPERIMENT-4/unsuitable-controls-expose-always-admit-and-all-default",
]
OWNER_INPUT = [n for n in NOT_COVERED if n.startswith(("EC-EXPERIMENT-3", "EC-EXPERIMENT-4"))]


def rows_for(counts):
    """Passing rows meeting each control's exact count."""
    return [
        {"node_id": node if count == 1 else f"{node}[case{index}]", "outcome": "passed"}
        for node, count in counts.items()
        for index in range(count)
    ]


def names(kind):
    """A child's recorded environment as the collector builds it on Linux."""
    return sorted({"PATH", *learn._HOME_VARIABLES, *learn.CHILD_VARIABLES[kind]})


def controls_of(source, command=None):
    return {
        node: count
        for node, count in verifier.ALL_CONTROL_COUNTS.items()
        if verifier.control_source(node, SELECTED) == source
        and (command is None or verifier.call_command(node, SELECTED) == command)
    }


def inherited_learn(os_name):
    """What this reducer reads of a LEARN receipt itself; LEARN's reducer checks the rest."""
    return {
        "os": os_name,
        "python_minor": "3.14",
        "duration_seconds": 650.0,
        "inherited_host": {
            "route_regressions": {"assertions": rows_for(controls_of(LEARN_CALL, "route"))},
            "host_controls": {"assertions": rows_for(controls_of(LEARN_CALL, "host"))},
        },
        "learn_controls": {"assertions": rows_for(controls_of(LEARN_CALL, "learn"))},
        "installed_control": {
            "assertions": [{"node_id": learn.INSTALLED_CONTROL, "outcome": "passed"}]
        },
    }


def module_digests():
    return {
        name: hashlib.sha256(
            host._text_bytes(ROOT / "src/jevdrill" / (name.replace(".", "/") + ".py"))
        ).hexdigest()
        for name in verifier.PROVENANCE_MODULES
    }


def receipt(os_name):
    rows = sorted(
        rows_for(controls_of(EXPERIMENT))
        + [
            {
                "node_id": "tests/experiments/test_execution.py::test_not_a_control",
                "outcome": "passed",
            }
        ],
        key=lambda row: row["node_id"],
    )
    command = verifier.expected_commands()["experiment"]
    checkout = {
        "repository": RUN["repository"],
        "commit": JEVDRILL_COMMIT,
        "clean": True,
        "git_config_sha256": GIT_CONFIG,
    }
    return {
        "schema_version": verifier.SCHEMA_VERSION,
        "phase": "EXPERIMENT",
        "execution_kind": "native",
        "os": os_name,
        "architecture": "X64",
        "python_minor": "3.14",
        "python_version": "3.14.0",
        "runner_identity": RUN["run_id"],
        "workflow_run": dict(RUN),
        "ref": MAIN,
        "jevdrill": dict(checkout),
        "input_digest": "fixture",
        "source_stable": True,
        "learn_call": {
            "command": list(verifier.LEARN_CALL_COMMAND),
            "source_sha256": hashlib.sha256(verifier.LEARN_CALL_SOURCE.encode()).hexdigest(),
            "exit_code": 0,
            "deadline_expired": False,
            "environment_unchanged": True,
            "seconds": 700.0,
        },
        "inherited_learn": inherited_learn(os_name),
        "experiment_controls": {
            "command": command,
            "command_sha256": host.digest_value(command),
            "exit_code": 0,
            "deadline_expired": False,
            "output_sha256": "a" * 64,
            "assertions": rows,
            "assertions_sha256": host.digest_value(rows),
            "duration_seconds": 120.0,
            "environment": names("learn"),
        },
        "experiment_static": {
            "command": ["<python>", *verifier.EXPERIMENT_STATIC],
            "exit_code": 0,
            "output_sha256": "b" * 64,
            "environment": names("static"),
        },
        "module_provenance": {
            "modules": module_digests(),
            "source_root_matches": True,
            "environment": names("probe"),
        },
        "checkouts_after": {"jevdrill": dict(checkout)},
        "parts": {
            "learn_call_seconds": 700.0,
            "experiment_seconds": 160.0,
            "experiment_command_seconds": 120.0,
        },
        "duration_seconds": 860.0,
        "proof_cost_target_exceeded": True,
    }


def junit(cases):
    body = "".join(
        f'<testcase classname="{classname}" name="{name}" time="0.1"/>' for name, classname in cases
    )
    return f'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite>{body}</testsuite></testsuites>'


RUNTIME_CASES = [(name, "tests.experiments.test_development") for name in runtime.RUNTIME_TESTS]


def read_runtime(directory):
    return json.loads((directory / runtime.RECEIPT_NAME).read_text())


def write_runtime(directory, value):
    (directory / runtime.RECEIPT_NAME).write_text(json.dumps(value))


def rehash(directory, value):
    value["artifact_digests"] = {
        name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
        for name in runtime.ARTIFACT_NAMES
    }


def runtime_directory(directory):
    """The runtime job's directory: its four files and its receipt, as `prove` writes them."""
    directory.mkdir()
    (directory / "tests.xml").write_text(junit(RUNTIME_CASES))
    (directory / "recorded-tests.xml").write_text(junit(runtime.RECORDED_TESTS.items()))
    (directory / "restricted-comparison.log").write_bytes(b"12 passed\n")
    (directory / "recorded-comparison.log").write_bytes(b"2 passed\n")
    runtime_command, recorded_command = runtime.commands("<python>", "<out>")
    value = {
        "schema_version": runtime.SCHEMA_VERSION,
        "kind": "bounded_development_runtime",
        "os": "Linux",
        "architecture": "x86_64",
        "platform": "Linux-synthetic",
        "python_minor": "3.14",
        "python_version": "3.14.0",
        "versions": {
            "docker_client": "29.1.5",
            "docker_server": "29.1.5",
            "baml_bridge": "0.28.0",
            "jevdrill": "0.1.0",
        },
        "runner_identity": RUN["run_id"],
        "workflow_run": dict(RUN),
        "input_digest": "fixture",
        "image_reference": runtime.PINNED_IMAGE,
        "image_id": IMAGE_ID,
        "image_provenance": {
            "Id": IMAGE_ID,
            "Os": "linux",
            "Architecture": "amd64",
            "RepoDigests": ["docker.io/library/node@" + runtime.PINNED_DIGEST],
        },
        "paid_calls": 0,
        "checks": dict.fromkeys(runtime.EXPECTED_CHECKS, True),
        "runtime_test_command": runtime_command,
        "runtime_tests": list(runtime.RUNTIME_TESTS),
        "runtime_test_exit_code": 0,
        "recorded_test_command": recorded_command,
        "recorded_tests": list(runtime.RECORDED_TESTS),
        "recorded_test_exit_code": 0,
        "status": "passed",
        "limitations": ["synthetic"],
    }
    rehash(directory, value)
    write_runtime(directory, value)


def _reference():
    return {
        "input_digest": "fixture",
        "jevdrill": {"repository": RUN["repository"], "commit": JEVDRILL_COMMIT, "clean": True},
        "run": dict(RUN),
        "ref": MAIN,
        "learn": {
            "companion": {
                "repository": HANDOFF["repository"],
                "commit": HANDOFF["commit"],
                "clean": True,
                "digest": "companion",
            }
        },
    }


@pytest.fixture
def native_evidence(tmp_path, monkeypatch):
    """Three valid native receipts of one run on `main`; the reducer's own state for that run;
    and a root holding the records these constants make, the roadmap and the modules. LEARN's own
    reducer is replaced by a recorder: what it is given is checked by its own test below. LEARN's
    lists are held present, so that no test reads them."""
    calls = []

    def learn_reduction(manifests, reference, root, *, required_platforms):
        calls.append((manifests, reference, required_platforms))
        return [], []

    monkeypatch.setattr(learn, "receipt_errors", learn_reduction)
    monkeypatch.setattr(learn, "missing_lists", lambda _root: [])
    root = tmp_path / "root"
    (root / "evidence/EXPERIMENT").mkdir(parents=True)
    (root / "evidence/EXPERIMENT/coverage.json").write_text(
        json.dumps(verifier._coverage_document())
    )
    (root / "evidence/EXPERIMENT/spec-delta.json").write_text(
        json.dumps({**verifier.SPEC_DELTA, "closeout_status": "verification_pending"})
    )
    (root / "specs").mkdir()
    shutil.copyfile(ROOT / "specs/phase-plans-v1.md", root / "specs/phase-plans-v1.md")
    for name in verifier.PROVENANCE_MODULES:
        target = root / "src/jevdrill" / (name.replace(".", "/") + ".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "src/jevdrill" / (name.replace(".", "/") + ".py"), target)
    receipts = [receipt(name) for name, _ in PLATFORMS]
    return receipts, _reference(), root, calls


@pytest.fixture
def runtime_evidence(tmp_path):
    """The runtime job's directory of one run on `main` and the reducer's reference state."""
    directory = tmp_path / "runtime"
    runtime_directory(directory)
    return _reference(), directory


@pytest.fixture
def evidence(native_evidence, tmp_path):
    """Three valid native receipts and the runtime job's directory, of one run on `main`."""
    receipts, reference, root, calls = native_evidence
    directory = tmp_path / "runtime"
    runtime_directory(directory)
    return receipts, reference, root, directory, calls


def linux(receipts):
    return next(r for r in receipts if r["os"] == "Linux")


def refresh(manifest):
    """Recompute what a collector derives, so that only the broken fact is wrong."""
    item = manifest.get("experiment_controls")
    if isinstance(item, dict) and isinstance(item.get("assertions"), list):
        item["assertions_sha256"] = host.digest_value(item["assertions"])


def errors_of(receipts, reference, root):
    errors, learn_errors, host_errors = verifier.receipt_errors(receipts, reference, root)
    return errors + learn_errors + host_errors


def _set(path, value):
    def apply(manifest):
        target = manifest
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return apply


def _experiment_rows(manifest):
    return manifest["experiment_controls"]["assertions"]


def _outcome(node, outcome):
    def apply(manifest):
        next(r for r in _experiment_rows(manifest) if r["node_id"] == node)["outcome"] = outcome

    return apply


def _drop(node):
    def apply(manifest):
        rows = _experiment_rows(manifest)
        rows[:] = [r for r in rows if not host._matching([r], node)]

    return apply


def _drop_one_case(manifest):
    rows = _experiment_rows(manifest)
    rows.remove({"node_id": verifier._DENIALS + "[case0]", "outcome": "passed"})


def _one_case_over(manifest):
    _experiment_rows(manifest).append(
        {"node_id": verifier._DENIALS + "[case8]", "outcome": "passed"}
    )


def _duplicate(manifest):
    rows = _experiment_rows(manifest)
    rows.append(dict(next(r for r in rows if r["node_id"].endswith("test_not_a_control"))))


def _two_sources(manifest):
    _experiment_rows(manifest).append({"node_id": verifier._FROZEN, "outcome": "passed"})


def _under_the_other_command(manifest):
    # A control ROUTE's command selects, recorded under LEARN's command inside the LEARN call.
    inherited = manifest["inherited_learn"]
    rows = inherited["inherited_host"]["route_regressions"]["assertions"]
    row = next(r for r in rows if r["node_id"] == verifier._TRANSITIONS)
    rows.remove(row)
    inherited["learn_controls"]["assertions"].append(row)


def _part_over(manifest):
    manifest["parts"]["experiment_seconds"] = verifier.EXPERIMENT_BOUND_SECONDS + 1.0
    manifest["duration_seconds"] = 700.0 + verifier.EXPERIMENT_BOUND_SECONDS + 1.0


_OUTLASTS = (
    "the LEARN call outlasts the LEARN receipt's own collection by more than "
    f"{verifier.LEARN_CALL_OVERHEAD_SECONDS} seconds"
)

# (fault, change, the errors it must raise), each on the Linux receipt.
NATIVE_FAULTS = [
    # The receipt and the run.
    ("another_phase", _set(["phase"], "LEARN"), ("unsupported EXPERIMENT receipt",)),
    (
        "schema_1",
        _set(["schema_version"], 1),
        ("EXPERIMENT receipt of an old shape (schema 1)",),
    ),
    ("another_digest", _set(["input_digest"], "0" * 64), ("stale EXPERIMENT input digest",)),
    (
        "source_changed",
        _set(["source_stable"], False),
        ("EXPERIMENT inputs changed during collection",),
    ),
    (
        "another_run",
        _set(["workflow_run", "run_id"], "1"),
        ("receipt is not from this workflow run",),
    ),
    (
        "another_repository",
        _set(["workflow_run", "repository"], "Other/jevdrill"),
        ("receipt is not from this repository",),
    ),
    (
        "another_ref",
        _set(["ref"], "refs/heads/other"),
        ("receipt is of another ref than the reduction's",),
    ),
    (
        "python_minor",
        _set(["python_version"], "3.13.1"),
        ("the receipt's Python or architecture is malformed or disagrees with its minor",),
    ),
    # The checkout.
    (
        "another_commit",
        _set(["jevdrill", "commit"], "e" * 40),
        ("jevdrill checkout is not the reduced commit",),
    ),
    ("checkout_dirty", _set(["jevdrill", "clean"], False), ("jevdrill checkout was not clean",)),
    (
        "checkout_changed_after",
        _set(["checkouts_after", "jevdrill", "clean"], False),
        ("the checkout changed or was left unclean by the collection",),
    ),
    # The LEARN call.
    (
        "call_command",
        _set(["learn_call", "command"], list(verifier.LEARN_CALL_COMMAND[:4])),
        ("the LEARN call differs from LEARN's own collector call",),
    ),
    (
        "call_source",
        _set(["learn_call", "source_sha256"], "0" * 64),
        ("the LEARN call's source is not this verifier's",),
    ),
    (
        "environment_changed",
        _set(["learn_call", "environment_unchanged"], False),
        ("the LEARN call started from a changed environment",),
    ),
    ("call_failed", _set(["learn_call", "exit_code"], 1), ("the LEARN call failed",)),
    (
        "call_stopped",
        _set(["learn_call", "deadline_expired"], True),
        ("the LEARN call was stopped by the collector's watchdog",),
    ),
    ("no_learn_receipt", _set(["inherited_learn"], {}), ("missing inherited LEARN receipt",)),
    (
        "learn_receipt_of_another_platform",
        _set(["inherited_learn", "os"], "Darwin"),
        ("inherited LEARN receipt is of another platform",),
    ),
    # This verifier's command.
    (
        "command_differs",
        lambda m: m["experiment_controls"]["command"].append("-x"),
        ("EXPERIMENT command differs from the verifier's",),
    ),
    (
        "command_failed",
        _set(["experiment_controls", "exit_code"], 1),
        ("EXPERIMENT command failed",),
    ),
    (
        "command_deadline",
        _set(["experiment_controls", "deadline_expired"], True),
        ("EXPERIMENT command reached EXPERIMENT's bound",),
    ),
    (
        "rows_digest",
        _set(["experiment_controls", "assertions_sha256"], "0" * 64),
        ("malformed or changed EXPERIMENT command rows",),
    ),
    (
        "duplicate_id",
        _duplicate,
        ("an id appears twice, or is malformed, in EXPERIMENT's command",),
    ),
    (
        "control_failed",
        _outcome(verifier._QUEUE, "failed"),
        ("failed test in EXPERIMENT's command: " + verifier._QUEUE,),
    ),
    (
        "control_skipped",
        _outcome(verifier._PRIORITY, "skipped"),
        ("skipped test in EXPERIMENT's command: " + verifier._PRIORITY,),
    ),
    (
        "environment_name_added",
        _set(["experiment_controls", "environment"], [*names("learn"), "GITHUB_TOKEN"]),
        ("EXPERIMENT command: learn: child saw a name outside the allowlist and its named values",),
    ),
    (
        "environment_home_missing",
        _set(["experiment_controls", "environment"], ["PATH"]),
        ("EXPERIMENT command: learn: child lacked its empty home or a named value",),
    ),
    # One source for each control.
    (
        "control_missing",
        _drop(verifier._CLI_LISTS),
        ("EXPERIMENT control missing: " + verifier._CLI_LISTS,),
    ),
    (
        "one_case_short",
        _drop_one_case,
        ("EXPERIMENT control count short: " + verifier._DENIALS,),
    ),
    ("one_case_over", _one_case_over, ("EXPERIMENT control count over: " + verifier._DENIALS,)),
    (
        "control_in_two_sources",
        _two_sources,
        (
            "control counted from two sources: " + verifier._FROZEN,
            "a test ran in two commands: " + verifier._FROZEN,
        ),
    ),
    (
        "under_the_other_command",
        _under_the_other_command,
        (
            "LEARN-call control recorded under the command that does not select its file: "
            + verifier._TRANSITIONS,
        ),
    ),
    # The static check and module provenance.
    (
        "static_failed",
        _set(["experiment_static", "exit_code"], 1),
        ("failed EXPERIMENT static check",),
    ),
    (
        "static_command",
        _set(["experiment_static", "command"], ["<python>", "-m", "ruff", "check"]),
        ("wrong EXPERIMENT static command",),
    ),
    (
        "static_environment",
        _set(["experiment_static", "environment"], [*names("static"), "GITHUB_TOKEN"]),
        (
            (
                "EXPERIMENT static check: static: child saw a name outside the allowlist and "
                "its named values"
            ),
        ),
    ),
    (
        "module_digest",
        _set(["module_provenance", "modules", "experiments"], "0" * 64),
        ("wrong EXPERIMENT module origin: experiments",),
    ),
    (
        "module_outside_src",
        _set(["module_provenance", "source_root_matches"], False),
        ("EXPERIMENT modules loaded from outside the checkout",),
    ),
    (
        "probe_environment",
        _set(["module_provenance", "environment"], [*names("probe"), "GITHUB_TOKEN"]),
        ("EXPERIMENT probe: probe: child saw a name outside the allowlist and its named values",),
    ),
    # Time.
    (
        "experiment_part_over",
        _part_over,
        (f"EXPERIMENT part over {verifier.EXPERIMENT_BOUND_SECONDS} seconds",),
    ),
    (
        "parts_do_not_sum",
        _set(["parts", "experiment_seconds"], 170.0),
        ("parts do not sum to the total or disagree with their records",),
    ),
    (
        "call_shorter_than_learns_receipt",
        _set(["inherited_learn", "duration_seconds"], 701.0),
        ("the LEARN call is shorter than the LEARN receipt's own collection",),
    ),
    (
        "call_outlasts_learns_receipt",
        _set(
            ["inherited_learn", "duration_seconds"],
            700.0 - verifier.LEARN_CALL_OVERHEAD_SECONDS - 1.0,
        ),
        (_OUTLASTS,),
    ),
    (
        "cost_flag",
        _set(["proof_cost_target_exceeded"], False),
        ("misreported five-minute proof-cost flag",),
    ),
    ("part_missing", _set(["parts"], {}), ("missing or malformed collection or part time",)),
]


@pytest.mark.parametrize(
    ("fault", "change", "expected"), NATIVE_FAULTS, ids=[f[0] for f in NATIVE_FAULTS]
)
def test_reducer_rejects_each_native_fault_with_its_own_error(
    native_evidence, fault, change, expected
):
    receipts, reference, root, _ = native_evidence
    assert errors_of(receipts, reference, root) == []
    manifest = linux(receipts)
    change(manifest)
    if fault != "rows_digest":
        refresh(manifest)
    found = errors_of(receipts, reference, root)
    for error in expected:
        assert "Linux: " + error in found, found


def test_reducer_accepts_complete_synthetic_input(evidence):
    receipts, reference, root, directory, _ = evidence
    assert verifier.receipt_errors(receipts, reference, root) == ([], [], [])
    assert verifier.runtime_errors(directory, reference) == []


@pytest.mark.parametrize("control", LEARN_CALL_CONTROLS)
def test_reducer_rejects_a_control_missing_from_the_learn_call(native_evidence, control):
    """Each control counted from the LEARN call, missing from it, is rejected by name."""
    receipts, reference, root, _ = native_evidence
    inherited = linux(receipts)["inherited_learn"]
    for rows in (
        inherited["inherited_host"]["route_regressions"]["assertions"],
        inherited["inherited_host"]["host_controls"]["assertions"],
        inherited["learn_controls"]["assertions"],
    ):
        rows[:] = [r for r in rows if not host._matching([r], control)]
    assert "Linux: EXPERIMENT control missing: " + control in errors_of(receipts, reference, root)


def _report(xml):
    def apply(_receipt, directory):
        (directory / xml[0]).write_text(junit(xml[1]))

    return apply


def _runtime_set(path, value):
    def apply(value_of, _directory):
        target = value_of
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return apply


def _changed_artifact(_receipt, directory):
    with (directory / "restricted-comparison.log").open("ab") as file:
        file.write(b"changed\n")


def _failed_case():
    name, classname = RUNTIME_CASES[0]
    body = f'<testcase classname="{classname}" name="{name}"><failure message="x"/></testcase>'
    rest = "".join(f'<testcase classname="{c}" name="{n}"/>' for n, c in RUNTIME_CASES[1:])
    return f"<testsuites><testsuite>{body}{rest}</testsuite></testsuites>"


RUNTIME_FAULTS = [
    ("schema", _runtime_set(["schema_version"], 1), "runtime receipt of another schema or kind"),
    (
        "another_run",
        _runtime_set(["workflow_run", "run_id"], "1"),
        "runtime receipt is not from this workflow run",
    ),
    (
        "another_digest",
        _runtime_set(["input_digest"], "0" * 64),
        "runtime receipt of another input digest",
    ),
    ("not_linux", _runtime_set(["os"], "Darwin"), "runtime receipt is not from Linux"),
    (
        "another_reference",
        _runtime_set(["image_reference"], "docker.io/library/node:24-bookworm-slim"),
        "runtime image reference is not the pinned one",
    ),
    (
        "id_differs_from_provenance",
        _runtime_set(["image_provenance", "Id"], "sha256:" + "f" * 64),
        "runtime image id differs from its provenance",
    ),
    (
        "no_pinned_digest",
        _runtime_set(
            ["image_provenance", "RepoDigests"], ["docker.io/library/node@sha256:" + "0" * 64]
        ),
        "runtime image has no repository digest of the pinned one",
    ),
    (
        "not_amd64",
        _runtime_set(["image_provenance", "Architecture"], "arm64"),
        "runtime image is not linux/amd64",
    ),
    (
        "check_missing",
        lambda r, _d: r["checks"].pop("detached_child_observed"),
        "runtime check missing: detached_child_observed",
    ),
    (
        "check_false",
        _runtime_set(["checks", "restricted_container_limits"], False),
        "runtime check not true: restricted_container_limits",
    ),
    (
        "check_unknown",
        _runtime_set(["checks", "another_check"], True),
        "runtime checks name one the verifier does not",
    ),
    (
        "runtime_command",
        lambda r, _d: r["runtime_test_command"].__setitem__(0, "python"),
        "runtime test command or names differ from the verifier's",
    ),
    (
        "recorded_command",
        lambda r, _d: r["recorded_tests"].pop(),
        "recorded test command or names differ from the verifier's",
    ),
    (
        "runtime_test_missing_from_the_report",
        _report(("tests.xml", RUNTIME_CASES[:-1])),
        "the runtime tests' report does not show each runtime test passed once",
    ),
    (
        "runtime_test_failed_in_the_report",
        lambda _r, d: (d / "tests.xml").write_text(_failed_case()),
        "the runtime tests' report does not show each runtime test passed once",
    ),
    (
        "recorded_test_missing_from_the_report",
        _report(("recorded-tests.xml", list(runtime.RECORDED_TESTS.items())[:1])),
        "the recorded tests' report does not show each recorded test passed once",
    ),
    (
        "exit_code",
        _runtime_set(["recorded_test_exit_code"], 1),
        "a runtime test exit code is not 0",
    ),
    (
        "artifact_changed",
        _changed_artifact,
        "runtime artifact changed: restricted-comparison.log",
    ),
    (
        "artifact_missing",
        lambda _r, d: (d / "recorded-comparison.log").unlink(),
        "runtime artifact missing: recorded-comparison.log",
    ),
    (
        "version_missing",
        lambda r, _d: r["versions"].pop("docker_server"),
        "runtime versions incomplete",
    ),
    ("paid_call", _runtime_set(["paid_calls"], 1), "runtime receipt records a paid call"),
    ("status_failed", _runtime_set(["status"], "failed"), "runtime receipt does not read passed"),
]


@pytest.mark.parametrize(
    ("fault", "change", "error"), RUNTIME_FAULTS, ids=[f[0] for f in RUNTIME_FAULTS]
)
def test_reducer_rejects_each_runtime_fault_with_its_own_error(
    runtime_evidence, fault, change, error
):
    reference, directory = runtime_evidence
    assert verifier.runtime_errors(directory, reference) == []
    value = read_runtime(directory)
    change(value, directory)
    if fault not in ("artifact_changed", "artifact_missing"):
        rehash(directory, value)
    write_runtime(directory, value)
    found = verifier.runtime_errors(directory, reference)
    assert error in found, found


def _nested(depth):
    value = []
    for _ in range(depth):
        value = [value]
    return value


def _linked(name=None):
    """`Path.is_symlink` answering true for the directory, or for one file of it, and as before
    for every other path: a link is answered, never made (a real one needs a privilege on
    Windows)."""

    def apply(directory, patch):
        target = directory if name is None else directory / name
        original = Path.is_symlink
        patch.setattr(Path, "is_symlink", lambda self: self == target or original(self))

    return apply


def _unreadable(name):
    """`Path.read_bytes` raising for one file of the directory, and as before for every other:
    no real permission is changed (one would not bind an administrator)."""

    def apply(directory, patch):
        target, original = directory / name, Path.read_bytes

        def read_bytes(self):
            if self == target:
                raise PermissionError(13, "Permission denied", str(self))
            return original(self)

        patch.setattr(Path, "read_bytes", read_bytes)

    return apply


def _unreadable_receipt(directory, patch):
    """`Path.read_text` raising for the receipt alone, and as before for every other path: no
    real permission is changed."""
    target, original = directory / runtime.RECEIPT_NAME, Path.read_text

    def read_text(self, *args, **kwargs):
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return original(self, *args, **kwargs)

    patch.setattr(Path, "read_text", read_text)


MALFORMED_RUNTIME = {
    "absent": (
        lambda d, _patch: (d / runtime.RECEIPT_NAME).unlink(),
        "runtime receipt absent, or not a file of the directory given",
    ),
    "not_json": (
        lambda d, _patch: (d / runtime.RECEIPT_NAME).write_text("{"),
        "runtime receipt unreadable: ",
    ),
    "not_an_object": (
        lambda d, _patch: (d / runtime.RECEIPT_NAME).write_text("[]"),
        "runtime receipt is not an object",
    ),
    "checks_not_an_object": (
        lambda d, _patch: write_runtime(d, {**read_runtime(d), "checks": []}),
        "runtime checks are not an object",
    ),
    "nested_too_deep": (
        lambda d, _patch: write_runtime(
            d, {**read_runtime(d), "limitations": _nested(host.MAX_RECEIPT_DEPTH + 1)}
        ),
        f"runtime receipt unreadable: nesting deeper than {host.MAX_RECEIPT_DEPTH}",
    ),
    "directory_linked": (
        _linked(),
        "runtime receipt absent, or not a file of the directory given",
    ),
    "receipt_linked": (
        _linked(runtime.RECEIPT_NAME),
        "runtime receipt absent, or not a file of the directory given",
    ),
    "artifact_linked": (
        _linked("recorded-comparison.log"),
        "runtime artifact missing: recorded-comparison.log",
    ),
    "artifact_unreadable": (
        _unreadable("restricted-comparison.log"),
        "runtime artifact unreadable: restricted-comparison.log",
    ),
    "receipt_unreadable": (_unreadable_receipt, "runtime receipt unreadable: PermissionError"),
}


@pytest.mark.parametrize("case", list(MALFORMED_RUNTIME))
def test_a_malformed_or_absent_runtime_receipt_is_reported_not_raised(evidence, monkeypatch, case):
    receipts, reference, root, directory, _ = evidence
    change, error = MALFORMED_RUNTIME[case]
    change(directory, monkeypatch)
    found = verifier.runtime_errors(directory, reference)
    assert any(item.startswith(error) for item in found), found
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["status"] == "blocked" and report["runtime_errors"] == found
    assert report["controls_passed"] is False and report["produced_if_gates"] == []


@pytest.mark.parametrize(
    "value",
    [None, [], "Linux", {"os": "Linux"}, {"os": "Linux", "python_minor": "3.14", "parts": 1}],
)
def test_a_malformed_native_receipt_gives_a_verdict_not_a_traceback(evidence, value):
    receipts, reference, root, directory, _ = evidence
    report = verifier.verdict([*receipts[:2], value], reference, root, runtime=directory)
    assert report["status"] == "blocked" and report["errors"]


def test_the_learn_reduction_is_learns_own_and_blocks(evidence, monkeypatch):
    receipts, reference, root, directory, calls = evidence
    verifier.receipt_errors(receipts, reference, root)
    assert len(calls) == len(receipts)
    for (manifests, given, platforms), manifest in zip(calls, receipts, strict=True):
        assert manifests == [manifest["inherited_learn"]]
        assert given is reference["learn"]
        assert platforms == {(manifest["os"], "3.14")}
    monkeypatch.setattr(
        learn, "receipt_errors", lambda *_a, **_k: (["LEARN control count not exact"], ["HOST x"])
    )
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    inherited = report["inherited_learn_reduction"]
    assert report["errors"] == [] and report["controls_passed"] is False
    assert inherited["errors"][0] == "Darwin: LEARN control count not exact"
    assert inherited["inherited_host_errors"][0] == "Darwin: HOST x"
    assert report["status"] == "blocked" and report["produced_if_gates"] == []


def _unblocked(monkeypatch):
    """Every clause covered here, in LEARN's and in HOST's, and none deferred."""
    for module in (verifier, learn, host):
        monkeypatch.setattr(module, "not_covered", list)
    monkeypatch.setattr(verifier, "deferred", list)


def test_verdict_keeps_controls_the_runtime_receipt_the_learn_part_and_clauses_apart(
    evidence, monkeypatch
):
    receipts, reference, root, directory, _ = evidence
    _unblocked(monkeypatch)
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["status"] == "passed" and report["produced_if_gates"] == ["IF-0-EXPERIMENT-1"]
    assert report["runtime"] == {
        "image_reference": runtime.PINNED_IMAGE,
        "image_id": IMAGE_ID,
        "status": "passed",
    }
    # Each of these, alone, blocks the gate under its own key.
    monkeypatch.setattr(learn, "missing_lists", lambda _root: ["Windows"])
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["controls_passed"] and not report["produced_if_gates"]
    assert report["inherited_learn_reduction"]["missing_lists"] == ["Windows"]
    monkeypatch.setattr(learn, "missing_lists", lambda _root: [])
    monkeypatch.setattr(verifier, "not_covered", lambda: ["EC-EXPERIMENT-2/respect-contention"])
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["controls_passed"] and not report["produced_if_gates"]
    assert report["needs"] == {
        "EC-EXPERIMENT-2/respect-contention": verifier.NEEDS["EC-EXPERIMENT-2/respect-contention"]
    }
    monkeypatch.setattr(verifier, "not_covered", list)
    report = verifier.verdict(receipts, reference, root, runtime=None)
    assert report["runtime_errors"] == ["no runtime receipt of this run"]
    assert report["errors"] == [] and not report["controls_passed"]
    assert report["runtime"] == {"image_reference": None, "image_id": None, "status": None}
    linux(receipts)["learn_call"]["exit_code"] = 1
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["errors"] == ["Linux: the LEARN call failed"]
    assert report["runtime_errors"] == [] and report["inherited_learn_reduction"]["errors"] == []
    assert not report["controls_passed"] and not report["produced_if_gates"]


def test_owner_input_clauses_are_reported_not_covered_and_the_verdict_is_blocked(evidence):
    """The "D new" control: with complete input and no error, the verdict is blocked and names
    each clause not covered with what it needs."""
    receipts, reference, root, directory, _ = evidence
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["errors"] == [] and report["runtime_errors"] == []
    assert report["controls_passed"] is True
    assert report["status"] == "blocked" and report["produced_if_gates"] == []
    assert report["not_covered"] == NOT_COVERED
    assert list(report["needs"]) == NOT_COVERED and all(report["needs"].values())
    assert all(report["needs"][name].startswith("an owner input") for name in OWNER_INPUT)
    assert "IF-0-EXPERIMENT-1" not in json.dumps(report["produced_if_gates"])


def test_the_deferred_clause_blocks_this_gate(evidence, monkeypatch):
    receipts, reference, root, directory, _ = evidence
    for module in (verifier, learn, host):
        monkeypatch.setattr(module, "not_covered", list)
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["errors"] == [] and report["controls_passed"] is True
    assert report["not_covered"] == [] and report["deferred"] == [learn.DEFERRED_CLAUSE]
    assert report["status"] == "blocked" and report["produced_if_gates"] == []


@pytest.mark.parametrize("held", ["held", "not_held"])
def test_the_clause_is_deferred_only_while_learns_verifier_finds_the_passage(evidence, held):
    _, _, root, _, _ = evidence
    assert verifier.deferred() == [learn.DEFERRED_CLAUSE]
    if held == "not_held":
        path = root / "specs/phase-plans-v1.md"
        lines = path.read_text(encoding="utf-8").split("\n")
        (start,) = [i for i, line in enumerate(lines) if line.startswith(learn.AMENDMENT_OPENING)]
        path.write_text("\n".join(lines[:start] + lines[start + 8 :]), encoding="utf-8")
        assert verifier.coverage_errors(root) == [
            "clause deferred without the roadmap's words: " + learn.DEFERRED_CLAUSE
        ]
    else:
        assert verifier.coverage_errors(root) == []


def test_controls_bind_the_plans_rows_and_no_test_runs_in_two_commands():
    assert verifier.clause_errors() == []
    call_paths, learn_paths = learn.host_call_paths(), learn.learn_test_paths()
    own = verifier.experiment_test_paths()
    assert not any(learn._selected(p, call_paths) or learn._selected(p, learn_paths) for p in own)
    for node in verifier.ALL_CONTROL_COUNTS:
        file = node.split("::")[0]
        in_call = learn._selected(file, call_paths) or learn._selected(file, learn_paths)
        assert (verifier.control_source(node) == LEARN_CALL) == in_call
        if not in_call:
            assert file in own
            continue
        command = verifier.call_command(node)
        assert (command == "route") == learn._selected(file, learn.route_call_paths())
        assert (command == "learn") == (file in learn_paths and command != "route")


def plan_controls():
    """(id, bracketed count) for every "main" id the plan's clause tables write out, in order."""
    text = (ROOT / "plans/phase-plan-v1-EXPERIMENT.md").read_text(encoding="utf-8")
    section = text.split("## Criteria, clause by clause")[1].split("## Readings")[0]
    found, paths, current = [], {}, None
    for line in section.splitlines():
        if not line.startswith("| ") or line.startswith(("| P |", "| ---")):
            continue
        mode, parts = None, line.split("`")
        for index, part in enumerate(parts):
            if index % 2 == 0:
                for word in re.findall(r"\b(main|D)\b", part):
                    mode = word
                continue
            if "::" not in part:
                continue
            file, _, name = part.partition("::")
            if "/" in file:
                paths[file.rsplit("/", 1)[1]] = current = file
            elif file:
                current = paths[file]
            after = re.match(r"\s*\[(\d+)\]", parts[index + 1] if index + 1 < len(parts) else "")
            if mode == "main":
                found.append((f"{current}::{name}", int(after.group(1)) if after else 1))
    return found


def test_the_controls_are_the_plans_cases_each_counted_from_one_command():
    counts, gate = verifier.CONTROL_COUNTS, verifier.GATE_CONTROL_COUNTS
    assert (len(counts), sum(counts.values())) == (110, 269)
    assert (len(gate), sum(gate.values())) == (4, 80)
    by_source = {}
    for node, count in verifier.ALL_CONTROL_COUNTS.items():
        source = verifier.control_source(node)
        key = verifier.call_command(node) if source == LEARN_CALL else source
        key = "gate" if node in gate else key
        by_source[key] = by_source.get(key, 0) + count
    assert by_source == {"route": 14, "learn": 17, EXPERIMENT: 238, "gate": 80}
    assert sum(c for n, c in counts.items() if verifier.call_command(n) == "host") == 0
    written = plan_controls()
    for node, count in written:
        assert verifier.ALL_CONTROL_COUNTS.get(node) == count, (node, count)
    assert set(counts) <= {node for node, _ in written}


def test_this_verifiers_command_takes_its_flags_from_learns_command(monkeypatch):
    """The flags are taken from LEARN's command, not written out here: a new one appears in both."""
    command = verifier.experiment_command("<python>", "<temporary>")
    assert command[1:6] == learn.learn_command("<python>", "<temporary>")[1:6]
    assert command[5].startswith("faulthandler_timeout=")

    def replaced(python, temporary):
        return [
            python,
            "-m",
            "pytest",
            "-q",
            "-o",
            "faulthandler_timeout=7",
            *learn.learn_test_paths(),
            "--deselect",
            "x",
        ]

    monkeypatch.setattr(learn, "learn_command", replaced)
    command = verifier.experiment_command("<python>", "<temporary>")
    assert command[:6] == ["<python>", "-m", "pytest", "-q", "-o", "faulthandler_timeout=7"]
    assert command[6:-2] == list(verifier.experiment_test_paths())
    assert command[-2].startswith("--junitxml=")
    assert command[-1].startswith("--basetemp=")


def _move_to_contention(nodes):
    def apply(patch):
        name = "EC-EXPERIMENT-2/respect-contention"
        patch.setitem(verifier.CLAUSES, name, ("EC-EXPERIMENT-2", verifier.NOT_COVERED, nodes))

    return apply


CLAUSE_FAULTS = {
    "covered_without_a_control": (
        lambda patch: patch.setitem(
            verifier.CLAUSES,
            "EC-EXPERIMENT-3/bounded-rollout",
            ("EC-EXPERIMENT-3", verifier.COVERED, ()),
        ),
        "clause covered with no control bound: EC-EXPERIMENT-3/bounded-rollout",
    ),
    "not_covered_with_a_control": (
        _move_to_contention((verifier._READINESS,)),
        "clause not covered but bound to a control: EC-EXPERIMENT-2/respect-contention",
    ),
    "not_covered_naming_no_need": (
        lambda patch: patch.delitem(verifier.NEEDS, "EC-EXPERIMENT-2/respect-contention"),
        "clause not covered and naming no need: EC-EXPERIMENT-2/respect-contention",
    ),
    "another_clause_deferred": (
        lambda patch: patch.setitem(
            verifier.CLAUSES,
            "EC-EXPERIMENT-2/respect-contention",
            ("EC-EXPERIMENT-2", verifier.DEFERRED, ()),
        ),
        "clause that may not be deferred: EC-EXPERIMENT-2/respect-contention",
    ),
    "control_bound_to_no_clause": (
        lambda patch: patch.setitem(
            verifier.CLAUSES,
            "EC-EXPERIMENT-3/bounded-rollout",
            ("EC-EXPERIMENT-3", verifier.COVERED, (verifier._RECORDED,)),
        ),
        "a control is bound to no clause",
    ),
}


@pytest.mark.parametrize("fault", list(CLAUSE_FAULTS))
def test_a_clause_with_a_wrong_status_or_binding_is_an_error(monkeypatch, fault):
    assert verifier.clause_errors() == []
    change, error = CLAUSE_FAULTS[fault]
    change(monkeypatch)
    assert error in verifier.clause_errors()


def test_records_must_agree_with_the_verifier(evidence):
    _, _, root, _, _ = evidence
    coverage = json.loads((ROOT / "evidence/EXPERIMENT/coverage.json").read_text())
    delta = json.loads((ROOT / "evidence/EXPERIMENT/spec-delta.json").read_text())
    assert coverage == verifier._coverage_document()
    assert delta == {**verifier.SPEC_DELTA, "closeout_status": "verification_pending"}
    for name in ("coverage.json", "spec-delta.json"):
        shutil.copyfile(ROOT / "evidence/EXPERIMENT" / name, root / "evidence/EXPERIMENT" / name)
    assert verifier.coverage_errors(root) == []


_RELEASE = "EC-EXPERIMENT-3/release-holdout-remains-untouched"
RECORD_FAULTS = {
    "control_count": (
        "coverage.json",
        lambda c: c["controls"][verifier._QUEUE]["counts"].update(Linux=2),
        "EXPERIMENT coverage record disagrees on a control: " + verifier._QUEUE,
    ),
    "clause_status": (
        "coverage.json",
        lambda c: c["clauses"]["EC-EXPERIMENT-2/respect-contention"].update(status="covered"),
        "EXPERIMENT coverage record disagrees on a clause: EC-EXPERIMENT-2/respect-contention",
    ),
    "limit_without_its_issue": (
        "coverage.json",
        lambda c: c["clauses"][_RELEASE]["limits"][0].update(issues=[]),
        "EXPERIMENT coverage misstates a clause's limits: " + _RELEASE,
    ),
    "closeout_decision": (
        "spec-delta.json",
        lambda d: d.update(decision="roadmap_amendment"),
        "malformed EXPERIMENT spec-delta",
    ),
}


@pytest.mark.parametrize("fault", list(RECORD_FAULTS))
def test_a_record_that_disagrees_is_an_error(evidence, fault):
    _, _, root, _, _ = evidence
    assert verifier.coverage_errors(root) == []
    name, change, error = RECORD_FAULTS[fault]
    path = root / "evidence/EXPERIMENT" / name
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value))
    assert verifier.coverage_errors(root) == [error]


# ---- The collector ----------------------------------------------------------------------------


class Children:
    """Stands in for host._run: records each child's command, environment and bound."""

    def __init__(self, tmp_path, seconds=None, clock=None, learn_receipt=None):
        self.calls, self.tmp_path, self.seconds, self.clock = [], tmp_path, seconds or {}, clock
        self.learn_receipt = learn_receipt or {"os": "Linux", "duration_seconds": 1.0}

    def kind(self, command):
        if verifier.LEARN_CALL_SOURCE in command:
            return "learn_call"
        if learn.PROVENANCE_PROBE in command:
            return "probe"
        return "static" if "ruff" in command else "experiment"

    def __call__(self, command, *, cwd, env, timeout, capture=True, launched=None):
        kind = self.kind(command)
        home = Path(env.get("HOME", "")) if env.get("HOME") else None
        self.calls.append(
            {
                "kind": kind,
                "command": list(command),
                "env": dict(env),
                "timeout": timeout,
                "home_empty": home is not None and home.is_dir() and not any(home.iterdir()),
            }
        )
        if launched is not None:
            launched.append(list(command))
        if self.clock is not None:
            self.clock.now += self.seconds.get(kind, 0.0)
        if kind == "learn_call":
            Path(command[-1]).write_text(json.dumps(self.learn_receipt))
        if kind == "probe":
            return 0, json.dumps({"modules": {}, "source_root_matches": True}).encode(), False
        return 0, b"", False


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _checkout(root, env, expected_config=None):
    return {"repository": "r", "commit": "c" * 40, "clean": True, "git_config_sha256": GIT_CONFIG}


@pytest.fixture
def collection(tmp_path, monkeypatch):
    companion = tmp_path / "companion"
    (companion / "phase-loop-runtime").mkdir(parents=True)
    for name in list(os.environ):
        monkeypatch.delenv(name)
    step = {
        "PATH": "/usr/bin",
        "HOME": str(tmp_path / "runner-home"),
        "USERPROFILE": str(tmp_path / "runner-home"),
        "GITHUB_RUN_ID": "3003",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REPOSITORY": RUN["repository"],
        "GITHUB_REF": MAIN,
        "GITHUB_TOKEN": "not-a-secret",
        "RUNNER_TEMP": str(tmp_path / "runner-temp"),
        "BAML_CLI": "/opt/baml",
        "JEVDRILL_AGENT_HARNESS_PYTHON": str(tmp_path / "python"),
        "UNRELATED_SETTING": "kept for the LEARN call only",
    }
    (tmp_path / "runner-temp").mkdir()
    for name, value in step.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(verifier, "input_digest", lambda _root: "fixture")
    monkeypatch.setattr(host, "checkout_state", _checkout)
    return companion, step


_KINDS = {"experiment": "learn", "static": "static", "probe": "probe"}


def test_the_learn_call_starts_from_the_steps_environment_and_experiment_children_get_the_allowlist(
    collection, tmp_path, monkeypatch
):
    companion, step = collection
    children = Children(tmp_path)
    monkeypatch.setattr(host, "_run", children)
    manifest = verifier.collect(ROOT, companion)
    assert [c["kind"] for c in children.calls] == ["learn_call", "experiment", "static", "probe"]
    call = children.calls[0]
    # pytest names the running test in the environment; the step gave everything else.
    given = {k: v for k, v in call["env"].items() if k != "PYTEST_CURRENT_TEST"}
    assert given == step and manifest["learn_call"]["environment_unchanged"] is True
    assert manifest["learn_call"]["command"] == list(verifier.LEARN_CALL_COMMAND)
    assert call["timeout"] == verifier.LEARN_CALL_WATCHDOG_SECONDS
    assert manifest["ref"] == MAIN
    for child in children.calls[1:]:
        env, kind = child["env"], _KINDS[child["kind"]]
        assert not any(n.startswith(learn.FORBIDDEN_PREFIXES) for n in env)
        assert set(env) <= {
            *host.INHERITED_VARIABLES,
            *learn._HOME_VARIABLES,
            *learn.CHILD_VARIABLES[kind],
        }
        assert env["HOME"] == env["USERPROFILE"] and child["home_empty"]
        assert env["HOME"] != step["HOME"] and "BAML_CLI" not in env
        assert learn.environment_errors(sorted(env), kind) == []
    experiment_env = children.calls[1]["env"]
    assert experiment_env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"
    assert manifest["experiment_controls"]["environment"] == sorted(experiment_env)
    assert manifest["module_provenance"]["environment"] == sorted(children.calls[3]["env"])


def test_a_collector_that_changed_the_environment_before_the_learn_call_is_seen(
    collection, tmp_path, monkeypatch
):
    companion, _ = collection
    monkeypatch.setattr(host, "_run", Children(tmp_path))

    def leaking(root, env, expected_config=None):
        os.environ["JEVDRILL_TEST_PYTHON"] = "added before the LEARN call"
        return _checkout(root, env, expected_config)

    monkeypatch.setattr(host, "checkout_state", leaking)
    manifest = verifier.collect(ROOT, companion)
    assert manifest["learn_call"]["environment_unchanged"] is False


def test_the_learn_calls_interval_is_its_own_and_experiment_children_get_the_remaining_time(
    collection, tmp_path, monkeypatch
):
    companion, _ = collection
    clock = Clock()
    seconds = {"learn_call": 700.0, "experiment": 300.0, "static": 5.0}
    children = Children(tmp_path, seconds, clock)
    monkeypatch.setattr(host, "_run", children)
    monkeypatch.setattr(verifier, "_now", clock)

    def read(root, env, expected_config=None):
        # Each git read takes a second of EXPERIMENT's part: one before the LEARN call, one after
        # the probe. A timer started before the first, or stopped after the last, is not the call's.
        clock.now += 1.0
        return _checkout(root, env, expected_config)

    monkeypatch.setattr(host, "checkout_state", read)
    manifest = verifier.collect(ROOT, companion)
    parts = manifest["parts"]
    assert parts["learn_call_seconds"] == manifest["learn_call"]["seconds"] == 700.0
    assert parts["experiment_seconds"] == manifest["duration_seconds"] - 700.0 == 307.0
    timeouts = {c["kind"]: c["timeout"] for c in children.calls}
    assert timeouts["experiment"] == verifier.EXPERIMENT_BOUND_SECONDS - 1.0
    assert timeouts["static"] == verifier.EXPERIMENT_BOUND_SECONDS - 301.0
    assert timeouts["probe"] == verifier.EXPERIMENT_BOUND_SECONDS - 306.0
    assert manifest["proof_cost_target_exceeded"] is True


def test_a_learn_collection_error_is_kept_in_the_receipt_and_rejected(
    collection, evidence, tmp_path, monkeypatch
):
    companion, _ = collection
    receipts, reference, root, _, _ = evidence
    error = {"collection_error": "the companion checkout is missing"}
    monkeypatch.setattr(host, "_run", Children(tmp_path, learn_receipt=error))
    manifest = verifier.collect(ROOT, companion)
    assert manifest["inherited_learn"] == error
    linux(receipts)["inherited_learn"] = manifest["inherited_learn"]
    assert "Linux: the LEARN call's collection failed: the companion checkout is missing" in (
        errors_of(receipts, reference, root)
    )


def test_gate_control_counts_are_this_files_own():
    counts, v = verifier.GATE_CONTROL_COUNTS, verifier._V
    assert counts[v + "test_reducer_rejects_each_native_fault_with_its_own_error"] == len(
        NATIVE_FAULTS
    )
    assert counts[v + "test_reducer_rejects_each_runtime_fault_with_its_own_error"] == len(
        RUNTIME_FAULTS
    )
    assert counts[v + "test_reducer_rejects_a_control_missing_from_the_learn_call"] == len(
        LEARN_CALL_CONTROLS
    )
    assert (
        counts[v + "test_owner_input_clauses_are_reported_not_covered_and_the_verdict_is_blocked"]
        == 1
    )
    assert len({f[0] for f in NATIVE_FAULTS}) == len(NATIVE_FAULTS)
    assert len({f[0] for f in RUNTIME_FAULTS}) == len(RUNTIME_FAULTS)


# This verifier's own figures: each stated once, on a line of its own.
OWN_FIGURES = (
    "EXPERIMENT_BOUND_SECONDS",
    "MAX_LEARN_CALL_WATCHDOG_GRACE_SECONDS",
    "LEARN_CALL_OVERHEAD_SECONDS",
)


def test_no_learn_host_or_route_figure_is_copied():
    lines = (ROOT / "scripts/verify_experiment_phase.py").read_text(encoding="utf-8").splitlines()
    own = [line for line in lines if re.match(rf"({'|'.join(OWN_FIGURES)}) = \d+  # ", line)]
    assert len(own) == len(OWN_FIGURES), own
    figures = {
        *map(str, host.COMPANION_TOTALS.values()),
        str(host.DISCOVERY_TOTAL),
        str(host.HOST_BOUND_SECONDS),
        str(host.TOTAL_LIMIT_SECONDS),
        str(host.INHERITED_BOUND_SECONDS),
        str(host.INHERITED_BOUND_SECONDS + host.INHERITED_WATCHDOG_GRACE_SECONDS),
        str(host.PROOF_COST_TARGET_SECONDS),
        str(host.KILLED_CHILD_WAIT_SECONDS),
        str(learn.LEARN_BOUND_SECONDS),
        str(learn.HOST_CALL_WATCHDOG_GRACE_SECONDS),
        str(learn.MAX_HOST_CALL_WATCHDOG_GRACE_SECONDS),
        str(learn.HOST_CALL_OVERHEAD_SECONDS),
        str(learn.HOST_AFTER_DEADLINE_READS_SECONDS),
        str(host.TOTAL_LIMIT_SECONDS + learn.HOST_CALL_WATCHDOG_GRACE_SECONDS),
        str(host.TOTAL_LIMIT_SECONDS + learn.LEARN_BOUND_SECONDS),
    }
    rest = "\n".join(line for line in lines if line not in own)
    literals = set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", rest))
    assert not literals & figures, literals & figures


def test_the_watchdog_grace_is_computed_and_at_most_120():
    grace = verifier.LEARN_CALL_WATCHDOG_GRACE_SECONDS
    assert grace == 2 * host.KILLED_CHILD_WAIT_SECONDS + learn.HOST_AFTER_DEADLINE_READS_SECONDS
    assert grace <= verifier.MAX_LEARN_CALL_WATCHDOG_GRACE_SECONDS == 120
    assert verifier.LEARN_CALL_WATCHDOG_SECONDS == (
        host.TOTAL_LIMIT_SECONDS
        + learn.HOST_CALL_WATCHDOG_GRACE_SECONDS
        + learn.LEARN_BOUND_SECONDS
        + grace
    )


def test_a_local_collection_writes_no_status_and_no_verdict(
    evidence, tmp_path, monkeypatch, capsys
):
    receipts, reference, _, _, _ = evidence
    output = tmp_path / "output"
    monkeypatch.setattr(verifier, "OUTPUT", output)
    monkeypatch.setattr(verifier, "collect", lambda _root, _companion: linux(receipts))
    monkeypatch.setattr(verifier, "reference_state", lambda _root, _companion: reference)
    verifier.main(["--local-only", "--agent-harness", str(tmp_path)])
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) == {"local_errors", "inherited_errors", "inherited_host_errors"}
    assert [p.name for p in output.iterdir()] == ["platforms"]
    assert len(list((output / "platforms").iterdir())) == 1


def test_there_is_no_software_only_mode_and_no_study_file(tmp_path):
    with pytest.raises(SystemExit) as refused:
        verifier.main(["--software-only", "--agent-harness", str(tmp_path)])
    assert refused.value.code == 2
    text = (ROOT / "scripts/verify_experiment_phase.py").read_text(encoding="utf-8")
    for word in ("software-only", "empirical_errors", "study-proposal", "70af8b01"):
        assert word not in text, word


_OWN_INPUTS = (
    "evidence/EXPERIMENT/coverage.json",
    "evidence/EXPERIMENT/spec-delta.json",
    "plans/phase-plan-v1-EXPERIMENT.md",
    ".github/workflows/experiment.yml",
    ".github/workflows/experiment-phase.yml",
    "research/evaluation/discovery-calibration/protocol.json",
)
_STUDY_FILES = (
    "evidence/EXPERIMENT/study-proposal.json",
    "evidence/EXPERIMENT/development-study.json",
    "evidence/EXPERIMENT/study-authorization.json",
)


def test_the_input_digest_moves_with_its_own_files_and_with_no_study_file(tmp_path, monkeypatch):
    monkeypatch.setattr(learn, "input_digest", lambda _root: "learn")
    for name in _OWN_INPUTS:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("a")
    base = verifier.input_digest(tmp_path)
    for name in _OWN_INPUTS:
        (tmp_path / name).write_text("b")
        assert verifier.input_digest(tmp_path) != base, name
        (tmp_path / name).write_text("a")
    for name in _STUDY_FILES:
        (tmp_path / name).write_text("{}")
    assert verifier.input_digest(tmp_path) == base
    monkeypatch.setattr(learn, "input_digest", lambda _root: "another")
    assert verifier.input_digest(tmp_path) != base


def test_the_runtime_mode_hands_prove_this_verifiers_digest(tmp_path, monkeypatch, capsys):
    calls = []

    def prove(image_id, *, input_digest, out, root):
        calls.append((image_id, input_digest, out, root))
        return {"status": "passed"}

    monkeypatch.setattr(runtime, "prove", prove)
    out = tmp_path / "out"
    assert verifier.main(["--runtime", IMAGE_ID, "--out", str(out)]) == 0
    assert calls == [(IMAGE_ID, verifier.input_digest, out, verifier.ROOT)]
    assert json.loads(capsys.readouterr().out) == {"status": "passed"}


@pytest.mark.parametrize("outcome", ["refused", "failed"])
def test_the_runtime_mode_reports_a_refusal_or_a_failed_receipt(
    tmp_path, monkeypatch, capsys, outcome
):
    def prove(image_id, *, input_digest, out, root):
        if outcome == "refused":
            raise ValueError("This proof requires an explicit Linux worker.")
        return {"status": "failed"}

    monkeypatch.setattr(runtime, "prove", prove)
    assert verifier.main(["--runtime", IMAGE_ID, "--out", str(tmp_path / "out")]) == 1
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    if outcome == "refused":
        assert "This proof requires an explicit Linux worker." in captured.err
    else:
        assert json.loads(captured.out) == {"status": "failed"}


@pytest.mark.parametrize("ref", ["main", "another_ref"])
def test_a_verdict_names_its_ref_and_only_mains_can_list_the_gate(evidence, monkeypatch, ref):
    receipts, reference, root, directory, _ = evidence
    _unblocked(monkeypatch)
    named = MAIN if ref == "main" else "refs/heads/other"
    reference["ref"] = named
    for manifest in receipts:
        manifest["ref"] = named
    report = verifier.verdict(receipts, reference, root, runtime=directory)
    assert report["ref"] == named and report["errors"] == [] and report["controls_passed"]
    if ref == "main":
        assert report["on_main"] is True and report["status"] == "passed"
        assert report["produced_if_gates"] == ["IF-0-EXPERIMENT-1"]
    else:
        assert report["on_main"] is False and report["status"] == "blocked"
        assert report["produced_if_gates"] == []


def test_verifier_outputs_are_ignored_by_git():
    for path in (
        "evidence/EXPERIMENT/platforms/Linux-3.14.json",
        "evidence/EXPERIMENT/verification.json",
    ):
        result = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT, check=False
        )
        assert result.returncode == 0, path


# ---- The workflow's text (SL-4b). These read the file; none runs the workflow. -----------------

WORKFLOWS = ROOT / ".github/workflows"
REQUIRE_MAIN = {
    "name": "Require main",
    "shell": "bash",
    "run": 'test "$GITHUB_REF" = refs/heads/main',
}
RUNTIME_DIRECTORY = "${{ runner.temp }}/experiment-runtime"


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))


def _uses(step, action):
    return step.get("uses", "").startswith(action + "@")


@pytest.mark.parametrize("name", ["host", "learn", "experiment-phase"])
def test_a_dispatched_workflow_keeps_its_trigger_permissions_and_pins(name):
    text = (WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    # PyYAML reads the key `on` as true (YAML 1.1), so the trigger is under True.
    assert "on" not in workflow
    assert list(workflow[True]) == ["workflow_dispatch"]
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert list(inputs) == ["companion_ref"]
    assert inputs["companion_ref"]["required"] is True
    assert inputs["companion_ref"]["type"] == "string"
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert all("permissions" not in job for job in jobs.values())
    for word in ("secrets.", "github.token", "GITHUB_TOKEN", "docker login", "login-action"):
        assert word not in text, word
    steps = [step for job in jobs.values() for step in job["steps"]]
    uses = [step["uses"] for step in steps if "uses" in step]
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", item) for item in uses)
    checkouts = [step for step in steps if _uses(step, "actions/checkout")]
    assert checkouts
    assert all(step.get("with", {}).get("persist-credentials") is False for step in checkouts)


def test_the_native_job_is_learns_with_only_the_declared_differences():
    """LEARN's native job with this verifier, its artifacts, a 60-minute limit and the first
    step every job has; comments aside, nothing else differs."""
    text = (WORKFLOWS / "learn.yml").read_text(encoding="utf-8")
    for old, new in (
        ("verify_learn_phase.py", "verify_experiment_phase.py"),
        ("learn-native-", "experiment-native-"),
        ("evidence/LEARN/platforms", "evidence/EXPERIMENT/platforms"),
    ):
        text = text.replace(old, new)
    expected = yaml.safe_load(text)["jobs"]["native"]
    expected["timeout-minutes"] = 60
    expected["steps"].insert(0, REQUIRE_MAIN)
    assert _workflow("experiment-phase")["jobs"]["native"] == expected


def test_the_native_jobs_timeout_holds_the_learn_call_experiments_part_and_the_other_steps():
    """From the bounds the verifiers load, never from a measured time."""
    jobs = _workflow("experiment-phase")["jobs"]
    # As LEARN's test: twice the largest time a hosted job has spent outside its collection.
    other_steps = 120
    needed = (
        verifier.LEARN_CALL_WATCHDOG_SECONDS
        + verifier.EXPERIMENT_BOUND_SECONDS
        + host.KILLED_CHILD_WAIT_SECONDS
        + other_steps
    )
    timeout = jobs["native"]["timeout-minutes"]
    assert timeout * 60 >= needed, (timeout, needed)
    assert timeout == 60
    assert jobs["runtime"]["timeout-minutes"] == 15
    assert jobs["reduce"]["timeout-minutes"] == 15


def test_the_reduction_needs_both_jobs_and_each_result_is_required_before_any_download():
    # No step or job of the workflow continues after an error, comments included.
    text = (WORKFLOWS / "experiment-phase.yml").read_text(encoding="utf-8")
    assert "continue-on-error" not in text
    job = _workflow("experiment-phase")["jobs"]["reduce"]
    assert job["needs"] == ["native", "runtime"] and job["if"] == "always()"
    steps = job["steps"]
    names = [step.get("name") for step in steps]
    guards = [
        names.index("Require successful native jobs"),
        names.index("Require a successful runtime job"),
    ]
    # Each guard is exactly its three keys: no `if`, and nothing else.
    for guard, need, variable in zip(
        guards, ("native", "runtime"), ("NATIVE_RESULT", "RUNTIME_RESULT"), strict=True
    ):
        assert steps[guard] == {
            "name": names[guard],
            "env": {variable: "${{ needs." + need + ".result }}"},
            "run": f'test "${variable}" = success',
        }
    # The two guards are the first steps with an environment, and come before both downloads.
    assert [index for index, step in enumerate(steps) if "env" in step][:2] == guards
    downloads = [i for i, step in enumerate(steps) if _uses(step, "actions/download-artifact")]
    assert len(downloads) == 2 and guards[0] < guards[1] < downloads[0]
    learn_upload = [
        step
        for step in _workflow("learn")["jobs"]["reduce"]["steps"]
        if _uses(step, "actions/upload-artifact")
    ]
    upload = [step for step in steps if _uses(step, "actions/upload-artifact")]
    assert len(upload) == len(learn_upload) == 1 and upload[0]["if"] == learn_upload[0]["if"]
    assert upload[0]["with"] == {
        "name": "experiment-verification",
        "path": "evidence/EXPERIMENT/verification.json",
        "if-no-files-found": "error",
    }
    # The verdict upload is the step right after the reduction, and the job's last.
    reduce = next(index for index, step in enumerate(steps) if step.get("id") == "reduce")
    assert steps[reduce + 1 :] == upload


def test_the_runtime_job_has_no_environment_no_expression_in_a_command_and_no_login():
    jobs = _workflow("experiment-phase")["jobs"]
    job = jobs["runtime"]
    assert "env" not in job and "needs" not in job and "permissions" not in job
    assert job["runs-on"] == "ubuntu-latest"
    for step in job["steps"]:
        assert "env" not in step, step
        assert "${{" not in step.get("run", ""), step
        assert "login" not in step.get("run", ""), step
    actions = [step["uses"].partition("@")[0] for step in job["steps"] if "uses" in step]
    assert sorted(set(actions)) == [
        "actions/checkout",
        "actions/setup-python",
        "actions/upload-artifact",
        "astral-sh/setup-uv",
    ]
    # One checkout, of this repository: no companion.
    checkouts = [step for step in job["steps"] if _uses(step, "actions/checkout")]
    assert [step["with"] for step in checkouts] == [{"persist-credentials": False}]
    assert all("npm" not in step.get("run", "") for step in job["steps"])
    for name, other in jobs.items():
        if name != "runtime":
            assert "docker" not in json.dumps(other).lower(), name


def test_the_runtime_job_pulls_only_the_pinned_digest():
    text = (WORKFLOWS / "experiment-phase.yml").read_text(encoding="utf-8")
    steps = _workflow("experiment-phase")["jobs"]["runtime"]["steps"]
    lines = [line.strip() for step in steps for line in step.get("run", "").splitlines()]
    docker = [line for line in lines if "docker" in line]
    assert docker[0] == f"docker pull --platform linux/amd64 {runtime.PINNED_IMAGE}"
    inspect = f"id=\"$(docker image inspect --format '{{{{.Id}}}}' {runtime.PINNED_IMAGE})\""
    # The timed probe's inspect, the warm-up's start, then the proof's inspect: the same text.
    assert docker[1] == inspect
    assert docker[2] == (
        "docker run --rm --pull=never --network=none --entrypoint=node "
        f"{runtime.PINNED_IMAGE} -e ''"
    )
    # The fourth is a script's name, which holds "docker"; it is not a docker command.
    assert docker[3] == "uv run python scripts/time_docker_info.py"
    assert docker[4] == inspect
    assert len(docker) == 5
    assert set(re.findall(r"sha256:[0-9a-f]*", text)) == {runtime.PINNED_DIGEST}


def test_the_runtime_job_starts_the_pinned_image_twice_between_the_pull_and_the_proof():
    steps = _workflow("experiment-phase")["jobs"]["runtime"]["steps"]
    names = [step.get("name") for step in steps]
    assert names.count("Start the pinned image twice") == 1
    index = names.index("Start the pinned image twice")
    step = steps[index]
    # Exactly its three keys: no `env`, no `if`, no `continue-on-error`, no time limit.
    assert sorted(step) == ["name", "run", "shell"]
    assert step["shell"] == "bash"
    assert [line.strip() for line in step["run"].splitlines()] == [
        "for start in first second; do",
        'began="$(date +%s%N)"',
        (
            "docker run --rm --pull=never --network=none --entrypoint=node "
            f"{runtime.PINNED_IMAGE} -e ''"
        ),
        (
            'echo "$start plain start of the pinned image after the probe: '
            '$(( ($(date +%s%N) - began) / 1000000 )) ms"'
        ),
        "done",
    ]
    assert steps[index - 1]["name"] == "Time the probe on the image's first start"
    assert steps[index + 1]["name"] == "Time docker info before the proof"


def test_the_runtime_job_times_the_probe_between_the_pull_and_the_two_starts():
    steps = _workflow("experiment-phase")["jobs"]["runtime"]["steps"]
    names = [step.get("name") for step in steps]
    assert names.count("Time the probe on the image's first start") == 1
    index = names.index("Time the probe on the image's first start")
    step = steps[index]
    # Exactly its three keys: no `env`, no `if`, no `continue-on-error`, no time limit.
    assert sorted(step) == ["name", "run", "shell"]
    assert step["shell"] == "bash"
    assert [line.strip() for line in step["run"].splitlines()] == [
        f"id=\"$(docker image inspect --format '{{{{.Id}}}}' {runtime.PINNED_IMAGE})\"",
        'uv run python scripts/time_development_probe.py "$id"',
    ]
    assert steps[index - 1]["name"] == "Pull the pinned image"
    assert steps[index + 1]["name"] == "Start the pinned image twice"


def test_the_runtime_job_times_docker_info_between_the_two_starts_and_the_proof():
    steps = _workflow("experiment-phase")["jobs"]["runtime"]["steps"]
    names = [step.get("name") for step in steps]
    assert names.count("Time docker info before the proof") == 1
    index = names.index("Time docker info before the proof")
    step = steps[index]
    # Exactly its three keys: no `env`, no `if`, no `continue-on-error`, no time limit.
    assert sorted(step) == ["name", "run", "shell"]
    assert step["shell"] == "bash"
    assert step["run"] == "uv run python scripts/time_docker_info.py"
    assert steps[index - 1]["name"] == "Start the pinned image twice"
    assert "--runtime" in steps[index + 1].get("run", "")


def test_the_runtime_step_checks_its_own_environment_before_the_proof():
    steps = _workflow("experiment-phase")["jobs"]["runtime"]["steps"]
    proof = next(step for step in steps if "--runtime" in step.get("run", ""))
    assert proof["shell"] == "bash"
    lines = [line.strip() for line in proof["run"].splitlines()]
    # Names only: the environment is read once, through `cut`, which keeps each name alone.
    # Of the line's own commands only `grep` finding no name is let pass.
    names = (
        "names=\"$(env -0 | cut -z -d= -f1 | tr '\\0' '\\n' "
        "| { LC_ALL=C grep -i -E 'TOKEN|SECRET|PASSWORD|CREDENTIAL' || [ $? -eq 1 ]; } | tr '\\n' ' ')\""
    )
    assert lines[:5] == [
        names,
        'if [ -n "$names" ]; then',
        (
            "echo \"::error::this step's environment holds a name that reads as a credential: "
            '$names" >&2'
        ),
        "exit 1",
        "fi",
    ]
    assert "|| true" not in proof["run"]
    inspect = next(i for i, line in enumerate(lines) if "docker image inspect" in line)
    run = next(i for i, line in enumerate(lines) if "verify_experiment_phase.py --runtime" in line)
    assert 4 < inspect < run == len(lines) - 1
    assert len(re.findall(r"\benv\b", proof["run"])) == 1
    for word in ("printenv", "declare", "export", "compgen", "${!", "set -x", "$GITHUB_ENV"):
        assert word not in proof["run"], word
    assert [line for line in lines if line.startswith(("echo", "printf"))] == [lines[2]]


@pytest.mark.skipif(sys.platform != "linux", reason="the runtime job runs on hosted Linux only")
@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ((b"SYNTHETIC_\xff_TOKEN",), b"SYNTHETIC_\xff_TOKEN "),
        ((b"PLAIN_\xff",), b""),
        ((b"synthetic_password", b"PLAIN"), b"synthetic_password "),
        ((), b""),
    ],
    ids=["a match that is not UTF-8", "no match that is not UTF-8", "a match", "no match"],
)
def test_the_environment_check_names_every_match_in_a_utf8_locale(names, expected):
    """The line itself, run with made-up names (Consiliency/jevdrill#253). In a UTF-8 locale
    `grep` reads a list that is not valid UTF-8 as a binary file: it prints no line of it and
    still exits 0, which the check would read as "no names"."""
    steps = _workflow("experiment-phase")["jobs"]["runtime"]["steps"]
    proof = next(step for step in steps if "--runtime" in step.get("run", ""))
    line = proof["run"].splitlines()[0]
    assert line.startswith("names=")
    environment = {b"PATH": os.fsencode(os.environ["PATH"]), b"LC_ALL": b"C.UTF-8"}
    result = subprocess.run(
        # The flags GitHub runs `shell: bash` with.
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", line + '\nprintf %s "$names"'],
        env=environment | dict.fromkeys(names, b"x"),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, expected), result.stderr


def test_the_runtime_files_travel_outside_the_checkout_and_nothing_runs_before_the_reduction():
    jobs = _workflow("experiment-phase")["jobs"]
    runtime_steps = jobs["runtime"]["steps"]
    proof = next(step for step in runtime_steps if "--runtime" in step.get("run", ""))
    assert proof["run"].rstrip().endswith('--out "$RUNNER_TEMP/experiment-runtime"')
    upload = [step for step in runtime_steps if _uses(step, "actions/upload-artifact")]
    assert len(upload) == 1 and upload[0]["if"] == "always()"
    assert upload[0]["with"] == {
        "name": "experiment-runtime",
        "path": RUNTIME_DIRECTORY,
        "if-no-files-found": "error",
    }
    steps = jobs["reduce"]["steps"]
    reduce = next(index for index, step in enumerate(steps) if step.get("id") == "reduce")
    download = steps[reduce - 1]
    assert _uses(download, "actions/download-artifact")
    assert download["with"] == {"name": "experiment-runtime", "path": RUNTIME_DIRECTORY}
    assert steps[reduce] == {
        "id": "reduce",
        "run": "uv run python scripts/verify_experiment_phase.py --reduce-only --agent-harness "
        '.host/companion --runtime-receipt "$RUNNER_TEMP/experiment-runtime"',
    }
    native = next(step for step in steps if "pattern" in step.get("with", {}))
    pattern = native["with"]["pattern"]
    assert pattern == "experiment-native-*"
    assert not fnmatchcase("experiment-runtime", pattern)
    assert not fnmatchcase("experiment-verification", pattern)


def test_every_job_refuses_another_ref_first():
    jobs = _workflow("experiment-phase")["jobs"]
    assert sorted(jobs) == ["native", "reduce", "runtime"]
    for name, job in jobs.items():
        assert job["steps"][0] == REQUIRE_MAIN, name


def test_no_pushed_or_pull_request_workflow_checks_out_the_host_integration_or_pulls_an_image():
    triggered = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        trigger = yaml.safe_load(text)[True]
        events = {trigger} if isinstance(trigger, str) else set(trigger)
        if events & {"push", "pull_request", "pull_request_target"}:
            triggered.append(path.name)
            assert "agent-harness" not in text, path.name
            assert "docker" not in text.lower(), path.name
    assert {"contracts.yml", "experiment.yml", "route.yml", "unit.yml"} <= set(triggered)
