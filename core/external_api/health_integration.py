"""
core/external_api/health_integration.py
=========================================
NEMO Phase 22F — Health-Aware Execution Engine Wrapper

Wraps ApiExecutionEngine to automatically record health observations
after every execution. Does NOT bypass any security gate.

All execution still goes through ApiExecutionEngine.execute().
This wrapper only adds passive observation recording after results are received.

Also provides HealthAwareCapabilityService that extends ApiCapabilityService
with health-awareness for capability selection.

DESIGN:
  - HealthAwareExecutionEngine.execute() delegates to ApiExecutionEngine.execute()
    then calls health_tracker.record_execution_result(result)
  - Circuit breaker check is ADVISORY only — callers may still proceed
    through full ApiExecutionEngine pipeline
  - Does NOT modify authorization decisions
  - No network calls in this module
  - Thread-safe
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional

from core.external_api.api_capability_service import (
    ApiCapabilityResult,
    ApiCapabilityService,
    ApiDiscoveryResult,
)
from core.external_api.contract_models import CapabilityCandidate
from core.external_api.execution_engine import ApiExecutionEngine
from core.external_api.execution_models import (
    ApiExecutionRequest,
    ApiExecutionResult,
)
from core.external_api.health_models import (
    CircuitState,
    HealthState,
    LearningState,
)
from core.external_api.health_store import HealthStore
from core.external_api.health_tracker import ApiHealthTracker
from core.external_api.risk_classifier import SideEffectClass

log = logging.getLogger("orbit.external_api.health_integration")


# =============================================================================
# HealthAwareExecutionEngine
# =============================================================================

class HealthAwareExecutionEngine:
    """
    Thin wrapper that adds health tracking to ApiExecutionEngine.

    The wrapped engine is still THE authoritative execution path.
    This wrapper adds passive observation recording.
    Does not implement its own HTTP client.
    Does not bypass any authorization gate.
    """

    def __init__(
        self,
        execution_engine: ApiExecutionEngine,
        health_tracker: ApiHealthTracker,
        health_store: Optional[HealthStore] = None,
        auto_persist_after: int = 10,  # persist every N observations
    ) -> None:
        self._execution_engine = execution_engine
        self._health_tracker = health_tracker
        self._health_store = health_store
        self._auto_persist_after = auto_persist_after
        self._observation_count = 0
        self._lock = threading.Lock()

    def execute(self, request: ApiExecutionRequest) -> ApiExecutionResult:
        """
        Execute via ApiExecutionEngine, then record health observation.
        Returns the ApiExecutionResult unchanged.
        Health recording failure never affects execution result.
        """
        result = self._execution_engine.execute(request)
        try:
            self._health_tracker.record_execution_result(result)
            with self._lock:
                self._observation_count += 1
                should_persist = (
                    self._health_store is not None
                    and self._auto_persist_after > 0
                    and self._observation_count % self._auto_persist_after == 0
                )
            if should_persist:
                self.force_persist()
        except Exception as exc:
            log.warning("[HEALTH_INTEGRATION] Failed to record health observation: %s", exc)

        return result

    def get_health_summary(self, catalog_id: str) -> Dict[str, Any]:
        """Return health summary for a catalog_id. Safe for logging."""
        record = self._health_tracker.get_api_health(catalog_id)
        if record is None:
            return {
                "catalog_id": catalog_id,
                "health_state": HealthState.UNKNOWN.value,
                "learning_state": LearningState.INSUFFICIENT_EVIDENCE.value,
                "circuit_state": CircuitState.CLOSED.value,
                "total_observations": 0,
                "consecutive_failures": 0,
                "is_circuit_open": False,
                "reliability": None,
            }

        return {
            "catalog_id": record.catalog_id,
            "health_state": record.health_state.value,
            "learning_state": record.learning_state.value,
            "circuit_state": record.circuit_state.value,
            "total_observations": record.total_observations,
            "consecutive_failures": record.consecutive_failures,
            "is_circuit_open": self._health_tracker.is_circuit_open(catalog_id),
            "reliability": record.reliability.to_dict() if record.reliability else None,
        }

    def is_circuit_advisory_open(self, catalog_id: str) -> bool:
        """
        Advisory circuit check.
        Returns True if circuit is OPEN.
        IMPORTANT: this is ADVISORY — caller must still use ApiExecutionEngine.
        Does NOT bypass authorization.
        """
        return self._health_tracker.is_circuit_open(catalog_id)

    def force_persist(self) -> bool:
        """Force persistence of current health state."""
        if not self._health_store:
            return False
        try:
            api_records, op_records = self._health_tracker.get_all_records()
            return self._health_store.save(api_records, op_records)
        except Exception as exc:
            log.warning("[HEALTH_INTEGRATION] Failed to persist health store: %s", exc)
            return False


# =============================================================================
# HealthAwareCapabilityService
# =============================================================================

class HealthAwareCapabilityService:
    """
    Extends ApiCapabilityService with health-awareness for capability selection.

    Delegates all execution and resolution to ApiCapabilityService.
    Does not modify security policies or authorization rules.
    """

    def __init__(
        self,
        capability_service: ApiCapabilityService,
        health_tracker: ApiHealthTracker,
    ) -> None:
        self._capability_service = capability_service
        self._health_tracker = health_tracker

    def discover(
        self,
        goal: str,
        catalog_ids: Optional[List[str]] = None,
        *args,
        **kwargs,
    ) -> ApiDiscoveryResult:
        """
        Discover capabilities and rank healthy candidates higher.
        """
        if hasattr(self._capability_service, "discover"):
            discovery = self._capability_service.discover(goal=goal, catalog_ids=catalog_ids, *args, **kwargs)
        elif hasattr(self._capability_service, "discover_capabilities"):
            discovery = self._capability_service.discover_capabilities(goal=goal, *args, **kwargs)
        else:
            raise AttributeError("Wrapped capability service has no discover method")

        return self._rank_discovery_candidates(discovery)

    def discover_capabilities(
        self,
        goal: str,
        *args,
        **kwargs,
    ) -> ApiDiscoveryResult:
        """Alias for discover()."""
        if hasattr(self._capability_service, "discover_capabilities"):
            discovery = self._capability_service.discover_capabilities(goal=goal, *args, **kwargs)
        else:
            discovery = self.discover(goal=goal, *args, **kwargs)
            return discovery

        return self._rank_discovery_candidates(discovery)

    def _rank_discovery_candidates(self, discovery: ApiDiscoveryResult) -> ApiDiscoveryResult:
        if not discovery.candidates:
            return discovery

        # Rank candidates taking health state into account
        def health_penalty(c: CapabilityCandidate) -> int:
            cid = ""
            if hasattr(c, "catalog_id") and getattr(c, "catalog_id"):
                cid = c.catalog_id
            elif hasattr(c, "operation") and c.operation and c.operation.catalog_id:
                cid = c.operation.catalog_id

            if not cid:
                return 0

            # Circuit open or unavailable penalty
            if self._health_tracker.is_circuit_open(cid):
                return 3

            rec = self._health_tracker.get_api_health(cid)
            if rec and rec.health_state in (HealthState.UNAVAILABLE, HealthState.QUARANTINED):
                return 2
            if rec and rec.health_state == HealthState.DEGRADED:
                return 1
            return 0

        sorted_candidates = sorted(discovery.candidates, key=health_penalty)
        top = sorted_candidates[0] if sorted_candidates else None

        return ApiDiscoveryResult(
            goal=discovery.goal,
            candidates=sorted_candidates,
            is_ambiguous=discovery.is_ambiguous,
            insufficient_evidence=discovery.insufficient_evidence,
            top_candidate=top,
            policy_results=discovery.policy_results,
        )

    def execute_capability(
        self,
        candidate: CapabilityCandidate,
        base_url: str,
        path_params: Optional[Dict[str, str]] = None,
        query_params: Optional[Dict[str, Any]] = None,
        body: Optional[Any] = None,
        credential_ref_name: Optional[str] = None,
        binding_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> ApiCapabilityResult:
        """
        Execute discovered capability and record health observation.
        """
        result = self._capability_service.execute_capability(
            candidate=candidate,
            base_url=base_url,
            path_params=path_params,
            query_params=query_params,
            body=body,
            credential_ref_name=credential_ref_name,
            binding_id=binding_id,
            correlation_id=correlation_id,
        )

        if result.execution_result is not None:
            try:
                self._health_tracker.record_execution_result(result.execution_result)
            except Exception as exc:
                log.warning("[HEALTH_CAPABILITY] Health recording failed: %s", exc)

        return result

    def prepare_confirmation(self, *args, **kwargs):
        """Delegate to wrapped capability service."""
        return self._capability_service.prepare_confirmation(*args, **kwargs)

    def explain_capability(self, *args, **kwargs):
        """Delegate to wrapped capability service."""
        return self._capability_service.explain_capability(*args, **kwargs)
