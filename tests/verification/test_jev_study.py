"""A study of Jev's choices alone, run and checked against a loopback stand-in for Jev.

No test calls a provider. The approvals, keys and answers here are synthetic: each signing key is
made in the test that uses it and is never written anywhere.
"""

import base64
import copy
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from jevdrill import application, inventory, storage
from jevdrill.integrations import development, experiments
from tests.loopback import ThreadingLoopbackHTTPServer
from tests.verification.test_study_approval import synthetic_approval

ROOT = Path(__file__).parents[2]


def load_study():
    # The script imports its two siblings by name, as it does when it is run.
    with pytest.MonkeyPatch.context() as patch:
        for name in ("verify_discovery_calibration", "verify_study_approval", "verify_jev_study"):
            spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
            module = importlib.util.module_from_spec(spec)
            patch.setitem(sys.modules, name, module)
            spec.loader.exec_module(module)
        return module


study = load_study()
PROTOCOL = study.shared.read_protocol()
CASES = {case["id"]: case for case in PROTOCOL["cases"]}
# Two tasks with different answers: one needs guidance, the other needs none.
PAIR = ("array-bounds-implementation", "public-api-documentation")
# The one version of Jev that the owner chose for the study.
VERSION = "jev-1.16.0"
UNSIGNED = [study.UNSIGNED]
# Nothing listens there, and nothing is sent: see `Bench.replaced_child`.
IN_PROCESS = "http://127.0.0.1:9/v1"
# The script's own, before the fixture below and the synthetic approvals replace them.
ENDPOINT, RUN_STUDY, TRUSTED_APPROVAL = study.ENDPOINT, study.run_study, study.trusted_approval


@pytest.fixture(scope="module", autouse=True)
def no_real_run():
    """No test can spend an approval that this tree accepts, on any computer.

    It holds for every test here and for the records that they share: no key, no provider's
    address, no child process that could send, and no study in this checkout.
    """

    def elsewhere(root=ROOT, **values):
        assert Path(root).resolve() != ROOT.resolve(), "a test would run the approved study"
        return RUN_STUDY(root, **values)

    def child(*args, **kwargs):
        raise AssertionError("a test would send a request")

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("TYPESAFE_API_KEY", raising=False)
        patch.setattr(study, "ENDPOINT", IN_PROCESS)
        patch.setattr(study, "run_study", elsewhere)
        patch.setattr(development, "subprocess", SimpleNamespace(Popen=child, PIPE=-1, DEVNULL=-3))
        yield


def string(value):
    return struct.pack(">I", len(value)) + value


class Owner:
    """A throwaway key, signing as `ssh-keygen -Y sign -n jevdrill-study-v1` does."""

    def __init__(self):
        self.key = Ed25519PrivateKey.generate()
        raw = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.wire = string(b"ssh-ed25519") + string(raw)
        self.line = "ssh-ed25519 " + base64.b64encode(self.wire).decode() + " throwaway"

    def sign(self, directory):
        content = (directory / "study.json").read_bytes()
        head = string(b"jevdrill-study-v1") + string(b"") + string(b"sha512")
        signed = b"SSHSIG" + head + string(hashlib.sha512(content).digest())
        blob = b"SSHSIG" + struct.pack(">I", 1) + string(self.wire) + head
        blob += string(string(b"ssh-ed25519") + string(self.key.sign(signed)))
        (directory / "study.json.sig").write_text(
            "-----BEGIN SSH SIGNATURE-----\n"
            + base64.b64encode(blob).decode()
            + "\n-----END SSH SIGNATURE-----\n"
        )


def moment(seconds):
    at = study.shared.datetime.fromtimestamp(time.time() + seconds, study.shared.UTC)
    return at.isoformat().replace("+00:00", "Z")


def suitable(case, purpose, offered):
    """A Jev that chooses each task's accepted guidance and finds every configuration suitable."""
    wanted = CASES[case]["acceptable_guidance"][0]
    return purpose == "route" or offered["level"] != "resource" or offered["label"] in wanted


class Bench:
    """One tree with a synthetic approval, and the stand-in that answers its study."""

    def __init__(self, root, patch, answer=suitable, cases=None):
        self.root, self.patch, self.answer, self.requests = root, patch, answer, []
        self.owner = Owner()
        # The product's 5 seconds, measured by a clock that only the stand-in moves: how fast the
        # machine is decides nothing. `answer_ms` is for a new answer, `store_ms` for any question.
        self.passed, self.answer_ms, self.store_ms = 0.0, 0, 0
        # After every so many new answers to the second task's discovery, too little of the
        # product's time is left for another call. None: never.
        self.answers_in_time = None
        self.answering_model = VERSION
        fixtures = root / "tests/contracts/fixtures"
        fixtures.mkdir(parents=True)
        for name in ("discovery.json", "route-application.json"):
            shutil.copyfile(ROOT / "tests/contracts/fixtures" / name, fixtures / name)
        self.protocol = copy.deepcopy(PROTOCOL)
        self.approval = synthetic_approval()
        if cases is not None:
            # Fewer tasks than the owner's 12 need fewer accepted; only a test may say so.
            patch.setattr(study.approvals, "LEAST_ACCEPTED", len(cases))
            self.protocol["cases"] = [copy.deepcopy(CASES[name]) for name in cases]
            self.approval["pass_marks"] = {
                "minimum_accepted_tasks": len(cases),
                "maximum_unneeded_tasks": 0,
            }
        self.approval.update(
            source_digest=study.shared.source_digest(root, study.SOURCE_PATTERNS),
            protocol_digest=study.canonical_digest(self.protocol),
            starts_at=moment(-60),
            expires_at=moment(3600),
            owner_public_key=self.owner.line,
        )
        patch.setattr(study.shared, "read_protocol", lambda root=ROOT: copy.deepcopy(self.protocol))
        patch.setattr(study, "trusted_approval", lambda root=ROOT: copy.deepcopy(self.approval))

    @property
    def directory(self):
        return self.root / "evidence/EXPERIMENT/studies" / self.approval["study_id"]

    def respond(self, path, request):
        """The stand-in's status and body for one request. An answer can also be a probability."""
        assert path == "/v1/systemone" and request["model"] == VERSION
        purpose = "discover" if " Offered option: " in request["state"] else "route"
        task, offered = request["state"].split(
            " Offered option: " if purpose == "discover" else " Candidate: "
        )
        text = json.loads(task)["authorized_context" if purpose == "discover" else "task"]
        case = next(k for k, v in CASES.items() if text.startswith(v["task_prompt"]))
        self.requests.append((case, purpose))
        self.passed += self.answer_ms / 1000
        if (case, purpose) == (PAIR[1], "discover") and self.answers_in_time:
            self.passed += 0 if questions(self) % self.answers_in_time else 4
        answer = self.answer(case, purpose, json.loads(offered))
        body = {
            "model": self.answering_model,
            "answers": {"result": {"type": "noul", "noul": 0.9 if answer else 0.1}},
            "usage": {"input_tokens": 100, "output_tokens": 1},
        }
        if type(answer) is float:
            body["answers"]["result"]["noul"] = answer
        if answer == "without probability":
            body["answers"]["result"].pop("noul")
        if answer == "without usage":
            body.pop("usage")
        return 500 if answer == "error" else 200, json.dumps(body).encode()

    def replaced_child(self):
        """In place of the judge's child process: a slow host must not use up a task's 5 seconds."""
        bench = self

        class Child:
            def __init__(self, *args, **kwargs):
                self.returncode = None

            def communicate(self, data, timeout):
                sent = json.loads(data)
                assert (sent["host"], sent["port"], sent["secure"]) == ("127.0.0.1", 9, False)
                status, body = bench.respond(sent["path"], json.loads(sent["body"]))
                self.returncode = int(status != 200)
                return (body if status == 200 else b""), None

            def poll(self):
                return self.returncode

            def wait(self, timeout):
                return self.returncode

        return SimpleNamespace(
            Popen=Child,
            PIPE=subprocess.PIPE,
            DEVNULL=subprocess.DEVNULL,
            TimeoutExpired=subprocess.TimeoutExpired,
        )

    def run(self, credential=lambda: "synthetic"):
        self.patch.setattr(study, "ENDPOINT", IN_PROCESS)
        self.patch.setattr(development, "subprocess", self.replaced_child())
        reserve = storage.SQLiteStorage.reserve_discovery_call

        def reserving(*args):
            self.passed += self.store_ms / 1000
            return reserve(*args)

        with self.patch.context() as patch, study.product_clock(lambda: self.passed):
            patch.setattr(storage.SQLiteStorage, "reserve_discovery_call", reserving)
            return self.spend(credential)

    def run_over_http(self):
        """The same with the judge's own child process and a loopback server."""
        bench = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status, body = bench.respond(self.path, request)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.patch.setattr(study, "ENDPOINT", f"http://127.0.0.1:{server.server_port}/v1")
        self.patch.setattr(development, "subprocess", subprocess)
        try:
            return self.spend(lambda: "synthetic")
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

    def spend(self, credential):
        assert study.run_study(self.root, credential=credential) == self.directory
        self.owner.sign(self.directory)
        return self.study()

    def study(self):
        return json.loads((self.directory / "study.json").read_text())

    def errors(self):
        return study.validate_study(self.directory, self.root)

    def rewrite(self, change):
        """Change the raw record, derive its result again and sign it, as its writer could."""
        files = {
            name: json.loads((self.directory / (name + ".json")).read_text())
            for name in ("exposure", "judgments", "decisions")
        }
        times = {"finished_at_ms": self.study()["finished_at_ms"], "stopped": None}
        times["stopped"] = self.study()["stopped"]
        change(files, times)
        artifacts = {}
        for name, value in files.items():
            (self.directory / (name + ".json")).unlink()
            artifacts[name] = study.shared.write_artifact(self.directory, name + ".json", value)
        record = study.study_record(
            self.approval,
            self.protocol,
            artifacts,
            files["judgments"]["calls"],
            files["decisions"],
            times["stopped"],
            times["finished_at_ms"],
        )
        (self.directory / "study.json").write_text(json.dumps(record))
        self.owner.sign(self.directory)


def finished(tmp_path_factory, cases=None):
    """A finished signed study. Every replacement is undone before it is returned."""

    def unused(*args, **kwargs):
        raise AssertionError("the study needs no model answer and no container")

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("OPENAI_API_KEY", raising=False)
        patch.setattr(development.DevelopmentRunner, "__init__", unused)
        patch.setattr(experiments.RestrictedContainerRunner, "__init__", unused)
        patch.setattr(study.shared, "require_container", unused)
        made = Bench(tmp_path_factory.mktemp("jev-study") / "tree", patch, cases=cases)
        made.run()
        return made


def accepted(made, monkeypatch, root):
    """The finished study in `root`, on a tree that accepts its approval."""
    copied = copy.copy(made)
    copied.root, copied.patch = root, monkeypatch
    monkeypatch.setattr(study, "ENDPOINT", IN_PROCESS)
    monkeypatch.setattr(study, "trusted_approval", lambda root=ROOT: copied.approval)
    monkeypatch.setattr(study.shared, "read_protocol", lambda root=ROOT: copied.protocol)
    least = copied.approval["pass_marks"]["minimum_accepted_tasks"]
    monkeypatch.setattr(study.approvals, "LEAST_ACCEPTED", least)
    return copied


@pytest.fixture(scope="module")
def full_record(tmp_path_factory):
    return finished(tmp_path_factory)


@pytest.fixture
def full(full_record, monkeypatch):
    """The whole study of 12 tasks, run once. Tests only read it."""
    return accepted(full_record, monkeypatch, full_record.root)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    return Bench(tmp_path, monkeypatch, cases=PAIR)


@pytest.fixture(scope="module")
def pair_record(tmp_path_factory):
    return finished(tmp_path_factory, PAIR)


@pytest.fixture
def pair(pair_record, tmp_path, monkeypatch):
    """A copy of one complete signed record of two tasks, to damage."""
    shutil.copytree(pair_record.root, tmp_path / "tree")
    return accepted(pair_record, monkeypatch, tmp_path / "tree")


def never():
    raise AssertionError("the credential was read")


# Git may otherwise tidy a repository in the background after a commit, while a test reads it.
STILL = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")


def git(root, *command):
    """Git in the test's own repository, also when a Git hook runs the tests."""
    who = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    own = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    subprocess.run(
        ["git", "-C", str(root), *STILL, *who, "-c", "commit.gpgsign=false", *command],
        check=True,
        env=own,
        capture_output=True,
    )


def test_the_tests_commit_to_their_own_repository_inside_a_git_hook(
    tree, tmp_path_factory, monkeypatch
):
    # The other repository stands in for the developer's own.
    hooked = another_repository(tree, tmp_path_factory.mktemp("hooked") / "tree")
    names = ("HEAD", "index", "logs/HEAD")
    before = [(hooked / name).read_bytes() for name in names]
    monkeypatch.setenv("GIT_DIR", str(hooked))
    monkeypatch.setenv("GIT_INDEX_FILE", str(hooked / "index"))
    (tree.root / "new.txt").write_text("new\n")
    git(tree.root, "add", ".")
    git(tree.root, "commit", "-q", "--no-verify", "-m", "during a hook")
    assert [(hooked / name).read_bytes() for name in names] == before
    assert "during a hook" in (tree.root / ".git/logs/HEAD").read_text()


def files_under(root):
    """Every file and folder of a tree but Git's own, which Git may change at any time."""
    found = []
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name != ".git"]
        found += [Path(folder) / name for name in folders + files]
    return sorted(found)


def test_only_gits_own_files_are_left_out_of_a_comparison(tree):
    lock = tree.root / ".git/objects/maintenance.lock"
    lock.touch()
    before = files_under(tree.root)
    lock.unlink()
    assert tree.file in before and files_under(tree.root) == before
    tree.directory.mkdir(parents=True)
    with_folder = files_under(tree.root)
    assert set(with_folder) - set(before) == {tree.directory.parent, tree.directory}
    (tree.root / ".github").mkdir()
    (tree.root / ".github/new").touch()
    assert len(files_under(tree.root)) == len(with_folder) + 2


@pytest.fixture
def tree(bench, monkeypatch):
    """A Git checkout with a committed synthetic approval, loaded as the script loads the owner's."""
    monkeypatch.setattr(study, "trusted_approval", TRUSTED_APPROVAL)
    bench.file = bench.root / study.APPROVAL
    bench.file.parent.mkdir(parents=True)
    bench.file.write_text(json.dumps(bench.approval, indent=2) + "\n", newline="\n")
    git(bench.root, "init", "-q")
    git(bench.root, "add", ".")
    git(bench.root, "commit", "-q", "--no-verify", "-m", "synthetic")
    return bench


def refused_first(root, error):
    """Nothing is made and no credential is read; the check of a record refuses for the same."""
    before = files_under(root)
    with pytest.raises(ValueError, match="^" + error + "$"):
        study.run_study(root, credential=never)
    assert files_under(root) == before
    assert study.validate_study(root, root) == [error]


def test_a_tree_without_an_approval_refuses_first(tmp_path, monkeypatch):
    monkeypatch.setattr(study, "StudyJudge", never)
    monkeypatch.setattr(study.shared, "read_protocol", lambda root: PROTOCOL)
    assert study.trusted_approval(tmp_path) is None
    refused_first(tmp_path, study.NO_APPROVAL)


def test_no_test_can_run_the_approved_study(monkeypatch):
    assert ENDPOINT == "https://api.typesafe.ai/v1" != study.ENDPOINT
    assert "TYPESAFE_API_KEY" not in study.os.environ
    monkeypatch.setattr(study, "trusted_approval", never)
    with pytest.raises(AssertionError, match="a test would run the approved study"):
        study.main(["--run"])
    with pytest.raises(AssertionError, match="a test would run the approved study"):
        study.run_study(credential=never)
    with pytest.raises(AssertionError, match="a test would send a request"):
        development.subprocess.Popen([])


def test_no_workflow_can_run_the_approved_study():
    files = sorted((ROOT / ".github").rglob("*.yml"))
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    assert files and "TYPESAFE_API_KEY" not in text
    assert not re.search(r"verify_jev_study(\.py)?[\"']?\s+--run", text)


def test_the_command_says_why_a_run_is_refused(monkeypatch, capsys):
    def refused(credential):
        raise ValueError("a reason")

    monkeypatch.setattr(study, "run_study", refused)
    assert study.main(["--run"]) == 1
    assert capsys.readouterr().out == "refused: a reason\n"


def test_a_committed_approval_is_accepted_with_either_line_ending(tree):
    assert study.trusted_approval(tree.root) == tree.approval
    tree.file.write_bytes(tree.file.read_bytes().replace(b"\n", b"\r\n"))
    assert study.trusted_approval(tree.root) == tree.approval


@pytest.mark.parametrize(
    "state", ["changed", "staged", "untracked", "no checkout", "unreadable", "a folder"]
)
def test_an_approval_file_that_is_not_the_committed_one_is_refused(tree, state):
    error = study.NOT_COMMITTED
    if state in ("changed", "staged"):
        tree.approval["judgment"]["max_calls"] += 1
        tree.file.write_text(json.dumps(tree.approval))
    if state == "staged":
        git(tree.root, "add", ".")
    if state == "untracked":
        git(tree.root, "rm", "-q", "--cached", study.APPROVAL)
        git(tree.root, "commit", "-q", "--no-verify", "-m", "removed")
    if state == "no checkout":
        (tree.root / ".git").rename(tree.root / "not-git")
    if state == "unreadable":
        tree.file.write_text("{")
        git(tree.root, "commit", "-aqm", "unreadable", "--no-verify")
        error = study.UNREADABLE_APPROVAL
    if state == "a folder":
        tree.file.unlink()
        tree.file.mkdir()
        error = "the approval file cannot be read: evidence/EXPERIMENT/jev-study-approval.json"
    refused_first(tree.root, error)


def another_repository(tree, folder):
    """A second repository that holds the tree's files as they are now."""
    shutil.copytree(tree.root, folder, ignore=shutil.ignore_patterns(".git"))
    git(folder, "init", "-q")
    git(folder, "add", ".")
    git(folder, "commit", "-q", "--no-verify", "-m", "another")
    return folder / ".git"


def test_an_inherited_git_directory_does_not_vouch_for_a_changed_approval(
    tree, tmp_path_factory, monkeypatch
):
    committed = tree.file.read_bytes()
    tree.approval["judgment"]["max_calls"] += 1
    tree.file.write_text(json.dumps(tree.approval))
    another = str(another_repository(tree, tmp_path_factory.mktemp("another") / "tree"))
    monkeypatch.setenv("GIT_DIR", another)
    refused_first(tree.root, study.NOT_COMMITTED)
    # The committed file is still accepted, and the variable is left as it was.
    tree.file.write_bytes(committed)
    assert study.trusted_approval(tree.root) == json.loads(committed)
    assert study.os.environ["GIT_DIR"] == another


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_INDEX_FILE"])
def test_an_inherited_git_variable_does_not_vouch_for_an_untracked_source(
    tree, tmp_path_factory, monkeypatch, name
):
    (tree.root / "src").mkdir()
    (tree.root / "src/local.py").write_text("local = True\n")
    digest = study.shared.source_digest(tree.root, study.SOURCE_PATTERNS)
    tree.approval["source_digest"] = digest
    tree.file.write_text(json.dumps(tree.approval))
    another = another_repository(tree, tmp_path_factory.mktemp("another") / "tree")
    git(tree.root, "commit", "-aqm", "another source", "--no-verify")
    monkeypatch.setenv(name, str(another / "index" if name == "GIT_INDEX_FILE" else another))
    refused_first(tree.root, "untracked files counted in the source digest: src/local.py")


@pytest.mark.parametrize(
    "key",
    [
        "Zq7x\r",
        "Zq7x\n",
        "Zq7x\r\n",
        " Zq7x",
        "Zq 7x",
        "Zq7x\t",
        "Zq7x\x7f",
        "Zq7x\u200b",
        "Zq7\u00e9x",
    ],
    ids=ascii,
)
def test_a_key_that_no_request_can_carry_does_not_use_up_the_approval(
    tree, monkeypatch, capsys, key
):
    monkeypatch.setattr(study, "StudyJudge", never)
    monkeypatch.setattr(study, "run_study", lambda **values: RUN_STUDY(tree.root, **values))
    monkeypatch.setenv("TYPESAFE_API_KEY", key)
    assert study.main(["--run"]) == 1
    shown = capsys.readouterr()
    assert shown.out.splitlines()[2:] == ["refused: " + study.UNUSABLE_KEY]
    assert shown.err == "" and "Zq7" not in shown.out
    assert not tree.directory.exists() and tree.requests == []


def test_git_is_asked_only_before_the_first_call(tree, monkeypatch):
    run, asked, at_first_call = subprocess.run, [], []

    def counted(*args, **kwargs):
        asked.append(args)
        return run(*args, **kwargs)

    def answer(case, purpose, offered):
        at_first_call.append(len(asked))
        return suitable(case, purpose, offered)

    monkeypatch.setattr(subprocess, "run", counted)
    tree.answer = answer
    record = tree.run()
    assert record["stopped"] is None and asked and len(asked) == at_first_call[0]
    assert tree.errors() == []


@pytest.mark.parametrize("change", ["changed", "removed"])
def test_an_approval_file_that_changes_during_the_study_ends_it(tree, change):
    content = tree.file.read_bytes()

    def answer(case, purpose, offered):
        if len(tree.requests) == 2:
            tree.file.write_bytes(content + b" ") if change == "changed" else tree.file.unlink()
        return suitable(case, purpose, offered)

    tree.answer = answer
    record = tree.run()
    assert record["stopped"] == "unknown_cost" and len(tree.requests) == 2
    tree.file.write_bytes(content)
    assert tree.errors() == []


def test_the_approval_is_named_before_the_credential_is_read(tree, capsys):
    shown = []

    def credential():
        shown.append(capsys.readouterr().out)
        return ""

    with pytest.raises(ValueError, match="credential missing"):
        study.run_study(tree.root, credential=credential)
    digest = study.canonical_digest(tree.approval)
    key = study.approvals.fingerprint(tree.owner.line)
    assert shown == [f"The approval: {digest}\nThe approval's key: {key}\n"]
    assert tree.run()["approval_digest"] == digest


def test_a_check_names_the_approval_before_there_is_a_record(bench, tmp_path, monkeypatch, capsys):
    error = "the study record is missing or malformed: FileNotFoundError"
    monkeypatch.setattr(study, "validate_study", lambda directory: [error])
    assert study.main(["--check", str(tmp_path / "none")]) == 1
    digest = study.canonical_digest(bench.approval)
    key = study.approvals.fingerprint(bench.owner.line)
    assert capsys.readouterr().out == (
        f"The approval: {digest}\nThe approval's key: {key}\nrefused: {error}\nblocked\n"
    )


# What the owner approved on 2026-12-29 for the one run, without its two digests and its key.
OWNERS = {
    "schema_version": 1,
    "kind": "jev_only_study",
    "study_id": "jev-choices-20261229",
    "authorization_revision": "owner-approval-20261229",
    "starts_at": "2026-12-30T00:00:00Z",
    "expires_at": "2027-01-08T00:00:00Z",
    "judgment": {
        "model": VERSION,
        "context_tokens": 65536,
        "input_rate": "0.042",
        "output_rate": "0",
        "rate_revision": "typesafe-models-page-20261229",
        "max_calls": 300,
        "spend_microusd": 1_000_000,
    },
    "candidates": {
        "rate_revision": "openai-pricing-page-20261229",
        "context_tokens": 272000,
        "output_tokens": 4096,
        "fixed_default": {
            "model": "gpt-6.1-terra",
            "input_rate": "1.00",
            "output_rate": "5.00",
            "completion_time_ms": 10000,
        },
        "cheapest": {
            "model": "gpt-6-luna",
            "input_rate": "0.10",
            "output_rate": "0.50",
            "completion_time_ms": 30000,
        },
    },
    "pass_marks": {"minimum_accepted_tasks": 10, "maximum_unneeded_tasks": 1},
}


def test_this_tree_accepts_no_approval_again(tmp_path, capsys):
    # The one approval was used on 2026-12-30. Its result is published without it.
    assert not (ROOT / study.APPROVAL).exists() and study.trusted_approval() is None
    assert study.main(["--check", str(tmp_path)]) == 1
    assert capsys.readouterr().out == f"refused: {study.NO_APPROVAL}\nblocked\n"


def test_the_published_result_is_the_signed_one_and_its_page_says_how_to_check_it():
    folder = ROOT / "evidence/EXPERIMENT/jev-choices-20261229"
    page = (ROOT / "docs/jev-study-result.md").read_text(encoding="utf-8")
    content = (folder / "study.json").read_bytes()
    (key,) = re.findall("key='(ssh-ed25519 [^']+)'", page)
    signature = (folder / "study.json.sig").read_text(encoding="utf-8")
    assert study.approvals.signature_errors(key, content, signature) == []
    assert study.approvals.fingerprint(key) in page
    assert hashlib.sha256(content).hexdigest() in page
    result = json.loads(content)
    assert result["verdict"] == "fail" and result["study_id"] == OWNERS["study_id"]
    assert all(text in page for text in result["does_not_show"])
    # The calls, the raw decisions and the databases are not published.
    names = {path.name for path in folder.iterdir()}
    assert names == {".gitattributes", "study.json", "study.json.sig"}


def test_a_study_with_the_owners_values_passes_and_can_be_checked(tmp_path, monkeypatch):
    full = Bench(tmp_path / "full", monkeypatch)
    now = {key: full.approval[key] for key in ("starts_at", "expires_at")}
    full.approval.update(copy.deepcopy(OWNERS) | now)
    record = full.run()
    assert full.errors() == [] and record["verdict"] == "pass" and record["stopped"] is None
    assert record["jev"]["calls"] <= OWNERS["judgment"]["max_calls"]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"source_digest": "0" * 64}, "the approval is of another source"),
        ({"protocol_digest": "0" * 64}, "the approval is of another protocol"),
        ({"study_id": "../elsewhere"}, "invalid study id"),
        (
            {"pass_marks": {"minimum_accepted_tasks": 1, "maximum_unneeded_tasks": 0}},
            "the pass marks do not fail a bad method: all_default",
        ),
        (
            {"pass_marks": {"minimum_accepted_tasks": 0, "maximum_unneeded_tasks": 2}},
            "the pass marks do not fail a bad method: always_admit",
        ),
    ],
)
def test_nothing_is_spent_while_no_record_could_validate(bench, monkeypatch, change, error):
    monkeypatch.setattr(study.approvals, "LEAST_ACCEPTED", 0)
    monkeypatch.setattr(study.approvals, "MOST_UNNEEDED", 2)
    bench.approval.update(change)
    with pytest.raises(ValueError, match=error):
        study.run_study(bench.root, credential=never)
    assert not (bench.root / "evidence").exists()
    assert any(row.startswith(error) for row in study.validate_study(bench.root, bench.root))


def test_nothing_is_spent_on_requests_that_the_product_refuses(bench):
    bench.approval["candidates"]["cheapest"]["input_rate"] = "-0"
    error = "the product refuses a request with the approval's values: RouteInputs"
    with pytest.raises(ValueError, match="^" + error):
        study.run_study(bench.root, credential=never)
    assert not (bench.root / "evidence").exists()


def test_nothing_is_spent_with_a_looser_limit_than_the_owners(bench):
    bench.approval["judgment"]["spend_microusd"] = 3_000_001
    with pytest.raises(ValueError, match="^" + study.approvals.LOOSER + "$"):
        study.run_study(bench.root, credential=never)
    assert not (bench.root / "evidence").exists()


def test_an_untracked_source_file_is_refused_though_the_digest_counts_it(bench):
    for command in (["init", "-q"], ["add", "tests"]):
        git(bench.root, *command)
    (bench.root / "src").mkdir()
    (bench.root / "src/local.py").write_text("local = True\n")
    digest = study.shared.source_digest(bench.root, study.SOURCE_PATTERNS)
    bench.approval["source_digest"] = digest
    error = "untracked files counted in the source digest: src/local.py"
    with pytest.raises(ValueError, match="^" + error + "$"):
        study.run_study(bench.root, credential=never)
    assert study.validate_study(bench.root, bench.root) == [error]


@pytest.mark.parametrize(
    ("starts", "ends", "credential", "error"),
    [
        (60, 3600, never, "the approval has not started or has ended"),
        (-3600, -60, never, "the approval has not started or has ended"),
        (-60, 3600, lambda: " ", "study judgment credential missing or empty"),
    ],
)
def test_the_time_and_the_credential_are_checked_before_the_approval_is_used(
    bench, starts, ends, credential, error
):
    bench.approval.update(starts_at=moment(starts), expires_at=moment(ends))
    with pytest.raises(ValueError, match="^" + error + "$"):
        study.run_study(bench.root, credential=credential)
    assert not (bench.root / "evidence").exists()


def test_a_complete_signed_record_validates_and_passes(full):
    assert full.errors() == []
    record = full.study()
    assert record["verdict"] == "pass" and record["stopped"] is None
    assert record["bad_methods"] == {"always_admit": "fail", "all_default": "fail"}
    assert record["judgment_receipts"] == "owner_signature_only"
    assert [task["case_id"] for task in record["tasks"]] == list(CASES)
    for task in record["tasks"]:
        assert task["selected_guidance"] == sorted(CASES[task["case_id"]]["acceptable_guidance"][0])
        assert task["accepted"] and task["route_ready"] and task["unneeded_guidance"] == []
    assert record["jev"]["calls"] == len(full.requests) <= 768
    assert record["jev"]["input_tokens"] == 100 * len(full.requests)


def test_the_result_says_whether_each_configuration_equals_each_baselines(full):
    record = full.study()
    totals = record["configuration_against_baselines"]
    assert totals["previous_policy"]["not_applicable"] == len(CASES)
    for name in study.COMPARED:
        rows = [task["baselines"][name] for task in record["tasks"]]
        for task, row in zip(record["tasks"], rows, strict=True):
            same = row["configuration"] == task["configuration"]
            assert row["comparison"] == ("same" if same else "different")
        assert totals[name]["same"] == sum(row["comparison"] == "same" for row in rows)
        assert totals[name]["same"] + totals[name]["different"] == len(CASES)
    # The router takes the cheapest suitable model, and the default is the other one.
    assert totals["fixed_default"]["different"] and totals["cheapest_feasible"]["same"]


def test_the_result_can_be_read_as_text(full, capsys, monkeypatch):
    monkeypatch.setattr(study, "validate_study", lambda directory: [])
    assert study.main(["--check", str(full.directory)]) == 0
    text = capsys.readouterr().out
    digest = hashlib.sha256((full.directory / "study.json").read_bytes()).hexdigest()
    for line in (
        "array-bounds-implementation (",
        "  selected: bounds (accepted; not needed: nothing)",
        "    differs from fixed_default: synthetic-default,",
        "    same as cheapest_feasible",
        "accepted_guidance: 12 of 12 tasks, 0 without a selection, needed at least 10: pass",
        "unneeded_guidance: 0 of 12 tasks, 0 without a selection, needed at most 1: pass",
        "Study: pass; stopped: no",
        "Proof of the Jev calls: the owner's signature alone",
        "Does not show the quality of any answer",
        "SHA-256 " + digest,
        study.approvals.fingerprint(full.owner.line),
    ):
        assert line in text
    assert text.endswith("\nvalid\n")


def test_only_the_owners_signature_of_these_bytes_counts(pair):
    path, signature = pair.directory / "study.json", pair.directory / "study.json.sig"
    signed = signature.read_text()
    signature.unlink()
    assert pair.errors() == UNSIGNED
    Owner().sign(pair.directory)
    assert pair.errors() == ["the signature is of another key, purpose or form than the approval's"]
    signature.write_text(signed)
    path.write_bytes(path.read_bytes() + b"\n")
    assert pair.errors() == ["the owner's signature is not for these bytes"]


def test_a_task_without_a_ready_route_is_recorded_and_the_study_goes_on(bench):
    bench.answer = lambda case, purpose, offered: (
        not (case == PAIR[0] and purpose == "route") and suitable(case, purpose, offered)
    )
    first, second = bench.run()["tasks"]
    assert first["selected_guidance"] == ["bounds"] and first["accepted"]
    assert not first["route_ready"] and first["configuration"] is None
    assert first["why_not_ready"] == "no_compatible_plan: quality_unknown_or_insufficient"
    assert first["baselines"]["fixed_default"]["comparison"] == "not_compared"
    assert second["route_ready"] and bench.study()["stopped"] is None
    assert bench.study()["verdict"] == "pass"  # the marks count what discovery selected
    assert bench.errors() == []


def test_a_baseline_without_a_ready_route_is_recorded_and_the_study_goes_on(bench):
    bench.answer = lambda case, purpose, offered: (
        purpose == "discover"
        and suitable(case, purpose, offered)
        or purpose == "route"
        and offered["model_id"] == "synthetic-cheapest"
    )
    for task in bench.run()["tasks"]:
        assert task["route_ready"]
        row = task["baselines"]["fixed_default"]
        assert row["comparison"] == "not_compared" and row["configuration"] is None
        assert row["reason"] == "no_compatible_plan: quality_unknown_or_insufficient"
    assert bench.errors() == []


def questions(made, case=PAIR[1], purpose="discover"):
    """How many questions the product asks for this in a run without a delay.

    That is the product's to change: the tests of the second try take it from here.
    """
    return made.requests.count((case, purpose))


def test_a_discovery_that_runs_out_of_time_is_tried_again_with_the_answers_it_has(
    bench, pair_record
):
    needed = questions(pair_record)
    bench.answers_in_time = needed - 1
    record = bench.run()
    first, second = record["tasks"]
    assert first["completed_in_the_first_5_seconds"] is True and first["discovery_attempts"] == 1
    assert second["completed_in_the_first_5_seconds"] is False
    assert second["discovery_attempts"] == 2 and second["accepted"] and second["route_ready"]
    assert record["discovery_in_the_first_5_seconds"] == {
        "completed": 1,
        "ran_out": 1,
        "unknown": 0,
        "of": 2,
    }
    assert record["stopped"] is None and record["verdict"] == "pass"
    # Each question was asked of Jev once.
    assert bench.requests == pair_record.requests
    assert record["jev"]["calls"] == len(bench.requests)
    raw = json.loads((bench.directory / "decisions.json").read_text())[1]["attempts"]
    assert [row["ran_out_of_time"] for row in raw] == [True, False]
    assert [len(row["calls"]) for row in raw] == [needed - 1, 1]
    assert "in the first 5 seconds, which is all the product has: 1 of 2 tasks; ran out: 1;" in (
        "\n".join(study.readable(record))
    )
    assert bench.errors() == []


def test_a_task_that_needs_more_than_the_most_attempts_is_unknown(bench, pair_record, monkeypatch):
    # Every attempt gets one more answer, and the task needs more answers than there are attempts.
    monkeypatch.setattr(study, "MOST_ATTEMPTS", 2)
    assert questions(pair_record) > 2
    bench.answers_in_time = 1
    record = bench.run()
    task = record["tasks"][1]
    assert task["discovery_attempts"] == 2 == questions(bench)
    assert task["selected_guidance"] is None and task["accepted"] is None
    assert task["why_no_selection"] == "ran out of the product's time in 2 attempts"
    assert task["why_not_ready"] == "discovery did not complete"
    assert task["completed_in_the_first_5_seconds"] is False
    assert record["stopped"] is None and record["verdict"] == "unknown"
    assert record["marks"]["accepted_guidance"]["without_a_selection"] == 1
    assert bench.errors() == []

    def misnamed(files, times):
        task = files["decisions"][1]
        name, _ = task["attempts"][-1]["calls"].popitem()
        task["routing_calls"][name] = next(iter(files["decisions"][0]["routing_calls"].values()))

    # A task that selected nothing was not routed, so no call can be one of its routing.
    bench.rewrite(misnamed)
    assert bench.errors() == ["the stored Jev calls do not give the recorded choices of " + PAIR[1]]


def test_the_most_attempts_are_enough_up_to_the_second_kept_back(bench, pair_record):
    # The slowest answers that are not cut off, and the store as slow as it was measured. How many
    # of the attempts this takes depends on how many questions the product asks.
    bench.answer_ms, bench.store_ms = study.LEAST_CALL_MS, 90
    task = bench.run()["tasks"][1]
    assert task["accepted"] and task["discovery_attempts"] <= study.MOST_ATTEMPTS
    assert bench.requests == pair_record.requests


@pytest.mark.parametrize("ending", ["TimeoutError", "interrupted store"])
def test_time_that_runs_out_after_the_last_answer_needs_no_new_call(
    bench, pair_record, monkeypatch, ending
):
    commit, commits = storage.SQLiteStorage.commit_discovery, []

    def late(*args):
        commits.append(None)
        if len(commits) == 1:
            if ending == "TimeoutError":
                raise TimeoutError("storage deadline expired")
            with sqlite3.connect(":memory:") as database:
                database.set_progress_handler(lambda: 1, 1)
                database.execute("CREATE TABLE stopped (value)")
        return commit(*args)

    with monkeypatch.context() as patch:
        patch.setattr(storage.SQLiteStorage, "commit_discovery", late)
        record = bench.run()
    task = record["tasks"][0]
    assert task["discovery_attempts"] == 2 and task["accepted"]
    assert bench.requests == pair_record.requests
    assert record["stopped"] is None and bench.errors() == []


def test_only_time_that_ran_out_is_a_reason_to_try_again(bench, monkeypatch):
    def refused(*args):
        raise study.ContractError("anything else")

    with monkeypatch.context() as patch:
        patch.setattr(application.Application, "discover", refused)
        record = bench.run()
    for task in record["tasks"]:
        assert task["discovery_attempts"] == 1
        assert task["completed_in_the_first_5_seconds"] is None
        assert task["why_no_selection"] == "refused by the product: anything else"
    assert record["discovery_in_the_first_5_seconds"]["unknown"] == 2


@pytest.mark.parametrize("ending", ["error", "limit", "withdrawn"])
def test_a_second_try_keeps_every_limit_and_stop(bench, pair_record, monkeypatch, ending):
    # Every attempt gets one new answer. The study ends at the second attempt's or before it.
    assert questions(pair_record) > 2
    bench.answers_in_time = 1
    before = pair_record.requests.index((PAIR[1], "discover"))  # the first task's calls

    def answer(case, purpose, offered):
        if len(bench.requests) == before + 2 and ending == "error":
            return "error"
        if len(bench.requests) == before + 1 and ending == "withdrawn":
            bench.passed += 5  # the approval ends with the first attempt's time
            withdrawn.append(None)
        return suitable(case, purpose, offered)

    withdrawn: list[None] = []
    monkeypatch.setattr(study, "approval_text", lambda root=ROOT: None if withdrawn else b"")
    bench.answer = answer
    if ending == "limit":
        bench.approval["judgment"]["max_calls"] = before + 2
    record = bench.run()
    calls = before + (1 if ending == "withdrawn" else 2)
    assert bench.requests == pair_record.requests[:calls]
    reasons = {"error": "unknown_cost", "limit": "limit_reached", "withdrawn": "unknown_cost"}
    assert record["stopped"] == reasons[ending] and record["verdict"] == "unknown"
    # Only the third attempt needs the call that the limit refuses: the answers it has are free.
    attempts = {"error": 2, "limit": 3, "withdrawn": 1}
    assert record["tasks"][1]["discovery_attempts"] == attempts[ending]
    assert bench.errors() == []


def test_the_result_shows_how_sure_jev_was_of_each_answer(bench):
    def near(case, purpose, offered):
        if purpose == "discover" and offered["level"] == "resource":
            return 0.5 if suitable(case, purpose, offered) else 0.4999
        return 0.75 if purpose == "route" else suitable(case, purpose, offered)

    bench.answer = near
    record = bench.run()
    assert bench.errors() == [] and record["verdict"] == "pass"
    raw = json.loads((bench.directory / "judgments.json").read_text())["calls"].values()
    assert all(call["response"]["model"] == VERSION for call in raw)
    for task in record["tasks"]:
        rows = task["jev_probabilities"]
        assert len(rows["guidance"]) + len(rows["routes"]) == task["jev_calls"]
        guidance = [row for row in rows["guidance"] if row["level"] == "resource"]
        selected = [row["name"] for row in guidance if row["selected"]]
        assert guidance and selected == task["selected_guidance"]
        for row in guidance:
            value = 0.5 if row["selected"] else 0.4999
            assert row["probability"] == {"kind": "known", "value": value}
        assert {row["probability"]["value"] for row in rows["routes"]} == {0.75}
        assert task["configuration"] in [
            {key: row[key] for key in ("model", "effort", "guidance")} for row in rows["routes"]
        ]
    text = "\n".join(study.readable(record))
    assert "  Jev on resource bounds: 0.5 (yes), selected\n" in text
    assert ": 0.4999 (no), not selected\n" in text
    route = "synthetic-cheapest, effort provider_default, "
    assert f"  Jev on route {route}bounds: 0.75 (yes)\n" in text
    assert f"  Jev on route {route}no guidance: 0.75 (yes)\n" in text
    explicit = {"model": "a", "effort": {"kind": "explicit", "native_value": "high"}}
    assert study.described(explicit | {"guidance": []}) == "a, effort high, no guidance"


@pytest.mark.parametrize(
    ("fault", "reason"), [("without probability", "not_reported"), (1.5, "malformed")]
)
def test_an_unknown_probability_is_no_zero_and_stops_the_study(bench, fault, reason):
    # The product accepts no answer without a probability: the call's cost is not known then.
    bench.answer = lambda case, purpose, offered: (
        fault if len(bench.requests) == 2 else suitable(case, purpose, offered)
    )
    record = bench.run()
    assert record["stopped"] == "unknown_cost" and len(bench.requests) == 2
    rows = record["tasks"][0]["jev_probabilities"]["guidance"]
    unknown = {"kind": "unknown", "reason": reason}
    assert [row["probability"] for row in rows].count(unknown) == 1 and len(rows) == 2
    assert f": unknown ({reason})" in "\n".join(study.readable(record))
    assert bench.errors() == []


@pytest.mark.parametrize("version", ["jev-1.13.0", "jev-latest", "jev-1.16.1", None])
def test_an_answer_from_another_version_of_jev_is_refused(bench, version):
    bench.answering_model = version
    record = bench.run()
    assert record["stopped"] == "unknown_cost" and len(bench.requests) == 1
    (call,) = json.loads((bench.directory / "judgments.json").read_text())["calls"].values()
    assert call["model"] == VERSION and call["response"] is None
    assert call["probability"] == {"kind": "unknown", "reason": "call_not_completed"}
    assert bench.errors() == []


STEPS = ("discover", "route", *study.COMPARED)


def stalled(bench, monkeypatch, step, place, seconds):
    """Let the product stand still once, in one step of the first task, for so many seconds.

    `place` is before the study's judge looks at the time left, or between that and the product's
    own look at it. In discovery it is at the last question.
    """
    attempt, question, call = study.attempt, study.question, study.StudyJudge._call
    steps, last, left = [], questions(bench.fast, PAIR[0]), [seconds]

    def attempted(operation, payload):
        steps.append(None)
        return attempt(operation, payload)

    def here():
        ready = step != "discover" or questions(bench, PAIR[0]) == last - 1
        if left and STEPS[len(steps) - 1] == step and ready:
            bench.passed += left.pop()

    def called(self, *args):
        if place == "before the study's look":
            here()
        return call(self, *args)

    def asked(*args):
        if place == "after the study's look":
            here()
        return question(*args)

    monkeypatch.setattr(study, "attempt", attempted)
    monkeypatch.setattr(study, "question", asked)
    monkeypatch.setattr(study.StudyJudge, "_call", called)
    record = bench.run()
    assert not left
    monkeypatch.setattr(study, "question", question)
    return record


@pytest.fixture
def one(tmp_path, monkeypatch, pair_record):
    made = Bench(tmp_path, monkeypatch, cases=PAIR[:1])
    made.fast = pair_record
    return made


@pytest.mark.parametrize("seconds", [3.85, 3.96, 4.2, 4.89, 4.96, 5.1])
@pytest.mark.parametrize("step", STEPS)
def test_an_honest_record_of_a_product_that_stood_still_is_valid(one, monkeypatch, step, seconds):
    record = stalled(one, monkeypatch, step, "before the study's look", seconds)
    assert one.errors() == [] and record["stopped"] is None and record["verdict"] == "pass"
    (task,) = record["tasks"]
    assert task["accepted"]
    if step == "discover":
        assert task["discovery_attempts"] == (1 if seconds < 3.9 else 2)
        assert task["route_ready"]
    elif seconds < 3.95:
        assert task["route_ready"] and "not_compared" not in str(task["baselines"])
    elif step == "route":
        assert not task["route_ready"] and task["why_not_ready"].startswith(study.OUT_OF_TIME)
    else:
        # Only this one is not compared, and the result says that time was the reason.
        rows = task["baselines"]
        left_out = [name for name in rows if rows[name]["comparison"] == "not_compared"]
        assert task["route_ready"] and left_out == [step]
        assert rows[step]["reason"].startswith(study.OUT_OF_TIME)


@pytest.mark.parametrize("seconds", [4.96, 5.1])
@pytest.mark.parametrize("step", STEPS)
def test_time_that_ends_after_the_studys_own_look_is_named_too(one, monkeypatch, step, seconds):
    record = stalled(one, monkeypatch, step, "after the study's look", seconds)
    assert one.errors() == [] and record["stopped"] is None
    (task,) = record["tasks"]
    if step == "discover":
        assert task["discovery_attempts"] == 2 and task["accepted"] and task["route_ready"]
    else:
        why = task["why_not_ready"] if step == "route" else task["baselines"][step]["reason"]
        assert why.startswith(study.OUT_OF_TIME)


NO_TIME = "a route does not fit what it says of its time"


def test_a_forged_lack_of_time_gains_no_more_than_a_missing_comparison(pair):
    honest = pair.study()
    raw = json.loads((pair.directory / "decisions.json").read_text())[0]
    failed = copy.deepcopy(raw["baselines"]["fixed_default"]["decision"])
    failed = {
        "status": "routing_failed",
        "details": failed["details"],
        "error_code": study.NO_JUDGMENT,
        "retryable": True,
    }

    def forged(ran_out_of_time, **values):
        def change(files, times):
            row = files["decisions"][0]["baselines"]["fixed_default"]
            row.update(values, ran_out_of_time=ran_out_of_time)

        return change

    # A ready route, another failure or a word that is no yes or no cannot say so.
    pair.rewrite(forged(True))
    assert pair.errors() == [NO_TIME]
    pair.rewrite(forged(True, decision=failed | {"error_code": "anything else"}))
    assert pair.errors() == [NO_TIME]
    pair.rewrite(forged("yes", decision=failed))
    assert pair.errors() == [NO_TIME]
    pair.rewrite(forged(False, decision=failed))
    assert pair.errors() == refused_choices(PAIR[0])
    pair.rewrite(forged(True, decision=failed))
    assert pair.errors() == []
    task = pair.study()["tasks"][0]
    assert task["baselines"]["fixed_default"]["comparison"] == "not_compared"
    assert pair.study()["marks"] == honest["marks"]
    assert pair.study()["verdict"] == honest["verdict"]


def test_a_lack_of_time_is_not_carried_over_to_the_next_route():
    failed = {"status": "routing_failed", "error_code": study.NO_JUDGMENT}
    judge = SimpleNamespace(short_of_time=True)
    app = SimpleNamespace(route=lambda payload: failed)
    assert study.attempt_route(app, judge, {}) == (failed, None, False)


def test_no_task_left_without_a_selection_turns_a_mark_into_a_pass():
    limits = {"minimum_accepted_tasks": 3, "maximum_unneeded_tasks": 1}
    cases = [{"id": str(n), "acceptable_guidance": [["a"]]} for n in range(4)]
    choices = [["a"], ["b"], []]  # accepted, not needed, and neither
    for made in itertools.product(choices, repeat=4):
        selections = {str(n): choice for n, choice in enumerate(made)}
        before = study.study_marks(selections, cases, limits)
        for excused in itertools.product([True, False], repeat=4):
            fewer = {k: None if x else v for (k, v), x in zip(selections.items(), excused)}
            for name, row in study.study_marks(fewer, cases, limits).items():
                assert row["mark"] != "pass" or before[name]["mark"] == "pass"


def test_the_source_digest_counts_the_locked_dependencies(tmp_path):
    before = study.shared.source_digest(tmp_path, study.SOURCE_PATTERNS)
    old = study.shared.source_digest(tmp_path)
    (tmp_path / "uv.lock").write_text("version = 1\n")
    assert study.shared.source_digest(tmp_path, study.SOURCE_PATTERNS) != before
    # The full study's digest does not change.
    assert study.shared.source_digest(tmp_path) == old


@pytest.mark.parametrize("fault", ["error", "without usage"])
def test_a_call_of_unknown_cost_stops_the_study(bench, fault):
    bench.answer = lambda case, purpose, offered: (
        fault if len(bench.requests) == 2 else suitable(case, purpose, offered)
    )
    record = bench.run()
    assert record["stopped"] == "unknown_cost" and len(bench.requests) == 2
    assert record["jev"]["calls"] == 2 and record["jev"]["cost_usd"] is None
    assert record["tasks"][1]["why_no_selection"] == study.NOT_REACHED
    assert record["verdict"] == "unknown" and bench.errors() == []


@pytest.mark.parametrize("purpose", ["discover", "route"])
def test_a_child_process_that_does_not_start_stops_the_study(
    bench, pair_record, monkeypatch, purpose
):
    first = 1 if purpose == "discover" else pair_record.requests.index((PAIR[0], "route")) + 2
    # The call is reserved by then, and the product goes on after an OSError.
    replaced, starts = bench.replaced_child(), []

    def failing(*args, **kwargs):
        starts.append(None)
        if len(starts) >= first:
            raise OSError("no process can be started")
        return replaced.Popen(*args, **kwargs)

    child = SimpleNamespace(**vars(replaced) | {"Popen": failing})
    monkeypatch.setattr(bench, "replaced_child", lambda: child)
    record = bench.run()
    assert record["stopped"] == "unknown_cost" and len(starts) == first
    assert record["jev"]["calls"] == first and record["jev"]["cost_usd"] is None
    assert bench.requests[-1:] in ([], [(PAIR[0], "route")]) and bench.errors() == []


def test_any_other_failure_of_a_call_stops_the_study(bench, monkeypatch):
    def failing(*args):
        raise OSError("a private text")

    monkeypatch.setattr(study.DevelopmentJudge, "_call", failing)
    record = bench.run()
    assert record["stopped"] == "failed: OSError" and record["jev"]["calls"] == 0


def test_a_call_of_unknown_cost_in_a_study_that_went_on_is_refused(pair):
    def hide(files, times):
        call = ordered(files)[-1]
        call["response"]["usage"]["input_tokens"] = None

    pair.rewrite(hide)
    assert pair.errors() == ["a Jev call of unknown cost did not stop the study"]


@pytest.mark.parametrize("ending", ["withdrawn", "expired", "clock set back"])
def test_an_approval_that_ends_stops_the_study(bench, monkeypatch, ending):
    clock = time.time

    def answer(case, purpose, offered):
        if len(bench.requests) == 2:
            if ending == "withdrawn":
                monkeypatch.setattr(study, "approval_text", lambda root=ROOT: b"another")
            else:
                shift = 7200 if ending == "expired" else -30
                monkeypatch.setattr(study.time, "time", lambda: clock() + shift)
        return suitable(case, purpose, offered)

    bench.answer = answer
    record = bench.run()
    # The second answer came after the approval ended: it is not counted as answered.
    assert record["stopped"] == "unknown_cost" and len(bench.requests) == 2
    assert record["verdict"] == "unknown"


def test_an_approval_withdrawn_between_two_tasks_stops_the_study(bench, monkeypatch):
    run_task = study.run_task

    def withdrawn_after(*args):
        run_task(*args)
        monkeypatch.setattr(study, "approval_text", lambda root=ROOT: b"another")

    monkeypatch.setattr(study, "run_task", withdrawn_after)
    record = bench.run()
    assert record["stopped"] == "approval_ended"
    assert [task["accepted"] for task in record["tasks"]] == [True, None]
    assert bench.errors() == []


def test_no_call_starts_when_the_approval_is_about_to_end(bench, monkeypatch):
    monkeypatch.setattr(study, "LEAST_CALL_MS", 3601 * 1000)
    record = bench.run()
    assert record["stopped"] == "approval_ended" and bench.requests == []
    assert record["jev"]["calls"] == 0 and bench.errors() == []


def test_the_approved_number_of_calls_is_never_passed(bench):
    bench.approval["judgment"]["max_calls"] = 3
    record = bench.run_over_http()
    assert record["stopped"] == "limit_reached" and len(bench.requests) == 3
    assert record["jev"]["reserved_microusd"] == 3 * 500
    assert record["verdict"] == "unknown" and bench.errors() == []


def test_a_credential_that_goes_missing_stops_the_study(bench):
    keys = iter(["synthetic", "synthetic"])
    record = bench.run(lambda: next(keys, ""))
    assert record["stopped"] == "credential_unavailable" and len(bench.requests) == 1
    assert bench.errors() == []


def test_a_failure_is_recorded_by_its_type_and_the_approval_is_used_once(bench, monkeypatch):
    def broken(*args):
        raise RuntimeError("a private text")

    with monkeypatch.context() as patch:
        patch.setattr(study, "run_task", broken)
        record = bench.run()
    assert record["stopped"] == "failed: RuntimeError" and record["verdict"] == "unknown"
    assert all(b"private text" not in p.read_bytes() for p in bench.directory.iterdir())
    assert bench.errors() == []
    with pytest.raises(FileExistsError):
        study.run_study(bench.root, credential=lambda: "synthetic")


def ordered(files):
    calls = files["judgments"]["calls"].values()
    return sorted(calls, key=lambda call: call["admitted_at_ms"])


def late(files, times):
    times["finished_at_ms"] = int(time.time() * 1000) + 3600 * 1000


def early(files, times):
    begins = study.milliseconds(files["exposure"]["approval"]["starts_at"])
    files["exposure"]["exposed_at_ms"] = begins - 1


def without(key):
    return lambda files, times: ordered(files)[1].pop(key)


def moved(index, key, value):
    def change(files, times):
        calls = ordered(files)
        calls[index][key] = value(calls, files["exposure"]["exposed_at_ms"], times)

    return change


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (without("admitted_at_ms"), "a Jev call does not hold its times"),
        (without("completed_at_ms"), "a Jev call does not hold its times"),
        (early, "the study began outside the approval's time"),
        (late, "the study ended before it began or later than the clock"),
        (
            moved(0, "admitted_at_ms", lambda calls, exposed, times: exposed - 1),
            "a Jev call was made outside the study's time",
        ),
        (
            moved(-1, "completed_at_ms", lambda calls, exposed, times: times["finished_at_ms"] + 1),
            "a Jev call was answered outside the study's time",
        ),
        (
            moved(0, "completed_at_ms", lambda calls, exposed, t: calls[1]["admitted_at_ms"] + 1),
            "two Jev calls overlap: the study makes one at a time",
        ),
    ],
)
def test_each_time_of_a_record_is_checked(pair, change, error):
    pair.rewrite(change)
    assert pair.errors() == [error]


def call_change(**values):
    return lambda files, times: ordered(files)[0].update(values)


def near_miss(answer, value):
    """The probability of the first call with this answer, changed to one that says the other."""

    def change(files, times):
        call = next(call for call in ordered(files) if call["response"]["answer"] is answer)
        call["probability"]["value"] = value

    return change


def cheaper(files, times):
    ordered(files)[0]["response"]["usage"]["input_tokens"] = 99


def unnamed(files, times):
    files["decisions"][0]["routing_calls"].popitem()


def shorter(files, times):
    dropped = files["decisions"].pop()
    for identity in study.named_calls(dropped):
        files["judgments"]["calls"].pop(identity)


def exchanged(files, times):
    first, second = (record["attempts"][0] for record in files["decisions"])
    first["discovery"], second["discovery"] = second["discovery"], first["discovery"]


def rerouted(files, times):
    files["decisions"][0]["decision"]["execution_plan"]["model_id"] = "another-model"


def uncompared(files, times):
    files["decisions"][0]["baselines"].pop("no_guidance")


def attempts(change):
    return lambda files, times: change(files["decisions"][0]["attempts"])


def other_limits(files, times):
    files["exposure"]["approval"]["judgment"]["max_calls"] = 1


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (call_change(model="another-model"), "a Jev call is not one of this study's"),
        (call_change(reserved_microusd=1), "a Jev call is not one of this study's"),
        (call_change(configuration_digest="0" * 64), "a Jev call is not one of this study's"),
        (cheaper, "a Jev call's cost does not follow from its tokens and the approved rate"),
        (
            lambda files, times: files["judgments"].update(revision="0" * 64),
            "the Jev calls were made under other values than the approval's",
        ),
        *(
            (call_change(probability=value), "a Jev answer does not follow from its probability")
            for value in (
                {"kind": "known", "value": True},
                {"kind": "known", "value": "0.9"},
                {"kind": "unknown", "reason": "not_reported"},
            )
        ),
        (near_miss(True, 0.4999), "a Jev answer does not follow from its probability"),
        (near_miss(False, 0.5), "a Jev answer does not follow from its probability"),
        (near_miss(True, 1.5), "a Jev answer does not follow from its probability"),
        (near_miss(False, -0.5), "a Jev answer does not follow from its probability"),
        (unnamed, "the tasks do not name each Jev call once"),
        (shorter, "the record does not hold this study's tasks"),
        (exchanged, "a discovery is of another task"),
        (rerouted, "a route is of another task, model or discovery"),
        (uncompared, "a task does not hold its baselines"),
        (attempts(lambda made: made.clear()), "a task's attempts do not follow one another"),
        (
            attempts(lambda made: made.append(made[0] | {"calls": {}})),
            "a task's attempts do not follow one another",
        ),
        (
            attempts(lambda made: made[0].update(ran_out_of_time=True)),
            "a task's attempts do not follow one another",
        ),
        (other_limits, "the record is of another approval or protocol"),
    ],
)
def test_a_record_that_does_not_fit_its_approval_is_refused(pair, change, error):
    pair.rewrite(change)
    assert error in pair.errors()


def uncalled(files, times):
    files["judgments"]["calls"] = {}
    for record in files["decisions"]:
        record["routing_calls"], record["attempts"][0]["calls"] = {}, {}


def padded(files, times):
    calls = files["judgments"]["calls"]
    last = max(calls.values(), key=lambda call: call["admitted_at_ms"])
    extra = copy.deepcopy(last) | {"identity": "0" * 64}
    extra["admitted_at_ms"] = extra["completed_at_ms"] = last["completed_at_ms"]
    calls[extra["identity"]] = extra
    named = files["decisions"][-1]["routing_calls"]
    named[extra["identity"]] = named[last["identity"]]


def misplaced(files, times):
    """A call of routing named as one of discovery's."""
    record = files["decisions"][-1]
    named = record["attempts"][0]["calls"]
    named[record["routing_calls"].popitem()[0]] = next(iter(named.values()))


def another_request(files, times):
    named = next(iter(files["decisions"][-1]["attempts"][0]["calls"]))
    files["judgments"]["calls"][named]["request_digest"] = "0" * 64


def refused_choices(*names):
    return ["the stored Jev calls do not give the recorded choices of " + name for name in names]


def misdescribed(files, times):
    """A call that the record says was about other guidance than its question."""
    named = files["decisions"][-1]["attempts"][0]["calls"]
    next(iter(named.values()))["name"] = "bounds"


@pytest.mark.parametrize("change", [uncalled, padded, misplaced, another_request, misdescribed])
def test_choices_need_exactly_their_own_calls(pair, change):
    pair.rewrite(change)
    assert pair.errors() == refused_choices(*(PAIR if change is uncalled else PAIR[1:]))


@pytest.mark.parametrize("purposes", [{"discover", "route"}, {"discover"}, {"route"}])
def test_choices_that_the_stored_answers_do_not_give_are_refused(pair, purposes):
    def reverse(files, times):
        for (_, purpose), call in zip(pair.requests, ordered(files), strict=True):
            if purpose in purposes:
                call["response"]["answer"] = not call["response"]["answer"]
                call["probability"]["value"] = 1 - call["probability"]["value"]

    pair.rewrite(reverse)
    assert pair.errors() == refused_choices(*PAIR)


def test_a_changed_selection_with_every_call_kept_is_refused(pair):
    def exchange(files, times):
        chosen = files["decisions"][0]["attempts"][0]["discovery"]["details"]["guidance_refs"]
        chosen[0]["resource_id"] = "api-docs"

    pair.rewrite(exchange)
    assert pair.errors() == refused_choices(PAIR[0])


def test_a_study_that_failed_after_an_answer_is_no_contradiction(bench, monkeypatch):
    attempt, made = study.attempt, []

    def failing(operation, payload):
        result = attempt(operation, payload)
        made.append(result)
        if len(made) == 2:  # the first task's route, with its calls answered
            raise RuntimeError
        return result

    with monkeypatch.context() as patch:
        patch.setattr(study, "attempt", failing)
        record = bench.run()
    assert record["stopped"] == "failed: RuntimeError" and made[1][0]["status"] == "ready"
    assert record["tasks"][0]["accepted"] and not record["tasks"][0]["route_ready"]
    assert bench.errors() == []


def test_a_missing_choice_that_the_stored_answers_give_is_refused(pair):
    def hide(files, times):
        first = files["decisions"][0]
        first["attempts"][0].update(discovery=None, reason=reason)
        first.update(decision=None, baselines={})

    reason = "refused by the product: anything"
    pair.rewrite(hide)
    assert pair.errors() == refused_choices(PAIR[0])


def test_a_task_that_ran_out_of_time_after_its_last_answer_is_no_contradiction(pair):
    def late_answer(files, times):
        first = files["decisions"][0]
        first.update(decision=None, decision_reason=study.OUT_OF_TIME, baselines={})
        first.update(decision_ran_out_of_time=True)

    pair.rewrite(late_answer)
    routed = sum(row == (PAIR[0], "route") for row in pair.requests)
    # Its baselines were not routed, and the calls it names were all asked for its own route.
    assert routed and pair.errors() == []


@pytest.mark.parametrize("slow", ["discover", "route"])
def test_a_slow_machine_checks_a_record_with_the_same_outcome(pair, monkeypatch, slow):
    # The hosted Windows runner was slow enough for this. The wait is real and is longer than all
    # the time that the product gives one discovery or one route.
    call, waited = study.ReplayJudge._call, []

    def slowly(self, purpose, *args):
        if purpose == slow and not waited:
            waited.append(None)
            time.sleep(5.2)
        return call(self, purpose, *args)

    monkeypatch.setattr(study.ReplayJudge, "_call", slowly)
    assert pair.errors() == [] and waited


def test_the_products_clock_is_given_back(pair):
    named = [module for module in (application, storage, inventory, development, study)]
    with pytest.raises(RuntimeError), study.product_clock(lambda: 7.0):
        assert all(module.monotonic() == 7.0 for module in named)
        raise RuntimeError
    assert all(module.monotonic is time.monotonic for module in named)


def test_an_unanswered_call_that_no_question_asked_for_is_refused(bench):
    bench.answer = lambda case, purpose, offered: (
        "error" if len(bench.requests) == 2 else suitable(case, purpose, offered)
    )
    bench.run()
    assert bench.errors() == []

    def answered(files, times):
        call = next(c for c in files["judgments"]["calls"].values() if c["state"] == "uncertain")
        call["probability"] = {"kind": "known", "value": 0.9}

    def foreign(files, times):
        calls = files["judgments"]["calls"]
        name = next(key for key, call in calls.items() if call["state"] == "uncertain")
        calls["0" * 64] = calls.pop(name) | {"identity": "0" * 64}
        named = files["decisions"][0]["attempts"][0]["calls"]
        named["0" * 64] = named.pop(name)

    bench.rewrite(foreign)
    assert bench.errors() == refused_choices(PAIR[0])
    bench.rewrite(answered)
    assert bench.errors() == [
        "a Jev call without an answer does not say why its probability is unknown"
    ]


def test_a_record_is_checked_without_a_call_and_after_its_approval_ended(pair, monkeypatch):
    def unused(*args, **kwargs):
        raise AssertionError("the check of a record sends nothing")

    monkeypatch.setattr(development, "subprocess", SimpleNamespace(Popen=unused))
    clock = time.time
    monkeypatch.setattr(study.time, "time", lambda: clock() + 7200)

    class Later(study.shared.datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + study.shared.timedelta(hours=2)

    monkeypatch.setattr(inventory, "datetime", Later)
    assert pair.errors() == []


def test_a_record_with_more_calls_than_approved_is_refused(pair):
    calls = json.loads((pair.directory / "judgments.json").read_text())["calls"]
    values = study.judge_values(pair.approval) | {"max_calls": len(calls) - 1}
    pair.patch.setattr(study, "judge_values", lambda approval: values)
    assert "more Jev calls than the approval allows" in pair.errors()


def test_a_result_that_does_not_follow_from_the_raw_record_is_refused(pair):
    record = pair.study()
    record["tasks"][0]["selected_guidance"] = []
    (pair.directory / "study.json").write_text(json.dumps(record))
    pair.owner.sign(pair.directory)
    assert pair.errors() == ["the result does not follow from the record's files"]


def test_a_damaged_record_is_reported_and_does_not_raise(pair):
    (pair.directory / "decisions.json").write_text("[]")
    assert pair.errors() == ["changed immutable artifact"]
    for text in ("[", "[]", "{}", "[" * 100_000):
        (pair.directory / "study.json").write_text(text)
        assert len(pair.errors()) == 1
        assert pair.errors()[0].startswith("the study record is missing or malformed: ")


def selections(accepted, unneeded=0, unknown=0):
    """Selections of the 12 tasks: so many accepted, unneeded and missing, and the rest empty."""
    chosen = {}
    # The task that needs no guidance comes first: it is always one of the accepted.
    cases = sorted(PROTOCOL["cases"], key=lambda case: case["acceptable_guidance"] != [[]])
    for index, case in enumerate(cases):
        if index < accepted:
            chosen[case["id"]] = case["acceptable_guidance"][0]
        elif index < accepted + unneeded:
            chosen[case["id"]] = [row["id"] for row in PROTOCOL["resources"]]
        else:
            chosen[case["id"]] = None if index < accepted + unneeded + unknown else []
    return chosen


@pytest.mark.parametrize(
    ("accepted", "unneeded", "unknown", "marks", "outcome"),
    [
        (10, 1, 0, ("pass", "pass"), "pass"),
        (10, 2, 0, ("pass", "fail"), "fail"),
        (9, 1, 0, ("fail", "pass"), "fail"),
        (9, 0, 1, ("unknown", "pass"), "unknown"),
        (10, 1, 1, ("pass", "unknown"), "unknown"),
        (10, 0, 1, ("pass", "pass"), "pass"),
        (8, 0, 1, ("fail", "pass"), "fail"),
    ],
)
def test_the_marks_at_their_limits(accepted, unneeded, unknown, marks, outcome):
    limits = {"minimum_accepted_tasks": 10, "maximum_unneeded_tasks": 1}
    result = study.study_marks(selections(accepted, unneeded, unknown), PROTOCOL["cases"], limits)
    assert tuple(row["mark"] for row in result.values()) == marks
    assert study.verdict(result) == outcome


def test_a_stopped_study_never_passes():
    limits = {"minimum_accepted_tasks": 10, "maximum_unneeded_tasks": 1}
    marks = study.study_marks(selections(12), PROTOCOL["cases"], limits)
    assert study.verdict(marks) == "pass"
    assert study.verdict(marks, "limit_reached") == "unknown"


def test_both_bad_methods_fail_the_approved_marks_on_the_real_protocol():
    limits = {"minimum_accepted_tasks": 10, "maximum_unneeded_tasks": 1}
    methods = study.bad_methods(PROTOCOL, limits)
    counted = {
        name: (marks["accepted_guidance"]["tasks"], marks["unneeded_guidance"]["tasks"])
        for name, marks in methods.items()
    }
    assert counted == {"always_admit": (0, 12), "all_default": (1, 0)}
    assert {study.verdict(marks) for marks in methods.values()} == {"fail"}
