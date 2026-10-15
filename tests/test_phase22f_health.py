"""
tests/test_phase22f_health.py
===============================
NEMO Phase 22F — API Health, Reliability & Controlled Learning Test Suite

Comprehensive test coverage for Phase 22F components across groups A through T:
  Group A: Health state transitions
  Group B: API-level vs operation-level isolation
  Group C: Reliability dimensions
  Group D: Insufficient sample sizes
  Group E: Stale observations
  Group F: Conflicting observations
  Group G: Rate limiting
  Group H: Authentication failures
  Group I: Transport failures
  Group J: Schema validation failures
  Group K: Verification failures
  Group L: Policy denials excluded
  Group M: Circuit breaker
  Group N: No automatic destructive retries
  Group O: Bounded history and persistence
  Group P: Corrupted record recovery
  Group Q: Credential redaction
  Group R: No authorization policy changes
  Group S: No network activity
  Group T: ApiExecutionEngine integration
"""

import json
import socket
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.external_api.execution_models import (
    ApiExecutionRequest,
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)
from core.external_api.health_integration import (
    HealthAwareCapabilityService,
    HealthAwareExecutionEngine,
)
from core.external_api.health_models import (
    CREDENTIAL_FAILURE_IS_NOT_AVAILABILITY_FAILURE,
    NO_CREDENTIAL_IN_HEALTH_RECORDS,
    POLICY_DENIAL_IS_NOT_API_FAILURE,
    USER_CANCELLATION_IS_NOT_API_FAILURE,
    ApiHealthRecord,
    CircuitState,
    HealthObservation,
    HealthState,
    LearningState,
    ObservationCategory,
    OperationHealthRecord,
    ReliabilityDimensions,
)
from core.external_api.health_store import HealthStore
from core.external_api.health_tracker import (
    CIRCUIT_OPEN_THRESHOLD,
    CIRCUIT_RECOVERY_SECONDS,
    MIN_SAMPLES_FOR_CANDIDATE,
    MIN_SAMPLES_FOR_VERIFIED,
    STALE_THRESHOLD_SECONDS,
    ApiHealthTracker,
    categorize_outcome,
)


# =============================================================================
# Test Fixtures & Helpers
# =============================================================================

def make_exec_result(
    outcome: ExecutionOutcome = ExecutionOutcome.SUCCESS,
    stage_reached: ExecutionStage = ExecutionStage.COMPLETE,
    catalog_id: str = "cat_test",
    operation_id: str = "op_test",
    http_status_code: int = 200,
    elapsed_ms: float = 120.0,
    correlation_id: str = "corr-1111-2222",
    error_message: str = None,
) -> ApiExecutionResult:
    """Helper to create valid ApiExecutionResult objects respecting dataclass invariants."""
    # Enforce invariants
    if outcome == ExecutionOutcome.SUCCESS:
        stage_reached = ExecutionStage.COMPLETE
        if http_status_code is None:
            http_status_code = 200

    if http_status_code is not None and stage_reached < ExecutionStage.RESPONSE_RECEIVED:
        stage_reached = ExecutionStage.RESPONSE_RECEIVED

    return ApiExecutionResult(
        outcome=outcome,
        stage_reached=stage_reached,
        catalog_id=catalog_id,
        operation_id=operation_id,
        correlation_id=correlation_id,
        http_status_code=http_status_code,
        elapsed_ms=elapsed_ms,
        error_message=error_message,
        response_body="{\"status\": \"ok\"}",
    )


# =============================================================================
# Group A: Health State Transitions
# =============================================================================

class TestGroupAHealthStateTransitions:
    """Test transitions between UNKNOWN, HEALTHY, DEGRADED, UNAVAILABLE, and HALF_OPEN."""

    def test_unknown_to_healthy_on_sufficient_successes(self):
        tracker = ApiHealthTracker()
        cid = "cat_a1"
        op_id = "op_a1"

        # Initially no record
        assert tracker.get_api_health(cid) is None

        # 1-2 successes: total < MIN_SAMPLES_FOR_CANDIDATE (3) -> UNKNOWN
        t0 = 1000.0
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, operation_id=op_id),
                current_time=t0 + i,
            )
            rec = tracker.get_api_health(cid)
            assert rec.health_state == HealthState.UNKNOWN

        # 3rd success reaches min candidate -> transitions to HEALTHY
        tracker.record_execution_result(
            make_exec_result(catalog_id=cid, operation_id=op_id),
            current_time=t0 + 2,
        )
        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.HEALTHY

    def test_healthy_to_degraded_on_repeated_failures(self):
        tracker = ApiHealthTracker()
        cid = "cat_a2"
        op_id = "op_a2"
        t0 = 2000.0

        # Build healthy record (10 successes)
        for i in range(10):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, operation_id=op_id),
                current_time=t0 + i,
            )
        assert tracker.get_api_health(cid).health_state == HealthState.HEALTHY

        # 2 failures -> consecutive_failures = 2 -> DEGRADED
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    operation_id=op_id,
                    http_status_code=None,
                ),
                current_time=t0 + 10 + i,
            )
        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.DEGRADED

    def test_degraded_to_unavailable_on_circuit_threshold(self):
        tracker = ApiHealthTracker()
        cid = "cat_a3"
        op_id = "op_a3"
        t0 = 3000.0

        # 5 consecutive transport failures -> reaches CIRCUIT_OPEN_THRESHOLD -> UNAVAILABLE
        for i in range(CIRCUIT_OPEN_THRESHOLD):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    operation_id=op_id,
                    http_status_code=None,
                ),
                current_time=t0 + i,
            )
        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.UNAVAILABLE
        assert rec.circuit_state == CircuitState.OPEN

    def test_unavailable_to_half_open_after_recovery_timeout(self):
        tracker = ApiHealthTracker()
        cid = "cat_a4"
        op_id = "op_a4"
        t0 = 4000.0

        # Trip circuit
        for i in range(CIRCUIT_OPEN_THRESHOLD):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    operation_id=op_id,
                    http_status_code=None,
                ),
                current_time=t0 + i,
            )
        assert tracker.is_circuit_open(cid, current_time=t0 + 10) is True

        # Check after recovery timeout (e.g. +61s)
        t_recovery = t0 + 10 + CIRCUIT_RECOVERY_SECONDS + 1.0
        assert tracker.is_circuit_open(cid, current_time=t_recovery) is False
        assert tracker.get_circuit_state(cid, current_time=t_recovery) == CircuitState.HALF_OPEN

    def test_half_open_transitions_closed_on_success_or_open_on_failure(self):
        tracker = ApiHealthTracker()
        cid = "cat_a5"
        op_id = "op_a5"
        t0 = 5000.0

        for i in range(CIRCUIT_OPEN_THRESHOLD):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    operation_id=op_id,
                    http_status_code=None,
                ),
                current_time=t0 + i,
            )
        t_recovery = t0 + CIRCUIT_OPEN_THRESHOLD + CIRCUIT_RECOVERY_SECONDS + 2.0
        # Trigger transition to HALF_OPEN
        assert tracker.get_circuit_state(cid, current_time=t_recovery) == CircuitState.HALF_OPEN

        # Success in HALF_OPEN -> transitions to CLOSED
        tracker.record_execution_result(
            make_exec_result(catalog_id=cid, operation_id=op_id),
            current_time=t_recovery + 1.0,
        )
        assert tracker.get_circuit_state(cid, current_time=t_recovery + 1.0) == CircuitState.CLOSED


# =============================================================================
# Group B: API-Level vs Operation-Level Isolation
# =============================================================================

class TestGroupBIsolation:
    """Test that API-level and operation-level health tracking are cleanly isolated."""

    def test_one_operation_failing_does_not_mark_other_operations_unavailable(self):
        tracker = ApiHealthTracker()
        cid = "cat_b1"
        op1 = "op_b1_fail"
        op2 = "op_b2_good"
        t0 = 1000.0

        # op2 succeeds 5 times
        for i in range(5):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, operation_id=op2),
                current_time=t0 + i,
            )

        # op1 fails 5 times with HTTP 500
        for i in range(5):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    operation_id=op1,
                    http_status_code=500,
                ),
                current_time=t0 + 10 + i,
            )

        op1_health = tracker.get_operation_health(cid, op1)
        op2_health = tracker.get_operation_health(cid, op2)

        assert op1_health.health_state == HealthState.UNAVAILABLE
        assert op2_health.health_state == HealthState.HEALTHY

    def test_one_operation_failing_does_not_mark_api_as_unavailable(self):
        tracker = ApiHealthTracker()
        cid = "cat_b2"
        op1 = "op_b2_fail"
        t0 = 2000.0

        # op1 fails 10 times with HTTP 500 (single endpoint failure)
        for i in range(10):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    operation_id=op1,
                    http_status_code=500,
                ),
                current_time=t0 + i,
            )

        api_health = tracker.get_api_health(cid)
        op1_health = tracker.get_operation_health(cid, op1)

        # op1 is unavailable
        assert op1_health.health_state == HealthState.UNAVAILABLE
        # The API itself is NOT marked UNAVAILABLE (it may be DEGRADED, but circuit is closed)
        assert api_health.health_state != HealthState.UNAVAILABLE
        assert tracker.is_circuit_open(cid, current_time=t0 + 10) is False

    def test_api_record_and_operation_record_are_separate_objects(self):
        tracker = ApiHealthTracker()
        cid = "cat_b3"
        op1 = "op_b3"

        tracker.record_execution_result(make_exec_result(catalog_id=cid, operation_id=op1))
        api_rec = tracker.get_api_health(cid)
        op_rec = tracker.get_operation_health(cid, op1)

        assert isinstance(api_rec, ApiHealthRecord)
        assert isinstance(op_rec, OperationHealthRecord)
        assert api_rec is not op_rec
        assert api_rec.catalog_id == cid
        assert op_rec.operation_id == op1


# =============================================================================
# Group C: Reliability Dimensions
# =============================================================================

class TestGroupCReliabilityDimensions:
    """Test multidimensional reliability calculation."""

    def test_availability_computed_from_relevant_observations_only(self):
        tracker = ApiHealthTracker()
        cid = "cat_c1"
        op_id = "op_c1"
        t0 = 1000.0

        # 8 successes, 2 server errors, 2 policy denials (excluded)
        for i in range(8):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, operation_id=op_id),
                current_time=t0 + i,
            )
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    operation_id=op_id,
                    http_status_code=500,
                ),
                current_time=t0 + 10 + i,
            )
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.POLICY_DENIED,
                    stage_reached=ExecutionStage.POLICY_EVALUATED,
                    catalog_id=cid,
                    operation_id=op_id,
                    http_status_code=None,
                ),
                current_time=t0 + 20 + i,
            )

        rec = tracker.get_api_health(cid)
        assert rec.reliability is not None
        # Availability = 8 successes / 10 relevant observations = 0.8
        assert rec.reliability.availability == 0.8
        assert rec.reliability.sample_count == 10

    def test_latency_percentiles_computed_from_elapsed_ms(self):
        tracker = ApiHealthTracker()
        cid = "cat_c2"
        t0 = 1000.0

        latencies = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
        for i, lat in enumerate(latencies):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, elapsed_ms=lat),
                current_time=t0 + i,
            )

        rec = tracker.get_api_health(cid)
        assert rec.reliability.latency_p50_ms == 60.0
        assert rec.reliability.latency_p95_ms == 100.0

    def test_auth_stability_separate_from_availability(self):
        tracker = ApiHealthTracker()
        cid = "cat_c3"
        t0 = 1000.0

        # 8 successes, 2 auth failures (401)
        for i in range(8):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid),
                current_time=t0 + i,
            )
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    http_status_code=401,
                ),
                current_time=t0 + 10 + i,
            )

        rec = tracker.get_api_health(cid)
        # Auth failures excluded from availability metric
        assert rec.reliability.availability == 1.0
        # Auth stability reflects 8 successes out of 10 auth-relevant calls
        assert rec.reliability.auth_stability == 0.8


# =============================================================================
# Group D: Insufficient Sample Sizes
# =============================================================================

class TestGroupDInsufficientSamples:
    """Test handling of small observation sample sizes."""

    def test_insufficient_samples_results_in_insufficient_evidence(self):
        tracker = ApiHealthTracker()
        cid = "cat_d1"
        t0 = 1000.0

        # 2 samples (< MIN_SAMPLES_FOR_CANDIDATE = 3)
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid),
                current_time=t0 + i,
            )

        rec = tracker.get_api_health(cid)
        assert rec.learning_state == LearningState.INSUFFICIENT_EVIDENCE
        assert rec.health_state == HealthState.UNKNOWN
        assert rec.total_observations == 2


# =============================================================================
# Group E: Stale Observations
# =============================================================================

class TestGroupEStaleObservations:
    """Test staleness transitions when observations are older than threshold."""

    def test_last_observed_older_than_stale_threshold_transitions_to_stale(self):
        tracker = ApiHealthTracker(stale_threshold_seconds=100.0)
        cid = "cat_e1"
        t0 = 1000.0

        for i in range(5):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid),
                current_time=t0 + i,
            )
        assert tracker.get_api_health(cid).health_state == HealthState.HEALTHY

        # Query 150 seconds later (> 100s stale threshold)
        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.HEALTHY

        # Now record or recompute with current_time = t0 + 200
        # Re-evaluating health state
        stale_state = tracker._compute_health_state(rec, current_time=t0 + 200.0)
        assert stale_state == HealthState.STALE

        stale_learning = tracker._compute_learning_state(
            total=rec.total_observations,
            availability=1.0,
            conflicted=False,
            stale=True,
        )
        assert stale_learning == LearningState.STALE


# =============================================================================
# Group F: Conflicting Observations
# =============================================================================

class TestGroupFConflictedObservations:
    """Test detection of conflicting signals."""

    def test_mixed_success_and_failure_patterns_detected_as_conflicted(self):
        tracker = ApiHealthTracker()
        cid = "cat_f1"
        t0 = 1000.0

        # Interleaved successes and failures (50% failure rate)
        for i in range(6):
            if i % 2 == 0:
                tracker.record_execution_result(
                    make_exec_result(catalog_id=cid),
                    current_time=t0 + i,
                )
            else:
                tracker.record_execution_result(
                    make_exec_result(
                        outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                        stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                        catalog_id=cid,
                        http_status_code=None,
                    ),
                    current_time=t0 + i,
                )

        rec = tracker.get_api_health(cid)
        assert rec.learning_state == LearningState.CONFLICTED


# =============================================================================
# Group G: Rate Limiting
# =============================================================================

class TestGroupGRateLimiting:
    """Test 429 rate limiting detection."""

    def test_429_categorization_and_rate_limited_health_state(self):
        tracker = ApiHealthTracker()
        cid = "cat_g1"
        t0 = 1000.0

        # Verify categorization
        cat = categorize_outcome(ExecutionOutcome.HTTP_ERROR, ExecutionStage.RESPONSE_RECEIVED, 429)
        assert cat == ObservationCategory.HTTP_RATE_LIMITED

        # Pattern of 429s
        for i in range(5):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    http_status_code=429,
                ),
                current_time=t0 + i,
            )

        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.RATE_LIMITED
        assert rec.reliability.rate_limit_frequency == 1.0


# =============================================================================
# Group H: Authentication Failures
# =============================================================================

class TestGroupHAuthFailures:
    """Test 401 authentication failure categorization and state."""

    def test_401_categorization_and_auth_failing_state(self):
        tracker = ApiHealthTracker()
        cid = "cat_h1"
        t0 = 1000.0

        cat = categorize_outcome(ExecutionOutcome.HTTP_ERROR, ExecutionStage.RESPONSE_RECEIVED, 401)
        assert cat == ObservationCategory.HTTP_AUTH_FAILED

        # Pattern of 401s
        for i in range(5):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    http_status_code=401,
                ),
                current_time=t0 + i,
            )

        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.AUTH_FAILING
        assert rec.reliability.auth_stability == 0.0


# =============================================================================
# Group I: Transport Failures
# =============================================================================

class TestGroupITransportFailures:
    """Test transport failure and timeout outcomes."""

    def test_transport_failure_and_timeout_count_toward_consecutive_failures(self):
        tracker = ApiHealthTracker()
        cid = "cat_i1"
        t0 = 1000.0

        # TRANSPORT_FAILURE outcome
        cat1 = categorize_outcome(ExecutionOutcome.TRANSPORT_FAILURE, ExecutionStage.TRANSPORT_CONNECTED)
        assert cat1 == ObservationCategory.TRANSPORT_FAILURE

        # TIMEOUT outcome
        cat2 = categorize_outcome(ExecutionOutcome.TIMEOUT, ExecutionStage.REQUEST_SENT)
        assert cat2 == ObservationCategory.TRANSPORT_FAILURE

        # 3 transport failures
        tracker.record_execution_result(
            make_exec_result(
                outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                catalog_id=cid,
                http_status_code=None,
            ),
            current_time=t0,
        )
        tracker.record_execution_result(
            make_exec_result(
                outcome=ExecutionOutcome.TIMEOUT,
                stage_reached=ExecutionStage.REQUEST_SENT,
                catalog_id=cid,
                http_status_code=None,
            ),
            current_time=t0 + 1,
        )

        rec = tracker.get_api_health(cid)
        assert rec.consecutive_failures == 2
        assert rec.consecutive_successes == 0


# =============================================================================
# Group J & K: Schema Validation and Verification Failures
# =============================================================================

class TestGroupJKResponseValidation:
    """Test that schema validation failures affect response_validity but not availability."""

    def test_response_validation_failed_affects_validity_not_availability(self):
        tracker = ApiHealthTracker()
        cid = "cat_j1"
        t0 = 1000.0

        # 8 valid responses, 2 response validation failures
        for i in range(8):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid),
                current_time=t0 + i,
            )
        for i in range(2):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.RESPONSE_VALIDATION_FAILED,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    http_status_code=200,
                ),
                current_time=t0 + 10 + i,
            )

        rec = tracker.get_api_health(cid)
        # Availability is 1.0 because HTTP succeeded
        assert rec.reliability.availability == 1.0
        # Response validity is 8/10 = 0.8
        assert rec.reliability.response_validity == 0.8
        # Endpoint stability is False
        assert rec.reliability.endpoint_stability is False


# =============================================================================
# Group L: Policy Denials Excluded
# =============================================================================

class TestGroupLPolicyDenialsExcluded:
    """Test that non-API outcomes are strictly excluded from health and availability stats."""

    @pytest.mark.parametrize("outcome", [
        ExecutionOutcome.POLICY_DENIED,
        ExecutionOutcome.CREDENTIAL_MISSING,
        ExecutionOutcome.CONFIRMATION_REQUIRED,
        ExecutionOutcome.CONFIRMATION_FAILED,
        ExecutionOutcome.AUTHORIZATION_DENIED,
        ExecutionOutcome.NETWORK_POLICY_DENIED,
    ])
    def test_non_api_outcomes_do_not_increment_consecutive_failures(self, outcome):
        tracker = ApiHealthTracker()
        cid = "cat_l1"

        # 3 successes first
        for i in range(3):
            tracker.record_execution_result(make_exec_result(catalog_id=cid))
        assert tracker.get_api_health(cid).consecutive_successes == 3
        assert tracker.get_api_health(cid).consecutive_failures == 0

        # Record policy outcome
        tracker.record_execution_result(
            make_exec_result(
                outcome=outcome,
                stage_reached=ExecutionStage.POLICY_EVALUATED,
                catalog_id=cid,
                http_status_code=None,
            )
        )

        rec = tracker.get_api_health(cid)
        # consecutive_failures must remain 0
        assert rec.consecutive_failures == 0
        # Availability must remain 1.0
        assert rec.reliability.availability == 1.0


# =============================================================================
# Group M: Circuit Breaker
# =============================================================================

class TestGroupMCircuitBreaker:
    """Test circuit breaker opening, auto-recovery, and advisory nature."""

    def test_circuit_opens_at_threshold_and_recovers_to_half_open(self):
        tracker = ApiHealthTracker(circuit_open_threshold=5, circuit_recovery_seconds=30.0)
        cid = "cat_m1"
        t0 = 1000.0

        for i in range(4):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    http_status_code=None,
                ),
                current_time=t0 + i,
            )
            assert tracker.is_circuit_open(cid, current_time=t0 + i) is False

        # 5th failure trips breaker
        tracker.record_execution_result(
            make_exec_result(
                outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                catalog_id=cid,
                http_status_code=None,
            ),
            current_time=t0 + 4,
        )
        assert tracker.is_circuit_open(cid, current_time=t0 + 4) is True
        assert tracker.get_circuit_state(cid, current_time=t0 + 4) == CircuitState.OPEN

        # 10s later -> still OPEN
        assert tracker.is_circuit_open(cid, current_time=t0 + 14) is True

        # 35s later (> 30s recovery) -> auto-transitions to HALF_OPEN, is_circuit_open() returns False
        assert tracker.is_circuit_open(cid, current_time=t0 + 35) is False
        assert tracker.get_circuit_state(cid, current_time=t0 + 35) == CircuitState.HALF_OPEN


# =============================================================================
# Group N: No Automatic Destructive Retries
# =============================================================================

class TestGroupNNoDestructiveRetries:
    """Verify that HealthAwareExecutionEngine executes the underlying engine exactly once."""

    def test_execution_engine_called_exactly_once(self):
        mock_engine = MagicMock()
        mock_engine.execute.return_value = make_exec_result()
        tracker = ApiHealthTracker()

        health_engine = HealthAwareExecutionEngine(
            execution_engine=mock_engine,
            health_tracker=tracker,
        )

        req = ApiExecutionRequest(
            catalog_id="cat_n1",
            operation_id="op_n1",
            method="DELETE",
            path="/items/123",
            base_url="https://api.example.com",
        )

        res = health_engine.execute(req)
        assert res.is_success is True
        # Underlying engine must be called exactly once — NO automatic retries
        assert mock_engine.execute.call_count == 1


# =============================================================================
# Group O: Bounded History and Persistence
# =============================================================================

class TestGroupOBoundedHistoryAndPersistence:
    """Test observation window capping, persistence roundtrip, and retention pruning."""

    def test_observation_window_is_strictly_bounded(self):
        tracker = ApiHealthTracker(
            max_observations_per_api=5,
            max_observations_per_operation=3,
        )
        cid = "cat_o1"
        op_id = "op_o1"

        for i in range(10):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, operation_id=op_id)
            )

        api_rec = tracker.get_api_health(cid)
        op_rec = tracker.get_operation_health(cid, op_id)

        assert len(api_rec.recent_observations) == 5
        assert len(op_rec.recent_observations) == 3
        assert api_rec.total_observations == 10
        assert op_rec.total_observations == 10

    def test_health_store_save_and_load_roundtrip(self, tmp_path):
        store_file = tmp_path / "test_health.json"
        store = HealthStore(store_path=store_file)
        tracker = ApiHealthTracker()

        cid = "cat_o2"
        op_id = "op_o2"
        for i in range(3):
            tracker.record_execution_result(
                make_exec_result(catalog_id=cid, operation_id=op_id)
            )

        api_records, op_records = tracker.get_all_records()
        save_ok = store.save(api_records, op_records)
        assert save_ok is True
        assert store_file.exists()

        loaded_api, loaded_op = store.load()
        assert cid in loaded_api
        assert f"{cid}::{op_id}" in loaded_op
        assert loaded_api[cid].total_observations == 3
        assert loaded_op[f"{cid}::{op_id}"].total_observations == 3

    def test_health_store_prune_stale(self, tmp_path):
        store = HealthStore(store_path=tmp_path / "prune.json", retention_days=10)
        t_now = 100000.0

        api_records = {
            "fresh": ApiHealthRecord(catalog_id="fresh", last_observed_at=t_now - 100),
            "stale": ApiHealthRecord(catalog_id="stale", last_observed_at=t_now - (15 * 86400)),
        }
        op_records = {
            "fresh::op": OperationHealthRecord(catalog_id="fresh", operation_id="op", last_observed_at=t_now - 100),
            "stale::op": OperationHealthRecord(catalog_id="stale", operation_id="op", last_observed_at=t_now - (15 * 86400)),
        }

        api_removed, op_removed = store.prune_stale(api_records, op_records, current_time=t_now)
        assert api_removed == 1
        assert op_removed == 1
        assert "fresh" in api_records
        assert "stale" not in api_records


# =============================================================================
# Group P: Corrupted Record Recovery
# =============================================================================

class TestGroupPCorruptedRecordRecovery:
    """Test resilient loading in the presence of corrupted files or records."""

    def test_corrupt_json_silently_returns_empty(self, tmp_path):
        bad_file = tmp_path / "bad.json"
        bad_file.write_text("{this is not json", encoding="utf-8")
        store = HealthStore(store_path=bad_file)

        api_recs, op_recs = store.load()
        assert api_recs == {}
        assert op_recs == {}

    def test_version_mismatch_silently_returns_empty(self, tmp_path):
        mismatch_file = tmp_path / "mismatch.json"
        mismatch_file.write_text(json.dumps({"version": "99z", "api_records": []}), encoding="utf-8")
        store = HealthStore(store_path=mismatch_file)

        api_recs, op_recs = store.load()
        assert api_recs == {}
        assert op_recs == {}

    def test_per_record_corruption_skips_bad_record_and_loads_rest(self, tmp_path):
        mixed_file = tmp_path / "mixed.json"
        good_rec = ApiHealthRecord(catalog_id="good_cat").to_dict()
        bad_rec = {"catalog_id_missing": True}
        data = {
            "version": "22f",
            "api_records": [good_rec, bad_rec],
            "operation_records": [],
        }
        mixed_file.write_text(json.dumps(data), encoding="utf-8")

        store = HealthStore(store_path=mixed_file)
        api_recs, _ = store.load()
        assert "good_cat" in api_recs
        assert len(api_recs) == 1


# =============================================================================
# Group Q: Credential Redaction & Security Invariants
# =============================================================================

class TestGroupQCredentialRedaction:
    """Verify that credentials are never stored or logged in health domain objects."""

    def test_security_invariants_constants(self):
        assert NO_CREDENTIAL_IN_HEALTH_RECORDS is True
        assert POLICY_DENIAL_IS_NOT_API_FAILURE is True
        assert CREDENTIAL_FAILURE_IS_NOT_AVAILABILITY_FAILURE is True
        assert USER_CANCELLATION_IS_NOT_API_FAILURE is True

    def test_observation_contains_no_body_or_credential_fields(self):
        obs = HealthObservation(
            observation_id="obs-1",
            catalog_id="cat-sec",
            operation_id="op-sec",
            category=ObservationCategory.HTTP_SUCCESS,
            timestamp=100.0,
            elapsed_ms=50.0,
            http_status_code=200,
            correlation_id="corr-sec",
        )
        d = obs.to_dict()
        assert "body" not in d
        assert "credentials" not in d
        assert "api_key" not in d
        assert "token" not in d
        assert "authorization" not in d


# =============================================================================
# Group R: No Authorization Policy Changes
# =============================================================================

class TestGroupRNoAuthorizationPolicyChanges:
    """Verify that health states and advisory circuit checks never modify policy decisions."""

    def test_circuit_open_is_purely_advisory(self):
        tracker = ApiHealthTracker()
        cid = "cat_r1"

        # Record 5 transport failures to open circuit
        for _ in range(5):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    http_status_code=None,
                )
            )

        assert tracker.is_circuit_open(cid) is True

        mock_engine = MagicMock()
        mock_engine.execute.return_value = make_exec_result(catalog_id=cid)
        health_engine = HealthAwareExecutionEngine(mock_engine, tracker)

        assert health_engine.is_circuit_advisory_open(cid) is True

        # Calling execute still delegates to underlying engine — execution engine enforces policy
        req = ApiExecutionRequest(
            catalog_id=cid,
            operation_id="op_r1",
            method="GET",
            path="/status",
            base_url="https://api.example.com",
        )
        res = health_engine.execute(req)
        assert res is not None
        assert mock_engine.execute.call_count == 1


# =============================================================================
# Group S: No Network Activity
# =============================================================================

class TestGroupSNoNetworkActivity:
    """Verify that health components never initiate network connections directly."""

    def test_health_tracker_makes_no_network_calls(self, monkeypatch):
        def guarded_connect(*args, **kwargs):
            raise AssertionError("Unexpected network call in health tracker!")

        monkeypatch.setattr(socket, "create_connection", guarded_connect)

        tracker = ApiHealthTracker()
        cid = "cat_s1"
        for _ in range(10):
            tracker.record_execution_result(make_exec_result(catalog_id=cid))
            tracker.is_circuit_open(cid)
            tracker.get_api_health(cid)


# =============================================================================
# Group T: ApiExecutionEngine Integration
# =============================================================================

class TestGroupTApiExecutionEngineIntegration:
    """Test HealthAwareExecutionEngine end-to-end delegation and failure isolation."""

    def test_health_aware_engine_delegates_and_records_passively(self):
        mock_engine = MagicMock()
        expected_result = make_exec_result(catalog_id="cat_t1", operation_id="op_t1")
        mock_engine.execute.return_value = expected_result

        tracker = ApiHealthTracker()
        health_engine = HealthAwareExecutionEngine(
            execution_engine=mock_engine,
            health_tracker=tracker,
        )

        req = ApiExecutionRequest(
            catalog_id="cat_t1",
            operation_id="op_t1",
            method="GET",
            path="/items",
            base_url="https://api.example.com",
        )

        res = health_engine.execute(req)
        assert res is expected_result
        assert tracker.get_api_health("cat_t1").total_observations == 1

    def test_health_recording_failure_does_not_affect_execution_result(self):
        mock_engine = MagicMock()
        expected_result = make_exec_result(catalog_id="cat_t2", operation_id="op_t2")
        mock_engine.execute.return_value = expected_result

        bad_tracker = MagicMock()
        bad_tracker.record_execution_result.side_effect = RuntimeError("Disk full!")

        health_engine = HealthAwareExecutionEngine(
            execution_engine=mock_engine,
            health_tracker=bad_tracker,
        )

        req = ApiExecutionRequest(
            catalog_id="cat_t2",
            operation_id="op_t2",
            method="GET",
            path="/items",
            base_url="https://api.example.com",
        )

        # Must NOT raise, result must be returned cleanly
        res = health_engine.execute(req)
        assert res is expected_result

    def test_health_aware_capability_service_ranks_healthy_candidates_higher(self):
        mock_cap_service = MagicMock()
        tracker = ApiHealthTracker()

        # Candidate 1 belongs to healthy catalog
        c1 = MagicMock()
        c1.catalog_id = "cat_healthy"
        c1.operation.catalog_id = "cat_healthy"

        # Candidate 2 belongs to unavailable catalog
        c2 = MagicMock()
        c2.catalog_id = "cat_down"
        c2.operation.catalog_id = "cat_down"

        # Record 5 failures for cat_down
        for _ in range(5):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id="cat_down",
                    http_status_code=None,
                )
            )

        discovery_result = MagicMock()
        # Original candidates ordered [c2, c1]
        discovery_result.candidates = [c2, c1]
        discovery_result.goal = "test goal"
        discovery_result.is_ambiguous = False
        discovery_result.insufficient_evidence = False
        discovery_result.policy_results = {}
        mock_cap_service.discover_capabilities.return_value = discovery_result

        health_cap_service = HealthAwareCapabilityService(
            capability_service=mock_cap_service,
            health_tracker=tracker,
        )

        result = health_cap_service.discover_capabilities("test goal")
        # c1 (healthy) should now be ranked first!
        assert result.candidates[0] is c1
        assert result.candidates[1] is c2

    def test_health_summary_output(self):
        tracker = ApiHealthTracker()
        mock_engine = MagicMock()
        health_engine = HealthAwareExecutionEngine(mock_engine, tracker)

        # Unknown catalog
        summary_unknown = health_engine.get_health_summary("unknown_cat")
        assert summary_unknown["catalog_id"] == "unknown_cat"
        assert summary_unknown["health_state"] == HealthState.UNKNOWN.value
        assert summary_unknown["is_circuit_open"] is False

        # Known catalog with observations
        for _ in range(3):
            tracker.record_execution_result(make_exec_result(catalog_id="known_cat"))

        summary_known = health_engine.get_health_summary("known_cat")
        assert summary_known["catalog_id"] == "known_cat"
        assert summary_known["health_state"] == HealthState.HEALTHY.value
        assert summary_known["total_observations"] == 3
        assert summary_known["reliability"] is not None

    def test_auto_persistence_in_health_engine(self, tmp_path):
        store_file = tmp_path / "auto_persist.json"
        store = HealthStore(store_path=store_file)
        tracker = ApiHealthTracker()
        mock_engine = MagicMock()
        mock_engine.execute.return_value = make_exec_result(catalog_id="cat_auto")

        health_engine = HealthAwareExecutionEngine(
            execution_engine=mock_engine,
            health_tracker=tracker,
            health_store=store,
            auto_persist_after=2,
        )

        req = ApiExecutionRequest(
            catalog_id="cat_auto",
            operation_id="op_auto",
            method="GET",
            path="/test",
            base_url="https://api.example.com",
        )

        # 1st call -> not persisted yet
        health_engine.execute(req)
        assert not store_file.exists()

        # 2nd call -> auto-persists!
        health_engine.execute(req)
        assert store_file.exists()


class TestGroupAAdditionalTransitions:
    """Additional transitions: verified, stable, quarantined, half-open failure."""

    def test_learning_state_candidate_to_verified_to_stable(self):
        tracker = ApiHealthTracker()
        cid = "cat_learn"
        t0 = 1000.0

        # 3 successes -> CANDIDATE
        for i in range(3):
            tracker.record_execution_result(make_exec_result(catalog_id=cid), current_time=t0 + i)
        rec = tracker.get_api_health(cid)
        assert rec.learning_state == LearningState.CANDIDATE

        # 10 successes -> VERIFIED (>= 10 samples, availability >= 0.85)
        for i in range(3, 10):
            tracker.record_execution_result(make_exec_result(catalog_id=cid), current_time=t0 + i)
        rec = tracker.get_api_health(cid)
        assert rec.learning_state == LearningState.VERIFIED

        # 30 successes -> STABLE (>= 30 samples, availability >= 0.95)
        for i in range(10, 30):
            tracker.record_execution_result(make_exec_result(catalog_id=cid), current_time=t0 + i)
        rec = tracker.get_api_health(cid)
        assert rec.learning_state == LearningState.STABLE

    def test_learning_state_degrades_when_verified_fails(self):
        tracker = ApiHealthTracker()
        cid = "cat_degrade"
        t0 = 1000.0

        # 16 successes (availability = 1.0 -> VERIFIED)
        for i in range(16):
            tracker.record_execution_result(make_exec_result(catalog_id=cid), current_time=t0 + i)
        assert tracker.get_api_health(cid).learning_state == LearningState.VERIFIED

        # 4 failures -> total = 20, successes = 16 -> availability = 16/20 = 0.80 (< 0.85, > 0.70 not conflicted)
        for i in range(4):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.HTTP_ERROR,
                    stage_reached=ExecutionStage.RESPONSE_RECEIVED,
                    catalog_id=cid,
                    http_status_code=500,
                ),
                current_time=t0 + 16 + i,
            )
        rec = tracker.get_api_health(cid)
        assert rec.reliability.availability == 0.80
        assert rec.learning_state == LearningState.DEGRADED

    def test_quarantined_health_state_overrides_others(self):
        tracker = ApiHealthTracker()
        cid = "cat_quar"
        for _ in range(10):
            tracker.record_execution_result(make_exec_result(catalog_id=cid))

        rec = tracker.get_api_health(cid)
        assert rec.health_state == HealthState.HEALTHY

        # Explicitly set quarantined
        rec.health_state = HealthState.QUARANTINED
        computed = tracker._compute_health_state(rec, time.time())
        assert computed == HealthState.QUARANTINED

    def test_half_open_failure_transitions_back_to_open(self):
        tracker = ApiHealthTracker(circuit_open_threshold=5, circuit_recovery_seconds=30.0)
        cid = "cat_ho_fail"
        t0 = 1000.0

        for i in range(5):
            tracker.record_execution_result(
                make_exec_result(
                    outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                    stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                    catalog_id=cid,
                    http_status_code=None,
                ),
                current_time=t0 + i,
            )
        assert tracker.get_circuit_state(cid, current_time=t0 + 4) == CircuitState.OPEN

        t_recovery = t0 + 4 + 30.0 + 1.0
        # Check transition to HALF_OPEN
        assert tracker.get_circuit_state(cid, current_time=t_recovery) == CircuitState.HALF_OPEN

        # Now failure occurs in HALF_OPEN
        tracker.record_execution_result(
            make_exec_result(
                outcome=ExecutionOutcome.TRANSPORT_FAILURE,
                stage_reached=ExecutionStage.TRANSPORT_CONNECTED,
                catalog_id=cid,
                http_status_code=None,
            ),
            current_time=t_recovery + 1.0,
        )
        # Must be back to OPEN
        assert tracker.get_circuit_state(cid, current_time=t_recovery + 1.0) == CircuitState.OPEN


class TestGroupOAdditionalStoreFeatures:
    """Additional store testing: stats, capacity capping, resets."""

    def test_store_stats(self, tmp_path):
        store_file = tmp_path / "stats_test.json"
        store = HealthStore(store_path=store_file)
        assert store.stats()["exists"] is False

        store.save({"c1": ApiHealthRecord(catalog_id="c1")}, {})
        stats = store.stats()
        assert stats["exists"] is True
        assert stats["size_bytes"] > 0
        assert stats["version"] == "22f"

    def test_store_capping_limits(self, tmp_path):
        store_file = tmp_path / "capped.json"
        store = HealthStore(store_path=store_file, max_api_records=2, max_operation_records=2)

        apis = {
            f"c{i}": ApiHealthRecord(catalog_id=f"c{i}", updated_at=float(i))
            for i in range(5)
        }
        ops = {
            f"c{i}::op": OperationHealthRecord(catalog_id=f"c{i}", operation_id="op", updated_at=float(i))
            for i in range(5)
        }

        assert store.save(apis, ops) is True
        loaded_apis, loaded_ops = store.load()
        assert len(loaded_apis) == 2
        assert len(loaded_ops) == 2

    def test_tracker_reset_methods(self):
        tracker = ApiHealthTracker()
        tracker.record_execution_result(make_exec_result(catalog_id="c1", operation_id="op1"))
        assert "c1" in tracker.all_api_ids()
        assert tracker.get_operation_health("c1", "op1") is not None

        # Reset operation
        assert tracker.reset_operation("c1", "op1") is True
        assert tracker.get_operation_health("c1", "op1") is None
        assert tracker.reset_operation("c1", "op1") is False

        # Reset API
        assert tracker.reset_api("c1") is True
        assert tracker.get_api_health("c1") is None
        assert tracker.reset_api("c1") is False

