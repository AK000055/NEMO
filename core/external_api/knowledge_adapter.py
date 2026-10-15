"""
core/external_api/knowledge_adapter.py
========================================
NEMO Phase 22E — External API Knowledge Adapter

Implements the KnowledgeSource.API adapter for NEMO's KnowledgeEngine.
Allows the knowledge pipeline to discover external API capabilities as
evidence items, following the BaseAdapter contract exactly.

DESIGN PRINCIPLES:
  - acquire() ONLY performs capability discovery — it NEVER executes API calls
  - Returns EvidenceItems with state=RAW describing discovered operations
  - API_DISCOVERY_NEVER_EXECUTES = True is enforced here
  - Credentials NEVER appear in EvidenceItem content or metadata
  - Ambiguous matches are reported in metadata, not silently resolved
  - Returns [] on any error (BaseAdapter contract)
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.external_api.capability_resolver import CapabilityResolver
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    CapabilityResolutionResult,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult
from core.external_api.registry import ApiCatalogRecord, ApiCatalogRegistry
from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.package import EvidenceItem, KnowledgeState
from core.knowledge.request import KnowledgeRequest

__all__ = ["ExternalApiAdapter", "API_DISCOVERY_NEVER_EXECUTES"]

_log = logging.getLogger("orbit.external_api.knowledge_adapter")

# =============================================================================
# Architectural Invariants
# =============================================================================

API_DISCOVERY_NEVER_EXECUTES: bool = True


# =============================================================================
# Helpers
# =============================================================================

def _candidate_catalog_id(candidate: CapabilityCandidate) -> str:
    if hasattr(candidate, "catalog_id") and getattr(candidate, "catalog_id"):
        return candidate.catalog_id
    if hasattr(candidate, "operation") and candidate.operation and candidate.operation.catalog_id:
        return candidate.operation.catalog_id
    if hasattr(candidate, "contract") and candidate.contract and candidate.contract.catalog_id:
        return candidate.contract.catalog_id
    return ""


def _candidate_evidence_trail(candidate: CapabilityCandidate) -> List[str]:
    if hasattr(candidate, "match_evidence") and getattr(candidate, "match_evidence"):
        return list(candidate.match_evidence)
    if hasattr(candidate, "evidence_trail") and getattr(candidate, "evidence_trail"):
        return list(candidate.evidence_trail)
    return []


# =============================================================================
# ExternalApiAdapter
# =============================================================================

class ExternalApiAdapter(BaseAdapter):
    """
    Acquisition adapter that discovers external API capabilities as EvidenceItems.

    Follows the BaseAdapter contract:
      - source_name = "api" (KnowledgeSource.API.value)
      - acquire() never raises, returns [] on any error
      - Returns EvidenceItems with state=KnowledgeState.RAW
      - Strictly performs discovery; NEVER executes HTTP requests or resolves secrets
    """

    source_name: str = KnowledgeSource.API.value  # "api"
    priority: int = 40  # runs after memory/context, before web
    supports_parallel: bool = True
    supports_recency: bool = False
    supports_citations: bool = True  # cites catalog_id / operation_id
    version: str = "22E.1"

    API_DISCOVERY_NEVER_EXECUTES: bool = True

    def __init__(
        self,
        catalog_registry: ApiCatalogRegistry,
        contract_registry: ContractRegistry,
        capability_resolver: Optional[CapabilityResolver] = None,
        policy_engine: Optional[ApiPolicyEngine] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(config=config)
        self._catalog_registry = catalog_registry
        self._contract_registry = contract_registry
        self._resolver = capability_resolver or CapabilityResolver()
        self._policy_engine = policy_engine

    def acquire(
        self,
        goal: str,
        runtime: Any = None,
        request: Optional[KnowledgeRequest] = None,
    ) -> List[EvidenceItem]:
        """
        Discover relevant external API capabilities for the goal.

        Process:
        1. Collect all validated contracts from ContractRegistry
        2. Run CapabilityResolver.resolve(goal, contracts) to find matching operations
        3. For each candidate, optionally evaluate policy (READ_ONLY, requires_confirmation, etc.)
        4. Convert each CapabilityCandidate into an EvidenceItem (state=RAW)
        5. Report ambiguity in EvidenceItem metadata if is_ambiguous=True
        6. Return [] if insufficient_evidence=True or any error

        CRITICAL:
        - Does NOT call ApiExecutionEngine
        - Does NOT make HTTP requests
        - Does NOT resolve credentials
        - Does NOT authorize operations
        - Returns EvidenceItems with state=RAW
        """
        if not self._enabled:
            return []

        if not goal or not isinstance(goal, str) or not goal.strip():
            return []

        self._log_acquire_start(goal)
        start_time = time.time()

        try:
            # 1. Collect validated contracts
            if self._contract_registry is None:
                self._log_acquire_done(0, (time.time() - start_time) * 1000)
                return []

            validated_contracts = self._contract_registry.all_validated()
            if not validated_contracts:
                self._log_acquire_done(0, (time.time() - start_time) * 1000)
                return []

            # 2. Resolve capability candidates
            resolution: CapabilityResolutionResult = self._resolver.resolve(
                query=goal,
                contracts=validated_contracts,
            )

            if resolution.insufficient_evidence or not resolution.candidates:
                self._log_acquire_done(0, (time.time() - start_time) * 1000)
                return []

            # 3 & 4. Process each candidate into an EvidenceItem
            evidence_items: List[EvidenceItem] = []
            for candidate in resolution.candidates:
                policy_result: Optional[ApiPolicyResult] = None
                catalog_id = _candidate_catalog_id(candidate)
                if self._policy_engine is not None:
                    try:
                        policy_result = self._policy_engine.evaluate(
                            operation=candidate.operation,
                            contract_validated=True,
                            capability_resolved=True,
                            catalog_id=catalog_id,
                            capability_candidate=candidate,
                        )
                    except Exception as pe:
                        _log.debug(
                            "[EXTERNAL_API_ADAPTER] Policy evaluation non-fatal error: %s",
                            pe,
                        )

                item = self._candidate_to_evidence(
                    candidate=candidate,
                    is_ambiguous=resolution.is_ambiguous,
                    policy_result=policy_result,
                )
                evidence_items.append(item)

            self._log_acquire_done(len(evidence_items), (time.time() - start_time) * 1000)
            return evidence_items

        except Exception as exc:
            self._log_error("acquire", exc)
            return []

    def _candidate_to_evidence(
        self,
        candidate: CapabilityCandidate,
        is_ambiguous: bool,
        policy_result: Optional[ApiPolicyResult] = None,
    ) -> EvidenceItem:
        """
        Convert a CapabilityCandidate to an EvidenceItem.

        content: human-readable description of the operation
        citation: "catalog:{catalog_id}/op:{operation_id}"
        confidence: from candidate.score (clamped to [0.0, 1.0])
        metadata keys (NO credentials):
          - catalog_id, operation_id, method, path
          - api_name (from catalog record if available)
          - requires_auth (bool — whether SecurityRequirements are non-empty)
          - policy_side_effect (from ApiPolicyEngine evaluation, if available)
          - requires_confirmation (from policy result)
          - ambiguous (bool)
          - evidence_trail (list of score rationale)
          - discovery_only: True (always — this is discovery, not execution)
        """
        catalog_id = _candidate_catalog_id(candidate)
        catalog_record: Optional[ApiCatalogRecord] = None
        if self._catalog_registry is not None and catalog_id:
            try:
                catalog_record = self._catalog_registry.get(catalog_id)
            except Exception:
                catalog_record = None

        api_name = catalog_record.name if catalog_record and catalog_record.name else catalog_id
        summary = candidate.operation.summary or candidate.operation.operation_id
        method = (candidate.operation.method or "GET").upper()
        path = candidate.operation.path or ""
        score = max(0.0, min(1.0, float(candidate.score)))

        content = (
            f"External API operation: {summary}\n"
            f"API: {api_name}\n"
            f"Method: {method} {path}\n"
            f"Confidence: {score:.0%}"
        )
        citation = f"catalog:{catalog_id}/op:{candidate.operation.operation_id}"
        title = f"API: {summary}"

        metadata: Dict[str, Any] = {
            "catalog_id": catalog_id,
            "operation_id": candidate.operation.operation_id,
            "method": method,
            "path": path,
            "api_name": api_name,
            "requires_auth": bool(candidate.operation.security),
            "policy_side_effect": policy_result.side_effect if policy_result else None,
            "requires_confirmation": policy_result.requires_confirmation if policy_result else False,
            "ambiguous": bool(is_ambiguous),
            "evidence_trail": _candidate_evidence_trail(candidate),
            "discovery_only": True,
        }

        return EvidenceItem(
            id=EvidenceItem.make_id(),
            source=KnowledgeSource.API,
            title=title,
            content=content,
            citation=citation,
            timestamp=time.time(),
            confidence=score,
            authority_score=0.85,
            recency_score=0.5,
            state=KnowledgeState.RAW,
            metadata=metadata,
        )

    def health_check(self) -> bool:
        """Lightweight health check verifying registries are configured."""
        return (
            self._enabled
            and self._catalog_registry is not None
            and self._contract_registry is not None
        )
