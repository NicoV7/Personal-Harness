"""Container→host bridge for setup tools.

The MCP server runs inside docker; anything host-side (opening a
browser, writing client configs) is performed by the host UI server.
Its port comes from the heartbeat file `<data>/ui/server.json` that
`betterai ui` / `betterai setup` write into the shared mount, and the
request crosses the boundary via host.docker.internal. Unreachable is
fail-loud BAI-611 whose message names the exact host command to run
instead — one attempt, no retries, no silent fallback.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.errors import Errors

HOST_GATEWAY = "host.docker.internal"
HOST_UI_TIMEOUT_S = 5.0


def heartbeat_port(data_root: str | Path) -> int | None:
    """Port from the UI heartbeat, or None when absent/unreadable."""
    heartbeat = Path(data_root) / "ui" / "server.json"
    try:
        return int(json.loads(heartbeat.read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def host_ui_post(
    data_root: str | Path, path: str, payload: dict, *, fallback_command: str
) -> dict:
    """One POST to the host UI server; BAI-611 when it cannot be reached."""
    port = heartbeat_port(data_root)
    if port is None:
        raise Errors.ui_unreachable("no UI heartbeat file", fallback_command)
    url = f"http://{HOST_GATEWAY}:{port}{path}"
    try:
        async with httpx.AsyncClient(timeout=HOST_UI_TIMEOUT_S) as client:
            response = await client.post(url, json=payload)
    except httpx.HTTPError as exc:
        raise Errors.ui_unreachable(f"{url}: {exc}", fallback_command) from exc
    body = _json_or_text(response)
    if response.status_code >= 400:
        # The host returned a typed envelope; surface its message verbatim.
        detail = body.get("message") if isinstance(body, dict) else str(body)
        raise Errors.config_invalid("host_ui", f"{path} failed: {detail}")
    return body if isinstance(body, dict) else {"body": body}


def _json_or_text(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        return response.text
