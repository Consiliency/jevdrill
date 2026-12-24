"""Dry-run a source bundle that names the YAML and BAML authorities. It adopts nothing.

The bundle calls the authored files authorities and every generated file derived. The check
does not trust those names: it reads what the generators themselves recorded. EC-PREPARE-2's
other clauses, source roles and the HTML representation, have no public contract to check.
"""

import ast
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RECORD = "evidence/PREPARE/adoption-dry-run.json"
VOCABULARY = "docs/vocabulary.yaml"
GLOSSARY = "docs/vocabulary.md"
# Read by the glossary renderer; not part of the bundle.
DECISIONS = "specs/jevdrill-design-input.md"
SDK = "src/baml_sdk"
# In the SDK's directory, and not in the compiler's own list of its files.
SDK_RECORDS = {
    ".baml-generator-output-root",
    ".baml-generator-output.json",
    "_boundary_schemas.json",
}
NOT_COVERED = {
    "Brownfield dry-run artifacts preserve source roles": "no public source-role contract",
    "HTML-to-harness representation checks": "no public HTML producer shown to be the check",
}


def files(root: Path, directory: str) -> list[str]:
    found = []
    for parent, names, members in os.walk(root / directory):
        names[:] = [name for name in names if name not in {".baml", "__pycache__"}]
        found += [(Path(parent) / name).relative_to(root).as_posix() for name in members]
    return sorted(found)


def links(root: Path) -> list[str]:
    """Links among the sources. Each could stand for something outside the checkout."""
    named = ("src", "docs", "specs", "baml_src", SDK, "schemas", VOCABULARY, GLOSSARY, DECISIONS)
    found = [name for name in named if (root / name).is_symlink()]
    for directory in ("baml_src", SDK, "schemas"):
        for parent, names, members in os.walk(root / directory):
            entries = [Path(parent) / name for name in [*names, *members]]
            found += [path.relative_to(root).as_posix() for path in entries if path.is_symlink()]
            names[:] = [name for name in names if name not in {".baml", "__pycache__"}]
    return sorted(found)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def authored(root: Path) -> list[str]:
    return [
        path
        for path in files(root, "baml_src")
        if path.endswith(".baml") or path == "baml_src/boundary.json"
    ]


def build(root: Path) -> dict[str, Any]:
    """Name each file's role by where it is kept."""
    return {
        "schema_version": 1,
        "authorities": [
            {"path": path, "sha256": digest(root / path)} for path in [*authored(root), VOCABULARY]
        ],
        "derived": [
            {"path": path, "derived_from": source, "sha256": digest(root / path)}
            for path, source in [
                *((path, "baml_src") for path in files(root, SDK) + files(root, "schemas")),
                (GLOSSARY, VOCABULARY),
            ]
        ],
    }


def embedded_sources(root: Path) -> dict[str, str]:
    """The BAML text the compiler copied into the SDK, without importing the SDK."""
    tree = ast.parse((root / SDK / "_baml_sources.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "FILES"
            and node.value is not None
        ):
            return dict(ast.literal_eval(node.value))
    raise ValueError("the SDK names no BAML sources")


def rendered_glossary(root: Path) -> str:
    spec = importlib.util.spec_from_file_location(
        "render_vocabulary", ROOT / "scripts/render_vocabulary.py"
    )
    if spec is None or spec.loader is None:
        raise ValueError("no glossary renderer")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.render(root / VOCABULARY, root))


def generated(root: Path) -> tuple[dict[str, str], list[str]]:
    """Each generated file with its authority, by the generators' own records."""
    errors = []
    listed = json.loads((root / SDK / ".baml-generator-output.json").read_text(encoding="utf-8"))
    sdk = {f"{SDK}/{row['relative_path']}" for row in listed["files"]}
    sdk |= {f"{SDK}/{name}" for name in SDK_RECORDS}
    # The bytes as they are, as check_generated_contracts.py compares them with this record.
    for row in listed["files"]:
        file = root / SDK / row["relative_path"]
        if file.is_file() and digest(file) != row["sha256"]:
            errors.append(
                f"generated file and its recorded digest differ: {SDK}/{row['relative_path']}"
            )
    exported = json.loads((root / SDK / "_boundary_schemas.json").read_text(encoding="utf-8"))
    schemas = {f"schemas/{name}": value for name, value in exported.items()}
    for path in sorted(sdk.symmetric_difference(files(root, SDK))):
        errors.append(f"generated file and generator record differ: {path}")
    for path in sorted(set(schemas).symmetric_difference(files(root, "schemas"))):
        errors.append(f"generated file and generator record differ: {path}")
    for path, value in schemas.items():
        file = root / path
        if file.is_file() and json.loads(file.read_text(encoding="utf-8")) != value:
            errors.append(f"generated file and generator record differ: {path}")
    sources = {
        path.removeprefix("baml_src/"): (root / path).read_text(encoding="utf-8")
        for path in authored(root)
        if path.endswith(".baml")
    }
    if embedded_sources(root) != sources:
        errors.append("the SDK was not generated from baml_src")
    boundary = json.loads((root / "baml_src/boundary.json").read_text(encoding="utf-8"))
    if schemas.get("schemas/boundary.json") != boundary:
        errors.append("the schemas were not generated from baml_src")
    if (root / GLOSSARY).read_text(encoding="utf-8") != rendered_glossary(root):
        errors.append(f"{GLOSSARY} was not generated from {VOCABULARY}")
    return {**dict.fromkeys(sorted(sdk | set(schemas)), "baml_src"), GLOSSARY: VOCABULARY}, errors


def check(root: Path, bundle: dict[str, Any]) -> list[str]:
    derived, errors = generated(root)
    authorities = [*authored(root), VOCABULARY]
    named = [row["path"] for row in bundle["authorities"]]
    named_derived = {row["path"]: row["derived_from"] for row in bundle["derived"]}
    for path in named:
        if path in derived:
            errors.append(f"generated file named as an authority: {path}")
        elif path not in authorities:
            errors.append(f"unknown authority: {path}")
    for path in authorities:
        if path not in named:
            errors.append(f"authority not named as one: {path}")
    for path, source in derived.items():
        if path not in named_derived:
            errors.append(f"generated file not named as derived: {path}")
        elif named_derived[path] != source:
            errors.append(f"wrong authority for a generated file: {path}")
    for path in named_derived:
        if path not in derived:
            errors.append(f"not a generated file: {path}")
    rows = [*bundle["authorities"], *bundle["derived"]]
    if len({row["path"] for row in rows}) != len(rows):
        errors.append("a file is named twice")
    for row in rows:
        file = root / row["path"]
        if not file.is_file() or digest(file) != row["sha256"]:
            errors.append(f"digest differs: {row['path']}")
    return errors


def dry_run(fixture: Path) -> tuple[dict[str, Any], list[str]]:
    """Copy the sources into the fixture, write the bundle there and check what was written."""
    linked = links(ROOT)
    if linked:
        return {"authorities": [], "derived": []}, [f"link among the sources: {p}" for p in linked]
    for directory in ("baml_src", SDK, "schemas"):
        for path in files(ROOT, directory):
            (fixture / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, fixture / path)
    for path in (VOCABULARY, GLOSSARY, DECISIONS):
        (fixture / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, fixture / path)
    written = fixture / "bundle.json"
    written.write_text(json.dumps(build(fixture), indent=1) + "\n", encoding="utf-8")
    bundle = json.loads(written.read_text(encoding="utf-8"))
    return bundle, check(fixture, bundle)


def main() -> int:
    if len(sys.argv) > 1:
        print("verify_prepare_dry_run.py takes no option", file=sys.stderr)
        return 2
    # The renderer is loaded from the checkout, which must stay as it was.
    sys.dont_write_bytecode = True
    path = ROOT / RECORD
    if path.parent.is_symlink() or path.parent.parent.is_symlink():
        print("the record's directory is a link", file=sys.stderr)
        return 1
    # However this run ends, no earlier record is left. A link goes; what it names stays.
    linked = path.is_symlink()
    path.unlink(missing_ok=True)
    bundle: dict[str, Any] = {"authorities": [], "derived": []}
    try:
        with tempfile.TemporaryDirectory(prefix="jevdrill-dry-run-") as temporary:
            bundle, errors = dry_run(Path(temporary))
    except Exception as error:  # noqa: BLE001 - Any failure is recorded as one.
        errors = [f"dry run not completed: {type(error).__name__}"]
    if linked:
        errors.append("the record was a link")
    record = {
        "schema_version": 1,
        "phase": "PREPARE",
        "clause": "EC-PREPARE-2: YAML/BAML authority",
        "status": "failed" if errors else "passed",
        "errors": errors,
        "authorities": bundle["authorities"],
        "derived": bundle["derived"],
        "not_covered": NOT_COVERED,
        "canonical_adoption": False,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"status": record["status"], "errors": errors}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
