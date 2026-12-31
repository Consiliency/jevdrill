"""A file that is not a jevdrill store is refused and left as it was (#299)."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.storage import CURRENT_TABLES, SQLiteStorage

SCOPE = {
    "project_id": "project",
    "workspace_id": "workspace",
    "producer": "host",
    "operation": "route",
}
BUNDLE = {"routing_decision_id": "decision", "task_id": "task"}
EVENT = {"event_id": "event", "task_id": "task"}


def contents(path):
    return {item.name: item.read_bytes() for item in path.parent.iterdir()}


def write(path, *statements):
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        for statement in statements:
            connection.execute(statement)


def ended(path, *statements):
    """Run the statements in a process that ends without closing its connection."""
    script = """
import json, os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1], isolation_level=None)
for statement in json.loads(sys.argv[2]):
    connection.execute(statement)
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(path), json.dumps(statements)], check=True)


@pytest.mark.parametrize(
    "statements",
    [
        ("CREATE TABLE notes (body TEXT)",),
        ("PRAGMA journal_mode = WAL", "CREATE TABLE notes (body TEXT)"),
        ("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT)",),
        # Names of the first layout, whose tables an upgrade reads and then drops.
        ("CREATE TABLE events (id INTEGER, name TEXT, at TEXT, body TEXT)",),
        ("CREATE TABLE decisions (scope, key, digest, decision_id, bundle)", "CREATE TABLE n (x)"),
        ("CREATE TABLE tombstones (scope, name)",),
        ("CREATE TABLE events (id INTEGER, scope TEXT, name TEXT, body TEXT)",),
        (
            "CREATE TABLE tombstones (scope, task_id, why)",
            "CREATE TABLE deleted_tasks (title, body)",
        ),
        ("CREATE TABLE tombstones (scope, task_id)", "CREATE TABLE deleted_tasks (title, body)"),
        ("CREATE TABLE a (scope, task_id)", "CREATE VIEW tombstones AS SELECT * FROM a"),
        # The versions a store has, in a file that is none.
        *(
            ("CREATE TABLE tasks (id INTEGER, title TEXT)", f"PRAGMA user_version = {version}")
            for version in (-1, 1, 2, 3, 4)
        ),
        # No table, but the marks of another program.
        ("PRAGMA application_id = 7",),
        ("PRAGMA user_version = 4",),
        ("CREATE VIEW one AS SELECT 1",),
    ],
)
def test_another_programs_file_is_refused_unchanged(tmp_path, statements):
    path = tmp_path / "other.db"
    write(path, *statements)
    before = contents(path)
    with pytest.raises(sqlite3.DatabaseError, match="not a jevdrill store"):
        SQLiteStorage(path)
    assert contents(path) == before


def test_a_later_version_is_refused_unchanged(tmp_path):
    path = tmp_path / "later.db"
    write(path, "CREATE TABLE notes (body TEXT)", "PRAGMA user_version = 99")
    before = contents(path)
    with pytest.raises(ContractError, match="unsupported storage version"):
        SQLiteStorage(path)
    assert contents(path) == before


def test_a_file_that_is_no_database_is_refused_unchanged(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_bytes(b"plain text, longer than the header of a database\n" * 40)
    before = contents(path)
    with pytest.raises(sqlite3.DatabaseError):
        SQLiteStorage(path)
    assert contents(path) == before


def test_another_programs_unfinished_log_is_left(tmp_path):
    """Its last rows are in the log only, which the last connection to close would write back."""
    path = tmp_path / "other.db"
    ended(path, "PRAGMA journal_mode = WAL", "CREATE TABLE notes (body TEXT)")
    before = contents(path)
    assert before["other.db-wal"]
    with pytest.raises(sqlite3.DatabaseError, match="not a jevdrill store"):
        SQLiteStorage(path)
    after = contents(path)
    for name in ("other.db", "other.db-wal"):
        assert after[name] == before[name]


def interrupted(path, *statements, torn=False):
    """Leave the files of a program that ended just before its commit removed the journal.

    With `torn` the first page of the file was not written whole. Returns the file as it was
    before the transaction."""
    journal = path.with_name(path.name + "-journal")
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
        before = path.read_bytes()
        connection.execute("PRAGMA synchronous = OFF")  # The journal is then whole at once.
        connection.execute("BEGIN")
        for statement in statements:
            connection.execute(statement)
        saved = journal.read_bytes()
        connection.execute("COMMIT")
    if torn:
        with open(path, "r+b") as stream:
            stream.seek(100)
            stream.write(bytes(1000))
    assert path.read_bytes() != before
    journal.write_bytes(saved)
    return before


@pytest.mark.parametrize("statement", ["DROP TABLE notes", "CREATE TABLE more (x)"])
@pytest.mark.parametrize("torn", [False, True])
def test_another_programs_unfinished_transaction_is_only_rolled_back(tmp_path, statement, torn):
    """SQLite finishes its own recovery; a file whose only table was being dropped is not empty."""
    path = tmp_path / "other.db"
    write(path, "CREATE TABLE notes (body TEXT)")
    before = interrupted(path, statement, torn=torn)
    with pytest.raises(sqlite3.DatabaseError, match="not a jevdrill store"):
        SQLiteStorage(path)
    assert contents(path) == {"other.db": before}


@pytest.mark.parametrize("torn", [False, True])
def test_a_store_with_an_unfinished_transaction_is_recovered(tmp_path, torn):
    path = tmp_path / "store.db"
    SQLiteStorage(path).commit_decision(SCOPE, "key", canonical_digest(BUNDLE), BUNDLE)
    interrupted(path, "DELETE FROM decisions_v1", "DROP TABLE policy_uses", torn=torn)
    assert usable(path).load_replay(SCOPE, "decision") == BUNDLE


def test_a_closed_file_with_an_empty_journal_gains_no_files(tmp_path):
    path = tmp_path / "other.db"
    write(path, "PRAGMA journal_mode = WAL", "CREATE TABLE notes (body TEXT)")
    (tmp_path / "other.db-journal").touch()
    before = contents(path)
    with pytest.raises(sqlite3.DatabaseError, match="not a jevdrill store"):
        SQLiteStorage(path)
    assert contents(path) == before


def test_a_store_made_during_the_look_is_not_refused(tmp_path, monkeypatch):
    """Another process makes the store after the version is read and before the tables are."""
    path = tmp_path / "new.db"
    write(path, "PRAGMA journal_mode = WAL")
    connect, made = sqlite3.connect, []

    def traced(*arguments, **options):
        connection = connect(*arguments, **options)
        if not made:
            connection.set_trace_callback(make)
        return connection

    def make(statement):
        if "sqlite_master" in statement and not made:
            made.append(None)
            made.append(SQLiteStorage(path))

    monkeypatch.setattr(sqlite3, "connect", traced)
    SQLiteStorage(path)
    assert len(made) == 2


def test_a_file_put_in_place_after_the_look_is_refused(tmp_path, monkeypatch):
    path, other = tmp_path / "new.db", tmp_path / "other.db"
    write(other, "PRAGMA journal_mode = WAL", "CREATE TABLE notes (body TEXT)")
    before = other.read_bytes()
    look = SQLiteStorage._look

    def replaced(store, upgrade):
        look(store, upgrade)
        os.replace(other, path)

    monkeypatch.setattr(SQLiteStorage, "_look", replaced)
    with pytest.raises(sqlite3.DatabaseError, match="not a jevdrill store"):
        SQLiteStorage(path)
    assert path.read_bytes() == before


def test_every_connection_is_given_the_path_itself(tmp_path, monkeypatch):
    """A URI made from a Windows network path has a host in it, which SQLite refuses."""
    path = tmp_path / "store.db"
    SQLiteStorage(path)
    (tmp_path / "store.db-journal").touch()
    connect, given = sqlite3.connect, []

    def record(database, **options):
        given.append((database, options.get("uri", False)))
        return connect(database, **options)

    monkeypatch.setattr(sqlite3, "connect", record)
    SQLiteStorage(path)
    assert set(given) == {(path, False)}


def test_the_listed_tables_are_those_of_a_new_store(tmp_path):
    path = tmp_path / "new.db"
    SQLiteStorage(path)
    with closing(sqlite3.connect(path)) as connection:
        names = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        assert {name for (name,) in names} == CURRENT_TABLES


def usable(path):
    store = SQLiteStorage(path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store.delete_task(SCOPE, "another")["status"] == "deleted"
    return store


@pytest.mark.parametrize("kind", ["missing", "zero bytes", "no table", "log set only"])
def test_a_missing_or_empty_file_becomes_a_store(tmp_path, kind):
    path = tmp_path / "new.db"
    if kind == "zero bytes":
        path.touch()
    elif kind == "no table":
        write(path, "CREATE TABLE t (x)", "DROP TABLE t")
        assert path.stat().st_size
    elif kind == "log set only":  # What a first opening that ended early leaves.
        ended(path, "PRAGMA journal_mode = WAL")
        assert path.stat().st_size
    usable(path)


FIRST_LAYOUT = {
    "decisions": "CREATE TABLE decisions (scope, key, digest, decision_id, bundle)",
    "events": "CREATE TABLE events (scope, event_id, digest, payload)",
    "tombstones": "CREATE TABLE tombstones (scope, task_id)",
    "deleted_tasks": "CREATE TABLE deleted_tasks (scope, task_id)",
}


@pytest.mark.parametrize(
    "tables", [("decisions",), ("events",), ("tombstones",), tuple(FIRST_LAYOUT)]
)
def test_a_store_of_the_first_layout_is_upgraded(tmp_path, tables):
    path = tmp_path / "first.db"
    scope = SQLiteStorage._scope(SCOPE)
    with closing(sqlite3.connect(path)) as connection, connection:
        for name in tables:
            connection.execute(FIRST_LAYOUT[name])
        if "decisions" in tables:
            connection.execute(
                "INSERT INTO decisions VALUES (?,'key','digest','decision',?)",
                (scope, json.dumps(BUNDLE)),
            )
        if "events" in tables:
            connection.execute(
                "INSERT INTO events VALUES (?,'event','digest',?)", (scope, json.dumps(EVENT))
            )
        if "tombstones" in tables:
            connection.execute("INSERT INTO tombstones VALUES (?,'gone')", (scope,))
    store = usable(path)
    assert (store.load_replay(SCOPE, "decision") == BUNDLE) == ("decisions" in tables)
    assert store.is_deleted(SCOPE, "gone") == ("tombstones" in tables)
    with closing(sqlite3.connect(path)) as connection:
        count = connection.execute("SELECT count(*) FROM events_v1").fetchone()[0]
    assert count == ("events" in tables)


def test_a_store_of_the_first_layout_with_an_unfinished_transaction_is_upgraded(tmp_path):
    path = tmp_path / "first.db"
    ended(
        path,
        *FIRST_LAYOUT.values(),
        f"INSERT INTO events VALUES ('{json.dumps(SCOPE)}','event','digest','{json.dumps(EVENT)}')",
        "PRAGMA cache_size = 1",
        "BEGIN",
        "INSERT INTO tombstones WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<200)"
        " SELECT hex(zeroblob(2000)), i FROM n",
    )
    assert os.path.exists(f"{path}-journal")
    usable(path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT count(*) FROM events_v1").fetchone()[0] == 1


LATER = {  # The tables that each version added to the one before it.
    4: (
        "experiment_recovery_blocks",
        "discovery_content_artifacts",
        "shared_record_key",
    ),
    2: (
        "learning_context",
        "learning_evidence",
        "analysis_clock",
        "task_learning_policy",
        "objective_history",
        "learning_dependencies",
        "recovered_discovery_metadata",
        "maintenance_control",
        "artifact_lifecycle",
        "lifecycle_notices",
        "experiment_proposals",
        "experiment_occurrences",
        "experiment_requests",
        "experiment_executions",
        "experiment_clock",
        "policy_records",
        "policy_exposures",
        "policy_uses",
        "policy_studies",
        "experiment_lineage",
        "policy_dependencies",
        "policy_support",
    ),
    1: ("discovery_calls", "discovery_rounds", "discoveries", "discovery_objectives"),
}


def as_version(path, version, unfinished=False):
    """Give a store of the current version the layout of `version`, with or without a log left."""
    statements = [f"PRAGMA user_version = {version}"]
    if version < 4:
        statements += [f"DROP TABLE {name}" for name in LATER[4]]
    if version == 3:
        statements += [
            "DROP TABLE learning_dependencies",
            "CREATE TABLE learning_dependencies (scope TEXT, revision TEXT, source_scope TEXT, task TEXT, objective TEXT, PRIMARY KEY(scope,revision,source_scope,task))",
        ]
    if version < 3:
        statements += [f"DROP TABLE {name}" for name in LATER[2]]
    if version < 2:
        statements += [f"DROP TABLE {name}" for name in LATER[1]]
    (ended if unfinished else write)(path, *statements)
    assert os.path.exists(f"{path}-wal") == unfinished


@pytest.mark.parametrize("version", [1, 2, 3, 4])
@pytest.mark.parametrize("unfinished", [False, True])
def test_a_store_of_each_version_opens(tmp_path, version, unfinished):
    path = tmp_path / "store.db"
    SQLiteStorage(path).commit_decision(SCOPE, "key", canonical_digest(BUNDLE), BUNDLE)
    as_version(path, version, unfinished)
    assert usable(path).load_replay(SCOPE, "decision") == BUNDLE


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege on Windows")
def test_the_log_is_looked_for_beside_the_file_a_link_names(tmp_path):
    (tmp_path / "real").mkdir()
    path = tmp_path / "real" / "other.db"
    ended(path, "PRAGMA journal_mode = WAL", "CREATE TABLE notes (body TEXT)")
    link = tmp_path / "link.db"
    link.symlink_to(path)
    before = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        SQLiteStorage(link)
    assert path.read_bytes() == before
