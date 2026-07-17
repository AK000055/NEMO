"""
ORBIT — core/model_routing/policy.py
======================================
SelectionPolicy — deterministic model selection via hard filters + scoring + tie-breaking.

Design rules
------------
* No LLM used to choose models.
* Hard constraints applied BEFORE scoring — they cannot be bypassed by score.
* Tie-breaking is deterministic and stable (no random elements).
* No provider-specific branching in filters or scoring.
* All scoring weights are configurable via the weights dict.

Scoring formula
---------------
    final_score = (
        capability_score     * w["capability"]       # 100.0 default
      + health_score         * w["provider_health"]  # 30.0
      + priority_score       * w["priority"]         # 20.0
      + preference_score     * w["preference"]       # 25.0
      + reliability_score    * w["reliability"]      # 20.0
      + latency_score        * w["latency"]          # 10.0
      + cost_score           * w["cost"]             # 5.0
      - degradation_penalty                          # 10.0 if DEGRADED
    )

Tie-breaking (in order)
-----------------------
    1. Higher final score (descending)
    2. Stable (not experimental) preferred
    3. Lower descriptor.priority value (1 = best)
    4. Provider name lexical order
    5. Model ID lexical order
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from core.models.registry import ModelRegistry
    from core.provider_manager import ProviderManager

from core.models.capabilities import ModelCapability
from core.models.descriptor import ModelDescriptor
from core.model_routing.request import ModelRoutingRequest
from core.model_routing.result import FallbackCandidate, RejectedCandidate
from core.model_routing.reliability import ModelPerformanceStore
from core.model_routing.eligibility import ProviderEligibilityAdapter, EligibilityStatus

_log = logging.getLogger("orbit.model_routing.policy")

# ── Default scoring weights ───────────────────────────────────────────────────
DEFAULT_WEIGHTS: Dict[str, float] = {
    "capability":      100.0,
    "provider_health":  30.0,
    "priority":         20.0,
    "preference":       25.0,
    "reliability":      20.0,
    "latency":          10.0,
    "cost":              5.0,
}

_DEGRADATION_PENALTY      = 10.0
_PROVIDER_PREFERENCE_BONUS = 15.0
_MODEL_PREFERENCE_BONUS    = 25.0
_PRIVACY_OFFLINE_BONUS     = 5.0

# Known offline providers (from ProviderCapability.offline in provider_manager.py)
_OFFLINE_PROVIDERS = frozenset({"ollama"})

# Known provider cost ratings (mirrors ProviderCapability.cost in provider_manager.py)
_PROVIDER_COST: Dict[str, float] = {
    "gemini": 0.0,
    "nvidia": 0.1,
    "openai": 0.7,
    "claude": 0.6,
    "ollama": 0.0,
}

# Baseline health estimates (used when ProviderManager is not available)
_PROVIDER_HEALTH_FALLBACK: Dict[str, float] = {
    "gemini": 0.92,
    "nvidia": 0.90,
    "openai": 0.93,
    "claude": 0.91,
    "ollama": 0.75,
}


@dataclass
class ScoredCandidate:
    """Internal: a model descriptor with its computed routing score."""
    descriptor:          ModelDescriptor
    final_score:         float
    capability_score:    float
    health_score:        float
    priority_score:      float
    preference_score:    float
    reliability_score:   float
    latency_score:       float
    cost_score:          float
    degradation_penalty: float
    eligibility:         EligibilityStatus

    def to_fallback(self, rank: int) -> FallbackCandidate:
        return FallbackCandidate(
            provider = self.descriptor.provider,
            model_id = self.descriptor.model_id,
            score    = self.final_score,
            rank     = rank,
        )


class SelectionPolicy:
    """
    Deterministic model selection policy.

    Parameters
    ----------
    weights : dict, optional
        Override default scoring weights. Missing keys use DEFAULT_WEIGHTS.
    name : str
        Policy name reported in routing results.
    eligibility_adapter : ProviderEligibilityAdapter, optional
    performance_store : ModelPerformanceStore, optional
    """

    def __init__(
        self,
        weights:             Optional[Dict[str, float]] = None,
        name:                str                        = "default",
        eligibility_adapter: Optional[ProviderEligibilityAdapter] = None,
        performance_store:   Optional[ModelPerformanceStore]       = None,
    ) -> None:
        self._weights = dict(DEFAULT_WEIGHTS)
        if weights:
            for k, v in weights.items():
                if k in self._weights and isinstance(v, (int, float)) and v >= 0:
                    self._weights[k] = float(v)
                else:
                    _log.warning("[POLICY] Unknown or invalid weight %r=%r — ignored.", k, v)
        self.name         = name
        self._eligibility = eligibility_adapter or ProviderEligibilityAdapter()
        self._perf_store  = performance_store

    # ── Public API ────────────────────────────────────────────────────────────

    def rank(
        self,
        candidates:         List[ModelDescriptor],
        request:            ModelRoutingRequest,
        provider_instances: Dict[str, Any],
        provider_manager:   Optional[Any] = None,
    ) -> Tuple[List[ScoredCandidate], List[RejectedCandidate]]:
        """
        Filter and rank candidates for a routing request.

        Returns:
            (ranked_passed, rejected)
            ranked_passed: highest scoring first.
            rejected: candidates rejected by hard filters.
        """
        passed:   List[ScoredCandidate]   = []
        rejected: List[RejectedCandidate] = []

        eligibility_map = self._eligibility.batch_eligibility(provider_instances)

        for desc in candidates:
            rejection_reason = self._apply_hard_filters(desc, request, eligibility_map)
            if rejection_reason is not None:
                rejected.append(RejectedCandidate(
                    provider         = desc.provider,
                    model_id         = desc.model_id,
                    rejection_reason = rejection_reason,
                ))
                continue
            scored = self._score(desc, request, eligibility_map, provider_manager)
            passed.append(scored)

        passed.sort(key=self._sort_key)
        return passed, rejected

    def explain(
        self,
        candidates:         List[ModelDescriptor],
        request:            ModelRoutingRequest,
        provider_instances: Dict[str, Any],
        provider_manager:   Optional[Any] = None,
    ) -> str:
        """Return a multi-line human-readable explanation of the routing decision."""
        passed, rejected = self.rank(candidates, request, provider_instances, provider_manager)
        lines = ["=" * 60, "Model Routing Explanation", "=" * 60]

        lines.append("\nRequest:")
        lines.append(f"  required capabilities : {[c.name for c in request.required_capabilities]}")
        lines.append(f"  preferred capabilities: {[c.name for c in request.preferred_capabilities]}")
        lines.append(f"  offline_required      : {request.offline_required}")
        lines.append(f"  privacy_sensitive     : {request.privacy_sensitive}")
        lines.append(f"  min_context_window    : {request.minimum_context_window}")
        lines.append(f"  requires_tools        : {request.requires_tools}")
        lines.append(f"  requires_structured   : {request.requires_structured_output}")

        lines.append(f"\nRejected ({len(rejected)} models):")
        for r in rejected:
            lines.append(f"  ✗ {r.provider}/{r.model_id}: {r.rejection_reason}")

        lines.append(f"\nEligible and Ranked ({len(passed)} models):")
        for i, sc in enumerate(passed):
            penalty_str = f" penalty={sc.degradation_penalty:.1f}" if sc.degradation_penalty > 0 else ""
            lines.append(
                f"  {i+1}. {sc.descriptor.provider}/{sc.descriptor.model_id} "
                f"score={sc.final_score:.2f} "
                f"(cap={sc.capability_score:.2f} "
                f"health={sc.health_score:.2f} "
                f"prio={sc.priority_score:.2f} "
                f"pref={sc.preference_score:.2f} "
                f"rel={sc.reliability_score:.2f} "
                f"lat={sc.latency_score:.2f} "
                f"cost={sc.cost_score:.2f}"
                + penalty_str + ")"
            )

        if passed:
            w = passed[0].descriptor
            lines.append(f"\n→ SELECTED: {w.provider}/{w.model_id}")
        else:
            lines.append("\n→ FAILED: No eligible candidates.")

        return "\n".join(lines)

    # ── Hard filters ──────────────────────────────────────────────────────────

    def _apply_hard_filters(
        self,
        desc:            ModelDescriptor,
        request:         ModelRoutingRequest,
        eligibility_map: Dict[str, EligibilityStatus],
    ) -> Optional[str]:
        """
        Apply all hard filters. Return rejection reason string or None if passed.
        First failure short-circuits.
        """
        # 1. Model must be enabled
        if not desc.enabled:
            return "Model is disabled"

        # 2. Experimental filter
        if desc.experimental and not request.allow_experimental:
            return "Experimental model excluded (allow_experimental=False)"

        # 3. Provider eligibility
        eligibility = eligibility_map.get(desc.provider, EligibilityStatus.EXCLUDED_UNAVAILABLE)
        if eligibility.is_excluded():
            if eligibility == EligibilityStatus.EXCLUDED_RATE_LIMITED:
                return "Provider is rate-limited"
            elif eligibility == EligibilityStatus.EXCLUDED_QUOTA:
                return "Provider quota exhausted"
            else:
                return "Provider is unavailable"

        # 4. Excluded providers
        if desc.provider in request.excluded_providers:
            return f"Provider {desc.provider!r} is in excluded_providers"

        # 5. Excluded models
        if desc.model_id in request.excluded_models:
            return f"Model {desc.model_id!r} is in excluded_models"

        # 6. Required capabilities
        missing_caps = request.required_capabilities - desc.capabilities
        if missing_caps:
            names = [c.name for c in missing_caps]
            return f"Missing required capabilities: {names}"

        # 7. Excluded capabilities (models with ANY excluded cap are removed)
        if request.excluded_capabilities:
            present_excluded = request.excluded_capabilities & desc.capabilities
            if present_excluded:
                names = [c.name for c in present_excluded]
                return f"Has excluded capabilities: {names}"

        # 8. Required modalities
        if request.required_modalities:
            missing_mod = request.required_modalities - desc.modalities_in
            if missing_mod:
                return f"Missing required modalities: {sorted(missing_mod)}"

        # 9. Tool support
        if request.requires_tools and not desc.supports_tools:
            return "Model does not support tool calling"

        # 10. Structured output
        if request.requires_structured_output and not desc.supports_structured_output:
            return "Model does not support structured output"

        # 11. Context window
        if request.minimum_context_window is not None:
            if desc.context_window is None or desc.context_window < request.minimum_context_window:
                return (
                    f"Context window {desc.context_window} < "
                    f"minimum {request.minimum_context_window}"
                )

        # 12. Offline constraint (hard — cannot be bypassed by scoring)
        if request.offline_required and desc.provider not in _OFFLINE_PROVIDERS:
            return f"offline_required=True but {desc.provider!r} is a cloud provider"

        return None  # All filters passed

    # ── Scoring ───────────────────────────────────────────────────────────────

    def _score(
        self,
        desc:             ModelDescriptor,
        request:          ModelRoutingRequest,
        eligibility_map:  Dict[str, EligibilityStatus],
        provider_manager: Optional[Any],
    ) -> ScoredCandidate:
        """Compute composite score for a candidate that passed all hard filters."""
        w = self._weights
        eligibility = eligibility_map.get(desc.provider, EligibilityStatus.ELIGIBLE)

        # 1. Capability score: fraction of preferred_capabilities satisfied [0, 1]
        if request.preferred_capabilities:
            matched = request.preferred_capabilities & desc.capabilities
            cap_score = len(matched) / len(request.preferred_capabilities)
        else:
            cap_score = min(1.0, len(desc.capabilities) / 10.0)

        # 2. Provider health score [0, 1]
        health_score = self._get_health_score(desc.provider, provider_manager)

        # 3. Priority score: lower priority number = better
        priority_score = 1.0 - (max(0, desc.priority - 1) / 10)

        # 4. Preference score
        pref_score = 0.0
        pref_weight = w.get("preference", 1.0) or 1.0
        if desc.provider in request.preferred_providers:
            pref_score += _PROVIDER_PREFERENCE_BONUS / pref_weight
        if desc.model_id in request.preferred_models:
            pref_score += _MODEL_PREFERENCE_BONUS / pref_weight
        if request.privacy_sensitive and desc.provider in _OFFLINE_PROVIDERS:
            pref_score += _PRIVACY_OFFLINE_BONUS / pref_weight
        pref_score = min(1.0, pref_score)

        # 5. Reliability score from ModelPerformanceStore [0, 1]
        rel_score = (
            self._perf_store.get_reliability_score(desc.provider, desc.model_id)
            if self._perf_store is not None
            else 0.7  # cold start neutral
        )

        # 6. Latency score: use provider-level estimate
        lat_score = self._get_latency_score(desc.provider, provider_manager)

        # 7. Cost score: cheaper = higher score
        provider_cost = _PROVIDER_COST.get(desc.provider, 0.5)
        cost_score = 1.0 - provider_cost

        # Degradation penalty
        degradation = _DEGRADATION_PENALTY if eligibility == EligibilityStatus.ELIGIBLE_DEGRADED else 0.0

        # Weighted composite
        final = (
            cap_score      * w["capability"]
          + health_score   * w["provider_health"]
          + priority_score * w["priority"]
          + pref_score     * w["preference"]
          + rel_score      * w["reliability"]
          + lat_score      * w["latency"]
          + cost_score     * w["cost"]
          - degradation
        )
        final = round(max(0.0, final), 4)

        return ScoredCandidate(
            descriptor          = desc,
            final_score         = final,
            capability_score    = round(cap_score, 4),
            health_score        = round(health_score, 4),
            priority_score      = round(priority_score, 4),
            preference_score    = round(pref_score, 4),
            reliability_score   = round(rel_score, 4),
            latency_score       = round(lat_score, 4),
            cost_score          = round(cost_score, 4),
            degradation_penalty = degradation,
            eligibility         = eligibility,
        )

    def _get_health_score(self, provider_name: str, provider_manager: Optional[Any]) -> float:
        """Get health score for a provider from ProviderManager or fallback."""
        if provider_manager is not None:
            try:
                health = provider_manager.get_health(provider_name)
                if health is not None:
                    return max(0.0, 1.0 - health.failure_rate * 2)
            except Exception:
                pass
        return _PROVIDER_HEALTH_FALLBACK.get(provider_name, 0.8)

    def _get_latency_score(self, provider_name: str, provider_manager: Optional[Any]) -> float:
        """Get latency score from ProviderManager (0 ms→1.0, 2000 ms→0.0)."""
        if provider_manager is not None:
            try:
                health = provider_manager.get_health(provider_name)
                if health is not None:
                    lat_ms = health.recent_avg_latency_s * 1000
                    return max(0.0, 1.0 - lat_ms / 2000.0)
            except Exception:
                pass
        return 0.8  # neutral fallback

    @staticmethod
    def _sort_key(sc: ScoredCandidate) -> Tuple:
        """
        Stable tie-breaking sort key:
        1. Higher final_score (negated for descending)
        2. Stable (not experimental) preferred — False < True
        3. Lower priority value (1 = best)
        4. Provider name lexical
        5. Model ID lexical
        """
        return (
            -sc.final_score,
            sc.descriptor.experimental,
            sc.descriptor.priority,
            sc.descriptor.provider,
            sc.descriptor.model_id,
        )
