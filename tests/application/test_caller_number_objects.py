import copy
from uuid import uuid4

import pytest

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.storage import SQLiteStorage
from tests.application.test_experiments import BUILD_TABLES, proposal, rows
from tests.experiments.test_execution import seed_task


class NeverAbove(int):
    def __gt__(self, other):
        return False


class SaysWhole(float):
    def is_integer(self):
        return True


@pytest.mark.parametrize(
    "field, value",
    [("benefit_rank", NeverAbove(4)), ("uncertainty_rank", SaysWhole(2.5))],
    ids=["benefit_rank_int", "uncertainty_rank_float"],
)
def test_a_propose_with_a_lying_rank_is_refused_at_the_contract_check_and_nothing_is_stored(
    tmp_path, field, value
):
    # Before #210 the int was stored under another error and broke every later listing;
    # the float was already refused, by the #206 check, with another text.
    app = Application(SQLiteStorage(tmp_path / "db"))
    request = proposal()
    seed_task(app.storage, request["scope"], request["proposal"]["experiment"]["task_id"])
    request["proposal"][field] = value
    with pytest.raises(ContractError, match=r"^ExperimentRequest: schema violation \(anyOf\)$"):
        app.experiment(request)
    for table in BUILD_TABLES:
        assert rows(app, table) == []
    inspect = copy.deepcopy(request)
    inspect.update(action="inspect", proposal=None, idempotency_key=str(uuid4()))
    assert app.experiment(inspect)["experiments"] == []
