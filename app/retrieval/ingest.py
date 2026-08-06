"""Ingest: corpus artifacts -> redisvl vectorizer -> write-through PG then Redis.

The lean path: parse (corpus reader) -> embed with redisvl's own
OpenAI-compatible vectorizer pointed at OpenRouter -> load one search
index carrying the BM25 text fields, the facet tags, and the vector.

Facets are load-bearing for retrieval quality: skills cover different
parts of the full-stack process (e.g. fail-hard error handling is
specifically for networking), so `domain` and `category` are indexed as
filterable tags AND folded into the keywords text and the embedded
header line — a phase-specific query matches on all three signals.

PG is upserted FIRST so Redis is always rebuildable from durable rows; a
content-hash short-circuit reuses stored embeddings for unchanged
artifacts.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import redis.exceptions
from redisvl.index import SearchIndex
from redisvl.redis.utils import array_to_buffer
from redisvl.utils.vectorize import (
    BaseVectorizer,
    CustomTextVectorizer,
    OpenAITextVectorizer,
)

from app.corpus.schema import Artifact
from app.errors import Errors
from app.retrieval import pg
from app.settings import Settings

INDEX_NAME = "betterai"
KEY_PREFIX = "betterai:artifact"
INDEXED_ARTIFACT_TYPES = ("rule", "skill")
EMBED_BATCH = 64
VECTOR_DTYPE = "float32"


def index_schema(dim: int) -> dict:
    return {
        "index": {"name": INDEX_NAME, "prefix": KEY_PREFIX, "storage_type": "hash"},
        "fields": [
            {"name": "id", "type": "tag"},
            {"name": "artifact_type", "type": "tag"},
            {"name": "scope", "type": "tag"},
            {"name": "severity", "type": "tag"},
            {"name": "domain", "type": "tag"},
            {"name": "category", "type": "tag"},
            {"name": "title", "type": "text"},
            {"name": "body", "type": "text"},
            {"name": "keywords", "type": "text"},
            {
                "name": "embedding",
                "type": "vector",
                "attrs": {
                    "dims": dim,
                    "distance_metric": "cosine",
                    "algorithm": "flat",  # exact KNN: deterministic ranking
                    "datatype": VECTOR_DTYPE,
                },
            },
        ],
    }


def make_vectorizer(settings: Settings) -> BaseVectorizer:
    """The one embedding seam for ingest AND search. `local` embeds in-process
    (fastembed, no external API); `openai` calls an OpenAI-compatible endpoint.
    Built lazily (callers invoke it per operation), so the model spins up on
    demand -- redisvl/fastembed probe/load at construction, hence the guard."""
    try:
        if settings.embedding_provider == "local":
            return _local_vectorizer(settings)
        return _openai_vectorizer(settings)
    except Exception as exc:  # provider/model load or probe failure
        raise Errors.embedding_provider(str(exc)) from exc


def _openai_vectorizer(settings: Settings) -> OpenAITextVectorizer:
    # Embeddings can use a different endpoint/key than chat (OpenRouter can't
    # embed); empty embedding_* falls back to the chat base-url/key.
    base_url = settings.embedding_base_url or settings.openrouter_base_url
    key_file = settings.embedding_api_key_file or settings.openrouter_api_key_file
    key_path = Path(key_file)
    key = key_path.read_text().strip() if key_path.exists() else ""
    if not key:
        raise Errors.token_missing(str(key_path))
    return OpenAITextVectorizer(
        model=settings.embedding_model,
        api_config={"api_key": key, "base_url": base_url},
        dtype=VECTOR_DTYPE,
    )


def _local_vectorizer(settings: Settings) -> CustomTextVectorizer:
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise Errors.embedding_provider(
            "provider 'local' needs the local-embeddings extra: "
            "pip install betterai[local-embeddings] (or use provider=openai)"
        ) from exc

    # cache_dir=None lets fastembed use its default; the container pins it to the
    # mounted /data/models volume via FASTEMBED_CACHE_PATH so the download persists.
    # threads from OMP_NUM_THREADS: an explicit onnxruntime intra-op count so a VM
    # that misdetects the CPU can't spawn an all-cores thread storm. Unset (host
    # dev) -> None -> fastembed's own default.
    omp = os.environ.get("OMP_NUM_THREADS")
    model = TextEmbedding(
        model_name=settings.embedding_model,
        cache_dir=os.environ.get("FASTEMBED_CACHE_PATH"),
        threads=int(omp) if omp else None,
    )

    def embed_many(texts: list[str], **_kwargs) -> list[list[float]]:
        # parallel=1: single-process. fastembed's default forks a worker per core,
        # each loading the full model (~440MB) -- for a small corpus that is GBs of
        # RAM and minutes of fork/serialize overhead, not speed.
        return [vector.tolist() for vector in model.embed(list(texts), parallel=1)]

    return CustomTextVectorizer(
        embed=lambda text, **_kwargs: embed_many([text])[0],
        embed_many=embed_many,
        dtype=VECTOR_DTYPE,
    )


def make_index(settings: Settings) -> SearchIndex:
    try:
        return SearchIndex.from_dict(
            index_schema(settings.embedding_dim), redis_url=settings.redis_url
        )
    except redis.exceptions.RedisError as exc:
        raise Errors.stack_unavailable("redis", str(exc)) from exc


def embed_text(artifact: Artifact) -> str:
    """Facet header first so phase-specific queries ("networking error
    handling") land semantically even when the body wording differs."""
    header_parts = [
        part
        for part in (
            f"domain: {artifact.domain}" if artifact.domain else "",
            f"category: {artifact.category}" if artifact.category else "",
            f"applies when: {_intents(artifact)}" if _intents(artifact) else "",
        )
        if part
    ]
    sections = (" · ".join(header_parts), artifact.title, artifact.when_to_use or "", artifact.body)
    return "\n\n".join(section for section in sections if section)


def keywords_text(artifact: Artifact) -> str:
    """The BM25 keyword field: intents + facets, space-joined."""
    parts = [_intents(artifact), artifact.domain or "", artifact.category or ""]
    return " ".join(part for part in parts if part)


def _intents(artifact: Artifact) -> str:
    if artifact.applies_when is None:
        return ""
    return " ".join(artifact.applies_when.intents or [])


def content_hash(artifact: Artifact) -> str:
    """Reader-stamped hash wins; otherwise hash exactly the embedded text
    so any change that would alter the embedding also changes the hash."""
    if artifact.content_hash:
        return artifact.content_hash
    return hashlib.sha256(embed_text(artifact).encode("utf-8")).hexdigest()


def ingest(
    artifacts: list[Artifact],
    *,
    vectorizer: BaseVectorizer,
    index: SearchIndex,
    settings: Settings,
    rebuild: bool = False,
) -> dict:
    batch = [a for a in artifacts if a.artifact_type in INDEXED_ARTIFACT_TYPES]
    model = settings.embedding_model
    conn = pg.connect(settings.postgres_dsn)
    try:
        pg.ensure_schema(conn)
        embeddings, fresh = _resolve_embeddings(conn, batch, model, vectorizer, settings)
        for artifact in batch:  # PG first: Redis stays rebuildable from PG
            pg.upsert_artifact(conn, artifact, embeddings[artifact.id], model)
    finally:
        conn.close()
    _load_redis(index, batch, embeddings, rebuild=rebuild)
    return {"indexed": len(fresh), "skipped": len(batch) - len(fresh), "total": len(batch)}


def _resolve_embeddings(
    conn, batch: list[Artifact], model: str, vectorizer, settings: Settings
) -> tuple[dict[str, list[float]], list[Artifact]]:
    embeddings: dict[str, list[float]] = {}
    fresh: list[Artifact] = []
    for artifact in batch:
        stored = pg.fetch_indexed(conn, artifact.id, model)
        if stored is not None and stored.content_hash == content_hash(artifact):
            embeddings[artifact.id] = stored.embedding
            continue
        fresh.append(artifact)
    if fresh:
        vectors = embed_many(vectorizer, [embed_text(a) for a in fresh], settings.embedding_dim)
        embeddings.update({a.id: v for a, v in zip(fresh, vectors)})
    return embeddings, fresh


def embed_many(vectorizer, texts: list[str], dim: int) -> list[list[float]]:
    try:
        vectors = vectorizer.embed_many(texts, batch_size=EMBED_BATCH)
    except Exception as exc:  # re-raised typed: provider failure must say so
        raise Errors.embedding_provider(str(exc)) from exc
    for vector in vectors:
        if len(vector) != dim:
            raise Errors.embedding_provider(f"expected {dim} dims, got {len(vector)}")
    return [[float(value) for value in vector] for vector in vectors]


def _load_redis(
    index: SearchIndex, batch: list[Artifact], embeddings: dict, *, rebuild: bool = False
) -> None:
    records = [
        {
            "id": artifact.id,
            "artifact_type": artifact.artifact_type,
            "scope": artifact.scope,
            "severity": artifact.severity or "",
            "domain": artifact.domain or "",
            "category": artifact.category or "",
            "title": artifact.title,
            "body": artifact.body,
            "keywords": keywords_text(artifact),
            "when_to_use": artifact.when_to_use or "",
            "embedding": array_to_buffer(embeddings[artifact.id], dtype=VECTOR_DTYPE),
        }
        for artifact in batch
    ]
    try:
        if rebuild and index.exists():
            # Full reindex: drop + recreate so a changed embedding dimension (e.g.
            # after switching BETTERAI_EMBEDDING_PROVIDER) rebuilds the schema
            # instead of failing to load new-dim vectors into the old index.
            index.create(overwrite=True, drop=True)
        elif not index.exists():
            index.create()
        if records:
            index.load(records, id_field="id")
    except redis.exceptions.RedisError as exc:
        raise Errors.stack_unavailable("redis", str(exc)) from exc
