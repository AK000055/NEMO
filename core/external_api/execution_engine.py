"""
core/external_api/execution_engine.py
======================================
NEMO Phase 22D -- Authoritative Secure API Invocation Engine

The single authoritative execution pipeline for external API operations in NEMO.
There are no competing execution paths.

CRITICAL INVARIANTS:
  - API_DISCOVERY_NEVER_EXECUTES = True
  - VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
  - CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION = True
  - CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION = True
  - Credential values NEVER appear in logs, results, exceptions, or audit events.

AUTHORIZATION ARCHITECTURE:
  Phase 22C ApiPolicyResult.authorized is ALWAYS False. This engine is the ONLY
  place where authorization is granted (Stage 11), strictly when:
    1. Contract is validated in ContractRegistry
    2. Operation is resolved in Contract
    3. Network destination passes NetworkSecurityPolicy
    4. PolicyEngine permits the operation (policy_allowed=True)
    5. If requires_confirmation=True, a valid unexpired ConfirmationRequest binding
       is confirmed with matching parameter fingerprint
    6. If credentials required, valid CredentialReference resolves via CredentialManager
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.external_api.confirmation_binding import (
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    ContractValidationStatus,
)
from core.external_api.contract_registry import ContractRegistry
from core.external_api.credential_manager import CredentialManager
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
from core.external_api.network_policy import NetworkSecurityPolicy
from core.external_api.policy_engine import ApiPolicyEngine
from core.external_api.registry import ApiCatalogRegistry
from core.external_api.request_validator import ApiRequestValidator
from core.external_api.secure_transport import SecureTransport, TransportResult
from core.external_api.security_auditor import SecurityAuditEvent, SecurityAuditor, SecurityEventType

log = logging.getLogger("orbit.external_api.execution_engine")


class ApiExecutionEngine:
    """
    The ONE authoritative Phase 22D execution engine.
    Executes external API requests through an immutable 19-stage pipeline.
    """

    API_DISCOVERY_NEVER_EXECUTES: bool = API_DISCOVERY_NEVER_EXECUTES
    VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION: bool = VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION
    CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION: bool = CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION
    CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION: bool = CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION

    def __init__(
        self,
        catalog_registry: ApiCatalogRegistry,
        contract_registry: ContractRegistry,
        credential_manager: CredentialManager,
        network_policy: NetworkSecurityPolicy,
        policy_engine: ApiPolicyEngine,
        confirmation_store: ConfirmationStore,
        security_auditor: SecurityAuditor,
        transport: Optional[SecureTransport] = None,
        validator: Optional[ApiRequestValidator] = None,
    ) -> None:
        self._catalog_registry = catalog_registry
        self._contract_registry = contract_registry
        self._credential_manager = credential_manager
        self._network_policy = network_policy
        self._policy_engine = policy_engine
        self._confirmation_store = confirmation_store
        self._security_auditor = security_auditor
        self._transport = transport or SecureTransport(network_policy, credential_manager)
        self._validator = validator or ApiRequestValidator()

    def execute(self, request: ApiExecutionRequest) -> ApiExecutionResult:
        """
        Execute an external API operation through the full 19-stage pipeline.
        Fails closed at every stage with structured audit logging.
        """
        start_time = time.monotonic()
        audit_events: List[str] = []
        warnings: List[str] = []
        current_stage = ExecutionStage.RECEIVED

        def _elapsed() -> float:
            return (time.monotonic() - start_time) * 1000.0

        def _emit_audit(event_type: SecurityEventType, **kwargs) -> str:
            evt = SecurityAuditEvent(
                event_type=event_type,
                correlation_id=request.correlation_id,
                catalog_id=getattr(request, "catalog_id", None),
                operation_id=getattr(request, "operation_id", None),
                **kwargs,
            )
            self._security_auditor.emit(evt)
            audit_events.append(evt.correlation_id)
            return evt.correlation_id

        def _fail(
            outcome: ExecutionOutcome,
            stage_reached: ExecutionStage,
            error_message: Optional[str] = None,
            http_status_code: Optional[int] = None,
            response_body: Optional[str] = None,
            response_headers: Optional[Dict[str, str]] = None,
            response_size_bytes: int = 0,
            redirect_count: int = 0,
        ) -> ApiExecutionResult:
            safe_error = self._security_auditor.sanitize_text(error_message or "") if error_message else None
            return ApiExecutionResult(
                outcome=outcome,
                stage_reached=stage_reached,
                catalog_id=getattr(request, "catalog_id", ""),
                operation_id=getattr(request, "operation_id", ""),
                correlation_id=getattr(request, "correlation_id", ""),
                http_status_code=http_status_code,
                response_headers=response_headers or {},
                response_body=response_body,
                response_size_bytes=response_size_bytes,
                error_message=safe_error,
                audit_events=list(audit_events),
                elapsed_ms=_elapsed(),
                redirect_count=redirect_count,
                warnings=list(warnings),
            )

        try:
            # -----------------------------------------------------------------
            # Stage 1: RECEIVED
            # -----------------------------------------------------------------
            if not isinstance(request, ApiExecutionRequest):
                return _fail(
                    outcome=ExecutionOutcome.REQUEST_VALIDATION_FAILED,
                    stage_reached=ExecutionStage.RECEIVED,
                    error_message=f"Request must be an ApiExecutionRequest instance, got {type(request).__name__}",
                )

            current_stage = ExecutionStage.RECEIVED

            # -----------------------------------------------------------------
            # Stage 2: REQUEST_VALIDATED
            # -----------------------------------------------------------------
            struct_res = self._validator.validate_structure(request)
            if not struct_res.valid:
                return _fail(
                    outcome=ExecutionOutcome.REQUEST_VALIDATION_FAILED,
                    stage_reached=ExecutionStage.RECEIVED,
                    error_message=struct_res.error_message,
                )

            warnings.extend(struct_res.warnings)
            current_stage = ExecutionStage.REQUEST_VALIDATED

            # -----------------------------------------------------------------
            # Stage 3: CATALOG_RESOLVED
            # -----------------------------------------------------------------
            catalog_record = self._catalog_registry.get(request.catalog_id)
            if catalog_record is None:
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=f"Catalog record '{request.catalog_id}' not found.",
                )
                return _fail(
                    outcome=ExecutionOutcome.CATALOG_NOT_FOUND,
                    stage_reached=ExecutionStage.REQUEST_VALIDATED,
                    error_message=f"Catalog entry '{request.catalog_id}' not found in registry.",
                )

            current_stage = ExecutionStage.CATALOG_RESOLVED

            # -----------------------------------------------------------------
            # Stage 4: CONTRACT_RESOLVED
            # -----------------------------------------------------------------
            contracts = self._contract_registry.by_catalog_id(request.catalog_id)
            if not contracts:
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=f"No contract found for catalog '{request.catalog_id}'.",
                )
                return _fail(
                    outcome=ExecutionOutcome.CONTRACT_NOT_FOUND,
                    stage_reached=ExecutionStage.CATALOG_RESOLVED,
                    error_message=f"No contract associated with catalog ID '{request.catalog_id}'.",
                )

            if not self._contract_registry.is_contract_validated(request.catalog_id):
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=f"Contract for catalog '{request.catalog_id}' is not validated.",
                )
                return _fail(
                    outcome=ExecutionOutcome.CONTRACT_NOT_VALIDATED,
                    stage_reached=ExecutionStage.CATALOG_RESOLVED,
                    error_message=f"Contract for catalog '{request.catalog_id}' has not passed validation.",
                )

            validated_contracts = self._contract_registry.validated_for_catalog(request.catalog_id)
            contract: ApiContractRecord = validated_contracts[0]
            current_stage = ExecutionStage.CONTRACT_RESOLVED

            # -----------------------------------------------------------------
            # Stage 5: OPERATION_RESOLVED
            # -----------------------------------------------------------------
            operation: Optional[ApiOperation] = next(
                (op for op in contract.operations if op.operation_id == request.operation_id),
                None,
            )
            if operation is None:
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=f"Operation '{request.operation_id}' not found in contract '{contract.contract_id}'.",
                )
                return _fail(
                    outcome=ExecutionOutcome.OPERATION_NOT_FOUND,
                    stage_reached=ExecutionStage.CONTRACT_RESOLVED,
                    error_message=f"Operation '{request.operation_id}' not found in contract.",
                )

            # Validate request against operation contract
            op_val_res = self._validator.validate_against_operation(request, operation)
            if not op_val_res.valid:
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=op_val_res.error_message,
                )
                return _fail(
                    outcome=ExecutionOutcome.REQUEST_VALIDATION_FAILED,
                    stage_reached=ExecutionStage.CONTRACT_RESOLVED,
                    error_message=op_val_res.error_message,
                )

            warnings.extend(op_val_res.warnings)
            current_stage = ExecutionStage.OPERATION_RESOLVED

            # -----------------------------------------------------------------
            # Stage 6: NETWORK_VALIDATED
            # -----------------------------------------------------------------
            net_res = self._network_policy.validate_url(request.base_url, resolve_dns=True)
            if not net_res.allowed:
                _emit_audit(
                    SecurityEventType.NETWORK_DENIED,
                    denial_reason=net_res.denial_reason,
                    details={"url": request.base_url},
                )
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=f"Network policy denied base_url: {net_res.denial_reason}",
                )
                return _fail(
                    outcome=ExecutionOutcome.NETWORK_POLICY_DENIED,
                    stage_reached=ExecutionStage.OPERATION_RESOLVED,
                    error_message=f"Network policy violation: {net_res.denial_reason}",
                )

            resolved_ip = net_res.resolved_ip
            warnings.extend(net_res.warnings)
            _emit_audit(
                SecurityEventType.NETWORK_VALIDATED,
                details={"url": request.base_url, "resolved_ip": resolved_ip},
            )
            current_stage = ExecutionStage.NETWORK_VALIDATED

            # -----------------------------------------------------------------
            # Stage 7: POLICY_EVALUATED
            # -----------------------------------------------------------------
            policy_res = self._policy_engine.evaluate(
                operation=operation,
                contract_validated=True,
                capability_resolved=True,
                catalog_id=request.catalog_id,
                contract=contract,
            )

            if not policy_res.policy_allowed:
                _emit_audit(
                    SecurityEventType.POLICY_DENIED,
                    denial_reason=policy_res.denial_reason,
                    risk_class=policy_res.side_effect,
                )
                _emit_audit(
                    SecurityEventType.AUTHORIZATION_DENIED,
                    denial_reason=f"Policy denied operation: {policy_res.denial_reason}",
                )
                return _fail(
                    outcome=ExecutionOutcome.POLICY_DENIED,
                    stage_reached=ExecutionStage.NETWORK_VALIDATED,
                    error_message=f"Policy denied operation: {policy_res.denial_reason}",
                )

            _emit_audit(
                SecurityEventType.POLICY_ALLOWED,
                risk_class=policy_res.side_effect,
                confirmation_required=policy_res.requires_confirmation,
            )
            current_stage = ExecutionStage.POLICY_EVALUATED

            # -----------------------------------------------------------------
            # Stage 8: CONFIRMATION_PENDING & Stage 9: CONFIRMATION_VERIFIED
            # -----------------------------------------------------------------
            fingerprint = compute_request_fingerprint(
                method=request.method,
                path=request.path,
                params=request.query_params,
                body=request.body,
            )

            if policy_res.requires_confirmation:
                current_stage = ExecutionStage.CONFIRMATION_PENDING
                if not request.binding_id:
                    _emit_audit(
                        SecurityEventType.CONFIRMATION_REQUIRED,
                        details={"request_fingerprint": fingerprint},
                        risk_class=policy_res.side_effect,
                    )
                    return _fail(
                        outcome=ExecutionOutcome.CONFIRMATION_REQUIRED,
                        stage_reached=ExecutionStage.CONFIRMATION_PENDING,
                        error_message="User confirmation is required for this operation before execution.",
                    )

                confirmed = self._confirmation_store.confirm(
                    binding_id=request.binding_id,
                    operation_fingerprint=fingerprint,
                )
                if not confirmed:
                    _emit_audit(
                        SecurityEventType.AUTHORIZATION_DENIED,
                        denial_reason="Confirmation verification failed (invalid, expired, cancelled, or fingerprint mismatch).",
                        details={"binding_id": request.binding_id},
                    )
                    return _fail(
                        outcome=ExecutionOutcome.CONFIRMATION_FAILED,
                        stage_reached=ExecutionStage.CONFIRMATION_PENDING,
                        error_message="Confirmation binding failed verification.",
                    )

                _emit_audit(
                    SecurityEventType.CONFIRMATION_COMPLETED,
                    details={"binding_id": request.binding_id},
                )
                current_stage = ExecutionStage.CONFIRMATION_VERIFIED
            else:
                # READ_ONLY operations do not require confirmation
                current_stage = ExecutionStage.CONFIRMATION_VERIFIED

            # -----------------------------------------------------------------
            # Stage 10: CREDENTIAL_RESOLVED
            # -----------------------------------------------------------------
            requires_credentials = bool(operation.security) or bool(request.credential_ref_name)

            if requires_credentials:
                if not request.credential_ref_name:
                    _emit_audit(
                        SecurityEventType.CREDENTIAL_MISSING,
                        denial_reason="Operation requires credentials, but credential_ref_name was not provided.",
                    )
                    _emit_audit(
                        SecurityEventType.AUTHORIZATION_DENIED,
                        denial_reason="Missing required credential reference.",
                    )
                    return _fail(
                        outcome=ExecutionOutcome.CREDENTIAL_MISSING,
                        stage_reached=current_stage,
                        error_message="Operation requires credentials, but none were referenced.",
                    )

                cred_res = self._credential_manager.resolve(request.credential_ref_name)
                if not cred_res.resolved:
                    _emit_audit(
                        SecurityEventType.CREDENTIAL_MISSING,
                        denial_reason=cred_res.error or "Credential resolution failed.",
                        details={"ref_name": request.credential_ref_name},
                    )
                    _emit_audit(
                        SecurityEventType.AUTHORIZATION_DENIED,
                        denial_reason=f"Credential '{request.credential_ref_name}' resolution failed.",
                    )
                    return _fail(
                        outcome=ExecutionOutcome.CREDENTIAL_MISSING,
                        stage_reached=current_stage,
                        error_message=f"Credential resolution failed: {cred_res.error}",
                    )

                _emit_audit(
                    SecurityEventType.CREDENTIAL_RESOLVED,
                    details={"ref_name": request.credential_ref_name, "scheme": cred_res.scheme},
                )
                current_stage = ExecutionStage.CREDENTIAL_RESOLVED
            else:
                current_stage = ExecutionStage.CREDENTIAL_RESOLVED

            # -----------------------------------------------------------------
            # Stage 11: AUTHORIZED (Authoritative gate)
            # -----------------------------------------------------------------
            # Authorization is granted ONLY when all prior gates have succeeded.
            _emit_audit(
                SecurityEventType.AUTHORIZATION_GRANTED,
                authorization_outcome="granted",
            )
            current_stage = ExecutionStage.AUTHORIZED

            # -----------------------------------------------------------------
            # Stage 12: PRE_FLIGHT_COMPLETE
            # -----------------------------------------------------------------
            current_stage = ExecutionStage.PRE_FLIGHT_COMPLETE

            # -----------------------------------------------------------------
            # Stage 13: REQUEST_BUILT
            # -----------------------------------------------------------------
            current_stage = ExecutionStage.REQUEST_BUILT

            # -----------------------------------------------------------------
            # Stage 14: TRANSPORT_CONNECTED & Stage 15: REQUEST_SENT
            # -----------------------------------------------------------------
            current_stage = ExecutionStage.TRANSPORT_CONNECTED

            transport_res: TransportResult = self._transport.execute(
                base_url=request.base_url,
                method=request.method,
                path=request.path,
                path_params=request.path_params,
                query_params=request.query_params,
                headers=request.headers,
                body=request.body,
                credential_ref_name=request.credential_ref_name,
                resolved_ip=resolved_ip,
                connect_timeout=request.connect_timeout,
                read_timeout=request.read_timeout,
                max_response_bytes=request.max_response_bytes,
                correlation_id=request.correlation_id,
            )

            current_stage = ExecutionStage.REQUEST_SENT

            # Check transport failures
            if transport_res.timed_out:
                return _fail(
                    outcome=ExecutionOutcome.TIMEOUT,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    error_message=transport_res.error_message,
                    redirect_count=transport_res.redirect_count,
                )

            if transport_res.redirect_limit_exceeded:
                return _fail(
                    outcome=ExecutionOutcome.REDIRECT_LIMIT_EXCEEDED,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    http_status_code=transport_res.http_status_code,
                    error_message=transport_res.error_message,
                    redirect_count=transport_res.redirect_count,
                )

            if transport_res.redirect_policy_denied:
                return _fail(
                    outcome=ExecutionOutcome.REDIRECT_POLICY_DENIED,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    http_status_code=transport_res.http_status_code,
                    error_message=transport_res.error_message,
                    redirect_count=transport_res.redirect_count,
                )

            if transport_res.http_status_code is None:
                return _fail(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    error_message=transport_res.error_message or "Transport connection failed.",
                    redirect_count=transport_res.redirect_count,
                )

            # -----------------------------------------------------------------
            # Stage 16: RESPONSE_RECEIVED
            # -----------------------------------------------------------------
            current_stage = ExecutionStage.RESPONSE_RECEIVED

            # -----------------------------------------------------------------
            # Stage 17: RESPONSE_VALIDATED
            # -----------------------------------------------------------------
            if transport_res.size_exceeded:
                return _fail(
                    outcome=ExecutionOutcome.RESPONSE_TOO_LARGE,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    http_status_code=transport_res.http_status_code,
                    response_size_bytes=transport_res.response_size_bytes,
                    response_headers=transport_res.response_headers,
                    error_message=transport_res.error_message,
                    redirect_count=transport_res.redirect_count,
                )

            if transport_res.http_status_code >= 400:
                return _fail(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    http_status_code=transport_res.http_status_code,
                    response_body=transport_res.response_body,
                    response_headers=transport_res.response_headers,
                    response_size_bytes=transport_res.response_size_bytes,
                    error_message=transport_res.error_message,
                    redirect_count=transport_res.redirect_count,
                )

            current_stage = ExecutionStage.RESPONSE_VALIDATED

            # -----------------------------------------------------------------
            # Stage 18: RESULT_FINALIZED
            # -----------------------------------------------------------------
            current_stage = ExecutionStage.RESULT_FINALIZED

            # -----------------------------------------------------------------
            # Stage 19: COMPLETE
            # -----------------------------------------------------------------
            current_stage = ExecutionStage.COMPLETE
            return ApiExecutionResult(
                outcome=ExecutionOutcome.SUCCESS,
                stage_reached=ExecutionStage.COMPLETE,
                catalog_id=request.catalog_id,
                operation_id=request.operation_id,
                correlation_id=request.correlation_id,
                http_status_code=transport_res.http_status_code,
                response_headers=transport_res.response_headers,
                response_body=transport_res.response_body,
                response_size_bytes=transport_res.response_size_bytes,
                error_message=None,
                audit_events=list(audit_events),
                elapsed_ms=_elapsed(),
                redirect_count=transport_res.redirect_count,
                warnings=list(warnings),
            )

        except Exception as exc:
            log.exception("[EXEC_ENGINE] Unhandled exception in execution pipeline: %s", exc)
            if current_stage < ExecutionStage.AUTHORIZED:
                try:
                    _emit_audit(
                        SecurityEventType.AUTHORIZATION_DENIED,
                        denial_reason=f"Pipeline error: {exc}",
                    )
                except Exception:
                    pass

            return _fail(
                outcome=ExecutionOutcome.INTERNAL_ERROR,
                stage_reached=current_stage,
                error_message=f"Internal engine error: {exc}",
            )
