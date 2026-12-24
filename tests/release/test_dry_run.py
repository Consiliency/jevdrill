"""EC-PREPARE-2: the dry run keeps the YAML and BAML authorities, and adoption separate."""

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "scripts/verify_prepare_dry_run.py"
RECORD = "evidence/PREPARE/adoption-dry-run.json"
SCHEMA = "schemas/Settings.json"
SDK_FILE = "src/baml_sdk/_typemap.py"

spec = importlib.util.spec_from_file_location("dry_run", ROOT / SCRIPT)
dry_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dry_run)

SKIPPED = shutil.ignore_patterns(
    *(".git", ".venv", ".baml", ".host", ".phase-loop", "node_modules", "__pycache__"),
    *(".pytest_cache", ".mypy_cache", ".ruff_cache", "adoption-dry-run.json"),
)


@pytest.fixture
def copied(tmp_path):
    """A copy of the checkout, with the home and temporary directories beside it."""
    shutil.copytree(ROOT, tmp_path / "checkout", ignore=SKIPPED)
    for name in ("home", "temporary"):
        (tmp_path / name).mkdir()
    return tmp_path


def run(copied, *arguments):
    home, temporary = str(copied / "home"), str(copied / "temporary")
    env = dict(os.environ, HOME=home, USERPROFILE=home)
    env.update(TMPDIR=temporary, TEMP=temporary, TMP=temporary)
    return subprocess.run(
        [sys.executable, str(copied / "checkout" / SCRIPT), *arguments],
        cwd=copied / "checkout",
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def snapshot(root):
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "directory"
        )
        for path in root.rglob("*")
    }


def test_the_run_writes_its_record_and_nothing_else(copied):
    before = snapshot(copied)
    result = run(copied)
    assert result.returncode == 0, result.stdout + result.stderr
    after = snapshot(copied)
    record = f"checkout/{RECORD}"
    assert after.pop(record) != "directory"
    # The record's own directory is new until another lane commits a file there.
    assert after.pop("checkout/evidence/PREPARE") == "directory"
    before.pop("checkout/evidence/PREPARE", None)
    assert after == before

    written = json.loads((copied / record).read_text(encoding="utf-8"))
    assert (written["status"], written["errors"]) == ("passed", [])
    assert written["canonical_adoption"] is False
    assert len(written["not_covered"]) == 2
    authorities = [row["path"] for row in written["authorities"]]
    assert {"docs/vocabulary.yaml", "baml_src/contracts.baml", "baml_src/boundary.json"} <= set(
        authorities
    )
    derived = {row["path"]: row["derived_from"] for row in written["derived"]}
    assert derived["docs/vocabulary.md"] == "docs/vocabulary.yaml"
    assert derived[SCHEMA] == derived[SDK_FILE] == "baml_src"
    assert not set(authorities) & set(derived)


@pytest.mark.parametrize("argument", ["--help", "--output=elsewhere", "elsewhere"])
def test_an_option_is_refused_and_nothing_is_written(copied, argument):
    before = snapshot(copied)
    assert run(copied, argument).returncode == 2
    assert snapshot(copied) == before


def edit_text(path, old, new):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")


@pytest.mark.parametrize(
    "path,old,new,error",
    [
        (
            "docs/vocabulary.md",
            "## Concepts",
            "## Edited",
            "docs/vocabulary.md was not generated from docs/vocabulary.yaml",
        ),
        (
            "baml_src/catalog.baml",
            "class ",
            "// edited\nclass ",
            "the SDK was not generated from baml_src",
        ),
        (
            "baml_src/boundary.json",
            '"schema_version"',
            '"edited": 1, "schema_version"',
            "the schemas were not generated from baml_src",
        ),
        (
            SCHEMA,
            '"type"',
            '"edited": 1, "type"',
            f"generated file and generator record differ: {SCHEMA}",
        ),
        (
            SDK_FILE,
            "import ",
            "EDITED = 1\nimport ",
            f"generated file and its recorded digest differ: {SDK_FILE}",
        ),
        (
            "src/baml_sdk/_inlinedbaml.py",
            "import ",
            "EDITED = 1\nimport ",
            "generated file and its recorded digest differ: src/baml_sdk/_inlinedbaml.py",
        ),
    ],
)
def test_a_generated_file_edited_as_if_an_authority_fails_the_run(copied, path, old, new, error):
    edit_text(copied / "checkout" / path, old, new)
    result = run(copied)
    assert result.returncode == 1
    written = json.loads((copied / "checkout" / RECORD).read_text(encoding="utf-8"))
    assert (written["status"], written["errors"]) == ("failed", [error])
    assert list((copied / "temporary").iterdir()) == []


@pytest.mark.parametrize("extra", ["src/baml_sdk/extra.py", "schemas/Extra.json"])
def test_a_file_the_generators_did_not_record_fails_the_run(copied, extra):
    (copied / "checkout" / extra).write_text("{}\n", encoding="utf-8")
    assert run(copied).returncode == 1
    written = json.loads((copied / "checkout" / RECORD).read_text(encoding="utf-8"))
    assert (written["status"], written["errors"]) == (
        "failed",
        [f"generated file and generator record differ: {extra}", f"not a generated file: {extra}"],
    )


@pytest.mark.parametrize(
    "path,text,error",
    [
        ("docs/vocabulary.yaml", "a: [", "ParserError"),
        ("src/baml_sdk/_boundary_schemas.json", "[]", "AttributeError"),
        ("src/baml_sdk/_boundary_schemas.json", "{", "JSONDecodeError"),
    ],
)
def test_broken_input_replaces_an_earlier_passed_record(copied, path, text, error):
    assert run(copied).returncode == 0
    (copied / "checkout" / path).write_text(text, encoding="utf-8")
    assert run(copied).returncode == 1
    written = json.loads((copied / "checkout" / RECORD).read_text(encoding="utf-8"))
    assert (written["status"], written["errors"]) == (
        "failed",
        [f"dry run not completed: {error}"],
    )
    assert list((copied / "temporary").iterdir()) == []


def test_a_run_stopped_midway_leaves_no_earlier_record(monkeypatch, tmp_path):
    record = tmp_path / RECORD
    record.parent.mkdir(parents=True)
    record.write_text('{"status": "passed"}', encoding="utf-8")

    def stopped(fixture):
        raise KeyboardInterrupt

    monkeypatch.setattr(dry_run, "ROOT", tmp_path)
    monkeypatch.setattr(dry_run, "dry_run", stopped)
    monkeypatch.setattr(sys, "argv", [SCRIPT])
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)
    with pytest.raises(KeyboardInterrupt):
        dry_run.main()
    assert not record.exists()


@pytest.mark.skipif(os.name == "nt", reason="creating a link needs a privilege on Windows")
@pytest.mark.parametrize(
    "case", ["schema", "directory", "sources", "vocabulary", "record", "record_directory"]
)
def test_a_link_is_refused_and_what_it_names_is_untouched(copied, case):
    checkout, outside = copied / "checkout", copied / "outside"
    outside.mkdir()
    record = checkout / RECORD
    if case == "schema":
        shutil.move(checkout / SCHEMA, outside / "kept.json")
        (checkout / SCHEMA).symlink_to(outside / "kept.json")
        error = f"link among the sources: {SCHEMA}"
    elif case == "directory":
        (outside / "kept.json").write_text("{}", encoding="utf-8")
        (checkout / "schemas/extra").symlink_to(outside, target_is_directory=True)
        error = "link among the sources: schemas/extra"
    elif case in ("sources", "vocabulary"):
        name = "baml_src" if case == "sources" else dry_run.VOCABULARY
        shutil.move(checkout / name, outside / "kept")
        (checkout / name).symlink_to(outside / "kept", target_is_directory=case == "sources")
        error = f"link among the sources: {name}"
    elif case == "record":
        (outside / "kept.json").write_text("{}", encoding="utf-8")
        record.parent.mkdir(parents=True, exist_ok=True)
        record.symlink_to(outside / "kept.json")
        error = "the record was a link"
    else:
        shutil.rmtree(record.parent, ignore_errors=True)
        record.parent.symlink_to(outside, target_is_directory=True)
        error = None
    before = snapshot(outside)
    assert run(copied).returncode == 1
    assert snapshot(outside) == before
    if error is not None:
        assert not record.is_symlink()
        written = json.loads(record.read_text(encoding="utf-8"))
        assert (written["status"], written["errors"]) == ("failed", [error])


@pytest.fixture(scope="module")
def built():
    return dry_run.build(ROOT)


def move(bundle, path, source, target, **fields):
    row = next(row for row in bundle[source] if row["path"] == path)
    bundle[source].remove(row)
    bundle[target].append({"path": path, "sha256": row["sha256"], **fields})


def swap(bundle):
    move(bundle, "docs/vocabulary.yaml", "authorities", "derived", derived_from=dry_run.GLOSSARY)
    move(bundle, dry_run.GLOSSARY, "derived", "authorities")


def drop(path):
    def change(bundle):
        bundle["derived"] = [row for row in bundle["derived"] if row["path"] != path]

    return change


def reattribute(bundle):
    row = next(row for row in bundle["derived"] if row["path"] == SCHEMA)
    row["derived_from"] = "docs/vocabulary.yaml"


def test_the_built_bundle_is_accepted(built):
    assert dry_run.check(ROOT, built) == []


@pytest.mark.parametrize(
    "change,errors",
    [
        (
            swap,
            [
                "generated file named as an authority: docs/vocabulary.md",
                "authority not named as one: docs/vocabulary.yaml",
                "generated file not named as derived: docs/vocabulary.md",
                "not a generated file: docs/vocabulary.yaml",
            ],
        ),
        (
            lambda b: move(b, SCHEMA, "derived", "authorities"),
            [
                f"generated file named as an authority: {SCHEMA}",
                f"generated file not named as derived: {SCHEMA}",
            ],
        ),
        (
            lambda b: move(b, SDK_FILE, "derived", "authorities"),
            [
                f"generated file named as an authority: {SDK_FILE}",
                f"generated file not named as derived: {SDK_FILE}",
            ],
        ),
        (drop(SDK_FILE), [f"generated file not named as derived: {SDK_FILE}"]),
        (drop(SCHEMA), [f"generated file not named as derived: {SCHEMA}"]),
        (drop("docs/vocabulary.md"), ["generated file not named as derived: docs/vocabulary.md"]),
        (
            lambda b: b["authorities"].append(
                {"path": dry_run.DECISIONS, "sha256": dry_run.digest(ROOT / dry_run.DECISIONS)}
            ),
            [f"unknown authority: {dry_run.DECISIONS}"],
        ),
        (reattribute, [f"wrong authority for a generated file: {SCHEMA}"]),
        (
            lambda b: b["authorities"].append(b["authorities"][0]),
            ["a file is named twice"],
        ),
        (
            lambda b: b["authorities"][0].update(sha256="0" * 64),
            ["digest differs: baml_src/boundary.json"],
        ),
    ],
)
def test_a_changed_bundle_is_rejected(built, change, errors):
    bundle = copy.deepcopy(built)
    change(bundle)
    assert dry_run.check(ROOT, bundle) == errors
