"""Shared shapers for RAG match logging (one payload shape, all sites).

`match_records` and `retrieval_inputs` give the three audit sites — the
`retrieve` MCP handler and the `prompt_serve`/`plan_serve` hooks — a single
normalized way to record HOW skills matched (per-match score components +
provenance) and WHAT inputs drove retrieval. Keeping them here (not in the
generic app/audit.py) is deliberate: the shapes are retrieval-specific and
must be unit-testable without the audit IO path.

Both helpers are total on the scored items they receive — `text`/`vector`
are read via getattr so plan-cache replay matches (PlanSkillMatch, no legs
cached) and forced rows shape identically to fresh ScoredArtifact hits.
"""

from __future__ import annotations

from typing import Any

# Audit lines are a local-only JSONL log the UI reads verbatim; cap the
# echoed query so a pasted transcript or long plan intent can't bloat a
# line. The UI truncates further for its one-line summary.
QUERY_CAP = 800


def match_records(scored: list[Any]) -> list[dict]:
    """Per-match components for the audit log: id, the hybrid score and its
    two legs, provenance (winning query), and whether the match was forced."""
    records: list[dict] = []
    for item in scored:
        reason = getattr(item, "reason", "hybrid")
        records.append(
            {
                "id": item.artifact.id,
                "hybrid": _as_float(item.score),
                "text": _as_float(getattr(item, "text_score", None)),
                "vector": _as_float(getattr(item, "vector_similarity", None)),
                "provenance": getattr(item, "provenance", None),
                "reason": reason,
                "forced": reason == "forced",
            }
        )
    return records


def retrieval_inputs(
    *,
    query: str,
    aspects: list[str] | None,
    file_paths: list[str] | None,
    symbols: list[str] | None,
    domain: str | None = None,
    artifact_type: str | None = None,
    top_k: int | None = None,
    threshold: float | None = None,
) -> dict:
    """One normalized inputs block: the (bounded) query text plus the facets
    and expansion lists that shaped the retrieval, for later observability."""
    return {
        "query": _truncate(query, QUERY_CAP),
        "aspects": list(aspects) if aspects else [],
        "file_paths": list(file_paths) if file_paths else [],
        "symbols": list(symbols) if symbols else [],
        "domain": domain,
        "artifact_type": artifact_type,
        "top_k": top_k,
        "threshold": threshold,
    }


def _as_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def _truncate(text: str, cap: int) -> str:
    text = text or ""
    return text if len(text) <= cap else text[:cap]
