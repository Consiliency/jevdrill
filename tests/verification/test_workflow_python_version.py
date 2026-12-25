"""The Python the platform jobs run (Consiliency/jevdrill#43): one patch release, named in each
`setup-python` step, so that Linux, macOS and Windows test the same interpreter. Without the step
`uv` takes the runner image's own 3.14, and the images do not carry the same one."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
PYTHON_VERSION = "3.14.11"
# Every job that runs once per platform.
PLATFORM_JOBS = {
    ("contracts.yml", "platform"),
    ("experiment-phase.yml", "native"),
    ("host.yml", "native"),
    ("learn.yml", "native"),
    ("route.yml", "native"),
    ("unit.yml", "unit"),
}


def test_every_platform_job_selects_the_one_python_patch_release_before_it_installs():
    found = set()
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            steps = job["steps"]
            selected = [
                index
                for index, step in enumerate(steps)
                if step.get("uses", "").startswith("actions/setup-python@")
            ]
            for index in selected:
                assert steps[index]["with"] == {"python-version": PYTHON_VERSION}, (path.name, name)
            if "strategy" in job:
                found.add((path.name, name))
                assert len(selected) == 1, (path.name, name)
                assert "if" not in steps[selected[0]], (path.name, name)
                sync = next(
                    index for index, step in enumerate(steps) if "uv sync" in step.get("run", "")
                )
                assert selected[0] < sync, (path.name, name)
    assert found == PLATFORM_JOBS
    # The local pin names the same minor release.
    minor = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert PYTHON_VERSION.startswith(minor + ".")
