"""install_env_values is the ONE home for generation-time values: it
must cover every required runtime key with a concrete value and never
emit a placeholder."""

from __future__ import annotations

import json
from importlib.metadata import version

import pytest

from app.errors import ConfigInvalidError, ConfigMissingError
from app.installer.install_env import DEFAULT_IMAGE_REPO, default_image, install_env_values
from app.settings import REQUIRED_KEYS

JUDGE_OVERRIDE = {"BETTERAI_OPENROUTER_AGENT_MODEL": "vendor/test-judge-model"}
PLACEHOLDER_MARKERS = ("set_me", "changeme", "todo", "replace", "placeholder", "<", ">", "example.com")


def test_generated_env_contains_every_required_settings_key() -> None:
    # arrange / act
    values = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # assert
    missing = [key for key in REQUIRED_KEYS if key not in values]
    assert missing == []
    assert all(values[key] for key in REQUIRED_KEYS)


def test_generated_env_has_no_placeholder_values() -> None:
    # arrange / act
    values = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # assert
    for key, value in values.items():
        lowered = value.lower()
        hits = [marker for marker in PLACEHOLDER_MARKERS if marker in lowered]
        assert hits == [], f"{key} looks like a placeholder: {value!r}"


def test_postgres_password_is_generated_on_first_install_and_embedded_in_dsn() -> None:
    # arrange / act
    values = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # assert
    password = values["BETTERAI_POSTGRES_PASSWORD"]
    assert len(password) >= 24
    assert password in values["BETTERAI_POSTGRES_DSN"]


def test_reinstall_reuses_existing_postgres_password_so_data_volume_still_authenticates() -> None:
    # arrange
    first = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # act: a re-install passes the prior .env as `existing`
    second = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE, existing=first)
    # assert: password (and derived DSN) are preserved, not rotated
    assert second["BETTERAI_POSTGRES_PASSWORD"] == first["BETTERAI_POSTGRES_PASSWORD"]
    assert second["BETTERAI_POSTGRES_PASSWORD"] in second["BETTERAI_POSTGRES_DSN"]


def test_invalid_granularity_fails_loud_at_install_not_at_container_boot() -> None:
    # arrange
    overrides = dict(JUDGE_OVERRIDE)
    overrides["BETTERAI_EDIT_GRANULARITY"] = "aggresive"  # typo for "aggressive"
    # act / assert
    with pytest.raises(ConfigInvalidError) as excinfo:
        install_env_values("/home/fixture", overrides=overrides)
    assert "BETTERAI_EDIT_GRANULARITY" in str(excinfo.value)


def test_judge_model_defaults_so_a_bare_install_needs_no_model_flag() -> None:
    # arrange / act: no overrides at all
    values = install_env_values("/home/fixture")
    # assert: the agent model falls back to the shipped default, not BAI-120
    from app.installer.install_env import DEFAULT_AGENT_MODEL

    assert values["BETTERAI_OPENROUTER_AGENT_MODEL"] == DEFAULT_AGENT_MODEL


def test_blanking_a_required_key_via_override_still_fails_loud() -> None:
    # arrange / act / assert: an explicit empty override is caught, not shipped
    with pytest.raises(ConfigMissingError) as excinfo:
        install_env_values("/home/fixture", overrides={"BETTERAI_OPENROUTER_AGENT_MODEL": ""})
    assert "BETTERAI_OPENROUTER_AGENT_MODEL" in str(excinfo.value)


def test_container_internals_are_forced_over_user_overrides() -> None:
    # arrange: a user .env tries to move the corpus root off the /data mount
    overrides = {**JUDGE_OVERRIDE, "BETTERAI_CORPUS_ROOT": "/hack", "BETTERAI_REDIS_URL": "redis://evil"}
    # act
    values = install_env_values("/home/fixture", overrides=overrides)
    # assert: internals win so the bind-mount layout / service wiring can't break
    assert values["BETTERAI_CORPUS_ROOT"] == "/data"
    assert values["BETTERAI_REDIS_URL"] == "redis://redis:6379"


def test_port_override_flows_into_allowed_hosts() -> None:
    # arrange / act
    values = install_env_values(
        "/home/fixture", overrides={**JUDGE_OVERRIDE, "BETTERAI_MCP_PORT": "9001"}
    )
    # assert: the derived allowlist tracks the resolved port
    assert values["BETTERAI_MCP_PORT"] == "9001"
    assert "127.0.0.1:9001" in values["BETTERAI_ALLOWED_HOSTS"]
    assert "7777" not in values["BETTERAI_ALLOWED_HOSTS"]


def test_cli_overrides_win_over_generated_values() -> None:
    # arrange
    overrides = dict(JUDGE_OVERRIDE)
    overrides["BETTERAI_EDIT_GRANULARITY"] = "function"
    overrides["BETTERAI_MEMORY_PROVIDER"] = "basic-memory"
    # act
    values = install_env_values("/home/fixture", overrides=overrides)
    # assert
    assert values["BETTERAI_EDIT_GRANULARITY"] == "function"
    assert values["BETTERAI_MEMORY_PROVIDER"] == "basic-memory"


def test_default_image_tag_tracks_the_installed_engine_version() -> None:
    # arrange / act
    values = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # assert: the baked image is the published repo tagged with the package
    # version -- no duplicated literal that can drift from pyproject.
    assert values["BETTERAI_IMAGE"] == default_image()
    assert values["BETTERAI_IMAGE"] == f"{DEFAULT_IMAGE_REPO}:{version('betterai')}"


def test_image_override_wins_so_installs_can_target_any_registry() -> None:
    # arrange
    overrides = dict(JUDGE_OVERRIDE)
    overrides["BETTERAI_IMAGE"] = "ghcr.io/me/harness:dev"
    # act
    values = install_env_values("/home/fixture", overrides=overrides)
    # assert
    assert values["BETTERAI_IMAGE"] == "ghcr.io/me/harness:dev"


def test_default_skills_pack_repo_and_ref_are_configurable() -> None:
    # arrange / act
    values = install_env_values(
        "/home/fixture",
        overrides=JUDGE_OVERRIDE,
        with_default_skills=True,
        default_skills_repo="me/skills",
        default_skills_ref="v2",
    )
    # assert: the opt-in pack points at the configured repo, not a pinned owner.
    sources = json.loads(values["BETTERAI_SKILL_SOURCES"])
    assert sources == [{"id": "default", "type": "github", "repo": "me/skills", "ref": "v2"}]


def test_default_skills_absent_means_empty_sources() -> None:
    # arrange / act
    values = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # assert
    assert values["BETTERAI_SKILL_SOURCES"] == "[]"


def test_embeddings_default_to_openai_cloud_stored_locally() -> None:
    # arrange / act
    values = install_env_values("/home/fixture", overrides=JUDGE_OVERRIDE)
    # assert: cloud OpenAI embeddings on their own endpoint + key file (forced)
    assert values["BETTERAI_EMBEDDING_PROVIDER"] == "openai"
    assert values["BETTERAI_EMBEDDING_MODEL"] == "text-embedding-3-small"
    assert values["BETTERAI_EMBEDDING_DIM"] == "1536"
    assert values["BETTERAI_EMBEDDING_BASE_URL"] == "https://api.openai.com/v1"
    assert values["BETTERAI_EMBEDDING_API_KEY_FILE"] == "/data/openai-key"


def test_embedding_endpoint_is_overridable_but_key_file_is_forced() -> None:
    # arrange / act: a user may point embeddings elsewhere, but the key-file path
    # is a container internal the installer owns
    overrides = {
        **JUDGE_OVERRIDE,
        "BETTERAI_EMBEDDING_BASE_URL": "https://azure.example/v1",
        "BETTERAI_EMBEDDING_API_KEY_FILE": "/hack",
    }
    values = install_env_values("/home/fixture", overrides=overrides)
    # assert
    assert values["BETTERAI_EMBEDDING_BASE_URL"] == "https://azure.example/v1"
    assert values["BETTERAI_EMBEDDING_API_KEY_FILE"] == "/data/openai-key"
