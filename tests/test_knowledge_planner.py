"""
tests/test_knowledge_planner.py
================================
Tests for KnowledgePlanner — determinism, pattern matching, max 5 sub-questions.
"""
import pytest
from core.knowledge.planner import KnowledgePlanner

_P = KnowledgePlanner()


class TestKnowledgePlannerDeterminism:
    def test_same_input_100_runs(self):
        """decompose() is deterministic across 100 invocations."""
        goal = "Compare NVIDIA and Gemini APIs"
        first = _P.decompose(goal)
        for _ in range(99):
            assert _P.decompose(goal) == first

    def test_max_5_sub_questions(self):
        for goal in (
            "Compare NVIDIA and Gemini",
            "How to build a neural network",
            "Explain quantum computing",
        ):
            qs = _P.decompose(goal)
            assert len(qs) <= 5, f"Too many sub-questions for: {goal}"


class TestKnowledgePlannerPatterns:
    def test_compare_pattern(self):
        qs = _P.decompose("Compare Python and Go programming languages")
        assert len(qs) > 1
        # Should include 'difference' or 'option' or similar analytical pattern

    def test_how_to_pattern(self):
        qs = _P.decompose("How to install Docker on Ubuntu")
        # Steps-based decomposition
        assert any("step" in q.lower() or "require" in q.lower() or "prerequisite" in q.lower()
                   for q in qs)

    def test_build_pattern(self):
        qs = _P.decompose("Build a REST API with FastAPI")
        assert len(qs) > 1

    def test_explain_pattern(self):
        qs = _P.decompose("Explain machine learning")
        assert len(qs) >= 1

    def test_why_pattern(self):
        qs = _P.decompose("Why is Python slow compared to C?")
        assert len(qs) >= 1

    def test_no_pattern_fallback(self):
        goal = "xyzzy garbled input with no pattern"
        qs = _P.decompose(goal)
        # Falls back to single verbatim question
        assert len(qs) == 1
        assert qs[0] == goal

    def test_empty_goal(self):
        qs = _P.decompose("")
        assert len(qs) == 1
        assert "?" in qs[0]

    def test_analyse_pattern(self):
        qs = _P.decompose("Analyse the performance of Redis vs Memcached")
        assert len(qs) > 1


class TestKnowledgePlannerWithContext:
    def test_memory_intent_single_question(self):
        qs = _P.decompose_with_context("my settings", intent="memory")
        assert len(qs) == 1

    def test_plan_intent_stepwise(self):
        qs = _P.decompose_with_context("create a workflow", intent="planning")
        assert len(qs) > 1
        assert len(qs) <= 5

    def test_research_intent_analytical(self):
        qs = _P.decompose_with_context("quantum entanglement", intent="research")
        assert len(qs) >= 2
        assert len(qs) <= 5

    def test_no_intent_fallback_to_decompose(self):
        goal = "Compare X and Y"
        qs_ctx   = _P.decompose_with_context(goal, intent="")
        qs_plain = _P.decompose(goal)
        assert qs_ctx == qs_plain


class TestKnowledgePlannerComplexity:
    def test_complexity_between_1_and_5(self):
        for goal in ("hi", "Compare X and Y", "How to build a spaceship step by step?"):
            c = _P.estimate_complexity(goal)
            assert 1 <= c <= 5
