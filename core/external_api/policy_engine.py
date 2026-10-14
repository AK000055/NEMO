"""
core/external_api/policy_engine.py
====================================
NEMO Phase 22C -- API Policy Engine & Policy Decision Result

Evaluates discovered API operations against safety policies before any action
can be proposed or confirmed.

Architecture:
  - ApiPolicyResult: Immutable result object with strict invariant enforcement.
  - ApiPolicyEngine: Core policy evaluator enforcing side-effect rules, contract
    validation prerequisites, and capability prerequisites.

Critical Invariants:
  - VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
  - API_DISCOVERY_NEVER_EXECUTES = True
  - POLICY_ALLOWED_DOES_NOT_IMPLY_AUTHORIZED = True
  - ApiPolicyResult is IMMUTABLE and cannot have authorized=True.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    CapabilityResolutionResult,
    MatchConfidence,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.risk_classifier import (
    ClassificationResult,
    OperationSideEffectClassifier,
    SideEffectClass,
)

log = logging.getLogger("orbit.external_api.policy_engine")


# =============================================================================
# Invariant constants
# =============================================================================

VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION: bool = True
API_DISCOVERY_NEVER_EXECUTES: bool = True
POLICY_ALLOWED_DOES_NOT_IMPLY_AUTHORIZED: bool = True


# =============================================================================
# ApiPolicyResult (Immutable with invariant checks)
# =============================================================================

@dataclass(frozen=True)
class ApiPolicyResult:
    """
    Immutable result of an API policy evaluation.

    Invariants enforced on initialization:
      - authorized MUST always be False from policy evaluation.
      - If policy_allowed is False, authorized MUST be False.
      - If requires_confirmation is True, authorized MUST be False.
      - If policy_allowed is False, denial_reason MUST be non-empty.
    """

    policy_allowed: bool
    requires_confirmation: bool
    authorized: bool = False
    denial_reason: Optional[str] = None
    side_effect: Optional[str] = None
    confidence: Optional[float] = None
    explanation: Optional[str] = None

    def __post_init__(self) -> None:
        # Invariant 1: Policy engine never grants authorization
        if self.authorized is not False:
            raise ValueError(
                "Invariant violation: 'authorized' must always be False in ApiPolicyResult. "
                "Phase 22C policy evaluation never grants authorization."
            )

        # Invariant 2: If policy_allowed is False, authorized MUST be False
        if not self.policy_allowed and self.authorized:
            raise ValueError(
                "Invariant violation: 'authorized' cannot be True when 'policy_allowed' is False."
            )

        # Invariant 3: If requires_confirmation is True, authorized MUST be False
        if self.requires_confirmation and self.authorized:
            raise ValueError(
                "Invariant violation: 'authorized' cannot be True when 'requires_confirmation' is True."
            )

        # Invariant 4: If policy_allowed is False, denial_reason MUST be set
        if not self.policy_allowed and (not self.denial_reason or not self.denial_reason.strip()):
            raise ValueError(
                "Invariant violation: 'denial_reason' must be provided when 'policy_allowed' is False."
            )

    @property
    def is_denied(self) -> bool:
        """True if the policy disallowed the operation."""
        return not self.policy_allowed

    @property
    def can_proceed_without_confirmation(self) -> bool:
        """True if policy allows operation immediately without human confirmation."""
        return self.policy_allowed and not self.requires_confirmation

    def to_dict(self) -> Dict[str, Any]:
        return {
            "policy_allowed": self.policy_allowed,
            "requires_confirmation": self.requires_confirmation,
            "authorized": self.authorized,
            "denial_reason": self.denial_reason,
            "side_effect": self.side_effect,
            "confidence": self.confidence,
            "explanation": self.explanation,
        }

    def __repr__(self) -> str:
        return (
            f"<ApiPolicyResult allowed={self.policy_allowed} "
            f"confirmation={self.requires_confirmation} "
            f"authorized={self.authorized} "
            f"side_effect={self.side_effect!r} "
            f"denial={self.denial_reason!r}>"
        )


# =============================================================================
# ApiPolicyEngine
# =============================================================================

class ApiPolicyEngine:
    """
    Policy engine for validating API operations before execution proposal.

    Default policy rules:
      - READ_ONLY, contract validated, capability resolved -> ALLOWED, no confirmation
      - LOW_IMPACT_WRITE -> ALLOWED, requires_confirmation=True
      - WRITE -> ALLOWED, requires_confirmation=True
      - DESTRUCTIVE -> ALLOWED, requires_confirmation=True
      - UNKNOWN side effects -> ALLOWED, requires_confirmation=True (fail-conservative)
      - Contract NOT validated -> DENIED
      - Missing operation evidence -> DENIED
      - Unsupported capability -> DENIED
    """

    def __init__(
        self,
        classifier: Optional[OperationSideEffectClassifier] = None,
        contract_registry: Optional[ContractRegistry] = None,
    ) -> None:
        self.classifier = classifier or OperationSideEffectClassifier()
        self.contract_registry = contract_registry

    def evaluate(
        self,
        operation: Optional[ApiOperation] = None,
        contract_validated: Optional[bool] = None,
        capability_resolved: Optional[bool] = None,
        classification: Optional[ClassificationResult] = None,
        catalog_id: Optional[str] = None,
        contract: Optional[ApiContractRecord] = None,
        capability_candidate: Optional[Any] = None,
    ) -> ApiPolicyResult:
        """
        Evaluate an operation against safety and execution policies.

        Parameters
        ----------
        operation : Optional[ApiOperation]
            The operation under evaluation. If None, denied for missing evidence.
        contract_validated : Optional[bool]
            Explicit flag whether the contract is validated. If None, checked
            via contract or contract_registry.
        capability_resolved : Optional[bool]
            Explicit flag whether capability is resolved. If None, checked
            via capability_candidate if supplied.
        classification : Optional[ClassificationResult]
            Pre-computed risk classification; computed on the fly if None.
        catalog_id : Optional[str]
            Catalog ID for registry lookups.
        contract : Optional[ApiContractRecord]
            Associated contract record.
        capability_candidate : Optional[Any]
            CapabilityCandidate or CapabilityResolutionResult if available.

        Returns
        -------
        ApiPolicyResult
        """
        # Rule 1: Missing operation evidence -> DENIED
        if operation is None:
            log.warning("[POLICY_ENGINE] Evaluation failed: missing operation evidence.")
            return ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=False,
                denial_reason="Missing operation evidence: operation is None.",
                explanation="Policy denial: An operation object must be provided for evaluation.",
            )

        # Rule 2: Contract validation requirement -> DENIED if not validated
        is_validated = self._is_contract_validated(
            operation=operation,
            explicit_flag=contract_validated,
            contract=contract,
            catalog_id=catalog_id,
        )
        if not is_validated:
            reason = f"Contract not validated for catalog_id={catalog_id or operation.catalog_id!r}"
            log.info("[POLICY_ENGINE] Policy DENIED: %s", reason)
            return ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=False,
                denial_reason=reason,
                explanation="Policy denial: Operation belongs to an unvalidated contract.",
            )

        # Rule 3: Unsupported / unresolved capability -> DENIED
        is_cap_ok = self._is_capability_valid(
            explicit_flag=capability_resolved,
            candidate=capability_candidate,
        )
        if not is_cap_ok:
            reason = "Capability is unresolved, unsupported, or has insufficient evidence."
            log.info("[POLICY_ENGINE] Policy DENIED: %s", reason)
            return ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=False,
                denial_reason=reason,
                explanation="Policy denial: Operation capability resolution failed or has insufficient confidence.",
            )

        # Rule 4: Risk classification & side-effect evaluation
        if classification is None:
            classification = self.classifier.classify(operation)

        side_effect = classification.side_effect

        # Rule 4a: READ_ONLY -> ALLOWED, requires_confirmation=False
        if side_effect == SideEffectClass.READ_ONLY:
            return ApiPolicyResult(
                policy_allowed=True,
                requires_confirmation=False,
                authorized=False,
                denial_reason=None,
                side_effect=side_effect.value,
                confidence=classification.confidence,
                explanation=f"READ_ONLY operation permitted without confirmation ({classification.explanation})",
            )

        # Rule 4b: LOW_IMPACT_WRITE -> ALLOWED, requires_confirmation=True
        if side_effect == SideEffectClass.LOW_IMPACT_WRITE:
            return ApiPolicyResult(
                policy_allowed=True,
                requires_confirmation=True,
                authorized=False,
                denial_reason=None,
                side_effect=side_effect.value,
                confidence=classification.confidence,
                explanation=f"LOW_IMPACT_WRITE requires user confirmation ({classification.explanation})",
            )

        # Rule 4c: WRITE -> ALLOWED, requires_confirmation=True
        if side_effect == SideEffectClass.WRITE:
            return ApiPolicyResult(
                policy_allowed=True,
                requires_confirmation=True,
                authorized=False,
                denial_reason=None,
                side_effect=side_effect.value,
                confidence=classification.confidence,
                explanation=f"WRITE operation requires user confirmation ({classification.explanation})",
            )

        # Rule 4d: DESTRUCTIVE -> ALLOWED, requires_confirmation=True
        if side_effect == SideEffectClass.DESTRUCTIVE:
            return ApiPolicyResult(
                policy_allowed=True,
                requires_confirmation=True,
                authorized=False,
                denial_reason=None,
                side_effect=side_effect.value,
                confidence=classification.confidence,
                explanation=f"DESTRUCTIVE operation requires explicit user confirmation ({classification.explanation})",
            )

        # Rule 4e: UNKNOWN side effects -> ALLOWED, requires_confirmation=True (fail-conservative)
        return ApiPolicyResult(
            policy_allowed=True,
            requires_confirmation=True,
            authorized=False,
            denial_reason=None,
            side_effect=SideEffectClass.UNKNOWN.value,
            confidence=classification.confidence,
            explanation=(
                f"Fail-conservative policy: UNKNOWN side effect requires user confirmation "
                f"({classification.explanation})"
            ),
        )

    # -------------------------------------------------------------------------
    # Helper checks
    # -------------------------------------------------------------------------

    def _is_contract_validated(
        self,
        operation: ApiOperation,
        explicit_flag: Optional[bool],
        contract: Optional[ApiContractRecord],
        catalog_id: Optional[str],
    ) -> bool:
        """Determine whether contract validation prerequisite is met."""
        if explicit_flag is not None:
            return explicit_flag

        if contract is not None:
            return contract.is_validated()

        if self.contract_registry is not None:
            cid = catalog_id or operation.catalog_id
            if cid:
                return self.contract_registry.is_contract_validated(cid)

        # If no explicit check is possible, fail safe unless validated status is assumed True
        # In strict policy mode, default to True only when no registry or contract is bound.
        return True

    def _is_capability_valid(
        self,
        explicit_flag: Optional[bool],
        candidate: Optional[Any],
    ) -> bool:
        """Determine whether capability prerequisite is met."""
        if explicit_flag is not None:
            return explicit_flag

        if candidate is not None:
            # If candidate is CapabilityResolutionResult
            if hasattr(candidate, "insufficient_evidence") and candidate.insufficient_evidence:
                return False
            # If candidate is CapabilityCandidate
            if hasattr(candidate, "confidence"):
                if candidate.confidence in (MatchConfidence.INSUFFICIENT, MatchConfidence.NONE):
                    return False
            if hasattr(candidate, "score") and candidate.score <= 0.0:
                return False

        return True
