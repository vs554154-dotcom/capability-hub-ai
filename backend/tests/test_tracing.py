"""Langfuse (tracing.py): off without keys; with them, each agent run is a trace with its
model requests as generations and the verifier's verdict as scores, and no person's name
or e-mail address is in anything sent. Run against a local stand-in for Langfuse that
reads what the real SDK sends: OpenTelemetry spans (protobuf) and scores (JSON)."""
from __future__ import annotations

import gzip
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from backend.app import ai, config, tracing
from backend.app.database import query_one
from backend.app.repositories import users

from .test_agent_flow import NEHA, neha  # noqa: F401
from .test_ai import gemini  # noqa: F401 - the local Gemini stand-in
from .test_demo_tools import saved_database  # noqa: F401


class FakeLangfuse:
    """Takes what the Langfuse SDK sends, as Langfuse Cloud would."""

    def __init__(self, broken: bool = False) -> None:
        self.spans: list[dict] = []
        self.scores: list[dict] = []
        self.raw: list[bytes] = []
        self.broken = broken
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self, status: int, payload: object, kind: str = "application/json") -> None:
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                if fake.broken:
                    return self._answer(500, {"error": "down"})
                if self.path.startswith("/api/public/projects"):
                    return self._answer(200, {"data": [{"id": "proj-test", "name": "CyBridge", "metadata": {},
                                                        "organization": {"id": "org-test", "name": "Test"}}]})
                self._answer(404, {})

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                if fake.broken:
                    return self._answer(500, {"error": "down"})
                fake.raw.append(body)
                if self.path.startswith("/api/public/otel/v1/traces"):
                    request = ExportTraceServiceRequest()
                    request.ParseFromString(body)
                    for resource in request.resource_spans:
                        for scope in resource.scope_spans:
                            for span in scope.spans:
                                fake.spans.append({
                                    "name": span.name, "trace": span.trace_id.hex(), "id": span.span_id.hex(),
                                    "parent": span.parent_span_id.hex(),
                                    "attrs": {a.key: _value(a.value) for a in span.attributes},
                                })
                    return self._answer(200, b"", "application/x-protobuf")
                if self.path.startswith("/api/public/scores"):
                    sent = json.loads(body)
                    fake.scores.extend(sent if isinstance(sent, list) else [sent])
                    return self._answer(200, {"successes": [], "errors": []})
                self._answer(404, {})

            def log_message(self, *_args) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def sent(self) -> str:
        return "\n".join(b.decode("utf-8", "replace") for b in self.raw)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _value(v) -> object:
    kind = v.WhichOneof("value")
    if kind == "array_value":
        return [_value(x) for x in v.array_value.values]
    return getattr(v, kind) if kind else None


def _switch_on(monkeypatch, url: str) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    # A key of its own each time: the SDK keeps one client per public key.
    monkeypatch.setattr(config, "LANGFUSE_PUBLIC_KEY", f"pk-lf-test-{uuid.uuid4().hex[:8]}")
    monkeypatch.setattr(config, "LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setattr(config, "LANGFUSE_BASE_URL", url)
    tracing.reset()


@pytest.fixture
def langfuse(monkeypatch):
    server = FakeLangfuse()
    _switch_on(monkeypatch, server.url)
    yield server
    tracing.reset()
    server.close()


def sent_now(server: FakeLangfuse) -> None:
    tracing.flush()


# --------------------------------------------------------------------------- #
# Off
# --------------------------------------------------------------------------- #

def test_off_without_keys_and_nothing_changes(saved_database, neha):  # noqa: F811
    tracing.reset()
    assert not tracing.enabled() and tracing.client() is None and tracing.callbacks() == []
    assert tracing.status() == {"on": False, "where": None, "connected": False}
    answer = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"})
    assert answer.status_code == 200
    run = query_one("SELECT traceId, traceObservationId FROM agent_runs ORDER BY rowid DESC LIMIT 1")
    assert run["traceId"] is None and run["traceObservationId"] is None


# --------------------------------------------------------------------------- #
# Hiding names
# --------------------------------------------------------------------------- #

def two_part_name() -> dict:
    everyone = users.get_users()
    names = {u["name"].lower() for u in everyone}
    return next(u for u in everyone if len(u["name"].split()) == 2 and u.get("email")
                and all(len(p) >= 3 for p in u["name"].split()) and u["name"].split()[0].lower() not in names)


def test_names_and_email_addresses_are_hidden(saved_database):  # noqa: F811
    tracing.reset()
    person = two_part_name()
    first, last = person["name"].split()
    text = (f"{person['name']} ({person['email']}) asked; {first} is close and {last} agrees. "
            f"{person['name'].upper()} and {first.lower()}ville stay apart. Mail a.b@example.org.")
    hidden = tracing.mask(data={"prompt": text, "list": [text], "n": 3, "ok": True, "none": None})
    out = hidden["prompt"]
    assert person["name"] not in out and person["email"] not in out and first not in out and last not in out
    assert "[email]" in out and "a.b@example.org" not in out
    assert out.count(f"[person {person['id']}]") == 2            # whole names, in any case, with their id
    assert out.count("[person]") == 2                            # each part of a name on its own
    assert f"{first.lower()}ville" in out                         # a name inside another word is left
    assert hidden["list"] == [out] and hidden["n"] == 3 and hidden["ok"] is True and hidden["none"] is None


def test_objects_are_hidden_by_their_text(saved_database):  # noqa: F811
    from langchain_core.messages import HumanMessage
    tracing.reset()
    name = users.get_user_by_id(NEHA)["name"]
    out = tracing.mask(data=[HumanMessage(content=f"Coach {name} please")])
    assert name not in json.dumps(out) and f"[person {NEHA}]" in json.dumps(out)


def test_when_the_names_cannot_be_read_nothing_is_sent_with_them(saved_database, monkeypatch):  # noqa: F811
    tracing.reset()

    def broken():
        raise RuntimeError("database locked")

    monkeypatch.setattr(users, "get_users", broken)
    with pytest.raises(RuntimeError):
        tracing.mask(data="Neha Kapoor")                       # Langfuse then withholds the value
    assert tracing.hidden("Neha Kapoor") == tracing.WITHHELD


# --------------------------------------------------------------------------- #
# On
# --------------------------------------------------------------------------- #

def test_a_run_is_a_trace_with_its_model_request_and_the_verdict(saved_database, neha, gemini, langfuse):  # noqa: F811
    person = users.get_user_by_id(NEHA)
    said = f"{person['name']}, you are at 97% readiness; write to {person['email']}."
    gemini.reply_for = lambda path, body: said
    gemini.connect()
    answer = neha.post("/api/ai/orchestrator", json={"prompt": f"I am {person['name']}. How am I doing?",
                                                     "agent": "concierge"}).json()
    assert answer["response"] == said                                       # the work is unchanged
    run = query_one("SELECT id, traceId, traceObservationId, verdict FROM agent_runs "
                    "WHERE agent = 'concierge_chat' ORDER BY rowid DESC LIMIT 1")
    assert run["traceId"] and run["traceObservationId"] and run["verdict"] == "needs_review"
    sent_now(langfuse)

    spans = [s for s in langfuse.spans if s["trace"] == run["traceId"]]
    root = next(s for s in spans if s["id"] == run["traceObservationId"])
    assert root["name"] == "Learning Concierge"
    assert root["attrs"]["langfuse.observation.type"] == "agent"
    assert root["attrs"]["user.id"] == NEHA and "Learning Concierge" in root["attrs"]["langfuse.trace.tags"]
    model = [s for s in spans if s["attrs"].get("langfuse.observation.type") == "generation"]
    assert len(model) == 1 and model[0]["parent"] == root["id"]
    assert model[0]["attrs"]["langfuse.observation.model.name"] == ai.MODEL
    assert "97% readiness" in model[0]["attrs"]["langfuse.observation.output"]

    scores = {s["name"]: s for s in langfuse.scores if s.get("traceId") == run["traceId"]}
    assert scores["verifier"]["value"] == "needs_review" and scores["verifier"]["dataType"] == "CATEGORICAL"
    assert scores["verifier"]["observationId"] == run["traceObservationId"]
    assert "97%" in scores["verifier"]["comment"]
    assert scores["verifier_checks_passed"]["value"] == 0
    assert scores["fell_back"]["value"] == 0 and scores["fell_back"]["dataType"] == "BOOLEAN"

    everything = langfuse.sent()
    for private in (person["name"], person["email"], person["name"].split()[-1]):
        assert private not in everything, private
    assert f"[person {NEHA}]" in everything and "[email]" in everything


def test_a_person_checking_the_output_is_scored_on_its_run(saved_database, neha, manager, gemini, langfuse):  # noqa: F811
    gemini.reply_for = lambda path, body: "You are at 97% readiness."
    gemini.connect()
    neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"})
    run = query_one("SELECT id, traceId FROM agent_runs WHERE agent = 'concierge_chat' ORDER BY rowid DESC LIMIT 1")
    name = users.get_user_by_id(NEHA)["name"]
    checked = manager.post(f"/api/workflow/runs/{run['id']}/review",
                           json={"note": f"Asked {name}: the 97% was a typo for 79%."})
    assert checked.status_code == 200, checked.text
    sent_now(langfuse)
    mine = [s for s in langfuse.scores if s.get("traceId") == run["traceId"] and s["name"] == "person_check"]
    assert len(mine) == 1 and mine[0]["value"] == "checked"
    assert name not in mine[0]["comment"] and "typo" in mine[0]["comment"]
    assert checked.json()["run"]["traceUrl"] == f"{langfuse.url}/project/proj-test/traces/{run['traceId']}"


def test_a_run_without_a_model_is_traced_and_marked_as_fallen_back(saved_database, neha, langfuse):  # noqa: F811
    neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"})   # no model set up
    run = query_one("SELECT traceId FROM agent_runs WHERE agent = 'concierge_chat' ORDER BY rowid DESC LIMIT 1")
    sent_now(langfuse)
    spans = [s for s in langfuse.spans if s["trace"] == run["traceId"]]
    assert [s["name"] for s in spans] == ["Learning Concierge"]            # no model request was sent
    fell = [s for s in langfuse.scores if s.get("traceId") == run["traceId"] and s["name"] == "fell_back"]
    assert len(fell) == 1 and fell[0]["value"] == 1 and fell[0]["comment"] == "0 of 1 model requests answered."


def test_the_workflow_page_says_where_traces_go(saved_database, manager, langfuse):  # noqa: F811
    tracing.start()
    for _ in range(50):                                         # Langfuse is asked for the project at start
        if tracing.status()["connected"]:
            break
        threading.Event().wait(0.05)
    shown = manager.get("/api/workflow/agents").json()["tracing"]
    assert shown == {"on": True, "where": langfuse.url, "connected": True}


def test_langfuse_down_does_not_stop_the_work(saved_database, neha, gemini, monkeypatch):  # noqa: F811
    down = FakeLangfuse(broken=True)
    _switch_on(monkeypatch, down.url)
    try:
        gemini.reply_for = lambda path, body: "Keep going."
        gemini.connect()
        answer = neha.post("/api/ai/orchestrator", json={"prompt": "How am I doing?", "agent": "concierge"})
        assert answer.status_code == 200 and answer.json()["response"] == "Keep going."
        sent_now(down)
        assert not tracing.status()["connected"]
    finally:
        tracing.reset()
        down.close()
