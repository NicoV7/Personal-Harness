# BetterAI

**A Python MCP harness that injects your skills and rules into any coding
agent's context in real time — hybrid RAG over Redis, hard gates that
make consultation deterministic, and a markdown corpus as the source of
record.**

First-class adapters ship for Claude Code and Codex CLI; any other
MCP-speaking agent (Cursor, Gemini CLI, …) wires up through the `generic`
MCP config. Personal toolkit: single user, local-first, no SaaS.

> The original TypeScript implementation is deprecated and removed; it
> lives in git history prior to the `feat/python-refocus` branch.

## How it works

```
prompt -> UserPromptSubmit hook -> query_skills (redisvl HybridQuery:
BM25 + vector, per-aspect) -> skills above the cosine-similarity
threshold with a keyword match -> get_skill read receipts -> gates keep
mutating tools denied until the skills are actually read
```

- **Ingest** (`app/retrieval/ingest.py`): markdown + YAML frontmatter →
  redisvl vectorizer (OpenRouter, OpenAI-compatible) → write-through
  Postgres (durable) then Redis (hot hybrid index). Facets (`domain`,
  `category`, intents) are indexed as tags, BM25 keywords, and an
  embedded header so phase-specific queries land reliably.
- **Query** (`app/retrieval/search.py`): one `HybridQuery` per aspect
  (pass one aspect per sub-problem of your task); selection rule =
  `cosine similarity >= BETTERAI_SIMILARITY_THRESHOLD` AND keyword
  match; `top_k` is optional — omitted means read everything relevant.
- **Tools** (16, see `app/mcp/registry.py`): corpus — `query_skills` ·
  `get_skill` · `list_skills` · `add_skill` · `edit_skill` ·
  `configure_skill` · `get_plan_skills` · `format_plan_skills`;
  runtime — `start_container`; setup — `run_setup` · `setup_status` ·
  `get_config` · `set_config` · `harness_on` · `harness_off` ·
  `harness_status`.
- **Gates** (4, hook-driven): skill read-gate, retrieval receipt, plan
  manifest (`## Files to touch` + `justify:` escape hatch), incremental
  edit budget (`BETTERAI_EDIT_GRANULARITY=function|file|none`).
- **Fail loud, no defaults**: every config key is required (boot lists
  what's missing, BAI-120); no retries, no silent fallbacks, no offline
  mode — errors tell you to run `betterai start`.

## Install

The interactive setup wizard is the primary path — it opens a local web
page that detects what is already done, links out to the pages you need
(Docker, OpenRouter keys), validates your key, runs the installer, and
wires your agents, ending on the skills dashboard:

```bash
git clone https://github.com/NicoV7/Personal-Harness.git && cd Personal-Harness
uv tool install .
betterai setup                    # opens the wizard (port 7788, or the next
                                  # free port — the CLI prints the actual URL)
```

An agent can drive the same flow: the `run_setup` MCP tool opens the
wizard, streams instructions into its chat panel, and pre-fills
non-secret fields; `setup_status`, `get_config`/`set_config`, and
`harness_on/off/status` cover status, configuration, and client wiring.
Secrets are never passed through the agent — the key is pasted into the
wizard directly.

The CLI path still works. The only required input is your OpenRouter API
key; every other value (port, models, gates…) has a default. Configure via a
`.env` file, or just export the key:

```bash
cp .env.example .env              # then paste your key (tweak ports/models if you want)
./install.sh                      # reads .env → uv tool install + betterai install
# …or skip the file: export BETTERAI_OPENROUTER_API_KEY=sk-or-... && ./install.sh
betterai start                    # compose up: betterai + redis:8.8 + pgvector
betterai index                    # ingest the corpus
betterai doctor                   # diagnose (docker daemon, ports, .env, health)
betterai ui                       # open the local dashboard (skills, logs, doctor)
```

`betterai install` is a one-time step: re-running it preserves the DB
password and token. To add or re-wire clients later use `betterai harness
on` (not another install). Teardown: `betterai harness off` → `betterai
stop` (`compose down`, data kept) → `rm -rf ~/.betterai` →
`uv tool uninstall betterai`.

Requirements: Docker (compose v2), [uv](https://docs.astral.sh/uv/), an
OpenRouter API key (written to `~/.betterai/openrouter-key`).

The container image: `./install.sh` **builds it locally** by default, so `betterai
start` uses that local image and never pulls — no registry access or `docker login`
needed. To pull the published image instead (built by the `Publish image` workflow on a
`v*` tag), run `BETTERAI_SKIP_BUILD=1 ./install.sh` (the GHCR package must be public, or
`docker login ghcr.io` first for a private one). After a `git pull`, re-run `./install.sh`
(idempotent — DB password/token preserved) or `docker build -t "$BETTERAI_IMAGE" .` to
refresh the local image.

## Development

```bash
uv venv .venv && uv pip install -e ".[dev]"
.venv/bin/pytest tests -m "not integration and not e2e" -q   # fast gate
.venv/bin/pytest tests -m integration                        # needs live redis/pg
```

Tests are feature-first: `tests/<feature>/{unit,integration,e2e,evals}/`.

## Layout

```
app/            server, settings (no defaults), errors (BAI codes),
                corpus/ (reader, router), retrieval/ (ingest, search, pg),
                mcp/ (one folder per tool and per gate), hooks/ (event
                pipeline), installer/, cli.py
tests/          feature-first suites + product evals (rubric-driven A/B)
rules/ skills/  the corpus (markdown + YAML frontmatter)
docs/           proposals, debugging, eval harness design
```
