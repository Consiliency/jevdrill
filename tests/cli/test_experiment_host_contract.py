"""The `experiment` and `experiment-execution` commands, run as the installed command.

Fifteen cases start the `jevdrill` script that is installed beside this interpreter, give it
one request on standard input, and read its exit code, what it printed and the store. The store
is a file under the test's own directory. Where a case needs a task or an admitted run, this
process writes it first with the store's own code and a stand-in runner that runs nothing; to
the command that is a record another process wrote.

The look for a process start or a connection. The child is given a `sitecustomize` module, by
`PYTHONPATH`, that adds one Python audit hook and writes a line for each watched event. It sees
what Python code in that interpreter does through `subprocess`, the `os` calls that start a
process, and `socket`, while the hook is in place. It cannot see a process started or a
connection opened by code that is not Python, a start that raises none of the watched events,
anything in a process the hook is not in, or anything run while the hook is not in place, such
as the code of a `.pth` file that Python runs before `sitecustomize`. On Windows the script is
a launcher that starts the interpreter; that start is not seen. Two cases show that the look
sees a start and a connection when there is one.

The last two tests, three cases, call the command's `main` in this process, with stand-ins.
They are not run as a process and the look is not on them.

Every key, task and store is synthetic. No runner, container or provider is used.
"""

import copy
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from jevdrill import cli
from jevdrill.application import Application
from jevdrill.experiments import Experiments
from jevdrill.storage import SQLiteStorage
from tests.cli.test_cli import STORAGE_FAILURE, failure_class
from tests.experiments.test_execution import Host, enabled_settings, seed_task

ROOT = Path(__file__).resolve().parents[2]
INSTALLED = Path(sys.executable).parent / ("jevdrill.exe" if os.name == "nt" else "jevdrill")
# What an interpreter needs to start on Linux, macOS and Windows. Nothing else of this process's
# environment reaches the command, so no credential or proxy setting does.
INHERITED = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "SystemRoot",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
)
PROCESS_EVENTS = (
    "subprocess.Popen",
    "os.exec",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.spawn",
    "os.system",
    "os.startfile",
    "os.startfile/2",
    "_winapi.CreateProcess",
    "pty.spawn",
)
CONNECTION_EVENTS = (
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.gethostbyaddr",
    "socket.sendto",
    "http.client.connect",
    "urllib.Request",
)
WATCH = f"""import os
import sys

_EVENTS = frozenset({PROCESS_EVENTS + CONNECTION_EVENTS!r})
_LOG = os.open(os.environ["JEVDRILL_TEST_EVENTS"], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
os.write(_LOG, b"watching\\n")


def _watch(event, arguments):
    if event in _EVENTS:
        os.write(_LOG, event.encode("ascii") + b"\\n")


sys.addaudithook(_watch)
"""
INVALID = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}
CONFLICT = {"schema_version": "1", "status": "conflict", "durable": False}
NO_RUNNER = ["experiment_runner_unavailable"]


class Command:
    """The installed command on one store, under the look."""

    def __init__(self, directory):
        assert INSTALLED.is_file(), "the installed jevdrill command is required"
        self.directory = directory
        self.storage = directory / "store.sqlite3"
        self.log = directory / "events"
        watch = directory / "watch"
        watch.mkdir()
        (watch / "sitecustomize.py").write_text(WATCH, encoding="ascii")
        home = directory / "home"
        home.mkdir()
        # The look's module comes first. A path this interpreter was itself given follows, so
        # the child imports the package this process imports.
        paths = [str(watch), *filter(None, [os.environ.get("PYTHONPATH")])]
        self.environment = {name: os.environ[name] for name in INHERITED if name in os.environ}
        self.environment.update(
            HOME=str(home),
            USERPROFILE=str(home),
            PYTHONPATH=os.pathsep.join(paths),
            JEVDRILL_TEST_EVENTS=str(self.log),
        )

    def events(self):
        return self.log.read_text(encoding="ascii").splitlines() if self.log.exists() else []

    def start(self, arguments, text):
        """One child under the look: its result, and the lines the look wrote for it."""
        self.log.unlink(missing_ok=True)
        result = subprocess.run(
            arguments,
            input=text,
            text=True,
            capture_output=True,
            cwd=self.directory,
            env=self.environment,
            timeout=30,
            check=False,
        )
        return result, self.events()

    def run(self, command, payload, *options, before=(), storage=None, code=0):
        """One request to the installed command: its one printed body.

        The exit code is `code`, one interpreter ran, and the look wrote no event."""
        arguments = [str(INSTALLED), "--storage", str(storage or self.storage), *before]
        arguments += [command, *options]
        result, events = self.start(arguments, json.dumps(payload))
        assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
        assert events == ["watching"]
        lines = result.stdout.splitlines()
        assert len(lines) == 1, result.stdout
        if code == 4:
            return json.loads(lines[0]), failure_class(result.stderr)
        assert result.stderr == ""
        return json.loads(lines[0])


@pytest.fixture
def command(tmp_path):
    return Command(tmp_path)


def new_scope():
    return {
        "project_id": str(uuid4()),
        "workspace_id": str(uuid4()),
        "producer": "fixture",
        "operation": "route",
    }


def new_experiment():
    rows = json.loads((ROOT / "tests/contracts/fixtures/boundary.json").read_text())
    experiment = copy.deepcopy(
        next(
            row["payload"]
            for row in rows
            if row["contract"] == "ComparisonExperiment" and row["accepted"]
        )
    )
    for plan in experiment["candidate_plans"]:
        plan["resolved_model_revision"] = "fixed-revision"
    experiment["limits"].update(
        max_duration_ms=120_000,
        cpu_limit=2,
        memory_limit_bytes=2 * 1024**3,
        per_experiment_spend={"amount": "1", "currency": "USD"},
        daily_spend={"amount": "5", "currency": "USD"},
    )
    return experiment


def proposal_request(scope, experiment, key=None, **changes):
    proposal = {
        "experiment": experiment,
        "task_group": "fixture",
        "uncertainty_rank": 2,
        "benefit_rank": 3,
        "estimated_cost_microusd": 1,
    }
    return {
        "schema_version": "1",
        "scope": scope,
        "idempotency_key": key or str(uuid4()),
        "action": "propose",
        "comparison_experiment_id": None,
        "proposal": proposal | changes,
    }


def listed(experiment, state="proposed"):
    """The one row an `experiment` answer lists for `experiment`, in `state`."""
    proposal = proposal_request({}, experiment | {"experiment_state": state})["proposal"]
    return [
        {
            "proposal": proposal,
            "occurrence_count": 1,
            "priority_revision": "recurrence-benefit-cost-v1",
            "priority_score": "3",
        }
    ]


def queue(status, experiments):
    return {
        "schema_version": "1",
        "status": status,
        "experiments": experiments,
        "execution_authorized": False,
    }


def answer(status, record, *reasons):
    return {"schema_version": "1", "status": status, "reasons": list(reasons), "record": record}


@pytest.fixture
def proposed(command):
    """A store that holds one task and nothing else: the scope, the experiment and the store."""
    scope, experiment = new_scope(), new_experiment()
    store = SQLiteStorage(command.storage)
    seed_task(store, scope, experiment["task_id"])
    return scope, experiment, store


@pytest.fixture
def admitted(proposed):
    """A run that this process admitted with authority and a stand-in runner, on the real clock.

    Returns the service that wrote it, its stand-in runner, an `inspect` request and the record.
    """
    scope, experiment, store = proposed
    authority = {
        "schema_version": "1",
        "authorization_revision": "owner-v1",
        "scope": scope,
        "enabled": True,
        "task_ids": [experiment["task_id"]],
        "allowed_providers": ["fixture"],
        "allowed_harnesses": ["fixture"],
        "allowed_execution_paths": ["internal"],
        "allowed_isolation_refs": ["fixture"],
        "background_allowed": False,
        "local_only": True,
        "expires_at": "2099-01-01T00:00:00Z",
        "limits": copy.deepcopy(experiment["limits"]),
        "total_spend_microusd": 5_000_000,
    }
    host = Host()
    writer = Experiments(store, lambda _: authority, host, settings=enabled_settings)
    assert writer.handle(proposal_request(scope, experiment))["status"] == "recorded"
    request = {
        "schema_version": "1",
        "scope": scope,
        "comparison_experiment_id": experiment["comparison_experiment_id"],
        "action": "inspect",
        "background": False,
    }
    result = writer.execute(request | {"action": "admit"})
    assert result["status"] == "recorded" and result["reasons"] == []
    assert result["record"]["execution_status"] == "accepted"
    return writer, host, request, result["record"]


def bring_to(status, admitted):
    """The admitted run as `accepted` or, after the writer's own advance, as `running`."""
    writer, host, request, record = admitted
    if status == "running":
        record = writer.execute(request | {"action": "advance"})["record"]
        assert host.starts == 1
    assert record["execution_status"] == status
    return record


def stored(writer, request):
    return writer.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )


@pytest.mark.parametrize("seen", ["a process start", "a connection"])
def test_the_look_sees_a_process_start_and_a_connection(command, seen):
    """The look itself, on a child that is not the command: it writes the event when a child
    starts a process, and when a child connects to a listener of this test on 127.0.0.1."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        if seen == "a process start":
            code = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'pass'])"
            expected, interpreters = "subprocess.Popen", 2
        else:
            port = listener.getsockname()[1]
            code = f"import socket; socket.create_connection(('127.0.0.1', {port})).close()"
            expected, interpreters = "socket.connect", 1
        result, events = command.start([sys.executable, "-c", code], "")
    assert result.returncode == 0, result.stderr
    assert expected in events
    assert events.count("watching") == interpreters
    assert set(events) <= {"watching", *PROCESS_EVENTS, *CONNECTION_EVENTS}


def test_a_proposal_sent_again_with_its_key_and_what_a_changed_one_gets(command, proposed):
    scope, experiment, store = proposed
    identity = experiment["comparison_experiment_id"]
    request = proposal_request(scope, experiment)
    assert command.run("experiment", request) == queue("recorded", listed(experiment))
    assert command.run("experiment", request) == queue("duplicate", listed(experiment))
    # The same key with another body, and a new key with the same identity and another body.
    changed = proposal_request(scope, experiment, request["idempotency_key"], task_group="other")
    assert command.run("experiment", changed, code=3) == CONFLICT
    other = proposal_request(scope, experiment, task_group="other")
    assert command.run("experiment", other, code=3) == CONFLICT
    inspect = request | {"idempotency_key": str(uuid4()), "action": "inspect", "proposal": None}
    assert command.run("experiment", inspect) == queue("listed", listed(experiment))
    assert store.experiment_proposal(scope, identity) == experiment
    assert store.experiment_execution(scope, identity) is None


def test_a_cancel_sent_again_and_a_proposal_after_it(command, proposed):
    scope, experiment, store = proposed
    identity = experiment["comparison_experiment_id"]
    request = proposal_request(scope, experiment)
    assert command.run("experiment", request) == queue("recorded", listed(experiment))
    canceled = listed(experiment, "canceled")
    cancel = request | {
        "idempotency_key": str(uuid4()),
        "action": "cancel",
        "proposal": None,
        "comparison_experiment_id": identity,
    }
    assert command.run("experiment", cancel) == queue("canceled", canceled)
    assert command.run("experiment", cancel) == queue("duplicate", canceled)
    again = cancel | {"idempotency_key": str(uuid4())}
    assert command.run("experiment", again) == queue("canceled", canceled)
    # The same proposal under a new key, then under its first key.
    assert command.run("experiment", proposal_request(scope, experiment), code=2) == INVALID
    assert command.run("experiment", request) == queue("duplicate", canceled)
    assert store.experiment_proposal(scope, identity)["experiment_state"] == "canceled"
    assert store.experiment_execution(scope, identity) is None


def test_an_admission_through_the_command_has_no_authority(command, proposed):
    scope, experiment, store = proposed
    identity = experiment["comparison_experiment_id"]
    request = {
        "schema_version": "1",
        "scope": scope,
        "comparison_experiment_id": identity,
        "action": "admit",
        "background": False,
    }
    # Before the experiment is proposed, and after.
    assert command.run("experiment-execution", request) == answer("not_found", None)
    proposal = proposal_request(scope, experiment)
    assert command.run("experiment", proposal) == queue("recorded", listed(experiment))
    denied = answer("denied", None, "experiment_authority_unavailable")
    assert command.run("experiment-execution", request) == denied
    assert command.run("experiment-execution", request) == denied
    for action in ("advance", "cancel", "inspect"):
        result = command.run("experiment-execution", request | {"action": action})
        assert result == answer("not_found", None)
    assert store.experiment_execution(scope, identity) is None
    assert store.experiment_proposal(scope, identity) == experiment


def test_an_admission_and_an_inspection_of_a_run_another_process_admitted(command, admitted):
    writer, host, request, record = admitted
    job = stored(writer, request)
    assert job["record"] == record and job["background"] is False
    recorded = answer("recorded", record)
    assert command.run("experiment-execution", request) == recorded
    assert command.run("experiment-execution", request | {"action": "admit"}) == recorded
    # An admission that asks for a background run gets the stored record, and no refusal.
    background = request | {"action": "admit", "background": True}
    assert command.run("experiment-execution", background) == recorded
    assert stored(writer, request) == job
    assert (host.prepares, host.starts, host.cancels) == (1, 0, 0)


@pytest.mark.parametrize("status", ["accepted", "running", "cancel_pending"])
def test_an_advance_of_a_run_another_process_admitted_changes_nothing(command, admitted, status):
    """The command has neither authority nor a runner, so it leaves the run as it is (#273)."""
    writer, host, request, _ = admitted
    if status == "cancel_pending":
        writer.storage.cancel_experiment_execution(
            request["scope"], request["comparison_experiment_id"]
        )
    else:
        bring_to(status, admitted)
    job, starts = stored(writer, request), host.starts
    assert job["record"]["execution_status"] == status
    for _ in range(2):
        refused = command.run("experiment-execution", request | {"action": "advance"})
        assert refused == answer("denied", job["record"], *NO_RUNNER)
        assert stored(writer, request) == job
    assert (host.starts, host.cancels) == (starts, 0)
    # The writer, which has both, goes on with the run as if the command had not been called.
    after = writer.execute(request | {"action": "advance"})
    assert (after["status"], after["reasons"]) == ("recorded", [])
    ended = status == "cancel_pending"
    assert after["record"]["execution_status"] == ("canceled" if ended else "running")
    assert host.cancels == int(ended)


@pytest.mark.parametrize("status", ["accepted", "running"])
def test_a_cancel_of_a_run_another_process_admitted(command, admitted, status):
    """The run was admitted within its deadline, on the real clock, by a process that had
    authority and a runner; the command has neither."""
    writer, host, request, _ = admitted
    record = bring_to(status, admitted)
    starts = host.starts
    first = command.run("experiment-execution", request | {"action": "cancel"})
    pending = record | {
        "execution_status": "cancel_pending",
        "observed_at_ms": first["record"]["observed_at_ms"],
    }
    assert first == answer("denied", pending, *NO_RUNNER)
    assert record["observed_at_ms"] <= first["record"]["observed_at_ms"] < record["deadline_ms"]
    assert command.run("experiment-execution", request) == answer("recorded", pending)
    # Sent again: the same answer, with the time it was observed and nothing else changed.
    second = command.run("experiment-execution", request | {"action": "cancel"})
    again = pending | {"observed_at_ms": second["record"]["observed_at_ms"]}
    assert second == answer("denied", again, *NO_RUNNER)
    assert second["record"]["observed_at_ms"] >= first["record"]["observed_at_ms"]
    assert stored(writer, request)["record"] == again
    assert (host.starts, host.cancels) == (starts, 0)
    # The writer's next call, in this process, cancels at its stand-in runner.
    ended = writer.execute(request | {"action": "advance"})
    assert ended["status"] == "recorded" and ended["reasons"] == []
    assert ended["record"]["execution_status"] == "canceled"
    assert (host.starts, host.cancels) == (starts, 1)
    # The command on the ended run returns it as it is.
    for action in ("advance", "cancel"):
        final = command.run("experiment-execution", request | {"action": action})
        assert final == answer("recorded", ended["record"])
    assert stored(writer, request)["record"] == ended["record"]


@pytest.mark.parametrize("status", ["accepted", "running"])
def test_an_inspection_after_the_tasks_deletion(command, admitted, status):
    writer, host, request, _ = admitted
    record = bring_to(status, admitted)
    scope, task = request["scope"], record["task_id"]
    deleted = command.run("delete", None, "--task-id", task, "--scope", json.dumps(scope))
    assert deleted == {"schema_version": "1", "status": "deleted", "task_id": task}
    pending = record | {"execution_status": "cancel_pending", "receipt": None}
    assert command.run("experiment-execution", request) == answer("recorded", pending)
    job = stored(writer, request)
    assert job["record"] == pending and job["experiment"] is None and job["receipts"] == []
    inspect = {
        "schema_version": "1",
        "scope": scope,
        "idempotency_key": str(uuid4()),
        "action": "inspect",
        "proposal": None,
        "comparison_experiment_id": None,
    }
    assert command.run("experiment", inspect) == queue("listed", [])
    assert writer.storage.experiment_proposal(scope, record["comparison_experiment_id"]) is None
    assert host.cancels == 0


def requests_of(proposed):
    scope, experiment, _ = proposed
    return {
        "experiment": proposal_request(scope, experiment),
        "experiment-execution": {
            "schema_version": "1",
            "scope": scope,
            "comparison_experiment_id": experiment["comparison_experiment_id"],
            "action": "inspect",
            "background": False,
        },
    }


@pytest.mark.parametrize("name", ["experiment", "experiment-execution"])
def test_a_store_that_cannot_be_opened_is_exit_4(command, proposed, name):
    blocked = command.directory / "file"
    blocked.write_text("synthetic")
    body, named = command.run(name, requests_of(proposed)[name], storage=blocked / "db", code=4)
    assert body == STORAGE_FAILURE and named != "TimeoutError"


@pytest.mark.parametrize("name", ["experiment", "experiment-execution"])
def test_a_time_budget_that_has_run_out_is_exit_4_and_nothing_is_written(command, admitted, name):
    """A budget of one millisecond is gone before the store is opened."""
    writer, _, request, record = admitted
    scope = request["scope"]
    if name == "experiment":
        other = new_experiment() | {"comparison_experiment_id": str(uuid4())}
        payload = proposal_request(scope, other, task_group="other")
    else:
        # A cancel, because an advance from this command writes nothing in any case (#273).
        other, payload = None, request | {"action": "cancel"}
    body, named = command.run(name, payload, before=("--remaining-budget-ms", "1"), code=4)
    assert body == STORAGE_FAILURE and named == "TimeoutError"
    assert stored(writer, request)["record"] == record
    if other:
        assert writer.storage.experiment_proposal(scope, other["comparison_experiment_id"]) is None


def test_an_execution_request_with_an_unknown_action_is_exit_2(command, admitted):
    writer, _, request, record = admitted
    assert command.run("experiment-execution", request | {"action": "start"}, code=2) == INVALID
    assert stored(writer, request)["record"] == record


def in_this_process(monkeypatch, capfd, storage, payload):
    """The command's `main` in this process, with the request in place of standard input."""
    monkeypatch.setattr(cli, "_STARTED", time.monotonic())
    monkeypatch.setattr(cli, "_input", lambda deadline: copy.deepcopy(payload))
    capfd.readouterr()
    code = cli.main(["--storage", str(storage), "experiment-execution"])
    output = capfd.readouterr()
    lines = output.out.splitlines()
    assert len(lines) == 1, output.out
    return code, json.loads(lines[0]), output.err


@pytest.mark.parametrize("status", ["accepted", "running"])
def test_a_cancel_with_another_write_between_in_this_process(
    command, admitted, monkeypatch, capfd, status
):
    """Not run as a process. A stand-in makes the writer's own call come between the command's
    read of the record and its write."""
    writer, host, request, _ = admitted
    bring_to(status, admitted)
    starts = host.starts
    update, between = SQLiteStorage.update_experiment_execution, []

    def interleaved(self, scope, identity, previous, following):
        if self is not writer.storage and not between:
            between.append(writer.execute(request | {"action": "advance"}))
        return update(self, scope, identity, previous, following)

    monkeypatch.setattr(SQLiteStorage, "update_experiment_execution", interleaved)
    code, body, errors = in_this_process(
        monkeypatch, capfd, command.storage, request | {"action": "cancel"}
    )
    other = between[0]["record"]
    assert other["execution_status"] == "canceled"
    assert (code, errors) == (0, "")
    assert body == answer("denied", other, "experiment_concurrent_update")
    assert stored(writer, request)["record"] == other
    assert (host.starts, host.cancels) == (starts, 1)


def test_a_cancel_whose_budget_runs_out_after_the_write_in_this_process(
    command, admitted, monkeypatch, capfd
):
    """Not run as a process. A stand-in puts the command's clock a minute on once the request
    has been carried out, so the check after it finds the budget gone."""
    writer, host, request, record = admitted
    execute, late = Application.execute_experiment, []

    def carried_out(self, payload):
        result = execute(self, payload)
        late.append(result)
        return result

    monkeypatch.setattr(Application, "execute_experiment", carried_out)
    monkeypatch.setattr(cli, "monotonic", lambda: time.monotonic() + (60 if late else 0))
    code, body, errors = in_this_process(
        monkeypatch, capfd, command.storage, request | {"action": "cancel"}
    )
    assert (code, body) == (4, STORAGE_FAILURE)
    assert failure_class(errors) == "TimeoutError"
    pending = record | {
        "execution_status": "cancel_pending",
        "observed_at_ms": late[0]["record"]["observed_at_ms"],
    }
    assert late == [answer("denied", pending, *NO_RUNNER)]
    assert stored(writer, request)["record"] == pending
    assert (host.starts, host.cancels) == (0, 0)
