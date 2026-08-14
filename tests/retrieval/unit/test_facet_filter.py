"""_facet_filter: single vs multi-domain (routed) facet expressions."""

from __future__ import annotations

from app.retrieval.search import _facet_filter


class TestFacetFilter:
    def test_single_domain_stays_exact_tag(self):
        # arrange / act
        expression = _facet_filter("testing", None)
        # assert
        assert "@domain:{testing}" in str(expression)

    def test_domain_sequence_ors_the_values(self):
        expression = _facet_filter(["code-graph", "structure"], None)
        # redisvl escapes tag metacharacters, hence the backslashed hyphen
        assert "@domain:{code\\-graph|structure}" in str(expression)

    def test_domain_and_artifact_type_combine(self):
        expression = _facet_filter(["code-graph"], "skill")
        text = str(expression)
        assert "@domain:{code\\-graph}" in text
        assert "@artifact_type:{skill}" in text

    def test_no_facets_returns_none(self):
        assert _facet_filter(None, None) is None
