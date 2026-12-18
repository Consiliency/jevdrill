"""Exercise real catalog stages and generated BAML against a synthetic loopback model."""

import json
import os
import threading
from decimal import Decimal
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest

TEXT = "Compare the design tradeoffs and verify the result. λ\nLicense: MIT"
DIGEST = sha256(TEXT.encode()).hexdigest()
METADATA = {"name": "Synthetic guide", "description": "Review designs."}
MODEL = "jev-1.14.0"
RATE = "0.000000042"
INPUT_TOKENS = 17
POLICY = dict(
    enabled=True, provider="typesafeai", model_revision=MODEL, disclosure_allowed=True,
    allowed_sources={"one": DIGEST}, cloud_allowed=True, local_only=False, remaining_calls=6,
    remaining_spend="1", input_rate=RATE, output_rate="0", max_input_tokens=3000,
    allow_long_context=True, long_context_max_input_tokens=64000, timeout_seconds=15,
)


def read(path):
    return json.loads(path.read_text())


def one(root, folder):
    path, = (root / folder).glob("*.json")
    return read(path)


class Request(NamedTuple):
    body: dict
    size: int
    long_header: str | None
    ledger: dict | None


def answer(key, question, model):
    if question["type"] == "noul":
        return dict(type="noul", noul=model.scores.get(key, 0.93))
    winner = model.choices[key]
    scores = dict.fromkeys(question["criteria"], 0.0)
    scores[winner] = 1.0
    return dict(type="choice", choice=winner, probabilities=scores)


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        for key in (name, name.lower()):
            monkeypatch.setenv(key, "http://127.0.0.1:1")
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, "127.0.0.1")

    import baml_sdk as sdk
    import catalog_domain_review as domain

    def forbid_sol(*args, **kwargs):
        pytest.fail("unauthorized Sol preflight or dispatch")

    monkeypatch.setattr(domain.worker, "preflight", forbid_sol)
    monkeypatch.setattr(domain.worker, "review_batch", forbid_sol)
    model = SimpleNamespace(
        requests=[], scores={}, omit=None, domain=domain, root=tmp_path,
        choices={"kind": "advisor", "admission": "needs_evaluation", "root": "computing",
                 "specialty:computing": "computing.design"},
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(raw)
            long = self.headers.get("typesafe-danger-zone-long-context")
            # Inspect the durable reservation while the transport is still in flight.
            budget = model.root / "budget.json"
            ledger = read(budget) if budget.exists() else None
            model.requests.append(Request(body, len(raw), long, ledger))
            answers = {key: answer(key, q, model) for key, q in body["questions"].items()
                       if key != model.omit}
            response = dict(model=MODEL, answers=answers, usage={"input_tokens": INPUT_TOKENS})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())

    observe = sdk.ObserveCatalog_sync
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("JEVDRILL_TEST_URL", url)

        def loopback(*args):
            if args[-1] is not False or os.environ.get("JEVDRILL_TEST_URL") != url:
                pytest.fail("unexpected catalog transport")
            return observe(*args[:-1], True)

        monkeypatch.setattr(sdk, "ObserveCatalog_sync", loopback)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield model
        finally:
            server.shutdown()
            thread.join()


def calibrated(shadow):
    """Bind fixture thresholds to a real shadow layout. No live calibration."""
    assert shadow["status"] == "shadow" and shadow["final"] is None
    fields = ("stage", "group", "model_revision", "taxonomy_sha256", "schema_sha256",
              "rubric_sha", "beam_width", "layouts")
    return POLICY | {"calibration": dict(
        {k: shadow[k] for k in fields}, approved=True, curation_confidence=0.84,
        choices={k: dict(min_probability=0.7, min_margin=0.2) for k in shadow["choices"]},
        nouls={k: dict(negative_max=0.2, positive_min=0.8) for k in shadow["nouls"]},
    )}


def check_wire(model, record):
    expected = [["kind", "admission"], ["root"], ["specialty:computing"],
                ["task:compare", "constraint:offline"]]
    independent = record["stage"] == "j2"
    if independent:
        expected[:1] = [[key for key, _ in model.domain.jev_checks("computing")], ["kind"]]
    assert [list(r.body["questions"]) for r in model.requests] == expected
    if independent:
        assert model.requests[0].long_header == "true"  # The full check list needs long context.
    total = Decimal(0)
    for i, (request, call, layout) in enumerate(
        zip(model.requests, record["calls"], record["layouts"], strict=True), 1
    ):
        body, size, long, ledger = request
        assert json.loads(body["state"]) == {"text": TEXT, "metadata": METADATA}
        assert body["model"] == MODEL
        if "root" in body["questions"]:
            criteria = body["questions"]["root"]["criteria"]
            assert list(criteria) == ["unknown", "education", "computing"]
        ordered = [(key, q["instructions"], list(q.get("criteria", {}).items()))
                   for key, q in body["questions"].items()]
        if independent:
            assert all("Independent suitability for computing." in q[1] for q in ordered)
            assert "TRIAGE_ONLY" not in str(body) and "needs_evaluation" not in str(body)
        digest = sha256(json.dumps(ordered, separators=(",", ":")).encode()).hexdigest()
        assert layout["layout_digest"] == call["layout_digest"] == digest
        assert layout["long_context"] == call["long_context"] == (size > POLICY["max_input_tokens"])
        assert long == ("true" if layout["long_context"] else None)
        amount = Decimal(RATE) * size
        total += amount
        assert Decimal(call["reserved_spend"]) == amount
        assert ledger == {"jev": {"calls": i, "reserved_spend": format(total, "f")}}
        assert call["attempted"] and call["usage"]["input_tokens"] == INPUT_TOKENS
        assert call["usage"]["output_tokens"] is None
    assert read(model.root / "budget.json") == model.requests[-1].ledger


@pytest.fixture
def j2_policy(tmp_path, model):
    """Run triage, select its eligible result and prepare an independent review."""
    worker = model.domain.worker
    manifest, taxonomy = tmp_path / "manifest.json", tmp_path / "taxonomy.json"
    (tmp_path / "source").write_bytes(TEXT.encode())
    worker.atomic_json(manifest, {"records": [dict(
        id="one", status="ok", repository="synthetic", path="SKILL.md", text_path="source",
        sha256=DIGEST, metadata=METADATA | {"outcome": "TRIAGE_ONLY"},
    )]})
    worker.atomic_json(taxonomy, dict(
        domains=[{"id": "education"}, {"id": "computing", "subdomains": [
            {"id": "computing.design", "name": "Design"}]}],
        task_facets=["compare"], constraint_facets=["offline"],
    ))
    policy = POLICY
    for name in ("j1-shadow", "j1"):
        model.root = root = tmp_path / name
        model.requests.clear()
        worker.prepare_jev(manifest, taxonomy, root, policy)
        worker.run_jev(root, policy)
        record = one(root, "predictions")
        check_wire(model, record)
        if name == "j1-shadow":
            policy = calibrated(record)
            assert not (root / "results").exists()
    assert record["layouts"] == policy["calibration"]["layouts"]
    review = one(root, "results")["review"]
    assert review["kind"] == "advisor" and review["admission"] == "needs_evaluation"
    assert review["domain_ids"] == ["computing.design"]
    assert review["evidence"][0]["source_excerpt"] == TEXT.splitlines()[0]
    count = len(model.requests)
    worker.run_jev(root, policy)
    assert len(model.requests) == count

    model.choices["kind"] = "workflow"
    model.root = tmp_path / "j2-shadow"
    model.requests.clear()
    model.domain.prepare(root, model.root, engine="jev", policy=POLICY)
    report = model.domain.run(model.root, engine="jev", policy=POLICY)
    shadow = one(model.root, "predictions")
    check_wire(model, shadow)
    assert report["unresolved"] == 1 and not report["results"]
    assert not (model.root / "results").exists()
    assert shadow["raw"]["admission"] is None
    assert shadow["checks"]["computing.verification"]["score"] == 0.93
    assert {check["status"] for check in shadow["checks"].values()} == {"uncalibrated"}
    assert shadow["cache_key"] != record["cache_key"]
    model.requests.clear()
    model.root = tmp_path / "j2"
    policy = calibrated(shadow)
    model.domain.prepare(root, model.root, engine="jev", policy=policy)
    return policy


def test_independent_decision_and_resume(model, j2_policy):
    model.scores["computing.verification"] = 0.5
    report = model.domain.run(model.root, engine="jev", policy=j2_policy)
    record = one(model.root, "predictions")
    check_wire(model, record)
    assert record["layouts"] == j2_policy["calibration"]["layouts"]
    assert record["checks"]["computing.verification"]["status"] == "ambiguous"
    assert report["completed"] == 1 and report["validated_admissions"] == 0
    result = one(model.root, "results")
    assert report["results"] == [result]
    assert result["group"] == "computing" and not result["prior_decisions_in_prompt"]
    review = result["review"]
    assert review == record["final"]
    assert review["admission"] == "deeper_review" and review["kind"] == "workflow"
    assert review["tasks"] == ["compare"] and review["rationale"] == ""
    assert "checks" not in result and "checks" not in review
    assert review["evidence"][0]["match_mode"] == "exact"
    assert review["evidence"][0]["source_excerpt"] == TEXT.splitlines()[0]
    count = len(model.requests)
    assert model.domain.run(model.root, engine="jev", policy=j2_policy) == report
    assert len(model.requests) == count


def test_missing_check_cannot_supply_an_admission(model, j2_policy):
    model.omit = "enough_context_to_judge"
    report = model.domain.run(model.root, engine="jev", policy=j2_policy)
    record = one(model.root, "predictions")
    assert report["errors"] == report["unresolved"] == 1
    assert record["checks"][model.omit]["status"] == "unresolved"
    assert record["raw"]["admission"] is None and record["final"] is None
    assert not (model.root / "results").exists()
    assert len(model.requests) == 1
    assert record["calls"][0]["usage"]["input_tokens"] == INPUT_TOKENS


def test_failed_classification_preserves_checks_and_only_retries_missing_work(model, j2_policy):
    model.omit = "kind"
    model.scores["computing.correctness"] = 0.07
    report = model.domain.run(model.root, engine="jev", policy=j2_policy)
    record = one(model.root, "predictions")
    assert report["errors"] == 1 and not report["results"]
    assert record["checks"]["computing.correctness"]["score"] == 0.07
    assert record["final"] is None and len(model.requests) == 2
    assert len(record["layouts"]) == 1
    assert model.domain.run(model.root, engine="jev", policy=j2_policy) == report
    assert len(model.requests) == 2

    model.omit = None
    model.scores.clear()  # Repeating the checks would now incorrectly yield a pass.
    report = model.domain.run(model.root, engine="jev", policy=j2_policy, retry_errors=True)
    record = one(model.root, "predictions")
    assert record["attempts"] == 2 and record["layouts"] == j2_policy["calibration"]["layouts"]
    assert len(record["calls"]) == len(model.requests) == POLICY["remaining_calls"]
    assert list(model.requests[2].body["questions"]) == ["kind"]
    assert read(model.root / "budget.json")["jev"]["calls"] == len(model.requests)
    review = report["results"][0]["review"]
    assert review["admission"] == "reject"
    assert "computing.correctness" in review["rationale"]
    assert "computing.verification" not in review["rationale"]
    assert review["evidence"][0]["source_excerpt"] == TEXT.splitlines()[0]


def test_disclosure_and_fallback_need_separate_permission(model, j2_policy):
    denied = j2_policy | {"allowed_sources": {}}
    report = model.domain.run(model.root, engine="jev", policy=denied)
    assert report["blocked"] == 1 and not model.requests
    assert not (model.root / "budget.json").exists()
    assert one(model.root, "predictions")["reason"] == "disclosure_denied"

    model.scores["task:compare"] = 0.5
    report = model.domain.run(model.root, engine="jev", policy=j2_policy)
    record = one(model.root, "predictions")
    check_wire(model, record)
    assert report["unresolved"] == 1 and not report["results"]
    assert record["escalation_requested"] and not record["escalation_completed"]
    assert record["reason"] == "disclosure_denied" and record["final"] is None
    assert not (model.root / "results").exists()


def legacy_references(tmp_path, domain):
    """Prepare legacy manifests locally and supply synthetic Sol envelopes."""
    worker = domain.worker
    triage = tmp_path / "legacy-j1"
    worker.prepare(tmp_path / "manifest.json", tmp_path / "taxonomy.json", triage)
    queue = read(triage / "queue.json")
    row, = queue["rows"]
    row["status"] = "complete"
    worker.atomic_json(triage / "queue.json", queue)
    review = dict(
        source_id="one", content_sha=DIGEST, kind="advisor", admission="needs_evaluation",
        tasks=["compare"], domain_ids=["computing.design"], dependencies=[], license="MIT",
        evidence=[dict(source_id="one", quote=TEXT.splitlines()[0])],
        curation_confidence=0.8, rationale="Synthetic legacy label",
    )
    metadata = dict(
        model=worker.MODEL, exit_code=0, source_hashes={"one": DIGEST},
        rubric_sha=queue["rubric_sha"],
        schema_sha256=worker.digest(json.dumps(worker.schema(queue["taxonomy"]), sort_keys=True)),
    )
    worker.atomic_json(triage / "results" / (row["cache_key"] + ".json"),
                       dict(review=review, metadata=metadata, rubric_sha=queue["rubric_sha"]))
    root = tmp_path / "legacy-j2"
    task, = domain.prepare(triage, root)["tasks"]
    result = domain._envelope(task["row"], dict(review, admission="reject"),
                              dict(metadata, rubric_sha=task["rubric_sha"]))
    worker.atomic_json(root / "results" / (task["row"]["cache_key"] + ".json"), result)


def test_comparison_counts_real_shadow_and_final_predictions(tmp_path, model, j2_policy, capsys):
    import catalog_agreement

    result, = model.domain.run(model.root, engine="jev", policy=j2_policy)["results"]
    assert result["review"]["admission"] == "needs_evaluation"
    assert result["review"]["rationale"] == ""
    check_wire(model, one(model.root, "predictions"))
    legacy_references(tmp_path, model.domain)
    model.requests.clear()
    for stage in ("j1", "j2"):
        for shadow in (True, False):
            predictions = tmp_path / (stage + ("-shadow" if shadow else ""))
            catalog_agreement.main([
                "--stage", stage, "--reference", str(tmp_path / ("legacy-" + stage)),
                "--predictions", str(predictions),
            ])
            report = json.loads(capsys.readouterr().out)
            assert report["identities"] == report["matching"]["matched"] == 1
            metrics = report["all_matched"]
            assert metrics["statuses"] == {"shadow" if shadow else "complete": 1}
            assert metrics["coverage"]["denominator"] == 1
            assert metrics["coverage"]["numerator"] == int(not shadow)
            assert metrics["raw"]["kind"]["agreement"]["denominator"] == 1
            raw = metrics["raw"]["admission"]["agreement"]
            assert raw["denominator"] == int(stage == "j1" or not shadow)
            assert raw["numerator"] == int(stage == "j1")
            assert metrics["accepted"]["admission"]["agreement"]["denominator"] == int(not shadow)
            usage = metrics["workload"]["jev"]
            assert usage["calls"] == (4 if stage == "j1" else 5)
            assert usage["input_tokens"]["known_sum"] == usage["calls"] * INPUT_TOKENS
            if stage == "j2":
                group = metrics["groups"]["computing"]
                assert group["matched"] == 1
                assert group["checks"]["group_fit"]["agreement"]["denominator"] == 0
    assert not model.requests
