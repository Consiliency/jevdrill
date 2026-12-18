"""Neither SDK-first nor product-first imports may record development arguments."""

import json
import os
import socket
import subprocess
import sys

# Synthetic: neither text is anywhere else in the repository.
KEY = "synthetic-profiling-control-credential"
PROMPT = "synthetic profiling control prompt"

# Loads BAML before the product, as a host may.
BAML_FIRST = "import os, baml_sdk\n"

# Passes the key as the product's completion call does. Nothing listens on the address.
CALL = """
import os, sys
import jevdrill.integrations.development as development

key, prompt, url = sys.argv[1:]
try:
    development.development_observed_completion(
        prompt, "synthetic-local", key, url, 5000, 16, "implementation"
    )
    outcome = "returned"
except development.BamlError:
    outcome = "failed"
"""

# A runner whose host credential counts its reads and supplies no key, and how it answers.
RUNNER = """
import os, sys
from pathlib import Path
from time import monotonic
from jevdrill.contracts import ContractError
from jevdrill.integrations.development import DevelopmentModel, DevelopmentRunner
from jevdrill.integrations.experiments import RestrictedContainerRunner

key, prompt, url = sys.argv[1:]
reads = []

def credential():
    reads.append(1)
    return ""

runner = DevelopmentRunner(
    Path("worker.sqlite3"),
    models={},
    cases={},
    container=RestrictedContainerRunner("sha256:" + "1" * 64),
    credential=credential,
    authorize=lambda record: False,
    base_url=url,
)
model = DevelopmentModel("synthetic-local", 100, 16, "0", "0", "1", 0, 1)

def answer(call):
    try:
        call()
    except ContractError as error:
        return str(error)
    return "returned"

def complete():
    runner._complete(prompt, model, monotonic() + 5)
"""

REPORT = """
import json
print(json.dumps({"outcome": outcome, "reads": len(locals().get("reads", [])),
                  "profile": os.environ.get("BAML_PROFILE")}))
"""


def child(source, cwd, **values):
    """Run `source` in a fresh interpreter in `cwd`; of BAML's variables it gets only `values`."""
    cwd.mkdir(exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("BAML_", "BOUNDARY_", "JEVDRILL_BAML_"))
        and not name.upper().endswith("_PROXY")
        and not name.upper().endswith("_API_KEY")
    }
    # The port is held, and not listened on, while the child runs: a connection is refused.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{held.getsockname()[1]}"
        env.update(
            BAML_HOME=str(cwd / "recording-home"),
            BOUNDARY_API_URL=url,
            HOME=str(cwd),
            USERPROFILE=str(cwd),
        )
        result = subprocess.run(
            [sys.executable, "-c", source + REPORT, KEY, PROMPT, url],
            cwd=cwd,
            env=env | values,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def assert_no_recordings(directory):
    assert not (directory / ".baml").exists()
    assert not (directory / "recording-home" / "btel").exists()
    for root, folders, files in directory.walk():
        assert ".baml" not in folders
        for name in files:
            data = (root / name).read_bytes()
            assert KEY.encode() not in data and PROMPT.encode() not in data, name


def test_importing_the_product_creates_no_profile_directory(tmp_path):
    """Importing the product turns the profiler off and creates nothing."""
    report = child(
        "import os\nimport jevdrill.integrations.development\noutcome = 'imported'\n", tmp_path
    )
    assert report["profile"] == "0"
    assert_no_recordings(tmp_path)


def test_a_completion_call_leaves_no_argument_on_disk(tmp_path):
    """A completion call leaves neither its credential nor its prompt on disk."""
    assert child(CALL, tmp_path)["outcome"] == "failed"
    assert_no_recordings(tmp_path)


def test_a_request_for_profiling_is_overridden(tmp_path):
    """The same holds when the environment asks for profiling."""
    report = child(CALL, tmp_path, BAML_PROFILE="1")
    assert (report["outcome"], report["profile"]) == ("failed", "0")
    assert_no_recordings(tmp_path)


def test_sdk_imported_first_cannot_enable_recording(tmp_path):
    # The key is synthetic and Boundary can only reach the held loopback port.
    for name, values in (
        ("unset", {}),
        ("blank", {"JEVDRILL_BAML_TELEMETRY": ""}),
        (
            "high",
            {
                "BAML_TELEMETRY": "high",
                "JEVDRILL_BAML_TELEMETRY": "high",
                "BOUNDARY_API_KEY": "synthetic-boundary-key",
            },
        ),
    ):
        assert child(BAML_FIRST + CALL, tmp_path / name, **values)["outcome"] == "failed"
        assert_no_recordings(tmp_path / name)


def test_the_key_call_is_refused_when_baml_was_loaded_first(tmp_path):
    """With BAML loaded first no credential is read and no argument stored, whatever was set."""
    calls = "outcome = [answer(lambda: runner.run({})), answer(complete)]\n"
    for name, then, values in (
        ("unset", "", {}),
        ("set-after", "os.environ['BAML_PROFILE'] = '0'\n", {}),
        ("set-before", "", {"BAML_PROFILE": "0"}),
    ):
        report = child(BAML_FIRST + then + RUNNER + calls, tmp_path / name, **values)
        assert report["outcome"] == ["development_profiling_not_known_off"] * 2, name
        assert report["reads"] == 0, name
        assert_no_recordings(tmp_path / name)


def test_the_key_call_is_allowed_when_the_product_is_imported_first(tmp_path):
    """With the product imported first, the call goes on to read the credential."""
    for name, values in (("unset", {}), ("asked-for", {"BAML_PROFILE": "1"})):
        report = child(RUNNER + "outcome = answer(complete)\n", tmp_path / name, **values)
        assert report["outcome"] == "development_credential_or_deadline_unavailable", name
        assert (report["reads"], report["profile"]) == (1, "0"), name
        assert_no_recordings(tmp_path / name)
