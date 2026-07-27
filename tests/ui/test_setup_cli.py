"""Tests for `betterai setup` and the open_or_run_setup helper."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.installer.install_env import betterai_root
from app.ui.server import open_or_run_setup


def write_fake_heartbeat(user_home: str, port: int) -> None:
    path = Path(betterai_root(user_home)) / "ui" / "server.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"port": port, "pid": 1, "ts": "2026-01-01T00:00:00+00:00"}))


def test_alive_ui_reuses_server_and_opens_browser(tmp_path, monkeypatch):
    write_fake_heartbeat(str(tmp_path), 7788)
    monkeypatch.setattr(
        "httpx.get",
        lambda url, timeout: httpx.Response(
            200, json={"service": "betterai-ui"}, request=httpx.Request("GET", url)
        ),
    )
    opened = {}
    monkeypatch.setattr("app.ui.server.webbrowser.open", lambda url: opened.update(url=url))
    started = []
    monkeypatch.setattr("app.ui.server.run_ui", lambda *a, **k: started.append(k))

    open_or_run_setup(str(tmp_path), session_id="abc123")

    assert opened["url"] == "http://127.0.0.1:7788/#/setup/abc123"
    assert not started


def test_dead_heartbeat_starts_fresh_server(tmp_path, monkeypatch):
    write_fake_heartbeat(str(tmp_path), 7788)

    def refuse(url, timeout):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("httpx.get", refuse)
    started = []
    monkeypatch.setattr("app.ui.server.run_ui", lambda user_home, **k: started.append(k))

    open_or_run_setup(str(tmp_path), open_browser=False)

    assert started == [{"open_browser": False, "initial_path": "/#/setup"}]


def test_no_heartbeat_starts_fresh_server(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr("app.ui.server.run_ui", lambda user_home, **k: started.append(k))

    open_or_run_setup(str(tmp_path), session_id="s1", open_browser=True)

    assert started == [{"open_browser": True, "initial_path": "/#/setup/s1"}]


def test_cli_setup_command_delegates(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from app.cli import app

    calls = []
    monkeypatch.setattr(
        "app.ui.server.open_or_run_setup",
        lambda user_home, *, session_id, open_browser: calls.append((session_id, open_browser)),
    )
    monkeypatch.setenv("HOME", str(tmp_path))

    result = CliRunner().invoke(app, ["setup", "--no-open", "--session", "s9"])

    assert result.exit_code == 0
    assert calls == [("s9", False)]
