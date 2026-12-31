"""Verify exposed public development diagnostics or a separately authorized study."""

import argparse
import copy
import hashlib
import json
import math
import os
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from jevdrill.application import Application
from jevdrill.contracts import ContractError, canonical_digest, parse_contract
from jevdrill.discovery import reference
from jevdrill.evaluation import evaluate_host_artifact
from jevdrill.integrations.jev import (
    JUDGMENT_FUNCTION_REVISION,
    development_judgment_template_binding,
)
from jevdrill.storage import SQLiteStorage

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = "research/evaluation/discovery-calibration/protocol.json"
BASELINES = {
    "fixed_default",
    "cheapest_feasible",
    "no_guidance",
    "previous_policy",
    "simple_retrieval",
}


def read_protocol(root=ROOT):
    protocol = json.loads((root / PROTOCOL).read_text())
    cases = protocol["cases"]
    if (
        protocol["schema_version"] != 1
        or not protocol["exposed"]
        or protocol["holdouts_opened"]
        or protocol["promotion_eligible"]
        or protocol["performance_claims"] != "insufficient_evidence"
        or set(protocol["baselines"]) != BASELINES
        or len({case["id"] for case in cases}) != len(cases)
        or {case["task_family"] for case in cases} != {"implementation", "review", "documentation"}
    ):
        raise ValueError("invalid public development protocol")
    required = {
        "ambiguous-alias",
        "cross-domain",
        "no-useful-guidance",
        "changed-objective-before",
        "changed-objective-after",
        "shared-skill-different-task",
    }
    if not required <= {case["scenario"] for case in cases}:
        raise ValueError("missing representative discovery conditions")
    for case in cases:
        if (
            set(case["baseline_applicability"]) != BASELINES
            or not all(
                evaluate_host_artifact(
                    case["task_family"], case["expected"], case["reference_artifact"]
                ).values()
            )
            or all(
                evaluate_host_artifact(
                    case["task_family"], case["expected"], case["unacceptable_artifact"]
                ).values()
            )
        ):
            raise ValueError("independent artifact controls invalid")
        if (
            not case["baseline_applicability"]["previous_policy"]
            and not case["previous_policy_inapplicable_reason"]
        ):
            raise ValueError("unexplained baseline omission")
    return protocol


class ScriptedObserver:
    """An explicitly synthetic oracle; its answers prove only software behavior."""

    def __init__(self, selected):
        self.selected = set(selected)
        self.calls = 0

    def observe_option(self, task, offered, question_digest, option_id, deadline):
        self.calls += 1
        option = json.loads(offered)
        return {
            "schema_version": "1",
            "function_revision": "ObserveDiscoveryOption-v1",
            "model_revision": "jev-latest",
            "question_digest": question_digest,
            "judgments": {
                option_id: option["level"] != "resource" or option["label"] in self.selected
            },
            "measurements": [],
        }


def inputs(root, protocol, case):
    discovery = copy.deepcopy(
        json.loads((root / "tests/contracts/fixtures/discovery.json").read_text())[0]["payload"]
    )
    identity = str(uuid5(NAMESPACE_URL, protocol["revision"] + case["id"]))
    discovery["envelope"].update(request_id=identity, idempotency_key=case["id"])
    discovery.update(
        work_objective_id=str(uuid5(NAMESPACE_URL, case["objective_chain_id"]))
        if "objective_chain_id" in case
        else identity,
        work_objective_text=case["objective"],
        authorized_context=case["task_prompt"],
    )
    template = discovery["catalog"]["resources"][0]
    resources, descriptions = [], []
    for item in protocol["resources"]:
        resource = copy.deepcopy(template)
        resource.update(
            resource_id=item["id"],
            domain=item["domain"],
            specialty=item["id"],
            task_family=item["family"],
            aliases=["shared"],
            instructions=item["instructions"],
            content_hash=hashlib.sha256(item["instructions"].encode()).hexdigest(),
            rights=protocol["rights"],
        )
        resources.append(resource)
        descriptions.append(
            reference(resource)
            | {"description_revision": protocol["revision"], "description": item["description"]}
        )
    discovery["catalog"].update(revision=protocol["revision"], resources=resources)
    discovery["descriptions"] = descriptions
    route = copy.deepcopy(
        json.loads((root / "tests/contracts/fixtures/route-application.json").read_text())[0][
            "payload"
        ]
    )
    route["catalog"] = discovery["catalog"]
    route["request"]["versions"]["catalog_revision"] = protocol["revision"]
    route["request"].update(task_id=identity, task_representation=case["task_prompt"])
    route["request"]["envelope"].update(request_id=identity, idempotency_key=case["id"])
    candidate = route["inventory"]["candidates"][0]
    candidate.update(
        candidate_id="cheap",
        model_id="model-cheap",
        resolved_model_revision="model-cheap-v1",
        completion_time_ms=1000,
    )
    available = sorted(
        resources, key=lambda row: row["resource_id"] not in case["acceptable_guidance"][0]
    )[:2]
    candidate["guidance_options"] = [
        reference(row)
        | {
            "role": "optional-" + row["resource_id"],
            "admission": row["admission"],
            "authority": "public-synthetic-admission",
            "task_id": identity,
            "token_count": None,
        }
        for row in available
    ]
    fast = copy.deepcopy(candidate)
    fast.update(
        candidate_id="fast",
        model_id="model-fast",
        resolved_model_revision="model-fast-v1",
        completion_time_ms=10,
        default=True,
    )
    fast["rates"]["input_rate"] = "0.01"
    route["inventory"]["candidates"].append(fast)
    if case["completion_time_limit_ms"] is not None:
        route["completion_time_limit_ms"] = case["completion_time_limit_ms"]
    return discovery, route


def selection_ok(case, guidance, model):
    return (
        sorted(guidance) in [sorted(choice) for choice in case["acceptable_guidance"]]
        and model in case["acceptable_model_ids"]
    )


def offline(root=ROOT):
    protocol = read_protocol(root)
    rows = []
    with tempfile.TemporaryDirectory(prefix="jevdrill-public-development-") as directory:
        for case in protocol["cases"]:
            discovery, route = inputs(root, protocol, case)
            observer = ScriptedObserver(case["acceptable_guidance"][0])
            app = Application(
                SQLiteStorage(Path(directory) / "public-development.db"),
                discovery_judgments=observer,
            )
            started = time.monotonic()
            try:
                selected = app.discover(discovery)
                linked = {
                    "schema_version": "2",
                    "route_inputs": route,
                    "discovery_ref": {
                        key: selected["details"][key]
                        for key in ("discovery_id", "work_objective_id", "trace_digest")
                    },
                }
                decision = app.route(linked)
                elapsed = (time.monotonic() - started) * 1000
                plan = decision.get("execution_plan")
                actual_guidance = [
                    row["resource_id"] for row in selected["details"]["guidance_refs"]
                ]
                model = None if plan is None else plan["model_id"]
                actual_ok = decision["status"] == "ready" and selection_ok(
                    case, actual_guidance, model
                )
                independent = evaluate_host_artifact(
                    case["task_family"], case["expected"], case["reference_artifact"]
                )
                baselines = {}
                for name, applicable in case["baseline_applicability"].items():
                    if not applicable:
                        baselines[name] = {
                            "applicable": False,
                            "reason": case["previous_policy_inapplicable_reason"],
                        }
                        continue
                    baseline = copy.deepcopy(route)
                    baseline["request"]["versions"]["context_revision"] = (
                        protocol["revision"] + ":" + name
                    )
                    # Fixed/default and cheapest remain subject to the same actual feasibility gates.
                    if name == "fixed_default":
                        baseline["inventory"]["candidates"] = [
                            baseline["inventory"]["candidates"][1]
                        ]
                    for row in baseline["inventory"]["candidates"]:
                        row["guidance_options"] = []
                    baseline["request"]["task_id"] = str(uuid5(NAMESPACE_URL, case["id"] + name))
                    baseline["request"]["envelope"]["idempotency_key"] = case["id"] + ":" + name
                    baseline["request"]["envelope"]["request_id"] = baseline["request"]["task_id"]
                    result = app.route(baseline)
                    retrieval = (
                        [
                            resource["id"]
                            for resource in protocol["resources"]
                            if resource["id"] in case["objective"]
                        ]
                        if name == "simple_retrieval"
                        else []
                    )
                    baseline_model = (
                        model
                        if name == "no_guidance"
                        else result.get("execution_plan", {}).get("model_id")
                    )
                    baselines[name] = {
                        "applicable": True,
                        "status": result["status"],
                        "model_id": baseline_model,
                        "guidance": retrieval,
                        "selection_acceptable": selection_ok(case, retrieval, baseline_model),
                        "downstream_quality": None,
                        "missing_reason": "no authorized model execution",
                    }
            except TimeoutError:
                # A call ran past the product's deadline. The case fails; the report is written.
                rows.append(
                    {
                        "case_id": case["id"],
                        "related_group": case["related_group"],
                        "family": case["task_family"],
                        "discovery": None,
                        "decision": None,
                        "selection_acceptable": False,
                        "software_selection_overhead_ms": (time.monotonic() - started) * 1000,
                        "scripted_judgment_calls": observer.calls,
                        "baselines": {},
                        "reference_checks": evaluate_host_artifact(
                            case["task_family"], case["expected"], case["reference_artifact"]
                        ),
                        "actual_outcome": None,
                        "actual_cost": None,
                        "actual_total_time": None,
                        "missing_reason": "a discovery or route call ran past its deadline",
                    }
                )
                continue
            rows.append(
                {
                    "case_id": case["id"],
                    "related_group": case["related_group"],
                    "family": case["task_family"],
                    "discovery": selected,
                    "decision": decision,
                    "selection_acceptable": actual_ok,
                    "software_selection_overhead_ms": elapsed,
                    "scripted_judgment_calls": observer.calls,
                    "baselines": baselines,
                    "reference_checks": independent,
                    "actual_outcome": None,
                    "actual_cost": None,
                    "actual_total_time": None,
                    "missing_reason": "software-only scripted observer and independent reference artifacts",
                }
            )
    # These three are properties of the protocol's own oracle (selection_ok and the artifact
    # checks). The application takes no part in them. They show that the oracle can tell an
    # unsuitable control from an acceptable answer, not that the application rejected one.
    controls = {
        "always_admit_rejected": any(
            not selection_ok(case, [r["id"] for r in protocol["resources"]], "model-cheap")
            for case in protocol["cases"]
        ),
        "all_default_rejected": any(
            not selection_ok(case, [], "model-fast") for case in protocol["cases"]
        ),
        "damaged_artifacts_rejected": all(
            not all(
                evaluate_host_artifact(
                    case["task_family"], case["expected"], case["unacceptable_artifact"]
                ).values()
            )
            for case in protocol["cases"]
        ),
    }
    passed = all(
        row["selection_acceptable"] and all(row["reference_checks"].values()) for row in rows
    ) and all(controls.values())
    return {
        "schema_version": 1,
        "origin": "software_only_scripted_observer",
        "status": "passed" if passed else "failed",
        "protocol_digest": canonical_digest(protocol),
        "performance_claims": "insufficient_evidence",
        "produced_if_gates": [],
        "controls": controls,
        "cases": rows,
    }


SOURCE_PATTERNS = (
    "src/**/*.py",
    "baml_src/**/*.baml",
    "schemas/*.json",
    "scripts/verify_discovery_calibration.py",
    "tests/contracts/fixtures/discovery.json",
    "tests/contracts/fixtures/route-application.json",
    PROTOCOL,
)


def source_files(root=ROOT, globs=SOURCE_PATTERNS):
    return sorted(
        {
            p
            for pattern in globs  # by default this script's own study; another names its files
            for p in root.glob(pattern)
            if "__pycache__" not in p.parts
        }
    )


def source_digest(root=ROOT, globs=SOURCE_PATTERNS):
    # The same tree gives the same digest on every platform: keys use forward slashes, and a
    # checkout's CR LF line endings count as LF.
    return canonical_digest(
        {
            source_key(p.relative_to(root)): hashlib.sha256(
                p.read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for p in source_files(root, globs)
        }
    )


def source_key(relative):
    """A source path's key, for a pure path of any platform."""
    return relative.as_posix()


def untracked_source_errors(root=ROOT, globs=SOURCE_PATTERNS):
    """Name the files the source digest counts and this repository's Git index does not hold.

    That includes ignored files and files of a repository nested in this one. The digest counts
    them because Python would import them. Another checkout may not have them, and would refuse a
    digest made with them. A tree that is not a Git checkout has no answer.
    """
    if not (root / ".git").exists():
        return []
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
        )
    except OSError, subprocess.CalledProcessError:
        return ["untracked source files cannot be listed"]
    tracked = {os.fsdecode(name) for name in listed.stdout.split(b"\0")}
    names = sorted({source_key(p.relative_to(root)) for p in source_files(root, globs)} - tracked)
    if not names:
        return []
    return ["untracked files counted in the source digest: " + ", ".join(names)]


def finite(value, lower=0, upper=float("inf")):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and lower <= value <= upper
    except OverflowError:
        # JSON allows an integer too large for a float. It is not a usable measurement.
        return False


def calibration_errors(protocol):
    errors = []
    for family, settings in protocol["calibration"].items():
        if any(value is None for value in settings.values()):
            errors.append("Q12/Q13 family-specific empirical calibration unresolved")
            continue
        if (
            set(settings)
            != {
                "quality_floor",
                "maximum_quality_loss",
                "practical_equivalence",
                "minimum_pairs",
                "confidence",
                "revision",
                "frozen_at",
            }
            or any(
                not finite(settings[key], 0, 1)
                for key in ("quality_floor", "maximum_quality_loss", "practical_equivalence")
            )
            or not finite(settings["confidence"], 0.500000001, 0.999999999)
            or type(settings["minimum_pairs"]) is not int
            or settings["minimum_pairs"] < 2
            or not isinstance(settings["revision"], str)
            or not settings["revision"]
        ):
            errors.append("invalid preregistered calibration: " + family)
            continue
        try:
            datetime.fromisoformat(settings["frozen_at"])
        except TypeError, ValueError:
            errors.append("invalid preregistered calibration: " + family)
    return sorted(set(errors))


NO_AUTHORITY = "no study authority is accepted by this tree"


def trusted_authority(root=ROOT):
    """The one study authority this tree accepts. It accepts none, and this returns None.

    October's authority expired and its grant is consumed; its terms are not kept here. A new
    study needs a new owner approval and a change to this function, by plan amendment.
    """


class StudyRefusal(ValueError):
    """A study record refused for a reason of its own, reported in place of "malformed"."""


def authority_errors(authority, root=ROOT, dispatch=False):
    expected = trusted_authority(root)
    if expected is None:
        return [NO_AUTHORITY]
    errors = (
        []
        if canonical_digest(authority) == canonical_digest(expected)
        else ["new trusted study authority differs from bounded preview"]
    )
    if dispatch and datetime.now(UTC) >= datetime.fromisoformat(expected["expires_at"]):
        errors.append("new study authority expired")
    return errors


# Nothing in a record proves that a provider wrote its receipts: whoever writes the record can
# recompute every digest in it. How to prove it is the owner's to choose and is open; until then
# every record is refused for this.
UNAUTHENTICATED = "provider receipts are not authenticated: nothing proves a provider wrote them"


def clock_errors(frozen, authority, controller):
    """Check a record's own times against its authority and the clock.

    A study that ran inside its authority's time stays checkable after the authority expires.
    """
    errors = []
    epoch, millisecond = datetime.fromtimestamp(0, UTC), timedelta(milliseconds=1)
    exposed = datetime.fromisoformat(frozen["exposed_at"])
    expires = datetime.fromisoformat(authority["expires_at"])
    now = datetime.now(UTC)
    if exposed > now:
        errors.append("study exposure is later than the clock")
    if exposed >= expires:
        errors.append("study exposed after its authority expired")
    exposed_ms = (exposed - epoch) // millisecond
    allowed_ms = authority["whole_study_deadline_ms"]
    # The driver reads its clock for the deadline just before the exposure, in milliseconds
    # rounded as a float: allow the one millisecond that rounding can add.
    if not exposed_ms < frozen["deadline_ms"] <= exposed_ms + allowed_ms + 1:
        errors.append("study deadline does not follow from its exposure and authority")
    # The first millisecond at which no reservation can have been made: the study's deadline, its
    # authority's expiry or the one after the present.
    end = min(
        frozen["deadline_ms"],
        (expires - epoch) // millisecond,
        (now - epoch) // millisecond + 1,
    )
    if any(
        not exposed_ms <= value["record"]["admitted_at_ms"] < end for value in controller.values()
    ):
        errors.append("provider reservation outside the study's authorized time")
    return errors


def write_artifact(directory, name, value):
    path = directory / name
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, indent=2, allow_nan=False) + "\n")
    return {"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def read_artifact(directory, reference):
    path = (directory / reference["path"]).resolve()
    if not path.is_relative_to(directory.resolve()) or path.is_symlink():
        raise StudyRefusal("artifact outside immutable study")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != reference["sha256"]:
        raise StudyRefusal("changed immutable artifact")
    return json.loads(data)


def metric(measurements, name):
    values = [
        row["measurement_value"]
        for row in measurements
        if row["metric_id"] == name and row["counting_semantics"] == "disjoint"
    ]
    if not values or any(row["kind"] != "known" for row in values):
        return None
    return sum(row["value"] for row in values)


def objective_duration(discovery, routing, execution, grading):
    return sum((discovery, routing, execution, grading))


def telemetry_errors(value):
    keys = {"discovery", "routing", "execution", "grading", "total", "raw_cost", "tokens"}
    if set(value) != keys or any(not finite(value[key]) for key in keys - {"tokens"}):
        return ["required objective telemetry unknown or invalid"]
    try:
        duration = objective_duration(
            *(value[key] for key in ("discovery", "routing", "execution", "grading"))
        )
    except OverflowError:
        # Durations too large to add as floats are not usable measurements.
        return ["required objective telemetry unknown or invalid"]
    if value["total"] < duration:
        return ["omitted overhead"]
    tokens = value["tokens"]
    if not isinstance(tokens, dict) or set(tokens) != {"input", "output", "cached_input"}:
        return ["token telemetry missing"]
    for counter in tokens.values():
        if not isinstance(counter, dict) or not (
            set(counter) == {"value"}
            and type(counter["value"]) is int
            and counter["value"] >= 0
            or set(counter) == {"missing_reason"}
            and counter["missing_reason"] in {"not_reported", "incomplete"}
        ):
            return ["invalid token telemetry"]
    if (
        all("value" in tokens[k] for k in ("input", "cached_input"))
        and tokens["cached_input"]["value"] > tokens["input"]["value"]
    ):
        return ["invalid cached token subset"]
    return []


def objective_tokens(candidate, judgments):
    counters = {}
    for name, metric_id in (
        ("input", "input_tokens"),
        ("output", "output_tokens"),
        ("cached_input", "cached_input_tokens"),
    ):
        values = []
        for observations, observed_metric in [
            (candidate, metric_id),
            *((judgment, "routing_" + metric_id) for judgment in judgments),
        ]:
            matches = [
                row["measurement_value"]
                for row in observations
                if row["metric_id"] == observed_metric
            ]
            value = (
                sum(row["value"] for row in matches)
                if matches and all(row["kind"] == "known" for row in matches)
                else None
            )
            values.append(value)
        if any(value is None for value in values):
            counters[name] = {"missing_reason": "not_reported"}
            continue
        try:
            counters[name] = {"value": int(sum(values))}
        except OverflowError as error:
            # A sum that cannot be made an integer is refused, as other invalid values are.
            raise ValueError("token counts too large to add") from error
    return counters


def independent_checks(case, grading):
    artifact = grading["artifact"]
    if artifact is None:
        return {}
    checks = evaluate_host_artifact(case["task_family"], case["expected"], artifact)
    if case["task_family"] == "implementation":
        checks["inputs_unchanged"] = grading["runtime"].get("inputs_unchanged") is True
    return checks


def paired_analysis(rows, protocol):
    result, errors = {}, []
    for family, settings in protocol["calibration"].items():
        family_rows = [row for row in rows if row["family"] == family]
        summaries = {}
        for name in BASELINES:
            pairs = [row for row in family_rows if name in row["arms"]]
            groups = {}
            for row in pairs:
                actual, baseline = row["arms"]["actual_discovery_route"], row["arms"][name]
                if not finite(actual["quality"], 0, 1) or not finite(baseline["quality"], 0, 1):
                    errors.append("paired outcome unknown")
                    continue
                if any(
                    baseline["critical_checks"].get(key) is True
                    and actual["critical_checks"].get(key) is False
                    for key in baseline["critical_checks"]
                ):
                    errors.append("additional measured critical failure: " + family + "/" + name)
                groups.setdefault(row["related_group"], []).append(
                    (
                        actual["quality"],
                        baseline["quality"] - actual["quality"],
                        actual["measurements"]["raw_cost"] - baseline["measurements"]["raw_cost"]
                        if all(
                            finite(arm["measurements"]["raw_cost"]) for arm in (actual, baseline)
                        )
                        else None,
                        actual["measurements"]["total"] - baseline["measurements"]["total"]
                        if all(finite(arm["measurements"]["total"]) for arm in (actual, baseline))
                        else None,
                    )
                )
            means = [
                tuple(
                    sum(pair[index] for pair in group) / len(group)
                    if all(pair[index] is not None for pair in group)
                    else None
                    for index in range(4)
                )
                for group in groups.values()
            ]
            count = len(means)
            summary = {
                "paired_cases": len(pairs),
                "independent_groups": count,
                "unknown_pairs": len(pairs) - sum(len(group) for group in groups.values()),
                "quality_lower_bound": None,
                "quality_loss_upper_bound": None,
                "cost_difference": None,
                "total_time_difference": None,
                "status": "insufficient_evidence",
            }
            if (
                count
                and not any(value is None for value in settings.values())
                and not calibration_errors(protocol)
            ):
                radius = math.sqrt(math.log(2 / (1 - settings["confidence"])) / (2 * count))
                summary.update(
                    quality_lower_bound=max(0, sum(v[0] for v in means) / count - radius),
                    quality_loss_upper_bound=min(1, sum(v[1] for v in means) / count + 2 * radius),
                    cost_difference=sum(v[2] for v in means) / count
                    if all(v[2] is not None for v in means)
                    else None,
                    total_time_difference=sum(v[3] for v in means) / count
                    if all(v[3] is not None for v in means)
                    else None,
                )
                if count < settings["minimum_pairs"]:
                    errors.append("family/group sample floor unmet: " + family + "/" + name)
                elif summary["quality_lower_bound"] < settings["quality_floor"] or summary[
                    "quality_loss_upper_bound"
                ] > min(settings["maximum_quality_loss"], settings["practical_equivalence"]):
                    errors.append(
                        "preregistered paired quality tolerance not established: "
                        + family
                        + "/"
                        + name
                    )
                else:
                    summary["status"] = "within_preregistered_tolerance"
            summaries[name] = summary
        result[family] = summaries
    return result, sorted(set(errors))


def configured_worker_errors(job, record, authority, protocol):
    from jevdrill.integrations.development import DevelopmentModel

    models = job["frozen_inputs"]["models"]
    plans = job["experiment"]["candidate_plans"]
    resources = {resource["id"]: resource for resource in protocol["resources"]}
    prompts, errors, reserved = [], [], 0
    for plan, profile in zip(plans, models, strict=True):
        revision = plan["resolved_model_revision"]
        if (
            revision not in authority["candidate_revisions"]
            or profile["model_revision"] != revision
            or profile["input_limit"] != 1047576
            or profile["output_limit"] != 512
            or profile["input_rate"] != (".40" if "mini" in revision else ".10")
            or profile["output_rate"] != ("1.60" if "mini" in revision else ".40")
            or profile["request_bytes_limit"] != 8192
            or profile["request_timeout_ms"] != (8000 if "mini" in revision else 30000)
        ):
            errors.append("provider profile differs from frozen official bounded configuration")
        reserved += DevelopmentModel(**profile).bound(
            record["admitted_at_ms"], record["deadline_ms"]
        )
        instructions = []
        for guidance in plan["required_guidance"] + plan["optional_guidance"]:
            resource = resources[guidance["resource_id"]]
            if (
                hashlib.sha256(resource["instructions"].encode()).hexdigest()
                != guidance["content_hash"]
            ):
                errors.append("executed guidance content differs from frozen public corpus")
            instructions.append(resource["instructions"])
        prompts.append(
            job["frozen_inputs"]["case"]["prompt"]
            + ("\nAuthorized guidance:\n" + "\n".join(instructions) if instructions else "")
        )
    expected = canonical_digest(
        {
            "case": job["frozen_inputs"]["case"],
            "profiles": models,
            "image": authority["image_id"],
            "url": "https://api.openai.com/v1",
            "execution_mode": "deferred",
            "prompts": prompts,
        }
    )
    if job["config"] != expected:
        errors.append("execution endpoint/configuration differs from trusted official adapter")
    if reserved != record["reserved_microusd"]:
        errors.append("provider full-context reservation differs from conservative ledger")
    return errors


def validate_study(study, protocol, authority=None, root=ROOT):
    """Missing authority/telemetry is an incomplete study, never a synthetic pass."""
    errors = []
    if authority is None:
        return ["new study authority missing"]
    errors.extend(calibration_errors(protocol))
    try:
        # Inside the try: an authority whose values cannot be digested is a malformed study.
        errors.extend(authority_errors(authority, root))
        # The directory is checked before anything is read from it.
        directory = root / "evidence/EXPERIMENT/studies" / study["study_id"]
        if directory.name != authority["study_id"] or not directory.resolve().is_relative_to(
            (root / "evidence/EXPERIMENT/studies").resolve()
        ):
            raise StudyRefusal("study directory outside authoritative grant")
        frozen = read_artifact(directory, study["artifacts"]["exposure"])
        worker = read_artifact(directory, study["artifacts"]["worker"])
        controller = read_artifact(directory, study["artifacts"]["controller"])
        judgments = read_artifact(directory, study["artifacts"]["judgments"])
        expected_judge = canonical_digest(
            {
                "scope": authority["scope"] | {"operation": "route"},
                "authorization_revision": authority["authorization_revision"],
                "model": "jev-1.13.0",
                "context": 65536,
                "rate": "0.042/M",
                "output_rate": "0",
                "max_calls": authority["max_judgment_calls"],
                "total_spend_microusd": authority["judgment_spend_microusd"],
                "deadline_ms": frozen["deadline_ms"],
                "endpoint": "https://api.typesafe.ai/v1",
                "receive_bytes": 65536,
                "request_bytes": 8192,
                "retries": 0,
                **development_judgment_template_binding(),
            }
        )
        if judgments["revision"] != expected_judge:
            errors.append("navigation endpoint/configuration differs from trusted official adapter")
        lineage = read_artifact(directory, study["artifacts"]["lineage"])
        errors.append(UNAUTHENTICATED)
        errors.extend(clock_errors(frozen, authority, controller))
        charged_judgments, used_plans = set(), set()
        current_source = source_digest(root)
        if (
            frozen["authority"] != authority
            or frozen["protocol"] != protocol
            or frozen["source_digest"] != current_source
        ):
            errors.append("immutable exposure/source/grant mismatch")
        if study["source_digest"] != current_source:
            errors.append("study source changed")
        if {frozen["source_digest"], study["source_digest"]} != {current_source}:
            errors.extend(untracked_source_errors(root))
        if (
            study["schema_version"] != 1
            or study["origin"] != "authorized_recorded_development"
            or study["protocol_digest"] != canonical_digest(protocol)
            or study["authority_digest"] != canonical_digest(authority)
            or authority["enabled"] is not True
            or study["promotion_authorized"] is not False
            or study["identities_blinded"] is not True
            or study["holdouts_opened"] is not False
        ):
            errors.append("study provenance or authority mismatch")
        cases = {case["id"]: case for case in protocol["cases"]}
        rows = study["cases"]
        if len(rows) != len(cases) or {row["case_id"] for row in rows} != set(cases):
            errors.append("study membership mismatch")
        for row in rows:
            case = cases[row["case_id"]]
            source_discovery, source_route = inputs(root, protocol, case)
            task_required = {
                ref["resource_id"]: {
                    key: value for key, value in ref.items() if key != "token_count"
                }
                | {"task_id": source_route["request"]["task_id"]}
                for ref in source_discovery["required_guidance"]
                + source_route["request"]["active_guidance"]
            }
            if (
                row["family"] != case["task_family"]
                or row["related_group"] != case["related_group"]
            ):
                errors.append("case family/group mismatch")
            discovery = parse_contract("DiscoveryResult", row["discovery"]).payload()
            decision = parse_contract("RoutingDecision", row["decision"]).payload()
            linked = decision["details"]["discovery_ref"]
            if linked is None or any(linked[key] != discovery["details"][key] for key in linked):
                errors.append("missing authoritative discovery/task lineage")
            if (
                discovery != lineage["discoveries"][discovery["details"]["discovery_id"]]
                or decision != lineage["decisions"][decision["details"]["routing_decision_id"]]
            ):
                errors.append(
                    "actual navigation/task record differs from frozen authoritative lineage"
                )
            plan = decision["execution_plan"]
            if (
                row["applied_configuration_digest"] != canonical_digest(plan)
                or row["routing_decision_id"] != decision["details"]["routing_decision_id"]
            ):
                errors.append("executed configuration differs from actual route")
            arms = row["arms"]
            expected = {
                name for name, applicable in case["baseline_applicability"].items() if applicable
            } | {"actual_discovery_route"}
            if set(arms) != expected:
                errors.append("missing applicable paired baseline")
            for name, arm in arms.items():
                evidence = read_artifact(directory, arm["artifact"])
                record = evidence["record"]
                job = worker[record["dispatch_token"]]
                stored = controller[record["comparison_experiment_id"]]
                errors.extend(configured_worker_errors(job, record, authority, protocol))
                if (
                    stored["record"] != record
                    or job["record"]["dispatch_token"] != record["dispatch_token"]
                    or job["experiment"] != stored["experiment"]
                    or job["record"]["experiment_digest"] != canonical_digest(stored["experiment"])
                    or not job["cleanup"]
                    or job["state"] != "completed"
                ):
                    errors.append("missing authoritative executed reservation/provider binding")
                configuration = next(
                    (
                        value
                        for value in stored["experiment"]["candidate_plans"]
                        if canonical_digest(value) == arm["configuration_digest"]
                    ),
                    None,
                )
                if configuration is None:
                    # A digest that matches no stored plan: this arm is not checked further.
                    errors.append("immutable configuration/provider/grading mismatch")
                    if name == "actual_discovery_route":
                        errors.append("actual arm configuration unlinked")
                    continue
                observation = next(
                    value
                    for value in job["observations"]
                    if value["execution_plan_id"] == configuration["execution_plan_id"]
                )
                arm_decision = evidence["decision"]
                if (
                    arm_decision
                    != lineage["decisions"][arm_decision["details"]["routing_decision_id"]]
                    or arm_decision["execution_plan"] != configuration
                ):
                    errors.append(
                        "baseline configuration differs from its authoritative task route"
                    )
                identity = (record["dispatch_token"], configuration["execution_plan_id"])
                if identity in used_plans:
                    errors.append("arm output reused or counted twice")
                used_plans.add(identity)
                ids = arm["judgment_call_ids"]
                if ids != evidence["judgment_call_ids"] or charged_judgments.intersection(ids):
                    errors.append("judgment dispatch reused or counted twice")
                charged_judgments.update(ids)
                nav_costs = [
                    metric(judgments["calls"][identity].get("measurements", []), "raw_token_cost")
                    for identity in ids
                ]
                candidate_cost = metric(observation["measurements"], "raw_token_cost")
                expected_cost = (
                    None
                    if candidate_cost is None or any(value is None for value in nav_costs)
                    else candidate_cost + sum(nav_costs)
                )
                if arm["measurements"]["raw_cost"] != expected_cost or any(
                    arm["measurements"][key] != evidence[key + "_ms"]
                    for key in ("discovery", "routing", "execution", "grading")
                ):
                    errors.append("objective cost/time differs from actual recorded measurements")
                if arm["measurements"]["tokens"] != objective_tokens(
                    observation["measurements"],
                    [judgments["calls"][identity].get("measurements", []) for identity in ids],
                ):
                    errors.append(
                        "token counters differ from actual charged candidate/navigation calls"
                    )
                optional = [value["resource_id"] for value in configuration["optional_guidance"]]
                retrieved = [
                    reference(resource)
                    | {
                        "role": "retrieved-" + resource["resource_id"],
                        "admission": resource["admission"],
                        "authority": "public-development-explicit-admission",
                        "task_id": source_route["request"]["task_id"],
                    }
                    for resource in source_discovery["catalog"]["resources"]
                    if resource["resource_id"] in case["objective"]
                ][:2]
                required = [
                    {key: value for key, value in ref.items() if key != "token_count"}
                    for ref in configuration["required_guidance"]
                ]
                if (
                    name
                    in {"fixed_default", "cheapest_feasible", "no_guidance", "simple_retrieval"}
                    and optional
                    or name in {"fixed_default", "cheapest_feasible", "no_guidance"}
                    and required != list(task_required.values())
                    or name == "fixed_default"
                    and configuration["model_id"] != authority["candidate_revisions"][0]
                    or name == "no_guidance"
                    and any(
                        configuration[key] != plan[key] for key in ("model_id", "native_effort")
                    )
                    or name == "simple_retrieval"
                    and required != retrieved
                ):
                    errors.append(
                        "baseline does not implement its preregistered selection condition"
                    )
                if (
                    canonical_digest(configuration) != arm["configuration_digest"]
                    or observation != evidence["provider"]
                    or observation["observed_model"] != configuration["resolved_model_revision"]
                    or observation["output"] != evidence["anonymous_output"]
                    or evidence["grading"]["artifact"] != arm["output"]
                    or evidence["grading"]["output_digest"]
                    != canonical_digest(observation["output"])
                    or arm["quality"] != evidence["grading"]["grade"]["quality"]
                ):
                    errors.append("immutable configuration/provider/grading mismatch")
                if arm["reservation_receipt_digest"] != canonical_digest(record) or arm[
                    "provider_receipt_digest"
                ] != canonical_digest(observation):
                    errors.append("forged provider/reservation receipt")
                errors.extend(telemetry_errors(arm["measurements"]))
                if (
                    arm["independent_grader_revision"] != protocol["evaluator_revision"]
                    or arm["rubric_revision"] != protocol["rubric_revision"]
                    or arm["related_group"] != case["related_group"]
                    or arm["split"] != "development"
                    or arm["execution_origin"] != "bounded_adapter_provider_receipt"
                    or arm["output_digest"] != canonical_digest(arm["output"])
                    or arm["critical_checks"] != independent_checks(case, evidence["grading"])
                    or not arm["reservation_receipt_digest"]
                    or not arm["provider_receipt_digest"]
                ):
                    errors.append("missing independent execution/outcome provenance")
                measurements = arm["measurements"]
                if set(measurements) != {
                    "discovery",
                    "routing",
                    "execution",
                    "grading",
                    "total",
                    "raw_cost",
                    "tokens",
                }:
                    errors.append("missing total selection overhead or objective telemetry")
                elif any(
                    measurements[key] is None
                    for key in ("discovery", "routing", "execution", "grading", "total", "raw_cost")
                ):
                    errors.append("required objective telemetry unknown")
                elif measurements["total"] < objective_duration(
                    *(measurements[key] for key in ("discovery", "routing", "execution", "grading"))
                ):
                    errors.append("omitted overhead")
                if name == "actual_discovery_route" and arm[
                    "configuration_digest"
                ] != canonical_digest(plan):
                    errors.append("actual arm configuration unlinked")
            if (
                row["exposure_receipt_digest"] != canonical_digest(frozen)
                or row["judgment_configuration_digest"] != judgments["revision"]
            ):
                errors.append("unbound exposure/navigation configuration")
            if (
                not row["exposure_receipt_digest"]
                or not row["judgment_configuration_digest"]
                or row["judgment_origin"] == "scripted"
            ):
                errors.append("unverified actual navigation or exposure")
        expected_judgments = judgments["calls"]
        if charged_judgments != set(expected_judgments):
            errors.append("navigation calls omitted from total objective overhead/cost")
        if used_plans != {
            (token, plan["execution_plan_id"])
            for token, value in worker.items()
            for plan in value.get("experiment", {}).get("candidate_plans", [])
        }:
            errors.append("candidate calls omitted from paired outcomes")
        actual_reservations = sum(
            value["record"]["reserved_microusd"] for value in controller.values()
        )
        ledger = study["reservation_ledger"]
        if (
            ledger["candidate_attempts"]
            != sum(len(value["experiment"]["candidate_plans"]) for value in controller.values())
            or ledger["judgment_attempts"] != len(expected_judgments)
            or ledger["reserved_microusd"]
            != actual_reservations
            + sum(value["reserved_microusd"] for value in expected_judgments.values())
            or any(
                value["state"] != "completed"
                or value["configuration_digest"] != judgments["revision"]
                or value["model"] != "jev-1.13.0"
                or value["reserved_microusd"] != 2753
                for value in expected_judgments.values()
            )
        ):
            errors.append("unbound whole-study durable ledger")
        analysis, paired_errors = paired_analysis(rows, protocol)
        errors.extend(paired_errors)
        if study["uncertainty_by_family"] != analysis:
            errors.append("uncertainty differs from independently derived paired groups")
        exposed = datetime.fromisoformat(frozen["exposed_at"])
        if not calibration_errors(protocol) and any(
            datetime.fromisoformat(value["frozen_at"]) >= exposed
            for value in protocol["calibration"].values()
        ):
            errors.append("calibration not frozen before exposure")
        if (
            ledger["authority_digest"] != canonical_digest(authority)
            or not finite(ledger["observed_duration_ms"], 0, authority["whole_study_deadline_ms"])
            or ledger["candidate_attempts"] > authority["max_candidate_calls"]
            or ledger["judgment_attempts"] > authority["max_judgment_calls"]
            or ledger["reserved_microusd"] > authority["total_spend_microusd"]
            or ledger["observed_duration_ms"] > authority["whole_study_deadline_ms"]
            or ledger["uncertain_refunded"]
            or not study["uncertainty_by_family"]
        ):
            errors.append("invalid whole-study reservation or uncertainty")
    except StudyRefusal as refusal:
        errors.append(str(refusal))
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        IndexError,
        StopIteration,
        ArithmeticError,
        AttributeError,
        RecursionError,
    ):
        # A record can hold numbers too large to add as floats or to multiply as decimals, or a
        # list where a mapping belongs. All are a malformed record, reported like the others.
        errors.append("malformed or incomplete linked study")
    return sorted(set(errors))


def database_payloads(path, table, key, value):
    with closing(
        sqlite3.connect(f"file:{quote(str(path), safe='/:')}?mode=ro", uri=True)
    ) as database:
        return {
            identity: json.loads(payload)
            for identity, payload in database.execute(f"SELECT {key},{value} FROM {table}")
        }


def require_credential(name, credential):
    """Refuse a credential that is not there. Its lookup's own error text is never repeated."""
    try:
        value = credential()
    except Exception:  # noqa: BLE001 - a host's lookup fails in its own way
        value = None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"study {name} credential missing or empty")


def require_container(container):
    """Run the runner's own runtime check, in a scratch directory, before the grant is used."""
    from jevdrill.integrations.development import DevelopmentRunner

    def unused():
        raise ValueError("the container check needs no credential")

    with tempfile.TemporaryDirectory(prefix="jevdrill-study-check-") as scratch:
        runner = DevelopmentRunner(
            Path(scratch) / "worker.db",
            models={},
            cases={},
            container=container,
            credential=unused,
            authorize=lambda _: False,
        )
        try:
            runner._runtime()
        except ContractError as error:
            raise ValueError(f"study container unavailable: {error}") from None
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"study container unavailable: {type(error).__name__}") from None


def study_inputs(
    root,
    protocol,
    case,
    scope,
    candidates,
    expires_at,
    *,
    judgment_model,
    judgment_context,
    source_version,
    candidate_source,
    verified_at=None,
):
    """One case's discovery and route requests, for the two models a study chooses between."""
    from decimal import Decimal

    discovery, route = inputs(root, protocol, case)
    for envelope in (discovery["envelope"], route["request"]["envelope"]):
        envelope.update(
            project_id=scope["project_id"],
            workspace_id=scope["workspace_id"],
            harness_id="jevdrill",
            execution_target_id="linux_worker",
        )
    for bundle in (discovery, route):
        bundle["settings_layers"] = [
            {
                "source": "product",
                "values": {
                    "retain_raw_tasks": True,
                    "retain_raw_outputs": True,
                    "local_analysis_enabled": True,
                    "experiment_enabled": True,
                },
            }
        ]
    context, output = candidates["context_tokens"], candidates["output_tokens"]
    judgment_tokens = 32 * judgment_context
    discovery["hard_constraints"]["context_token_limit"] = max(judgment_tokens, context)
    discovery["limits"].update(
        max_calls=32, max_input_tokens=judgment_tokens, output_planning_reservation=0
    )
    discovery["judgment_policy"].update(
        max_calls=32,
        max_input_tokens=judgment_tokens,
        output_planning_reservation=0,
        model_revision=judgment_model,
    )
    route["request"]["hard_constraints"].update(
        context_token_limit=context,
        execution_token_limits={"input_tokens": context, "output_tokens": output},
    )
    route["judgment_policy"] = {
        "enabled": True,
        "cloud_allowed": True,
        "max_calls": 32,
        "max_candidates": 32,
        "max_input_tokens": judgment_tokens,
        "max_output_tokens": 64,
        "spending_ceiling": None,
        "rates": None,
        "model_revision": judgment_model,
        "function_revision": JUDGMENT_FUNCTION_REVISION,
        "token_counter_revision": "utf8-bytes-upper-bound-v1",
    }
    route["completion_time_limit_ms"] = case["study_completion_time_limit_ms"]
    route["inventory"].update(
        target="linux_worker", source_version=source_version, expires_at=expires_at
    )
    described = (candidates["cheapest"], candidates["fixed_default"])
    for candidate, model in zip(route["inventory"]["candidates"], described, strict=True):
        candidate.update(
            model_id=model["model"],
            resolved_model_revision=model["model"],
            provider="openai",
            access_route="baml_development",
            local=False,
            context_token_limit=context,
            output_token_limit=output,
            execution_token_limits={"input_tokens": context, "output_tokens": output},
            source=candidate_source,
            quality_sufficient=None,
            completion_time_ms=model["completion_time_ms"],
            evidence_strength="unknown",
            evidence_refs=[],
            verified_at=verified_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            expires_at=expires_at,
        )
        candidate["rates"].update(
            input_rate=format(Decimal(model["input_rate"]).scaleb(-6), "f"),
            output_rate=format(Decimal(model["output_rate"]).scaleb(-6), "f"),
            revision=candidates["rate_revision"],
            expires_at=expires_at,
        )
    return discovery, route


def offer_selected_guidance(discovery, route, selected):
    """Offer routing the guidance that discovery selected, and no other."""
    selected_ids = {resource["resource_id"] for resource in selected["details"]["guidance_refs"]}
    for candidate in route["inventory"]["candidates"]:
        candidate["guidance_options"] = [
            reference(resource)
            | {
                "role": "optional-" + resource["resource_id"],
                "admission": resource["admission"],
                "authority": "public-development-explicit-admission",
                "task_id": route["request"]["task_id"],
                "token_count": None,
            }
            for resource in discovery["catalog"]["resources"]
            if resource["resource_id"] in selected_ids
        ]


def baseline_inputs(protocol, case, name, discovery, route, decision):
    """The route request of one baseline, beside the case's own ready decision."""
    baseline = copy.deepcopy(route)
    baseline["request"]["versions"]["context_revision"] = protocol["revision"] + ":" + name
    baseline["request"]["envelope"].update(
        request_id=str(uuid5(NAMESPACE_URL, case["id"] + name)),
        idempotency_key=case["id"] + ":" + name,
    )
    if name == "fixed_default":
        baseline["inventory"]["candidates"] = [baseline["inventory"]["candidates"][1]]
    if name == "no_guidance":
        baseline["inventory"]["candidates"] = [
            candidate
            for candidate in baseline["inventory"]["candidates"]
            if candidate["model_id"] == decision["execution_plan"]["model_id"]
        ]
    baseline["request"]["active_guidance"] = copy.deepcopy(
        decision["execution_plan"]["required_guidance"]
    )
    if name == "simple_retrieval":
        baseline["request"]["active_guidance"] = [
            reference(resource)
            | {
                "role": "retrieved-" + resource["resource_id"],
                "admission": resource["admission"],
                "authority": "public-development-explicit-admission",
                "task_id": route["request"]["task_id"],
                "token_count": None,
            }
            for resource in discovery["catalog"]["resources"]
            if resource["resource_id"] in case["objective"]
        ][:2]
    for candidate in baseline["inventory"]["candidates"]:
        candidate["guidance_options"] = []
    return baseline


def run_authorized_study(authority_path, root=ROOT, *, candidate_credential, judgment_credential):
    """Explicit future-grant driver. Never invoked by offline/native verification."""
    if trusted_authority(root) is None:
        # Before the file is read, a credential is read, a directory is made or a request is sent.
        raise ValueError(NO_AUTHORITY)
    from jevdrill.experiments import Experiments
    from jevdrill.integrations.development import (
        DevelopmentJudge,
        DevelopmentModel,
        DevelopmentRunner,
        IndependentDevelopmentGrader,
    )
    from jevdrill.integrations.experiments import RestrictedContainerRunner
    from jevdrill.settings import resolve_settings

    authority = json.loads(authority_path.read_text())
    errors = authority_errors(authority, root, dispatch=True) + untracked_source_errors(root)
    if errors:
        raise ValueError("; ".join(errors))
    protocol = read_protocol(root)
    # Both credentials and the container are checked before the study's directory uses up the grant
    # and before the first provider call. A driver that can dispatch must also refuse to spend while
    # no record can validate. That is owed and not built.
    require_credential("candidate", candidate_credential)
    require_credential("judgment", judgment_credential)
    container = RestrictedContainerRunner(authority["image_id"])
    require_container(container)
    # The checks above take time: the authority may have expired meanwhile.
    errors = authority_errors(authority, root, dispatch=True)
    if errors:
        raise ValueError("; ".join(errors))
    directory = root / "evidence/EXPERIMENT/studies" / authority["study_id"]
    directory.mkdir(parents=True, exist_ok=False)  # A used or uncertain grant is never resumed.
    started, observed_clock = time.monotonic(), [int(time.time() * 1000)]
    deadline_ms = observed_clock[0] + authority["whole_study_deadline_ms"]
    frozen = {
        "authority": authority,
        "protocol": protocol,
        "source_digest": source_digest(root),
        "exposed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "deadline_ms": deadline_ms,
    }
    artifacts = {"exposure": write_artifact(directory, "exposure.json", frozen)}
    scope = authority["scope"] | {"operation": "route"}

    def allowed(operation):
        now = int(time.time() * 1000)
        if now < observed_clock[0]:
            return False
        observed_clock[0] = now
        return (
            now < deadline_ms
            and json.loads(authority_path.read_text()) == authority
            and not authority_errors(authority, root, dispatch=True)
            and operation in authority["operations"]
        )

    judge = DevelopmentJudge(
        directory / "judgments.db",
        scope=scope,
        authorization_revision=authority["authorization_revision"],
        max_calls=authority["max_judgment_calls"],
        total_spend_microusd=authority["judgment_spend_microusd"],
        deadline_ms=deadline_ms,
        credential=judgment_credential,
        authorize=lambda request: (
            all(request[key] == scope[key] for key in ("project_id", "workspace_id", "producer"))
            and allowed(request["operation"])
        ),
    )
    store = SQLiteStorage(directory / "controller.db")
    app = Application(store, judgments=judge, discovery_judgments=judge)
    now = int(time.time() * 1000)
    expiry = int(datetime.fromisoformat(authority["expires_at"]).timestamp() * 1000)
    models = {
        revision: DevelopmentModel(
            revision,
            1047576,
            512,
            ".40" if "mini" in revision else ".10",
            "1.60" if "mini" in revision else ".40",
            "official-openai-20261009",
            now,
            expiry,
            request_timeout_ms=8000 if "mini" in revision else 30000,
        )
        for revision in authority["candidate_revisions"]
    }
    cases, grading_cases = {}, {}
    for case in protocol["cases"]:
        common = {
            "prompt": case["task_prompt"],
            "evaluator_ref": protocol["evaluator_revision"],
            "rubric_revision": protocol["rubric_revision"],
        }
        if case["task_family"] == "implementation":
            cases[case["id"]] = common | {
                "inputs": case["inputs"],
                "expected_answers": case["expected"]["results"],
            }
            grading_cases[case["id"]] = {
                "inputs": case["inputs"],
                "expected_answers": case["expected"]["results"],
            }
        else:
            cases[case["id"]] = common | {
                "task_family": case["task_family"],
                "expected": case["expected"],
            }
            grading_cases[case["id"]] = {
                "task_family": case["task_family"],
                "expected": case["expected"],
            }
    limits = {
        "max_candidates": 5,
        "max_concurrency": 1,
        "max_duration_ms": 120000,
        "cpu_limit": 2,
        "memory_limit_bytes": 2147483648,
        "per_experiment_spend": {"amount": "2.09925", "currency": "USD"},
        "daily_spend": {"amount": "26", "currency": "USD"},
    }
    task_ids = [
        str(uuid5(NAMESPACE_URL, protocol["revision"] + case["id"])) for case in protocol["cases"]
    ]
    grant = {
        "schema_version": "1",
        "authorization_revision": authority["authorization_revision"],
        "scope": scope,
        "enabled": True,
        "task_ids": task_ids,
        "allowed_providers": ["openai"],
        "allowed_harnesses": ["jevdrill"],
        "allowed_execution_paths": ["internal"],
        "allowed_isolation_refs": [container.image_id],
        "background_allowed": False,
        "local_only": False,
        "expires_at": authority["expires_at"],
        "limits": limits,
        "total_spend_microusd": authority["candidate_spend_microusd"],
    }
    service = Experiments(
        store,
        lambda request: grant if request == scope and allowed("experiment") else None,
        settings=lambda _: resolve_settings([("product", {"experiment_enabled": True})]),
    )
    runner = DevelopmentRunner(
        directory / "worker.db",
        models=models,
        cases=cases,
        container=container,
        credential=candidate_credential,
        authorize=lambda record: (
            allowed("experiment") and service.authorize_dispatch(scope, record)
        ),
    )
    service.runner = runner
    grader = IndependentDevelopmentGrader(
        cases=grading_cases,
        container=container,
        lock_path=directory / "grading.lock",
        duration_ms=30000,
        authorize=lambda key: key in grading_cases and allowed("experiment"),
    )
    rows, lineage = [], {"decisions": {}, "discoveries": {}}
    failure = None
    try:
        for case in protocol["cases"]:
            if not allowed("discover"):
                raise ValueError("study authority/deadline no longer current")
            case_started = time.monotonic()
            discovery, route = study_inputs(
                root,
                protocol,
                case,
                scope,
                {
                    "rate_revision": "official-openai-20261009",
                    "context_tokens": 1047576,
                    "output_tokens": 512,
                    "fixed_default": {
                        "model": authority["candidate_revisions"][0],
                        "input_rate": ".40",
                        "output_rate": "1.60",
                        "completion_time_ms": 8000,
                    },
                    "cheapest": {
                        "model": authority["candidate_revisions"][1],
                        "input_rate": ".10",
                        "output_rate": ".40",
                        "completion_time_ms": 30000,
                    },
                },
                authority["expires_at"],
                judgment_model="jev-1.13.0",
                judgment_context=65536,
                source_version="official-pinned-development-20261009",
                candidate_source="official-pinned-development-profile-20261009",
            )
            store.deadline = time.monotonic() + max(
                0, (deadline_ms - int(time.time() * 1000)) / 1000
            )
            runner.guidance.update(
                {
                    (resource["resource_id"], resource["revision"]): resource
                    for resource in discovery["catalog"]["resources"]
                }
            )
            before_calls = set(
                database_payloads(judge.path, "judgment_calls", "identity", "payload")
            )
            before = time.monotonic()
            selected = app.discover(discovery)
            offer_selected_guidance(discovery, route, selected)
            discovery_ms = (time.monotonic() - before) * 1000
            lineage["discoveries"][selected["details"]["discovery_id"]] = selected
            before = time.monotonic()
            decision = app.route(
                {
                    "schema_version": "2",
                    "route_inputs": route,
                    "discovery_ref": {
                        key: selected["details"][key]
                        for key in ("discovery_id", "work_objective_id", "trace_digest")
                    },
                }
            )
            route_ms = (time.monotonic() - before) * 1000
            if decision["status"] != "ready":
                raise ValueError("actual development route incomplete")
            decisions = {"actual_discovery_route": decision}
            navigation_times = {"actual_discovery_route": (discovery_ms, route_ms)}
            arm_calls = {
                "actual_discovery_route": sorted(
                    set(database_payloads(judge.path, "judgment_calls", "identity", "payload"))
                    - before_calls
                )
            }
            for name in ("fixed_default", "cheapest_feasible", "no_guidance", "simple_retrieval"):
                if not case["baseline_applicability"][name]:
                    continue
                baseline = baseline_inputs(protocol, case, name, discovery, route, decision)
                before_calls = set(
                    database_payloads(judge.path, "judgment_calls", "identity", "payload")
                )
                before = time.monotonic()
                decisions[name] = app.route(baseline)
                navigation_times[name] = (0, (time.monotonic() - before) * 1000)
                arm_calls[name] = sorted(
                    set(database_payloads(judge.path, "judgment_calls", "identity", "payload"))
                    - before_calls
                )
                if decisions[name]["status"] != "ready":
                    raise ValueError("applicable baseline incomplete")
            names = sorted(
                decisions, key=lambda name: canonical_digest({"case": case["id"], "arm": name})
            )
            plans = [decisions[name]["execution_plan"] for name in names]
            for result in decisions.values():
                lineage["decisions"][result["details"]["routing_decision_id"]] = result
            experiment_id = str(uuid5(NAMESPACE_URL, authority["study_id"] + case["id"]))
            store.deadline = time.monotonic() + max(
                0,
                min(
                    180 - (time.monotonic() - case_started),
                    (deadline_ms - int(time.time() * 1000)) / 1000,
                ),
            )
            experiment = {
                "schema_version": "1",
                "comparison_experiment_id": experiment_id,
                "task_id": route["request"]["task_id"],
                "context_ref": case["id"],
                "context_hash": canonical_digest(cases[case["id"]]),
                "candidate_plans": plans,
                "optimization_objectives": [route["request"]["optimization_objective"]],
                "assignment_policy": "frozen-anonymous-five-arm-development-v1",
                "assignment_probabilities": {
                    plan["execution_plan_id"]: 1 / len(plans) for plan in plans
                },
                "authorization_revision": None,
                "host_accepted": False,
                "isolation_ref": container.image_id,
                "execution_path": "internal",
                "experiment_state": "proposed",
                "evaluator_ref": protocol["evaluator_revision"],
                "rubric_revision": protocol["rubric_revision"],
                "limits": limits,
            }
            service.handle(
                {
                    "schema_version": "1",
                    "scope": scope,
                    "idempotency_key": case["id"],
                    "action": "propose",
                    "comparison_experiment_id": None,
                    "proposal": {
                        "experiment": experiment,
                        "task_group": case["related_group"],
                        "uncertainty_rank": 1,
                        "benefit_rank": 1,
                        "estimated_cost_microusd": None,
                    },
                }
            )
            request = {
                "schema_version": "1",
                "scope": scope,
                "comparison_experiment_id": experiment_id,
                "action": "admit",
                "background": False,
            }
            admitted = service.execute(request)
            if admitted["status"] != "recorded":
                raise ValueError("bounded admission denied")
            accepted = service.execute(request | {"action": "advance"})["record"]
            before = time.monotonic()
            runner.run(accepted)
            record = service.execute(request | {"action": "advance"})["record"]
            execution_ms = (time.monotonic() - before) * 1000
            observations = runner.retained_observations(record)["observations"]
            if len(observations) != len(plans) or record["execution_status"] != "completed":
                raise ValueError("bounded candidate comparison incomplete")
            grading, grading_ms = [], []
            for offset in range(0, len(observations), 2):
                outputs = [item["output"] for item in observations[offset : offset + 2]]
                count = len(outputs)
                before = time.monotonic()
                grader.duration_ms = min(
                    30000,
                    int(
                        max(
                            0,
                            min(
                                180 - (time.monotonic() - case_started),
                                (deadline_ms - int(time.time() * 1000)) / 1000,
                            ),
                        )
                        * 1000
                    ),
                )
                if grader.duration_ms <= 0:
                    raise ValueError("case/study grading deadline reached")
                grader.grade(case["id"], outputs + [None] * (2 - count))
                duration = (time.monotonic() - before) * 1000
                grading.extend(copy.deepcopy(grader.last_artifacts[:count]))
                grading_ms.extend([duration / count] * count)
            arms = {}
            call_receipts = database_payloads(judge.path, "judgment_calls", "identity", "payload")
            provider_durations = [
                metric(observation["measurements"], "completion_time_ms")
                for observation in observations
            ]
            extra_execution_ms = max(
                0, execution_ms - sum(value or 0 for value in provider_durations)
            ) / len(plans)
            for name, plan, observation, grade, elapsed in zip(
                names, plans, observations, grading, grading_ms, strict=True
            ):
                disc_ms, routing_ms = navigation_times[name]
                evidence = {
                    "record": record,
                    "provider": observation,
                    "anonymous_output": observation["output"],
                    "grading": grade,
                    "decision": decisions[name],
                    "discovery_ms": disc_ms,
                    "routing_ms": routing_ms,
                    "grading_ms": elapsed,
                    "execution_ms": metric(observation["measurements"], "completion_time_ms")
                    + extra_execution_ms,
                    "judgment_call_ids": arm_calls[name],
                }
                artifact = write_artifact(directory, case["id"] + "-" + name + ".json", evidence)
                actual_execution = evidence["execution_ms"]
                nav_metrics = [
                    call_receipts[identity]["measurements"] for identity in arm_calls[name]
                ]
                tokens = objective_tokens(observation["measurements"], nav_metrics)
                nav_cost = (
                    None
                    if any(metric(measured, "raw_token_cost") is None for measured in nav_metrics)
                    else sum(metric(measured, "raw_token_cost") for measured in nav_metrics)
                )
                provider_cost = metric(observation["measurements"], "raw_token_cost")
                total = (
                    None
                    if actual_execution is None
                    else objective_duration(disc_ms, routing_ms, actual_execution, elapsed)
                )
                arms[name] = {
                    "independent_grader_revision": protocol["evaluator_revision"],
                    "rubric_revision": protocol["rubric_revision"],
                    "related_group": case["related_group"],
                    "split": "development",
                    "execution_origin": "bounded_adapter_provider_receipt",
                    "output": grade["artifact"],
                    "output_digest": canonical_digest(grade["artifact"]),
                    "quality": grade["grade"]["quality"],
                    "critical_checks": independent_checks(case, grade),
                    "reservation_receipt_digest": canonical_digest(record),
                    "provider_receipt_digest": canonical_digest(observation),
                    "configuration_digest": canonical_digest(plan),
                    "artifact": artifact,
                    "judgment_call_ids": arm_calls[name],
                    "measurements": {
                        "discovery": disc_ms,
                        "routing": routing_ms,
                        "execution": actual_execution,
                        "grading": elapsed,
                        "total": total,
                        "raw_cost": None
                        if nav_cost is None or provider_cost is None
                        else provider_cost + nav_cost,
                        "tokens": tokens,
                    },
                }
            rows.append(
                {
                    "case_id": case["id"],
                    "family": case["task_family"],
                    "related_group": case["related_group"],
                    "discovery": selected,
                    "decision": decision,
                    "routing_decision_id": decision["details"]["routing_decision_id"],
                    "applied_configuration_digest": canonical_digest(decision["execution_plan"]),
                    "arms": arms,
                    "exposure_receipt_digest": canonical_digest(frozen),
                    "judgment_configuration_digest": judge.revision,
                    "judgment_origin": "bounded_model_adapter",
                    "elapsed_ms": (time.monotonic() - case_started) * 1000,
                    "worker_and_cleanup_ms": execution_ms,
                }
            )
            if (
                paired_analysis(rows, protocol)[1]
                or (time.monotonic() - case_started) * 1000 > 180000
            ):
                raise ValueError("critical/unknown evidence or case limit reached")
    except (ValueError, OSError, KeyError, TypeError) as error:
        failure = type(error).__name__  # Provider/credential exception text is never recorded.
    finally:
        worker = database_payloads(runner.path, "development_runs", "token", "payload")
        controller = database_payloads(store.path, "experiment_executions", "identity", "payload")
        calls = database_payloads(judge.path, "judgment_calls", "identity", "payload")
        artifacts.update(
            worker=write_artifact(directory, "worker.json", worker),
            controller=write_artifact(directory, "controller.json", controller),
            judgments=write_artifact(
                directory, "judgments.json", {"revision": judge.revision, "calls": calls}
            ),
            lineage=write_artifact(directory, "lineage.json", lineage),
        )
        study = {
            "schema_version": 1,
            "study_id": authority["study_id"],
            "origin": "authorized_recorded_development",
            "source_digest": frozen["source_digest"],
            "protocol_digest": canonical_digest(protocol),
            "authority_digest": canonical_digest(authority),
            "promotion_authorized": False,
            "identities_blinded": True,
            "holdouts_opened": False,
            "cases": rows,
            "artifacts": artifacts,
            "uncertainty_by_family": paired_analysis(rows, protocol)[0],
            "failure": failure,
            "reservation_ledger": {
                "authority_digest": canonical_digest(authority),
                "candidate_attempts": sum(
                    len(value["experiment"]["candidate_plans"]) for value in controller.values()
                ),
                "judgment_attempts": len(calls),
                "reserved_microusd": sum(
                    value["record"]["reserved_microusd"] for value in controller.values()
                )
                + sum(value["reserved_microusd"] for value in calls.values()),
                "observed_duration_ms": (time.monotonic() - started) * 1000,
                "uncertain_refunded": False,
            },
        }
        write_artifact(directory, "study.json", study)
    return study


def read_json(path, name):
    """A file's JSON value and no error, or None and the reason it cannot be read."""
    try:
        return json.loads(path.read_text(encoding="utf-8")), []
    except OSError, ValueError, RecursionError:
        return None, [f"study {name} file cannot be read as JSON"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline-only", action="store_true")
    parser.add_argument("--study", type=Path)
    parser.add_argument("--run-authorized-study", type=Path)
    args = parser.parse_args()
    if args.run_authorized_study is not None:
        report = run_authorized_study(
            args.run_authorized_study,
            candidate_credential=lambda: os.environ["OPENAI_API_KEY"],
            judgment_credential=lambda: os.environ["TYPESAFE_API_KEY"],
        )
        print(
            json.dumps(
                {
                    "study_id": report["study_id"],
                    "failure": report["failure"],
                    "status": "recorded_development_only",
                }
            )
        )
        return int(report["failure"] is not None)
    if args.offline_only:
        report = offline()
        output = ROOT / "evidence/EXPERIMENT/discovery-offline.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({key: value for key, value in report.items() if key != "cases"}))
        return int(report["status"] != "passed")
    if args.study is None:
        parser.error("Use --offline-only or provide a separately authorized --study receipt")
    authority_path = ROOT / "evidence/EXPERIMENT/study-authorization.json"
    authority, errors = (
        read_json(authority_path, "authority") if authority_path.is_file() else (None, [])
    )
    study, unreadable = read_json(args.study, "record")
    # A record or an authority that cannot be read is the whole answer: nothing is left to check.
    errors = errors + unreadable or validate_study(study, read_protocol(), authority)
    print(json.dumps({"status": "blocked" if errors else "passed", "errors": errors}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
