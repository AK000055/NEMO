"""
core/external_api/health_models.py
=====================================
NEMO Phase 22F — API Health & Reliability Domain Models

Provides structured domain objects for tracking API health, reliability
dimensions, learning lifecycle, and circuit-breaker state.

DESIGN PRINCIPLES:
  - API-level and operation-level observations are SEPARATE
  - One operation failing does NOT mark the whole API as unavailable
  - Policy denials, credential failures, user cancellations do NOT count as API failures
  - Single observation does NOT establish reliability
  - No credential values ever stored
  - All state is observable and deterministic

Security invariants:
  - NO_CREDENTIALS_IN_HEALTH_RECORDS = True
  - POLICY_DENIAL_IS_NOT_API_FAILURE = True
  - CREDENTIAL_FAILURE_IS_NOT_AVAILABILITY_FAILURE = True
  - USER_CANCELLATION_IS_NOT_API_FAILURE = True
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

# =============================================================================
# Security Invariants
# =============================================================================

NO_CREDENTIALS_IN_HEALTH_RECORDS: bool = True
NO_CREDENTIAL_IN_HEALTH_RECORDS: bool = True
POLICY_DENIAL_IS_NOT_API_FAILURE: bool = True
CREDENTIAL_FAILURE_IS_NOT_AVAILABILITY_FAILURE: bool = True
USER_CANCELLATION_IS_NOT_API_FAILURE: bool = True


# =============================================================================
# Enums
# =============================================================================

class HealthState(str, Enum):
    """API and operation lifecycle health states."""

    UNKNOWN = "unknown"           # never tested or insufficient evidence
    HEALTHY = "healthy"           # recent successes, no issues
    DEGRADED = "degraded"         # some failures but still responsive
    UNAVAILABLE = "unavailable"   # consistently failing transport/HTTP
    RATE_LIMITED = "rate_limited" # receiving 429 responses
    AUTH_FAILING = "auth_failing" # authentication errors
    QUARANTINED = "quarantined"   # manually or automatically flagged
    STALE = "stale"               # observations too old to be reliable


class LearningState(str, Enum):
    """Controlled learning lifecycle states."""

    INSUFFICIENT_EVIDENCE = "insufficient_evidence"  # < min_samples
    OBSERVED = "observed"         # has some samples
    CANDIDATE = "candidate"       # trending toward reliability
    VERIFIED = "verified"         # meets reliability criteria
    STABLE = "stable"             # long-term verified reliability
    CONFLICTED = "conflicted"     # contradictory observations
    DEGRADED = "degraded"         # was verified but now failing
    STALE = "stale"               # observations too old


class CircuitState(str, Enum):
    """Circuit breaker states."""

    CLOSED = "closed"       # normal — requests may proceed
    OPEN = "open"           # suppressing requests temporarily
    HALF_OPEN = "half_open" # permitting bounded recovery attempts


class ObservationCategory(str, Enum):
    """Distinguishes categories of execution outcomes."""

    # Real API health signals (count toward reliability)
    TRANSPORT_SUCCESS = "transport_success"
    HTTP_SUCCESS = "http_success"            # 2xx
    HTTP_CLIENT_ERROR = "http_client_error"  # 4xx (excl. 401/429)
    HTTP_SERVER_ERROR = "http_server_error"  # 5xx
    HTTP_RATE_LIMITED = "http_rate_limited"  # 429
    HTTP_AUTH_FAILED = "http_auth_failed"    # 401
    TRANSPORT_FAILURE = "transport_failure"  # connection error, timeout
    RESPONSE_TOO_LARGE = "response_too_large"

    # NOT API health signals (excluded from availability stats)
    POLICY_DENIED = "policy_denied"                      # excluded
    CREDENTIAL_MISSING = "credential_missing"            # excluded
    CONFIRMATION_REQUIRED = "confirmation_required"      # excluded
    USER_CANCELLED = "user_cancelled"                    # excluded
    INTERNAL_ERROR = "internal_error"                    # excluded
    NOT_DISPATCHED = "not_dispatched"                    # excluded (pre-transport failure)


# =============================================================================
# Domain Models
# =============================================================================

@dataclass(frozen=True)
class ReliabilityDimensions:
    """Multidimensional reliability snapshot."""

    availability: float           # [0.0, 1.0] transport+HTTP success rate
    latency_p50_ms: float         # median latency (0 if no data)
    latency_p95_ms: float         # 95th percentile latency (0 if no data)
    response_validity: float      # [0.0, 1.0] schema/response validation success rate
    auth_stability: float         # [0.0, 1.0] non-auth-fail rate of auth-required calls
    rate_limit_frequency: float   # [0.0, 1.0] proportion of 429 responses (lower is better)
    endpoint_stability: bool      # True if no schema-drift observed
    recency_weight: float         # [0.0, 1.0] how recent the observations are
    sample_count: int             # number of relevant observations
    confidence: float             # [0.0, 1.0] based on sample_count

    def to_dict(self) -> Dict[str, Any]:
        return {
            "availability": self.availability,
            "latency_p50_ms": self.latency_p50_ms,
            "latency_p95_ms": self.latency_p95_ms,
            "response_validity": self.response_validity,
            "auth_stability": self.auth_stability,
            "rate_limit_frequency": self.rate_limit_frequency,
            "endpoint_stability": self.endpoint_stability,
            "recency_weight": self.recency_weight,
            "sample_count": self.sample_count,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ReliabilityDimensions:
        return cls(
            availability=float(d.get("availability", 0.0)),
            latency_p50_ms=float(d.get("latency_p50_ms", 0.0)),
            latency_p95_ms=float(d.get("latency_p95_ms", 0.0)),
            response_validity=float(d.get("response_validity", 1.0)),
            auth_stability=float(d.get("auth_stability", 1.0)),
            rate_limit_frequency=float(d.get("rate_limit_frequency", 0.0)),
            endpoint_stability=bool(d.get("endpoint_stability", True)),
            recency_weight=float(d.get("recency_weight", 1.0)),
            sample_count=int(d.get("sample_count", 0)),
            confidence=float(d.get("confidence", 0.0)),
        )


@dataclass(frozen=True)
class HealthObservation:
    """Single execution event record (minimal, no credentials)."""

    observation_id: str
    catalog_id: str
    operation_id: Optional[str]
    category: ObservationCategory
    timestamp: float
    elapsed_ms: float
    http_status_code: Optional[int]
    correlation_id: str
    response_valid: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "category": self.category.value,
            "timestamp": self.timestamp,
            "elapsed_ms": self.elapsed_ms,
            "http_status_code": self.http_status_code,
            "correlation_id": self.correlation_id,
            "response_valid": self.response_valid,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> HealthObservation:
        category_val = d.get("category", ObservationCategory.NOT_DISPATCHED.value)
        try:
            category = ObservationCategory(category_val)
        except ValueError:
            category = ObservationCategory.NOT_DISPATCHED

        return cls(
            observation_id=str(d.get("observation_id", "")),
            catalog_id=str(d.get("catalog_id", "")),
            operation_id=d.get("operation_id"),
            category=category,
            timestamp=float(d.get("timestamp", 0.0)),
            elapsed_ms=float(d.get("elapsed_ms", 0.0)),
            http_status_code=d.get("http_status_code"),
            correlation_id=str(d.get("correlation_id", "")),
            response_valid=bool(d.get("response_valid", True)),
        )

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())


@dataclass
class ApiHealthRecord:
    """API-level health tracking record."""

    catalog_id: str
    health_state: HealthState = HealthState.UNKNOWN
    learning_state: LearningState = LearningState.INSUFFICIENT_EVIDENCE
    circuit_state: CircuitState = CircuitState.CLOSED
    recent_observations: List[HealthObservation] = field(default_factory=list)
    total_observations: int = 0
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    last_success_at: Optional[float] = None
    last_failure_at: Optional[float] = None
    last_observed_at: Optional[float] = None
    circuit_opened_at: Optional[float] = None
    circuit_recovery_at: Optional[float] = None
    reliability: Optional[ReliabilityDimensions] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "catalog_id": self.catalog_id,
            "health_state": self.health_state.value,
            "learning_state": self.learning_state.value,
            "circuit_state": self.circuit_state.value,
            "recent_observations": [obs.to_dict() for obs in self.recent_observations],
            "total_observations": self.total_observations,
            "consecutive_failures": self.consecutive_failures,
            "consecutive_successes": self.consecutive_successes,
            "last_success_at": self.last_success_at,
            "last_failure_at": self.last_failure_at,
            "last_observed_at": self.last_observed_at,
            "circuit_opened_at": self.circuit_opened_at,
            "circuit_recovery_at": self.circuit_recovery_at,
            "reliability": self.reliability.to_dict() if self.reliability else None,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ApiHealthRecord:
        try:
            h_state = HealthState(d.get("health_state", HealthState.UNKNOWN.value))
        except ValueError:
            h_state = HealthState.UNKNOWN

        try:
            l_state = LearningState(d.get("learning_state", LearningState.INSUFFICIENT_EVIDENCE.value))
        except ValueError:
            l_state = LearningState.INSUFFICIENT_EVIDENCE

        try:
            c_state = CircuitState(d.get("circuit_state", CircuitState.CLOSED.value))
        except ValueError:
            c_state = CircuitState.CLOSED

        observations: List[HealthObservation] = []
        for raw_obs in d.get("recent_observations", []):
            try:
                observations.append(HealthObservation.from_dict(raw_obs))
            except Exception:
                pass

        rel = None
        if d.get("reliability"):
            try:
                rel = ReliabilityDimensions.from_dict(d["reliability"])
            except Exception:
                pass

        return cls(
            catalog_id=str(d.get("catalog_id", "")),
            health_state=h_state,
            learning_state=l_state,
            circuit_state=c_state,
            recent_observations=observations,
            total_observations=int(d.get("total_observations", 0)),
            consecutive_failures=int(d.get("consecutive_failures", 0)),
            consecutive_successes=int(d.get("consecutive_successes", 0)),
            last_success_at=d.get("last_success_at"),
            last_failure_at=d.get("last_failure_at"),
            last_observed_at=d.get("last_observed_at"),
            circuit_opened_at=d.get("circuit_opened_at"),
            circuit_recovery_at=d.get("circuit_recovery_at"),
            reliability=rel,
            created_at=float(d.get("created_at", time.time())),
            updated_at=float(d.get("updated_at", time.time())),
        )


@dataclass
class OperationHealthRecord:
    """Operation-level health tracking record."""

    catalog_id: str
    operation_id: str
    health_state: HealthState = HealthState.UNKNOWN
    learning_state: LearningState = LearningState.INSUFFICIENT_EVIDENCE
    recent_observations: List[HealthObservation] = field(default_factory=list)
    total_observations: int = 0
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    last_success_at: Optional[float] = None
    last_failure_at: Optional[float] = None
    last_observed_at: Optional[float] = None
    reliability: Optional[ReliabilityDimensions] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "health_state": self.health_state.value,
            "learning_state": self.learning_state.value,
            "recent_observations": [obs.to_dict() for obs in self.recent_observations],
            "total_observations": self.total_observations,
            "consecutive_failures": self.consecutive_failures,
            "consecutive_successes": self.consecutive_successes,
            "last_success_at": self.last_success_at,
            "last_failure_at": self.last_failure_at,
            "last_observed_at": self.last_observed_at,
            "reliability": self.reliability.to_dict() if self.reliability else None,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> OperationHealthRecord:
        try:
            h_state = HealthState(d.get("health_state", HealthState.UNKNOWN.value))
        except ValueError:
            h_state = HealthState.UNKNOWN

        try:
            l_state = LearningState(d.get("learning_state", LearningState.INSUFFICIENT_EVIDENCE.value))
        except ValueError:
            l_state = LearningState.INSUFFICIENT_EVIDENCE

        observations: List[HealthObservation] = []
        for raw_obs in d.get("recent_observations", []):
            try:
                observations.append(HealthObservation.from_dict(raw_obs))
            except Exception:
                pass

        rel = None
        if d.get("reliability"):
            try:
                rel = ReliabilityDimensions.from_dict(d["reliability"])
            except Exception:
                pass

        return cls(
            catalog_id=str(d.get("catalog_id", "")),
            operation_id=str(d.get("operation_id", "")),
            health_state=h_state,
            learning_state=l_state,
            recent_observations=observations,
            total_observations=int(d.get("total_observations", 0)),
            consecutive_failures=int(d.get("consecutive_failures", 0)),
            consecutive_successes=int(d.get("consecutive_successes", 0)),
            last_success_at=d.get("last_success_at"),
            last_failure_at=d.get("last_failure_at"),
            last_observed_at=d.get("last_observed_at"),
            reliability=rel,
            created_at=float(d.get("created_at", time.time())),
            updated_at=float(d.get("updated_at", time.time())),
        )
