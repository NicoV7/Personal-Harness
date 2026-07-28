"""Unit tests for app.orca — the host-side `betterai orca spawn` helpers."""

from __future__ import annotations

import json

import pytest

from app import orca
from app.errors import ConfigInvalidError


def test_validate_agent_accepts_known_and_rejects_typo():
    assert orca.validate_agent("claude") == "claude"
    with pytest.raises(ConfigInvalidError):
        orca.validate_agent("cluade")


@pytest.mark.parametrize(
    "task,expected",
    [
        ("add rate limiting", False),
        ("refactor the auth flow", True),
        ("design a caching layer", True),
        ("read the file; parse it; and write a report", True),
    ],
)
def test_plan_worthy(task, expected):
    assert orca.plan_worthy(task) is expected


def test_resolve_plan_mode():
    assert orca.resolve_plan_mode("on", "add a flag") is True
    assert orca.resolve_plan_mode("off", "refactor everything") is False
    assert orca.resolve_plan_mode("auto", "design the schema") is True
    assert orca.resolve_plan_mode("auto", "rename a variable") is False
    with pytest.raises(ConfigInvalidError):
        orca.resolve_plan_mode("maybe", "x")


def test_skills_from_result_structured_and_text_fallback():
    structured = {"structuredContent": {"artifacts": [{"id": "a"}]}}
    assert orca.skills_from_result(structured) == [{"id": "a"}]

    text_only = {"content": [{"type": "text", "text": json.dumps({"artifacts": [{"id": "b"}]})}]}
    assert orca.skills_from_result(text_only) == [{"id": "b"}]

    assert orca.skills_from_result({}) == []


def test_skills_block_is_content_forward_and_capped():
    artifacts = [
        {"id": f"skill-{i}", "title": f"Title {i}", "when_to_use": f"use {i}"}
        for i in range(12)
    ]
    artifacts[0]["reason"] = "forced"
    block = orca.skills_block(artifacts)
    assert "## BetterAI skills for this task" in block
    assert "**skill-0** (forced) — Title 0: use 0" in block
    # capped at 8 rows
    assert block.count("- **skill-") == 8
    assert "skill-8" not in block
    assert orca.skills_block([]) == ""


def test_build_prompt_orders_block_then_plan_then_task():
    artifacts = [{"id": "s1", "title": "T1", "when_to_use": "w1"}]
    prompt = orca.build_prompt("do the thing", artifacts, plan_mode=True)
    assert prompt.index("## BetterAI skills") < prompt.index("PLAN MODE")
    assert prompt.index("PLAN MODE") < prompt.index("do the thing")
    # no plan preamble when plan_mode is off
    assert "PLAN MODE" not in orca.build_prompt("do it", artifacts, plan_mode=False)
    # no skills block when there are no artifacts
    assert orca.build_prompt("do it", [], plan_mode=False) == "do it"


def test_spawn_argv():
    argv = orca.spawn_argv(repo="myrepo", agent="claude", prompt="P", name="my-task")
    assert argv[:3] == ["orca", "worktree", "create"]
    assert "--name" in argv and argv[argv.index("--name") + 1] == "my-task"
    assert argv[argv.index("--agent") + 1] == "claude"
    assert argv[argv.index("--repo") + 1] == "myrepo"
    assert argv[argv.index("--prompt") + 1] == "P"
    assert "--base-branch" not in argv
    with_base = orca.spawn_argv(repo="r", agent="codex", prompt="P", base_branch="main", name="n")
    assert with_base[with_base.index("--base-branch") + 1] == "main"


def test_slug():
    assert orca.slug("Refactor the Auth Flow now") == "refactor-the-auth-flow-now"
    assert orca.slug("!!!") == "task"
