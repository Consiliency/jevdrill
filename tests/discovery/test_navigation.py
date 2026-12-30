import copy
import hashlib
import json
import random
from pathlib import Path

import pytest

from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.discovery import (
    apply_answers,
    complete,
    initial_state,
    next_question,
    reference,
    replay_trace,
    select_resources,
)


def answer(question, judgments):
    return {
        "schema_version": "1",
        "function_revision": "ObserveDiscoveryOption-v1",
        "model_revision": "jev-latest",
        "question_digest": question["question_digest"],
        "judgments": judgments,
        "measurements": [],
    }


def traverse(inputs, category=True):
    state = initial_state(inputs, inputs["limits"])
    questions = []
    while (question := next_question(state)) is not None:
        questions.append(question)
        state = apply_answers(
            state,
            question,
            answer(
                question,
                {
                    row["option_id"]: (category(row) if callable(category) else category)
                    if row["level"] != "resource"
                    else True
                    for row in question["options"]
                    if row["feasible"] is True
                },
            ),
        )
    return state, questions


def test_successive_questions_false_categories_recover_and_permutations(grouped_discovery_inputs):
    discovery_inputs = grouped_discovery_inputs
    discovery_inputs["work_objective_text"] = "Find useful guidance"
    state, questions = traverse(discovery_inputs, category=False)
    assert complete(state)
    assert len(state["supported"]) == 9
    assert {row["level"] for row in questions} == {"domain", "specialty", "task_family", "resource"}
    shuffled = copy.deepcopy(discovery_inputs)
    shuffled["catalog"]["resources"].reverse()
    shuffled["descriptions"].reverse()
    assert traverse(shuffled, False) == (state, questions)


def test_swapping_answers_changes_fifo_service(grouped_discovery_inputs):
    discovery_inputs = grouped_discovery_inputs
    discovery_inputs["work_objective_text"] = "Find guidance"
    discovery_inputs["limits"]["active_branch_width"] = 1
    first, _ = traverse(discovery_inputs, lambda row: "alpha" in (row["label"] or ""))
    second, _ = traverse(discovery_inputs, lambda row: "beta" in (row["label"] or ""))
    assert first["visited"] != second["visited"]
    assert set(first["supported"]) == set(second["supported"])


def test_binding_unknown_duplicate_and_stale_answers(discovery_inputs):
    state = initial_state(discovery_inputs, discovery_inputs["limits"])
    question = next_question(state)
    with pytest.raises(ContractError, match="unoffered"):
        apply_answers(state, question, answer(question, {"spoof": True}))
    advanced = apply_answers(state, question, answer(question, {}))
    with pytest.raises(ContractError, match="stale"):
        apply_answers(advanced, question, answer(question, {}))
    assert advanced["unresolved"]
    assert not complete(advanced)


@pytest.mark.parametrize("field,value", [("max_rounds", 0), ("max_candidates", 0)])
def test_explicit_bounds(discovery_inputs, field, value):
    discovery_inputs["limits"][field] = value
    state, questions = traverse(discovery_inputs)
    assert not complete(state)
    assert not questions


def test_absent_description_is_unknown_not_negative(discovery_inputs):
    discovery_inputs["descriptions"] = []
    state, _ = traverse(discovery_inputs)
    assert not state["supported"] and not state["rejected"]
    assert not complete(state)


def test_exact_and_ambiguous_aliases_remain_suitability_questions(discovery_inputs):
    state = initial_state(discovery_inputs, discovery_inputs["limits"])
    assert next_question(state)["level"] == "resource"
    discovery_inputs["work_objective_text"] = "shared"
    question = next_question(initial_state(discovery_inputs, discovery_inputs["limits"]))
    assert question["level"] == "resource" and len(question["options"]) == 2


@pytest.mark.parametrize(
    "objective,named",
    [("alpha alias", {"alpha"}), ("extra-0@v1", {"extra-0"}), ("shared", {"alpha", "beta"})],
)
def test_an_exact_match_in_a_larger_catalog_is_asked_about_before_the_groups(
    grouped_discovery_inputs, objective, named
):
    grouped_discovery_inputs["work_objective_text"] = objective
    state, questions = traverse(grouped_discovery_inputs)
    assert {row["label"] for row in questions[0]["options"]} == named
    assert questions[0]["level"] == "resource" and questions[1]["level"] == "domain"
    assert complete(state) and len(state["supported"]) == 9


def test_bad_description_reference_rejected(discovery_inputs):
    discovery_inputs["descriptions"][0]["revision"] = "spoofed"
    with pytest.raises(ContractError):
        initial_state(discovery_inputs, discovery_inputs["limits"])


def test_false_domain_children_follow_already_queued_alternate_domains(grouped_discovery_inputs):
    discovery_inputs = grouped_discovery_inputs
    discovery_inputs["work_objective_text"] = "Find suitable guidance"
    discovery_inputs["limits"]["active_branch_width"] = 1
    state = initial_state(discovery_inputs, discovery_inputs["limits"])
    first = next_question(state)
    assert first["level"] == "domain"
    state = apply_answers(state, first, answer(first, {first["options"][0]["option_id"]: False}))
    second = next_question(state)
    assert second["level"] == "domain"
    assert second["options"][0]["option_id"] != first["options"][0]["option_id"]


def with_catalog(inputs, count, **changes):
    """The request over `count` resources, each in groups of its own; `changes` go to the first."""
    template = inputs["catalog"]["resources"][0]
    inputs["work_objective_text"] = "Find guidance"
    inputs["catalog"]["resources"], inputs["descriptions"] = [], []
    for number in range(count):
        row = copy.deepcopy(template)
        row.update(
            resource_id=f"r{number}",
            aliases=[],
            domain=f"domain {number}",
            specialty=f"specialty {number}",
            task_family=f"family {number}",
            instructions=f"Instructions {number}.",
        )
        row["content_hash"] = hashlib.sha256(row["instructions"].encode()).hexdigest()
        if number == 0:
            row.update(changes)
        inputs["catalog"]["resources"].append(row)
        inputs["descriptions"].append(
            reference(row) | {"description_revision": "v1", "description": f"About {number}."}
        )
    return inputs


def option_of(row):
    return "resource:" + canonical_digest(reference(row))


@pytest.mark.parametrize("count,width", [(1, 2), (2, 2), (4, 2), (8, 2), (8, 1), (8, 32)])
def test_a_small_catalog_is_asked_about_its_resources_only(discovery_inputs, count, width):
    with_catalog(discovery_inputs, count)["limits"]["active_branch_width"] = width
    state, questions = traverse(discovery_inputs)
    options = [row for question in questions for row in question["options"]]
    assert {row["level"] for row in options} == {"resource"}
    assert len(options) == len({row["option_id"] for row in options}) == count
    assert max(len(question["options"]) for question in questions) == min(count, width)
    assert complete(state) and len(state["supported"]) == count


def test_nine_resources_go_through_the_groups(discovery_inputs):
    state, questions = traverse(with_catalog(discovery_inputs, 9))
    assert complete(state)
    assert questions[0]["level"] == "domain"
    assert sum(len(question["options"]) for question in questions) == 4 * 9


@pytest.mark.parametrize("allowed,level", [(8, "resource"), (7, "domain")])
def test_a_candidate_limit_below_the_catalog_keeps_the_groups(discovery_inputs, allowed, level):
    with_catalog(discovery_inputs, 8)["limits"]["max_candidates"] = allowed
    question = next_question(initial_state(discovery_inputs, discovery_inputs["limits"]))
    assert question["level"] == level


@pytest.mark.parametrize("reason", ["unadmitted", "required", "undescribed", "blank", "oversized"])
def test_only_resources_that_can_be_asked_about_count(discovery_inputs, reason):
    first = with_catalog(discovery_inputs, 9)["catalog"]["resources"][0]
    if reason == "unadmitted":
        first["admission"] = "unadmitted"
    elif reason == "required":
        discovery_inputs["required_guidance"] = [reference(first)]
    elif reason == "undescribed":
        discovery_inputs["descriptions"].pop(0)
    elif reason in {"blank", "oversized"}:
        text = " " if reason == "blank" else "x" * 2049
        discovery_inputs["descriptions"][0]["description"] = text
    state, questions = traverse(discovery_inputs)
    assert {question["level"] for question in questions} == {"resource"}
    assert len(state["supported"]) == 8
    if reason in {"unadmitted", "required"}:
        assert complete(state) and option_of(first) in state["excluded"]
    else:
        # It can be neither supported nor rejected: the search stays incomplete and says so.
        assert not complete(state) and state["unresolved"] == [option_of(first)]
        assert [row["option_id"] for row in questions[-1]["options"]] == [option_of(first)]


def test_resources_without_a_description_use_up_no_limit_before_the_others(discovery_inputs):
    with_catalog(discovery_inputs, 40)["limits"].update(max_candidates=8, max_rounds=4)
    del discovery_inputs["descriptions"][8:]
    state, _ = traverse(discovery_inputs)
    assert len(state["supported"]) == 8 and not complete(state)


def test_a_named_resource_is_asked_about_alone_and_first(discovery_inputs):
    named = with_catalog(discovery_inputs, 8, aliases=["the one"])["catalog"]["resources"][0]
    discovery_inputs["work_objective_text"] = "the one"
    _, questions = traverse(discovery_inputs)
    assert [row["option_id"] for row in questions[0]["options"]] == [option_of(named)]
    assert {question["level"] for question in questions} == {"resource"}


def test_a_catalog_with_nothing_to_ask_about_is_walked_as_before(discovery_inputs):
    with_catalog(discovery_inputs, 2)["descriptions"] = []
    state, questions = traverse(discovery_inputs)
    assert questions[0]["level"] == "domain" and not complete(state)


def test_asking_directly_selects_what_the_groups_select(discovery_inputs, monkeypatch):
    # On the assumption that a resource gets the same answer either way. The catalogs share
    # groups, declare conflicts and hold resources that are unadmitted or lack a description.
    chance = random.Random(347)
    fewer = 0
    for _ in range(60):
        names = [f"r{number}" for number in range(chance.randint(1, 8))]
        inputs = with_catalog(copy.deepcopy(discovery_inputs), len(names))
        for row in inputs["catalog"]["resources"]:
            row.update(
                domain=f"domain {chance.randrange(3)}",
                specialty=f"specialty {chance.randrange(3)}",
                task_family=f"family {chance.randrange(3)}",
                aliases=["shared"] if chance.random() < 0.3 else [],
                conflicts=[
                    name for name in names if name != row["resource_id"] and chance.random() < 0.2
                ],
                admission="unadmitted" if chance.random() < 0.15 else row["admission"],
            )
        inputs["descriptions"] = [row for row in inputs["descriptions"] if chance.random() < 0.9]
        inputs["work_objective_text"] = chance.choice(["shared", "Find guidance"])
        answers = {}
        results = []
        for limit in (0, 8):
            monkeypatch.setattr("jevdrill.discovery.DIRECT_RESOURCES", limit, raising=False)
            state = initial_state(inputs, inputs["limits"])
            asked = set()
            while not complete(state) and (question := next_question(state)) is not None:
                offered = {
                    row["option_id"] for row in question["options"] if row["feasible"] is True
                }
                asked |= offered
                for identity in sorted(offered):
                    answers.setdefault(identity, chance.random() < 0.5)
                state = apply_answers(
                    state, question, answer(question, {key: answers[key] for key in offered})
                )
            found = {key: sorted(state[key]) for key in ("supported", "rejected", "excluded")}
            resources = inputs["catalog"]["resources"]
            results.append((found, complete(state), select_resources(state, resources, [], 40)))
            results.append(asked)
        grouped, grouped_asked, direct, direct_asked = results
        assert direct == grouped
        # With no resource to ask about, both walk the groups.
        resources_asked = {key for key in grouped_asked if key.startswith("resource:")}
        assert direct_asked == (resources_asked or grouped_asked)
        fewer += len(direct_asked) < len(grouped_asked)
    assert fewer > 40


def test_a_record_stored_with_group_questions_still_replays():
    # Written by the program at 10edb22030080030068d19e83e7b438095e0d335, before small catalogs
    # were asked about directly: two resources, and questions at every level.
    path = Path(__file__).parent / "fixtures/trace-with-group-questions.json"
    trace = json.loads(path.read_text(encoding="utf-8"))
    levels = {row["question"]["level"] for row in trace["transitions"]}
    assert levels == {"domain", "specialty", "task_family", "resource"}
    assert replay_trace(trace) == trace["result"]
