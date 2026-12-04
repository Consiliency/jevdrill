"""The script that times the readiness probe on the image's first start. Every case runs it
against a stand-in runner and a supplied clock; no test calls docker."""

import importlib.util
import re
import subprocess
from pathlib import Path
from uuid import UUID

import pytest

from jevdrill.contracts import ContractError

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location(
    "time_development_probe", ROOT / "scripts/time_development_probe.py"
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

IMAGE_ID = "sha256:" + "e" * 64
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
        self.images = []
        self.calls = []

    def make(self, image_id):
        self.images.append(image_id)
        return self

    def evaluate(self, source, inputs, deadline, *, run_id=None):
        self.calls.append((source, inputs, deadline, run_id))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def run(monkeypatch, capsys):
    def run(stand_in, argv=(IMAGE_ID,)):
        monkeypatch.setattr(probe, "make_runner", stand_in.make)
        monkeypatch.setattr(probe, "monotonic", Clock())
        code = probe.main(list(argv))
        out, err = capsys.readouterr()
        return code, out.splitlines(), err

    return run


def line(label, status, answers, duration):
    return (
        f"probe on the {label} start: status={status} answers={answers} "
        f"duration_ms={duration} wall_ms=500 deadline_s={probe.DEADLINE_SECONDS}"
    )


COMPLETED = {"status": "completed", "inputs_unchanged": True, "image_id": IMAGE_ID}
# Each status on both calls, in the shapes the product's runner returns it, and the two lines.
RETURNED = {
    "completed": (
        ({**COMPLETED, "answers": [1], "duration_ms": 3680}, ("ok", 3680)),
        ({**COMPLETED, "answers": [2], "duration_ms": 412}, ("wrong", 412)),
    ),
    "timeout": (
        ({**COMPLETED, "status": "timeout", "answers": [1], "duration_ms": 30012}, ("ok", 30012)),
        ({"status": "timeout", "answers": None}, ("none", "none")),
    ),
    "failed": (
        ({"status": "failed", "answers": None}, ("none", "none")),
        ({"status": "failed", "answers": None}, ("none", "none")),
    ),
    "invalid_output": (
        ({"status": "invalid_output", "answers": None}, ("none", "none")),
        ({"status": "invalid_output"}, ("none", "none")),
    ),
}


@pytest.mark.parametrize("status", list(RETURNED))
def test_every_returned_status_prints_two_lines_and_ends_without_error(run, status):
    (first, first_fields), (second, second_fields) = RETURNED[status]
    code, out, err = run(StandIn(first, second))
    assert code == 0 and err == ""
    assert out == [
        line("first", status, *first_fields),
        line("second", status, *second_fields),
    ]


@pytest.mark.parametrize(
    "error",
    [
        ContractError(SECRET),
        OSError(SECRET),
        subprocess.TimeoutExpired([SECRET], 30),
    ],
    ids=["ContractError", "OSError", "TimeoutExpired"],
)
def test_an_exception_prints_its_class_name_alone_and_ends_without_error(run, error):
    code, out, err = run(StandIn(error, error))
    name = type(error).__name__
    assert code == 0 and err == ""
    assert out == [
        line("first", f"raised:{name}", "none", "none"),
        line("second", f"raised:{name}", "none", "none"),
    ]
    assert SECRET not in "\n".join(out)


def test_both_calls_are_the_readiness_checks_with_30_seconds_and_a_new_run_id(run):
    stand_in = StandIn(*(outcome for outcome, _ in RETURNED["completed"]))
    code, _, _ = run(stand_in)
    assert code == 0
    assert stand_in.images == [IMAGE_ID]
    # The clock reads 1000.0 before the first call and 1001.0 before the second.
    assert [call[:3] for call in stand_in.calls] == [
        ("function solve(x) { return x; }", [[1]], 1030.0),
        ("function solve(x) { return x; }", [[1]], 1031.0),
    ]
    run_ids = [call[3] for call in stand_in.calls]
    assert len(set(run_ids)) == 2
    assert all(str(UUID(run_id)) == run_id for run_id in run_ids)


def test_the_products_readiness_check_passes_the_same_source_and_inputs():
    text = (ROOT / "src/jevdrill/integrations/development.py").read_text(encoding="utf-8")
    call = re.findall(
        r"self\.container\.evaluate\(\s*(.*?),\s*(\[.*?\]),\s*monotonic\(\) \+ 2,", text
    )
    assert call == [(f'"{probe.SOURCE}"', repr(probe.INPUTS))]


def test_any_other_argument_count_is_refused_before_a_call(run):
    for argv in ((), (IMAGE_ID, IMAGE_ID)):
        stand_in = StandIn()
        code, out, err = run(stand_in, argv)
        assert code != 0 and out == [] and err.startswith("usage:")
        assert stand_in.images == [] and stand_in.calls == []
