"""
core/external_api/api_capability_service.py
=============================================
NEMO Phase 22E — External API Capability Service

Provides a unified service layer for external API capability operations:
1. Discovery: find matching API operations for a goal
2. Policy evaluation: assess risk before execution
3. Execution delegation: delegate to ApiExecutionEngine (THE authoritative engine)
4. Result packaging: wrap execution results for planning/conversation layers

This is the PRIMARY integration point for UniversalDesktopAgent and 
other NEMO components that need external API capabilities.

SECURITY INVARIANTS:
  - All HTTP execution goes through ApiExecutionEngine.execute() ONLY
  - No direct HTTP calls anywhere in this file
  - Policy denial is never overridden
  - Credentials never enter LLM, planning, or audit context
  - Discovery never triggers execution
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.external_api.capability_resolver import CapabilityResolver
from core.external_api.confirmation_binding import (
    ConfirmationRequest,
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    CapabilityResolutionResult,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.credential_manager import CredentialManager
from core.external_api.execution_engine import ApiExecutionEngine
from core.external_api.execution_models import (
    API_DISCOVERY_NEVER_EXECUTES,
    ApiExecutionRequest,
    ApiExecutionResult,
    ExecutionOutcome,
)
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult
from core.external_api.registry import ApiCatalogRegistry

__all__ = [
    "ApiDiscoveryResult",
    "ApiCapabilityResult",
    "ApiCapabilityService",
]

_log = logging.getLogger("orbit.external_api.capability_service")


# =============================================================================
# Candidate Field Extractors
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
# Discovery & Capability Result Dataclasses
# =============================================================================

@dataclass
class ApiDiscoveryResult:
    """
    Result of an API capability discovery query.
    Never contains secret credentials.
    """

    goal: str
    candidates: List[CapabilityCandidate]  # ranked, threshold-filtered
    is_ambiguous: bool
    insufficient_evidence: bool
    top_candidate: Optional[CapabilityCandidate]  # None if insufficient_evidence
    policy_results: Dict[str, ApiPolicyResult] = field(default_factory=dict)  # keyed by operation_id

    def to_dict(self) -> Dict[str, Any]:
        """Safe serialization containing no secret values."""
        return {
            "goal": self.goal,
            "candidate_count": len(self.candidates),
            "candidates": [
                {
                    "operation_id": c.operation.operation_id,
                    "catalog_id": _candidate_catalog_id(c),
                    "method": c.operation.method.upper(),
                    "path": c.operation.path,
                    "summary": c.operation.summary,
                    "score": round(float(c.score), 4),
                    "confidence": c.confidence.value,
                    "evidence_trail": _candidate_evidence_trail(c),
                }
                for c in self.candidates
            ],
            "is_ambiguous": self.is_ambiguous,
            "insufficient_evidence": self.insufficient_evidence,
            "top_candidate": {
                "operation_id": self.top_candidate.operation.operation_id,
                "catalog_id": _candidate_catalog_id(self.top_candidate),
                "method": self.top_candidate.operation.method.upper(),
                "path": self.top_candidate.operation.path,
                "summary": self.top_candidate.operation.summary,
                "score": round(float(self.top_candidate.score), 4),
            } if self.top_candidate else None,
            "policy_results": {
                op_id: pol.to_dict() for op_id, pol in self.policy_results.items()
            },
        }


@dataclass
class ApiCapabilityResult:
    """
    Result of an external API operation execution attempt.
    Credentials NEVER appear in any field.
    """

    discovery: ApiDiscoveryResult
    execution_result: Optional[ApiExecutionResult]  # None if not executed
    executed: bool
    outcome_summary: str  # human-readable, safe
    requires_confirmation: bool  # True if confirmation_store binding created
    confirmation_binding_id: Optional[str] = None  # for the planning layer to surface

    def to_dict(self) -> Dict[str, Any]:
        return {
            "executed": self.executed,
            "outcome_summary": self.outcome_summary,
            "requires_confirmation": self.requires_confirmation,
            "confirmation_binding_id": self.confirmation_binding_id,
            "discovery": self.discovery.to_dict(),
            "execution_result": self.execution_result.to_dict() if self.execution_result else None,
        }


# =============================================================================
# ApiCapabilityService
# =============================================================================

class ApiCapabilityService:
    """
    Central coordination service for Phase 22E external API integration.

    Creates discovery results and delegates execution to ApiExecutionEngine.
    Does not implement HTTP itself.
    """

    def __init__(
        self,
        execution_engine: ApiExecutionEngine,
        catalog_registry: ApiCatalogRegistry,
        contract_registry: ContractRegistry,
        policy_engine: ApiPolicyEngine,
        confirmation_store: ConfirmationStore,
        credential_manager: CredentialManager,
        capability_resolver: Optional[CapabilityResolver] = None,
    ) -> None:
        self._execution_engine = execution_engine
        self._catalog_registry = catalog_registry
        self._contract_registry = contract_registry
        self._policy_engine = policy_engine
        self._confirmation_store = confirmation_store
        self._credential_manager = credential_manager
        self._resolver = capability_resolver or CapabilityResolver()

    def discover(
        self,
        goal: str,
        catalog_ids: Optional[List[str]] = None,
    ) -> ApiDiscoveryResult:
        """
        Discover API capabilities matching a goal.
        NEVER triggers execution.
        """
        if not goal or not isinstance(goal, str) or not goal.strip():
            return ApiDiscoveryResult(
                goal=goal or "",
                candidates=[],
                is_ambiguous=False,
                insufficient_evidence=True,
                top_candidate=None,
                policy_results={},
            )

        # Collect validated contracts
        contracts: List[ApiContractRecord] = []
        if catalog_ids is not None:
            for cid in catalog_ids:
                contracts.extend(self._contract_registry.validated_for_catalog(cid))
        else:
            contracts = self._contract_registry.all_validated()

        if not contracts:
            return ApiDiscoveryResult(
                goal=goal,
                candidates=[],
                is_ambiguous=False,
                insufficient_evidence=True,
                top_candidate=None,
                policy_results={},
            )

        # Resolve query
        resolution: CapabilityResolutionResult = self._resolver.resolve(
            query=goal,
            contracts=contracts,
        )

        if resolution.insufficient_evidence or not resolution.candidates:
            return ApiDiscoveryResult(
                goal=goal,
                candidates=[],
                is_ambiguous=resolution.is_ambiguous,
                insufficient_evidence=True,
                top_candidate=None,
                policy_results={},
            )

        # Evaluate policy for each candidate
        policy_results: Dict[str, ApiPolicyResult] = {}
        for candidate in resolution.candidates:
            cid = _candidate_catalog_id(candidate)
            try:
                pol = self._policy_engine.evaluate(
                    operation=candidate.operation,
                    contract_validated=True,
                    capability_resolved=True,
                    catalog_id=cid,
                    capability_candidate=candidate,
                )
                policy_results[candidate.operation.operation_id] = pol
            except Exception as pe:
                _log.warning(
                    "[API_CAPABILITY_SERVICE] Policy evaluation failed for %r: %s",
                    candidate.operation.operation_id, pe,
                )

        top_candidate = resolution.candidates[0] if resolution.candidates else None

        return ApiDiscoveryResult(
            goal=goal,
            candidates=resolution.candidates,
            is_ambiguous=resolution.is_ambiguous,
            insufficient_evidence=resolution.insufficient_evidence,
            top_candidate=top_candidate,
            policy_results=policy_results,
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
        Execute a discovered capability through ApiExecutionEngine.

        This is the ONLY path to execution — delegates to ApiExecutionEngine.execute().
        Never implements its own HTTP.
        """
        corr_id = correlation_id or str(uuid.uuid4())
        catalog_id = _candidate_catalog_id(candidate)

        # Evaluate policy
        policy_res = self._policy_engine.evaluate(
            operation=candidate.operation,
            contract_validated=True,
            capability_resolved=True,
            catalog_id=catalog_id,
            capability_candidate=candidate,
        )

        discovery = ApiDiscoveryResult(
            goal=candidate.operation.summary or candidate.operation.operation_id,
            candidates=[candidate],
            is_ambiguous=False,
            insufficient_evidence=False,
            top_candidate=candidate,
            policy_results={candidate.operation.operation_id: policy_res},
        )

        # 1. Gate: Policy denial
        if not policy_res.policy_allowed:
            return ApiCapabilityResult(
                discovery=discovery,
                execution_result=None,
                executed=False,
                outcome_summary=f"Policy denied: {policy_res.denial_reason}",
                requires_confirmation=False,
                confirmation_binding_id=None,
            )

        # 2. Gate: Requires confirmation and no binding_id provided
        if policy_res.requires_confirmation and not binding_id:
            conf_req = self.prepare_confirmation(
                candidate=candidate,
                path_params=path_params,
                query_params=query_params,
                body=body,
                policy_result=policy_res,
            )
            return ApiCapabilityResult(
                discovery=discovery,
                execution_result=None,
                executed=False,
                outcome_summary=f"Confirmation required for operation '{candidate.operation.operation_id}'",
                requires_confirmation=True,
                confirmation_binding_id=conf_req.binding_id,
            )

        # 3. Delegate to execution engine
        req = ApiExecutionRequest(
            catalog_id=catalog_id,
            operation_id=candidate.operation.operation_id,
            method=candidate.operation.method,
            path=candidate.operation.path,
            base_url=base_url,
            path_params=path_params or {},
            query_params=query_params or {},
            headers={},
            body=body,
            credential_ref_name=credential_ref_name,
            binding_id=binding_id,
            correlation_id=corr_id,
        )

        exec_res = self._execution_engine.execute(req)

        if exec_res.is_success:
            outcome_summary = f"Execution succeeded with status {exec_res.http_status_code}"
        else:
            outcome_summary = f"Execution failed ({exec_res.outcome.value}): {exec_res.error_message or 'operation error'}"

        requires_conf = (exec_res.outcome == ExecutionOutcome.CONFIRMATION_REQUIRED)

        return ApiCapabilityResult(
            discovery=discovery,
            execution_result=exec_res,
            executed=True,
            outcome_summary=outcome_summary,
            requires_confirmation=requires_conf,
            confirmation_binding_id=binding_id,
        )

    def prepare_confirmation(
        self,
        candidate: CapabilityCandidate,
        path_params: Optional[Dict[str, str]] = None,
        query_params: Optional[Dict[str, Any]] = None,
        body: Optional[Any] = None,
        policy_result: Optional[ApiPolicyResult] = None,
    ) -> ConfirmationRequest:
        """
        Create a ConfirmationRequest binding for operations that require confirmation.

        Returns the binding_id to surface to the user via the existing
        AgentController confirmation flow.
        """
        catalog_id = _candidate_catalog_id(candidate)
        if policy_result is None:
            policy_result = self._policy_engine.evaluate(
                operation=candidate.operation,
                contract_validated=True,
                capability_resolved=True,
                catalog_id=catalog_id,
                capability_candidate=candidate,
            )

        if not policy_result.policy_allowed:
            raise ValueError(
                f"Policy denied operations cannot be confirmed: {policy_result.denial_reason}"
            )

        # In Stage 9 of execution_engine, compute_request_fingerprint uses query_params and body:
        fingerprint = compute_request_fingerprint(
            method=candidate.operation.method,
            path=candidate.operation.path,
            params=query_params or {},
            body=body,
        )

        return self._confirmation_store.create(
            catalog_id=catalog_id,
            operation_id=candidate.operation.operation_id,
            method=candidate.operation.method,
            path=candidate.operation.path,
            request_fingerprint=fingerprint,
            policy_result_snapshot=policy_result.to_dict(),
        )

    def get_execution_requirements(
        self,
        candidate: CapabilityCandidate,
    ) -> Dict[str, Any]:
        """
        Return what's needed to execute this candidate:
        - required_credential_refs: list of SecurityRequirement scheme names
        - requires_confirmation: bool
        - policy_side_effect: str
        - estimated_risk: str
        NEVER returns credential values.
        """
        catalog_id = _candidate_catalog_id(candidate)
        pol = self._policy_engine.evaluate(
            operation=candidate.operation,
            contract_validated=True,
            capability_resolved=True,
            catalog_id=catalog_id,
            capability_candidate=candidate,
        )

        sec_requirements = candidate.operation.security or []
        required_schemes = [s.scheme_name for s in sec_requirements]
        requires_credentials = len(sec_requirements) > 0

        return {
            "catalog_id": catalog_id,
            "operation_id": candidate.operation.operation_id,
            "requires_credentials": requires_credentials,
            "required_credential_refs": required_schemes,
            "requires_confirmation": pol.requires_confirmation,
            "policy_side_effect": pol.side_effect,
            "estimated_risk": pol.side_effect,
            "policy_allowed": pol.policy_allowed,
            "denial_reason": pol.denial_reason,
        }
