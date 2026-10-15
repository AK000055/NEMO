"""
core/external_api/health_tracker.py
======================================
NEMO Phase 22F — API Health Tracker

Pure-logic health state manager. Records observations from ApiExecutionResult
objects and computes health transitions, reliability dimensions, and
circuit-breaker state changes.

DESIGN PRINCIPLES:
  - Passive learning only (from real executions)
  - Deterministic state transitions (no randomness)
  - Thread-safe via threading.Lock()
  - Bounded observation history per API and per operation
  - No network calls, no background threads, no I/O
  - Never modifies authorization policy
  - Never changes what operations are permitted

Circuit breaker policy:
  - Opens when consecutive_failures >= CIRCUIT_OPEN_THRESHOLD (default 5)
  - Recovery after CIRCUIT_RECOVERY_SECONDS (default 60)
  - HALF_OPEN: allows next attempt to test recovery
  - CLOSED: on successful recovery
  - OPEN: does NOT bypass authorization — callers must still check policy

Observations excluded from API health (NEVER counted as availability failure):
  - POLICY_DENIED
  - CREDENTIAL_MISSING
  - CONFIRMATION_REQUIRED
  - USER_CANCELLED
  - INTERNAL_ERROR
  - NOT_DISPATCHED
  - REQUEST_VALIDATION_FAILED
  - CATALOG_NOT_FOUND / CONTRACT_NOT_FOUND / OPERATION_NOT_FOUND
  - NETWORK_POLICY_DENIED
  - AUTHORIZATION_DENIED
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from core.external_api.execution_models import (
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.health_models import (
    ApiHealthRecord,
    CircuitState,
    HealthObservation,
    HealthState,
    LearningState,
    ObservationCategory,
    OperationHealthRecord,
    ReliabilityDimensions,
)

log = logging.getLogger("orbit.external_api.health_tracker")

# =============================================================================
# Constants
# =============================================================================

MIN_SAMPLES_FOR_CANDIDATE: int = 3
MIN_SAMPLES_FOR_VERIFIED: int = 10
MIN_SAMPLES_FOR_STABLE: int = 30
MIN_AVAILABILITY_FOR_VERIFIED: float = 0.85
MIN_AVAILABILITY_FOR_STABLE: float = 0.95
MAX_OBSERVATIONS_PER_API: int = 200
MAX_OBSERVATIONS_PER_OPERATION: int = 100
CIRCUIT_OPEN_THRESHOLD: int = 5          # consecutive health failures
CIRCUIT_RECOVERY_SECONDS: float = 60.0
STALE_THRESHOLD_SECONDS: float = 86400.0 # 24 hours
HALF_OPEN_MAX_ATTEMPTS: int = 1

# Category sets for availability and health tracking
HEALTH_SIGNAL_CATEGORIES: Set[ObservationCategory] = {
    ObservationCategory.TRANSPORT_SUCCESS,
    ObservationCategory.HTTP_SUCCESS,
    ObservationCategory.HTTP_CLIENT_ERROR,
    ObservationCategory.HTTP_SERVER_ERROR,
    ObservationCategory.HTTP_RATE_LIMITED,
    ObservationCategory.HTTP_AUTH_FAILED,
    ObservationCategory.TRANSPORT_FAILURE,
    ObservationCategory.RESPONSE_TOO_LARGE,
}

AVAILABILITY_CATEGORIES: Set[ObservationCategory] = {
    ObservationCategory.TRANSPORT_SUCCESS,
    ObservationCategory.HTTP_SUCCESS,
    ObservationCategory.HTTP_CLIENT_ERROR,
    ObservationCategory.HTTP_SERVER_ERROR,
    ObservationCategory.HTTP_RATE_LIMITED,
    ObservationCategory.TRANSPORT_FAILURE,
    ObservationCategory.RESPONSE_TOO_LARGE,
}

AVAILABILITY_SUCCESS_CATEGORIES: Set[ObservationCategory] = {
    ObservationCategory.TRANSPORT_SUCCESS,
    ObservationCategory.HTTP_SUCCESS,
    ObservationCategory.RESPONSE_TOO_LARGE,
}

EXCLUDED_CATEGORIES: Set[ObservationCategory] = {
    ObservationCategory.POLICY_DENIED,
    ObservationCategory.CREDENTIAL_MISSING,
    ObservationCategory.CONFIRMATION_REQUIRED,
    ObservationCategory.USER_CANCELLED,
    ObservationCategory.INTERNAL_ERROR,
    ObservationCategory.NOT_DISPATCHED,
}


# =============================================================================
# Outcome Categorization Helper
# =============================================================================

def categorize_outcome(
    outcome: ExecutionOutcome,
    stage_reached: ExecutionStage,
    http_status_code: Optional[int] = None,
) -> ObservationCategory:
    """
    Map execution outcome to observation category.

    Outcomes that are NOT API failures:
    - POLICY_DENIED -> POLICY_DENIED (excluded from availability)
    - CREDENTIAL_MISSING -> CREDENTIAL_MISSING (excluded)
    - CONFIRMATION_REQUIRED -> CONFIRMATION_REQUIRED (excluded)
    - CONFIRMATION_FAILED -> CONFIRMATION_REQUIRED (excluded — user did not confirm)
    - AUTHORIZATION_DENIED -> NOT_DISPATCHED (excluded — pre-transport)
    - NETWORK_POLICY_DENIED -> NOT_DISPATCHED (excluded — policy)
    - REQUEST_VALIDATION_FAILED -> NOT_DISPATCHED (excluded)
    - CATALOG_NOT_FOUND / CONTRACT_NOT_FOUND / OPERATION_NOT_FOUND -> NOT_DISPATCHED (excluded)
    - INTERNAL_ERROR -> INTERNAL_ERROR (excluded)
    - REDIRECT_POLICY_DENIED -> NOT_DISPATCHED (excluded)

    Outcomes that ARE API signals:
    - SUCCESS -> HTTP_SUCCESS (if stage >= RESPONSE_RECEIVED, http_status 2xx)
    - HTTP_ERROR (4xx) -> HTTP_CLIENT_ERROR or HTTP_AUTH_FAILED(401) or HTTP_RATE_LIMITED(429)
    - HTTP_ERROR (5xx) -> HTTP_SERVER_ERROR
    - TRANSPORT_FAILURE -> TRANSPORT_FAILURE
    - TIMEOUT -> TRANSPORT_FAILURE
    - REDIRECT_LIMIT_EXCEEDED -> TRANSPORT_FAILURE
    - RESPONSE_TOO_LARGE -> RESPONSE_TOO_LARGE (the API responded, request got through)
    - RESPONSE_VALIDATION_FAILED -> HTTP_SUCCESS (HTTP responded, schema validation failed)
    """
    if outcome == ExecutionOutcome.POLICY_DENIED:
        return ObservationCategory.POLICY_DENIED

    if outcome == ExecutionOutcome.CREDENTIAL_MISSING:
        return ObservationCategory.CREDENTIAL_MISSING

    if outcome in (ExecutionOutcome.CONFIRMATION_REQUIRED, ExecutionOutcome.CONFIRMATION_FAILED):
        return ObservationCategory.CONFIRMATION_REQUIRED

    if outcome in (
        ExecutionOutcome.AUTHORIZATION_DENIED,
        ExecutionOutcome.NETWORK_POLICY_DENIED,
        ExecutionOutcome.REQUEST_VALIDATION_FAILED,
        ExecutionOutcome.CATALOG_NOT_FOUND,
        ExecutionOutcome.CONTRACT_NOT_FOUND,
        ExecutionOutcome.CONTRACT_NOT_VALIDATED,
        ExecutionOutcome.OPERATION_NOT_FOUND,
        ExecutionOutcome.REDIRECT_POLICY_DENIED,
    ):
        return ObservationCategory.NOT_DISPATCHED

    if outcome == ExecutionOutcome.INTERNAL_ERROR:
        return ObservationCategory.INTERNAL_ERROR

    if outcome == ExecutionOutcome.RESPONSE_TOO_LARGE:
        return ObservationCategory.RESPONSE_TOO_LARGE

    if outcome == ExecutionOutcome.RESPONSE_VALIDATION_FAILED:
        return ObservationCategory.HTTP_SUCCESS

    if outcome == ExecutionOutcome.SUCCESS:
        if http_status_code is not None:
            return ObservationCategory.HTTP_SUCCESS
        return ObservationCategory.TRANSPORT_SUCCESS

    if outcome in (
        ExecutionOutcome.TRANSPORT_FAILURE,
        ExecutionOutcome.TIMEOUT,
        ExecutionOutcome.REDIRECT_LIMIT_EXCEEDED,
    ):
        return ObservationCategory.TRANSPORT_FAILURE

    if outcome == ExecutionOutcome.HTTP_ERROR:
        if http_status_code == 429:
            return ObservationCategory.HTTP_RATE_LIMITED
        if http_status_code == 401:
            return ObservationCategory.HTTP_AUTH_FAILED
        if http_status_code is not None and 500 <= http_status_code <= 599:
            return ObservationCategory.HTTP_SERVER_ERROR
        if http_status_code is not None and 400 <= http_status_code <= 499:
            return ObservationCategory.HTTP_CLIENT_ERROR
        return ObservationCategory.HTTP_SERVER_ERROR

    return ObservationCategory.NOT_DISPATCHED


# =============================================================================
# Helper Utilities
# =============================================================================

def _percentile(values: List[float], pct: float) -> float:
    """Calculate percentile from a list of floats."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    idx = int(len(sorted_vals) * pct)
    return sorted_vals[min(idx, len(sorted_vals) - 1)]


# =============================================================================
# ApiHealthTracker
# =============================================================================

class ApiHealthTracker:
    """
    Thread-safe API health state manager.

    Record observations via record_execution_result().
    Query health via get_api_health() and get_operation_health().
    Check circuit state via is_circuit_open().

    Never launches background threads.
    Never makes network calls.
    Never modifies authorization policy.
    """

    def __init__(
        self,
        max_observations_per_api: int = MAX_OBSERVATIONS_PER_API,
        max_observations_per_operation: int = MAX_OBSERVATIONS_PER_OPERATION,
        circuit_open_threshold: int = CIRCUIT_OPEN_THRESHOLD,
        circuit_recovery_seconds: float = CIRCUIT_RECOVERY_SECONDS,
        stale_threshold_seconds: float = STALE_THRESHOLD_SECONDS,
        min_samples_candidate: int = MIN_SAMPLES_FOR_CANDIDATE,
        min_samples_verified: int = MIN_SAMPLES_FOR_VERIFIED,
        min_samples_stable: int = MIN_SAMPLES_FOR_STABLE,
        min_availability_verified: float = MIN_AVAILABILITY_FOR_VERIFIED,
        min_availability_stable: float = MIN_AVAILABILITY_FOR_STABLE,
    ) -> None:
        self._max_observations_per_api = max_observations_per_api
        self._max_observations_per_operation = max_observations_per_operation
        self._circuit_open_threshold = circuit_open_threshold
        self._circuit_recovery_seconds = circuit_recovery_seconds
        self._stale_threshold_seconds = stale_threshold_seconds
        self._min_samples_candidate = min_samples_candidate
        self._min_samples_verified = min_samples_verified
        self._min_samples_stable = min_samples_stable
        self._min_availability_verified = min_availability_verified
        self._min_availability_stable = min_availability_stable

        self._lock = threading.Lock()
        self._api_records: Dict[str, ApiHealthRecord] = {}
        self._operation_records: Dict[str, OperationHealthRecord] = {}

    # -------------------------------------------------------------------------
    # Observation Recording
    # -------------------------------------------------------------------------

    def record_execution_result(
        self,
        result: ApiExecutionResult,
        current_time: Optional[float] = None,
    ) -> None:
        """
        Record an observation from an ApiExecutionResult.

        CRITICAL:
        - Does NOT record credentials, response bodies, or request bodies
        - Correctly excludes policy/credential failures from availability stats
        - Thread-safe
        - Never raises
        """
        try:
            now = current_time if current_time is not None else time.time()
            catalog_id = result.catalog_id
            operation_id = result.operation_id
            category = categorize_outcome(
                result.outcome,
                result.stage_reached,
                result.http_status_code,
            )

            is_excluded = category in EXCLUDED_CATEGORIES
            is_success = category in AVAILABILITY_SUCCESS_CATEGORIES
            is_failure = category in (
                ObservationCategory.TRANSPORT_FAILURE,
                ObservationCategory.HTTP_SERVER_ERROR,
            )
            response_valid = (result.outcome != ExecutionOutcome.RESPONSE_VALIDATION_FAILED)

            with self._lock:
                # 1. Operation-level record (if operation_id present)
                if operation_id:
                    op_key = f"{catalog_id}::{operation_id}"
                    if op_key not in self._operation_records:
                        self._operation_records[op_key] = OperationHealthRecord(
                            catalog_id=catalog_id,
                            operation_id=operation_id,
                            created_at=now,
                            updated_at=now,
                        )
                    op_record = self._operation_records[op_key]

                    op_obs = HealthObservation(
                        observation_id=HealthObservation.make_id(),
                        catalog_id=catalog_id,
                        operation_id=operation_id,
                        category=category,
                        timestamp=now,
                        elapsed_ms=result.elapsed_ms,
                        http_status_code=result.http_status_code,
                        correlation_id=result.correlation_id,
                        response_valid=response_valid,
                    )
                    op_record.recent_observations.append(op_obs)
                    if len(op_record.recent_observations) > self._max_observations_per_operation:
                        op_record.recent_observations = op_record.recent_observations[
                            -self._max_observations_per_operation:
                        ]

                    op_record.total_observations += 1
                    op_record.last_observed_at = now
                    op_record.updated_at = now

                    if not is_excluded:
                        if is_success:
                            op_record.consecutive_successes += 1
                            op_record.consecutive_failures = 0
                            op_record.last_success_at = now
                        elif is_failure:
                            op_record.consecutive_failures += 1
                            op_record.consecutive_successes = 0
                            op_record.last_failure_at = now
                        elif category == ObservationCategory.HTTP_CLIENT_ERROR:
                            op_record.consecutive_successes = 0

                    op_record.reliability = self.compute_reliability(
                        op_record.recent_observations, current_time=now
                    )
                    op_record.health_state = self._compute_health_state(op_record, current_time=now)

                    op_conflicted = self._detect_conflict(op_record.recent_observations)
                    op_stale = (op_record.health_state == HealthState.STALE)
                    avail = op_record.reliability.availability if op_record.reliability else 1.0
                    op_record.learning_state = self._compute_learning_state(
                        total=op_record.total_observations,
                        availability=avail,
                        conflicted=op_conflicted,
                        stale=op_stale,
                    )

                # 2. API-level record
                if catalog_id not in self._api_records:
                    self._api_records[catalog_id] = ApiHealthRecord(
                        catalog_id=catalog_id,
                        created_at=now,
                        updated_at=now,
                    )
                api_record = self._api_records[catalog_id]

                api_obs = HealthObservation(
                    observation_id=HealthObservation.make_id(),
                    catalog_id=catalog_id,
                    operation_id=None,
                    category=category,
                    timestamp=now,
                    elapsed_ms=result.elapsed_ms,
                    http_status_code=result.http_status_code,
                    correlation_id=result.correlation_id,
                    response_valid=response_valid,
                )
                api_record.recent_observations.append(api_obs)
                if len(api_record.recent_observations) > self._max_observations_per_api:
                    api_record.recent_observations = api_record.recent_observations[
                        -self._max_observations_per_api:
                    ]

                api_record.total_observations += 1
                api_record.last_observed_at = now
                api_record.updated_at = now

                if not is_excluded:
                    if is_success:
                        api_record.consecutive_successes += 1
                        api_record.consecutive_failures = 0
                        api_record.last_success_at = now
                    elif category == ObservationCategory.TRANSPORT_FAILURE:
                        # Transport failures impact the API host directly
                        api_record.consecutive_failures += 1
                        api_record.consecutive_successes = 0
                        api_record.last_failure_at = now
                    elif category == ObservationCategory.HTTP_SERVER_ERROR:
                        # HTTP 500 on one operation alone does not mark the entire API unavailable
                        recent_server_fails = [
                            o for o in api_record.recent_observations[-10:]
                            if o.category == ObservationCategory.HTTP_SERVER_ERROR
                        ]
                        distinct_ops = {o.operation_id for o in recent_server_fails if o.operation_id}
                        if len(distinct_ops) >= 2 or not operation_id:
                            api_record.consecutive_failures += 1
                            api_record.consecutive_successes = 0
                            api_record.last_failure_at = now
                        else:
                            api_record.consecutive_successes = 0
                    elif category == ObservationCategory.HTTP_CLIENT_ERROR:
                        api_record.consecutive_successes = 0

                api_record.reliability = self.compute_reliability(
                    api_record.recent_observations, current_time=now
                )
                self._update_circuit_state(api_record, category, now)
                api_record.health_state = self._compute_health_state(api_record, current_time=now)

                api_conflicted = self._detect_conflict(api_record.recent_observations)
                api_stale = (api_record.health_state == HealthState.STALE)
                api_avail = api_record.reliability.availability if api_record.reliability else 1.0
                api_record.learning_state = self._compute_learning_state(
                    total=api_record.total_observations,
                    availability=api_avail,
                    conflicted=api_conflicted,
                    stale=api_stale,
                )

        except Exception as exc:
            log.warning("[HEALTH_TRACKER] Failed to record execution result: %s", exc)

    # -------------------------------------------------------------------------
    # Queries
    # -------------------------------------------------------------------------

    def get_api_health(self, catalog_id: str) -> Optional[ApiHealthRecord]:
        """Return the current health record for an API, or None."""
        with self._lock:
            rec = self._api_records.get(catalog_id)
            if rec is None:
                return None
            return rec

    def get_operation_health(
        self, catalog_id: str, operation_id: str
    ) -> Optional[OperationHealthRecord]:
        """Return the current health record for an operation, or None."""
        op_key = f"{catalog_id}::{operation_id}"
        with self._lock:
            rec = self._operation_records.get(op_key)
            if rec is None:
                return None
            return rec

    def is_circuit_open(
        self, catalog_id: str, current_time: Optional[float] = None
    ) -> bool:
        """
        Check if the circuit breaker is OPEN (suppressing requests).

        Returns False if no record exists (unknown = CLOSED by default).
        HALF_OPEN returns False (allows next attempt).

        IMPORTANT: circuit OPEN does NOT bypass any authorization.
        Callers that check this should still route through ApiExecutionEngine.
        """
        now = current_time if current_time is not None else time.time()
        with self._lock:
            rec = self._api_records.get(catalog_id)
            if rec is None:
                return False

            if rec.circuit_state == CircuitState.OPEN:
                if rec.circuit_recovery_at is not None and now >= rec.circuit_recovery_at:
                    rec.circuit_state = CircuitState.HALF_OPEN
                    return False
                return True
            return False

    def get_circuit_state(
        self, catalog_id: str, current_time: Optional[float] = None
    ) -> CircuitState:
        """Get current circuit state (auto-transitions OPEN→HALF_OPEN on recovery timeout)."""
        now = current_time if current_time is not None else time.time()
        with self._lock:
            rec = self._api_records.get(catalog_id)
            if rec is None:
                return CircuitState.CLOSED

            if rec.circuit_state == CircuitState.OPEN:
                if rec.circuit_recovery_at is not None and now >= rec.circuit_recovery_at:
                    rec.circuit_state = CircuitState.HALF_OPEN
            return rec.circuit_state

    # -------------------------------------------------------------------------
    # Reliability Calculation
    # -------------------------------------------------------------------------

    def compute_reliability(
        self,
        observations: List[HealthObservation],
        current_time: Optional[float] = None,
    ) -> Optional[ReliabilityDimensions]:
        """
        Compute reliability dimensions from a list of observations.
        Returns None if no health-relevant observations exist.
        """
        health_obs = [o for o in observations if o.category in HEALTH_SIGNAL_CATEGORIES]
        if not health_obs:
            return None

        now = current_time if current_time is not None else time.time()

        # Availability: exclude auth failures per Group H
        avail_obs = [o for o in health_obs if o.category in AVAILABILITY_CATEGORIES]
        if avail_obs:
            success_count = sum(1 for o in avail_obs if o.category in AVAILABILITY_SUCCESS_CATEGORIES)
            availability = round(success_count / len(avail_obs), 4)
        else:
            availability = 1.0

        # Latencies
        latencies = [o.elapsed_ms for o in health_obs if o.elapsed_ms > 0]
        p50 = _percentile(latencies, 0.50)
        p95 = _percentile(latencies, 0.95)

        # Response validity
        resp_obs = [
            o for o in health_obs
            if o.category in (ObservationCategory.HTTP_SUCCESS, ObservationCategory.RESPONSE_TOO_LARGE)
        ]
        if resp_obs:
            valid_count = sum(1 for o in resp_obs if o.response_valid)
            response_validity = round(valid_count / len(resp_obs), 4)
        else:
            response_validity = 1.0

        # Auth stability (non-auth-fail rate of auth-required calls)
        auth_fails = sum(1 for o in health_obs if o.category == ObservationCategory.HTTP_AUTH_FAILED)
        success_calls = sum(1 for o in health_obs if o.category in AVAILABILITY_SUCCESS_CATEGORIES)
        total_auth_relevant = auth_fails + success_calls
        if total_auth_relevant > 0:
            auth_stability = round(success_calls / total_auth_relevant, 4)
        else:
            auth_stability = 1.0

        # Rate limit frequency
        rate_limit_count = sum(1 for o in health_obs if o.category == ObservationCategory.HTTP_RATE_LIMITED)
        rate_limit_frequency = round(rate_limit_count / len(health_obs), 4)

        # Endpoint stability
        endpoint_stability = all(o.response_valid for o in health_obs)

        # Recency weight
        latest_ts = max(o.timestamp for o in health_obs)
        age = max(0.0, now - latest_ts)
        recency_weight = max(0.0, min(1.0, round(1.0 - (age / self._stale_threshold_seconds), 4)))

        # Sample count and confidence
        sample_count = len(health_obs)
        confidence = min(1.0, round(sample_count / self._min_samples_verified, 4))

        return ReliabilityDimensions(
            availability=availability,
            latency_p50_ms=p50,
            latency_p95_ms=p95,
            response_validity=response_validity,
            auth_stability=auth_stability,
            rate_limit_frequency=rate_limit_frequency,
            endpoint_stability=endpoint_stability,
            recency_weight=recency_weight,
            sample_count=sample_count,
            confidence=confidence,
        )

    # -------------------------------------------------------------------------
    # State Determination Logic
    # -------------------------------------------------------------------------

    def _compute_health_state(
        self,
        record: Union[ApiHealthRecord, OperationHealthRecord],
        current_time: float,
    ) -> HealthState:
        """
        Determine HealthState from record's statistics.

        Rules (in priority order):
        1. QUARANTINED if explicitly set
        2. STALE if last_observed_at is not None and older than stale threshold
        3. UNKNOWN if total_observations < min_samples_candidate
        4. RATE_LIMITED if last relevant observations are all HTTP_RATE_LIMITED
        5. AUTH_FAILING if last relevant observations are all HTTP_AUTH_FAILED
        6. UNAVAILABLE if consecutive_failures >= circuit_open_threshold
        7. DEGRADED if availability < 0.75 or consecutive_failures >= 2
        8. HEALTHY otherwise
        """
        if record.health_state == HealthState.QUARANTINED:
            return HealthState.QUARANTINED

        if record.last_observed_at is not None and (current_time - record.last_observed_at) > self._stale_threshold_seconds:
            return HealthState.STALE

        if record.total_observations < self._min_samples_candidate:
            return HealthState.UNKNOWN

        relevant_obs = [o for o in record.recent_observations if o.category in HEALTH_SIGNAL_CATEGORIES]

        # Rate limited check: recent pattern of 429s
        if len(relevant_obs) >= self._min_samples_candidate:
            check_window = relevant_obs[-min(len(relevant_obs), 5):]
            if all(o.category == ObservationCategory.HTTP_RATE_LIMITED for o in check_window):
                return HealthState.RATE_LIMITED

        # Auth failing check: recent pattern of 401s
        if len(relevant_obs) >= self._min_samples_candidate:
            check_window = relevant_obs[-min(len(relevant_obs), 5):]
            if all(o.category == ObservationCategory.HTTP_AUTH_FAILED for o in check_window):
                return HealthState.AUTH_FAILING

        # Unavailable check: consecutive failures >= circuit_open_threshold
        if record.consecutive_failures >= self._circuit_open_threshold:
            return HealthState.UNAVAILABLE

        # Degraded check: availability < 0.75 in last 20 observations or repeated failures
        last_20 = [o for o in relevant_obs if o.category in AVAILABILITY_CATEGORIES][-20:]
        if last_20:
            success_count = sum(1 for o in last_20 if o.category in AVAILABILITY_SUCCESS_CATEGORIES)
            avail_20 = success_count / len(last_20)
            if avail_20 < 0.75:
                return HealthState.DEGRADED

        if record.consecutive_failures >= 2:
            return HealthState.DEGRADED

        return HealthState.HEALTHY

    def _compute_learning_state(
        self,
        total: int,
        availability: float,
        conflicted: bool,
        stale: bool,
    ) -> LearningState:
        """
        Compute controlled learning state from observation metrics.

        Rules:
        - stale -> STALE
        - conflicted -> CONFLICTED
        - total < min_samples_candidate -> INSUFFICIENT_EVIDENCE
        - total >= min_samples_stable and availability >= MIN_AVAILABILITY_FOR_STABLE -> STABLE
        - total >= min_samples_verified and availability >= MIN_AVAILABILITY_FOR_VERIFIED -> VERIFIED
        - total >= min_samples_verified and availability < MIN_AVAILABILITY_FOR_VERIFIED -> DEGRADED
        - total >= min_samples_candidate -> CANDIDATE
        - else -> OBSERVED
        """
        if stale:
            return LearningState.STALE
        if conflicted:
            return LearningState.CONFLICTED
        if total < self._min_samples_candidate:
            return LearningState.INSUFFICIENT_EVIDENCE
        if total >= self._min_samples_stable and availability >= self._min_availability_stable:
            return LearningState.STABLE
        if total >= self._min_samples_verified:
            if availability >= self._min_availability_verified:
                return LearningState.VERIFIED
            return LearningState.DEGRADED
        if total >= self._min_samples_candidate:
            return LearningState.CANDIDATE
        return LearningState.OBSERVED

    def _detect_conflict(self, observations: List[HealthObservation]) -> bool:
        """Detect if observations have conflicted/contradictory signals."""
        health_obs = [o for o in observations if o.category in HEALTH_SIGNAL_CATEGORIES]
        if len(health_obs) < 4:
            return False
        successes = sum(1 for o in health_obs if o.category in AVAILABILITY_SUCCESS_CATEGORIES)
        failures = sum(
            1 for o in health_obs
            if o.category in (ObservationCategory.TRANSPORT_FAILURE, ObservationCategory.HTTP_SERVER_ERROR)
        )
        if successes >= 2 and failures >= 2:
            avail = successes / (successes + failures)
            if 0.30 <= avail <= 0.70:
                return True
        return False

    def _update_circuit_state(
        self,
        record: ApiHealthRecord,
        category: ObservationCategory,
        current_time: float,
    ) -> None:
        """Update circuit breaker state based on new observation."""
        if record.circuit_state == CircuitState.OPEN:
            if record.circuit_recovery_at is not None and current_time >= record.circuit_recovery_at:
                record.circuit_state = CircuitState.HALF_OPEN
        elif record.circuit_state == CircuitState.HALF_OPEN:
            if category in AVAILABILITY_SUCCESS_CATEGORIES:
                record.circuit_state = CircuitState.CLOSED
                record.circuit_opened_at = None
                record.circuit_recovery_at = None
                record.consecutive_failures = 0
            elif category in (ObservationCategory.TRANSPORT_FAILURE, ObservationCategory.HTTP_SERVER_ERROR):
                record.circuit_state = CircuitState.OPEN
                record.circuit_opened_at = current_time
                record.circuit_recovery_at = current_time + self._circuit_recovery_seconds
        elif record.circuit_state == CircuitState.CLOSED:
            if record.consecutive_failures >= self._circuit_open_threshold:
                record.circuit_state = CircuitState.OPEN
                record.circuit_opened_at = current_time
                record.circuit_recovery_at = current_time + self._circuit_recovery_seconds

    # -------------------------------------------------------------------------
    # Management & Reset
    # -------------------------------------------------------------------------

    def get_all_records(self) -> Tuple[Dict[str, ApiHealthRecord], Dict[str, OperationHealthRecord]]:
        """Return copies of all tracked API and operation records."""
        with self._lock:
            return dict(self._api_records), dict(self._operation_records)

    def load_records(
        self,
        api_records: Dict[str, ApiHealthRecord],
        operation_records: Dict[str, OperationHealthRecord],
    ) -> None:
        """Load records into the tracker."""
        with self._lock:
            self._api_records.update(api_records)
            self._operation_records.update(operation_records)

    def all_api_ids(self) -> List[str]:
        """Return all tracked catalog_ids."""
        with self._lock:
            return list(self._api_records.keys())

    def reset_api(self, catalog_id: str) -> bool:
        """Reset health record for a catalog_id. Returns True if existed."""
        with self._lock:
            if catalog_id in self._api_records:
                del self._api_records[catalog_id]
                return True
            return False

    def reset_operation(self, catalog_id: str, operation_id: str) -> bool:
        """Reset health record for an operation. Returns True if existed."""
        op_key = f"{catalog_id}::{operation_id}"
        with self._lock:
            if op_key in self._operation_records:
                del self._operation_records[op_key]
                return True
            return False
