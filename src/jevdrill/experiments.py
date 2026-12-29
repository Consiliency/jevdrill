"""Durable comparison proposals, deterministic priority and explicit cancellation."""

import copy
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from time import time
from typing import Any, Protocol
from uuid import uuid4

from .contracts import ContractError, canonical_digest, parse_contract
from .storage import NIL_EXPERIMENT_DIGEST, NIL_TASK_ID, SQLiteStorage


class ExperimentRunner(Protocol):
    """Trusted host adapter. Methods are bounded; start is never automatically retried.

    The host enforces the persisted deadline and limits, and cancellation creates
    a durable tombstone even if it arrives before start. Poll cannot start work, and is
    asked once more before the cancel when the run is paused or its deadline has passed.
    Readiness checks the actual context, plans, isolation and whole-run cost bound.
    """

    def prepare(self, experiment: Mapping[str, Any], deadline_ms: int) -> Mapping[str, Any]: ...
    def start(
        self, experiment: Mapping[str, Any], record: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...
    def poll(self, record: Mapping[str, Any]) -> Mapping[str, Any]: ...
    def cancel(self, record: Mapping[str, Any]) -> Mapping[str, Any]: ...


ExperimentAuthority = Callable[[Mapping[str, str]], Mapping[str, Any] | None]
ExperimentSettings = Callable[[Mapping[str, str]], Mapping[str, Any]]
_TERMINAL = {"completed", "incomplete", "canceled"}
# A runner's refusal reaches the host only as a reason code: an adapter's text may hold a secret.
_REASON_CODE = re.compile(r"[a-z_]{1,64}")
# `prepare` may also give a fixed text of JEV Drill's own: the container check's and the validator's.
_READINESS_REASON = re.compile(
    _REASON_CODE.pattern
    + r"|container cleanup unverified; stop experiments"
    + r"|container output collection did not stop"
    + r"|experiment deadline expired"
    + r"|ExperimentReadiness: schema violation \([A-Za-z]{1,32}\)"
    + r"|integer exceeds portable exact range"
    + r"|invalid Unicode scalar"
)
_HOST_CAPABILITIES = {
    "bounded_execution",
    "durable_dispatch",
    "cancel_before_start",
    "verified_cleanup",
    "shadow_side_effects_disabled",
}


def _expires(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def _in_time(record: Mapping[str, Any], now: int) -> bool:
    return bool(record["observed_at_ms"] <= now < record["deadline_ms"])


def _money(value: Mapping[str, str] | None) -> int:
    if value is None or value["currency"] != "USD":
        raise ContractError("experiment_raw_usd_cap_required")
    # Rounding down a spending cap cannot grant an extra microdollar.
    return int(Decimal(value["amount"]) * 1_000_000)


class Experiments:
    def __init__(
        self,
        storage: SQLiteStorage,
        authority: ExperimentAuthority | None = None,
        runner: ExperimentRunner | None = None,
        clock: Callable[[], int] | None = None,
        settings: ExperimentSettings | None = None,
    ) -> None:
        self.storage = storage
        self.authority = authority
        self.runner = runner
        self.clock = clock or (lambda: int(time() * 1000))
        self.settings = settings

    def _authorization(
        self,
        scope: Mapping[str, str],
        experiment: Mapping[str, Any],
        background: bool,
        deadline: int,
        check_switch: bool = True,
    ) -> dict[str, Any]:
        source = self.authority(scope) if self.authority else None
        if source is None:
            raise ContractError("experiment_authority_unavailable")
        authority = parse_contract("ExperimentAuthorization", source).payload()
        if check_switch and (
            self.settings is None
            or not parse_contract("Settings", self.settings(scope)).payload()["experiment_enabled"]
        ):
            raise ContractError("experiment_settings_disabled")
        if not authority["enabled"]:
            raise ContractError("experiment_disabled")
        if any(authority["scope"][key] != scope[key] for key in scope):
            raise ContractError("experiment_authority_scope_mismatch")
        if _expires(authority["expires_at"]) < deadline:
            raise ContractError("experiment_authority_expired")
        if experiment["task_id"] not in authority["task_ids"]:
            raise ContractError("experiment_task_not_authorized")
        if background and not authority["background_allowed"]:
            raise ContractError("experiment_background_not_authorized")
        if experiment["execution_path"] not in authority["allowed_execution_paths"]:
            raise ContractError("experiment_execution_path_not_authorized")
        if experiment["isolation_ref"] not in authority["allowed_isolation_refs"]:
            raise ContractError("experiment_isolation_not_authorized")
        for plan in experiment["candidate_plans"]:
            if (
                plan["provider"] not in authority["allowed_providers"]
                or plan["harness_id"] not in authority["allowed_harnesses"]
            ):
                raise ContractError("experiment_candidate_not_authorized")
            if not plan["resolved_model_revision"]:
                raise ContractError("experiment_model_revision_required")
        for key in (
            "max_candidates",
            "max_concurrency",
            "max_duration_ms",
            "cpu_limit",
            "memory_limit_bytes",
        ):
            if experiment["limits"][key] > authority["limits"][key]:
                raise ContractError("experiment_limit_exceeds_authority")
        return dict(authority)

    @staticmethod
    def _ask(step: Callable[..., Mapping[str, Any]], *arguments: Any) -> Mapping[str, Any]:
        """Ask the runner. A failure of a store of its own is a host that did not answer (#218)."""
        try:
            return step(*arguments)
        except sqlite3.Error as error:
            raise OSError("the runner's store failed") from error

    def _readiness(
        self,
        experiment: Mapping[str, Any],
        authority: Mapping[str, Any],
        deadline: int,
    ) -> dict[str, Any]:
        if self.runner is None:
            raise ContractError("experiment_runner_unavailable")
        try:
            answer = self._ask(self.runner.prepare, copy.deepcopy(experiment), deadline)
        except ContractError as error:
            if _READINESS_REASON.fullmatch(str(error)):
                raise
            raise ContractError("experiment_runner_text_refused") from None
        ready = parse_contract("ExperimentReadiness", answer).payload()
        if _expires(ready["expires_at"]) < deadline:
            raise ContractError("experiment_readiness_expired")
        if not ready["context_available"] or ready["context_hash"] != experiment["context_hash"]:
            raise ContractError("experiment_context_unavailable")
        if authority["local_only"] and not ready["local_execution"]:
            raise ContractError("experiment_local_execution_required")
        if ready["isolation_ref"] != experiment["isolation_ref"]:
            raise ContractError("experiment_isolation_mismatch")
        plans = experiment["candidate_plans"]
        if ready["candidate_plan_digests"] != [canonical_digest(p) for p in plans] or any(
            p["harness_id"] != ready["harness_id"]
            or p["execution_target_id"] != ready["execution_target_id"]
            for p in plans
        ):
            raise ContractError("experiment_plan_binding_mismatch")
        required = set(_HOST_CAPABILITIES)
        if experiment["execution_path"] == "internal":
            required.update({"restricted_container", "network_disabled"})
        for plan in plans:
            required.update(plan["required_capabilities"])
        if not required <= set(ready["declared_capabilities"]) & set(ready["runtime_capabilities"]):
            raise ContractError("experiment_capability_mismatch")
        limits = experiment["limits"]
        if (
            ready["available_cpu"] < limits["cpu_limit"]
            or ready["available_memory_bytes"] < limits["memory_limit_bytes"]
            or ready["max_concurrency"] < 1
        ):
            raise ContractError("experiment_resources_unavailable")
        if not ready["spend_bound_verified"]:
            raise ContractError("experiment_spend_bound_unverified")
        if ready["upper_cost_microusd"] > min(
            _money(limits["per_experiment_spend"]),
            _money(authority["limits"]["per_experiment_spend"]),
        ):
            raise ContractError("experiment_cost_exceeds_limit")
        return dict(ready)

    @staticmethod
    def _result(job: Mapping[str, Any] | None, *reasons: str) -> dict[str, Any]:
        return dict(
            parse_contract(
                "ExperimentExecutionResult",
                {
                    "schema_version": "1",
                    "status": "denied" if reasons else "recorded" if job else "not_found",
                    "reasons": list(reasons),
                    "record": job["record"] if job else None,
                },
            ).payload()
        )

    def execute(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        request = parse_contract("ExperimentExecutionRequest", payload).payload()
        scope, identity = request["scope"], request["comparison_experiment_id"]
        job = self.storage.experiment_execution(scope, identity)
        if request["action"] == "inspect":
            return self._result(job)
        if request["action"] == "cancel":
            if job is None:
                # Never read again: a run admitted since then is not this call's to advance (#300).
                return self._result(None)
            self.storage.cancel_experiment_execution(scope, identity)
            job = self.storage.experiment_execution(scope, identity)
        if job:
            if request["action"] == "admit" or job["record"]["execution_status"] in _TERMINAL:
                return self._result(job)
            if request["action"] == "advance" and self.authority is None and self.runner is None:
                # Neither to check the run with nor to ask: it is left to a process that has them.
                return self._result(job, "experiment_runner_unavailable")
            return self._advance(scope, identity, job)
        if request["action"] != "admit":
            return self._result(None)
        experiment = self.storage.experiment_proposal(scope, identity)
        if experiment is None:
            return self._result(None)
        try:
            if experiment["experiment_state"] != "proposed":
                raise ContractError("experiment_not_proposed")
            if self.storage.experiment_recovery_blocked(scope):
                raise ContractError("experiment_recovery_authority_unreconciled")
            now = self.clock()
            deadline = now + experiment["limits"]["max_duration_ms"]
            authority = self._authorization(scope, experiment, request["background"], deadline)
            if not self.storage.experiment_source_available(scope, experiment["task_id"]):
                raise ContractError("experiment_context_deleted_or_opted_out")
            ready = self._readiness(experiment, authority, deadline)
            record = {
                "comparison_experiment_id": identity,
                "task_id": experiment["task_id"],
                "experiment_digest": canonical_digest(experiment),
                "authorization_revision": authority["authorization_revision"],
                "authorization_digest": canonical_digest(authority),
                "dispatch_token": str(uuid4()),
                "harness_id": ready["harness_id"],
                "reserved_microusd": ready["upper_cost_microusd"],
                "admitted_at_ms": now,
                "observed_at_ms": now,
                "deadline_ms": deadline,
                "execution_status": "accepted",
                "receipt": None,
            }
            job = {
                "record": record,
                "experiment": experiment,
                "background": request["background"],
                "receipts": [],
            }
            self._result(job)  # Check the persisted public record before reserving.
            job = self.storage.admit_experiment(
                scope,
                job,
                min(
                    _money(authority["limits"]["daily_spend"]),
                    _money(experiment["limits"]["daily_spend"]),
                ),
                authority["total_spend_microusd"],
                min(experiment["limits"]["max_concurrency"], ready["max_concurrency"]),
            )
            return self._result(job)
        except ContractError as error:
            return self._result(None, str(error))
        except OSError:
            return self._result(None, "experiment_host_unavailable")

    def authorize_dispatch(self, scope: Mapping[str, str], record: Mapping[str, Any]) -> bool:
        """Recheck persisted authority for a queued worker and each subsequent call."""
        job = self.storage.experiment_execution(scope, record["comparison_experiment_id"])
        if job is None or job["experiment"] is None:
            return False
        current = job["record"]
        if (
            current["execution_status"] != "running"
            or any(
                current[key] != record[key]
                for key in (
                    "dispatch_token",
                    "experiment_digest",
                    "authorization_digest",
                    "deadline_ms",
                    "reserved_microusd",
                    "task_id",
                    "harness_id",
                )
            )
            or not _in_time(current, self.clock())
            or self.storage.is_deleted(scope, current["task_id"])
            or not self.storage.experiment_context_current(
                scope, current["comparison_experiment_id"]
            )
        ):
            return False
        try:
            authority = self._authorization(
                scope, job["experiment"], job["background"], current["deadline_ms"]
            )
            # The lookup takes time, so the clock is read again (#48).
            return canonical_digest(authority) == current["authorization_digest"] and _in_time(
                current, self.clock()
            )
        except ContractError, OSError:
            return False

    def finish_deleted_cancels(self, scope: Mapping[str, str]) -> None:
        """Advance each run of the scope that a deletion left `cancel_pending` (#227).

        Called only once the deletion or the import is committed; the answers are not read.
        """
        if self.runner is None:
            return
        try:
            scope = dict(scope)
            for identity in self.storage.deleted_experiments_waiting(scope):
                self.execute(
                    {
                        "schema_version": "1",
                        "scope": dict(scope),
                        "comparison_experiment_id": identity,
                        "action": "advance",
                        "background": False,
                    }
                )
        except Exception:  # noqa: BLE001
            # The deletion is committed. A runner or a store that fails here leaves the run
            # cancel_pending for the next call, and never fails the deletion (#227).
            return

    def _advance(
        self, scope: Mapping[str, str], identity: str, job: dict[str, Any]
    ) -> dict[str, Any]:
        record, experiment = job["record"], job["experiment"]
        reasons: list[str] = []
        following = copy.deepcopy(job)
        starting, polling, collecting, concurrency = False, False, False, 0
        now = self.clock()
        if record["execution_status"] != "cancel_pending":
            try:
                if not _in_time(record, now):
                    raise ContractError("experiment_deadline_or_clock_invalid")
                if experiment is None or self.storage.is_deleted(scope, record["task_id"]):
                    raise ContractError("experiment_context_deleted")
                if not self.storage.experiment_context_current(scope, identity):
                    raise ContractError("experiment_context_changed")
                authority = self._authorization(
                    scope, experiment, job["background"], record["deadline_ms"]
                )
                if canonical_digest(authority) != record["authorization_digest"]:
                    raise ContractError("experiment_authority_changed")
                if record["execution_status"] == "accepted":
                    ready = self._readiness(experiment, authority, record["deadline_ms"])
                    if ready["upper_cost_microusd"] > record["reserved_microusd"]:
                        raise ContractError("experiment_cost_bound_increased")
                    # The lookups take time, so the clock is read again before a start (#48). Not
                    # before a poll: a call begun in time may still find the run finished.
                    now = self.clock()
                    if not _in_time(record, now):
                        raise ContractError("experiment_deadline_or_clock_invalid")
                    following["record"]["execution_status"] = "running"
                    starting, concurrency = True, ready["max_concurrency"]
            except (ContractError, OSError) as error:
                reasons.append(
                    str(error)
                    if isinstance(error, ContractError)
                    else "experiment_host_unavailable"
                )
                following["record"]["execution_status"] = "cancel_pending"
                # Only a pause, which is the setting turned off, and a passed deadline. A clock
                # that went back has the deadline's reason and does not show that it passed.
                collecting = record["execution_status"] == "running" and (
                    reasons == ["experiment_settings_disabled"]
                    or now >= max(record["deadline_ms"], record["observed_at_ms"])
                )
        following["record"]["observed_at_ms"] = max(now, record["observed_at_ms"])
        written = False
        if starting:
            try:
                written = self.storage.start_experiment_execution(
                    scope, identity, job, following, concurrency
                )
            except ContractError as error:
                starting = False
                reasons.append(str(error))
                following["record"]["execution_status"] = "cancel_pending"
        if not starting:
            written = self.storage.update_experiment_execution(scope, identity, job, following)
        if not written:
            return self._result(
                self.storage.experiment_execution(scope, identity), "experiment_concurrent_update"
            )
        if self.runner is None:
            return self._result(following, "experiment_runner_unavailable")
        if collecting:
            collected = self._collect(scope, identity, following, record, reasons)
            if collected is not None:
                return collected
        try:
            if following["record"]["execution_status"] == "cancel_pending":
                receipt = self._ask(self.runner.cancel, copy.deepcopy(record))
            elif starting:
                assert experiment is not None
                receipt = self._ask(
                    self.runner.start, copy.deepcopy(experiment), copy.deepcopy(record)
                )
            else:
                polling = True
                receipt = self._ask(self.runner.poll, copy.deepcopy(record))
        except ContractError as error:
            reason = (
                str(error) if _REASON_CODE.fullmatch(str(error)) else "experiment_receipt_invalid"
            )
            if not starting:
                return self._result(self.storage.experiment_execution(scope, identity), reason)
            # Nothing else runs a refused start, and start is never retried: cancel it now.
            # Another call may have changed the record meanwhile, so no earlier read is compared.
            self.storage.cancel_experiment_execution(scope, identity)
            canceling = self.storage.experiment_execution(scope, identity)
            if canceling is None or canceling["record"]["execution_status"] != "cancel_pending":
                return self._result(canceling, "experiment_concurrent_update")
            try:
                receipt = self._ask(self.runner.cancel, copy.deepcopy(record))
                return self._receipt(scope, identity, canceling, receipt, [reason])
            except ContractError, OSError:
                # Left cancel_pending: the next call cancels again.
                return self._result(self.storage.experiment_execution(scope, identity), reason)
        except OSError:
            # Dispatch may already have happened. A restart must poll, never retry start.
            return self._result(
                self.storage.experiment_execution(scope, identity), "experiment_host_unavailable"
            )
        try:
            return self._receipt(scope, identity, following, receipt, reasons, polling)
        except ContractError:
            return self._result(
                self.storage.experiment_execution(scope, identity), "experiment_receipt_invalid"
            )
        except OSError:
            # Dispatch may already have happened. A restart must poll, never retry start.
            return self._result(
                self.storage.experiment_execution(scope, identity), "experiment_host_unavailable"
            )

    def _collect(
        self,
        scope: Mapping[str, str],
        identity: str,
        job: dict[str, Any],
        asked: Mapping[str, Any],
        reasons: list[str],
    ) -> dict[str, Any] | None:
        """Ask once for the receipt of a run that finished before its pause or its deadline.

        `job` is stored as `cancel_pending` before this, so no later call collects, and a call
        that ends in here leaves the run to be canceled. None: the caller cancels it now.
        """
        experiment, record = job["experiment"], job["record"]
        try:
            # The pause or the deadline was found first and may hide any of these.
            if (
                self.runner is None
                or experiment is None
                or self.storage.is_deleted(scope, record["task_id"])
                or not self.storage.experiment_context_current(scope, identity)
            ):
                return None
            authority = self._authorization(
                scope, experiment, job["background"], record["deadline_ms"], check_switch=False
            )
            if canonical_digest(authority) != record["authorization_digest"]:
                return None
            answer = self._ask(self.runner.poll, copy.deepcopy(asked))
            receipt = parse_contract("ExperimentHostReceipt", answer).payload()
        except Exception:  # noqa: BLE001
            # Whatever fails in the lookups or the poll, the run must still be canceled.
            return None
        if not receipt["cleanup_verified"]:
            return None
        try:
            return self._receipt(scope, identity, job, receipt, reasons, collecting=True)
        except ContractError, OSError:
            return None

    def _receipt(
        self,
        scope: Mapping[str, str],
        identity: str,
        job: dict[str, Any],
        payload: Mapping[str, Any],
        reasons: list[str],
        polling: bool = False,
        collecting: bool = False,
    ) -> dict[str, Any]:
        receipt = parse_contract("ExperimentHostReceipt", payload).payload()
        record, experiment = job["record"], job["experiment"]
        if any(receipt[key] != record[key] for key in ("dispatch_token", "experiment_digest")):
            raise ContractError("receipt binding mismatch")
        if receipt["host_status"] in {"absent", "running"} and (
            receipt["cleanup_verified"]
            or receipt["candidates"]
            or receipt["preferred_plan_id"] is not None
        ):
            raise ContractError("nonterminal receipt contains final results")
        if (receipt["preferred_plan_id"] is None) != (receipt["preference_reason"] is None):
            raise ContractError("incomplete host preference")
        if experiment is not None:
            known = {p["execution_plan_id"] for p in experiment["candidate_plans"]}
            seen = [r["execution_plan_id"] for r in receipt["candidates"]]
            if (
                len(seen) != len(set(seen))
                or not set(seen) <= known
                or (
                    receipt["preferred_plan_id"] is not None
                    and receipt["preferred_plan_id"] not in known
                )
            ):
                raise ContractError("unknown or duplicate candidate")
            for result in receipt["candidates"]:
                if any(
                    result[key] != experiment[key] for key in ("evaluator_ref", "rubric_revision")
                ):
                    raise ContractError("evaluator binding mismatch")
            if receipt["host_status"] == "completed" and (
                set(seen) != known or any(r["status"] != "completed" for r in receipt["candidates"])
            ):
                raise ContractError("incomplete candidate coverage")
        # `running` is written before the start is asked, so a poll can overtake the start. Until
        # the runner has shown the run once, `absent` leaves it to its deadline (#294).
        awaited = polling and all(r["host_status"] == "absent" for r in [*job["receipts"], receipt])
        following = copy.deepcopy(job)
        # Deleted tasks retain only cancellation/budget metadata, never late outcomes.
        following["record"]["receipt"] = receipt if experiment is not None else None
        if experiment is not None and receipt not in following["receipts"]:
            following["receipts"].append(receipt)
        if receipt["cleanup_verified"]:
            following["record"]["execution_status"] = (
                "canceled"
                if record["execution_status"] == "cancel_pending" and not collecting
                else "completed"
                if receipt["host_status"] == "completed"
                else "incomplete"
            )
        elif receipt["host_status"] != "running" and not awaited:
            following["record"]["execution_status"] = "cancel_pending"
        if experiment is None and following["record"]["execution_status"] == "canceled":
            # A deletion removed the comparison and the cancel is done: nothing is bound to these
            # any more (#212).
            following["record"].update(task_id=NIL_TASK_ID, experiment_digest=NIL_EXPERIMENT_DIGEST)
        if collecting:
            if not self.storage.collect_experiment_execution(scope, identity, job, following):
                raise ContractError("experiment_concurrent_update")
        elif not self.storage.update_experiment_execution(scope, identity, job, following):
            return self._result(
                self.storage.experiment_execution(scope, identity), "experiment_concurrent_update"
            )
        return self._result(following, *reasons)

    def handle(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        request = self._checked(payload)
        return self._ranked(self.storage.experiment_queue(request, canonical_digest(request)))

    @staticmethod
    def _checked(payload: Mapping[str, Any]) -> dict[str, Any]:
        request = parse_contract("ExperimentRequest", payload).payload()
        action, proposal = request["action"], request["proposal"]
        identity = request["comparison_experiment_id"]
        if action == "propose":
            if proposal is None or identity is not None:
                raise ContractError("proposal required without a selected experiment")
            experiment = proposal["experiment"]
            if experiment["experiment_state"] != "proposed":
                raise ContractError("new experiment must be proposed")
            if experiment["authorization_revision"] is not None or experiment["host_accepted"]:
                raise ContractError("a proposal cannot declare execution authority")
            if any(
                type(proposal[rank]) is not int for rank in ("uncertainty_rank", "benefit_rank")
            ) or type(proposal["estimated_cost_microusd"]) not in (int, type(None)):
                raise ContractError("experiment rank and cost must be integers")
        elif proposal is not None or (action == "cancel") != (identity is not None):
            raise ContractError("invalid experiment action fields")
        return dict(request)

    @staticmethod
    def _ranked(result: dict[str, Any]) -> dict[str, Any]:
        ranked = []
        for row in result["experiments"]:
            proposal = row["proposal"]
            for field in ("uncertainty_rank", "benefit_rank", "estimated_cost_microusd"):
                if type(proposal[field]) is float and proposal[field].is_integer():
                    proposal[field] = int(proposal[field])
            cost = proposal["estimated_cost_microusd"]
            score = Fraction(
                row["occurrence_count"] * proposal["uncertainty_rank"] * proposal["benefit_rank"],
                1 + cost if cost is not None else 1,
            )
            row["priority_revision"] = "recurrence-benefit-cost-v1"
            row["priority_score"] = str(score)
            ranked.append(
                (cost is None, -score, proposal["experiment"]["comparison_experiment_id"], row)
            )
        result["experiments"] = [row for _, _, _, row in sorted(ranked)]
        result["schema_version"] = "1"
        result["execution_authorized"] = False
        return dict(parse_contract("ExperimentResult", result).payload())

    def propose_from_evidence(
        self,
        payload: Mapping[str, Any],
        resolve_settings: Callable[[Sequence[tuple[str, Mapping[str, Any]]]], Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Propose the caller's comparison for one group of the latest saved evidence, once for
        each local task the group names. The evidence decides whether it may be built, for which
        tasks, and so the count; the plans, limits, isolation, evaluator, context, both ranks,
        the cost and the proposing task are the caller's. Python only: no command reaches it."""
        if not isinstance(payload, Mapping):
            raise ContractError("evidence_proposal_input_required")
        scope, layers, group_id, proposal = (
            payload.get(key) for key in ("scope", "settings_layers", "group_id", "proposal")
        )
        experiment = proposal.get("experiment") if isinstance(proposal, Mapping) else None
        if (
            not scope
            or not group_id
            or not isinstance(layers, list)
            or not layers
            or any(
                not isinstance(layer, Mapping) or not isinstance(layer.get("values"), Mapping)
                for layer in layers
            )
            or not isinstance(proposal, Mapping)
            or not isinstance(experiment, Mapping)
            or any(
                not experiment.get(field)
                for field in (
                    "task_id",
                    "candidate_plans",
                    "limits",
                    "isolation_ref",
                    "evaluator_ref",
                    "rubric_revision",
                    "context_ref",
                    "context_hash",
                )
            )
            or any(
                type(proposal.get(rank)) is not int for rank in ("uncertainty_rank", "benefit_rank")
            )
            or type(proposal.get("estimated_cost_microusd")) not in (int, type(None))
        ):
            raise ContractError("evidence_proposal_input_required")
        template = self._checked(self._evidence_request(scope, proposal, experiment["task_id"]))
        settings = resolve_settings([(layer.get("source"), layer["values"]) for layer in layers])
        if not settings["local_analysis_enabled"] or settings["excluded_paths"]:
            raise ContractError("evidence_proposal_local_analysis_disabled")
        if not settings["experiment_enabled"]:
            raise ContractError("experiment_settings_disabled")
        checked = template["proposal"]

        def requests(group: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], str]]:
            sources = group["sources"]
            if any(s["origin"] != "local" or not s["task_id"] for s in sources):
                raise ContractError("evidence_proposal_local_sources_required")
            conditions, stated = group["conditions"], checked["experiment"]
            if (
                conditions.get("task_group") != checked["task_group"]
                or conditions.get("evaluator_ref") != stated["evaluator_ref"]
                or conditions.get("rubric_revision") != stated["rubric_revision"]
            ):
                raise ContractError("evidence_proposal_conditions_differ")
            first, contributors = stated["task_id"], {s["task_id"] for s in sources}
            if first not in contributors:
                raise ContractError("evidence_proposal_task_not_contributor")
            built: list[tuple[Mapping[str, Any], str]] = []
            for task in [first, *sorted(contributors - {first})]:
                request = self._checked(self._evidence_request(template["scope"], checked, task))
                built.append((request, canonical_digest(request)))
            return built

        results = self.storage.propose_from_evidence(template["scope"], group_id, requests)
        return self._ranked(results[-1] | {"status": results[0]["status"]})

    @staticmethod
    def _evidence_request(
        scope: Mapping[str, Any], proposal: Mapping[str, Any], task: str
    ) -> dict[str, Any]:
        """One contributor's request: equal but for its identity, key, task and guidance task."""
        proposal = copy.deepcopy(dict(proposal))
        experiment = proposal["experiment"]
        experiment.update(task_id=task, comparison_experiment_id=str(uuid4()))
        for plan in experiment.get("candidate_plans") or []:
            for field in ("optional_guidance", "required_guidance"):
                for row in plan.get(field) or []:
                    row["task_id"] = task
        return {
            "schema_version": "1",
            "scope": scope,
            "idempotency_key": str(uuid4()),
            "action": "propose",
            "proposal": proposal,
            "comparison_experiment_id": None,
        }
