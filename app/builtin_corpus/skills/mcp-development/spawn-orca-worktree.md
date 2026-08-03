---
id: spawn-orca-worktree
title: Spawn an Orca worktree agent seeded with BetterAI skills
category: mcp-development
when_to_use: |
  When handing a task to an Orca-orchestrated agent (parallel worktrees) and
  you want its first prompt to carry task-scoped BetterAI skills — and to enter
  plan mode when the task is design/multi-step work. Trigger signals: fanning a
  backlog across worktrees, "spawn an agent for X", driving a corpus rewrite or
  migration across many parallel agents.
applies_when:
  intents:
    - orca spawn
    - spawn worktree
    - parallel agents
    - orchestrate worktrees
related_skills:
  - add-mcp-tool
created: 2026-07-27
---

## When to use this skill

Use `betterai orca spawn` when Orca is the orchestrator and you want each spawned
agent to start with the right skills already in context. Retrieval runs
server-side (`query_skills`); the CLI composes the prompt and shells out to the
host `orca` binary — the betterai-server container cannot run host `orca`.

## Steps

1. Ensure the stack is up (`betterai start`) — retrieval is a server call.
2. Run `betterai orca spawn "<task>" --repo <selector> [--agent claude|codex|gemini|opencode]`.
3. Choose the launch mode with `--plan-mode {auto,on,off}`. `auto` flips to plan
   mode when the task names design/multi-step work; `on` forces a plan-first
   agent that records a Skill Audit via `format_plan_skills`; `off` injects
   skills straight into the spawn prompt.
4. Preview without spawning using `--dry-run`; it prints the resolved
   `plan_mode`, the seeded skill ids, and the exact `orca worktree create` argv.
5. For a fan-out (e.g. a corpus rewrite), spawn one worktree per disjoint batch
   so the worktrees never edit the same files.

## What good looks like

- The spawned agent's first message is the skills block (id + title + when_to_use
  summary) followed by the task; plan-worthy tasks also carry a PLAN MODE preamble.
- Works for any agent CLI Orca launches, because the skills live in the prompt
  text, not in a client-specific hook — non-Claude agents get them too.

## Common failure modes

- Unknown `--agent` value → loud `config_invalid` error, never a silent default.
- Stack down → BAI-601 (run `betterai start`); retrieval is not offline.
- Over-large prompts: the block is capped at the top matches; full bodies come
  from `get_skill` or the spawned agent's own harness hooks.
