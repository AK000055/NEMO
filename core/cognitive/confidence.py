"""
core/cognitive/confidence.py
==============================
ConfidenceEngine — deterministic, explainable confidence scoring.

Every CognitiveDecision carries a confidence value in [0.0, 1.0].
The score is computed from weighted factors, never randomly, and every
factor is recorded in a ConfidenceResult so callers can explain why
confidence is high or low.

No LLM, no network, no side effects.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from core.cognitive.defaults import (
    AMBIGUITY_TOKENS,
    DEFAULT_CONFIDENCE_WEIGHTS,
    HIGH_INTENT_CONFIDENCE,
    LOW_INTENT_CONFIDENCE,
    MIN_MEANINGFUL_TOKENS,
)
from core.cognitive.strategy import ExecutionMode, StrategyType
from core.cognitive.thinking_profiles import ThinkingProfile

__all__ = ["ConfidenceEngine", "ConfidenceResult"]


@dataclass
class ConfidenceResult:
    """
    Output of :meth:`ConfidenceEngine.compute`.

    Attributes
    ----------
    score : float
        Final confidence value in [0.0, 1.0].
    reason : str
        Human-readable summary of the dominant factors.
    factors : list[tuple[str, float]]
        Each (factor_name, signed_delta) pair that contributed.
        Positive = boosted confidence, negative = reduced.
    """
    score:   float
    reason:  str
    factors: List[Tuple[str, float]] = field(default_factory=list)


class ConfidenceEngine:
    """
    Computes a deterministic, explainable confidence score.

    The score starts at 0.50 and is adjusted by weighted factors:

    1. ``intent_confidence``  — primary signal from IntentRouter (weight 0.50).
    2. ``text_length``        — very short text implies ambiguity (weight 0.15).
    3. ``ambiguity``          — pronoun-heavy input penalises score (weight 0.20).
    4. ``profile_match``      — bonus when profile strongly matches intent (weight 0.15).

    All weights are configurable via :meth:`compute`.

    Parameters
    ----------
    weights : dict, optional
        Override default weight map (``DEFAULT_CONFIDENCE_WEIGHTS``).
    """

    def __init__(self, weights: Dict[str, float] | None = None) -> None:
        self._weights: Dict[str, float] = {
            **DEFAULT_CONFIDENCE_WEIGHTS,
            **(weights or {}),
        }

    # ── Public API ────────────────────────────────────────────────────────────

    def compute(
        self,
        text:             str,
        intent:           str,
        intent_confidence: float,
        profile:          ThinkingProfile,
        strategy_type:    StrategyType,
        execution_mode:   ExecutionMode,
        weights:          Dict[str, float] | None = None,
    ) -> ConfidenceResult:
        """
        Compute a confidence score for a single CognitiveDecision.

        Parameters
        ----------
        text : str
            The raw user input.
        intent : str
            Classified intent from IntentRouter.
        intent_confidence : float
            Confidence produced by IntentRouter [0.0, 1.0].
        profile : ThinkingProfile
            Thinking profile selected by StrategyAnalyzer.
        strategy_type : StrategyType
            Strategy type selected by StrategyAnalyzer.
        execution_mode : ExecutionMode
            Execution mode selected by StrategyAnalyzer.
        weights : dict, optional
            Per-call weight override.

        Returns
        -------
        ConfidenceResult
        """
        w = {**self._weights, **(weights or {})}
        base  = 0.50
        factors: List[Tuple[str, float]] = [("base", base)]
        score = base

        # ── Factor 1: intent confidence (dominant) ────────────────────────
        ic = max(0.0, min(1.0, intent_confidence))
        ic_delta = (ic - 0.5) * w.get("intent_confidence", 0.50)
        score += ic_delta
        factors.append(("intent_confidence", round(ic_delta, 4)))

        # ── Factor 2: text length ─────────────────────────────────────────
        tokens = [t for t in text.lower().split() if t.isalpha()]
        n_tokens = len(tokens)
        if n_tokens < MIN_MEANINGFUL_TOKENS:
            penalty = -w.get("text_length", 0.15)
            score  += penalty
            factors.append(("text_too_short", round(penalty, 4)))
        elif n_tokens <= 3:
            penalty = -w.get("text_length", 0.15) * 0.5
            score  += penalty
            factors.append(("text_short", round(penalty, 4)))

        # ── Factor 3: pronoun / ambiguity ─────────────────────────────────
        meaningful = [t for t in tokens if t not in AMBIGUITY_TOKENS]
        ambig_ratio = 1.0 - (len(meaningful) / max(n_tokens, 1))
        if ambig_ratio > 0.6:
            penalty = -w.get("ambiguity", 0.20)
            score  += penalty
            factors.append(("pronoun_heavy", round(penalty, 4)))
        elif ambig_ratio > 0.3:
            penalty = -w.get("ambiguity", 0.20) * 0.5
            score  += penalty
            factors.append(("some_pronouns", round(penalty, 4)))

        # ── Factor 4: profile–intent match bonus ──────────────────────────
        bonus = self._profile_match_bonus(intent, profile, strategy_type)
        w_bonus = bonus * w.get("profile_match", 0.15)
        score  += w_bonus
        if w_bonus != 0.0:
            factors.append(("profile_match", round(w_bonus, 4)))

        # ── Factor 5: HYBRID penalty (multiple modes → lower certainty) ───
        if execution_mode == ExecutionMode.HYBRID:
            penalty = -0.05
            score  += penalty
            factors.append(("hybrid_mode", round(penalty, 4)))

        # ── Clamp ────────────────────────────────────────────────────────
        score = max(0.0, min(1.0, score))

        reason = self._build_reason(score, factors, intent_confidence)
        return ConfidenceResult(score=round(score, 4), reason=reason, factors=factors)

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _profile_match_bonus(
        intent: str,
        profile: ThinkingProfile,
        strategy_type: StrategyType,
    ) -> float:
        """Return +1.0 for a strong match, 0.0 neutral, -0.5 mismatch."""
        # coding intent → coding profile is a strong match
        if "coding" in intent and profile == ThinkingProfile.CODING:
            return 1.0
        # vision → vision type match
        if "vision" in intent and strategy_type == StrategyType.VISION:
            return 1.0
        # system actions are very predictable
        if strategy_type == StrategyType.SYSTEM and profile == ThinkingProfile.FAST:
            return 1.0
        # memory lookups are predictable
        if strategy_type == StrategyType.MEMORY and profile == ThinkingProfile.BALANCED:
            return 0.5
        # knowledge question → analytical is a good match
        if intent == "knowledge.question" and profile == ThinkingProfile.ANALYTICAL:
            return 0.8
        # ambiguous intent reduces match bonus
        if intent in ("unknown", "ambiguous"):
            return -0.5
        return 0.0

    @staticmethod
    def _build_reason(
        score: float,
        factors: List[Tuple[str, float]],
        intent_confidence: float,
    ) -> str:
        """Build a short human-readable reason string."""
        if score >= 0.85:
            return (
                f"High confidence ({score:.0%}): intent is clearly classified "
                f"(intent_conf={intent_confidence:.2f}) with a strong profile match."
            )
        if score >= 0.65:
            return (
                f"Good confidence ({score:.0%}): intent classified "
                f"(conf={intent_confidence:.2f}); minor uncertainty factors present."
            )
        if score >= 0.45:
            negatives = [n for n, d in factors if d < 0]
            return (
                f"Moderate confidence ({score:.0%}): "
                + (f"penalties from {', '.join(negatives)}." if negatives else "mixed signals.")
            )
        return (
            f"Low confidence ({score:.0%}): request is ambiguous or very short; "
            "consider requesting clarification."
        )
