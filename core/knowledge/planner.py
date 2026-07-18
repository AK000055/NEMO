"""
core/knowledge/planner.py
==========================
KnowledgePlanner — deterministic sub-goal decomposition.

This is NOT an LLM. This is NOT a search planner.
It is a rule-based decomposer that prepares structured sub-questions
for the knowledge acquisition pipeline.

Renamed from QuestionDecomposer (Phase 10 plan) to KnowledgePlanner
because future phases will add source prioritization, stopping criteria,
incremental acquisition planning, and validation depth — making the name
more accurate.

Design rules
------------
* Completely deterministic (same input → same output, always).
* No LLM, no network, no I/O.
* Maximum 5 sub-questions per decomposition.
* Falls back to the original goal verbatim when no pattern matches.
"""
from __future__ import annotations

import re
from typing import List

from core.knowledge.defaults import DECOMPOSITION_PATTERNS

__all__ = ["KnowledgePlanner"]

_MAX_SUB_QUESTIONS = 5


class KnowledgePlanner:
    """
    Deterministic sub-goal decomposition for knowledge acquisition.

    Converts a free-text goal into an ordered list of structured
    sub-questions that adapters and the synthesis pipeline can use.

    Prepares for future phases that will add:
    - Source ordering by sub-question type
    - Stopping criteria (when enough evidence is gathered)
    - Incremental acquisition depth
    - Validation question generation

    Usage
    -----
    >>> planner = KnowledgePlanner()
    >>> questions = planner.decompose("Compare NVIDIA and Gemini APIs")
    >>> len(questions)   # → 4
    4
    """

    def decompose(self, goal: str) -> List[str]:
        """
        Decompose a goal into ordered sub-questions.

        Parameters
        ----------
        goal : str
            Original user request text.

        Returns
        -------
        List[str]
            Ordered sub-questions, maximum 5.
            Returns [goal] (single item) when no pattern matches.
        """
        if not goal or not goal.strip():
            return ["What is being requested?"]

        text = goal.strip().lower()

        # Scan patterns in priority order
        for triggers, templates in DECOMPOSITION_PATTERNS:
            if any(t in text for t in triggers):
                questions = list(templates)[:_MAX_SUB_QUESTIONS]
                return questions

        # Default: return goal verbatim as the single primary question
        return [goal.strip()]

    def decompose_with_context(
        self,
        goal:          str,
        intent:        str = "",
        confidence:    float = 0.0,
    ) -> List[str]:
        """
        Decompose with intent context for richer sub-question generation.

        Intent-aware overrides:
        - research / knowledge.question → force analytical decomposition
        - planning / automation         → force step-by-step decomposition
        - memory / context              → single retrieval question

        Falls back to decompose() when no intent override applies.
        """
        intent_lower = intent.lower()

        # Memory/context → single focused retrieval
        if any(k in intent_lower for k in ("memory", "context", "recall", "remember")):
            return [goal.strip()]

        # Planning/automation → always use build/implement pattern
        if any(k in intent_lower for k in ("plan", "automation", "workflow", "goal")):
            return [
                "What are the requirements and constraints?",
                "What is the recommended approach or architecture?",
                "What are the implementation steps?",
                "How should the result be tested or validated?",
            ]

        # Research/knowledge → prefer analytical questions
        if any(k in intent_lower for k in ("research", "knowledge", "question")):
            return self._analytical_decompose(goal)

        return self.decompose(goal)

    def _analytical_decompose(self, goal: str) -> List[str]:
        """Generate analytical sub-questions for research-style goals."""
        text = goal.strip()
        return [
            f"What is the core concept or topic in: {text[:60]}?",
            "What are the key dimensions or aspects to consider?",
            "What evidence or data supports the main claims?",
            "What are the limitations or open questions?",
        ]

    def estimate_complexity(self, goal: str) -> int:
        """
        Estimate decomposition depth (1–5) for advisory use by KnowledgeEngine.

        Not used for routing — purely advisory for KnowledgeQuality calculation.
        """
        questions = self.decompose(goal)
        return min(len(questions), 5)
