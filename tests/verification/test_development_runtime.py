import ast
import hashlib
import importlib.util
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "development_runtime_checks",
    Path(__file__).resolve().parents[2] / "scripts/verify_development_runtime.py",
)
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


@pytest.mark.parametrize(
    "defect",
    [None, "missing", "duplicate", "skipped", "failure", "error", "wrong_class", "exit_code"],
)
def test_runtime_evidence_requires_every_test_successfully(tmp_path, defect):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite")
    for name in runtime.RUNTIME_TESTS:
        ET.SubElement(suite, "testcase", name=name, classname="tests.experiments.test_development")
    if defect == "missing":
        suite.remove(suite[0])
    elif defect == "duplicate":
        suite.append(suite[0])
    elif defect in {"skipped", "failure", "error"}:
        ET.SubElement(suite[0], defect)
    elif defect == "wrong_class":
        suite[0].set("classname", "fixture_only")
    path = tmp_path / "tests.xml"
    ET.ElementTree(root).write(path)
    assert runtime.runtime_tests_passed(path, int(defect == "exit_code")) is (defect is None)


def test_runtime_evidence_rejects_missing_or_malformed_xml(tmp_path):
    path = tmp_path / "tests.xml"
    assert not runtime.runtime_tests_passed(path, 0)
    path.write_text("<broken")
    assert not runtime.runtime_tests_passed(path, 0)


def test_recorded_runtime_evidence_requires_both_controls(tmp_path):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite")
    path = tmp_path / "recorded.xml"
    for name, classname in runtime.RECORDED_TESTS.items():
        ET.SubElement(suite, "testcase", name=name, classname=classname)
    ET.ElementTree(root).write(path)
    assert runtime.runtime_tests_passed(path, 0, runtime.RECORDED_TESTS)
    assert not runtime.runtime_tests_passed(path, 0)
    suite.remove(suite[0])
    ET.ElementTree(root).write(path)
    assert not runtime.runtime_tests_passed(path, 0, runtime.RECORDED_TESTS)


# The new cases run `prove` with stand-ins for the digest function, the image inspection, the
# versions and the container checks. Nothing here runs docker or a container.
ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "scripts/verify_development_runtime.py"
IMAGE_ID = "sha256:" + "ab" * 32
TEN_CHECKS = sorted(runtime.EXPECTED_CHECKS - {"source_unchanged"})
VERSIONS = {
    "docker_client": "client-stand-in",
    "docker_server": "server-stand-in",
    "baml_bridge": "bridge-stand-in",
    "jevdrill": "jevdrill-stand-in",
}
RECEIPT_KEYS = {
    "schema_version",
    "kind",
    "os",
    "architecture",
    "platform",
    "python_minor",
    "python_version",
    "versions",
    "runner_identity",
    "workflow_run",
    "input_digest",
    "image_reference",
    "image_id",
    "image_provenance",
    "paid_calls",
    "checks",
    "runtime_test_command",
    "runtime_tests",
    "runtime_test_exit_code",
    "recorded_test_command",
    "recorded_tests",
    "recorded_test_exit_code",
    "artifact_digests",
    "status",
    "limitations",
}
REFUSALS = {
    "not_linux": "This proof requires an explicit Linux worker.",
    "image_id_not_sha256": "This proof requires a local sha256 image id.",
    "out_relative": "The runtime receipt is written outside the checkout, to an absolute path.",
    "out_inside_checkout": (
        "The runtime receipt is written outside the checkout, to an absolute path."
    ),
    "out_not_empty": "The runtime receipt's directory must be empty.",
    "image_id_differs": "This proof requires the image pulled by the pinned digest.",
    "image_without_the_pinned_digest": (
        "This proof requires the image pulled by the pinned digest."
    ),
    "image_not_linux_amd64": "This proof requires the image pulled by the pinned digest.",
}
IMAGE_REFUSALS = {"image_id_differs", "image_without_the_pinned_digest", "image_not_linux_amd64"}


def pulled_image():
    return {
        "Id": IMAGE_ID,
        "Os": "linux",
        "Architecture": "amd64",
        "RepoDigests": [f"node@{runtime.PINNED_DIGEST}"],
    }


def must_not_run(name):
    def stand_in(*args, **kwargs):
        pytest.fail(f"{name} was called")

    return stand_in


def snapshot(path):
    if not path.exists():
        return None
    return {
        item.relative_to(path).as_posix(): item.read_bytes() if item.is_file() else None
        for item in sorted(path.rglob("*"))
    }


class Digest:
    """A digest function giving its values in turn and recording each root it was given."""

    def __init__(self, events, *values):
        self.events, self.values, self.calls = events, values, []

    def __call__(self, root):
        self.events.append("digest")
        self.calls.append(root)
        return self.values[len(self.calls) - 1]


def checkout(tmp_path):
    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    (root / "src" / "module.py").write_text("VALUE = 1\n")
    return root, tmp_path / "receipt"


def stand_ins(monkeypatch, events, outcomes=None, files=runtime.ARTIFACT_NAMES):
    """Linux, the pulled image, fixed versions, and container checks that write `files`."""
    outcomes = dict.fromkeys(TEN_CHECKS, True) if outcomes is None else outcomes
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runtime, "inspect_image", lambda image_id: pulled_image())
    monkeypatch.setattr(runtime, "versions", lambda: dict(VERSIONS))

    def observe(image_id, out, root):
        events.append("observe")
        assert (image_id, out.is_dir()) == (IMAGE_ID, True)
        for name in files:
            (out / name).write_text(f"{name} of the stand-in\n")
        return dict(outcomes), {"runtime": 0, "recorded": 0}

    monkeypatch.setattr(runtime, "observe", observe)


@pytest.fixture
def run_environment(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "4242")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)


def test_the_verifier_names_no_file_that_is_not_in_the_tree():
    text = SOURCE.read_text(encoding="utf-8")
    for absent in (
        "verify_experiment_phase",
        "verify_learn_phase",
        ".phase-loop",
        "evidence/",
        "70af8b01",
        "argparse",
        "__main__",
    ):
        assert absent not in text, absent
    named = {
        argument.partition("::")[0]
        for command in runtime.commands("<python>", "<out>")
        for argument in command
        if argument.startswith("tests/")
    }
    assert named == {
        "tests/experiments/test_development.py",
        "tests/promotion/runtime_recorded_evidence.py",
    }
    for path in named:
        assert (ROOT / path).is_file(), path


def test_every_named_test_is_a_function_of_its_file():
    named = [(name, "tests.experiments.test_development") for name in runtime.RUNTIME_TESTS]
    named += list(runtime.RECORDED_TESTS.items())
    assert len(named) == 14
    for name, module in named:
        tree = ast.parse((ROOT / (module.replace(".", "/") + ".py")).read_text(encoding="utf-8"))
        functions = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert name.partition("[")[0] in functions, name


@pytest.mark.parametrize("defect", list(REFUSALS))
def test_the_proof_is_refused_before_anything_is_run(tmp_path, monkeypatch, defect):
    root, out = checkout(tmp_path)
    watched = out
    image_id = IMAGE_ID
    image = pulled_image()
    inspected = []
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    if defect == "not_linux":
        monkeypatch.setattr(runtime.platform, "system", lambda: "Darwin")
    elif defect == "image_id_not_sha256":
        image_id = "node:24-bookworm-slim"
    elif defect == "out_relative":
        watched = tmp_path / "elsewhere"
        watched.mkdir()
        monkeypatch.chdir(watched)
        out = Path("receipt")
    elif defect == "out_inside_checkout":
        (tmp_path / "elsewhere").mkdir()
        out = tmp_path / "elsewhere" / ".." / "checkout" / "receipt"
    elif defect == "out_not_empty":
        out.mkdir()
        (out / runtime.RECEIPT_NAME).write_text("{}\n")
    elif defect == "image_id_differs":
        image["Id"] = "sha256:" + "cd" * 32
    elif defect == "image_without_the_pinned_digest":
        image["RepoDigests"] = ["node@sha256:" + "ef" * 32]
    else:
        image["Architecture"] = "arm64"
    if defect in IMAGE_REFUSALS:
        monkeypatch.setattr(
            runtime, "inspect_image", lambda given: inspected.append(given) or image
        )
    else:
        monkeypatch.setattr(runtime, "inspect_image", must_not_run("inspect_image"))
    monkeypatch.setattr(runtime, "observe", must_not_run("observe"))
    monkeypatch.setattr(runtime, "versions", must_not_run("versions"))
    before = (snapshot(root), snapshot(watched))
    with pytest.raises(ValueError, match=f"^{re.escape(REFUSALS[defect])}$"):
        runtime.prove(image_id, input_digest=must_not_run("input_digest"), out=out, root=root)
    assert (snapshot(root), snapshot(watched)) == before
    assert inspected == ([IMAGE_ID] if defect in IMAGE_REFUSALS else [])


def test_the_receipt_names_the_run_the_image_the_versions_and_every_check(
    tmp_path, monkeypatch, run_environment
):
    root, out = checkout(tmp_path)
    events = []
    stand_ins(monkeypatch, events)
    before = snapshot(root)
    receipt = runtime.prove(IMAGE_ID, input_digest=Digest(events, "a", "a"), out=out, root=root)
    assert set(receipt) == RECEIPT_KEYS
    assert receipt["status"] == "passed"
    assert receipt["checks"] == dict.fromkeys(runtime.EXPECTED_CHECKS, True)
    assert receipt["workflow_run"] == {"run_id": "4242", "run_attempt": "2", "repository": None}
    assert receipt["runner_identity"] == "4242"
    assert (receipt["runtime_test_command"], receipt["recorded_test_command"]) == (
        runtime.commands("<python>", "<out>")
    )
    assert receipt["runtime_tests"] == list(runtime.RUNTIME_TESTS)
    assert receipt["recorded_tests"] == list(runtime.RECORDED_TESTS)
    assert (receipt["runtime_test_exit_code"], receipt["recorded_test_exit_code"]) == (0, 0)
    assert receipt["input_digest"] == "a"
    assert receipt["image_reference"] == runtime.PINNED_IMAGE
    assert receipt["image_id"] == IMAGE_ID
    assert receipt["image_provenance"] == pulled_image()
    assert receipt["versions"] == VERSIONS
    assert receipt["paid_calls"] == 0
    assert receipt["schema_version"] == 2
    for name in runtime.ARTIFACT_NAMES:
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
        assert receipt["artifact_digests"][name] == digest
    assert json.loads((out / runtime.RECEIPT_NAME).read_text(encoding="utf-8")) == receipt
    assert sorted(item.name for item in out.iterdir()) == sorted(
        [*runtime.ARTIFACT_NAMES, runtime.RECEIPT_NAME]
    )
    assert snapshot(root) == before


def test_a_source_changed_during_the_proof_fails_it(tmp_path, monkeypatch, run_environment):
    root, out = checkout(tmp_path)
    events = []
    stand_ins(monkeypatch, events)
    digest = Digest(events, "a", "b")
    receipt = runtime.prove(IMAGE_ID, input_digest=digest, out=out, root=root)
    assert receipt["checks"]["source_unchanged"] is False
    assert receipt["status"] == "failed"
    assert receipt["input_digest"] == "a"
    assert digest.calls == [root, root]
    assert events == ["digest", "observe", "digest"]


@pytest.mark.parametrize("defect", ["one_false", "one_missing", "one_unknown", "one_file_missing"])
def test_a_check_or_file_that_is_false_missing_or_unknown_fails_the_receipt(
    tmp_path, monkeypatch, run_environment, defect
):
    root, out = checkout(tmp_path)
    outcomes = dict.fromkeys(TEN_CHECKS, True)
    files = runtime.ARTIFACT_NAMES
    if defect == "one_false":
        outcomes["restricted_container_limits"] = False
    elif defect == "one_missing":
        del outcomes["restricted_container_limits"]
    elif defect == "one_unknown":
        outcomes["an_unknown_check"] = True
    else:
        files = tuple(name for name in files if name != "recorded-comparison.log")
    events = []
    stand_ins(monkeypatch, events, outcomes, files)
    receipt = runtime.prove(IMAGE_ID, input_digest=Digest(events, "a", "a"), out=out, root=root)
    assert receipt["status"] == "failed"
    assert (receipt["artifact_digests"]["recorded-comparison.log"] is None) is (
        defect == "one_file_missing"
    )
    assert json.loads((out / runtime.RECEIPT_NAME).read_text(encoding="utf-8")) == receipt


def test_an_observation_that_raises_leaves_no_receipt(tmp_path, monkeypatch, run_environment):
    root, out = checkout(tmp_path)
    events = []
    stand_ins(monkeypatch, events)

    def observe(image_id, out, root):
        (out / "tests.xml").write_text("<testsuites/>\n")
        raise RuntimeError("a container check raised")

    monkeypatch.setattr(runtime, "observe", observe)
    with pytest.raises(RuntimeError, match="^a container check raised$"):
        runtime.prove(IMAGE_ID, input_digest=Digest(events, "a", "a"), out=out, root=root)
    assert not (out / runtime.RECEIPT_NAME).exists()
