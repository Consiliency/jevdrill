import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from jevdrill.evaluation import evaluate_host_artifact, validate_splits

# The one pytest child runs both bridge and baseline probes. This is an aggregate
# test-process watchdog, separate from each logical operation's five-second limit.
HOST_PROBES_WATCHDOG_SECONDS = 420
# The companion discovery child's watchdog. It stops a hung child; it is not a bound, a budget or
# a product limit. Sized from the six receipts of `learn.yml` runs 46539469079 and 46554301160 so
# that, if both children slow by the same factor, the probe child reaches its watchdog first: on
# each receipt, this child's seconds times HOST_PROBES_WATCHDOG_SECONDS over the probe child's
# seconds is at most 205.3 (macOS, run 46554301160: 107.04 s beside 219.00 s). That is taken up
# to a whole minute. It was 120, with no recorded sizing (Consiliency/jevdrill#177).
DISCOVERY_CHILD_WATCHDOG_SECONDS = 240
# The one marker deselected from the other repository's tests (HOST plan, R4 and J6).
DESELECTION = ("-m", "not dotfiles_integration")
# The only parent variables a child sees: what an interpreter needs to start on Linux, macOS
# and Windows. Everything else the children read is set below by name; nothing else passes,
# so no credential, proxy or behaviour switch reaches the other repository's code.
INHERITED_VARIABLES = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "SystemRoot",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
)


def child_environment(home, **values):
    """A child's whole environment: the allowlist, an empty home, and the named values."""
    env = {name: os.environ[name] for name in INHERITED_VARIABLES if name in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), NO_PROXY="127.0.0.1,localhost")
    env["no_proxy"] = env["NO_PROXY"]
    env.update(values)
    return env


def last_test_id(text):
    """The last pytest node id a verbose child printed, or None if it printed none."""
    ids = [line.split(" ", 1)[0] for line in text.splitlines() if "::" in line.split(" ", 1)[0]]
    return ids[-1] if ids else None


# The probe child's reporting hook (research/evaluation/host/conftest.py) appends a line per
# finished test phase to the file this names. Set for the probe child only.
CASE_LOG_VARIABLE = "JEVDRILL_HOST_CASE_LOG"
# A stopped or failed child's record keeps each failed case's text and each output tail, head
# and tail, within CASE_TEXT_CAP. While the record's text (indented JSON, counted in characters
# before the platform's newline translation: on Windows the file has one byte more per line) is
# longer than RECORD_CAP, that cap is halved and the record rebuilt; halving stops once the cap is
# below 256 characters, and the record is then written as it is, so one with very many failed
# cases can still exceed RECORD_CAP. The log message's addition is kept within MESSAGE_CAP.
CASE_TEXT_CAP = 8_000
RECORD_CAP = 400_000
MESSAGE_CAP = 2_000
# A phase's seconds are added only if they are a number from 0 to a day. Anything else (NaN, an
# infinity, a string) is not a duration: it is counted and not added. This bounds no run.
MOST_PHASE_SECONDS = 86_400


def escaped(text):
    """The text, with anything that is not valid UTF-8 (a lone surrogate) kept as escapes."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def capped(text, cap):
    """The text whole if it fits; otherwise its head and tail around a count of what was left out.

    Text that is not valid UTF-8 (a lone surrogate) is kept as escapes.
    """
    text = escaped(text)
    if len(text) <= cap:
        return text
    keep = max(cap - 64, 0)
    head = keep // 2
    left_out = len(text) - keep
    return (
        text[:head]
        + f"\n[... {left_out} characters left out ...]\n"
        + text[len(text) - keep + head :]
    )


def read_case_log(path):
    """Each case the reporting hook wrote, in order, and the state of its file.

    A case's seconds are the sum of its phases'; it failed if its call failed, and is an error if
    its setup or teardown failed. It reads as passed only with all three of its phase lines. With
    no failure and a phase line missing, the last case in the file with no teardown line is
    unfinished, and any other is incomplete: a line of its own was lost, and its outcome and
    seconds are those of the lines that were written. A last line with no newline is a torn write:
    it is used if it reads, and said either way. Lines the hook could not write are summed from
    the `lost_before` of the lines after them. Seconds that are not a duration are counted and
    not added. A file that cannot be read is said (`read` false) and is not read again.
    """
    if path is None:
        return [], {"kept": False}
    try:
        lines = Path(path).read_bytes().decode("utf-8", errors="replace").split("\n")
    except OSError:
        return [], {"kept": True, "read": False}
    state = {
        "kept": True,
        "read": True,
        "torn_last_line": lines[-1] != "",
        "unreadable_lines": 0,
        "lost_lines": 0,
        "invalid_seconds": 0,
    }
    cases = {}
    last = None
    for line in filter(None, lines):
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            state["unreadable_lines"] += 1
            continue
        if type(row.get("lost_before")) is int:
            state["lost_lines"] += row["lost_before"]
        last = row["id"]
        case = cases.setdefault(
            row["id"],
            {
                "id": row["id"],
                "outcome": "passed",
                "seconds": 0.0,
                "finished": False,
                "text": [],
                "phases": [],
            },
        )
        seconds = row.get("seconds")
        if type(seconds) in (int, float) and 0 <= seconds <= MOST_PHASE_SECONDS:
            case["seconds"] += seconds
        else:
            state["invalid_seconds"] += 1
        when, outcome = row.get("when"), row.get("outcome")
        case["phases"].append(when)
        if outcome == "failed":
            case["outcome"] = "failed" if when == "call" or case["outcome"] == "failed" else "error"
        elif outcome == "skipped" and case["outcome"] == "passed":
            case["outcome"] = "skipped"
        if outcome == "failed" and isinstance(row.get("text"), str):
            case["text"].append(f"[{when}]\n{row['text']}")
        case["finished"] = case["finished"] or when == "teardown"
    for case in cases.values():
        phases = case.pop("phases")
        if case["outcome"] != "passed":
            continue
        # Only the last case in the file can have been in flight: its seconds are its finished
        # phases' only. Any other case with a phase line missing lost a line of its own.
        if not case["finished"] and case["id"] == last:
            case["outcome"] = "unfinished"
        elif not all(phase in phases for phase in ("setup", "call", "teardown")):
            case["outcome"] = "incomplete"
    return list(cases.values()), state


def first_error_line(text):
    """pytest's first `E` line in a failure text, or its last line if it has none."""
    lines = [line for line in text.splitlines() if line.strip()]
    for line in lines:
        if line.startswith("E "):
            return line[1:].strip()
    return lines[-1].strip() if lines else ""


def written(record):
    """The record as the fixture writes it."""
    return json.dumps(record, sort_keys=True, indent=2) + "\n"


def failure_record(*, name, ended, timeout, elapsed, exit_code, stdout, stderr, case_log, earlier):
    """What the fixture writes where its witness would be when a child is stopped or fails.

    It has no `records`, `assertions` or `companion_discovery`, so it reduces as a missing witness.
    """
    cases, log_state = read_case_log(case_log)
    failed = [case for case in cases if case["outcome"] in ("failed", "error")]
    # Only a stopped child has a case in flight, and a case whose teardown line was written is
    # not it: the child was stopped after its last case, or between two.
    printed = last_test_id(stdout) if exit_code is None else None
    in_flight = (
        None if any(case["id"] == printed and case["finished"] for case in cases) else printed
    )
    cap = CASE_TEXT_CAP
    while True:
        record = {
            "child_failure": {
                "child": name,
                "ended": ended,
                "watchdog_seconds": timeout,
                "elapsed_seconds": elapsed,
                "exit_code": exit_code,
                "last_test_id": printed,
                "case_in_flight": in_flight,
                "case_log": log_state,
                "cases": [
                    {key: case[key] for key in ("id", "outcome", "seconds", "finished")}
                    for case in cases
                ],
                "failed_cases": [
                    {
                        "id": case["id"],
                        "outcome": case["outcome"],
                        "seconds": case["seconds"],
                        "text": capped("\n".join(case["text"]), cap),
                    }
                    for case in failed
                ],
                "stdout_tail": capped(stdout[-CASE_TEXT_CAP:], cap),
                "stderr_tail": capped(stderr[-CASE_TEXT_CAP:], cap),
                "earlier_children": earlier or {},
                "text_cap": cap,
            }
        }
        if len(written(record)) <= RECORD_CAP or cap < 256:
            return record, failed
        cap //= 2


def run_child(command, *, cwd, env, timeout, name, case_log=None, output=None, earlier=None):
    """Run one pytest child and return it with its elapsed seconds.

    On watchdog expiry or a non-zero exit, write a failure record to `output` (when named) and
    fail with what the child had printed, its elapsed seconds and each failed case's first line.
    The child runs verbose and unbuffered, so the last test id it printed is the case in flight
    when the watchdog expires. There is no retry and no longer deadline.

    Output that the parent's encoding does not decode is kept as escapes. A child that exits zero
    with such output fails here, with a record, where it failed before with a decoding error.
    """
    started = time.monotonic()
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        elapsed = time.monotonic() - started
        stdout, stderr = (
            part.decode(errors="replace") if isinstance(part, bytes) else (part or "")
            for part in (expired.stdout, expired.stderr)
        )
        in_flight = last_test_id(stdout) or "none printed (collection or setup)"
        message = (
            f"{name} exceeded its {timeout} s watchdog; last test id: {in_flight}\n"
            + "stdout tail:\n"
            + "\n".join(stdout.splitlines()[-30:])
            + "\nstderr tail:\n"
            + "\n".join(stderr.splitlines()[-30:])
        )
        ended, exit_code = "stopped by its watchdog", None
    else:
        elapsed = time.monotonic() - started
        stdout, stderr = result.stdout, result.stderr
        decoded = escaped(stdout + stderr) == stdout + stderr
        if result.returncode == 0 and decoded:
            return result, elapsed
        message = stdout + stderr
        ended = "exited non-zero" if result.returncode else "exited zero with undecodable output"
        exit_code = result.returncode
    record, failed = failure_record(
        name=name,
        ended=ended,
        timeout=timeout,
        elapsed=elapsed,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        case_log=case_log,
        earlier=earlier,
    )
    addition = f"\n{name} elapsed: {elapsed:.1f} s" + "".join(
        f"\n{case['id']} {case['outcome']} ({case['seconds']:.1f} s): "
        + first_error_line("\n".join(case["text"]))
        for case in failed
    )
    if output:
        try:
            Path(output).write_text(written(record))
        except OSError as error:
            addition += f"\nfailure record not written: {type(error).__name__}"
    pytest.fail(escaped(message) + capped(addition, MESSAGE_CAP))


def case_seconds(*paths):
    """Each JUnit case's seconds, by the id the witness's assertions use (information only)."""
    return {
        case.get("classname") + "::" + case.get("name"): float(case.get("time") or 0)
        for path in paths
        for case in ET.parse(path).getroot().iter("testcase")
    }


@pytest.fixture(scope="session")
def host_conformance(tmp_path_factory):
    root = Path(__file__).parents[2]
    configured = os.environ.get("JEVDRILL_AGENT_HARNESS_ROOT")
    assert configured, "Explicit HOST companion checkout is required"
    companion = Path(configured) / "phase-loop-runtime"
    configured_python = os.environ.get("JEVDRILL_AGENT_HARNESS_PYTHON")
    assert configured_python, "Explicit HOST companion interpreter is required"
    python = Path(configured_python)
    assert python.is_file(), "Installed companion interpreter is required"
    specification = importlib.util.spec_from_file_location(
        "host_receipt_digest", root / "scripts/verify_host_phase.py"
    )
    verifier = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(verifier)
    companion_digest = verifier.source_digest(companion)
    tmp = tmp_path_factory.mktemp("host-conformance")
    artifacts = tmp / "artifacts"
    artifacts.mkdir()
    cli = Path(sys.executable).parent / ("jevdrill.exe" if os.name == "nt" else "jevdrill")
    assert cli.is_file()
    home = tmp / "home"
    home.mkdir()
    env = child_environment(
        home,
        JEVDRILL_TEST_CLI=str(cli),
        JEVDRILL_TEST_PYTHON=sys.executable,
        JEVDRILL_TEST_ARTIFACTS=str(artifacts),
        PYTHONPATH=os.pathsep.join([str(companion / "src"), str(companion / "tests")]),
        PYTHONUNBUFFERED="1",
    )
    output = os.environ.get("JEVDRILL_EVALUATION_OUTPUT")
    case_log = tmp / "probe-cases.jsonl"
    case_log.write_text("")
    report = tmp / "probes.xml"
    result, probe_seconds = run_child(
        [
            str(python),
            "-m",
            "pytest",
            "-v",
            "--override-ini=addopts=",
            *DESELECTION,
            "--rootdir=" + str(root),
            str(root / "research/evaluation/host/test_bridge_probe.py"),
            str(root / "research/evaluation/host/test_baseline_probe.py"),
            f"--junitxml={report}",
            f"--basetemp={tmp / 'child'}",
        ],
        cwd=root,
        env={**env, CASE_LOG_VARIABLE: str(case_log)},
        timeout=HOST_PROBES_WATCHDOG_SECONDS,
        name="probe child",
        case_log=case_log,
        output=output,
    )
    discovery_report = tmp / "discovery.xml"
    discovery, discovery_seconds = run_child(
        [
            str(python),
            "-m",
            "pytest",
            "-v",
            "--override-ini=addopts=",
            *DESELECTION,
            "tests/test_jevdrill_discovery.py",
            f"--junitxml={discovery_report}",
            f"--basetemp={tmp / 'discovery-child'}",
        ],
        cwd=companion,
        env=env,
        timeout=DISCOVERY_CHILD_WATCHDOG_SECONDS,
        name="companion discovery child",
        output=output,
        earlier={"probe child": {"elapsed_seconds": probe_seconds}},
    )
    discovery_assertions = verifier.assertions_from(discovery_report, companion)
    discovery_receipt = {
        "origin": "installed_companion_conformance_subprocess",
        "command": discovery.args,
        "command_sha256": verifier.digest_value(discovery.args),
        "output_sha256": hashlib.sha256((discovery.stdout + discovery.stderr).encode()).hexdigest(),
        "input_digest": companion_digest,
        "source_stable": verifier.source_digest(companion) == companion_digest,
        "exit_code": discovery.returncode,
        "assertions": discovery_assertions,
        "assertions_sha256": verifier.digest_value(discovery_assertions),
    }
    assertions = []
    cases = [
        case
        for path in (report, discovery_report)
        for case in ET.parse(path).getroot().iter("testcase")
    ]
    for case in cases:
        outcome = (
            "failed"
            if case.find("failure") is not None or case.find("error") is not None
            else ("skipped" if case.find("skipped") is not None else "passed")
        )
        assertions.append(
            {"id": case.get("classname") + "::" + case.get("name"), "outcome": outcome}
        )
    assert assertions and all(row["outcome"] == "passed" for row in assertions)
    records = [json.loads(path.read_text()) for path in sorted(artifacts.glob("*.json"))]
    assert records
    protocol = json.loads((root / "research/evaluation/host/protocol.json").read_text())
    cases = protocol["cases"]
    groups = {case["id"]: case["ancestry"] for case in cases}
    validate_splits(
        {
            split: [case["id"] for case in cases if case["split"] == split]
            for split in ("development", "validation")
        },
        groups,
        set(groups),
    )
    assert protocol["holdouts_opened"] is False and protocol["promotion_eligible"] is False
    for record in records:
        if "artifact" not in record:
            continue
        case = cases[record["case_index"]]
        checks = evaluate_host_artifact(case["family"], case["expected"], record.pop("artifact"))
        if record.get("control") in ("privacy_leak", "swapped_split"):
            checks["privacy"] = record["privacy_passed"]
            checks["split_provenance"] = record["declared_split"] == case["split"]
            assert not all(checks.values())
        elif "damaged" in record:
            assert all(checks.values()) is not record["damaged"]
        else:
            assert all(checks.values())
        record.update(
            objective_checks=checks,
            dataset_revision=protocol["revision"],
            rubric_revision=protocol["rubric_revision"],
            task_family=case["family"],
            ancestry=case["ancestry"],
            split=case["split"],
            model_judgment=None,
            host_preference=None,
        )
    witness = {
        "assertions": assertions,
        "records": records,
        "companion_discovery": discovery_receipt,
        "claim_scope": "synthetic_conformance_only",
        "probes_watchdog_seconds": HOST_PROBES_WATCHDOG_SECONDS,
        # As information, not bounds: the children's elapsed seconds and each case's from JUnit.
        "probe_child_seconds": probe_seconds,
        "discovery_child_seconds": discovery_seconds,
        "case_seconds": case_seconds(report, discovery_report),
        "performance_claims": "insufficient_evidence",
        "holdouts_opened": False,
        "promotion_eligible": False,
        "evaluator_sha256": hashlib.sha256(
            (root / "src/jevdrill/evaluation.py").read_bytes()
        ).hexdigest(),
        "command_sha256": hashlib.sha256(
            json.dumps([result.args, discovery.args]).encode()
        ).hexdigest(),
        "output_sha256": hashlib.sha256(
            (result.stdout + result.stderr + discovery.stdout + discovery.stderr).encode()
        ).hexdigest(),
        "source_sha256": hashlib.sha256(
            (root / "research/evaluation/host/test_bridge_probe.py").read_bytes()
        ).hexdigest(),
    }
    if output:
        Path(output).write_text(json.dumps(witness, sort_keys=True, indent=2) + "\n")
    return witness
