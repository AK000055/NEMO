"""
tests/test_knowledge_synthesis.py
===================================
Tests for KnowledgeSynthesizer — graph, provenance, coverage_ratio, confidence_history.
"""
import time
import pytest
from core.knowledge.defaults  import KnowledgeSource
from core.knowledge.package   import (
    EvidenceItem, KnowledgeState,
    ConfidenceSnapshot, KnowledgePackage
)
from core.knowledge.synthesis import KnowledgeSynthesizer

_S = KnowledgeSynthesizer()


def _analyzed(content="test fact about Python programming", source=KnowledgeSource.MEMORY,
              confidence=0.75, recency=0.6):
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = source,
        title           = "Test Title",
        content         = content,
        citation        = "ref1",
        timestamp       = time.time(),
        confidence      = confidence,
        authority_score = 0.7,
        recency_score   = recency,
        state           = KnowledgeState.CONFLICT_ANALYZED,
        metadata        = {},
    )


def _snaps():
    return [
        ConfidenceSnapshot("acquisition", 0.7, "acquired"),
        ConfidenceSnapshot("evaluation",  0.72, "evaluated"),
        ConfidenceSnapshot("conflict",    0.68, "conflict penalty"),
    ]


class TestKnowledgeSynthesizerBasic:
    def test_returns_knowledge_package(self):
        items = [_analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        assert isinstance(pkg, KnowledgePackage)

    def test_package_has_synthesis_snapshot(self):
        items = [_analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        stages = [s.stage for s in pkg.confidence_history]
        assert "synthesis" in stages

    def test_confidence_history_all_stages(self):
        items = [_analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        stages = [s.stage for s in pkg.confidence_history]
        assert "acquisition" in stages
        assert "evaluation" in stages
        assert "conflict"    in stages
        assert "synthesis"   in stages

    def test_reflection_notes_empty_tuple(self):
        items = [_analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        assert pkg.reflection_notes == ()

    def test_empty_items_returns_valid_package(self):
        pkg = _S.synthesize([], [], _snaps(), goal="empty")
        assert isinstance(pkg, KnowledgePackage)
        assert pkg.claims == ()


class TestKnowledgeSynthesizerClaims:
    def test_claims_extracted(self):
        items = [_analyzed("Python is a popular language. It is used widely.")]
        pkg = _S.synthesize(items, [], _snaps(), goal="python")
        assert len(pkg.claims) >= 1

    def test_claims_have_provenance(self):
        items = [_analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        for claim in pkg.claims:
            assert claim.provenance is not None

    def test_claims_confidence_in_range(self):
        items = [_analyzed(confidence=c) for c in (0.5, 0.7, 0.9)]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        for claim in pkg.claims:
            assert 0.0 <= claim.confidence <= 1.0

    def test_max_claims_respected(self):
        synth = KnowledgeSynthesizer(max_claims=2)
        # Create 5 items from different sources (need 5 different source types)
        # Since we only have 2 source types, max claims will be 2
        items = [_analyzed(source=KnowledgeSource.MEMORY)] * 3
        pkg = synth.synthesize(items, [], _snaps(), goal="test")
        assert len(pkg.claims) <= 2


class TestKnowledgeSynthesizerQuality:
    def test_quality_coverage_ratio_computed(self):
        items = [
            _analyzed(source=KnowledgeSource.MEMORY),
            _analyzed(source=KnowledgeSource.CONTEXT),
        ]
        pkg = _S.synthesize(
            items, [], _snaps(), goal="test",
            required_sources=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT),
        )
        assert pkg.knowledge_quality.coverage_ratio == 1.0

    def test_coverage_ratio_partial(self):
        items = [_analyzed(source=KnowledgeSource.MEMORY)]  # only 1 of 2 required
        pkg = _S.synthesize(
            items, [], _snaps(), goal="test",
            required_sources=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT),
        )
        assert 0.0 < pkg.knowledge_quality.coverage_ratio < 1.0

    def test_quality_score_in_range(self):
        items = [_analyzed(), _analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        assert 0.0 <= pkg.knowledge_quality.score <= 1.0


class TestKnowledgeSynthesizerGraph:
    def test_graph_snapshot_has_version(self):
        items = [_analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        assert pkg.graph_snapshot.get("graph_version") == "1.0"

    def test_graph_has_nodes(self):
        items = [_analyzed(), _analyzed()]
        pkg = _S.synthesize(items, [], _snaps(), goal="test")
        assert pkg.graph_snapshot.get("node_count", 0) > 0

    def test_graph_disabled_returns_empty_snapshot(self):
        synth = KnowledgeSynthesizer(graph_enabled=False)
        items = [_analyzed()]
        pkg = synth.synthesize(items, [], _snaps(), goal="test")
        assert pkg.graph_snapshot == {}


class TestKnowledgeSynthesizerDuplicateRemoval:
    def test_duplicates_removed_before_synthesis(self):
        content = "identical fact content"
        items = [_analyzed(content=content), _analyzed(content=content)]
        dup_conflict = {
            "type":       "duplicate",
            "items":      [items[0].id, items[1].id],
            "similarity": 1.0,
            "reason":     "identical",
        }
        pkg = _S.synthesize(items, [dup_conflict], _snaps(), goal="test")
        # After deduplication, only 1 item should remain
        assert len(pkg.supporting_evidence) <= 1
