"""Setup that calls `route` or `discover` does not depend on the machine's speed
(Consiliency/jevdrill#197): on a clock that passes the product's deadline at once, each shared
helper still returns."""

import copy
from itertools import count
from pathlib import Path
from uuid import uuid4

import pytest

from jevdrill.application import Application
from jevdrill.storage import SQLiteStorage
from tests.analysis import test_observations as observations
from tests.application import test_learning_limits as learning
from tests.clock import MODULES
from tests.experiments import test_evidence_proposal_limits as proposal_limits
from tests.experiments import test_evidence_proposals as proposals
from tests.storage import test_dry_run_evidence as dry_run

SOURCE = Path(__file__).resolve().parents[2] / "src/jevdrill"


def linked(app, tmp_path, discovery_inputs):
    observations.case(tmp_path, discovery_inputs)


def limits(app, tmp_path, discovery_inputs):
    discovery, route, _ = learning.inputs()
    app.discovery_judgments = learning.Observer()
    found = learning.linkage(learning.discover(app, discovery, str(uuid4())))
    learning.route_task(app, copy.deepcopy(route), str(uuid4()), str(uuid4()), found)


SETUPS = {
    "a linked observation": linked,
    "an unlinked observation": lambda app, path, _: observations.case(path),
    "the learning limits": limits,
    "a proposal's route": lambda app, *_: proposals.route(app, str(uuid4())),
    "a route elsewhere": lambda app, *_: proposal_limits.route_elsewhere(
        app, str(uuid4()), str(uuid4())
    ),
    "a dry run": lambda app, *_: dry_run.route(app, "dry_run"),
}


@pytest.mark.parametrize("setup", SETUPS)
def test_a_setup_helper_returns_on_a_machine_too_slow_for_the_deadline(
    tmp_path, monkeypatch, discovery_inputs, setup
):
    app = Application(SQLiteStorage(tmp_path / "setup.db"))
    readings = count(1_000_000, 10)
    for module in MODULES:
        monkeypatch.setattr(module + ".monotonic", lambda: float(next(readings)))
    SETUPS[setup](app, tmp_path, discovery_inputs)
    assert app.storage.deadline is None


def test_the_test_clock_reaches_every_module_that_routes_or_discovers():
    readers = {
        "jevdrill." + ".".join(path.relative_to(SOURCE).with_suffix("").parts)
        for path in SOURCE.rglob("*.py")
        if "from time import monotonic" in path.read_text(encoding="utf-8")
    }
    # The rest read it for a deadline of their own: a command, a file, a runner or a process.
    others = {
        "jevdrill.cli",
        "jevdrill.integrations.account_file",
        "jevdrill.integrations.development",
        "jevdrill.integrations.experiments",
        "jevdrill.integrations.runner_process",
    }
    assert readers - others == set(MODULES)
