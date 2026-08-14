"""query_skills intent-router wiring: routed domains facet retrieval."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.mcp.query_skills.handler import handle
from app.mcp.query_skills.schema import INPUT_MODEL

ROUTER_CONFIG = """
routers:
  - id: by-intent-keyword
    rules:
      - if_intent_contains: ["call graph", "who calls"]
        domains: [code-graph, structure]
defaults:
  domains: [maintainability, methodology]
"""


@pytest.fixture
def router_config(corpus_root):
    meta = corpus_root / "rules" / "_meta"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "domain-router.yaml").write_text(ROUTER_CONFIG, encoding="utf-8")


class TestIntentRouting:
    async def test_fired_rule_facets_retrieval_on_routed_domains(
        self, deps, meta, pipeline, router_config
    ):
        # arrange
        payload = INPUT_MODEL(context={"intent": "show the call graph of the reader"})
        # act
        await handle(payload, deps, meta)
        # assert
        assert pipeline.queries[0]["domain"] == ["code-graph", "structure"]

    async def test_no_fired_rule_leaves_domain_unset(self, deps, meta, pipeline, router_config):
        # arrange (intent matches no router keyword — defaults must NOT facet)
        payload = INPUT_MODEL(context={"intent": "rename a variable"})
        # act
        await handle(payload, deps, meta)
        # assert
        assert pipeline.queries[0]["domain"] is None

    async def test_explicit_domain_wins_over_routing(self, deps, meta, pipeline, router_config):
        # arrange
        payload = INPUT_MODEL(context={"intent": "who calls this"}, domain="testing")
        # act
        await handle(payload, deps, meta)
        # assert
        assert pipeline.queries[0]["domain"] == "testing"

    async def test_flag_off_restores_pre_wiring_behavior(
        self, deps, meta, pipeline, router_config
    ):
        # arrange
        deps = replace(deps, settings=replace(deps.settings, intent_router="off"))
        payload = INPUT_MODEL(context={"intent": "who calls this"})
        # act
        await handle(payload, deps, meta)
        # assert
        assert pipeline.queries[0]["domain"] is None

    async def test_audit_records_routed_domains_and_fired(
        self, deps, meta, router_config, read_audit
    ):
        # arrange
        payload = INPUT_MODEL(context={"intent": "who calls the writer"})
        # act
        await handle(payload, deps, meta)
        # assert
        event = read_audit()[-1]
        assert event["payload"]["routed_domains"] == ["code-graph", "structure"]
        assert event["payload"]["router_fired"] == ["by-intent-keyword"]

    async def test_missing_router_config_is_a_no_op(self, deps, meta, pipeline):
        # arrange (no domain-router.yaml under corpus_root)
        payload = INPUT_MODEL(context={"intent": "who calls this"})
        # act
        await handle(payload, deps, meta)
        # assert
        assert pipeline.queries[0]["domain"] is None
