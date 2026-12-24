"""EC-PREPARE-2: each accepted decision and draft requirement maps to a control or stays open.

This checks the map, not a run: that a named control passed is the PREPARE verifier's to decide.
"""

import ast
import copy
import hashlib
import importlib.util
import json
import re
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
AMENDMENTS = "docs/contract-decisions.md"
# The PREPARE plan reads the JD-043 paragraph as covering this history entry too.
PLAN_READING = {"JD-060": "JD-043"}
# Parts the plan found not built ("Readings and points settled").
NOT_BUILT = {
    *("JD-007", "JD-036", "JD-038", "JD-042", "JD-046", "JD-051", "JD-052", "JD-053"),
    *("JD-061", "JD-074", "JD-075", "JD-080"),
}
FIELDS = {
    "implemented": {"controls"},
    "planned": {"open"},
    "context": {"reason"},
    "superseded": {"reason"},
    "deferred": {"scope", "changes_public_scope", "owner_record", "basis"},
}
COMMON = {"id", "source", "source_sha256", "status"}

spec = importlib.util.spec_from_file_location(
    "contract_coverage", ROOT / "scripts/check_contract_coverage.py"
)
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def amendments():
    text = (ROOT / AMENDMENTS).read_text(encoding="utf-8")
    return {row[1]: row[0] for row in re.finditer(r"^\*\*(JD-\d+), .+$", text, re.MULTILINE)}


def control_exists(control):
    """The control is a test function, by file and name, in this checkout."""
    path, _, name = control.partition("::")
    file = ROOT / path
    if not re.fullmatch(r"tests/[\w/]+/test_\w+\.py", path) or not file.is_file():
        return False
    tree = ast.parse(file.read_text(encoding="utf-8"))
    return name.startswith("test_") and any(
        isinstance(node, ast.FunctionDef) and node.name == name for node in tree.body
    )


def owner_record_exists(record):
    """The record quotes words that are in the named file."""
    if not isinstance(record, dict) or set(record) != {"source", "quote"} or not record["quote"]:
        return False
    file = ROOT / record["source"]
    return file.is_file() and record["quote"] in file.read_text(encoding="utf-8")


def check(document):
    errors = []
    units = contract.source_units(ROOT)
    mapped = {row["id"]: row for row in load("evidence/CONTRACT/coverage.json")["requirements"]}
    amended = amendments()
    counts = Counter(row["id"] for row in document["requirements"])
    errors += [f"missing entry: {identity}" for identity in mapped if not counts[identity]]
    errors += [f"duplicate entry: {identity}" for identity in counts if counts[identity] > 1]
    for row in document["requirements"]:
        identity, status = row["id"], row["status"]
        if identity not in mapped:
            errors.append(f"unknown entry: {identity}")
            continue
        origin = mapped[identity]
        source, content = units[identity]
        digest = hashlib.sha256(content.encode()).hexdigest()
        if (row["source"], row["source_sha256"]) != (source, digest):
            errors.append(f"stale source: {identity}")
        if status not in FIELDS:
            errors.append(f"unknown status: {identity}")
            continue
        extra = {"amended_by"} if "amended_by" in row else set()
        if set(row) != COMMON | FIELDS[status] | extra:
            errors.append(f"wrong fields: {identity}")
            continue
        if origin["status"] != "planned" and status != origin["status"]:
            errors.append(f"changed status: {identity}")
        if status in {"context", "superseded"} and row["reason"] != origin.get("reason"):
            errors.append(f"changed status: {identity}")
        if status == "implemented":
            controls = row["controls"]
            if not controls or len(set(controls)) != len(controls):
                errors.append(f"controls missing or repeated: {identity}")
            errors += [f"unknown control: {identity}" for c in controls if not control_exists(c)]
            if identity in NOT_BUILT:
                errors.append(f"part not built: {identity}")
        if status == "planned" and not row["open"].strip():
            errors.append(f"nothing named as open: {identity}")
        if status == "deferred":
            if not row["scope"].strip() or not isinstance(row["changes_public_scope"], bool):
                errors.append(f"deferral without scope: {identity}")
            # A new deferral is never this map's to decide, whatever it says of itself.
            needed = (
                row["changes_public_scope"]
                or identity.startswith("JD-")
                or origin["status"] != "deferred"
            )
            if (needed or row["owner_record"] is not None) and not owner_record_exists(
                row["owner_record"]
            ):
                errors.append(f"deferral without owner record: {identity}")
        paragraph = PLAN_READING.get(identity, identity)
        expected = None
        if paragraph in amended:
            expected = {
                "source": AMENDMENTS,
                "paragraph": paragraph,
                "paragraph_sha256": hashlib.sha256(amended[paragraph].encode()).hexdigest(),
                "basis": "plan_reading" if identity in PLAN_READING else "owner_decision",
            }
        if row.get("amended_by") != expected:
            errors.append(f"mapped to its original text: {identity}")
    return errors


def blockers(document):
    """The entries that keep EC-PREPARE-2 from being met."""
    return [row["id"] for row in document["requirements"] if row["status"] == "planned"]


@pytest.fixture
def document():
    return copy.deepcopy(load("evidence/decision-coverage.json"))


def entry(document, identity):
    return next(row for row in document["requirements"] if row["id"] == identity)


def test_repository_map(document):
    assert check(document) == []
    assert len(document["requirements"]) == 230


def test_a_planned_entry_blocks(document):
    planned = [row["id"] for row in document["requirements"] if row["status"] == "planned"]
    assert blockers(document) == planned
    assert set(planned) >= NOT_BUILT
    for row in document["requirements"]:
        if row["id"] not in ("JD-001", "JD-007"):
            row["status"] = "implemented"
    assert blockers(document) == ["JD-007"]


def test_owner_decisions_take_precedence(document):
    """JD-043 and JD-079, and JD-045, which the owner decided after the plan was written."""
    assert set(amendments()) == {"JD-043", "JD-045", "JD-079"}
    for identity in ("JD-043", "JD-045", "JD-079"):
        assert entry(document, identity)["amended_by"]["basis"] == "owner_decision"
    assert entry(document, "JD-060")["amended_by"]["basis"] == "plan_reading"


def implement(controls):
    def change(document):
        row = entry(document, "JD-004")
        del row["open"]
        row.update(status="implemented", controls=controls)

    return change


def implement_not_built(document):
    row = entry(document, "JD-007")
    del row["open"]
    row.update(status="implemented", controls=entry(document, "JD-001")["controls"])


def defer(identity, **changes):
    def change(document):
        row = entry(document, identity)
        for field in ("open", "controls"):
            row.pop(field, None)
        row.update(
            status="deferred",
            scope="Synthetic scope.",
            changes_public_scope=False,
            owner_record=None,
            basis="synthetic",
        )
        row.update(changes)

    return change


def set_field(identity, field, value):
    return lambda document: entry(document, identity).__setitem__(field, value)


REAL = "tests/contracts/test_vocabulary.py::test_owned_usage"


@pytest.mark.parametrize(
    "change,error",
    [
        (lambda d: d["requirements"].pop(0), "missing entry: JD-001"),
        (lambda d: d["requirements"].append(d["requirements"][0]), "duplicate entry: JD-001"),
        (
            lambda d: d["requirements"].append(dict(d["requirements"][0], id="JD-999")),
            "unknown entry: JD-999",
        ),
        (set_field("JD-001", "source_sha256", "0" * 64), "stale source: JD-001"),
        (set_field("JD-001", "status", "passed"), "unknown status: JD-001"),
        (set_field("JD-004", "passed", True), "wrong fields: JD-004"),
        (set_field("JD-004", "open", " "), "nothing named as open: JD-004"),
        (set_field("DRAFT-24.01", "reason", "changed"), "changed status: DRAFT-24.01"),
        (implement([]), "controls missing or repeated: JD-004"),
        (implement([REAL, REAL]), "controls missing or repeated: JD-004"),
        (implement([REAL.replace("owned", "absent")]), "unknown control: JD-004"),
        (implement([REAL.replace("vocabulary", "absent")]), "unknown control: JD-004"),
        (implement(["scripts/lint_vocabulary.py::check"]), "unknown control: JD-004"),
        (implement_not_built, "part not built: JD-007"),
        (defer("JD-004"), "deferral without owner record: JD-004"),
        (defer("DRAFT-4.01"), "deferral without owner record: DRAFT-4.01"),
        (
            defer("JD-004", owner_record={"source": AMENDMENTS, "quote": "words not there"}),
            "deferral without owner record: JD-004",
        ),
        (defer("DRAFT-20.07", scope=""), "deferral without scope: DRAFT-20.07"),
        (
            defer("DRAFT-20.07", changes_public_scope=True),
            "deferral without owner record: DRAFT-20.07",
        ),
        (
            lambda d: entry(d, "JD-043").pop("amended_by"),
            "mapped to its original text: JD-043",
        ),
        (
            lambda d: entry(d, "JD-079").pop("amended_by"),
            "mapped to its original text: JD-079",
        ),
        (
            lambda d: entry(d, "JD-060")["amended_by"].update(basis="owner_decision"),
            "mapped to its original text: JD-060",
        ),
    ],
)
def test_a_changed_map_is_rejected(document, change, error):
    change(document)
    assert check(document) == [error]
