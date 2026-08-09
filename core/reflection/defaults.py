"""
core/reflection/defaults.py
============================
Constants, enums, and default configuration for the Reflection Engine.

Design rules
------------
* No I/O, no network, no LLM calls.
* Every constant is a named symbol — no magic numbers in engine code.
* Missing config never breaks startup (all keys have defaults).
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict

__all__ = [
    "RecommendedAction",
    "REFLECTION_VERSION",
    "DEFAULT_CONFIG",
    "SCORE_WEIGHTS",
    "SCORE_THRESHOLDS",
]

# ── Version ────────────────────────────────────────────────────────────────────
REFLECTION_VERSION = "1.0"

# ── Recommended Action ─────────────────────────────────────────────────────────

class RecommendedAction(str, Enum):
    """
    Deterministic recommendation produced by ReflectionEngine.

    FINALIZE              — response quality meets all thresholds; return to user.
    REVISE                — quality below minimum; request revision from executor.
    REQUEST_CLARIFICATION — goal was ambiguous or only partially addressed.
    ESCALATE              — severe conflict or critical knowledge gap detected.
    FAIL                  — reflection itself encountered an unrecoverable error.

    Rules
    -----
    * Exactly one action per report.
    * Never "FINALIZE" if conflicts_found=True and strict_mode=True.
    * Never "FINALIZE" if quality_score < minimum_quality.
    * "FAIL" only when the engine itself errors — never hides a real failure.
    """
    FINALIZE              = "finalize"
    REVISE                = "revise"
    REQUEST_CLARIFICATION = "request_clarification"
    ESCALATE              = "escalate"
    FAIL                  = "fail"

    def label(self) -> str:
        return self.value.replace("_", " ").title()

    @property
    def is_terminal(self) -> bool:
        """True for FINALIZE and FAIL — no further pipeline steps needed."""
        return self in (RecommendedAction.FINALIZE, RecommendedAction.FAIL)

    @property
    def severity(self) -> int:
        """Higher = more severe. Used for ordering multiple issues."""
        _order = {
            RecommendedAction.FINALIZE:              0,
            RecommendedAction.REVISE:                1,
            RecommendedAction.REQUEST_CLARIFICATION: 2,
            RecommendedAction.ESCALATE:              3,
            RecommendedAction.FAIL:                  4,
        }
        return _order.get(self, 0)


# ── Score weights for overall quality ──────────────────────────────────────────
# Each dimension contributes a fraction of the overall quality_score.
# Weights must sum to 1.0.
SCORE_WEIGHTS: Dict[str, float] = {
    "goal_satisfaction": 0.30,
    "completeness":      0.25,
    "consistency":       0.20,
    "citation":          0.10,
    "clarity":           0.15,
}

# ── Thresholds for recommended action ─────────────────────────────────────────
SCORE_THRESHOLDS: Dict[str, float] = {
    # Overall quality below this → REVISE
    "minimum_quality":     0.50,
    # Confidence below this → REQUEST_CLARIFICATION
    "minimum_confidence":  0.30,
    # Goal satisfaction below this → REQUEST_CLARIFICATION
    "minimum_goal":        0.40,
    # Consistency below this (too many conflicts) → ESCALATE
    "minimum_consistency": 0.20,
}

# ── Default configuration (mirrors config.json reflection section) ─────────────
DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled":            True,
    "minimum_quality":    SCORE_THRESHOLDS["minimum_quality"],
    "minimum_confidence": SCORE_THRESHOLDS["minimum_confidence"],
    "require_citations":  False,
    "strict_mode":        False,
    # Internal tuning — not exposed in config.json
    "_max_response_len":  50_000,   # chars: truncate for scoring
    "_min_response_len":  10,       # chars: responses shorter than this score poorly
}

# ── Minimum response length for clarity scoring ────────────────────────────────
MIN_RESPONSE_LENGTH: int     = DEFAULT_CONFIG["_min_response_len"]
MAX_RESPONSE_LENGTH: int     = DEFAULT_CONFIG["_max_response_len"]

# ── Goal keyword extraction ────────────────────────────────────────────────────
# These words are stripped when extracting goal keywords for coverage scoring.
STOP_WORDS: frozenset = frozenset({
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or",
    "but", "is", "are", "was", "were", "be", "been", "being", "have",
    "has", "had", "do", "does", "did", "will", "would", "could", "should",
    "may", "might", "shall", "can", "need", "dare", "ought", "used",
    "what", "which", "who", "whom", "whose", "when", "where", "why", "how",
    "me", "my", "myself", "we", "our", "ours", "ourselves", "you", "your",
    "yours", "yourself", "he", "him", "his", "she", "her", "hers", "it",
    "its", "they", "them", "their", "theirs", "this", "that", "these",
    "those", "with", "from", "by", "about", "into", "through", "during",
    "before", "after", "above", "below", "between", "up", "down", "out",
    "off", "over", "under", "again", "then", "once", "here", "there",
    "if", "while", "as", "so", "no", "not", "only", "same", "than",
    "too", "very", "just", "because", "also", "each", "most", "other",
    "some", "such", "own", "all", "both", "few", "more", "any", "i",
    "please", "tell", "show", "give", "make", "get", "let", "help",
    "explain", "describe", "find", "search", "look", "open", "close",
    "run", "start", "stop", "create", "delete", "list", "print",
})
