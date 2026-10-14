"""
tests/test_phase22c_security.py
=================================
NEMO Phase 22C -- Security, Risk Classification & Authorization Test Suite

Test Groups:
  - Group A: Side-Effect Classification (risk_classifier.py)
  - Group B: Policy Engine (policy_engine.py)
  - Group C: ApiPolicyResult Invariants
  - Group D: Confirmation Binding (confirmation_binding.py)
  - Group E: CredentialManager (credential_manager.py)
  - Group F: Network Security Boundary (network_policy.py)
  - Group G: Security Audit Events (security_auditor.py)
  - Group H: Regression & Safety Verification
"""

from __future__ import annotations

import ast
import os
import socket
import threading
import time
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    CapabilityCandidate,
    CapabilityResolutionResult,
    ContractFormat,
    ContractValidationStatus,
    MatchConfidence,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.risk_classifier import (
    API_DISCOVERY_NEVER_EXECUTES as RISK_NO_EXEC,
    ClassificationResult,
    HTTP_METHOD_IS_NOT_AUTHORITATIVE_FOR_SIDE_EFFECTS,
    OperationSideEffectClassifier,
    SideEffectClass,
    UNKNOWN_MUST_NEVER_SILENTLY_BECOME_READ_ONLY,
)
from core.external_api.policy_engine import (
    API_DISCOVERY_NEVER_EXECUTES as POLICY_NO_EXEC,
    ApiPolicyEngine,
    ApiPolicyResult,
    POLICY_ALLOWED_DOES_NOT_IMPLY_AUTHORIZED,
    VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION as POLICY_NO_AUTH,
)
from core.external_api.confirmation_binding import (
    CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION,
    CREDENTIAL_POSSESSION_IS_NOT_CONFIRMATION,
    DEFAULT_CONFIRMATION_TTL_SECONDS,
    POLICY_DENIAL_CANNOT_BE_OVERRIDDEN_BY_CONFIRMATION,
    ConfirmationRequest,
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.credential_manager import (
    CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION,
    CredentialManager,
    CredentialReference,
    CredentialResolutionResult,
)
from core.external_api.network_policy import (
    API_DISCOVERY_NEVER_EXECUTES as NET_NO_EXEC,
    CONNECTION_BINDING_REQUIRED,
    MAX_REDIRECTS,
    NetworkSecurityPolicy,
    NetworkValidationResult,
)
from core.external_api.security_auditor import (
    NO_CREDENTIAL_VALUES_IN_AUDIT_LOGS,
    REDACTED_PLACEHOLDER,
    SecurityAuditEvent,
    SecurityAuditor,
    SecurityEventType,
)


# =============================================================================
# Helper Fixtures & Builders
# =============================================================================

def make_test_op(
    method: str = "get",
    path: str = "/pets",
    operation_id: str = "op_test",
    summary: str = "",
    description: str = "",
    tags: List[str] = None,
    provenance: Dict[str, Any] = None,
    catalog_id: str = "cat_test_api",
    contract_id: str = "contract_test_api",
) -> ApiOperation:
    """Helper to build test ApiOperation instances."""
    return ApiOperation(
        operation_id=operation_id,
        catalog_id=catalog_id,
        contract_id=contract_id,
        method=method,
        path=path,
        summary=summary,
        description=description,
        tags=tags or [],
        provenance=provenance or {},
    )


def make_test_contract(
    catalog_id: str = "cat_test_api",
    contract_id: str = "contract_test_api",
    status: ContractValidationStatus = ContractValidationStatus.VALIDATED,
    operations: List[ApiOperation] = None,
) -> ApiContractRecord:
    """Helper to build test ApiContractRecord instances."""
    return ApiContractRecord(
        contract_id=contract_id,
        catalog_id=catalog_id,
        source_path="local://contract.yaml",
        format=ContractFormat.OPENAPI_3,
        format_version="3.0.0",
        api_title="Test API",
        operations=operations or [],
        validation_status=status,
    )


# =============================================================================
# GROUP A: Side-Effect Classification (risk_classifier.py)
# =============================================================================

class TestGroupASideEffectClassifier:
    """Tests for OperationSideEffectClassifier."""

    def test_authoritative_extension_read_only(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/data",
            provenance={"x-side-effect": "read_only"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.READ_ONLY
        assert res.confidence == 1.0
        assert res.is_authoritative is True
        assert any("x-side-effect" in ev for ev in res.evidence)

    def test_authoritative_extension_write(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="get",
            path="/status",
            provenance={"x-side-effect": "write"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.WRITE
        assert res.confidence == 1.0
        assert res.is_authoritative is True

    def test_authoritative_extension_destructive(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="get",
            path="/info",
            provenance={"x-side-effect": "destructive"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE
        assert res.confidence == 1.0
        assert res.is_authoritative is True

    def test_authoritative_extension_low_impact_write(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/clear",
            provenance={"x-side-effect": "low_impact_write"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.LOW_IMPACT_WRITE
        assert res.confidence == 1.0
        assert res.is_authoritative is True

    def test_authoritative_extension_unknown(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="get",
            path="/metrics",
            provenance={"x-side-effect": "unknown"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.UNKNOWN
        assert res.confidence == 1.0
        assert res.is_authoritative is True

    def test_authoritative_extension_hyphenated(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/refresh",
            provenance={"x-side-effect": "low-impact-write"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.LOW_IMPACT_WRITE

    def test_authoritative_extension_nested_in_extensions_dict(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="delete",
            path="/records",
            provenance={"extensions": {"x-side-effect": "read_only"}},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.READ_ONLY
        assert res.is_authoritative is True

    def test_authoritative_extension_direct_attribute(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="post", path="/data")
        op.x_side_effect = "read_only"
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.READ_ONLY
        assert res.is_authoritative is True

    def test_authoritative_extension_invalid_value(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/action",
            provenance={"x-side-effect": "invalid_side_effect_class"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.UNKNOWN
        assert res.is_authoritative is True
        assert "unrecognized" in res.explanation.lower()

    def test_extension_overrides_destructive_semantics(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="get",
            path="/deleteUser",
            summary="Delete the user",
            provenance={"x-side-effect": "read_only"},
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.READ_ONLY
        assert res.is_authoritative is True

    def test_semantic_destructive_in_path(self):
        # GET /deleteUser MUST be DESTRUCTIVE
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="get", path="/deleteUser")
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE
        assert res.is_authoritative is False
        assert res.confidence >= 0.85

    def test_semantic_destructive_in_summary(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="post", path="/action", summary="Purge all cached records")
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE
        assert res.is_authoritative is False

    def test_semantic_destructive_in_description(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="get",
            path="/session/close",
            description="Terminates and destroys the user session immediately.",
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE

    def test_semantic_destructive_in_operation_id(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="post", path="/rpc", operation_id="wipe_database")
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE

    def test_semantic_read_overrides_post_method(self):
        # POST /search MAY be READ_ONLY
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/search",
            summary="Search catalog items",
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.READ_ONLY
        assert res.is_authoritative is False

    def test_semantic_write_keywords(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/items",
            summary="Create a new catalog item",
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.WRITE

    def test_semantic_low_impact_write_clear_cache(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/system/cache-clear",
            summary="Clear cache entries",
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.LOW_IMPACT_WRITE

    def test_semantic_precedence_destructive_over_write(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(
            method="post",
            path="/sync",
            summary="Create new version and delete old version",
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE

    def test_http_method_fallback_delete(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="delete", path="/resource")
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.DESTRUCTIVE
        assert res.is_authoritative is False
        assert 0.60 <= res.confidence <= 0.70

    def test_http_method_fallback_post(self):
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="post", path="/resource")
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.WRITE
        assert res.is_authoritative is False

    def test_http_method_fallback_get_never_read_only(self):
        # CRITICAL: HTTP method alone is NEVER sole basis for READ_ONLY.
        # UNKNOWN must NEVER silently become READ_ONLY.
        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="get", path="/unknown_resource")
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.UNKNOWN
        assert res.side_effect != SideEffectClass.READ_ONLY
        assert res.is_authoritative is False

    def test_classification_result_to_dict(self):
        res = ClassificationResult(
            side_effect=SideEffectClass.READ_ONLY,
            confidence=0.9,
            evidence=["keyword 'list'"],
            explanation="Read only",
            is_authoritative=False,
        )
        d = res.to_dict()
        assert d["side_effect"] == "read_only"
        assert d["confidence"] == 0.9
        assert d["is_authoritative"] is False
        assert "keyword 'list'" in d["evidence"]

    def test_empty_operation_fields_handled_safely(self):
        classifier = OperationSideEffectClassifier()
        op = ApiOperation(
            operation_id="",
            catalog_id="",
            contract_id="",
            method="",
            path="",
            summary="",
            description="",
        )
        res = classifier.classify(op)
        assert res.side_effect == SideEffectClass.UNKNOWN


# =============================================================================
# GROUP B: Policy Engine (policy_engine.py)
# =============================================================================

class TestGroupBPolicyEngine:
    """Tests for ApiPolicyEngine."""

    def test_policy_read_only_allowed_no_confirmation(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=True,
        )
        assert result.policy_allowed is True
        assert result.requires_confirmation is False
        assert result.authorized is False
        assert result.denial_reason is None
        assert result.can_proceed_without_confirmation is True

    def test_policy_low_impact_write_requires_confirmation(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="post", path="/cache/clear", summary="Clear cache")
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=True,
        )
        assert result.policy_allowed is True
        assert result.requires_confirmation is True
        assert result.authorized is False
        assert result.can_proceed_without_confirmation is False

    def test_policy_write_requires_confirmation(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="post", path="/users", summary="Create user")
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=True,
        )
        assert result.policy_allowed is True
        assert result.requires_confirmation is True
        assert result.authorized is False

    def test_policy_destructive_requires_confirmation(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/deleteUser")
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=True,
        )
        assert result.policy_allowed is True
        assert result.requires_confirmation is True
        assert result.authorized is False

    def test_policy_unknown_side_effect_conservative_confirmation(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/arbitrary")
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=True,
        )
        assert result.policy_allowed is True
        assert result.requires_confirmation is True
        assert result.authorized is False
        assert "conservative" in (result.explanation or "").lower()

    def test_policy_denied_when_operation_is_none(self):
        engine = ApiPolicyEngine()
        result = engine.evaluate(operation=None)
        assert result.policy_allowed is False
        assert result.requires_confirmation is False
        assert result.authorized is False
        assert result.denial_reason is not None
        assert "missing operation evidence" in result.denial_reason.lower()

    def test_policy_denied_when_contract_not_validated_explicit(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        result = engine.evaluate(
            operation=op,
            contract_validated=False,
            capability_resolved=True,
        )
        assert result.policy_allowed is False
        assert result.requires_confirmation is False
        assert result.authorized is False
        assert "contract not validated" in result.denial_reason.lower()

    def test_policy_denied_when_contract_record_unvalidated(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        contract = make_test_contract(status=ContractValidationStatus.PARSED)
        result = engine.evaluate(
            operation=op,
            contract=contract,
            capability_resolved=True,
        )
        assert result.policy_allowed is False
        assert "not validated" in result.denial_reason.lower()

    def test_policy_denied_when_contract_registry_unvalidated(self):
        registry = ContractRegistry()
        engine = ApiPolicyEngine(contract_registry=registry)
        op = make_test_op(method="get", path="/items", summary="List items", catalog_id="cat_unreg")
        result = engine.evaluate(operation=op, capability_resolved=True)
        assert result.policy_allowed is False
        assert "cat_unreg" in result.denial_reason

    def test_policy_allowed_when_contract_registry_validated(self):
        registry = ContractRegistry()
        op = make_test_op(method="get", path="/items", summary="List items", catalog_id="cat_reg")
        contract = make_test_contract(
            catalog_id="cat_reg",
            status=ContractValidationStatus.VALIDATED,
            operations=[op],
        )
        registry.register(contract)
        engine = ApiPolicyEngine(contract_registry=registry)
        result = engine.evaluate(operation=op, capability_resolved=True)
        assert result.policy_allowed is True
        assert result.authorized is False

    def test_policy_denied_when_capability_unresolved_explicit(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=False,
        )
        assert result.policy_allowed is False
        assert "capability" in result.denial_reason.lower()

    def test_policy_denied_when_capability_candidate_insufficient(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        contract = make_test_contract()
        candidate = CapabilityCandidate(
            operation=op,
            contract=contract,
            score=0.1,
            confidence=MatchConfidence.INSUFFICIENT,
        )
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_candidate=candidate,
        )
        assert result.policy_allowed is False
        assert "insufficient" in result.denial_reason.lower()

    def test_policy_denied_when_capability_result_insufficient(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        cap_result = CapabilityResolutionResult(
            query="find pet",
            insufficient_evidence=True,
        )
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_candidate=cap_result,
        )
        assert result.policy_allowed is False
        assert "capability" in result.denial_reason.lower()

    def test_policy_authorized_is_always_false(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        res1 = engine.evaluate(operation=op, contract_validated=True, capability_resolved=True)
        res2 = engine.evaluate(operation=op, contract_validated=False)
        res3 = engine.evaluate(operation=None)
        assert res1.authorized is False
        assert res2.authorized is False
        assert res3.authorized is False

    def test_policy_denial_reason_present_on_denial(self):
        engine = ApiPolicyEngine()
        result = engine.evaluate(operation=None)
        assert result.policy_allowed is False
        assert isinstance(result.denial_reason, str)
        assert len(result.denial_reason) > 0

    def test_policy_precomputed_classification_honored(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="post", path="/custom")
        custom_class = ClassificationResult(
            side_effect=SideEffectClass.READ_ONLY,
            confidence=1.0,
            evidence=["Manual override"],
            explanation="Override",
            is_authoritative=True,
        )
        result = engine.evaluate(
            operation=op,
            contract_validated=True,
            capability_resolved=True,
            classification=custom_class,
        )
        assert result.policy_allowed is True
        assert result.requires_confirmation is False

    def test_policy_can_proceed_without_confirmation_property(self):
        engine = ApiPolicyEngine()
        op_read = make_test_op(method="get", path="/items", summary="List items")
        op_write = make_test_op(method="post", path="/items", summary="Create item")
        res_read = engine.evaluate(operation=op_read, contract_validated=True, capability_resolved=True)
        res_write = engine.evaluate(operation=op_write, contract_validated=True, capability_resolved=True)
        assert res_read.can_proceed_without_confirmation is True
        assert res_write.can_proceed_without_confirmation is False

    def test_policy_is_denied_property(self):
        engine = ApiPolicyEngine()
        res_denied = engine.evaluate(operation=None)
        assert res_denied.is_denied is True

    def test_policy_result_to_dict(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        res = engine.evaluate(operation=op, contract_validated=True, capability_resolved=True)
        d = res.to_dict()
        assert d["policy_allowed"] is True
        assert d["authorized"] is False
        assert d["requires_confirmation"] is False

    def test_policy_evaluation_deterministic(self):
        engine = ApiPolicyEngine()
        op = make_test_op(method="get", path="/items", summary="List items")
        res1 = engine.evaluate(operation=op, contract_validated=True, capability_resolved=True)
        res2 = engine.evaluate(operation=op, contract_validated=True, capability_resolved=True)
        assert res1 == res2


# =============================================================================
# GROUP C: ApiPolicyResult Invariants
# =============================================================================

class TestGroupCPolicyResultInvariants:
    """Tests enforcing ApiPolicyResult strict invariant guarantees."""

    def test_invariant_authorized_true_raises_value_error(self):
        with pytest.raises(ValueError, match="Invariant violation.*authorized.*must always be False"):
            ApiPolicyResult(
                policy_allowed=True,
                requires_confirmation=False,
                authorized=True,
            )

    def test_invariant_disallowed_with_authorized_raises_value_error(self):
        with pytest.raises(ValueError):
            ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=True,
                denial_reason="Denial reason",
            )

    def test_invariant_confirmation_required_with_authorized_raises_value_error(self):
        with pytest.raises(ValueError):
            ApiPolicyResult(
                policy_allowed=True,
                requires_confirmation=True,
                authorized=True,
            )

    def test_invariant_disallowed_without_denial_reason_raises_value_error(self):
        with pytest.raises(ValueError, match="denial_reason.*must be provided"):
            ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=False,
                denial_reason=None,
            )

    def test_invariant_disallowed_with_empty_denial_reason_raises_value_error(self):
        with pytest.raises(ValueError, match="denial_reason.*must be provided"):
            ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=False,
                denial_reason="",
            )

    def test_invariant_disallowed_with_whitespace_denial_reason_raises_value_error(self):
        with pytest.raises(ValueError, match="denial_reason.*must be provided"):
            ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                authorized=False,
                denial_reason="    ",
            )

    def test_api_policy_result_is_frozen_cannot_mutate_allowed(self):
        res = ApiPolicyResult(policy_allowed=True, requires_confirmation=False)
        with pytest.raises((AttributeError, TypeError)):
            res.policy_allowed = False

    def test_api_policy_result_is_frozen_cannot_mutate_authorized(self):
        res = ApiPolicyResult(policy_allowed=True, requires_confirmation=False)
        with pytest.raises((AttributeError, TypeError)):
            res.authorized = True

    def test_api_policy_result_is_frozen_cannot_mutate_denial(self):
        res = ApiPolicyResult(
            policy_allowed=False,
            requires_confirmation=False,
            denial_reason="Initial reason",
        )
        with pytest.raises((AttributeError, TypeError)):
            res.denial_reason = "Tampered reason"

    def test_valid_allowed_result_constructs_successfully(self):
        res = ApiPolicyResult(
            policy_allowed=True,
            requires_confirmation=False,
            authorized=False,
            denial_reason=None,
        )
        assert res.policy_allowed is True
        assert res.authorized is False

    def test_valid_denied_result_constructs_successfully(self):
        res = ApiPolicyResult(
            policy_allowed=False,
            requires_confirmation=False,
            authorized=False,
            denial_reason="Legitimate rejection reason",
        )
        assert res.policy_allowed is False
        assert res.denial_reason == "Legitimate rejection reason"

    def test_valid_confirmation_required_result_constructs_successfully(self):
        res = ApiPolicyResult(
            policy_allowed=True,
            requires_confirmation=True,
            authorized=False,
        )
        assert res.policy_allowed is True
        assert res.requires_confirmation is True
        assert res.authorized is False


# =============================================================================
# GROUP D: Confirmation Binding (confirmation_binding.py)
# =============================================================================

class TestGroupDConfirmationBinding:
    """Tests for ConfirmationRequest, compute_request_fingerprint, and ConfirmationStore."""

    def test_fingerprint_deterministic(self):
        fp1 = compute_request_fingerprint("GET", "/items", {"page": "1"}, None)
        fp2 = compute_request_fingerprint("GET", "/items", {"page": "1"}, None)
        assert fp1 == fp2

    def test_fingerprint_case_insensitive_method(self):
        fp1 = compute_request_fingerprint("get", "/items")
        fp2 = compute_request_fingerprint("GET", "/items")
        assert fp1 == fp2

    def test_fingerprint_changes_with_method(self):
        fp1 = compute_request_fingerprint("GET", "/items")
        fp2 = compute_request_fingerprint("POST", "/items")
        assert fp1 != fp2

    def test_fingerprint_changes_with_path(self):
        fp1 = compute_request_fingerprint("GET", "/users")
        fp2 = compute_request_fingerprint("GET", "/users/1")
        assert fp1 != fp2

    def test_fingerprint_changes_with_params(self):
        fp1 = compute_request_fingerprint("GET", "/items", {"page": "1"})
        fp2 = compute_request_fingerprint("GET", "/items", {"page": "2"})
        assert fp1 != fp2

    def test_fingerprint_params_order_independent(self):
        fp1 = compute_request_fingerprint("GET", "/items", {"a": "1", "b": "2"})
        fp2 = compute_request_fingerprint("GET", "/items", {"b": "2", "a": "1"})
        assert fp1 == fp2

    def test_fingerprint_changes_with_body(self):
        fp1 = compute_request_fingerprint("POST", "/items", body={"name": "alpha"})
        fp2 = compute_request_fingerprint("POST", "/items", body={"name": "beta"})
        assert fp1 != fp2

    def test_confirmation_request_creation(self):
        store = ConfirmationStore()
        fp = compute_request_fingerprint("POST", "/clear")
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_clear",
            method="POST",
            path="/clear",
            request_fingerprint=fp,
            policy_result_snapshot={"policy_allowed": True},
        )
        assert req.binding_id is not None
        assert req.confirmed is False
        assert req.cancelled is False
        assert req.is_active() is True
        assert len(store) == 1

    def test_successful_confirmation(self):
        store = ConfirmationStore()
        fp = compute_request_fingerprint("POST", "/clear")
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_clear",
            method="POST",
            path="/clear",
            request_fingerprint=fp,
            policy_result_snapshot={"policy_allowed": True},
        )
        assert store.confirm(req.binding_id, fp) is True
        retrieved = store.get(req.binding_id)
        assert retrieved.confirmed is True
        assert retrieved.is_active() is False

    def test_confirmation_mismatched_fingerprint_fails(self):
        store = ConfirmationStore()
        fp1 = compute_request_fingerprint("POST", "/users", body={"id": "1"})
        fp2 = compute_request_fingerprint("POST", "/users", body={"id": "2"})
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_users",
            method="POST",
            path="/users",
            request_fingerprint=fp1,
            policy_result_snapshot={"policy_allowed": True},
        )
        assert store.confirm(req.binding_id, fp2) is False
        assert req.confirmed is False

    def test_operation_a_cannot_confirm_operation_b(self):
        store = ConfirmationStore()
        fp_a = compute_request_fingerprint("POST", "/operationA")
        fp_b = compute_request_fingerprint("POST", "/operationB")
        req_a = store.create(
            catalog_id="cat_1",
            operation_id="op_a",
            method="POST",
            path="/operationA",
            request_fingerprint=fp_a,
            policy_result_snapshot={"policy_allowed": True},
        )
        assert store.confirm(req_a.binding_id, fp_b) is False

    def test_expired_confirmation_cannot_be_confirmed(self):
        store = ConfirmationStore(default_ttl=10.0)
        fp = compute_request_fingerprint("POST", "/action")
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_action",
            method="POST",
            path="/action",
            request_fingerprint=fp,
            policy_result_snapshot={"policy_allowed": True},
            ttl_seconds=5.0,
        )
        # Advance time past expiration
        future_time = req.created_at + 10.0
        assert store.is_expired(req.binding_id, current_time=future_time) is True
        assert store.confirm(req.binding_id, fp, current_time=future_time) is False

    def test_cancelled_confirmation_cannot_be_confirmed(self):
        store = ConfirmationStore()
        fp = compute_request_fingerprint("POST", "/action")
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_action",
            method="POST",
            path="/action",
            request_fingerprint=fp,
            policy_result_snapshot={"policy_allowed": True},
        )
        assert store.cancel(req.binding_id) is True
        assert store.confirm(req.binding_id, fp) is False

    def test_store_cancel_method(self):
        store = ConfirmationStore()
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_action",
            method="POST",
            path="/action",
            request_fingerprint="abc",
        )
        assert store.cancel(req.binding_id) is True
        # Cancel again returns False (already cancelled)
        assert store.cancel(req.binding_id) is False

    def test_policy_denial_cannot_be_confirmed(self):
        # Invariant: Policy denial CANNOT be overridden by confirmation
        store = ConfirmationStore()
        fp = compute_request_fingerprint("POST", "/forbidden")
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_forbidden",
            method="POST",
            path="/forbidden",
            request_fingerprint=fp,
            policy_result_snapshot={"policy_allowed": False, "denial_reason": "Policy denied"},
        )
        assert store.confirm(req.binding_id, fp) is False
        assert req.confirmed is False

    def test_confirmation_single_use(self):
        store = ConfirmationStore()
        fp = compute_request_fingerprint("POST", "/action")
        req = store.create(
            catalog_id="cat_1",
            operation_id="op_action",
            method="POST",
            path="/action",
            request_fingerprint=fp,
            policy_result_snapshot={"policy_allowed": True},
        )
        assert store.confirm(req.binding_id, fp) is True
        # Re-confirming must fail
        assert store.confirm(req.binding_id, fp) is False

    def test_confirmation_store_prune_expired(self):
        store = ConfirmationStore()
        now = time.time()
        req1 = store.create("c", "o1", "GET", "/1", "fp1", ttl_seconds=10.0)
        req2 = store.create("c", "o2", "GET", "/2", "fp2", ttl_seconds=50.0)
        assert len(store) == 2
        removed = store.prune_expired(current_time=now + 20.0)
        assert removed == 1
        assert len(store) == 1
        assert store.get(req2.binding_id) is not None

    def test_confirmation_store_clear_and_len(self):
        store = ConfirmationStore()
        store.create("c", "o1", "GET", "/1", "fp1")
        store.create("c", "o2", "GET", "/2", "fp2")
        assert len(store) == 2
        store.clear()
        assert len(store) == 0

    def test_concurrent_confirmations(self):
        store = ConfirmationStore()
        fps = [compute_request_fingerprint("POST", f"/item/{i}") for i in range(20)]
        reqs = [
            store.create("cat", f"op_{i}", "POST", f"/item/{i}", fps[i], {"policy_allowed": True})
            for i in range(20)
        ]

        def _confirm_worker(r, f):
            store.confirm(r.binding_id, f)

        threads = [
            threading.Thread(target=_confirm_worker, args=(reqs[i], fps[i]))
            for i in range(20)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        for r in reqs:
            assert store.get(r.binding_id).confirmed is True


# =============================================================================
# GROUP E: CredentialManager (credential_manager.py)
# =============================================================================

class TestGroupECredentialManager:
    """Tests for CredentialManager and CredentialReference."""

    def test_register_reference_valid(self):
        cm = CredentialManager()
        ref = CredentialReference("WEATHER_KEY", "api_key", "WEATHER_API_KEY")
        cm.register_reference(ref)
        assert len(cm) == 1
        assert "WEATHER_KEY" in cm.registered_references()

    def test_register_reference_invalid_type(self):
        cm = CredentialManager()
        with pytest.raises(TypeError):
            cm.register_reference("not_a_reference")

    def test_resolve_existing_env_var(self, monkeypatch):
        cm = CredentialManager()
        ref = CredentialReference("WEATHER_KEY", "api_key", "ORBIT_TEST_ENV_WEATHER")
        cm.register_reference(ref)
        monkeypatch.setenv("ORBIT_TEST_ENV_WEATHER", "secret_token_12345")

        res = cm.resolve("WEATHER_KEY")
        assert res.resolved is True
        assert res.scheme == "api_key"
        assert res.error is None

    def test_resolve_missing_env_var(self, monkeypatch):
        cm = CredentialManager()
        ref = CredentialReference("WEATHER_KEY", "api_key", "ORBIT_TEST_ENV_UNSET")
        cm.register_reference(ref)
        monkeypatch.delenv("ORBIT_TEST_ENV_UNSET", raising=False)

        res = cm.resolve("WEATHER_KEY")
        assert res.resolved is False
        assert "not set" in res.error.lower()

    def test_resolve_empty_env_var(self, monkeypatch):
        cm = CredentialManager()
        ref = CredentialReference("WEATHER_KEY", "api_key", "ORBIT_TEST_ENV_EMPTY")
        cm.register_reference(ref)
        monkeypatch.setenv("ORBIT_TEST_ENV_EMPTY", "   ")

        res = cm.resolve("WEATHER_KEY")
        assert res.resolved is False

    def test_resolve_unregistered_reference(self):
        cm = CredentialManager()
        res = cm.resolve("UNKNOWN_KEY")
        assert res.resolved is False
        assert "not registered" in res.error.lower()

    def test_is_available_matches_resolve(self, monkeypatch):
        cm = CredentialManager()
        ref = CredentialReference("KEY1", "api_key", "ORBIT_TEST_AVAIL")
        cm.register_reference(ref)
        monkeypatch.delenv("ORBIT_TEST_AVAIL", raising=False)
        assert cm.is_available("KEY1") is False

        monkeypatch.setenv("ORBIT_TEST_AVAIL", "active_val")
        assert cm.is_available("KEY1") is True

    def test_resolution_result_does_not_contain_secret_value(self, monkeypatch):
        secret = "SUPER_SECRET_VALUE_999"
        monkeypatch.setenv("ORBIT_SECRET_VAR", secret)
        cm = CredentialManager()
        cm.register_reference(CredentialReference("SEC_REF", "bearer", "ORBIT_SECRET_VAR"))

        res = cm.resolve("SEC_REF")
        assert res.resolved is True
        # Secret value must NEVER appear in fields, dict, or repr
        assert secret not in str(res)
        assert secret not in repr(res)
        assert secret not in str(res.to_dict())

    def test_credential_reference_repr_does_not_contain_secret(self):
        ref = CredentialReference("API_REF", "bearer", "ENV_VAR_NAME")
        rep = repr(ref)
        assert "API_REF" in rep
        assert "ENV_VAR_NAME" in rep

    def test_get_value_returns_secret_internally(self, monkeypatch):
        secret = "INTERNAL_SECRET_VALUE_XYZ"
        monkeypatch.setenv("ORBIT_SECRET_VAR", secret)
        cm = CredentialManager()
        cm.register_reference(CredentialReference("SEC_REF", "bearer", "ORBIT_SECRET_VAR"))

        val = cm.get_value("SEC_REF")
        assert val == secret

    def test_get_value_unregistered_returns_none(self):
        cm = CredentialManager()
        assert cm.get_value("NONEXISTENT") is None

    def test_get_value_missing_env_var_returns_none(self, monkeypatch):
        cm = CredentialManager()
        cm.register_reference(CredentialReference("SEC_REF", "bearer", "UNSET_VAR_XYZ"))
        monkeypatch.delenv("UNSET_VAR_XYZ", raising=False)
        assert cm.get_value("SEC_REF") is None

    def test_unregister_reference(self):
        cm = CredentialManager()
        ref = CredentialReference("KEY1", "bearer", "ENV1")
        cm.register_reference(ref)
        assert cm.unregister_reference("KEY1") is True
        assert cm.unregister_reference("KEY1") is False
        assert len(cm) == 0

    def test_no_enumerate_environment_method(self):
        # Invariant: NO enumerate_environment() method allowed
        assert not hasattr(CredentialManager, "enumerate_environment")

    def test_no_enumerate_environment_on_instance(self):
        cm = CredentialManager()
        assert not hasattr(cm, "enumerate_environment")

    def test_thread_safe_registration_and_resolution(self, monkeypatch):
        cm = CredentialManager()
        monkeypatch.setenv("ENV_THREAD_TEST", "value_thread")

        def _worker(idx):
            name = f"REF_{idx}"
            cm.register_reference(CredentialReference(name, "api_key", "ENV_THREAD_TEST"))
            res = cm.resolve(name)
            assert res.resolved is True

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(cm) == 20


# =============================================================================
# GROUP F: Network Security Boundary (network_policy.py)
# =============================================================================

class TestGroupFNetworkPolicy:
    """Tests for NetworkSecurityPolicy."""

    def test_valid_https_url(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://api.example.com/v1/data", resolve_dns=False)
        assert res.allowed is True
        assert res.validated_scheme == "https"
        assert len(res.warnings) == 0

    def test_valid_http_url_warns(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("http://api.example.com/data", resolve_dns=False)
        assert res.allowed is True
        assert res.validated_scheme == "http"
        assert any("HTTPS is strongly recommended" in w for w in res.warnings)

    def test_reject_ftp_scheme(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("ftp://example.com/file.txt", resolve_dns=False)
        assert res.allowed is False
        assert "disallowed scheme" in res.denial_reason.lower()

    def test_reject_file_scheme(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("file:///etc/passwd", resolve_dns=False)
        assert res.allowed is False
        assert "disallowed scheme" in res.denial_reason.lower()

    def test_reject_gopher_scheme(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("gopher://example.com/1", resolve_dns=False)
        assert res.allowed is False

    def test_reject_javascript_scheme(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("javascript:alert(1)", resolve_dns=False)
        assert res.allowed is False

    def test_reject_data_scheme(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("data:text/html,<html></html>", resolve_dns=False)
        assert res.allowed is False

    def test_reject_missing_scheme(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("api.example.com/v1", resolve_dns=False)
        assert res.allowed is False
        assert "missing url scheme" in res.denial_reason.lower()

    def test_reject_userinfo_in_url(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://admin:secret@api.example.com/", resolve_dns=False)
        assert res.allowed is False
        assert "userinfo" in res.denial_reason.lower()

    def test_reject_user_only_in_url(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://admin@api.example.com/", resolve_dns=False)
        assert res.allowed is False
        assert "userinfo" in res.denial_reason.lower()

    def test_reject_loopback_ipv4_127_0_0_1(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://127.0.0.1/data", resolve_dns=False)
        assert res.allowed is False
        assert "loopback" in res.denial_reason.lower()

    def test_reject_loopback_ipv4_range(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://127.0.1.2/data", resolve_dns=False)
        assert res.allowed is False
        assert "loopback" in res.denial_reason.lower()

    def test_reject_loopback_ipv6(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://[::1]/data", resolve_dns=False)
        assert res.allowed is False
        assert "loopback" in res.denial_reason.lower()

    def test_reject_localhost_domain(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://localhost/api", resolve_dns=False)
        assert res.allowed is False
        assert "prohibited" in res.denial_reason.lower()

    def test_reject_subdomain_localhost(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://api.localhost/api", resolve_dns=False)
        assert res.allowed is False
        assert "prohibited" in res.denial_reason.lower()

    def test_reject_private_10_network(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://10.0.1.5/api", resolve_dns=False)
        assert res.allowed is False
        assert "private" in res.denial_reason.lower()

    def test_reject_private_172_network(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://172.16.5.1/api", resolve_dns=False)
        assert res.allowed is False
        assert "private" in res.denial_reason.lower()

    def test_reject_private_192_168_network(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://192.168.1.1/api", resolve_dns=False)
        assert res.allowed is False
        assert "private" in res.denial_reason.lower()

    def test_reject_private_ipv6_fc00(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://[fc00::1]/api", resolve_dns=False)
        assert res.allowed is False
        assert "private" in res.denial_reason.lower()

    def test_reject_link_local_ipv4(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://169.254.1.2/api", resolve_dns=False)
        assert res.allowed is False
        assert "link-local" in res.denial_reason.lower()

    def test_reject_link_local_ipv6(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://[fe80::1]/api", resolve_dns=False)
        assert res.allowed is False
        assert "link-local" in res.denial_reason.lower()

    def test_reject_cloud_metadata_ip(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://169.254.169.254/latest/meta-data/", resolve_dns=False)
        assert res.allowed is False
        assert "cloud metadata" in res.denial_reason.lower()

    def test_reject_cloud_metadata_domain(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://metadata.google.internal/computeMetadata/v1/", resolve_dns=False)
        assert res.allowed is False
        assert "metadata" in res.denial_reason.lower()

    def test_reject_ipv4_mapped_ipv6_private(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://[::ffff:10.0.0.1]/api", resolve_dns=False)
        assert res.allowed is False
        assert "ipv4-mapped ipv6" in res.denial_reason.lower()

    def test_reject_ipv4_mapped_ipv6_loopback(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://[::ffff:127.0.0.1]/api", resolve_dns=False)
        assert res.allowed is False
        assert "ipv4-mapped ipv6" in res.denial_reason.lower()

    def test_non_standard_port_warns(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://api.example.com:8443/data", resolve_dns=False)
        assert res.allowed is True
        assert any("Non-standard port 8443" in w for w in res.warnings)

    def test_invalid_port_rejected(self):
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://api.example.com:99999/data", resolve_dns=False)
        assert res.allowed is False
        assert "invalid port" in res.denial_reason.lower()

    def test_dns_resolution_failure_denies(self, monkeypatch):
        def _mock_getaddrinfo(*args, **kwargs):
            raise socket.gaierror(-2, "Name or service not known")

        monkeypatch.setattr(socket, "getaddrinfo", _mock_getaddrinfo)
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://nonexistent-domain-xyz.com/api", resolve_dns=True)
        assert res.allowed is False
        assert "dns resolution failed" in res.denial_reason.lower()

    def test_dns_resolving_to_private_ip_denies(self, monkeypatch):
        def _mock_getaddrinfo(*args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]

        monkeypatch.setattr(socket, "getaddrinfo", _mock_getaddrinfo)
        policy = NetworkSecurityPolicy()
        res = policy.validate_url("https://evil-internal.com/api", resolve_dns=True)
        assert res.allowed is False
        assert "unsafe address" in res.denial_reason.lower()

    def test_redirect_https_to_http_downgrade_rejected(self):
        policy = NetworkSecurityPolicy()
        orig = "https://api.example.com/v1"
        redir = "http://api.example.com/v2"
        res = policy.validate_redirect(orig, redir, resolve_dns=False)
        assert res.allowed is False
        assert "downgrade is prohibited" in res.denial_reason.lower()

    def test_redirect_to_private_ip_rejected(self):
        policy = NetworkSecurityPolicy()
        orig = "https://api.example.com/v1"
        redir = "https://192.168.1.1/internal"
        res = policy.validate_redirect(orig, redir, resolve_dns=False)
        assert res.allowed is False
        assert "private" in res.denial_reason.lower()

    def test_redirect_relative_resolved_and_allowed(self):
        policy = NetworkSecurityPolicy()
        orig = "https://api.example.com/v1/old"
        redir = "/v2/new"
        res = policy.validate_redirect(orig, redir, resolve_dns=False)
        assert res.allowed is True
        assert res.url == "https://api.example.com/v2/new"

    def test_constants_connection_binding_and_max_redirects(self):
        policy = NetworkSecurityPolicy()
        assert policy.connection_binding_required is True
        assert policy.max_redirects == 5
        assert CONNECTION_BINDING_REQUIRED is True
        assert MAX_REDIRECTS == 5


# =============================================================================
# GROUP G: Security Audit Events (security_auditor.py)
# =============================================================================

class TestGroupGSecurityAuditor:
    """Tests for SecurityAuditor and SecurityAuditEvent."""

    def test_audit_event_types_defined(self):
        expected_types = [
            "policy_allowed",
            "policy_denied",
            "confirmation_required",
            "confirmation_completed",
            "authorization_granted",
            "authorization_denied",
            "credential_resolved",
            "credential_missing",
            "network_validated",
            "network_denied",
        ]
        for t in expected_types:
            assert SecurityEventType(t) is not None

    def test_audit_event_creation(self):
        event = SecurityAuditEvent(
            event_type=SecurityEventType.POLICY_ALLOWED,
            catalog_id="cat_1",
            operation_id="op_1",
            policy_outcome="allowed",
        )
        assert event.event_type == SecurityEventType.POLICY_ALLOWED
        assert event.correlation_id is not None
        assert event.timestamp > 0.0

    def test_audit_event_to_dict(self):
        event = SecurityAuditEvent(
            event_type=SecurityEventType.POLICY_DENIED,
            catalog_id="cat_1",
            operation_id="op_1",
            denial_reason="Testing denial",
        )
        d = event.to_dict()
        assert d["event_type"] == "policy_denied"
        assert d["catalog_id"] == "cat_1"
        assert d["denial_reason"] == "Testing denial"

    def test_auditor_emit_records_event(self):
        auditor = SecurityAuditor()
        event = SecurityAuditEvent(
            event_type=SecurityEventType.POLICY_ALLOWED,
            catalog_id="cat_1",
        )
        auditor.emit(event)
        assert len(auditor) == 1
        recorded = auditor.get_events()[0]
        assert recorded.event_type == SecurityEventType.POLICY_ALLOWED

    def test_auditor_redact_secret_always_redacts(self):
        auditor = SecurityAuditor()
        assert auditor.redact_secret("sensitive_value_123") == REDACTED_PLACEHOLDER
        assert auditor.redact_secret("") == REDACTED_PLACEHOLDER

    def test_auditor_sanitizes_bearer_in_denial(self):
        auditor = SecurityAuditor()
        leak = "Failed with token: Bearer abcdef1234567890xyz"
        event = SecurityAuditEvent(
            event_type=SecurityEventType.POLICY_DENIED,
            denial_reason=leak,
        )
        auditor.emit(event)
        recorded = auditor.get_events()[0]
        assert "abcdef1234567890xyz" not in recorded.denial_reason
        assert REDACTED_PLACEHOLDER in recorded.denial_reason

    def test_auditor_sanitizes_api_key_in_denial(self):
        auditor = SecurityAuditor()
        leak = "Header api_key: secret_key_value_12345"
        event = SecurityAuditEvent(
            event_type=SecurityEventType.POLICY_DENIED,
            denial_reason=leak,
        )
        auditor.emit(event)
        recorded = auditor.get_events()[0]
        assert "secret_key_value_12345" not in recorded.denial_reason
        assert REDACTED_PLACEHOLDER in recorded.denial_reason

    def test_auditor_sanitizes_secret_in_details(self):
        auditor = SecurityAuditor()
        event = SecurityAuditEvent(
            event_type=SecurityEventType.POLICY_DENIED,
            details={"msg": "password=super_secret_pwd_999"},
        )
        auditor.emit(event)
        recorded = auditor.get_events()[0]
        assert "super_secret_pwd_999" not in recorded.details["msg"]
        assert REDACTED_PLACEHOLDER in recorded.details["msg"]

    def test_auditor_sanitizes_sk_openai_token(self):
        auditor = SecurityAuditor()
        leak = "Rejected token sk-12345678901234567890abcdef"
        event = SecurityAuditEvent(
            event_type=SecurityEventType.AUTHORIZATION_DENIED,
            denial_reason=leak,
        )
        auditor.emit(event)
        recorded = auditor.get_events()[0]
        assert "sk-12345678901234567890abcdef" not in recorded.denial_reason
        assert REDACTED_PLACEHOLDER in recorded.denial_reason

    def test_auditor_sanitizes_ghp_github_token(self):
        auditor = SecurityAuditor()
        leak = "User provided token ghp_12345678901234567890123456"
        event = SecurityAuditEvent(
            event_type=SecurityEventType.AUTHORIZATION_DENIED,
            denial_reason=leak,
        )
        auditor.emit(event)
        recorded = auditor.get_events()[0]
        assert "ghp_12345678901234567890123456" not in recorded.denial_reason
        assert REDACTED_PLACEHOLDER in recorded.denial_reason

    def test_auditor_filter_by_event_type(self):
        auditor = SecurityAuditor()
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED))
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_DENIED))
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED))

        allowed = auditor.get_events(event_type=SecurityEventType.POLICY_ALLOWED)
        denied = auditor.get_events(event_type=SecurityEventType.POLICY_DENIED)
        assert len(allowed) == 2
        assert len(denied) == 1

    def test_auditor_filter_by_correlation_id(self):
        auditor = SecurityAuditor()
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED, correlation_id="c1"))
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED, correlation_id="c2"))

        assert len(auditor.get_events(correlation_id="c1")) == 1
        assert len(auditor.get_events(correlation_id="c3")) == 0

    def test_auditor_filter_by_catalog_id(self):
        auditor = SecurityAuditor()
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED, catalog_id="cat_a"))
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED, catalog_id="cat_b"))

        assert len(auditor.get_events(catalog_id="cat_a")) == 1

    def test_auditor_max_history_bounded(self):
        auditor = SecurityAuditor(max_history=5)
        for i in range(10):
            auditor.emit(SecurityAuditEvent(
                event_type=SecurityEventType.POLICY_ALLOWED,
                correlation_id=f"corr_{i}",
            ))
        assert len(auditor) == 5
        # Oldest should be corr_5
        assert auditor.get_events()[0].correlation_id == "corr_5"

    def test_auditor_clear_and_len(self):
        auditor = SecurityAuditor()
        auditor.emit(SecurityAuditEvent(event_type=SecurityEventType.POLICY_ALLOWED))
        assert len(auditor) == 1
        auditor.clear()
        assert len(auditor) == 0

    def test_auditor_thread_safe_emit(self):
        auditor = SecurityAuditor()

        def _worker(idx):
            auditor.emit(SecurityAuditEvent(
                event_type=SecurityEventType.POLICY_ALLOWED,
                correlation_id=f"thread_{idx}",
            ))

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(auditor) == 20


# =============================================================================
# GROUP H: Regression & Safety Verification
# =============================================================================

class TestGroupHRegressionAndSafety:
    """Verifies architectural safety invariants and backward compatibility."""

    def test_phase22a_imports_unchanged(self):
        from core.external_api.models import ApiCatalogRecord, CatalogLifecycleState
        from core.external_api.registry import ApiCatalogRegistry
        from core.external_api.normalizer import normalize_api_name, normalize_category, normalize_url
        assert ApiCatalogRecord is not None
        assert CatalogLifecycleState is not None
        assert ApiCatalogRegistry is not None
        assert normalize_api_name is not None
        assert normalize_category is not None
        assert normalize_url is not None

    def test_phase22b_imports_unchanged(self):
        from core.external_api.contract_models import ApiContractRecord, ApiOperation, ContractValidationStatus
        from core.external_api.contract_registry import ContractRegistry
        from core.external_api.capability_resolver import CapabilityResolver
        assert ApiContractRecord is not None
        assert ApiOperation is not None
        assert ContractValidationStatus is not None
        assert ContractRegistry is not None
        assert CapabilityResolver is not None

    def test_phase22c_never_executes_invariant(self):
        assert RISK_NO_EXEC is True
        assert POLICY_NO_EXEC is True
        assert NET_NO_EXEC is True

    def test_validated_contract_does_not_imply_auth_invariant(self):
        assert POLICY_NO_AUTH is True
        assert POLICY_ALLOWED_DOES_NOT_IMPLY_AUTHORIZED is True

    def test_credential_possession_is_not_auth_invariant(self):
        assert CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION is True
        assert CREDENTIAL_POSSESSION_IS_NOT_CONFIRMATION is True

    def _check_no_eval_exec_compile(self, file_path: str):
        with open(file_path, "r", encoding="utf-8") as f:
            source = f.read()
        tree = ast.parse(source, filename=file_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    assert node.func.id not in ("eval", "exec", "compile"), (
                        f"Prohibited call {node.func.id}() detected in {file_path} at line {node.lineno}"
                    )

    def test_no_exec_eval_compile_in_risk_classifier(self):
        path = os.path.join("core", "external_api", "risk_classifier.py")
        self._check_no_eval_exec_compile(path)

    def test_no_exec_eval_compile_in_policy_engine(self):
        path = os.path.join("core", "external_api", "policy_engine.py")
        self._check_no_eval_exec_compile(path)

    def test_no_exec_eval_compile_in_confirmation_binding(self):
        path = os.path.join("core", "external_api", "confirmation_binding.py")
        self._check_no_eval_exec_compile(path)

    def test_no_exec_eval_compile_in_credential_manager(self):
        path = os.path.join("core", "external_api", "credential_manager.py")
        self._check_no_eval_exec_compile(path)

    def test_no_exec_eval_compile_in_network_policy(self):
        path = os.path.join("core", "external_api", "network_policy.py")
        self._check_no_eval_exec_compile(path)

    def test_no_exec_eval_compile_in_security_auditor(self):
        path = os.path.join("core", "external_api", "security_auditor.py")
        self._check_no_eval_exec_compile(path)

    def test_no_outbound_http_calls_during_operations(self, monkeypatch):
        # Ensure that no socket connection is made during classification, policy eval, or URL validation
        mock_connect = MagicMock(side_effect=RuntimeError("Outbound network connection forbidden!"))
        monkeypatch.setattr(socket.socket, "connect", mock_connect)

        classifier = OperationSideEffectClassifier()
        op = make_test_op(method="get", path="/users")
        classifier.classify(op)

        engine = ApiPolicyEngine()
        engine.evaluate(operation=op, contract_validated=True, capability_resolved=True)

        policy = NetworkSecurityPolicy()
        policy.validate_url("https://127.0.0.1/test", resolve_dns=False)

        assert mock_connect.call_count == 0
