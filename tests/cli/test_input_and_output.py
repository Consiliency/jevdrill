"""What the command answers when its input is missing or bad, or its output cannot be written."""

import json
import os
import subprocess
import sys
import time

import pytest

from jevdrill import cli
from tests.cli.test_cli import STORAGE_FAILURE, failure_class

COMMAND = [sys.executable, "-m", "jevdrill.cli"]
INVALID = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}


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


def maintain_from(path, tmp_path, *options):
    return subprocess.run(
        [*COMMAND, "--storage", str(tmp_path / "route.db"), *options]
        + ["--request-file", str(path), "maintenance"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=tmp_path,
        timeout=15,
        check=False,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFO in the file system")
def test_a_request_file_that_nobody_writes_ends_with_the_budget(tmp_path):
    """Consiliency/jevdrill#57. Opening a FIFO waits for a writer, and none comes."""
    path = tmp_path / "request"
    os.mkfifo(path)
    result = maintain_from(path, tmp_path, "--remaining-budget-ms", "500")
    assert result.returncode == 4
    assert json.loads(result.stdout) == STORAGE_FAILURE
    assert failure_class(result.stderr) == "TimeoutError"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFO in the file system")
def test_a_request_file_is_read_no_further_than_one_byte_over_the_limit(tmp_path):
    """Consiliency/jevdrill#57. The writer sends one byte too many and never closes the FIFO, so
    only a reader that stops there can answer before the budget ends."""
    path = tmp_path / "request"
    os.mkfifo(path)
    child = (
        "import sys, time\n"
        "with open(sys.argv[1], 'wb') as stream:\n"
        "    stream.write(b'x' * int(sys.argv[2]))\n"
        "    stream.flush()\n"
        "    time.sleep(60)\n"
    )
    writer = subprocess.Popen(
        [
            sys.executable,
            "-c",
            child,
            str(path),
            str(cli.MAX_INPUT_BYTES + 1),
        ]
    )
    try:
        result = maintain_from(path, tmp_path)
    finally:
        writer.kill()
        writer.wait()
    assert (result.returncode, result.stderr) == (2, b"")
    assert json.loads(result.stdout) == INVALID


@pytest.mark.parametrize(
    "raw",
    [b"[]", b'{"x":1,"x":2}', b"\xff", b" " * cli.MAX_INPUT_BYTES + b"{"],
    ids=["array", "duplicate-key", "not-utf-8", "oversized"],
)
def test_a_request_file_with_invalid_input_is_exit_2(tmp_path, raw):
    path = tmp_path / "request.json"
    path.write_bytes(raw)
    result = maintain_from(path, tmp_path)
    assert (result.returncode, result.stderr) == (2, b"")
    assert json.loads(result.stdout) == INVALID
