import copy
import json
import re
from collections import OrderedDict
from enum import IntEnum
from pathlib import Path

import pytest

from jevdrill.contracts import ContractError, parse_contract

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def accepted(file, contract):
    rows = json.loads((FIXTURES / file).read_text(encoding="utf-8"))
    return copy.deepcopy(
        next(r["payload"] for r in rows if r["contract"] == contract and r["accepted"])
    )


def discovery_inputs():
    return accepted("discovery.json", "DiscoveryInputs")


def experiment_request():
    return accepted("experiment.json", "ExperimentRequest")


def exactly(text):
    return "^" + re.escape(text) + "$"


class SaysWhole(float):
    def is_integer(self):
        return True


class NeverAbove(int):
    def __gt__(self, other):
        return False


class SmallMagnitude(int):
    def __abs__(self):
        return 0


class EqualsAnything(str):
    def __eq__(self, other):
        return True

    __hash__ = str.__hash__


class ShortString(str):
    def __len__(self):
        return 1


class ShortList(list):
    def __len__(self):
        return 2


class OtherItems(dict):
    def __init__(self, held, written):
        super().__init__(held)
        self.written = written

    def items(self):
        return self.written.items()


def guidance(index):
    return {
        "admission": "explicitly_enabled",
        "authority": "fixture",
        "content_hash": "fixture",
        "resource_id": f"resource-{index}",
        "revision": "v1",
        "role": f"role-{index}",
        "task_id": "fixture",
        "token_count": None,
    }


def number_case(case):
    if case == "max_calls_written_as_a_fraction":
        payload = discovery_inputs()
        payload["limits"]["max_calls"] = SaysWhole(2.5)
        return "DiscoveryInputs", payload, "DiscoveryInputs: schema violation (type)"
    if case == "branch_width_above_its_maximum":
        payload = discovery_inputs()
        payload["limits"]["active_branch_width"] = NeverAbove(40)
        return "DiscoveryInputs", payload, "DiscoveryInputs: schema violation (maximum)"
    if case == "integer_beyond_the_exact_range":
        payload = discovery_inputs()
        payload["limits"]["max_calls"] = SmallMagnitude(2**60)
        return "DiscoveryInputs", payload, "integer exceeds portable exact range"
    payload = experiment_request()
    payload["proposal"]["benefit_rank"] = NeverAbove(4)
    return "ExperimentRequest", payload, "ExperimentRequest: schema violation (anyOf)"


@pytest.mark.parametrize(
    "case",
    [
        "max_calls_written_as_a_fraction",
        "branch_width_above_its_maximum",
        "integer_beyond_the_exact_range",
        "benefit_rank_above_its_maximum",
    ],
)
def test_a_number_object_that_answers_untruthfully_is_checked_as_the_number_it_is_written_as(
    case,
):
    contract, payload, message = number_case(case)
    with pytest.raises(ContractError, match=exactly(message)):
        parse_contract(contract, payload)


@pytest.mark.parametrize("case", ["const", "max_length"])
def test_a_string_object_that_answers_untruthfully_is_checked_as_the_text_it_is_written_as(case):
    payload = experiment_request()
    if case == "const":
        payload["schema_version"] = EqualsAnything("2")
    else:
        payload["idempotency_key"] = ShortString("k" * 201)
    with pytest.raises(ContractError, match=r"^ExperimentRequest: schema violation \("):
        parse_contract("ExperimentRequest", payload)


def test_a_list_object_that_answers_untruthfully_is_checked_as_the_list_it_is_written_as():
    payload = accepted("boundary.json", "ExecutionPlan")
    payload["guidance_action"] = "inject"
    payload["optional_guidance"] = ShortList(guidance(index) for index in range(3))
    with pytest.raises(ContractError, match=r"^ExecutionPlan: schema violation \("):
        parse_contract("ExecutionPlan", payload)


def test_a_dict_object_is_checked_as_the_object_it_is_written_as():
    payload = discovery_inputs()
    held = payload["limits"]
    payload["limits"] = OtherItems(held, {**held, "active_branch_width": 40})
    with pytest.raises(ContractError, match=r"^DiscoveryInputs: schema violation \("):
        parse_contract("DiscoveryInputs", payload)


class WritesAKeyTwice(dict):
    def __init__(self, held, key, extra):
        super().__init__(held)
        self.key = key
        self.extra = extra
        self.reads = 0

    def items(self):
        self.reads += 1
        if self.reads == 1:
            return super().items()
        return [(self.key, self.extra), *super().items()]


@pytest.mark.parametrize("extra", [chr(0xD800), 123], ids=["lone_surrogate", "integer"])
def test_a_dict_object_that_writes_a_key_twice_is_kept_as_the_plain_object_that_was_checked(
    extra,
):
    plain = parse_contract("ExperimentRequest", experiment_request())
    payload = experiment_request()
    payload["scope"] = WritesAKeyTwice(payload["scope"], "producer", extra)
    document = parse_contract("ExperimentRequest", payload)
    assert document.payload_json == json.dumps(
        document.payload(), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    assert document.payload_json.count('"producer"') == plain.payload_json.count('"producer"')
    assert document.payload() == plain.payload()
    document.model()


class Rank(IntEnum):
    THREE = 3


class PlainText(str):
    pass


def truthful(case, payload):
    if case == "int_enum":
        payload["proposal"]["benefit_rank"] = Rank.THREE
    elif case == "str_subclass":
        payload["proposal"]["task_group"] = PlainText(payload["proposal"]["task_group"])
    else:
        payload["scope"] = OrderedDict(payload["scope"])
    return payload


@pytest.mark.parametrize("case", ["int_enum", "str_subclass", "ordered_dict"])
def test_a_truthful_subclass_is_accepted_and_stored_as_the_plain_value(case):
    plain = experiment_request()
    assert plain["proposal"]["benefit_rank"] == 3
    document = parse_contract("ExperimentRequest", truthful(case, experiment_request()))
    assert document.payload_json == parse_contract("ExperimentRequest", plain).payload_json


def test_a_nonfinite_number_is_still_refused_by_name():
    payload = experiment_request()
    payload["proposal"]["benefit_rank"] = float("nan")
    with pytest.raises(ContractError, match=exactly("nonfinite numeric value")):
        parse_contract("ExperimentRequest", payload)
