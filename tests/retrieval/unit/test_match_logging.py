"""RAG match logging: score components + inputs carried into the audit log.

Covers the two shared shapers (match_records, retrieval_inputs), the
ScoredArtifact round-trip that carries text/vector out of a hit dict, and
the three enriched audit sites (retrieve, prompt_serve, plan_serve). The
route sites are driven through the real hook endpoints so the assertion is
on the JSONL a UI reader would actually see; back-compat keys are checked
alongside the new `inputs`/`matches` so the enrichment stays additive.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from starlette.applications import Starlette
from starlette.testclient import TestClient

import app.retrieval as retrieval_module
from app.deps import CallMeta
from app.hooks.routes import hook_routes
from app.mcp.query_skills.handler import handle
from app.mcp.query_skills.schema import INPUT_MODEL
from app.retrieval import ScoredArtifact
from app.retrieval.match_log import QUERY_CAP, match_records, retrieval_inputs
from tests.mcp.gate_helpers import (
    FakePipeline,
    audit_events,
    make_deps,
    make_settings,
    make_skill,
)

SESSION = "sess-match-log"
PLAN_PATH = "/repo/feature.plan.md"
PLAN_BODY = (
    "# Feature plan\n\n"
    "## Approach\nrename a variable safely across the module\n\n"
    "## Files to touch\n- app/a.py — run\n"
)


def _scored(skill_id: str = "rename-safely", **overrides) -> ScoredArtifact:
    values = dict(
        artifact=make_skill(skill_id),
        score=0.9,
        provenance="rename a variable safely",
        text_score=2.5,
        vector_similarity=0.82,
    )
    values.update(overrides)
    return ScoredArtifact(**values)


class TestMatchRecords:
    def test_carries_score_components_and_provenance(self):
        # arrange
        scored = [_scored()]
        # act
        records = match_records(scored)
        # assert: the hybrid score AND both legs survive, plus provenance
        assert records == [
            {
                "id": "rename-safely",
                "hybrid": 0.9,
                "text": 2.5,
                "vector": 0.82,
                "provenance": "rename a variable safely",
                "reason": "hybrid",
                "forced": False,
            }
        ]

    def test_missing_legs_log_none_not_zero(self):
        # arrange: a plan-cache replay item never cached its legs
        scored = [_scored(text_score=None, vector_similarity=None)]
        # act
        record = match_records(scored)[0]
        # assert: absence stays distinct from a scored 0.0
        assert record["text"] is None
        assert record["vector"] is None

    def test_forced_reason_marks_forced(self):
        # arrange
        scored = [_scored(reason="forced")]
        # act / assert
        assert match_records(scored)[0]["forced"] is True


class TestRetrievalInputs:
    def test_truncates_query_to_bounded_cap(self):
        # arrange
        long_query = "x" * (QUERY_CAP + 500)
        # act
        out = retrieval_inputs(
            query=long_query, aspects=None, file_paths=None, symbols=None
        )
        # assert
        assert len(out["query"]) == QUERY_CAP
        assert out["query"] == long_query[:QUERY_CAP]

    def test_normalizes_lists_and_passes_facets(self):
        # arrange / act
        out = retrieval_inputs(
            query="q",
            aspects=["a"],
            file_paths=None,
            symbols=None,
            domain="testing",
            top_k=5,
            threshold=0.35,
        )
        # assert: None lists normalize to [], facets ride through
        assert out["aspects"] == ["a"]
        assert out["file_paths"] == []
        assert out["symbols"] == []
        assert out["domain"] == "testing"
        assert out["top_k"] == 5
        assert out["threshold"] == 0.35


class TestScoredArtifactRoundTrip:
    async def test_query_carries_text_and_vector_from_hit(self, monkeypatch):
        # arrange: fake the index + search so no redis is touched
        monkeypatch.setattr(retrieval_module, "make_index", lambda settings: object())
        retrieval = retrieval_module.Retrieval(_settings())
        retrieval._vectorizer = object()  # bypass the live provider probe
        artifact = make_skill("rename-safely")
        retrieval._artifacts = {artifact.id: artifact}
        hit = {
            "id": "rename-safely",
            "text_score": "3.5",  # redisvl yields strings; coercion is under test
            "vector_similarity": "0.82",
            "hybrid_score": "0.77",
            "matched_query": "error handling",
        }
        monkeypatch.setattr(retrieval_module, "search", lambda *a, **k: [hit])
        # act
        results = await retrieval.query(intent="error handling")
        # assert
        assert results[0].text_score == 3.5
        assert results[0].vector_similarity == 0.82
        assert results[0].score == 0.77
        assert results[0].provenance == "error handling"


class TestEnrichedAuditSites:
    async def test_retrieve_payload_has_inputs_and_match_components(self, tmp_path):
        # arrange
        deps = make_deps(tmp_path, pipeline=FakePipeline(results=[_scored()]))
        meta = CallMeta(
            agent_session_id=SESSION,
            parent_agent_session_id=None,
            subagent_class="main",
            tool_call_id="call-1",
        )
        payload = INPUT_MODEL(
            context={
                "intent": "rename a variable safely",
                "file_paths": ["app/a.py"],
                "symbols": ["foo"],
            },
            aspects=["do the rename"],
        )
        # act
        await handle(payload, deps, meta)
        # assert
        event = _last(deps, "retrieve")
        assert event["payload"]["returned"] == ["rename-safely"]  # back-compat key
        inputs = event["payload"]["inputs"]
        assert inputs["query"] == "rename a variable safely"
        assert inputs["aspects"] == ["do the rename"]
        assert inputs["file_paths"] == ["app/a.py"]
        assert inputs["symbols"] == ["foo"]
        assert inputs["threshold"] == 0.35
        match = event["payload"]["matches"][0]
        assert match == {
            "id": "rename-safely",
            "hybrid": 0.9,
            "text": 2.5,
            "vector": 0.82,
            "provenance": "rename a variable safely",
            "reason": "hybrid",
            "forced": False,
        }

    def test_prompt_serve_payload_has_inputs_and_matches(self, tmp_path):
        # arrange
        deps = make_deps(tmp_path, pipeline=FakePipeline(results=[_scored()]))
        client = TestClient(Starlette(routes=hook_routes(deps)))
        # act
        client.post(
            "/hooks/user-prompt-submit",
            json={"session_id": SESSION, "prompt": "rename a variable safely"},
        )
        # assert
        event = _last(deps, "prompt_serve")
        assert event["payload"]["required"] == ["rename-safely"]  # back-compat key
        assert event["payload"]["inputs"]["query"] == "rename a variable safely"
        assert event["payload"]["inputs"]["threshold"] == 0.35
        match = event["payload"]["matches"][0]
        assert match["id"] == "rename-safely"
        assert match["text"] == 2.5
        assert match["vector"] == 0.82

    def test_plan_serve_payload_has_inputs_and_matches(self, tmp_path):
        # arrange
        deps = make_deps(tmp_path, pipeline=FakePipeline(results=[_scored()]))
        client = TestClient(Starlette(routes=hook_routes(deps)))
        # act
        client.post(
            "/hooks/post-tool-use",
            json={
                "session_id": SESSION,
                "tool_name": "Write",
                "tool_input": {"file_path": PLAN_PATH, "content": PLAN_BODY},
                "tool_response": {},
            },
        )
        # assert
        event = _last(deps, "plan_serve")
        assert event["payload"]["served"] == ["rename-safely"]  # back-compat key
        assert event["payload"]["inputs"]["aspects"]  # plan sections -> aspects
        assert event["payload"]["inputs"]["threshold"] == 0.35
        match = event["payload"]["matches"][0]
        assert match["id"] == "rename-safely"
        assert match["text"] == 2.5
        assert match["vector"] == 0.82


def _settings():
    # A settings object for the round-trip; no filesystem writes happen on
    # this path, so a throwaway tmp dir for the required paths is enough.
    return make_settings(Path(tempfile.gettempdir()))


def _last(deps, event_type: str) -> dict:
    events = [e for e in audit_events(deps) if e["event_type"] == event_type]
    assert events, f"no {event_type} audit event was written"
    return events[-1]
