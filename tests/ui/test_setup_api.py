"""Host setup API tests: boundary mocks only (OpenRouter HTTP, docker
subprocess, browser); install runs the real perform_install against a
throwaway HOME."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app.installer.install_env import betterai_root
from app.ui.setup_api import setup_routes, write_heartbeat


@pytest.fixture()
def user_home(tmp_path) -> str:
    return str(tmp_path)


def make_client(user_home: str, *, key_status: int = 200) -> TestClient:
    transport = httpx.MockTransport(lambda request: httpx.Response(key_status, json={"data": []}))
    app = Starlette(routes=setup_routes(user_home, key_transport=transport))
    return TestClient(app)


def test_ping(user_home):
    client = make_client(user_home)
    assert client.get("/api/local/ping").json() == {"service": "betterai-ui"}


def test_detect_cold_start_reports_missing_and_persists_snapshot(user_home):
    client = make_client(user_home)

    payload = client.get("/api/local/setup/detect").json()

    assert payload["key_present"] is False
    assert payload["failures"] > 0
    snapshot = Path(betterai_root(user_home)) / "doctor-latest.json"
    assert json.loads(snapshot.read_text())["failures"] == payload["failures"]


def test_session_and_state_roundtrip(user_home):
    client = make_client(user_home)
    session_id = client.post("/api/local/setup/session").json()["session_id"]

    response = client.post(
        f"/api/local/setup/{session_id}/state",
        json={"step": "install", "completed": ["welcome"], "answers": {"judge_model": "m"}},
    )

    assert response.json()["state"]["step"] == "install"
    missing = client.post(
        "/api/local/setup/unknown/state", json={"step": "install", "completed": []}
    )
    assert missing.status_code == 404
    assert missing.json()["error"] == "BAI-612"


def test_key_rejected_and_accepted(user_home):
    rejected = make_client(user_home, key_status=401).post(
        "/api/local/setup/key", json={"key": "sk-or-bad"}
    )
    assert rejected.status_code == 500  # ConfigInvalidError.http_status
    assert rejected.json()["error"] == "BAI-121"

    accepted = make_client(user_home).post("/api/local/setup/key", json={"key": "sk-or-good"})
    assert accepted.json() == {"written": True}
    key_path = Path(betterai_root(user_home)) / "openrouter-key"
    assert key_path.read_text().strip() == "sk-or-good"
    assert (key_path.stat().st_mode & 0o777) == 0o600

    empty = make_client(user_home).post("/api/local/setup/key", json={"key": " "})
    assert empty.json()["error"] == "BAI-121"


def test_install_requires_key_then_runs_real_installer(user_home):
    client = make_client(user_home)
    no_key = client.post("/api/local/setup/install", json={"judge_model": "openai/gpt-5.2"})
    assert no_key.json()["error"] == "BAI-121"

    client.post("/api/local/setup/key", json={"key": "sk-or-good"})
    first = client.post("/api/local/setup/install", json={"judge_model": "openai/gpt-5.2"})
    assert first.status_code == 200

    root = Path(betterai_root(user_home))
    env_path = root / ".env"
    assert (env_path.stat().st_mode & 0o777) == 0o600
    assert "BETTERAI_OPENROUTER_AGENT_MODEL=openai/gpt-5.2" in env_path.read_text()
    assert (root / "token").stat().st_mode & 0o777 == 0o600

    # Idempotent re-run: .env is backed up, token survives.
    token_before = (root / "token").read_text()
    second = client.post("/api/local/setup/install", json={"judge_model": "openai/gpt-5.2"})
    assert second.status_code == 200
    assert (root / "token").read_text() == token_before
    assert list(root.glob(".env.bak.*"))


def test_start_reports_compose_failure(user_home, monkeypatch):
    class FakeResult:
        returncode = 1
        stdout = ""
        stderr = "Error response from daemon: Ports are not available: 7777\n"

    monkeypatch.setattr("app.ui.setup_api.subprocess.run", lambda *a, **k: FakeResult())
    response = make_client(user_home).post("/api/local/setup/start")
    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "BAI-606"
    # The real docker cause (port conflict) must reach the browser, not a fixed string.
    assert "7777" in body["message"]


def test_harness_status_and_bad_action(user_home):
    client = make_client(user_home)
    statuses = client.post(
        "/api/local/setup/harness", json={"action": "status", "clients": ["claude"]}
    ).json()["clients"]
    assert statuses[0]["client"] == "claude"
    assert statuses[0]["installed"] is False

    bad = client.post("/api/local/setup/harness", json={"action": "explode"})
    assert bad.json()["error"] == "BAI-121"


def test_open_uses_heartbeat_port(user_home, monkeypatch):
    client = make_client(user_home)
    session_id = client.post("/api/local/setup/session").json()["session_id"]
    write_heartbeat(user_home, 7788)
    opened = {}
    monkeypatch.setattr("app.ui.setup_api.webbrowser.open", lambda url: opened.update(url=url))

    response = client.post("/api/local/setup/open", json={"session_id": session_id})

    assert response.json()["opened"] is True
    assert opened["url"] == f"http://127.0.0.1:7788/#/setup/{session_id}"
    missing = client.post("/api/local/setup/open", json={"session_id": "nope"})
    assert missing.status_code == 404
