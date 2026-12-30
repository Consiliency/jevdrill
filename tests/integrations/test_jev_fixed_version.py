"""The fixed version jev-1.16.0 beside jev-latest, against a loopback stand-in only."""

import asyncio
import json
import logging
import subprocess
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from baml_bridge.errors import BamlError
from baml_bridge.typemap import BamlClassInstance

import baml_sdk as sdk
from jevdrill.application import Application
from jevdrill.contracts import ContractError, canonical_digest
from jevdrill.discovery import initial_state, next_question, replay_trace
from jevdrill.integrations import jev
from jevdrill.integrations.jev import DiscoveryJevAdapter, JevAdapter
from jevdrill.storage import SQLiteStorage
from tests.application.test_discovery_application import linked
from tests.application.test_route_integration import inputs, policy
from tests.loopback import ThreadingLoopbackHTTPServer

FIXED = "jev-1.16.0"
NAMES = ("jev-latest", FIXED)
OTHER_NAMES = ("jev-1.13.0", "jev-1.14.0", "jev-1.16.1", "jev-preview", "JEV-1.16.0", "")
KEY = "SYNTHETIC-KEY-SENTINEL"
REPLY = "SYNTHETIC-REPLY-SENTINEL"
# A held request is answered after HOLD seconds. A call that ends within ENDED seconds did not wait
# for that answer. The limits below are 2 seconds, so ENDED leaves a slow machine much room.
HOLD, ENDED = 60, 20
CANDIDATE = {"candidate_id": "a", "model_id": "model"}


@pytest.fixture
def provider(monkeypatch):
    observed = {
        "requests": [],
        "keys": [],
        "answers": {"result": {"type": "noul", "noul": 0.9}},
        "usage": {"input_tokens": 123},
        "status": 200,
        "text": None,
        "stall": False,
        "hold": False,
        "started": threading.Event(),
        "release": threading.Event(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sent = " ".join(self.headers.values())
            observed["requests"].append(body)
            observed["keys"].append(KEY in sent)
            observed["started"].set()
            if observed["hold"]:
                observed["release"].wait(HOLD)
            # Another version than the one asked for: nothing here may trust or copy it. The
            # refusal repeats the credential, as a careless provider could.
            answer = {"model": "jev-9.9.9", "answers": observed["answers"]}
            if observed["usage"] is not None:
                answer["usage"] = observed["usage"]
            if observed["status"] != 200:
                answer = {"detail": f"{REPLY} refused {sent}"}
            text = json.dumps(answer) if observed["text"] is None else observed["text"]
            self.send_response(observed["status"])
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(text.encode())
                if observed["stall"]:
                    observed["release"].wait(HOLD)
            except BrokenPipeError, ConnectionResetError, ConnectionAbortedError:
                pass

    server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    observed["url"] = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("JEVDRILL_TEST_URL", observed["url"])
    monkeypatch.setenv("TYPESAFE_API_KEY", KEY)
    monkeypatch.setattr(jev, "JudgeCandidate", sdk.MockObserveCandidate_sync)
    monkeypatch.setattr(jev, "ObserveDiscoveryOption", sdk.MockObserveDiscoveryOption_sync)
    monkeypatch.setattr(jev, "JEV_BASE_URL", observed["url"], raising=False)
    yield observed
    observed["release"].set()
    server.shutdown()
    server.server_close()
    thread.join()


def route_inputs(name, key="first"):
    value = inputs()
    value["judgment_policy"] = policy() | {"model_revision": name}
    value["inventory"]["candidates"][0]["quality_sufficient"] = None
    value["request"]["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key=key)
    return value


def judge(name, seconds=30, on_event=None):
    adapter = JevAdapter(policy() | {"model_revision": name}, on_event)
    return adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + seconds)


def observe(discovery_inputs, name, seconds=30, on_event=None):
    adapter = DiscoveryJevAdapter(
        discovery_inputs["judgment_policy"] | {"model_revision": name}, on_event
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
    return record, option["option_id"]


def discover_scope(discovery_inputs):
    envelope = discovery_inputs["envelope"]
    return {
        "project_id": envelope["project_id"],
        "workspace_id": envelope["workspace_id"],
        "producer": envelope["harness_id"],
        "operation": "discover",
    }


def models_in(value):
    if isinstance(value, dict):
        found = {value["model_revision"]} if "model_revision" in value else set()
        return found.union(*(models_in(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(models_in(item) for item in value))
    return set()


# What is sent and recorded


@pytest.mark.parametrize("name", NAMES)
def test_a_judgment_sends_and_records_the_version_of_the_policy(provider, name):
    record = judge(name)
    assert [body["model"] for body in provider["requests"]] == [name]
    assert record["model_revision"] == name
    assert record["judgments"] == {"a": True}


@pytest.mark.parametrize("name", NAMES)
def test_an_observation_sends_and_records_the_version_of_the_policy(
    provider, discovery_inputs, name
):
    record, option = observe(discovery_inputs, name)
    assert [body["model"] for body in provider["requests"]] == [name]
    assert record["model_revision"] == name
    assert record["judgments"] == {option: True}


def test_both_versions_are_sent_the_same_request_apart_from_the_name(provider, discovery_inputs):
    for name in NAMES:
        judge(name)
        observe(discovery_inputs, name)
    latest_route, latest_option, fixed_route, fixed_option = provider["requests"]
    assert fixed_route == latest_route | {"model": FIXED}
    assert fixed_option == latest_option | {"model": FIXED}


def test_the_fixed_request_is_sized_and_bound_as_the_request_sent(provider):
    # The route cache binds the template of jev-latest, so both templates must stay equal.
    latest = json.loads(jev.candidate_request_shape("<task>", "<candidate>"))
    fixed = json.loads(jev.development_task_request_shape("<task>", "<candidate>", FIXED))
    assert fixed == latest | {"model": FIXED}
    latest = json.loads(jev.discovery_request_shape("<task>", "<option>"))
    fixed = json.loads(jev.development_discovery_request_shape("<task>", "<option>", FIXED))
    assert fixed == latest | {"model": FIXED}


def test_the_fixed_version_goes_to_the_address_of_the_generated_client():
    assert sdk.vendor.typesafeai.Client.new_sync(model=FIXED).base_url == jev.JEV_BASE_URL


@pytest.mark.parametrize("name", NAMES)
def test_a_route_stores_the_requested_version(tmp_path, provider, name):
    storage = SQLiteStorage(tmp_path / "route.db")
    result = Application(storage).route(route_inputs(name))
    assert result["status"] == "ready"
    assert [body["model"] for body in provider["requests"]] == [name]
    with storage._connect() as connection:
        dump = "\n".join(connection.iterdump())
    assert f'"model_revision":"{name}"' in dump.replace(": ", ":")
    assert "jev-9.9.9" not in dump


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("name", NAMES)
def test_a_discovery_stores_the_requested_version(tmp_path, provider, discovery_inputs, name):
    discovery_inputs["judgment_policy"]["model_revision"] = name
    storage = SQLiteStorage(tmp_path / "route.db")
    result = Application(storage).discover(discovery_inputs)
    assert result["status"] == "selected_guidance"
    assert {body["model"] for body in provider["requests"]} == {name}
    recorded = storage.load_discovery(
        discover_scope(discovery_inputs), result["details"]["discovery_id"]
    )
    assert models_in([call["observation"] for call in recorded["calls"]]) == {name}
    assert models_in(recorded["trace"]["transitions"]) == {name}
    assert replay_trace(recorded["trace"]) == recorded["trace"]["result"]


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("name", NAMES)
def test_an_interrupted_discovery_without_an_answer_names_the_requested_version(
    tmp_path, provider, discovery_inputs, monkeypatch, name
):
    discovery_inputs["judgment_policy"]["model_revision"] = name
    storage = SQLiteStorage(tmp_path / "route.db")

    def crash(*args):
        raise RuntimeError("crash")

    with monkeypatch.context() as patch:
        patch.setattr(DiscoveryJevAdapter, "observe_option", crash)
        with pytest.raises(RuntimeError):
            Application(storage).discover(discovery_inputs)
    result = Application(storage).discover(discovery_inputs)
    recorded = storage.load_discovery(
        discover_scope(discovery_inputs), result["details"]["discovery_id"]
    )
    assert recorded["calls"] and recorded["calls"][0]["observation"] is None
    assert models_in(recorded["trace"]["transitions"]) == {name}
    assert replay_trace(recorded["trace"]) == recorded["trace"]["result"]
    assert not provider["requests"]


# Reuse


@pytest.mark.parametrize("first, second", [NAMES, NAMES[::-1]])
def test_a_stored_route_is_not_reused_for_the_other_version(tmp_path, provider, first, second):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    original = app.route(route_inputs(first, "one"))
    again = app.route(route_inputs(first, "two"))
    assert again["details"]["reused_decision_id"] == original["details"]["routing_decision_id"]
    other = app.route(route_inputs(second, "three"))
    assert other["status"] == "ready"
    assert other["details"]["reused_decision_id"] is None
    assert [body["model"] for body in provider["requests"]] == [first, second]
    with pytest.raises(ContractError, match="idempotency"):
        app.route(route_inputs(second, "one"))
    assert len(provider["requests"]) == 2


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("first, second", [NAMES, NAMES[::-1]])
def test_a_stored_discovery_is_not_reused_for_the_other_version(
    tmp_path, provider, discovery_inputs, first, second
):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    discovery_inputs["judgment_policy"]["model_revision"] = first
    original = app.discover(discovery_inputs)
    sent = len(provider["requests"])
    assert sent and {body["model"] for body in provider["requests"]} == {first}
    assert app.discover(discovery_inputs) == original
    assert len(provider["requests"]) == sent
    discovery_inputs["judgment_policy"]["model_revision"] = second
    with pytest.raises(ContractError, match="discovery idempotency conflict"):
        app.discover(discovery_inputs)
    assert len(provider["requests"]) == sent
    discovery_inputs["envelope"].update(request_id=str(uuid.uuid4()), idempotency_key="other")
    other = app.discover(discovery_inputs)
    assert other["details"]["discovery_id"] != original["details"]["discovery_id"]
    assert {body["model"] for body in provider["requests"][sent:]} == {second}


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("first, second", [NAMES, NAMES[::-1]])
def test_a_route_accepts_a_linked_discovery_of_the_other_version(
    tmp_path, provider, discovery_inputs, first, second
):
    # The caller names this discovery, so it is used and not looked up.
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    discovery_inputs["judgment_policy"]["model_revision"] = first
    wrapper = linked(discovery_inputs, app.discover(discovery_inputs))
    wrapper["route_inputs"]["judgment_policy"] = policy() | {"model_revision": second}
    wrapper["route_inputs"]["inventory"]["candidates"][0]["quality_sufficient"] = None
    sent = len(provider["requests"])
    result = app.route(wrapper)
    assert result["status"] == "ready"
    assert result["details"]["discovery_ref"] == wrapper["discovery_ref"]
    assert {body["model"] for body in provider["requests"][:sent]} == {first}
    assert {body["model"] for body in provider["requests"][sent:]} == {second}


# Refusals


@pytest.mark.parametrize("name", OTHER_NAMES)
def test_any_other_version_is_refused_with_nothing_sent(tmp_path, provider, discovery_inputs, name):
    with pytest.raises(ContractError):
        judge(name)
    with pytest.raises(ContractError):
        observe(discovery_inputs, name)
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    if name:
        assert app.route(route_inputs(name))["status"] != "ready"
        discovery_inputs["judgment_policy"]["model_revision"] = name
        assert app.discover(discovery_inputs)["status"] == "discovery_failed"
    assert not provider["requests"]


def test_an_injected_judge_still_means_latest_unless_it_names_a_version(
    tmp_path, provider, discovery_inputs, discovery_observer
):
    class Silent:
        def judge(self, *args):
            raise AssertionError("a judge of another version was asked")

    for number, judgments in enumerate((Silent(), JevAdapter(policy()))):
        app = Application(SQLiteStorage(tmp_path / f"{number}.db"), judgments=judgments)
        assert app.route(route_inputs(FIXED))["status"] != "ready"
    app = Application(SQLiteStorage(tmp_path / "d.db"), discovery_judgments=discovery_observer)
    discovery_inputs["judgment_policy"]["model_revision"] = FIXED
    assert app.discover(discovery_inputs)["status"] == "discovery_failed"
    assert not discovery_observer.calls and not provider["requests"]


class SetAfter(JevAdapter):
    def __init__(self, named, name):
        super().__init__(named)
        self.model_revision = name


class SetBefore(JevAdapter):
    def __init__(self, named, name):
        self.model_revision = name
        super().__init__(named)


class SetOnClass(JevAdapter):
    model_revision = "host-model"

    def __init__(self, named, name):
        super().__init__(named)


class ReadOnly(JevAdapter):
    def __init__(self, named, name):
        super().__init__(named)
        self.name = name

    @property
    def model_revision(self):
        return self.name


@pytest.mark.parametrize("adapter", [SetAfter, SetBefore, SetOnClass, ReadOnly])
def test_a_host_subclass_may_set_its_own_version(tmp_path, provider, monkeypatch, adapter):
    judged = adapter(policy(), "host-model")
    assert judged.model_revision == "host-model"
    # The name is what `Application` compares; what is sent stays what the policy names.
    judged.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
    assert [body["model"] for body in provider["requests"]] == ["jev-latest"]

    def judge_as_host(self, task, candidates, deadline):
        return {
            "schema_version": "1",
            "function_revision": "JudgeCandidate-v2",
            "model_revision": self.model_revision,
            "candidate_digest": canonical_digest(list(candidates)),
            "judgments": {row["candidate_id"]: True for row in candidates},
            "measurements": [],
        }

    monkeypatch.setattr(adapter, "judge", judge_as_host, raising=False)
    app = Application(SQLiteStorage(tmp_path / "route.db"), judgments=judged)
    assert app.route(route_inputs("host-model"))["status"] == "ready"
    assert app.route(route_inputs("jev-latest", "other"))["status"] != "ready"


def test_a_host_subclass_for_discovery_may_set_its_own_version(provider, discovery_inputs):
    class Named(DiscoveryJevAdapter):
        def __init__(self, named):
            super().__init__(named)
            self.model_revision = "host-model"

    adapter = Named(discovery_inputs["judgment_policy"])
    question = next_question(initial_state(discovery_inputs, discovery_inputs["limits"]))
    option = question["options"][0]
    task, offered, _ = adapter.prepare_option("objective", "context", question, option)
    adapter.observe_option(
        task,
        offered,
        question["question_digest"],
        option["option_id"],
        time.monotonic() + 30,
    )
    assert adapter.model_revision == "host-model"
    assert [body["model"] for body in provider["requests"]] == ["jev-latest"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "change",
    [
        {"enabled": False},
        {"cloud_allowed": False},
        {"max_calls": 0},
        {"max_input_tokens": 10},
        {"token_counter_revision": "other"},
        {"function_revision": "JudgeCandidate-v1"},
        {"spending_ceiling": {"amount": "1", "currency": "USD"}},
    ],
)
def test_bounds_and_authority_refuse_both_versions_alike(provider, name, change):
    adapter = JevAdapter(policy() | {"model_revision": name} | change)
    with pytest.raises(ContractError) as refused:
        adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
    assert "unsupported judgment model" not in str(refused.value) or (
        "token_counter_revision" in change
    )
    assert not provider["requests"]


@pytest.mark.parametrize("name", NAMES)
def test_the_input_bound_is_the_size_of_the_request(provider, name):
    size = len(
        jev.development_task_request_shape(
            "synthetic", json.dumps(CANDIDATE, sort_keys=True), name
        ).encode()
    )
    for limit, offered in ((size, (CANDIDATE,)), (size - 1, ())):
        adapter = JevAdapter(policy() | {"model_revision": name, "max_input_tokens": limit})
        assert adapter.bounded_candidates("synthetic", (CANDIDATE,)) == offered
        if offered:
            adapter.check_batch("synthetic", (CANDIDATE,))
        else:
            with pytest.raises(ContractError, match="context budget"):
                adapter.check_batch("synthetic", (CANDIDATE,))


@pytest.mark.parametrize("name", NAMES)
def test_local_only_sends_nothing(tmp_path, provider, name):
    value = route_inputs(name)
    value["request"]["hard_constraints"]["local_only"] = True
    Application(SQLiteStorage(tmp_path / "route.db")).route(value)
    assert not provider["requests"]


# Answers, time limits and cancellation


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("score", [0, 0.49, 0.5, 0.51, 1])
def test_scores_become_the_same_answers(provider, discovery_inputs, name, score):
    provider["answers"]["result"]["noul"] = score
    assert judge(name)["judgments"] == {"a": score >= 0.5}
    record, option = observe(discovery_inputs, name)
    assert record["judgments"] == {option: score >= 0.5}


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "answers",
    [
        {},
        {"result": {"type": "noul"}},
        {"result": {"type": "noul", "noul": "yes"}},
        {"result": {"type": "noul", "noul": None}},
    ],
)
def test_an_unusable_answer_fails_alike_and_keeps_its_usage(
    provider, discovery_inputs, name, answers
):
    provider["answers"] = answers
    events = []
    with pytest.raises(ContractError, match="^provider judgment failed$"):
        judge(name, on_event=events.append)
    assert [event.input_tokens for event in events] == [123]
    record, _ = observe(discovery_inputs, name)
    assert record["judgments"] == {} and record["model_revision"] == name
    assert record["measurements"][1]["measurement_value"]["value"] == 123


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 5, "output_tokens": -1}])
def test_partial_usage_is_recorded_alike(provider, name, usage):
    provider["usage"] = usage
    rows = [row["measurement_value"] for row in judge(name)["measurements"]]
    known = bool(usage)
    assert rows[1]["kind"] == ("known" if known else "unknown")
    assert rows[2]["reason"] == ("incomplete" if known else "not_reported")


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("operation", ["routing", "discovery"])
def test_a_time_limit_ends_the_call(provider, discovery_inputs, operation, name):
    def call(seconds):
        if operation == "routing":
            with pytest.raises(ContractError) as failed:
                judge(name, seconds=seconds)
            return str(failed.value)
        return observe(discovery_inputs, name, seconds=seconds)[0]["judgments"]

    # The first call in a process also pays for the bridge's start, so it gets no tight limit.
    if operation == "routing":
        judge(name)
    else:
        observe(discovery_inputs, name)
    provider["requests"].clear()
    provider["hold"] = True
    start = time.monotonic()
    ended = call(seconds=2)
    # Only the time shows that the limit reached the call: a call that ignores it waits for the
    # stand-in, and the adapter then drops the late answer with the same result.
    assert time.monotonic() - start < ENDED
    assert ended == ("provider judgment failed" if operation == "routing" else {})
    # The call was made and cut off, not refused beforehand.
    assert [body["model"] for body in provider["requests"]] == [name]
    with pytest.raises(ContractError, match="deadline expired"):
        judge(name, seconds=0)
    with pytest.raises(ContractError, match="deadline expired"):
        observe(discovery_inputs, name, seconds=0)
    assert len(provider["requests"]) == 1


@pytest.mark.parametrize(
    "function", ["development_task_judgment", "development_discovery_judgment"]
)
def test_cancelling_the_fixed_call_ends_it(provider, function):
    provider["hold"] = True

    async def run():
        # The call's own limit is far off, so that it cannot end a cancel that waits.
        call = getattr(sdk, function)("t", "o", FIXED, KEY, provider["url"], 90_000, None)
        task = asyncio.create_task(call)
        assert await asyncio.to_thread(provider["started"].wait, 30)
        start = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert time.monotonic() - start < ENDED

    asyncio.run(run())


# The credential


def reachable(error):
    """Text of an error, its causes and the local values that frames outside the tests keep."""
    text, seen, waiting = [], set(), [error]
    while waiting:
        item = waiting.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        waiting += [item.__cause__, item.__context__]
        text += [str(item), repr(item), repr(vars(item))]
        trace = item.__traceback__
        while trace is not None:
            if "tests" not in Path(trace.tb_frame.f_code.co_filename).parts:
                text.append(repr(trace.tb_frame.f_locals))
            trace = trace.tb_next
    return "\n".join(text)


@pytest.mark.parametrize("status", [401, 500])
def test_a_provider_that_repeats_the_credential_puts_it_in_no_error(
    provider, discovery_inputs, status
):
    provider["status"] = status
    events = []
    with pytest.raises(ContractError, match="^provider judgment failed$") as failed:
        judge(FIXED, on_event=events.append)
    assert provider["keys"] and all(provider["keys"])
    assert KEY not in reachable(failed.value)
    record, _ = observe(discovery_inputs, FIXED, on_event=events.append)
    assert record["judgments"] == {}
    assert KEY not in json.dumps(record)
    assert KEY not in "".join(repr(event) for event in events)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "reply, kind",
    [
        ({"status": 401}, "InvalidRequest"),
        ({"status": 429}, "RateLimited"),
        ({"status": 500}, "NetworkFailure"),
        ({"text": REPLY + " is not JSON"}, "InvalidResponse"),
        ({"answers": {"result": {"type": "noul", "noul": REPLY}}}, "DecodeError"),
        ({"text": '{"model": "' + REPLY, "stall": True}, "Timeout"),
    ],
    ids=["401", "429", "500", "not JSON", "wrong type", "time limit in the reply"],
)
def test_a_failure_names_its_kind_and_keeps_nothing_of_the_reply(provider, name, reply, kind):
    # The first call in a process also pays for the bridge's start, so it gets no tight limit.
    judge(name)
    provider.update(reply)
    with pytest.raises(ContractError, match="^provider judgment failed$") as failed:
        judge(name, seconds=2 if provider["stall"] else 30)
    assert len(provider["requests"]) == 2
    error = failed.value
    printed = "".join(traceback.format_exception(error))
    assert "provider judgment failed" in printed
    for sentinel in (REPLY, KEY):
        assert sentinel not in printed
        assert sentinel not in reachable(error)
    assert not isinstance(error.__cause__, BamlError)
    assert str(error.__cause__) == kind


@pytest.mark.parametrize("name", NAMES)
def test_a_failure_of_a_class_outside_the_sdk_is_not_named(monkeypatch, name):
    # BAML can make a class at run time. Its name is not from our source, so it is not shown.
    def refuse(*args, **options):
        raise BamlError(BamlClassInstance("made." + KEY, {}), class_name="made." + KEY)

    monkeypatch.setenv("TYPESAFE_API_KEY", KEY)
    monkeypatch.setattr(jev, "development_task_judgment", refuse)
    monkeypatch.setattr(jev, "JudgeCandidate", refuse)
    with pytest.raises(ContractError) as failed:
        judge(name)
    assert str(failed.value.__cause__) == "BamlError"


@pytest.mark.usefixtures("still_clock")
@pytest.mark.parametrize("status", [200, 401])
def test_the_credential_reaches_no_record_file_log_or_process(
    tmp_path, provider, discovery_inputs, monkeypatch, caplog, capfd, status
):
    provider["status"] = status
    started = []
    original = subprocess.Popen.__init__

    def record_start(self, *args, **kwargs):
        started.append(repr((args, kwargs)))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", record_start)
    caplog.set_level(logging.DEBUG)
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    value = route_inputs(FIXED)
    value["settings_layers"] = [{"source": "request", "values": {"retain_raw_tasks": True}}]
    discovery_inputs["judgment_policy"]["model_revision"] = FIXED
    responses = [app.route(value), app.discover(discovery_inputs)]
    assert (responses[0]["status"] == "ready") is (status == 200)
    assert len(provider["keys"]) >= 2 and all(provider["keys"])
    output = capfd.readouterr()
    assert KEY not in json.dumps(responses) + output.out + output.err + caplog.text
    assert KEY not in "".join(started)
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert tmp_path / "route.db" in files
    assert not [path for path in files if KEY.encode() in path.read_bytes()]


def test_the_credential_is_in_no_digest_and_not_kept_by_an_adapter(tmp_path, provider, monkeypatch):
    app = Application(SQLiteStorage(tmp_path / "route.db"))
    original = app.route(route_inputs(FIXED, "one"))
    adapter = JevAdapter(policy() | {"model_revision": FIXED})
    adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
    assert KEY not in repr(vars(adapter))
    # Another credential finds the same cache entry, so the entry's digest does not hold it.
    monkeypatch.setenv("TYPESAFE_API_KEY", "ANOTHER-SYNTHETIC-KEY")
    again = app.route(route_inputs(FIXED, "two"))
    assert again["details"]["reused_decision_id"] == original["details"]["routing_decision_id"]
    adapter.judge("synthetic", (CANDIDATE,), time.monotonic() + 30)
    assert provider["keys"] == [True, True, False]


@pytest.mark.parametrize("key", [None, "", " \t"])
def test_a_missing_credential_sends_nothing(provider, discovery_inputs, monkeypatch, key):
    if key is None:
        monkeypatch.delenv("TYPESAFE_API_KEY")
    else:
        monkeypatch.setenv("TYPESAFE_API_KEY", key)
    with pytest.raises(ContractError, match="^provider judgment failed$") as failed:
        judge(FIXED)
    assert "TYPESAFE_API_KEY is not set" in str(failed.value.__cause__)
    record, _ = observe(discovery_inputs, FIXED)
    assert record["judgments"] == {} and record["measurements"] == []
    assert not provider["requests"]
