"""Host-side helper for `betterai orca spawn`.

Retrieval runs server-side (the `query_skills` MCP tool); this module only
shapes the spawned agent's first prompt and the `orca worktree create` argv,
because the `orca` binary lives on the host, not inside the betterai-server
container. Keeping it out of app/cli.py holds the CLI under its size budget.
"""

from __future__ import annotations

import json
import re

from app.errors import Errors

# Agent CLIs Orca can launch; a typo must be a loud error, never a silent
# default that spawns the wrong runtime.
ORCA_AGENTS = ("claude", "codex", "gemini", "opencode")

# Task wording that reads as design / multi-step work — the same signal the
# plan-mode hook uses to surface a Skill Audit before any edit.
_PLAN_SIGNALS = (
    "plan",
    "design",
    "architect",
    "refactor",
    "migrate",
    "rewrite",
    "overhaul",
    "multi-step",
    "end-to-end",
)
_MAX_SKILLS_IN_PROMPT = 8

_PLAN_PREAMBLE = (
    "Start in PLAN MODE: research first, write a plan, and call "
    "mcp__betterai__format_plan_skills to record the Skill Audit. Do not edit "
    "files until the plan is approved."
)


def validate_agent(agent: str) -> str:
    if agent not in ORCA_AGENTS:
        raise Errors.config_invalid(
            "agent", f"unknown agent {agent!r}; allowed: {list(ORCA_AGENTS)}"
        )
    return agent


def plan_worthy(task: str) -> bool:
    """True when the task names design/multi-step work, or reads as three or
    more distinct clauses (a bare one-liner does not)."""
    text = task.lower()
    if any(signal in text for signal in _PLAN_SIGNALS):
        return True
    clauses = [clause for clause in re.split(r"[.;\n]|(?: and )", text) if clause.strip()]
    return len(clauses) >= 3


def resolve_plan_mode(mode: str, task: str) -> bool:
    if mode == "on":
        return True
    if mode == "off":
        return False
    if mode == "auto":
        return plan_worthy(task)
    raise Errors.config_invalid("plan-mode", f"expected on|off|auto, got {mode!r}")


def skills_from_result(result: dict) -> list[dict]:
    """Pull the query_skills rows out of the FastMCP tools/call envelope —
    structuredContent when present, else the JSON text content block."""
    structured = result.get("structuredContent")
    if structured is None:
        content = result.get("content") or []
        text = content[0].get("text") if content else None
        structured = json.loads(text) if text else {}
    return structured.get("artifacts", [])


def skills_block(artifacts: list[dict]) -> str:
    """Content-forward block: each skill's id, title, and when_to_use summary —
    serve the summary, don't merely demand a fetch (capped so the spawn prompt
    stays small; full bodies come from get_skill / the agent's own harness)."""
    rows = artifacts[:_MAX_SKILLS_IN_PROMPT]
    if not rows:
        return ""
    lines = ["## BetterAI skills for this task", ""]
    for row in rows:
        summary = (row.get("when_to_use") or "").strip().replace("\n", " ")
        tag = " (forced)" if row.get("reason") == "forced" else ""
        head = f"- **{row['id']}**{tag} — {row['title']}"
        lines.append(f"{head}: {summary}" if summary else head)
    lines += [
        "",
        "Read any of these in full with mcp__betterai__get_skill; apply them while you work.",
    ]
    return "\n".join(lines)


def build_prompt(task: str, artifacts: list[dict], *, plan_mode: bool) -> str:
    parts: list[str] = []
    block = skills_block(artifacts)
    if block:
        parts.append(block)
    if plan_mode:
        parts.append(_PLAN_PREAMBLE)
    parts.append(task.strip())
    return "\n\n".join(parts)


def slug(task: str) -> str:
    words = re.findall(r"[a-z0-9]+", task.lower())[:5]
    return "-".join(words) or "task"


def spawn_argv(
    *, repo: str, agent: str, prompt: str, base_branch: str | None = None, name: str
) -> list[str]:
    argv = [
        "orca",
        "worktree",
        "create",
        "--name",
        name,
        "--agent",
        agent,
        "--repo",
        repo,
        "--prompt",
        prompt,
    ]
    if base_branch:
        argv += ["--base-branch", base_branch]
    return argv
