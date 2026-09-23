"""
NEMO Phase 21E-D — Slice 1 Tests
=================================
Proactive Suggestion Eligibility Pipeline

Tests: D1-01 through D1-18

Coverage:
- SUGGESTION_READY enters bounded queue (D1-01)
- Presence callback non-blocking (D1-02)
- Expired suggestion rejected (D1-03)
- WAITING_CONFIRMATION blocks eligibility (D1-04)
- WAITING_CLARIFICATION blocks eligibility (D1-05)
- InterruptionPolicy.NEVER blocks eligibility (D1-06)
- Eligible suggestion passes policy gate (D1-07)
- SILENT delivery mode rejected (D1-08)
- Maximum one candidate per eligibility cycle (D1-09)
- Higher priority candidate selected (D1-10)
- No LLM/ModelRouter/CSE invocation (D1-11)
- No AgentController invocation (D1-12)
- No VoiceAdapter/VoiceEngine/TTS invocation (D1-13)
- Processing does not mutate WAITING_CONFIRMATION state (D1-14)
- Processing does not mutate WAITING_CLARIFICATION state (D1-15)
- Queue remains bounded at maxsize 4 (D1-16)
- Queue-full callback non-blocking (D1-17)
- Existing 21E-C tests pass (D1-18 — run separately by pytest)

Architecture note (CRITICAL — do not remove):
--------------------------------------------
The PresenceEvent callback (_on_suggestion_ready) receives a PresenceEvent
object (event_type == "SUGGESTION_READY").  The Suggestion itself is NOT
embedded in the PresenceEvent — it is retrieved via presence.get_suggestion().
This is the ACTUAL contract as confirmed by reading:
  - core/presence/presence_engine.py  (lines 406–427: _loop publishes PresenceEvent)
  - core/presence/suggestion_engine.py (lines 247–254: _notify fires Suggestion
    to subscribe_suggestion() callbacks — NOT to EventMonitor subscribers)
  - PresenceEngine.subscribe() -> EventMonitor.subscribe() -> PresenceEvent

SuggestionHistory limitation:
SuggestionHistory lives inside SuggestionEngine._history (private, frozen).
PresenceEngine has no public accessor for it.
ConversationManager therefore owns a separate SuggestionHistory instance used
exclusively for compute_interruptibility() and eligible-suggestion recording.
"""
from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional
from unittest.mock import MagicMock, patch, call

import pytest

from core.conversation.manager import (
    ConversationManager,
    _SuggestionEligibilityResult,
    _SUGGESTION_QUEUE_MAXSIZE,
    _PendingConfirmation,
    _PendingClarification,
)
from core.conversation.models import ConversationState
from core.conversation.session import ConversationSessionManager
from core.conversation.context import ConversationContextBuilder, ConversationContext
from core.conversation.turn_result import ConversationTurnResult
from core.presence.models import (
    PresenceEvent,
    PresenceEventType,
    PresenceMode,
    PresenceState,
    PrivacyLevel,
    UserActivityState,
)
from core.presence.suggestion_models import (
    SUGGESTION_NONE,
    DeliveryMode,
    IntentSource,
    Suggestion,
    SuggestionPriority,
    SuggestionType,
)
from core.presence.opportunity_models import (
    Interruptibility,
    OpportunitySource,
)
from core.presence.activity_models import ActivityType
from core.presence.suggestion_history import SuggestionHistory


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_suggestion_ready_event(priority: str = "HIGH") -> PresenceEvent:
    """Return a PresenceEvent with event_type=SUGGESTION_READY."""
    return PresenceEvent(
        event_type=PresenceEventType.SUGGESTION_READY,
        timestamp=time.time(),
        application="TestApp",
        window_title="Test Window",
        mode=PresenceMode.LIVE,
        privacy_level=PrivacyLevel.SAFE,
        metadata={
            "suggestion_type": "OFFER_DEBUGGING_HELP",
            "confidence": 0.85,
            "priority": priority,
            "delivery_mode": "VOICE",
            "task_id": "task-test-001",
        },
    )


def _make_live_suggestion(
    priority: SuggestionPriority = SuggestionPriority.HIGH,
    delivery_mode: DeliveryMode = DeliveryMode.VOICE,
    expired: bool = False,
    interruptibility: Interruptibility = Interruptibility.NORMAL,
    confidence: float = 0.85,
    activity_confidence: float = 0.75,
    activity_type: ActivityType = ActivityType.CODING,
    intent_source: IntentSource = IntentSource.INFERRED,
) -> Suggestion:
    """Return a real Suggestion with configurable fields."""
    now = time.time()
    return Suggestion(
        suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
        confidence=confidence,
        priority=priority,
        reason="Test suggestion",
        supporting_evidence=("evidence1",),
        activity_type=activity_type,
        activity_confidence=activity_confidence,
        task_id="task-test-001",
        delivery_mode=delivery_mode,
        interruptibility=interruptibility,
        intent_source=intent_source,
        created_at=now - 10,
        expires_at=(now - 1) if expired else (now + 300),
        cooldown_key="CODING:OFFER_DEBUGGING_HELP",
        requires_user_confirmation=True,
        source=OpportunitySource.ACTIVITY_SIGNAL,
        opportunity_id="opp-test-001",
    )


def _make_presence_mock(
    suggestion: Optional[Suggestion] = None,
    mode: PresenceMode = PresenceMode.LIVE,
    privacy: PrivacyLevel = PrivacyLevel.SAFE,
    user_activity: UserActivityState = UserActivityState.ACTIVE,
    idle_duration_s: float = 5.0,
) -> MagicMock:
    """Return a mock PresenceEngine that returns the given suggestion and state."""
    presence = MagicMock()
    state = PresenceState(
        mode=mode,
        observation_enabled=(mode != PresenceMode.OFF),
        active_application="TestApp",
        active_window_title="Test Window",
        user_activity=user_activity,
        idle_duration_s=idle_duration_s,
        privacy_level=privacy,
    )
    presence.get_state.return_value = state
    presence.get_suggestion.return_value = suggestion if suggestion is not None else SUGGESTION_NONE
    return presence


def _make_cm_d1(
    presence: Optional[Any] = None,
    suggestion: Optional[Suggestion] = None,
) -> ConversationManager:
    """
    Build a ConversationManager with Slice-1-appropriate mocks.
    PresenceEngine, LLM, AgentController, and CSE are all mocked.
    """
    session_mgr = ConversationSessionManager()

    ctx_builder = MagicMock(spec=ConversationContextBuilder)
    ctx = MagicMock(spec=ConversationContext)
    ctx.prompt = "user: test"
    ctx.presence_summary = {}
    pl = MagicMock()
    pl.name = "SAFE"
    ctx.privacy_level = pl
    ctx_builder.build.return_value = ctx

    intent_router = MagicMock()
    ir = MagicMock()
    ir.intent = "general.chat"
    ir.confidence = 0.9
    ir.method = "test"
    ir.source = "test"
    ir.entities = []
    ir.metadata = {}
    ir.classification_time_ms = 0.0
    ir.reason = "test"
    intent_router.classify.return_value = ir

    agent_ctrl = MagicMock()
    agent_resp = MagicMock()
    agent_resp.success = True
    agent_resp.response = "Done."
    agent_resp.needs_confirmation = False
    agent_resp.needs_clarification = False
    agent_ctrl.handle.return_value = agent_resp

    llm = MagicMock()
    llm.ask.return_value = "OK"
    llm.ask_for_capability.return_value = "OK"

    cognitive = MagicMock()
    cog_decision = MagicMock()
    cog_decision.strategy_type = "DIRECT"
    cog_decision.execution_mode = "SYNC"
    cognitive.analyze.return_value = cog_decision

    if presence is None:
        presence = _make_presence_mock(suggestion=suggestion)

    cm = ConversationManager(
        session_manager=session_mgr,
        context_builder=ctx_builder,
        intent_router=intent_router,
        agent_controller=agent_ctrl,
        llm=llm,
        cognitive_engine=cognitive,
        presence_engine=presence,
        context_engine=None,
        verbose=False,
    )
    cm.start()
    return cm


# ─────────────────────────────────────────────────────────────────────────────
# D1-01: SUGGESTION_READY enters existing bounded queue
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_01_SuggestionQueueEntry:
    """D1-01: SUGGESTION_READY enters existing bounded queue."""

    def test_d1_01_event_enters_queue(self):
        """A SUGGESTION_READY PresenceEvent is placed in _suggestion_queue."""
        cm = _make_cm_d1()
        event = _make_suggestion_ready_event()
        assert cm._suggestion_queue.empty()
        cm._on_suggestion_ready(event)
        assert not cm._suggestion_queue.empty()
        retrieved = cm._suggestion_queue.get_nowait()
        assert retrieved is event
        cm.shutdown(timeout_s=2)

    def test_d1_01_queue_maxsize_is_four(self):
        """Queue maxsize == _SUGGESTION_QUEUE_MAXSIZE == 4."""
        cm = _make_cm_d1()
        assert cm._suggestion_queue.maxsize == _SUGGESTION_QUEUE_MAXSIZE
        assert cm._suggestion_queue.maxsize == 4
        cm.shutdown(timeout_s=2)

    def test_d1_01_correct_event_type(self):
        """The queued object is a PresenceEvent with SUGGESTION_READY."""
        cm = _make_cm_d1()
        event = _make_suggestion_ready_event()
        cm._on_suggestion_ready(event)
        retrieved = cm._suggestion_queue.get_nowait()
        assert isinstance(retrieved, PresenceEvent)
        assert retrieved.event_type == PresenceEventType.SUGGESTION_READY
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-02: Presence callback remains non-blocking
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_02_CallbackNonBlocking:
    """D1-02: _on_suggestion_ready must return without blocking."""

    def test_d1_02_callback_returns_quickly(self):
        """Callback completes in well under 50ms."""
        cm = _make_cm_d1()
        event = _make_suggestion_ready_event()
        t0 = time.perf_counter()
        cm._on_suggestion_ready(event)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 50, f"Callback took {elapsed_ms:.1f}ms — must be non-blocking"
        cm.shutdown(timeout_s=2)

    def test_d1_02_callback_uses_put_nowait_not_put(self):
        """Callback uses put_nowait (never blocks on full queue)."""
        import inspect
        from core.conversation.manager import ConversationManager
        source = inspect.getsource(ConversationManager._on_suggestion_ready)
        assert "put_nowait" in source
        assert "queue.put(" not in source.replace("put_nowait", "")

    def test_d1_02_full_queue_does_not_block(self):
        """When queue is full, callback returns immediately (drops event)."""
        cm = _make_cm_d1()
        # Fill the queue
        for _ in range(_SUGGESTION_QUEUE_MAXSIZE):
            cm._suggestion_queue.put_nowait(_make_suggestion_ready_event())
        assert cm._suggestion_queue.full()
        # This should NOT block or raise
        extra_event = _make_suggestion_ready_event()
        t0 = time.perf_counter()
        cm._on_suggestion_ready(extra_event)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 50
        # Queue still full — extra event was dropped
        assert cm._suggestion_queue.full()
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-03: Expired suggestion is rejected
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_03_ExpiredRejected:
    """D1-03: Expired suggestion must be rejected from eligibility."""

    def test_d1_03_expired_suggestion_rejected(self):
        expired_sug = _make_live_suggestion(expired=True)
        presence = _make_presence_mock(suggestion=expired_sug)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        assert "expired" in result.rejection_reason.lower()
        cm.shutdown(timeout_s=2)

    def test_d1_03_non_expired_not_rejected_on_expiry(self):
        """A non-expired suggestion is NOT rejected at the expiry gate."""
        live_sug = _make_live_suggestion(expired=False)
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)
        # May be rejected for other reasons (e.g., NEVER), but NOT "expired"
        assert "expired" not in result.rejection_reason.lower()
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-04: WAITING_CONFIRMATION prevents suggestion eligibility
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_04_WaitingConfirmationBlocks:
    """D1-04: WAITING_CONFIRMATION state blocks suggestion eligibility."""

    def test_d1_04_confirmation_blocks_eligibility(self):
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        # Inject pending confirmation
        with cm._pending_lock:
            cm._pending_confirm = _PendingConfirmation(
                session_id="test-session",
                request_text="delete all files",
                source="text",
                voice=False,
            )

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        assert "WAITING_CONFIRMATION" in result.rejection_reason
        cm.shutdown(timeout_s=2)

    def test_d1_04_event_is_requeued_when_not_expired(self):
        """Non-expired suggestion event is re-queued when in WAITING_CONFIRMATION."""
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        with cm._pending_lock:
            cm._pending_confirm = _PendingConfirmation(
                session_id="test-session",
                request_text="delete all files",
                source="text",
                voice=False,
            )

        event = _make_suggestion_ready_event()
        # Queue was empty before
        assert cm._suggestion_queue.empty()
        cm._evaluate_suggestion_eligibility(event)
        # Event should have been re-queued
        assert not cm._suggestion_queue.empty()
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-05: WAITING_CLARIFICATION prevents suggestion eligibility
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_05_WaitingClarificationBlocks:
    """D1-05: WAITING_CLARIFICATION state blocks suggestion eligibility."""

    def test_d1_05_clarification_blocks_eligibility(self):
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        with cm._pending_lock:
            cm._pending_clarify = _PendingClarification(
                session_id="test-session",
                original_text="open it",
                partial_intent="file.open",
                source="text",
                voice=False,
            )

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        assert "WAITING_CLARIFICATION" in result.rejection_reason
        cm.shutdown(timeout_s=2)

    def test_d1_05_event_is_requeued_when_not_expired(self):
        """Non-expired suggestion event is re-queued when in WAITING_CLARIFICATION."""
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        with cm._pending_lock:
            cm._pending_clarify = _PendingClarification(
                session_id="test-session",
                original_text="open it",
                partial_intent="file.open",
                source="text",
                voice=False,
            )

        event = _make_suggestion_ready_event()
        assert cm._suggestion_queue.empty()
        cm._evaluate_suggestion_eligibility(event)
        assert not cm._suggestion_queue.empty()
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-06: InterruptionPolicy.NEVER prevents eligibility
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_06_InterruptionPolicyNever:
    """D1-06: InterruptionPolicy NEVER result prevents eligibility."""

    def test_d1_06_never_mode_off_blocks(self):
        """PresenceMode.OFF causes compute_interruptibility to return NEVER."""
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        # OFF mode → InterruptionPolicy returns NEVER
        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.OFF)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        assert "NEVER" in result.rejection_reason or result.interruptibility == Interruptibility.NEVER
        cm.shutdown(timeout_s=2)

    def test_d1_06_blocked_privacy_blocks(self):
        """BLOCKED privacy level causes InterruptionPolicy to return NEVER."""
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.BLOCKED,
        )
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        cm.shutdown(timeout_s=2)

    def test_d1_06_low_confidence_blocks(self):
        """Suggestion confidence < 0.55 causes InterruptionPolicy to return NEVER."""
        low_conf_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.40,  # below 0.55 threshold
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(suggestion=low_conf_sug, mode=PresenceMode.LIVE)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event(priority="LOW")
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-07: Eligible suggestion passes policy gate
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_07_EligiblePassesPolicyGate:
    """D1-07: A suggestion that passes all gates returns eligible=True."""

    def test_d1_07_eligible_suggestion(self):
        """
        LIVE mode, SAFE privacy, CODING activity (productive), confidence=0.85,
        activity_confidence=0.75, VOICE delivery, INFERRED, not expired.
        InterruptionPolicy returns NORMAL (not NEVER).
        """
        live_sug = _make_live_suggestion(
            priority=SuggestionPriority.HIGH,
            delivery_mode=DeliveryMode.VOICE,
            expired=False,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
            intent_source=IntentSource.INFERRED,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
            user_activity=UserActivityState.ACTIVE,
            idle_duration_s=5.0,
        )
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is True
        assert result.suggestion is live_sug
        assert result.rejection_reason == ""
        assert result.interruptibility in (
            Interruptibility.LOW, Interruptibility.NORMAL, Interruptibility.HIGH
        )
        cm.shutdown(timeout_s=2)

    def test_d1_07_eligible_result_contains_suggestion(self):
        """Eligible result carries the Suggestion object."""
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.TEXT,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)
        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is True
        assert result.suggestion is live_sug
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-08: SILENT suggestion is not user-delivery eligible
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_08_SilentNotEligible:
    """D1-08: SILENT delivery mode must be rejected from user-facing eligibility."""

    def test_d1_08_silent_rejected(self):
        silent_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.SILENT,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=silent_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)
        assert result.eligible is False
        assert "SILENT" in result.rejection_reason
        cm.shutdown(timeout_s=2)

    def test_d1_08_voice_not_silently_rejected(self):
        """VOICE delivery mode is NOT rejected at the SILENT gate."""
        voice_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=voice_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)
        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)
        # SILENT should not appear in reason
        assert "SILENT" not in result.rejection_reason
        cm.shutdown(timeout_s=2)

    def test_d1_08_text_not_silently_rejected(self):
        """TEXT delivery mode is NOT rejected at the SILENT gate."""
        text_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.TEXT,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=text_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)
        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)
        assert "SILENT" not in result.rejection_reason
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-09: Maximum one candidate selected per eligibility cycle
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_09_MaxOneCandidate:
    """D1-09: _drain_suggestion_queue_once evaluates at most one suggestion."""

    def test_d1_09_only_one_evaluated_per_drain(self):
        """With 3 queued events, drain evaluates exactly one and re-queues the rest."""
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        # Queue 3 events (all same priority)
        for _ in range(3):
            cm._suggestion_queue.put_nowait(_make_suggestion_ready_event(priority="HIGH"))

        assert cm._suggestion_queue.qsize() == 3

        # Count how many times get_suggestion() is called during one drain
        call_count = [0]
        original = presence.get_suggestion

        def counting_get_suggestion():
            call_count[0] += 1
            return original()

        presence.get_suggestion = counting_get_suggestion

        cm._drain_suggestion_queue_once()

        # After drain: at most 2 events remain (one was evaluated, rest re-queued)
        remaining = cm._suggestion_queue.qsize()
        assert remaining == 2, f"Expected 2 remaining, got {remaining}"

        cm.shutdown(timeout_s=2)

    def test_d1_09_queue_shrinks_by_one_net(self):
        """
        When all queued events can be re-queued (no overflow), queue shrinks by
        exactly 1 per drain cycle (one evaluated, rest re-queued).
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        events = [_make_suggestion_ready_event(priority="MEDIUM") for _ in range(2)]
        for e in events:
            cm._suggestion_queue.put_nowait(e)

        before = cm._suggestion_queue.qsize()
        cm._drain_suggestion_queue_once()
        after = cm._suggestion_queue.qsize()
        assert after == before - 1
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-10: Higher priority candidate is selected
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_10_HigherPrioritySelected:
    """D1-10: When multiple events are queued, highest priority is selected first."""

    def test_d1_10_high_priority_selected_over_low(self):
        """
        Queue contains [LOW, HIGH, MEDIUM] events.
        After drain, the HIGH event should be selected (evaluated), and the
        LOW/MEDIUM events should remain in the queue.

        Verification: the evaluated event's metadata priority is "HIGH".
        We track which event was selected by checking which event disappears
        after drain (i.e., which was NOT re-queued).
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        low_event    = _make_suggestion_ready_event(priority="LOW")
        high_event   = _make_suggestion_ready_event(priority="HIGH")
        medium_event = _make_suggestion_ready_event(priority="MEDIUM")

        # Tag events with unique IDs so we can track them
        low_event    = PresenceEvent(
            event_type=PresenceEventType.SUGGESTION_READY,
            timestamp=time.time(),
            metadata={"priority": "LOW",    "suggestion_type": "OFFER_DEBUGGING_HELP",
                      "confidence": 0.55, "delivery_mode": "VOICE", "task_id": "low"},
        )
        high_event   = PresenceEvent(
            event_type=PresenceEventType.SUGGESTION_READY,
            timestamp=time.time(),
            metadata={"priority": "HIGH",   "suggestion_type": "OFFER_DEBUGGING_HELP",
                      "confidence": 0.85, "delivery_mode": "VOICE", "task_id": "high"},
        )
        medium_event = PresenceEvent(
            event_type=PresenceEventType.SUGGESTION_READY,
            timestamp=time.time(),
            metadata={"priority": "MEDIUM", "suggestion_type": "OFFER_DEBUGGING_HELP",
                      "confidence": 0.70, "delivery_mode": "VOICE", "task_id": "medium"},
        )

        cm._suggestion_queue.put_nowait(low_event)
        cm._suggestion_queue.put_nowait(high_event)
        cm._suggestion_queue.put_nowait(medium_event)

        cm._drain_suggestion_queue_once()

        # Collect remaining events
        remaining = []
        while not cm._suggestion_queue.empty():
            try:
                remaining.append(cm._suggestion_queue.get_nowait())
            except queue.Empty:
                break

        remaining_priorities = [e.metadata.get("priority") for e in remaining]
        # HIGH was selected (evaluated) — it should NOT remain
        assert "HIGH" not in remaining_priorities, (
            f"HIGH priority event should have been selected (not re-queued), "
            f"but remaining priorities are: {remaining_priorities}"
        )
        # LOW and MEDIUM should remain
        assert "LOW" in remaining_priorities
        assert "MEDIUM" in remaining_priorities

        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-11: No LLM/ModelRouter/CSE invocation
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_11_NoLLMInvocation:
    """D1-11: Suggestion eligibility must not call LLM, ModelRouter, or CSE."""

    def test_d1_11_llm_not_called(self):
        live_sug = _make_live_suggestion(delivery_mode=DeliveryMode.VOICE, confidence=0.85,
                                         activity_confidence=0.75, activity_type=ActivityType.CODING)
        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        cm._evaluate_suggestion_eligibility(event)

        cm._llm.ask.assert_not_called()
        cm._llm.ask_for_capability.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_d1_11_cse_not_called(self):
        live_sug = _make_live_suggestion(delivery_mode=DeliveryMode.VOICE, confidence=0.85,
                                         activity_confidence=0.75, activity_type=ActivityType.CODING)
        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        cm._evaluate_suggestion_eligibility(event)

        cm._cse.analyze.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_d1_11_no_model_router_import_in_eligibility(self):
        """_evaluate_suggestion_eligibility code must not import or call ModelRouter."""
        import inspect
        import ast
        from core.conversation.manager import ConversationManager
        src = inspect.getsource(ConversationManager._evaluate_suggestion_eligibility)
        # Strip docstring — it legitimately mentions forbidden names as "NOT called"
        try:
            tree = ast.parse(src)
            # Remove docstring nodes from function body
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.body:
                    if isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                        node.body.pop(0)
            code_only = ast.unparse(tree)
        except Exception:
            # Fallback: remove triple-quoted strings manually
            import re
            code_only = re.sub(r'""".*?"""', '', src, flags=re.DOTALL)
        assert "ModelRouter" not in code_only, "ModelRouter found in eligibility code body"
        assert "model_router" not in code_only.lower(), "model_router found in eligibility code body"


# ─────────────────────────────────────────────────────────────────────────────
# D1-12: No AgentController invocation
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_12_NoAgentControllerInvocation:
    """D1-12: Suggestion eligibility must not call AgentController."""

    def test_d1_12_agent_controller_not_called(self):
        live_sug = _make_live_suggestion(delivery_mode=DeliveryMode.VOICE, confidence=0.85,
                                         activity_confidence=0.75, activity_type=ActivityType.CODING)
        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        cm._evaluate_suggestion_eligibility(event)

        cm._agent_ctrl.handle.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_d1_12_no_agent_controller_in_source(self):
        """_evaluate_suggestion_eligibility code must not reference agent_ctrl."""
        import inspect
        import ast
        from core.conversation.manager import ConversationManager
        src = inspect.getsource(ConversationManager._evaluate_suggestion_eligibility)
        # Strip docstring — it legitimately mentions forbidden names as "NOT called"
        try:
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.body:
                    if isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                        node.body.pop(0)
            code_only = ast.unparse(tree)
        except Exception:
            import re
            code_only = re.sub(r'""".*?"""', '', src, flags=re.DOTALL)
        assert "agent_ctrl" not in code_only, "agent_ctrl found in eligibility code body"
        assert "AgentController" not in code_only, "AgentController found in eligibility code body"


# ─────────────────────────────────────────────────────────────────────────────
# D1-13: No VoiceAdapter/VoiceEngine/TTS invocation
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_13_NoVoiceInvocation:
    """D1-13: Suggestion eligibility must not invoke VoiceAdapter, VoiceEngine, or TTS."""

    def test_d1_13_no_speak_in_evaluate_source(self):
        """_evaluate_suggestion_eligibility code must not call speak() or TTS methods."""
        import inspect
        import ast
        import textwrap
        from core.conversation.manager import ConversationManager
        src = inspect.getsource(ConversationManager._evaluate_suggestion_eligibility)
        src = textwrap.dedent(src)
        # Strip docstring — it legitimately mentions forbidden names as "NOT called"
        try:
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.body:
                    if isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                        node.body.pop(0)
            code_only = ast.unparse(tree)
        except Exception:
            import re
            code_only = re.sub(r'""".*?"""', '', src, flags=re.DOTALL)
        # Check for forbidden code patterns — these would indicate actual TTS calls
        # (not just comments or documentation strings)
        assert "speak(" not in code_only, "speak() found in eligibility code body"
        assert "VoiceEngine" not in code_only, "VoiceEngine found in eligibility code body"
        assert "VoiceAdapter" not in code_only, "VoiceAdapter found in eligibility code body"
        assert "_tts_queue" not in code_only, "_tts_queue found in eligibility code body"
        assert "tts_queue" not in code_only, "tts_queue found in eligibility code body"

    def test_d1_13_no_speak_in_drain_source(self):
        """_drain_suggestion_queue_once source must not call speak() or TTS."""
        import inspect
        from core.conversation.manager import ConversationManager
        src = inspect.getsource(ConversationManager._drain_suggestion_queue_once)
        assert "speak(" not in src
        assert "VoiceEngine" not in src
        assert "VoiceAdapter" not in src
        assert "tts" not in src.lower()

    def test_d1_13_no_voice_call_at_runtime(self):
        """No voice-related mock is called during eligibility evaluation."""
        live_sug = _make_live_suggestion(delivery_mode=DeliveryMode.VOICE, confidence=0.85,
                                         activity_confidence=0.75, activity_type=ActivityType.CODING)
        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        cm = _make_cm_d1(presence=presence)

        # Attach a mock voice_adapter to detect any calls
        voice_adapter = MagicMock()
        cm._voice_adapter = voice_adapter  # attach if field exists (may not)

        event = _make_suggestion_ready_event()
        cm._evaluate_suggestion_eligibility(event)

        # voice_adapter should not have been used
        voice_adapter.run.assert_not_called()
        voice_adapter.speak.assert_not_called() if hasattr(voice_adapter, 'speak') else None
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-14: Suggestion processing does not mutate WAITING_CONFIRMATION state
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_14_NoConfirmationMutation:
    """D1-14: Eligibility evaluation must not alter WAITING_CONFIRMATION state."""

    def test_d1_14_pending_confirm_preserved(self):
        """After eligibility evaluation, _pending_confirm is unchanged."""
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        original_confirm = _PendingConfirmation(
            session_id="sess-confirm-001",
            request_text="rm -rf /",
            source="voice",
            voice=True,
        )
        with cm._pending_lock:
            cm._pending_confirm = original_confirm

        event = _make_suggestion_ready_event()
        cm._evaluate_suggestion_eligibility(event)

        with cm._pending_lock:
            assert cm._pending_confirm is original_confirm, (
                "_pending_confirm was mutated by eligibility evaluation"
            )
        cm.shutdown(timeout_s=2)

    def test_d1_14_session_state_unchanged_after_drain(self):
        """_drain_suggestion_queue_once does not alter pending confirmation."""
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        original_confirm = _PendingConfirmation(
            session_id="sess-drain-001",
            request_text="format c:",
            source="text",
            voice=False,
        )
        with cm._pending_lock:
            cm._pending_confirm = original_confirm

        cm._suggestion_queue.put_nowait(_make_suggestion_ready_event())
        cm._drain_suggestion_queue_once()

        with cm._pending_lock:
            assert cm._pending_confirm is original_confirm
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-15: Suggestion processing does not mutate WAITING_CLARIFICATION state
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_15_NoClarificationMutation:
    """D1-15: Eligibility evaluation must not alter WAITING_CLARIFICATION state."""

    def test_d1_15_pending_clarify_preserved(self):
        """After eligibility evaluation, _pending_clarify is unchanged."""
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        original_clarify = _PendingClarification(
            session_id="sess-clarify-001",
            original_text="open it",
            partial_intent="file.open",
            source="text",
            voice=False,
        )
        with cm._pending_lock:
            cm._pending_clarify = original_clarify

        event = _make_suggestion_ready_event()
        cm._evaluate_suggestion_eligibility(event)

        with cm._pending_lock:
            assert cm._pending_clarify is original_clarify, (
                "_pending_clarify was mutated by eligibility evaluation"
            )
        cm.shutdown(timeout_s=2)

    def test_d1_15_drain_does_not_clear_clarification(self):
        """_drain_suggestion_queue_once does not clear _pending_clarify."""
        live_sug = _make_live_suggestion()
        presence = _make_presence_mock(suggestion=live_sug)
        cm = _make_cm_d1(presence=presence)

        original_clarify = _PendingClarification(
            session_id="sess-drain-clarify-001",
            original_text="do the thing",
            partial_intent="system.action",
            source="voice",
            voice=True,
        )
        with cm._pending_lock:
            cm._pending_clarify = original_clarify

        cm._suggestion_queue.put_nowait(_make_suggestion_ready_event())
        cm._drain_suggestion_queue_once()

        with cm._pending_lock:
            assert cm._pending_clarify is original_clarify
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-16: Queue remains bounded at maxsize 4
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_16_QueueBounded:
    """D1-16: _suggestion_queue maxsize == 4 and never exceeds it."""

    def test_d1_16_maxsize_is_four(self):
        cm = _make_cm_d1()
        assert cm._suggestion_queue.maxsize == 4
        cm.shutdown(timeout_s=2)

    def test_d1_16_queue_does_not_exceed_maxsize(self):
        """Enqueueing more than 4 events does not grow beyond 4."""
        cm = _make_cm_d1()
        for i in range(8):
            cm._on_suggestion_ready(_make_suggestion_ready_event())
        assert cm._suggestion_queue.qsize() <= 4
        assert cm._suggestion_queue.qsize() == cm._suggestion_queue.maxsize
        cm.shutdown(timeout_s=2)

    def test_d1_16_maxsize_constant_equals_queue_maxsize(self):
        """_SUGGESTION_QUEUE_MAXSIZE constant equals actual queue maxsize."""
        cm = _make_cm_d1()
        assert _SUGGESTION_QUEUE_MAXSIZE == cm._suggestion_queue.maxsize
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-17: Queue-full callback is non-blocking and safely handled
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_17_QueueFullNonBlocking:
    """D1-17: Full queue is handled safely — no exception, no blocking."""

    def test_d1_17_no_exception_on_full(self):
        """Full queue does not raise from _on_suggestion_ready."""
        cm = _make_cm_d1()
        for _ in range(_SUGGESTION_QUEUE_MAXSIZE):
            cm._suggestion_queue.put_nowait(_make_suggestion_ready_event())
        assert cm._suggestion_queue.full()
        # Should not raise
        cm._on_suggestion_ready(_make_suggestion_ready_event())
        cm.shutdown(timeout_s=2)

    def test_d1_17_full_queue_returns_immediately(self):
        """Full queue callback returns in < 50ms."""
        cm = _make_cm_d1()
        for _ in range(_SUGGESTION_QUEUE_MAXSIZE):
            cm._suggestion_queue.put_nowait(_make_suggestion_ready_event())
        t0 = time.perf_counter()
        cm._on_suggestion_ready(_make_suggestion_ready_event())
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 50, f"Full-queue callback took {elapsed_ms:.1f}ms"
        cm.shutdown(timeout_s=2)

    def test_d1_17_queue_size_unchanged_after_overflow(self):
        """Queue size stays at maxsize after overflow attempts."""
        cm = _make_cm_d1()
        for _ in range(_SUGGESTION_QUEUE_MAXSIZE):
            cm._suggestion_queue.put_nowait(_make_suggestion_ready_event())
        # Attempt 5 more overflows
        for _ in range(5):
            cm._on_suggestion_ready(_make_suggestion_ready_event())
        assert cm._suggestion_queue.qsize() == _SUGGESTION_QUEUE_MAXSIZE
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# D1-18: Existing 21E-C tests remain unchanged and passing
# ─────────────────────────────────────────────────────────────────────────────

class TestD1_18_ExistingTestsUnchanged:
    """
    D1-18: Verify that Phase 21E-C architecture is intact.

    The full 21E-C test suite is run separately via:
        pytest tests/test_phase21e_c_conversation.py -q --tb=short

    These tests verify that the Slice-1 changes do not break any
    existing public API of ConversationManager.
    """

    def test_d1_18_cm_public_api_intact(self):
        """
        All public ConversationManager APIs used in 21E-C are still present.
        """
        from core.conversation.manager import ConversationManager
        required_attrs = [
            "start", "shutdown", "process_turn", "submit_turn",
            "subscribe_to_presence", "_on_suggestion_ready",
            "_worker_loop", "_process_turn_impl",
        ]
        for attr in required_attrs:
            assert hasattr(ConversationManager, attr), f"Missing attr: {attr}"

    def test_d1_18_slice1_imports_do_not_break_existing_imports(self):
        """All existing manager imports still work after Slice-1 additions."""
        from core.conversation.manager import (
            ConversationManager,
            _CONVERSATIONAL_INTENTS,
            _AFFIRMATIVES,
            _NEGATIVES,
            _PendingConfirmation,
            _PendingClarification,
            _REQUEST_QUEUE_MAXSIZE,
            _cse_to_capability,
            _SUGGESTION_QUEUE_MAXSIZE,
            _SuggestionEligibilityResult,
        )
        assert _REQUEST_QUEUE_MAXSIZE == 4
        assert _SUGGESTION_QUEUE_MAXSIZE == 4

    def test_d1_18_new_fields_do_not_affect_existing_behavior(self):
        """
        ConversationManager initialises cleanly with the new Slice-1 fields.
        The _suggestion_history is None at init (lazy-loaded).
        """
        from core.conversation.manager import ConversationManager
        cm = _make_cm_d1()
        # New Slice-1 fields exist
        assert hasattr(cm, "_suggestion_history")
        assert hasattr(cm, "_suggestion_queue")
        assert hasattr(cm, "_subscribed_to_presence")
        # _suggestion_history is lazily None at start
        assert cm._suggestion_history is None
        cm.shutdown(timeout_s=2)

    def test_d1_18_process_turn_unaffected(self):
        """process_turn() still works normally after Slice-1 additions."""
        cm = _make_cm_d1()
        result = cm.process_turn(text="hello", source="text", voice=False)
        assert result is not None
        assert hasattr(result, "response_text")
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-01: G6 exception path must fail closed
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew01_G6FailClosed:
    """T-NEW-01: G6 DeliveryMode check failure must reject conservatively."""

    def test_t_new_01_g6_exception_rejects(self):
        """
        When the delivery_mode == DeliveryMode.SILENT comparison raises,
        G6 must return eligible=False.
        It must NOT fall through to G7.
        Invariant: eligible=False on any gate failure.

        Strategy: inject a delivery_mode value whose __eq__ raises RuntimeError.
        G6 code: `if delivery_mode == DeliveryMode.SILENT` — this calls
        delivery_mode.__eq__(DeliveryMode.SILENT), which raises.
        The except block must return eligible=False (post C1 fix).
        """
        import unittest.mock as um

        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )

        # Create a mock delivery_mode whose __eq__ raises
        bad_mode = um.MagicMock()
        bad_mode.__eq__ = um.MagicMock(side_effect=RuntimeError("delivery_mode comparison error"))

        # Wrap suggestion to return bad_mode
        broken_sug = um.MagicMock(wraps=live_sug)
        broken_sug.is_none.return_value = False
        broken_sug.is_expired.return_value = False
        broken_sug.delivery_mode = bad_mode
        broken_sug.cooldown_key = live_sug.cooldown_key
        broken_sug.confidence = live_sug.confidence
        broken_sug.activity_confidence = live_sug.activity_confidence

        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        presence.get_suggestion.return_value = broken_sug
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False, (
            "G6 exception must cause eligible=False (fail-closed), "
            f"not fall through to G7. Got: {result}"
        )
        assert "delivery_mode check error" in result.rejection_reason.lower(), (
            f"Expected 'delivery_mode check error' in rejection_reason, "
            f"got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)

    def test_t_new_01_g6_getattr_none_does_not_silently_allow(self):
        """
        If delivery_mode attribute is missing (getattr returns None),
        the suggestion is NOT silently marked SILENT — it falls through to G7
        and gets evaluated normally. This tests the non-exception path where
        delivery_mode is None (not matching DeliveryMode.SILENT).
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        # Patch getattr to return None for delivery_mode attribute
        import unittest.mock as um
        patched_sug = um.MagicMock(wraps=live_sug)
        # delivery_mode is None — not SILENT — should NOT be rejected at G6
        patched_sug.delivery_mode = None
        patched_sug.is_none.return_value = False
        patched_sug.is_expired.return_value = False

        presence = _make_presence_mock(suggestion=patched_sug, mode=PresenceMode.LIVE)
        cm = _make_cm_d1(presence=presence)
        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)
        # Should NOT be rejected with "SILENT" in the reason
        assert "SILENT" not in result.rejection_reason
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-02: G4 — SUGGESTION_NONE sentinel is rejected
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew02_G4NoneSentinel:
    """T-NEW-02: G4 must reject the SUGGESTION_NONE sentinel."""

    def test_t_new_02_none_sentinel_rejected(self):
        """
        presence.get_suggestion() returns the real SUGGESTION_NONE sentinel.
        G4 must detect suggestion.is_none() == True and return eligible=False.
        """
        presence = _make_presence_mock(suggestion=SUGGESTION_NONE)
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        assert "NONE" in result.rejection_reason.upper() or \
               "none" in result.rejection_reason.lower(), (
            f"Expected rejection_reason to mention NONE sentinel, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-03: G4 — get_suggestion() returns None
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew03_G4ReturnsNone:
    """T-NEW-03: G4 must reject when presence.get_suggestion() returns None."""

    def test_t_new_03_get_suggestion_none_rejected(self):
        """
        presence.get_suggestion() returns None (not SUGGESTION_NONE sentinel).
        G4 must return eligible=False.
        """
        presence = _make_presence_mock(suggestion=None)
        presence.get_suggestion.return_value = None
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        assert "None" in result.rejection_reason or "none" in result.rejection_reason.lower(), (
            f"Expected rejection_reason to mention None, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-04: G4 — get_suggestion() raises
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew04_G4Raises:
    """T-NEW-04: G4 must handle get_suggestion() exceptions and return eligible=False."""

    def test_t_new_04_get_suggestion_raises_rejected(self):
        """
        presence.get_suggestion() raises RuntimeError.
        G4 must catch it, return eligible=False.
        No exception must escape _evaluate_suggestion_eligibility().
        """
        presence = _make_presence_mock()
        presence.get_suggestion.side_effect = RuntimeError("db unavailable")
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        assert "get_suggestion()" in result.rejection_reason or \
               "error" in result.rejection_reason.lower(), (
            f"Expected rejection_reason to mention get_suggestion error, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-05: G3 — no PresenceEngine
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew05_G3NoPresence:
    """T-NEW-05: G3 must reject when cm._presence is None."""

    def test_t_new_05_no_presence_rejected(self):
        """
        cm._presence is set to None after construction.
        G3 must return eligible=False with reason 'no presence engine'.
        """
        cm = _make_cm_d1()
        cm._presence = None

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        assert "no presence engine" in result.rejection_reason.lower(), (
            f"Expected 'no presence engine' in rejection_reason, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-06: G1 — wrong event type rejected
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew06_G1WrongEventType:
    """T-NEW-06: G1 must reject events with event_type != SUGGESTION_READY."""

    def test_t_new_06_mode_changed_event_rejected(self):
        """
        An event with event_type=MODE_CHANGED must be rejected at G1.
        """
        cm = _make_cm_d1()
        wrong_event = PresenceEvent(
            event_type=PresenceEventType.MODE_CHANGED,
            timestamp=time.time(),
            mode=PresenceMode.LIVE,
            privacy_level=PrivacyLevel.SAFE,
            metadata={},
        )
        result = cm._evaluate_suggestion_eligibility(wrong_event)
        assert result.eligible is False
        assert "unexpected event_type" in result.rejection_reason.lower() or \
               str(PresenceEventType.MODE_CHANGED) in result.rejection_reason, (
            f"G1 rejection reason should mention event_type, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)

    def test_t_new_06_arbitrary_object_rejected(self):
        """
        An arbitrary object with no event_type attribute must be rejected at G1.
        """
        cm = _make_cm_d1()

        class _FakeEvent:
            pass

        result = cm._evaluate_suggestion_eligibility(_FakeEvent())
        assert result.eligible is False
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-07: G2 — expired suggestion NOT re-queued during WAITING_CONFIRMATION
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew07_G2ExpiredNotRequeued:
    """T-NEW-07: Expired suggestion must not be re-queued when in WAITING_CONFIRMATION."""

    def test_t_new_07_expired_not_requeued_during_confirmation(self):
        """
        session is WAITING_CONFIRMATION AND the live suggestion is expired.
        G2 must return eligible=False AND must NOT re-queue the event.
        Queue must remain empty.
        """
        expired_sug = _make_live_suggestion(expired=True)
        presence = _make_presence_mock(suggestion=expired_sug)
        cm = _make_cm_d1(presence=presence)

        with cm._pending_lock:
            cm._pending_confirm = _PendingConfirmation(
                session_id="sess-exp-001",
                request_text="delete the archive",
                source="text",
                voice=False,
            )

        assert cm._suggestion_queue.empty()
        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        # The expired suggestion must NOT be re-queued
        assert cm._suggestion_queue.empty(), (
            "Expired suggestion event must NOT be re-queued during WAITING_CONFIRMATION"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-08: Eligible suggestion records into CM-local history
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew08_EligibleRecordsHistory:
    """T-NEW-08: Eligible suggestion (G8) is recorded in CM-local SuggestionHistory."""

    def test_t_new_08_history_size_increases_after_eligible(self):
        """
        After a suggestion passes all gates (eligible=True), the CM-local
        SuggestionHistory size must increase by one.

        This verifies CM-local bookkeeping ONLY.
        It does NOT synchronise with SuggestionEngine._history (private, frozen).
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        # Force eager load of suggestion history
        hist = cm._get_suggestion_history()
        assert hist is not None
        before = hist.size()

        event = _make_suggestion_ready_event(priority="HIGH")
        result = cm._evaluate_suggestion_eligibility(event)

        if result.eligible:
            # Drain to trigger record_eligible (drain calls it after eligibility)
            cm._suggestion_queue.put_nowait(event)
            cm._drain_suggestion_queue_once()
            after = cm._get_suggestion_history().size()
            assert after == before + 1, (
                f"CM-local history size should have increased by 1: before={before}, after={after}"
            )
        else:
            # If not eligible (e.g. interruptibility NEVER), history unchanged
            after = hist.size()
            assert after == before
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-09: Empty queue — drain is a no-op
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew09_EmptyQueueDrainNoOp:
    """T-NEW-09: _drain_suggestion_queue_once() on an empty queue is safe."""

    def test_t_new_09_empty_queue_no_exception(self):
        """
        _drain_suggestion_queue_once() with an empty _suggestion_queue
        must not raise and must return normally.
        """
        cm = _make_cm_d1()
        assert cm._suggestion_queue.empty()

        # Must not raise
        cm._drain_suggestion_queue_once()

        # Queue remains empty
        assert cm._suggestion_queue.empty()
        cm.shutdown(timeout_s=2)

    def test_t_new_09_empty_queue_fast_return(self):
        """Drain on empty queue completes within 50ms (no blocking)."""
        cm = _make_cm_d1()
        t0 = time.perf_counter()
        cm._drain_suggestion_queue_once()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 50, f"Drain on empty queue took {elapsed_ms:.1f}ms"
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-10: History lazy-load returns same instance
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew10_HistoryLazyLoad:
    """T-NEW-10: _get_suggestion_history() must return the same object on repeated calls."""

    def test_t_new_10_same_instance_on_repeated_calls(self):
        """
        Calling _get_suggestion_history() twice must return the identical
        SuggestionHistory object (no duplicate instances created).
        """
        cm = _make_cm_d1()
        hist1 = cm._get_suggestion_history()
        hist2 = cm._get_suggestion_history()
        assert hist1 is hist2, (
            "_get_suggestion_history() must return the same instance on every call"
        )
        cm.shutdown(timeout_s=2)

    def test_t_new_10_history_none_before_first_call(self):
        """
        _suggestion_history is None at construction time (lazy-loaded).
        After _get_suggestion_history() is called, it must be set.
        """
        cm = _make_cm_d1()
        assert cm._suggestion_history is None, (
            "_suggestion_history must be None before first _get_suggestion_history() call"
        )
        hist = cm._get_suggestion_history()
        assert hist is not None
        assert cm._suggestion_history is hist
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-11: Priority — CRITICAL selected over HIGH and LOW
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew11_CriticalPrioritySelected:
    """T-NEW-11: CRITICAL priority event must be selected over HIGH and LOW."""

    def test_t_new_11_critical_selected(self):
        """
        Queue: [HIGH, CRITICAL, LOW].
        After _drain_suggestion_queue_once(), CRITICAL must be selected
        (not re-queued). HIGH and LOW must be re-queued (if capacity permits).
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        high_event = PresenceEvent(
            event_type=PresenceEventType.SUGGESTION_READY,
            timestamp=time.time(),
            metadata={"priority": "HIGH", "suggestion_type": "OFFER_DEBUGGING_HELP",
                      "confidence": 0.85, "delivery_mode": "VOICE", "task_id": "high"},
        )
        critical_event = PresenceEvent(
            event_type=PresenceEventType.SUGGESTION_READY,
            timestamp=time.time(),
            metadata={"priority": "CRITICAL", "suggestion_type": "OFFER_DEBUGGING_HELP",
                      "confidence": 0.92, "delivery_mode": "VOICE", "task_id": "critical"},
        )
        low_event = PresenceEvent(
            event_type=PresenceEventType.SUGGESTION_READY,
            timestamp=time.time(),
            metadata={"priority": "LOW", "suggestion_type": "OFFER_DEBUGGING_HELP",
                      "confidence": 0.60, "delivery_mode": "VOICE", "task_id": "low"},
        )

        cm._suggestion_queue.put_nowait(high_event)
        cm._suggestion_queue.put_nowait(critical_event)
        cm._suggestion_queue.put_nowait(low_event)

        cm._drain_suggestion_queue_once()

        remaining = []
        while not cm._suggestion_queue.empty():
            try:
                remaining.append(cm._suggestion_queue.get_nowait())
            except queue.Empty:
                break

        remaining_priorities = [e.metadata.get("priority") for e in remaining]
        assert "CRITICAL" not in remaining_priorities, (
            f"CRITICAL was not selected — it should not remain. Remaining: {remaining_priorities}"
        )
        # HIGH and LOW must be present (queue has capacity — 3 events, maxsize=4)
        assert "HIGH" in remaining_priorities, f"HIGH should be re-queued. Remaining: {remaining_priorities}"
        assert "LOW" in remaining_priorities, f"LOW should be re-queued. Remaining: {remaining_priorities}"
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-12: G7 — get_state() raises → conservative reject
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew12_GetStateRaises:
    """T-NEW-12: G7 must return eligible=False when presence.get_state() raises."""

    def test_t_new_12_get_state_raises_rejected(self):
        """
        presence.get_state() raises RuntimeError.
        G7 must catch the exception and return eligible=False.
        No exception must escape _evaluate_suggestion_eligibility().
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        presence.get_state.side_effect = RuntimeError("state monitor offline")
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        assert "get_state()" in result.rejection_reason or \
               "error" in result.rejection_reason.lower(), (
            f"Expected rejection_reason to mention get_state error, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-13: Re-queue overflow — no exception, queue never exceeds maxsize
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew13_RequeueOverflow:
    """T-NEW-13: Re-queuing on a full queue must not raise and must not exceed maxsize."""

    def test_t_new_13_requeue_overflow_safe(self):
        """
        Fill the queue to maxsize (4), then call drain.
        Drain selects one event, tries to re-queue 3 others into a full queue.
        Expected: no exception, queue size stays at <= maxsize.
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        # Fill to maxsize (all same priority to avoid starvation concerns)
        for _ in range(_SUGGESTION_QUEUE_MAXSIZE):
            cm._suggestion_queue.put_nowait(_make_suggestion_ready_event(priority="MEDIUM"))

        assert cm._suggestion_queue.full()

        # Must not raise
        cm._drain_suggestion_queue_once()

        # Queue must not exceed maxsize
        assert cm._suggestion_queue.qsize() <= _SUGGESTION_QUEUE_MAXSIZE, (
            f"Queue exceeded maxsize after requeue overflow: {cm._suggestion_queue.qsize()}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-14: Full priority ordering — CRITICAL selected over all others
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew14_FullPriorityOrdering:
    """T-NEW-14: CRITICAL must be selected when all 5 priority levels are queued."""

    def test_t_new_14_critical_beats_all(self):
        """
        Queue: [NONE, LOW, MEDIUM, HIGH, CRITICAL] — but maxsize=4, so only
        4 can be queued. Use the top 4: [LOW, MEDIUM, HIGH, CRITICAL].
        After drain, CRITICAL must be selected (not re-queued).
        """
        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )
        presence = _make_presence_mock(
            suggestion=live_sug,
            mode=PresenceMode.LIVE,
            privacy=PrivacyLevel.SAFE,
        )
        cm = _make_cm_d1(presence=presence)

        for priority in ["LOW", "MEDIUM", "HIGH", "CRITICAL"]:
            evt = PresenceEvent(
                event_type=PresenceEventType.SUGGESTION_READY,
                timestamp=time.time(),
                metadata={"priority": priority, "suggestion_type": "OFFER_DEBUGGING_HELP",
                          "confidence": 0.85, "delivery_mode": "VOICE", "task_id": priority.lower()},
            )
            cm._suggestion_queue.put_nowait(evt)

        assert cm._suggestion_queue.full()

        cm._drain_suggestion_queue_once()

        remaining = []
        while not cm._suggestion_queue.empty():
            try:
                remaining.append(cm._suggestion_queue.get_nowait())
            except queue.Empty:
                break

        remaining_priorities = [e.metadata.get("priority") for e in remaining]
        assert "CRITICAL" not in remaining_priorities, (
            f"CRITICAL should have been selected and consumed, not re-queued. "
            f"Remaining: {remaining_priorities}"
        )
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# T-NEW-15: G5 — is_expired() raises → conservative reject
# ─────────────────────────────────────────────────────────────────────────────

class TestTNew15_IsExpiredRaises:
    """T-NEW-15: G5 must return eligible=False when suggestion.is_expired() raises."""

    def test_t_new_15_is_expired_raises_rejected(self):
        """
        suggestion.is_expired() raises AttributeError.
        G5 must catch it and return eligible=False.
        No exception must escape _evaluate_suggestion_eligibility().
        """
        import unittest.mock as um

        live_sug = _make_live_suggestion(
            delivery_mode=DeliveryMode.VOICE,
            confidence=0.85,
            activity_confidence=0.75,
            activity_type=ActivityType.CODING,
        )

        # Wrap suggestion so is_expired() raises
        broken_sug = um.MagicMock(wraps=live_sug)
        broken_sug.is_none.return_value = False
        broken_sug.is_expired.side_effect = AttributeError("expires_at missing")
        broken_sug.delivery_mode = live_sug.delivery_mode
        broken_sug.cooldown_key = live_sug.cooldown_key
        broken_sug.confidence = live_sug.confidence
        broken_sug.activity_confidence = live_sug.activity_confidence

        presence = _make_presence_mock(suggestion=live_sug, mode=PresenceMode.LIVE)
        presence.get_suggestion.return_value = broken_sug
        cm = _make_cm_d1(presence=presence)

        event = _make_suggestion_ready_event()
        result = cm._evaluate_suggestion_eligibility(event)

        assert result.eligible is False
        assert "expiry check error" in result.rejection_reason.lower() or \
               "error" in result.rejection_reason.lower(), (
            f"Expected rejection_reason to mention expiry error, got: {result.rejection_reason!r}"
        )
        cm.shutdown(timeout_s=2)
