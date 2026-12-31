"""What the command answers when its input is missing or bad, or its output cannot be written."""

import json
import os
import subprocess
import sys
import time
from functools import partial
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from jevdrill import cli, maintenance
from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.discovery import reference
from jevdrill.integrations.archive import encode_archive
from jevdrill.maintenance import DAY
from jevdrill.storage import SQLiteStorage
from tests.analysis.test_observations import case
from tests.application.test_discovery_application import linked
from tests.application.test_learning import analysis_request
from tests.cli.test_cli import ROOT, STORAGE_FAILURE, failure_class, invoke
from tests.retention.test_retention import artifact, request

COMMAND = [sys.executable, "-m", "jevdrill.cli"]
INVALID = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}
NOTICES = {
    "schema_version": "1",
    "scope": {
        "project_id": "11111111-1111-4111-8111-111111111111",
        "workspace_id": "22222222-2222-4222-8222-222222222222",
        "producer": "host",
        "operation": "report",
    },
}


@pytest.mark.skipif(sys.platform == "win32", reason="the descriptor is closed by a POSIX shell")
@pytest.mark.parametrize("command", ["route", "maintenance", "experiment-run"])
def test_a_closed_standard_input_is_refused_at_once(tmp_path, command):
    """Consiliency/jevdrill#56. A wait for the end of the budget would name TimeoutError."""
    result = subprocess.run(
        ["sh", "-c", 'exec "$@" <&-', "sh", *COMMAND]
        + ["--storage", str(tmp_path / "route.db"), command],
        capture_output=True,
        cwd=tmp_path,
        timeout=30,
        check=False,
    )
    assert result.returncode == 4
    assert json.loads(result.stdout) == STORAGE_FAILURE
    assert failure_class(result.stderr) == "OSError"


def test_without_a_standard_input_the_answer_is_exit_4(tmp_path, capfd, monkeypatch):
    """Consiliency/jevdrill#56, on every platform: Python gives `None` for a missing stream."""
    monkeypatch.setattr(cli, "_STARTED", time.monotonic())
    monkeypatch.setattr(sys, "stdin", None)
    code = cli.main(["--storage", str(tmp_path / "route.db"), "route"])
    output = capfd.readouterr()
    assert code == 4 and json.loads(output.out) == STORAGE_FAILURE
    assert failure_class(output.err) == "OSError"


def maintain_from(path, tmp_path, *options):
    return subprocess.run(
        [*COMMAND, "--storage", str(tmp_path / "route.db"), *options]
        + ["--request-file", str(path), "maintenance"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=tmp_path,
        timeout=15,
        check=False,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFO in the file system")
def test_a_request_file_that_nobody_writes_ends_with_the_budget(tmp_path):
    """Consiliency/jevdrill#57. Opening a FIFO waits for a writer, and none comes."""
    path = tmp_path / "request"
    os.mkfifo(path)
    result = maintain_from(path, tmp_path, "--remaining-budget-ms", "500")
    assert result.returncode == 4
    assert json.loads(result.stdout) == STORAGE_FAILURE
    assert failure_class(result.stderr) == "TimeoutError"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFO in the file system")
def test_a_request_file_is_read_no_further_than_one_byte_over_the_limit(tmp_path):
    """Consiliency/jevdrill#57. The writer sends one byte too many and never closes the FIFO, so
    only a reader that stops there can answer before the budget ends."""
    path = tmp_path / "request"
    os.mkfifo(path)
    child = (
        "import sys, time\n"
        "with open(sys.argv[1], 'wb') as stream:\n"
        "    stream.write(b'x' * int(sys.argv[2]))\n"
        "    stream.flush()\n"
        "    time.sleep(60)\n"
    )
    writer = subprocess.Popen(
        [
            sys.executable,
            "-c",
            child,
            str(path),
            str(cli.MAX_INPUT_BYTES + 1),
        ]
    )
    try:
        result = maintain_from(path, tmp_path)
    finally:
        writer.kill()
        writer.wait()
    assert (result.returncode, result.stderr) == (2, b"")
    assert json.loads(result.stdout) == INVALID


@pytest.mark.parametrize(
    "raw",
    [b"[]", b'{"x":1,"x":2}', b"\xff", b" " * cli.MAX_INPUT_BYTES + b"{"],
    ids=["array", "duplicate-key", "not-utf-8", "oversized"],
)
def test_a_request_file_with_invalid_input_is_exit_2(tmp_path, raw):
    path = tmp_path / "request.json"
    path.write_bytes(raw)
    result = maintain_from(path, tmp_path)
    assert (result.returncode, result.stderr) == (2, b"")
    assert json.loads(result.stdout) == INVALID


def test_on_windows_standard_input_is_set_to_binary_before_it_is_read(monkeypatch):
    """Consiliency/jevdrill#63, with stand-ins for the platform and its C runtime module."""
    calls = []
    read = os.read

    def setmode(descriptor, mode):
        calls.append(("setmode", descriptor, mode))

    def recorded(descriptor, length):
        calls.append(("read", descriptor))
        return read(descriptor, length)

    reader, writer = os.pipe()
    try:
        os.write(writer, b'{"x":1}')
        os.close(writer)
        monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
        monkeypatch.setattr(os, "read", recorded)
        monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(setmode=setmode))
        monkeypatch.setattr(
            cli,
            "sys",
            SimpleNamespace(platform="win32", stdin=SimpleNamespace(fileno=lambda: reader)),
        )
        assert cli._input(time.monotonic() + 30) == {"x": 1}
    finally:
        os.close(reader)
    assert calls[0] == ("setmode", reader, 0x8000)
    assert calls.count(calls[0]) == 1 and ("read", reader) in calls


def test_standard_input_is_read_past_a_control_z(tmp_path):
    """Consiliency/jevdrill#63. A text-mode descriptor on Windows ends at Ctrl-Z, and the bytes
    before this one are a whole request; elsewhere no descriptor has such a mode."""
    child = (
        "import os, sys\n"
        "if sys.platform == 'win32':\n"
        "    import msvcrt\n"
        "    msvcrt.setmode(0, os.O_TEXT)\n"
        "from jevdrill import cli\n"
        "sys.exit(cli.main())\n"
    )
    request = json.dumps(NOTICES).encode()
    for raw, code in ((request, 0), (request + b"\x1a", 2)):
        result = subprocess.run(
            [sys.executable, "-c", child, "--storage", str(tmp_path / "route.db"), "notices"],
            input=raw,
            capture_output=True,
            cwd=tmp_path,
            timeout=30,
            check=False,
        )
        assert (result.returncode, result.stderr) == (code, b""), result.stdout


@pytest.mark.parametrize("kind", ["result", "invalid", "arguments", "failure", "conflict"])
def test_an_answer_that_cannot_be_written_leaves_no_traceback(tmp_path, kind):
    """Consiliency/jevdrill#239. Python is unbuffered and nobody reads standard output, so the
    write itself fails, also while a caught failure is being answered."""
    storage, command, payload = tmp_path / "route.db", "notices", NOTICES
    refused = ["x"] if kind == "arguments" else []
    if kind == "invalid":
        payload = {}
    elif kind == "failure":
        (tmp_path / "file").write_text("synthetic")
        storage = tmp_path / "file" / "route.db"
    elif kind == "conflict":
        rows = json.loads((ROOT / "tests/contracts/fixtures/route-application.json").read_text())
        command, payload = "route", rows[0]["payload"]
        assert invoke(tmp_path, command, payload).returncode == 0
        payload["request"]["hard_constraints"]["local_only"] = True
        assert invoke(tmp_path, command, payload).returncode == 3
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            [*COMMAND, "--storage", str(storage), command, *refused],
            input=json.dumps(payload).encode(),
            stdout=writer,
            stderr=subprocess.PIPE,
            env=os.environ | {"PYTHONUNBUFFERED": "1"},
            cwd=tmp_path,
            timeout=30,
            check=False,
        )
    finally:
        os.close(writer)
    assert (result.returncode, result.stderr) == (4, b"")


@pytest.mark.parametrize("damage", ["another content", "not an archive"])
def test_an_archive_that_fails_its_readback_is_a_storage_failure(
    tmp_path, capfd, monkeypatch, damage
):
    """Consiliency/jevdrill#137. The request is valid; the store gives back other bytes."""
    app, scope, context, _ = case(tmp_path)
    artifact(app, scope, context)
    key = Fernet.generate_key()
    now = [100 + 30 * DAY]
    stage = SQLiteStorage.stage_artifact

    def damaged(store, *arguments, **options):
        identity = stage(store, *arguments, **options)
        path = store._artifact_directory(store._task_scope(scope)) / identity
        path.write_bytes(
            encode_archive({"not": "the content"}, key)
            if damage == "another content"
            else path.read_bytes()[:-8]
        )
        return identity

    def run():
        monkeypatch.setattr(cli, "_STARTED", time.monotonic())
        capfd.readouterr()
        code = cli.main(["--storage", str(app.storage.path), *options, "maintenance"])
        output = capfd.readouterr()
        return code, json.loads(output.out), output.err

    path = tmp_path / "request.json"
    path.write_text(json.dumps(request(scope)))
    options = ["--request-file", str(path)]
    monkeypatch.setattr(
        maintenance,
        "Maintenance",
        partial(maintenance.Maintenance, key_provider=lambda _: key, clock=lambda: now[0]),
    )
    assert run()[0] == 0
    now[0] += 7 * DAY
    monkeypatch.setattr(SQLiteStorage, "stage_artifact", damaged)
    code, body, error = run()
    assert (code, body) == (4, STORAGE_FAILURE)
    assert failure_class(error) == "OSError"


@pytest.mark.parametrize("command", ["experiment", "experiment-run", "policy-lifecycle"])
@pytest.mark.parametrize(
    "refused",
    [{"producer": "password: synthetic-marker"}, {"password: synthetic-marker": "x"}],
    ids=["in_a_value", "in_a_key"],
)
def test_a_request_refused_by_the_credential_check_names_that_cause_alone(
    tmp_path, command, refused
):
    """Consiliency/jevdrill#37: the exit code and the code stay, and one field names the cause.
    The body is the same wherever the text stands: it names no field and repeats no text."""
    result = invoke(tmp_path, command, {"schema_version": "1"} | refused)
    assert (result.returncode, result.stderr) == (2, "")
    assert json.loads(result.stdout) == INVALID | {"cause": "credential_like_text"}


def test_a_report_with_credential_like_text_is_refused_and_not_stored(tmp_path):
    """Consiliency/jevdrill#91, this side only: what a host's queue does with a refused report is
    the host's. The refusal stores nothing, so the same event is new once the text is gone."""
    rows = json.loads((ROOT / "tests/contracts/fixtures/boundary.json").read_text())
    report = next(row["payload"] for row in rows if row["id"] == "ReportRequest-0")
    # The command makes its store here, so that a refusal is not a first opening.
    assert invoke(tmp_path, "notices", NOTICES).returncode == 0
    report["event"]["payload"]["reason"] = "password: synthetic-marker"
    result = invoke(tmp_path, "report", report)
    assert (result.returncode, result.stderr) == (2, "")
    assert json.loads(result.stdout) == INVALID | {"cause": "credential_like_text"}
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files
    assert not any(b"synthetic-marker" in path.read_bytes() for path in files)
    report["event"]["payload"]["reason"] = "synthetic-marker"
    accepted = invoke(tmp_path, "report", report)
    assert json.loads(accepted.stdout)["status"] == "accepted"
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert any(b"synthetic-marker" in path.read_bytes() for path in files)


@pytest.mark.parametrize("text", ["credential-like material", "synthetic"])
def test_a_request_refused_for_another_reason_names_no_cause(tmp_path, text):
    """Consiliency/jevdrill#37: also when the request itself holds the refusal's own words."""
    result = invoke(tmp_path, "experiment-run", {"undeclared": text})
    assert (result.returncode, result.stderr) == (2, "")
    assert json.loads(result.stdout) == INVALID


def test_a_request_that_contradicts_itself_is_invalid_input(tmp_path):
    """Consiliency/jevdrill#55. Both refusals say "conflict", and neither is about a key."""
    app, scope, context, _ = case(tmp_path)
    shared = dict(context, local_analysis_enabled=False, share_user_wide=True)
    for payload, message in (
        (analysis_request(scope, shared, "record"), "learning consent conflict"),
        (analysis_request(scope, None, "record"), "learning context action conflict"),
    ):
        with pytest.raises(ContractError, match=message):
            app.analyze(payload)
        result = invoke(tmp_path, "analyze", payload)
        assert (result.returncode, result.stderr) == (2, "")
        assert json.loads(result.stdout) == INVALID


def test_guidance_that_contradicts_its_discovery_is_invalid_input(
    tmp_path, discovery_inputs, discovery_observer
):
    """Consiliency/jevdrill#55: the route-v2 request that the issue names."""
    required = reference(discovery_inputs["catalog"]["resources"][0]) | {
        "role": "required",
        "admission": "explicitly_enabled",
        "authority": "owner",
        "task_id": discovery_inputs["work_objective_id"],
        "token_count": None,
    }
    discovery_inputs["required_guidance"] = [required]
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    payload = linked(discovery_inputs, app.discover(discovery_inputs))
    route = payload["route_inputs"]["request"]
    route["active_guidance"] = [dict(required, task_id=route["task_id"], authority="another")]
    with pytest.raises(ContractError, match="inherited required guidance conflict"):
        app.route(payload)
    result = invoke(tmp_path, "route", payload)
    assert (result.returncode, result.stderr) == (2, "")
    assert json.loads(result.stdout) == INVALID


def test_a_key_used_again_with_another_body_is_a_conflict(tmp_path, discovery_inputs):
    """docs/contracts.md: "same-key/different-digest is conflict", exit 3."""
    rows = json.loads((ROOT / "tests/contracts/fixtures/route-application.json").read_text())
    route = rows[0]["payload"]
    discovery_inputs["catalog"]["resources"] = []
    discovery_inputs["descriptions"] = []
    for command, payload, constraints in (
        ("route", route, route["request"]["hard_constraints"]),
        ("discover", discovery_inputs, discovery_inputs["hard_constraints"]),
    ):
        assert invoke(tmp_path, command, payload).returncode == 0
        constraints["local_only"] = not constraints["local_only"]
        result = invoke(tmp_path, command, payload)
        assert (result.returncode, result.stderr) == (3, "")
        assert json.loads(result.stdout) == {
            "schema_version": "1",
            "status": "conflict",
            "durable": False,
        }


def test_every_conflict_the_command_knows_is_a_refusal_in_the_source():
    """A refusal whose text is changed in its module would silently get exit 2."""
    source = "".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "src/jevdrill").glob("*.py")
    )
    assert [text for text in cli.CONFLICTS if f'ContractError("{text}")' not in source] == []
