"""The check of its own environment that the EXPERIMENT runtime job makes before its proof.

Not in test_experiment_phase.py: the EXPERIMENT verifier runs that file on every platform and
refuses a skipped test."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]


@pytest.mark.skipif(sys.platform != "linux", reason="the runtime job runs on hosted Linux only")
@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ((b"SYNTHETIC_\xff_TOKEN",), b"SYNTHETIC_\xff_TOKEN "),
        ((b"PLAIN_\xff",), b""),
        ((b"synthetic_password", b"PLAIN"), b"synthetic_password "),
        ((), b""),
    ],
    ids=["a match that is not UTF-8", "no match that is not UTF-8", "a match", "no match"],
)
def test_the_environment_check_names_every_match_in_a_utf8_locale(names, expected):
    """The line itself, run with made-up names (Consiliency/jevdrill#253). In a UTF-8 locale
    `grep` reads a list that is not valid UTF-8 as a binary file: it prints no line of it and
    still exits 0, which the check would read as "no names"."""
    path = ROOT / ".github/workflows/experiment-phase.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["runtime"]["steps"]
    proof = next(step for step in steps if "--runtime" in step.get("run", ""))
    line = proof["run"].splitlines()[0]
    assert line.startswith("names=")
    environment = {b"PATH": os.fsencode(os.environ["PATH"]), b"LC_ALL": b"C.UTF-8"}
    result = subprocess.run(
        # The flags GitHub runs `shell: bash` with.
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", line + '\nprintf %s "$names"'],
        env=environment | dict.fromkeys(names, b"x"),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, expected), result.stderr
