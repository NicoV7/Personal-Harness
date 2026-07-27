"""setup_status handler tests; compose ps is boundary-mocked."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.installer.env_file import write_env
from app.mcp.setup_status.handler import handle
from app.mcp.setup_status.schema import SetupStatusInput
from app.setup_journal import create_session, write_state


@pytest.fixture(autouse=True)
def fake_compose(monkeypatch):
    monkeypatch.setattr(
        "app.mcp.setup_status.handler._run_compose",
        lambda settings, args: SimpleNamespace(
            stdout='[{"Service": "betterai", "Health": "healthy"}]'
        ),
    )


async def test_cold_start_reports_missing_env_and_hint(deps, meta):
    result = await handle(SetupStatusInput(), deps, meta)

    assert result["env"]["present"] is False
    assert result["env"]["missing"]  # every required key
    assert result["openrouter_key"]["present"] is False
    assert result["services"] == {"betterai": "healthy"}
    assert result["host"]["doctor"] is None
    assert "hint" in result["host"]


async def test_full_state_served_from_snapshots(deps, meta, full_env):
    root = Path(deps.settings.corpus_root)
    write_env(root, full_env)
    (root / "openrouter-key").write_text("sk-or-x\n")
    (root / "doctor-latest.json").write_text(
        json.dumps({"ts": "2026-07-20T00:00:00+00:00", "checks": [], "failures": 0})
    )
    session_id = create_session(root)
    write_state(root, session_id, step="harness", completed=["welcome", "install"])

    result = await handle(SetupStatusInput(), deps, meta)

    assert result["env"] == {"present": True, "missing": []}
    assert result["openrouter_key"] == {"present": True, "non_empty": True}
    assert result["index"] == {"redis": "ok", "postgres": "ok"}
    assert result["host"]["doctor"]["failures"] == 0
    assert result["host"]["doctor_age_s"] >= 0
    assert result["host"]["wizard"]["step"] == "harness"
