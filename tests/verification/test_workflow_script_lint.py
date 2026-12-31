"""The unit workflow lints every phase verifier under scripts/ (Consiliency/jevdrill#245)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_every_verifier_is_linted():
    workflow = yaml.safe_load((ROOT / ".github/workflows/unit.yml").read_text(encoding="utf-8"))
    runs = [step.get("run", "") for step in workflow["jobs"]["unit"]["steps"]]
    prefix = "uv run python -m ruff check scripts/"
    (found,) = [run for run in runs if run.startswith(prefix)]
    verifiers = {f"scripts/{path.name}" for path in (ROOT / "scripts").glob("verify_*.py")}
    assert verifiers
    assert set(found.split()[6:]) == verifiers
