"""What the command answers when its input is missing or bad, or its output cannot be written."""

import json
import subprocess
import sys
import time

import pytest

from jevdrill import cli
from tests.cli.test_cli import STORAGE_FAILURE, failure_class

COMMAND = [sys.executable, "-m", "jevdrill.cli"]


@pytest.mark.skipif(sys.platform == "win32", reason="the descriptor is closed by a POSIX shell")
@pytest.mark.parametrize("command", ["route", "maintenance", "experiment-run"])
def test_a_closed_standard_input_is_refused_at_once(tmp_path, command):
    """Consiliency/jevdrill#56. A wait for the end of the budget would name TimeoutError."""
    result = subprocess.run(
        ["sh", "-c", 'exec "$@" <&-', "sh", *COMMAND]
        + ["--storage", str(tmp_path / "route.db"), command],
        capture_output=True,
        cwd=tmp_path,
        timeout=30,
        check=False,
    )
    assert result.returncode == 4
    assert json.loads(result.stdout) == STORAGE_FAILURE
    assert failure_class(result.stderr) == "OSError"


def test_without_a_standard_input_the_answer_is_exit_4(tmp_path, capfd, monkeypatch):
    """Consiliency/jevdrill#56, on every platform: Python gives `None` for a missing stream."""
    monkeypatch.setattr(cli, "_STARTED", time.monotonic())
    monkeypatch.setattr(sys, "stdin", None)
    code = cli.main(["--storage", str(tmp_path / "route.db"), "route"])
    output = capfd.readouterr()
    assert code == 4 and json.loads(output.out) == STORAGE_FAILURE
    assert failure_class(output.err) == "OSError"
