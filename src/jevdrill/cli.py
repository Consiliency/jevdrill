"""Portable bounded JSON transport. The timer precedes heavyweight imports."""

from time import monotonic

_STARTED = monotonic()

import argparse
import json
import os
import queue
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Never

MAX_INPUT_BYTES = 1_000_000
MAX_OUTPUT_BYTES = 1_000_000

# What the credential check of `context.py` says when it refuses a text; it never holds the text.
CREDENTIAL_REFUSAL = "credential-like material"
# What `integrations/jev.py` says of a wrong JEVDRILL_JEV_ADDRESS; it never holds the value.
JEV_ADDRESS_REFUSAL = "JEVDRILL_JEV_ADDRESS must be one of default and us"
# The refusals answered as a conflict, exit 3: a key or an identity that the store already holds
# with other content. Any other refusal is invalid input, exit 2, whatever words it uses.
CONFLICTS = frozenset(
    {
        "idempotency conflict",
        "discovery idempotency conflict",
        "experiment idempotency conflict",
        "immutable decision identity conflict",
        "immutable discovery observation conflict",
        "immutable experiment identity conflict",
        "import context conflict",
        "import decision conflict",
        "import discovery conflict",
        "import event conflict",
        "learning context conflict",
    }
)


class JsonParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError("invalid command arguments")


def _default_storage() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "jevdrill" / "route.sqlite3"


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _bounded(descriptor: int) -> bytes:
    """Read to the end, or to one byte over the limit."""
    chunks: list[bytes] = []
    length = 0
    while length <= MAX_INPUT_BYTES:
        chunk = os.read(descriptor, min(65536, MAX_INPUT_BYTES + 1 - length))
        if not chunk:
            break
        length += len(chunk)
        chunks.append(chunk)
    return b"".join(chunks)


def _input(deadline: float, path: Path | None = None) -> dict[str, Any]:
    """The request on standard input, or in the file `path`, which may also be slow to open."""
    if path is None and sys.stdin is None:
        raise OSError("no standard input")
    result: queue.Queue[bytes | Exception] = queue.Queue()

    def read() -> None:
        try:
            if path is None:
                descriptor = sys.stdin.fileno()
                if sys.platform == "win32":
                    import msvcrt

                    # In text mode, line ends would be translated and Ctrl-Z would end the input.
                    msvcrt.setmode(descriptor, os.O_BINARY)
                result.put(_bounded(descriptor))
            else:
                with path.open("rb", buffering=0) as stream:
                    result.put(_bounded(stream.fileno()))
        except (OSError, ValueError) as error:
            result.put(error)

    threading.Thread(target=read, daemon=True).start()
    try:
        raw = result.get(timeout=max(0, deadline - monotonic()))
    except queue.Empty as error:
        raise TimeoutError("input deadline expired") from error
    if isinstance(raw, Exception):
        raise raw
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("input too large")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(value, dict):
        raise TypeError("JSON object required")
    return value


def _write_line(text: str) -> bool:
    """Write one line of ASCII to standard output with no buffer, and tell whether all of it went.

    Nothing is left for interpreter exit to flush, so a failed write leaves the exit code alone.
    """
    try:
        line = memoryview((text + os.linesep).encode("ascii"))
        output = sys.stdout.fileno()
        while line:
            line = line[os.write(output, line) :]
        return True
    except BaseException:  # noqa: BLE001 - A part of the line may be out: nothing may follow it.
        return False


def main(argv: list[str] | None = None) -> int:
    comparison = parsed = False

    def answer(text: str) -> bool:
        if comparison:
            return _write_line(text)
        try:
            print(text)
        except OSError, ValueError:
            # Raised from here, it would show the failure being answered, whose text may hold a path.
            return False
        return True

    def explain(line: str) -> None:
        """One unbuffered write to file descriptor 2, so a write that fails leaves nothing for
        interpreter exit to flush and the exit code stays. When Python has no standard error,
        nothing is written: descriptor 2 may then be another file."""
        if sys.stderr is not None:
            try:
                os.write(2, f"jevdrill: {line}\n".encode("ascii"))
            except OSError:
                pass

    def failure(error: BaseException) -> int:
        elapsed_ms = int((monotonic() - _STARTED) * 1000)
        body = {
            "schema_version": "1",
            "status": "storage_failure",
            "code": "infrastructure_failure",
        }
        if not answer(json.dumps(body)):
            return 4
        # Standard error gets the class and the time only: no path, key or message text. A class
        # name that is not a plain ASCII identifier is not copied.
        name = type(error).__name__
        if not (name.isascii() and name.isidentifier()):
            name = "OSError" if isinstance(error, OSError) else "Error"
        explain(f"{name} after {elapsed_ms} ms")
        return 4

    try:
        parser = JsonParser(prog="jevdrill")
        parser.add_argument("--storage", type=Path, default=_default_storage())
        parser.add_argument("--remaining-budget-ms", type=int, default=5000)
        parser.add_argument("--request-file", type=Path)
        commands = parser.add_subparsers(dest="command", required=True)
        commands.add_parser("route")
        commands.add_parser("discover")
        commands.add_parser("report")
        commands.add_parser("notices")
        commands.add_parser("analyze")
        commands.add_parser("maintenance")
        commands.add_parser("recovery")
        commands.add_parser("experiment")
        commands.add_parser("experiment-execution")
        commands.add_parser("experiment-run")
        commands.add_parser("policy")
        commands.add_parser("policy-lifecycle")
        inspect = commands.add_parser("inspect")
        inspect.add_argument("--decision-id", required=True)
        inspect.add_argument("--scope", required=True)
        inspect.add_argument("--replay", action="store_true")
        delete = commands.add_parser("delete")
        delete.add_argument("--task-id", required=True)
        delete.add_argument("--scope", required=True)
        inspect_discovery = commands.add_parser("inspect-discovery")
        inspect_discovery.add_argument("--discovery-id", required=True)
        inspect_discovery.add_argument("--scope", required=True)
        inspect_discovery.add_argument("--replay", action="store_true")
        delete_discovery = commands.add_parser("delete-discovery")
        delete_discovery.add_argument("--work-objective-id", required=True)
        delete_discovery.add_argument("--scope", required=True)
        args = argparse.Namespace()
        try:
            parser.parse_args(argv, args)
        finally:
            # The parser sets the command when it reads the name, before it reads what follows. So
            # a call refused after the name is answered by the command that it names.
            comparison = getattr(args, "command", None) == "experiment-run"
        parsed = True
        if args.remaining_budget_ms <= 0:
            raise ValueError("invalid deadline")
        deadline = _STARTED + min(5000, args.remaining_budget_ms) / 1000
        if args.request_file is not None:
            if args.command != "maintenance":
                raise ValueError("request file requires maintenance")
            payload: dict[str, Any] | None = _input(deadline, args.request_file)
        else:
            payload = (
                _input(deadline)
                if args.command
                in {
                    "route",
                    "report",
                    "discover",
                    "notices",
                    "analyze",
                    "maintenance",
                    "recovery",
                    "experiment",
                    "experiment-execution",
                    "experiment-run",
                    "policy",
                    "policy-lifecycle",
                }
                else None
            )
        from .application import open_application, run_comparison
        from .contracts import ContractError

        if monotonic() >= deadline:
            raise TimeoutError("startup deadline expired")
        if args.command == "experiment-run":
            assert payload is not None
            response = run_comparison(args.storage, deadline, payload)
        else:
            app = open_application(args.storage, deadline)
            try:
                if args.command == "route":
                    assert payload is not None
                    response = app.route(payload, deadline)
                elif args.command == "discover":
                    assert payload is not None
                    response = app.discover(payload, deadline)
                elif args.command == "report":
                    assert payload is not None
                    response = app.report(payload)
                elif args.command == "notices":
                    assert payload is not None
                    response = app.notices(payload)
                elif args.command == "analyze":
                    assert payload is not None
                    response = app.analyze(payload)
                elif args.command == "maintenance":
                    assert payload is not None
                    response = app.maintain(payload)
                elif args.command == "recovery":
                    assert payload is not None
                    response = app.recover(payload)
                elif args.command == "experiment":
                    assert payload is not None
                    response = app.experiment(payload)
                elif args.command == "experiment-execution":
                    assert payload is not None
                    response = app.execute_experiment(payload)
                elif args.command == "policy":
                    assert payload is not None
                    response = app.policy(payload)
                elif args.command == "policy-lifecycle":
                    assert payload is not None
                    response = app.manage_policy(payload)
                else:
                    scope = json.loads(args.scope, object_pairs_hook=_object)
                    if not isinstance(scope, dict):
                        raise ValueError("invalid scope")
                    if args.command == "inspect-discovery":
                        result = app.inspect_discovery(scope, args.discovery_id, args.replay)
                        response = (
                            {"schema_version": "1", "status": "not_found"}
                            if result is None
                            else result
                        )
                    elif args.command == "delete-discovery":
                        response = app.delete_discovery(scope, args.work_objective_id)
                    elif args.command == "inspect":
                        replay = app.replay(scope, args.decision_id)
                        response = (
                            {"schema_version": "1", "status": "not_found"}
                            if replay is None
                            else replay
                        )
                    else:
                        response = app.delete_task(scope, args.task_id)
            except ContractError as error:
                if str(error) in CONFLICTS:
                    body = {"schema_version": "1", "status": "conflict", "durable": False}
                    return 3 if answer(json.dumps(body)) else 4
                raise
        if monotonic() >= deadline:
            raise TimeoutError("commit deadline expired")
        output = json.dumps(response, separators=(",", ":"), allow_nan=False)
        if len(output.encode()) > MAX_OUTPUT_BYTES:
            raise OSError("response too large")
        if not answer(output):
            return 4
        return 3 if response.get("status") == "conflict" else 0
    except (ValueError, TypeError, UnicodeError, RecursionError) as error:
        body = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}
        if error.args == (CREDENTIAL_REFUSAL,):
            body["cause"] = "credential_like_text"
        if not answer(json.dumps(body)):
            return 4
        if error.args == (JEV_ADDRESS_REFUSAL,):
            explain(JEV_ADDRESS_REFUSAL)
        return 2
    except (OSError, sqlite3.Error) as error:
        return failure(error)
    except KeyboardInterrupt:
        answer(json.dumps({"schema_version": "1", "status": "canceled"}))
        return 4
    except BaseException as error:
        if not (comparison and parsed):
            raise
        return failure(error)


if __name__ == "__main__":
    raise SystemExit(main())
