"""
tests/test_knowledge_evaluation.py
=====================================
Tests for EvidenceEvaluator — 5 dimensions, ConfidenceSnapshot, state=EVALUATED.
"""
import time
import pytest
from core.knowledge.defaults  import KnowledgeSource
from core.knowledge.evaluation import EvidenceEvaluator
from core.knowledge.package   import EvidenceItem, KnowledgeState, ConfidenceSnapshot

_E = EvidenceEvaluator()


def _norm(content="test content about technology", confidence=0.7, source=KnowledgeSource.MEMORY,
          recency=0.6, authority=0.6):
    return EvidenceItem(
        id              = EvidenceItem.make_id(),
        source          = source,
        title           = "Test Title",
        content         = content,
        citation        = "",
        timestamp       = time.time(),
        confidence      = confidence,
        authority_score = authority,
        recency_score   = recency,
        state           = KnowledgeState.NORMALIZED,
        metadata        = {"normalization_version": "1.0"},
    )


class TestEvidenceEvaluatorBasic:
    def test_returns_items_and_snapshot(self):
        items = [_norm(), _norm()]
        scored, snap = _E.evaluate(items, goal="test goal")
        assert len(scored) == 2
        assert isinstance(snap, ConfidenceSnapshot)

    def test_state_becomes_evaluated(self):
        items = [_norm()]
        scored, _ = _E.evaluate(items, goal="test")
        assert scored[0].state == KnowledgeState.EVALUATED

    def test_snapshot_stage_is_evaluation(self):
        _, snap = _E.evaluate([_norm()], goal="test")
        assert snap.stage == "evaluation"

    def test_empty_input_returns_zero_snapshot(self):
        scored, snap = _E.evaluate([], goal="test")
        assert scored == []
        assert snap.value == 0.0

    def test_evaluation_version_stamped(self):
        scored, _ = _E.evaluate([_norm()], goal="test")
        assert scored[0].metadata.get("evaluation_version") == "1.0"


class TestEvidenceEvaluatorScores:
    def test_scores_in_range(self):
        items = [_norm(content="machine learning algorithms") for _ in range(3)]
        scored, _ = _E.evaluate(items, goal="machine learning")
        for item in scored:
            assert 0.0 <= item.confidence <= 1.0, f"Confidence out of range: {item.confidence}"

    def test_relevance_improves_with_matching_content(self):
        goal = "python programming language"
        relevant = _norm(content="python is a programming language for coding")
        irrelevant = _norm(content="economics and finance markets")
        scored_r, _ = _E.evaluate([relevant], goal=goal)
        scored_i, _ = _E.evaluate([irrelevant], goal=goal)
        assert scored_r[0].confidence >= scored_i[0].confidence

    def test_context_source_has_lower_authority_than_api(self):
        ctx_item = _norm(source=KnowledgeSource.CONTEXT)
        api_item = _norm(source=KnowledgeSource.API)
        scored_c, _ = _E.evaluate([ctx_item], goal="test")
        scored_a, _ = _E.evaluate([api_item], goal="test")
        # Authority scores differ by source
        assert scored_c[0].authority_score < scored_a[0].authority_score

    def test_eval_dimension_metadata_keys(self):
        scored, _ = _E.evaluate([_norm()], goal="test")
        meta = scored[0].metadata
        for key in ("eval_authority", "eval_relevance", "eval_recency",
                    "eval_agreement", "eval_completeness"):
            assert key in meta, f"Missing eval metadata: {key}"

    def test_empty_goal_uses_neutral_relevance(self):
        items = [_norm()]
        scored, snap = _E.evaluate(items, goal="")
        # Should not raise and confidence should be reasonable
        assert 0.0 <= snap.value <= 1.0


class TestEvidenceEvaluatorAgreement:
    def test_single_item_gets_neutral_agreement(self):
        """Single item cannot agree with others — should get 0.5 agreement."""
        scored, _ = _E.evaluate([_norm()], goal="test")
        # metadata should show eval_agreement = 0.5
        assert scored[0].metadata.get("eval_agreement") == 0.5

    def test_multiple_similar_items_have_higher_agreement(self):
        content = "python is a popular programming language"
        items = [_norm(content=content) for _ in range(3)]
        scored, _ = _E.evaluate(items, goal="python")
        agreements = [i.metadata.get("eval_agreement", 0) for i in scored]
        assert any(a > 0.5 for a in agreements)
