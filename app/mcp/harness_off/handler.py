"""harness_off — unwire client harnesses (clean sentinel-block revert),
proxied to the host. Shares run_harness with harness_on."""

from __future__ import annotations

from app.deps import CallMeta, Deps, ProgressFn
from app.mcp.harness_off.schema import HarnessOffInput
from app.mcp.harness_on.handler import run_harness

NAME = "harness_off"
DESCRIPTION = (
    "Remove BetterAI wiring from client configs (claude/codex/generic); "
    "sentinel blocks make this a clean revert. Requires the host UI "
    "server; on BAI-611 run the command named in the error on the host."
)


async def handle(
    input: HarnessOffInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    return await run_harness("off", input.clients, deps)
