"""The replay stand-in, `tests/cli/experiment_stand_in.py`, run as a process.

The stand-in is started with this interpreter and one request on standard input. Its exit code,
standard output and standard error are read. Where a case says "as the installed command", the
`jevdrill` script installed beside this interpreter is given the same input, and the two are
compared. The installed command's store is a file under the test's own directory. The stand-in
has none.

Every start, of either program, is under the look of `test_experiment_host_contract.py`: one
interpreter ran and no watched event was written. What that look cannot see is listed there.

Every key, task and store is synthetic. No runner, container or provider is used.
"""

import ast
import copy
import json
import sys
from pathlib import Path

import pytest

from jevdrill.storage import SQLiteStorage
from tests.cli.test_experiment_host_contract import INSTALLED, INVALID, Command
from tests.experiments.test_execution import seed_task

ROOT = Path(__file__).resolve().parents[2]
STAND_IN = ROOT / "tests/cli/experiment_stand_in.py"
ROWS = json.loads((ROOT / "tests/contracts/fixtures/experiment.json").read_text(encoding="utf-8"))
PAYLOAD = {row["id"]: row["payload"] for row in ROWS}
# A request row, then the result row written as its answer, in the order they are sent.
PAIRS = (
    ("experiment-proposal-valid", "experiment-result-recorded"),
    ("experiment-inspect-valid", "experiment-result-listed"),
    ("experiment-cancel-valid", "experiment-result-canceled"),
)
REQUESTS = {"ExperimentRequest": "experiment", "ExperimentExecutionRequest": "experiment-execution"}
# Every request row of the two commands that the contract refuses, with its command.
REFUSED = {
    row["id"]: REQUESTS[row["contract"]]
    for row in ROWS
    if row["contract"] in REQUESTS and not row["accepted"]
}
INVALID_LINE = json.dumps(INVALID) + "\n"
NO_STORED_ANSWER = (64, "", "experiment stand-in: no stored answer\n")
NOT_ONE_OBJECT = {
    "not JSON": "{",
    "nothing": "",
    "a list": "[]",
    "a key twice": '{"action": "inspect", "action": "inspect"}',
    "one byte too many": "{}" + " " * 999_999,
}


@pytest.fixture
def command(tmp_path):
    return Command(tmp_path)


def stand_in(command, arguments, text):
    """One start of the stand-in: its exit code, standard output and standard error."""
    result, events = command.start([sys.executable, "-P", str(STAND_IN), *arguments], text)
    assert events == ["watching"]
    return result.returncode, result.stdout, result.stderr


def replay(command, name, payload, *options):
    """One request to the stand-in, with a store path it is to leave alone."""
    unused = command.directory / "unused.sqlite3"
    arguments = ["--storage", str(unused), *options, name]
    outcome = stand_in(command, arguments, json.dumps(payload))
    assert not unused.exists()
    return outcome


def answered(outcome):
    """The one body of an exit 0 with nothing on standard error."""
    code, output, error = outcome
    assert (code, error) == (0, ""), outcome
    assert len(output.splitlines()) == 1, output
    return json.loads(output)


def installed(command, name, text):
    """The installed command given `text` as it is, where `text` need not be JSON."""
    arguments = [str(INSTALLED), "--storage", str(command.storage), name]
    result, events = command.start(arguments, text)
    assert events == ["watching"]
    return result.returncode, result.stdout, result.stderr


def seed(command):
    """The installed command's store with the proposal row's task in it and no proposal."""
    first = PAYLOAD["experiment-proposal-valid"]
    store = SQLiteStorage(command.storage)
    seed_task(store, first["scope"], first["proposal"]["experiment"]["task_id"])


def test_each_pair_is_what_the_installed_command_answers_in_that_order(command):
    by_id = {row["id"]: row for row in ROWS}
    seed(command)
    for asked, written in PAIRS:
        assert by_id[asked]["accepted"] and by_id[asked]["contract"] == "ExperimentRequest"
        assert by_id[written]["accepted"] and by_id[written]["contract"] == "ExperimentResult"
        real = command.run("experiment", PAYLOAD[asked])
        assert real == PAYLOAD[written]
        assert answered(replay(command, "experiment", PAYLOAD[asked])) == real


def test_the_stand_in_answers_the_same_whatever_was_sent_before(command):
    # The pairs backwards, each twice: the keys in another order, then a budget that is not read.
    for asked, written in reversed(PAIRS):
        turned = dict(reversed(PAYLOAD[asked].items()))
        assert list(turned) != list(PAYLOAD[asked])
        assert answered(replay(command, "experiment", turned)) == PAYLOAD[written]
        late = replay(command, "experiment", PAYLOAD[asked], "--remaining-budget-ms", "0")
        assert answered(late) == PAYLOAD[written]
    # The installed command on a store that holds nothing gives none of the three answers.
    empty = {"schema_version": "1", "experiments": [], "execution_authorized": False}
    inspect, cancel, proposal = (PAYLOAD[name] for name in (PAIRS[1][0], PAIRS[2][0], PAIRS[0][0]))
    assert command.run("experiment", inspect) == empty | {"status": "listed"}
    assert command.run("experiment", cancel) == empty | {"status": "not_found"}
    assert command.run("experiment", proposal, code=2) == INVALID


@pytest.mark.parametrize("row", sorted(REFUSED))
def test_a_refused_request_row_exits_2_as_the_installed_command_does(command, row):
    seed(command)
    assert command.run(REFUSED[row], PAYLOAD[row], code=2) == INVALID
    assert replay(command, REFUSED[row], PAYLOAD[row]) == (2, INVALID_LINE, "")


@pytest.mark.parametrize("what", sorted(NOT_ONE_OBJECT))
def test_input_that_is_not_one_object_exits_2_as_the_installed_command_does(command, what):
    text = NOT_ONE_OBJECT[what]
    assert installed(command, "experiment", text) == (2, INVALID_LINE, "")
    assert stand_in(command, ["experiment"], text) == (2, INVALID_LINE, "")


def changed(row, **changes):
    return PAYLOAD[row] | changes


def as_float(payload):
    """The proposal row with one whole number written as `2.0` where the row has `2`."""
    request = copy.deepcopy(payload)
    rank = request["proposal"]["uncertainty_rank"]
    assert type(rank) is int
    request["proposal"]["uncertainty_rank"] = float(rank)
    assert request == payload
    return request


NO_ROW = {
    "the execution request row": (
        "experiment-execution",
        PAYLOAD["lifecycle-ExperimentExecutionRequest"],
    ),
    "a proposal sent to the other command": (
        "experiment-execution",
        PAYLOAD["experiment-proposal-valid"],
    ),
    "a cancel under another key": (
        "experiment",
        changed("experiment-cancel-valid", idempotency_key="other"),
    ),
    "an inspect that names an experiment": (
        "experiment",
        changed(
            "experiment-inspect-valid",
            comparison_experiment_id=PAYLOAD["experiment-cancel-valid"]["comparison_experiment_id"],
        ),
    ),
    "a whole number written as a float": (
        "experiment",
        as_float(PAYLOAD["experiment-proposal-valid"]),
    ),
}


@pytest.mark.parametrize("what", sorted(NO_ROW))
def test_a_request_with_no_row_gets_the_stand_ins_own_exit(command, what):
    name, payload = NO_ROW[what]
    assert replay(command, name, payload) == NO_STORED_ANSWER


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["route"],
        ["experiment", "--storage", "unused.sqlite3"],
        ["--request-file", "unused.json", "experiment"],
    ],
    ids=["no command", "another command", "an option after the command", "another option"],
)
def test_arguments_of_another_form_get_the_stand_ins_own_exit(command, arguments):
    text = json.dumps(PAYLOAD["experiment-inspect-valid"])
    assert stand_in(command, arguments, text) == NO_STORED_ANSWER
    assert sorted(path.name for path in command.directory.iterdir()) == ["events", "home", "watch"]


def test_the_stand_in_imports_three_modules_of_the_standard_library():
    nodes = list(ast.walk(ast.parse(STAND_IN.read_text(encoding="utf-8"))))
    imported = {
        alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names
    }
    imported |= {node.module for node in nodes if isinstance(node, ast.ImportFrom)}
    assert imported == {"json", "sys", "pathlib"}
    names = {node.id for node in nodes if isinstance(node, ast.Name)}
    assert not names & {"__import__", "eval", "exec", "compile", "open"}
