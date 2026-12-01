"""The compiler download (Consiliency/jevdrill#185), against a stand-in server on 127.0.0.1."""

import hashlib
import http.client
import http.server
import importlib.util
import io
import platform
import re
import socketserver
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "install_contract_compiler", ROOT / "scripts/install_contract_compiler.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

WINDOWS = platform.system() == "Windows"
EXECUTABLE = "baml-cli.exe" if WINDOWS else "baml-cli"
MACHINE = {"AMD64": "x86_64", "arm64": "aarch64"}.get(platform.machine(), platform.machine())
NAME = f"baml-language-0.20.1-{MACHINE}-" + {
    "Linux": "unknown-linux-gnu.tar.gz",
    "Darwin": "apple-darwin.tar.gz",
    "Windows": "pc-windows-msvc.zip",
}.get(platform.system(), "unsupported")
ADDRESS = "https://github.com/boundaryml/baml/releases/download/baml-language-0.20.1/" + NAME


def build_archive(content):
    buffer = io.BytesIO()
    member = "baml-language-0.20.1/bin/" + EXECUTABLE
    if WINDOWS:
        with zipfile.ZipFile(buffer, "w") as file:
            file.writestr(member, content)
    else:
        with tarfile.open(fileobj=buffer, mode="w:gz") as file:
            information = tarfile.TarInfo(member)
            information.size = len(content)
            file.addfile(information, io.BytesIO(content))
    return buffer.getvalue()


COMPILER = b"stand-in compiler"
ARCHIVE = build_archive(COMPILER)
OTHER_ARCHIVE = build_archive(b"another compiler")


class Release(http.server.BaseHTTPRequestHandler):
    """Gives each request for an archive the next answer, and the archive when none is left."""

    def do_GET(self):
        stand_in = self.server.stand_in
        stand_in.requests.append(f"https://{self.headers['Host']}{self.path}")
        body = stand_in.archive
        answer = "archive"
        if self.path.endswith(".sha256"):
            # A release always publishes a checksum that agrees with its own archive.
            body = hashlib.sha256(body).hexdigest().encode()
        elif stand_in.answers:
            answer = stand_in.answers.pop(0)
        if answer == "closed":
            self.close_connection = True
            return
        if isinstance(answer, tuple):
            self.send_response(*answer)
            body = b""
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[: len(body) // 2] if answer == "short" else body)

    def log_message(self, *_):
        pass


class StandIn:
    def __init__(self):
        self.archive = ARCHIVE
        self.answers = []
        self.requests = []
        self.waits = []


@pytest.fixture(autouse=True)
def stand_in(tmp_path, monkeypatch):
    state = StandIn()
    # A plain TCP server: the HTTP one looks up the host's name when it binds.
    with socketserver.TCPServer(("127.0.0.1", 0), Release) as server:
        server.stand_in = state
        port = server.server_address[1]

        class ToStandIn(urllib.request.AbstractHTTPHandler):
            """Connects to the stand-in, whatever host was asked for."""

            def https_open(self, request):
                return self.do_open(
                    lambda _, timeout: http.client.HTTPConnection(
                        "127.0.0.1", port, timeout=timeout
                    ),
                    request,
                )

            https_request = urllib.request.AbstractHTTPHandler.do_request_

        # No other handler: no proxy, and no scheme that could leave 127.0.0.1.
        opener = urllib.request.OpenerDirector()
        for handler in (
            ToStandIn(),
            urllib.request.HTTPErrorProcessor(),
            urllib.request.HTTPDefaultErrorHandler(),
        ):
            opener.add_handler(handler)
        monkeypatch.setattr(urllib.request, "urlopen", opener.open)
        monkeypatch.setattr(time, "sleep", state.waits.append)
        # A hosted runner sets this, and the script appends to the file it names.
        monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "github.env"))
        monkeypatch.setattr(
            installer, "PINS", {NAME: hashlib.sha256(ARCHIVE).hexdigest()}, raising=False
        )
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


# Read before the fixture replaces it.
PINS = getattr(installer, "PINS", {})


def assert_installed(result, tmp_path):
    (executable,) = (tmp_path / "compiler").rglob(EXECUTABLE)
    assert executable.read_bytes() == COMPILER
    assert result == {
        "path": str(executable.resolve()),
        "archive_sha256": hashlib.sha256(ARCHIVE).hexdigest(),
        "version": "0.20.1",
    }
    assert (tmp_path / "github.env").read_text().splitlines() == [
        f"BAML_CLI={executable.resolve()}",
        f"JEVDRILL_PLATFORM={platform.system()}",
    ]


def assert_nothing_installed(tmp_path):
    assert list((tmp_path / "compiler").rglob("*")) == []
    assert not (tmp_path / "github.env").exists()


def test_pinned_archive_installs_with_one_request_and_no_checksum_file(stand_in, tmp_path, capsys):
    result = installer.install(tmp_path / "compiler")
    assert_installed(result, tmp_path)
    assert stand_in.requests == [ADDRESS]
    assert not any(request.endswith(".sha256") for request in stand_in.requests)
    assert stand_in.waits == []
    assert capsys.readouterr() == ("", "")


def test_archive_differing_from_its_pinned_value_is_refused_and_not_retried(stand_in, tmp_path):
    stand_in.archive = OTHER_ARCHIVE
    with pytest.raises(ValueError, match="checksum mismatch") as refused:
        installer.install(tmp_path / "compiler")
    # The alarm names what was pinned and what came.
    assert hashlib.sha256(ARCHIVE).hexdigest() in str(refused.value)
    assert hashlib.sha256(OTHER_ARCHIVE).hexdigest() in str(refused.value)
    assert stand_in.requests == [ADDRESS]
    assert stand_in.waits == []
    assert_nothing_installed(tmp_path)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param((618, "jwt:expired"), "HTTP Error 618: jwt:expired", id="status-618"),
        pytest.param((503, "unavailable"), "HTTP Error 503: unavailable", id="status-503"),
        # Which of these a closed connection gives is the system's choice.
        pytest.param("closed", r"RemoteDisconnected|Connection\w+Error", id="connection-closed"),
        pytest.param("short", "IncompleteRead", id="body-cut-short"),
    ],
)
def test_refused_request_is_tried_again_from_the_start(stand_in, tmp_path, capsys, answer, reason):
    stand_in.answers = [answer]
    result = installer.install(tmp_path / "compiler")
    assert_installed(result, tmp_path)
    assert stand_in.requests == [ADDRESS, ADDRESS]
    assert stand_in.waits == [5]
    output = capsys.readouterr()
    assert output.out == ""
    (line,) = output.err.splitlines()
    assert "try 1 of 3" in line and re.search(reason, line)


def test_refusals_beyond_the_bound_fail_with_the_last_reason(stand_in, tmp_path, capsys):
    stand_in.answers = [(503, "unavailable"), "closed", (618, "jwt:expired")]
    with pytest.raises(OSError, match="618: jwt:expired"):
        installer.install(tmp_path / "compiler")
    assert stand_in.requests == [ADDRESS] * 3
    assert stand_in.waits == [5, 20]
    output = capsys.readouterr()
    assert output.out == ""
    assert [line.split(" refused: ")[0] for line in output.err.splitlines()] == [
        f"compiler download: try {number} of 3" for number in (1, 2, 3)
    ]
    assert_nothing_installed(tmp_path)


def test_archive_without_a_pinned_value_is_refused_before_any_request(
    stand_in, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        installer, "PINS", {"another archive": hashlib.sha256(ARCHIVE).hexdigest()}, raising=False
    )
    with pytest.raises(ValueError, match=re.escape(NAME)):
        installer.install(tmp_path / "compiler")
    assert stand_in.requests == []
    assert_nothing_installed(tmp_path)


def test_pinned_values_are_the_three_hosted_archives():
    assert set(PINS) == {
        "baml-language-0.20.1-aarch64-apple-darwin.tar.gz",
        "baml-language-0.20.1-x86_64-pc-windows-msvc.zip",
        "baml-language-0.20.1-x86_64-unknown-linux-gnu.tar.gz",
    }
    assert all(re.fullmatch("[0-9a-f]{64}", value) for value in PINS.values())


def test_no_workflow_downloads_the_compiler_itself():
    workflows = sorted((ROOT / ".github/workflows").glob("*.y*ml"))
    assert workflows
    for workflow in workflows:
        text = workflow.read_text(encoding="utf-8")
        assert "releases/download" not in text, workflow.name
        assert "urllib" not in text, workflow.name
    contracts = yaml.safe_load(
        (ROOT / ".github/workflows/contracts.yml").read_text(encoding="utf-8")
    )
    (step,) = (
        step
        for step in contracts["jobs"]["platform"]["steps"]
        if step.get("name") == "Install checksum-verified compiler"
    )
    assert step["shell"] == "bash"
    assert step["run"].split() == [
        "uv",
        "run",
        "python",
        "scripts/install_contract_compiler.py",
        "--directory",
        '"$RUNNER_TEMP/jevdrill-compiler"',
    ]
