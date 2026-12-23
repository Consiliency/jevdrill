"""Compare private Jev predictions with original Sol envelopes offline.

    python scripts/catalog_agreement.py --stage j1 --predictions NEW --reference OLD
    # Add --min-support N --min-agreement P to fit on non-holdout content only.

The default holdout is content_sha modulo 5 == 0. Set --holdout-modulus BEFORE
collecting evidence. Fit each decision against its own request layout. Candidate
thresholds are advisory, never approved. Curation confidence remains unset. Fit
uses a fixed decile grid for choices and nouls, maximizing coverage subject to
the requested floors and excluding tied choices. Joint path thresholds maximize
correct memberships, then minimize false inclusions at observed score boundaries.
Use a separate operator review for any v2 policy profiles. Each candidate includes
rules keyed by contributing question IDs, request digests and context modes.
Bands are left inclusive, with 1 in the last band. Wilson intervals are descriptive
and assume independent observations.
Observed floors cover matched holdout rows only. Candidate evidence evaluates
individual decisions without replaying extraction, authorization or fallback.
For J2, optional original envelope checks must be keyed pass/fail labels (or
objects with that status). Applicability gates need explicit applicable/not_applicable
labels. Missing and ambiguous checks never supply labels.

For J1, --reference-taxonomy FILE additionally verifies the original rubric hash
preimage (the queue stores parsed JSON, losing whitespace). For differing taxonomies
supply --crosswalk FILE with reference_sha256, predictions_sha256 (sorted JSON
digests), domain_ids and tasks (one-to-one old ID -> new ID maps, including
unchanged IDs; unknown maps to itself implicitly). Unmapped labels are not negatives.
Only the manifest and its keyed files are read. Source paths, published corrections,
prompts and batch logs are never consulted. Use trusted local snapshot directories.
"""

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import catalog_domain_review as domain
import catalog_review as review

STAGE = "independent_domain_suitability"
BINARY = ("pass", "fail")
COMMON = (
    "enough_context_to_judge",
    "group_fit",
    "reusable_reasoning",
    "explicit_limits",
    "missing_facts",
    "license_evidence",
    "dependency_materials",
    "injection_safe",
    "supported_authority",
    "empirical_test",
)
STATUSES = ("complete", "shadow", "scores_unavailable", "blocked", "failed", "unresolved")
USAGE = (
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "reasoning_tokens",
    "duration_ms",
    "first_output_ms",
)
PINS = review.CALIBRATION_PINS
BINDING = (
    *PINS,
    "source_id",
    "content_sha",
    "metadata_sha256",
    "calibration_sha256",
)
INVALID = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OSError,
    RecursionError,
    OverflowError,
)


def require(condition):
    if not condition:
        raise ValueError("invalid catalog evidence")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def read(path):
    require(not path.is_symlink())
    if not path.exists():
        raise FileNotFoundError
    require(path.is_file())
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(isinstance(data, dict))
    return data


def digest(obj):
    return review.digest(json.dumps(obj, sort_keys=True, allow_nan=False))


def sha(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def numeric(value, limit=2**53 - 1):
    return type(value) in (int, float) and 0 <= value <= limit


def probability(value):
    return numeric(value, 1)


def labels(values):
    require(isinstance(values, list) and all(isinstance(v, str) and v for v in values))
    return set(values)


def check_keys(group):
    if not group:
        return ()
    # The original Sol-only module has no versioned group-specific keys.
    if not hasattr(domain, "jev_checks"):
        return COMMON
    return tuple(k if isinstance(k, str) else k[0] for k in domain.jev_checks(group))


class Catalog:
    def __init__(self, root, stage):
        self.root = root
        self.stage = stage
        self.data = read(root / ("queue.json" if stage == "j1" else "selection.json"))
        tax = self.data["taxonomy"]
        if stage == "j2" and self.data.get("engine") == "jev":
            selection = self.data.copy()
            bound = selection.pop("selection_sha256")
            require(bound == digest(selection))
        self.tax_sha = digest(tax)
        schema = review.schema(tax)
        self.schema_sha = digest(schema)
        self.props = schema["properties"]["reviews"]["items"]["properties"]
        self.parents = {"unknown": "unknown"}
        self.options = {key: self.props[key]["enum"] for key in ("kind", "admission")}
        self.options["root"] = ["unknown"]
        for item in tax["domains"]:
            rid = item["id"]
            self.options["root"].append(rid)
            children = [child["id"] for child in item.get("subdomains", [])]
            if children:
                self.options["specialty:" + rid] = [rid, *children]
            for name in [rid, *children]:
                require(isinstance(name, str) and name and name not in self.parents)
                self.parents[name] = rid
        self.tasks = labels(tax["task_facets"])
        require(len(self.tasks) == len(tax["task_facets"]))
        self.facets = {"task:" + t for t in self.tasks}
        self.facets.update("constraint:" + c for c in labels(tax.get("constraint_facets", [])))
        self.rows = defaultdict(list)
        self.keys = Counter()
        if stage == "j1":
            tasks = ({"row": r, "rubric_sha": self.data["rubric_sha"]} for r in self.data["rows"])
        else:
            require(self.data["stage"] == STAGE and self.data["schema_version"] == 1)
            tasks = self.data["tasks"]
        for task in tasks:
            row = task["row"]
            group = row["review_group"] if stage == "j2" else None
            require(isinstance(row["source_id"], str) and row["source_id"])
            self.rows[row["source_id"], group].append(task)
            if sha(row.get("cache_key")):
                self.keys[row["cache_key"]] += 1

    def rubric(self, task, group):
        rubric = task["rubric_sha"]
        require(sha(rubric))
        if self.stage == "j2":
            require(group in domain.GROUPS and task["rubric"] == domain.domain_rubric(group))
            require(
                rubric
                == review.digest(task["rubric"] + json.dumps(self.data["taxonomy"], sort_keys=True))
            )
        else:
            require(self.data["rubric"] == review.RUBRIC)
        return rubric

    def validate_labels(self, value, full=False):
        require(isinstance(value, dict))
        if full:
            require(set(value) == set(self.props))
            require(probability(value["curation_confidence"]))
            require(isinstance(value["license"], str) and isinstance(value["rationale"], str))
            require(
                isinstance(value["dependencies"], list)
                and all(isinstance(x, str) for x in value["dependencies"])
            )
            require(isinstance(value["evidence"], list) and value["evidence"])
            for item in value["evidence"]:
                require(
                    item["source_id"] == value["source_id"]
                    and isinstance(item["quote"], str)
                    and item["quote"].strip()
                )
        for name in ("kind", "admission"):
            if name in value:
                require(value[name] in self.options[name])
        if "domain_ids" in value:
            require(labels(value["domain_ids"]) <= self.parents.keys())
        if "tasks" in value:
            require(labels(value["tasks"]) <= self.tasks)

    def load(self, task, group, reference):
        row = task["row"]
        key = row["cache_key"]
        require(sha(key) and sha(row["content_sha"]))
        folder = self.root / ("results" if reference else "predictions")
        require(not folder.is_symlink())
        if reference and self.stage == "j1" and row["status"] != "complete":
            raise FileNotFoundError
        record = read(folder / (key + ".json"))
        rubric = self.rubric(task, group)
        model = self.data["model"]
        if reference:
            meta = record["metadata"]
            require(model == meta["model"] == "gpt-6-sol")
            require(meta["rubric_sha"] == rubric and meta["schema_sha256"] == self.schema_sha)
            require(
                meta["exit_code"] == 0
                and meta["source_hashes"][row["source_id"]] == row["content_sha"]
            )
            require(key == review.cache_key(row, rubric))
            if self.stage == "j1":
                require(record["rubric_sha"] == rubric)
            else:
                require(
                    record["group"] == group
                    and record["stage"] == STAGE
                    and record["prior_decisions_in_prompt"] is False
                )
            value = record["review"]
            self.validate_labels(value, full=True)
        else:
            checksum = record.pop("record_sha256")
            require(checksum == digest(record))
            if record["content_sha"] != row["content_sha"]:
                raise Stale
            require(key == digest({name: record[name] for name in BINDING}))
            require(all(sha(record[name]) for name in BINDING if name.endswith("_sha256")))
            require(
                self.data["engine"] == "jev"
                and record["stage"] == self.stage
                and record["group"] == group
            )
            require(
                record["model_revision"] == model
                and re.fullmatch(r"jev-[0-9]+\.[0-9]+\.[0-9]+", model)
            )
            require(record["rubric_sha"] == rubric and record["schema_sha256"] == self.schema_sha)
            require(
                record["taxonomy_sha256"]
                == self.tax_sha
                == self.data.get("taxonomy_sha256", self.tax_sha)
            )
            require(
                record["cache_key"] == key
                and record["metadata_sha256"] == digest(row.get("metadata", {}))
            )
            require(
                record["status"] in STATUSES
                and type(record["beam_width"]) is int
                and 1 <= record["beam_width"] <= 8
            )
            require(isinstance(record["layouts"], list))
            review.decision_layouts(record)
            for name in ("choices", "ranked", "nouls", "checks"):
                require(isinstance(record[name], dict))
            if self.stage == "j2" and record["raw"].get("admission") is None:
                # Uncalibrated and unresolved independent checks have no decision.
                record["raw"].pop("admission", None)
            self.validate_labels(record["raw"])
            for name in ("kind", "admission"):
                if name in record["choices"] and name in record["raw"]:
                    require(record["choices"][name] == record["raw"][name])
            require(
                isinstance(record["calls"], list)
                and all(call["engine"] in ("jev", "sol") for call in record["calls"])
            )
            asked, done = record["escalation_requested"], record["escalation_completed"]
            require(type(asked) is bool and type(done) is bool and (not done or asked))
            engine, final = record["final_engine"], record["final"]
            require(engine in (None, "jev", "sol") and done == (engine == "sol"))
            require((record["status"] == "complete") == (engine is not None) == (final is not None))
            if final is not None:
                meta = record["metadata"]
                require(meta["model"] == (model if engine == "jev" else "gpt-6-sol"))
                require(meta["schema_sha256"] == self.schema_sha and meta["rubric_sha"] == rubric)
                self.validate_labels(final, full=True)
                require(
                    final["source_id"] == row["source_id"]
                    and final["content_sha"] == row["content_sha"]
                )
                if engine == "jev":
                    require(
                        not asked
                        and all(
                            record["raw"].get(k) == final[k]
                            for k in ("kind", "admission", "tasks", "domain_ids")
                        )
                    )
            value = record
        require(value["source_id"] == row["source_id"])
        if value["content_sha"] != row["content_sha"]:
            raise Stale
        return record


class Stale(ValueError):
    pass


def crosswalk(old, new, path):
    if path is None:
        require(old.tax_sha == new.tax_sha)
        return {x: x for x in old.parents}, {x: x for x in old.tasks}
    mapping = read(path)
    require(
        mapping["reference_sha256"] == old.tax_sha and mapping["predictions_sha256"] == new.tax_sha
    )
    domains = {"unknown": "unknown", **mapping["domain_ids"]}
    tasks = mapping["tasks"]
    require(domains["unknown"] == "unknown")
    for values, source, target in (
        (domains, old.parents, new.parents),
        (tasks, old.tasks, new.tasks),
    ):
        require(isinstance(values, dict) and set(values) <= set(source))
        require(len(set(values.values())) == len(values) and set(values.values()) <= set(target))
    require(all(domains.get(old.parents[k]) == new.parents[v] for k, v in domains.items()))
    return domains, tasks


@dataclass
class Pair:
    prediction: dict
    truth: dict
    checks: dict
    comparable: dict


def match(old, new, maps):
    counts = Counter(
        dict.fromkeys(
            (
                "matched",
                "missing_prediction",
                "missing_reference",
                "stale",
                "duplicate",
                "incompatible",
                "excluded",
            ),
            0,
        )
    )
    pairs = []
    comparable = {key: set(mapping.values()) for key, mapping in zip(("domain_ids", "tasks"), maps)}
    for identity in sorted(old.rows.keys() | new.rows.keys()):
        left, right = old.rows.get(identity, []), new.rows.get(identity, [])
        if any(
            len(items) > 1 or any(cat.keys[t["row"].get("cache_key")] > 1 for t in items)
            for cat, items in ((old, left), (new, right))
        ):
            counts["duplicate"] += 1
        elif any(t["row"].get("status") == "excluded" for t in left + right):
            counts["excluded"] += 1
        elif not left or not right:
            counts["missing_prediction" if left else "missing_reference"] += 1
        else:
            a, b = left[0]["row"], right[0]["row"]
            try:
                # J2 strips all triage metadata except these strings at preparation.
                metadata = a.get("metadata", {})
                if new.stage == "j2":
                    metadata = {
                        k: metadata[k]
                        for k in ("description", "name", "license")
                        if isinstance(metadata.get(k), str)
                    }
                if a["content_sha"] != b["content_sha"] or digest(metadata) != digest(
                    b.get("metadata", {})
                ):
                    raise Stale
                side = "reference"
                original = old.load(left[0], identity[1], True)
                side = "prediction"
                prediction = new.load(right[0], identity[1], False)
                truth = original["review"].copy()
                for field, table in zip(("domain_ids", "tasks"), maps):
                    truth[field] = [table[x] for x in truth[field]]
                pairs.append(Pair(prediction, truth, original.get("checks", {}), comparable))
                counts["matched"] += 1
            except FileNotFoundError:
                counts["missing_" + side] += 1
            except Stale:
                counts["stale"] += 1
            except INVALID:
                counts["incompatible"] += 1
    return counts, pairs


def rate(matches, total):
    """Wilson score interval, descriptive under independent Bernoulli sampling."""
    result = {"numerator": matches, "denominator": total, "rate": None, "wilson95": None}
    if total:
        p, z = matches / total, 1.959963984540054
        center = (matches + z * z / 2) / (total + z * z)
        radius = z * math.sqrt(matches * (1 - p) + z * z / 4) / (total + z * z)
        result.update(rate=p, wilson95=[max(0, center - radius), min(1, center + radius)])
    return result


def agreement(values):
    return rate(sum(values), len(values))


def decisions(pairs, mode):
    confusion = {"kind": defaultdict(Counter), "admission": defaultdict(Counter)}
    sets = {key: Counter() for key in ("domain_ids", "tasks")}
    for pair in pairs:
        pred = pair.prediction
        if mode == "accepted" and pred["final_engine"] != "jev":
            continue
        value = pred["raw"] if mode == "raw" else pred["final"]
        if not value:
            continue
        for key, matrix in confusion.items():
            if key in value:
                matrix[pair.truth[key]][value[key]] += 1
        for key, counts in sets.items():
            if key in value:
                actual, expected = set(value[key]), set(pair.truth[key])
                counts["outside_crosswalk"] += len(actual - pair.comparable[key])
                actual &= pair.comparable[key]
                counts.update(
                    rows=1,
                    overlap=len(actual & expected),
                    predicted=len(actual),
                    reference=len(expected),
                )
    result = {}
    for key, matrix in confusion.items():
        result[key] = {
            "confusion_reference_then_prediction": matrix,
            "agreement": rate(
                sum(row[label] for label, row in matrix.items()),
                sum(row.total() for row in matrix.values()),
            ),
        }
    for key, c in sets.items():
        result[key] = {
            "rows": c["rows"],
            "outside_crosswalk": c["outside_crosswalk"],
            "precision": rate(c["overlap"], c["predicted"]),
            "recall": rate(c["overlap"], c["reference"]),
        }
    return result


def workload(calls):
    # Only an explicit no-send without usage can be excluded. Missing dispatch
    # information (including legacy Sol calls) still counts against the floor.
    counted = [
        call
        for call in calls
        if call.get("attempted") is not False or call.get("usage") is not None
    ]
    result = {"calls": len(counted), "not_sent": len(calls) - len(counted)}
    usage = [review._usage(call.get("usage")) for call in counted]
    for field in (*USAGE, "elapsed_seconds", "cost_usd"):
        values = []
        for source in usage if field in USAGE else counted:
            value = source.get(field) if isinstance(source, dict) else None
            if numeric(value) and (field not in USAGE or type(value) is int):
                values.append(value)
        result[field] = {
            "known_calls": len(values),
            "unknown_calls": len(counted) - len(values),
            "known_sum": sum(values) if values else None,
        }
    return result


def status(checks, key):
    check = checks.get(key) if isinstance(checks, dict) else None
    value = check.get("status") if isinstance(check, dict) else check
    if key.startswith("applies:"):
        return value if value in ("applicable", "not_applicable") else None
    if status(checks, "applies:" + key) == "not_applicable":
        return None
    return value if value in BINARY else None


def metrics(pairs):
    n = len(pairs)
    rows = [pair.prediction for pair in pairs]
    calls = [c for p in rows for c in p["calls"]]
    requested = sum(p["escalation_requested"] for p in rows)
    completed = sum(p["escalation_completed"] for p in rows)
    accepted = sum(p["final_engine"] == "jev" for p in rows)
    result = {
        "matched": n,
        "distinct_content": len({p["content_sha"] for p in rows}),
        "statuses": Counter(p["status"] for p in rows),
        "coverage": rate(accepted, n),
        "final_coverage": rate(accepted + completed, n),
        "unresolved": n - accepted - completed,
        "escalation_requested": rate(requested, n),
        "escalation_completed": rate(completed, requested),
        "workload": {
            "all": workload(calls),
            **{e: workload([c for c in calls if c["engine"] == e]) for e in ("jev", "sol")},
        },
    }
    for mode in ("raw", "accepted", "final"):
        result[mode] = decisions(pairs, mode)
    groups = defaultdict(list)
    for pair in pairs:
        if pair.prediction["group"]:
            groups[pair.prediction["group"]].append(pair)
    result["groups"] = {}
    for group, items in groups.items():
        by_group = {
            mode: decisions(items, mode)["admission"] for mode in ("raw", "accepted", "final")
        }
        checks = {}
        for key in check_keys(group):
            values = [(status(p.prediction["checks"], key), status(p.checks, key)) for p in items]
            checks[key] = {
                "reference_labels": sum(b is not None for a, b in values),
                "agreement": agreement([a == b for a, b in values if a and b]),
            }
        result["groups"][group] = dict(matched=len(items), checks=checks, **by_group)
    return result


def choice_questions(catalog, truth):
    """Only a single unambiguous reference path can label a top-1 decision."""
    roots = {catalog.parents[x] for x in truth["domain_ids"]}
    answers = {"kind": truth["kind"], "admission": truth["admission"]}
    if len(roots) == 1:
        answers["root"] = next(iter(roots))
    for root in roots:
        children = {x for x in truth["domain_ids"] if catalog.parents[x] == root and x != root}
        if len(children) <= 1:
            answers["specialty:" + root] = next(iter(children), root)
    for key, options in catalog.options.items():
        answer = answers.get(key)
        if len(options) <= 255:
            yield key, options, answer
            continue
        chunks = [options[i : i + 255] for i in range(0, len(options), 255)]
        if len(chunks[-1]) == 1:
            chunks[-1].insert(0, chunks[-2].pop())
        group = next((str(i) for i, part in enumerate(chunks) if answer in part), None)
        yield key + ":group", [str(i) for i in range(len(chunks))], group
        for i, part in enumerate(chunks):
            yield f"{key}:part:{i}", part, answer if str(i) == group else None


@dataclass(frozen=True)
class Score:
    probability: float
    margin: float | None
    # Correctness of top choice, reference polarity or path membership.
    label: bool | None
    boundary_tie: bool = False


def ranked_score(p, key, options, answer):
    ranked = p["ranked"].get(key)
    if not isinstance(ranked, list) or not 2 <= len(ranked) == len(options) <= 255:
        return None
    if not all(
        isinstance(row, list) and len(row) == 2 and isinstance(row[0], str) and probability(row[1])
        for row in ranked
    ):
        return None
    winner = p["choices"].get(key)
    if (
        {x[0] for x in ranked} != set(options)
        or winner != ranked[0][0]
        or abs(math.fsum(x[1] for x in ranked) - 1) > 1e-5
        or sorted(ranked, key=lambda x: (-x[1], x[0] != winner, x[0])) != ranked
    ):
        return None
    return Score(ranked[0][1], review.choice_margin(ranked), winner == answer if answer else None)


def scores(pair, catalog):
    p, truth = pair.prediction, pair.truth
    valid_choices = set()
    for key, options, answer in choice_questions(catalog, truth):
        if key in p["choices"] or key in p["ranked"]:
            # Expanded options outside historical scope are not known errors.
            if (
                key.startswith(("root", "specialty:"))
                and not key.endswith(":group")
                and p["choices"].get(key) not in pair.comparable["domain_ids"]
            ):
                answer = None
            point = ranked_score(p, key, options, answer)
            if point:
                valid_choices.add(key)
            yield "choices", (key,), point

    # Recompute joint scores from validated component rankings, never from a
    # filtered raw review or a stored path score. Interrupted beams cannot fit.
    def replay(specs):
        require(all(key in valid_choices for key, _, _ in specs))

    if "domain_ids" in p["raw"] and not p.get("scores_missing"):
        try:
            paths = review._domains(catalog.data["taxonomy"], p["beam_width"], replay, p)
        except ValueError, review._Stop:
            paths = []
        for path in paths:
            label = None
            if truth["domain_ids"] and path.domain_id in pair.comparable["domain_ids"]:
                label = path.domain_id in truth["domain_ids"]
            yield "paths", path.keys, Score(path.probability, None, label, path.tied)
    checks = check_keys(p["group"])
    for key in catalog.facets | set(checks):
        if key not in p["nouls"] and key not in checks:
            continue
        value = p["nouls"].get(key)
        label = None
        if key.startswith("task:") and key[5:] in pair.comparable["tasks"]:
            label = key[5:] in truth["tasks"]
        elif key in checks:
            check = p["checks"].get(key)
            if isinstance(check, dict):
                value = check.get("score", value)
                if key in p["nouls"] and value != p["nouls"][key]:
                    value = None
            prior = status(pair.checks, key)
            if prior and not (
                isinstance(check, dict)
                and check.get("status") == "not_applicable"
                and not key.startswith("applies:")
            ):
                label = prior in ("pass", "applicable")
        yield "nouls", (key,), Score(value, None, label) if probability(value) else None


def bands(points, attr):
    bins = defaultdict(list)
    for point in points:
        value = getattr(point, attr)
        bins[min(int(value * 10), 9)].append(point)
    return [
        {
            "lower": i / 10,
            "upper": (i + 1) / 10,
            "scores": len(items),
            "mean": math.fsum(getattr(x, attr) for x in items) / len(items),
            "agreement" if items[0].margin is not None else "reference_positive": agreement(
                [x.label for x in items if x.label is not None]
            ),
        }
        for i, items in sorted(bins.items())
    ]


def accepts(point, rule):
    if point.margin is not None:
        if (
            point.margin > 0
            and point.probability >= rule["min_probability"]
            and point.margin >= rule["min_margin"]
        ):
            return point.label
    elif "min_joint_probability" in rule:
        if not point.boundary_tie and point.probability >= rule["min_joint_probability"]:
            return point.label
    elif point.probability >= rule["positive_min"]:
        return point.label
    elif point.probability <= rule["negative_max"]:
        return not point.label
    return None


def fit(points, kind, floors):
    """Search observed path scores or a fixed decile grid for choices and nouls."""
    if floors.min_support is None or floors.min_agreement is None:
        return None
    labeled = [x for x in points if x.label is not None]
    if len(labeled) < floors.min_support:
        return None

    if kind == "paths":
        # Sweep complete tie groups. A negative-only slice cannot authorize membership.
        by_score = defaultdict(list)
        for point in labeled:
            if not point.boundary_tie:
                by_score[point.probability].append(point.label)
        best = None
        count = correct = 0
        for threshold, labels_at_score in sorted(by_score.items(), reverse=True):
            count += len(labels_at_score)
            correct += sum(labels_at_score)
            if correct and count >= floors.min_support and correct / count >= floors.min_agreement:
                rank = (correct, correct - count, threshold)
                if best is None or rank > best:
                    best = rank
        return {"min_joint_probability": best[2]} if best else None

    def supported(values):
        return (
            len(values) >= floors.min_support and sum(values) / len(values) >= floors.min_agreement
        )

    candidates = []
    grid = [i / 10 for i in range(11)]
    if kind == "choices":
        for prob in grid:
            for margin in grid:
                rule = {"min_probability": prob, "min_margin": margin}
                values = [v for x in labeled if (v := accepts(x, rule)) is not None]
                if supported(values):
                    candidates.append((len(values), sum(values), rule))
    else:
        for negative in grid:
            low = [not x.label for x in labeled if x.probability <= negative]
            if not supported(low):
                continue
            for positive in grid:
                if negative < positive:
                    high = [x.label for x in labeled if x.probability >= positive]
                    if supported(high):
                        candidates.append(
                            (
                                len(low + high),
                                sum(low + high),
                                {"negative_max": negative, "positive_min": positive},
                            )
                        )
    # Prefer the most conservative thresholds among equivalent observed fits.
    if not candidates:
        return None

    def rank(row):
        n, correct, rule = row
        specificity = (
            (rule["min_margin"], rule["min_probability"])
            if kind == "choices"
            else (rule["positive_min"], -rule["negative_max"])
        )
        return n, correct, specificity

    return max(candidates, key=rank)[2]


def evidence(points, rule, kind, floors):
    valid = [x for x in points if x is not None]
    labeled = [x for x in valid if x.label is not None]
    accepted = [v for x in labeled if rule and (v := accepts(x, rule)) is not None]
    result = {
        "observed": len(points),
        "valid_scores": len(valid),
        "labeled": len(labeled),
        "probability_bands": bands(valid, "probability"),
        "accepted_agreement": agreement(accepted),
        "labeled_coverage": rate(len(accepted), len(labeled)),
    }
    if kind == "choices":
        result.update(ties=sum(x.margin == 0 for x in valid), margin_bands=bands(valid, "margin"))
    elif kind == "paths":
        result["boundary_ties"] = sum(x.boundary_tie for x in valid)
    elif kind == "nouls" and rule:
        result["negative"] = agreement(
            [not x.label for x in labeled if x.probability <= rule["negative_max"]]
        )
        result["positive"] = agreement(
            [x.label for x in labeled if x.probability >= rule["positive_min"]]
        )
    if rule:
        rates = (
            [result["accepted_agreement"]]
            if kind != "nouls"
            else [result["negative"], result["positive"]]
        )
        result["support_and_agreement_met"] = all(
            r["denominator"] >= floors.min_support and r["rate"] >= floors.min_agreement
            for r in rates
        )
    else:
        result["support_and_agreement_met"] = None
    return result


def calibration(catalog, split, floors):
    """Pool compatible requests, never entire dynamic row sequences."""
    partitions = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    profiles, identities = {}, {}
    for partition, items in split.items():
        for pair in items:
            p = pair.prediction
            if p["provider"] != "typesafeai":
                continue
            profile = {name: p[name] for name in PINS}
            # Separate runs with different incoming policies without requiring
            # an approved policy to match the hash of its own shadow predecessor.
            scope = digest([profile, p["calibration_sha256"]])
            if scope not in profiles:
                profiles[scope] = {**profile, "domain_ids": sorted(pair.comparable["domain_ids"])}
            target = partitions[scope][partition]
            layouts = review.decision_layouts(p)
            for kind, keys, point in scores(pair, catalog):
                if not layouts.keys() >= set(keys):
                    continue
                identity = {"kind": kind, "requests": [layouts[k] for k in keys]}
                key = digest(identity)
                identities[key] = identity
                target[key].append(point)
    report = []
    for scope, parts in sorted(partitions.items()):
        candidate = {
            **profiles[scope],
            "approved": False,
            "rules": [],
            "curation_confidence": None,
        }
        training, test = parts["fit"], parts["holdout"]
        decisions = []
        for key in sorted(training.keys() | test.keys()):
            identity = identities[key]
            kind = identity["kind"]
            train = training[key]
            rule = fit([x for x in train if x], kind, floors)
            if rule:
                candidate["rules"].append({**identity, "limits": rule})
            decisions.append(
                {
                    **identity,
                    "fit": evidence(train, rule, kind, floors),
                    "holdout": evidence(test[key], rule, kind, floors),
                }
            )
        report.append({"scope_sha256": scope, "candidate": candidate, "decisions": decisions})
    return report


def evaluate(held, args):
    """Assess observed holdout operations only. Unknown totals cannot pass a budget."""
    usage = held["workload"]["all"]
    accepted = held["accepted"]["admission"]["agreement"]
    actual = {
        "min_support": accepted["denominator"],
        "min_agreement": accepted["rate"],
        "min_coverage": held["coverage"]["rate"],
        "max_escalation": held["escalation_requested"]["rate"],
        "max_calls": usage["calls"],
    }
    for key in ("cost_usd", "elapsed_seconds"):
        field = usage[key]
        actual["max_" + key] = None if field["unknown_calls"] else (field["known_sum"] or 0)
    results = {}
    for key, measured in actual.items():
        limit = getattr(args, key)
        met = None
        if limit is not None and measured is not None and held["matched"]:
            met = measured >= limit if key.startswith("min_") else measured <= limit
        results[key] = {"limit": limit, "observed": measured, "met": met}
    return results


def compare(args):
    require(args.holdout_modulus >= 2)
    require(args.min_support is None or args.min_support >= 1)
    require((args.min_support is None) == (args.min_agreement is None))
    for value in (args.min_agreement, args.min_coverage, args.max_escalation):
        require(value is None or probability(value))
    for value in (args.max_calls, args.max_cost_usd, args.max_elapsed_seconds):
        require(value is None or numeric(value))
    old = Catalog(args.reference, args.stage)
    new = Catalog(args.predictions, args.stage)
    if args.reference_taxonomy:
        require(args.stage == "j1" and read(args.reference_taxonomy) == old.data["taxonomy"])
        require(
            old.data["rubric_sha"]
            == review.digest(review.RUBRIC + args.reference_taxonomy.read_text(encoding="utf-8"))
        )
    maps = crosswalk(old, new, args.crosswalk)
    counts, pairs = match(old, new, maps)
    split = {"fit": [], "holdout": []}
    for pair in pairs:
        held = int(pair.prediction["content_sha"], 16) % args.holdout_modulus == 0
        split["holdout" if held else "fit"].append(pair)
    holdout = metrics(split["holdout"])
    return {
        "stage": args.stage,
        "approved": False,
        "validation": "offline descriptive evidence only",
        "reference_taxonomy_preimage_checked": args.stage == "j2" or bool(args.reference_taxonomy),
        "reference_sha256": old.tax_sha,
        "predictions_sha256": new.tax_sha,
        "crosswalk": "explicit" if args.crosswalk else "identity",
        "identities": sum(counts.values()),
        "matching": counts,
        "split": {
            "method": "int(content_sha, 16) % modulus == 0 selects holdout",
            "modulus": args.holdout_modulus,
        },
        "all_matched": metrics(pairs),
        "fit": metrics(split["fit"]),
        "holdout": holdout,
        "observed_holdout_floors": evaluate(holdout, args),
        "calibration": calibration(new, split, args),
    }


def parser():
    cli = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    cli.add_argument("--predictions", type=Path, required=True)
    cli.add_argument("--reference", type=Path, required=True)
    cli.add_argument("--stage", choices=["j1", "j2"], required=True)
    cli.add_argument("--reference-taxonomy", type=Path)
    cli.add_argument("--crosswalk", type=Path)
    cli.add_argument("--holdout-modulus", type=int, default=5)
    cli.add_argument(
        "--min-support",
        type=int,
        help="minimum accepted labels per choice, joint path slice or noul polarity",
    )
    cli.add_argument(
        "--min-agreement", type=float, help="fit target and observed Jev-only admission floor"
    )
    cli.add_argument("--min-coverage", type=float, help="Jev-only completions / matched")
    cli.add_argument("--max-escalation", type=float, help="requests / matched")
    cli.add_argument("--max-calls", type=int)
    cli.add_argument("--max-cost-usd", type=float)
    cli.add_argument("--max-elapsed-seconds", type=float, help="sum of call latency, not wall time")
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        report = compare(args)
        print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    except INVALID:
        cli.error("invalid catalog, taxonomy, crosswalk or floors; check inputs and --help")


if __name__ == "__main__":
    main()
