"""harness_on — wire client harnesses, proxied to the host.

Client configs (~/.claude/settings.json, ~/.codex/config.toml) are not
mounted into the container, so the actual write happens on the host UI
server; this tool is the container-side lever. harness_off and
harness_status share `run_harness` from this module.
"""

from __future__ import annotations

from pathlib import Path

from app.deps import CallMeta, Deps, ProgressFn
from app.errors import Errors
from app.installer.adapters import CLIENT_NAMES
from app.mcp.harness_on.schema import HarnessOnInput
from app.mcp.host_ui import host_ui_post

NAME = "harness_on"
DESCRIPTION = (
    "Wire BetterAI into client configs (claude/codex/generic): hooks, MCP "
    "registration, stdio bridge. Safe to re-run — this is the canonical "
    "re-wiring command. Requires the host UI server (`betterai ui` or "
    "`betterai setup`); on BAI-611 run the command named in the error on "
    "the host instead."
)


async def run_harness(action: str, clients: list[str], deps: Deps) -> dict:
    unknown = sorted(set(clients) - set(CLIENT_NAMES))
    if unknown:
        raise Errors.config_invalid(
            "clients", f"unknown clients {unknown}; allowed: {list(CLIENT_NAMES)}"
        )
    if not clients:
        raise Errors.config_invalid("clients", "at least one client is required")
    fallback = f"betterai harness {action} --clients {','.join(clients)}"
    return await host_ui_post(
        Path(deps.settings.corpus_root),
        "/api/local/setup/harness",
        {"action": action, "clients": clients},
        fallback_command=fallback,
    )


async def handle(
    input: HarnessOnInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    return await run_harness("on", input.clients, deps)
