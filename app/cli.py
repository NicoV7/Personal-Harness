"""BetterAI CLI (typer). There is NO offline mode: every server-backed
verb talks to the local stack and, when it is unreachable, prints the
BAI-601 envelope (whose message says to run `betterai start`) and exits
1 -- fail loud, one attempt, no fallback (fail-loud-no-retries).

os.environ is only read here (CLI = process entrypoint, same standing as
main); installer/adapter modules receive everything explicitly.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path

import typer

from app.errors import BetterAIError, Errors
from app.installer.adapters import CLIENT_NAMES, install_client
from app.installer.bridge import write_bridge
from app.installer.compose import render_compose
from app.installer.env_file import read_env, write_env, write_private
from app.installer.harness_ops import perform_harness
from app.installer.hooks_scripts import write_hook_scripts
from app.installer.install_env import (
    DEFAULT_AGENT_MODEL,
    DEFAULT_SKILLS_REF,
    DEFAULT_SKILLS_REPO,
    betterai_root,
    install_env_values,
)
from app.installer.memory_provider import memory_provider_wiring
from app.installer.seed_builtin import seed_builtin_corpus
from app.mcp_client import mcp_call, server_get, server_post

app = typer.Typer(no_args_is_help=True, add_completion=False)

_SUBDIRS = ("audit", "hooks", "bin", "config", "models", "redis", "postgres", "rules", "skills")


def perform_install(
    user_home: str,
    *,
    clients: list[str],
    granularity: str = "",
    memory_provider: str = "",
    judge_model: str = "",
    openrouter_key_file: str = "",
    openrouter_key: str = "",
    openai_key: str = "",
    skills_token: str = "",
    run_client_exec: bool,
    prompt_improver_model: str = "",
    with_default_skills: bool = False,
    image: str = "",
    env_file: str = "",
    default_skills_repo: str = DEFAULT_SKILLS_REPO,
    default_skills_ref: str = DEFAULT_SKILLS_REF,
    on_step: Callable[[str], None] | None = None,
) -> str:
    """Write the full install tree under <user_home>/.betterai.

    `env_file` is the user's config-surface `.env`: every non-secret value can
    be set there and is applied over the built-in defaults (container internals
    are forced regardless). Explicit CLI flags win over the file. The API key is
    extracted from it and routed to the key resolver.

    `on_step` receives a short label before each phase so the CLI can echo
    progress and the wizard can stream it (the ~8 phases otherwise look hung
    on a slow machine)."""
    step = on_step or (lambda _message: None)
    root = Path(betterai_root(user_home))
    env_path = root / ".env"
    existing = read_env(env_path) if env_path.exists() else None
    file_overrides, file_key, file_openai_key, file_skills_token = _read_env_file_overrides(env_file)
    step("writing directories")
    for subdir in _SUBDIRS:
        (root / subdir).mkdir(parents=True, exist_ok=True)
    step("seeding built-in skills")
    seed_builtin_corpus(str(root))
    step("writing token and provider keys")
    _write_token(root / "token")
    key = _resolve_openrouter_key(openrouter_key, openrouter_key_file, file_key)
    write_private(root / "openrouter-key", key + "\n")
    # Embedding provider key (OpenAI); reuse the chat key when none is given so a
    # single-provider (all-OpenAI) install still needs only one key.
    write_private(root / "openai-key", _resolve_openai_key(openai_key, file_openai_key, key) + "\n")
    # Skills token is optional: write the 0600 file only when one is supplied, so a
    # public-only install leaves it absent and the sync stays anonymous.
    if resolved_token := _resolve_skills_token(skills_token, file_skills_token):
        write_private(root / "skills-token", resolved_token + "\n")
    step("rendering .env")
    # Explicit flags win over the env file; both layer over install_env defaults.
    cli_overrides = {
        "BETTERAI_OPENROUTER_AGENT_MODEL": judge_model,
        "BETTERAI_PROMPT_IMPROVER_MODEL": prompt_improver_model,
        "BETTERAI_EDIT_GRANULARITY": granularity,
        "BETTERAI_MEMORY_PROVIDER": memory_provider,
        "BETTERAI_IMAGE": image,
    }
    overrides = {**file_overrides, **{k: v for k, v in cli_overrides.items() if v}}
    values = install_env_values(
        user_home,
        overrides=overrides,
        existing=existing,
        with_default_skills=with_default_skills,
        default_skills_repo=default_skills_repo,
        default_skills_ref=default_skills_ref,
    )
    write_env(root, values)
    step("rendering compose file")
    # Compose + memory dirs follow the resolved provider (file/flag/default).
    resolved_memory = values["BETTERAI_MEMORY_PROVIDER"]
    write_private(root / "docker-compose.yml", render_compose(user_home, resolved_memory))
    _make_memory_dirs(resolved_memory, user_home)
    step("writing hooks and stdio bridge")
    write_hook_scripts(user_home)
    write_bridge(user_home)
    for client in clients:
        step(f"wiring client: {client}")
        install_client(client, user_home, run_client_exec=run_client_exec)
    return str(root)


@app.command()
def install(
    clients: str = typer.Option("claude,codex", "--clients"),
    env_file: str = typer.Option(
        "", "--env-file", help="Config .env to read (default: ./.env if present); values override defaults"
    ),
    granularity: str = typer.Option(
        "", "--granularity", help="Edit-budget gate: function|file|none (default from env/none)"
    ),
    with_memory: str = typer.Option(
        "", "--with-memory", help="Memory provider: basic-memory|cognee|none (default from env/none)"
    ),
    judge_model: str = typer.Option(
        "", "--judge-model", help=f"OpenRouter judge/agent model id (default {DEFAULT_AGENT_MODEL})"
    ),
    openrouter_key: str = typer.Option(
        "", "--openrouter-key", help="OpenRouter API key inline (overrides the env var / file)"
    ),
    openrouter_key_file: str = typer.Option(
        "", "--openrouter-key-file", help="Path to a file containing your OpenRouter API key"
    ),
    openai_key: str = typer.Option(
        "", "--openai-key", help="OpenAI API key for embeddings; empty reuses the OpenRouter key"
    ),
    skills_token: str = typer.Option(
        "",
        "--skills-token",
        help="GitHub token to read a private skill source; empty = anonymous (public repos only)",
    ),
    prompt_improver_model: str = typer.Option(
        "",
        "--prompt-improver-model",
        help="OpenRouter model for prompt expansion; empty reuses the judge model, 'off' disables",
    ),
    with_default_skills: bool = typer.Option(
        False,
        "--with-default-skills",
        help="Seed the default general skill pack as a github skill source",
    ),
    image: str = typer.Option(
        "",
        "--image",
        help="Container image ref; empty uses ghcr.io/nicov7/personal-harness-py:<version>",
    ),
    default_skills_repo: str = typer.Option(
        DEFAULT_SKILLS_REPO,
        "--default-skills-repo",
        help="owner/name of the --with-default-skills github pack",
    ),
    default_skills_ref: str = typer.Option(
        DEFAULT_SKILLS_REF, "--default-skills-ref", help="branch or tag of the default skills pack"
    ),
) -> None:
    """Write dirs, token, .env, compose, hooks, bridge, and client adapters.

    Install is a one-time step. Re-running it preserves the postgres password
    and bearer token (so the existing data volume keeps working); to add or
    re-wire clients use `betterai harness on`, not another install.
    """
    reinstall = (Path(betterai_root(_user_home())) / ".env").exists()
    resolved_env_file = env_file or ("./.env" if Path(".env").is_file() else "")
    root = _fail_loud(
        lambda: perform_install(
            _user_home(),
            clients=_parse_clients(clients),
            env_file=resolved_env_file,
            granularity=granularity,
            memory_provider=with_memory,
            judge_model=judge_model,
            openrouter_key=openrouter_key,
            openrouter_key_file=openrouter_key_file,
            openai_key=openai_key,
            skills_token=skills_token,
            run_client_exec=os.environ.get("BETTERAI_SKIP_CLIENT_EXEC") != "1",
            prompt_improver_model=prompt_improver_model,
            with_default_skills=with_default_skills,
            image=image,
            default_skills_repo=default_skills_repo,
            default_skills_ref=default_skills_ref,
            on_step=lambda message: typer.echo(f"  … {message}"),
        )
    )
    typer.echo(f"betterai install: ready at {root}")
    if reinstall:
        typer.echo(
            "existing install detected: postgres password and token preserved. "
            "to (re)wire clients use `betterai harness on` — install is one-time."
        )
    typer.echo("token: <root>/token (not printed); next: `betterai start`")


@app.command()
def start() -> None:
    """docker compose up -d --wait, then report /health."""
    from app.doctor import docker_daemon_ok

    daemon_ok, daemon_detail = docker_daemon_ok()
    if not daemon_ok:
        _print_exit(Errors.container_op_failed(f"docker daemon unreachable: {daemon_detail}"))
    compose_file = Path(betterai_root(_user_home())) / "docker-compose.yml"
    result = subprocess.run(
        ["docker", "compose", "-f", str(compose_file), "up", "-d", "--wait"], check=False
    )
    if result.returncode != 0:
        _print_exit(Errors.container_op_failed("docker compose up -d --wait exited non-zero"))
    typer.echo(json.dumps(_fail_loud(lambda: server_get(_user_home(), "/health"))))


@app.command()
def stop() -> None:
    """docker compose down: stop the local stack. Data volumes are kept."""
    compose_file = Path(betterai_root(_user_home())) / "docker-compose.yml"
    result = subprocess.run(
        ["docker", "compose", "-f", str(compose_file), "down"], check=False
    )
    if result.returncode != 0:
        _print_exit(Errors.container_op_failed("docker compose down exited non-zero"))
    typer.echo("betterai stop: stack down (data kept; `betterai start` to resume)")


@app.command()
def harness(
    action: str = typer.Argument(..., help="on|off|status"),
    clients: str = typer.Option("claude,codex", "--clients"),
) -> None:
    """Toggle client wiring; sentinel blocks make off a clean revert."""
    statuses = _fail_loud(
        lambda: perform_harness(action, _parse_clients(clients), _user_home())
    )
    for status in statuses:
        typer.echo(f"{status.client}: {'on' if status.installed else 'off'} ({status.detail}) {status.path}")


@app.command()
def doctor() -> None:
    """Diagnostic escape hatch: reports every check, exits 1 on failures."""
    from app.doctor import failure_count, run_doctor

    checks = run_doctor(_user_home())
    for check in checks:
        status = "ok" if check.ok else ("warn" if check.advisory else "fail")
        line = f"{status} {check.label}"
        if check.detail:
            line += f": {check.detail}"
        if not check.ok and check.fix_hint:
            line += f" -- fix: {check.fix_hint}"
        typer.echo(line)
    raise typer.Exit(0 if failure_count(checks) == 0 else 1)


@app.command()
def ui(
    port: int = typer.Option(None, "--port", help="Exact port to bind (fails if busy); default picks a free one"),
    no_open: bool = typer.Option(False, "--no-open", help="Print the URL without opening a browser"),
) -> None:
    """Open the local dashboard: skills manager, logs/traces, doctor."""
    from app.ui.server import run_ui

    _fail_loud(lambda: run_ui(_user_home(), port=port, open_browser=not no_open))


@app.command()
def setup(
    session: str = typer.Option(
        None, "--session", help="Existing wizard session id to reopen"
    ),
    no_open: bool = typer.Option(False, "--no-open", help="Print the URL without opening a browser"),
) -> None:
    """Open the interactive setup wizard (starts the local UI if needed)."""
    from app.ui.server import open_or_run_setup

    _fail_loud(
        lambda: open_or_run_setup(_user_home(), session_id=session, open_browser=not no_open)
    )


@app.command()
def status() -> None:
    """Server /health as JSON (includes per-service state when provided)."""
    typer.echo(json.dumps(_fail_loud(lambda: server_get(_user_home(), "/health"))))


@app.command("list")
def list_skills() -> None:
    """Inventory via the list_skills MCP tool."""
    typer.echo(json.dumps(_fail_loud(lambda: mcp_call(_user_home(), "list_skills", {}))))


@app.command()
def add(
    file: str = typer.Argument(..., help="Path to a markdown artifact (frontmatter + body)"),
    forced: bool = typer.Option(
        False, "--forced", help="Inject this artifact into every retrieval"
    ),
) -> None:
    """Add a raw markdown rule/skill via add_skill (parse -> classify -> index)."""
    path = Path(file).expanduser()
    if not path.is_file():
        _print_exit(Errors.config_invalid("file", f"no readable markdown at {file}"))
    arguments: dict = {"markdown": path.read_text(encoding="utf-8")}
    if forced:
        arguments["forced"] = True
    typer.echo(json.dumps(_fail_loud(lambda: mcp_call(_user_home(), "add_skill", arguments))))


@app.command()
def configure(
    skill_id: str = typer.Argument(..., help="Artifact id declaring settings_schema"),
    pairs: list[str] = typer.Argument(..., help="key=value settings, e.g. level=lines:2"),
) -> None:
    """Set declared settings options on a skill via configure_skill."""
    settings: dict[str, str] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator or not key or not value:
            _print_exit(Errors.config_invalid("settings", f"expected key=value, got {pair!r}"))
        settings[key] = value
    arguments = {"skill_id": skill_id, "settings": settings}
    typer.echo(
        json.dumps(_fail_loud(lambda: mcp_call(_user_home(), "configure_skill", arguments)))
    )


@app.command()
def why(file: str = typer.Argument(...)) -> None:
    """Which rules/skills apply to FILE, via query_skills."""
    arguments = {
        "context": {
            "intent": f"rules and skills that apply when editing {file}",
            "file_paths": [file],
        },
        "top_k": 8,
    }
    typer.echo(json.dumps(_fail_loud(lambda: mcp_call(_user_home(), "query_skills", arguments))))


@app.command()
def validate() -> None:
    """Corpus validation: server-side read via list_skills (loading the
    corpus validates every artifact's frontmatter server-side).
    TODO(P8): dedicated /validate endpoint with per-file diagnostics."""
    result = _fail_loud(lambda: mcp_call(_user_home(), "list_skills", {}))
    typer.echo(json.dumps({"validated_via": "server corpus load", "inventory": result}))


@app.command(hidden=True)
def check(file: str = typer.Argument(...)) -> None:
    _not_implemented("check", "deterministic corpus checks land with the eval harness")


@app.command()
def index() -> None:
    """Re-read the corpus and rebuild the redis/pg index via POST /reindex."""
    typer.echo(json.dumps(_fail_loud(lambda: server_post(_user_home(), "/reindex", {}))))


@app.command()
def ingest(url: str = typer.Argument(..., help="Blog post URL to distill into the corpus")) -> None:
    """Parse, chunk, and distill a post into corpus rules/skills via POST /ingest."""
    result = _fail_loud(
        lambda: server_post(_user_home(), "/ingest", {"url": url}, timeout=600.0)
    )
    typer.echo(json.dumps(result))


@app.command()
def sync() -> None:
    """Force a skills-repo pull into the corpus (and reindex) via POST /sync."""
    result = _fail_loud(
        lambda: server_post(_user_home(), "/sync", {}, timeout=600.0)
    )
    typer.echo(json.dumps(result))


@app.command("export-memories", hidden=True)
def export_memories() -> None:
    # TODO(P6): emit the selected provider's format via the seam in
    # app/installer/memory_provider.py once the exporter lands.
    _not_implemented("export-memories", "provider export (P6) not in this build")


orca_app = typer.Typer(
    no_args_is_help=True, help="Spawn Orca worktree agents seeded with BetterAI skills."
)
app.add_typer(orca_app, name="orca")


@orca_app.command("spawn")
def orca_spawn(
    task: str = typer.Argument(..., help="The work to hand the spawned agent"),
    repo: str = typer.Option(..., "--repo", help="Orca repo selector (name or path)"),
    agent: str = typer.Option("claude", "--agent", help="Agent CLI: claude|codex|gemini|opencode"),
    base_branch: str = typer.Option(None, "--base-branch", help="Branch the worktree forks from"),
    plan_mode: str = typer.Option(
        "auto", "--plan-mode", help="on|off|auto (auto flips to plan for design/multi-step tasks)"
    ),
    top_k: int = typer.Option(8, "--top-k", help="How many retrieved skills to seed"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the orca argv without spawning"),
) -> None:
    """Retrieve task-scoped skills and spawn an Orca worktree agent whose first
    prompt carries them (and a plan-mode preamble when the task warrants it)."""
    from app import orca as orca_ops

    def prepare() -> tuple[bool, list[dict]]:
        orca_ops.validate_agent(agent)
        in_plan = orca_ops.resolve_plan_mode(plan_mode, task)
        result = mcp_call(_user_home(), "query_skills", {"context": {"intent": task}, "top_k": top_k})
        return in_plan, orca_ops.skills_from_result(result)

    in_plan, artifacts = _fail_loud(prepare)
    prompt = orca_ops.build_prompt(task, artifacts, plan_mode=in_plan)
    argv = orca_ops.spawn_argv(
        repo=repo, agent=agent, prompt=prompt, base_branch=base_branch, name=orca_ops.slug(task)
    )
    if dry_run:
        typer.echo(json.dumps({"plan_mode": in_plan, "skills": [a["id"] for a in artifacts], "argv": argv}))
        return
    result = subprocess.run(argv, check=False)
    if result.returncode != 0:
        _print_exit(Errors.container_op_failed(f"orca worktree create exited {result.returncode}"))
    typer.echo(
        f"betterai orca spawn: launched {agent} in a new worktree "
        f"({len(artifacts)} skills, plan_mode={in_plan})"
    )


eval_app = typer.Typer(no_args_is_help=True, help="Task evals (A/B + blind judge) and smoke.")
app.add_typer(eval_app, name="eval")

_FIXTURES_DIR_OPTION = typer.Option(
    "tests/product/evals", "--fixtures-dir", help="Directory holding fixtures/ and rubric-blogs.yaml"
)


@eval_app.command("fixtures")
def eval_fixtures(fixtures_dir: str = _FIXTURES_DIR_OPTION) -> None:
    """List fixtures with their expected rules/skills and rubric coverage."""
    from app.evals.rubric import list_fixtures

    rows = _fail_loud(lambda: list_fixtures(Path(fixtures_dir) / "fixtures"))
    summary = [
        {
            "id": fixture["id"],
            "criteria": len(fixture["rubric"]),
            "expected_rubric_min": fixture.get("expected_rubric_min"),
            "expected_rule_fires": fixture.get("expected_rule_fires", []),
            "expected_skill_reads": fixture.get("expected_skill_reads", []),
        }
        for fixture in rows
    ]
    typer.echo(json.dumps(summary, indent=2))


@eval_app.command("run")
def eval_run(
    fixture: str = typer.Option(None, "--fixture", help="Run one fixture id; omit for all"),
    fixtures_dir: str = _FIXTURES_DIR_OPTION,
) -> None:
    """Two-arm A/B per fixture with a blind LLM judge; writes report.json."""
    from app.evals.runner import run_evals

    report = _fail_loud(
        lambda: run_evals(
            user_home=_user_home(), fixtures_dir=Path(fixtures_dir), fixture_id=fixture
        )
    )
    typer.echo(json.dumps(report, indent=2))


@eval_app.command("install-smoke")
def eval_install_smoke(
    dry_run: bool = typer.Option(False, "--dry-run", help="Skip live server probes"),
) -> None:
    """Install into a throwaway HOME and verify tree, gates wiring, secrets."""
    from app.evals.smoke import run_install_smoke

    result = _fail_loud(lambda: run_install_smoke(dry_run=dry_run, user_home=_user_home()))
    typer.echo(json.dumps(result, indent=2))
    if not result["passed"]:
        raise typer.Exit(1)


def _not_implemented(verb: str, detail: str) -> None:
    typer.echo(f"betterai {verb}: not implemented in this build ({detail})", err=True)
    raise typer.Exit(1)


def _user_home() -> str:
    return os.environ.get("HOME") or str(Path.home())


def _parse_clients(raw: str) -> list[str]:
    """Split and validate --clients; a typo is a loud error, never a silent
    default (a swallowed `--clients cluade` used to wire the wrong set)."""
    names = [item.strip() for item in raw.split(",") if item.strip()]
    unknown = sorted(set(names) - set(CLIENT_NAMES))
    if unknown:
        raise Errors.config_invalid(
            "clients", f"unknown clients {unknown}; allowed: {list(CLIENT_NAMES)}"
        )
    if not names:
        raise Errors.config_invalid("clients", "at least one client is required")
    return names


def _write_token(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        path.write_text(secrets.token_hex(32) + "\n")
    path.chmod(0o600)


def _resolve_openrouter_key(inline: str, key_file: str, env_file_key: str = "") -> str:
    """The API key is the one required install input. Precedence: inline
    --openrouter-key > explicit --openrouter-key-file > the --env-file's
    BETTERAI_OPENROUTER_API_KEY > the process env var. Fail loud when none is
    set, naming every way to supply it."""
    if inline.strip():
        return inline.strip()
    if key_file:
        return _read_key_file(key_file)
    if env_file_key.strip():
        return env_file_key.strip()
    env_key = os.environ.get("BETTERAI_OPENROUTER_API_KEY", "").strip()
    if env_key:
        return env_key
    raise Errors.config_invalid(
        "openrouter_key",
        "no OpenRouter API key: set BETTERAI_OPENROUTER_API_KEY, put it in the "
        "--env-file, or pass --openrouter-key / --openrouter-key-file",
    )


def _read_env_file_overrides(env_file: str) -> tuple[dict[str, str], str, str, str]:
    """Parse the user config-surface `.env`: return (settings overrides, chat key,
    openai embedding key, skills token). Secrets are popped so they never land in
    the generated `.env` as values."""
    if not env_file:
        return {}, "", "", ""
    source = Path(env_file).expanduser()
    if not source.is_file():
        raise Errors.config_invalid("--env-file", f"no such file: {env_file}")
    overrides = read_env(source)
    chat_key = overrides.pop("BETTERAI_OPENROUTER_API_KEY", "")
    openai_key = overrides.pop("BETTERAI_OPENAI_API_KEY", "")
    skills_token = overrides.pop("BETTERAI_SKILLS_TOKEN", "")
    return overrides, chat_key, openai_key, skills_token


def _resolve_openai_key(inline: str, env_file_key: str, fallback: str) -> str:
    """Embedding provider (OpenAI) key. Precedence: --openai-key > the --env-file's
    BETTERAI_OPENAI_API_KEY > the process env var > the chat key (single-provider
    all-OpenAI install). Never fails: embeddings can always fall back to the chat key."""
    for candidate in (inline, env_file_key, os.environ.get("BETTERAI_OPENAI_API_KEY", ""), fallback):
        if candidate.strip():
            return candidate.strip()
    return fallback


def _resolve_skills_token(inline: str, env_file_key: str) -> str:
    """GitHub token for private skill sources. Precedence: --skills-token > the
    --env-file's BETTERAI_SKILLS_TOKEN > the process env var. Never fails: no token
    means anonymous sync (public repos only), which is the default install."""
    for candidate in (inline, env_file_key, os.environ.get("BETTERAI_SKILLS_TOKEN", "")):
        if candidate.strip():
            return candidate.strip()
    return ""


def _read_key_file(source: str) -> str:
    source_path = Path(source).expanduser()
    text = source_path.read_text() if source_path.is_file() else ""
    if not text.strip():
        raise Errors.config_invalid("--openrouter-key-file", f"no readable key at {source}")
    return text.strip()


def _make_memory_dirs(provider: str, user_home: str) -> None:
    service, _ = memory_provider_wiring(provider, user_home)
    for volume in (service or {}).get("volumes", []):
        Path(volume.split(":", 1)[0]).mkdir(parents=True, exist_ok=True)


def _fail_loud(fn):
    """One attempt; on typed failure print the envelope and exit 1. Any other
    exception (OSError, etc.) is wrapped in a BAI-000 envelope instead of a bare
    traceback -- operators match on codes, never stack frames."""
    try:
        return fn()
    except BetterAIError as exc:
        _print_exit(exc)
    except Exception as exc:
        typer.echo(
            json.dumps({"error": "BAI-000", "message": f"unexpected {type(exc).__name__}: {exc}"}),
            err=True,
        )
        raise typer.Exit(1) from exc


def _print_exit(error: BetterAIError) -> None:
    typer.echo(json.dumps(error.envelope()), err=True)
    raise typer.Exit(1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
