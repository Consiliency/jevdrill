"""Run and check a study of Jev's choices alone: discovery and routing, and no model answer.

It accepts one approval: the file named by APPROVAL, exactly as this checkout's commit holds it.
Without that file it runs nothing: it refuses before it reads a credential, makes a directory or
sends a request. It needs no OpenAI credential and no container.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from time import monotonic
from uuid import NAMESPACE_URL, uuid5

import verify_discovery_calibration as shared
import verify_study_approval as approvals

from jevdrill.application import Application
from jevdrill.contracts import ContractError, canonical_digest, parse_contract
from jevdrill.integrations.development import (
    DevelopmentJudge,
    judgment_reservation,
    judgment_revision,
)
from jevdrill.integrations.jev import (
    development_discovery_request_shape,
    development_task_request_shape,
)
from jevdrill.storage import SQLiteStorage

ROOT = shared.ROOT
ENDPOINT = "https://api.typesafe.ai/v1"
SOURCE_PATTERNS = (
    *shared.SOURCE_PATTERNS,
    "scripts/verify_jev_study.py",
    "scripts/verify_study_approval.py",
    "uv.lock",
)
# The owner's approval. It holds the digest of the files above, so it cannot be one of them.
APPROVAL = "evidence/EXPERIMENT/jev-study-approval.json"
NOT_COMMITTED = "the approval file is not the one that this checkout's commit holds"
UNREADABLE_APPROVAL = "the approval file cannot be read: " + APPROVAL
UNUSABLE_KEY = (
    "the study's Jev key has a blank, a line break or another character that is not printable ASCII"
)
NO_APPROVAL = "no approval of a Jev-only study is accepted by this tree"
UNSIGNED = "the owner has not signed this record: study.json.sig is missing"
NOT_REACHED = "not reached: the study stopped"
OUT_OF_TIME = "the product's own time limit was reached"
# What a route that ran out of time can also say.
LATE_ROUTES = {
    "invalid inventory target or deadline",
    "candidate preparation deadline expired",
}
# What the product says of a route whose judgment failed for any reason. Too little time left for
# a call is one of them, and only the study's judge knows it.
NO_JUDGMENT = "judgment failed without verified fallback"
# Jev is told how long a model's description holds. The approval's end is no property of a model,
# and a record must stay checkable after it.
DESCRIPTIONS_HOLD_UNTIL = "2099-01-01T00:00:00Z"
COMPARED = ("fixed_default", "cheapest_feasible", "no_guidance", "simple_retrieval")
ARTIFACTS = {"exposure", "judgments", "decisions"}
# A call that is cut off has an unknown cost and ends the study: none starts with less time left.
LEAST_CALL_MS = 1000
# The product gives a discovery 5 seconds. One that runs out of them is started again, and the
# answers it already has are given again without a call. Five was chosen from what was measured on
# 2026-12-29 before the direct questions, with src/ as at 10edb2203: a task needed up to 15
# questions, and the store took 90 ms for each. Five attempts reached them all while an answer took
# no longer than the second kept back above; a slower one can be cut off, and that stops the study
# in any case. After the direct questions, with src/ as at 855d96fc7 and d2db1bd4d, a task needed 4
# questions and one attempt at 285 and at 400 ms for each answer. An attempt that is not needed is
# not made.
MOST_ATTEMPTS = 5
# The product's rule: an answer is yes from this probability on.
LEAST_YES = 0.5
WHY_UNKNOWN = ("call_not_completed", "not_reported", "malformed")
DOES_NOT_SHOW = [
    "that the product alone selects this: it has 5 seconds for a discovery and no second try",
    "the quality of any answer: no model answer was bought",
    "a clause of EC-EXPERIMENT-4, or a benefit",
    "that Jev was called or what it answered: the signature shows only who vouched for the record",
]


def approval_text(root=ROOT):
    """The approval file's bytes, the same with either line ending, or None if nothing is there."""
    try:
        return (root / APPROVAL).read_bytes().replace(b"\r\n", b"\n")
    except FileNotFoundError:
        return None
    except OSError:  # a folder in its place, for one
        raise ValueError(UNREADABLE_APPROVAL) from None


@contextlib.contextmanager
def without_git_variables():
    """Ask this checkout's Git: an inherited GIT_DIR or GIT_INDEX_FILE can name another one."""
    held = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith("GIT_")}
    try:
        yield
    finally:
        os.environ.update(held)


def trusted_approval(root=ROOT):
    """The one approval this tree accepts, or None without its file. Asks Git for the committed one.

    An approval needs the owner's separate yes to its exact values.
    """
    text = approval_text(root)
    if text is None:
        return None
    try:
        with without_git_variables():
            shown = subprocess.run(
                ["git", "-C", str(root), "show", "HEAD:./" + APPROVAL],
                capture_output=True,
                check=True,
            )
    except OSError, subprocess.CalledProcessError:
        raise ValueError(NOT_COMMITTED) from None
    if shown.stdout.replace(b"\r\n", b"\n") != text:
        raise ValueError(NOT_COMMITTED)
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError(UNREADABLE_APPROVAL) from None


def name_approval(approval):
    """Print what the owner compares with the values they approved."""
    key = approvals.fingerprint(approval["owner_public_key"])
    print(f"The approval: {canonical_digest(approval)}\nThe approval's key: {key}", flush=True)


def require_usable_key(credential):
    """Refuse a key that no request can carry. Nothing of the key is ever repeated.

    A call would fail on it before it is sent, and that would use up the approval.
    """
    key = None
    with contextlib.suppress(Exception):  # A host's lookup fails in its own way.
        key = credential()
    shared.require_credential("judgment", lambda: key)
    if not re.fullmatch("[!-~]+", key):
        raise ValueError(UNUSABLE_KEY)


def milliseconds(moment):
    return int(datetime.fromisoformat(moment).timestamp() * 1000)


def mark(reached, missed):
    return "pass" if reached else "fail" if missed else "unknown"


def study_marks(selections, cases, limits):
    """Both marks, from what discovery selected for each task; None is a task without a selection.

    A mark is decided only if no selection of the tasks without one could change it.
    """
    unknown = sum(selections[case["id"]] is None for case in cases)
    accepted = sum(accepts(case, selections[case["id"]]) is True for case in cases)
    unneeded = sum(bool(unneeded_guidance(case, selections[case["id"]])) for case in cases)
    least, most = limits["minimum_accepted_tasks"], limits["maximum_unneeded_tasks"]
    return {
        "accepted_guidance": {
            "tasks": accepted,
            "without_a_selection": unknown,
            "of": len(cases),
            "at_least": least,
            "mark": mark(accepted >= least, accepted + unknown < least),
        },
        "unneeded_guidance": {
            "tasks": unneeded,
            "without_a_selection": unknown,
            "of": len(cases),
            "at_most": most,
            "mark": mark(unneeded + unknown <= most, unneeded > most),
        },
    }


def accepts(case, selected):
    if selected is None:
        return None
    return sorted(selected) in [sorted(choice) for choice in case["acceptable_guidance"]]


def unneeded_guidance(case, selected):
    if selected is None:
        return None
    return sorted(
        set(selected) - {name for choice in case["acceptable_guidance"] for name in choice}
    )


def verdict(marks, stopped=None):
    """A study passes if it was not stopped and passes both marks."""
    values = {row["mark"] for row in marks.values()}
    if "fail" in values:
        return "fail"
    return "pass" if values == {"pass"} and stopped is None else "unknown"


def bad_methods(protocol, limits):
    """The marks of two methods that choose badly, from the protocol alone. Both must fail."""
    everything = [resource["id"] for resource in protocol["resources"]]
    return {
        name: study_marks(
            {case["id"]: selected for case in protocol["cases"]}, protocol["cases"], limits
        )
        for name, selected in (("always_admit", everything), ("all_default", []))
    }


def validation_blockers(approval, protocol, root=ROOT):
    """Each reason that would refuse every record. While there is one, nothing may be spent."""
    if approval is None:
        return [NO_APPROVAL]
    errors = approvals.approval_errors(approval)
    if errors:
        return errors
    if approval["protocol_digest"] != canonical_digest(protocol):
        errors.append("the approval is of another protocol")
    if approval["source_digest"] != shared.source_digest(root, SOURCE_PATTERNS):
        errors.append("the approval is of another source")
    with without_git_variables():
        errors.extend(shared.untracked_source_errors(root, SOURCE_PATTERNS))
    for name, marks in bad_methods(protocol, approval["pass_marks"]).items():
        if verdict(marks) != "fail":
            errors.append("the pass marks do not fail a bad method: " + name)
    try:
        for case in protocol["cases"]:
            discovery, route = task_inputs(root, protocol, case, approval, int(time.time() * 1000))
            parse_contract("DiscoveryInputs", discovery)
            parse_contract("RouteInputs", route)
    except ContractError as error:
        # The product would refuse the request, after other calls were paid for.
        errors.append(f"the product refuses a request with the approval's values: {error}")
    return errors


def study_scope(approval):
    identity = str(uuid5(NAMESPACE_URL, "jevdrill-jev-only-study:" + approval["study_id"]))
    return {
        "project_id": identity,
        "workspace_id": identity,
        "producer": "jevdrill",
        "operation": "route",
    }


def task_inputs(root, protocol, case, approval, exposed_at_ms):
    """One task's two requests: the approval's values, and the study's start for each time."""
    exposed = datetime.fromtimestamp(exposed_at_ms // 1000, UTC)
    return shared.study_inputs(
        root,
        protocol,
        case,
        study_scope(approval),
        approval["candidates"],
        DESCRIPTIONS_HOLD_UNTIL,
        judgment_model=approval["judgment"]["model"],
        judgment_context=approval["judgment"]["context_tokens"],
        source_version=approval["study_id"],
        candidate_source=approval["authorization_revision"],
        verified_at=exposed.isoformat().replace("+00:00", "Z"),
    )


def judge_values(approval):
    """What the judge is bound to. The driver and the check of a record both take it from here."""
    judgment = approval["judgment"]
    return {
        "scope": study_scope(approval),
        "authorization_revision": approval["authorization_revision"],
        "max_calls": judgment["max_calls"],
        "total_spend_microusd": judgment["spend_microusd"],
        "deadline_ms": milliseconds(approval["expires_at"]),
        "base_url": ENDPOINT,
        "model": judgment["model"],
        "context_tokens": judgment["context_tokens"],
        "input_rate": judgment["input_rate"],
    }


def question(purpose, task, offered):
    """The identity that the product gives a question, and in short what it asks about."""
    identity = canonical_digest({"purpose": purpose, "task": task, "offered": offered})
    about = json.loads(offered)
    if purpose == "discover":
        return identity, {"level": about["level"], "name": about["label"]}
    return identity, {
        "model": about["model_id"],
        "effort": about["native_effort"],
        "guidance": guidance_names(about),
    }


def guidance_names(plan):
    return sorted(
        row["resource_id"] for row in plan["required_guidance"] + plan["optional_guidance"]
    )


class StudyJudge(DevelopmentJudge):
    """Makes no further call after one of unknown cost, a reached limit or an ended approval."""

    stopped: str | None = None
    short_of_time = False

    def __init__(self, path, **values):
        super().__init__(path, **values, keep_probability=True)
        self.asked: dict[str, dict] = {}

    def _allowed(self, operation):
        if self.stopped is not None:
            raise ContractError("development_judgment_not_authorized")
        try:
            super()._allowed(operation)
        except ContractError:
            self.stopped = "approval_ended"
            raise

    def _call(self, purpose, task, offered, deadline):
        self._allowed(purpose)
        if self.deadline_ms - self.clock() < LEAST_CALL_MS:
            self.stopped = "approval_ended"
            raise ContractError("development_judgment_not_authorized")
        if (deadline - monotonic()) * 1000 < LEAST_CALL_MS:
            self.short_of_time = True
            raise ContractError("development_judgment_deadline")
        identity, about = question(purpose, task, offered)
        self.asked[identity] = about
        try:
            answer, measurements = super()._call(purpose, task, offered, deadline)
        except Exception as error:
            # The product goes on after some of these errors. The study goes on only if every
            # reserved call has its answer and the error is a refusal of this one task's request.
            self.stopped = "unknown_cost"
            if all(call["state"] == "completed" for call in self.calls().values()):
                if str(error) == "development_judgment_deadline":
                    self.short_of_time = True  # The time ended after the look at it above.
                self.stopped = {
                    "development_judgment_reservation_denied": "limit_reached",
                    "development_judgment_credential_unavailable": "credential_unavailable",
                }.get(str(error))
                if not isinstance(error, ContractError):
                    self.stopped = "failed: " + type(error).__name__
            raise
        if shared.metric(measurements, "raw_token_cost") is None:
            self.stopped = "unknown_cost"
        return answer, measurements

    def calls(self):
        return shared.database_payloads(self.path, "judgment_calls", "identity", "payload")


class ReplayJudge(DevelopmentJudge):
    """Gives a record's stored answers to the same questions. It sends nothing and has no key."""

    def __init__(self, path, approval):
        super().__init__(
            path, **judge_values(approval), credential=lambda: "", authorize=lambda _: True
        )
        self.short_of_time = False  # The product's clock stands still in a replay.
        self.stored: dict[str, dict] = {}
        self.asked: dict[str, dict] = {}

    def _allowed(self, operation):
        """The approval of a finished study may have ended."""

    def _call(self, purpose, task, offered, deadline):
        identity, about = question(purpose, task, offered)
        shape = (
            development_discovery_request_shape
            if purpose == "discover"
            else development_task_request_shape
        )
        request = canonical_digest(json.loads(shape(task, offered, self.model_revision)))
        call = self.stored.get(identity)
        if call is None or call["request_digest"] != request:
            raise ContractError("development_judgment_incomplete")
        self.asked[identity] = about
        if call["state"] != "completed":
            raise ContractError("development_judgment_incomplete")
        return call["response"]["answer"], call["measurements"]


@contextlib.contextmanager
def product_clock(clock):
    """Let the product measure its time limits with `clock` for as long as this lasts.

    The product offers no such choice, so its modules' own name for the clock is replaced.
    """
    modules = [
        vars(module)
        for name, module in list(sys.modules.items())
        if module is not None and name.startswith("jevdrill.")
    ] + [globals()]
    replaced = [names for names in modules if names.get("monotonic") is time.monotonic]
    try:
        for names in replaced:
            names["monotonic"] = clock
        yield
    finally:
        for names in replaced:
            names["monotonic"] = time.monotonic


def attempt(operation, payload):
    """The product's answer and no reason, or None and why there is none."""
    try:
        return operation(payload), None
    except TimeoutError:
        return None, OUT_OF_TIME
    except sqlite3.OperationalError as error:
        # The store ends a query at the product's time limit in this way.
        if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
            raise
        return None, OUT_OF_TIME
    except ContractError as error:
        return None, "refused by the product: " + str(error)


def discovered(made):
    """The ids that one attempt at a discovery selected, or None if it did not complete."""
    answer = made["discovery"]
    if (
        answer is None
        or answer["status"] not in {"selected_guidance", "no_optional_guidance"}
        or answer["details"]["termination_reason"] != "complete"
    ):
        return None
    return sorted(row["resource_id"] for row in answer["details"]["guidance_refs"])


def selection(record):
    """The ids that a task's last attempt selected, or None if none completed."""
    return discovered(record["attempts"][-1]) if record["attempts"] else None


NO_ROUTE = {"decision": None, "reason": None, "ran_out_of_time": False}


def new_record(case):
    return {
        "case_id": case["id"],
        "attempts": [],
        "decision": None,
        "decision_reason": None,
        "decision_ran_out_of_time": False,
        "baselines": {},
        "routing_calls": {},
    }


def named_calls(record):
    return [
        name
        for calls in (*(made["calls"] for made in record["attempts"]), record["routing_calls"])
        for name in calls
    ]


def discovery_request(discovery, case, number):
    """The same discovery under another request id: the product repeats no request of one id."""
    name = f"{case['id']}:discovery:{number}"
    changed = {"request_id": str(uuid5(NAMESPACE_URL, name)), "idempotency_key": name}
    return discovery | {"envelope": discovery["envelope"] | changed}


@contextlib.contextmanager
def new_calls(judge, kept, key):
    before = set(judge.calls())
    try:
        yield
    finally:
        kept[key] = {name: judge.asked[name] for name in sorted(set(judge.calls()) - before)}


def run_task(app, judge, root, protocol, case, approval, exposed_at_ms, record):
    """Discover, again if time ran out, then route. `record` keeps what was reached."""
    discovery, route = task_inputs(root, protocol, case, approval, exposed_at_ms)
    for number in range(MOST_ATTEMPTS):
        made = {"discovery": None, "reason": None, "ran_out_of_time": False, "calls": {}}
        record["attempts"].append(made)
        judge.short_of_time = False
        with new_calls(judge, made, "calls"):
            request = discovery_request(discovery, case, number)
            made["discovery"], made["reason"] = attempt(app.discover, request)
        answer = made["discovery"]
        made["ran_out_of_time"] = (
            discovered(made) is None
            and judge.stopped is None
            and (
                judge.short_of_time
                or made["reason"] == OUT_OF_TIME
                or answer is not None
                and answer["details"]["termination_reason"] == "deadline"
            )
        )
        if not made["ran_out_of_time"]:
            break
    if selection(record) is not None:
        with new_calls(judge, record, "routing_calls"):
            route_task(app, judge, protocol, case, discovery, route, record)


def attempt_route(app, judge, payload):
    """A route's answer, why there is none, and whether that is for lack of time."""
    judge.short_of_time = False
    decision, reason = attempt(app.route, payload)
    return decision, reason, late(decision, reason, judge.short_of_time)


def late(decision, reason, short_of_time):
    """Whether a route has no answer because time ran out.

    `short_of_time` is the word of the study's judge, or of a record. It counts only for a route
    whose judgment failed: every other lack of time shows in the route itself.
    """
    code = decision.get("error_code") if decision else None
    return (
        reason == OUT_OF_TIME
        or code in LATE_ROUTES
        or code == NO_JUDGMENT
        and short_of_time is True
    )


def route_task(app, judge, protocol, case, discovery, route, record):
    """Route a task whose last attempt selected its guidance, then its baselines."""
    selected = record["attempts"][-1]["discovery"]
    shared.offer_selected_guidance(discovery, route, selected)
    payload = {
        "schema_version": "2",
        "route_inputs": route,
        "discovery_ref": {
            key: selected["details"][key]
            for key in ("discovery_id", "work_objective_id", "trace_digest")
        },
    }
    record["decision"], record["decision_reason"], record["decision_ran_out_of_time"] = (
        attempt_route(app, judge, payload)
    )
    decision = record["decision"]
    if decision is None or decision["status"] != "ready":
        return
    for name in COMPARED:
        if case["baseline_applicability"][name]:
            baseline = shared.baseline_inputs(protocol, case, name, discovery, route, decision)
            answer, reason, ran_out = attempt_route(app, judge, baseline)
            record["baselines"][name] = {
                "decision": answer,
                "reason": reason,
                "ran_out_of_time": ran_out,
            }


def not_ready(decision, reason, ran_out_of_time=False):
    """Why there is no ready route, or None if there is one."""
    if ran_out_of_time and reason != OUT_OF_TIME:
        return f"{OUT_OF_TIME} ({not_ready(decision, reason)})"
    if decision is None:
        return reason or NOT_REACHED
    if decision["status"] == "ready":
        return None
    excluded = {reason for row in decision["details"]["exclusions"] for reason in row["reasons"]}
    detail = decision.get("error_code") or ", ".join(sorted(excluded))
    return decision["status"] + (": " + detail if detail else "")


def configuration(decision):
    plan = decision["execution_plan"]
    return {
        "model": plan["model_id"],
        "effort": plan["native_effort"],
        "guidance": guidance_names(plan),
    }


def probabilities(record, selected, calls):
    """How sure Jev was of each answer that the task's calls gave, guidance first, then routes.

    `selected` says whether the guidance was selected: a yes can also be left out for its size. It is
    None for a group of guidance, and for a task without a selection.
    """
    guidance = [
        about
        | {
            "selected": about["name"] in selected
            if about["level"] == "resource" and selected is not None
            else None,
            "probability": calls[name]["probability"],
        }
        for made in record["attempts"]
        for name, about in made["calls"].items()
    ]
    routes = [
        about | {"probability": calls[name]["probability"]}
        for name, about in record["routing_calls"].items()
    ]
    return {
        "guidance": sorted(guidance, key=lambda row: (row["level"], row["name"])),
        "routes": sorted(routes, key=lambda row: json.dumps(row, sort_keys=True)),
    }


def task_summary(case, record, calls):
    """One task of the result, from its raw record; None is a task the study did not reach."""
    record = record or new_record(case)
    attempts, selected = record["attempts"], selection(record)
    in_time, reason = None, None
    if attempts and (discovered(attempts[0]) is not None or attempts[0]["ran_out_of_time"]):
        in_time = not attempts[0]["ran_out_of_time"]
    if selected is None:
        answer, reason = None, NOT_REACHED
        if attempts:
            answer, reason = attempts[-1]["discovery"], attempts[-1]["reason"] or NOT_REACHED
        if answer is not None:
            reason = answer["status"] + ": " + answer["details"]["termination_reason"]
        if attempts and attempts[-1]["ran_out_of_time"]:
            reason = f"ran out of the product's time in {len(attempts)} attempts"
    why_not = (
        "discovery did not complete"
        if selected is None
        else not_ready(
            record["decision"], record["decision_reason"], record["decision_ran_out_of_time"]
        )
    )
    chosen = configuration(record["decision"]) if why_not is None else None
    baselines = {}
    for name in case["baseline_applicability"]:
        row = {"comparison": "not_compared", "reason": why_not, "configuration": None}
        if not case["baseline_applicability"][name]:
            row.update(
                comparison="not_applicable", reason=case["previous_policy_inapplicable_reason"]
            )
        elif chosen is not None:
            baseline = record["baselines"].get(name, NO_ROUTE)
            row["reason"] = not_ready(
                baseline["decision"], baseline["reason"], baseline["ran_out_of_time"]
            )
            if row["reason"] is None:
                row["configuration"] = configuration(baseline["decision"])
                row["comparison"] = "same" if row["configuration"] == chosen else "different"
        baselines[name] = row
    return {
        "case_id": case["id"],
        "selected_guidance": selected,
        "why_no_selection": reason,
        "discovery_attempts": len(attempts),
        "completed_in_the_first_5_seconds": in_time,
        "accepted": accepts(case, selected),
        "unneeded_guidance": unneeded_guidance(case, selected),
        "route_ready": why_not is None,
        "why_not_ready": why_not,
        "configuration": chosen,
        "baselines": baselines,
        "jev_calls": len(named_calls(record)),
        "jev_probabilities": probabilities(record, selected, calls),
    }


def study_record(approval, protocol, artifacts, calls, decisions, stopped, finished_at_ms):
    """study.json, all of it derived. The check of a record derives it again and compares."""
    records = {record["case_id"]: record for record in decisions}
    tasks = [task_summary(case, records.get(case["id"]), calls) for case in protocol["cases"]]
    marks = study_marks(
        {task["case_id"]: task["selected_guidance"] for task in tasks},
        protocol["cases"],
        approval["pass_marks"],
    )
    tokens = [
        (call["response"] or {"usage": {"input_tokens": None}})["usage"]["input_tokens"]
        for call in calls.values()
    ]
    known = None if None in tokens else sum(tokens)
    return {
        "schema_version": 1,
        "kind": "jev_only_study",
        "study_id": approval["study_id"],
        "approval_digest": canonical_digest(approval),
        "protocol_digest": approval["protocol_digest"],
        "source_digest": approval["source_digest"],
        "artifacts": artifacts,
        "stopped": stopped,
        "finished_at_ms": finished_at_ms,
        "jev": {
            "calls": len(calls),
            "reserved_microusd": sum(call["reserved_microusd"] for call in calls.values()),
            "input_tokens": known,
            "cost_usd": None
            if known is None
            else format(known * Decimal(approval["judgment"]["input_rate"]) / 1_000_000, "f"),
        },
        "tasks": tasks,
        "discovery_in_the_first_5_seconds": {
            name: sum(task["completed_in_the_first_5_seconds"] is value for task in tasks)
            for name, value in (("completed", True), ("ran_out", False), ("unknown", None))
        }
        | {"of": len(tasks)},
        "configuration_against_baselines": {
            name: {
                value: sum(task["baselines"][name]["comparison"] == value for task in tasks)
                for value in ("same", "different", "not_compared", "not_applicable")
            }
            for name in protocol["baselines"]
        },
        "marks": marks,
        "bad_methods": {
            name: verdict(rows)
            for name, rows in bad_methods(protocol, approval["pass_marks"]).items()
        },
        "verdict": verdict(marks, stopped),
        "judgment_receipts": "owner_signature_only",
        "does_not_show": DOES_NOT_SHOW,
    }


def run_study(root=ROOT, *, credential):
    """Spend an approval, once in this checkout. Returns the study's directory."""
    accepted = approval_text(root)
    approval, protocol = trusted_approval(root), shared.read_protocol(root)
    errors = validation_blockers(approval, protocol, root)
    if errors:
        # Before a credential is read, a directory is made or a request is sent.
        raise ValueError("; ".join(errors))
    begins, observed_clock = milliseconds(approval["starts_at"]), [0]

    def allowed(_):
        now = int(time.time() * 1000)
        if now < observed_clock[0]:
            return False
        observed_clock[0] = now
        return (
            begins <= now < milliseconds(approval["expires_at"])
            and approval_text(root) == accepted  # Git is not asked again before each call.
        )

    if not allowed(None):
        raise ValueError("the approval has not started or has ended")
    name_approval(approval)
    require_usable_key(credential)
    directory = root / "evidence/EXPERIMENT/studies" / approval["study_id"]
    directory.mkdir(parents=True, exist_ok=False)  # Never resumed in this checkout.
    exposure = {
        "approval": approval,
        "protocol": protocol,
        "exposed_at_ms": int(time.time() * 1000),
    }
    artifacts = {"exposure": shared.write_artifact(directory, "exposure.json", exposure)}
    judge = StudyJudge(
        directory / "judgments.db",
        **judge_values(approval),
        rate_revision=approval["judgment"]["rate_revision"],
        credential=credential,
        authorize=allowed,
    )
    app = Application(
        SQLiteStorage(directory / "controller.db"), judgments=judge, discovery_judgments=judge
    )
    decisions: list[dict] = []
    stopped: str | None = "interrupted"
    try:
        for case in protocol["cases"]:
            try:
                judge._allowed("discover")
            except ContractError:
                break
            record = new_record(case)
            decisions.append(record)
            run_task(app, judge, root, protocol, case, approval, exposure["exposed_at_ms"], record)
        stopped = judge.stopped
    except Exception as error:  # noqa: BLE001 - what was bought is recorded whatever failed
        # An error's text can hold a credential: only its type is kept.
        stopped = "failed: " + type(error).__name__
    finally:
        calls = judge.calls()
        artifacts["judgments"] = shared.write_artifact(
            directory, "judgments.json", {"revision": judge.revision, "calls": calls}
        )
        artifacts["decisions"] = shared.write_artifact(directory, "decisions.json", decisions)
        study = study_record(
            approval, protocol, artifacts, calls, decisions, stopped, int(time.time() * 1000)
        )
        shared.write_artifact(directory, "study.json", study)
    return directory


def call_errors(approval, judgments):
    """Check each Jev call against the approval, and the calls together against its limits."""
    values, calls = judge_values(approval), judgments["calls"]
    context, rate = values["context_tokens"], values["input_rate"]
    reservation, errors = judgment_reservation(context, rate), []
    if judgments["revision"] != judgment_revision(**values):
        errors.append("the Jev calls were made under other values than the approval's")
    for identity, call in calls.items():
        completed = call["state"] == "completed"
        if (
            call["identity"] != identity
            or call["configuration_digest"] != judgments["revision"]
            or call["model"] != values["model"]
            or call["reserved_microusd"] != reservation
            or not (completed or call["state"] == "uncertain" and call["response"] is None)
        ):
            errors.append("a Jev call is not one of this study's")
        probability = call["probability"]
        if not completed:
            if probability not in [{"kind": "unknown", "reason": why} for why in WHY_UNKNOWN]:
                errors.append(
                    "a Jev call without an answer does not say why its probability is unknown"
                )
            continue
        value = probability.get("value")
        if (
            probability != {"kind": "known", "value": value}
            or type(value) not in (int, float)
            or not 0 <= value <= 1
            or call["response"]["answer"] is not (value >= LEAST_YES)
        ):
            errors.append("a Jev answer does not follow from its probability")
        response, tokens = call["response"], call["response"]["usage"]["input_tokens"]
        if response["model"] != values["model"] or type(response["answer"]) is not bool:
            errors.append("a Jev call is not one of this study's")
        if tokens is not None and (
            type(tokens) is not int
            or not 0 <= tokens <= context
            or shared.metric(call["measurements"], "raw_token_cost")
            != float(tokens * Decimal(rate) / 1_000_000)
        ):
            errors.append("a Jev call's cost does not follow from its tokens and the approved rate")
    if (
        len(calls) > values["max_calls"]
        or len(calls) * reservation > values["total_spend_microusd"]
    ):
        errors.append("more Jev calls than the approval allows")
    return sorted(set(errors))


def time_errors(approval, exposed, finished, calls, now):
    """Check the record's times against the approval, the clock and each other."""
    begins, ends = milliseconds(approval["starts_at"]), milliseconds(approval["expires_at"])
    if any(
        type(call.get(key)) is not int
        for call in calls.values()
        for key in ("admitted_at_ms", "completed_at_ms")
        if key == "admitted_at_ms" or call["state"] == "completed"
    ):
        return ["a Jev call does not hold its times"]
    errors = []
    if not begins <= exposed < ends:
        errors.append("the study began outside the approval's time")
    if not exposed <= finished <= now:
        errors.append("the study ended before it began or later than the clock")
    # A call without an answer has no end: any call after it overlaps it.
    spans = sorted(
        (call["admitted_at_ms"], call.get("completed_at_ms", ends)) for call in calls.values()
    )
    if any(not exposed <= admitted < ends or admitted > finished for admitted, _ in spans):
        errors.append("a Jev call was made outside the study's time")
    if any(
        not call["admitted_at_ms"] <= call["completed_at_ms"] < ends
        or call["completed_at_ms"] > finished
        for call in calls.values()
        if call["state"] == "completed"
    ):
        errors.append("a Jev call was answered outside the study's time")
    if any(later < end for (_, end), (later, _) in pairwise(spans)):
        errors.append("two Jev calls overlap: the study makes one at a time")
    return errors


def decision_errors(root, protocol, approval, decisions, stopped, calls):
    """Check that the raw decisions are of this study's tasks, in its order and with its calls."""
    errors = []
    cases = protocol["cases"][: len(decisions)]
    if [record["case_id"] for record in decisions] != [case["id"] for case in cases] or (
        stopped is None and len(cases) != len(protocol["cases"])
    ):
        return ["the record does not hold this study's tasks"]
    named = [identity for record in decisions for identity in named_calls(record)]
    if sorted(named) != sorted(calls):
        errors.append("the tasks do not name each Jev call once")
    models = {approval["candidates"][key]["model"] for key in ("fixed_default", "cheapest")}
    for case, record in zip(cases, decisions, strict=True):
        discovery, route = shared.inputs(root, protocol, case)
        answers = [record["decision"], *(row["decision"] for row in record["baselines"].values())]
        for answer in filter(None, answers):
            parse_contract("RoutingDecision", answer)
        made = record["attempts"]
        last = stopped is not None and record is decisions[-1]
        if (
            not (last or made)
            or len(made) > MOST_ATTEMPTS
            or any(row["ran_out_of_time"] and discovered(row) is not None for row in made)
            or not all(row["ran_out_of_time"] is True for row in made[:-1])
            or made
            and made[-1]["ran_out_of_time"] is not False
            and not (last or len(made) == MOST_ATTEMPTS)
        ):
            errors.append("a task's attempts do not follow one another")
        for answer in (row["discovery"] for row in made if row["discovery"] is not None):
            parse_contract("DiscoveryResult", answer)
            if answer["details"]["work_objective_id"] != discovery["work_objective_id"]:
                errors.append("a discovery is of another task")
        ready = [answer for answer in answers if answer and answer["status"] == "ready"]
        if any(
            answer["details"]["task_id"] != route["request"]["task_id"]
            or answer["execution_plan"]["model_id"] not in models
            for answer in ready
        ) or (
            record["decision"] is not None
            and (
                selection(record) is None
                or record["decision"]["details"]["discovery_ref"]
                != {
                    key: made[-1]["discovery"]["details"][key]
                    for key in ("discovery_id", "work_objective_id", "trace_digest")
                }
            )
        ):
            errors.append("a route is of another task, model or discovery")
        if any(late(*made) is not made[2] for made in routes_of(record)):
            errors.append("a route does not fit what it says of its time")
        applicable = {name for name in COMPARED if case["baseline_applicability"][name]}
        due = applicable if not_ready(record["decision"], None) is None else set()
        if (
            not set(record["baselines"]) <= due
            or stopped is None
            and set(record["baselines"]) != due
        ):
            errors.append("a task does not hold its baselines")
    return sorted(set(errors))


def routed(decision, reason):
    """The configuration of a ready route, or why there is none."""
    why_not = not_ready(decision, reason)
    return configuration(decision) if why_not is None else why_not


def routes_of(record):
    """Each route that a task's record holds: its answer, why there is none, and its time."""
    keys = ("decision", "reason", "ran_out_of_time")
    first = tuple(record[k] for k in ("decision", "decision_reason", "decision_ran_out_of_time"))
    return [first, *(tuple(row[k] for k in keys) for row in record["baselines"].values())]


def same_routes(recorded, replayed, cut_short):
    """Whether a replay gives each route of the record.

    A ready route must always come back. A missing one must stay missing for the same reason, unless
    time ran out or the study stopped during this task.
    """
    same = {name: replayed["baselines"].get(name, NO_ROUTE) for name in recorded["baselines"]}
    pairs = zip(routes_of(recorded), routes_of(replayed | {"baselines": same}), strict=True)
    return all(
        routed(decision, reason) == routed(*repeated[:2])
        or not_ready(decision, reason) is not None
        and (cut_short or ran_out_of_time)
        for (decision, reason, ran_out_of_time), repeated in pairs
    )


def asked_for(named, judge):
    """Whether the replay asked each question that the record names, about what it says."""
    return all(judge.asked.get(name) == about for name, about in named.items())


def reproduces(app, judge, root, protocol, case, approval, exposed_at_ms, recorded, calls, cut):
    """Whether Jev's stored answers give a task's record again, attempt by attempt.

    An attempt has the answers of the ones before it and its own. Each call must have been asked
    for in its own attempt or in routing. An attempt that ran out of time may come back complete:
    the replay does not run out.
    """
    discovery, route = task_inputs(root, protocol, case, approval, exposed_at_ms)
    replayed = new_record(case)
    for number, made in enumerate(recorded["attempts"]):
        judge.asked = {}
        judge.stored |= {name: calls[name] for name in made["calls"]}
        answer, _ = attempt(app.discover, discovery_request(discovery, case, number))
        replayed["attempts"].append({"discovery": answer})
        chosen, again = discovered(made), selection(replayed)
        excused = chosen is None and (made["ran_out_of_time"] or cut)
        if not asked_for(made["calls"], judge) or chosen != again and not excused:
            return False
    if selection(recorded) is None:
        return not recorded["routing_calls"]
    judge.asked = {}
    judge.stored |= {name: calls[name] for name in recorded["routing_calls"]}
    route_task(app, judge, protocol, case, discovery, route, replayed)
    return asked_for(recorded["routing_calls"], judge) and same_routes(recorded, replayed, cut)


def replay_errors(root, protocol, approval, exposed_at_ms, decisions, stopped, calls):
    """Repeat discovery and routing from Jev's stored answers. It makes no call.

    The product's clock stands still meanwhile: how fast this machine is decides nothing.
    """
    errors, now = [], time.monotonic()
    with (
        tempfile.TemporaryDirectory(prefix="jevdrill-replay-") as scratch,
        product_clock(lambda: now),
    ):
        judge = ReplayJudge(Path(scratch) / "judgments.db", approval)
        app = Application(
            SQLiteStorage(Path(scratch) / "controller.db"),
            judgments=judge,
            discovery_judgments=judge,
        )
        for case, recorded in zip(protocol["cases"], decisions, strict=False):
            cut = stopped is not None and recorded is decisions[-1]
            if not reproduces(
                app, judge, root, protocol, case, approval, exposed_at_ms, recorded, calls, cut
            ):
                errors.append(
                    "the stored Jev calls do not give the recorded choices of " + case["id"]
                )
    return errors


def record_errors(directory, approval, protocol, root):
    content = (directory / "study.json").read_bytes()
    study = json.loads(content)
    signature = directory / "study.json.sig"
    unsigned = (
        approvals.signature_errors(
            approval["owner_public_key"], content, signature.read_text(encoding="utf-8")
        )
        if signature.is_file()
        else [UNSIGNED]
    )
    errors = []
    if set(study["artifacts"]) != ARTIFACTS:
        raise shared.StudyRefusal("the record does not name its three files")
    files = {name: shared.read_artifact(directory, study["artifacts"][name]) for name in ARTIFACTS}
    exposure, judgments, decisions = (files[k] for k in ("exposure", "judgments", "decisions"))
    calls, stopped = judgments["calls"], study["stopped"]
    exposed, finished = exposure["exposed_at_ms"], study["finished_at_ms"]
    if exposure != {"approval": approval, "protocol": protocol, "exposed_at_ms": exposed}:
        errors.append("the record is of another approval or protocol")
    errors += call_errors(approval, judgments)
    if any(type(value) is not int for value in (exposed, finished)):
        raise shared.StudyRefusal("the study does not hold its times")
    errors += time_errors(approval, exposed, finished, calls, int(time.time() * 1000))
    errors += decision_errors(root, protocol, approval, decisions, stopped, calls)
    if stopped is None and any(
        call["state"] != "completed" or call["response"]["usage"]["input_tokens"] is None
        for call in calls.values()
    ):
        errors.append("a Jev call of unknown cost did not stop the study")
    derived = study_record(
        approval, protocol, study["artifacts"], calls, decisions, stopped, finished
    )
    if canonical_digest(study) != canonical_digest(derived):
        errors.append("the result does not follow from the record's files")
    if not errors:  # Only the choices of a record that fits its approval can be repeated.
        errors = replay_errors(root, protocol, approval, exposed, decisions, stopped, calls)
    return unsigned + errors


def validate_study(directory, root=ROOT):
    """Why a record is refused; empty if it is valid. A valid record can hold a failed study."""
    try:
        approval, protocol = trusted_approval(root), shared.read_protocol(root)
    except ValueError as error:
        return [str(error)]
    errors = validation_blockers(approval, protocol, root)
    if errors:
        return errors
    try:
        return record_errors(directory, approval, protocol, root)
    except shared.StudyRefusal as error:
        return [str(error)]
    except (
        ArithmeticError, AttributeError, LookupError, OSError, RecursionError, TypeError, ValueError,
    ) as error:  # fmt: skip
        return ["the study record is missing or malformed: " + type(error).__name__]


def readable(study):
    """The result as text: a block for each task, then the baselines and the marks."""
    lines = []
    for task in study["tasks"]:
        names, chosen = task["selected_guidance"], task["configuration"]
        lines.append(f"{task['case_id']} ({task['jev_calls']} Jev calls)")
        in_time = {True: "yes", False: "no", None: "unknown"}
        lines.append(
            "  discovery completed in the first 5 seconds:"
            f" {in_time[task['completed_in_the_first_5_seconds']]}"
            f" (attempts: {task['discovery_attempts']})"
        )
        lines.append(
            f"  no selection: {task['why_no_selection']}"
            if names is None
            else f"  selected: {', '.join(names) or 'nothing'}"
            f" ({'accepted' if task['accepted'] else 'not accepted'};"
            f" not needed: {', '.join(task['unneeded_guidance']) or 'nothing'})"
        )
        lines.append(
            f"  no ready route: {task['why_not_ready']}"
            if chosen is None
            else f"  routed: {described(chosen)}"
        )
        rows = task["jev_probabilities"]
        lines.extend(
            f"  Jev on {row['level']} {row['name']}: {sureness(row['probability'])}"
            + {True: ", selected", False: ", not selected", None: ""}[row["selected"]]
            for row in rows["guidance"]
        )
        lines.extend(
            f"  Jev on route {described(row)}: {sureness(row['probability'])}"
            for row in rows["routes"]
        )
        for name, row in task["baselines"].items():
            if row["comparison"] == "same":
                lines.append(f"    same as {name}")
            elif row["comparison"] == "different":
                lines.append(f"    differs from {name}: {described(row['configuration'])}")
            elif row["comparison"] == "not_compared" and chosen is not None:
                lines.append(f"    not compared with {name}: {row['reason']}")
    first = study["discovery_in_the_first_5_seconds"]
    lines.append(
        f"Discovery completed in the first 5 seconds, which is all the product has:"
        f" {first['completed']} of {first['of']} tasks; ran out: {first['ran_out']};"
        f" unknown: {first['unknown']}"
    )
    lines.append("Tasks whose configuration equals the baseline's, or differs from it:")
    for name, counts in study["configuration_against_baselines"].items():
        lines.append("  " + name + ": " + ", ".join(f"{v} {k}" for k, v in counts.items() if v))
    for name, row in study["marks"].items():
        limit = f"at least {row['at_least']}" if "at_least" in row else f"at most {row['at_most']}"
        lines.append(
            f"{name}: {row['tasks']} of {row['of']} tasks, {row['without_a_selection']} without a"
            f" selection, needed {limit}: {row['mark']}"
        )
    lines.append(f"Study: {study['verdict']}; stopped: {study['stopped'] or 'no'}")
    cost = study["jev"]["cost_usd"]
    lines.append(
        f"Jev: {study['jev']['calls']} calls, {'unknown cost' if cost is None else cost + ' USD'}"
    )
    lines.append("Proof of the Jev calls: the owner's signature alone")
    lines.extend("Does not show " + text for text in study["does_not_show"])
    return lines


def sureness(probability):
    if probability["kind"] == "unknown":
        return f"unknown ({probability['reason']})"
    return f"{probability['value']} ({'yes' if probability['value'] >= LEAST_YES else 'no'})"


def described(value):
    guidance = ", ".join(value["guidance"]) or "no guidance"
    effort = value["effort"].get("native_value", value["effort"]["kind"])
    return f"{value['model']}, effort {effort}, {guidance}"


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--run", action="store_true", help="spend the accepted approval, once in this checkout"
    )
    action.add_argument("--check", type=Path, metavar="DIRECTORY", help="check a study's record")
    args = parser.parse_args(arguments)
    directory = args.check
    if args.run:
        try:
            directory = run_study(credential=lambda: os.environ["TYPESAFE_API_KEY"])
        except (ValueError, FileExistsError) as error:
            print(f"refused: {error}")
            return 1
    else:
        approval = None
        with contextlib.suppress(ValueError):  # The check below says why it is refused.
            approval = trusted_approval()
        if approval is not None and not approvals.approval_errors(approval):
            name_approval(approval)
    errors = validate_study(directory)
    valid = not errors
    if valid or errors == [UNSIGNED]:
        content = (directory / "study.json").read_bytes()
        print("\n".join(readable(json.loads(content))))
        print(f"{directory / 'study.json'}: SHA-256 {hashlib.sha256(content).hexdigest()}")
    for error in errors:
        print("refused: " + error)
    print("valid" if valid else "blocked")
    return int(not valid)


if __name__ == "__main__":
    raise SystemExit(main())
