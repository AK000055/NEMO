"""
ORBIT — core/model_routing/router.py
======================================
ModelRouter — main routing orchestrator with bounded fallback.

Design rules
------------
* route() NEVER RAISES — returns ModelRoutingResult.failure() when no candidate found.
* Fallback is bounded by request.max_fallback_attempts.
* No duplicate candidates in fallback queue.
* Side-effect actions (destructive operations) must NEVER be replayed by fallback.
* Routing decisions are logged with request_id for traceability.
* Thread-safe routing statistics tracking.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from core.models.registry import ModelRegistry
    from core.provider_manager import ProviderManager

from core.model_routing.request import ModelRoutingRequest
from core.model_routing.result import (
    ModelRoutingResult,
    FallbackCandidate,
    RejectedCandidate,
)
from core.model_routing.policy import SelectionPolicy
from core.model_routing.reliability import ModelPerformanceStore

_log = logging.getLogger("orbit.model_routing.router")


class ModelRouter:
    """
    Capability-oriented model router for ORBIT.

    Selects the best available model for a routing request using deterministic
    policy-based selection. Supports bounded fallback when the primary selection
    fails inference.

    Parameters
    ----------
    registry : ModelRegistry
        The model metadata registry.
    policy : SelectionPolicy
        The selection policy for scoring and ranking.
    perf_store : ModelPerformanceStore
        Tracks per-model reliability (EWMA).
    provider_instances : dict, optional
        Dict of provider_name → provider_instance for eligibility checking.
    provider_manager : ProviderManager, optional
        Used to access provider health statistics for scoring.
    verbose : bool
        Enable [ROUTER] debug logging.
    """

    def __init__(
        self,
        registry:           Any,   # ModelRegistry
        policy:             SelectionPolicy,
        perf_store:         ModelPerformanceStore,
        provider_instances: Optional[Dict[str, Any]] = None,
        provider_manager:   Optional[Any]             = None,
        verbose:            bool                      = False,
    ) -> None:
        self._registry           = registry
        self._policy             = policy
        self._perf_store         = perf_store
        self._provider_instances = provider_instances or {}
        self._provider_manager   = provider_manager
        self._verbose            = verbose

        # ── Routing statistics (thread-safe) ──────────────────────────────────
        self._stats_lock = threading.Lock()
        self._stats: Dict[str, Any] = {
            "total_routing_requests":   0,
            "routing_successes":        0,
            "routing_failures":         0,
            "fallback_count":           0,
            "fallback_success_count":   0,
            "no_candidate_count":       0,
            "routing_latency_ewma":     0.0,
            "selected_provider_counts": {},
            "selected_model_counts":    {},
            "rejection_reason_counts":  {},
        }

    # ── Public API ────────────────────────────────────────────────────────────

    def route(self, request: ModelRoutingRequest) -> ModelRoutingResult:
        """
        Select the best model for a routing request.

        Never raises. Returns ModelRoutingResult.failure() when no candidate
        is available or all candidates are rejected by hard filters.

        Args:
            request: The routing specification.

        Returns:
            ModelRoutingResult with success=True/False.
        """
        t_start = time.perf_counter()
        self._increment_stat("total_routing_requests")

        try:
            result = self._route_impl(request, t_start)
        except Exception as exc:
            elapsed = time.perf_counter() - t_start
            _log.error("[ROUTER] Unexpected error in route(): %s", exc)
            result = ModelRoutingResult.failure(
                reason            = f"Router internal error: {type(exc).__name__}",
                request_id        = request.request_id,
                routing_latency_s = elapsed,
                policy_name       = self._policy.name,
            )

        if result.success:
            self._increment_stat("routing_successes")
            self._increment_key_stat("selected_provider_counts", result.provider or "")
            self._increment_key_stat("selected_model_counts",    result.model_id or "")
        else:
            self._increment_stat("routing_failures")

        self._update_latency_ewma(result.routing_latency_s)

        if self._verbose:
            _log.info(
                "[ROUTER] %s → %s/%s score=%.3f latency=%.1fms",
                request.request_id,
                result.provider or "NONE",
                result.model_id  or "NONE",
                result.score,
                result.routing_latency_s * 1000,
            )

        return result

    def execute_routed(
        self,
        request:      ModelRoutingRequest,
        inference_fn: Callable[[str, str, str], str],  # (provider, model_id, prompt) → str
        prompt:       str,
    ) -> Tuple[str, ModelRoutingResult]:
        """
        Route + execute with bounded fallback.

        Tries the primary selection, then falls back through fallback_candidates
        up to request.max_fallback_attempts times.

        Side-effect actions must NOT be passed here — only read-only inference.

        Args:
            request:      The routing specification.
            inference_fn: Callable (provider, model_id, prompt) → str.
                          Must raise on failure.
            prompt:       The prompt to pass to the model.

        Returns:
            (response_text, routing_result) tuple.
            If all attempts fail, returns ("[ROUTER ERROR] ...", failure_result).
        """
        routing_result = self.route(request)

        if not routing_result.success:
            return (
                f"[ROUTER ERROR] No model available: {routing_result.reason}",
                routing_result,
            )

        # Try primary selection
        t0 = time.perf_counter()
        try:
            response = inference_fn(
                routing_result.provider or "",
                routing_result.model_id  or "",
                prompt,
            )
            latency = time.perf_counter() - t0
            self._perf_store.record_outcome(
                routing_result.provider or "",
                routing_result.model_id  or "",
                success   = True,
                latency_s = latency,
            )
            return response, routing_result

        except Exception as primary_exc:
            latency = time.perf_counter() - t0
            self._perf_store.record_outcome(
                routing_result.provider or "",
                routing_result.model_id  or "",
                success        = False,
                latency_s      = latency,
                error_category = self._classify_exception(primary_exc),
            )
            _log.warning(
                "[ROUTER] Primary %s/%s failed: %s — trying fallbacks",
                routing_result.provider, routing_result.model_id, primary_exc,
            )

        # Try fallbacks
        seen: set = {(routing_result.provider, routing_result.model_id)}
        attempts = 0

        for candidate in routing_result.fallback_candidates:
            if attempts >= request.max_fallback_attempts:
                break
            if (candidate.provider, candidate.model_id) in seen:
                continue  # no duplicates
            seen.add((candidate.provider, candidate.model_id))
            attempts += 1
            self._increment_stat("fallback_count")

            t0 = time.perf_counter()
            try:
                response = inference_fn(candidate.provider, candidate.model_id, prompt)
                latency  = time.perf_counter() - t0
                self._perf_store.record_outcome(
                    candidate.provider, candidate.model_id,
                    success=True, latency_s=latency,
                )
                self._increment_stat("fallback_success_count")
                _log.info("[ROUTER] Fallback succeeded: %s/%s", candidate.provider, candidate.model_id)
                return response, routing_result

            except Exception as fb_exc:
                latency = time.perf_counter() - t0
                self._perf_store.record_outcome(
                    candidate.provider, candidate.model_id,
                    success=False, latency_s=latency,
                    error_category=self._classify_exception(fb_exc),
                )
                _log.warning(
                    "[ROUTER] Fallback %s/%s also failed: %s",
                    candidate.provider, candidate.model_id, fb_exc,
                )

        return (
            f"[ROUTER ERROR] All routing attempts failed for: {request.request_id}",
            ModelRoutingResult.failure(
                reason            = "All candidates exhausted",
                request_id        = request.request_id,
                routing_latency_s = routing_result.routing_latency_s,
                policy_name       = self._policy.name,
            ),
        )

    def explain_routing(self, request: ModelRoutingRequest) -> str:
        """Return a detailed step-by-step explanation of the routing decision."""
        candidates = self._get_candidates()
        return self._policy.explain(
            candidates         = candidates,
            request            = request,
            provider_instances = self._provider_instances,
            provider_manager   = self._provider_manager,
        )

    def get_routing_stats(self) -> Dict[str, Any]:
        """Return a copy of the accumulated routing statistics."""
        with self._stats_lock:
            return dict(self._stats)

    def update_provider_instances(self, provider_instances: Dict[str, Any]) -> None:
        """Update the provider instances dict (e.g. after provider discovery)."""
        self._provider_instances = dict(provider_instances)

    # ── Internal implementation ───────────────────────────────────────────────

    def _route_impl(
        self,
        request: ModelRoutingRequest,
        t_start: float,
    ) -> ModelRoutingResult:
        """Core routing logic — called by route()."""
        candidates = self._get_candidates()

        if not candidates:
            elapsed = time.perf_counter() - t_start
            self._increment_stat("no_candidate_count")
            return ModelRoutingResult.failure(
                reason            = "No models registered in ModelRegistry",
                request_id        = request.request_id,
                routing_latency_s = elapsed,
                policy_name       = self._policy.name,
            )

        passed, rejected = self._policy.rank(
            candidates         = candidates,
            request            = request,
            provider_instances = self._provider_instances,
            provider_manager   = self._provider_manager,
        )

        elapsed = time.perf_counter() - t_start

        if not passed:
            for r in rejected:
                self._increment_key_stat("rejection_reason_counts", r.rejection_reason[:40])
            self._increment_stat("no_candidate_count")
            first_reason = rejected[0].rejection_reason if rejected else "no models"
            return ModelRoutingResult.failure(
                reason              = (
                    f"All {len(rejected)} model(s) rejected by hard filters. "
                    f"First reason: {first_reason}"
                ),
                request_id          = request.request_id,
                routing_latency_s   = elapsed,
                rejected_candidates = tuple(rejected),
                policy_name         = self._policy.name,
            )

        # Primary = highest-scoring
        primary  = passed[0]
        max_fb   = min(request.max_fallback_attempts, len(passed) - 1)
        fallbacks = tuple(
            passed[i + 1].to_fallback(rank=i + 1)
            for i in range(max_fb)
        )

        reason = (
            f"Selected {primary.descriptor.provider}/{primary.descriptor.model_id} "
            f"score={primary.final_score:.2f} "
            f"(cap={primary.capability_score:.2f} "
            f"health={primary.health_score:.2f} "
            f"prio={primary.priority_score:.2f} "
            f"rel={primary.reliability_score:.2f})"
        )

        return ModelRoutingResult(
            success              = True,
            provider             = primary.descriptor.provider,
            model_id             = primary.descriptor.model_id,
            descriptor           = primary.descriptor,
            score                = primary.final_score,
            reason               = reason,
            fallback_candidates  = fallbacks,
            rejected_candidates  = tuple(rejected),
            policy_name          = self._policy.name,
            routing_latency_s    = elapsed,
            request_id           = request.request_id,
        )

    def _get_candidates(self) -> list:
        """Get all enabled model descriptors from the registry."""
        try:
            return self._registry.list_models(enabled_only=True)
        except Exception as exc:
            _log.error("[ROUTER] Failed to list models from registry: %s", exc)
            return []

    @staticmethod
    def _classify_exception(exc: Exception) -> Optional[Any]:
        """Map an inference exception to a ProviderErrorCategory if possible."""
        try:
            from core.providers.base import LLMProviderError
            if isinstance(exc, LLMProviderError):
                return exc.category
        except Exception:
            pass
        try:
            from core.providers.base import ProviderErrorCategory
            return ProviderErrorCategory.UNKNOWN_ERROR
        except Exception:
            return None

    # ── Statistics helpers ────────────────────────────────────────────────────

    def _increment_stat(self, key: str, delta: int = 1) -> None:
        with self._stats_lock:
            self._stats[key] = self._stats.get(key, 0) + delta

    def _increment_key_stat(self, counter: str, key: str, delta: int = 1) -> None:
        with self._stats_lock:
            d = self._stats.setdefault(counter, {})
            d[key] = d.get(key, 0) + delta

    def _update_latency_ewma(self, latency_s: float, decay: float = 0.9) -> None:
        with self._stats_lock:
            old = self._stats.get("routing_latency_ewma", 0.0)
            self._stats["routing_latency_ewma"] = decay * old + (1 - decay) * latency_s

    def __repr__(self) -> str:
        with self._stats_lock:
            n = self._stats.get("total_routing_requests", 0)
        return f"<ModelRouter requests={n} policy={self._policy.name!r}>"
