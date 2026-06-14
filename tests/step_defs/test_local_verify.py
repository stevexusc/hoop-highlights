"""Local VLM verify scenarios — every ask goes to a scripted in-process HTTP server.

The fake speaks the Ollama wire shape the verifier uses (GET /api/tags for the
probe, POST /api/generate for asks) and records every request, so scenarios can
assert on the wire behavior with no model and no real runtime. The runtime-absent
path needs no fake at all: the suite-wide guard in tests/conftest.py points the
endpoint at an unused port.
"""
import http.server
import json
import threading

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

scenarios("local_verify.feature")


def _record(ctx: dict, name: str, result: tuple[int, str, str]) -> None:
    ctx["results"][name] = result
    ctx["last"] = result


class _ScriptedVLMHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep scenario output clean
        pass

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.probes += 1
        if self.path == "/api/tags":
            self._send(200, json.dumps({"models": [{"name": "gemma4:e2b"}]}).encode())
        else:
            self._send(404, b"{}")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        self.server.asks.append(payload)
        if self.server.fail:
            self._send(500, b'{"error": "scripted failure"}')
            return
        self._send(200, json.dumps({"response": self.server.answer, "done": True}).encode())


@pytest.fixture
def scripted_vlm(ctx, monkeypatch):
    """Factory: start a scripted local 'Ollama' and point the verifier at it."""
    servers = []

    def _start(answer: str = "yes", fail: bool = False):
        httpd = http.server.HTTPServer(("127.0.0.1", 0), _ScriptedVLMHandler)
        httpd.answer, httpd.fail = answer, fail
        httpd.asks, httpd.probes = [], 0
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        monkeypatch.setenv("HOOPCLIPS_OLLAMA_URL", f"http://127.0.0.1:{httpd.server_port}")
        ctx["vlm"] = httpd
        return httpd

    yield _start
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


# --- Given: scripted local runtimes --------------------------------------------

@given("a scripted local VLM that answers yes")
def given_vlm_yes(scripted_vlm):
    scripted_vlm("Yes")


@given("a scripted local VLM that answers no")
def given_vlm_no(scripted_vlm):
    scripted_vlm("No")


@given(parsers.parse('a scripted local VLM that answers "{answer}"'))
def given_vlm_custom(scripted_vlm, answer):
    scripted_vlm(answer)


@given("a scripted local VLM that errors on every ask")
def given_vlm_failing(scripted_vlm):
    scripted_vlm(fail=True)


# --- When ----------------------------------------------------------------------

@when("I run detect with the rim detector skipping the verify pass")
def when_detect_rim_no_verify(ctx, invoke):
    argv = ["detect", "--video", ctx["video"], "--detector", "rim",
            "--workdir", ctx["workdir"], "--rim", ctx["rim_spec"], "--no-verify"]
    _record(ctx, "detect", invoke(argv))


# --- Then ----------------------------------------------------------------------

def _event(ctx, idx: int):
    from hoopclips.events import load_events

    events = load_events(ctx["workdir"] / "candidates.json")
    assert idx <= len(events), f"no candidate {idx}; only {len(events)} events"
    return events[idx - 1]


@then(parsers.parse("candidate event {idx:d} is marked verified"))
def then_event_verified(ctx, idx):
    event = _event(ctx, idx)
    assert "verified" in event.note.lower() and "unverified" not in event.note.lower(), (
        f"event {idx} note does not mark it verified: {event.note!r}"
    )


@then(parsers.parse("candidate event {idx:d} is marked unverified"))
def then_event_unverified(ctx, idx):
    event = _event(ctx, idx)
    assert "unverified" in event.note.lower(), (
        f"event {idx} note does not mark it unverified: {event.note!r}"
    )


@then(parsers.parse("candidate event {idx:d} has confidence of at least {limit:g}"))
def then_confidence_at_least(ctx, idx, limit):
    event = _event(ctx, idx)
    assert event.confidence >= limit, (
        f"event {idx} confidence {event.confidence}, wanted >= {limit}"
    )


@then(parsers.parse("candidate event {idx:d} has confidence below {limit:g}"))
def then_confidence_below(ctx, idx, limit):
    event = _event(ctx, idx)
    assert event.confidence < limit, (
        f"event {idx} confidence {event.confidence}, wanted < {limit}"
    )


@then("every scripted VLM request carried exactly one image")
def then_one_image_per_request(ctx):
    asks = ctx["vlm"].asks
    assert asks, "precondition: the scripted VLM must have been asked something"
    for payload in asks:
        images = payload.get("images") or []
        assert len(images) == 1, f"ask carried {len(images)} images: {sorted(payload)}"


@then("the scripted local VLM received no requests")
def then_no_requests(ctx):
    server = ctx["vlm"]
    assert not server.asks and server.probes == 0, (
        f"expected no traffic, saw {server.probes} probe(s) and {len(server.asks)} ask(s)"
    )
