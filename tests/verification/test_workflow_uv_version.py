"""The `uv` every workflow installs (Consiliency/jevdrill#68): one version, named in each
`setup-uv` step, and installed only against a checksum the pinned action carries."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
UV_VERSION = "0.13.11"
SETUP_UV_STEPS = {
    "contracts.yml": 2,
    "experiment-phase.yml": 3,
    "experiment.yml": 1,
    "host.yml": 2,
    "learn.yml": 2,
    "route.yml": 2,
    "unit.yml": 1,
}


def test_every_setup_uv_step_names_the_one_version_and_requires_its_checksum():
    found = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        steps = [
            step
            for job in jobs.values()
            for step in job["steps"]
            if step.get("uses", "").startswith("astral-sh/setup-uv@")
        ]
        for step in steps:
            inputs = step.get("with", {})
            assert inputs.get("version") == UV_VERSION, path.name
            assert inputs.get("require-checksums") is True, path.name
            assert "version-file" not in inputs, path.name
            assert "checksum" not in inputs, path.name
        if steps:
            found[path.name] = len(steps)
    assert found == SETUP_UV_STEPS
