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


def test_missing_judge_model_fails_loud_instead_of_guessing() -> None:
    # arrange / act / assert
    with pytest.raises(ConfigMissingError) as excinfo:
        install_env_values("/home/fixture")
    assert "BETTERAI_OPENROUTER_AGENT_MODEL" in str(excinfo.value)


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
