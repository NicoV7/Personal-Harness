---
id: implement-installable-harness-package
title: Implement the no-npx BetterAI harness installer and client adapters
category: release
when_to_use: |
  When changing the BetterAI one-command install path, Docker/Supergateway
  bridge, Claude/Codex client adapters, provider config, hook toggles, or
  secret-handling behavior.
steps_count: 15
estimated_minutes: 45
applies_when:
  paths:
    - install.sh
    - docker-compose.yml
    - Dockerfile
    - src/cli/**
    - src/hooks/**
    - app/installer/**
    - app/cli.py
    - app/sync/**
  intents:
    - install harness
    - no npx
    - configure codex
    - configure claude
    - provider config
    - portable install
    - container image config
related_rules:
  - no-catch-all-exception-masking
  - surgical-changes
  - fail-loud-no-retries
related_skills:
  - write-vitest-fixture
  - run-betterai-eval
  - run-harness-evals
  - verify-always-consult-skills
created: 2026-06-17
---

## When to use this skill

Use this whenever the install path or client integration layer changes. The
installer is a trust boundary: it writes config under a user's home directory,
starts Docker, and handles bearer/provider secrets.

## Steps

1. Keep the public install path free of `npx`; use `curl | bash`, Docker
   Compose, and generated local shell shims. For the Python backend
   (`BetterAI-Python/backend/`), the CLI distributes via `uv tool install`
   (cross-OS, no Node toolchain); the compose stack stays the reproducible
   runtime environment.
2. Never print bearer tokens or provider keys. Client configs point at
   `~/.betterai/bin/betterai-mcp-stdio`, which reads the token at runtime.
3. Treat Supergateway as an installed Docker dependency for stdio clients, not
   as a Node runtime dependency.
4. Prefer first-class adapters for Claude Code and Codex. Put all edits behind
   sentinel blocks or exact hook entries so `harness off` can remove them.
5. Fail hard on provider outages - there is no fallback retrieval mode.
   A hosted embedding failure at install or runtime raises a typed error
   (BAI-604 family) whose message points at the recovery path: run
   `betterai doctor` to diagnose, or `betterai harness off` to disable the
   harness deliberately. Never silently degrade to a local/offline index;
   see the `fail-loud-no-retries` rule.
6. Preserve the agent instruction contract: retrieve context, read matched
   skills, then run the clean-code pass when editing code.
7. Test with temporary `HOME` directories, checking file modes and that no
   secret values appear in generated config files.
8. Run `npm run typecheck`, focused Vitest suites, and the relevant
   `run-harness-evals` smoke path before releasing.
9. Keep the install portable — no personal identifiers baked as source
   literals. The container image ref belongs in the generated `.env` as
   `BETTERAI_IMAGE`, and `docker-compose.yml` must interpolate `${BETTERAI_IMAGE}`
   (like `${BETTERAI_POSTGRES_PASSWORD}`) rather than render the value, so an
   `--image` install override is honored without re-rendering compose. Derive the
   default tag from the installed package version
   (`importlib.metadata.version("betterai")`) — never a hardcoded tag literal that
   drifts from `pyproject`. Any default artifact repo (e.g. the `--with-default-skills`
   pack) must be overridable via a CLI flag, not pinned to one owner.
10. Keep the install keys-only: the sole value a user must supply is the
    provider API key. Resolve it once (inline `--openrouter-key` > explicit
    `--openrouter-key-file` > `BETTERAI_OPENROUTER_API_KEY` env), write it to the
    0600 key file, and never inline a secret in `.env`; fail loud naming every way
    to supply it when none is set. Every non-secret (judge model, ports, TTLs) ships
    a default so a fresh install runs with no prompts or flags.
11. Rename settings keys in lockstep. A `.env`/settings key rename (e.g.
    `BETTERAI_SKILLS_REPO_URL` → `BETTERAI_SKILL_SOURCES`) is not done until the
    installer defaults, `.env.example`, every test fixture/builder, and the docs
    all move together — a half-migrated rename leaves the suite red and the example
    file lying about the schema.
12. Make the env file the config surface. The generated `.env` holds every value
    (including the port) with a default; the installer applies the user `.env`/CLI
    overrides, then FORCES container internals last (data paths, `redis://redis`,
    `postgres` DSN host, generated secrets) so a user file can tune ports/models but
    never break the `/data` layout or DB auth. Explicit CLI flags win over the file;
    the file wins over defaults. Tunable ports must be honored end-to-end: compose
    interpolates `${BETTERAI_MCP_PORT}`, the container healthcheck reads it from the
    env, and host tooling (CLI client, bridge, hook scripts, UI proxy) reads the port
    back from the installed `.env` — never a hardcoded `7777`. Ship only the
    user-facing surface in `.env.example`; keep container internals and any host-dev
    paths out of it.
13. Publish the image, don't build it in prod. A harness that ships a container is
    NOT installable until the image exists in the registry the installer defaults to
    (`default_image()`), built **multi-arch** (amd64 + arm64) by CI on a version tag,
    with the tag == `pyproject` version == `default_image()` tag (assert this in CI so
    they can't drift). Use the built-in `GITHUB_TOKEN` (`packages: write`) — no PAT.
    The GHCR package must be **public** for the installer's anonymous `docker pull`
    (one-time visibility setting). "Works on my machine" = you `docker build`-ed
    locally; a fresh `betterai start` pulls, so an unpublished image is a hard blocker.
14. For a source install, build the image locally so the registry is optional. `install.sh`
    runs `docker build -t "$BETTERAI_IMAGE" "$REPO_DIR"` after `betterai install`; docker
    compose prefers a present local tag and only pulls when it's missing, so `betterai start`
    then needs no registry access or `docker login` — the only reliable path when the published
    package is private. Publishing stays the fast path (`BETTERAI_SKIP_BUILD=1` to pull instead),
    not a hard requirement.
15. A PRIVATE github skill source needs a token; a public one does not. `codeload.github.com`
    (the anonymous `tarball_url()` in `app/sync/skills.py`) can't read a private repo, so when a
    token is configured the sync fetches `https://api.github.com/repos/{owner}/{repo}/tarball/{ref}`
    with `Authorization: Bearer <token>` + `Accept: application/vnd.github+json` (`api_tarball_url()`).
    Keep the token in a 0600 file like the provider keys (`BETTERAI_SKILLS_TOKEN_FILE=/data/skills-token`,
    written by the installer from `--skills-token` / env-file `BETTERAI_SKILLS_TOKEN`), NEVER inline in
    `.env`. Resolve it optionally — no token is valid and means anonymous (public repos only); a
    configured-but-absent file is anonymous too, not an error. The api.github.com tarball root
    (`{owner}-{repo}-{sha}/`) is the same single-dir shape `_parse_archive` already strips, so only the
    fetch URL + auth header vary — landing, guards, and reindex are unchanged.

## What good looks like

A fresh user can run the public curl command, get a running `betterai`
container, have Claude/Codex point at the MCP server through a bridge command,
and verify the install with `betterai doctor` without copying a token into any
agent config.
