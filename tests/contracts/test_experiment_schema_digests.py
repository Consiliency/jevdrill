"""The list of the experiment schemas' sha256 digests, checked against the schema files."""

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIST = ROOT / "tests/contracts/experiment-schema-digests.json"
# Every file under schemas/ whose name holds "Experiment".
NAMES = sorted(path.name for path in (ROOT / "schemas").iterdir() if "Experiment" in path.name)


def lf_bytes(path):
    """A file's bytes with CRLF line endings read as LF, so line endings change no digest."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def listed():
    return json.loads(lf_bytes(LIST))


def test_list_names_each_experiment_schema_and_nothing_else():
    assert NAMES
    assert sorted(listed()) == NAMES


def test_list_is_written_in_one_form():
    assert lf_bytes(LIST).decode("ascii") == json.dumps(listed(), indent=2, sort_keys=True) + "\n"


@pytest.mark.parametrize("name", NAMES)
def test_listed_digest_is_of_the_schema_file(name):
    assert listed()[name] == hashlib.sha256(lf_bytes(ROOT / "schemas" / name)).hexdigest()
