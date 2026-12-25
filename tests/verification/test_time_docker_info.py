"""The script that times the readiness check's `docker info` before the runtime proof. Eight
cases run it against a stand-in for its `subprocess.run` and a supplied clock, two through the
real `subprocess.run` with a child process that is not docker, and one reads the product's call
as text. No test runs docker."""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location(
    "time_docker_info", ROOT / "scripts/time_docker_info.py"
)
timer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timer)

OUTPUT_MARKER = "output-marker-that-must-never-be-printed"
ERROR_MARKER = "error-marker-that-must-never-be-printed"
SECRET = "message text that must never be printed"


class Clock:
    """A monotonic clock that moves half a second at each reading."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        reading = self.now
        self.now += 0.5
        return reading


class StandIn:
    """Records each call and answers it from `outcomes`, in order; an exception is raised."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def completed(returncode, stdout, stderr=b""):
    return subprocess.CompletedProcess(timer.COMMAND, returncode, stdout, stderr)


@pytest.fixture
def run(monkeypatch, capsys):
    def run(stand_in, argv=()):
        monkeypatch.setattr(timer, "subprocess", SimpleNamespace(run=stand_in))
        monkeypatch.setattr(timer, "monotonic", Clock())
        code = timer.main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return run


def line(label, status, shape, wall="500"):
    return (
        f"docker info, {label} call: status={status} json={shape} "
        f"wall_ms={wall} deadline_s={timer.DEADLINE_SECONDS}"
    )


def lines(status, shape):
    return [line("first", status, shape), line("second", status, shape)]


def test_a_json_object_on_both_calls_prints_two_lines_and_never_the_output(run):
    stdout = ('{"OSType": "linux", "Name": "' + OUTPUT_MARKER + '"}').encode()
    stand_in = StandIn(*(completed(0, stdout, ERROR_MARKER.encode()) for _ in range(2)))
    code, out, err = run(stand_in)
    assert code == 0 and err == ""
    assert out.splitlines() == lines("exit:0", "object")
    assert OUTPUT_MARKER not in out + err and ERROR_MARKER not in out + err


def test_output_that_is_not_json_reads_as_invalid(run):
    code, out, _ = run(StandIn(*(completed(0, b"not json") for _ in range(2))))
    assert code == 0
    assert out.splitlines() == lines("exit:0", "invalid")


def test_json_that_is_not_an_object_reads_as_other(run):
    code, out, _ = run(StandIn(*(completed(0, b"[1]") for _ in range(2))))
    assert code == 0
    assert out.splitlines() == lines("exit:0", "other")


def test_a_non_zero_exit_prints_its_code_and_no_json_and_ends_without_error(run):
    code, out, _ = run(StandIn(*(completed(1, b"{}", b"error text") for _ in range(2))))
    assert code == 0
    assert out.splitlines() == lines("exit:1", "none")


def test_a_missing_program_prints_its_class_name_alone(run):
    error = FileNotFoundError(2, SECRET)
    code, out, err = run(StandIn(error, error))
    assert code == 0 and err == ""
    assert out.splitlines() == lines("raised:FileNotFoundError", "none")
    assert SECRET not in out


def test_a_call_past_its_limit_prints_its_class_name_alone(run):
    error = subprocess.TimeoutExpired(timer.COMMAND, 30, output=SECRET.encode())
    code, out, err = run(StandIn(error, error))
    assert code == 0 and err == ""
    assert out.splitlines() == lines("raised:TimeoutExpired", "none")
    assert SECRET not in out


def test_both_calls_are_the_products_command_with_30_seconds(run):
    stand_in = StandIn(*(completed(0, b"{}") for _ in range(2)))
    code, _, _ = run(stand_in)
    assert code == 0
    call = (
        (["docker", "info", "--format", "{{json .}}"],),
        {"capture_output": True, "check": False, "timeout": 30},
    )
    assert stand_in.calls == [call, call]


def test_the_products_readiness_check_runs_the_same_command_with_5_seconds():
    # As text, and it decides nothing about the value: a lane that changes the product's command
    # or its 5 seconds changes this case, the workflow's comment and the plan's words together.
    text = (ROOT / "src/jevdrill/integrations/development.py").read_text(encoding="utf-8")
    calls = re.findall(
        r"subprocess\.run\(\s*(\[[^\]]*\]),\s*capture_output=True,\s*check=False,"
        r"\s*timeout=5,\s*\)",
        text,
    )
    assert len(calls) == 1
    assert calls[0] == "[" + ", ".join(f'"{word}"' for word in timer.COMMAND) + "]"


def test_an_argument_is_refused_before_a_call(run):
    stand_in = StandIn()
    code, out, err = run(stand_in, ["unexpected"])
    assert code != 0 and out == "" and err.startswith("usage:")
    assert stand_in.calls == []


def real_lines(out, status, shape):
    """The two lines of a real call: as `lines`, with any `wall_ms` of digits."""
    patterns = [
        re.escape(line(label, status, shape, wall="WALL")).replace("WALL", r"\d+")
        for label in timer.LABELS
    ]
    printed = out.splitlines()
    return len(printed) == len(patterns) and all(
        re.fullmatch(pattern, text) for pattern, text in zip(patterns, printed, strict=True)
    )


def test_a_real_child_process_that_prints_a_json_object(monkeypatch, capsys):
    monkeypatch.setattr(timer, "COMMAND", [sys.executable, "-c", "print('{}')"])
    code = timer.main([])
    out, err = capsys.readouterr()
    assert code == 0 and err == ""
    assert real_lines(out, "exit:0", "object"), out


def test_a_real_call_of_a_program_that_does_not_exist(monkeypatch, capsys):
    # Python's documentation names OSError for a program that does not exist and no narrower
    # class, and on some hosts no exception at all but a non-zero exit. So this case makes the
    # same call itself, and the script's lines must say what that call did.
    command = ["jevdrill-no-such-program-sl24"]
    try:
        reference = subprocess.run(command, capture_output=True, check=False, timeout=30)
    except OSError as caught:
        status = f"raised:{type(caught).__name__}"
    else:
        assert reference.returncode != 0
        status = f"exit:{reference.returncode}"
    monkeypatch.setattr(timer, "COMMAND", command)
    code = timer.main([])
    out, err = capsys.readouterr()
    assert code == 0 and err == ""
    assert real_lines(out, status, "none"), out
