"""
core/external_api/execution_models.py
======================================
NEMO Phase 22D -- Secure API Invocation Engine: Domain Models & Enums

Defines the authoritative execution pipeline stages, outcomes, execution
request specification, and execution result data structures.

CRITICAL INVARIANTS:
  - API_DISCOVERY_NEVER_EXECUTES = True
  - VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
  - CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION = True
  - CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION = True
  - Credential values NEVER appear in any field, log, exception, or result.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# =============================================================================
# Invariant constants
# =============================================================================

API_DISCOVERY_NEVER_EXECUTES: bool = True
VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION: bool = True
CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION: bool = True
CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION: bool = True

DEFAULT_CONNECT_TIMEOUT: float = 10.0
DEFAULT_READ_TIMEOUT: float = 30.0
DEFAULT_MAX_RESPONSE_BYTES: int = 10 * 1024 * 1024  # 10 MB


# =============================================================================
# Execution Stages (19 authoritatively ordered pipeline stages)
# =============================================================================

class ExecutionStage(str, Enum):
    """
    19 sequential stages in the Phase 22D execution engine pipeline.
    Supports rich ordering comparisons (stage_a < stage_b, etc.).
    """

    RECEIVED                = "received"
    REQUEST_VALIDATED       = "request_validated"
    CATALOG_RESOLVED        = "catalog_resolved"
    CONTRACT_RESOLVED       = "contract_resolved"
    OPERATION_RESOLVED      = "operation_resolved"
    NETWORK_VALIDATED       = "network_validated"
    POLICY_EVALUATED        = "policy_evaluated"
    CONFIRMATION_PENDING    = "confirmation_pending"
    CONFIRMATION_VERIFIED   = "confirmation_verified"
    CREDENTIAL_RESOLVED     = "credential_resolved"
    AUTHORIZED              = "authorized"
    PRE_FLIGHT_COMPLETE     = "pre_flight_complete"
    REQUEST_BUILT           = "request_built"
    TRANSPORT_CONNECTED     = "transport_connected"
    REQUEST_SENT            = "request_sent"
    RESPONSE_RECEIVED       = "response_received"
    RESPONSE_VALIDATED      = "response_validated"
    RESULT_FINALIZED        = "result_finalized"
    COMPLETE                = "complete"

    def _index(self) -> int:
        return _STAGE_ORDER_INDEX[self.value]

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, ExecutionStage):
            return self._index() < other._index()
        return NotImplemented

    def __le__(self, other: Any) -> bool:
        if isinstance(other, ExecutionStage):
            return self._index() <= other._index()
        return NotImplemented

    def __gt__(self, other: Any) -> bool:
        if isinstance(other, ExecutionStage):
            return self._index() > other._index()
        return NotImplemented

    def __ge__(self, other: Any) -> bool:
        if isinstance(other, ExecutionStage):
            return self._index() >= other._index()
        return NotImplemented


_STAGE_ORDER_INDEX: Dict[str, int] = {
    stage.value: idx for idx, stage in enumerate(ExecutionStage)
}


# =============================================================================
# Execution Outcome
# =============================================================================

class ExecutionOutcome(str, Enum):
    """Terminal outcomes of the Phase 22D execution pipeline."""

    SUCCESS                     = "success"
    REQUEST_VALIDATION_FAILED   = "request_validation_failed"
    CATALOG_NOT_FOUND           = "catalog_not_found"
    CONTRACT_NOT_FOUND          = "contract_not_found"
    CONTRACT_NOT_VALIDATED      = "contract_not_validated"
    OPERATION_NOT_FOUND         = "operation_not_found"
    NETWORK_POLICY_DENIED       = "network_policy_denied"
    POLICY_DENIED               = "policy_denied"
    CONFIRMATION_REQUIRED       = "confirmation_required"
    CONFIRMATION_FAILED         = "confirmation_failed"
    CREDENTIAL_MISSING          = "credential_missing"
    AUTHORIZATION_DENIED        = "authorization_denied"
    TRANSPORT_FAILURE           = "transport_failure"
    HTTP_ERROR                  = "http_error"
    RESPONSE_TOO_LARGE          = "response_too_large"
    RESPONSE_VALIDATION_FAILED  = "response_validation_failed"
    INTERNAL_ERROR              = "internal_error"
    TIMEOUT                     = "timeout"
    REDIRECT_LIMIT_EXCEEDED     = "redirect_limit_exceeded"
    REDIRECT_POLICY_DENIED      = "redirect_policy_denied"


# =============================================================================
# ApiExecutionRequest
# =============================================================================

@dataclass(frozen=True)
class ApiExecutionRequest:
    """
    Structured request for the Phase 22D execution engine.

    Fields
    ------
    catalog_id : str
        Phase 22A catalog ID.
    operation_id : str
        Phase 22B operation ID.
    method : str
        HTTP method (validated against contract).
    path : str
        Endpoint path template (e.g. "/items/{id}").
    base_url : str
        Base URL from contract (validated by NetworkSecurityPolicy).
    path_params : Dict[str, str]
        Path template parameters.
    query_params : Dict[str, Any]
        Query parameters.
    headers : Dict[str, str]
        Additional HTTP headers (NEVER credentials).
    body : Optional[Any]
        Request body payload.
    credential_ref_name : Optional[str]
        CredentialReference ref_name from CredentialManager.
    binding_id : Optional[str]
        ConfirmationStore binding_id (required for non-READ_ONLY).
    correlation_id : str
        For audit trail threading.
    connect_timeout : float
        Connection timeout in seconds.
    read_timeout : float
        Read timeout in seconds.
    max_response_bytes : int
        Max response size in bytes.
    """

    catalog_id: str
    operation_id: str
    method: str
    path: str
    base_url: str
    path_params: Dict[str, str] = field(default_factory=dict)
    query_params: Dict[str, Any] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    body: Optional[Any] = None
    credential_ref_name: Optional[str] = None
    binding_id: Optional[str] = None
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT
    read_timeout: float = DEFAULT_READ_TIMEOUT
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES

    def to_dict(self) -> Dict[str, Any]:
        return {
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "method": self.method,
            "path": self.path,
            "base_url": self.base_url,
            "path_params": dict(self.path_params),
            "query_params": dict(self.query_params),
            "headers": dict(self.headers),
            "body": self.body,
            "credential_ref_name": self.credential_ref_name,
            "binding_id": self.binding_id,
            "correlation_id": self.correlation_id,
            "connect_timeout": self.connect_timeout,
            "read_timeout": self.read_timeout,
            "max_response_bytes": self.max_response_bytes,
        }

    def __repr__(self) -> str:
        return (
            f"<ApiExecutionRequest op={self.operation_id!r} "
            f"cat={self.catalog_id!r} method={self.method.upper()} "
            f"corr={self.correlation_id[:8]}..>"
        )


# =============================================================================
# ApiExecutionResult
# =============================================================================

@dataclass
class ApiExecutionResult:
    """
    Result of the Phase 22D execution pipeline.
    Credentials NEVER appear in any field.

    Invariants:
      - outcome == SUCCESS only if stage_reached == COMPLETE
      - http_status_code is present only if stage_reached >= RESPONSE_RECEIVED
      - credential values NEVER appear in any field
    """

    outcome: ExecutionOutcome
    stage_reached: ExecutionStage
    catalog_id: str
    operation_id: str
    correlation_id: str
    http_status_code: Optional[int] = None
    response_headers: Dict[str, str] = field(default_factory=dict)
    response_body: Optional[str] = None
    response_size_bytes: int = 0
    error_message: Optional[str] = None
    audit_events: List[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    redirect_count: int = 0
    warnings: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.outcome == ExecutionOutcome.SUCCESS and self.stage_reached != ExecutionStage.COMPLETE:
            raise ValueError(
                f"Invariant violation: outcome == SUCCESS only if stage_reached == COMPLETE (got {self.stage_reached.value})"
            )
        if self.http_status_code is not None and self.stage_reached < ExecutionStage.RESPONSE_RECEIVED:
            raise ValueError(
                f"Invariant violation: http_status_code present only if stage_reached >= RESPONSE_RECEIVED (got {self.stage_reached.value})"
            )

    @property
    def is_success(self) -> bool:
        return (
            self.outcome == ExecutionOutcome.SUCCESS
            and self.stage_reached == ExecutionStage.COMPLETE
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "stage_reached": self.stage_reached.value,
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "correlation_id": self.correlation_id,
            "http_status_code": self.http_status_code,
            "response_headers": dict(self.response_headers),
            "response_body": self.response_body,
            "response_size_bytes": self.response_size_bytes,
            "error_message": self.error_message,
            "audit_events": list(self.audit_events),
            "elapsed_ms": self.elapsed_ms,
            "redirect_count": self.redirect_count,
            "warnings": list(self.warnings),
        }

    def __repr__(self) -> str:
        return (
            f"<ApiExecutionResult outcome={self.outcome.value} "
            f"stage={self.stage_reached.value} "
            f"status={self.http_status_code} "
            f"corr={self.correlation_id[:8]}..>"
        )
