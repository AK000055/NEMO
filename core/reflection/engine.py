"""
core/reflection/engine.py
==========================
ReflectionEngine — orchestrates the full 7-step reflection pipeline.

Pipeline:
  1. Input validation
  2. Confidence evaluation  (ConfidenceEvaluator)
  3. Completeness check     (CompletenessChecker)
  4. Consistency check      (ConsistencyChecker)
  5. Citation validation    (CitationValidator)
  6. Response validation    (ResponseValidator)
  7. Quality scoring        (QualityScorer)
  → Rule evaluation         (RuleEngine)
  → ReflectionReport        (immutable)

Design rules
------------
* Never generates answers.
* Never modifies the draft response.
* Never calls an LLM.
* Never raises — all errors produce a FAIL report.
* Thread-safe metrics recording.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.reflection.defaults  import (
    DEFAULT_CONFIG, RecommendedAction, REFLECTION_VERSION,
)
from core.reflection.report     import ReflectionReport
from core.reflection.rules      import RuleEngine
from core.reflection.quality    import QualityScorer
from core.reflection.completeness import CompletenessChecker
from core.reflection.consistency  import ConsistencyChecker
from core.reflection.citations    import CitationValidator
from core.reflection.confidence   import ConfidenceEvaluator
from core.reflection.validator    import ResponseValidator
from core.reflection.metrics      import ReflectionMetrics

__all__ = ["ReflectionEngine"]

_log = logging.getLogger("orbit.reflection")


class ReflectionEngine:
    """
    ORBIT Reflection Engine v1.

    ``reflect()`` is the only public entry point for running a reflection cycle.

    It evaluates the draft response and returns an immutable ReflectionReport.
    The engine itself never modifies the draft.

    Configuration
    -------------
    Loaded from config dict (mirrors config.json ``reflection`` section).
    Missing keys never break startup.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = dict(DEFAULT_CONFIG)
        if config:
            cfg.update(config)
        self._cfg      = cfg
        self._enabled  = bool(cfg.get("enabled", True))

        # Sub-components — each is independently instantiated with config
        self._completeness = CompletenessChecker(cfg)
        self._consistency  = ConsistencyChecker(cfg)
        self._citations    = CitationValidator(cfg)
        self._confidence   = ConfidenceEvaluator(cfg)
        self._validator    = ResponseValidator(cfg)
        self._quality      = QualityScorer(cfg)
        self._rules        = RuleEngine(cfg)
        self._metrics      = ReflectionMetrics()

        _log.debug("[REFLECTION] ReflectionEngine v%s initialised  enabled=%s",
                   REFLECTION_VERSION, self._enabled)

    # ── Public API ────────────────────────────────────────────────────────────

    def reflect(
        self,
        goal:     str,
        response: str,
        package:  Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ReflectionReport:
        """
        Run a full reflection cycle.

        Parameters
        ----------
        goal     : The original user goal / query string.
        response : The draft response text to evaluate.
        package  : Optional KnowledgePackage from the Knowledge Engine.
        metadata : Optional caller-supplied context (not evaluated).

        Returns
        -------
        ReflectionReport — always.  Never raises.  FAIL report on error.
        """
        t0 = time.perf_counter()
        try:
            report = self._reflect_internal(goal, response, package, metadata or {})
        except Exception as exc:
            elapsed = (time.perf_counter() - t0) * 1000
            _log.error("[REFLECTION] Unhandled error: %s", exc)
            report  = ReflectionReport.failure(str(exc), elapsed)

        self._metrics.record(report)

        _log.debug(
            "[REFLECTION] report=%s  action=%s  quality=%.3f  "
            "confidence=%.3f  time=%.1fms",
            report.report_id,
            report.recommended_action.value,
            report.quality_score,
            report.confidence_score,
            report.reflection_time_ms,
        )
        return report

    def is_enabled(self) -> bool:
        return self._enabled

    @property
    def metrics(self) -> ReflectionMetrics:
        return self._metrics

    def explain(
        self,
        goal:     str,
        response: str,
        package:  Optional[Any] = None,
    ) -> str:
        """
        Return a human-readable explanation of a reflection cycle.

        Used by the ``reflection_explain`` CLI command.
        """
        report = self.reflect(goal, response, package)
        lines  = [
            f"Report ID     : {report.report_id}",
            f"Action        : {report.recommended_action.value.upper()}",
            f"Quality       : {report.quality_score:.3f}  ({report.quality_label})",
            f"Confidence    : {report.confidence_score:.3f}",
            f"Goal satisfied: {report.goal_satisfied}",
            f"Completeness  : {report.completeness_score:.3f}",
            f"Consistency   : {report.consistency_score:.3f}",
            f"Citation      : {report.citation_score:.3f}",
            f"Clarity       : {report.clarity_score:.3f}",
            f"Conflicts     : {report.conflicts_found}",
            f"Miss. citations: {report.missing_citations}",
            f"Time          : {report.reflection_time_ms:.2f}ms",
        ]
        if report.dimension_scores:
            lines.append("\nDimension Scores:")
            for k, v in sorted(report.dimension_scores.items()):
                lines.append(f"  {k:<25} {v:.4f}")
        if report.missing_information:
            lines.append("\nMissing Information:")
            for m in report.missing_information:
                lines.append(f"  - {m}")
        if report.rule_violations:
            lines.append("\nRule Violations:")
            for v in report.rule_violations:
                if v:
                    lines.append(f"  ! {v}")
        return "\n".join(lines)

    def validate(
        self,
        goal:     str,
        response: str,
        package:  Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Quick validation — returns a compact pass/fail dict.

        Used by the ``reflection_validate`` CLI command.
        """
        report = self.reflect(goal, response, package)
        return {
            "passed":             report.passed,
            "action":             report.recommended_action.value,
            "quality_score":      round(report.quality_score, 4),
            "goal_satisfied":     report.goal_satisfied,
            "conflicts_found":    report.conflicts_found,
            "missing_citations":  report.missing_citations,
            "reflection_time_ms": round(report.reflection_time_ms, 3),
        }

    def status(self) -> Dict[str, Any]:
        """Return engine configuration and status for CLI display."""
        return {
            "enabled":            self._enabled,
            "version":            REFLECTION_VERSION,
            "minimum_quality":    self._cfg.get("minimum_quality"),
            "minimum_confidence": self._cfg.get("minimum_confidence"),
            "require_citations":  self._cfg.get("require_citations"),
            "strict_mode":        self._cfg.get("strict_mode"),
            "rules":              self._rules.list_rules(),
        }

    # ── Internal pipeline ─────────────────────────────────────────────────────

    def _reflect_internal(
        self,
        goal:     str,
        response: str,
        package:  Optional[Any],
        metadata: Dict[str, Any],
    ) -> ReflectionReport:
        """Run all 7 evaluation stages and assemble ReflectionReport."""
        t0 = time.perf_counter()

        # ── Stage 1: Confidence ────────────────────────────────────────────────
        confidence_score = self._confidence.evaluate(package)

        # ── Stage 2: Completeness ──────────────────────────────────────────────
        completeness_score, goal_satisfied, missing_info = self._completeness.score(
            goal, response, package
        )

        # ── Stage 3: Consistency ───────────────────────────────────────────────
        consistency_score, conflicts_found, con_violations = self._consistency.score(
            response, package
        )

        # ── Stage 4: Citations ─────────────────────────────────────────────────
        citation_score, missing_citations = self._citations.score(response, package)

        # ── Stage 5: Response validation (clarity) ─────────────────────────────
        clarity_score, val_violations = self._validator.validate(response)

        # ── Stage 6: Overall quality ───────────────────────────────────────────
        dimension_scores = {
            "goal_satisfaction": completeness_score,
            "completeness":      completeness_score,
            "consistency":       consistency_score,
            "citation":          citation_score,
            "clarity":           clarity_score,
        }
        quality_score = self._quality.compute(dimension_scores)

        # ── Stage 7: Rule evaluation ───────────────────────────────────────────
        rule_ctx = {
            "quality_score":      quality_score,
            "confidence_score":   confidence_score,
            "goal_satisfied":     goal_satisfied,
            "completeness_score": completeness_score,
            "consistency_score":  consistency_score,
            "conflicts_found":    conflicts_found,
            "missing_citations":  missing_citations,
            "response":           response,
        }
        recommended_action, rule_violations = self._rules.evaluate(rule_ctx)

        # ── Merge violations ───────────────────────────────────────────────────
        all_violations: List[str] = []
        for v in con_violations + val_violations + rule_violations:
            if v and v not in all_violations:
                all_violations.append(v)

        elapsed_ms = (time.perf_counter() - t0) * 1000

        return ReflectionReport(
            report_id           = ReflectionReport.make_id(),
            quality_score       = quality_score,
            confidence_score    = confidence_score,
            goal_satisfied      = goal_satisfied,
            completeness_score  = completeness_score,
            consistency_score   = consistency_score,
            citation_score      = citation_score,
            clarity_score       = clarity_score,
            conflicts_found     = conflicts_found,
            missing_information = tuple(missing_info),
            missing_citations   = missing_citations,
            recommended_action  = recommended_action,
            reflection_time_ms  = elapsed_ms,
            dimension_scores    = dimension_scores,
            rule_violations     = tuple(all_violations),
            metadata            = {
                "goal_len":     len(goal),
                "response_len": len(response),
                "has_package":  package is not None,
                **metadata,
            },
        )
