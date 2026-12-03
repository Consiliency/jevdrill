"""Linux runtime proof of the restricted development container, as one function.

`prove` is handed the function that digests the checkout's inputs. It calls that before and
after the container checks and reports `source_unchanged` itself. It writes its receipt and the
four files the receipt attests into a directory it is given, outside the checkout, the receipt
last. It has no command line: the runtime job's verifier calls it.
"""

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from uuid import uuid4

from jevdrill.contracts import ContractError
from jevdrill.integrations.archive import maintenance_lock
from jevdrill.integrations.development import DevelopmentRunner, IndependentDevelopmentGrader
from jevdrill.integrations.experiments import RestrictedContainerRunner

ROOT = Path(__file__).resolve().parents[1]
PINNED_IMAGE = (
    "docker.io/library/node:24-bookworm-slim"
    "@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54"
)
PINNED_DIGEST = PINNED_IMAGE.rpartition("@")[2]
EXPECTED_CHECKS = {
    "actual_baml_local_provider_and_restricted_evaluation",
    "recorded_comparisons_use_independent_restricted_grader",
    "unavailable_image_observed",
    "unavailable_image_rejected_by_runtime_probe",
    "independent_grader_uses_restricted_runtime_and_external_answers",
    "detached_child_observed",
    "restricted_container_limits",
    "container_client_retains_worker_custody",
    "container_and_detached_child_removed_after_worker_death",
    "custody_released_after_container_exit",
    "source_unchanged",
}
RUNTIME_TESTS = (
    "test_development_pair_uses_actual_baml_and_persistent_receipts",
    "test_development_cancel_before_start_survives_restart",
    "test_development_recovery_never_repeats_uncertain_call",
    "test_development_cancel_inflight_waits_and_prevents_second_call",
    "test_development_two_workers_cannot_dispatch_twice",
    "test_development_killed_worker_recovers_without_another_call",
    "test_actual_immediate_host_acceptance_is_bounded_and_not_redispatched",
    "test_actual_baml_artifact_worker_preserves_independent_checks[review]",
    "test_actual_baml_artifact_worker_preserves_independent_checks[documentation]",
    "test_resolved_pause_during_actual_call_prevents_later_call_and_retains_reservation",
    "test_five_arm_comparison_reserves_once_and_survives_restart_without_redispatch",
    "test_five_arm_cancellation_during_third_request_prevents_fourth_and_recovery_retry",
)
RECORDED_TESTS = {
    f"test_recorded_comparison_uses_restricted_grader[{mode}]": "tests.promotion.runtime_recorded_evidence"
    for mode in ("runtime_good", "runtime_bad")
}
RECEIPT_NAME = "development-runtime.json"
ARTIFACT_NAMES = (
    "tests.xml",
    "recorded-tests.xml",
    "restricted-comparison.log",
    "recorded-comparison.log",
)
SCHEMA_VERSION = 2
LOCAL_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


def runtime_tests_passed(path, returncode, expected=None):
    """Require every selected test exactly once, without skipped or failed evidence."""
    try:
        root = ET.parse(path).getroot()
    except OSError, ET.ParseError:
        return False
    cases = list(root.iter("testcase"))
    if expected is None:
        expected = dict.fromkeys(RUNTIME_TESTS, "tests.experiments.test_development")
    return (
        returncode == 0
        and Counter((case.get("name"), case.get("classname")) for case in cases)
        == Counter(expected.items())
        and not any(list(root.iter(tag)) for tag in ("skipped", "failure", "error"))
    )


def commands(python, out):
    """The runtime tests' and the recorded comparison's pytest commands, writing into `out`."""
    return (
        [
            python,
            "-m",
            "pytest",
            "-q",
            f"--junitxml={out}/tests.xml",
            *[f"tests/experiments/test_development.py::{name}" for name in RUNTIME_TESTS],
        ],
        [
            python,
            "-m",
            "pytest",
            "-q",
            f"--junitxml={out}/recorded-tests.xml",
            "tests/promotion/runtime_recorded_evidence.py",
        ],
    )


def inspect_image(image_id):
    """What docker reports of the local image."""
    return json.loads(
        subprocess.run(
            ["docker", "image", "inspect", image_id],
            capture_output=True,
            check=True,
            timeout=2,
        ).stdout
    )[0]


def versions():
    """Docker's client and server, and the installed `baml-bridge` and `jevdrill`."""
    reported = json.loads(
        subprocess.run(
            ["docker", "version", "--format", "{{json .}}"],
            capture_output=True,
            check=True,
            timeout=10,
        ).stdout
    )
    return {
        "docker_client": reported["Client"]["Version"],
        "docker_server": reported["Server"]["Version"],
        "baml_bridge": importlib.metadata.version("baml-bridge"),
        "jevdrill": importlib.metadata.version("jevdrill"),
    }


def observe(image_id, out, root):
    """Run the ten container checks; write the four files of `ARTIFACT_NAMES` into `out`.

    The held body, moved: the image id is a parameter, the run directory is `out`, and the
    digest lines are `prove`'s. Returns the outcomes and the two test runs' exit codes.
    """
    container = RestrictedContainerRunner(image_id)
    environment = dict(os.environ, JEVDRILL_DEVELOPMENT_IMAGE=image_id)
    junit = out / "tests.xml"
    command = commands(sys.executable, out)[0]
    test = subprocess.run(
        command, cwd=root, env=environment, capture_output=True, timeout=120, check=False
    )
    (out / "restricted-comparison.log").write_bytes(test.stdout + test.stderr)
    outcomes = {
        "actual_baml_local_provider_and_restricted_evaluation": runtime_tests_passed(
            junit, test.returncode
        )
    }
    recorded_junit = out / "recorded-tests.xml"
    recorded_command = commands(sys.executable, out)[1]
    recorded = subprocess.run(
        recorded_command, cwd=root, env=environment, capture_output=True, timeout=120, check=False
    )
    (out / "recorded-comparison.log").write_bytes(recorded.stdout + recorded.stderr)
    outcomes["recorded_comparisons_use_independent_restricted_grader"] = runtime_tests_passed(
        recorded_junit, recorded.returncode, RECORDED_TESTS
    )
    with tempfile.TemporaryDirectory(prefix="jevdrill-missing-runtime-") as temporary:
        missing_image = "sha256:" + uuid4().hex + uuid4().hex
        probe = subprocess.run(
            ["docker", "image", "inspect", missing_image],
            capture_output=True,
            timeout=2,
            check=False,
        )
        outcomes["unavailable_image_observed"] = (
            probe.returncode != 0 and b"no such image" in probe.stderr.lower()
        )
        runner = DevelopmentRunner(
            Path(temporary) / "worker.db",
            models={},
            cases={},
            container=RestrictedContainerRunner(missing_image),
            credential=lambda: None,
            authorize=lambda _: False,
        )
        outcomes["unavailable_image_rejected_by_runtime_probe"] = False
        if outcomes["unavailable_image_observed"]:
            try:
                runner._runtime()
            except ContractError as error:
                outcomes["unavailable_image_rejected_by_runtime_probe"] = (
                    str(error) == "development_container_unavailable"
                )
    with tempfile.TemporaryDirectory(prefix="jevdrill-independent-grade-") as temporary:
        grader = IndependentDevelopmentGrader(
            {"opaque-grading-key": {"inputs": [[2, 3], [5, 7]], "expected_answers": [5, 12]}},
            container=container,
            lock_path=Path(temporary) / "worker.lock",
            duration_ms=10_000,
            authorize=lambda key: key == "opaque-grading-key",
        )
        grades = grader.grade(
            "opaque-grading-key",
            [
                "function solve(a, b) { return a + b; }",
                "function solve(a, b) { return a - b; }",
            ],
        )
        outcomes["independent_grader_uses_restricted_runtime_and_external_answers"] = grades == [
            {"quality": 1.0, "critical": {"answers_match": True}},
            {"quality": 0.0, "critical": {"answers_match": False}},
        ]
    identity = str(uuid4())
    name = container.container_name(identity)
    with tempfile.TemporaryDirectory(prefix="jevdrill-development-custody-") as temporary:
        lock = Path(temporary) / "worker.lock"
        # Kill only the verifier's Python worker after its generated-code fixture
        # runs. Its Docker client and detached container child must remain bounded.
        worker = subprocess.Popen(
            [
                sys.executable,
                "-c",
                """
from pathlib import Path
import sys, time
from jevdrill.integrations.archive import maintenance_lock
from jevdrill.integrations.experiments import RestrictedContainerRunner
fds = []
with maintenance_lock(Path(sys.argv[3]), acquired_fd=fds.append) as acquired:
    assert acquired
    RestrictedContainerRunner(sys.argv[1]).evaluate(
        'function solve() { require("node:child_process").spawn("node", ["-e", "setInterval(() => {}, 1000)"], {detached: true, stdio: "ignore"}).unref(); while (true) {} }',
        [[]], time.monotonic() + 6, run_id=sys.argv[2], custody_fd=fds[0])
""",
                image_id,
                identity,
                str(lock),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            end = time.monotonic() + 5
            inspected = None
            while time.monotonic() < end and worker.poll() is None:
                probe = subprocess.run(
                    ["docker", "inspect", name], capture_output=True, timeout=1, check=False
                )
                if probe.returncode == 0:
                    current = json.loads(probe.stdout)[0]
                    top = subprocess.run(
                        ["docker", "top", name, "-eo", "pid,ppid,args"],
                        capture_output=True,
                        check=False,
                        timeout=1,
                    )
                    processes = [line.split(None, 2) for line in top.stdout.splitlines()[1:]]
                    node_pids = {
                        p[0] for p in processes if len(p) == 3 and p[2].startswith(b"node ")
                    }
                    if (
                        current["State"]["Running"]
                        and len(node_pids) >= 2
                        and any(p[1] in node_pids for p in processes if len(p) == 3)
                    ):
                        inspected = current
                        break
                time.sleep(0.02)
            outcomes["detached_child_observed"] = inspected is not None
            if inspected:
                host = inspected["HostConfig"]
                outcomes["restricted_container_limits"] = (
                    host["NetworkMode"] == "none"
                    and host["ReadonlyRootfs"]
                    and host["Memory"] == 2 * 1024**3
                    and host["NanoCpus"] == 2_000_000_000
                    and host["PidsLimit"] == 64
                    and host["CapDrop"] == ["ALL"]
                    and "no-new-privileges" in host["SecurityOpt"]
                    and inspected["Config"]["User"] == "65534:65534"
                    and not inspected["Mounts"]
                )
            worker.kill()
            worker.wait(timeout=5)
            with maintenance_lock(lock) as acquired:
                outcomes["container_client_retains_worker_custody"] = not acquired
            end = time.monotonic() + 8
            while time.monotonic() < end:
                probe = subprocess.run(
                    ["docker", "inspect", name], capture_output=True, timeout=1, check=False
                )
                if probe.returncode != 0 and b"no such" in probe.stderr.lower():
                    break
                time.sleep(0.05)
            outcomes["container_and_detached_child_removed_after_worker_death"] = (
                probe.returncode != 0 and b"no such" in probe.stderr.lower()
            )
            with maintenance_lock(lock) as acquired:
                outcomes["custody_released_after_container_exit"] = acquired
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)
            container.cleanup(identity)
    return outcomes, {"runtime": test.returncode, "recorded": recorded.returncode}


def prove(image_id, *, input_digest, out, root=ROOT):
    """Run the checks against the local image of the pinned digest and write the receipt last.

    `input_digest(root)` is called before and after the checks. Every refusal comes before
    anything is run or written.
    """
    if platform.system() != "Linux":
        raise ValueError("This proof requires an explicit Linux worker.")
    if not isinstance(image_id, str) or not LOCAL_IMAGE_ID.fullmatch(image_id):
        raise ValueError("This proof requires a local sha256 image id.")
    out = Path(out)
    if not out.is_absolute() or out.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError(
            "The runtime receipt is written outside the checkout, to an absolute path."
        )
    out = out.resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("The runtime receipt's directory must be empty.")
    image = inspect_image(image_id)
    pulled = (
        image.get("Id") == image_id,
        any(str(digest).endswith("@" + PINNED_DIGEST) for digest in image.get("RepoDigests") or ()),
        image.get("Os") == "linux" and image.get("Architecture") == "amd64",
    )
    if not all(pulled):
        raise ValueError("This proof requires the image pulled by the pinned digest.")
    out.mkdir(parents=True, exist_ok=True)
    before = input_digest(root)
    outcomes, exit_codes = observe(image_id, out, root)
    outcomes = dict(outcomes)
    outcomes["source_unchanged"] = before == input_digest(root)
    artifact_digests = {
        name: hashlib.sha256((out / name).read_bytes()).hexdigest()
        if (out / name).is_file()
        else None
        for name in ARTIFACT_NAMES
    }
    passed = (
        set(outcomes) == EXPECTED_CHECKS
        and all(value is True for value in outcomes.values())
        and None not in artifact_digests.values()
    )
    run = {
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "repository": os.environ.get("GITHUB_REPOSITORY"),
    }
    runtime_command, recorded_command = commands("<python>", "<out>")
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "kind": "bounded_development_runtime",
        "os": platform.system(),
        "architecture": platform.machine(),
        "platform": platform.platform(),
        "python_minor": f"{sys.version_info.major}.{sys.version_info.minor}",
        "python_version": platform.python_version(),
        "versions": versions(),
        "runner_identity": run["run_id"] or "local",
        "workflow_run": run,
        "input_digest": before,
        "image_reference": PINNED_IMAGE,
        "image_id": image_id,
        "image_provenance": {
            name: image[name] for name in ("Id", "Os", "Architecture", "RepoDigests")
        },
        "paid_calls": 0,
        "checks": outcomes,
        "runtime_test_command": runtime_command,
        "runtime_tests": list(RUNTIME_TESTS),
        "runtime_test_exit_code": exit_codes["runtime"],
        "recorded_test_command": recorded_command,
        "recorded_tests": list(RECORDED_TESTS),
        "recorded_test_exit_code": exit_codes["recorded"],
        "artifact_digests": artifact_digests,
        "status": "passed" if passed else "failed",
        "limitations": [
            "Local synthetic provider responses do not establish model quality.",
            "This proof does not enable general host execution or policy promotion.",
        ],
    }
    (out / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt
