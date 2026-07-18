"""
tests/test_knowledge_conflict.py
=================================
Tests for ConflictDetector — all 4 types, Jaccard, state=CONFLICT_ANALYZED.
"""
import time
import pytest
from core.knowledge.conflict  import ConflictDetector, ConflictType
from core.knowledge.defaults  import KnowledgeSource
from core.knowledge.package   import EvidenceItem, KnowledgeState

_D = ConflictDetector()


def _eval(content="test content", recency=0.5, source=KnowledgeSource.MEMORY):
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = source,
        title           = "Title",
        content         = content,
        citation        = "",
        timestamp       = time.time(),
        confidence      = 0.7,
        authority_score = 0.6,
        recency_score   = recency,
        state           = KnowledgeState.EVALUATED,
        metadata        = {},
    )


class TestConflictDetectorStateTransition:
    def test_items_become_conflict_analyzed(self):
        items = [_eval(), _eval()]
        _, annotated, _ = _D.detect(items)
        for item in annotated:
            assert item.state == KnowledgeState.CONFLICT_ANALYZED

    def test_snapshot_stage_is_conflict(self):
        _, _, snap = _D.detect([_eval()])
        assert snap.stage == "conflict"

    def test_empty_input(self):
        conflicts, annotated, snap = _D.detect([])
        assert conflicts == []
        assert annotated == []
        assert snap.value == 0.0


class TestContradictionDetection:
    def test_yes_no_contradiction(self):
        a = _eval("Python yes supports async programming")
        b = _eval("Python no does not support async programming at all")
        conflicts, _, _ = _D.detect([a, b])
        types = [c["type"] for c in conflicts]
        assert ConflictType.CONTRADICTION in types

    def test_enabled_disabled_contradiction(self):
        a = _eval("The feature is enabled by default")
        b = _eval("The feature is disabled and not available")
        conflicts, _, _ = _D.detect([a, b])
        types = [c["type"] for c in conflicts]
        assert ConflictType.CONTRADICTION in types

    def test_no_contradiction_similar_content(self):
        a = _eval("Python is a popular programming language")
        b = _eval("Python is widely used for programming")
        conflicts, _, _ = _D.detect([a, b])
        types = [c["type"] for c in conflicts]
        # No contradiction — just similar content
        assert ConflictType.CONTRADICTION not in types


class TestDuplicateDetection:
    def test_identical_content_flagged_as_duplicate(self):
        content = "Python is a programming language used for data science and machine learning"
        a = _eval(content)
        b = _eval(content)
        conflicts, _, _ = _D.detect([a, b])
        types = [c["type"] for c in conflicts]
        assert ConflictType.DUPLICATE in types

    def test_completely_different_not_duplicate(self):
        a = _eval("Python programming with advanced algorithms")
        b = _eval("Financial markets economics trade balance")
        conflicts, _, _ = _D.detect([a, b])
        types = [c["type"] for c in conflicts]
        assert ConflictType.DUPLICATE not in types

    def test_duplicate_includes_similarity_score(self):
        content = "identical content for testing duplicate detection"
        a = _eval(content)
        b = _eval(content)
        conflicts, _, _ = _D.detect([a, b])
        dup_conflicts = [c for c in conflicts if c["type"] == ConflictType.DUPLICATE]
        assert dup_conflicts
        assert "similarity" in dup_conflicts[0]


class TestOutdatedDetection:
    def test_low_recency_flagged(self):
        a = _eval(recency=0.10)  # below 0.20 threshold
        conflicts, _, _ = _D.detect([a])
        types = [c["type"] for c in conflicts]
        assert ConflictType.OUTDATED in types

    def test_zero_recency_not_flagged(self):
        """Recency of 0.0 = unknown — should NOT be flagged as outdated."""
        a = _eval(recency=0.0)
        conflicts, _, _ = _D.detect([a])
        types = [c["type"] for c in conflicts]
        assert ConflictType.OUTDATED not in types

    def test_normal_recency_not_outdated(self):
        a = _eval(recency=0.75)
        conflicts, _, _ = _D.detect([a])
        types = [c["type"] for c in conflicts]
        assert ConflictType.OUTDATED not in types


class TestMissingDetection:
    def test_missing_required_source(self):
        items = [_eval(source=KnowledgeSource.MEMORY)]
        conflicts, _, _ = _D.detect(
            items,
            required_sources=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        types = [c["type"] for c in conflicts]
        assert ConflictType.MISSING in types

    def test_all_sources_present_no_missing(self):
        items = [
            _eval(source=KnowledgeSource.MEMORY),
            _eval(source=KnowledgeSource.CONTEXT),
        ]
        conflicts, _, _ = _D.detect(
            items,
            required_sources=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        types = [c["type"] for c in conflicts]
        assert ConflictType.MISSING not in types

    def test_no_required_sources_no_missing(self):
        items = [_eval()]
        conflicts, _, _ = _D.detect(items, required_sources=())
        types = [c["type"] for c in conflicts]
        assert ConflictType.MISSING not in types


class TestConflictPenalty:
    def test_conflicts_reduce_snapshot_confidence(self):
        # Many contradictions should penalize confidence
        items = [_eval(recency=0.10) for _ in range(3)]
        _, _, snap = _D.detect(items)
        base_conf = sum(i.confidence for i in items) / len(items)
        assert snap.value <= base_conf
