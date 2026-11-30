"""The conformance fixture's child helper keeps each failed case's text and each child's time.

Each test drives the real helper (tests/conformance/conftest.py) with a real pytest child that
loads the real reporting hook (research/evaluation/host/conftest.py), copied beside the child's
tests. None of them runs the probes or the companion.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixture = _load("host_conformance_fixture", "tests/conformance/conftest.py")
verifier = _load("host_watchdog_verifier", "scripts/verify_host_phase.py")

# Children that end by themselves get a limit they cannot race; the watchdog test's child
# outlasts its own limit on purpose.
SELF_ENDING = 60
WATCHDOG = 10


def child(tmp_path, source, *extra):
    """A pytest child of its own, with the hook beside its tests; its command, env and case log."""
    directory = tmp_path / "child"
    directory.mkdir()
    (directory / "pytest.ini").write_text("[pytest]\n")
    shutil.copyfile(ROOT / "research/evaluation/host/conftest.py", directory / "conftest.py")
    (directory / "test_child.py").write_text(textwrap.dedent(source))
    case_log = tmp_path / "cases.jsonl"
    case_log.write_text("")
    env = {
        **os.environ,
        fixture.CASE_LOG_VARIABLE: str(case_log),
        "PYTHONUNBUFFERED": "1",
    }
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-v",
        "-p",
        "no:cacheprovider",
        "--override-ini=addopts=",
        f"--rootdir={directory}",
        str(directory / "test_child.py"),
        *extra,
    ]
    return command, directory, env, case_log


def run(tmp_path, source, *extra, timeout=SELF_ENDING):
    command, directory, env, case_log = child(tmp_path, source, *extra)
    output = tmp_path / "witness.json"
    try:
        result = fixture.run_child(
            command,
            cwd=directory,
            env=env,
            timeout=timeout,
            name="probe child",
            case_log=case_log,
            output=output,
        )
    except pytest.fail.Exception as failure:
        return None, str(failure), json.loads(output.read_text())
    return result, None, output


def test_a_watchdog_stop_keeps_the_failed_case_text_and_the_elapsed_time(tmp_path):
    _, message, record = run(
        tmp_path,
        """
        import time

        def test_fails_first():
            assert 1 == 2, "FIRST-CASE-SENTINEL"

        def test_outlasts_the_watchdog():
            time.sleep(120)
        """,
        timeout=WATCHDOG,
    )
    failure = record["child_failure"]
    assert failure["ended"] == "stopped by its watchdog" and failure["exit_code"] is None
    assert failure["watchdog_seconds"] == WATCHDOG
    assert WATCHDOG <= failure["elapsed_seconds"] < WATCHDOG + 30
    assert failure["case_in_flight"].endswith("::test_outlasts_the_watchdog")
    [failed] = failure["failed_cases"]
    assert failed["id"].endswith("::test_fails_first") and failed["outcome"] == "failed"
    assert "FIRST-CASE-SENTINEL" in failed["text"] and failed["seconds"] >= 0
    # The case in flight has its setup line only, and is said to be unfinished, not passed.
    assert [
        (case["id"].split("::")[1], case["outcome"], case["finished"]) for case in failure["cases"]
    ] == [("test_fails_first", "failed", True), ("test_outlasts_the_watchdog", "unfinished", False)]
    assert failure["case_log"] == {
        "kept": True,
        "read": True,
        "torn_last_line": False,
        "unreadable_lines": 0,
        "lost_lines": 0,
    }
    # The log message keeps today's form and adds the elapsed time and each failed case's line.
    assert f"probe child exceeded its {WATCHDOG} s watchdog; last test id: " in message
    assert "probe child elapsed: " in message
    assert "::test_fails_first failed (" in message and "FIRST-CASE-SENTINEL" in message
    # It reduces as no witness at all.
    assert not {"records", "assertions", "companion_discovery"} & set(record)
    assert verifier.witness_errors(record, "Linux") == verifier.witness_errors(None, "Linux")


def test_a_non_zero_exit_keeps_setup_errors_and_failures(tmp_path):
    _, message, record = run(
        tmp_path,
        """
        import pytest

        @pytest.fixture
        def broken():
            raise RuntimeError("SETUP-SENTINEL")

        def test_setup_errors(broken):
            pass

        def test_fails():
            assert False, "CALL-SENTINEL"

        def test_passes():
            pass
        """,
    )
    failure = record["child_failure"]
    assert failure["ended"] == "exited non-zero" and failure["exit_code"] == 1
    assert failure["case_in_flight"] is None
    assert {case["id"].split("::")[1]: case["outcome"] for case in failure["cases"]} == {
        "test_setup_errors": "error",
        "test_fails": "failed",
        "test_passes": "passed",
    }
    texts = {case["id"].split("::")[1]: case["text"] for case in failure["failed_cases"]}
    assert set(texts) == {"test_setup_errors", "test_fails"}
    assert "SETUP-SENTINEL" in texts["test_setup_errors"] and "CALL-SENTINEL" in texts["test_fails"]
    assert all(case["finished"] for case in failure["cases"])
    # Today's message (the child's whole output) is kept, with the elapsed time added.
    assert "short test summary info" in message and "probe child elapsed: " in message
    assert verifier.witness_errors(record, "Darwin") == verifier.witness_errors(None, "Darwin")


def test_a_passing_child_gives_its_time_and_case_seconds_and_writes_no_record(tmp_path):
    report = tmp_path / "child.xml"
    result, message, output = run(
        tmp_path,
        """
        def test_one():
            pass

        def test_two():
            pass
        """,
        f"--junitxml={report}",
    )
    assert message is None and not output.exists()
    completed, elapsed = result
    assert completed.returncode == 0 and 0 < elapsed < SELF_ENDING
    seconds = fixture.case_seconds(report)
    assert sorted(seconds) == ["test_child::test_one", "test_child::test_two"]
    assert all(isinstance(value, float) and value >= 0 for value in seconds.values())


def test_a_torn_last_line_is_used_and_said_and_texts_are_capped(tmp_path):
    case_log = tmp_path / "cases.jsonl"
    whole = {"id": "t::a", "when": "call", "outcome": "failed", "seconds": 1.5, "text": "x" * 20000}
    case_log.write_text(json.dumps(whole) + "\n" + '{"id": "t::b", "when": "ca')
    cases, state = fixture.read_case_log(case_log)
    assert state == {
        "kept": True,
        "read": True,
        "torn_last_line": True,
        "unreadable_lines": 1,
        "lost_lines": 0,
    }
    assert [case["id"] for case in cases] == ["t::a"]
    record, _ = fixture.failure_record(
        name="probe child",
        ended="exited non-zero",
        timeout=SELF_ENDING,
        elapsed=1.0,
        exit_code=1,
        stdout="\udcff" * 10,
        stderr="",
        case_log=case_log,
        earlier=None,
    )
    text = record["child_failure"]["failed_cases"][0]["text"]
    assert len(text) <= fixture.CASE_TEXT_CAP and "characters left out" in text
    assert len(fixture.written(record)) <= fixture.RECORD_CAP
    json.dumps(record, ensure_ascii=False).encode("utf-8")


def test_a_discovery_failure_keeps_tails_and_the_probe_childs_time(tmp_path):
    command = [sys.executable, "-c", "import sys; print('DISCOVERY-SENTINEL'); sys.exit(3)"]
    output = tmp_path / "witness.json"
    with pytest.raises(pytest.fail.Exception):
        fixture.run_child(
            command,
            cwd=tmp_path,
            env=dict(os.environ),
            timeout=SELF_ENDING,
            name="companion discovery child",
            output=output,
            earlier={"probe child": {"elapsed_seconds": 12.5}},
        )
    failure = json.loads(output.read_text())["child_failure"]
    assert failure["case_log"] == {"kept": False} and failure["cases"] == []
    assert failure["exit_code"] == 3 and "DISCOVERY-SENTINEL" in failure["stdout_tail"]
    assert failure["earlier_children"] == {"probe child": {"elapsed_seconds": 12.5}}


def finish(command, directory, env):
    return subprocess.run(
        command,
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        timeout=SELF_ENDING,
        check=False,
    )


def outcomes(output):
    """Each case's id and outcome, as a verbose child printed them."""
    return [line.split()[:2] for line in output.splitlines() if "::" in line.split(" ", 1)[0]]


def test_a_case_log_that_cannot_be_opened_leaves_the_childs_exit_and_outcomes_alone(tmp_path):
    command, directory, env, _ = child(
        tmp_path,
        """
        def test_fails():
            assert False

        def test_passes():
            pass
        """,
    )
    env[fixture.CASE_LOG_VARIABLE] = str(tmp_path / "no-such-directory" / "cases.jsonl")
    refused = finish(command, directory, env)
    del env[fixture.CASE_LOG_VARIABLE]
    without = finish(command, directory, env)
    assert refused.returncode == without.returncode == 1
    assert outcomes(refused.stdout) == outcomes(without.stdout)
    assert [outcome for _, outcome in outcomes(without.stdout)] == ["FAILED", "PASSED"]


def test_a_refused_append_is_counted_on_the_next_line_written(tmp_path, monkeypatch):
    hook = _load("host_case_log_hook", "research/evaluation/host/conftest.py")
    case_log = tmp_path / "cases.jsonl"

    def report(name):
        return SimpleNamespace(
            nodeid=f"t::{name}", when="call", outcome="passed", duration=0.5, passed=True
        )

    monkeypatch.setenv(fixture.CASE_LOG_VARIABLE, str(tmp_path / "no-such-directory" / "x"))
    hook.pytest_runtest_logreport(report("refused"))
    monkeypatch.setenv(fixture.CASE_LOG_VARIABLE, str(case_log))
    hook.pytest_runtest_logreport(report("written"))
    hook.pytest_runtest_logreport(report("after"))
    cases, state = fixture.read_case_log(case_log)
    assert [case["id"] for case in cases] == ["t::written", "t::after"]
    assert state["lost_lines"] == 1


def test_the_hook_does_nothing_and_prints_nothing_without_its_variable(tmp_path):
    command, directory, env, case_log = child(
        tmp_path,
        """
        def test_fails():
            assert False
        """,
    )
    with_hook = finish(command, directory, env)
    del env[fixture.CASE_LOG_VARIABLE]
    case_log.unlink()
    without = finish(command, directory, env)
    assert not case_log.exists()
    strip = [line for line in with_hook.stdout.splitlines() if " in " not in line]
    assert strip == [line for line in without.stdout.splitlines() if " in " not in line]
