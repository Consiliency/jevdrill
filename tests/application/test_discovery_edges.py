"""Discovery at its edges: a retry that overtakes a running call, several revisions, and an answer
that comes after the deadline, there and in `route`."""

import copy

import pytest

from jevdrill.application import Application
from jevdrill.contracts import canonical_digest
from jevdrill.storage import SQLiteStorage
from tests.application.test_discovery_application import scope
from tests.application.test_route_integration import inputs, policy


def test_a_same_key_retry_during_a_running_discovery_gives_both_calls_the_committed_result(
    tmp_path, grouped_discovery_inputs, discovery_observer
):
    discovery_inputs = grouped_discovery_inputs
    discovery_inputs["work_objective_text"] = "objective with no alias, so several rounds run"
    first = Application(
        SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer
    )
    retry = Application(
        SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer
    )
    begin = first.storage.begin_discovery_round
    rounds = []
    retried = []

    def retry_before_the_second_round(*arguments):
        rounds.append(arguments)
        if len(rounds) == 2:
            retried.append(retry.discover(copy.deepcopy(discovery_inputs)))
        return begin(*arguments)

    first.storage.begin_discovery_round = retry_before_the_second_round
    result = first.discover(copy.deepcopy(discovery_inputs))
    assert len(retried) == 1
    assert retried[0]["status"] == "discovery_failed" and retried[0]["error_code"] == "interrupted"
    assert result == retried[0]
    assert (
        first.inspect_discovery(scope(discovery_inputs), result["details"]["discovery_id"])
        == result
    )


@pytest.mark.parametrize("case", ["a newer revision conflicts", "an unadmitted revision conflicts"])
def test_replay_agrees_with_selection_when_another_revision_declares_a_conflict(
    tmp_path, discovery_inputs, discovery_observer, case
):
    alpha = discovery_inputs["catalog"]["resources"][0]
    other = copy.deepcopy(alpha) | {"revision": "v0", "conflicts": ["beta"], "aliases": []}
    if case == "a newer revision conflicts":
        other["revision"] = "v2"
        discovery_inputs["work_objective_text"] = "shared"
    else:
        other["admission"] = "unadmitted"
        beta = discovery_inputs["catalog"]["resources"][1]
        discovery_inputs["required_guidance"] = [
            {
                "resource_id": beta["resource_id"],
                "revision": beta["revision"],
                "content_hash": beta["content_hash"],
                "role": "required",
                "admission": beta["admission"],
                "authority": "synthetic",
                "task_id": discovery_inputs["work_objective_id"],
                "token_count": None,
            }
        ]
    discovery_inputs["catalog"]["resources"].append(other)
    discovery_observer.answer = lambda task, option: True
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    result = app.discover(discovery_inputs)
    selected = [(row["resource_id"], row["revision"]) for row in result["details"]["guidance_refs"]]
    print(case, result["status"], selected, len(discovery_observer.calls))
    replayed = app.inspect_discovery(
        scope(discovery_inputs), result["details"]["discovery_id"], True
    )
    assert replayed == result


@pytest.mark.parametrize("operation", ["discover", "route"])
def test_a_success_after_the_deadline_is_neither_returned_nor_stored(
    tmp_path, still_clock, discovery_inputs, discovery_observer, operation
):
    """The last answer is a success and comes late. The clock moves only while it is given."""

    class Judge:
        model_revision = "jev-latest"

        def __init__(self, late):
            self.late = late
            self.calls = 0

        def answered(self):
            self.calls += 1
            if self.calls == self.late:
                still_clock.now += 60

        def observe_option(self, *arguments):
            answer = discovery_observer.observe_option(*arguments)
            self.answered()
            return answer

        def judge(self, task, candidates, deadline):
            self.answered()
            return {
                "schema_version": "1",
                "function_revision": "JudgeCandidate-v2",
                "model_revision": "jev-latest",
                "candidate_digest": canonical_digest(list(candidates)),
                "judgments": {row["candidate_id"]: True for row in candidates},
                "measurements": [],
            }

    def results(app):
        app.storage.deadline = None
        with app.storage._connect() as connection:
            return [
                connection.execute(query).fetchone()[0]
                for query in (
                    "SELECT count(*) FROM discoveries WHERE result IS NOT NULL",
                    "SELECT count(*) FROM decisions_v1",
                )
            ]

    def run(name, late):
        judge = Judge(late)
        app = Application(
            SQLiteStorage(tmp_path / name), judgments=judge, discovery_judgments=judge
        )
        payload = discovery_inputs
        if operation == "route":
            payload = inputs()
            payload["judgment_policy"] = policy()
            payload["inventory"]["candidates"][0]["quality_sufficient"] = None
        return app, judge, lambda: getattr(app, operation)(copy.deepcopy(payload))

    app, judge, call = run("on-time.db", late=None)
    assert call()["status"] == {"discover": "selected_guidance", "route": "ready"}[operation]
    assert results(app) == ([1, 0] if operation == "discover" else [0, 1])
    answers = judge.calls
    assert answers >= 1
    app, judge, call = run("late.db", late=answers)
    # In `route` the application's own check before the commit answers; in `discover` the store's.
    refusal = {"discover": "deadline expired$", "route": "^route deadline expired$"}[operation]
    with pytest.raises(TimeoutError, match=refusal):
        call()
    assert judge.calls == answers
    assert results(app) == [0, 0]
