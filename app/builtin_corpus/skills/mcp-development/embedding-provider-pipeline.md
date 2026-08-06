---
id: embedding-provider-pipeline
title: Wire the pluggable embedding provider (local fastembed vs hosted)
category: mcp-development
when_to_use: |
  When changing how BetterAI computes embeddings — the vectorizer, the
  BETTERAI_EMBEDDING_* config, the redis/pg vector dimension, or adding an
  embedding backend.
steps_count: 6
estimated_minutes: 25
applies_when:
  paths:
    - app/retrieval/ingest.py
    - app/retrieval/search.py
    - app/installer/install_env.py
    - .env.example
  intents:
    - add embedding provider
    - local embeddings
    - embedding model
    - reindex
    - embedding dimension
related_rules:
  - fail-loud-no-retries
  - config-explicit-no-defaults
related_skills:
  - implement-installable-harness-package
created: 2026-08-06
---

## When to use this skill

Any change to how embeddings are produced or configured. Embeddings are the
retrieval backbone: a broken or mismatched embedder silently degrades every
skill match, so treat provider/model/dimension as one coupled unit.

## Steps

1. `make_vectorizer(settings)` in `app/retrieval/ingest.py` is the ONE embedding
   seam — both ingest and query (`search.py`) route through it. Add a backend by
   branching there, never by constructing a vectorizer elsewhere.
2. Dispatch on `settings.embedding_provider` (`BETTERAI_EMBEDDING_PROVIDER`,
   choice `local | openai`, default **openai**). `openai` = `OpenAITextVectorizer`
   against an OpenAI-compatible endpoint (cloud-computed, vectors stored locally in
   PG+redis — RAG needs ONLY this provider, chat is separate). `local` = in-process
   fastembed via `CustomTextVectorizer`; fastembed is an **optional extra**
   (`pip install betterai[local-embeddings]`), NOT in the default image, so the
   lazy import raises an actionable BAI-604 when missing.
2a. Chat and embedding endpoints are **independent**: `_openai_vectorizer` uses
   `embedding_base_url`/`embedding_api_key_file` when set, else falls back to the
   chat `openrouter_base_url`/key. OpenRouter does NOT serve embeddings, so a split
   install runs chat on OpenRouter and embeddings on OpenAI with a separate key.
3. Build the model **lazily** (inside `make_vectorizer`, called per operation) so
   it spins up on demand, and wrap construction in
   `try/except -> Errors.embedding_provider` (BAI-604): fastembed downloads the
   model and redisvl probes the provider at construction — both can fail.
4. `BETTERAI_EMBEDDING_MODEL` is provider-agnostic (a fastembed id like
   `BAAI/bge-base-en-v1.5` for local, an OpenAI id for openai) and
   `BETTERAI_EMBEDDING_DIM` MUST equal the model's output dim (bge-base=768,
   text-embedding-3-small=1536). A wrong dim fails the length check in
   `embed_many()` — keep model/dim changed together.
5. Cache local models on the mounted volume: the installer forces
   `FASTEMBED_CACHE_PATH=/data/models` so the download persists across restarts.
   Never bake the model into the image.
6. A provider/model/dimension change requires a **reindex** (`betterai index`)
   because the redis/pg vector schema is created at `embedding_dim` and stored
   vectors are model-specific. A full reindex (`index_corpus` → `ingest(rebuild=True)`)
   drops+recreates the redis index so a changed dimension takes effect — no manual
   index clear needed; incremental `index_artifact` never recreates.

## What good looks like

`BETTERAI_EMBEDDING_PROVIDER=local` on a fresh keys-only install: `betterai index`
downloads bge-base once to `~/.betterai/models`, builds a 768-dim index, and
`betterai why <file>` returns matches with no embeddings API in the loop.

## Anti-patterns

- Pointing the hosted provider at OpenRouter for embeddings — **OpenRouter does
  not serve `/embeddings`** (401), which surfaces as BAI-604. Hosted must target a
  real embeddings endpoint (OpenAI, Azure, a local Ollama/vLLM OpenAI shim).
- Changing the embedding model without updating `BETTERAI_EMBEDDING_DIM` and
  reindexing — the index keeps the old dimension and every query mis-scores.
- Constructing a vectorizer outside `make_vectorizer`, so ingest and query drift
  onto different providers.
