"""Measurement only, Consiliency/jevdrill#224: time the first command on a new store.

Run as `uv run python scripts/measure_first_open.py --out FILE`. It records the machine, then:
A, the ROUTE `cold_cli` command 40 times on new stores under RUNNER_TEMP; B, the same 20 times
under the default temporary directory; C, the same work in one process per sample with a
60-second deadline and a time for every stage and every opening of the store; D, the command's
own entry point in process with its own 5,000 ms deadline, the class and stage of any error,
then the command again on that store; E, the command on a store that already exists; F, the
installed wheel as `tests/contracts/test_package.py` uses it, three times. With `--stages-first`,
one C sample (C0) runs before A.

It changes no product file and no setting. Stages are timed by wrapping the product's functions
from outside, at run time, in the measuring child process only. It exits 0 whatever the samples
show; it fails only when the measuring itself fails.
"""

import time

_T0 = time.perf_counter()
_M0 = time.monotonic()
_W0 = time.time_ns()

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/contracts/fixtures/route-application.json"
SAMPLES = {"A": 40, "B": 20, "C": 40, "D": 40, "E": 20, "E2": 10, "F": 3}
# Where each series must end, as a share of the budget, so that a slow machine still measures
# every series. Time a series leaves unused passes to the next.
SHARES = {"A": 0.20, "B": 0.30, "C": 0.48, "D": 0.66, "E": 0.78, "F": 1.0}
KEEP_STATEMENT_S = 0.0005


# ---------------------------------------------------------------- the measuring child process


class _Probe:
    """Stage and store-opening timings, filled by the wrappers below."""

    def __init__(self) -> None:
        self.stages: list[dict] = []
        self.opens: list[dict] = []
        self.errors: list[dict] = []
        self.raises: list[dict] = []
        self.raises_dropped = 0
        self.stack: list[str] = []
        self.open_stack: list[dict] = []

    def stage(self) -> str:
        return self.stack[-1] if self.stack else "outside"


def _instrument(probe: _Probe) -> None:
    import sqlite3
    from contextlib import contextmanager
    from functools import wraps

    from jevdrill import application, storage

    perf = time.perf_counter

    class TimedConnection(sqlite3.Connection):
        def _time(self, kind: str, call, *args):
            record = getattr(self, "probe_record", None)
            started = perf()
            try:
                return call(*args)
            except BaseException as error:
                if record is not None:
                    record.setdefault("error", _error(error, probe, extra={"during": kind}))
                raise
            finally:
                spent = perf() - started
                if record is not None:
                    phase = record["phase"]
                    if kind == "execute":
                        record["statements_n"] += 1
                        record[phase + "_statements_s"] += spent
                        if phase != "body" or spent >= KEEP_STATEMENT_S:
                            record["statements"].append(
                                {"phase": phase, "sql": str(args[0])[:80], "s": spent}
                            )
                    else:
                        record[kind + "_s"] = record.get(kind + "_s", 0.0) + spent

        def execute(self, *args):
            return self._time("execute", super().execute, *args)

        def commit(self):
            return self._time("commit", super().commit)

        def rollback(self):
            return self._time("rollback", super().rollback)

        def close(self):
            return self._time("close", super().close)

    class SqliteShim:
        """`jevdrill.storage.sqlite3` during the sample: `connect` is timed, all else is sqlite3."""

        def __getattr__(self, name):
            return getattr(sqlite3, name)

        @staticmethod
        def connect(*args, **kwargs):
            record = probe.open_stack[-1] if probe.open_stack else _open_record(probe, None)
            started = perf()
            connection = sqlite3.connect(*args, factory=TimedConnection, **kwargs)
            record["connect_s"] = perf() - started
            connection.probe_record = record
            return connection

    storage.sqlite3 = SqliteShim()
    original_connect = storage.SQLiteStorage._connect

    @contextmanager
    def timed_connect(self, write: bool = False):
        record = _open_record(probe, write)
        probe.open_stack.append(record)
        started = perf()
        manager = original_connect(self, write)
        try:
            connection = manager.__enter__()
        except BaseException as error:
            record["enter_s"] = perf() - started
            record.setdefault("error", _error(error, probe, extra={"during": "enter"}))
            probe.open_stack.pop()
            raise
        record["enter_s"] = perf() - started
        record["phase"] = "body"
        body_started = perf()
        try:
            yield connection
        except BaseException as error:  # noqa: BLE001 - re-raised below
            exit_started = perf()
            record["body_s"] = exit_started - body_started
            record["phase"] = "exit"
            try:
                if not manager.__exit__(type(error), error, error.__traceback__):
                    raise
            finally:
                record["exit_s"] = perf() - exit_started
                probe.open_stack.pop()
        else:
            exit_started = perf()
            record["body_s"] = exit_started - body_started
            record["phase"] = "exit"
            try:
                manager.__exit__(None, None, None)
            except BaseException as error:
                record.setdefault("error", _error(error, probe, extra={"during": "exit"}))
                raise
            finally:
                record["exit_s"] = perf() - exit_started
                probe.open_stack.pop()

    storage.SQLiteStorage._connect = timed_connect

    def timed(name: str, function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            entry = {"name": name, "depth": len(probe.stack), "start_s": perf() - _T0}
            probe.stages.append(entry)
            probe.stack.append(name)
            started = perf()
            try:
                return function(*args, **kwargs)
            except BaseException as error:
                if not probe.errors or probe.errors[-1]["identity"] != id(error):
                    probe.errors.append({**_error(error, probe), "identity": id(error)})
                entry["error"] = _class(error)
                raise
            finally:
                entry["duration_s"] = perf() - started
                probe.stack.pop()

        return wrapper

    for name in (
        "__init__",
        "_initialize",
        "_initialize_discovery",
        "_initialize_learning",
        "_initialize_experiments",
        "recover_artifacts",
    ):
        setattr(
            storage.SQLiteStorage,
            name,
            timed("SQLiteStorage." + name, getattr(storage.SQLiteStorage, name)),
        )
    application.Application.route = timed("Application.route", application.Application.route)
    application.open_application = timed("open_application", application.open_application)


def _open_record(probe: _Probe, write: bool | None) -> dict:
    record = {
        "stage": probe.stage(),
        "write": write,
        "phase": "setup",
        "statements_n": 0,
        "setup_statements_s": 0.0,
        "body_statements_s": 0.0,
        "exit_statements_s": 0.0,
        "statements": [],
        "start_s": time.perf_counter() - _T0,
    }
    probe.opens.append(record)
    return record


def _class(error: BaseException) -> str:
    kind = type(error)
    return f"{kind.__module__}.{kind.__qualname__}"


def _error(error: BaseException, probe: _Probe, extra: dict | None = None) -> dict:
    return {
        "class": _class(error),
        "message": str(error)[:200],
        "stage": probe.stage(),
        "at_s": time.perf_counter() - _T0,
        **(extra or {}),
    }


def _watch_raises(probe: _Probe, package: str) -> None:
    """Every exception raised in a frame of the product package, in order (sys.monitoring)."""
    monitoring = sys.monitoring
    tool = monitoring.PROFILER_ID
    monitoring.use_tool_id(tool, "measure-first-open")

    def on_raise(code, offset, error):
        if code.co_filename.startswith(package):
            line = next(
                (row[2] for row in code.co_lines() if row[0] <= offset < row[1]),
                code.co_firstlineno,
            )
            probe.raises.append(
                {
                    "class": _class(error),
                    "message": str(error)[:200],
                    "where": f"{Path(code.co_filename).name}:{line} {code.co_qualname}",
                    "identity": id(error),
                    "at_s": time.perf_counter() - _T0,
                }
            )
            # The first 60 and the last 60 are kept: the raise that ends a sample is the last.
            if len(probe.raises) > 120:
                del probe.raises[60]
                probe.raises_dropped += 1

    monitoring.register_callback(tool, monitoring.events.RAISE, on_raise)
    monitoring.set_events(tool, monitoring.events.RAISE)


def _sample(mode: str, store: Path, out: Path) -> int:
    """One sample in this new process: C (mode `stages`) or D (mode `deadline`)."""
    perf = time.perf_counter
    result: dict = {"mode": mode, "child_wall_start_ns": _W0, "script_start_s": perf() - _T0}
    probe = _Probe()
    payload_bytes = b""
    if mode == "stages":
        payload_bytes = sys.stdin.buffer.read()
    started = perf()
    from jevdrill import cli

    result["import_cli_s"] = perf() - started
    started = perf()
    import jevdrill.application
    import jevdrill.contracts

    result["import_application_s"] = perf() - started
    _instrument(probe)
    from jevdrill.application import open_application

    try:
        if mode == "stages":
            payload = json.loads(payload_bytes)
            deadline = time.monotonic() + 60
            whole = perf()
            app = open_application(store, deadline)
            response = app.route(payload, deadline)
            result["status"] = response.get("status")
            result["open_and_route_s"] = perf() - whole
        else:
            import contextlib
            import io

            try:
                _watch_raises(probe, str(Path(jevdrill.application.__file__).parent))
            except ValueError as error:
                result["raises_unavailable"] = str(error)
            captured = io.StringIO()
            whole = perf()
            with contextlib.redirect_stdout(captured):
                code = cli.main(["--storage", str(store), "route"])
            result["main_s"] = perf() - whole
            result["exit_code"] = code
            result["deadline_from_cli_start_s"] = 5.0
            result["since_cli_start_s"] = time.monotonic() - cli._STARTED
            result["cli_start_after_script_start_s"] = cli._STARTED - _M0
            text = captured.getvalue()
            result["output"] = text[:2000]
            try:
                result["status"] = json.loads(text).get("status")
            except ValueError:
                result["status"] = "unavailable"
    except BaseException as error:  # noqa: BLE001 - the sample records what the product raised
        result["error"] = _error(error, probe)
        result["status"] = "raised"
    result["whole_s"] = perf() - _T0
    stage_names = {"open_application": "in_open_application", "Application.route": "in_route"}
    result["opens_count"] = {"total": len(probe.opens)}
    for stage_entry in probe.stages:
        key = stage_names.get(stage_entry["name"])
        if key:
            end = stage_entry["start_s"] + stage_entry.get("duration_s", 0.0)
            result["opens_count"][key] = sum(
                1 for row in probe.opens if stage_entry["start_s"] <= row["start_s"] <= end
            )
    result["stages"] = probe.stages
    result["opens"] = probe.opens
    result["errors"] = probe.errors
    result["raises"] = probe.raises
    result["raises_dropped"] = probe.raises_dropped
    _write(out, result)
    return 0


# ------------------------------------------------------------------------- the orchestrator


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".partial")
    temporary.write_text(json.dumps(value, indent=1, default=str), encoding="utf-8")
    os.replace(temporary, path)


def _now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _summary(values: list[float]) -> dict:
    import statistics

    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "least": min(values),
        "mean": statistics.fmean(values),
        "median": statistics.median(values),
        "most": max(values),
    }


def _drive(path: str) -> dict:
    drive, _ = os.path.splitdrive(os.path.realpath(path))
    facts: dict = {"path": path, "realpath": os.path.realpath(path), "drive": drive or None}
    try:
        facts["st_dev"] = os.stat(path).st_dev
        import shutil

        usage = shutil.disk_usage(path)
        facts["free_gib"] = round(usage.free / 2**30, 2)
        facts["total_gib"] = round(usage.total / 2**30, 2)
    except OSError as error:
        facts["error"] = _class(error)
    if sys.platform == "win32" and drive:
        import ctypes

        name = ctypes.create_unicode_buffer(64)
        if ctypes.windll.kernel32.GetVolumeInformationW(
            drive + "\\", None, 0, None, None, None, name, 64
        ):
            facts["filesystem"] = name.value
    return facts


def _run(command: list[str], **kwargs) -> dict:
    import subprocess

    started = time.perf_counter()
    try:
        done = subprocess.run(command, capture_output=True, check=False, **kwargs)
        return {
            "s": time.perf_counter() - started,
            "exit_code": done.returncode,
            "stdout": done.stdout,
            "stderr": done.stderr,
        }
    except subprocess.TimeoutExpired as error:
        return {
            "s": time.perf_counter() - started,
            "exit_code": "timeout",
            "stdout": error.stdout or b"",
            "stderr": error.stderr or b"",
        }


def _text(value: bytes | str, limit: int = 2000) -> str:
    text = value.decode(errors="replace") if isinstance(value, bytes) else value
    return text[-limit:]


def _pyc_count(directory: Path) -> int:
    count = 0
    for _, _, files in os.walk(directory):
        count += sum(1 for name in files if name.endswith(".pyc"))
    return count


def _machine() -> dict:
    import platform
    import sqlite3
    import tempfile

    facts: dict = {
        "collected_utc": _now(),
        "platform": platform.platform(),
        "uname": platform.uname()._asdict(),
        "runner": {
            key: os.environ.get(key)
            for key in (
                "ImageOS",
                "ImageVersion",
                "RUNNER_OS",
                "RUNNER_ARCH",
                "RUNNER_NAME",
                "RUNNER_ENVIRONMENT",
                "GITHUB_RUN_ID",
                "GITHUB_RUN_ATTEMPT",
                "GITHUB_JOB",
                "GITHUB_SHA",
            )
        },
        "cpu_count": os.cpu_count(),
        "process_cpu_count": os.process_cpu_count(),
        "python": {
            "version": sys.version,
            "executable": sys.executable,
            "prefix": sys.prefix,
            "base_prefix": sys.base_prefix,
            "dont_write_bytecode": sys.flags.dont_write_bytecode,
            "pycache_prefix": sys.pycache_prefix,
        },
        "sqlite_version": sqlite3.sqlite_version,
        "runner_temp": _drive(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()),
        "runner_temp_set": "RUNNER_TEMP" in os.environ,
        "default_temp": _drive(tempfile.gettempdir()),
        "uptime_s": _uptime(),
    }
    connection = sqlite3.connect(":memory:")
    facts["sqlite_compile_options"] = [
        row[0] for row in connection.execute("PRAGMA compile_options").fetchall()
    ]
    connection.close()
    # Only the package's own directory: walking the environment here would warm what A's first
    # row reads. The environment is counted after A.
    facts["bytecode_before"] = {"src_jevdrill_pyc": _pyc_count(ROOT / "src/jevdrill")}
    return facts


def _uptime() -> float | None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
            return ctypes.windll.kernel32.GetTickCount64() / 1000
        if sys.platform == "darwin":
            import re
            import subprocess

            boot = subprocess.run(
                ["sysctl", "-n", "kern.boottime"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout
            match = re.search(r"sec = (\d+)", boot)
            return time.time() - int(match.group(1)) if match else None
        return float(Path("/proc/uptime").read_text().split()[0])
    except Exception:  # noqa: BLE001 - a missing fact is recorded as null
        return None


def _antivirus() -> dict:
    """Windows only, read only: Defender's state and exclusions. No setting is changed."""
    if sys.platform != "win32":
        return {"applicable": False}
    commands = {
        "status": "Get-MpComputerStatus | Select-Object AMRunningMode,AMServiceEnabled,"
        "AntivirusEnabled,RealTimeProtectionEnabled,OnAccessProtectionEnabled,"
        "IoavProtectionEnabled,BehaviorMonitorEnabled,IsTamperProtected,AMProductVersion,"
        "AntivirusSignatureVersion,QuickScanStartTime,QuickScanEndTime,FullScanStartTime,"
        "FullScanEndTime | ConvertTo-Json -Compress",
        "preference": "Get-MpPreference | Select-Object DisableRealtimeMonitoring,"
        "ExclusionPath,ExclusionProcess,ExclusionExtension,ScanAvgCPULoadFactor "
        "| ConvertTo-Json -Compress",
    }
    facts: dict = {"applicable": True}
    for name, script in commands.items():
        done = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=90)
        facts[name] = {
            "exit_code": done["exit_code"],
            "s": done["s"],
            "stderr": _text(done["stderr"], 1000),
        }
        try:
            facts[name]["value"] = json.loads(done["stdout"] or b"null")
        except ValueError:
            facts[name]["raw"] = _text(done["stdout"])
    return facts


def _store_files(directory: Path) -> dict:
    return {
        path.name: path.stat().st_size
        for path in sorted(directory.glob("*.sqlite3*"))
        if path.is_file()
    }


class Orchestrator:
    def __init__(self, out: Path, budget: float, label: str) -> None:
        import tempfile

        self.out = out
        self.budget = budget
        self.started = time.perf_counter()
        self.runner_temp = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
        self.default_temp = Path(tempfile.gettempdir())
        self.payload = json.loads(FIXTURE.read_text(encoding="utf-8"))[0]["payload"]
        # The cold check's own bytes: verify_route_phase.py serialises the fixture this way.
        self.payload_bytes = json.dumps(self.payload).encode()
        self.result: dict = {
            "schema": "jevdrill-224-measurement-1",
            "label": label,
            "budget_s": budget,
            "samples_planned": SAMPLES,
            "started_utc": _now(),
            "series": {},
        }

    def left(self, series: str) -> float:
        boundary = self.started + self.budget * SHARES[series]
        return boundary - time.perf_counter()

    def save(self) -> None:
        self.result["elapsed_s"] = time.perf_counter() - self.started
        _write(self.out, self.result)

    def cold_command(self, store: Path) -> list[str]:
        return [sys.executable, "-m", "jevdrill.cli", "--storage", str(store), "route"]

    def cold(self, base: Path, store_dir: Path | None = None, payload: bytes | None = None) -> dict:
        """The ROUTE cold_cli check: the same argv, cwd, input and clock."""
        import tempfile

        directory = store_dir or Path(tempfile.mkdtemp(prefix="jevdrill-route-", dir=base))
        store = directory / "cold.sqlite3"
        row: dict = {"started_utc": _now(), "store_dir": str(directory)}
        done = _run(
            self.cold_command(store),
            cwd=directory,
            input=self.payload_bytes if payload is None else payload,
            timeout=120,
        )
        row["duration_seconds"] = done["s"]
        row["exit_code"] = done["exit_code"]
        try:
            row["response_status"] = json.loads(done["stdout"]).get("status")
        except ValueError:
            row["response_status"] = "unavailable"
        row["stdout"] = _text(done["stdout"], 500)
        row["stderr"] = _text(done["stderr"])
        row["store_files"] = _store_files(directory)
        return row

    def series_cold(self, name: str, base: Path, count: int, note: str) -> None:
        rows: list[dict] = []
        record = {"note": note, "base": str(base), "rows": rows}
        self.result["series"][name] = record
        for index in range(count):
            if index and self.left(name) <= 0:
                record["not_run_budget"] = count - index
                break
            row = {"index": index, **self.cold(base)}
            if name == "A" and index == 0:
                row["first_of_job"] = "C0" not in self.result["series"]
            rows.append(row)
        record["summary_s"] = _summary([row["duration_seconds"] for row in rows])
        record["not_ready"] = sum(1 for row in rows if row["response_status"] != "ready")
        self.save()

    def child(self, mode: str, directory: Path) -> dict:
        out = directory / "sample.json"
        wall_before = time.time_ns()
        done = _run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "sample",
                "--mode",
                mode,
                "--storage",
                str(directory / "cold.sqlite3"),
                "--out",
                str(out),
            ],
            cwd=directory,
            input=self.payload_bytes,
            timeout=120,
        )
        row: dict = {
            "started_utc": _now(),
            "store_dir": str(directory),
            "process_wall_s": done["s"],
            "exit_code": done["exit_code"],
            "stderr": _text(done["stderr"]),
        }
        try:
            child = json.loads(out.read_text(encoding="utf-8"))
            row["interpreter_start_s"] = (child["child_wall_start_ns"] - wall_before) / 1e9
            row["child"] = child
        except (OSError, ValueError) as error:
            row["child_missing"] = _class(error)
        return row

    def stages_first(self) -> None:
        """One stages sample before series A: the job's first import of the product."""
        import tempfile

        directory = Path(tempfile.mkdtemp(prefix="jevdrill-route-", dir=self.runner_temp))
        row = {"index": 0, "first_of_job": True, **self.child("stages", directory)}
        self.result["series"]["C0"] = {
            "note": "one stages sample before series A, 60 s deadline",
            "base": str(self.runner_temp),
            "rows": [row],
        }
        self.save()

    def series_child(self, name: str, mode: str, count: int, note: str) -> None:
        import shutil
        import sqlite3
        import tempfile

        rows: list[dict] = []
        record = {"note": note, "base": str(self.runner_temp), "rows": rows}
        self.result["series"][name] = record
        for index in range(count):
            if index and self.left(name) <= 0:
                record["not_run_budget"] = count - index
                break
            directory = Path(tempfile.mkdtemp(prefix="jevdrill-route-", dir=self.runner_temp))
            row = {"index": index, **self.child(mode, directory)}
            status = row.get("child", {}).get("status")
            if mode == "deadline" and status != "ready":
                # Before anything else touches the store: a copy of what the failure left,
                # inspected read-only, then the cold command again on the store itself.
                copy = directory / "left"
                copy.mkdir()
                left: dict = {"files": _store_files(directory)}
                for path in directory.glob("cold.sqlite3*"):
                    shutil.copy2(path, copy / path.name)
                try:
                    uri = (copy / "cold.sqlite3").resolve().as_uri() + "?mode=ro"
                    connection = sqlite3.connect(uri, uri=True)
                    left["user_version"] = connection.execute("PRAGMA user_version").fetchone()[0]
                    left["journal_mode"] = connection.execute("PRAGMA journal_mode").fetchone()[0]
                    left["tables"] = connection.execute(
                        "SELECT count(*) FROM sqlite_master WHERE type='table'"
                    ).fetchone()[0]
                    left["integrity"] = connection.execute("PRAGMA integrity_check").fetchone()[0]
                    connection.close()
                except sqlite3.Error as error:
                    left["error"] = f"{_class(error)}: {error}"
                row["store_left"] = left
                row["command_again"] = self.cold(self.runner_temp, store_dir=directory)
            rows.append(row)
        key = "open_and_route_s" if mode == "stages" else "main_s"
        record["summary_s"] = _summary(
            [row["child"][key] for row in rows if key in row.get("child", {})]
        )
        record["summary_whole_s"] = _summary(
            [row["child"]["whole_s"] for row in rows if "child" in row]
        )
        record["summary_process_wall_s"] = _summary([row["process_wall_s"] for row in rows])
        record["not_ready"] = sum(
            1 for row in rows if row.get("child", {}).get("status") != "ready"
        )
        self.save()

    def series_existing(self) -> None:
        import tempfile
        import uuid

        directory = Path(tempfile.mkdtemp(prefix="jevdrill-route-", dir=self.runner_temp))
        record: dict = {
            "note": "the cold command on one store already made; each sample a new process",
            "base": str(self.runner_temp),
            "creation": self.cold(self.runner_temp, store_dir=directory),
            "rows": [],
            "added_new_request_rows": [],
        }
        self.result["series"]["E"] = record
        for index in range(SAMPLES["E"]):
            if index and self.left("E") <= 0:
                record["not_run_budget"] = SAMPLES["E"] - index
                break
            record["rows"].append({"index": index, **self.cold(self.runner_temp, directory)})
        # Added by the author: the same request repeats its idempotency key, so the rows above
        # may answer from the stored decision. These carry a new key and request id each.
        for index in range(SAMPLES["E2"]):
            if self.left("E") <= 0:
                record["added_not_run_budget"] = SAMPLES["E2"] - index
                break
            payload = json.loads(self.payload_bytes)
            payload["request"]["envelope"]["idempotency_key"] = str(uuid.uuid4())
            payload["request"]["envelope"]["request_id"] = str(uuid.uuid4())
            row = self.cold(self.runner_temp, directory, json.dumps(payload).encode())
            record["added_new_request_rows"].append({"index": index, **row})
        for key in ("rows", "added_new_request_rows"):
            record["summary_" + key] = _summary([row["duration_seconds"] for row in record[key]])
        self.save()

    def series_wheel(self) -> None:
        import importlib.util
        import shutil
        import tempfile

        uv = shutil.which("uv")
        spec = importlib.util.find_spec("jsonschema")
        rows: list[dict] = []
        record = {
            "note": "test_installed_wheel_cli_outside_checkout's steps, without its 5 s limit",
            "base": str(self.default_temp),
            "uv": uv,
            "rows": rows,
        }
        self.result["series"]["F"] = record
        if uv is None or spec is None or spec.origin is None:
            record["error"] = "uv or jsonschema not found"
            self.save()
            return
        library = str(Path(spec.origin).resolve().parent.parent)
        for index in range(SAMPLES["F"]):
            if index and self.left("F") <= 0:
                record["not_run_budget"] = SAMPLES["F"] - index
                break
            base = Path(tempfile.mkdtemp(prefix="jevdrill-wheel-", dir=self.default_temp))
            row: dict = {"index": index, "started_utc": _now(), "dir": str(base)}
            rows.append(row)
            dist, environment = base / "dist", base / "environment"
            python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            steps = [
                ("build", [uv, "build", "--out-dir", str(dist)], {"cwd": ROOT}),
                ("venv", [uv, "venv", "--python", sys.executable, str(environment)], {}),
            ]
            for name, command, extra in steps:
                done = _run(command, timeout=300, **extra)
                row[name] = {"s": done["s"], "exit_code": done["exit_code"]}
                if done["exit_code"] != 0:
                    row[name]["stderr"] = _text(done["stderr"])
                    break
            else:
                wheels = sorted(dist.glob("*.whl"))
                if not wheels:
                    row["install"] = {"error": "no wheel built"}
                    continue
                done = _run(
                    [uv, "pip", "install", "--python", str(python), "--no-deps", str(wheels[0])],
                    timeout=300,
                )
                row["install"] = {"s": done["s"], "exit_code": done["exit_code"]}
                env = dict(os.environ, PYTHONPATH=library)
                done = _run(
                    [str(python), "-c", "import jevdrill; print(jevdrill.__file__)"],
                    cwd=base,
                    env=env,
                    timeout=120,
                )
                row["import_jevdrill"] = {
                    "s": done["s"],
                    "exit_code": done["exit_code"],
                    "located": _text(done["stdout"], 500).strip(),
                }
                cli = environment / ("Scripts/jevdrill.exe" if os.name == "nt" else "bin/jevdrill")
                argv = [str(python), "-m", "jevdrill.cli"] if os.name == "nt" else [str(cli)]
                timed_env = dict(env, PYTHONPROFILEIMPORTTIME="1")
                for name, store in (("first_route", "route.db"), ("second_route", "second.db")):
                    done = _run(
                        [*argv, "--storage", str(base / store), "route"],
                        cwd=base,
                        env=timed_env,
                        input=self.payload_bytes,
                        timeout=60,
                    )
                    row[name] = {"s": done["s"], "exit_code": done["exit_code"]}
                    try:
                        row[name]["status"] = json.loads(done["stdout"]).get("status")
                    except ValueError:
                        row[name]["status"] = "unavailable"
                    row[name]["over_test_limit_5s"] = done["s"] >= 5
                    row[name].update(_import_times(done["stderr"]))
            self.save()
        self.save()


def _import_times(stderr: bytes) -> dict:
    """Parse `-X importtime` lines: self and cumulative microseconds per module."""
    rows, other = [], []
    for line in stderr.decode(errors="replace").splitlines():
        if line.startswith("import time:") and "|" in line:
            parts = line[len("import time:") :].split("|")
            if len(parts) == 3 and parts[0].strip().isdigit():
                name = parts[2].rstrip()[1:]
                rows.append(
                    {
                        "self_us": int(parts[0]),
                        "cumulative_us": int(parts[1]),
                        "depth": (len(name) - len(name.lstrip())) // 2,
                        "module": name.strip(),
                    }
                )
        else:
            other.append(line)
    top = [row for row in rows if row["depth"] == 0]
    return {
        "import_top_level_cumulative_s": sum(row["cumulative_us"] for row in top) / 1e6,
        "import_self_total_s": sum(row["self_us"] for row in rows) / 1e6,
        "import_modules": len(rows),
        "import_slowest": sorted(rows, key=lambda row: -row["cumulative_us"])[:40],
        "import_lines": rows,
        "stderr_other": "\n".join(other)[-2000:],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command")
    sample = commands.add_parser("sample")
    sample.add_argument("--mode", choices=("stages", "deadline"), required=True)
    sample.add_argument("--storage", type=Path, required=True)
    sample.add_argument("--out", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--label", default="local")
    parser.add_argument("--budget-seconds", type=float, default=600)
    parser.add_argument("--stages-first", action="store_true")
    args = parser.parse_args()
    if args.command == "sample":
        return _sample(args.mode, args.storage, args.out)
    if args.out is None:
        parser.error("--out is required")
    run = Orchestrator(args.out, args.budget_seconds, args.label)
    # Before the first command no product module has been imported in this job by this script,
    # so A's first row meets the same first import that ROUTE's cold_cli meets.
    run.result["machine"] = _machine()
    run.save()
    # With --stages-first the job's first import is met by C0, not by A's first row.
    if args.stages_first:
        run.stages_first()
    run.series_cold("A", run.runner_temp, SAMPLES["A"], "the ROUTE cold_cli command as it is")
    run.result["machine"]["bytecode_after_first_series"] = {
        "src_jevdrill_pyc": _pyc_count(ROOT / "src/jevdrill"),
        "environment_pyc": _pyc_count(Path(sys.prefix)),
    }
    run.result["machine"]["antivirus"] = _antivirus()
    run.save()
    run.series_cold("B", run.default_temp, SAMPLES["B"], "the same on the default temp dir")
    run.series_child("C", "stages", SAMPLES["C"], "stages in process, 60 s deadline")
    run.series_child("D", "deadline", SAMPLES["D"], "cli.main in process, its own deadline")
    run.series_existing()
    run.series_wheel()
    run.result["finished_utc"] = _now()
    run.save()
    print(json.dumps({"out": str(args.out), "elapsed_s": run.result["elapsed_s"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
