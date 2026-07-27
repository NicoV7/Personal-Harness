"""harness_status — read-only per-client wiring state, proxied to the
host (client configs are invisible from inside the container)."""

from __future__ import annotations

from app.deps import CallMeta, Deps, ProgressFn
from app.mcp.harness_on.handler import run_harness
from app.mcp.harness_status.schema import HarnessStatusInput

NAME = "harness_status"
DESCRIPTION = (
    "Report whether each client (claude/codex/generic) is wired into "
    "BetterAI. Read-only. Requires the host UI server; on BAI-611 run "
    "`betterai harness status` on the host."
)


async def handle(
    input: HarnessStatusInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    return await run_harness("status", input.clients, deps)
