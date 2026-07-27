"""harness_on/off/status handler tests; host UI boundary-mocked."""

from __future__ import annotations

import pytest

from app.errors import ConfigInvalidError, UiUnreachableError
from app.mcp.harness_off.handler import handle as harness_off
from app.mcp.harness_off.schema import HarnessOffInput
from app.mcp.harness_on.handler import handle as harness_on
from app.mcp.harness_on.schema import HarnessOnInput
from app.mcp.harness_status.handler import handle as harness_status
from app.mcp.harness_status.schema import HarnessStatusInput


def test_status_default_clients_match_on_and_off():
    # status must inspect exactly what "on" wires; a divergent default meant
    # harness_status() looked at 3 clients while harness_on() wired 2.
    assert (
        HarnessStatusInput().clients
        == HarnessOnInput().clients
        == HarnessOffInput().clients
    )


async def test_unknown_client_rejected(deps, meta):
    with pytest.raises(ConfigInvalidError):
        await harness_on(HarnessOnInput(clients=["emacs"]), deps, meta)


async def test_no_heartbeat_is_bai_611_with_fallback_command(deps, meta):
    with pytest.raises(UiUnreachableError) as excinfo:
        await harness_on(HarnessOnInput(clients=["claude"]), deps, meta)
    assert "betterai harness on --clients claude" in str(excinfo.value)

    with pytest.raises(UiUnreachableError) as excinfo:
        await harness_status(HarnessStatusInput(clients=["codex"]), deps, meta)
    assert "betterai harness status --clients codex" in str(excinfo.value)


async def test_actions_proxy_to_host(deps, meta, monkeypatch):
    calls = []

    async def fake_post(root, path, payload, *, fallback_command):
        calls.append(payload)
        return {"clients": [{"client": c, "installed": True} for c in payload["clients"]]}

    monkeypatch.setattr("app.mcp.harness_on.handler.host_ui_post", fake_post)

    on = await harness_on(HarnessOnInput(), deps, meta)
    off = await harness_off(HarnessOffInput(clients=["claude"]), deps, meta)

    assert on["clients"][0]["installed"] is True
    assert calls[0] == {"action": "on", "clients": ["claude", "codex"]}
    assert calls[1] == {"action": "off", "clients": ["claude"]}
