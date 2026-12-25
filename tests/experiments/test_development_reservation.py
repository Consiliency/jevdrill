"""A control for one EXPERIMENT plan row: the reservation is stored before the request is sent.

The stand-in provider listens on an explicit 127.0.0.1 address. When a request arrives, and
before it answers, it reads the judge's store on a new connection. The key is synthetic, nothing
goes through a command line, and no request leaves the runner.
"""

import json
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from uuid import uuid4

import pytest

from jevdrill.integrations.development import DevelopmentJudge
from tests.loopback import ThreadingLoopbackHTTPServer

CALLS = {
    "judge": lambda service: service.judge(
        "synthetic task", ({"candidate_id": "one"},), time.monotonic() + 30
    ),
    "observe_option": lambda service: service.observe_option(
        "synthetic task", "option", "0" * 64, "offered", time.monotonic() + 30
    ),
}


def stored(path):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        count, reserved = db.execute(
            "SELECT COUNT(*),SUM(reservation) FROM judgment_calls"
        ).fetchone()
        states = [
            json.loads(row[0])["state"] for row in db.execute("SELECT payload FROM judgment_calls")
        ]
    return count, reserved, states


@pytest.fixture
def reservation(tmp_path):
    path = tmp_path / "judgments.db"
    state = {"requests": [], "arrival": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            state["requests"].append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            try:
                state["arrival"].append(stored(path))
            except sqlite3.Error as error:
                state["arrival"].append((f"store unreadable: {error}", None, []))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "model": "jev-1.13.0",
                        "answers": {"result": {"type": "noul", "noul": 0.9}},
                        "usage": {"input_tokens": 100, "output_tokens": 1},
                    }
                ).encode()
            )

    server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service = DevelopmentJudge(
        path,
        scope={
            "project_id": str(uuid4()),
            "workspace_id": str(uuid4()),
            "producer": "public-study",
            "operation": "discover",
        },
        authorization_revision="synthetic-new-grant",
        max_calls=2,
        total_spend_microusd=5506,
        deadline_ms=int(time.time() * 1000) + 60000,
        credential=lambda: "synthetic-secret",
        authorize=lambda scope: True,
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
    )
    yield service, state
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()


@pytest.mark.parametrize("call", CALLS)
def test_the_reservation_is_stored_when_the_request_arrives(reservation, call):
    service, state = reservation
    CALLS[call](service)
    # What the stand-in read when the request arrived, before it answered.
    assert len(state["arrival"]) == 1
    count, reserved, states = state["arrival"][0]
    assert (count, reserved) == (1, 2753)
    assert len(states) == 1 and states[0] != "completed"
    # After the call.
    assert len(state["requests"]) == 1
    count, _, states = stored(service.path)
    assert count == 1 and states == ["completed"]
