"""No test server looks up a host name when it starts (Consiliency/jevdrill#62)."""

import http.client
import http.server
import re
import socket
import threading
from pathlib import Path

import pytest

from tests.loopback import LoopbackHTTPServer, ThreadingLoopbackHTTPServer

TESTS = Path(__file__).resolve().parents[1]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(204)
        self.end_headers()


@pytest.mark.parametrize("server_class", [LoopbackHTTPServer, ThreadingLoopbackHTTPServer])
def test_a_loopback_server_starts_and_answers_without_a_name_lookup(monkeypatch, server_class):
    def lookup(*_):
        raise AssertionError("a host name was looked up")

    monkeypatch.setattr(socket, "getfqdn", lookup)
    monkeypatch.setattr(socket, "gethostbyaddr", lookup)
    with server_class(("127.0.0.1", 0), Handler) as server:
        assert server.server_name == "127.0.0.1"
        assert server.server_port == server.server_address[1] != 0
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
            connection.request("GET", "/")
            assert connection.getresponse().status == 204
            connection.close()
        finally:
            server.shutdown()
            thread.join()


def test_every_test_that_starts_an_http_server_uses_these():
    starts = re.compile(r"\b(?:Threading)?HTTPServer\(")
    assert [
        path.relative_to(TESTS).as_posix()
        for path in sorted(TESTS.rglob("*.py"))
        if starts.search(path.read_text(encoding="utf-8"))
    ] == []
