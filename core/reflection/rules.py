"""
core/reflection/rules.py
==========================
RuleEngine — applies deterministic quality rules and determines RecommendedAction.

Rules are evaluated in priority order.  The first rule that fires
determines the RecommendedAction.  No LLM.  No hidden reasoning.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.reflection.defaults import RecommendedAction, SCORE_THRESHOLDS

__all__ = ["RuleEngine", "Rule", "RuleResult"]


@dataclass(frozen=True)
class RuleResult:
    """Result from evaluating a single rule."""
    name:      str
    fired:     bool
    action:    Optional[RecommendedAction]
    reason:    str
    severity:  int     = 0   # 0 = informational, 1 = warning, 2 = critical


# ── Rule type ─────────────────────────────────────────────────────────────────
# A rule is a callable that receives the scoring context and returns a RuleResult.
# Signature: (ctx: Dict[str, Any]) -> RuleResult
RuleFn = Callable[[Dict[str, Any]], RuleResult]


def _rule_empty_response(ctx: Dict[str, Any]) -> RuleResult:
    """ESCALATE when response is completely empty."""
    resp = ctx.get("response", "")
    if not resp or not resp.strip():
        return RuleResult("empty_response", True, RecommendedAction.ESCALATE,
                          "Response is empty — nothing to evaluate.", severity=2)
    return RuleResult("empty_response", False, None, "")


def _rule_reflection_failed(ctx: Dict[str, Any]) -> RuleResult:
    """FAIL when the engine itself errored."""
    if ctx.get("_engine_error"):
        return RuleResult("engine_error", True, RecommendedAction.FAIL,
                          f"Engine error: {ctx['_engine_error']}", severity=2)
    return RuleResult("engine_error", False, None, "")


def _rule_consistency_critical(ctx: Dict[str, Any]) -> RuleResult:
    """ESCALATE when consistency is critically low (severe contradictions)."""
    threshold = ctx.get("minimum_consistency", SCORE_THRESHOLDS["minimum_consistency"])
    cs = ctx.get("consistency_score", 1.0)
    if cs < threshold:
        return RuleResult("consistency_critical", True, RecommendedAction.ESCALATE,
                          f"Consistency score {cs:.2f} below critical threshold {threshold:.2f}.",
                          severity=2)
    return RuleResult("consistency_critical", False, None, "")


def _rule_strict_conflicts(ctx: Dict[str, Any]) -> RuleResult:
    """ESCALATE when strict_mode=True and conflicts were found."""
    if ctx.get("strict_mode") and ctx.get("conflicts_found"):
        return RuleResult("strict_conflicts", True, RecommendedAction.ESCALATE,
                          "strict_mode=True and conflicts detected in knowledge package.",
                          severity=2)
    return RuleResult("strict_conflicts", False, None, "")


def _rule_low_confidence(ctx: Dict[str, Any]) -> RuleResult:
    """REQUEST_CLARIFICATION when confidence is very low."""
    threshold = ctx.get("minimum_confidence", SCORE_THRESHOLDS["minimum_confidence"])
    cs = ctx.get("confidence_score", 0.5)
    if cs < threshold:
        return RuleResult("low_confidence", True, RecommendedAction.REQUEST_CLARIFICATION,
                          f"Confidence score {cs:.2f} below minimum {threshold:.2f}.",
                          severity=1)
    return RuleResult("low_confidence", False, None, "")


def _rule_goal_not_satisfied(ctx: Dict[str, Any]) -> RuleResult:
    """REQUEST_CLARIFICATION when goal is not satisfied."""
    min_goal = ctx.get("minimum_goal", SCORE_THRESHOLDS["minimum_goal"])
    cs = ctx.get("completeness_score", 1.0)
    satisfied = ctx.get("goal_satisfied", True)
    if not satisfied and cs < min_goal:
        return RuleResult("goal_not_satisfied", True, RecommendedAction.REQUEST_CLARIFICATION,
                          f"Goal not satisfied. Completeness={cs:.2f} < {min_goal:.2f}.",
                          severity=1)
    return RuleResult("goal_not_satisfied", False, None, "")


def _rule_low_quality(ctx: Dict[str, Any]) -> RuleResult:
    """REVISE when overall quality is below minimum."""
    threshold = ctx.get("minimum_quality", SCORE_THRESHOLDS["minimum_quality"])
    qs = ctx.get("quality_score", 1.0)
    if qs < threshold:
        return RuleResult("low_quality", True, RecommendedAction.REVISE,
                          f"Quality score {qs:.2f} below minimum {threshold:.2f}.",
                          severity=1)
    return RuleResult("low_quality", False, None, "")


def _rule_missing_required_citations(ctx: Dict[str, Any]) -> RuleResult:
    """REVISE when citations are required but missing."""
    if ctx.get("require_citations") and ctx.get("missing_citations"):
        return RuleResult("missing_citations", True, RecommendedAction.REVISE,
                          "require_citations=True but citations are missing.",
                          severity=1)
    return RuleResult("missing_citations", False, None, "")


def _rule_finalize(ctx: Dict[str, Any]) -> RuleResult:
    """Default FINALIZE when all other rules have not fired."""
    return RuleResult("finalize", True, RecommendedAction.FINALIZE,
                      "All quality checks passed.", severity=0)


# ── Rule ──────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Rule:
    """A single named rule with its evaluation function."""
    name:        str
    fn:          RuleFn
    description: str

    def evaluate(self, ctx: Dict[str, Any]) -> RuleResult:
        try:
            return self.fn(ctx)
        except Exception as exc:
            return RuleResult(self.name, False, None, f"Rule evaluation error: {exc}")


# ── Built-in rule set ─────────────────────────────────────────────────────────
# Rules are evaluated in priority order (first match wins).
_DEFAULT_RULES: List[Rule] = [
    Rule("engine_error",        _rule_reflection_failed,         "FAIL when engine errored"),
    Rule("empty_response",      _rule_empty_response,            "ESCALATE on empty response"),
    Rule("strict_conflicts",    _rule_strict_conflicts,          "ESCALATE on conflicts in strict mode"),
    Rule("consistency_critical",_rule_consistency_critical,       "ESCALATE on severe inconsistency"),
    Rule("low_confidence",      _rule_low_confidence,            "REQUEST_CLARIFICATION on low confidence"),
    Rule("goal_not_satisfied",  _rule_goal_not_satisfied,        "REQUEST_CLARIFICATION when goal unmet"),
    Rule("missing_citations",   _rule_missing_required_citations,"REVISE when required citations missing"),
    Rule("low_quality",         _rule_low_quality,               "REVISE on low overall quality"),
    Rule("finalize",            _rule_finalize,                  "FINALIZE as default"),
]


class RuleEngine:
    """
    Applies ordered deterministic rules to produce a RecommendedAction.

    Rules are evaluated top-to-bottom.
    The first rule that fires determines the action.
    All fired rules are returned for auditability.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg   = config or {}
        self._rules = list(_DEFAULT_RULES)

    # ── Public API ────────────────────────────────────────────────────────────

    def evaluate(
        self,
        ctx: Dict[str, Any],
    ) -> Tuple[RecommendedAction, List[str]]:
        """
        Evaluate all rules against the scoring context.

        Parameters
        ----------
        ctx : Dict with scoring results:
            quality_score, confidence_score, goal_satisfied, completeness_score,
            consistency_score, conflicts_found, missing_citations,
            minimum_quality, minimum_confidence, strict_mode, require_citations,
            _engine_error (optional).

        Returns
        -------
        action     : RecommendedAction
        violations : List[str] — all fired rule messages
        """
        try:
            return self._evaluate_internal(ctx)
        except Exception as exc:
            return RecommendedAction.FAIL, [f"RuleEngine error: {exc}"]

    def list_rules(self) -> List[Dict[str, str]]:
        """Return rule metadata for CLI display."""
        return [{"name": r.name, "description": r.description} for r in self._rules]

    # ── Internal ──────────────────────────────────────────────────────────────

    def _evaluate_internal(
        self,
        ctx: Dict[str, Any],
    ) -> Tuple[RecommendedAction, List[str]]:
        # Merge config into context so rules can read thresholds
        full_ctx = {
            "minimum_quality":    self._cfg.get("minimum_quality",    SCORE_THRESHOLDS["minimum_quality"]),
            "minimum_confidence": self._cfg.get("minimum_confidence", SCORE_THRESHOLDS["minimum_confidence"]),
            "minimum_goal":       SCORE_THRESHOLDS["minimum_goal"],
            "minimum_consistency":SCORE_THRESHOLDS["minimum_consistency"],
            "strict_mode":        self._cfg.get("strict_mode",        False),
            "require_citations":  self._cfg.get("require_citations",   False),
            **ctx,
        }

        action:     Optional[RecommendedAction] = None
        violations: List[str]                   = []

        for rule in self._rules:
            result = rule.evaluate(full_ctx)
            if result.fired:
                if result.reason:
                    violations.append(result.reason)
                if result.action is not None and action is None:
                    action = result.action
                # FINALIZE is the terminal rule — stop here
                if result.name == "finalize":
                    break

        return action or RecommendedAction.FINALIZE, violations
