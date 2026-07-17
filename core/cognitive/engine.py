"""
core/cognitive/engine.py
==========================
CognitiveStrategyEngine — the public entry point for Phase 9.

Responsibilities
----------------
* Accept an IntentResult and produce a CognitiveDecision.
* Track CognitiveMetrics for every decision.
* Expose explain() for human-readable strategy breakdowns.
* Never execute actions, select providers, or call LLMs.

Design contracts
----------------
* analyze() never raises — returns a safe fallback on any error.
* All state is owned by this class; sub-components are stateless.
* Missing config keys fall back to module-level defaults.
* No network calls, no I/O, no side effects.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, TYPE_CHECKING

from core.cognitive.analysis      import StrategyAnalyzer
from core.cognitive.clarification import ClarificationEngine
from core.cognitive.confidence    import ConfidenceEngine
from core.cognitive.defaults      import DEFAULT_CLARIFICATION_THRESHOLD
from core.cognitive.pipeline      import CognitivePipeline
from core.cognitive.strategy      import (
    CognitiveDecision,
    ExecutionMode,
    StrategyHints,
    StrategyType,
    TaskComplexity,
    TaskComplexityLevel,
)
from core.cognitive.thinking_profiles import ThinkingProfile

if TYPE_CHECKING:
    from core.intent_router import IntentResult

__all__ = ["CognitiveStrategyEngine", "CognitiveMetrics"]

_log = logging.getLogger("orbit.cognitive_engine")


# ── CognitiveMetrics ──────────────────────────────────────────────────────────

@dataclass
class CognitiveMetrics:
    """
    Rolling runtime metrics for CognitiveStrategyEngine.

    Updated after every :meth:`CognitiveStrategyEngine.analyze` call.
    """
    strategy_requests:         int            = 0
    strategy_distribution:     Dict[str, int] = field(default_factory=dict)  # ExecutionMode → count
    thinking_profile_usage:    Dict[str, int] = field(default_factory=dict)  # ThinkingProfile → count
    strategy_type_usage:       Dict[str, int] = field(default_factory=dict)  # StrategyType → count
    clarification_requests:    int            = 0
    hybrid_strategy_count:     int            = 0
    planning_requests:         int            = 0
    research_requests:         int            = 0
    system_requests:           int            = 0
    vision_requests:           int            = 0
    escalation_count:          int            = 0
    # Internal accumulators for rolling averages
    _confidence_sum:           float          = 0.0
    _latency_sum_ms:           float          = 0.0

    @property
    def avg_confidence(self) -> float:
        if self.strategy_requests == 0:
            return 0.0
        return round(self._confidence_sum / self.strategy_requests, 4)

    @property
    def avg_latency_ms(self) -> float:
        if self.strategy_requests == 0:
            return 0.0
        return round(self._latency_sum_ms / self.strategy_requests, 3)

    def record(self, decision: CognitiveDecision) -> None:
        """Update counters from a completed CognitiveDecision."""
        self.strategy_requests += 1
        self._confidence_sum   += decision.confidence
        self._latency_sum_ms   += decision.analysis_time_ms

        # Distribution counters
        mode_key    = decision.execution_mode.value
        profile_key = decision.thinking_profile.value
        type_key    = decision.strategy_type.value
        self.strategy_distribution[mode_key]  = self.strategy_distribution.get(mode_key, 0) + 1
        self.thinking_profile_usage[profile_key] = self.thinking_profile_usage.get(profile_key, 0) + 1
        self.strategy_type_usage[type_key]    = self.strategy_type_usage.get(type_key, 0) + 1

        if decision.requires_clarification:
            self.clarification_requests += 1
        if decision.execution_mode == ExecutionMode.HYBRID:
            self.hybrid_strategy_count += 1
        if decision.requires_planner:
            self.planning_requests += 1
        if decision.strategy_type == StrategyType.RESEARCH:
            self.research_requests += 1
        if decision.strategy_type == StrategyType.SYSTEM:
            self.system_requests += 1
        if decision.requires_vision:
            self.vision_requests += 1
        if decision.should_escalate:
            self.escalation_count += 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_requests":      self.strategy_requests,
            "avg_confidence":         self.avg_confidence,
            "avg_latency_ms":         self.avg_latency_ms,
            "strategy_distribution":  dict(self.strategy_distribution),
            "thinking_profile_usage": dict(self.thinking_profile_usage),
            "strategy_type_usage":    dict(self.strategy_type_usage),
            "clarification_requests": self.clarification_requests,
            "hybrid_strategy_count":  self.hybrid_strategy_count,
            "planning_requests":      self.planning_requests,
            "research_requests":      self.research_requests,
            "system_requests":        self.system_requests,
            "vision_requests":        self.vision_requests,
            "escalation_count":       self.escalation_count,
        }

    def reset(self) -> None:
        """Reset all counters to zero."""
        self.__init__()  # type: ignore[misc]


# ── _FALLBACK_DECISION helper ─────────────────────────────────────────────────

def _fallback_hints() -> StrategyHints:
    return StrategyHints(
        estimated_complexity       = 0.15,
        requires_multiple_sources  = False,
        requires_long_context      = False,
        requires_reasoning_depth   = 1,
        requires_sequential_steps  = False,
        expected_latency           = "fast",
        offline_preferred          = False,
        cloud_allowed              = True,
    )


def _fallback_complexity() -> TaskComplexity:
    return TaskComplexity(
        level                         = TaskComplexityLevel.SIMPLE,
        estimated_steps               = 1,
        estimated_reasoning_depth     = 1,
        estimated_information_sources = 1,
        estimated_context_requirement = "small",
        estimated_execution_time      = "fast",
        reason                        = "Fallback complexity (analysis error)",
    )


def _make_fallback(text: str, exc: Exception) -> CognitiveDecision:
    import uuid as _uuid
    return CognitiveDecision(
        decision_id            = str(_uuid.uuid4())[:12],
        analysis_time_ms       = 0.0,
        thinking_profile       = ThinkingProfile.BALANCED,
        strategy_type          = StrategyType.DIRECT,
        execution_mode         = ExecutionMode.DIRECT_RESPONSE,
        confidence             = 0.30,
        reason                 = f"Fallback decision — analysis error: {exc}",
        requires_reasoning     = False,
        requires_planner       = False,
        requires_model         = True,
        requires_memory        = False,
        requires_tools         = False,
        requires_execution     = True,
        requires_vision        = False,
        requires_clarification = False,
        requires_confirmation  = False,
        stages                 = (),
        hints                  = _fallback_hints(),
        complexity             = _fallback_complexity(),
        should_escalate        = False,
        decision_trace         = (f"Error during analysis: {str(exc)[:80]}",),
        alternatives_rejected  = (),
        reflection_enabled     = False,
        metadata               = {},
    )


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveStrategyEngine
# ══════════════════════════════════════════════════════════════════════════════

class CognitiveStrategyEngine:
    """
    Phase 9 — Cognitive Strategy Engine.

    Determines HOW ORBIT should solve a user's request before any planning,
    model selection, or execution begins.

    The engine never:
    - Executes actions
    - Selects providers or models
    - Invokes skills
    - Performs planning or reasoning itself

    Parameters
    ----------
    config : dict, optional
        Keys consumed:
        ``enabled``                — bool (default True)
        ``clarification_threshold`` — float (default 0.35)
        ``default_profile``        — str (default "balanced")
        ``confidence_weights``     — dict (default DEFAULT_CONFIDENCE_WEIGHTS)

        Missing keys fall back to defaults; never raises.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = config or {}

        self._enabled: bool = bool(cfg.get("enabled", True))
        self._clr_threshold: float = float(
            cfg.get("clarification_threshold", DEFAULT_CLARIFICATION_THRESHOLD)
        )
        try:
            self._default_profile: ThinkingProfile = ThinkingProfile(
                cfg.get("default_profile", "balanced")
            )
        except ValueError:
            self._default_profile = ThinkingProfile.BALANCED

        weight_cfg: Dict[str, float] = cfg.get("confidence_weights", {})

        # Sub-components (stateless)
        self._analyzer  = StrategyAnalyzer()
        self._confidence = ConfidenceEngine(weights=weight_cfg or None)
        self._clarify   = ClarificationEngine(threshold=self._clr_threshold)
        self._pipeline  = CognitivePipeline(
            analyzer             = self._analyzer,
            confidence_engine    = self._confidence,
            clarification_engine = self._clarify,
        )

        # Metrics (stateful)
        self._metrics: CognitiveMetrics = CognitiveMetrics()

        _log.info(
            "[CSE] Initialised  enabled=%s  clr_threshold=%.2f",
            self._enabled, self._clr_threshold,
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def metrics(self) -> CognitiveMetrics:
        return self._metrics

    # ── Public API ────────────────────────────────────────────────────────────

    def analyze(
        self,
        text:           str,
        intent_result:  "IntentResult",
        metadata:       Optional[Dict[str, Any]] = None,
    ) -> CognitiveDecision:
        """
        Produce a :class:`CognitiveDecision` for one user request.

        Parameters
        ----------
        text : str
            Raw user input (may be context-resolved).
        intent_result : IntentResult
            Classification output from IntentRouter.
        metadata : dict, optional
            Caller metadata (no secrets); passed through to the decision.

        Returns
        -------
        CognitiveDecision
            Always returns — never raises.
        """
        if not self._enabled:
            _log.debug("[CSE] Engine disabled — returning fallback.")
            return _make_fallback(text, Exception("Engine disabled"))

        try:
            decision = self._pipeline.run(
                text                     = text,
                intent                   = intent_result.intent,
                intent_confidence        = intent_result.confidence,
                entities                 = list(getattr(intent_result, "entities", [])),
                clarification_threshold  = self._clr_threshold,
                metadata                 = metadata,
            )
            self._metrics.record(decision)
            _log.debug(
                "[CSE] Decision  id=%s  profile=%s  type=%s  conf=%.2f  escalate=%s",
                decision.decision_id,
                decision.thinking_profile.value,
                decision.strategy_type.value,
                decision.confidence,
                decision.should_escalate,
            )
            return decision

        except Exception as exc:  # pragma: no cover  (safety net)
            _log.error("[CSE] Analysis failed: %s", exc)
            return _make_fallback(text, exc)

    def explain(
        self,
        text:          str,
        intent_result: "IntentResult",
    ) -> str:
        """
        Return a human-readable explanation of the decision for ``text``.

        Suitable for the ``strategy_explain`` CLI command.

        Parameters
        ----------
        text : str
            User request to explain.
        intent_result : IntentResult
            Pre-computed intent (so the caller controls which IntentResult
            is used for the explanation).

        Returns
        -------
        str
            Multi-line formatted explanation.
        """
        d = self.analyze(text, intent_result)
        lines = [
            "",
            f"  Thinking Profile : {d.thinking_profile.label()}",
            f"  Strategy Type    : {d.strategy_type.label()}",
            f"  Execution Mode   : {d.execution_mode.label()}",
            f"  Confidence       : {d.confidence:.0%}",
            f"  Complexity       : {d.complexity.level.label()} "
            f"(~{d.complexity.estimated_steps} step(s), "
            f"{d.complexity.estimated_execution_time})",
            f"  Escalate         : {'Yes' if d.should_escalate else 'No'}",
            "",
            "  Stages:",
        ]
        if d.stages:
            for i, s in enumerate(d.stages, 1):
                lines.append(
                    f"    {i}. {s.strategy_type.label()} "
                    f"[{s.thinking_profile.label()}] — {s.reason}"
                )
        else:
            lines.append(f"    1. {d.strategy_type.label()} [single stage]")

        lines += [
            "",
            "  Reason:",
            f"    {d.reason}",
            "",
            "  Decision Trace:",
        ]
        for step in d.decision_trace:
            lines.append(f"    • {step}")

        if d.alternatives_rejected:
            lines.append("")
            lines.append("  Alternatives Rejected:")
            for alt in d.alternatives_rejected:
                lines.append(f"    – {alt}")

        if d.requires_clarification:
            lines += [
                "",
                "  ⚠  Clarification required before execution.",
            ]

        lines.append("")
        return "\n".join(lines)

    def get_metrics_dict(self) -> Dict[str, Any]:
        """Return metrics as a JSON-serialisable dict."""
        return self._metrics.to_dict()

    def reset_metrics(self) -> None:
        """Reset all metrics counters to zero."""
        self._metrics.reset()
