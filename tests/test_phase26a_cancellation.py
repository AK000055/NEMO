"""
tests/test_phase26a_cancellation.py
===================================
NEMO Phase 26A — Cooperative Cancellation and Emergency Stop Tests.

Tests:
  1. test_emergency_stop_blocks_new_execution
  2. test_emergency_stop_reset_allows_execution
  3. test_cancellation_token_raises_cancelled
  4. test_cancellation_token_is_cancelled_nonraising
  5. test_repeated_stop_safe
  6. test_cancellation_not_reported_as_success
  7. test_stop_does_not_corrupt_state
  8. test_emergency_stop_audit
  9. test_controller_cancellation_token_returns_cancelled_state
"""

import time
import pytest
from unittest.mock import MagicMock

from core.cancellation import (
    CancellationToken,
    EmergencyStop,
    CancelledError,
    StoppedError,
)
from core.agent_controller import (
    AgentController,
    AgentRequest,
    AgentResponse,
    AgentState,
)


def _make_dummy_controller(emergency_stop=None):
    mock_router = MagicMock()
    mock_intent = MagicMock()
    mock_intent.intent = "conversation"
    mock_intent.confidence = 0.95
    mock_intent.method = "rule"
    mock_intent.entities = {}
    mock_router.classify.return_value = mock_intent

    mock_decision = MagicMock()
    mock_dec_res = MagicMock()
    mock_dec_res.engine = "direct"
    mock_dec_res.provider = "openai"
    mock_dec_res.planner_required = False
    mock_decision.decide.return_value = mock_dec_res

    mock_memory = MagicMock()
    mock_context = MagicMock()
    mock_monitor = MagicMock()
    mock_provider = MagicMock()
    mock_planner = MagicMock()
    mock_provider.select_provider.return_value = ("openai", "default")

    controller = AgentController(
        intent_router=mock_router,
        decision_router=mock_decision,
        provider_manager=mock_provider,
        autonomous_planner=mock_planner,
        execution_monitor=mock_monitor,
        memory=mock_memory,
        context_engine=mock_context,
        emergency_stop=emergency_stop,
    )
    return controller


def test_emergency_stop_blocks_new_execution():
    """Emergency stop active -> request denied at controller entry point."""
    estop = EmergencyStop()
    controller = _make_dummy_controller(emergency_stop=estop)

    # Before activation, normal request is accepted (enters thinking/planning)
    req1 = AgentRequest(text="Hello NEMO")
    res1 = controller.handle(req1)
    assert res1.success is True
    assert res1.state == AgentState.COMPLETED

    # Activate emergency stop
    controller.request_emergency_stop(reason="Fire alarm triggered", initiator="safety_system")
    assert estop.is_active() is True
    assert estop.reason == "Fire alarm triggered"
    assert estop.activated_by == "safety_system"

    # Subsequent request is immediately denied
    req2 = AgentRequest(text="Delete everything")
    res2 = controller.handle(req2)
    assert res2.success is False
    assert res2.state == AgentState.FAILED
    assert "emergency stop is active" in res2.response
    assert res2.metadata.get("emergency_stop") is True


def test_emergency_stop_reset_allows_execution():
    """Emergency stop reset -> requests are allowed again."""
    estop = EmergencyStop()
    controller = _make_dummy_controller(emergency_stop=estop)

    controller.request_emergency_stop(reason="Maintenance", initiator="admin")
    assert estop.is_active() is True

    # Denied
    req_blocked = AgentRequest(text="Run diagnostics")
    res_blocked = controller.handle(req_blocked)
    assert res_blocked.success is False

    # Reset
    controller.reset_emergency_stop(initiator="admin")
    assert estop.is_active() is False

    # Allowed
    req_resumed = AgentRequest(text="Run diagnostics")
    res_resumed = controller.handle(req_resumed)
    assert res_resumed.success is True
    assert res_resumed.state == AgentState.COMPLETED


def test_cancellation_token_raises_cancelled():
    """CancellationToken.check() raises CancelledError when cancelled."""
    token = CancellationToken()
    # Not cancelled: check() does not raise
    token.check()

    token.cancel(reason="User clicked cancel")
    assert token.is_cancelled() is True
    assert token.reason == "User clicked cancel"

    with pytest.raises(CancelledError) as exc_info:
        token.check()
    assert "User clicked cancel" in str(exc_info.value)


def test_cancellation_token_is_cancelled_nonraising():
    """CancellationToken.is_cancelled() returns True without raising."""
    token = CancellationToken()
    assert token.is_cancelled() is False

    token.cancel()
    assert token.is_cancelled() is True
    assert token.cancelled_at is not None
    assert token.cancelled_at <= time.time()


def test_repeated_stop_safe():
    """Activating or resetting EmergencyStop repeatedly is idempotent and safe."""
    estop = EmergencyStop()
    assert estop.is_active() is False

    estop.activate(reason="First trigger")
    first_time = estop.activated_at
    assert estop.is_active() is True

    # Repeated activation does not crash and preserves original activation
    estop.activate(reason="Second trigger")
    assert estop.is_active() is True
    assert estop.reason == "First trigger"
    assert estop.activated_at == first_time

    # Repeated reset does not crash
    estop.reset()
    assert estop.is_active() is False
    estop.reset()
    assert estop.is_active() is False


def test_cancellation_not_reported_as_success():
    """A cancelled operation never reports success=True or state=COMPLETED."""
    token = CancellationToken()
    token.cancel(reason="Timeout exceeded")

    controller = _make_dummy_controller()
    req = AgentRequest(text="Long query", cancellation_token=token)
    res = controller.handle(req)

    assert res.success is False
    assert res.state == AgentState.CANCELLED
    assert "cancelled" in res.response.lower()
    assert res.metadata.get("cancelled") is True


def test_stop_does_not_corrupt_state():
    """Emergency stop does not mutate or corrupt existing stores or metrics."""
    mock_plan_store = MagicMock()
    mock_durable_store = MagicMock()

    controller = _make_dummy_controller()
    controller._plan_store = mock_plan_store
    controller._durable_confirmation_store = mock_durable_store

    initial_metrics_requests = controller.metrics.total_requests

    # Activate and check
    controller.request_emergency_stop("Safety trip")
    req = AgentRequest(text="Modify plan")
    res = controller.handle(req)

    # Durable stores should never have been touched
    mock_plan_store.save.assert_not_called()
    mock_plan_store.update.assert_not_called()
    mock_durable_store.register.assert_not_called()
    mock_durable_store.consume.assert_not_called()

    # Response is denied
    assert res.state == AgentState.FAILED
    assert controller.emergency_stop.is_active() is True


def test_emergency_stop_audit():
    """Audit callback is invoked when EmergencyStop is activated."""
    recorded_events = []

    def audit_hook(reason: str, timestamp: float) -> None:
        recorded_events.append({"reason": reason, "timestamp": timestamp})

    estop = EmergencyStop(audit_hook=audit_hook)
    estop.activate(reason="Security anomaly detected", initiator="sensor_42")

    assert len(recorded_events) == 1
    assert recorded_events[0]["reason"] == "Security anomaly detected"
    assert recorded_events[0]["timestamp"] > 0


def test_controller_cancellation_token_returns_cancelled_state():
    """When a cancellation token is cancelled before or during skill handling, response is CANCELLED."""
    token = CancellationToken()
    token.cancel(reason="User interrupted")

    controller = _make_dummy_controller()
    req = AgentRequest(text="Execute action", cancellation_token=token)

    res = controller.handle(req)
    assert res.state == AgentState.CANCELLED
    assert res.success is False
    assert "User interrupted" in res.response
