"""get_config / set_config handler tests against a real .env file."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.errors import ConfigInvalidError
from app.installer.env_file import read_env, write_env
from app.mcp.get_config.handler import handle as get_config
from app.mcp.get_config.schema import GetConfigInput
from app.mcp.set_config.handler import handle as set_config
from app.mcp.set_config.schema import SetConfigInput


@pytest.fixture()
def env_file(deps, full_env) -> Path:
    root = Path(deps.settings.corpus_root)
    write_env(root, full_env)
    return root / ".env"


async def test_get_config_masks_secrets(deps, meta, env_file):
    result = await get_config(GetConfigInput(), deps, meta)

    assert result["values"]["BETTERAI_POSTGRES_DSN"] == "***"
    assert result["values"]["BETTERAI_OPENROUTER_AGENT_MODEL"] == "provider/judge-model"
    assert "BETTERAI_OPENROUTER_AGENT_MODEL" in result["editable_keys"]


async def test_get_config_without_env_fails_loud(deps, meta):
    with pytest.raises(ConfigInvalidError):
        await get_config(GetConfigInput(), deps, meta)


async def test_set_config_rejects_non_editable_key(deps, meta, env_file):
    with pytest.raises(ConfigInvalidError):
        await set_config(
            SetConfigInput(values={"BETTERAI_TOKEN_PATH": "/tmp/x"}), deps, meta
        )


async def test_set_config_rejects_invalid_value(deps, meta, env_file):
    with pytest.raises(ConfigInvalidError):
        await set_config(
            SetConfigInput(values={"BETTERAI_HYBRID_ALPHA": "not-a-float"}), deps, meta
        )
    # Nothing was written: the file still holds the original value.
    assert read_env(env_file)["BETTERAI_HYBRID_ALPHA"] == "0.7"


async def test_set_config_updates_with_backup_and_restart_hint(deps, meta, env_file):
    result = await set_config(
        SetConfigInput(values={"BETTERAI_OPENROUTER_AGENT_MODEL": "provider/new-judge"}),
        deps,
        meta,
    )

    assert result["updated"] == ["BETTERAI_OPENROUTER_AGENT_MODEL"]
    assert result["restart_required"] is True
    assert "betterai start" in result["restart_hint"]
    assert read_env(env_file)["BETTERAI_OPENROUTER_AGENT_MODEL"] == "provider/new-judge"
    assert list(env_file.parent.glob(".env.bak.*"))
    assert (env_file.stat().st_mode & 0o777) == 0o600
