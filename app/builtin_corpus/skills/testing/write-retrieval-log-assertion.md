---
id: write-retrieval-log-assertion
title: Assert on enriched retrieval audit records
category: testing
when_to_use: |
  When testing what BetterAI logs about retrieval — the `retrieve`,
  `prompt_serve`, and `plan_serve` audit events and their per-match score
  components + inputs block. Trigger signals: you changed a retrieval audit
  site; you added a field to the match-log shape; you need a regression test
  proving the score legs (text/vector) survive into the JSONL.
steps_count: 5
applies_when:
  paths:
    - tests/retrieval/**
    - app/retrieval/match_log.py
    - app/hooks/routes.py
    - app/mcp/query_skills/handler.py
  intents:
    - test retrieval logging
    - assert audit record
    - match logging
    - retrieval inputs
related_skills:
  - write-vitest-fixture
created: 2026-07-28
---

## When to use this skill

Use this when asserting on the audit JSONL that RAG match logging writes.
Three sites emit enriched records — the `retrieve` MCP handler
(`app/mcp/query_skills/handler.py`) and the `prompt_serve` / `plan_serve`
hooks (`app/hooks/routes.py`) — and all three share one payload shape built
by `app/retrieval/match_log.py`. Test the shape once at each site; test the
shapers (`match_records`, `retrieval_inputs`) in isolation.

Do NOT use this for testing retrieval *ranking* (that lives in
`tests/retrieval/unit/test_search.py`) or the raw redis/pg round-trip
(integration, container-backed).

## Prerequisites

- The `make_deps` / `FakePipeline` / `make_skill` / `audit_events` helpers in
  `tests/mcp/gate_helpers.py` (real audit log against `tmp_path`, fakes only
  at the pipeline seam).
- For per-match legs, seed the fake pipeline with a real
  `app.retrieval.ScoredArtifact` carrying `text_score` / `vector_similarity`
  — the gate_helpers `FakeScored` deliberately omits them, so those tests log
  `None` and cannot prove the legs survive.

## Steps

1. **Use literal `# arrange` / `# act` / `# assert` markers** in every test,
   as the rest of the suite does.
2. **Drive route sites through the real endpoints.** Build
   `TestClient(Starlette(routes=hook_routes(deps)))` and POST to
   `/hooks/user-prompt-submit` (prompt_serve) or `/hooks/post-tool-use` with a
   plan-glob path (plan_serve). Keep route tests SYNC (`def`, not `async def`)
   — the TestClient runs its own loop. Call the `retrieve` handler directly
   with `await handle(...)` since it is a coroutine, not a route.
3. **Read the JSONL, don't mock the audit log.** Use
   `audit_events(deps)`, filter by `event_type`, take the last event. The
   audit file is the observability contract; asserting on a mocked recorder
   would pass while the real write is broken.
4. **Assert back-compat keys AND the new keys together.** Every enriched
   record must still carry its original keys (`returned` / `required` /
   `served`, `provenance`, `cache_hit`, ...) so the change stays additive.
   Then assert `payload["inputs"]` (query truncated, `aspects`/`file_paths`/
   `symbols` normalized to lists, `threshold`) and `payload["matches"][i]`
   (`id`, `hybrid`, `text`, `vector`, `provenance`, `reason`, `forced`).
5. **Cover absence explicitly.** `text` / `vector` are `None` (never `0.0`)
   when a leg was not yielded — e.g. plan-cache replay caches only the fused
   score. Assert `is None` so a future default of `0.0` fails loud.

## What good looks like

```python
# arrange
scored = ScoredArtifact(
    artifact=make_skill("rename-safely"), score=0.9,
    text_score=2.5, vector_similarity=0.82, provenance="rename",
)
deps = make_deps(tmp_path, pipeline=FakePipeline(results=[scored]))
client = TestClient(Starlette(routes=hook_routes(deps)))
# act
client.post("/hooks/user-prompt-submit",
            json={"session_id": "s", "prompt": "rename a variable safely"})
# assert
event = [e for e in audit_events(deps) if e["event_type"] == "prompt_serve"][-1]
assert event["payload"]["required"] == ["rename-safely"]     # back-compat
match = event["payload"]["matches"][0]
assert (match["text"], match["vector"]) == (2.5, 0.82)        # legs survive
```

## Common failure modes

- **Seeding `FakeScored` and asserting on legs.** It has no `text_score` /
  `vector_similarity`, so `text` / `vector` log `None` — use a real
  `ScoredArtifact` when the leg values are the point.
- **`async def` route tests.** Nesting the TestClient loop inside the pytest
  event loop hangs or errors; keep route tests synchronous.
- **Asserting only the new keys.** Drop a back-compat key and the UI /
  downstream readers break silently — assert both.
- **Snapshotting the whole event.** `ts` is volatile; assert specific fields.

## Related rules

- `surgical-changes` — the enrichment is additive; don't reshape existing
  payload keys while adding `inputs` / `matches`.
