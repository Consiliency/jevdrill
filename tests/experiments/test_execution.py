import copy
import functools
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.experiments import Experiments
from jevdrill.settings import resolve_settings
from jevdrill.storage import SQLiteStorage
from tests.clock import still_clock


def enabled_settings(scope):
    return resolve_settings([("product", {"experiment_enabled": True})])


@functools.cache
def ready_decision():
    """The first accepted `ready` decision of the boundary fixture. Callers copy it."""
    rows = json.loads((Path(__file__).parents[1] / "contracts/fixtures/boundary.json").read_text())
    return next(
        r["payload"]
        for r in rows
        if r["contract"] == "RoutingDecision"
        and r["accepted"]
        and r["payload"]["status"] == "ready"
    )


def seed_task(store, scope, task):
    decision = copy.deepcopy(ready_decision())
    identity = str(uuid4())
    decision["details"].update(task_id=task, routing_decision_id=identity)
    bundle = {"task_id": task, "routing_decision_id": identity, "decision": decision}
    store.commit_decision(scope, str(uuid4()), canonical_digest(bundle), bundle)


def opt_out_as_before(store, scope, task):
    """The opt-out row written directly, as a store written before Consiliency/jevdrill#204
    holds it: no proposal of the task is withdrawn. Used only by the three tests of such a store,
    `test_admission_refuses_an_opted_out_first_proposer_before_the_runner_prepares`,
    `test_opt_out_withdrawal.py::test_a_proposal_hidden_by_an_earlier_version_is_swept_at_the_next_proposal`
    and `test_opt_out_withdrawal.py::test_a_build_sweeps_a_proposal_hidden_by_an_earlier_version_and_no_other`."""
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute(
            "INSERT INTO task_learning_policy VALUES (?,?,0) "
            "ON CONFLICT(scope,task) DO UPDATE SET enabled=0",
            (store._task_scope(scope), task),
        )


class Host:
    def __init__(self):
        self.starts = 0
        self.cancels = 0
        self.receipt = None
        self.lost_ack = False
        self.cleaned = True
        self.readiness_change = {}
        self.on_start = lambda: None
        self.prepares = 0
        self.refusals = {}

    def refuse(self, method):
        if method in self.refusals:
            raise self.refusals[method]

    def prepare(self, experiment, deadline_ms):
        self.prepares += 1
        self.refuse("prepare")
        capabilities = [
            "bounded_execution",
            "durable_dispatch",
            "cancel_before_start",
            "verified_cleanup",
            "restricted_container",
            "network_disabled",
            "shadow_side_effects_disabled",
        ]
        return {
            "schema_version": "1",
            "harness_id": "fixture",
            "execution_target_id": "fixture",
            "context_hash": experiment["context_hash"],
            "context_available": True,
            "local_execution": True,
            "isolation_ref": "fixture",
            "declared_capabilities": capabilities,
            "runtime_capabilities": capabilities,
            "candidate_plan_digests": [canonical_digest(p) for p in experiment["candidate_plans"]],
            "spend_bound_verified": True,
            "upper_cost_microusd": 600_000,
            "available_cpu": 2,
            "available_memory_bytes": 2 * 1024**3,
            "max_concurrency": 1,
            "expires_at": "2099-01-01T00:00:00Z",
        } | self.readiness_change

    def start(self, experiment, record):
        self.on_start()
        self.starts += 1
        self.refuse("start")
        if self.receipt is None:
            self.receipt = {
                "schema_version": "1",
                "dispatch_token": record["dispatch_token"],
                "experiment_digest": record["experiment_digest"],
                "host_status": "running",
                "cleanup_verified": False,
                "candidates": [],
                "preferred_plan_id": None,
                "preference_reason": None,
            }
        if self.lost_ack:
            raise OSError("lost acknowledgment")
        return copy.deepcopy(self.receipt)

    def poll(self, record):
        self.refuse("poll")
        if self.receipt is None:
            return {
                "schema_version": "1",
                "dispatch_token": record["dispatch_token"],
                "experiment_digest": record["experiment_digest"],
                "host_status": "absent",
                "cleanup_verified": False,
                "candidates": [],
                "preferred_plan_id": None,
                "preference_reason": None,
            }
        return copy.deepcopy(self.receipt)

    def cancel(self, record):
        self.cancels += 1
        self.refuse("cancel")
        self.receipt = {
            "schema_version": "1",
            "dispatch_token": record["dispatch_token"],
            "experiment_digest": record["experiment_digest"],
            "host_status": "canceled",
            "cleanup_verified": self.cleaned,
            "candidates": [],
            "preferred_plan_id": None,
            "preference_reason": None,
        }
        return copy.deepcopy(self.receipt)


@pytest.fixture
def setup(tmp_path):
    rows = json.loads((Path(__file__).parents[1] / "contracts/fixtures/boundary.json").read_text())
    experiment = copy.deepcopy(
        next(
            r["payload"] for r in rows if r["contract"] == "ComparisonExperiment" and r["accepted"]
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
    scope = {
        "project_id": str(uuid4()),
        "workspace_id": str(uuid4()),
        "producer": "fixture",
        "operation": "route",
    }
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
    store = SQLiteStorage(tmp_path / "db")
    seed_task(store, scope, experiment["task_id"])
    host, now = Host(), [1_000_000]
    service = Experiments(
        store, lambda _: authority, host, lambda: now[0], settings=enabled_settings
    )
    proposal = {
        "schema_version": "1",
        "scope": scope,
        "idempotency_key": str(uuid4()),
        "action": "propose",
        "comparison_experiment_id": None,
        "proposal": {
            "experiment": experiment,
            "task_group": "fixture",
            "uncertainty_rank": 2,
            "benefit_rank": 3,
            "estimated_cost_microusd": 1,
        },
    }
    service.handle(proposal)
    request = {
        "schema_version": "1",
        "scope": scope,
        "comparison_experiment_id": experiment["comparison_experiment_id"],
        "action": "admit",
        "background": False,
    }
    return service, request, authority, host, now, proposal


def advance(service, request):
    return service.execute(request | {"action": "advance"})


def test_portable_recovery_cannot_replenish_experiment_authority(setup, tmp_path):
    from jevdrill.application import Application

    service, request, authority, host, _, proposal = setup
    service.storage = SQLiteStorage(tmp_path / "original.db")
    value = json.loads(
        (Path(__file__).parents[1] / "contracts/fixtures/route-application.json").read_text()
    )[0]["payload"]
    value["request"]["task_id"] = proposal["proposal"]["experiment"]["task_id"]
    value["request"]["envelope"].update(
        project_id=request["scope"]["project_id"],
        workspace_id=request["scope"]["workspace_id"],
        harness_id=request["scope"]["producer"],
    )
    value["settings_layers"].append(
        {"source": "request", "values": {"local_analysis_enabled": True}}
    )
    with still_clock():
        assert Application(service.storage).route(value)["status"] == "ready"
    service.storage.deadline = None
    service.handle(proposal)
    authority["total_spend_microusd"] = 600_000
    service.execute(request)
    advance(service, request)
    assert host.starts == 1
    body = service.storage.export_recovery(request["scope"])
    restored = SQLiteStorage(tmp_path / "restored.db")
    restored.import_recovery(request["scope"], body, 100)
    recovered = Experiments(
        restored, lambda _: authority, host, lambda: 1_000_000, settings=enabled_settings
    )
    recovered.handle(proposal)
    denied = recovered.execute(request)
    assert denied["reasons"] == ["experiment_recovery_authority_unreconciled"]
    assert host.starts == 1
    assert SQLiteStorage(restored.path).experiment_recovery_blocked(request["scope"])
    assert not restored.experiment_recovery_blocked(request["scope"] | {"project_id": str(uuid4())})


def test_admission_reserves_whole_run_without_dispatch_and_retries_reuse(setup):
    service, request, _, host, _, _ = setup
    admitted = service.execute(request)
    assert admitted["record"]["reserved_microusd"] == 600_000
    assert host.starts == 0
    assert service.execute(request) == admitted
    assert advance(service, request)["record"]["execution_status"] == "running"
    assert advance(service, request)["record"]["execution_status"] == "running"
    assert host.starts == 1


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"enabled": False}, "disabled"),
        ({"expires_at": "1970-01-01T00:00:00Z"}, "expired"),
        ({"task_ids": []}, "task_not_authorized"),
        ({"allowed_providers": []}, "candidate_not_authorized"),
        ({"allowed_harnesses": []}, "candidate_not_authorized"),
        ({"allowed_execution_paths": []}, "execution_path_not_authorized"),
        ({"allowed_isolation_refs": []}, "isolation_not_authorized"),
        ({"total_spend_microusd": 1}, "budget_exhausted"),
    ],
)
def test_authority_denials_never_dispatch_or_reserve(setup, change, reason):
    service, request, authority, host, _, _ = setup
    authority.update(change)
    result = service.execute(request)
    assert result["status"] == "denied" and reason in result["reasons"][0]
    assert (
        service.storage.experiment_execution(request["scope"], request["comparison_experiment_id"])
        is None
    )
    assert host.starts == 0


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"context_available": False}, "context_unavailable"),
        ({"context_hash": "changed"}, "context_unavailable"),
        ({"local_execution": False}, "local_execution_required"),
        ({"runtime_capabilities": []}, "capability_mismatch"),
        ({"declared_capabilities": []}, "capability_mismatch"),
        ({"upper_cost_microusd": 1_000_001}, "cost_exceeds_limit"),
        ({"spend_bound_verified": False}, "spend_bound_unverified"),
        ({"available_cpu": 1}, "resources_unavailable"),
        ({"max_concurrency": 0}, "resources_unavailable"),
        ({"isolation_ref": "other"}, "isolation_mismatch"),
        ({"candidate_plan_digests": ["a" * 64, "b" * 64]}, "plan_binding_mismatch"),
    ],
)
def test_current_host_readiness_required(setup, change, reason):
    service, request, _, host, _, _ = setup
    host.readiness_change = change
    result = service.execute(request)
    assert result["status"] == "denied" and reason in result["reasons"][0]
    assert host.starts == 0


def test_a_grant_that_ends_before_the_requested_end_is_refused(setup):
    """The grant is current at admission and ends before the run could."""
    service, request, authority, host, now, proposal = setup
    limit = proposal["proposal"]["experiment"]["limits"]["max_duration_ms"]
    assert (now[0], limit) == (1_000_000, 120_000)  # From 00:16:40 to 00:18:40.
    for expires_at in ("1970-01-01T00:17:40Z", "1970-01-01T00:18:39Z"):
        authority["expires_at"] = expires_at
        result = service.execute(request)
        assert result["status"] == "denied"
        assert result["reasons"] == ["experiment_authority_expired"]
        assert (
            service.storage.experiment_execution(
                request["scope"], request["comparison_experiment_id"]
            )
            is None
        )
    assert host.prepares == host.starts == 0
    authority["expires_at"] = "1970-01-01T00:18:40Z"
    assert service.execute(request)["status"] == "recorded"


def test_readiness_needs_each_host_capability(setup):
    """One capability missing from one of the two sets is enough to refuse.
    `test_internal_readiness_needs_container_and_no_network` covers the other two."""
    service, request, _, host, _, proposal = setup
    complete = host.prepare(proposal["proposal"]["experiment"], 0)["runtime_capabilities"]
    needed = [
        "bounded_execution",
        "durable_dispatch",
        "cancel_before_start",
        "verified_cleanup",
        "shadow_side_effects_disabled",
    ]
    assert set(complete) - set(needed) == {"restricted_container", "network_disabled"}
    for capability in needed:
        for missing_from in ("declared_capabilities", "runtime_capabilities"):
            host.readiness_change = {missing_from: [c for c in complete if c != capability]}
            result = service.execute(request)
            assert result["status"] == "denied", (capability, missing_from)
            assert result["reasons"] == ["experiment_capability_mismatch"]
    assert host.starts == 0
    host.readiness_change = {}
    assert service.execute(request)["status"] == "recorded"


def test_default_has_no_authority_or_runner(setup):
    service, request, authority, _, _, _ = setup
    assert Experiments(service.storage).execute(request)["reasons"] == [
        "experiment_authority_unavailable"
    ]
    assert Experiments(service.storage, lambda _: authority, settings=enabled_settings).execute(
        request
    )["reasons"] == ["experiment_runner_unavailable"]


def test_lost_ack_restart_polls_without_redispatch(setup):
    service, request, authority, host, now, _ = setup
    service.execute(request)
    host.lost_ack = True
    assert advance(service, request)["reasons"] == ["experiment_host_unavailable"]
    resumed = Experiments(
        SQLiteStorage(service.storage.path),
        lambda _: authority,
        host,
        lambda: now[0],
        settings=enabled_settings,
    )
    assert advance(resumed, request)["record"]["execution_status"] == "running"
    assert host.starts == 1


@pytest.mark.parametrize("trigger", ["deadline", "clock", "authority", "context", "cost"])
def test_recheck_before_dispatch_cancels_safely(setup, trigger):
    service, request, authority, host, now, _ = setup
    service.execute(request)
    if trigger == "deadline":
        now[0] += 120_000
    if trigger == "clock":
        now[0] -= 1
    if trigger == "authority":
        authority["enabled"] = False
    if trigger == "context":
        host.readiness_change["context_available"] = False
    if trigger == "cost":
        host.readiness_change["upper_cost_microusd"] = 700_000
    result = advance(service, request)
    assert result["status"] == "denied"
    # What changed is what is reported: missing context is not reported as anything else.
    assert result["reasons"] == [
        {
            "deadline": "experiment_deadline_or_clock_invalid",
            "clock": "experiment_deadline_or_clock_invalid",
            "authority": "experiment_disabled",
            "context": "experiment_context_unavailable",
            "cost": "experiment_cost_bound_increased",
        }[trigger]
    ]
    assert result["record"]["execution_status"] == "canceled"
    assert host.starts == 0 and host.cancels == 1


def test_cancellation_waits_for_cleanup_even_after_restart(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    advance(service, request)
    host.cleaned = False
    result = service.execute(request | {"action": "cancel"})
    assert result["record"]["execution_status"] == "cancel_pending"
    host.cleaned = True
    assert advance(service, request)["record"]["execution_status"] == "canceled"
    assert host.starts == 1


def test_deletion_during_start_cannot_restore_content_or_accept_late_result(setup):
    service, request, _, host, _, proposal = setup
    service.execute(request)
    host.on_start = lambda: service.storage.delete_task(
        request["scope"], proposal["proposal"]["experiment"]["task_id"]
    )
    result = advance(service, request)
    assert result["record"]["execution_status"] == "cancel_pending"
    job = service.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )
    assert job["experiment"] is None and job["record"]["receipt"] is None
    assert advance(service, request)["record"]["execution_status"] == "canceled"


def test_concurrent_reservations_and_dispatch_claims(setup):
    service, request, _, host, _, proposal = setup
    another = copy.deepcopy(proposal)
    another["idempotency_key"] = str(uuid4())
    another["proposal"]["experiment"]["comparison_experiment_id"] = str(uuid4())
    another["proposal"]["experiment"]["context_hash"] = "other-context"
    service.handle(another)
    other_request = request | {
        "comparison_experiment_id": another["proposal"]["experiment"]["comparison_experiment_id"]
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(service.execute, [request, other_request]))
    assert sorted(r["status"] for r in results) == ["denied", "recorded"]
    selected = request if results[0]["status"] == "recorded" else other_request
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: advance(service, selected), range(2)))
    assert host.starts == 1


def test_completed_receipt_keeps_preference_separate_and_checks_binding(setup):
    service, request, _, host, _, proposal = setup
    service.execute(request)
    advance(service, request)
    experiment = proposal["proposal"]["experiment"]
    host.receipt.update(
        host_status="completed",
        cleanup_verified=True,
        candidates=[
            {
                "execution_plan_id": p["execution_plan_id"],
                "status": "completed",
                "measurements": [],
                "acceptance_checks": {"correct": False},
                "evaluator_ref": experiment["evaluator_ref"],
                "rubric_revision": experiment["rubric_revision"],
            }
            for p in experiment["candidate_plans"]
        ],
        preferred_plan_id=experiment["candidate_plans"][0]["execution_plan_id"],
        preference_reason="host selected",
    )
    host.receipt["experiment_digest"] = "a" * 64
    assert advance(service, request)["reasons"] == ["experiment_receipt_invalid"]
    host.receipt["experiment_digest"] = canonical_digest(experiment)
    result = advance(service, request)
    assert result["record"]["execution_status"] == "completed"
    assert not result["record"]["receipt"]["candidates"][0]["acceptance_checks"]["correct"]
    assert result["record"]["reserved_microusd"] == 600_000
    # The preference is stored as the host gave it, beside the preferred plan's failed check.
    stored = service.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )["record"]
    assert stored == result["record"]
    preferred = experiment["candidate_plans"][0]["execution_plan_id"]
    assert stored["receipt"]["preferred_plan_id"] == preferred
    assert stored["receipt"]["preference_reason"] == "host selected"
    assert {
        row["execution_plan_id"]: row["acceptance_checks"]
        for row in stored["receipt"]["candidates"]
    } == {p["execution_plan_id"]: {"correct": False} for p in experiment["candidate_plans"]}


def test_spend_reservations_survive_deletion_and_daily_rollover(setup):
    service, request, authority, host, now, proposal = setup
    authority["total_spend_microusd"] = 600_000
    service.execute(request)
    service.execute(request | {"action": "cancel"})
    service.storage.delete_task(request["scope"], proposal["proposal"]["experiment"]["task_id"])
    another = copy.deepcopy(proposal)
    another["idempotency_key"] = str(uuid4())
    experiment = another["proposal"]["experiment"]
    experiment["comparison_experiment_id"] = str(uuid4())
    experiment["task_id"] = str(uuid4())
    seed_task(service.storage, request["scope"], experiment["task_id"])
    authority["task_ids"] = [experiment["task_id"]]
    authority["authorization_revision"] = "revised-owner-grant"
    now[0] += 86_400_000
    service.handle(another)
    result = service.execute(
        request | {"comparison_experiment_id": experiment["comparison_experiment_id"]}
    )
    assert result["reasons"] == ["experiment_budget_exhausted"]
    assert host.starts == 0


def test_absent_host_after_dispatch_checkpoint_is_canceled_without_retry(setup):
    """The runner never got the start: the run keeps its place until its deadline (#294)."""
    service, request, _, host, now, _ = setup
    service.execute(request)
    job = service.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )
    dispatched = copy.deepcopy(job)
    dispatched["record"]["execution_status"] = "running"
    assert service.storage.update_experiment_execution(
        request["scope"], request["comparison_experiment_id"], job, dispatched
    )
    now[0] = job["record"]["deadline_ms"] - 1
    for _ in range(2):
        waiting = advance(service, request)
        assert (waiting["status"], waiting["reasons"]) == ("recorded", [])
        assert waiting["record"]["execution_status"] == "running"
        assert waiting["record"]["receipt"]["host_status"] == "absent"
    assert host.cancels == 0
    now[0] += 1
    ended = advance(service, request)
    assert ended["reasons"] == ["experiment_deadline_or_clock_invalid"]
    assert ended["record"]["execution_status"] == "canceled"
    assert (host.starts, host.cancels) == (0, 1)


def test_queue_cancel_reaches_running_execution(setup):
    service, request, _, host, _, proposal = setup
    service.execute(request)
    advance(service, request)
    service.handle(
        proposal
        | {
            "idempotency_key": str(uuid4()),
            "action": "cancel",
            "proposal": None,
            "comparison_experiment_id": request["comparison_experiment_id"],
        }
    )
    assert advance(service, request)["record"]["execution_status"] == "canceled"
    assert host.cancels == 1


def stored_status(service, request):
    with service.storage._connect() as connection:
        return connection.execute(
            "SELECT status FROM experiment_executions WHERE identity=?",
            (request["comparison_experiment_id"],),
        ).fetchone()[0]


@pytest.mark.parametrize("prepare", ["ready", "refusing"])
def test_admission_refuses_an_opted_out_first_proposer_before_the_runner_prepares(setup, prepare):
    service, request, _, host, _, proposal = setup
    if prepare == "refusing":
        host.refusals["prepare"] = ContractError("development_worker_busy")
    task = proposal["proposal"]["experiment"]["task_id"]
    opt_out_as_before(service.storage, request["scope"], task)
    result = service.execute(request)
    assert result["status"] == "denied"
    assert result["reasons"] == ["experiment_context_deleted_or_opted_out"]
    assert (
        service.storage.experiment_execution(request["scope"], request["comparison_experiment_id"])
        is None
    )
    assert host.prepares == 0


@pytest.mark.parametrize("source", ["unchanged", "lineage_changed"])
def test_admission_still_prepares_for_a_first_proposer_that_has_not_opted_out(setup, source):
    service, request, _, host, _, proposal = setup
    if source == "lineage_changed":
        seed_task(service.storage, request["scope"], proposal["proposal"]["experiment"]["task_id"])
    result = service.execute(request)
    if source == "unchanged":
        assert result["status"] == "recorded"
    else:
        assert result["status"] == "denied"
        assert result["reasons"] == ["experiment_context_changed"]
    assert host.prepares == 1


def test_a_refusal_raised_by_start_reaches_the_host_and_cancels_the_run(setup):
    service, request, _, host, _, _ = setup
    service.execute(request)
    host.refusals["start"] = ContractError("development_worker_busy")
    result = advance(service, request)
    assert result["status"] == "denied"
    assert result["reasons"] == ["development_worker_busy"]
    assert result["record"]["execution_status"] == "canceled"
    assert stored_status(service, request) == "canceled"
    assert host.cancels == 1
    following = advance(service, request)
    assert following["record"] == result["record"]
    assert host.starts == 1 and host.cancels == 1


@pytest.mark.parametrize(
    "text",
    ["development worker busy", "Development_Worker_Busy_2", "a" * 65],
    ids=["spaces", "capitals_and_digits", "sixty_five_letters"],
)
def test_a_refusal_whose_text_is_not_a_reason_code_reads_experiment_receipt_invalid(setup, text):
    service, request, _, host, _, _ = setup
    service.execute(request)
    host.refusals["start"] = ContractError(text)
    result = advance(service, request)
    assert result["status"] == "denied"
    assert result["reasons"] == ["experiment_receipt_invalid"]
    assert text not in json.dumps(result)
    assert result["record"]["execution_status"] == "canceled"


@pytest.mark.parametrize("method", ["poll", "cancel"])
def test_a_refusal_raised_by_poll_or_cancel_reaches_the_host_and_leaves_the_record(setup, method):
    service, request, _, host, _, _ = setup
    service.execute(request)
    assert advance(service, request)["record"]["execution_status"] == "running"
    host.refusals[method] = ContractError("development_worker_busy")
    if method == "poll":
        result, status = advance(service, request), "running"
    else:
        result, status = service.execute(request | {"action": "cancel"}), "cancel_pending"
    assert result["status"] == "denied"
    assert result["reasons"] == ["development_worker_busy"]
    stored = service.storage.experiment_execution(
        request["scope"], request["comparison_experiment_id"]
    )
    assert result["record"] == stored["record"]
    assert result["record"]["execution_status"] == status
    assert stored_status(service, request) == status


@pytest.mark.parametrize(
    "failure",
    [ContractError("development_dispatch_not_found"), OSError("host unreachable")],
    ids=["contract_error", "os_error"],
)
def test_a_cancel_that_fails_after_a_refused_start_is_tried_again_on_the_next_call(setup, failure):
    service, request, _, host, _, _ = setup
    service.execute(request)
    host.refusals.update(start=ContractError("development_worker_busy"), cancel=failure)
    first = advance(service, request)
    assert first["status"] == "denied"
    assert first["reasons"] == ["development_worker_busy"]
    assert first["record"]["execution_status"] == "cancel_pending"
    del host.refusals["cancel"]
    assert advance(service, request)["record"]["execution_status"] == "canceled"
    assert host.starts == 1


@pytest.mark.parametrize("admit_after", ["first_read", "cancel_write"])
def test_a_cancel_that_finds_no_run_leaves_a_concurrent_admission_alone(
    setup, monkeypatch, admit_after
):
    service, request, _, host, _, _ = setup
    other = Experiments(
        SQLiteStorage(service.storage.path),
        service.authority,
        host,
        service.clock,
        service.settings,
    )
    read = service.storage.experiment_execution
    write = service.storage.cancel_experiment_execution
    calls = []

    def admit():
        assert other.execute(request)["record"]["execution_status"] == "accepted"

    def reading(scope, identity):
        found = read(scope, identity)
        calls.append("read")
        if admit_after == "first_read" and len(calls) == 1:
            admit()
        return found

    def writing(scope, identity):
        write(scope, identity)
        calls.append("write")
        if admit_after == "cancel_write":
            admit()

    monkeypatch.setattr(service.storage, "experiment_execution", reading)
    monkeypatch.setattr(service.storage, "cancel_experiment_execution", writing)
    canceled = service.execute(request | {"action": "cancel"})
    if admit_after == "cancel_write" and "write" not in calls:
        admit()  # With no cancel write, the other caller goes next.

    assert (host.starts, host.cancels) == (0, 0)
    assert calls == ["read"]
    assert canceled == {"schema_version": "1", "status": "not_found", "reasons": [], "record": None}
    assert stored_status(service, request) == "accepted"
