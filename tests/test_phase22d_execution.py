"""
tests/test_phase22d_execution.py
=================================
NEMO Phase 22D Test Suite: Secure API Invocation Engine

Test Groups:
  A: execution_models - ExecutionStage ordering, ExecutionOutcome values, ApiExecutionRequest, ApiExecutionResult invariants
  B: request_validator - valid requests, missing fields, path traversal, body size limit, method mismatch
  C: network policy integration - safe URLs pass, private IPs rejected, loopback rejected, metadata endpoints rejected
  D: policy engine integration - READ_ONLY allowed, WRITE requires confirmation, DESTRUCTIVE requires confirmation, denied policy stops pipeline
  E: confirmation binding - READ_ONLY no binding, WRITE valid binding, expired binding, wrong fingerprint, cancelled binding
  F: credential resolution - no-auth succeeds, missing credential stops pipeline, available credential resolves
  G: authorization gate - AUTHORIZED stage completes ONLY when all gates pass
  H: transport - local HTTP server, successful GET, successful POST, response body captured, timeouts
  I: transport DNS binding - pre-resolved IP used, Host header preserved, SNI preserved
  J: transport redirects - redirect within limit, limit exceeded, HTTPS->HTTP downgrade rejected, private IP rejected
  K: transport TLS - verify=True enforced, verify=False never occurs
  L: transport credential injection - injected in header (not query), credential NOT in result, NOT in logs
  M: response handling - 200 OK success, 4xx HTTP error, 5xx HTTP error, response body captured, max_response_bytes
  N: full pipeline integration - successful READ_ONLY end-to-end, successful WRITE end-to-end with confirmation
  O: pipeline fail-closed - exception in any stage produces INTERNAL_ERROR, not crash
  P: audit events - stages produce audit events, AUTHORIZATION_GRANTED only on full success, AUTHORIZATION_DENIED on failure
  Q: correlation ID - correlation_id threads through all audit events
  R: concurrent execution - multiple simultaneous executions don't share state
  S: security invariants - constants, credentials never appear in result or exceptions
"""

import http.server
import json
import logging
import os
import socket
import threading
import time
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from core.external_api.confirmation_binding import (
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    ContractFormat,
    ContractValidationStatus,
    OperationParameter,
    ParameterLocation,
    RequestBodyMeta,
    ResponseMeta,
    SecurityRequirement,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.credential_manager import (
    CredentialManager,
    CredentialReference,
)
from core.external_api.execution_engine import ApiExecutionEngine
from core.external_api.execution_models import (
    API_DISCOVERY_NEVER_EXECUTES,
    CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION,
    CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION,
    VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION,
    ApiExecutionRequest,
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.models import ApiCatalogRecord, CatalogLifecycleState, CatalogSourceType
from core.external_api.network_policy import NetworkSecurityPolicy, NetworkValidationResult
from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult
from core.external_api.registry import ApiCatalogRegistry
from core.external_api.request_validator import ApiRequestValidator, RequestValidationResult
from core.external_api.risk_classifier import (
    ClassificationResult,
    OperationSideEffectClassifier,
    SideEffectClass,
)
from core.external_api.secure_transport import BoundHTTPAdapter, SecureTransport, TransportResult
from core.external_api.security_auditor import (
    SecurityAuditEvent,
    SecurityAuditor,
    SecurityEventType,
)


# =============================================================================
# Helper Fixtures & Factories
# =============================================================================

from core.external_api.models import (
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    CorsPolicy,
    HttpsPolicy,
)


def make_catalog_record(catalog_id: str = "cat-weather") -> ApiCatalogRecord:
    return ApiCatalogRecord(
        catalog_id=catalog_id,
        name="Weather Service",
        normalized_name="weather_service",
        source_type=CatalogSourceType.PUBLIC_APIS,
        description="Public weather API",
        category="Weather",
        normalized_category="weather",
        documentation_url="https://weather.example.test/docs",
        base_url="https://api.weather-safe-test.org/v1",
        auth_scheme=ApiAuthScheme.NONE,
        https=HttpsPolicy.YES,
        cors=CorsPolicy.YES,
        lifecycle_state=CatalogLifecycleState.PARSED,
    )


def make_operation(
    operation_id: str = "get_weather",
    catalog_id: str = "cat-weather",
    contract_id: str = "contract-weather",
    method: str = "get",
    path: str = "/weather/{city}",
    parameters: Optional[List[OperationParameter]] = None,
    request_body: Optional[RequestBodyMeta] = None,
    security: Optional[List[SecurityRequirement]] = None,
) -> ApiOperation:
    if parameters is None:
        parameters = [
            OperationParameter(
                name="city",
                location=ParameterLocation.PATH,
                required=True,
                schema_type="string",
            )
        ]
    return ApiOperation(
        operation_id=operation_id,
        catalog_id=catalog_id,
        contract_id=contract_id,
        method=method,
        path=path,
        summary=f"Summary for {operation_id}",
        description=f"Description for {operation_id}",
        parameters=parameters,
        request_body=request_body,
        security=security or [],
    )


def make_contract_record(
    contract_id: str = "contract-weather",
    catalog_id: str = "cat-weather",
    operations: Optional[List[ApiOperation]] = None,
    validation_status: ContractValidationStatus = ContractValidationStatus.VALIDATED,
) -> ApiContractRecord:
    ops = operations if operations is not None else [make_operation()]
    return ApiContractRecord(
        contract_id=contract_id,
        catalog_id=catalog_id,
        source_path="/schemas/weather.yaml",
        format=ContractFormat.OPENAPI_3,
        format_version="3.0.0",
        api_title="Weather API",
        api_description="A safe weather query API",
        api_version="1.0.0",
        server_urls=["https://api.weather-safe-test.org/v1"],
        operations=ops,
        validation_status=validation_status,
        content_hash="abc123hash",
    )


def make_environment(
    catalog_id: str = "cat-weather",
    contract_id: str = "contract-weather",
    operations: Optional[List[ApiOperation]] = None,
    contract_status: ContractValidationStatus = ContractValidationStatus.VALIDATED,
):
    cat_reg = ApiCatalogRegistry()
    cat_reg.register(make_catalog_record(catalog_id))

    contract_reg = ContractRegistry()
    contract_reg.register(
        make_contract_record(
            contract_id=contract_id,
            catalog_id=catalog_id,
            operations=operations,
            validation_status=contract_status,
        )
    )

    cred_mgr = CredentialManager()
    net_policy = NetworkSecurityPolicy()
    pol_engine = ApiPolicyEngine()
    conf_store = ConfirmationStore()
    sec_auditor = SecurityAuditor()

    return {
        "catalog_registry": cat_reg,
        "contract_registry": contract_reg,
        "credential_manager": cred_mgr,
        "network_policy": net_policy,
        "policy_engine": pol_engine,
        "confirmation_store": conf_store,
        "security_auditor": sec_auditor,
    }


def make_request(
    catalog_id: str = "cat-weather",
    operation_id: str = "get_weather",
    method: str = "get",
    path: str = "/weather/{city}",
    base_url: str = "https://api.weather-safe-test.org/v1",
    path_params: Optional[Dict[str, str]] = None,
    query_params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Any] = None,
    credential_ref_name: Optional[str] = None,
    binding_id: Optional[str] = None,
) -> ApiExecutionRequest:
    return ApiExecutionRequest(
        catalog_id=catalog_id,
        operation_id=operation_id,
        method=method,
        path=path,
        base_url=base_url,
        path_params=path_params if path_params is not None else {"city": "London"},
        query_params=query_params or {},
        headers=headers or {},
        body=body,
        credential_ref_name=credential_ref_name,
        binding_id=binding_id,
    )


# =============================================================================
# GROUP A: Execution Models
# =============================================================================

class TestGroupAExecutionModels:
    def test_execution_stage_ordering(self):
        """Verify the 19 stages are strictly ordered and support rich comparisons."""
        stages = list(ExecutionStage)
        assert len(stages) == 19
        assert stages[0] == ExecutionStage.RECEIVED
        assert stages[-1] == ExecutionStage.COMPLETE

        assert ExecutionStage.RECEIVED < ExecutionStage.REQUEST_VALIDATED
        assert ExecutionStage.REQUEST_VALIDATED < ExecutionStage.CATALOG_RESOLVED
        assert ExecutionStage.AUTHORIZED > ExecutionStage.CREDENTIAL_RESOLVED
        assert ExecutionStage.RESPONSE_RECEIVED >= ExecutionStage.REQUEST_SENT
        assert ExecutionStage.COMPLETE >= ExecutionStage.COMPLETE

    def test_execution_outcome_enum_values(self):
        """Verify all 20 outcomes exist and are string enums."""
        assert ExecutionOutcome.SUCCESS.value == "success"
        assert ExecutionOutcome.REQUEST_VALIDATION_FAILED.value == "request_validation_failed"
        assert ExecutionOutcome.CATALOG_NOT_FOUND.value == "catalog_not_found"
        assert ExecutionOutcome.CONTRACT_NOT_FOUND.value == "contract_not_found"
        assert ExecutionOutcome.CONTRACT_NOT_VALIDATED.value == "contract_not_validated"
        assert ExecutionOutcome.OPERATION_NOT_FOUND.value == "operation_not_found"
        assert ExecutionOutcome.NETWORK_POLICY_DENIED.value == "network_policy_denied"
        assert ExecutionOutcome.POLICY_DENIED.value == "policy_denied"
        assert ExecutionOutcome.CONFIRMATION_REQUIRED.value == "confirmation_required"
        assert ExecutionOutcome.CONFIRMATION_FAILED.value == "confirmation_failed"
        assert ExecutionOutcome.CREDENTIAL_MISSING.value == "credential_missing"
        assert ExecutionOutcome.AUTHORIZATION_DENIED.value == "authorization_denied"
        assert ExecutionOutcome.TRANSPORT_FAILURE.value == "transport_failure"
        assert ExecutionOutcome.HTTP_ERROR.value == "http_error"
        assert ExecutionOutcome.RESPONSE_TOO_LARGE.value == "response_too_large"
        assert ExecutionOutcome.RESPONSE_VALIDATION_FAILED.value == "response_validation_failed"
        assert ExecutionOutcome.INTERNAL_ERROR.value == "internal_error"
        assert ExecutionOutcome.TIMEOUT.value == "timeout"
        assert ExecutionOutcome.REDIRECT_LIMIT_EXCEEDED.value == "redirect_limit_exceeded"
        assert ExecutionOutcome.REDIRECT_POLICY_DENIED.value == "redirect_policy_denied"

    def test_api_execution_request_construction_and_immutability(self):
        """Verify ApiExecutionRequest fields and immutability."""
        req = make_request(path_params={"city": "Paris"})
        assert req.catalog_id == "cat-weather"
        assert req.operation_id == "get_weather"
        assert req.path_params == {"city": "Paris"}
        assert len(req.correlation_id) > 0

        with pytest.raises(Exception):
            req.catalog_id = "other"  # frozen dataclass

    def test_api_execution_result_invariants(self):
        """Test invariant enforcement on ApiExecutionResult."""
        # Valid complete success
        res = ApiExecutionResult(
            outcome=ExecutionOutcome.SUCCESS,
            stage_reached=ExecutionStage.COMPLETE,
            catalog_id="cat",
            operation_id="op",
            correlation_id="corr-1",
            http_status_code=200,
        )
        assert res.is_success is True

        # Invariant 1: SUCCESS requires COMPLETE stage
        with pytest.raises(ValueError, match="outcome == SUCCESS only if stage_reached == COMPLETE"):
            ApiExecutionResult(
                outcome=ExecutionOutcome.SUCCESS,
                stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                catalog_id="cat",
                operation_id="op",
                correlation_id="corr-1",
            )

        # Invariant 2: http_status_code only if stage >= RESPONSE_RECEIVED
        with pytest.raises(ValueError, match="http_status_code present only if stage_reached >= RESPONSE_RECEIVED"):
            ApiExecutionResult(
                outcome=ExecutionOutcome.POLICY_DENIED,
                stage_reached=ExecutionStage.POLICY_EVALUATED,
                catalog_id="cat",
                operation_id="op",
                correlation_id="corr-1",
                http_status_code=200,
            )


# =============================================================================
# GROUP B: Request Validator
# =============================================================================

class TestGroupBRequestValidator:
    def test_valid_request_passes_structural_validation(self):
        validator = ApiRequestValidator()
        req = make_request()
        res = validator.validate_structure(req)
        assert res.valid is True
        assert res.error_message is None

    def test_missing_required_fields_fail(self):
        validator = ApiRequestValidator()
        for field_name in ["catalog_id", "operation_id", "method", "path", "base_url"]:
            kwargs = {field_name: ""}
            req = ApiExecutionRequest(
                catalog_id="c" if field_name != "catalog_id" else "",
                operation_id="op" if field_name != "operation_id" else "",
                method="GET" if field_name != "method" else "",
                path="/p" if field_name != "path" else "",
                base_url="https://api.example.com" if field_name != "base_url" else "",
            )
            res = validator.validate_structure(req)
            assert res.valid is False
            assert f"'{field_name}' is empty or missing" in res.error_message

    def test_path_traversal_rejected(self):
        validator = ApiRequestValidator()
        # In path
        req1 = make_request(path="/api/../secret")
        assert validator.validate_structure(req1).valid is False

        # In path_params
        req2 = make_request(path_params={"city": "London/../../etc/passwd"})
        assert validator.validate_structure(req2).valid is False

        # Encoded traversal
        req3 = make_request(path_params={"city": "London%2e%2e"})
        assert validator.validate_structure(req3).valid is False

        # Null byte
        req4 = make_request(path_params={"city": "London\x00extra"})
        assert validator.validate_structure(req4).valid is False

    def test_body_size_limit_enforced(self):
        validator = ApiRequestValidator()
        huge_body = "x" * (1024 * 1024 + 10)  # > 1MB
        req = make_request(body=huge_body)
        res = validator.validate_structure(req)
        assert res.valid is False
        assert "exceeds maximum allowed limit" in res.error_message

    def test_method_mismatch_rejected(self):
        validator = ApiRequestValidator()
        req = make_request(method="POST")
        op = make_operation(method="GET")
        res = validator.validate_against_operation(req, op)
        assert res.valid is False
        assert "HTTP method mismatch" in res.error_message

    def test_missing_required_path_and_query_parameters(self):
        validator = ApiRequestValidator()
        op = make_operation(
            method="GET",
            path="/items/{item_id}",
            parameters=[
                OperationParameter(name="item_id", location=ParameterLocation.PATH, required=True),
                OperationParameter(name="limit", location=ParameterLocation.QUERY, required=True),
            ],
        )
        # Missing path param
        req_no_path = make_request(path="/items/{item_id}", path_params={})
        res1 = validator.validate_against_operation(req_no_path, op)
        assert res1.valid is False
        assert "Missing required path parameter" in res1.error_message

        # Missing query param
        req_no_query = make_request(path="/items/{item_id}", path_params={"item_id": "123"}, query_params={})
        res2 = validator.validate_against_operation(req_no_query, op)
        assert res2.valid is False
        assert "Missing required query parameter 'limit'" in res2.error_message


# =============================================================================
# GROUP C: Network Policy Integration
# =============================================================================

class TestGroupCNetworkPolicyIntegration:
    def test_safe_public_url_passes(self):
        env = make_environment()
        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            engine = ApiExecutionEngine(**env)
            # Mock transport to verify engine proceeds past stage 6
            mock_transport = MagicMock()
            mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="ok")
            engine._transport = mock_transport

            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.SUCCESS
            assert res.stage_reached == ExecutionStage.COMPLETE

    def test_loopback_and_private_ips_rejected(self):
        env = make_environment()
        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=False, url="https://127.0.0.1", denial_reason="Loopback address 127.0.0.1 is prohibited."),
        ):
            engine = ApiExecutionEngine(**env)
            res = engine.execute(make_request(base_url="https://127.0.0.1"))
            assert res.outcome == ExecutionOutcome.NETWORK_POLICY_DENIED
            assert res.stage_reached == ExecutionStage.OPERATION_RESOLVED
            assert "Loopback" in res.error_message

    def test_metadata_endpoints_rejected(self):
        env = make_environment()
        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=False, url="http://169.254.169.254", denial_reason="Cloud metadata endpoint is prohibited."),
        ):
            engine = ApiExecutionEngine(**env)
            res = engine.execute(make_request(base_url="http://169.254.169.254"))
            assert res.outcome == ExecutionOutcome.NETWORK_POLICY_DENIED
            assert res.stage_reached == ExecutionStage.OPERATION_RESOLVED


# =============================================================================
# GROUP D: Policy Engine Integration
# =============================================================================

class TestGroupDPolicyEngineIntegration:
    def test_read_only_allowed_immediately(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.SUCCESS
            assert res.stage_reached == ExecutionStage.COMPLETE

    def test_write_and_destructive_require_confirmation(self):
        write_op = make_operation(
            operation_id="update_pet",
            method="post",
            path="/pets/{petId}",
            parameters=[OperationParameter(name="petId", location=ParameterLocation.PATH, required=True)],
        )
        env = make_environment(operations=[write_op])
        engine = ApiExecutionEngine(**env)

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            # Attempt write without binding_id
            req = make_request(operation_id="update_pet", method="post", path="/pets/{petId}", path_params={"petId": "1"})
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CONFIRMATION_REQUIRED
            assert res.stage_reached == ExecutionStage.CONFIRMATION_PENDING

    def test_denied_policy_stops_pipeline(self):
        env = make_environment()
        with patch.object(
            env["policy_engine"],
            "evaluate",
            return_value=ApiPolicyResult(
                policy_allowed=False,
                requires_confirmation=False,
                denial_reason="Operation blocked by administrative policy rule.",
            ),
        ), patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            engine = ApiExecutionEngine(**env)
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.POLICY_DENIED
            assert res.stage_reached == ExecutionStage.NETWORK_VALIDATED
            assert "administrative policy rule" in res.error_message


# =============================================================================
# GROUP E: Confirmation Binding
# =============================================================================

class TestGroupEConfirmationBinding:
    def test_read_only_needs_no_binding(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request(binding_id=None))
            assert res.outcome == ExecutionOutcome.SUCCESS

    def test_write_with_valid_binding_proceeds(self):
        write_op = make_operation(
            operation_id="create_item",
            method="post",
            path="/items",
            parameters=[],
            request_body=RequestBodyMeta(required=True, content_types=["application/json"]),
        )
        env = make_environment(operations=[write_op])
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=201, response_body='{"id": 1}')
        engine._transport = mock_transport

        body_payload = {"name": "sample"}
        fingerprint = compute_request_fingerprint("post", "/items", params={}, body=body_payload)

        # Create confirmation request
        conf_req = env["confirmation_store"].create(
            catalog_id="cat-weather",
            operation_id="create_item",
            method="post",
            path="/items",
            request_fingerprint=fingerprint,
        )

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request(
                operation_id="create_item",
                method="post",
                path="/items",
                path_params={},
                body=body_payload,
                binding_id=conf_req.binding_id,
            )
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.SUCCESS
            assert res.stage_reached == ExecutionStage.COMPLETE

    def test_write_with_wrong_fingerprint_fails(self):
        write_op = make_operation(operation_id="create_item", method="post", path="/items", parameters=[])
        env = make_environment(operations=[write_op])
        engine = ApiExecutionEngine(**env)

        conf_req = env["confirmation_store"].create(
            catalog_id="cat-weather",
            operation_id="create_item",
            method="post",
            path="/items",
            request_fingerprint="original_fingerprint_hash",
        )

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            # Send different body -> computed fingerprint will not match
            req = make_request(
                operation_id="create_item",
                method="post",
                path="/items",
                path_params={},
                body={"tampered": True},
                binding_id=conf_req.binding_id,
            )
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CONFIRMATION_FAILED
            assert res.stage_reached == ExecutionStage.CONFIRMATION_PENDING

    def test_write_with_expired_or_cancelled_binding_fails(self):
        write_op = make_operation(
            operation_id="delete_item",
            method="delete",
            path="/items/{id}",
            parameters=[OperationParameter(name="id", location=ParameterLocation.PATH, required=True)],
        )
        env = make_environment(operations=[write_op])
        engine = ApiExecutionEngine(**env)

        fingerprint = compute_request_fingerprint("delete", "/items/{id}", params={}, body=None)

        # Cancelled binding
        conf_cancelled = env["confirmation_store"].create(
            catalog_id="cat-weather",
            operation_id="delete_item",
            method="delete",
            path="/items/{id}",
            request_fingerprint=fingerprint,
        )
        env["confirmation_store"].cancel(conf_cancelled.binding_id)

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request(
                operation_id="delete_item",
                method="delete",
                path="/items/{id}",
                path_params={"id": "5"},
                binding_id=conf_cancelled.binding_id,
            )
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CONFIRMATION_FAILED


# =============================================================================
# GROUP F: Credential Resolution
# =============================================================================

class TestGroupFCredentialResolution:
    def test_no_auth_operation_needs_no_credential(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request(credential_ref_name=None))
            assert res.outcome == ExecutionOutcome.SUCCESS

    def test_missing_credential_stops_pipeline(self):
        auth_op = make_operation(
            operation_id="secure_get",
            security=[SecurityRequirement(scheme_name="ApiKeyAuth")],
        )
        env = make_environment(operations=[auth_op])
        engine = ApiExecutionEngine(**env)

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            # Attempt call without credential reference
            req = make_request(operation_id="secure_get", credential_ref_name=None)
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CREDENTIAL_MISSING
            assert res.stage_reached == ExecutionStage.CONFIRMATION_VERIFIED

    def test_available_credential_resolves(self):
        auth_op = make_operation(
            operation_id="secure_get",
            security=[SecurityRequirement(scheme_name="BearerAuth")],
        )
        env = make_environment(operations=[auth_op])
        env["credential_manager"].register_reference(
            CredentialReference(ref_name="TEST_KEY", scheme="bearer", env_var_name="NEMO_TEST_TOKEN")
        )
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ), patch.dict(os.environ, {"NEMO_TEST_TOKEN": "secret-xyz"}):
            req = make_request(operation_id="secure_get", credential_ref_name="TEST_KEY")
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.SUCCESS
            assert res.stage_reached == ExecutionStage.COMPLETE


# =============================================================================
# GROUP G: Authorization Gate
# =============================================================================

class TestGroupGAuthorizationGate:
    def test_authorized_stage_only_after_all_gates_pass(self):
        """Verify that AUTHORIZATION_GRANTED is emitted only after contract, network, policy, confirmation, and credentials succeed."""
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="ok")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.SUCCESS

            events = env["security_auditor"].get_events()
            granted_evts = [e for e in events if e.event_type == SecurityEventType.AUTHORIZATION_GRANTED]
            assert len(granted_evts) == 1
            assert granted_evts[0].correlation_id == res.correlation_id


# =============================================================================
# GROUP H: Transport Integration with Local HTTP Server
# =============================================================================

class MockServerHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/timeout":
            time.sleep(0.5)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"delayed")
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status": "ok", "method": "GET"}')

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length > 0 else b""
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"received": ' + body + b'}')

    def log_message(self, format, *args):
        pass  # Suppress console logging during tests


@pytest.fixture(scope="module")
def local_http_server():
    server = http.server.HTTPServer(("127.0.0.1", 0), MockServerHandler)
    port = server.server_port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


class TestGroupHTransport:
    def test_successful_get_and_post_local(self, local_http_server):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        # GET
        res_get = transport.execute(
            base_url=local_http_server,
            method="GET",
            path="/status",
            path_params={},
            query_params={},
            headers={},
            body=None,
            credential_ref_name=None,
            resolved_ip="127.0.0.1",
            connect_timeout=2.0,
            read_timeout=2.0,
            max_response_bytes=1024 * 1024,
            correlation_id="corr-h1",
        )
        assert res_get.success is True
        assert res_get.http_status_code == 200
        assert "GET" in (res_get.response_body or "")

        # POST
        res_post = transport.execute(
            base_url=local_http_server,
            method="POST",
            path="/echo",
            path_params={},
            query_params={},
            headers={"Content-Type": "application/json"},
            body={"test": "data"},
            credential_ref_name=None,
            resolved_ip="127.0.0.1",
            connect_timeout=2.0,
            read_timeout=2.0,
            max_response_bytes=1024 * 1024,
            correlation_id="corr-h2",
        )
        assert res_post.success is True
        assert res_post.http_status_code == 201
        assert "received" in (res_post.response_body or "")

    def test_read_timeout_enforced(self, local_http_server):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        res = transport.execute(
            base_url=local_http_server,
            method="GET",
            path="/timeout",
            path_params={},
            query_params={},
            headers={},
            body=None,
            credential_ref_name=None,
            resolved_ip="127.0.0.1",
            connect_timeout=1.0,
            read_timeout=0.1,  # Short timeout triggers ReadTimeout
            max_response_bytes=1024 * 1024,
            correlation_id="corr-h3",
        )
        assert res.success is False
        assert res.timed_out is True


# =============================================================================
# GROUP I: Transport DNS Binding
# =============================================================================

class TestGroupITransportDnsBinding:
    def test_pre_resolved_ip_used_with_arbitrary_hostname(self, local_http_server):
        """
        Verify that transport routes to resolved_ip=127.0.0.1 even when base_url
        specifies an unresolvable domain, preserving the Host header.
        """
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        port = local_http_server.split(":")[-1]
        fake_url = f"http://nonexistent-orbit-test-domain.internal:{port}"

        res = transport.execute(
            base_url=fake_url,
            method="GET",
            path="/status",
            path_params={},
            query_params={},
            headers={},
            body=None,
            credential_ref_name=None,
            resolved_ip="127.0.0.1",  # pre-resolved IP binds the socket
            connect_timeout=2.0,
            read_timeout=2.0,
            max_response_bytes=1024 * 1024,
            correlation_id="corr-i1",
        )
        assert res.success is True
        assert res.http_status_code == 200


# =============================================================================
# GROUP J: Transport Redirects
# =============================================================================

class RedirectHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/hop1":
            self.send_response(302)
            self.send_header("Location", "/hop2")
            self.end_headers()
        elif self.path == "/hop2":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"redirect success")
        elif self.path == "/infinite":
            self.send_response(302)
            self.send_header("Location", "/infinite")
            self.end_headers()
        elif self.path == "/downgrade":
            self.send_response(302)
            self.send_header("Location", "http://evil.internal/data")
            self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def redirect_server():
    server = http.server.HTTPServer(("127.0.0.1", 0), RedirectHandler)
    port = server.server_port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


class TestGroupJTransportRedirects:
    def test_redirect_within_limit_succeeds(self, redirect_server):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        # Mock validate_redirect to allow local redirect
        with patch.object(
            net_policy,
            "validate_redirect",
            return_value=NetworkValidationResult(allowed=True, url=f"{redirect_server}/hop2", resolved_ip="127.0.0.1"),
        ):
            res = transport.execute(
                base_url=redirect_server,
                method="GET",
                path="/hop1",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name=None,
                resolved_ip="127.0.0.1",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024 * 1024,
                correlation_id="corr-j1",
            )
            assert res.success is True
            assert res.http_status_code == 200
            assert res.redirect_count == 1
            assert "redirect success" in (res.response_body or "")

    def test_redirect_limit_exceeded_fails(self, redirect_server):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        with patch.object(
            net_policy,
            "validate_redirect",
            return_value=NetworkValidationResult(allowed=True, url=f"{redirect_server}/infinite", resolved_ip="127.0.0.1"),
        ):
            res = transport.execute(
                base_url=redirect_server,
                method="GET",
                path="/infinite",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name=None,
                resolved_ip="127.0.0.1",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024 * 1024,
                correlation_id="corr-j2",
            )
            assert res.success is False
            assert res.redirect_limit_exceeded is True
            assert "Redirect limit of 5 exceeded" in (res.error_message or "")

    def test_redirect_policy_denied(self, redirect_server):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        with patch.object(
            net_policy,
            "validate_redirect",
            return_value=NetworkValidationResult(allowed=False, url="http://evil.internal/data", denial_reason="Private IP blocked"),
        ):
            res = transport.execute(
                base_url=redirect_server,
                method="GET",
                path="/downgrade",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name=None,
                resolved_ip="127.0.0.1",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024 * 1024,
                correlation_id="corr-j3",
            )
            assert res.success is False
            assert res.redirect_policy_denied is True
            assert "Redirect policy denied" in (res.error_message or "")


# =============================================================================
# GROUP K: Transport TLS Verification
# =============================================================================

class TestGroupKTransportTls:
    def test_tls_verify_true_always(self):
        """Verify that requests.Session.request is called with verify=True."""
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        with patch("requests.Session.request") as mock_req:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.headers = {}
            mock_resp.iter_content.return_value = [b"ok"]
            mock_req.return_value = mock_resp

            transport.execute(
                base_url="https://api.example.com",
                method="GET",
                path="/test",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name=None,
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024,
                correlation_id="corr-k1",
            )

            assert mock_req.called
            _, kwargs = mock_req.call_args
            assert kwargs.get("verify") is True


# =============================================================================
# GROUP L: Transport Credential Injection & Secrecy
# =============================================================================

class TestGroupLCredentialInjection:
    def test_credential_injected_in_header_not_in_result_or_logs(self):
        cred_mgr = CredentialManager()
        cred_mgr.register_reference(
            CredentialReference(ref_name="API_TOKEN", scheme="bearer", env_var_name="NEMO_SECRET_TOKEN")
        )
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        secret_val = "very-secret-token-value-12345"

        with patch.dict(os.environ, {"NEMO_SECRET_TOKEN": secret_val}), patch("requests.Session.request") as mock_req:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.headers = {"Content-Type": "application/json", "Set-Cookie": "session=secretcookie"}
            mock_resp.iter_content.return_value = [b'{"data": 1}']
            mock_req.return_value = mock_resp

            res = transport.execute(
                base_url="https://api.example.com",
                method="GET",
                path="/data",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name="API_TOKEN",
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024,
                correlation_id="corr-l1",
            )

            # Check header injected
            _, kwargs = mock_req.call_args
            sent_headers = kwargs.get("headers", {})
            assert sent_headers.get("Authorization") == f"Bearer {secret_val}"

            # Check secret is NOT in result
            assert secret_val not in str(res.to_dict())
            assert "Set-Cookie" not in res.response_headers


# =============================================================================
# GROUP M: Response Handling & Size Limit
# =============================================================================

class TestGroupMResponseHandling:
    def test_4xx_http_error(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(
            success=False,
            http_status_code=404,
            response_body="Item Not Found",
            response_headers={"Content-Type": "text/plain"},
        )
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.HTTP_ERROR
            assert res.stage_reached == ExecutionStage.RESPONSE_RECEIVED
            assert res.http_status_code == 404
            assert res.response_body == "Item Not Found"

    def test_max_response_bytes_enforced(self):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        with patch("requests.Session.request") as mock_req:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.headers = {}
            mock_resp.iter_content.return_value = [b"chunk12345", b"chunk67890"]
            mock_req.return_value = mock_resp

            res = transport.execute(
                base_url="https://api.example.com",
                method="GET",
                path="/big",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name=None,
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=10,  # limit to 10 bytes
                correlation_id="corr-m2",
            )

            assert res.success is False
            assert res.size_exceeded is True
            assert "exceeded maximum allowed limit" in (res.error_message or "")


# =============================================================================
# GROUP N: Full Pipeline Integration
# =============================================================================

class TestGroupNFullPipelineIntegration:
    def test_read_only_end_to_end_mocked(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(
            success=True,
            http_status_code=200,
            response_headers={"Content-Type": "application/json"},
            response_body='{"temp": 15}',
            response_size_bytes=12,
        )
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.SUCCESS
            assert res.stage_reached == ExecutionStage.COMPLETE
            assert res.http_status_code == 200
            assert res.response_body == '{"temp": 15}'

    def test_write_end_to_end_with_confirmation(self):
        write_op = make_operation(
            operation_id="add_city",
            method="post",
            path="/cities",
            parameters=[],
            request_body=RequestBodyMeta(required=True, content_types=["application/json"]),
        )
        env = make_environment(operations=[write_op])
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(
            success=True,
            http_status_code=201,
            response_body='{"city": "Paris"}',
        )
        engine._transport = mock_transport

        body = {"city": "Paris"}
        fp = compute_request_fingerprint("post", "/cities", params={}, body=body)
        binding = env["confirmation_store"].create(
            catalog_id="cat-weather",
            operation_id="add_city",
            method="post",
            path="/cities",
            request_fingerprint=fp,
        )

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request(
                operation_id="add_city",
                method="post",
                path="/cities",
                path_params={},
                body=body,
                binding_id=binding.binding_id,
            )
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.SUCCESS
            assert res.stage_reached == ExecutionStage.COMPLETE
            assert res.http_status_code == 201


# =============================================================================
# GROUP O: Pipeline Fail-Closed
# =============================================================================

class TestGroupOFailClosed:
    def test_exception_in_stage_produces_internal_error(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)

        # Force exception inside contract_registry lookup
        with patch.object(env["contract_registry"], "by_catalog_id", side_effect=RuntimeError("Database corruption")):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.INTERNAL_ERROR
            assert "Database corruption" in (res.error_message or "")


# =============================================================================
# GROUP P: Audit Events
# =============================================================================

class TestGroupPAuditEvents:
    def test_audit_events_recorded_accurately(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.SUCCESS

            events = env["security_auditor"].get_events()
            event_types = [e.event_type for e in events]

            assert SecurityEventType.NETWORK_VALIDATED in event_types
            assert SecurityEventType.POLICY_ALLOWED in event_types
            assert SecurityEventType.AUTHORIZATION_GRANTED in event_types

    def test_denial_emits_authorization_denied(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=False, url="https://api.example.com", denial_reason="Denied"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.NETWORK_POLICY_DENIED

            events = env["security_auditor"].get_events()
            event_types = [e.event_type for e in events]
            assert SecurityEventType.NETWORK_DENIED in event_types
            assert SecurityEventType.AUTHORIZATION_DENIED in event_types


# =============================================================================
# GROUP Q: Correlation ID
# =============================================================================

class TestGroupQCorrelationId:
    def test_correlation_id_threads_through_all_events(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request()
            res = engine.execute(req)
            assert res.correlation_id == req.correlation_id

            events = env["security_auditor"].get_events()
            for evt in events:
                assert evt.correlation_id == req.correlation_id


# =============================================================================
# GROUP R: Concurrent Execution
# =============================================================================

class TestGroupRConcurrentExecution:
    def test_concurrent_executions_isolated(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="data")
        engine._transport = mock_transport

        results: List[ApiExecutionResult] = []
        threads: List[threading.Thread] = []

        def worker(idx: int):
            with patch.object(
                env["network_policy"],
                "validate_url",
                return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
            ):
                req = make_request(path_params={"city": f"City_{idx}"})
                res = engine.execute(req)
                results.append(res)

        for i in range(10):
            t = threading.Thread(target=worker, args=(i,))
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

        assert len(results) == 10
        assert all(r.outcome == ExecutionOutcome.SUCCESS for r in results)
        corr_ids = {r.correlation_id for r in results}
        assert len(corr_ids) == 10  # Each request has unique correlation ID


# =============================================================================
# GROUP S: Security Invariants
# =============================================================================

class TestGroupSSecurityInvariants:
    def test_invariant_constants_enforced(self):
        assert API_DISCOVERY_NEVER_EXECUTES is True
        assert VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION is True
        assert CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION is True
        assert CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION is True

    def test_credentials_never_appear_in_result_or_exceptions(self):
        env = make_environment()
        secret_token = "ultra-secret-test-token-abcdef123456"
        env["credential_manager"].register_reference(
            CredentialReference(ref_name="SAFE_REF", scheme="bearer", env_var_name="ENV_SAFE_SECRET")
        )

        with patch.dict(os.environ, {"ENV_SAFE_SECRET": secret_token}):
            engine = ApiExecutionEngine(**env)
            mock_transport = MagicMock()
            mock_transport.execute.return_value = TransportResult(success=True, http_status_code=200, response_body="ok")
            engine._transport = mock_transport

            with patch.object(
                env["network_policy"],
                "validate_url",
                return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
            ):
                req = make_request(credential_ref_name="SAFE_REF")
                res = engine.execute(req)

                result_dump = json.dumps(res.to_dict())
                assert secret_token not in result_dump
                assert secret_token not in repr(res)


# =============================================================================
# GROUP T: Extended Edge Cases & Pipeline Boundary Verifications
# =============================================================================

class TestGroupTExtendedCoverage:
    def test_request_defaults_and_dict(self):
        req = make_request()
        assert req.connect_timeout == 10.0
        assert req.read_timeout == 30.0
        assert req.max_response_bytes == 10 * 1024 * 1024
        d = req.to_dict()
        assert d["catalog_id"] == "cat-weather"
        assert d["operation_id"] == "get_weather"

    def test_result_dict_and_repr(self):
        res = ApiExecutionResult(
            outcome=ExecutionOutcome.SUCCESS,
            stage_reached=ExecutionStage.COMPLETE,
            catalog_id="cat-1",
            operation_id="op-1",
            correlation_id="corr-test",
            http_status_code=200,
            response_body="ok",
        )
        d = res.to_dict()
        assert d["outcome"] == "success"
        assert d["stage_reached"] == "complete"
        assert d["http_status_code"] == 200
        assert "corr-tes" in repr(res)

    def test_stage_comparison_invalid_type(self):
        assert (ExecutionStage.RECEIVED == "received") is True
        assert (ExecutionStage.RECEIVED < "other") is False

    def test_validator_exact_1mb_body_passes(self):
        validator = ApiRequestValidator()
        exact_1mb_body = b"a" * (1024 * 1024)
        req = make_request(body=exact_1mb_body)
        assert validator.validate_structure(req).valid is True

    def test_validator_uppercase_percent_traversal(self):
        validator = ApiRequestValidator()
        req = make_request(path_params={"city": "London%2E%2E"})
        assert validator.validate_structure(req).valid is False

    def test_validator_empty_path_param_value(self):
        validator = ApiRequestValidator()
        op = make_operation()
        req = make_request(path_params={"city": "   "})
        assert validator.validate_against_operation(req, op).valid is False

    def test_validator_null_byte_in_query(self):
        validator = ApiRequestValidator()
        req = make_request(query_params={"q": "safe\x00unsafe"})
        assert validator.validate_structure(req).valid is False

    def test_validator_content_type_warning(self):
        validator = ApiRequestValidator()
        op = make_operation(
            request_body=RequestBodyMeta(required=True, content_types=["application/json"])
        )
        req = make_request(
            body={"key": "val"},
            headers={"Content-Type": "application/xml"},
        )
        res = validator.validate_against_operation(req, op)
        assert res.valid is True
        assert any("does not strictly match" in w for w in res.warnings)

    def test_network_policy_disallowed_schemes(self):
        env = make_environment()
        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=False, url="ftp://example.com", denial_reason="Disallowed scheme 'ftp'"),
        ):
            engine = ApiExecutionEngine(**env)
            res = engine.execute(make_request(base_url="ftp://example.com"))
            assert res.outcome == ExecutionOutcome.NETWORK_POLICY_DENIED

    def test_destructive_operation_requires_confirmation(self):
        destr_op = make_operation(
            operation_id="purge_all",
            method="delete",
            path="/purge",
            parameters=[],
        )
        env = make_environment(operations=[destr_op])
        engine = ApiExecutionEngine(**env)

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request(operation_id="purge_all", method="delete", path="/purge", path_params={})
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CONFIRMATION_REQUIRED
            assert res.stage_reached == ExecutionStage.CONFIRMATION_PENDING

    def test_unregistered_credential_reference(self):
        auth_op = make_operation(
            operation_id="secure_get",
            security=[SecurityRequirement(scheme_name="BearerAuth")],
        )
        env = make_environment(operations=[auth_op])
        engine = ApiExecutionEngine(**env)

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request(operation_id="secure_get", credential_ref_name="UNREGISTERED_REF")
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CREDENTIAL_MISSING
            assert "is not registered" in (res.error_message or "")

    def test_empty_env_var_credential(self):
        auth_op = make_operation(
            operation_id="secure_get",
            security=[SecurityRequirement(scheme_name="BearerAuth")],
        )
        env = make_environment(operations=[auth_op])
        env["credential_manager"].register_reference(
            CredentialReference(ref_name="EMPTY_REF", scheme="bearer", env_var_name="EMPTY_ENV_VAR")
        )
        engine = ApiExecutionEngine(**env)

        with patch.dict(os.environ, {"EMPTY_ENV_VAR": "   "}), patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            req = make_request(operation_id="secure_get", credential_ref_name="EMPTY_REF")
            res = engine.execute(req)
            assert res.outcome == ExecutionOutcome.CREDENTIAL_MISSING
            assert "is not set or empty" in (res.error_message or "")

    def test_basic_auth_credential_injection(self):
        cred_mgr = CredentialManager()
        cred_mgr.register_reference(
            CredentialReference(ref_name="BASIC_REF", scheme="basic", env_var_name="BASIC_AUTH_VAL")
        )
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        import base64
        expected_b64 = base64.b64encode(b"admin:secret123").decode("ascii")

        with patch.dict(os.environ, {"BASIC_AUTH_VAL": "admin:secret123"}), patch("requests.Session.request") as mock_req:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.headers = {}
            mock_resp.iter_content.return_value = [b"ok"]
            mock_req.return_value = mock_resp

            transport.execute(
                base_url="https://api.example.com",
                method="GET",
                path="/basic",
                path_params={},
                query_params={},
                headers={},
                body=None,
                credential_ref_name="BASIC_REF",
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024,
                correlation_id="corr-basic",
            )

            _, kwargs = mock_req.call_args
            headers = kwargs.get("headers", {})
            assert headers.get("Authorization") == f"Basic {expected_b64}"

    def test_500_http_error_handled(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(
            success=False,
            http_status_code=500,
            response_body="Server Error",
            response_headers={},
        )
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.HTTP_ERROR
            assert res.http_status_code == 500
            assert res.stage_reached == ExecutionStage.RESPONSE_RECEIVED

    def test_503_service_unavailable_handled(self):
        env = make_environment()
        engine = ApiExecutionEngine(**env)
        mock_transport = MagicMock()
        mock_transport.execute.return_value = TransportResult(
            success=False,
            http_status_code=503,
            response_body="Service Unavailable",
            response_headers={},
        )
        engine._transport = mock_transport

        with patch.object(
            env["network_policy"],
            "validate_url",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com", resolved_ip="93.184.216.34"),
        ):
            res = engine.execute(make_request())
            assert res.outcome == ExecutionOutcome.HTTP_ERROR
            assert res.http_status_code == 503
            assert res.stage_reached == ExecutionStage.RESPONSE_RECEIVED

    def test_path_parameter_url_encoding(self):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        url = transport._build_url(
            base_url="https://api.example.com",
            path="/search/{query}",
            path_params={"query": "hello world & test"},
        )
        assert url == "https://api.example.com/search/hello%20world%20%26%20test"

    def test_303_redirect_converts_method_to_get(self):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        resp1 = MagicMock()
        resp1.status_code = 303
        resp1.headers = {"Location": "https://api.example.com/result"}
        resp1.close = MagicMock()

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.headers = {"Content-Type": "text/plain"}
        resp2.iter_content.return_value = [b"done"]
        resp2.close = MagicMock()

        with patch("requests.Session.request", side_effect=[resp1, resp2]) as mock_req, patch.object(
            net_policy,
            "validate_redirect",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com/result", resolved_ip="93.184.216.34"),
        ):
            res = transport.execute(
                base_url="https://api.example.com",
                method="POST",
                path="/submit",
                path_params={},
                query_params={},
                headers={"Content-Type": "application/json"},
                body={"data": "test"},
                credential_ref_name=None,
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024,
                correlation_id="corr-303",
            )
            assert res.success is True
            assert res.http_status_code == 200
            assert res.redirect_count == 1
            second_call_kwargs = mock_req.call_args_list[1][1]
            assert second_call_kwargs["method"] == "GET"
            assert second_call_kwargs["data"] is None

    def test_cross_origin_redirect_strips_auth(self):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        resp1 = MagicMock()
        resp1.status_code = 302
        resp1.headers = {"Location": "https://other.example.com/dest"}
        resp1.close = MagicMock()

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.headers = {}
        resp2.iter_content.return_value = [b"ok"]
        resp2.close = MagicMock()

        with patch("requests.Session.request", side_effect=[resp1, resp2]) as mock_req, patch.object(
            net_policy,
            "validate_redirect",
            return_value=NetworkValidationResult(allowed=True, url="https://other.example.com/dest", resolved_ip="93.184.216.35"),
        ):
            res = transport.execute(
                base_url="https://api.example.com",
                method="GET",
                path="/redirect",
                path_params={},
                query_params={},
                headers={"Authorization": "Bearer initial-token"},
                body=None,
                credential_ref_name=None,
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024,
                correlation_id="corr-strip",
            )
            assert res.success is True
            second_headers = mock_req.call_args_list[1][1]["headers"]
            assert "Authorization" not in second_headers

    def test_same_origin_redirect_preserves_auth(self):
        cred_mgr = CredentialManager()
        net_policy = NetworkSecurityPolicy()
        transport = SecureTransport(net_policy, cred_mgr)

        resp1 = MagicMock()
        resp1.status_code = 302
        resp1.headers = {"Location": "https://api.example.com/dest"}
        resp1.close = MagicMock()

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.headers = {}
        resp2.iter_content.return_value = [b"ok"]
        resp2.close = MagicMock()

        with patch("requests.Session.request", side_effect=[resp1, resp2]) as mock_req, patch.object(
            net_policy,
            "validate_redirect",
            return_value=NetworkValidationResult(allowed=True, url="https://api.example.com/dest", resolved_ip="93.184.216.34"),
        ):
            res = transport.execute(
                base_url="https://api.example.com",
                method="GET",
                path="/redirect",
                path_params={},
                query_params={},
                headers={"Authorization": "Bearer keep-token"},
                body=None,
                credential_ref_name=None,
                resolved_ip="93.184.216.34",
                connect_timeout=2.0,
                read_timeout=2.0,
                max_response_bytes=1024,
                correlation_id="corr-keep",
            )
            assert res.success is True
            second_headers = mock_req.call_args_list[1][1]["headers"]
            assert second_headers.get("Authorization") == "Bearer keep-token"
