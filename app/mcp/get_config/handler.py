"""get_config — read the BetterAI `.env` with secrets masked."""

from __future__ import annotations

from pathlib import Path

from app.deps import CallMeta, Deps, ProgressFn
from app.installer.env_file import read_env
from app.mcp.get_config.schema import GetConfigInput
from app.mcp.set_config.handler import EDITABLE_KEYS

NAME = "get_config"
DESCRIPTION = (
    "Read the BetterAI configuration (~/.betterai/.env). Secret-bearing "
    "values are masked. editable_keys lists exactly what set_config will "
    "accept."
)

MASKED_KEYS = ("BETTERAI_POSTGRES_PASSWORD", "BETTERAI_POSTGRES_DSN")


async def handle(
    input: GetConfigInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    values = read_env(Path(deps.settings.corpus_root) / ".env")
    masked = {
        key: ("***" if key in MASKED_KEYS else value) for key, value in values.items()
    }
    return {"values": masked, "editable_keys": list(EDITABLE_KEYS)}
