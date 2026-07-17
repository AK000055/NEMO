"""
core/cognitive/thinking_profiles.py
=====================================
ThinkingProfile — HOW ORBIT approaches a task cognitively.

Design notes
------------
ThinkingProfile describes the *cognitive style* used to approach a problem.
It is intentionally independent from StrategyType (what work occurs) and
ExecutionMode (how work is performed physically).

Separation rationale
--------------------
- FAST    → quick lookup, no deep reasoning
- BALANCED → default general-purpose
- ANALYTICAL → explanation, proof, step-by-step reasoning
- CODING  → code understanding, generation, debugging
- CREATIVE → open-ended generation, writing, design

Research, Planning, Vision and System are *strategy categories*, not thinking
styles — they live in StrategyType (see strategy.py).
"""
from __future__ import annotations

from enum import Enum


__all__ = ["ThinkingProfile"]


class ThinkingProfile(str, Enum):
    """
    Cognitive style ORBIT applies to a task.

    Used by CognitiveStrategyEngine to select analysis depth and
    model behaviour hints.  Independent from StrategyType.

    Values
    ------
    FAST
        Immediate, low-latency response.  Used for trivial commands,
        lookups, and direct OS/desktop actions that need no reasoning.
    BALANCED
        Default general-purpose reasoning.  Suitable for most everyday
        requests where depth is not the primary concern.
    ANALYTICAL
        Deep reasoning, structured explanation, and factual Q&A.
        Used when the user expects a thorough, accurate answer.
    CODING
        Code understanding, generation, debugging, and refactoring.
        Implies syntax awareness and multi-step code reasoning.
    CREATIVE
        Open-ended creative generation: writing, design, brainstorming.
        Rewards novelty and fluency over strict factual accuracy.
    """

    FAST       = "fast"
    BALANCED   = "balanced"
    ANALYTICAL = "analytical"
    CODING     = "coding"
    CREATIVE   = "creative"

    def label(self) -> str:
        """Return a human-readable display label."""
        return {
            "fast":       "Fast",
            "balanced":   "Balanced",
            "analytical": "Analytical",
            "coding":     "Coding",
            "creative":   "Creative",
        }[self.value]

    def description(self) -> str:
        """Return a one-sentence description of this profile."""
        return {
            "fast":       "Immediate, low-latency response with no deep reasoning.",
            "balanced":   "Default general-purpose reasoning for everyday requests.",
            "analytical": "Deep reasoning and structured explanation for factual Q&A.",
            "coding":     "Code-aware reasoning for generation, debugging, and review.",
            "creative":   "Open-ended generation favouring novelty and fluency.",
        }[self.value]
