"""EXPERIMENT SL-2: admission, deadline, runtime and policy-scope controls.

Each enters through `Experiments`, `Application`, `DevelopmentRunner` or `PolicyLifecycle`
and tests `main` as it is. Requests go to a stand-in on an explicit 127.0.0.1 address, the
container is the fake one, and no process is started. The four tests named for the
container runner build the real one, and they too start no process. The test of an
admission refused for an unremoved container gives the runner the real one, on stand-ins,
and starts no process either. The test of the container check made again before an admitted
run is started does the same. The file shows software conformance on simulated and
synthetic inputs. It shows no isolation and verifies no criterion.
"""

import copy
import io
import json
import sqlite3
import subprocess
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.integrations import development as development_module
from jevdrill.integrations import experiments as container_module
from jevdrill.storage import SQLiteStorage
from tests.application.test_experiments import proposal as queue_proposal
from tests.clock import still_clock
from tests.experiments.test_development import Container
from tests.experiments.test_development import development as development  # noqa: PLC0414
from tests.experiments.test_development import provider as provider  # noqa: PLC0414
from tests.experiments.test_execution import advance, seed_task
from tests.experiments.test_execution import setup as setup  # noqa: PLC0414
from tests.promotion.test_lifecycle import action, evaluate, ordering
from tests.promotion.test_lifecycle import setup as lifecycle  # noqa: F401 -- pytest fixture

DAY_MS = 86_400_000
GIB = 1024**3
RESERVED = 600_000  # What the fixture host reserves for one run, in microdollars.
DOCKER_INFO = ["docker", "info", "--format", "{{json .}}"]
ENGINE = {"OSType": "linux", "NCPU": 2, "MemTotal": 2 * GIB}
# Each fault and the reason `DevelopmentRunner.prepare` gives for it. The reasons `_runtime` states
# itself pass through (one more is in `PROBE_REASONS`), and so does an error the container probe
# raises itself; a missing `docker` and output that is not JSON or is malformed (below) read
# `development_runtime_unavailable`, and so does a timeout that the container probe raises (a test
# of its own, below).
RUNTIME_FAULTS = {
    "not_linux": "development_linux_worker_required",
    "docker_missing": "development_runtime_unavailable",
    "docker_fails": "development_resources_unavailable",
    "docker_times_out": "development_runtime_check_timed_out",
    "docker_prints_no_json": "development_runtime_unavailable",
    "engine_not_linux": "development_resources_unavailable",
    "probe_fails": "development_container_unavailable",
}
# Docker engine details must be an object with a text OS type and integer resource counts.
MALFORMED_ENGINES = {
    "null": None,
    "boolean": True,
    "number": 2,
    "string": "linux",
    "array": [ENGINE],
    "empty_array": [],
    "low_cpu_and_malformed_memory": ENGINE | {"NCPU": 1, "MemTotal": None},
    "null_os": ENGINE | {"OSType": None},
    "number_os": ENGINE | {"OSType": 5},
} | {
    f"{name}_{label}": ENGINE | {name: value}
    for name in ("NCPU", "MemTotal")
    for label, value in {
        "null": None,
        "true": True,
        "false": False,
        "string": str(4 * GIB),
        "array": [4 * GIB],
        "object": {"value": 4 * GIB},
        "whole_float": float(4 * GIB),
        "fraction": 4 * GIB + 0.5,
        "nan": float("nan"),
        "infinity": float("inf"),
        "minus_infinity": float("-inf"),
    }.items()
}
# Well-formed engines that are not enough: these keep `development_resources_unavailable`.
INSUFFICIENT_ENGINES = {
    "empty": {},
    "no_os": {name: ENGINE[name] for name in ("NCPU", "MemTotal")},
    "no_cpus": {name: ENGINE[name] for name in ("OSType", "MemTotal")},
    "no_memory": {name: ENGINE[name] for name in ("OSType", "NCPU")},
    "one_cpu": ENGINE | {"NCPU": 1},
    "a_byte_short": ENGINE | {"MemTotal": 2 * GIB - 1},
    "not_linux_and_malformed": {"OSType": "windows", "NCPU": "2", "MemTotal": None},
}
# What the container probe returns when it does not complete in time or at all
# (`integrations/experiments.py`). `PROBE_REASONS` holds the reason `_runtime` gives for each.
PROBE_REFUSALS = {
    "failed": {"status": "failed", "answers": None},
    "invalid_output": {"status": "invalid_output", "answers": None},
    "timeout": {"status": "timeout", "answers": None},
    "late_answer": {"status": "timeout", "answers": [1], "inputs_unchanged": True},
}
# A check that ran out of time has a reason of its own when no answer was read, or when the
# right one was read late.
PROBE_REASONS = {
    "failed": "development_container_unavailable",
    "invalid_output": "development_container_unavailable",
    "timeout": "development_container_check_timed_out",
    "late_answer": "development_container_check_timed_out",
}
# Answers that were read and are not `[1]`. Each keeps `development_container_unavailable`,
# whatever the clock says.
WRONG_ANSWERS = {
    "wrong": {"status": "completed", "answers": [2], "inputs_unchanged": True},
    "late_wrong": {"status": "timeout", "answers": [2], "inputs_unchanged": True},
    "late_empty": {"status": "timeout", "answers": None, "inputs_unchanged": True},
}
# An image ID as `docker image inspect` gives it, and strings the container runner refuses.
IMAGE_ID = "sha256:" + "0123456789abcdef" * 4
IMAGE_ID_REFUSALS = {
    "uppercase": "sha256:" + "A" * 64,
    "not_hex": "sha256:" + "g" * 64,
    "newline_for_the_last_digit": "sha256:" + "a" * 63 + "\n",
    "non_ascii_digit": "sha256:" + "a" * 63 + "٣",
    "newline_after": "sha256:" + "a" * 64 + "\n",
    "short": "sha256:" + "a" * 63,
    "long": "sha256:" + "a" * 65,
    "other_algorithm": "sha512:" + "a" * 64,
}
# Runs of the container runner's own `evaluate` on a stand-in command and clock, with 5 seconds
# allowed: the seconds the command takes to start, the seconds it then runs, and the status and
# `duration_ms` returned. `not_ended` is still running when the wait for it ends.
PROBE_RUNS = {
    "in_time": (0.25, 1.0, "completed", 1250),
    "at_the_deadline": (0.5, 4.5, "completed", 5000),
    "late": (0.5, 5.0, "timeout", 5500),
    "not_ended": (0.5, 6.0, "timeout", None),
}
# Runs of the same `evaluate` whose `docker rm --force` then exits 1: the run of `PROBE_RUNS`,
# what the removal prints as its error, and whether the runner then raises in place of a result.
REMOVAL_FAILURES = {
    "completed_not_removed": ("in_time", b"stand-in: removal failed", True),
    "not_ended_not_removed": ("not_ended", b"stand-in: removal failed", True),
    "no_such_container": ("in_time", b"stand-in: No such container", False),
}
CLEANUP_UNVERIFIED = "container cleanup unverified; stop experiments"
# Container checks that fail when an `accepted` record is advanced: the run of `PROBE_RUNS`, what
# the removal answers, what else fails once in that call, and the reason of the first answer
# given. `save` is the store's update of the record and `cancel` is the runner's cancel.
SECOND_CHECKS = {
    "not_removed": ("in_time", (1, b"stand-in: removal failed"), None, CLEANUP_UNVERIFIED),
    "timed_out": ("not_ended", (0, b""), None, "development_container_check_timed_out"),
    "cancel_fails": (
        "in_time",
        (1, b"stand-in: removal failed"),
        "cancel",
        "experiment_host_unavailable",
    ),
    "mark_not_saved": ("in_time", (1, b"stand-in: removal failed"), "save", CLEANUP_UNVERIFIED),
}


@pytest.fixture(autouse=True)
def simulated_only(monkeypatch):
    """Before `development` is built: the fake container only, and no process of any kind."""
    monkeypatch.delenv("JEVDRILL_DEVELOPMENT_IMAGE", raising=False)
    started = []

    def forbidden(*args, **kwargs):
        started.append(args)
        pytest.fail("a process was started")

    for module in (development_module, container_module):
        monkeypatch.setattr(module, "subprocess", processes(forbidden, forbidden))
    yield
    assert started == []


def processes(run, popen):
    """A replacement for a module's `subprocess`: every way it can start a process."""
    return SimpleNamespace(
        run=run,
        Popen=popen,
        PIPE=subprocess.PIPE,
        DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    )


class StandInCommand:
    """In place of the `docker run` process: it ends after `runs` seconds on the test's clock,
    or is still running when the wait for it ends. No process is started."""

    def __init__(self, clock, runs, payload):
        self.clock, self.runs = clock, runs
        self.stdout = io.BytesIO(payload)
        self.returncode = None
        self.killed = 0

    def wait(self, timeout=None):
        if self.returncode is None:
            if self.runs > timeout:
                self.clock[0] += timeout
                raise subprocess.TimeoutExpired("docker", timeout)
            self.clock[0] += self.runs
            self.returncode = 0
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed += 1
        self.returncode = -9


def relabeled(proposal, label):
    """A further proposal for the same task, with its own identity and a distinct context."""
    value = copy.deepcopy(proposal)
    value["idempotency_key"] = str(uuid4())
    value["proposal"]["experiment"].update(comparison_experiment_id=str(uuid4()), context_ref=label)
    return value


def identities(result):
    return [
        row["proposal"]["experiment"]["comparison_experiment_id"] for row in result["experiments"]
    ]


def for_experiment(request, proposal):
    return request | {
        "comparison_experiment_id": proposal["proposal"]["experiment"]["comparison_experiment_id"]
    }


def empty_store(setup, tmp_path):
    """The service on a store that holds the task and no proposal."""
    service, request, _, _, _, proposal = setup
    service.storage = SQLiteStorage(tmp_path / "empty.db")
    seed_task(service.storage, request["scope"], proposal["proposal"]["experiment"]["task_id"])


def listed(service, proposal):
    """The proposals an inspect lists."""
    return service.handle(
        proposal | {"idempotency_key": str(uuid4()), "action": "inspect", "proposal": None}
    )["experiments"]


def execution(service, request):
    return service.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )


def assert_denied(service, request, reason):
    """Denied for this reason alone, with nothing recorded, so nothing to advance."""
    assert service.execute(request) == {
        "schema_version": "1",
        "status": "denied",
        "reasons": [reason],
        "record": None,
    }
    assert execution(service, request) is None
    assert advance(service, request)["status"] == "not_found"


def runner_rows(runner):
    """The rows in the runner's own file."""
    with closing(sqlite3.connect(runner.path)) as db:
        return db.execute("SELECT count(*) FROM development_runs").fetchone()[0]


@pytest.mark.parametrize("factor", ["recurrence", "uncertainty", "benefit"])
def test_order_follows_each_factor_alone(tmp_path, factor):
    """EC-EXPERIMENT-1 "prioritize recurring uncertainty and expected benefit": an order
    ignoring one of the three."""
    app = Application(SQLiteStorage(tmp_path / "db"))
    lower = queue_proposal()
    scope = lower["scope"]
    earlier = lower["proposal"]["experiment"]["comparison_experiment_id"]
    later = "f" + earlier[1:]  # Sorts last, so a tie on priority would list it second.
    seed_task(app.storage, scope, lower["proposal"]["experiment"]["task_id"])
    higher = copy.deepcopy(lower)
    higher["idempotency_key"] = str(uuid4())
    higher["proposal"]["experiment"]["comparison_experiment_id"] = later
    if factor == "recurrence":
        # A distinct context keeps the two from being one proposal; it has no rank.
        higher["proposal"]["experiment"]["context_ref"] = "another-context"
    else:
        lower["proposal"][f"{factor}_rank"] -= 1
    app.experiment(lower)
    result = app.experiment(higher)
    if factor == "recurrence":
        assert identities(result) == [earlier, later]  # Nothing differs yet but identity.
        again = copy.deepcopy(higher)
        again["idempotency_key"] = str(uuid4())
        again["proposal"]["experiment"].update(
            comparison_experiment_id=str(uuid4()), task_id=str(uuid4())
        )
        seed_task(app.storage, scope, again["proposal"]["experiment"]["task_id"])
        result = app.experiment(again)
    assert identities(result) == [later, earlier]
    assert [row["occurrence_count"] for row in result["experiments"]] == (
        [2, 1] if factor == "recurrence" else [1, 1]
    )
    assert [row["proposal"]["estimated_cost_microusd"] for row in result["experiments"]] == [
        100,
        100,
    ]


@pytest.mark.parametrize("stated", ["plans", "admissions"])
def test_stated_counts_bound_plans_and_admissions(setup, tmp_path, stated):
    """EC-EXPERIMENT-1 "default limits allow one background experiment/two candidates": a
    stated count exceeded. The counts are those of the proposal being parsed or admitted, at
    that moment; nothing is said here of what an earlier run stated."""
    service, request, authority, host, _, proposal = setup
    if stated == "plans":
        empty_store(setup, tmp_path)
        experiment = proposal["proposal"]["experiment"]
        third = copy.deepcopy(experiment["candidate_plans"][0])
        third["execution_plan_id"] = str(uuid4())
        experiment["candidate_plans"].append(third)
        assert experiment["limits"]["max_candidates"] == 2
        with pytest.raises(ContractError, match="^experiment_authority$"):
            service.handle(proposal)
        assert (
            service.storage.experiment_proposal(
                request["scope"], experiment["comparison_experiment_id"]
            )
            is None
        )
        assert listed(service, proposal) == []
        experiment["limits"]["max_candidates"] = 3
        assert service.handle(proposal)["status"] == "recorded"
        return
    authority["limits"]["max_concurrency"] = 2
    host.readiness_change = {"max_concurrency": 2}
    proposals = {}
    for label, count in (("first", 2), ("second", 1), ("third", 2)):
        proposals[label] = relabeled(proposal, label)
        proposals[label]["proposal"]["experiment"]["limits"]["max_concurrency"] = count
        service.handle(proposals[label])
    first, second, third = (for_experiment(request, value) for value in proposals.values())
    assert service.execute(first)["status"] == "recorded"
    assert_denied(service, second, "experiment_concurrency_exhausted")
    # The authority, the host and the budget all had room: the stated 1 refused it.
    assert service.execute(third)["status"] == "recorded"
    assert host.starts == 0


@pytest.mark.parametrize("limit", ["max_duration_ms", "cpu_limit", "memory_limit_bytes"])
def test_each_compute_or_time_limit_above_authority_is_refused(setup, limit):
    """EC-EXPERIMENT-1 "with explicit compute/time": a run admitted beyond its authority."""
    service, request, authority, host, _, _ = setup
    authority["limits"][limit] -= 1
    assert_denied(service, request, "experiment_limit_exceeds_authority")
    assert host.starts == 0
    authority["limits"][limit] += 1
    assert service.execute(request)["status"] == "recorded"


def test_host_memory_below_the_stated_limit_is_refused(setup):
    """EC-EXPERIMENT-1 "with explicit compute/time": a run admitted beyond the host's
    resources."""
    service, request, _, host, _, _ = setup
    host.readiness_change = {"available_memory_bytes": 2 * GIB - 1}
    assert_denied(service, request, "experiment_resources_unavailable")
    assert host.starts == 0
    host.readiness_change = {}
    assert service.execute(request)["status"] == "recorded"


@pytest.mark.parametrize("day", ["today", "tomorrow"])
def test_daily_cap_alone_today_and_tomorrow(setup, day):
    """EC-EXPERIMENT-1 "external per-experiment/daily caps": a reservation above the daily
    cap."""
    service, request, authority, host, now, proposal = setup
    authority["limits"]["daily_spend"] = {"amount": "1", "currency": "USD"}
    authority["total_spend_microusd"] = 100 * RESERVED  # Never near in either case.
    service.execute(request)
    service.execute(request | {"action": "cancel"})
    earlier = execution(service, request)["record"]
    assert earlier["execution_status"] == "canceled"  # Nothing is active,
    assert earlier["reserved_microusd"] == RESERVED  # and its reservation stays.
    another = relabeled(proposal, "another")
    service.handle(another)
    following = for_experiment(request, another)
    # The last millisecond of the first run's UTC day, or exactly one day after it.
    now[0] = DAY_MS - 1 if day == "today" else now[0] + DAY_MS
    if day == "today":
        assert_denied(service, following, "experiment_budget_exhausted")
    else:
        admitted = service.execute(following)
        assert admitted["status"] == "recorded"
        assert admitted["record"]["reserved_microusd"] == RESERVED
    assert host.starts == 0


@pytest.mark.parametrize(
    "limit",
    ["max_candidates", "max_concurrency", "max_duration_ms", "cpu_limit", "memory_limit_bytes"],
)
def test_proposal_missing_a_limit_stores_nothing(setup, tmp_path, limit):
    """EC-EXPERIMENT-1 "missing limits block execution": a proposal stored with a limit
    missing, or a count supplied for a proposal that stated none."""
    service, request, _, host, _, proposal = setup
    empty_store(setup, tmp_path)
    experiment = proposal["proposal"]["experiment"]
    value = experiment["limits"].pop(limit)
    with pytest.raises(ContractError, match="schema violation"):
        service.handle(proposal)
    assert (
        service.storage.experiment_proposal(
            request["scope"], experiment["comparison_experiment_id"]
        )
        is None
    )
    assert listed(service, proposal) == []
    assert service.execute(request)["status"] == "not_found"
    experiment["limits"][limit] = value
    assert service.handle(proposal)["status"] == "recorded"
    assert host.starts == 0


@pytest.mark.parametrize("holder", ["proposal", "authority"])
@pytest.mark.parametrize("cap", ["per_experiment_spend", "daily_spend"])
def test_admission_missing_a_cap_reserves_nothing(setup, tmp_path, cap, holder):
    """EC-EXPERIMENT-1 "missing limits block execution": a reservation made with a limit
    missing."""
    service, request, authority, host, _, proposal = setup
    empty_store(setup, tmp_path)
    limits = (
        proposal["proposal"]["experiment"]["limits"]
        if holder == "proposal"
        else authority["limits"]
    )
    limits[cap] = None
    assert service.handle(proposal)["status"] == "recorded"
    assert_denied(service, request, "experiment_raw_usd_cap_required")
    assert host.starts == 0


@pytest.mark.parametrize(
    "moment",
    ["before_the_first_request", "between_requests", "between_requests_by_elapsed_time"],
)
def test_immediate_mode_sends_nothing_after_the_deadline(development, monkeypatch, moment):
    """EC-EXPERIMENT-2 "Immediate host-accepted ... paths respect deadlines": a request after
    the deadline, by the injected clock or by elapsed time, at the check before each request."""
    service, runner, request, proposal, authority, now, observed = development
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    runner.execution_mode = "immediate"
    accepted = relabeled(proposal, proposal["proposal"]["experiment"]["context_ref"])
    accepted["proposal"]["experiment"]["execution_path"] = "harness_assisted"
    authority["allowed_execution_paths"] = ["harness_assisted"]
    service.handle(accepted)
    request = for_experiment(request, accepted)
    admitted = service.execute(request)["record"]
    started, credentials = [], []
    by_elapsed_time = moment == "between_requests_by_elapsed_time"
    elapsed = [0.0]
    if by_elapsed_time:
        monkeypatch.setattr(development_module, "monotonic", lambda: monotonic() + elapsed[0])

    def authorize(record):
        # The host keeps granting, so that only the runner's own clock check can refuse.
        started.append(record["dispatch_token"])
        return True

    def credential():
        credentials.append(now[0])
        return "synthetic-secret"

    inputs, evaluation = runner._inputs, runner.container.evaluate

    def revalidated(*args):
        value = inputs(*args)
        if moment == "before_the_first_request" and started:
            now[0] = admitted["deadline_ms"]  # `start` is entered; nothing is sent yet.
        return value

    def evaluated(*args, **kwargs):
        if moment == "between_requests":
            now[0] = admitted["deadline_ms"]  # The first candidate's request is over.
        if by_elapsed_time:
            # So is the run's whole time, while the injected clock stays where it was.
            elapsed[0] = (admitted["deadline_ms"] - now[0]) / 1000
        return evaluation(*args, **kwargs)

    runner.authorize, runner.credential = authorize, credential
    runner._inputs, runner.container.evaluate = revalidated, evaluated
    sent = 0 if moment == "before_the_first_request" else 1
    finished = service.execute(request | {"action": "advance"})
    if by_elapsed_time:
        assert now[0] < admitted["deadline_ms"] and started
    else:
        assert now[0] == admitted["deadline_ms"] and started
    assert len(observed["requests"]) == sent
    # A missing key has the same error as a late send: no key was asked for beyond these.
    assert len(credentials) == sent
    assert finished["record"]["execution_status"] == "incomplete", finished
    assert finished["record"]["receipt"]["host_status"] == "failed"
    assert finished["record"]["receipt"]["cleanup_verified"] is True
    assert runner.container.cleanups == [admitted["dispatch_token"]]
    assert service.execute(request | {"action": "advance"}) == finished
    assert len(observed["requests"]) == sent


@pytest.mark.parametrize("missing_from", ["declared_capabilities", "runtime_capabilities"])
@pytest.mark.parametrize("capability", ["restricted_container", "network_disabled"])
def test_internal_readiness_needs_container_and_no_network(setup, capability, missing_from):
    """EC-EXPERIMENT-2 "Internal code runs require restricted containers": an internal start
    without either."""
    service, request, _, host, _, proposal = setup
    experiment = proposal["proposal"]["experiment"]
    assert experiment["execution_path"] == "internal"
    complete = host.prepare(experiment, 0)[missing_from]
    host.readiness_change = {missing_from: [name for name in complete if name != capability]}
    assert len(host.readiness_change[missing_from]) == len(complete) - 1
    assert_denied(service, request, "experiment_capability_mismatch")
    assert host.starts == 0
    host.readiness_change = {}
    assert service.execute(request)["status"] == "recorded"


@pytest.mark.parametrize("fault", RUNTIME_FAULTS)
def test_prepare_refused_without_a_container_runtime(development, monkeypatch, fault):
    """EC-EXPERIMENT-2 "absent runtimes disable code experiments": a code experiment readied
    with no Linux container runtime."""
    service, runner, request, proposal, _, now, observed = development
    reason = RUNTIME_FAULTS[fault]
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    experiment = proposal["proposal"]["experiment"]
    deadline = now[0] + experiment["limits"]["max_duration_ms"]
    faults, calls, probes, others = {fault}, [], [], []

    def run(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        if "docker_missing" in faults:
            raise FileNotFoundError("docker")
        if "docker_times_out" in faults:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        engine = ENGINE | ({"OSType": "windows"} if "engine_not_linux" in faults else {})
        return SimpleNamespace(
            returncode=int("docker_fails" in faults),
            stdout=b"no json" if "docker_prints_no_json" in faults else json.dumps(engine).encode(),
        )

    def popen(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def probe(source, inputs, *args, **kwargs):
        probes.append(inputs)
        if "probe_fails" in faults:
            return dict(PROBE_REFUSALS["failed"])
        return {"status": "completed", "answers": [1]}

    platform = SimpleNamespace(platform="darwin" if fault == "not_linux" else "linux")
    monkeypatch.setattr(development_module, "sys", platform)
    monkeypatch.setattr(development_module, "subprocess", processes(run, popen))
    runner.container.evaluate = probe
    with pytest.raises(ContractError, match=f"^{reason}$"):
        runner.prepare(experiment, deadline)
    assert_denied(service, request, reason)
    assert calls == ([] if fault == "not_linux" else [DOCKER_INFO] * 2)
    assert probes == ([[[1]]] * 2 if fault == "probe_fails" else [])
    assert observed["requests"] == [] and others == []
    # With that one fault gone the same runner is ready: nothing else refused it.
    faults.clear()
    platform.platform = "linux"
    assert runner.prepare(experiment, deadline)["context_available"] is True
    assert observed["requests"] == [] and others == []


@pytest.mark.parametrize(
    ("stdout", "reason"),
    [
        pytest.param(
            b"[" * 100_000 + b"]" * 100_000,
            "development_runtime_unavailable",
            id="deeply_nested",
        ),
    ]
    + [
        pytest.param(json.dumps(engine).encode(), reason, id=name)
        for engines, reason in (
            (MALFORMED_ENGINES, "development_runtime_unavailable"),
            (INSUFFICIENT_ENGINES, "development_resources_unavailable"),
        )
        for name, engine in engines.items()
    ],
)
def test_docker_info_that_is_malformed_or_insufficient_is_refused_before_the_probe(
    development, monkeypatch, stdout, reason
):
    """Consiliency/jevdrill#200. Refuse malformed output and inadequate engines before probing."""
    service, runner, request, proposal, _, now, observed = development
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    experiment = proposal["proposal"]["experiment"]
    deadline = now[0] + experiment["limits"]["max_duration_ms"]
    calls, probes, others = [], [], []

    def run(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        return SimpleNamespace(returncode=0, stdout=stdout)

    def popen(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def probe(source, inputs, *args, **kwargs):
        probes.append(inputs)
        return {"status": "completed", "answers": [1]}

    monkeypatch.setattr(development_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(development_module, "subprocess", processes(run, popen))
    runner.container.evaluate = probe
    with pytest.raises(ContractError, match=f"^{reason}$"):
        runner.prepare(experiment, deadline)
    assert_denied(service, request, reason)
    assert calls == [DOCKER_INFO] * 2 and probes == []
    assert observed["requests"] == [] and others == []
    # With a sound engine the same admission is recorded: nothing else refused it.
    stdout = json.dumps(ENGINE).encode()
    assert service.execute(request)["status"] == "recorded"
    assert calls == [DOCKER_INFO] * 3 and probes == [[[1]]]
    assert observed["requests"] == [] and others == []


def test_a_timeout_the_container_probe_raises_keeps_the_runtime_unavailable_reason(
    development, monkeypatch
):
    """Consiliency/jevdrill#279: only a `docker info` that runs out of time has a reason of its
    own. A timeout that the container probe raises, as a removal of the check's container that
    passes its 10 seconds does, keeps `development_runtime_unavailable`."""
    service, runner, request, proposal, _, now, observed = development
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    experiment = proposal["proposal"]["experiment"]
    deadline = now[0] + experiment["limits"]["max_duration_ms"]
    faults, calls, probes, others = {"probe_times_out"}, [], [], []

    def run(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def popen(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def probe(source, inputs, *args, **kwargs):
        probes.append(inputs)
        if "probe_times_out" in faults:
            raise subprocess.TimeoutExpired(["docker", "rm", "--force", "stand-in"], 10)
        return {"status": "completed", "answers": [1]}

    monkeypatch.setattr(development_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(development_module, "subprocess", processes(run, popen))
    runner.container.evaluate = probe
    with pytest.raises(ContractError, match="^development_runtime_unavailable$"):
        runner.prepare(experiment, deadline)
    assert_denied(service, request, "development_runtime_unavailable")
    assert calls == [DOCKER_INFO] * 2 and probes == [[[1]]] * 2
    assert observed["requests"] == [] and others == []
    # With the probe's timeout gone the same runner is ready: nothing else refused it.
    faults.clear()
    assert runner.prepare(experiment, deadline)["context_available"] is True
    assert observed["requests"] == [] and others == []


@pytest.mark.parametrize("seconds", [4.5, 5.5])
@pytest.mark.parametrize("slow", ["docker_info", "container_probe"])
def test_docker_and_the_container_check_have_five_seconds_each(
    development, monkeypatch, slow, seconds
):
    """Consiliency/jevdrill#250: on a host that has not started the image yet, either step can
    take more than 2 seconds. Each has 5 of its own, and one that needs longer is refused."""
    _, runner, _, proposal, _, now, _ = development
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    experiment = proposal["proposal"]["experiment"]
    clock = [100.0]

    def run(command, **kwargs):
        assert command == DOCKER_INFO
        needed = seconds if slow == "docker_info" else 4.5  # The other step is slow too.
        clock[0] += min(needed, kwargs["timeout"])
        if needed > kwargs["timeout"]:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def probe(source, inputs, deadline, *, run_id=None, custody_fd=None):
        needed = seconds if slow == "container_probe" else 4.5
        if needed > deadline - clock[0]:
            return dict(PROBE_REFUSALS["timeout"])
        return {"status": "completed", "answers": [1]}

    monkeypatch.setattr(development_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(development_module, "subprocess", processes(run, None))
    monkeypatch.setattr(development_module, "monotonic", lambda: clock[0])
    runner.container.evaluate = probe
    deadline = now[0] + experiment["limits"]["max_duration_ms"]
    if seconds < 5:
        assert runner.prepare(experiment, deadline)["context_available"] is True
        return
    reason = {
        "docker_info": "development_runtime_check_timed_out",
        "container_probe": "development_container_check_timed_out",
    }[slow]
    with pytest.raises(ContractError, match=f"^{reason}$"):
        runner.prepare(experiment, deadline)


@pytest.mark.parametrize("refusal", PROBE_REFUSALS)
def test_the_same_admission_is_recorded_once_the_container_check_passes(
    development, monkeypatch, refusal
):
    """Consiliency/jevdrill#250: the same admission sent again after a refused container check.
    Refused while the probe fails, with nothing stored; recorded once the probe answers."""
    service, runner, request, _, _, _, observed = development
    reason = PROBE_REASONS[refusal]
    assert request["action"] == "admit"
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    faults, calls, probes, run_ids, others = {"probe_fails"}, [], [], [], []

    def run(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def popen(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def probe(source, inputs, deadline, *, run_id=None, custody_fd=None):
        probes.append(inputs)
        run_ids.append(run_id)
        if "probe_fails" in faults:
            return dict(PROBE_REFUSALS[refusal])
        return {"status": "completed", "answers": [1]}

    monkeypatch.setattr(development_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(development_module, "subprocess", processes(run, popen))
    runner.container.evaluate = probe
    # Every step goes through `service.execute`, with the same request and the same clock.
    assert_denied(service, request, reason)
    assert calls == [DOCKER_INFO] and probes == [[[1]]]
    # Sent again while the probe still fails: the same answer, and still nothing stored.
    assert_denied(service, request, reason)
    assert calls == [DOCKER_INFO] * 2 and probes == [[[1]]] * 2
    # Sent again once the probe answers: recorded, after a check of its own.
    faults.clear()
    admitted = service.execute(request)
    assert admitted["status"] == "recorded" and admitted["reasons"] == []
    assert admitted["record"]["execution_status"] == "accepted"
    assert admitted["record"]["comparison_experiment_id"] == request["comparison_experiment_id"]
    assert execution(service, request)["record"] == admitted["record"]
    assert calls == [DOCKER_INFO] * 3 and probes == [[[1]]] * 3
    assert None not in run_ids and len(set(run_ids)) == 3
    # Sent once more: the record is returned, and the check is not made again.
    assert service.execute(request) == admitted
    assert calls == [DOCKER_INFO] * 3 and probes == [[[1]]] * 3
    assert observed["requests"] == [] and others == []


def test_the_same_admission_is_recorded_once_docker_info_answers_in_time(development, monkeypatch):
    """Consiliency/jevdrill#279: the same admission sent again after a `docker info` that ran out
    of time. Refused with the reason of its own while it times out, with nothing stored; recorded
    once Docker answers."""
    service, runner, request, _, _, _, observed = development
    reason = "development_runtime_check_timed_out"
    assert request["action"] == "admit"
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    faults, calls, probes, others = {"docker_times_out"}, [], [], []

    def run(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        if "docker_times_out" in faults:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def popen(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def probe(source, inputs, deadline, *, run_id=None, custody_fd=None):
        probes.append(inputs)
        return {"status": "completed", "answers": [1]}

    monkeypatch.setattr(development_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(development_module, "subprocess", processes(run, popen))
    runner.container.evaluate = probe
    # Every step goes through `service.execute`, with the same request and the same clock.
    assert_denied(service, request, reason)
    assert calls == [DOCKER_INFO] and probes == []
    # Sent again while `docker info` still times out: the same answer, and still nothing stored.
    assert_denied(service, request, reason)
    assert calls == [DOCKER_INFO] * 2 and probes == []
    # Sent again once Docker answers: recorded, after a check of its own.
    faults.clear()
    admitted = service.execute(request)
    assert admitted["status"] == "recorded" and admitted["reasons"] == []
    assert admitted["record"]["execution_status"] == "accepted"
    assert admitted["record"]["comparison_experiment_id"] == request["comparison_experiment_id"]
    assert execution(service, request)["record"] == admitted["record"]
    assert calls == [DOCKER_INFO] * 3 and probes == [[[1]]]
    # Sent once more: the record is returned, and the check is not made again.
    assert service.execute(request) == admitted
    assert calls == [DOCKER_INFO] * 3 and probes == [[[1]]]
    assert observed["requests"] == [] and others == []


@pytest.mark.parametrize("answer", WRONG_ANSWERS)
def test_an_answer_that_was_read_and_is_wrong_keeps_the_unavailable_reason(
    development, monkeypatch, answer
):
    """Consiliency/jevdrill#250: an answer that was read and is not `[1]`, in time or late.
    Refused as unavailable, and not with the reason for a check that ran out of time."""
    service, runner, request, _, _, _, observed = development
    assert request["action"] == "admit"
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    calls, probes, others = [], [], []

    def run(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def popen(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def probe(source, inputs, deadline, *, run_id=None, custody_fd=None):
        probes.append(inputs)
        return dict(WRONG_ANSWERS[answer])

    monkeypatch.setattr(development_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(development_module, "subprocess", processes(run, popen))
    runner.container.evaluate = probe
    assert_denied(service, request, "development_container_unavailable")
    assert calls == [DOCKER_INFO] and probes == [[[1]]]
    assert observed["requests"] == [] and others == []


def test_each_probe_refusal_is_a_result_the_container_runner_returns():
    """The stand-in results above are the container runner's own: its module, read as text."""
    text = Path(container_module.__file__).read_text(encoding="utf-8")
    assert set(PROBE_REFUSALS) == {"failed", "invalid_output", "timeout", "late_answer"}
    for status in ("failed", "invalid_output", "timeout"):
        assert PROBE_REFUSALS[status] == {"status": status, "answers": None}
        assert f'return {{"status": "{status}", "answers": None}}' in text, status
    assert PROBE_REFUSALS["late_answer"]["status"] == "timeout"
    assert PROBE_REFUSALS["late_answer"]["answers"] == [1]
    assert '"completed" if monotonic() <= deadline else "timeout"' in text


@pytest.mark.parametrize("case", IMAGE_ID_REFUSALS)
def test_the_container_runner_refuses_an_image_id_that_is_not_lowercase_hex(case):
    """Only `sha256:` and 64 lowercase hex digits are taken, and nothing after them."""
    with pytest.raises(ContractError, match="^an inspected immutable container image is required$"):
        container_module.RestrictedContainerRunner(IMAGE_ID_REFUSALS[case])


def test_the_container_runner_takes_an_image_id_of_lowercase_hex():
    assert container_module.RestrictedContainerRunner(IMAGE_ID).image_id == IMAGE_ID


@pytest.mark.parametrize("case", PROBE_RUNS)
def test_the_container_runner_returns_the_answers_it_read_in_time_or_late(monkeypatch, case):
    """The runner's own `evaluate`, on a stand-in command and a stand-in clock. An answer read
    after the deadline is returned as `timeout` with the answers; a command that has not ended
    is killed and returned as `timeout` with none. These are two of the stand-ins above."""
    starts, runs, status, duration_ms = PROBE_RUNS[case]
    clock, commands, started, removed = [100.0], [], [], []

    def popen(command, **kwargs):
        started.append(command)
        clock[0] += starts
        ended = runs <= 5.0
        payload = json.dumps({"answers": [1], "inputs_unchanged": True}).encode() if ended else b""
        commands.append(StandInCommand(clock, runs, payload))
        return commands[-1]

    def run(command, **kwargs):
        removed.append(command)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(container_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(container_module, "subprocess", processes(run, popen))
    monkeypatch.setattr(container_module, "monotonic", lambda: clock[0])
    runner = container_module.RestrictedContainerRunner(IMAGE_ID)
    result = runner.evaluate("function solve(x) { return x; }", [[1]], 105.0)
    if case == "not_ended":
        assert result == PROBE_REFUSALS["timeout"]
        assert commands[0].killed == 1
    else:
        assert result == {
            "status": status,
            "answers": [1],
            "inputs_unchanged": True,
            "duration_ms": duration_ms,
            "image_id": IMAGE_ID,
        }
        assert commands[0].killed == 0
    if case == "late":
        late = PROBE_REFUSALS["late_answer"]
        assert {key: result[key] for key in late} == late
    assert len(started) == 1 and started[0][:2] == ["docker", "run"]
    assert "--pull=never" in started[0]
    assert started[0][started[0].index("--entrypoint=sh") + 1] == IMAGE_ID
    name = started[0][started[0].index("--name") + 1]
    assert removed == [["docker", "rm", "--force", name]]


@pytest.mark.parametrize("case", REMOVAL_FAILURES)
def test_the_container_runner_gives_no_result_when_its_container_is_not_removed(monkeypatch, case):
    """The runner's own `evaluate`, on the stand-ins above, with a removal that exits 1. It raises
    in place of its result, a completed one included, unless the error says no such container."""
    probe_run, error, raises = REMOVAL_FAILURES[case]
    starts, runs = PROBE_RUNS[probe_run][:2]
    clock, commands, started, removed = [100.0], [], [], []

    def popen(command, **kwargs):
        started.append(command)
        clock[0] += starts
        ended = runs <= 5.0
        payload = json.dumps({"answers": [1], "inputs_unchanged": True}).encode() if ended else b""
        commands.append(StandInCommand(clock, runs, payload))
        return commands[-1]

    def run(command, **kwargs):
        removed.append(command)
        return SimpleNamespace(returncode=1, stdout=b"", stderr=error)

    monkeypatch.setattr(container_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(container_module, "subprocess", processes(run, popen))
    monkeypatch.setattr(container_module, "monotonic", lambda: clock[0])
    runner = container_module.RestrictedContainerRunner(IMAGE_ID)
    run_id = str(uuid4())
    if raises:
        with pytest.raises(ContractError) as refusal:
            runner.evaluate("function solve(x) { return x; }", [[1]], 105.0, run_id=run_id)
        assert str(refusal.value) == CLEANUP_UNVERIFIED
        assert commands[0].killed == (1 if probe_run == "not_ended" else 0)
    else:
        result = runner.evaluate("function solve(x) { return x; }", [[1]], 105.0, run_id=run_id)
        assert result == {
            "status": "completed",
            "answers": [1],
            "inputs_unchanged": True,
            "duration_ms": 1250,
            "image_id": IMAGE_ID,
        }
        assert commands[0].killed == 0
    assert len(started) == 1 and started[0][:2] == ["docker", "run"]
    name = started[0][started[0].index("--name") + 1]
    assert name == "jevdrill-development-" + UUID(run_id).hex
    assert removed == [["docker", "rm", "--force", name]]


@pytest.mark.parametrize("case", REMOVAL_FAILURES)
def test_an_admission_refused_for_an_unremoved_container_is_checked_afresh_when_sent_again(
    development, monkeypatch, case
):
    """An admission through `service.execute`, with the real container runner on the stand-ins
    above. While the removal of the check's container exits 1 the admission is denied with the
    runner's reason and nothing is stored, unless the error says no such container. Sent again,
    it is checked with a new container, and it is recorded once a check's removal succeeds."""
    service, runner, request, _, _, _, observed = development
    probe_run, error, refused = REMOVAL_FAILURES[case]
    assert request["action"] == "admit"
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    runner.container = container_module.RestrictedContainerRunner(runner.container.image_id)
    stand_in = {"run": probe_run, "removal": (1, error)}
    clock, calls, commands, others = [100.0], [], [], []

    def info(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def forbidden(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started")

    def popen(command, **kwargs):
        calls.append(command)
        starts, runs = PROBE_RUNS[stand_in["run"]][:2]
        clock[0] += starts
        ended = runs <= 5.0
        payload = json.dumps({"answers": [1], "inputs_unchanged": True}).encode() if ended else b""
        commands.append(StandInCommand(clock, runs, payload))
        return commands[-1]

    def removal(command, **kwargs):
        calls.append(command)
        code, stderr = stand_in["removal"]
        return SimpleNamespace(returncode=code, stdout=b"", stderr=stderr)

    def checks():
        """Each check so far as `docker info`, one `docker run` and the removal of its container;
        the containers' names."""
        names = [command[command.index("--name") + 1] for command in calls[1::3]]
        expected = []
        for index, name in enumerate(names):
            assert calls[3 * index + 1][:2] == ["docker", "run"]
            assert name.startswith("jevdrill-development-")
            expected += [DOCKER_INFO, calls[3 * index + 1], ["docker", "rm", "--force", name]]
        assert calls == expected and len(commands) == len(names) == len(set(names))
        return names

    for module in (development_module, container_module):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(development_module, "subprocess", processes(info, forbidden))
    monkeypatch.setattr(container_module, "subprocess", processes(removal, popen))
    # Every step goes through `service.execute`, with the same request.
    if refused:
        assert_denied(service, request, CLEANUP_UNVERIFIED)
        assert len(checks()) == 1 and runner_rows(runner) == 0
        assert commands[0].killed == (1 if probe_run == "not_ended" else 0)
        # Sent again while a removal still exits 1: the same answer, after a check of its own.
        assert_denied(service, request, CLEANUP_UNVERIFIED)
        assert len(checks()) == 2 and runner_rows(runner) == 0
        # From here the command answers in time and its removal exits 0.
        stand_in.update(run="in_time", removal=(0, b""))
    admitted = service.execute(request)
    assert admitted["status"] == "recorded" and admitted["reasons"] == []
    assert admitted["record"]["execution_status"] == "accepted"
    assert admitted["record"]["comparison_experiment_id"] == request["comparison_experiment_id"]
    assert execution(service, request)["record"] == admitted["record"]
    names = checks()
    assert len(names) == (3 if refused else 1) and commands[-1].killed == 0
    # No command after a check's own removal names its container.
    for index, name in enumerate(names):
        assert [number for number, command in enumerate(calls) if name in command] == [
            3 * index + 1,
            3 * index + 2,
        ]
    # Sent once more: the record is returned, and no check is made.
    assert service.execute(request) == admitted
    assert checks() == names
    assert observed["requests"] == [] and others == []


@pytest.mark.parametrize("case", SECOND_CHECKS)
def test_the_container_check_made_again_before_an_admitted_run_is_started(
    development, monkeypatch, case
):
    """An `advance` of an `accepted` record through `service.execute`, with the real container
    runner on the stand-ins above. The check is made again with a new container. When it fails
    the run is not started, and the record is kept as `canceled` once the runner's cancel
    completes; no later call then makes a check. Where the store's update raises, the record
    stays `accepted` and the next `advance` checks again."""
    service, runner, request, _, _, _, observed = development
    probe_run, removal_answer, fault, reason = SECOND_CHECKS[case]
    assert request["action"] == "admit"
    assert type(runner.container) is Container and runner.base_url.startswith("http://127.0.0.1:")
    del runner._runtime  # The fixture's replacement; the product's own check runs below.
    runner.container = container_module.RestrictedContainerRunner(runner.container.image_id)
    stand_in = {"run": "in_time", "removal": (0, b"")}
    clock, calls, commands, others, faults = [100.0], [], [], [], set()
    runner_cancel, store_update = runner.cancel, service.storage.update_experiment_execution

    def info(command, **kwargs):
        calls.append(command)
        if command != DOCKER_INFO:
            pytest.fail("a process other than `docker info` was started")
        return SimpleNamespace(returncode=0, stdout=json.dumps(ENGINE).encode())

    def forbidden(*args, **kwargs):
        others.append(args)
        pytest.fail("a process other than `docker info` was started, or a run was")

    def popen(command, **kwargs):
        calls.append(command)
        starts, runs = PROBE_RUNS[stand_in["run"]][:2]
        clock[0] += starts
        ended = runs <= 5.0
        payload = json.dumps({"answers": [1], "inputs_unchanged": True}).encode() if ended else b""
        commands.append(StandInCommand(clock, runs, payload))
        return commands[-1]

    def removal(command, **kwargs):
        calls.append(command)
        code, stderr = stand_in["removal"]
        return SimpleNamespace(returncode=code, stdout=b"", stderr=stderr)

    def cancel(record):
        if "cancel" in faults:
            faults.clear()
            raise OSError("stand-in: the cancel failed")
        return runner_cancel(record)

    def update(*args):
        if "save" in faults:
            faults.clear()
            raise sqlite3.OperationalError("stand-in: database is locked")
        return store_update(*args)

    def checks():
        """Each check so far as `docker info`, one `docker run` and the removal of its container;
        the containers' names."""
        names = [command[command.index("--name") + 1] for command in calls[1::3]]
        expected = []
        for index, name in enumerate(names):
            assert calls[3 * index + 1][:2] == ["docker", "run"]
            assert name.startswith("jevdrill-development-")
            expected += [DOCKER_INFO, calls[3 * index + 1], ["docker", "rm", "--force", name]]
        assert calls == expected and len(commands) == len(names) == len(set(names))
        return names

    for module in (development_module, container_module):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(development_module, "subprocess", processes(info, forbidden))
    monkeypatch.setattr(container_module, "subprocess", processes(removal, popen))
    monkeypatch.setattr(service.storage, "update_experiment_execution", update)
    runner.cancel, runner.start, runner.run = cancel, forbidden, forbidden
    # Admitted while the check passes: the first check, and no row in the runner's file.
    admitted = service.execute(request)
    assert admitted["status"] == "recorded" and admitted["reasons"] == []
    assert admitted["record"]["execution_status"] == "accepted"
    assert len(checks()) == 1 and runner_rows(runner) == 0
    # From here the check fails, and every later step is an `advance` unless it says otherwise.
    stand_in.update(run=probe_run, removal=removal_answer)
    faults.add(fault)
    if fault == "save":
        # The store's update raises: the call fails, and the record is as it was.
        with pytest.raises(sqlite3.OperationalError):
            advance(service, request)
        assert execution(service, request)["record"] == admitted["record"]
        assert len(checks()) == 2 and runner_rows(runner) == 0
    answer = advance(service, request)
    assert answer["status"] == "denied" and answer["reasons"] == [reason]
    assert len(checks()) == (3 if fault == "save" else 2) and faults <= {None}
    assert commands[-1].killed == (1 if probe_run == "not_ended" else 0)
    if fault == "cancel":
        # The runner's cancel raised: the record waits, and the next call cancels with no check.
        assert answer["record"] == admitted["record"] | {"execution_status": "cancel_pending"}
        assert execution(service, request)["record"] == answer["record"]
        assert runner_rows(runner) == 0
        answer = advance(service, request)
        assert answer["status"] == "recorded" and answer["reasons"] == []
    canceled = answer["record"]
    receipt = canceled["receipt"]
    assert canceled == admitted["record"] | {"execution_status": "canceled", "receipt": receipt}
    assert (receipt["host_status"], receipt["cleanup_verified"]) == ("canceled", True)
    assert execution(service, request)["record"] == canceled and runner_rows(runner) == 1
    names = checks()
    # From here the command answers in time and its removal exits 0. Neither an admission nor
    # an `advance` makes a check: each returns the `canceled` record.
    stand_in.update(run="in_time", removal=(0, b""))
    again = service.execute(request)
    assert again == {"schema_version": "1", "status": "recorded", "reasons": [], "record": canceled}
    assert advance(service, request) == again
    assert execution(service, request)["record"] == canceled and runner_rows(runner) == 1
    assert checks() == names
    # No command after a check's own removal names its container.
    for index, name in enumerate(names):
        assert [number for number, command in enumerate(calls) if name in command] == [
            3 * index + 1,
            3 * index + 2,
        ]
    assert observed["requests"] == [] and others == []


def test_regression_leaves_another_task_group_active(lifecycle):  # noqa: F811 -- pytest fixture
    """EC-EXPERIMENT-3 "Regression rolls back affected scopes and suspends the version": an
    unaffected scope rolled back."""
    service, request, authority, evidence, now = lifecycle
    other = copy.deepcopy(request)
    other["policy_revision"] = other["definition"]["policy_revision"] = "two"
    other["definition"]["task_group"] = "another-group"
    for case in other["definition"]["cases"]:
        case["related_group"] += "-another"
    # Both groups and both revisions before any promotion: the authority never changes.
    authority["allowed_task_groups"] = [
        request["definition"]["task_group"],
        other["definition"]["task_group"],
    ]
    assert authority["allowed_policy_revisions"] == ["one", "two"]
    assert evaluate(lifecycle)["status"] == "recorded"
    assert action(service, request, "promote")["record"]["policy_status"] == "active"
    assert service.handle(other)["status"] == "recorded"
    now[0] += timedelta(seconds=1)
    assert action(service, other, "evaluate")["status"] == "recorded"
    assert action(service, other, "promote")["record"]["policy_status"] == "active"
    # Before any regression, the other group is ordered by its own policy.
    assert ordering(service, other)["policy_revision"] == "two"
    unaffected = action(service, other, "inspect")["record"]
    evidence.health["one"] = "critical_regression"
    assert ordering(service, request)["status"] != "ready"
    regressed = action(service, request, "inspect")["record"]
    assert regressed["policy_status"] == "suspended"
    assert regressed["reasons"] == ["policy_critical_regression"]
    assert action(service, other, "inspect")["record"] == unaffected
    assert unaffected["policy_status"] == "active"
    selected = ordering(service, other)
    assert selected["status"] == "ready" and selected["policy_revision"] == "two"


def test_policy_orders_nothing_for_another_objective(lifecycle):  # noqa: F811 -- pytest fixture
    """EC-EXPERIMENT-3 "Regression rolls back affected scopes and suspends the version": a
    policy applied across objectives. The policy is healthy and active throughout."""
    service, request, _, _, _ = lifecycle
    definition = request["definition"]
    evaluate(lifecycle)
    assert action(service, request, "promote")["record"]["policy_status"] == "active"
    before = action(service, request, "inspect")["record"]
    payload = json.loads(
        (Path(__file__).parents[1] / "contracts/fixtures/route-application.json").read_text(
            encoding="utf-8"
        )
    )[0]["payload"]
    another = payload["request"]["optimization_objective"]
    assert another["objective_id"] != definition["objective"]["objective_id"]
    assert service.ordering(
        request["scope"], definition["task_group"], another, str(uuid4()), str(uuid4())
    ) == {"status": "inactive"}
    assert action(service, request, "inspect")["record"] == before
    assert before["used_routes"] == 0
    groups = []

    def task_group(routed):
        groups.append(routed["optimization_objective"])
        return definition["task_group"]

    app = Application(service.storage, policy_task_group=task_group)
    app.policy_lifecycle = service

    def route(objective):
        value = copy.deepcopy(payload)
        value["request"].update(task_id=str(uuid4()), optimization_objective=objective)
        value["request"]["envelope"].update(
            {key: request["scope"][key] for key in ("project_id", "workspace_id")},
            harness_id=request["scope"]["producer"],
            request_id=str(uuid4()),
            idempotency_key=str(uuid4()),
        )
        with still_clock():
            result = app.route(value)
        app.storage.deadline = None
        assert result["status"] == "ready", result
        return [row["code"] for row in result["details"]["diagnostics"]]

    assert "learned_policy_ordering" not in route(another)
    assert groups == [another]  # The active policy's own group was asked about.
    assert action(service, request, "inspect")["record"] == before
    # The same route under the policy's own objective is ordered by it.
    assert "learned_policy_ordering" in route(definition["objective"])
    assert action(service, request, "inspect")["record"]["used_routes"] == 1
