"""Tests for the shared execution-endpoint authentication.

Covers the house pattern from auth.py as wired into every SLLM server:
(a) an unauthenticated execution request is rejected (401) and the
task/code does NOT run; (b) a wrong key is rejected; (c) the correct key
lets the request proceed; (d) with no key configured, execution is
rejected (503, fail closed) while read-only health/status still answer.
"""

import http.client
import threading

import pytest

import auth

KEY = "test-key-123"
WRONG = "wrong-key-999"


# ---------------------------------------------------------------------------
# The shared helper itself
# ---------------------------------------------------------------------------

def test_helper_no_key_configured_fails_closed(monkeypatch):
    """With no key configured anywhere, check_auth reports 503 (not configured) even when the caller presents a key."""
    monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
    status, message = auth.check_auth({"X-API-Key": KEY})
    assert status == 503
    assert "not configured" in message


def test_helper_missing_and_wrong_key_rejected(monkeypatch):
    """With a key configured, a missing key and a wrong key both get 401."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    assert auth.check_auth({})[0] == 401
    assert auth.check_auth({"X-API-Key": WRONG})[0] == 401
    assert auth.check_auth({"Authorization": f"Bearer {WRONG}"})[0] == 401


def test_helper_correct_key_accepted_via_both_headers(monkeypatch):
    """The correct key is accepted via X-API-Key and via Authorization Bearer."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    assert auth.check_auth({"X-API-Key": KEY})[0] == 200
    assert auth.check_auth({"Authorization": f"Bearer {KEY}"})[0] == 200


def test_helper_explicit_key_overrides_env(monkeypatch):
    """An explicitly configured key (the daemon's --api-key) wins over the environment variable."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, WRONG)
    assert auth.check_auth({"X-API-Key": KEY}, configured_key=KEY)[0] == 200
    assert auth.check_auth({"X-API-Key": WRONG}, configured_key=KEY)[0] == 401


def test_client_auth_headers_carry_configured_key(monkeypatch):
    """client_auth_headers returns the X-API-Key header when a key is configured and no headers when it is not."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    assert auth.client_auth_headers() == {"X-API-Key": KEY}
    monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
    assert auth.client_auth_headers() == {}


# ---------------------------------------------------------------------------
# Production GUI (gui_prod.py, Flask)
# ---------------------------------------------------------------------------

class FakeProdRunner:
    """Stand-in runner for gui_prod: records chat calls and answers with a canned response."""

    def __init__(self):
        """Create the fake runner with an empty call log and a settable model attribute."""
        self.calls = []
        self.model = "fake-model"

    def chat(self, messages):
        """Record the chat call and return a canned assistant message."""
        self.calls.append(messages)
        return {"message": {"content": "pong"}}

    def run_task(self, task):
        """Record the task and return a canned code string."""
        self.calls.append(task)
        return "# pong"


@pytest.fixture()
def prod_client(monkeypatch):
    """Provide the gui_prod Flask test client with a fake runner installed."""
    import gui_prod

    fake = FakeProdRunner()
    monkeypatch.setattr(gui_prod, "get_runner", lambda force=False: fake)
    gui_prod.app.config.update(TESTING=True)
    return gui_prod.app.test_client(), fake


def test_prod_chat_unauthenticated_rejected_and_not_run(prod_client, monkeypatch):
    """gui_prod /api/chat without a key returns 401 and the runner is never called; a wrong key is also 401."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    client, fake = prod_client
    resp = client.post("/api/chat", json={"message": "hi"})
    assert resp.status_code == 401
    resp = client.post("/api/chat", json={"message": "hi"}, headers={"X-API-Key": WRONG})
    assert resp.status_code == 401
    assert fake.calls == []


def test_prod_chat_correct_key_proceeds(prod_client, monkeypatch):
    """gui_prod /api/chat with the correct key runs and returns the runner's response."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    client, fake = prod_client
    resp = client.post("/api/chat", json={"message": "hi"}, headers={"X-API-Key": KEY})
    assert resp.status_code == 200
    assert resp.get_json()["response"] == "pong"
    assert len(fake.calls) == 1


def test_prod_no_key_configured_fails_closed_but_pages_open(prod_client, monkeypatch):
    """With no key configured, gui_prod execution and system endpoints answer 503 while the home page and model list still answer."""
    monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
    client, fake = prod_client
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 503
    assert client.post("/api/code", json={"task": "x"}).status_code == 503
    assert client.get("/api/set_engine?engine=mock").status_code == 503
    assert client.get("/api/system").status_code == 503
    assert fake.calls == []
    assert client.get("/").status_code == 200
    assert client.get("/api/models").status_code == 200


def test_prod_system_requires_key(prod_client, monkeypatch):
    """gui_prod /api/system (platform, CPU, RAM details) requires the key and answers with it."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    client, _fake = prod_client
    assert client.get("/api/system").status_code == 401
    resp = client.get("/api/system", headers={"Authorization": f"Bearer {KEY}"})
    assert resp.status_code == 200
    assert "cpu_cores" in resp.get_json()


# ---------------------------------------------------------------------------
# Flask GUI (gui_flask.py)
# ---------------------------------------------------------------------------

class FakeFlaskRunner:
    """Stand-in runner for gui_flask: records run_task calls."""

    provider = "mock"
    model = "fake-model"

    def __init__(self):
        """Create the fake runner with an empty task log."""
        self.tasks = []

    def run_task(self, task):
        """Record the task and return a canned result naming it."""
        self.tasks.append(task)
        return f"ran: {task}"


@pytest.fixture()
def flask_client(monkeypatch):
    """Provide the gui_flask test client with a fake runner installed."""
    import gui_flask

    fake = FakeFlaskRunner()
    monkeypatch.setattr(gui_flask, "get_runner", lambda: fake)
    gui_flask.app.config.update(TESTING=True)
    return gui_flask.app.test_client(), fake


def test_flask_execute_unauthenticated_rejected_and_not_run(flask_client, monkeypatch):
    """gui_flask /execute without a key returns 401 and the task never reaches the runner; a wrong key is also 401."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    client, fake = flask_client
    assert client.get("/execute?task=ping").status_code == 401
    assert client.get("/execute?task=ping", headers={"X-API-Key": WRONG}).status_code == 401
    assert fake.tasks == []


def test_flask_execute_correct_key_runs(flask_client, monkeypatch):
    """gui_flask /execute with the correct key runs the task and returns its result."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    client, fake = flask_client
    resp = client.get("/execute?task=ping", headers={"X-API-Key": KEY})
    assert resp.status_code == 200
    assert resp.get_data(as_text=True) == "ran: ping"
    assert fake.tasks == ["ping"]


def test_flask_no_key_configured_fails_closed_but_status_open(flask_client, monkeypatch):
    """With no key configured, gui_flask /execute answers 503 and runs nothing, while /status still answers."""
    monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
    client, fake = flask_client
    assert client.get("/execute?task=ping").status_code == 503
    assert fake.tasks == []
    assert client.get("/status").status_code == 200


# ---------------------------------------------------------------------------
# Simple GUI (gui.py, http.server)
# ---------------------------------------------------------------------------

@pytest.fixture()
def simple_gui_server():
    """Run gui.py's Handler on an ephemeral localhost port for the duration of a test."""
    import http.server

    import gui

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gui.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _get(port, path, headers=None):
    """GET a path from a local test server and return (status, body text)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read().decode()
    conn.close()
    return resp.status, body


def test_simple_gui_execute_and_files_require_key(simple_gui_server, monkeypatch):
    """gui.py /execute and /files reject missing and wrong keys with 401 and answer with the correct key; the home page stays open."""
    monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
    port = simple_gui_server
    assert _get(port, "/execute?task=ping")[0] == 401
    assert _get(port, "/execute?task=ping", {"X-API-Key": WRONG})[0] == 401
    assert _get(port, "/files?folder=core")[0] == 401
    status, body = _get(port, "/execute?task=ping", {"X-API-Key": KEY})
    assert status == 200
    assert "Query submitted: ping" in body
    assert _get(port, "/files?folder=core", {"X-API-Key": KEY})[0] == 200
    assert _get(port, "/")[0] == 200


def test_simple_gui_no_key_configured_fails_closed(simple_gui_server, monkeypatch):
    """With no key configured, gui.py /execute answers 503 while the home page still answers."""
    monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
    port = simple_gui_server
    assert _get(port, "/execute?task=ping")[0] == 503
    assert _get(port, "/")[0] == 200


# ---------------------------------------------------------------------------
# Daemon (daemon.py, FastAPI) and its fallback handler
# ---------------------------------------------------------------------------

fastapi = pytest.importorskip("fastapi")


@pytest.fixture()
def daemon_client(monkeypatch):
    """Build daemon FastAPI test clients: one with a configured key, one with none (both on the mock backend)."""
    from fastapi.testclient import TestClient

    import daemon as daemon_module

    monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
    keyed = daemon_module.SLLMDaemon(
        daemon_module.DaemonConfig(api_key=KEY, prefer="mock")
    )
    keyless = daemon_module.SLLMDaemon(
        daemon_module.DaemonConfig(api_key=None, prefer="mock")
    )
    return TestClient(keyed.app), TestClient(keyless.app)


def test_daemon_execution_requires_key(daemon_client):
    """Daemon execution routes reject missing and wrong keys with 401 and accept the correct key; /health stays open."""
    keyed, _keyless = daemon_client
    for path, payload in (
        ("/execute", {"task": "ping"}),
        ("/v1/chat/completions", {"messages": [{"role": "user", "content": "ping"}]}),
        ("/v1/completions", {"prompt": "ping"}),
        ("/mcp/tools/call", {"tool": "list_directory", "arguments": {"path": "."}}),
    ):
        assert keyed.post(path, json=payload).status_code == 401, path
        assert keyed.post(
            path, json=payload, headers={"X-API-Key": WRONG}
        ).status_code == 401, path
        assert keyed.post(
            path, json=payload, headers={"X-API-Key": KEY}
        ).status_code == 200, path
    assert keyed.get("/health").status_code == 200


def test_daemon_no_key_configured_fails_closed(daemon_client):
    """With no key configured, daemon execution routes answer 503 while /health, / and /models still answer."""
    _keyed, keyless = daemon_client
    assert keyless.post("/execute", json={"task": "ping"}).status_code == 503
    assert keyless.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "ping"}]},
    ).status_code == 503
    assert keyless.post(
        "/mcp/tools/call", json={"tool": "list_directory", "arguments": {}}
    ).status_code == 503
    assert keyless.get("/health").status_code == 200
    assert keyless.get("/").status_code == 200
    assert keyless.get("/models").status_code == 200


def test_daemon_fallback_execute_requires_key(monkeypatch):
    """The daemon's fallback BasicHandler gates /execute with the same check: 503 with no key configured, 401 for a wrong key, 200 for the correct key."""
    import http.server

    import daemon as daemon_module

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), daemon_module.BasicHandler
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        def post_execute(headers=None):
            """POST an empty JSON body to the fallback server's /execute and return the status code."""
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("POST", "/execute", body="{}", headers=headers or {})
            resp = conn.getresponse()
            resp.read()
            conn.close()
            return resp.status

        monkeypatch.delenv(auth.API_KEY_ENV_VAR, raising=False)
        assert post_execute() == 503
        monkeypatch.setenv(auth.API_KEY_ENV_VAR, KEY)
        assert post_execute() == 401
        assert post_execute({"X-API-Key": WRONG}) == 401
        assert post_execute({"X-API-Key": KEY}) == 200
    finally:
        server.shutdown()
        server.server_close()
