"""Generation-time configuration values: the ONE home for them.

WHY this module exists: the runtime Settings layer has zero defaults --
a missing key crashes boot with BAI-120. Every concrete value therefore
must be minted exactly once, at install time, and written into the
user-visible `.env`. Nothing else in the codebase invents config values.

Every settings value has a default here (the judge model defaults to
``DEFAULT_AGENT_MODEL``), so a bare call yields a complete, valid `.env`.
The user `.env` / CLI overrides layer on top; container internals are forced
last so an override cannot break the /data layout or DB auth. The single value
with no default is the OpenRouter API **key**, which is not a settings key:
the CLI resolves it (``--openrouter-key`` > ``--openrouter-key-file`` >
``BETTERAI_OPENROUTER_API_KEY`` env) and writes it to
``<home>/.betterai/openrouter-key`` (0600); the env only names the in-container
path to that file.

Paths in the returned mapping are container paths, because the `.env`
is the container's env_file: ``<home>/.betterai`` on the host mounts at
``/data`` in-container (so the model cache ``<home>/.betterai/models``
is ``/data/models``, the compose file is ``/data/docker-compose.yml``).
``BETTERAI_POSTGRES_PASSWORD`` is extra (not in REQUIRED_KEYS): docker
compose interpolates it into the postgres service from the same `.env`.
"""

from __future__ import annotations

import json
import secrets
from importlib.metadata import version
from pathlib import Path

from app.errors import Errors
from app.settings import REQUIRED_KEYS, Settings

# Published image repo; the tag is derived from the installed package version
# (default_image) so it never drifts from pyproject. Overridable per install
# via --image, so this literal is a default, not a hard dependency.
DEFAULT_IMAGE_REPO = "ghcr.io/nicov7/personal-harness-py"
SUPERGATEWAY_IMAGE = "supercorp/supergateway:3.4.3"
REDIS_IMAGE = "redis:8.8"
POSTGRES_IMAGE = "pgvector/pgvector:0.8.4-pg17-bookworm"
MCP_PORT = 7777
# Host clients use to reach the published server port (compose publishes
# 127.0.0.1 only); this module is the one sanctioned home for the literal.
SERVER_HOST = "127.0.0.1"
DOCKER_SOCK = "/var/run/docker.sock"
CONTAINER_DATA = "/data"
# Default general skill pack wired by `install --with-default-skills`; the repo
# and ref are overridable per install so the pack is not pinned to one owner.
DEFAULT_SKILLS_REPO = "nicov7/betterai-skills"
DEFAULT_SKILLS_REF = "main"
# Judge/distiller/classifier model (also the prompt-improver fallback). The CLI
# passes this as the --judge-model default so a keys-only install needs no model
# flag; overridable per install.
DEFAULT_AGENT_MODEL = "google/gemini-2.5-flash"


def default_image() -> str:
    """The container image ref the installer bakes into `.env` by default:
    the published repo tagged with the installed engine version, so a re-install
    always names the image matching the running code (no duplicated tag literal
    to drift from pyproject)."""
    return f"{DEFAULT_IMAGE_REPO}:{version('betterai')}"


def default_skill_sources(repo: str, ref: str) -> str:
    """BETTERAI_SKILL_SOURCES JSON for the single opt-in 'default' github pack."""
    return json.dumps([{"id": "default", "type": "github", "repo": repo, "ref": ref}])


def betterai_root(home: str) -> str:
    """Host-side install root; mounted at CONTAINER_DATA in the container."""
    return str(Path(home) / ".betterai")


def installed_port(home: str) -> str:
    """The MCP port this install actually uses -- read from the generated
    `.env` so host tooling honors a custom BETTERAI_MCP_PORT. Falls back to the
    default before the first install (no `.env` yet)."""
    from app.installer.env_file import read_env

    env_path = Path(betterai_root(home)) / ".env"
    if env_path.is_file():
        return read_env(env_path).get("BETTERAI_MCP_PORT") or str(MCP_PORT)
    return str(MCP_PORT)


def install_env_values(
    home: str,
    overrides: dict | None = None,
    *,
    existing: dict[str, str] | None = None,
    with_default_skills: bool = False,
    default_skills_repo: str = DEFAULT_SKILLS_REPO,
    default_skills_ref: str = DEFAULT_SKILLS_REF,
) -> dict[str, str]:
    """Return the complete env mapping the installer writes to `.env`.

    Every key has a default, so a bare call succeeds. Raises BAI-120 only if a
    caller override blanks a required key, and BAI-121 when an override carries
    an invalid value (e.g. an unknown edit granularity) -- caught here so a bad
    `.env` never reaches container boot.

    `existing` is the previously-written `.env` on a re-install: its postgres
    password is reused so the running data volume (initialized with the first
    password) still authenticates. Minting a fresh password would silently
    break `betterai start`.
    """
    del home  # container paths are fixed; kept in the signature for the seam
    password = (existing or {}).get("BETTERAI_POSTGRES_PASSWORD") or secrets.token_urlsafe(24)
    # Tunable defaults: a user `.env` (or CLI flag) may override any of these.
    # BETTERAI_IMAGE is an extra key (like the postgres password) compose
    # interpolates; the app never reads its own image.
    values: dict[str, str] = {
        "BETTERAI_IMAGE": default_image(),
        "BETTERAI_MCP_PORT": str(MCP_PORT),
        "BETTERAI_OPENROUTER_BASE_URL": "https://openrouter.ai/api/v1",
        "BETTERAI_OPENROUTER_AGENT_MODEL": DEFAULT_AGENT_MODEL,
        # Cloud embeddings via OpenAI by default (vectors are stored locally in
        # PG+redis). OpenRouter can't embed, so embeddings get their own endpoint,
        # independent of the chat base-url. Switch to "local" (fastembed, the
        # local-embeddings extra) for an offline embedder.
        "BETTERAI_EMBEDDING_PROVIDER": "openai",
        "BETTERAI_EMBEDDING_MODEL": "text-embedding-3-small",
        "BETTERAI_EMBEDDING_DIM": "1536",
        "BETTERAI_EMBEDDING_BASE_URL": "https://api.openai.com/v1",
        "BETTERAI_HYBRID_FUSION": "rrf",
        "BETTERAI_HYBRID_ALPHA": "0.7",
        "BETTERAI_SIMILARITY_THRESHOLD": "0.35",
        "BETTERAI_MAX_CANDIDATES": "100",
        "BETTERAI_EDIT_GRANULARITY": "none",
        "BETTERAI_MEMORY_PROVIDER": "none",
        "BETTERAI_PLAN_GLOB": "**/.claude/plans/*.md",
        "BETTERAI_COMMENT_VERBOSITY": "default",
        "BETTERAI_READ_GATE": "on",
        "BETTERAI_RECEIPT_GATE": "on",
        "BETTERAI_REQUIRED_READS_MAX": "5",
        "BETTERAI_SKILL_SOURCES": "[]",
        "BETTERAI_SKILLS_SYNC_TTL": "3600",
    }
    if with_default_skills:
        values["BETTERAI_SKILL_SOURCES"] = default_skill_sources(
            default_skills_repo, default_skills_ref
        )
    values.update(overrides or {})
    # Container internals are forced AFTER overrides: a user `.env` may tune the
    # port or models, but must never change the container's paths, service
    # hostnames, or secrets -- that would break the bind-mounted /data layout or
    # DB auth. ALLOWED_HOSTS/DSN derive from the resolved port/password.
    port = values["BETTERAI_MCP_PORT"]
    values.update(
        {
            "BETTERAI_CORPUS_ROOT": CONTAINER_DATA,
            "BETTERAI_AUDIT_PATH": f"{CONTAINER_DATA}/audit/audit.jsonl",
            "BETTERAI_BIND_HOST": "0.0.0.0",
            "BETTERAI_TOKEN_PATH": f"{CONTAINER_DATA}/token",
            "BETTERAI_ALLOWED_HOSTS": ",".join(
                f"{host}:{port}" for host in ("127.0.0.1", "localhost", "host.docker.internal")
            ),
            "BETTERAI_REDIS_URL": "redis://redis:6379",
            "BETTERAI_POSTGRES_PASSWORD": password,
            "BETTERAI_POSTGRES_DSN": f"postgresql://betterai:{password}@postgres:5432/betterai",
            "BETTERAI_OPENROUTER_API_KEY_FILE": f"{CONTAINER_DATA}/openrouter-key",
            # Embedding provider's key file (OpenAI); the installer writes it from
            # --openai-key / BETTERAI_OPENAI_API_KEY (or reuses the chat key).
            "BETTERAI_EMBEDDING_API_KEY_FILE": f"{CONTAINER_DATA}/openai-key",
            # GitHub token for private skill sources; the installer writes it only
            # when --skills-token / BETTERAI_SKILLS_TOKEN is given, else the file is
            # absent and the sync stays anonymous (public repos only).
            "BETTERAI_SKILLS_TOKEN_FILE": f"{CONTAINER_DATA}/skills-token",
            "BETTERAI_COMPOSE_FILE": f"{CONTAINER_DATA}/docker-compose.yml",
            "BETTERAI_DOCKER_SOCK": DOCKER_SOCK,
            # Local embedding model cache on the mounted volume: fastembed
            # downloads the model once here and reuses it across restarts.
            "FASTEMBED_CACHE_PATH": f"{CONTAINER_DATA}/models",
            # Cap onnxruntime threads: in a container/VM it can misdetect the CPU
            # ("Unknown CPU vendor") and spawn ~all-cores threads, thrashing the
            # embed. An explicit count overrides that auto-sizing.
            "OMP_NUM_THREADS": "4",
        }
    )
    if not values.get("BETTERAI_PROMPT_IMPROVER_MODEL"):
        # Generation-time derivation (sanctioned here, never at runtime):
        # the prompt improver reuses the judge model unless the installer
        # was told otherwise; "off" disables expansion explicitly.
        values["BETTERAI_PROMPT_IMPROVER_MODEL"] = values.get(
            "BETTERAI_OPENROUTER_AGENT_MODEL", ""
        )
    missing = [key for key in REQUIRED_KEYS if not values.get(key)]
    if missing:
        raise Errors.config_missing(missing)
    Settings.from_env(values)  # BAI-121 here beats an opaque BAI-606 at container boot
    return values
