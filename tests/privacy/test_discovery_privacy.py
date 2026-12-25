import json

import pytest
from cryptography.fernet import Fernet

from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.maintenance import DAY, Maintenance
from jevdrill.storage import SQLiteStorage
from tests.retention.test_retention import request


def test_discovery_settings_are_checked_before_seed_retention(
    tmp_path, discovery_inputs, discovery_observer
):
    discovery_inputs["settings_layers"].append(
        {"source": "request", "values": {"excluded_paths": ["api_key=SYNTHETIC_SENTINEL"]}}
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    with pytest.raises(ContractError, match="^credential-like material$"):
        app.discover(discovery_inputs)
    assert not discovery_observer.calls
    assert b"SYNTHETIC_SENTINEL" not in (tmp_path / "route.db").read_bytes()


def test_retained_discovery_content_archives_expires_and_does_not_return_on_retry(
    tmp_path, discovery_inputs, discovery_observer, monkeypatch
):
    monkeypatch.setattr("jevdrill.storage.time", lambda: 100)
    discovery_inputs["work_objective_text"] += " discovery-private-sentinel"
    discovery_inputs["settings_layers"].append(
        {"source": "request", "values": {"retain_raw_tasks": True}}
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    result = app.discover(discovery_inputs)
    envelope = discovery_inputs["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }
    with app.storage._connect() as db:
        identity = db.execute("SELECT artifact_id FROM artifacts WHERE kind='raw_task'").fetchone()[
            0
        ]
        assert "discovery-private-sentinel" not in str(
            db.execute("SELECT seed,trace FROM discoveries").fetchall()
        )
    directory = app.storage._artifact_directory(app.storage._task_scope(scope))
    assert b"discovery-private-sentinel" in (directory / identity).read_bytes()
    now = [100 + 30 * DAY]
    key = Fernet.generate_key()
    maintenance = Maintenance(app.storage, lambda _: key, lambda: now[0])
    assert app.storage.export_recovery(scope)["artifacts"] == []
    maintenance_scope = scope | {"operation": "route", "producer": "maintenance"}
    assert maintenance.run(request(maintenance_scope))["notices"]
    now[0] += 7 * DAY
    assert maintenance.run(request(maintenance_scope))["processed"] == 1
    assert not (directory / identity).exists()
    assert app.storage.export_recovery(scope)["artifacts"] == []
    now[0] += 365 * DAY
    assert maintenance.run(request(maintenance_scope))["processed"] == 1
    assert not list(directory.iterdir())
    assert app.inspect_discovery(scope, result["details"]["discovery_id"], True) == result
    assert app.discover(discovery_inputs) == result
    assert not list(directory.iterdir())


def test_objective_deletion_scrubs_retained_discovery_artifacts(
    tmp_path, discovery_inputs, discovery_observer
):
    discovery_inputs["settings_layers"].append(
        {"source": "request", "values": {"retain_raw_tasks": True}}
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    result = app.discover(discovery_inputs)
    envelope = discovery_inputs["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }
    independent = app.storage.stage_artifact(
        scope,
        result["details"]["discovery_id"],
        b"independent task content",
        kind="raw_task",
        retention="active",
        encryption="none",
        retain_raw_tasks=True,
    )
    app.delete_discovery(scope, discovery_inputs["work_objective_id"])
    with app.storage._connect() as db:
        assert db.execute("SELECT artifact_id FROM artifacts").fetchall() == [(independent,)]
    assert not app.storage.is_deleted(scope, result["details"]["discovery_id"])


def test_objective_deletion_right_after_reservation_never_retains_content(
    tmp_path, discovery_inputs, discovery_observer, monkeypatch
):
    discovery_inputs["settings_layers"].append(
        {"source": "request", "values": {"retain_raw_tasks": True}}
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    envelope = discovery_inputs["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }
    original = app.storage.reserve_discovery

    def delete_after_reservation(*args):
        reservation = original(*args)
        app.delete_discovery(scope, discovery_inputs["work_objective_id"])
        return reservation

    monkeypatch.setattr(app.storage, "reserve_discovery", delete_after_reservation)
    with pytest.raises(ContractError, match="deleted"):
        app.discover(discovery_inputs)
    assert not discovery_observer.calls
    with app.storage._connect() as db:
        assert not db.execute("SELECT 1 FROM artifacts").fetchall()


def test_content_of_a_deleted_objective_is_refused_when_it_is_staged(
    tmp_path, discovery_inputs, discovery_observer
):
    """Maintenance stages an archive it has encrypted meanwhile (Consiliency/jevdrill#59)."""
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    identity = app.discover(discovery_inputs)["details"]["discovery_id"]
    envelope = discovery_inputs["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }

    def stage(discovery_id):
        app.storage.stage_artifact(
            scope,
            identity,
            b"synthetic archive",
            kind="archive",
            retention="archived",
            encryption="fernet",
            retain_raw_tasks=True,
            discovery_id=discovery_id,
        )

    with pytest.raises(ContractError, match="^discovery content deleted or unavailable$"):
        stage("another-discovery")
    app.delete_discovery(scope, discovery_inputs["work_objective_id"])
    with pytest.raises(ContractError, match="^discovery objective deleted$"):
        stage(identity)
    with app.storage._connect() as db:
        assert not db.execute("SELECT 1 FROM artifacts").fetchall()


def test_metadata_replay_has_no_raw_objective_description_or_provider_payload(
    tmp_path, discovery_inputs, discovery_observer
):
    discovery_inputs["work_objective_text"] = "alpha objective-private-sentinel"
    discovery_inputs["descriptions"][0]["description"] += " description-private-sentinel"
    discovery_inputs["authorized_context"] += " context-private-sentinel"
    discovery_observer.answer = lambda task, option: (
        option["level"] != "resource" or "alpha" in (option["description"] or "")
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    result = app.discover(discovery_inputs)
    assert result["status"] == "selected_guidance"
    with app.storage._connect() as connection:
        rows = connection.execute("SELECT seed,result,trace FROM discoveries").fetchall()
        questions = connection.execute("SELECT question FROM discovery_rounds").fetchall()
    stored = json.dumps([rows, questions])
    for sentinel in (
        "objective-private-sentinel",
        "description-private-sentinel",
        "context-private-sentinel",
    ):
        assert sentinel not in stored
    envelope = discovery_inputs["envelope"]
    scope = {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }
    discovery_inputs["catalog"]["resources"] = []
    assert app.inspect_discovery(scope, result["details"]["discovery_id"], True) == result


@pytest.mark.parametrize("restriction", ["local", "provider", "cloud", "hard_output", "spend"])
def test_discovery_forbidden_provider_traffic_never_dispatches(
    tmp_path, discovery_inputs, discovery_observer, restriction
):
    if restriction == "local":
        discovery_inputs["hard_constraints"]["local_only"] = True
    elif restriction == "provider":
        discovery_inputs["hard_constraints"]["allowed_providers"] = ["local"]
    elif restriction == "cloud":
        discovery_inputs["judgment_policy"]["cloud_allowed"] = False
    elif restriction == "hard_output":
        discovery_inputs["limits"]["hard_output_token_limit"] = 1
    else:
        discovery_inputs["limits"]["spending_ceiling"] = {"amount": "1", "currency": "USD"}
    result = Application(
        SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer
    ).discover(discovery_inputs)
    assert result["status"] == "discovery_failed"
    assert not discovery_observer.calls


def test_an_excluded_attachment_is_neither_sent_nor_stored_by_discover(
    tmp_path, discovery_inputs, discovery_observer
):
    discovery_inputs["attachment_refs"] = [
        {
            "reference": "/" + folder + "/notes.txt",
            "authorized": True,
            "modality": "document",
            "text_representation": text,
            "representation_source": "synthetic",
        }
        for folder, text in (("private", "EXCLUDED_ATTACHMENT"), ("public", "OFFERED_ATTACHMENT"))
    ]
    # Raw retention is on, so whatever `discover` keeps of its context is on disk.
    discovery_inputs["settings_layers"].append(
        {"source": "request", "values": {"excluded_paths": ["/private"], "retain_raw_tasks": True}}
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), discovery_judgments=discovery_observer)
    result = app.discover(discovery_inputs)
    assert result["status"] == "needs_context"
    assert not discovery_observer.calls
    stored = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
    assert any(b"OFFERED_ATTACHMENT" in content for content in stored)
    assert not any(b"EXCLUDED_ATTACHMENT" in content for content in stored)
    assert "EXCLUDED_ATTACHMENT" not in json.dumps(result)
