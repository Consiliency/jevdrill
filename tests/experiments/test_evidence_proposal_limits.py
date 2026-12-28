"""The controls on a proposal built from saved evidence (EXPERIMENT SL-8): what
`Application.propose_from_evidence` and the experiment queue already do, case by case.

Stores are synthetic and live under `tmp_path`. No case sends a request or reads a
credential: routes need no judgment, a discovery is observed by LEARN's synthetic observer,
and maintenance and portable recovery run under LEARN's `synthetic` fixture (a synthetic
key and clock; reaching the OS key store fails the test). Nothing goes through a command
line. "The four tables" are `BUILD_TABLES`.
"""

import copy
import itertools
import json
import shutil
import sqlite3
from contextlib import closing
from time import monotonic
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.discovery import reference
from jevdrill.experiments import Experiments
from jevdrill.storage import SQLiteStorage
from tests.application import test_learning_limits as learn
from tests.application.test_learning_limits import (
    synthetic as synthetic,  # noqa: PLC0414 -- pytest fixture
)
from tests.clock import still_clock
from tests.experiments.test_evidence_proposals import (
    BUILD_TABLES,
    FIXTURES,
    analysis,
    build_request,
    route,
    rows,
)
from tests.experiments.test_evidence_proposals import (
    store as store,  # noqa: PLC0414 -- pytest fixture
)
from tests.experiments.test_execution import Host, enabled_settings

NOW = 1_000_000


def tables(app):
    return {table: rows(app, table) for table in BUILD_TABLES}


NOTHING = {table: [] for table in BUILD_TABLES}


def build(app, scope, group_id, task):
    return app.propose_from_evidence(build_request(scope, group_id, task))


def entry(result):
    (found,) = result["experiments"]
    return found["proposal"]["experiment"]["comparison_experiment_id"], found["occurrence_count"]


def occurrences(app):
    return sorted(row[2] for row in rows(app, "experiment_occurrences"))


def group_of(app, scope, task):
    """The group of the latest valid evidence that names `task`."""
    (group,) = [
        g
        for g in app.storage.latest_evidence(scope)[1]["groups"]
        if task in {s["task_id"] for s in g["sources"]}
    ]
    return group


def reanalyze(app, scope, clock):
    clock.now += 1
    assert app.analyze(analysis(scope, "analyze"))["status"] == "updated"


def decision_of(app, scope, task):
    (source,) = [s for s in group_of(app, scope, task)["sources"] if s["task_id"] == task]
    return app.replay(scope, source["routing_decision_id"])


def caller_request(scope, group_id, task):
    """The build's proposal, proposed by `task` through `Application.experiment`."""
    proposal = copy.deepcopy(build_request(scope, group_id, task)["proposal"])
    proposal["experiment"].update(comparison_experiment_id=str(uuid4()))
    return {
        "schema_version": "1",
        "scope": scope,
        "idempotency_key": str(uuid4()),
        "action": "propose",
        "comparison_experiment_id": None,
        "proposal": proposal,
    }


def sent(monkeypatch):
    """Keep each request the queue receives, so that one can be sent again."""
    seen, original = [], SQLiteStorage._experiment_queue

    def keep(self, connection, pair, request, digest):
        seen.append(copy.deepcopy(dict(request)))
        return original(self, connection, pair, request, digest)

    monkeypatch.setattr(SQLiteStorage, "_experiment_queue", keep)
    return seen


def read_again(app, request):
    """The queue as answered to a request sent again: a duplicate, which writes no row."""
    result = app.experiment(request)
    assert result["status"] == "duplicate"
    return [
        (e["proposal"]["experiment"]["comparison_experiment_id"], e["occurrence_count"])
        for e in result["experiments"]
    ]


def through_import(app, scope, tmp_path, change):
    """`change` runs in a copy of the store; the copy's backup is imported into `app`."""
    path = tmp_path / "copy" / "route.db"
    path.parent.mkdir()
    with (
        closing(sqlite3.connect(app.storage.path)) as source,
        closing(sqlite3.connect(path)) as target,
    ):
        source.backup(target)
    copied = Application(SQLiteStorage(path))
    change(copied.storage)
    key = Fernet.generate_key()
    bundle = copied.recover(learn.recovery(scope, "backup", key))["encrypted_bundle"]
    assert app.recover(learn.recovery(scope, "import", key, bundle))["status"] == "imported"


def policy(app):
    return sorted(rows(app, "task_learning_policy"))


def task_rows(app):
    return sorted(rows(app, "tasks"))


def runnable(request):
    """The build request with what E's authority and `Host` need to admit and run it."""
    experiment = request["proposal"]["experiment"]
    for plan in experiment["candidate_plans"]:
        plan["resolved_model_revision"] = "fixed-revision"
    experiment["limits"].update(
        max_duration_ms=120_000,
        cpu_limit=2,
        memory_limit_bytes=2 * 1024**3,
        per_experiment_spend={"amount": "1", "currency": "USD"},
        daily_spend={"amount": "5", "currency": "USD"},
    )
    return request


def admit(app, scope, identity, task):
    """Ask to admit the proposal under a synthetic authority for `task` and E's `Host`."""
    experiment = app.storage.experiment_proposal(scope, identity)
    authority = {
        "schema_version": "1",
        "authorization_revision": "owner-v1",
        "scope": scope,
        "enabled": True,
        "task_ids": [task],
        "allowed_providers": ["fixture"],
        "allowed_harnesses": ["fixture"],
        "allowed_execution_paths": ["internal"],
        "allowed_isolation_refs": ["fixture"],
        "background_allowed": False,
        "local_only": True,
        "expires_at": "2099-01-01T00:00:00Z",
        "limits": copy.deepcopy(experiment["limits"]),
        "total_spend_microusd": 5_000_000,
    }
    host = Host()
    service = Experiments(
        app.storage, lambda _: authority, host, lambda: NOW, settings=enabled_settings
    )
    request = {
        "schema_version": "1",
        "scope": scope,
        "comparison_experiment_id": identity,
        "action": "admit",
        "background": False,
    }
    return service, host, request, experiment, service.execute(request)


def run(app, scope, identity, task, finish):
    """Admit the proposal; if `finish`, start it and complete it with a cleaned-up receipt."""
    service, host, request, experiment, admitted = admit(app, scope, identity, task)
    assert (admitted["status"], admitted["record"]["execution_status"]) == ("recorded", "accepted")
    if finish:
        started = service.execute(request | {"action": "advance"})
        assert started["record"]["execution_status"] == "running"
        plans = experiment["candidate_plans"]
        host.receipt.update(
            host_status="completed",
            cleanup_verified=True,
            candidates=[
                {
                    "execution_plan_id": p["execution_plan_id"],
                    "status": "completed",
                    "measurements": [],
                    "acceptance_checks": {"correct": True},
                    "evaluator_ref": experiment["evaluator_ref"],
                    "rubric_revision": experiment["rubric_revision"],
                }
                for p in plans
            ],
            preferred_plan_id=plans[0]["execution_plan_id"],
            preference_reason="host selected",
        )
        finished = service.execute(request | {"action": "advance"})
        assert finished["record"]["execution_status"] == "completed"
    assert host.starts == int(finish)


def route_elsewhere(app, task, project):
    """`route`, in another project of the same user."""
    payload = json.loads((FIXTURES / "route-application.json").read_text())[0]["payload"]
    payload["request"]["active_guidance"] = []
    payload["request"]["task_id"] = task
    identity = str(uuid4())
    envelope = payload["request"]["envelope"]
    envelope.update(project_id=project, request_id=identity, idempotency_key=identity)
    payload["settings_layers"] = [{"source": "request", "values": {"local_analysis_enabled": True}}]
    payload["inventory"]["candidates"][0]["guidance_options"] = []
    try:
        with still_clock():
            decision = app.route(payload)
    finally:
        app.storage.deadline = None
    assert decision["status"] == "ready"
    scope = {
        "project_id": project,
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "route",
    }
    return scope, decision


def schema(app):
    with closing(sqlite3.connect(app.storage.path)) as connection:
        names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        return (
            connection.execute("PRAGMA user_version").fetchone()[0],
            connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
            ).fetchall(),
            {name: connection.execute(f"PRAGMA table_info('{name}')").fetchall() for name in names},
        )


@pytest.mark.parametrize("action", ["inspect", "analyze", "maintain", "route", "discover"])
def test_nothing_is_proposed_without_a_request(synthetic, store, action):
    """Nothing is stored in the four tables by a queue read, `analyze`, `maintain`, a route or
    a discovery. A queue read sent again answers `listed`."""
    app, scope, group_id, tasks, _ = store
    if action == "inspect":
        read = {
            "schema_version": "1",
            "scope": scope,
            "idempotency_key": str(uuid4()),
            "action": "inspect",
            "comparison_experiment_id": None,
            "proposal": None,
        }
        listed = app.experiment(read)
        assert (listed["status"], listed["experiments"]) == ("listed", [])
        assert tables(app) == NOTHING
        assert app.experiment(read)["status"] == "listed"
        assert tables(app) == NOTHING
        assert build(app, scope, group_id, tasks[1])["status"] == "recorded"
        requests = rows(app, "experiment_requests")
        assert len(requests) == 3 and len({row[0] for row in requests}) == 1
        assert len(rows(app, "experiment_proposals")) == 1
        return
    if action == "analyze":
        synthetic.now += 1
        app.analyze(analysis(scope, "analyze"))
    elif action == "maintain":
        assert app.maintain(learn.maintenance(scope))["status"] == "completed"
    elif action == "route":
        route(app, str(uuid4()))
    else:
        discovery, _, discovery_scope = learn.inputs()
        assert discovery_scope == scope
        observer = Application(
            app.storage, judgments=learn.NoProvider(), discovery_judgments=learn.Observer()
        )
        found = learn.discover(observer, discovery, str(uuid4()))
        assert found["status"] == "no_optional_guidance"
    assert tables(app) == NOTHING
    assert build(app, scope, group_id, tasks[1])["status"] == "recorded"


@pytest.mark.parametrize("case", ["never_saved", "invalid", "no_group", "not_local"])
def test_refused_source_and_nothing_written(synthetic, store, tmp_path, case):
    app, scope, group_id, tasks, _ = store
    first = tasks[1]
    reason = "evidence_proposal_evidence_missing"
    if case == "never_saved":
        # Three tasks recorded as before, in a store that has never saved evidence.
        (tmp_path / "fresh").mkdir()
        app = Application(SQLiteStorage(tmp_path / "fresh" / "route.db"))
        tasks = sorted(str(uuid4()) for _ in range(3))
        for task in tasks:
            _, decision = route(app, task)
            learn.record(app, scope, decision)
        (group,) = app.analyze(analysis(scope, "inspect"))["groups"]
        group_id, first = group["group_id"], tasks[1]
        assert app.storage.latest_evidence(scope) is None
    elif case == "invalid":
        payload = json.loads((FIXTURES / "route-application.json").read_text())[0]["payload"]
        learn.report_outcome(app, payload, decision_of(app, scope, tasks[0]))
        assert app.storage.latest_evidence(scope) is None
    elif case == "no_group":
        group_id, reason = "0" * 64, "evidence_proposal_group_not_found"
    else:
        project = str(uuid4())
        elsewhere, decision = route_elsewhere(app, str(uuid4()), project)
        context = learn.context_for(decision, share_user_wide=True)
        assert app.analyze(analysis(elsewhere, "record", context))["status"] == "recorded"
        synthetic.now += 1
        wide = dict(analysis(scope, "analyze"), include_user_wide=True)
        assert app.analyze(wide)["status"] == "updated"
        (group,) = [
            g
            for g in app.storage.latest_evidence(scope)[1]["groups"]
            if any(s["origin"] == "user_wide_redacted" for s in g["sources"])
        ]
        group_id, reason = group["group_id"], "evidence_proposal_local_sources_required"
    with pytest.raises(ContractError, match=f"^{reason}$"):
        build(app, scope, group_id, first)
    assert tables(app) == NOTHING


@pytest.mark.parametrize(
    "values",
    [{"local_analysis_enabled": False}, {"excluded_paths": ["private/"]}],
    ids=["analysis_off", "path_excluded"],
)
def test_refused_setting_and_nothing_written(store, values):
    app, scope, group_id, tasks, _ = store
    request = build_request(scope, group_id, tasks[1])
    request["settings_layers"][0]["values"].update(values)
    assert request["settings_layers"][0]["values"]["experiment_enabled"] is True
    with pytest.raises(ContractError, match="^evidence_proposal_local_analysis_disabled$"):
        app.propose_from_evidence(request)
    assert tables(app) == NOTHING


@pytest.mark.parametrize(
    "field",
    [
        "candidate_plans",
        "limits",
        "isolation_ref",
        "evaluator_ref",
        "rubric_revision",
        "context_ref",
        "context_hash",
    ],
)
def test_a_required_input_left_out_is_refused_and_nothing_written(store, field):
    app, scope, group_id, tasks, _ = store
    request = build_request(scope, group_id, tasks[1])
    del request["proposal"]["experiment"][field]
    with pytest.raises(ContractError, match="^evidence_proposal_input_required$"):
        app.propose_from_evidence(request)
    assert tables(app) == NOTHING


def test_the_stored_proposal_states_only_what_the_request_stated(store):
    app, scope, group_id, tasks, _ = store
    request = build_request(scope, group_id, tasks[1])
    stated = request["proposal"]
    assert app.propose_from_evidence(copy.deepcopy(request))["status"] == "recorded"
    ((_, _, _, payload),) = rows(app, "experiment_proposals")
    stored = json.loads(payload)
    for field, value in stated["experiment"].items():
        if field != "comparison_experiment_id":
            assert stored["experiment"][field] == value, field
    for field in ("task_group", "uncertainty_rank", "benefit_rank", "estimated_cost_microusd"):
        assert stored[field] == stated[field]
    # Nothing is stored that the request did not state.
    assert set(stored) == set(stated)
    assert set(stored["experiment"]) == set(stated["experiment"])


@pytest.mark.parametrize("change", ["opted_out", "deleted"])
def test_a_contributor_change_seen_inside_the_build_leaves_nothing(store, monkeypatch, change):
    """The opt-out or deletion is placed by the test, on the build's own connection, just
    before the third contributor's check; the real check then runs. No second connection
    can place it there: the build holds the write lock from its evidence read to its last
    request (see the next test). The rollback must undo the placed row as well."""
    app, scope, group_id, tasks, _ = store
    original, seen = SQLiteStorage._experiment_source, []
    before = (policy(app), task_rows(app))

    def place_then_check(self, connection, pair, task):
        seen.append(task)
        if len(seen) == 3:
            if change == "opted_out":
                connection.execute(
                    "INSERT INTO task_learning_policy VALUES (?,?,0) "
                    "ON CONFLICT(scope,task) DO UPDATE SET enabled=0",
                    (pair, task),
                )
            else:
                connection.execute(
                    "UPDATE tasks SET deleted=1 WHERE scope=? AND task=?", (pair, task)
                )
        return original(self, connection, pair, task)

    monkeypatch.setattr(SQLiteStorage, "_experiment_source", place_then_check)
    with pytest.raises(ContractError, match="^experiment_context_deleted_or_opted_out$"):
        build(app, scope, group_id, tasks[1])
    assert seen == [tasks[1], tasks[0], tasks[2]]
    assert tables(app) == NOTHING
    assert (policy(app), task_rows(app)) == before
    result = build(app, scope, group_id, tasks[1])
    assert result["status"] == "recorded" and entry(result)[1] == 3


@pytest.mark.parametrize("writer", ["restrict_learning", "delete_task"])
def test_a_second_writer_waits_for_the_build(store, monkeypatch, writer):
    """At the third contributor's check, the product's own writer is called through a
    second storage object on the same file, and waits for the lock for the storage's own
    one second. It cannot write while the build holds the lock, and fails; the build then
    lands whole."""
    app, scope, group_id, tasks, _ = store
    other, second = tasks[2], SQLiteStorage(app.storage.path)
    original, seen, errors = SQLiteStorage._experiment_source, [], []
    before = (policy(app), task_rows(app))

    def write_then_check(self, connection, pair, task):
        seen.append(task)
        if len(seen) == 3:
            second.deadline = monotonic() + 5
            try:
                if writer == "restrict_learning":
                    second.restrict_learning(scope, other, False)
                else:
                    second.delete_task(scope, other)
            except (sqlite3.OperationalError, TimeoutError) as error:
                errors.append(error)
            else:
                errors.append(None)
            finally:
                second.deadline = None
        return original(self, connection, pair, task)

    monkeypatch.setattr(SQLiteStorage, "_experiment_source", write_then_check)
    result = build(app, scope, group_id, tasks[1])
    assert app.storage.deadline is None
    (error,) = errors
    assert type(error) is sqlite3.OperationalError
    assert str(error) == "database is locked"
    assert result["status"] == "recorded" and entry(result)[1] == 3
    assert occurrences(app) == tasks
    assert (policy(app), task_rows(app)) == before


def test_a_contributor_opted_out_before_the_build_gets_no_row(synthetic, store):
    app, scope, _, tasks, _ = store
    other = tasks[2]
    app.storage.restrict_learning(scope, other, False)
    latest = app.storage.latest_evidence(scope)
    if latest is not None:
        assert other not in {s["task_id"] for g in latest[1]["groups"] for s in g["sources"]}
    reanalyze(app, scope, synthetic)
    result = build(app, scope, group_of(app, scope, tasks[1])["group_id"], tasks[1])
    assert result["status"] == "recorded" and entry(result)[1] == 2
    assert occurrences(app) == [tasks[0], tasks[1]]


def test_a_build_changes_no_table_column_or_version(store):
    app, scope, group_id, tasks, _ = store
    before = schema(app)
    assert build(app, scope, group_id, tasks[1])["status"] == "recorded"
    assert schema(app) == before
    with pytest.raises(ContractError, match="^evidence_proposal_group_not_found$"):
        build(app, scope, "0" * 64, tasks[1])
    assert schema(app) == before


@pytest.mark.parametrize("stage", ["proposed", "admitted", "finished"])
@pytest.mark.parametrize("deleted", ["first", "other"])
@pytest.mark.parametrize("by", ["request", "import"])
def test_a_deleted_contributor_takes_the_proposal_and_a_rebuild_is_new(
    synthetic, store, tmp_path, by, deleted, stage
):
    app, scope, group_id, tasks, _ = store
    first = tasks[1]
    result = app.propose_from_evidence(runnable(build_request(scope, group_id, first)))
    identity, count = entry(result)
    assert (result["status"], count) == ("recorded", 3)
    if stage != "proposed":
        run(app, scope, identity, first, stage == "finished")
        before = app.storage.experiment_execution(scope, identity)
        assert before["experiment"] is not None
        if stage == "finished":
            assert before["record"]["receipt"] is not None and before["receipts"]
    gone = first if deleted == "first" else tasks[2]
    if by == "request":
        assert app.delete_task(scope, gone)["status"] == "deleted"
    else:
        through_import(app, scope, tmp_path, lambda copied: copied.delete_task(scope, gone))
    assert tables(app) == NOTHING
    if stage != "proposed":
        expected = copy.deepcopy(before)
        expected["experiment"] = None
        expected["receipts"] = []
        expected["record"].update(execution_status="cancel_pending", receipt=None)
        expected["released"] = True  # Both stages were `accepted` or `completed` (#227).
        assert app.storage.experiment_execution(scope, identity) == expected
    remaining = [task for task in tasks if task != gone]
    reanalyze(app, scope, synthetic)
    # Where `other` is deleted, the rebuild names `first` again: its new identity must not
    # come from the task.
    named = first if deleted == "other" else remaining[0]
    again = build(app, scope, group_of(app, scope, named)["group_id"], named)
    assert again["status"] == "recorded"
    assert entry(again)[0] != identity and entry(again)[1] == 2
    assert occurrences(app) == remaining


def linked_decision(app, task):
    """A second decision of `task`, routed by the product with a link to a new discovery.
    No learning context is recorded for it, so it is not the decision the group counts."""
    discovery, inputs, scope = learn.inputs()
    observer = Application(
        app.storage, judgments=learn.NoProvider(), discovery_judgments=learn.Observer()
    )
    found = learn.discover(observer, discovery, str(uuid4()))
    assert found["status"] == "no_optional_guidance"
    link = learn.linkage(found)
    decision = learn.route_task(observer, inputs, task, str(uuid4()), link)
    assert decision["status"] == "ready", decision.get("error_code")
    assert decision["details"]["discovery_ref"] == link
    return dict(scope, operation="discover"), link["work_objective_id"]


@pytest.mark.parametrize("linked", ["first", "other"])
def test_objective_deletion_leaves_the_proposal_and_refuses_admission_for_its_first_proposer(
    store, monkeypatch, linked
):
    """The linked decision is a second decision of that task, not the one the group counts.
    Admission reads every decision of the proposal's task, so it is refused only where the
    linked task is the first proposer."""
    app, scope, group_id, tasks, _ = store
    first = tasks[1]
    objective_scope, objective = linked_decision(app, first if linked == "first" else tasks[2])
    (group,) = app.analyze(analysis(scope, "inspect"))["groups"]
    assert group["group_id"] == group_id
    assert sorted(s["task_id"] for s in group["sources"]) == tasks
    queue = sent(monkeypatch)
    result = app.propose_from_evidence(runnable(build_request(scope, group_id, first)))
    identity, count = entry(result)
    assert (result["status"], count) == ("recorded", 3)
    before = tables(app)
    assert app.delete_discovery(objective_scope, objective)["status"] == "deleted"
    assert tables(app) == before
    assert read_again(app, queue[0]) == [(identity, 3)]
    _, host, _, _, admitted = admit(app, scope, identity, first)
    if linked == "first":
        assert (admitted["status"], admitted["reasons"], admitted["record"]) == (
            "denied",
            ["discovery objective deleted"],
            None,
        )
        assert app.storage.experiment_execution(scope, identity) is None
    else:
        assert (admitted["status"], admitted["reasons"]) == ("recorded", [])
        assert admitted["record"]["execution_status"] == "accepted"
    assert host.starts == 0


def test_a_task_no_longer_in_the_group_stays_counted(synthetic, store):
    """A stated limit, pinned as built: an accepted event moves `other` to another group,
    and the proposal it was counted in keeps its row and its count."""
    app, scope, group_id, tasks, _ = store
    first, other = tasks[1], tasks[2]
    decision = decision_of(app, scope, other)
    request = build_request(scope, group_id, first)
    result = app.propose_from_evidence(request)
    identity, count = entry(result)
    assert (result["status"], count) == ("recorded", 3)
    payload = json.loads((FIXTURES / "route-application.json").read_text())[0]["payload"]
    learn.report_outcome(app, payload, decision)
    reanalyze(app, scope, synthetic)
    (group,) = [
        g for g in app.storage.latest_evidence(scope)[1]["groups"] if g["group_id"] == group_id
    ]
    assert sorted(s["task_id"] for s in group["sources"]) == [tasks[0], first]
    assert group_of(app, scope, other)["group_id"] != group_id
    assert not app.storage.is_deleted(scope, other)
    assert [row[2] for row in policy(app) if row[1] == other] == [1]
    again = app.propose_from_evidence(request)
    assert again["status"] == "duplicate"
    assert len(rows(app, "experiment_proposals")) == 1
    assert occurrences(app) == tasks
    assert entry(again) == (identity, 3)


@pytest.mark.parametrize("writer", ["restrict_learning", "context", "import"])
def test_opt_out_by_each_writer_lowers_the_count_and_keeps_the_row(
    synthetic, store, tmp_path, monkeypatch, writer
):
    app, scope, group_id, tasks, _ = store
    other = tasks[2]
    decision = decision_of(app, scope, other)
    queue = sent(monkeypatch)
    identity, count = entry(build(app, scope, group_id, tasks[1]))
    assert count == 3
    if writer == "restrict_learning":
        app.storage.restrict_learning(scope, other, False)
    elif writer == "context":
        context = learn.context_for(decision, local_analysis_enabled=False)
        assert app.analyze(analysis(scope, "record", context))["status"] == "recorded"
    else:
        through_import(
            app, scope, tmp_path, lambda copied: copied.restrict_learning(scope, other, False)
        )
    assert read_again(app, queue[0]) == [(identity, 2)]
    assert occurrences(app) == tasks
    assert app.delete_task(scope, other)["status"] == "deleted"
    assert tables(app) == NOTHING


@pytest.mark.parametrize("proposer", ["caller", "builder"])
def test_a_build_is_recorded_afresh_where_the_first_proposer_opted_out(
    synthetic, store, monkeypatch, proposer
):
    app, scope, group_id, tasks, outsider = store
    named, counted = tasks[1], 3
    if proposer == "caller":
        caller = caller_request(scope, group_id, outsider)
        assert app.experiment(caller)["status"] == "recorded"
        earlier = caller["proposal"]["experiment"]["comparison_experiment_id"]
        app.storage.restrict_learning(scope, outsider, False)
    else:
        earlier, _ = entry(build(app, scope, group_id, tasks[1]))
        app.storage.restrict_learning(scope, tasks[1], False)
        reanalyze(app, scope, synthetic)
        named, counted = tasks[0], 2
        group_id = group_of(app, scope, named)["group_id"]
    assert tables(app) == NOTHING
    queue = sent(monkeypatch)
    result = build(app, scope, group_id, named)
    assert result["status"] == "recorded"
    (found,) = result["experiments"]
    identity = found["proposal"]["experiment"]["comparison_experiment_id"]
    assert identity == queue[0]["proposal"]["experiment"]["comparison_experiment_id"]
    assert identity != earlier
    assert found["proposal"]["experiment"]["task_id"] == named
    assert found["occurrence_count"] == counted


def test_a_build_merges_into_a_callers_equal_proposal(store):
    app, scope, group_id, tasks, outsider = store
    caller = caller_request(scope, group_id, outsider)
    assert app.experiment(caller)["status"] == "recorded"
    result = build(app, scope, group_id, tasks[1])
    assert result["status"] == "duplicate"
    (stored,) = rows(app, "experiment_proposals")
    proposal = json.loads(stored[3])["experiment"]
    assert stored[1] == caller["proposal"]["experiment"]["comparison_experiment_id"]
    assert proposal["task_id"] == outsider
    assert occurrences(app) == sorted([*tasks, outsider])
    assert entry(result) == (stored[1], 4)


def test_the_later_discovery_and_route_are_the_same_with_a_build(tmp_path, synthetic, monkeypatch):
    """LEARN's comparison (`test_identical_inputs_give_the_same_later_discovery_and_route`,
    its `analysis` case), rebuilt from its helpers, with a build in one copy after the
    learning step."""
    original = tmp_path / "original"
    held = learn.learning_store(original / "route.db", synthetic)
    scope = held.scope
    shutil.copytree(original, tmp_path / "before")
    shutil.copytree(original, tmp_path / "after")
    copies = {
        name: learn.application(
            tmp_path / name / "route.db", scope, synthetic, policy=True, observer=True
        )
        for name in ("before", "after")
    }
    before, after = copies["before"], copies["after"]
    for app in copies.values():
        learn.watch_policy_writes(app)
    synthetic.now += 1
    objectives = [held.objective]
    assert after.analyze(learn.analysis(scope, objectives=objectives))["status"] == "updated"
    group = max(after.storage.latest_evidence(scope)[1]["groups"], key=lambda g: len(g["sources"]))
    named = group["sources"][0]["task_id"]
    assert build(after, scope, group["group_id"], named)["status"] == "recorded"
    assert tables(before) == NOTHING and tables(after) != NOTHING
    for app in copies.values():
        assert learn.policy_writes(app) == []
    guided = json.loads((learn.FIXTURES / "discovery.json").read_text(encoding="utf-8"))[0][
        "payload"
    ]
    guided["hard_constraints"] = held.route["request"]["hard_constraints"]
    guided_route = copy.deepcopy(held.route)
    guided_route["catalog"] = guided["catalog"]
    guided_task = "00000000-0000-4000-8000-000000000105"
    guided_route["inventory"]["candidates"][0]["guidance_options"] = [
        reference(row)
        | {
            "role": "optional-" + str(number),
            "admission": row["admission"],
            "authority": "synthetic-admission",
            "task_id": guided_task,
            "token_count": None,
        }
        for number, row in enumerate(guided["catalog"]["resources"])
    ]
    failed_task, failed_request, failed, failed_run = held.failed
    retry = copy.deepcopy(held.route)
    retry["request"]["retry_context"] = {
        "prior_routing_decision_id": failed["details"]["routing_decision_id"],
        "prior_execution_run_id": failed_run,
        "failure_class": "quality",
        "failure_summary": "synthetic checks failed",
        "remaining_attempts": 1,
        "remaining_time_ms": 5000,
        "remaining_spend": None,
    }
    for candidate in retry["inventory"]["candidates"]:
        candidate["addresses_failures"] = ["quality"]
    later = {}
    for name, app in copies.items():
        identities = itertools.count(7)
        monkeypatch.setattr(
            "jevdrill.storage.uuid4",
            lambda identities=identities: UUID(int=next(identities)),
        )
        found = learn.discover(app, held.discovery, "00000000-0000-4000-8000-000000000100")
        selected = learn.discover(app, guided, "00000000-0000-4000-8000-000000000106")
        later[name] = [
            found,
            learn.route_task(
                app,
                held.route,
                "00000000-0000-4000-8000-000000000101",
                "00000000-0000-4000-8000-000000000102",
                learn.linkage(found),
            ),
            learn.route_task(
                app,
                held.route,
                "00000000-0000-4000-8000-000000000103",
                "00000000-0000-4000-8000-000000000104",
            ),
            selected,
            learn.route_task(
                app,
                guided_route,
                guided_task,
                "00000000-0000-4000-8000-000000000107",
                learn.linkage(selected),
            ),
            learn.route_task(app, held.route, failed_task, failed_request),
            learn.route_task(app, retry, failed_task, "00000000-0000-4000-8000-000000000108"),
            learn.discover(app, guided, "00000000-0000-4000-8000-000000000106"),
        ]
    found, linked, plain, selected, guided_linked, again, retried, repeated = later["before"]
    assert found["status"] == "no_optional_guidance"
    assert selected["status"] == "selected_guidance" and repeated == selected
    assert again == failed
    for decision in (linked, plain, guided_linked, retried):
        assert decision["status"] == "ready", decision.get("error_code")
    assert later["after"] == later["before"]
