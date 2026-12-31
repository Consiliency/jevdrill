"""The sender of both provider addresses and the operator's setting for the US one, against
loopback stand-ins only."""

import datetime
import hashlib
import ipaddress
import json
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import uuid
from decimal import Decimal
from http.server import BaseHTTPRequestHandler

import pytest
from baml_bridge.errors import BamlError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import baml_sdk as sdk
from jevdrill import cli
from jevdrill.application import Application
from jevdrill.contracts import ContractError
from jevdrill.discovery import initial_state, next_question
from jevdrill.integrations import jev
from jevdrill.integrations.development import DevelopmentJudge
from jevdrill.integrations.jev import DiscoveryJevAdapter, JevAdapter
from jevdrill.storage import SQLiteStorage
from tests.application.test_discovery_application import linked
from tests.application.test_route_integration import policy
from tests.integrations.test_jev_fixed_version import (
    CANDIDATE,
    ENDED,
    FIXED,
    HOLD,
    KEY,
    NAMES,
    REPLY,
    discover_scope,
    reachable,
    route_inputs,
)
from tests.loopback import ThreadingLoopbackHTTPServer

SETTING = "JEVDRILL_JEV_ADDRESS"
RATES = {
    "revision": "synthetic-rates",
    "currency": "USD",
    "input_rate": "0.001",
    "output_rate": "0",
    "verified_at": "2026-01-01T00:00:00Z",
    "expires_at": "2099-01-01T00:00:00Z",
    "subscription_multiplier": None,
}


def answered(value, **more):
    return {"model": "jev-9.9.9", "answers": {"result": value}, "usage": {"input_tokens": 7}} | more


YES = answered({"type": "noul", "noul": 0.9})


class StandIn:
    """One provider address. It keeps what it was sent and gives the reply that a test sets."""

    def __init__(self, context=None):
        self.requests, self.status, self.reply, self.headers = [], 200, YES, {}
        self.mode, self.release = "answer", threading.Event()
        self.left = threading.Event()  # A client went away before it had its reply.
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self):
                sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stand_in.requests.append((self.command, self.path, dict(self.headers), sent))
                try:
                    self.give(" ".join(self.headers.values()))
                except OSError:
                    stand_in.left.set()

            def give(self, sent):
                if stand_in.mode == "drop":
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if stand_in.mode == "hold":
                    stand_in.release.wait(HOLD)
                reply = stand_in.reply
                if reply == "repeat":
                    reply = json.dumps({"detail": f"{REPLY} refused {sent}"})
                text = reply if isinstance(reply, str) else json.dumps(reply)
                self.send_response(stand_in.status)
                for name, value in stand_in.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                if stand_in.mode == "trickle":
                    # Never silent for long, so a limit on each read alone would not end this.
                    while not stand_in.release.wait(0.1):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                self.wfile.write(text.encode())

            do_GET = do_POST = do_HEAD = answer

        self.server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
        if context is not None:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()

    @property
    def bodies(self):
        return [json.loads(sent) for _, _, _, sent in self.requests]

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@pytest.fixture
def addresses(monkeypatch):
    normal, us, elsewhere, baml = StandIn(), StandIn(), StandIn(), StandIn()
    monkeypatch.setenv("JEVDRILL_TEST_URL", baml.url)
    monkeypatch.setenv("TYPESAFE_API_KEY", KEY)
    monkeypatch.delenv(SETTING, raising=False)
    monkeypatch.setattr(jev, "JEV_BASE_URL", normal.url)
    monkeypatch.setattr(jev, "JEV_US_BASE_URL", us.url)
    yield {"default": normal, "us": us, "elsewhere": elsewhere, "baml": baml}
    for stand_in in (normal, us, elsewhere, baml):
        stand_in.close()


@pytest.fixture
def us(addresses, monkeypatch):
    """The setting is on; nothing may reach any other address."""
    monkeypatch.setenv(SETTING, "us")
    yield addresses["us"]
    assert not addresses["default"].requests and not addresses["elsewhere"].requests


def judge(name, seconds=30, on_event=None, **options):
    adapter = JevAdapter(policy() | {"model_revision": name}, on_event, **options)
    return adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + seconds)


def observe(discovery_inputs, name, seconds=30, on_event=None, **options):
    adapter = DiscoveryJevAdapter(
        discovery_inputs["judgment_policy"] | {"model_revision": name}, on_event, **options
    )
    question = next_question(initial_state(discovery_inputs, discovery_inputs["limits"]))
    option = question["options"][0]
    task, offered, _ = adapter.prepare_option("objective", "context", question, option)
    record = adapter.observe_option(
        task,
        offered,
        question["question_digest"],
        option["option_id"],
        time.monotonic() + seconds,
    )
    return record


def ask_baml(discovery_inputs, addresses, operation, name, on_event=None):
    """The same request through a function that BAML generated, which the adapters do not use."""
    task, offered = "synthetic", json.dumps(CANDIDATE, sort_keys=True)
    if operation == "discovery":
        adapter = DiscoveryJevAdapter(discovery_inputs["judgment_policy"])
        question = next_question(initial_state(discovery_inputs, discovery_inputs["limits"]))
        task, offered, _ = adapter.prepare_option(
            "objective", "context", question, question["options"][0]
        )
    if name == FIXED:
        call = {
            "routing": sdk.development_task_judgment_sync,
            "discovery": sdk.development_discovery_judgment_sync,
        }[operation]
        return call(task, offered, name, KEY, addresses["baml"].url, 30_000, on_event)
    call = {
        "routing": sdk.MockObserveCandidate_sync,
        "discovery": sdk.MockObserveDiscoveryOption_sync,
    }[operation]
    return call(task, offered, 30_000, on_event)


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("usable", [True, False])
def test_a_host_may_replace_the_functions_of_the_normal_address(
    tmp_path, addresses, discovery_inputs, monkeypatch, usable
):
    """A host's test puts BAML's loopback functions in the place of these two names."""
    monkeypatch.setattr(jev, "JudgeCandidate", sdk.MockObserveCandidate_sync)
    monkeypatch.setattr(jev, "ObserveDiscoveryOption", sdk.MockObserveDiscoveryOption_sync)
    if not usable:
        monkeypatch.setenv("JEVDRILL_TEST_URL", "")
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    routed = app.route(route_inputs("jev-latest"))["status"]
    found = app.discover(discovery_inputs)["status"]
    if usable:
        assert (routed, found) == ("ready", "selected_guidance")
        assert len(addresses["baml"].requests) > 1
    else:
        assert (routed, found) == ("routing_failed", "discovery_failed")
        assert not addresses["baml"].requests
    assert not addresses["default"].requests and not addresses["us"].requests


def test_the_us_address_is_the_documented_one():
    assert jev.JEV_US_BASE_URL == "https://api.us.typesafe.ai/v1"


# Where requests go, and what they hold


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("operation", ["routing", "discovery"])
def test_both_addresses_get_the_request_that_baml_would_send(
    addresses, discovery_inputs, operation, name
):
    def call(address):
        if operation == "routing":
            return judge(name, jev_address=address)
        return observe(discovery_inputs, name, jev_address=address)

    ask_baml(discovery_inputs, addresses, operation, name)
    ((command, path, headers, sent),) = addresses["baml"].requests
    lowered = {key.lower(): value for key, value in headers.items()}
    assert (command, path) == ("POST", "/v1/systemone")
    assert json.loads(sent)["model"] == name
    records = []
    for address in ("default", "us"):
        record = call(address)
        records.append({key: record[key] for key in record if key != "measurements"})
        ((our_command, our_path, our_headers, our_sent),) = addresses[address].requests
        assert (our_command, our_path, our_sent) == (command, path, sent)
        our_lowered = {key.lower(): value for key, value in our_headers.items()}
        assert our_lowered["content-type"] == lowered["content-type"]
        assert our_lowered["authorization"] == "Bearer " + KEY
        if name == FIXED:
            assert our_lowered["authorization"] == lowered["authorization"]
    assert records[0] == records[1]


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("name", NAMES)
def test_route_and_discover_use_the_us_address_alone(tmp_path, us, discovery_inputs, name):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    assert app.route(route_inputs(name))["status"] == "ready"
    routed = len(us.requests)
    discovery_inputs["judgment_policy"]["model_revision"] = name
    assert app.discover(discovery_inputs)["status"] == "selected_guidance"
    assert routed == 1 and len(us.requests) > 1
    assert {body["model"] for body in us.bodies} == {name}


def test_the_setting_can_be_an_argument_of_the_application(tmp_path, addresses):
    app = Application(SQLiteStorage(tmp_path / "route.db"), jev_address="us")
    assert app.route(route_inputs(FIXED))["status"] == "ready"
    assert len(addresses["us"].requests) == 1 and not addresses["default"].requests


@pytest.mark.parametrize("value", [None, "default"])
def test_off_uses_the_normal_address_alone(
    addresses, discovery_inputs, processes, monkeypatch, value
):
    if value is not None:
        monkeypatch.setenv(SETTING, value)
    for name in NAMES:
        judge(name)
        observe(discovery_inputs, name)
    assert len(addresses["default"].requests) == len(processes) == 4
    assert not addresses["us"].requests and not addresses["elsewhere"].requests


@pytest.mark.parametrize("value", ["", "US", "eu", " us", "https://api.us.typesafe.ai/v1"])
def test_any_other_value_stops_both_commands(
    tmp_path, addresses, discovery_inputs, monkeypatch, value
):
    monkeypatch.setenv(SETTING, value)
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    calls = (
        lambda: app.route(route_inputs(FIXED)),
        lambda: app.discover(discovery_inputs),
        lambda: judge(FIXED),
        lambda: observe(discovery_inputs, FIXED),
    )
    for call in calls:
        with pytest.raises(ContractError, match=SETTING):
            call()
    assert not any(stand_in.requests for stand_in in addresses.values())
    # A command that asks no provider still works.
    assert app.inspect_discovery(discover_scope(discovery_inputs), str(uuid.uuid4())) is None


@pytest.mark.parametrize("command", ["route", "discover"])
def test_the_command_line_names_the_setting_and_not_its_value(
    tmp_path, addresses, discovery_inputs, monkeypatch, command
):
    payload = route_inputs(FIXED) if command == "route" else discovery_inputs
    # Without a credential this process could send nothing, whatever it did with the setting.
    environment = {key: text for key, text in os.environ.items() if key != "TYPESAFE_API_KEY"}

    def run(value, document):
        return subprocess.run(
            [sys.executable, "-m", "jevdrill.cli", "--storage", str(tmp_path / "r.db"), command],
            input=json.dumps(document).encode(),
            capture_output=True,
            env=environment | {SETTING: value},
            timeout=30,
            check=False,
        )

    wrong = run("VALUE-SENTINEL", payload)
    assert wrong.returncode == 2
    invalid = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}
    assert json.loads(wrong.stdout) == invalid
    assert wrong.stderr.decode().splitlines() == [f"jevdrill: {jev.JEV_ADDRESS_REFUSAL}"]
    assert SETTING in jev.JEV_ADDRESS_REFUSAL
    # Any other refusal writes nothing there, as before.
    other = run("us", {})
    assert other.returncode == 2 and json.loads(other.stdout) == invalid and other.stderr == b""


def test_the_command_line_knows_the_words_of_the_refusal():
    assert cli.JEV_ADDRESS_REFUSAL == jev.JEV_ADDRESS_REFUSAL


@pytest.mark.parametrize("given, named", [("us", "default"), ("default", "us")])
def test_two_different_choices_are_refused(tmp_path, addresses, monkeypatch, given, named):
    monkeypatch.setenv(SETTING, named)
    app = Application(SQLiteStorage(tmp_path / "route.db"), jev_address=given)
    with pytest.raises(ContractError, match=SETTING):
        app.route(route_inputs(FIXED))
    assert not any(stand_in.requests for stand_in in addresses.values())


def test_injected_judges_are_refused_while_it_is_on(
    tmp_path, us, discovery_inputs, discovery_observer
):
    class Silent:
        def judge(self, *args):
            raise AssertionError("an injected judge was asked")

    for number, judgments in enumerate((Silent(), JevAdapter(policy()))):
        app = Application(SQLiteStorage(tmp_path / f"{number}.db"), judgments=judgments)
        assert app.route(route_inputs("jev-latest"))["status"] != "ready"
    app = Application(SQLiteStorage(tmp_path / "d.db"), discovery_judgments=discovery_observer)
    assert app.discover(discovery_inputs)["status"] == "discovery_failed"
    assert not discovery_observer.calls and not us.requests


def test_the_judge_of_a_study_is_refused_while_it_is_on(tmp_path, us):
    def refuse(*args):
        raise AssertionError("the judge of a study was asked")

    study = DevelopmentJudge(
        tmp_path / "judgments.db",
        scope={
            "project_id": str(uuid.uuid4()),
            "workspace_id": str(uuid.uuid4()),
            "producer": "public-study",
            "operation": "route",
        },
        authorization_revision="synthetic",
        max_calls=2,
        total_spend_microusd=5506,
        deadline_ms=int(time.time() * 1000) + 60000,
        credential=refuse,
        authorize=refuse,
    )
    app = Application(SQLiteStorage(tmp_path / "route.db"), judgments=study)
    assert app.route(route_inputs(study.model_revision))["status"] != "ready"
    assert not us.requests


# Reuse


@pytest.mark.parametrize("first, second", [("default", "us"), ("us", "default")])
def test_a_stored_route_is_not_reused_for_the_other_address(
    tmp_path, addresses, monkeypatch, first, second
):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    monkeypatch.setenv(SETTING, first)
    original = app.route(route_inputs(FIXED, "one"))
    again = app.route(route_inputs(FIXED, "two"))
    assert again["details"]["reused_decision_id"] == original["details"]["routing_decision_id"]
    assert len(addresses[first].requests) == 1
    monkeypatch.setenv(SETTING, second)
    other = app.route(route_inputs(FIXED, "three"))
    assert other["details"]["reused_decision_id"] is None
    assert len(addresses[second].requests) == 1


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("first, second", [("default", "us"), ("us", "default")])
def test_a_stored_discovery_is_not_reused_for_the_other_address(
    tmp_path, addresses, discovery_inputs, monkeypatch, first, second
):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    monkeypatch.setenv(SETTING, first)
    original = app.discover(discovery_inputs)
    assert addresses[first].requests and app.discover(discovery_inputs) == original
    monkeypatch.setenv(SETTING, second)
    with pytest.raises(ContractError, match="discovery idempotency conflict"):
        app.discover(discovery_inputs)
    assert not addresses[second].requests
    discovery_inputs["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key="other")
    other = app.discover(discovery_inputs)
    assert other["details"]["discovery_id"] != original["details"]["discovery_id"]
    assert addresses[second].requests


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("first, second", [("default", "us"), ("us", "default")])
def test_a_route_accepts_a_linked_discovery_of_the_other_address(
    tmp_path, addresses, discovery_inputs, monkeypatch, first, second
):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    monkeypatch.setenv(SETTING, first)
    wrapper = linked(discovery_inputs, app.discover(discovery_inputs))
    wrapper["route_inputs"]["judgment_policy"] = policy()
    wrapper["route_inputs"]["inventory"]["candidates"][0]["quality_sufficient"] = None
    monkeypatch.setenv(SETTING, second)
    result = app.route(wrapper)
    assert result["status"] == "ready"
    assert result["details"]["discovery_ref"] == wrapper["discovery_ref"]
    assert addresses[second].requests


# The price


@pytest.mark.parametrize("name", NAMES)
def test_the_us_price_counts_against_a_ceiling(us, discovery_inputs, name):
    size = len(
        jev.development_task_request_shape(
            "synthetic", json.dumps(CANDIDATE, sort_keys=True), name
        ).encode()
    )
    normal = Decimal(size) * Decimal(RATES["input_rate"])

    def check(amount, address):
        ceiling = {"amount": str(amount), "currency": "USD"}
        named = policy() | {"model_revision": name, "rates": RATES, "spending_ceiling": ceiling}
        JevAdapter(named, jev_address=address).check_batch("synthetic", (CANDIDATE,))

    check(normal * Decimal("1.1"), "us")
    with pytest.raises(ContractError, match="spend budget"):
        check(normal * Decimal("1.0999"), "us")

    named = discovery_inputs["judgment_policy"] | {"model_revision": name, "rates": RATES}
    question = next_question(initial_state(discovery_inputs, discovery_inputs["limits"]))
    adapter = DiscoveryJevAdapter(named)
    _, _, allowance = adapter.prepare_option(
        "objective", "context", question, question["options"][0]
    )
    normal = Decimal(allowance["input_tokens"]) * Decimal(RATES["input_rate"])
    assert Decimal(allowance["reserved_spend"]) == normal * Decimal("1.1")


# The same answers, usage and failures as from BAML's own call


def counts(events):
    return [
        event.model_dump(exclude={"invocation_id", "duration_ms", "first_output_ms"})
        for event in events
    ]


def outcome(address, name, discovery_inputs):
    events = []
    try:
        record = judge(name, on_event=events.append, jev_address=address)
        routed = record["judgments"]["a"]
    except ContractError as error:
        assert str(error) == "provider judgment failed"
        routed = str(error.__cause__)
    observed = observe(discovery_inputs, name, on_event=events.append, jev_address=address)
    return routed, list(observed["judgments"].values()), counts(events)


def outcome_of_baml(addresses, name, discovery_inputs):
    events, results = [], []
    for operation in ("routing", "discovery"):
        try:
            results.append(ask_baml(discovery_inputs, addresses, operation, name, events.append))
        except BamlError as error:
            results.append(type(error.value).__name__)
    routed, observed = results
    # A discovery record keeps no kind of failure, only that there is no answer.
    return routed, [observed] if type(observed) is bool else [], counts(events)


NOUL = {"type": "noul", "noul": 0.9}
REPLIES = {
    **{f"score {score}": answered(NOUL | {"noul": score}) for score in (0, 0.49, 0.5, 0.51, 1)},
    "score below the range": answered(NOUL | {"noul": -0.01}),
    "score above the range": answered(NOUL | {"noul": 1.01}),
    "score as text": answered(NOUL | {"noul": "0.9"}),
    "score true": answered(NOUL | {"noul": True}),
    "score null": answered(NOUL | {"noul": None}),
    "score a list": answered(NOUL | {"noul": [0.9]}),
    "no score": answered({"type": "noul"}),
    "another type": answered({"type": "choice", "noul": 0.9}),
    "no type": answered({"noul": 0.9}),
    "more fields": answered(NOUL | {"more": {"a": 1}}, more=[1]),
    "answer null": answered(None),
    "another question": {"answers": {"other": NOUL}, "usage": {"input_tokens": 7}},
    "two questions": {"answers": {"result": NOUL, "other": NOUL}},
    "two questions, one bad": {"answers": {"result": NOUL, "other": 1}},
    "no answers": {"model": "m", "usage": {"input_tokens": 7}},
    "answers null": {"answers": None, "usage": {"input_tokens": 7}},
    "answers a list": {"answers": [NOUL], "usage": {"input_tokens": 7}},
    "no model": {"answers": {"result": NOUL}},
    "no usage": {"answers": {"result": NOUL}, "usage": None},
    "empty usage": answered(NOUL, usage={}),
    "both counts": answered(NOUL, usage={"input_tokens": 5, "output_tokens": 0}),
    "a count below zero": answered(NOUL, usage={"input_tokens": 5, "output_tokens": -1}),
    "a count as text": answered(NOUL, usage={"input_tokens": "5"}),
    "a count true": answered(NOUL, usage={"input_tokens": True}),
    "a count with a point": answered(NOUL, usage={"input_tokens": 5.5, "output_tokens": 5.0}),
    "a very large count": answered(NOUL, usage={"input_tokens": 2**53}),
    "usage a list": answered(NOUL, usage=[1]),
    "usage as text": answered(NOUL, usage="5"),
    "empty": "",
    "not JSON": "synthetic",
    "cut off": json.dumps(YES)[:-3],
    "a list": "[]",
    "null": "null",
    "infinity": '{"answers": {"result": {"type": "noul", "noul": 1}}, "more": Infinity}',
    "a number that is none": '{"answers": {"result": {"type": "noul", "noul": NaN}}}',
}


@pytest.mark.parametrize("reply", REPLIES.values(), ids=REPLIES)
def test_a_reply_means_the_same_as_to_baml(addresses, discovery_inputs, reply):
    for stand_in in addresses.values():
        stand_in.reply = reply
    for name in NAMES:
        expected = outcome_of_baml(addresses, name, discovery_inputs)
        for address in ("default", "us"):
            assert outcome(address, name, discovery_inputs) == expected
    assert [len(addresses[to].requests) for to in ("baml", "default", "us")] == [4, 4, 4]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 409, 422, 429, 500, 502, 503, 529])
def test_a_refusal_means_the_same_as_to_baml(addresses, discovery_inputs, status):
    for stand_in in addresses.values():
        stand_in.status, stand_in.reply = status, "repeat"
    for name in NAMES:
        expected = outcome_of_baml(addresses, name, discovery_inputs)
        assert isinstance(expected[0], str)
        for address in ("default", "us"):
            assert outcome(address, name, discovery_inputs) == expected
    # One request for each call: nothing is tried again.
    assert [len(addresses[to].requests) for to in ("default", "us")] == [4, 4]


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": False},
        {"cloud_allowed": False},
        {"max_calls": 0},
        {"max_input_tokens": 10},
        {"token_counter_revision": "other"},
        {"model_revision": "jev-1.14.0"},
        {"function_revision": "JudgeCandidate-v1"},
        {"spending_ceiling": {"amount": "1", "currency": "USD"}},
    ],
)
def test_bounds_and_authority_refuse_alike(addresses, change):
    refusals = []
    for address in ("default", "us"):
        adapter = JevAdapter(policy() | change, jev_address=address)
        with pytest.raises(ContractError) as refused:
            adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
        refusals.append(str(refused.value))
    assert refusals[0] == refusals[1]
    assert not any(stand_in.requests for stand_in in addresses.values())


# Nowhere else, one attempt, and an end


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("status", range(300, 309))
def test_a_redirect_is_a_failure_and_sends_nothing_on(
    us, addresses, discovery_inputs, status, name
):
    us.status = status
    for target in (addresses["elsewhere"], addresses["default"], us):
        us.requests.clear()
        us.headers = {"Location": target.url + "/systemone"}
        with pytest.raises(ContractError, match="^provider judgment failed$"):
            judge(name)
        assert observe(discovery_inputs, name)["judgments"] == {}
        assert len(us.requests) == 2


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("status", range(300, 309))
def test_a_redirect_of_the_normal_address_is_a_failure_and_sends_nothing_on(
    addresses, discovery_inputs, status, name
):
    normal = addresses["default"]
    normal.status = status
    normal.headers = {"Location": addresses["elsewhere"].url + "/systemone"}
    with pytest.raises(ContractError, match="^provider judgment failed$") as failed:
        judge(name)
    assert str(failed.value.__cause__) == "InvalidRequest"
    record = observe(discovery_inputs, name)
    assert record["judgments"] == {} and len(normal.requests) == 2
    assert not addresses["elsewhere"].requests and not addresses["us"].requests
    normal.status, normal.headers = 200, {}
    assert judge(name)["judgments"] == {"a": True}
    assert list(observe(discovery_inputs, name)["judgments"].values()) == [True]


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("status", [302, 307, 308])
def test_route_and_discover_follow_no_redirect(tmp_path, addresses, discovery_inputs, status, name):
    normal = addresses["default"]
    normal.status = status
    normal.headers = {"Location": addresses["elsewhere"].url + "/systemone"}
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    assert app.route(route_inputs(name))["status"] == "routing_failed"
    assert len(normal.requests) == 1
    discovery_inputs["judgment_policy"]["model_revision"] = name
    assert app.discover(discovery_inputs)["status"] != "selected_guidance"
    assert len(normal.requests) > 1
    assert not addresses["elsewhere"].requests and not addresses["us"].requests


@pytest.mark.parametrize("mode", ["drop", "refused"])
def test_a_failure_tries_nothing_else(tmp_path, us, discovery_inputs, monkeypatch, mode):
    us.mode = mode
    if mode == "refused":
        with socket.create_server(("127.0.0.1", 0)) as closed:
            port = closed.getsockname()[1]
        monkeypatch.setattr(jev, "JEV_US_BASE_URL", f"http://127.0.0.1:{port}/v1")
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    assert app.route(route_inputs(FIXED))["status"] != "ready"
    assert len(us.requests) == (1 if mode == "drop" else 0)
    with pytest.raises(ContractError) as failed:
        judge(FIXED)
    assert str(failed.value.__cause__) == "NetworkFailure"


@pytest.mark.parametrize("address", ["default", "us"])
@pytest.mark.parametrize("status", [201, 202, 206])
def test_only_status_200_is_an_answer(addresses, discovery_inputs, address, status):
    addresses[address].status = status
    for name in NAMES:
        assert outcome(address, name, discovery_inputs) == ("NetworkFailure", [], [])
    assert len(addresses[address].requests) == 4


@pytest.mark.parametrize("address", ["default", "us"])
def test_a_proxy_of_the_environment_is_not_used(addresses, monkeypatch, address):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, addresses["elsewhere"].url)
        monkeypatch.setenv(name.lower(), addresses["elsewhere"].url)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    for name in NAMES:
        judge(name, jev_address=address)
    assert len(addresses[address].requests) == 2 and not addresses["elsewhere"].requests


@pytest.fixture
def private_ca(tmp_path, monkeypatch):
    """Both addresses are one stand-in, whose certificate comes from an authority of our own."""

    def certify(name, issuer, public_key, key, *extensions):
        now = datetime.datetime.now(datetime.UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(issuer)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
        )
        for extension, critical in extensions:
            builder = builder.add_extension(extension, critical)
        return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)

    key, own = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    issuer, name = (
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])
        for text in ("synthetic authority", "127.0.0.1")
    )
    usage = dict.fromkeys(
        [
            "digital_signature",
            "content_commitment",
            "key_encipherment",
            "data_encipherment",
            "key_agreement",
            "crl_sign",
            "encipher_only",
            "decipher_only",
        ],
        False,
    )
    authority = certify(
        issuer,
        issuer,
        key.public_key(),
        key,
        (x509.BasicConstraints(ca=True, path_length=None), True),
        (x509.KeyUsage(key_cert_sign=True, **usage), True),
        (x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False),
    )
    certificate = certify(
        name,
        issuer,
        own.public_key(),
        key,
        (
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            False,
        ),
        (x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False),
    )
    server = tmp_path / "server.pem"
    server.write_bytes(
        own.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate
    )
    (tmp_path / "authority.pem").write_bytes(authority)
    # OpenSSL finds an authority in a directory by a hash of its name, here without the outer tag.
    digest = hashlib.sha1(issuer.public_bytes()[2:], usedforsecurity=False).digest()
    directory = tmp_path / "authorities"
    directory.mkdir()
    (directory / f"{int.from_bytes(digest[:4], 'little'):08x}.0").write_bytes(authority)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server)
    secure = StandIn(context)
    for constant in ("JEV_BASE_URL", "JEV_US_BASE_URL"):
        monkeypatch.setattr(jev, constant, secure.url.replace("http:", "https:"))
    for variable in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("TYPESAFE_API_KEY", KEY)
    monkeypatch.delenv(SETTING, raising=False)
    trusted = {"SSL_CERT_FILE": tmp_path / "authority.pem", "SSL_CERT_DIR": directory}
    yield secure, trusted
    secure.close()


@pytest.mark.parametrize("address", ["default", "us"])
def test_a_certificate_that_is_not_trusted_ends_the_call(private_ca, address):
    secure, _ = private_ca
    with pytest.raises(ContractError) as failed:
        judge(FIXED, jev_address=address)
    assert str(failed.value.__cause__) == "NetworkFailure"
    assert not secure.requests


@pytest.mark.parametrize("address", ["default", "us"])
@pytest.mark.parametrize("variable", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_an_authority_that_the_environment_names_is_trusted(
    private_ca, discovery_inputs, monkeypatch, address, variable
):
    secure, trusted = private_ca
    monkeypatch.setenv(variable, str(trusted[variable]))
    for name in NAMES:
        assert judge(name, jev_address=address)["judgments"] == {"a": True}
        record = observe(discovery_inputs, name, jev_address=address)
        assert list(record["judgments"].values()) == [True]
    assert len(secure.requests) == 4


@pytest.mark.parametrize("address", ["default", "us"])
def test_the_process_gets_no_other_variable(addresses, processes, monkeypatch, address):
    monkeypatch.setenv("SSL_CERT_FILE", "FILE-SENTINEL")
    monkeypatch.setenv("SSL_CERT_DIR", "DIRECTORY-SENTINEL")
    for variable in ("SSLKEYLOGFILE", "HTTPS_PROXY", "OPENSSL_CONF", "PYTHONPATH", "ANY_OTHER"):
        monkeypatch.setenv(variable, "OTHER-SENTINEL")
    judge(FIXED, jev_address=address)
    ((_, _, environment),) = processes
    environment.pop("SYSTEMROOT", None)  # Windows needs this one to start a program.
    assert environment == {"SSL_CERT_FILE": "FILE-SENTINEL", "SSL_CERT_DIR": "DIRECTORY-SENTINEL"}


@pytest.fixture
def processes(monkeypatch):
    started, original = [], subprocess.Popen.__init__

    def start(self, *args, **options):
        started.append((self, repr((args, options)), dict(options.get("env") or {})))
        return original(self, *args, **options)

    monkeypatch.setattr(subprocess.Popen, "__init__", start)
    return started


@pytest.mark.parametrize("mode", ["hold", "trickle"])
@pytest.mark.parametrize("operation", ["routing", "discovery"])
def test_a_time_limit_ends_the_call_and_its_process(
    us, discovery_inputs, processes, operation, mode
):
    judge(FIXED)
    us.requests.clear()
    us.mode = mode
    start = time.monotonic()
    if operation == "routing":
        with pytest.raises(ContractError) as failed:
            judge(FIXED, seconds=2)
        assert str(failed.value.__cause__) == "Timeout"
    else:
        assert observe(discovery_inputs, FIXED, seconds=2)["judgments"] == {}
    assert time.monotonic() - start < ENDED
    assert len(us.requests) == 1
    assert len(processes) == 2 and all(process.poll() is not None for process, _, _ in processes)


def test_the_process_ends_itself_when_its_parent_is_killed(us):
    # The stand-in writes until its client is gone, so it sees the end of the process.
    us.mode = "trickle"
    program = (
        "import sys, time\n"
        "from jevdrill.integrations import jev\n"
        "jev._send(sys.argv[1], '{}', time.monotonic() + 3, {})\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", program, us.url])
    try:
        # Only its start may be slow; the 3 seconds are counted from the call.
        deadline = time.monotonic() + HOLD
        while not us.requests and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(us.requests) == 1
    finally:
        parent.kill()
        parent.wait()
    assert us.left.wait(ENDED)


def test_the_process_ends_itself_at_the_time_limit(us):
    us.mode = "trickle"
    port = us.server.server_port
    request = {"host": "127.0.0.1", "port": port, "secure": False, "path": "/v1/systemone"}
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", jev.JEV_HTTP],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        sent = json.dumps(request | {"timeout": 2, "body": "{}", "key": KEY}).encode()
        assert process.communicate(sent, timeout=ENDED) == (b"", b"")
        assert process.returncode == 1 and len(us.requests) == 1
    finally:
        process.kill()
        process.wait()


@pytest.mark.parametrize("executable", [None, ""])
def test_no_python_to_start_is_a_refusal(us, discovery_inputs, processes, monkeypatch, executable):
    monkeypatch.setattr(jev.sys, "executable", executable)
    with pytest.raises(ContractError, match="^provider judgment failed$") as failed:
        judge(FIXED)
    assert str(failed.value.__cause__) == "sys.executable is not set"
    record = observe(discovery_inputs, FIXED)
    assert record["judgments"] == {} and record["measurements"] == []
    assert not processes and not us.requests


def test_an_interrupt_ends_the_process(us, processes, monkeypatch):
    def interrupt(self, *args, **options):
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupt)
    with pytest.raises(KeyboardInterrupt):
        judge(FIXED)
    ((process, _, _),) = processes
    assert process.wait(10) is not None


def test_a_reply_is_read_up_to_a_bound(us):
    text = json.dumps(YES)
    us.reply = text + " " * (65536 - len(text))
    assert judge(FIXED)["judgments"] == {"a": True}
    us.reply += " "
    with pytest.raises(ContractError, match="^provider judgment failed$"):
        judge(FIXED)


# The credential


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "reply, mode, kind",
    [
        ({"status": 401, "reply": "repeat"}, "answer", "InvalidRequest"),
        ({"status": 429, "reply": "repeat"}, "answer", "RateLimited"),
        ({"status": 500, "reply": "repeat"}, "answer", "NetworkFailure"),
        ({"status": 307, "reply": "repeat"}, "answer", "InvalidRequest"),
        ({"reply": REPLY + " is not JSON"}, "answer", "InvalidResponse"),
        ({"reply": answered({"type": "noul", "noul": REPLY})}, "answer", "DecodeError"),
        ({"reply": REPLY}, "trickle", "Timeout"),
    ],
    ids=["401", "429", "500", "307", "not JSON", "wrong type", "time limit in the reply"],
)
def test_a_failure_names_its_kind_and_keeps_nothing_of_the_reply(
    us, capfd, name, reply, mode, kind
):
    judge(name)
    vars(us).update(reply, mode=mode)
    events = []
    with pytest.raises(ContractError, match="^provider judgment failed$") as failed:
        judge(name, seconds=2 if mode == "trickle" else 30, on_event=events.append)
    error = failed.value
    printed = "".join(traceback.format_exception(error))
    output = capfd.readouterr()
    for sentinel in (REPLY, KEY):
        assert sentinel not in printed + output.out + output.err
        assert sentinel not in reachable(error)
        assert sentinel not in "".join(repr(event) for event in events)
    assert str(error.__cause__) == kind


def test_an_error_of_the_host_keeps_nothing_of_the_reply(us):
    us.reply = answered(NOUL, more=REPLY)

    def refuse(event):
        raise RuntimeError("host")

    with pytest.raises(RuntimeError, match="^host$") as failed:
        judge(FIXED, on_event=refuse)
    assert REPLY not in reachable(failed.value) and KEY not in reachable(failed.value)


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("status", [200, 401])
def test_the_credential_reaches_no_record_file_log_or_process(
    tmp_path, us, discovery_inputs, processes, caplog, capfd, status
):
    us.status = status
    if status != 200:
        us.reply = "repeat"
    caplog.set_level(logging.DEBUG)
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    value = route_inputs(FIXED)
    value["settings_layers"] = [{"source": "request", "values": {"retain_raw_tasks": True}}]
    responses = [app.route(value), app.discover(discovery_inputs)]
    assert (responses[0]["status"] == "ready") is (status == 200)
    assert len(us.requests) >= 2
    assert all(KEY in headers["Authorization"] for _, _, headers, _ in us.requests)
    output = capfd.readouterr()
    assert KEY not in json.dumps(responses) + output.out + output.err + caplog.text
    # It goes to the process by its standard input, and is in no argument or variable of it.
    assert len(processes) == len(us.requests)
    assert KEY not in "".join(text for _, text, _ in processes)
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert tmp_path / "route.db" in files
    assert not [path for path in files if KEY.encode() in path.read_bytes()]


def test_the_credential_is_in_no_digest_and_not_kept_by_an_adapter(tmp_path, us, monkeypatch):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    original = app.route(route_inputs(FIXED, "one"))
    adapter = JevAdapter(policy() | {"model_revision": FIXED})
    adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
    assert KEY not in repr(vars(adapter))
    monkeypatch.setenv("TYPESAFE_API_KEY", "ANOTHER-SYNTHETIC-KEY")
    again = app.route(route_inputs(FIXED, "two"))
    assert again["details"]["reused_decision_id"] == original["details"]["routing_decision_id"]
    adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
    assert [KEY in headers["Authorization"] for _, _, headers, _ in us.requests] == [
        True,
        True,
        False,
    ]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("key", [None, "", " \t", "SYNTHETIC\nKEY"])
def test_a_missing_or_unusable_credential_sends_nothing(
    us, discovery_inputs, monkeypatch, capfd, name, key
):
    if key is None:
        monkeypatch.delenv("TYPESAFE_API_KEY")
    else:
        monkeypatch.setenv("TYPESAFE_API_KEY", key)
    with pytest.raises(ContractError, match="^provider judgment failed$"):
        judge(name)
    record = observe(discovery_inputs, name)
    assert record["judgments"] == {} and record["measurements"] == []
    assert not us.requests
    assert "SYNTHETIC" not in "".join(capfd.readouterr())
