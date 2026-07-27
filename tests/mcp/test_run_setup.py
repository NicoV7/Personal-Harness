"""run_setup handler tests: journal writes, cold-start launch_command,
heartbeat URL, and host-UI browser open (boundary-mocked)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.errors import ConfigInvalidError, SetupSessionNotFoundError
from app.mcp.run_setup.handler import handle
from app.mcp.run_setup.schema import RunSetupInput
from app.setup_journal import create_session, read_events


def test_goto_step_schema_advertises_the_wizard_steps():
    # An agent should discover valid steps from the schema, not by triggering
    # a rejection. The enum mirrors app.setup_journal.WIZARD_STEPS.
    from app.setup_journal import WIZARD_STEPS

    schema = RunSetupInput.model_json_schema()
    assert schema["properties"]["goto_step"]["enum"] == list(WIZARD_STEPS)


async def test_new_session_without_ui_returns_launch_command(deps, meta):
    result = await handle(RunSetupInput(say="welcome!"), deps, meta)

    assert result["ui_running"] is False
    assert result["launch_command"] == f"betterai setup --session {result['session_id']}"
    events = read_events(Path(deps.settings.corpus_root), result["session_id"])
    assert [event["type"] for event in events] == ["say"]
    assert result["appended"] == [1]


async def test_prefill_and_goto_append_in_order(deps, meta, monkeypatch):
    async def fake_open(root, path, payload, *, fallback_command):
        return {"url": f"http://127.0.0.1:7788/#/setup/{payload['session_id']}"}

    monkeypatch.setattr("app.mcp.run_setup.handler.host_ui_post", fake_open)

    result = await handle(
        RunSetupInput(prefill={"judge_model": "m"}, goto_step="judge_model"), deps, meta
    )

    assert result["ui_running"] is True
    assert result["url"].endswith(result["session_id"])
    events = read_events(Path(deps.settings.corpus_root), result["session_id"])
    assert [event["type"] for event in events] == ["prefill", "goto"]


async def test_secret_prefill_rejected(deps, meta):
    with pytest.raises(ConfigInvalidError):
        await handle(RunSetupInput(prefill={"openrouter_key": "sk-or-x"}), deps, meta)


async def test_unknown_session_raises(deps, meta):
    with pytest.raises(SetupSessionNotFoundError):
        await handle(RunSetupInput(session_id="nope"), deps, meta)


async def test_no_open_with_heartbeat_reports_url(deps, meta):
    root = Path(deps.settings.corpus_root)
    session_id = create_session(root)
    heartbeat = root / "ui" / "server.json"
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text(json.dumps({"port": 7788, "pid": 1, "ts": "t"}))

    result = await handle(
        RunSetupInput(session_id=session_id, open_browser=False), deps, meta
    )

    assert result["ui_running"] is True
    assert result["url"] == f"http://127.0.0.1:7788/#/setup/{session_id}"
    assert "launch_command" not in result
