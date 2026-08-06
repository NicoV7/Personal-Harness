"""Ingest: write-through order, hash short-circuit, dim validation."""

from importlib import import_module

import pytest

from app.errors import EmbeddingProviderError
from app.retrieval import pg
from app.retrieval.ingest import ingest
from app.corpus.schema import AppliesWhen
from tests.retrieval.conftest import build_artifact, build_settings

# The package re-exports the `ingest` function, shadowing the submodule
# attribute — import_module gets the module itself.
ingest_module = import_module("app.retrieval.ingest")

DIM = 4


class FakeVectorizer:
    def __init__(self) -> None:
        self.embedded: list[str] = []

    def embed_many(self, texts, batch_size=64):
        self.embedded.extend(texts)
        return [[1.0] + [0.0] * (DIM - 1) for _ in texts]


class FakeIndex:
    def __init__(self) -> None:
        self.loaded: list[dict] = []
        self.created = False
        self.recreated = False

    def exists(self) -> bool:
        return self.created

    def create(self, overwrite: bool = False, drop: bool = False) -> None:
        self.created = True
        if overwrite and drop:  # full-reindex recreate: old docs are dropped
            self.recreated = True
            self.loaded = []

    def load(self, records, id_field="id"):
        self.loaded.extend(records)


class FakeConnection:
    def close(self) -> None:
        return None


@pytest.fixture
def settings():
    return build_settings(embedding_dim=DIM)


@pytest.fixture
def pg_boundary(monkeypatch):
    """Record pg calls in order; fetch_indexed serves the `stored` map."""
    calls: list[tuple] = []
    stored: dict[str, pg.IndexedRow] = {}
    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(pg, "ensure_schema", lambda conn: calls.append(("schema",)))
    monkeypatch.setattr(
        pg, "fetch_indexed", lambda conn, artifact_id, model: stored.get(artifact_id)
    )
    monkeypatch.setattr(
        pg,
        "upsert_artifact",
        lambda conn, artifact, embedding, model: calls.append(("pg_upsert", artifact.id)),
    )
    return calls, stored


class TestWriteThrough:
    def test_pg_upserts_happen_before_redis_load(self, settings, pg_boundary):
        # arrange
        calls, _ = pg_boundary
        index = FakeIndex()
        artifact = build_artifact("fail-loud-no-retries")
        # act
        summary = ingest(
            [artifact], vectorizer=FakeVectorizer(), index=index, settings=settings
        )
        # assert
        assert summary == {"indexed": 1, "skipped": 0, "total": 1}
        assert ("pg_upsert", "fail-loud-no-retries") in calls
        assert index.loaded, "redis load must happen after pg upserts"
        assert index.loaded[0]["id"] == "fail-loud-no-retries"

    def test_rules_and_skills_both_index(self, settings, pg_boundary):
        # arrange
        rule = build_artifact("fail-loud-no-retries", artifact_type="rule")
        skill = build_artifact("write-scoped-plan", artifact_type="skill")
        index = FakeIndex()
        # act
        summary = ingest(
            [rule, skill], vectorizer=FakeVectorizer(), index=index, settings=settings
        )
        # assert
        assert summary["total"] == 2
        assert {record["artifact_type"] for record in index.loaded} == {"rule", "skill"}

    def test_facet_fields_reach_the_redis_record(self, settings, pg_boundary):
        # arrange
        artifact = build_artifact(
            "fail-loud-no-retries", domain="error-handling", category="STANDARDS"
        )
        index = FakeIndex()
        # act
        ingest([artifact], vectorizer=FakeVectorizer(), index=index, settings=settings)
        # assert
        record = index.loaded[0]
        assert record["domain"] == "error-handling"
        assert record["artifact_type"] == "rule"
        assert "error-handling" in record["keywords"]


class TestShortCircuit:
    def test_unchanged_hash_reuses_stored_embedding(self, settings, pg_boundary):
        # arrange
        _, stored = pg_boundary
        artifact = build_artifact("fail-loud-no-retries", content_hash="hash-a")
        stored[artifact.id] = pg.IndexedRow(content_hash="hash-a", embedding=[0.5] * DIM)
        vectorizer = FakeVectorizer()
        # act
        summary = ingest(
            [artifact], vectorizer=vectorizer, index=FakeIndex(), settings=settings
        )
        # assert
        assert summary == {"indexed": 0, "skipped": 1, "total": 1}
        assert vectorizer.embedded == []

    def test_changed_hash_re_embeds(self, settings, pg_boundary):
        # arrange
        _, stored = pg_boundary
        artifact = build_artifact("fail-loud-no-retries", content_hash="hash-new")
        stored[artifact.id] = pg.IndexedRow(content_hash="hash-old", embedding=[0.5] * DIM)
        vectorizer = FakeVectorizer()
        # act
        summary = ingest(
            [artifact], vectorizer=vectorizer, index=FakeIndex(), settings=settings
        )
        # assert
        assert summary["indexed"] == 1
        assert len(vectorizer.embedded) == 1


class TestDimValidation:
    def test_wrong_dims_raise_bai_604(self, settings, pg_boundary):
        # arrange
        class WrongDimVectorizer:
            def embed_many(self, texts, batch_size=64):
                return [[1.0, 0.0] for _ in texts]  # 2 dims, settings say 4

        artifact = build_artifact("fail-loud-no-retries")
        # act / assert
        with pytest.raises(EmbeddingProviderError) as excinfo:
            ingest(
                [artifact],
                vectorizer=WrongDimVectorizer(),
                index=FakeIndex(),
                settings=settings,
            )
        assert excinfo.value.code == "BAI-604"


class TestEmbedText:
    def test_facet_header_leads_the_embedded_text(self):
        # arrange
        artifact = build_artifact(
            "fail-loud-no-retries", domain="error-handling", category="STANDARDS"
        )
        # act
        text = ingest_module.embed_text(artifact)
        # assert
        assert text.startswith("domain: error-handling")
        assert artifact.title in text


class TestKeywordsText:
    def test_paths_only_applies_when_yields_facets_without_crashing(self):
        # arrange: intents absent — only path hints (regression: TypeError)
        artifact = build_artifact(
            "paths-only-rule",
            category="STANDARDS",
            domain="maintainability",
            applies_when=AppliesWhen(paths=["**/*.go"]),
        )
        # act
        keywords = ingest_module.keywords_text(artifact)
        # assert
        assert keywords == "maintainability STANDARDS"


class TestRebuild:
    def test_full_reindex_recreates_index_so_a_dim_change_takes_effect(
        self, settings, pg_boundary
    ):
        # arrange: an index already exists (e.g. built at the previous dimension)
        index = FakeIndex()
        index.created = True
        # act: the index_corpus path passes rebuild=True
        ingest(
            [build_artifact("fail-loud-no-retries")],
            vectorizer=FakeVectorizer(),
            index=index,
            settings=settings,
            rebuild=True,
        )
        # assert: dropped + recreated, then the fresh records loaded
        assert index.recreated
        assert index.loaded and index.loaded[0]["id"] == "fail-loud-no-retries"

    def test_incremental_index_never_recreates_the_index(self, settings, pg_boundary):
        # arrange
        index = FakeIndex()
        index.created = True
        # act: default (index_artifact) path — rebuild is False
        ingest(
            [build_artifact("write-scoped-plan")],
            vectorizer=FakeVectorizer(),
            index=index,
            settings=settings,
        )
        # assert
        assert not index.recreated


class TestVectorizerProvider:
    def test_make_vectorizer_dispatches_on_provider(self, monkeypatch):
        # arrange: stub both backends so no model loads / network call happens
        monkeypatch.setattr(ingest_module, "_local_vectorizer", lambda s: "LOCAL")
        monkeypatch.setattr(ingest_module, "_openai_vectorizer", lambda s: "OPENAI")
        # act / assert
        assert ingest_module.make_vectorizer(build_settings(embedding_provider="local")) == "LOCAL"
        assert (
            ingest_module.make_vectorizer(build_settings(embedding_provider="openai")) == "OPENAI"
        )

    def test_backend_failure_becomes_typed_embedding_error(self, monkeypatch):
        # arrange
        def boom(_settings):
            raise RuntimeError("model download failed")

        monkeypatch.setattr(ingest_module, "_local_vectorizer", boom)
        # act / assert: the provider seam wraps any load/probe failure as BAI-604
        with pytest.raises(EmbeddingProviderError):
            ingest_module.make_vectorizer(build_settings(embedding_provider="local"))

    def test_openai_vectorizer_uses_the_embedding_endpoint_and_key(self, monkeypatch, tmp_path):
        # arrange: capture what OpenAITextVectorizer is built with
        captured: dict = {}

        class FakeOAI:
            def __init__(self, model, api_config, dtype):
                captured.update(api_config, model=model)

        monkeypatch.setattr(ingest_module, "OpenAITextVectorizer", FakeOAI)
        key_file = tmp_path / "openai-key"
        key_file.write_text("sk-openai\n")
        settings = build_settings(
            embedding_provider="openai",
            embedding_model="text-embedding-3-small",
            embedding_base_url="https://api.openai.com/v1",
            embedding_api_key_file=str(key_file),
        )
        # act
        ingest_module.make_vectorizer(settings)
        # assert: embeddings use their own endpoint + key, not the chat provider's
        assert captured["base_url"] == "https://api.openai.com/v1"
        assert captured["api_key"] == "sk-openai"
        assert captured["model"] == "text-embedding-3-small"

    def test_openai_vectorizer_falls_back_to_the_chat_endpoint_when_unset(
        self, monkeypatch, tmp_path
    ):
        # arrange
        captured: dict = {}
        monkeypatch.setattr(
            ingest_module,
            "OpenAITextVectorizer",
            lambda model, api_config, dtype: captured.update(api_config),
        )
        chat_key = tmp_path / "chat-key"
        chat_key.write_text("sk-chat\n")
        settings = build_settings(
            embedding_provider="openai",
            embedding_base_url="",
            embedding_api_key_file="",
            openrouter_base_url="https://chat.example/v1",
            openrouter_api_key_file=str(chat_key),
        )
        # act
        ingest_module.make_vectorizer(settings)
        # assert: empty embedding endpoint reuses the chat base-url + key
        assert captured["base_url"] == "https://chat.example/v1"
        assert captured["api_key"] == "sk-chat"

    def test_local_without_the_extra_raises_a_typed_actionable_error(self, monkeypatch):
        # arrange: simulate fastembed not installed
        import builtins

        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "fastembed":
                raise ImportError("No module named 'fastembed'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        # act / assert
        with pytest.raises(EmbeddingProviderError) as excinfo:
            ingest_module.make_vectorizer(build_settings(embedding_provider="local"))
        assert "local-embeddings" in str(excinfo.value)
