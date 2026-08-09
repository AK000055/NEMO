"""
core/reflection/report.py
==========================
ReflectionReport — the immutable output of a single reflection cycle.

Design rules
------------
* Frozen dataclass.  No setters, no mutability.
* to_dict() is fully JSON-serialisable.
* No network calls, no I/O, no LLM.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from core.reflection.defaults import RecommendedAction, REFLECTION_VERSION

__all__ = ["ReflectionReport"]


@dataclass(frozen=True)
class ReflectionReport:
    """
    Immutable record produced by ``ReflectionEngine.reflect()``.

    One report is generated per reflection cycle.
    The report is consumed by the ResponseFinalizer which reads
    ``recommended_action`` and acts accordingly.

    Reflection never modifies the draft response.

    Attributes
    ----------
    report_id : str
        12-char UUID fragment. Unique per report.
    quality_score : float
        Overall quality of the draft response, in [0.0, 1.0].
        Weighted average of all scoring dimensions.
    confidence_score : float
        Deterministic confidence derived from the KnowledgePackage,
        in [0.0, 1.0].  Zero when no package is available.
    goal_satisfied : bool
        True when the draft response addresses the user goal.
    completeness_score : float
        Fraction of the goal covered by the draft, in [0.0, 1.0].
    consistency_score : float
        Measure of absence of contradictions, in [0.0, 1.0].
        1.0 = no conflicts; 0.0 = severe contradictions.
    citation_score : float
        Fraction of EvidenceItems with non-empty citations, in [0.0, 1.0].
        0.0 when no KnowledgePackage is available.
    clarity_score : float
        Heuristic clarity of the draft response, in [0.0, 1.0].
    conflicts_found : bool
        True when contradictions or unsupported claims were detected.
    missing_information : Tuple[str, ...]
        Descriptions of knowledge gaps detected during reflection.
    missing_citations : bool
        True when factual claims without citations were detected.
    recommended_action : RecommendedAction
        Deterministic recommendation for the ResponseFinalizer.
    reflection_time_ms : float
        Wall-clock time (milliseconds) to produce this report.
    dimension_scores : Dict[str, float]
        Individual scores for each quality dimension.
    rule_violations : Tuple[str, ...]
        Human-readable descriptions of rule violations found.
    metadata : Dict[str, Any]
        Pass-through context (goal, response length, etc.).
    """
    report_id:           str
    quality_score:       float
    confidence_score:    float
    goal_satisfied:      bool
    completeness_score:  float
    consistency_score:   float
    citation_score:      float
    clarity_score:       float
    conflicts_found:     bool
    missing_information: Tuple[str, ...]
    missing_citations:   bool
    recommended_action:  RecommendedAction
    reflection_time_ms:  float
    dimension_scores:    Dict[str, float]       = field(default_factory=dict)
    rule_violations:     Tuple[str, ...]        = field(default_factory=tuple)
    metadata:            Dict[str, Any]         = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "missing_information", tuple(self.missing_information))
        object.__setattr__(self, "rule_violations",     tuple(self.rule_violations))
        object.__setattr__(self, "dimension_scores",    dict(self.dimension_scores))
        object.__setattr__(self, "metadata",            dict(self.metadata))

    # ── Convenience properties ────────────────────────────────────────────────

    @property
    def passed(self) -> bool:
        """True if the recommended action is FINALIZE."""
        return self.recommended_action == RecommendedAction.FINALIZE

    @property
    def needs_revision(self) -> bool:
        return self.recommended_action == RecommendedAction.REVISE

    @property
    def needs_clarification(self) -> bool:
        return self.recommended_action == RecommendedAction.REQUEST_CLARIFICATION

    @property
    def is_escalation(self) -> bool:
        return self.recommended_action == RecommendedAction.ESCALATE

    @property
    def failed(self) -> bool:
        return self.recommended_action == RecommendedAction.FAIL

    @property
    def quality_label(self) -> str:
        """Human-readable quality tier."""
        q = self.quality_score
        if q >= 0.90: return "excellent"
        if q >= 0.75: return "good"
        if q >= 0.50: return "acceptable"
        if q >= 0.25: return "poor"
        return "very poor"

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        """Return a fully JSON-serialisable dict. No secrets."""
        return {
            "report_id":           self.report_id,
            "reflection_version":  REFLECTION_VERSION,
            "quality_score":       round(self.quality_score,      4),
            "quality_label":       self.quality_label,
            "confidence_score":    round(self.confidence_score,   4),
            "goal_satisfied":      self.goal_satisfied,
            "completeness_score":  round(self.completeness_score, 4),
            "consistency_score":   round(self.consistency_score,  4),
            "citation_score":      round(self.citation_score,     4),
            "clarity_score":       round(self.clarity_score,      4),
            "conflicts_found":     self.conflicts_found,
            "missing_information": list(self.missing_information),
            "missing_citations":   self.missing_citations,
            "recommended_action":  self.recommended_action.value,
            "reflection_time_ms":  round(self.reflection_time_ms, 3),
            "dimension_scores":    {k: round(v, 4) for k, v in self.dimension_scores.items()},
            "rule_violations":     list(self.rule_violations),
            "metadata":            self.metadata,
        }

    # ── Factory ───────────────────────────────────────────────────────────────

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]

    @classmethod
    def failure(cls, reason: str, elapsed_ms: float = 0.0) -> "ReflectionReport":
        """
        Factory for a FAIL report when the engine itself errors.

        This is the only way a FAIL report is produced — never from
        low-quality responses.
        """
        return cls(
            report_id           = cls.make_id(),
            quality_score       = 0.0,
            confidence_score    = 0.0,
            goal_satisfied      = False,
            completeness_score  = 0.0,
            consistency_score   = 0.0,
            citation_score      = 0.0,
            clarity_score       = 0.0,
            conflicts_found     = False,
            missing_information = (f"Reflection engine error: {reason}",),
            missing_citations   = False,
            recommended_action  = RecommendedAction.FAIL,
            reflection_time_ms  = elapsed_ms,
            dimension_scores    = {},
            rule_violations     = (reason,),
            metadata            = {"error": reason},
        )

    @classmethod
    def empty(cls, goal_satisfied: bool = True) -> "ReflectionReport":
        """
        Factory for a disabled-engine pass-through report.

        Used when reflection is disabled in config.
        """
        return cls(
            report_id           = cls.make_id(),
            quality_score       = 1.0,
            confidence_score    = 1.0,
            goal_satisfied      = goal_satisfied,
            completeness_score  = 1.0,
            consistency_score   = 1.0,
            citation_score      = 1.0,
            clarity_score       = 1.0,
            conflicts_found     = False,
            missing_information = (),
            missing_citations   = False,
            recommended_action  = RecommendedAction.FINALIZE,
            reflection_time_ms  = 0.0,
            dimension_scores    = {},
            rule_violations     = (),
            metadata            = {"disabled": True},
        )
