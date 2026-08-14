"""Runtime configuration. Every key is required — there are NO defaults.

A missing key crashes boot with BAI-120 listing exactly what is absent
(config-explicit-no-defaults). Generation-time values live in the
installer (`app/installer/install_env.py`), which writes them into the
user-visible `.env`; nothing is silently applied at runtime.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.errors import Errors

EDIT_GRANULARITIES = ("function", "file", "none")
EMBEDDING_PROVIDERS = ("local", "openai")
HYBRID_FUSIONS = ("linear", "rrf")
MEMORY_PROVIDERS = ("basic-memory", "cognee", "none")
COMMENT_MODES = ("default", "none", "tokens", "lines")
READ_GATE_MODES = ("on", "off")
RECEIPT_GATE_MODES = ("on", "off")
SKILL_SOURCE_TYPES = ("github", "local")
_SOURCE_ID_RE = re.compile(r"^[a-z0-9-]+$")


@dataclass(frozen=True)
class SkillSource:
    """One place the corpus pulls a detached skill pack from.

    ``location`` is 'owner/repo' for github (``ref`` a branch or tag) or a
    filesystem path for local (``ref`` is None). Each source lands under its
    own ``sources/<id>/`` corpus namespace; list order is retrieval
    precedence -- later sources override earlier ones by id
    (app/corpus/reader.py).
    """

    id: str
    type: str
    location: str
    ref: str | None


REQUIRED_KEYS = (
    "BETTERAI_CORPUS_ROOT",
    "BETTERAI_AUDIT_PATH",
    "BETTERAI_BIND_HOST",
    "BETTERAI_MCP_PORT",
    "BETTERAI_TOKEN_PATH",
    "BETTERAI_REDIS_URL",
    "BETTERAI_POSTGRES_DSN",
    "BETTERAI_OPENROUTER_BASE_URL",
    "BETTERAI_OPENROUTER_API_KEY_FILE",
    "BETTERAI_EMBEDDING_PROVIDER",
    "BETTERAI_EMBEDDING_MODEL",
    "BETTERAI_OPENROUTER_AGENT_MODEL",
    "BETTERAI_PROMPT_IMPROVER_MODEL",
    "BETTERAI_EMBEDDING_DIM",
    "BETTERAI_HYBRID_FUSION",
    "BETTERAI_HYBRID_ALPHA",
    "BETTERAI_SIMILARITY_THRESHOLD",
    "BETTERAI_MAX_CANDIDATES",
    "BETTERAI_EDIT_GRANULARITY",
    "BETTERAI_MEMORY_PROVIDER",
    "BETTERAI_PLAN_GLOB",
    "BETTERAI_COMPOSE_FILE",
    "BETTERAI_DOCKER_SOCK",
    "BETTERAI_COMMENT_VERBOSITY",
    "BETTERAI_READ_GATE",
    "BETTERAI_RECEIPT_GATE",
    "BETTERAI_REQUIRED_READS_MAX",
    "BETTERAI_SKILL_SOURCES",
    "BETTERAI_SKILLS_SYNC_TTL",
)

# Present-but-unset is allowed only for keys whose absence is a meaningful
# state, never a hidden default. BETTERAI_ALLOWED_HOSTS unset means "derive
# from bind host + port".
# Embedding endpoint keys are optional: unset means "reuse the chat base-url/key"
# (single-provider install). Set them to point embeddings at a different provider
# than chat (e.g. chat via OpenRouter, embeddings via OpenAI).
OPTIONAL_KEYS = (
    "BETTERAI_ALLOWED_HOSTS",
    "BETTERAI_EMBEDDING_BASE_URL",
    "BETTERAI_EMBEDDING_API_KEY_FILE",
    "BETTERAI_SKILLS_TOKEN_FILE",
)


@dataclass(frozen=True)
class CommentPolicy:
    """Comment-verbosity directive injected into every prompt's context.

    mode "default" injects nothing; "none" bans new comments; "tokens" /
    "lines" carry an integer budget in `limit`.
    """

    mode: str
    limit: int | None = None


def parse_comment_policy(raw: str) -> CommentPolicy:
    """Parse 'default' | 'none' | 'tokens:<int>' | 'lines:<int>'.

    Raises ValueError so callers decide the typed error (settings wraps
    into BAI-121; the hook layer treats a bad skill setting the same way).
    """
    mode, _, argument = raw.strip().partition(":")
    if mode not in COMMENT_MODES:
        raise ValueError(f"expected one of {COMMENT_MODES}, got {raw!r}")
    if mode in ("default", "none"):
        if argument:
            raise ValueError(f"{mode!r} takes no argument, got {raw!r}")
        return CommentPolicy(mode=mode)
    if not argument.isdigit() or int(argument) < 1:
        raise ValueError(f"{mode!r} needs a positive integer argument, got {raw!r}")
    return CommentPolicy(mode=mode, limit=int(argument))


@dataclass(frozen=True)
class Settings:
    corpus_root: str
    audit_path: str
    bind_host: str
    mcp_port: int
    token_path: str
    allowed_hosts: tuple[str, ...] | None
    redis_url: str
    postgres_dsn: str
    openrouter_base_url: str
    openrouter_api_key_file: str
    embedding_provider: str  # "local" (in-process fastembed) | "openai" (hosted endpoint)
    embedding_model: str  # fastembed model id for local, OpenAI model id for openai
    embedding_base_url: str  # "" falls back to openrouter_base_url (chat endpoint)
    embedding_api_key_file: str  # "" falls back to openrouter_api_key_file (chat key)
    openrouter_agent_model: str
    prompt_improver_model: str  # "off" disables prompt expansion explicitly
    embedding_dim: int
    hybrid_fusion: str
    hybrid_alpha: float
    similarity_threshold: float
    max_candidates: int
    edit_granularity: str
    memory_provider: str
    plan_glob: str
    compose_file: str
    docker_sock: str
    comment_verbosity: CommentPolicy
    read_gate: str  # "off" is the explicit escape hatch: delivery/receipts/audit still run
    receipt_gate: str  # mirrors read_gate: "off" disables only the deny
    intent_router: str  # "on" expands intent->domains into the retrieval facet; "off" = pre-wiring behavior
    required_reads_max: int
    skill_sources: tuple[SkillSource, ...]  # detached packs in precedence order (empty = built-ins only)
    skills_sync_ttl: int
    skills_token_file: str  # "" = anonymous sync (public repos only); a path enables private-source auth

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        missing = [key for key in REQUIRED_KEYS if not env.get(key)]
        if missing:
            raise Errors.config_missing(missing)
        return cls(
            corpus_root=env["BETTERAI_CORPUS_ROOT"],
            audit_path=env["BETTERAI_AUDIT_PATH"],
            bind_host=env["BETTERAI_BIND_HOST"],
            mcp_port=_int(env, "BETTERAI_MCP_PORT"),
            token_path=env["BETTERAI_TOKEN_PATH"],
            allowed_hosts=_hosts(env.get("BETTERAI_ALLOWED_HOSTS")),
            redis_url=env["BETTERAI_REDIS_URL"],
            postgres_dsn=env["BETTERAI_POSTGRES_DSN"],
            openrouter_base_url=env["BETTERAI_OPENROUTER_BASE_URL"],
            openrouter_api_key_file=env["BETTERAI_OPENROUTER_API_KEY_FILE"],
            embedding_provider=_choice(env, "BETTERAI_EMBEDDING_PROVIDER", EMBEDDING_PROVIDERS),
            embedding_model=env["BETTERAI_EMBEDDING_MODEL"],
            embedding_base_url=env.get("BETTERAI_EMBEDDING_BASE_URL", ""),
            embedding_api_key_file=env.get("BETTERAI_EMBEDDING_API_KEY_FILE", ""),
            openrouter_agent_model=env["BETTERAI_OPENROUTER_AGENT_MODEL"],
            prompt_improver_model=env["BETTERAI_PROMPT_IMPROVER_MODEL"],
            embedding_dim=_int(env, "BETTERAI_EMBEDDING_DIM"),
            hybrid_fusion=_choice(env, "BETTERAI_HYBRID_FUSION", HYBRID_FUSIONS),
            hybrid_alpha=_float(env, "BETTERAI_HYBRID_ALPHA"),
            similarity_threshold=_unit_interval(env, "BETTERAI_SIMILARITY_THRESHOLD"),
            max_candidates=_int(env, "BETTERAI_MAX_CANDIDATES"),
            edit_granularity=_choice(env, "BETTERAI_EDIT_GRANULARITY", EDIT_GRANULARITIES),
            memory_provider=_choice(env, "BETTERAI_MEMORY_PROVIDER", MEMORY_PROVIDERS),
            plan_glob=env["BETTERAI_PLAN_GLOB"],
            compose_file=env["BETTERAI_COMPOSE_FILE"],
            docker_sock=env["BETTERAI_DOCKER_SOCK"],
            comment_verbosity=_comment_policy(env, "BETTERAI_COMMENT_VERBOSITY"),
            read_gate=_choice(env, "BETTERAI_READ_GATE", READ_GATE_MODES),
            receipt_gate=_choice(env, "BETTERAI_RECEIPT_GATE", RECEIPT_GATE_MODES),
            intent_router=_optional_choice(env, "BETTERAI_INTENT_ROUTER", ("on", "off"), "on"),
            required_reads_max=_positive_int(env, "BETTERAI_REQUIRED_READS_MAX"),
            skill_sources=_skill_sources(env, "BETTERAI_SKILL_SOURCES"),
            skills_sync_ttl=_positive_int(env, "BETTERAI_SKILLS_SYNC_TTL"),
            skills_token_file=env.get("BETTERAI_SKILLS_TOKEN_FILE", ""),
        )


def _int(env: Mapping[str, str], key: str) -> int:
    raw = env[key]
    try:
        return int(raw)
    except ValueError as exc:
        raise Errors.config_invalid(key, f"expected integer, got {raw!r}") from exc


def _float(env: Mapping[str, str], key: str) -> float:
    raw = env[key]
    try:
        return float(raw)
    except ValueError as exc:
        raise Errors.config_invalid(key, f"expected number, got {raw!r}") from exc


def _unit_interval(env: Mapping[str, str], key: str) -> float:
    value = _float(env, key)
    if not 0.0 <= value <= 1.0:
        raise Errors.config_invalid(key, f"expected a value in [0, 1], got {value}")
    return value


def _choice(env: Mapping[str, str], key: str, allowed: tuple[str, ...]) -> str:
    raw = env[key]
    if raw not in allowed:
        raise Errors.config_invalid(key, f"expected one of {allowed}, got {raw!r}")
    return raw


def _optional_choice(
    env: Mapping[str, str], key: str, allowed: tuple[str, ...], default: str
) -> str:
    raw = env.get(key, default)
    if raw not in allowed:
        raise Errors.config_invalid(key, f"expected one of {allowed}, got {raw!r}")
    return raw


def _positive_int(env: Mapping[str, str], key: str) -> int:
    value = _int(env, key)
    if value < 1:
        raise Errors.config_invalid(key, f"expected an integer >= 1, got {value}")
    return value


def _comment_policy(env: Mapping[str, str], key: str) -> CommentPolicy:
    try:
        return parse_comment_policy(env[key])
    except ValueError as exc:
        raise Errors.config_invalid(key, str(exc)) from exc


def _skill_sources(env: Mapping[str, str], key: str) -> tuple[SkillSource, ...]:
    """Parse BETTERAI_SKILL_SOURCES: a JSON array of source objects (empty
    array = built-ins only). Array order is retrieval precedence."""
    raw = env[key]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise Errors.config_invalid(key, f"expected a JSON array, got {raw!r}: {exc}")
    if not isinstance(data, list):
        raise Errors.config_invalid(key, f"expected a JSON array, got {type(data).__name__}")
    seen: set[str] = set()
    return tuple(_one_source(key, item, seen) for item in data)


def _one_source(key: str, item: object, seen: set[str]) -> SkillSource:
    if not isinstance(item, dict):
        raise Errors.config_invalid(key, f"each source must be an object, got {item!r}")
    source_id = item.get("id")
    if not isinstance(source_id, str) or not _SOURCE_ID_RE.match(source_id):
        raise Errors.config_invalid(key, f"source id must match [a-z0-9-]+, got {source_id!r}")
    if source_id in seen:
        raise Errors.config_invalid(key, f"duplicate source id {source_id!r}")
    seen.add(source_id)
    source_type = item.get("type")
    if source_type not in SKILL_SOURCE_TYPES:
        raise Errors.config_invalid(
            key,
            f"source {source_id!r} type must be one of {SKILL_SOURCE_TYPES}, "
            f"got {item.get('type')!r}",
        )
    if source_type == "github":
        repo = item.get("repo")
        ref = item.get("ref")
        if not isinstance(repo, str) or repo.count("/") != 1 or not all(repo.split("/")):
            raise Errors.config_invalid(
                key, f"github source {source_id!r} needs 'repo' as 'owner/name', got {repo!r}"
            )
        if not isinstance(ref, str) or not ref:
            raise Errors.config_invalid(key, f"github source {source_id!r} needs a non-empty 'ref'")
        return SkillSource(id=source_id, type="github", location=repo, ref=ref)
    path = item.get("path")
    if not isinstance(path, str) or not path:
        raise Errors.config_invalid(key, f"local source {source_id!r} needs a non-empty 'path'")
    return SkillSource(id=source_id, type="local", location=path, ref=None)


def _hosts(raw: str | None) -> tuple[str, ...] | None:
    if raw is None or raw.strip() == "":
        return None
    return tuple(host.strip() for host in raw.split(",") if host.strip())
