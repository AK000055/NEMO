"""
core/knowledge/acquisition/manager.py
========================================
AcquisitionManager — coordinates parallel acquisition across all adapters.

Design rules
------------
* Central coordinator — never performs reasoning or evidence modification.
* One adapter failure never stops others (complete isolation).
* Parallel execution via ThreadPoolExecutor when enabled and safe.
* Sequential fallback when parallel_enabled=False or plan.can_parallelise=False.
* Returns AcquisitionResult (always — never raises externally).
* No LLM, no provider calls, no decision making.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from typing import Any, Dict, List, Optional, Tuple

from core.knowledge.acquisition.base     import BaseAdapter
from core.knowledge.acquisition.metrics  import AcquisitionMetrics
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.acquisition.result   import AcquisitionResult
from core.knowledge.acquisition.selector import AdapterPlan, SourceSelector
from core.knowledge.defaults             import KnowledgeSource
from core.knowledge.package              import (
    EvidenceItem,
    KnowledgeAcquisitionReport,
)
from core.knowledge.request              import KnowledgeRequest

__all__ = ["AcquisitionManager"]

_log = logging.getLogger("orbit.knowledge.acquisition.manager")

# Default per-adapter timeout in seconds
_DEFAULT_ADAPTER_TIMEOUT_S: float = 2.0
_DEFAULT_MAX_PARALLEL:      int   = 4


class AcquisitionManager:
    """
    Central coordinator for the Knowledge Acquisition Layer (Phase 10B).

    Responsibilities
    ----------------
    * Choose enabled adapters via SourceSelector.
    * Run adapters in parallel (ThreadPoolExecutor) or sequentially.
    * Collect evidence and isolate per-adapter failures.
    * Merge results into AcquisitionResult.
    * Record AcquisitionMetrics.

    Never performs reasoning, modifies evidence, or makes decisions.

    Parameters
    ----------
    registry : AdapterRegistry
        Registry of all available adapters.
    config : dict, optional
        ``knowledge_acquisition`` section from config.json.
    """

    def __init__(
        self,
        registry: AdapterRegistry,
        config:   Optional[Dict[str, Any]] = None,
    ) -> None:
        cfg = config or {}
        self._registry         = registry
        self._selector         = SourceSelector(registry)
        self._metrics          = AcquisitionMetrics()
        self._parallel_enabled: bool  = bool(cfg.get("parallel_enabled", True))
        self._max_parallel:     int   = int(cfg.get("maximum_parallel", _DEFAULT_MAX_PARALLEL))
        self._timeout_s:        float = float(cfg.get("adapter_timeout_ms", 2000)) / 1000.0
        self._internet_enabled: bool  = bool(cfg.get("internet_enabled", False))

        _log.info(
            "[ACQ-MGR] Initialised  parallel=%s  max_parallel=%d  "
            "timeout=%.1fs  internet=%s",
            self._parallel_enabled, self._max_parallel,
            self._timeout_s, self._internet_enabled,
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def metrics(self) -> AcquisitionMetrics:
        return self._metrics

    @property
    def registry(self) -> AdapterRegistry:
        return self._registry

    # ── Public API ────────────────────────────────────────────────────────────

    def run(
        self,
        request: KnowledgeRequest,
        runtime: Any,
    ) -> AcquisitionResult:
        """
        Run acquisition for a KnowledgeRequest.

        Always returns an AcquisitionResult — never raises.

        Parameters
        ----------
        request : KnowledgeRequest
        runtime : ORBITRuntime (or None for tests)
        """
        t_start = time.perf_counter()
        try:
            plan = self._selector.select(request)
            if not plan.adapters:
                _log.debug("[ACQ-MGR] No adapters selected for request %s", request.request_id)
                return AcquisitionResult.empty(total_time_ms=0.0)

            use_parallel = (
                self._parallel_enabled
                and plan.can_parallelise
                and len(plan.adapters) > 1
            )

            if use_parallel:
                result = self._run_parallel(plan, request, runtime, t_start)
            else:
                result = self._run_sequential(plan, request, runtime, t_start)

            # Record metrics
            self._metrics.record_run(
                adapter_timings         = result.adapter_timings,
                adapter_evidence_counts = result.adapter_evidence_counts,
                adapter_failure_names   = result.adapter_failures,
                parallel_used           = result.parallel_used,
                total_time_ms           = result.total_time_ms,
                documents_scanned       = sum(
                    1 for item in result.items
                    if item.metadata.get("adapter_name") == "LocalDocumentAdapter"
                ),
                files_scanned           = sum(
                    1 for item in result.items
                    if item.metadata.get("adapter_name") == "LocalFileAdapter"
                ),
            )

            _log.info(
                "[ACQ-MGR] request=%s  adapters=%d  evidence=%d  "
                "failures=%d  parallel=%s  %.1fms",
                request.request_id, len(plan.adapters),
                result.total_evidence, result.failure_count,
                use_parallel, result.total_time_ms,
            )
            return result

        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t_start) * 1000
            _log.error("[ACQ-MGR] run() failed unexpectedly: %s", exc, exc_info=True)
            return AcquisitionResult.empty(total_time_ms=elapsed_ms)

    # ── Execution strategies ──────────────────────────────────────────────────

    def _run_parallel(
        self,
        plan:    AdapterPlan,
        request: KnowledgeRequest,
        runtime: Any,
        t_start: float,
    ) -> AcquisitionResult:
        """Run adapters concurrently via ThreadPoolExecutor."""
        all_items:    List[EvidenceItem]  = []
        timings:      Dict[str, float]    = {}
        failures:     Dict[str, str]      = {}
        counts:       Dict[str, int]      = {}
        successful    = []
        failed        = []
        unsupported   = []

        workers = min(self._max_parallel, len(plan.adapters))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(
                    self._run_single_adapter,
                    adapter, request, runtime
                ): adapter
                for adapter in plan.adapters
            }

            for future in as_completed(future_map, timeout=self._timeout_s * 2):
                adapter = future_map[future]
                name    = adapter.source_name
                try:
                    items, elapsed_ms = future.result(timeout=self._timeout_s)
                    timings[name]  = elapsed_ms
                    counts[name]   = len(items)
                    all_items.extend(items)
                    if items:
                        successful.append(KnowledgeSource(name) if name in KnowledgeSource._value2member_map_ else name)
                except FuturesTimeout:
                    err = f"Adapter timeout after {self._timeout_s:.1f}s"
                    _log.warning("[ACQ-MGR] %s: %s", name, err)
                    failures[name] = err
                    timings[name]  = self._timeout_s * 1000
                    counts[name]   = 0
                    failed.append(name)
                except Exception as exc:
                    err = str(exc)
                    _log.warning("[ACQ-MGR] %s failed: %s", name, err)
                    failures[name] = err
                    timings[name]  = 0.0
                    counts[name]   = 0
                    failed.append(name)

        elapsed_ms = (time.perf_counter() - t_start) * 1000
        report     = self._build_report(plan, successful, failed, unsupported, all_items, elapsed_ms)

        return AcquisitionResult(
            result_id               = AcquisitionResult.make_id(),
            items                   = tuple(all_items),
            report                  = report,
            adapter_timings         = timings,
            adapter_failures        = failures,
            adapter_evidence_counts = counts,
            parallel_used           = True,
            total_time_ms           = round(elapsed_ms, 3),
        )

    def _run_sequential(
        self,
        plan:    AdapterPlan,
        request: KnowledgeRequest,
        runtime: Any,
        t_start: float,
    ) -> AcquisitionResult:
        """Run adapters one at a time."""
        all_items:  List[EvidenceItem] = []
        timings:    Dict[str, float]   = {}
        failures:   Dict[str, str]     = {}
        counts:     Dict[str, int]     = {}
        successful  = []
        failed      = []
        unsupported = []

        for adapter in plan.adapters:
            name = adapter.source_name
            try:
                items, elapsed_ms = self._run_single_adapter(adapter, request, runtime)
                timings[name] = elapsed_ms
                counts[name]  = len(items)
                all_items.extend(items)
                if items:
                    successful.append(
                        KnowledgeSource(name)
                        if name in KnowledgeSource._value2member_map_
                        else name
                    )
            except Exception as exc:
                err = str(exc)
                _log.warning("[ACQ-MGR] Sequential adapter '%s' failed: %s", name, err)
                failures[name] = err
                timings[name]  = 0.0
                counts[name]   = 0
                failed.append(name)

        elapsed_ms = (time.perf_counter() - t_start) * 1000
        report     = self._build_report(plan, successful, failed, unsupported, all_items, elapsed_ms)

        return AcquisitionResult(
            result_id               = AcquisitionResult.make_id(),
            items                   = tuple(all_items),
            report                  = report,
            adapter_timings         = timings,
            adapter_failures        = failures,
            adapter_evidence_counts = counts,
            parallel_used           = False,
            total_time_ms           = round(elapsed_ms, 3),
        )

    def _run_single_adapter(
        self,
        adapter: BaseAdapter,
        request: KnowledgeRequest,
        runtime: Any,
    ) -> Tuple[List[EvidenceItem], float]:
        """
        Run one adapter and return (items, elapsed_ms).

        Must not raise — all exceptions propagate up to be caught by caller.
        """
        t0 = time.perf_counter()
        items = adapter.acquire(
            goal    = request.goal,
            runtime = runtime,
            request = request,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return (items or []), round(elapsed_ms, 3)

    @staticmethod
    def _build_report(
        plan:        AdapterPlan,
        successful:  list,
        failed:      list,
        unsupported: list,
        all_items:   List[EvidenceItem],
        elapsed_ms:  float,
    ) -> KnowledgeAcquisitionReport:
        requested = list(plan.required) + list(plan.optional)
        failed_ks = []
        for name in failed:
            try:
                failed_ks.append(KnowledgeSource(name))
            except ValueError:
                failed_ks.append(name)
        unsupported_ks = []
        for name in plan.skipped:
            try:
                unsupported_ks.append(KnowledgeSource(name))
            except ValueError:
                unsupported_ks.append(name)

        requested_ks = []
        for name in requested:
            try:
                requested_ks.append(KnowledgeSource(name))
            except ValueError:
                requested_ks.append(name)

        return KnowledgeAcquisitionReport(
            requested_sources   = requested_ks,
            successful_sources  = [s for s in successful],
            unsupported_sources = unsupported_ks,
            failed_sources      = failed_ks,
            total_time_ms       = round(elapsed_ms, 3),
            evidence_generated  = len(all_items),
        )
