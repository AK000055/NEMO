"""
tests/test_cognitive_clarification.py
========================================
Tests for ClarificationEngine — deterministic ambiguity detection.
"""
import pytest
from core.cognitive.clarification import ClarificationEngine, ClarificationResult


@pytest.fixture
def engine():
    return ClarificationEngine(threshold=0.35)


class TestNoClarification:
    def test_clear_command_no_clarification(self, engine):
        cr = engine.check(text="open chrome", confidence=0.95, intent="browser.open")
        assert cr.needs_clarification is False
        assert cr.ambiguity_type == "none"

    def test_clear_question_no_clarification(self, engine):
        cr = engine.check(text="explain recursion", confidence=0.85, intent="knowledge.question")
        assert cr.needs_clarification is False

    def test_high_confidence_no_clarification(self, engine):
        cr = engine.check(text="write a Python function", confidence=0.80, intent="coding")
        assert cr.needs_clarification is False


class TestPronounOnly:
    def test_pronoun_it_needs_clarification(self, engine):
        cr = engine.check(text="it", confidence=0.30, intent="unknown")
        assert cr.needs_clarification is True
        assert cr.ambiguity_type == "pronoun"

    def test_pronoun_that_needs_clarification(self, engine):
        cr = engine.check(text="that", confidence=0.40, intent="unknown")
        assert cr.needs_clarification is True

    def test_multi_pronoun_needs_clarification(self, engine):
        cr = engine.check(text="it that", confidence=0.25, intent="unknown")
        assert cr.needs_clarification is True
        assert cr.ambiguity_type == "pronoun"

    def test_pronoun_question_is_string(self, engine):
        cr = engine.check(text="it", confidence=0.20, intent="unknown")
        assert isinstance(cr.question, str) and len(cr.question) > 5

    def test_pronoun_has_candidates(self, engine):
        cr = engine.check(text="it", confidence=0.20, intent="unknown")
        assert isinstance(cr.candidate_interpretations, list)


class TestDestructiveNoTarget:
    def test_delete_it_needs_clarification(self, engine):
        cr = engine.check(text="delete it", confidence=0.60, intent="filesystem.delete")
        assert cr.needs_clarification is True
        assert cr.ambiguity_type == "destructive_no_target"

    def test_send_that_needs_clarification(self, engine):
        cr = engine.check(text="send that", confidence=0.60, intent="communication")
        assert cr.needs_clarification is True

    def test_remove_them_needs_clarification(self, engine):
        cr = engine.check(text="remove them", confidence=0.65, intent="filesystem")
        assert cr.needs_clarification is True

    def test_delete_with_explicit_target_no_clarification(self, engine):
        # "delete" followed by a non-pronoun — should not trigger
        cr = engine.check(text="delete chrome", confidence=0.80, intent="filesystem.delete")
        assert cr.needs_clarification is False


class TestLowConfidence:
    def test_below_threshold_needs_clarification(self, engine):
        cr = engine.check(text="do the thing", confidence=0.20, intent="unknown")
        assert cr.needs_clarification is True
        assert cr.ambiguity_type == "low_confidence"

    def test_above_threshold_no_clarification(self, engine):
        cr = engine.check(text="do the thing", confidence=0.80, intent="general.chat")
        assert cr.needs_clarification is False

    def test_threshold_override(self, engine):
        # With a very high threshold (0.99), even high-confidence queries are flagged
        cr = engine.check(text="open chrome", confidence=0.80, intent="browser.open", threshold=0.99)
        assert cr.needs_clarification is True

    def test_threshold_zero_never_flagged(self, engine):
        # threshold=0 means nothing is flagged for low confidence
        cr = engine.check(text="it", confidence=0.01, intent="unknown", threshold=0.0)
        # pronoun check still fires (independent of threshold)
        assert cr.ambiguity_type in ("pronoun", "too_short", "low_confidence")


class TestClarificationResult:
    def test_result_dataclass_fields(self, engine):
        cr = engine.check(text="it", confidence=0.20, intent="unknown")
        assert hasattr(cr, "needs_clarification")
        assert hasattr(cr, "question")
        assert hasattr(cr, "candidate_interpretations")
        assert hasattr(cr, "ambiguity_type")

    def test_no_clarification_result_has_empty_question(self, engine):
        cr = engine.check(text="open chrome", confidence=0.95, intent="browser.open")
        assert cr.question == ""
        assert cr.candidate_interpretations == []
