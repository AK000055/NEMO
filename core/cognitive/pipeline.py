"""
core/cognitive/pipeline.py
============================
CognitivePipeline — thin orchestrator for the three analysis stages.

Wires:
  StrategyAnalyzer  →  ConfidenceEngine  →  ClarificationEngine

Produces a complete CognitiveDecision without any I/O, network calls,
or LLM inference.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from core.cognitive.analysis      import StrategyAnalyzer
from core.cognitive.clarification import ClarificationEngine
from core.cognitive.confidence    import ConfidenceEngine
from core.cognitive.defaults      import DEFAULT_CLARIFICATION_THRESHOLD
from core.cognitive.strategy      import CognitiveDecision

if TYPE_CHECKING:
    pass

__all__ = ["CognitivePipeline"]


class CognitivePipeline:
    """
    Orchestrates StrategyAnalyzer → ConfidenceEngine → ClarificationEngine.

    Returns a fully-populated :class:`CognitiveDecision` in one call.

    Parameters
    ----------
    analyzer : StrategyAnalyzer
    confidence_engine : ConfidenceEngine
    clarification_engine : ClarificationEngine
    """

    def __init__(
        self,
        analyzer:             StrategyAnalyzer,
        confidence_engine:    ConfidenceEngine,
        clarification_engine: ClarificationEngine,
    ) -> None:
        self._analyzer    = analyzer
        self._confidence  = confidence_engine
        self._clarify     = clarification_engine

    def run(
        self,
        text:                 str,
        intent:               str,
        intent_confidence:    float,
        entities:             List[str],
        clarification_threshold: float = DEFAULT_CLARIFICATION_THRESHOLD,
        confidence_weights:   Optional[Dict[str, float]] = None,
        metadata:             Optional[Dict[str, Any]]   = None,
    ) -> CognitiveDecision:
        """
        Run the full cognitive pipeline.

        Parameters
        ----------
        text : str
            Raw user input.
        intent : str
            Intent key from IntentRouter.
        intent_confidence : float
            Confidence from IntentRouter [0.0, 1.0].
        entities : list[str]
            Entities extracted by IntentRouter.
        clarification_threshold : float
            Override for the clarification gate.
        confidence_weights : dict, optional
            Per-call confidence weight overrides.
        metadata : dict, optional
            Caller metadata (no secrets).

        Returns
        -------
        CognitiveDecision
        """
        t_start = time.perf_counter()

        # Stage A: strategy analysis
        ar = self._analyzer.analyze(
            text              = text,
            intent            = intent,
            intent_confidence = intent_confidence,
            entities          = entities,
        )

        # Stage B: confidence scoring
        cr = self._confidence.compute(
            text              = text,
            intent            = intent,
            intent_confidence = intent_confidence,
            profile           = ar.thinking_profile,
            strategy_type     = ar.strategy_type,
            execution_mode    = ar.execution_mode,
            weights           = confidence_weights,
        )

        # Stage C: clarification check
        clr = self._clarify.check(
            text       = text,
            confidence = cr.score,
            intent     = intent,
            threshold  = clarification_threshold,
        )

        analysis_time_ms = (time.perf_counter() - t_start) * 1000.0

        # Merge clarification info into trace
        trace = list(ar.decision_trace)
        trace.append(f"Confidence: {cr.score:.2f} ({cr.reason[:60]})")
        if clr.needs_clarification:
            trace.append(
                f"Clarification required: type={clr.ambiguity_type}"
            )
        from core.cognitive.defaults import MAX_TRACE_ENTRIES
        trace = trace[:MAX_TRACE_ENTRIES]

        should_escalate = ar.complexity.level.numeric >= 4  # COMPLEX or EXTREME

        return CognitiveDecision(
            decision_id            = str(uuid.uuid4())[:12],
            analysis_time_ms       = round(analysis_time_ms, 3),
            thinking_profile       = ar.thinking_profile,
            strategy_type          = ar.strategy_type,
            execution_mode         = ar.execution_mode,
            confidence             = cr.score,
            reason                 = cr.reason,
            requires_reasoning     = ar.requires_reasoning,
            requires_planner       = ar.requires_planner,
            requires_model         = ar.requires_model,
            requires_memory        = ar.requires_memory,
            requires_tools         = ar.requires_tools,
            requires_execution     = ar.requires_execution,
            requires_vision        = ar.requires_vision,
            requires_clarification = clr.needs_clarification,
            requires_confirmation  = ar.requires_confirmation,
            stages                 = ar.stages,
            hints                  = ar.hints,
            complexity             = ar.complexity,
            should_escalate        = should_escalate,
            decision_trace         = tuple(trace),
            alternatives_rejected  = ar.alternatives_rejected,
            reflection_enabled     = False,
            metadata               = dict(metadata or {}),
        )
