"""Synthetic Sol and Jev snapshots. No text paths need to exist."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import catalog_agreement as c
import catalog_domain_review as domain
import catalog_review as review

PRIVATE = "PRIVATE_SENTINEL"
TAX = {
    "domains": [{"id": "health", "subdomains": [{"id": "health.safety"}]}, {"id": "law"}],
    "task_facets": ["advise", "plan"],
    "constraint_facets": ["legal"],
}
SOL = "gpt-6-sol"
JEV = "jev-1.14.0"
GOOD = "needs_evaluation"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def ranked(winner, p, other="reject"):
    alt = next(x for x in ("reject", "deeper_review", GOOD) if x not in (winner, other))
    return [[winner, p], [other, 1 - p], [alt, 0]]


class Snapshot:
    def __init__(self, root, group=None, new_tax=TAX):
        self.stage = "j2" if group else "j1"
        self.group = group
        self.roots = [root / "old", root / "new"]
        self.manifests = []
        self.files = []
        self.name = "selection.json" if group else "queue.json"
        for model, tax in ((SOL, TAX), (JEV, new_tax)):
            data = {"model": model, "taxonomy": tax}
            if group:
                data.update(stage=c.STAGE, schema_version=1, tasks=[])
            else:
                data.update(
                    rubric=review.RUBRIC,
                    rubric_sha=review.digest(review.RUBRIC + json.dumps(tax)),
                    rows=[],
                )
            if model == JEV:
                data.update(engine="jev", taxonomy_sha256=c.digest(tax))
            self.manifests.append(data)

    def add(self, number, *, content=None, engine=None, admission=GOOD, truth=GOOD, score=0.8):
        source_id = f"{PRIVATE}/{number}"
        content_sha = f"{number if content is None else content:064x}"
        raw = {
            "admission": admission,
            "kind": "advisor",
            "domain_ids": ["health.safety"],
            "tasks": ["advise"],
        }
        base = {"source_id": source_id, "content_sha": content_sha}
        full = dict(
            **base,
            **raw,
            rationale=PRIVATE,
            dependencies=[PRIVATE],
            license=PRIVATE,
            curation_confidence=0.6,
            evidence=[{"source_id": source_id, "quote": PRIVATE}],
        )
        records = []
        for i, data in enumerate(self.manifests):
            row = dict(
                **base,
                metadata={"description": PRIVATE},
                text_path="/nonexistent",
                status="complete",
            )
            if self.group:
                row.update(review_group=self.group, status="pending")
                rubric = domain.domain_rubric(self.group)
                sha = review.digest(rubric + json.dumps(data["taxonomy"], sort_keys=True))
                data["tasks"].append({"row": row, "rubric": rubric, "rubric_sha": sha})
            else:
                sha = data["rubric_sha"]
                data["rows"].append(row)
            row["cache_key"] = c.digest([source_id, JEV]) if i else review.cache_key(row, sha)
            schema_sha = c.digest(review.schema(data["taxonomy"]))
            if not i:
                record = {
                    "review": dict(deepcopy(full), admission=truth),
                    "metadata": {
                        "model": SOL,
                        "exit_code": 0,
                        "source_hashes": {source_id: content_sha},
                        "rubric_sha": sha,
                        "schema_sha256": schema_sha,
                    },
                }
                if self.group:
                    record.update(group=self.group, stage=c.STAGE, prior_decisions_in_prompt=False)
                else:
                    record.update(rubric_sha=sha)
            else:
                record = dict(
                    **base,
                    stage=self.stage,
                    group=self.group,
                    cache_key=row["cache_key"],
                    metadata_sha256=c.digest(row["metadata"]),
                    taxonomy_sha256=c.digest(data["taxonomy"]),
                    model_revision=JEV,
                    schema_sha256=schema_sha,
                    rubric_sha=sha,
                    beam_width=2,
                    calibration_sha256=c.digest({}),
                    layouts=[
                        {
                            "layout_digest": c.digest("layout"),
                            "long_context": False,
                            "question_keys": ["admission", "task:advise", "constraint:legal"],
                        }
                    ],
                    status="complete" if engine else "shadow",
                    reason=PRIVATE,
                    raw=raw,
                    choices={"admission": admission},
                    checks={},
                    nouls={"task:advise": 0.95, "constraint:legal": 0.1},
                    ranked={
                        "admission": ranked(
                            admission, score, GOOD if admission == "reject" else "reject"
                        )
                    },
                    final_engine=engine,
                    final=dict(full, admission=truth if engine == "sol" else admission)
                    if engine
                    else None,
                    escalation_requested=engine == "sol",
                    escalation_completed=engine == "sol",
                    calls=[
                        {
                            "engine": "jev",
                            "usage": {"input_tokens": 3, "secret": PRIVATE},
                            "elapsed_seconds": 0.25,
                            "cost_usd": 0.01,
                        }
                    ],
                    attempts=1,
                    metadata={"secret": PRIVATE},
                )
                if engine == "sol":
                    record["calls"].append(
                        {"engine": "sol", "usage": None, "elapsed_seconds": 1, "cost_usd": None}
                    )
                record.update(
                    checks_sha256=c.digest([]),
                    provider="typesafeai",
                    context_sha256=c.digest({}),
                    protocol_sha256=c.digest("protocol"),
                )
                if engine:
                    record["metadata"].update(
                        model=JEV if engine == "jev" else SOL,
                        schema_sha256=schema_sha,
                        rubric_sha=sha,
                    )
                else:
                    record.pop("metadata")
                row["cache_key"] = record["cache_key"] = c.digest({k: record[k] for k in c.BINDING})
            dest = (
                self.roots[i] / ("predictions" if i else "results") / (row["cache_key"] + ".json")
            )
            self.files.append((dest, record))
            records.append(record)
        return records

    def save(self):
        for root, data in zip(self.roots, self.manifests):
            if self.group and data.get("engine") == "jev":
                data.pop("selection_sha256", None)
                data["selection_sha256"] = c.digest(data)
            write(root / self.name, data)
        for path, record in self.files:
            if path.parent.name == "predictions":
                record.pop("record_sha256", None)
                record["record_sha256"] = c.digest(record)
            write(path, record)

    def argv(self, *extra):
        return [
            "--stage",
            self.stage,
            "--reference",
            str(self.roots[0]),
            "--predictions",
            str(self.roots[1]),
            *map(str, extra),
        ]

    def report(self, *extra):
        self.save()
        return c.compare(c.parser().parse_args(self.argv(*extra)))


FIT = ("--min-support", 1, "--min-agreement", 1)


def decision(info, key, *, long=False, kind=None):
    (result,) = [
        item
        for item in info["decisions"]
        if item["requests"][-1]["key"] == key
        and item["requests"][-1]["long_context"] == long
        and (not kind or item["kind"] == kind)
    ]
    return result


def rule_keys(candidate, kind):
    return {r["requests"][0]["key"] for r in candidate["rules"] if r["kind"] == kind}


class AgreementTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.data = Snapshot(self.root)

    def test_workload_counts_reasoning_once_and_only_excludes_confirmed_no_send(self):
        usage = c.workload(
            [
                {"attempted": False, "usage": None, "elapsed_seconds": 9},
                {"attempted": False, "usage": {"input_tokens": 2}},
                {"attempted": None, "usage": None},
                {"usage": {"reasoning_output_tokens": 3}},
                {"usage": {"reasoning_tokens": 2}},
                {"usage": {"reasoning_tokens": 1, "reasoning_output_tokens": 1}},
                {"usage": {"reasoning_tokens": 2, "reasoning_output_tokens": 1}},
            ]
        )
        self.assertEqual((usage["calls"], usage["not_sent"]), (6, 1))
        self.assertEqual(usage["input_tokens"]["known_sum"], 2)
        self.assertIsNone(usage["elapsed_seconds"]["known_sum"])
        self.assertEqual(
            usage["reasoning_tokens"], {"known_calls": 3, "unknown_calls": 3, "known_sum": 6}
        )

    def test_cli_hand_checked_raw_accepted_fallback_partial_denominators_and_privacy(self):
        data = self.data
        data.add(5, engine="jev")
        old, pred = data.add(10, engine="sol", admission="reject")
        pred["raw"].update(kind="tool", tasks=["plan"], domain_ids=["law", "health.safety"])
        old["review"].update(tasks=["advise", "plan"])
        _, blocked = data.add(15)
        blocked.update(
            status="blocked",
            raw={},
            escalation_requested=True,
            ranked={},
            choices={},
            nouls={},
            calls=[],
            layouts=[],
        )
        _, shadow = data.add(20, truth="reject")
        shadow["raw"]["tasks"] = []
        shadow["calls"][0].update(
            usage={"input_tokens": True, "first_output_ms": 0}, elapsed_seconds=None
        )
        shadow["choices"][PRIVATE] = PRIVATE
        shadow["checks"][PRIVATE] = {"status": "pass"}
        shadow["nouls"][PRIVATE] = 0.7
        data.save()
        write(data.roots[0] / "ranked-catalog.json", [{"admission": "reject"}])
        write(data.roots[0] / "summary.json", {"results": []})
        stdout = io.StringIO()
        with patch.object(review, "preflight", side_effect=AssertionError), redirect_stdout(stdout):
            c.main(
                data.argv(
                    *FIT,
                    "--min-coverage",
                    0.3,
                    "--max-escalation",
                    0.5,
                    "--max-cost-usd",
                    1,
                    "--max-calls",
                    4,
                )
            )
        self.assertNotIn(PRIVATE, stdout.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertFalse(report["approved"])
        m = report["holdout"]
        self.assertEqual(m["matched"], 4)
        self.assertEqual(m["raw"]["admission"]["agreement"], c.rate(1, 3))
        self.assertEqual(m["accepted"]["admission"]["agreement"], c.rate(1, 1))
        self.assertEqual(m["final"]["admission"]["agreement"], c.rate(2, 2))
        self.assertEqual(
            m["raw"]["kind"]["confusion_reference_then_prediction"],
            {"advisor": {"advisor": 2, "tool": 1}},
        )
        self.assertEqual(m["raw"]["tasks"]["precision"], c.rate(2, 2))
        self.assertEqual(m["raw"]["tasks"]["recall"], c.rate(2, 4))
        self.assertEqual(m["raw"]["domain_ids"]["precision"], c.rate(3, 4))
        self.assertEqual(m["raw"]["domain_ids"]["recall"], c.rate(3, 3))
        self.assertEqual(m["coverage"], c.rate(1, 4))
        self.assertEqual(m["final_coverage"], c.rate(2, 4))
        self.assertEqual(m["unresolved"], 2)
        self.assertEqual(m["escalation_requested"], c.rate(2, 4))
        self.assertEqual(m["escalation_completed"], c.rate(1, 2))
        usage = m["workload"]["all"]
        self.assertEqual(usage["calls"], 4)
        self.assertEqual(
            usage["input_tokens"], {"known_calls": 2, "unknown_calls": 2, "known_sum": 6}
        )
        self.assertEqual(usage["elapsed_seconds"]["known_sum"], 1.5)
        self.assertEqual(usage["first_output_ms"]["known_sum"], 0)
        self.assertEqual(
            usage["cost_usd"], {"known_calls": 3, "unknown_calls": 1, "known_sum": 0.03}
        )
        self.assertIsNone(usage["output_tokens"]["known_sum"])
        floors = report["observed_holdout_floors"]
        self.assertFalse(floors["min_coverage"]["met"])
        self.assertTrue(floors["max_escalation"]["met"])
        self.assertTrue(floors["max_calls"]["met"])
        self.assertIsNone(floors["max_cost_usd"]["met"])
        self.assertAlmostEqual(c.rate(1, 4)["wilson95"][0], 0.04559, places=4)
        self.assertIsNone(report["fit"]["coverage"]["rate"])

    def test_partition_before_fit_ties_unsupported_nouls_and_layout_drift(self):
        data = self.data
        data.add(1, score=0.9)
        old, pred = data.add(2, score=0.6, truth="reject")
        old["review"]["tasks"] = []
        pred["nouls"]["task:advise"] = 0.05
        data.add(3, score=0.5)
        data.add(5, score=0.9, truth="reject")
        data.add(6, content=5, score=0.5)
        _, changed = data.add(10)
        changed["layouts"][0]["long_context"] = True
        report = data.report(*FIT)
        self.assertEqual(report["fit"]["matched"], 3)
        self.assertEqual(report["holdout"]["matched"], 3)
        self.assertEqual(report["holdout"]["distinct_content"], 2)
        (normal,) = report["calibration"]
        candidate = normal["candidate"]
        self.assertFalse(candidate["approved"])
        self.assertEqual(rule_keys(candidate, "choices"), {"admission"})
        self.assertEqual(rule_keys(candidate, "nouls"), {"task:advise"})
        self.assertFalse(any(r["requests"][0]["long_context"] for r in candidate["rules"]))
        self.assertEqual(decision(normal, "admission", long=True)["fit"]["observed"], 0)
        choice = decision(normal, "admission")
        self.assertTrue(choice["fit"]["support_and_agreement_met"])
        self.assertFalse(choice["holdout"]["support_and_agreement_met"])
        self.assertEqual(choice["fit"]["ties"], 1)
        self.assertEqual(choice["fit"]["accepted_agreement"], c.rate(1, 1))
        self.assertEqual(choice["holdout"]["accepted_agreement"], c.rate(0, 1))
        self.assertEqual(choice["holdout"]["labeled_coverage"], c.rate(1, 2))
        self.assertEqual(choice["holdout"]["probability_bands"][0]["lower"], 0.5)
        self.assertEqual(choice["holdout"]["margin_bands"][0]["lower"], 0)
        self.assertEqual(decision(normal, "constraint:legal")["fit"]["labeled"], 0)
        self.assertEqual(decision(normal, "task:advise")["fit"]["accepted_agreement"], c.rate(3, 3))
        for options in [(), ("--min-support", 4, "--min-agreement", 0.9)]:
            for item in data.report(*options)["calibration"]:
                self.assertEqual(item["candidate"]["rules"], [])

    def test_missing_malformed_rankings_never_synthesize_confidence(self):
        for i, bad in enumerate(
            [
                [],
                [[GOOD, 1]],
                ranked("reject", 0.9, GOOD),
                [[GOOD, 0.6], [GOOD, 0.3], ["reject", 0.1]],
                [[GOOD, 0.6], ["reject", 0.3], ["deeper_review", 0.2]],
                [[GOOD, True], ["reject", 0], ["deeper_review", 0]],
                [[GOOD, 0.7], ["reject", 0.3], [PRIVATE, 0]],
                [[GOOD, 0.7], ["reject", 0.1], ["deeper_review", 0.2]],
            ]
        ):
            _, pred = self.data.add(i * 5 + 1)
            pred.update(
                status="scores_unavailable", ranked={"admission": bad}, nouls={"task:advise": -1}
            )
        report = self.data.report(*FIT)
        self.assertEqual(report["fit"]["raw"]["admission"]["agreement"], c.rate(8, 8))
        info = report["calibration"][0]
        self.assertEqual(info["candidate"]["rules"], [])
        self.assertEqual(decision(info, "admission")["fit"]["valid_scores"], 0)
        self.assertEqual(decision(info, "task:advise")["fit"]["valid_scores"], 0)

    def test_identity_and_provenance_rejections(self):
        data = self.data
        old, new = data.manifests
        data.add(1)
        old["rows"].append(deepcopy(old["rows"][0]))
        data.add(2)
        old["rows"][-1]["status"] = "excluded"
        data.add(3)
        new["rows"][-1]["content_sha"] = c.digest("other")
        data.add(4)
        data.files.pop()
        data.add(5)
        old["rows"].pop()
        for i, field in enumerate(("model", "rubric_sha", "schema_sha256", "source_hashes"), 6):
            ref, _ = data.add(i)
            ref["metadata"][field] = PRIVATE
        for i, field in enumerate(
            (
                "model_revision",
                "metadata_sha256",
                "taxonomy_sha256",
                "rubric_sha",
                "schema_sha256",
                "cache_key",
            ),
            10,
        ):
            _, pred = data.add(i)
            pred[field] = PRIVATE
        data.add(16)
        new["rows"][-1]["cache_key"] = "../../" + PRIVATE
        ref, _ = data.add(17)
        ref["review"]["admission"] = PRIVATE
        _, pred = data.add(18)
        pred["content_sha"] = c.digest("other")
        report = data.report()
        self.assertEqual(
            report["matching"],
            {
                "matched": 0,
                "duplicate": 1,
                "excluded": 1,
                "stale": 2,
                "missing_prediction": 1,
                "missing_reference": 1,
                "incompatible": 12,
            },
        )
        self.assertNotIn(PRIVATE, json.dumps(report))

    def test_j2_independent_labels_only_no_inferred_admission(self):
        data = Snapshot(self.root, "health")
        keys = [("group_fit", "rule"), ("dependency_materials", "rule"), ("health.quality", "rule")]
        for i in (1, 2, 5):
            ref, pred = data.add(i, admission="deeper_review", truth="deeper_review")
            ref_row = data.manifests[0]["tasks"][-1]["row"]
            ref_row["metadata"]["untrusted_nested"] = {"kind": "advisor"}
            ref_row["cache_key"] = review.cache_key(ref_row, ref["metadata"]["rubric_sha"])
            dest, _ = data.files[-2]
            data.files[-2] = (dest.with_name(ref_row["cache_key"] + ".json"), ref)
            pred["choices"] = pred["ranked"] = {}
            pred["layouts"][0]["question_keys"].extend(k for k, _ in keys)
            pred["checks"] = {
                "group_fit": {
                    "score": 0.2 if i == 2 else 0.9,
                    "status": "fail" if i == 2 else "pass",
                },
                "dependency_materials": {"score": 0.1, "status": "fail"},
                "health.quality": {"score": 0.5, "status": "ambiguous"},
            }
            if i != 5:
                ref["checks"] = {
                    "group_fit": "pass" if i == 1 else "fail",
                    "health.quality": {"status": "pass"},
                }
        with patch.object(domain, "jev_checks", return_value=keys, create=True):
            report = data.report(*FIT)
        group = report["all_matched"]["groups"]["health"]
        self.assertEqual(group["matched"], 3)
        self.assertEqual(group["raw"]["agreement"], c.rate(3, 3))
        self.assertEqual(group["checks"]["group_fit"]["agreement"], c.rate(2, 2))
        self.assertEqual(group["checks"]["health.quality"]["agreement"], c.rate(0, 0))
        self.assertEqual(group["checks"]["dependency_materials"]["reference_labels"], 0)
        info = report["calibration"][0]
        self.assertIn("group_fit", rule_keys(info["candidate"], "nouls"))
        self.assertNotIn("dependency_materials", rule_keys(info["candidate"], "nouls"))
        self.assertEqual(decision(info, "group_fit")["holdout"]["labeled"], 0)
        self.assertEqual(decision(info, "group_fit")["holdout"]["valid_scores"], 1)

    def test_j2_only_direct_gate_labels_and_no_inapplicable_criterion_comparisons(self):
        data = Snapshot(self.root, "computing")
        key = "computing.correctness"
        gate = "applies:" + key
        for i, gate_status in enumerate(["applicable", "not_applicable", "pass", None], 1):
            ref, pred = data.add(i)
            score = 0.1 if i == 2 else 0.9
            pred["layouts"][0]["question_keys"].extend([gate, key])
            pred["checks"] = {
                gate: {"score": score, "status": gate_status},
                key: {"score": 0.1, "status": "not_applicable" if i == 2 else "fail"},
            }
            ref["checks"] = {gate: gate_status, key: "fail"}
        report = data.report(*FIT)
        checks = report["fit"]["groups"]["computing"]["checks"]
        self.assertEqual(checks[gate]["agreement"], c.rate(2, 2))
        self.assertEqual(checks[key]["agreement"], c.rate(3, 3))
        (info,) = report["calibration"]
        self.assertEqual(decision(info, gate)["fit"]["labeled"], 2)
        self.assertEqual(decision(info, key)["fit"]["labeled"], 3)
        self.assertEqual(rule_keys(info["candidate"], "nouls"), {gate})

    def test_legacy_or_ambiguous_request_mapping_is_incompatible(self):
        _, first = self.data.add(1)
        _, second = self.data.add(2)
        first["layouts"][0].pop("question_keys")
        second["layouts"].append(deepcopy(second["layouts"][0]))
        report = self.data.report(*FIT)
        self.assertEqual(report["matching"]["incompatible"], 2)
        self.assertEqual(report["calibration"], [])

    def test_joint_path_boundary_ties_cannot_supply_fit_or_holdout_support(self):
        floors = c.parser().parse_args(self.data.argv(*FIT))
        tied = c.Score(0.5, None, True, boundary_tie=True)
        self.assertIsNone(c.fit([tied], "paths", floors))
        rule = c.fit([c.Score(0.4, None, True), tied], "paths", floors)
        self.assertEqual(rule, {"min_joint_probability": 0.4})
        result = c.evidence([tied], rule, "paths", floors)
        self.assertEqual(result["boundary_ties"], 1)
        self.assertFalse(result["support_and_agreement_met"])

    def test_joint_cutoffs_never_fit_incomparable_or_unlabeled_paths(self):
        tax = deepcopy(TAX)
        tax["domains"].append({"id": "unmapped"})
        data = Snapshot(self.root, new_tax=tax)
        for i, winner in enumerate(("unmapped", "law"), 1):
            ref, pred = data.add(i)
            if i == 2:
                ref["review"]["domain_ids"] = []
            pred["choices"]["root"] = winner
            pred["ranked"]["root"] = [[winner, 1]] + [
                [key, 0] for key in sorted({"unknown", "law", "health", "unmapped"} - {winner})
            ]
            pred["raw"]["domain_ids"] = [winner]
            pred["layouts"][0]["question_keys"].append("root")
        path = self.root / "map.json"
        write(
            path,
            {
                "reference_sha256": c.digest(TAX),
                "predictions_sha256": c.digest(tax),
                "domain_ids": {k: k for k in ["health", "health.safety", "law"]},
                "tasks": {"advise": "advise", "plan": "plan"},
            },
        )
        (info,) = data.report(*FIT, "--crosswalk", path)["calibration"]
        evidence = decision(info, "root", kind="paths")["fit"]
        self.assertEqual(evidence["valid_scores"], 2)
        self.assertEqual(evidence["labeled"], 0)
        self.assertFalse(rule_keys(info["candidate"], "paths"))
        self.assertNotIn("unmapped", info["candidate"]["domain_ids"])

    def test_j2_stale_group_non_blind_or_mutated_selection_rejected(self):
        data = Snapshot(self.root, "health")
        data.add(1)
        data.manifests[1]["tasks"][0]["row"]["review_group"] = "law-governance"
        ref, _ = data.add(2)
        ref["prior_decisions_in_prompt"] = True
        ref, _ = data.add(3)
        ref["group"] = "science"
        report = data.report()
        self.assertEqual(report["matching"]["missing_prediction"], 1)
        self.assertEqual(report["matching"]["missing_reference"], 1)
        self.assertEqual(report["matching"]["incompatible"], 2)
        data.manifests[1]["model"] = "jev-1.15.0"
        write(data.roots[1] / data.name, data.manifests[1])
        with self.assertRaises(ValueError):
            c.compare(c.parser().parse_args(data.argv()))

    def test_crosswalk_is_explicit_bound_and_never_invents_negative_task_labels(self):
        tax = deepcopy(TAX)
        tax["domains"][0]["subdomains"][0]["id"] = "health.risk"
        tax["task_facets"] = ["advise", "new"]
        data = Snapshot(self.root, new_tax=tax)
        _, pred = data.add(1)
        pred["raw"]["domain_ids"] = ["health.risk"]
        pred["layouts"][0]["question_keys"].append("task:new")
        pred["nouls"]["task:new"] = 0.2
        pred["raw"]["tasks"].append("new")
        with self.assertRaises(ValueError):
            data.report()
        path = self.root / "mapping.json"
        mapping = {
            "reference_sha256": c.digest(TAX),
            "predictions_sha256": c.digest(tax),
            "domain_ids": {"health": "health", "health.safety": "health.risk"},
            "tasks": {"advise": "advise"},
        }
        write(path, mapping)
        taxonomy = self.root / "original.json"
        write(taxonomy, TAX)
        report = data.report("--crosswalk", path, "--reference-taxonomy", taxonomy)
        self.assertEqual(report["fit"]["raw"]["domain_ids"]["recall"], c.rate(1, 1))
        self.assertEqual(report["fit"]["raw"]["tasks"]["outside_crosswalk"], 1)
        self.assertEqual(report["fit"]["raw"]["tasks"]["precision"], c.rate(1, 1))
        self.assertEqual(decision(report["calibration"][0], "task:new")["fit"]["labeled"], 0)
        taxonomy.write_text(json.dumps(TAX, indent=2))
        with self.assertRaises(ValueError):
            data.report("--crosswalk", path, "--reference-taxonomy", taxonomy)
        mapping["domain_ids"]["health"] = "law"
        write(path, mapping)
        with self.assertRaises(ValueError):
            data.report("--crosswalk", path)

    def test_choice_path_sentinels_partitions_and_ambiguous_labels(self):
        tax = deepcopy(TAX)
        tax["domains"].extend({"id": str(i)} for i in range(253))
        data = Snapshot(self.root, new_tax=tax)
        data.add(1)
        data.save()
        catalog = c.Catalog(data.roots[1], "j1")

        def questions(ids):
            return {
                key: (opt, ref)
                for key, opt, ref in c.choice_questions(
                    catalog, {"kind": "tool", "admission": GOOD, "domain_ids": ids}
                )
            }

        result = questions(["252"])
        self.assertEqual(result["root:group"], (["0", "1"], "1"))
        self.assertEqual(len(result["root:part:0"][0]), 254)
        self.assertEqual(result["root:part:1"], (["251", "252"], "252"))
        self.assertIsNone(questions(["health", "law"])["root:group"][1])
        self.assertEqual(questions(["health"])["specialty:health"][1], "health")
        self.assertEqual(
            questions(["health", "health.safety"])["specialty:health"][1], "health.safety"
        )
        self.assertEqual(questions(["unknown"])["root:part:0"][1], "unknown")

    def test_j2_shadow_null_admission_and_unknown_tasks_are_not_negative_labels(self):
        data = Snapshot(self.root, "health")
        ref, pred = data.add(5)
        pred.update(choices={}, ranked={})
        pred["raw"].update(admission=None)
        pred["raw"].pop("tasks")
        pred["layouts"][0]["question_keys"].append("group_fit")
        pred["checks"] = {"group_fit": {"score": 0.8, "status": "uncalibrated"}}
        ref["checks"] = {"group_fit": "pass"}
        report = data.report()
        held = report["holdout"]
        self.assertEqual(held["matched"], 1)
        self.assertEqual(held["raw"]["admission"]["agreement"], c.rate(0, 0))
        self.assertEqual(held["raw"]["tasks"]["rows"], 0)
        self.assertEqual(held["groups"]["health"]["checks"]["group_fit"]["agreement"], c.rate(0, 0))
        self.assertEqual(decision(report["calibration"][0], "group_fit")["holdout"]["labeled"], 1)

    def test_record_checksum_cache_binding_and_margin_boundary(self):
        data = self.data
        _, first = data.add(1)
        _, second = data.add(2)
        second["beam_width"] = 3
        data.save()
        first["raw"]["tasks"] = []
        write(data.files[1][0], first)
        report = c.compare(c.parser().parse_args(data.argv()))
        self.assertEqual(report["matching"]["incompatible"], 2)
        point = c.ranked_score(
            {"ranked": {"x": [["a", 0.7], ["b", 0.3]]}, "choices": {"x": "a"}}, "x", ["a", "b"], "a"
        )
        self.assertEqual(point.margin, 0.4)
        self.assertTrue(c.accepts(point, {"min_probability": 0.7, "min_margin": 0.4}))

    def test_symlink_duplicate_json_and_private_error_handling(self):
        self.data.add(1)
        self.data.save()
        target = self.data.files[1][0]
        real = self.root / PRIVATE
        target.rename(real)
        target.symlink_to(real)
        args = c.parser().parse_args(self.data.argv())
        self.assertEqual(c.compare(args)["matching"]["incompatible"], 1)
        manifest = self.data.roots[0] / self.data.name
        manifest.write_text('{"model":"PRIVATE_SENTINEL","model":"gpt-6-sol"}')
        stderr = io.StringIO()
        with self.assertRaises(SystemExit), redirect_stderr(stderr):
            c.main(self.data.argv())
        self.assertNotIn(PRIVATE, stderr.getvalue())
        self.assertNotIn(str(self.root), stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
