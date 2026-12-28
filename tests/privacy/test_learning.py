import json
from uuid import uuid4

import pytest

from jevdrill.contracts import ContractError
from tests.analysis.test_observations import case, report


def test_default_workspace_scope_and_explicit_redacted_user_wide_consent(
    tmp_path, discovery_inputs
):
    app, scope, context, _ = case(tmp_path, discovery_inputs)
    run = str(uuid4())
    done = {"kind": "lifecycle", "event_type": "completed", "applied_plan_id": None, "reason": None}
    report(app, scope, context, run, done)
    other = dict(scope, project_id=str(uuid4()))
    assert app.storage.learning_observations(other) == []
    assert app.storage.learning_observations(other, True) == []
    context["share_user_wide"] = True
    app.storage.record_learning_context(scope, context)
    observations = app.storage.learning_observations(other, True)
    assert len(observations) == 1
    # An observation keeps its identities under `source`: all of them for the task's own project,
    # none of them for another one.
    identities = {
        "task_id": context["task_id"],
        "routing_decision_id": context["routing_decision_id"],
        "execution_run_id": run,
        "discovery_ref": context["discovery_ref"],
    }
    assert all(identities.values())
    (own,) = app.storage.learning_observations(scope)
    assert own["source"] == {"origin": "local"} | identities
    assert observations[0]["source"] == {"origin": "user_wide_redacted"} | dict.fromkeys(identities)
    shared = json.dumps(observations[0])
    for value in (*list(identities.values())[:3], *context["discovery_ref"].values()):
        assert value not in shared
    same_project_other_workspace = dict(scope, workspace_id=str(uuid4()))
    assert app.storage.learning_observations(same_project_other_workspace) == []
    app.storage.restrict_learning(scope, context["task_id"], False)
    assert app.storage.learning_observations(other, True) == []
    with pytest.raises(ContractError, match="opted out"):
        app.storage.record_learning_context(scope, context)
