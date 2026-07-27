"""set_config — update whitelisted `.env` keys with full validation.

Validation strategy: merge the requested values into the current file
mapping and run Settings.from_env on the result, so every typed
validator in the runtime settings layer applies before a byte is
written; its BAI-120/121 errors propagate untouched. The rewrite backs
up the previous `.env` (never clobbers) and the tool NEVER restarts the
stack: a compose restart from inside the container recreates the very
service running this call. The caller restarts host-side.
"""

from __future__ import annotations

from pathlib import Path

from app.deps import CallMeta, Deps, ProgressFn
from app.errors import Errors
from app.installer.env_file import read_env, write_env
from app.mcp.set_config.schema import SetConfigInput
from app.settings import Settings

NAME = "set_config"
DESCRIPTION = (
    "Update BetterAI configuration keys in ~/.betterai/.env (whitelisted "
    "keys only — see get_config's editable_keys). Values are validated "
    "before writing and the previous .env is backed up. The change takes "
    "effect only after a restart: run `betterai start` on the host (never "
    "start_container — restarting from inside the container kills the "
    "in-flight call)."
)

EDITABLE_KEYS = (
    "BETTERAI_OPENROUTER_AGENT_MODEL",
    "BETTERAI_PROMPT_IMPROVER_MODEL",
    "BETTERAI_EDIT_GRANULARITY",
    "BETTERAI_READ_GATE",
    "BETTERAI_RECEIPT_GATE",
    "BETTERAI_COMMENT_VERBOSITY",
    "BETTERAI_HYBRID_ALPHA",
    "BETTERAI_HYBRID_FUSION",
    "BETTERAI_SIMILARITY_THRESHOLD",
    "BETTERAI_MAX_CANDIDATES",
    "BETTERAI_REQUIRED_READS_MAX",
    "BETTERAI_SKILLS_REPO_URL",
    "BETTERAI_SKILLS_SYNC_TTL",
    "BETTERAI_PLAN_GLOB",
)


async def handle(
    input: SetConfigInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    if not input.values:
        raise Errors.config_invalid("values", "no keys given")
    unknown = sorted(set(input.values) - set(EDITABLE_KEYS))
    if unknown:
        raise Errors.config_invalid(
            "values", f"not editable: {unknown}; editable: {list(EDITABLE_KEYS)}"
        )
    root = Path(deps.settings.corpus_root)
    merged = read_env(root / ".env") | dict(input.values)
    Settings.from_env(merged)  # typed BAI-120/121 on any invalid value
    write_env(root, merged)
    deps.audit.record("config_update", {"keys": sorted(input.values)}, meta)
    return {
        "updated": sorted(input.values),
        "restart_required": True,
        "restart_hint": (
            "run `betterai start` on the host to apply — restarting from "
            "inside the container kills the in-flight tool call"
        ),
    }
