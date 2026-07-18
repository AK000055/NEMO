"""
core/knowledge/engine.py
=========================
KnowledgeEngine — public entry point for the Knowledge Core.

This is the ONLY class that external callers (AgentController, main.py) use.
All other classes in core/knowledge/ are internal to the pipeline.

Responsibilities
----------------
* Build a KnowledgeRequest from goal + intent
* Run the full pipeline: Acquire → Normalize → Evaluate → Conflict → Synthesize
* Return a KnowledgePackage (always — never raises)
* Update KnowledgeMetrics
* Provide explain() for CLI diagnostics
* Strategy independence: does NOT inspect strategy_type (Improvement 9)

Phase 10B changes
-----------------
* _acquire_evidence() now delegates to AcquisitionManager.
* All adapter registration happens here at init time.
* config["knowledge_acquisition"] section wires acquisition layer.

Design rules
------------
* Never raises externally — all exceptions are caught and logged.
* No LLM, no network, no planning, no execution.
* Config is read from config.json["knowledge_core"] if provided.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from core.knowledge.acquisition.manager  import AcquisitionManager
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.adapters.context     import ContextAdapter
from core.knowledge.adapters.document    import LocalDocumentAdapter
from core.knowledge.adapters.files       import LocalFileAdapter
from core.knowledge.adapters.memory      import MemoryAdapter
from core.knowledge.adapters.web         import WebAdapter
from core.knowledge.conflict             import ConflictDetector
from core.knowledge.defaults             import (
    DEFAULT_MAX_CLAIMS,
    DEFAULT_MIN_CONFIDENCE,
    DEFAULT_QUALITY_THRESHOLD,
    KnowledgeSource,
)
from core.knowledge.evaluation           import EvidenceEvaluator
from core.knowledge.metrics              import KnowledgeMetrics
from core.knowledge.normalize            import EvidenceNormalizer
from core.knowledge.package              import (
    ConfidenceSnapshot,
    EvidenceItem,
    KnowledgeAcquisitionReport,
    KnowledgePackage,
    KnowledgeState,
)
from core.knowledge.planner              import KnowledgePlanner
from core.knowledge.request              import KnowledgeRequest
from core.knowledge.synthesis            import KnowledgeSynthesizer

__all__ = ["KnowledgeEngine"]

_log = logging.getLogger("orbit.knowledge.engine")

# Default sources when no config override is provided
_DEFAULT_SOURCES = (KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)


class KnowledgeEngine:
    """
    Public entry point for ORBIT's Knowledge Core (Phase 10A).

    Parameters
    ----------
    config : dict, optional
        Section from config.json["knowledge_core"].
        Missing keys fall back to safe defaults.

    Example config keys::

        {
          "enabled": true,
          "quality_threshold": 0.30,
          "minimum_confidence": 0.20,
          "maximum_claims": 10,
          "graph_enabled": true
        }

    Usage
    -----
    >>> ke = KnowledgeEngine(config={"enabled": True})
    >>> package = ke.acquire(goal="my preferences", intent_result=ir, runtime=runtime)
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg     = config or {}
        acq_cfg = cfg.get("knowledge_acquisition", {})

        self._enabled:           bool  = bool(cfg.get("enabled", True))
        self._quality_threshold: float = float(cfg.get("quality_threshold", DEFAULT_QUALITY_THRESHOLD))
        self._min_confidence:    float = float(cfg.get("minimum_confidence", DEFAULT_MIN_CONFIDENCE))
        self._max_claims:        int   = int(cfg.get("maximum_claims", DEFAULT_MAX_CLAIMS))
        self._graph_enabled:     bool  = bool(cfg.get("graph_enabled", True))

        # Determine which sources are enabled via config
        enabled_source_names = acq_cfg.get(
            "enabled_sources",
            [KnowledgeSource.MEMORY.value, KnowledgeSource.CONTEXT.value],
        )
        self._enabled_sources: Tuple[KnowledgeSource, ...] = tuple(
            KnowledgeSource(s) for s in enabled_source_names
            if s in KnowledgeSource._value2member_map_
        ) or _DEFAULT_SOURCES

        # ── Phase 10B: Adapter Registry + AcquisitionManager ──────────────
        self._registry = AdapterRegistry()
        self._registry.register(MemoryAdapter(config=acq_cfg))
        self._registry.register(ContextAdapter(config=acq_cfg))
        self._registry.register(LocalDocumentAdapter(config=acq_cfg))
        self._registry.register(LocalFileAdapter(config=acq_cfg))
        self._registry.register(WebAdapter(config=acq_cfg))
        self._acquisition_manager = AcquisitionManager(self._registry, config=acq_cfg)

        # ── Phase 10A pipeline stages (unchanged) ─────────────────────────
        self._planner    = KnowledgePlanner()
        self._normalizer = EvidenceNormalizer()
        self._evaluator  = EvidenceEvaluator()
        self._conflict   = ConflictDetector()
        self._synthesizer = KnowledgeSynthesizer(
            max_claims     = self._max_claims,
            min_confidence = self._min_confidence,
            graph_enabled  = self._graph_enabled,
        )

        # Metrics
        self._metrics = KnowledgeMetrics()

        _log.info(
            "[KE] KnowledgeEngine initialised  enabled=%s  "
            "quality_threshold=%.2f  max_claims=%d  "
            "adapters=%d",
            self._enabled, self._quality_threshold, self._max_claims,
            len(self._registry),
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def metrics(self) -> KnowledgeMetrics:
        return self._metrics

    # ── Public API ────────────────────────────────────────────────────────────

    def acquire(
        self,
        goal:          str,
        intent_result: Any,
        cognitive:     Any  = None,
        runtime:       Any  = None,
    ) -> KnowledgePackage:
        """
        Run the full knowledge acquisition pipeline.

        Activation is controlled by AgentController — this method does NOT
        inspect strategy_type.  (Improvement 9 — strategy independence)

        Parameters
        ----------
        goal : str
            Original user goal text.
        intent_result : IntentResult
            Intent classification result.
        cognitive : CognitiveDecision, optional
            Advisory input from CognitiveStrategyEngine.
        runtime : ORBITRuntime, optional
            Required for adapters to access MemoryEngine and ContextEngine.

        Returns
        -------
        KnowledgePackage
            Always returns a package.  On complete failure, returns a
            minimal "empty" package rather than raising.
        """
        if not self._enabled:
            _log.debug("[KE] Disabled — returning empty package")
            self._metrics.record_failed_request()
            return self._empty_package(goal, "KnowledgeEngine is disabled")

        t_start = time.time()
        intent_str = getattr(intent_result, "intent", "") or ""

        try:
            # ── Step 1: Decompose goal into sub-questions ──────────────────
            sub_questions = self._planner.decompose_with_context(
                goal       = goal,
                intent     = intent_str,
                confidence = getattr(intent_result, "confidence", 0.0),
            )

            # ── Step 2: Build KnowledgeRequest ────────────────────────────
            request = KnowledgeRequest(
                request_id                  = KnowledgeRequest.make_id(),
                goal                        = goal,
                sub_questions               = sub_questions,
                required_sources            = self._enabled_sources,
                optional_sources            = (),
                max_sources                 = 5,
                requires_recency            = True,
                requires_multiple_sources   = True,
                requires_citations          = False,
                requires_conflict_detection = True,
                requires_validation         = True,
                metadata                    = {},
            )

            # ── Step 3: Acquire raw evidence ──────────────────────────────
            raw_items, report = self._acquire_evidence(request, runtime, t_start)

            # Initial confidence snapshot
            acq_conf = (
                sum(i.confidence for i in raw_items) / len(raw_items)
                if raw_items else 0.0
            )
            confidence_history: List[ConfidenceSnapshot] = [
                ConfidenceSnapshot(
                    stage  = "acquisition",
                    value  = round(acq_conf, 4),
                    reason = (
                        f"{len(raw_items)} raw items from "
                        f"{len(report.successful_sources)} source(s)"
                    ),
                )
            ]

            # ── Step 4: Normalize ─────────────────────────────────────────
            norm_items = self._normalizer.normalize(raw_items)

            # ── Step 5: Evaluate ──────────────────────────────────────────
            eval_items, eval_snap = self._evaluator.evaluate(norm_items, goal=goal)
            confidence_history.append(eval_snap)

            # ── Step 6: Conflict detection ────────────────────────────────
            conflicts, analyzed_items, conflict_snap = self._conflict.detect(
                items            = eval_items,
                required_sources = request.required_sources,
            )
            confidence_history.append(conflict_snap)

            # ── Step 7: Synthesize → KnowledgePackage ─────────────────────
            package = self._synthesizer.synthesize(
                items              = analyzed_items,
                conflicts          = conflicts,
                confidence_history = confidence_history,
                goal               = goal,
                required_sources   = request.required_sources,
                t_start            = t_start,
            )

            # ── Step 8: Record metrics ────────────────────────────────────
            self._metrics.record(package, report)

            _log.info(
                "[KE] Package %s  claims=%d  quality=%.2f  conf=%.2f  "
                "conflicts=%d  %.1fms",
                package.package_id,
                len(package.claims),
                package.knowledge_quality.score,
                package.confidence,
                len(package.conflicts),
                package.analysis_time_ms,
            )
            return package

        except Exception as exc:
            _log.error("[KE] acquire() failed unexpectedly: %s", exc, exc_info=True)
            self._metrics.record_failed_request()
            return self._empty_package(goal, str(exc))

    def explain(
        self,
        goal:          str,
        intent_result: Any = None,
    ) -> str:
        """
        Return a human-readable explanation of how the KnowledgePlanner
        would decompose this goal.

        Does NOT run the full pipeline — no adapters, no evaluation.
        Safe to call for CLI diagnostics.
        """
        intent_str = getattr(intent_result, "intent", "") if intent_result else ""
        sub_qs = self._planner.decompose_with_context(goal=goal, intent=intent_str)

        lines = [
            f"KnowledgePlanner decomposition for: '{goal[:70]}'",
            f"  Intent: {intent_str or '(none)'}",
            f"  Sub-questions ({len(sub_qs)}):",
        ]
        for i, q in enumerate(sub_qs, 1):
            lines.append(f"    {i}. {q}")
        lines += [
            "",
            "Pipeline stages (Phase 10B):",
            "  1. Acquire   → AcquisitionManager (MemoryAdapter + ContextAdapter",
            "                 + LocalDocumentAdapter + LocalFileAdapter + WebAdapter)",
            "  2. Normalize → EvidenceNormalizer",
            "  3. Evaluate  → EvidenceEvaluator (5 dimensions)",
            "  4. Conflict  → ConflictDetector (contradiction/dup/outdated/missing)",
            "  5. Synthesize → KnowledgeSynthesizer → KnowledgePackage",
        ]
        return "\n".join(lines)

    def get_metrics_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable metrics snapshot."""
        return self._metrics.to_dict()

    def reset_metrics(self) -> None:
        self._metrics.reset()

    # ── Internal ─────────────────────────────────────────────────────────────

    def _acquire_evidence(
        self,
        request: KnowledgeRequest,
        runtime: Any,
        t_start: float,
    ) -> Tuple[List[EvidenceItem], KnowledgeAcquisitionReport]:
        """
        Phase 10B: delegate to AcquisitionManager.

        All adapter selection, parallel execution, failure isolation,
        and reporting is handled by AcquisitionManager.run().
        """
        result = self._acquisition_manager.run(request, runtime)
        return result.items_list(), result.report

    @property
    def registry(self) -> AdapterRegistry:
        """Expose the AdapterRegistry for CLI commands."""
        return self._registry

    @property
    def acquisition_metrics(self):
        """Expose AcquisitionMetrics for CLI commands."""
        return self._acquisition_manager.metrics

    @staticmethod
    def _empty_package(goal: str, reason: str) -> KnowledgePackage:
        """Return a minimal empty KnowledgePackage for failure cases."""
        from core.knowledge.package import KnowledgeQuality
        quality = KnowledgeQuality(
            score          = 0.0,
            coverage_ratio = 0.0,
            source_count   = 0,
            evidence_count = 0,
            claim_count    = 0,
            conflict_count = 0,
            missing_count  = 0,
            reason         = reason,
        )
        return KnowledgePackage(
            package_id            = KnowledgePackage.make_id(),
            summary               = f"No knowledge gathered: {reason[:80]}",
            claims                = (),
            supporting_evidence   = (),
            conflicts             = (),
            confidence            = 0.0,
            confidence_history    = (
                ConfidenceSnapshot(
                    stage  = "acquisition",
                    value  = 0.0,
                    reason = reason,
                ),
            ),
            knowledge_quality     = quality,
            citations             = (),
            missing_information   = (reason,),
            recommended_next_step = "Retry with a valid runtime or check configuration.",
            analysis_time_ms      = 0.0,
            source_breakdown      = {},
            graph_snapshot        = {},
            reflection_notes      = (),
            metadata              = {},
        )
