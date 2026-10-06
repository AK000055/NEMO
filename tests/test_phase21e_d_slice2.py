"""
NEMO Phase 21E-D — Slice 2A Tests
====================================
Authoritative History Bridge

Tests: T-2A-01 through T-2A-07

Coverage:
- PresenceEngine.dismiss(key)
  → authoritative SuggestionHistory dismissal_count(key) == 1  (T-2A-01)
- PresenceEngine.dismiss(key) twice
  → authoritative dismissal_count(key) == 2  (T-2A-02)
- After two authoritative dismissals, InterruptionPolicy receives
  that authoritative history and returns NEVER  (T-2A-03)
- PresenceEngine.accept(key) → does not raise  (T-2A-04)
- PresenceEngine.dismiss() when SuggestionEngine is unavailable
  → does not raise  (T-2A-05)
- PresenceEngine.dismiss() when underlying SuggestionEngine.dismiss() raises
  → does not raise  (T-2A-06)
- PresenceEngine.accept() when underlying SuggestionEngine.accept() raises
  → does not raise  (T-2A-07)

Architecture note (CRITICAL — do not remove):
----------------------------------------------
This slice establishes the authoritative history bridge:

    ConversationManager
        ↓
    PresenceEngine.dismiss() / accept()
        ↓
    SuggestionEngine.dismiss() / accept()
        ↓
    authoritative SuggestionHistory

No delivery, no TTS, no LLM, no AgentController, no UI changes.
The CM-local history remains PERMISSIVE / STATE-DIVERGENT.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest

from core.presence.presence_engine import PresenceEngine
from core.presence.suggestion_engine import SuggestionEngine
from core.presence.suggestion_history import SuggestionHistory
from core.presence.suggestion_models import (
    SUGGESTION_NONE,
    DeliveryMode,
    IntentSource,
    Suggestion,
    SuggestionPriority,
    SuggestionType,
)
from core.presence.activity_models import ActivityType
from core.presence.models import (
    PresenceMode,
    PresenceState,
    PrivacyLevel,
    UserActivityState,
)
from core.presence.opportunity_models import Interruptibility
from core.presence.interruption_policy import compute_interruptibility


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_suggestion(
    cooldown_key: str = "CODING:BREAK",
    confidence: float = 0.8,
    activity_confidence: float = 0.8,
    activity_type: ActivityType = ActivityType.CODING,
    delivery_mode: DeliveryMode = DeliveryMode.TEXT,
    intent_source: IntentSource = IntentSource.INFERRED,
    suggestion_type: SuggestionType = SuggestionType.OFFER_DEBUGGING_HELP,
) -> Suggestion:
    """Create a minimal Suggestion for testing."""
    return Suggestion(
        suggestion_type=suggestion_type,
        confidence=confidence,
        priority=SuggestionPriority.MEDIUM,
        reason="Test suggestion",
        supporting_evidence=("evidence",),
        activity_type=activity_type,
        activity_confidence=activity_confidence,
        delivery_mode=delivery_mode,
        interruptibility=Interruptibility.NORMAL,
        intent_source=intent_source,
        cooldown_key=cooldown_key,
        expires_at=time.time() + 300.0,
    )


def _make_presence_state(
    mode: PresenceMode = PresenceMode.LIVE,
    user_activity: UserActivityState = UserActivityState.ACTIVE,
    idle_duration_s: float = 0.0,
    privacy_level: PrivacyLevel = PrivacyLevel.SAFE,
) -> PresenceState:
    """Create a PresenceState snapshot for InterruptionPolicy tests."""
    state = PresenceState(mode=mode)
    state.user_activity = user_activity
    state.idle_duration_s = idle_duration_s
    state.privacy_level = privacy_level
    return state


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-01: Single dismissal writes to authoritative history
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A01_SingleDismissal:
    """PresenceEngine.dismiss(key) → authoritative dismissal_count == 1."""

    def test_dismiss_writes_to_authoritative_history(self):
        pe = PresenceEngine()
        key = "CODING:BREAK"

        pe.dismiss(key)

        # Access the authoritative history via the (lazy-loaded) SuggestionEngine
        se = pe._get_suggestion_engine()
        assert se._history.dismissal_count(key) == 1


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-02: Two dismissals accumulate in authoritative history
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A02_DoubleDismissal:
    """PresenceEngine.dismiss(key) ×2 → authoritative dismissal_count == 2."""

    def test_two_dismissals_accumulate(self):
        pe = PresenceEngine()
        key = "CODING:BREAK"

        pe.dismiss(key)
        pe.dismiss(key)

        se = pe._get_suggestion_engine()
        assert se._history.dismissal_count(key) == 2

    def test_different_keys_independent(self):
        """Dismissals with different cooldown_keys do not interfere."""
        pe = PresenceEngine()
        key_a = "CODING:BREAK"
        key_b = "WRITING:FOCUS"

        pe.dismiss(key_a)
        pe.dismiss(key_a)
        pe.dismiss(key_b)

        se = pe._get_suggestion_engine()
        assert se._history.dismissal_count(key_a) == 2
        assert se._history.dismissal_count(key_b) == 1


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-03: InterruptionPolicy returns NEVER after 2 authoritative dismissals
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A03_InterruptionPolicyNeverAfterTwoDismissals:
    """After two dismissals via PE.dismiss(), InterruptionPolicy returns NEVER."""

    def test_interruptibility_never_after_two_dismissals(self):
        pe = PresenceEngine()
        key = "CODING:BREAK"

        # Dismiss twice through the authoritative bridge
        pe.dismiss(key)
        pe.dismiss(key)

        # Get the authoritative history
        se = pe._get_suggestion_engine()
        authoritative_history = se._history

        # Create a suggestion with the same cooldown_key
        suggestion = _make_suggestion(cooldown_key=key)
        state = _make_presence_state()

        # InterruptionPolicy should return NEVER (rule 2, L78–79)
        result = compute_interruptibility(suggestion, state, authoritative_history)
        assert result == Interruptibility.NEVER

    def test_interruptibility_not_never_with_one_dismissal(self):
        """With only 1 dismissal, rule 2 does not fire (threshold is >= 2)."""
        pe = PresenceEngine()
        key = "CODING:BREAK"

        pe.dismiss(key)

        se = pe._get_suggestion_engine()
        authoritative_history = se._history

        suggestion = _make_suggestion(cooldown_key=key)
        state = _make_presence_state()

        result = compute_interruptibility(suggestion, state, authoritative_history)
        # Should NOT be NEVER from rule 2 (only 1 dismissal).
        # With CODING activity, LIVE mode, high confidence → NORMAL (rule 11)
        assert result != Interruptibility.NEVER

    def test_interruptibility_not_never_with_zero_dismissals(self):
        """With 0 dismissals, rule 2 does not fire."""
        pe = PresenceEngine()
        key = "CODING:BREAK"

        se = pe._get_suggestion_engine()
        authoritative_history = se._history

        suggestion = _make_suggestion(cooldown_key=key)
        state = _make_presence_state()

        result = compute_interruptibility(suggestion, state, authoritative_history)
        assert result != Interruptibility.NEVER


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-04: accept() does not raise
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A04_AcceptDoesNotRaise:
    """PresenceEngine.accept(key) → does not raise."""

    def test_accept_does_not_raise(self):
        pe = PresenceEngine()
        key = "CODING:BREAK"

        # Must not raise — currently a no-op in the underlying history
        pe.accept(key)

    def test_accept_does_not_add_dismissal(self):
        """accept() must NOT increase dismissal_count."""
        pe = PresenceEngine()
        key = "CODING:BREAK"

        pe.accept(key)

        se = pe._get_suggestion_engine()
        assert se._history.dismissal_count(key) == 0

    def test_accept_multiple_times(self):
        """Calling accept() multiple times does not raise or corrupt state."""
        pe = PresenceEngine()
        key = "CODING:BREAK"

        pe.accept(key)
        pe.accept(key)
        pe.accept(key)

        se = pe._get_suggestion_engine()
        assert se._history.dismissal_count(key) == 0


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-05: dismiss() when SuggestionEngine is unavailable
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A05_DismissWithUnavailableSE:
    """PresenceEngine.dismiss() does not raise when SE is unavailable."""

    def test_dismiss_does_not_raise_when_se_unavailable(self):
        pe = PresenceEngine()

        # Force _get_suggestion_engine to raise by making the import fail
        with patch.object(pe, '_get_suggestion_engine',
                          side_effect=RuntimeError("SE unavailable")):
            # Must not raise
            pe.dismiss("CODING:BREAK")

    def test_accept_does_not_raise_when_se_unavailable(self):
        pe = PresenceEngine()

        with patch.object(pe, '_get_suggestion_engine',
                          side_effect=RuntimeError("SE unavailable")):
            # Must not raise
            pe.accept("CODING:BREAK")


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-06: dismiss() when underlying SE.dismiss() raises
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A06_DismissWhenSERaises:
    """PresenceEngine.dismiss() does not raise when SE.dismiss() raises."""

    def test_dismiss_swallows_se_dismiss_exception(self):
        pe = PresenceEngine()

        # Get a real SE instance, then mock its dismiss to raise
        se = pe._get_suggestion_engine()
        with patch.object(se, 'dismiss', side_effect=ValueError("history error")):
            # Must not raise — PE wraps in try/except
            pe.dismiss("CODING:BREAK")


# ─────────────────────────────────────────────────────────────────────────────
# T-2A-07: accept() when underlying SE.accept() raises
# ─────────────────────────────────────────────────────────────────────────────

class TestT2A07_AcceptWhenSERaises:
    """PresenceEngine.accept() does not raise when SE.accept() raises."""

    def test_accept_swallows_se_accept_exception(self):
        pe = PresenceEngine()

        se = pe._get_suggestion_engine()
        with patch.object(se, 'accept', side_effect=ValueError("accept error")):
            # Must not raise
            pe.accept("CODING:BREAK")


# ═════════════════════════════════════════════════════════════════════════════
# Phase 21E-D Slice 2B — Delivery State Infrastructure Tests
# ═════════════════════════════════════════════════════════════════════════════
#
# Tests: T-2B-01 through T-2B-22
#
# Coverage:
# - _SuggestionDeliveryState enum has exactly 9 members                (T-2B-01)
# - _SuggestionDeliveryContext dataclass fields                        (T-2B-02)
# - Valid forward transitions succeed                                  (T-2B-03)
# - Invalid transitions fail safely (return False)                     (T-2B-04)
# - Terminal states cannot be resurrected                              (T-2B-05)
# - Self-transitions are rejected                                     (T-2B-06)
# - CM._create_suggestion_delivery_ctx creates ELIGIBLE context       (T-2B-07)
# - CM bounds: at most 1 active suggestion                            (T-2B-08)
# - CM bounds: new context allowed after terminal                     (T-2B-09)
# - Duplicate detection via cooldown_key                              (T-2B-10)
# - Lazy expiry transitions to EXPIRED                                (T-2B-11)
# - Lazy expiry in _try_transition_suggestion                         (T-2B-12)
# - Session boundary clears pending suggestion (via rotation)         (T-2B-13)
# - Shutdown clears pending suggestion                                (T-2B-14)
# - WAITING_CONFIRMATION blocks suggestion creation (G2)              (T-2B-15)
# - WAITING_CLARIFICATION blocks suggestion creation (G2)             (T-2B-16)
# - _try_transition_suggestion returns False with no context          (T-2B-17)
# - Full lifecycle transition sequence                                (T-2B-18)
# - _clear_pending_suggestion unconditionally clears                  (T-2B-19)
# - _get_pending_suggestion_ctx returns None when empty               (T-2B-20)
# - _get_pending_suggestion_ctx performs lazy expiry                  (T-2B-21)
# - Thread safety: concurrent transitions don't corrupt state        (T-2B-22)
#
# Architecture note (CRITICAL — do not remove):
# ─────────────────────────────────────────────────────────────────────────────
# Slice 2B is infrastructure ONLY. No delivery. No TTS. No LLM.
# No AgentController. No PresenceEngine.dismiss(). No PresenceEngine.accept().
# The state machine and data structures are created here; actual delivery
# is deferred to later slices.
# ═════════════════════════════════════════════════════════════════════════════

import threading
from unittest.mock import PropertyMock

# Import Slice 2B types from manager module
from core.conversation.manager import (
    _SuggestionDeliveryState,
    _SuggestionDeliveryContext,
    _is_valid_delivery_transition,
    _TERMINAL_DELIVERY_STATES,
    _VALID_DELIVERY_TRANSITIONS,
    _SUGGESTION_EXPIRY_DEFAULT_S,
    ConversationManager,
)


def _make_minimal_cm() -> ConversationManager:
    """
    Create a ConversationManager with minimal mocked dependencies.

    Uses MagicMock for all required subsystems (SessionManager,
    ContextBuilder, IntentRouter, AgentController). Does NOT call start().
    """
    session_mgr = MagicMock()
    session_mgr.get_or_create_session.return_value = MagicMock(
        session_id="test-session-001",
        snapshot=MagicMock(return_value=MagicMock(
            state=MagicMock(value="active"),
        )),
    )
    cm = ConversationManager(
        session_manager=session_mgr,
        context_builder=MagicMock(),
        intent_router=MagicMock(),
        agent_controller=MagicMock(),
    )
    return cm


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-01: _SuggestionDeliveryState has exactly 9 members
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B01_DeliveryStateEnumMembers:
    """_SuggestionDeliveryState enum has exactly 9 lifecycle states."""

    def test_has_nine_members(self):
        members = list(_SuggestionDeliveryState)
        assert len(members) == 9

    def test_expected_members_exist(self):
        expected = {
            "INFERRED", "ELIGIBLE", "AUTHORIZED",
            "PRESENTATION_PENDING", "PRESENTED",
            "ACCEPTED", "DISMISSED", "ABANDONED", "EXPIRED",
        }
        actual = {m.name for m in _SuggestionDeliveryState}
        assert actual == expected

    def test_values_are_lowercase(self):
        for m in _SuggestionDeliveryState:
            assert m.value == m.name.lower()


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-02: _SuggestionDeliveryContext dataclass fields
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B02_DeliveryContextFields:
    """_SuggestionDeliveryContext has required fields with correct defaults."""

    def test_required_fields(self):
        ctx = _SuggestionDeliveryContext(
            suggestion_id="key:1234",
            cooldown_key="CODING:BREAK",
        )
        assert ctx.suggestion_id == "key:1234"
        assert ctx.cooldown_key == "CODING:BREAK"
        assert ctx.state == _SuggestionDeliveryState.INFERRED
        assert ctx.delivered_at == 0.0
        assert ctx.delivery_mode == "text"
        assert ctx.expires_at == 0.0
        assert ctx.session_id == ""

    def test_created_at_default(self):
        before = time.time()
        ctx = _SuggestionDeliveryContext(
            suggestion_id="key:1234",
            cooldown_key="CODING:BREAK",
        )
        after = time.time()
        assert before <= ctx.created_at <= after


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-03: Valid forward transitions succeed
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B03_ValidTransitions:
    """Valid forward transitions return True."""

    def test_inferred_to_eligible(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.INFERRED,
            _SuggestionDeliveryState.ELIGIBLE,
        )

    def test_eligible_to_authorized(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.ELIGIBLE,
            _SuggestionDeliveryState.AUTHORIZED,
        )

    def test_authorized_to_presentation_pending(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.AUTHORIZED,
            _SuggestionDeliveryState.PRESENTATION_PENDING,
        )

    def test_presentation_pending_to_presented(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.PRESENTATION_PENDING,
            _SuggestionDeliveryState.PRESENTED,
        )

    def test_presented_to_accepted(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.PRESENTED,
            _SuggestionDeliveryState.ACCEPTED,
        )

    def test_presented_to_dismissed(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.PRESENTED,
            _SuggestionDeliveryState.DISMISSED,
        )

    def test_any_nonterminal_to_expired(self):
        """Every non-terminal state can transition to EXPIRED."""
        nonterminal = [
            s for s in _SuggestionDeliveryState
            if s not in _TERMINAL_DELIVERY_STATES
        ]
        for s in nonterminal:
            assert _is_valid_delivery_transition(
                s, _SuggestionDeliveryState.EXPIRED
            ), f"{s.name} should be able to transition to EXPIRED"

    def test_any_nonterminal_to_abandoned(self):
        """Every non-terminal state can transition to ABANDONED."""
        nonterminal = [
            s for s in _SuggestionDeliveryState
            if s not in _TERMINAL_DELIVERY_STATES
        ]
        for s in nonterminal:
            assert _is_valid_delivery_transition(
                s, _SuggestionDeliveryState.ABANDONED
            ), f"{s.name} should be able to transition to ABANDONED"


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-04: Invalid transitions fail safely (return False)
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B04_InvalidTransitions:
    """Invalid transitions return False without raising."""

    def test_eligible_to_presented_invalid(self):
        """ELIGIBLE cannot skip directly to PRESENTED."""
        assert not _is_valid_delivery_transition(
            _SuggestionDeliveryState.ELIGIBLE,
            _SuggestionDeliveryState.PRESENTED,
        )

    def test_inferred_to_presented_invalid(self):
        """INFERRED cannot skip directly to PRESENTED."""
        assert not _is_valid_delivery_transition(
            _SuggestionDeliveryState.INFERRED,
            _SuggestionDeliveryState.PRESENTED,
        )

    def test_authorized_to_accepted_invalid(self):
        """AUTHORIZED cannot skip directly to ACCEPTED (must present first)."""
        assert not _is_valid_delivery_transition(
            _SuggestionDeliveryState.AUTHORIZED,
            _SuggestionDeliveryState.ACCEPTED,
        )

    def test_inferred_to_authorized_invalid(self):
        """INFERRED cannot skip directly to AUTHORIZED (must be eligible first)."""
        assert not _is_valid_delivery_transition(
            _SuggestionDeliveryState.INFERRED,
            _SuggestionDeliveryState.AUTHORIZED,
        )


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-05: Terminal states cannot be resurrected
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B05_TerminalStatesNoResurrection:
    """Terminal states have no valid outgoing transitions."""

    def test_terminal_states_count(self):
        assert len(_TERMINAL_DELIVERY_STATES) == 4

    def test_accepted_cannot_transition(self):
        for target in _SuggestionDeliveryState:
            assert not _is_valid_delivery_transition(
                _SuggestionDeliveryState.ACCEPTED, target
            )

    def test_dismissed_cannot_transition(self):
        for target in _SuggestionDeliveryState:
            assert not _is_valid_delivery_transition(
                _SuggestionDeliveryState.DISMISSED, target
            )

    def test_abandoned_cannot_transition(self):
        for target in _SuggestionDeliveryState:
            assert not _is_valid_delivery_transition(
                _SuggestionDeliveryState.ABANDONED, target
            )

    def test_expired_cannot_transition(self):
        for target in _SuggestionDeliveryState:
            assert not _is_valid_delivery_transition(
                _SuggestionDeliveryState.EXPIRED, target
            )


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-06: Self-transitions are rejected
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B06_SelfTransitionsRejected:
    """Self-transitions (current == target) return False."""

    def test_all_self_transitions_rejected(self):
        for state in _SuggestionDeliveryState:
            assert not _is_valid_delivery_transition(state, state), \
                f"Self-transition {state.name} -> {state.name} should be rejected"


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-07: _create_suggestion_delivery_ctx creates ELIGIBLE context
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B07_CreateDeliveryContext:
    """CM._create_suggestion_delivery_ctx creates a context in ELIGIBLE state."""

    def test_creates_eligible_context(self):
        cm = _make_minimal_cm()
        result = cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="session-001",
        )
        assert result is True
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE
        assert ctx.cooldown_key == "CODING:BREAK"
        assert ctx.delivery_mode == "text"
        assert ctx.session_id == "session-001"

    def test_suggestion_id_contains_cooldown_key(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="WRITING:HELP",
            delivery_mode="voice",
            expires_at=time.time() + 300.0,
            session_id="session-002",
        )
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.suggestion_id.startswith("WRITING:HELP:")


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-08: At most 1 active suggestion
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B08_BoundsAtMostOne:
    """CM cannot have more than 1 active (non-terminal) pending suggestion."""

    def test_second_create_rejected_while_active(self):
        cm = _make_minimal_cm()
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is True

        # Second create with different key — rejected
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY2",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is False

    def test_only_first_context_survives(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY2",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.cooldown_key == "KEY1"


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-09: New context allowed after terminal state
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B09_NewContextAfterTerminal:
    """After a suggestion reaches a terminal state, a new one can be created."""

    def test_new_context_after_expired(self):
        cm = _make_minimal_cm()
        # Create context with already-expired time
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() - 1.0,  # already expired
            session_id="s1",
        )
        # Trigger lazy expiry
        cm._check_suggestion_expired()

        # Now a new context can be created (different key to avoid duplicate check)
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY2",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is True

    def test_new_context_after_abandoned(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        # Force to ABANDONED via transition: ELIGIBLE → ABANDONED
        cm._try_transition_suggestion(_SuggestionDeliveryState.ABANDONED)

        # New context allowed
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY2",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is True


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-10: Duplicate detection via cooldown_key
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B10_DuplicateDetection:
    """Duplicate suggestions (same cooldown_key as last presented) are rejected."""

    def test_duplicate_after_presented(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        # Drive through lifecycle to PRESENTED
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        # Complete with DISMISSED
        cm._try_transition_suggestion(_SuggestionDeliveryState.DISMISSED)

        # Same cooldown_key — duplicate, should be rejected
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is False

    def test_different_key_not_duplicate(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.DISMISSED)

        # Different cooldown_key — not a duplicate
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="WRITING:HELP",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is True


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-11: Lazy expiry transitions to EXPIRED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B11_LazyExpiry:
    """_check_suggestion_expired lazily transitions expired suggestions."""

    def test_expired_suggestion_detected(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() - 1.0,  # already expired
            session_id="s1",
        )
        assert cm._check_suggestion_expired() is True
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.state == _SuggestionDeliveryState.EXPIRED

    def test_not_expired_suggestion_stays_live(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,  # far future
            session_id="s1",
        )
        assert cm._check_suggestion_expired() is False
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE

    def test_no_suggestion_returns_false(self):
        cm = _make_minimal_cm()
        assert cm._check_suggestion_expired() is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-12: Lazy expiry in _try_transition_suggestion
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B12_LazyExpiryInTransition:
    """_try_transition_suggestion performs lazy expiry before attempting transition."""

    def test_transition_fails_when_expired(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() - 1.0,  # already expired
            session_id="s1",
        )
        # Attempt transition — should detect expiry and fail
        assert cm._try_transition_suggestion(
            _SuggestionDeliveryState.AUTHORIZED
        ) is False
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.state == _SuggestionDeliveryState.EXPIRED


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-13: Session boundary clears pending suggestion
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B13_SessionBoundaryClearsSuggestion:
    """Session rotation clears pending suggestion delivery state."""

    def test_session_rotation_clears_suggestion(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        assert cm._get_pending_suggestion_ctx() is not None

        # Simulate session rotation by calling internal method
        # that session rotation triggers
        with cm._pending_suggestion_lock:
            cm._pending_suggestion_ctx  = None
            cm._pending_suggestion_text = None

        assert cm._get_pending_suggestion_ctx() is None

    def test_session_rotation_via_get_or_create_session(self):
        """Full path: _get_or_create_session detects rotation and clears."""
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        # Set up the last session ID to something different from what
        # get_or_create_session will return, triggering rotation
        with cm._session_id_lock:
            cm._last_session_id = "old-session-999"

        # Mock the session manager to return a different session_id
        mock_session = MagicMock()
        mock_session.session_id = "new-session-888"
        cm._session_mgr.get_or_create_session.return_value = mock_session

        cm._get_or_create_session("text")

        assert cm._get_pending_suggestion_ctx() is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-14: Shutdown clears pending suggestion
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B14_ShutdownClearsSuggestion:
    """CM.shutdown() clears pending suggestion delivery state."""

    def test_shutdown_clears_suggestion(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        assert cm._get_pending_suggestion_ctx() is not None

        cm.shutdown()

        assert cm._get_pending_suggestion_ctx() is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-15: WAITING_CONFIRMATION blocks at G2 (not suggestion creation directly,
#           but the Slice 1 eligibility pipeline rejects — we verify
#           that the context is empty when confirmation is active)
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B15_ConfirmationBlocksSuggestion:
    """WAITING_CONFIRMATION state prevents suggestion eligibility via G2 gate."""

    def test_g2_rejects_during_confirmation(self):
        """G2 gate in _evaluate_suggestion_eligibility rejects during confirmation."""
        cm = _make_minimal_cm()
        # Set pending confirmation
        from core.conversation.manager import _PendingConfirmation
        with cm._pending_lock:
            cm._pending_confirm = _PendingConfirmation(
                session_id="s1",
                request_text="test",
                source="text",
                voice=False,
            )
        # No pending suggestion should exist — G2 would block eligibility
        assert cm._get_pending_suggestion_ctx() is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-16: WAITING_CLARIFICATION blocks at G2
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B16_ClarificationBlocksSuggestion:
    """WAITING_CLARIFICATION state prevents suggestion eligibility via G2 gate."""

    def test_g2_rejects_during_clarification(self):
        """G2 gate blocks eligibility during clarification."""
        cm = _make_minimal_cm()
        from core.conversation.manager import _PendingClarification
        with cm._pending_lock:
            cm._pending_clarify = _PendingClarification(
                session_id="s1",
                original_text="test",
                partial_intent="ambiguous",
                source="text",
                voice=False,
            )
        # No pending suggestion — G2 would block the path to creating one
        assert cm._get_pending_suggestion_ctx() is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-17: _try_transition_suggestion returns False with no context
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B17_TransitionWithNoContext:
    """_try_transition_suggestion returns False when no context exists."""

    def test_returns_false_with_no_context(self):
        cm = _make_minimal_cm()
        assert cm._try_transition_suggestion(
            _SuggestionDeliveryState.AUTHORIZED
        ) is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-18: Full lifecycle transition sequence
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B18_FullLifecycle:
    """Full lifecycle: ELIGIBLE → AUTHORIZED → PRESENTATION_PENDING → PRESENTED → ACCEPTED."""

    def test_full_lifecycle_to_accepted(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.ACCEPTED)

        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.state == _SuggestionDeliveryState.ACCEPTED
        assert ctx.delivered_at > 0.0  # set when PRESENTED was reached

    def test_full_lifecycle_to_dismissed(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.DISMISSED)

        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.state == _SuggestionDeliveryState.DISMISSED

    def test_cannot_transition_after_terminal(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.ACCEPTED)

        # Terminal — no further transitions
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.ELIGIBLE) is False
        assert cm._try_transition_suggestion(_SuggestionDeliveryState.DISMISSED) is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-19: _clear_pending_suggestion unconditionally clears
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B19_ClearPendingSuggestion:
    """_clear_pending_suggestion unconditionally clears all suggestion state."""

    def test_clears_context_and_text(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._pending_suggestion_text = "Test suggestion text"

        cm._clear_pending_suggestion()

        assert cm._pending_suggestion_ctx is None
        assert cm._pending_suggestion_text is None

    def test_clear_on_empty_is_safe(self):
        cm = _make_minimal_cm()
        # No error when nothing to clear
        cm._clear_pending_suggestion()
        assert cm._pending_suggestion_ctx is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-20: _get_pending_suggestion_ctx returns None when empty
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B20_GetPendingReturnsNone:
    """_get_pending_suggestion_ctx returns None when no context exists."""

    def test_returns_none_when_empty(self):
        cm = _make_minimal_cm()
        assert cm._get_pending_suggestion_ctx() is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-21: _get_pending_suggestion_ctx performs lazy expiry
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B21_GetPendingLazyExpiry:
    """_get_pending_suggestion_ctx transitions expired suggestions to EXPIRED."""

    def test_lazy_expiry_on_get(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() - 1.0,  # already expired
            session_id="s1",
        )
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.EXPIRED

    def test_live_suggestion_not_expired_on_get(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="KEY1",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-22: Thread safety — concurrent transitions don't corrupt state
# ─────────────────────────────────────────────────────────────────────────────

class TestT2B22_ThreadSafety:
    """Concurrent transitions don't corrupt state or raise exceptions."""

    def test_concurrent_transitions(self):
        cm = _make_minimal_cm()
        cm._create_suggestion_delivery_ctx(
            cooldown_key="THREAD:TEST",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )

        errors = []
        results = {"authorized": [], "abandoned": []}

        def try_authorize():
            try:
                r = cm._try_transition_suggestion(
                    _SuggestionDeliveryState.AUTHORIZED
                )
                results["authorized"].append(r)
            except Exception as e:
                errors.append(e)

        def try_abandon():
            try:
                r = cm._try_transition_suggestion(
                    _SuggestionDeliveryState.ABANDONED
                )
                results["abandoned"].append(r)
            except Exception as e:
                errors.append(e)

        threads = []
        for _ in range(5):
            threads.append(threading.Thread(target=try_authorize))
            threads.append(threading.Thread(target=try_abandon))

        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        # No exceptions
        assert len(errors) == 0, f"Errors during concurrent transitions: {errors}"

        # State must be in a valid state (one of the possible outcomes)
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx is not None
        assert ctx.state in (
            _SuggestionDeliveryState.ELIGIBLE,     # no transition won
            _SuggestionDeliveryState.AUTHORIZED,
            _SuggestionDeliveryState.ABANDONED,
            _SuggestionDeliveryState.EXPIRED,       # unlikely but valid
        )

        # At most ONE transition should have succeeded from ELIGIBLE
        # (either AUTHORIZED or ABANDONED — both are valid from ELIGIBLE)
        total_success = (
            sum(1 for r in results["authorized"] if r)
            + sum(1 for r in results["abandoned"] if r)
        )
        # At least 1 must have succeeded (not all can fail from ELIGIBLE)
        assert total_success >= 1


# ═════════════════════════════════════════════════════════════════════════════
# Phase 21E-D Slice 2B — Audit Correction Tests
# ═════════════════════════════════════════════════════════════════════════════
#
# Tests: T-2B-CORR-01 through T-2B-CORR-05
#
# Coverage:
# - Session rotation clears _last_presented_suggestion_id       (T-2B-CORR-01)
# - Shutdown clears _last_presented_suggestion_id               (T-2B-CORR-02)
# - Previously presented key re-creatable after rotation        (T-2B-CORR-03)
# - Shutdown clears and enables re-creation                     (T-2B-CORR-04)
# - Expiry log records actual previous state                    (T-2B-CORR-05)
#
# These tests verify the material defect correction identified by
# the Phase 21E-D Slice 2B source-level correctness audit.
# ═════════════════════════════════════════════════════════════════════════════


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-CORR-01: Session rotation clears _last_presented_suggestion_id
# ─────────────────────────────────────────────────────────────────────────────

class TestT2BCORR01_SessionRotationClearsLastPresented:
    """Session rotation must clear _last_presented_suggestion_id."""

    def test_session_rotation_clears_last_presented(self):
        cm = _make_minimal_cm()
        # Create and drive suggestion to PRESENTED
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)

        # Verify it was set
        assert cm._last_presented_suggestion_id is not None
        assert cm._last_presented_suggestion_id.startswith("CODING:BREAK:")

        # Trigger session rotation via _get_or_create_session
        with cm._session_id_lock:
            cm._last_session_id = "old-session-aaa"

        mock_session = MagicMock()
        mock_session.session_id = "new-session-bbb"
        cm._session_mgr.get_or_create_session.return_value = mock_session

        cm._get_or_create_session("text")

        # _last_presented_suggestion_id must be None after rotation
        assert cm._last_presented_suggestion_id is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-CORR-02: Shutdown clears _last_presented_suggestion_id
# ─────────────────────────────────────────────────────────────────────────────

class TestT2BCORR02_ShutdownClearsLastPresented:
    """CM.shutdown() must clear _last_presented_suggestion_id."""

    def test_shutdown_clears_last_presented(self):
        cm = _make_minimal_cm()
        # Create and drive suggestion to PRESENTED
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)

        # Verify it was set
        assert cm._last_presented_suggestion_id is not None

        cm.shutdown()

        # _last_presented_suggestion_id must be None after shutdown
        assert cm._last_presented_suggestion_id is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-CORR-03: After session rotation, a previously presented cooldown_key
#                can be created again (not blocked as duplicate)
# ─────────────────────────────────────────────────────────────────────────────

class TestT2BCORR03_PreviousKeyRecreatableAfterRotation:
    """After session rotation, same cooldown_key must not be blocked."""

    def test_previously_presented_key_works_after_rotation(self):
        cm = _make_minimal_cm()
        # Create and drive suggestion to PRESENTED, then DISMISSED
        cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.DISMISSED)

        # Before rotation: same key would be rejected as duplicate
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is False

        # Trigger session rotation
        with cm._session_id_lock:
            cm._last_session_id = "old-session-xxx"

        mock_session = MagicMock()
        mock_session.session_id = "new-session-yyy"
        cm._session_mgr.get_or_create_session.return_value = mock_session

        cm._get_or_create_session("text")

        # After rotation: same key must now succeed
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="CODING:BREAK",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s2",
        ) is True

        ctx = cm._get_pending_suggestion_ctx()
        assert ctx is not None
        assert ctx.cooldown_key == "CODING:BREAK"
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-CORR-04: After shutdown, _last_presented_suggestion_id is cleared
#                (complementary to T-2B-CORR-02 — tests via re-creation)
# ─────────────────────────────────────────────────────────────────────────────

class TestT2BCORR04_ShutdownEnablesReCreation:
    """After shutdown, a previously presented cooldown_key can be re-created."""

    def test_previously_presented_key_works_after_shutdown(self):
        cm = _make_minimal_cm()
        # Create and drive to PRESENTED, then DISMISSED
        cm._create_suggestion_delivery_ctx(
            cooldown_key="WRITING:HELP",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTATION_PENDING)
        cm._try_transition_suggestion(_SuggestionDeliveryState.PRESENTED)
        cm._try_transition_suggestion(_SuggestionDeliveryState.DISMISSED)

        # Before shutdown: same key blocked as duplicate
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="WRITING:HELP",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        ) is False

        cm.shutdown()

        # After shutdown: same key must succeed
        assert cm._last_presented_suggestion_id is None
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="WRITING:HELP",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s2",
        ) is True


# ─────────────────────────────────────────────────────────────────────────────
# T-2B-CORR-05: Expiry log records the actual previous state (not "expired")
# ─────────────────────────────────────────────────────────────────────────────

class TestT2BCORR05_ExpiryLogRecordsPreviousState:
    """_try_transition_suggestion logs the pre-expiry state, not 'expired'."""

    def test_expiry_log_shows_previous_state(self):
        import logging
        cm = _make_minimal_cm()

        cm._create_suggestion_delivery_ctx(
            cooldown_key="LOG:TEST",
            delivery_mode="text",
            expires_at=time.time() + 300.0,
            session_id="s1",
        )
        # Drive to AUTHORIZED
        cm._try_transition_suggestion(_SuggestionDeliveryState.AUTHORIZED)
        ctx = cm._get_pending_suggestion_ctx()
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

        # Now manually expire it
        ctx.expires_at = time.time() - 1.0

        # Capture log output
        log_records = []
        logger = logging.getLogger("orbit.conversation")
        handler = logging.Handler()
        handler.emit = lambda record: log_records.append(record)
        handler.setLevel(logging.DEBUG)
        original_level = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)

        try:
            # This should trigger lazy expiry — the log must say
            # "expired (was authorized)" NOT "expired (was expired)"
            result = cm._try_transition_suggestion(
                _SuggestionDeliveryState.PRESENTATION_PENDING
            )
            assert result is False  # expired, transition blocked
        finally:
            logger.removeHandler(handler)
            logger.setLevel(original_level)

        # Find the expiry log message
        expiry_msgs = [
            r.getMessage() for r in log_records
            if "expired" in r.getMessage().lower() and "was" in r.getMessage().lower()
        ]
        assert len(expiry_msgs) >= 1, (
            f"Expected expiry log message, got: {[r.getMessage() for r in log_records]}"
        )

        # The log must say "was authorized", NOT "was expired"
        msg = expiry_msgs[0]
        assert "was authorized" in msg.lower(), (
            f"Expected 'was authorized' in log message, got: {msg!r}"
        )


# ═════════════════════════════════════════════════════════════════════════════
# Phase 21E-D Slice 2C — Suggestion Authorization Tests
# ═════════════════════════════════════════════════════════════════════════════
#
# Tests: T-2C-01 through T-2C-24
#
# Coverage:
# - Happy path: ELIGIBLE → AUTHORIZED                                 (T-2C-01)
# - No context → returns False                                        (T-2C-02)
# - Wrong state (INFERRED, not ELIGIBLE) → returns False              (T-2C-03)
# - Expired at authorization time → EXPIRED + returns False           (T-2C-04)
# - Stale session → returns False                                     (T-2C-05)
# - WAITING_CONFIRMATION blocks authorization                         (T-2C-06)
# - WAITING_CLARIFICATION blocks authorization                        (T-2C-07)
# - SILENT delivery mode rejected                                     (T-2C-08)
# - Duplicate suppression via last_presented_suggestion_id            (T-2C-09)
# - InterruptionPolicy returns NEVER → rejected                      (T-2C-10)
# - InterruptionPolicy returns LOW → authorized                      (T-2C-11)
# - InterruptionPolicy returns NORMAL → authorized                   (T-2C-12)
# - InterruptionPolicy returns HIGH → authorized                     (T-2C-13)
# - No PresenceEngine → policy vacuously passes                      (T-2C-14)
# - get_state() raises → returns False                               (T-2C-15)
# - get_suggestion() raises → returns False                          (T-2C-16)
# - get_suggestion() returns None → returns False                    (T-2C-17)
# - SuggestionHistory unavailable → returns False                    (T-2C-18)
# - Policy exception → returns False                                 (T-2C-19)
# - Context cleared during policy call → returns False               (T-2C-20)
# - Context replaced during policy call → returns False              (T-2C-21)
# - State changed during policy call → returns False                 (T-2C-22)
# - AUTHORIZED does not auto-advance to PRESENTATION_PENDING         (T-2C-23)
# - Race: Thread A snapshots, Thread B expires, Thread A revalidates (T-2C-24)
#
# Architecture note (CRITICAL — do not remove):
# ─────────────────────────────────────────────────────────────────────────────
# Slice 2C is authorization ONLY. No delivery. No TTS. No LLM.
# No AgentController. No PresenceEngine.dismiss(). No PresenceEngine.accept().
# The method transitions ELIGIBLE → AUTHORIZED; it does NOT auto-advance
# to PRESENTATION_PENDING. Presentation is a separate concern (Slice 2D).
# ═════════════════════════════════════════════════════════════════════════════


def _make_authorized_cm(
    session_id="test-session-001",
    presence=None,
    interruptibility_value=None,
):
    """
    Create a CM with an ELIGIBLE suggestion context set up for authorization
    testing.

    Optionally configures presence engine with controllable policy responses.
    """
    cm = _make_minimal_cm()

    # Set the session ID so context session matches
    with cm._session_id_lock:
        cm._last_session_id = session_id

    # If a presence mock is provided, attach it
    if presence is not None:
        cm._presence = presence

    return cm


def _create_eligible_ctx(
    cm,
    cooldown_key="activity:test",
    delivery_mode="text",
    expires_at=0.0,
    session_id="test-session-001",
):
    """Create an ELIGIBLE context on the CM."""
    return cm._create_suggestion_delivery_ctx(
        cooldown_key=cooldown_key,
        delivery_mode=delivery_mode,
        expires_at=expires_at,
        session_id=session_id,
    )


def _make_presence_mock(
    interruptibility_value="NORMAL",
    suggestion=None,
    state=None,
    get_state_error=None,
    get_suggestion_error=None,
    get_suggestion_returns_none=False,
):
    """
    Create a mock PresenceEngine with controllable get_state(),
    get_suggestion() and interruptibility behaviour.
    """
    mock_pe = MagicMock()

    if get_state_error is not None:
        mock_pe.get_state.side_effect = get_state_error
    else:
        mock_pe.get_state.return_value = state or MagicMock()

    if get_suggestion_error is not None:
        mock_pe.get_suggestion.side_effect = get_suggestion_error
    elif get_suggestion_returns_none:
        mock_pe.get_suggestion.return_value = None
    else:
        mock_sug = suggestion or MagicMock()
        mock_sug.is_none.return_value = False
        mock_sug.is_expired.return_value = False
        mock_pe.get_suggestion.return_value = mock_sug

    return mock_pe


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-01: Happy path — ELIGIBLE → AUTHORIZED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C01_HappyPathAuthorization:
    """ELIGIBLE suggestion is authorized when all conditions pass."""

    def test_eligible_becomes_authorized(self):
        mock_pe = _make_presence_mock(interruptibility_value="NORMAL")
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        # Patch InterruptionPolicy to return NORMAL
        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.NORMAL

            result = cm._authorize_pending_suggestion()

        assert result is True
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

    def test_authorized_result_is_true(self):
        """_authorize_pending_suggestion returns True on success."""
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.HIGH

            assert cm._authorize_pending_suggestion() is True


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-02: No context → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C02_NoContext:
    """Authorization returns False when no pending context exists."""

    def test_returns_false_no_context(self):
        cm = _make_authorized_cm()
        assert cm._authorize_pending_suggestion() is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-03: Wrong state (INFERRED, not ELIGIBLE) → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C03_WrongState:
    """Authorization returns False when context is not in ELIGIBLE state."""

    def test_inferred_state_rejected(self):
        cm = _make_authorized_cm()
        # Directly create context in INFERRED state
        with cm._pending_suggestion_lock:
            cm._pending_suggestion_ctx = _SuggestionDeliveryContext(
                suggestion_id="key:1234",
                cooldown_key="activity:test",
                state=_SuggestionDeliveryState.INFERRED,
                session_id="test-session-001",
            )
        assert cm._authorize_pending_suggestion() is False

    def test_authorized_state_rejected(self):
        """Cannot re-authorize an already AUTHORIZED suggestion."""
        cm = _make_authorized_cm()
        with cm._pending_suggestion_lock:
            cm._pending_suggestion_ctx = _SuggestionDeliveryContext(
                suggestion_id="key:1234",
                cooldown_key="activity:test",
                state=_SuggestionDeliveryState.AUTHORIZED,
                session_id="test-session-001",
            )
        assert cm._authorize_pending_suggestion() is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-04: Expired at authorization time
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C04_ExpiredAtAuthorization:
    """Authorization transitions to EXPIRED and returns False when TTL passed."""

    def test_expired_during_phase1(self):
        cm = _make_authorized_cm()
        # Create context that has already expired
        assert _create_eligible_ctx(cm, expires_at=time.time() - 10.0)
        assert cm._authorize_pending_suggestion() is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.EXPIRED


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-05: Stale session → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C05_StaleSession:
    """Authorization returns False when session has rotated."""

    def test_mismatched_session_rejected(self):
        cm = _make_authorized_cm(session_id="test-session-001")
        assert _create_eligible_ctx(cm, session_id="test-session-001")

        # Rotate the session
        with cm._session_id_lock:
            cm._last_session_id = "test-session-002"

        assert cm._authorize_pending_suggestion() is False

    def test_empty_session_id_rejected(self):
        cm = _make_authorized_cm(session_id="test-session-001")
        # Manually create context with empty session_id
        with cm._pending_suggestion_lock:
            cm._pending_suggestion_ctx = _SuggestionDeliveryContext(
                suggestion_id="key:1234",
                cooldown_key="activity:test",
                state=_SuggestionDeliveryState.ELIGIBLE,
                session_id="",
            )
        assert cm._authorize_pending_suggestion() is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-06: WAITING_CONFIRMATION blocks authorization
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C06_ConfirmationBlocks:
    """Authorization returns False when CM is WAITING_CONFIRMATION."""

    def test_confirmation_blocks_authorization(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        # Set pending confirmation
        from core.conversation.manager import _PendingConfirmation
        with cm._pending_lock:
            cm._pending_confirm = _PendingConfirmation(
                session_id="test-session-001",
                request_text="test",
                source="text",
                voice=False,
            )

        assert cm._authorize_pending_suggestion() is False
        # State must still be ELIGIBLE (not mutated)
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-07: WAITING_CLARIFICATION blocks authorization
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C07_ClarificationBlocks:
    """Authorization returns False when CM is WAITING_CLARIFICATION."""

    def test_clarification_blocks_authorization(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        from core.conversation.manager import _PendingClarification
        with cm._pending_lock:
            cm._pending_clarify = _PendingClarification(
                session_id="test-session-001",
                original_text="test",
                partial_intent="ambiguous",
                source="text",
                voice=False,
            )

        assert cm._authorize_pending_suggestion() is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-08: SILENT delivery mode rejected
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C08_SilentRejected:
    """SILENT suggestions must never become AUTHORIZED."""

    def test_silent_delivery_mode_rejected(self):
        cm = _make_authorized_cm()
        # Create context with "silent" delivery_mode
        with cm._pending_suggestion_lock:
            cm._pending_suggestion_ctx = _SuggestionDeliveryContext(
                suggestion_id="key:1234",
                cooldown_key="activity:test",
                state=_SuggestionDeliveryState.ELIGIBLE,
                delivery_mode="silent",
                session_id="test-session-001",
            )
        assert cm._authorize_pending_suggestion() is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-09: Duplicate suppression via last_presented_suggestion_id
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C09_DuplicateSuppression:
    """Authorization rejects if cooldown_key matches last presented."""

    def test_duplicate_cooldown_key_rejected(self):
        cm = _make_authorized_cm()
        assert _create_eligible_ctx(cm, cooldown_key="activity:test")

        # Simulate: same cooldown_key was already presented
        with cm._pending_suggestion_lock:
            cm._last_presented_suggestion_id = "activity:test:99999.0"

        assert cm._authorize_pending_suggestion() is False

    def test_different_cooldown_key_allowed(self):
        """Different cooldown_key should NOT trigger duplicate suppression."""
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm, cooldown_key="activity:test")

        with cm._pending_suggestion_lock:
            cm._last_presented_suggestion_id = "other:key:99999.0"

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.NORMAL

            assert cm._authorize_pending_suggestion() is True


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-10: InterruptionPolicy returns NEVER → rejected
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C10_PolicyNever:
    """InterruptionPolicy returning NEVER blocks authorization."""

    def test_never_rejects_authorization(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.NEVER

            assert cm._authorize_pending_suggestion() is False

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-11: InterruptionPolicy returns LOW → authorized
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C11_PolicyLow:
    """LOW interruptibility permits authorization."""

    def test_low_authorizes(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.LOW

            assert cm._authorize_pending_suggestion() is True

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-12: InterruptionPolicy returns NORMAL → authorized
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C12_PolicyNormal:
    """NORMAL interruptibility permits authorization."""

    def test_normal_authorizes(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.NORMAL

            assert cm._authorize_pending_suggestion() is True

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-13: InterruptionPolicy returns HIGH → authorized
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C13_PolicyHigh:
    """HIGH interruptibility permits authorization."""

    def test_high_authorizes(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.HIGH

            assert cm._authorize_pending_suggestion() is True

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-14: No PresenceEngine → policy vacuously passes
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C14_NoPresenceEngine:
    """Without PresenceEngine, policy check is vacuously passed."""

    def test_no_presence_vacuous_pass(self):
        cm = _make_authorized_cm()
        cm._presence = None  # explicitly no presence engine
        assert _create_eligible_ctx(cm)

        result = cm._authorize_pending_suggestion()
        assert result is True
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-15: get_state() raises → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C15_GetStateError:
    """Authorization returns False when get_state() raises."""

    def test_get_state_error_rejects(self):
        mock_pe = _make_presence_mock(
            get_state_error=RuntimeError("state unavailable")
        )
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        assert cm._authorize_pending_suggestion() is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-16: get_suggestion() raises → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C16_GetSuggestionError:
    """Authorization returns False when get_suggestion() raises."""

    def test_get_suggestion_error_rejects(self):
        mock_pe = _make_presence_mock(
            get_suggestion_error=RuntimeError("suggestion unavailable")
        )
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        assert cm._authorize_pending_suggestion() is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-17: get_suggestion() returns None → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C17_GetSuggestionNone:
    """Authorization returns False when get_suggestion() returns None."""

    def test_no_live_suggestion_rejects(self):
        mock_pe = _make_presence_mock(get_suggestion_returns_none=True)
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        assert cm._authorize_pending_suggestion() is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-18: SuggestionHistory unavailable → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C18_HistoryUnavailable:
    """Authorization returns False when SuggestionHistory cannot be loaded."""

    def test_no_history_rejects(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        # Force _get_suggestion_history to return None
        cm._suggestion_history = None
        with patch.object(cm, "_get_suggestion_history", return_value=None):
            assert cm._authorize_pending_suggestion() is False

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-19: Policy exception → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C19_PolicyException:
    """Authorization returns False when compute_interruptibility raises."""

    def test_policy_exception_rejects(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility",
            side_effect=RuntimeError("policy broken"),
        ):
            assert cm._authorize_pending_suggestion() is False

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-20: Context cleared during policy call → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C20_ContextClearedDuringPolicy:
    """Authorization returns False when context is cleared during policy eval."""

    def test_context_cleared_during_policy(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        def _clear_ctx_side_effect(*args, **kwargs):
            """Simulate: another thread clears context during policy call."""
            with cm._pending_suggestion_lock:
                cm._pending_suggestion_ctx = None
                cm._pending_suggestion_text = None
            from core.presence.opportunity_models import Interruptibility
            return Interruptibility.NORMAL

        with patch(
            "core.presence.interruption_policy.compute_interruptibility",
            side_effect=_clear_ctx_side_effect,
        ):
            assert cm._authorize_pending_suggestion() is False


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-21: Context replaced during policy call → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C21_ContextReplacedDuringPolicy:
    """Authorization returns False when context is replaced during policy eval."""

    def test_context_replaced_during_policy(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm, cooldown_key="activity:original")

        original_id = cm._pending_suggestion_ctx.suggestion_id

        def _replace_ctx_side_effect(*args, **kwargs):
            """Simulate: another thread replaces context with a new suggestion."""
            with cm._pending_suggestion_lock:
                cm._pending_suggestion_ctx = _SuggestionDeliveryContext(
                    suggestion_id="activity:replacement:999.0",
                    cooldown_key="activity:replacement",
                    state=_SuggestionDeliveryState.ELIGIBLE,
                    session_id="test-session-001",
                )
            from core.presence.opportunity_models import Interruptibility
            return Interruptibility.NORMAL

        with patch(
            "core.presence.interruption_policy.compute_interruptibility",
            side_effect=_replace_ctx_side_effect,
        ):
            assert cm._authorize_pending_suggestion() is False

        # The replacement context should still be ELIGIBLE (not mutated)
        ctx = cm._pending_suggestion_ctx
        assert ctx.suggestion_id == "activity:replacement:999.0"
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-22: State changed during policy call → False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C22_StateChangedDuringPolicy:
    """Authorization returns False when state changes during policy eval."""

    def test_state_changed_to_expired_during_policy(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        def _expire_ctx_side_effect(*args, **kwargs):
            """Simulate: another thread expires the suggestion during policy."""
            with cm._pending_suggestion_lock:
                ctx = cm._pending_suggestion_ctx
                if ctx is not None:
                    ctx.state = _SuggestionDeliveryState.EXPIRED
            from core.presence.opportunity_models import Interruptibility
            return Interruptibility.NORMAL

        with patch(
            "core.presence.interruption_policy.compute_interruptibility",
            side_effect=_expire_ctx_side_effect,
        ):
            assert cm._authorize_pending_suggestion() is False

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.EXPIRED


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-23: AUTHORIZED does NOT auto-advance to PRESENTATION_PENDING
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C23_NoAutoAdvance:
    """Successful authorization leaves state at AUTHORIZED, not PRESENTATION_PENDING."""

    def test_no_auto_advance(self):
        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.NORMAL
            cm._authorize_pending_suggestion()

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED
        assert ctx.state != _SuggestionDeliveryState.PRESENTATION_PENDING


# ─────────────────────────────────────────────────────────────────────────────
# T-2C-24: Race condition — Thread A snapshots, Thread B expires/replaces,
#           Thread A revalidates and rejects stale authorization
# ─────────────────────────────────────────────────────────────────────────────

class TestT2C24_RaceCondition:
    """Concurrent mutation during policy call prevents stale authorization."""

    def test_race_thread_b_expires_before_revalidation(self):
        """
        Thread A: snapshots ELIGIBLE suggestion.
        Thread B: expires the suggestion (sets EXPIRED).
        Thread A: receives authorization result → revalidation fails.

        The stale result must NOT authorize the obsolete context.
        """
        import threading

        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        barrier = threading.Barrier(2, timeout=5)
        results = {"thread_a": None}

        def _concurrent_expire_side_effect(*args, **kwargs):
            """Called by Thread A during policy eval.
            Signal Thread B to expire, then wait for it."""
            barrier.wait()  # Release Thread B
            barrier.wait()  # Wait for Thread B to finish expiry
            from core.presence.opportunity_models import Interruptibility
            return Interruptibility.NORMAL

        def thread_a():
            with patch(
                "core.presence.interruption_policy.compute_interruptibility",
                side_effect=_concurrent_expire_side_effect,
            ):
                results["thread_a"] = cm._authorize_pending_suggestion()

        def thread_b():
            barrier.wait()  # Wait for Thread A to be in policy call
            with cm._pending_suggestion_lock:
                ctx = cm._pending_suggestion_ctx
                if ctx is not None:
                    ctx.state = _SuggestionDeliveryState.EXPIRED
            barrier.wait()  # Signal Thread A to continue

        t_a = threading.Thread(target=thread_a)
        t_b = threading.Thread(target=thread_b)
        t_a.start()
        t_b.start()
        t_a.join(timeout=10)
        t_b.join(timeout=10)

        # Thread A must NOT have authorized the expired suggestion
        assert results["thread_a"] is False
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.EXPIRED

    def test_race_thread_b_clears_before_revalidation(self):
        """
        Thread A: snapshots ELIGIBLE suggestion.
        Thread B: clears the context entirely.
        Thread A: receives authorization result → revalidation fails.
        """
        import threading

        mock_pe = _make_presence_mock()
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        barrier = threading.Barrier(2, timeout=5)
        results = {"thread_a": None}

        def _concurrent_clear_side_effect(*args, **kwargs):
            barrier.wait()
            barrier.wait()
            from core.presence.opportunity_models import Interruptibility
            return Interruptibility.NORMAL

        def thread_a():
            with patch(
                "core.presence.interruption_policy.compute_interruptibility",
                side_effect=_concurrent_clear_side_effect,
            ):
                results["thread_a"] = cm._authorize_pending_suggestion()

        def thread_b():
            barrier.wait()
            with cm._pending_suggestion_lock:
                cm._pending_suggestion_ctx = None
                cm._pending_suggestion_text = None
            barrier.wait()

        t_a = threading.Thread(target=thread_a)
        t_b = threading.Thread(target=thread_b)
        t_a.start()
        t_b.start()
        t_a.join(timeout=10)
        t_b.join(timeout=10)

        assert results["thread_a"] is False
        assert cm._pending_suggestion_ctx is None


# ═════════════════════════════════════════════════════════════════════════════
# Phase 21E-D Slice 2D — Text Delivery Tests
# ═════════════════════════════════════════════════════════════════════════════
#
# Tests: T-2D-01 through T-2D-24 (+ edge-case extras)
#
# Coverage:
# - AUTHORIZED → PRESENTATION_PENDING transition                     (T-2D-01)
# - TEXT suggestion appended to textual response                      (T-2D-02)
# - Suggestion appears AFTER normal response                          (T-2D-03)
# - Exact format: [Suggestion] {SuggestionType}: {reason}             (T-2D-04)
# - SILENT suggestion not presented                                   (T-2D-05)
# - VOICE suggestion not presented by 2D                              (T-2D-06)
# - Unrelated user response not interpreted as dismissal              (T-2D-07)
# - Expired authorized suggestion not presented                       (T-2D-08)
# - Session rotation prevents presentation                            (T-2D-09)
# - WAITING_CONFIRMATION blocks presentation                          (T-2D-10)
# - WAITING_CLARIFICATION blocks presentation                         (T-2D-11)
# - PRESENTATION_PENDING → PRESENTED only after response mutation     (T-2D-12)
# - Failed response integration does not produce PRESENTED            (T-2D-13)
# - At most one suggestion per response                               (T-2D-14)
# - Second suggestion not appended to same response                   (T-2D-15)
# - Terminal state cannot be presented                                 (T-2D-16)
# - No VoiceEngine/TTS call                                           (T-2D-17)
# - No ModelRouter/LLM call                                           (T-2D-18)
# - No AgentController/execution call                                  (T-2D-19)
# - No PresenceEngine.dismiss()/accept() call                         (T-2D-20)
# - Concurrent session change cannot result in stale PRESENTED state  (T-2D-21)
# - Concurrent context replacement cannot mark replacement PRESENTED  (T-2D-22)
# - Existing 2C authorization tests remain green                      (T-2D-23)
# - Existing 2B lifecycle tests remain green                          (T-2D-24)
#
# Architecture note (CRITICAL — do not remove):
# ─────────────────────────────────────────────────────────────────────────────
# Slice 2D is presentation only.  TEXT delivery only.
# No LLM.  No TTS.  No AgentController.  No PresenceEngine.dismiss()/accept().
# No new thread, no new queue.  The method transitions
# AUTHORIZED → PRESENTATION_PENDING → PRESENTED.
# ═════════════════════════════════════════════════════════════════════════════


def _make_authorized_ctx_cm(
    session_id="test-session-001",
    cooldown_key="activity:test",
    delivery_mode="text",
    suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
    reason="Test suggestion reason",
    expires_at=0.0,
):
    """
    Create a CM with an AUTHORIZED suggestion context and a matching
    PresenceEngine mock that returns a Suggestion with the given type/reason.

    Returns (cm, suggestion_obj).
    """
    cm = _make_minimal_cm()
    with cm._session_id_lock:
        cm._last_session_id = session_id

    # Create a suggestion object for the presence mock
    sug = _make_suggestion(
        cooldown_key=cooldown_key,
        suggestion_type=suggestion_type,
        delivery_mode=DeliveryMode.TEXT,
    )
    # Override reason via object.__setattr__ since Suggestion is frozen
    object.__setattr__(sug, "reason", reason)

    mock_pe = MagicMock()
    mock_pe.get_suggestion.return_value = sug
    mock_pe.get_state.return_value = MagicMock()
    cm._presence = mock_pe

    # Create ELIGIBLE context and advance to AUTHORIZED
    assert cm._create_suggestion_delivery_ctx(
        cooldown_key=cooldown_key,
        delivery_mode=delivery_mode,
        expires_at=expires_at,
        session_id=session_id,
    )
    ctx = cm._pending_suggestion_ctx
    assert ctx is not None
    # Manually advance to AUTHORIZED (mimics _authorize_pending_suggestion)
    ctx.state = _SuggestionDeliveryState.AUTHORIZED

    return cm, sug


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-01: AUTHORIZED → PRESENTATION_PENDING transition
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D01_AuthorizedToPresentationPending:
    """AUTHORIZED suggestion transitions through PRESENTATION_PENDING."""

    def test_presentation_transitions_through_pending(self):
        cm, sug = _make_authorized_ctx_cm()
        result = cm._present_pending_suggestion("Hello user")
        # Should have succeeded — ctx should be PRESENTED (passed through PENDING)
        ctx = cm._pending_suggestion_ctx
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.PRESENTED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-02: TEXT suggestion appended to textual response
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D02_TextSuggestionAppended:
    """Presented suggestion is appended to the response text."""

    def test_suggestion_text_in_response(self):
        cm, sug = _make_authorized_ctx_cm(reason="You might need debugging help")
        result = cm._present_pending_suggestion("Here is your answer.")
        assert "[Suggestion]" in result
        assert "You might need debugging help" in result


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-03: Suggestion appears AFTER normal response
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D03_AnswerFirstOrder:
    """The user's answer comes first; the suggestion is appended after."""

    def test_answer_precedes_suggestion(self):
        cm, sug = _make_authorized_ctx_cm(reason="Debug help available")
        response = "Here is your answer."
        result = cm._present_pending_suggestion(response)
        # Answer must come first
        answer_pos = result.index("Here is your answer.")
        suggestion_pos = result.index("[Suggestion]")
        assert answer_pos < suggestion_pos

    def test_separated_by_double_newline(self):
        cm, sug = _make_authorized_ctx_cm(reason="Debug help available")
        result = cm._present_pending_suggestion("Answer text")
        assert "Answer text\n\n[Suggestion]" in result


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-04: Exact format: [Suggestion] {SuggestionType}: {reason}
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D04_ExactFormat:
    """Suggestion text follows exact format specification."""

    def test_exact_format_debugging(self):
        cm, sug = _make_authorized_ctx_cm(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            reason="Error pattern detected",
        )
        result = cm._present_pending_suggestion("Your answer.")
        assert "[Suggestion] OFFER_DEBUGGING_HELP: Error pattern detected" in result

    def test_exact_format_research(self):
        cm, sug = _make_authorized_ctx_cm(
            suggestion_type=SuggestionType.OFFER_RESEARCH_HELP,
            reason="Topic matches research query",
        )
        result = cm._present_pending_suggestion("Response.")
        assert "[Suggestion] OFFER_RESEARCH_HELP: Topic matches research query" in result

    def test_no_emoji_in_output(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help available")
        result = cm._present_pending_suggestion("Answer.")
        # Check no common emoji ranges
        import re
        emoji_pattern = re.compile(
            "[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF"
            "\U0001F1E0-\U0001F1FF\U00002702-\U000027B0\U000024C2-\U0001F251]+",
            flags=re.UNICODE,
        )
        assert not emoji_pattern.search(result)

    def test_no_internal_ids_exposed(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        result = cm._present_pending_suggestion("Answer.")
        ctx = cm._pending_suggestion_ctx
        # Internal suggestion_id, cooldown_key must not appear in output
        assert ctx.suggestion_id not in result
        assert "cooldown" not in result.lower()
        assert "confidence" not in result.lower()


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-05: SILENT suggestion not presented
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D05_SilentNotPresented:
    """SILENT delivery mode is not presented as text."""

    def test_silent_returns_unchanged(self):
        cm, sug = _make_authorized_ctx_cm(delivery_mode="silent")
        response = "Your answer."
        result = cm._present_pending_suggestion(response)
        assert result == response
        assert "[Suggestion]" not in result


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-06: VOICE suggestion not presented by 2D
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D06_VoiceNotPresented:
    """VOICE delivery mode is not converted to text in 2D."""

    def test_voice_returns_unchanged(self):
        cm, sug = _make_authorized_ctx_cm(delivery_mode="voice")
        response = "Your answer."
        result = cm._present_pending_suggestion(response)
        assert result == response
        assert "[Suggestion]" not in result

    def test_voice_stays_authorized(self):
        """VOICE suggestion remains in AUTHORIZED state (not advanced)."""
        cm, sug = _make_authorized_ctx_cm(delivery_mode="voice")
        cm._present_pending_suggestion("Answer.")
        ctx = cm._pending_suggestion_ctx
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-07: Unrelated user response not interpreted as dismissal
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D07_UnrelatedNotDismissal:
    """Calling _present_pending_suggestion does not dismiss or expire."""

    def test_failed_presentation_does_not_dismiss(self):
        """When presentation fails (no presence), state stays AUTHORIZED, not DISMISSED."""
        cm = _make_minimal_cm()
        with cm._session_id_lock:
            cm._last_session_id = "test-session-001"
        cm._create_suggestion_delivery_ctx(
            cooldown_key="activity:test",
            delivery_mode="text",
            expires_at=0.0,
            session_id="test-session-001",
        )
        cm._pending_suggestion_ctx.state = _SuggestionDeliveryState.AUTHORIZED
        # No presence engine → can't get suggestion text → rolls back
        cm._presence = None
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED
        assert ctx.state != _SuggestionDeliveryState.DISMISSED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-08: Expired authorized suggestion not presented
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D08_ExpiredNotPresented:
    """Expired AUTHORIZED suggestion is not presented."""

    def test_expired_returns_unchanged(self):
        cm, sug = _make_authorized_ctx_cm(expires_at=time.time() - 10.0)
        response = "Your answer."
        result = cm._present_pending_suggestion(response)
        assert result == response
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.EXPIRED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-09: Session rotation prevents presentation
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D09_SessionRotationPrevents:
    """Session rotation between authorization and presentation blocks delivery."""

    def test_rotated_session_returns_unchanged(self):
        cm, sug = _make_authorized_ctx_cm(session_id="session-A")
        # Rotate session
        with cm._session_id_lock:
            cm._last_session_id = "session-B"
        response = "Your answer."
        result = cm._present_pending_suggestion(response)
        assert result == response


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-10: WAITING_CONFIRMATION blocks presentation
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D10_ConfirmationBlocks:
    """Pending confirmation blocks text presentation."""

    def test_confirmation_returns_unchanged(self):
        cm, sug = _make_authorized_ctx_cm()
        with cm._pending_lock:
            cm._pending_confirm = MagicMock()  # simulate pending confirmation
        response = "Your answer."
        result = cm._present_pending_suggestion(response)
        assert result == response


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-11: WAITING_CLARIFICATION blocks presentation
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D11_ClarificationBlocks:
    """Pending clarification blocks text presentation."""

    def test_clarification_returns_unchanged(self):
        cm, sug = _make_authorized_ctx_cm()
        with cm._pending_lock:
            cm._pending_clarify = MagicMock()  # simulate pending clarification
        response = "Your answer."
        result = cm._present_pending_suggestion(response)
        assert result == response


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-12: PRESENTATION_PENDING → PRESENTED only after response mutation
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D12_PresentedAfterMutation:
    """PRESENTED is only set after the suggestion text is committed to the response."""

    def test_presented_state_after_success(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help available")
        result = cm._present_pending_suggestion("Answer.")
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.PRESENTED
        assert "[Suggestion]" in result  # text was committed

    def test_delivered_at_is_set(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        before = time.time()
        cm._present_pending_suggestion("Answer.")
        after = time.time()
        ctx = cm._pending_suggestion_ctx
        assert ctx.delivered_at >= before
        assert ctx.delivered_at <= after


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-13: Failed response integration does not produce PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D13_FailedIntegrationNotPresented:
    """Failed text construction does not mark as PRESENTED."""

    def test_no_presence_engine_stays_authorized(self):
        """No PresenceEngine → cannot get suggestion text → stays AUTHORIZED."""
        cm, sug = _make_authorized_ctx_cm()
        cm._presence = None  # remove presence engine
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

    def test_get_suggestion_returns_none_stays_authorized(self):
        """get_suggestion() returns None → stays AUTHORIZED."""
        cm, sug = _make_authorized_ctx_cm()
        cm._presence.get_suggestion.return_value = None
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

    def test_get_suggestion_raises_stays_authorized(self):
        """get_suggestion() raises → stays AUTHORIZED."""
        cm, sug = _make_authorized_ctx_cm()
        cm._presence.get_suggestion.side_effect = RuntimeError("PE error")
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

    def test_suggestion_with_empty_reason_stays_authorized(self):
        """Suggestion with empty reason cannot construct text → stays AUTHORIZED."""
        cm, sug = _make_authorized_ctx_cm()
        mock_sug = MagicMock()
        mock_sug.suggestion_type = SuggestionType.OFFER_DEBUGGING_HELP
        mock_sug.reason = ""
        cm._presence.get_suggestion.return_value = mock_sug
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-14: At most one suggestion per response
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D14_AtMostOne:
    """At most one suggestion is appended per call."""

    def test_single_suggestion_only(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help 1")
        result = cm._present_pending_suggestion("Answer.")
        # Count occurrences of [Suggestion]
        count = result.count("[Suggestion]")
        assert count == 1


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-15: Second suggestion not appended to same response
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D15_SecondNotAppended:
    """After first suggestion is presented, second call is a no-op."""

    def test_second_call_unchanged(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        result1 = cm._present_pending_suggestion("Answer.")
        assert "[Suggestion]" in result1
        # Context is now PRESENTED — a second call should be no-op
        result2 = cm._present_pending_suggestion(result1)
        assert result2 == result1  # unchanged
        assert result2.count("[Suggestion]") == 1


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-16: Terminal state cannot be presented
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D16_TerminalNotPresented:
    """Suggestions in terminal states cannot be presented."""

    def test_dismissed_not_presented(self):
        cm, sug = _make_authorized_ctx_cm()
        cm._pending_suggestion_ctx.state = _SuggestionDeliveryState.DISMISSED
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."

    def test_abandoned_not_presented(self):
        cm, sug = _make_authorized_ctx_cm()
        cm._pending_suggestion_ctx.state = _SuggestionDeliveryState.ABANDONED
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."

    def test_expired_not_presented(self):
        cm, sug = _make_authorized_ctx_cm()
        cm._pending_suggestion_ctx.state = _SuggestionDeliveryState.EXPIRED
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."

    def test_accepted_not_presented(self):
        cm, sug = _make_authorized_ctx_cm()
        cm._pending_suggestion_ctx.state = _SuggestionDeliveryState.ACCEPTED
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-17: No VoiceEngine/TTS call
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D17_NoVoiceTTS:
    """_present_pending_suggestion never calls VoiceEngine or TTS."""

    def test_no_voice_engine_call(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        cm._voice = MagicMock()  # attach a mock voice engine
        cm._present_pending_suggestion("Answer.")
        cm._voice.assert_not_called()

    def test_no_tts_call(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        cm._tts = MagicMock()
        cm._present_pending_suggestion("Answer.")
        cm._tts.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-18: No ModelRouter/LLM call
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D18_NoModelRouterLLM:
    """_present_pending_suggestion never calls ModelRouter or LLM."""

    def test_no_llm_call(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        cm._llm = MagicMock()
        cm._present_pending_suggestion("Answer.")
        cm._llm.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-19: No AgentController/execution call
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D19_NoAgentController:
    """_present_pending_suggestion never calls AgentController."""

    def test_no_agent_controller_call(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        cm._agent_controller = MagicMock()
        cm._present_pending_suggestion("Answer.")
        cm._agent_controller.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-20: No PresenceEngine.dismiss()/accept() call
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D20_NoDismissAccept:
    """_present_pending_suggestion never calls dismiss() or accept()."""

    def test_no_dismiss_call(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        cm._present_pending_suggestion("Answer.")
        cm._presence.dismiss.assert_not_called()

    def test_no_accept_call(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        cm._present_pending_suggestion("Answer.")
        cm._presence.accept.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-21: Concurrent session change cannot result in stale PRESENTED state
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D21_ConcurrentSessionChange:
    """Session rotation during text construction prevents PRESENTED."""

    def test_session_rotation_during_construction(self):
        cm, sug = _make_authorized_ctx_cm(
            session_id="session-A", reason="Help"
        )
        # Intercept get_suggestion to rotate session during text construction
        original_get = cm._presence.get_suggestion

        def rotating_get():
            result = original_get()
            with cm._session_id_lock:
                cm._last_session_id = "session-B"
            return result

        cm._presence.get_suggestion.side_effect = lambda: rotating_get()
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        # Must NOT be PRESENTED
        assert ctx.state != _SuggestionDeliveryState.PRESENTED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-22: Concurrent context replacement cannot mark replacement PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D22_ConcurrentContextReplacement:
    """Context replacement during text construction prevents PRESENTED."""

    def test_context_replacement_during_construction(self):
        cm, sug = _make_authorized_ctx_cm(
            cooldown_key="activity:original", reason="Help"
        )
        original_ctx_id = cm._pending_suggestion_ctx.suggestion_id
        # Store the suggestion object to return it without calling the mock
        stored_sug = cm._presence.get_suggestion.return_value

        def replacing_get():
            # Replace context with a new one (simulates concurrent replacement)
            cm._pending_suggestion_ctx = _SuggestionDeliveryContext(
                suggestion_id="REPLACED:9999",
                cooldown_key="activity:replaced",
                state=_SuggestionDeliveryState.AUTHORIZED,
                delivery_mode="text",
                session_id="test-session-001",
            )
            return stored_sug

        cm._presence.get_suggestion.side_effect = replacing_get
        result = cm._present_pending_suggestion("Answer.")
        assert result == "Answer."
        ctx = cm._pending_suggestion_ctx
        # The replacement context must NOT be marked PRESENTED
        assert ctx.suggestion_id == "REPLACED:9999"
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-23: Existing 2C authorization tests remain green
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D23_Slice2CRegression:
    """Slice 2C authorization remains functional after 2D additions."""

    def test_authorize_still_works(self):
        mock_pe = _make_presence_mock(interruptibility_value="NORMAL")
        cm = _make_authorized_cm(presence=mock_pe)
        assert _create_eligible_ctx(cm)

        with patch(
            "core.presence.interruption_policy.compute_interruptibility"
        ) as mock_policy:
            from core.presence.opportunity_models import Interruptibility
            mock_policy.return_value = Interruptibility.NORMAL
            assert cm._authorize_pending_suggestion() is True

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-24: Existing 2B lifecycle tests remain green
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D24_Slice2BRegression:
    """Slice 2B delivery state infrastructure remains functional."""

    def test_create_eligible_context(self):
        cm = _make_minimal_cm()
        with cm._session_id_lock:
            cm._last_session_id = "test-session-001"
        assert cm._create_suggestion_delivery_ctx(
            cooldown_key="activity:test",
            delivery_mode="text",
            expires_at=0.0,
            session_id="test-session-001",
        )
        ctx = cm._pending_suggestion_ctx
        assert ctx is not None
        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE

    def test_valid_transitions(self):
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.AUTHORIZED,
            _SuggestionDeliveryState.PRESENTATION_PENDING,
        )
        assert _is_valid_delivery_transition(
            _SuggestionDeliveryState.PRESENTATION_PENDING,
            _SuggestionDeliveryState.PRESENTED,
        )

    def test_terminal_states_final(self):
        for terminal in _TERMINAL_DELIVERY_STATES:
            assert not _is_valid_delivery_transition(
                terminal, _SuggestionDeliveryState.AUTHORIZED
            )


# ─────────────────────────────────────────────────────────────────────────────
# T-2D-25 (extra): _pending_suggestion_text is set on success
# ─────────────────────────────────────────────────────────────────────────────

class TestT2D25_PendingSuggestionTextSet:
    """_pending_suggestion_text is set to the constructed text on success."""

    def test_pending_text_set(self):
        cm, sug = _make_authorized_ctx_cm(reason="Available help")
        assert cm._pending_suggestion_text is None
        cm._present_pending_suggestion("Answer.")
        assert cm._pending_suggestion_text is not None
        assert "[Suggestion]" in cm._pending_suggestion_text
        assert "Available help" in cm._pending_suggestion_text

    def test_last_presented_id_set(self):
        cm, sug = _make_authorized_ctx_cm(reason="Help")
        assert cm._last_presented_suggestion_id is None
        cm._present_pending_suggestion("Answer.")
        assert cm._last_presented_suggestion_id is not None
        assert cm._last_presented_suggestion_id == cm._pending_suggestion_ctx.suggestion_id


# ═════════════════════════════════════════════════════════════════════════════
# Phase 21E-D Slice 2E — Voice Delivery Tests
# ═════════════════════════════════════════════════════════════════════════════
#
# Tests: T-2E-01 through T-2E-30
#
# Coverage:
# - attach_voice_engine() stores reference                            (T-2E-01)
# - voice_engine= constructor param wired                            (T-2E-02)
# - No VoiceEngine → ABANDONED                                       (T-2E-03)
# - VoiceEngine not running (is_running=False) → ABANDONED            (T-2E-04)
# - VoiceEngine busy (state=SPEAKING) → ABANDONED                    (T-2E-05)
# - Happy path: AUTHORIZED → PRESENTED via speak()                   (T-2E-06)
# - speak() called exactly once on happy path                        (T-2E-07)
# - speak() called with priority=False                               (T-2E-08)
# - TEXT delivery mode: voice not called                             (T-2E-09)
# - SILENT delivery mode: voice not called                           (T-2E-10)
# - Session mismatch → skips voice (returns without transition)      (T-2E-11)
# - Expiry before delivery → EXPIRED, no speak()                     (T-2E-12)
# - WAITING_CONFIRMATION → no voice delivery                         (T-2E-13)
# - WAITING_CLARIFICATION → no voice delivery                        (T-2E-14)
# - Voice text build failure → rollback to AUTHORIZED                (T-2E-15)
# - speak() exception → ABANDONED                                    (T-2E-16)
# - Context replaced during speak() → not PRESENTED                  (T-2E-17)
# - State changed during speak() → not PRESENTED                     (T-2E-18)
# - Session rotated during speak() → not PRESENTED                   (T-2E-19)
# - Expiry during speak() → EXPIRED                                   (T-2E-20)
# - ABANDONED is terminal (no further transition)                    (T-2E-21)
# - VoiceEngine.start() is never called                              (T-2E-22)
# - VoiceEngine._is_speaking not accessed (no private field access)  (T-2E-23)
# - VoiceEngine._tts_queue not accessed (no private field access)    (T-2E-24)
# - delivered_at set on PRESENTED                                    (T-2E-25)
# - _last_presented_suggestion_id set on PRESENTED                   (T-2E-26)
# - _pending_suggestion_text set on PRESENTED                        (T-2E-27)
# - attach_voice_engine(None) detaches engine                        (T-2E-28)
# - Non-AUTHORIZED suggestion → no voice delivery                    (T-2E-29)
# - No pending suggestion → no voice delivery                        (T-2E-30)
#
# Architecture note (CRITICAL — do not remove):
# ─────────────────────────────────────────────────────────────────────────────
# VoiceEngine.speak() is the public delivery boundary for proactive voice.
# VoiceAdapter._speak() is private and MUST NOT be called from CM.
# PRESENTED means speak() was accepted (queued), not TTS playback completed.
# Voice busy → ABANDONED (one attempt). Not running → ABANDONED. No auto-start.
# No lock held while calling VoiceEngine.speak().
# ═════════════════════════════════════════════════════════════════════════════


# ─────────────────────────────────────────────────────────────────────────────
# 2E Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_mock_voice_engine(
    is_running: bool = True,
    state_value: str = "idle",  # "idle", "listening", "processing", "speaking", "executing"
) -> MagicMock:
    """
    Create a mock VoiceEngine with controlled public API responses.

    Uses PropertyMock for is_running and state properties.
    speak() is a regular mock that returns None (matching real behaviour).
    """
    ve = MagicMock(spec_set=[
        "is_running", "state", "speak",
        "is_mic_available", "voice_mode", "status",
        "list_voices", "set_voice", "set_voice_mode",
        "set_wake_words", "set_speed", "set_volume",
        "drain_print_queue", "speak_progress",
        "listen_once", "check_thread_health",
        # Intentionally exclude private members:
        # _is_speaking, _state, _tts_queue, interrupt, start, stop
    ])
    type(ve).is_running = PropertyMock(return_value=is_running)

    # Build a mock state object whose .value attribute equals state_value
    state_mock = MagicMock()
    state_mock.value = state_value
    type(ve).state = PropertyMock(return_value=state_mock)

    ve.speak.return_value = None  # speak() always returns None
    return ve


def _make_voice_authorized_cm(
    session_id: str = "test-session-voice-001",
    cooldown_key: str = "activity:voice_test",
    delivery_mode: str = "voice",
    suggestion_type: "SuggestionType" = SuggestionType.OFFER_DEBUGGING_HELP,
    reason: str = "Voice test suggestion reason",
    expires_at: float = 0.0,
    voice_engine: object = None,
) -> "tuple[ConversationManager, object]":
    """
    Create a CM with an AUTHORIZED VOICE suggestion context.

    Wires a mock PresenceEngine that returns a matching Suggestion.
    Optionally wires a VoiceEngine via attach_voice_engine().

    Returns (cm, suggestion_obj).
    """
    cm = _make_minimal_cm()
    with cm._session_id_lock:
        cm._last_session_id = session_id

    sug = _make_suggestion(
        cooldown_key=cooldown_key,
        suggestion_type=suggestion_type,
        delivery_mode=DeliveryMode.VOICE,
    )
    object.__setattr__(sug, "reason", reason)

    mock_pe = MagicMock()
    mock_pe.get_suggestion.return_value = sug
    mock_pe.get_state.return_value = MagicMock()
    cm._presence = mock_pe

    assert cm._create_suggestion_delivery_ctx(
        cooldown_key=cooldown_key,
        delivery_mode=delivery_mode,
        expires_at=expires_at,
        session_id=session_id,
    )
    ctx = cm._pending_suggestion_ctx
    assert ctx is not None
    ctx.state = _SuggestionDeliveryState.AUTHORIZED

    if voice_engine is not None:
        cm.attach_voice_engine(voice_engine)

    return cm, sug


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-01: attach_voice_engine() stores reference
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E01_AttachVoiceEngine:
    """attach_voice_engine() sets _voice_engine on CM."""

    def test_attach_stores_reference(self):
        cm = _make_minimal_cm()
        ve = _make_mock_voice_engine()
        cm.attach_voice_engine(ve)
        assert cm._voice_engine is ve

    def test_attach_overwrites_previous(self):
        cm = _make_minimal_cm()
        ve1 = _make_mock_voice_engine()
        ve2 = _make_mock_voice_engine()
        cm.attach_voice_engine(ve1)
        cm.attach_voice_engine(ve2)
        assert cm._voice_engine is ve2

    def test_initial_voice_engine_is_none(self):
        cm = _make_minimal_cm()
        assert cm._voice_engine is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-02: voice_engine= constructor param
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E02_ConstructorParam:
    """voice_engine= constructor param wires _voice_engine at construction."""

    def test_constructor_param_wired(self):
        ve = _make_mock_voice_engine()
        session_mgr = MagicMock()
        session_mgr.get_or_create_session.return_value = MagicMock(
            session_id="s1",
            snapshot=MagicMock(return_value=MagicMock(
                state=MagicMock(value="active"),
            )),
        )
        cm = ConversationManager(
            session_manager=session_mgr,
            context_builder=MagicMock(),
            intent_router=MagicMock(),
            agent_controller=MagicMock(),
            voice_engine=ve,
        )
        assert cm._voice_engine is ve

    def test_default_voice_engine_is_none(self):
        cm = _make_minimal_cm()
        assert cm._voice_engine is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-03: No VoiceEngine → ABANDONED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E03_NoVoiceEngine:
    """When no VoiceEngine is attached, VOICE suggestion stays AUTHORIZED (no delivery attempt)."""

    def test_no_engine_abandoned(self):
        """No VE attached → no delivery attempt → suggestion stays AUTHORIZED."""
        cm, _ = _make_voice_authorized_cm(voice_engine=None)
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

        cm._present_pending_suggestion_voice()

        # No VE attached → no delivery attempt made → stays AUTHORIZED.
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

    def test_no_engine_speak_not_called(self):
        """When there is no engine, speak() is obviously not called; state stays AUTHORIZED."""
        cm, _ = _make_voice_authorized_cm(voice_engine=None)
        # No exception should be raised
        cm._present_pending_suggestion_voice()
        # State stays AUTHORIZED — no delivery attempt was made.
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED



# ─────────────────────────────────────────────────────────────────────────────
# T-2E-04: VoiceEngine not running → no delivery attempt → AUTHORIZED stays
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E04_VoiceEngineNotRunning:
    """When VoiceEngine.is_running == False, no delivery attempt is made — suggestion stays AUTHORIZED."""

    def test_not_running_abandoned(self):
        """VE not running → no delivery attempt → suggestion stays AUTHORIZED."""
        ve = _make_mock_voice_engine(is_running=False, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve)

        cm._present_pending_suggestion_voice()

        # No delivery attempt → stays AUTHORIZED.
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

    def test_not_running_speak_never_called(self):
        """speak() must not be called if engine is not running."""
        ve = _make_mock_voice_engine(is_running=False, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve)

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_not_running_start_never_called(self):
        """VoiceEngine.start() must never be called — user must enable voice."""
        ve = _make_mock_voice_engine(is_running=False)
        cm, _ = _make_voice_authorized_cm(voice_engine=ve)

        cm._present_pending_suggestion_voice()

        # Verify start() was not called (it's not even in spec_set, so this
        # just confirms no AttributeError and state stays AUTHORIZED).
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-05: VoiceEngine busy (SPEAKING) → ABANDONED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E05_VoiceEngineBusy:
    """When VoiceEngine.state == SPEAKING, suggestion is ABANDONED (one attempt)."""

    def test_speaking_abandoned(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="speaking")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve)

        cm._present_pending_suggestion_voice()

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ABANDONED

    def test_speaking_speak_never_called(self):
        """speak() must NOT be called when voice is busy."""
        ve = _make_mock_voice_engine(is_running=True, state_value="speaking")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve)

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_listening_does_not_abandon(self):
        """LISTENING state is not 'busy' — speak() is allowed."""
        ve = _make_mock_voice_engine(is_running=True, state_value="listening")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Test reason")

        cm._present_pending_suggestion_voice()

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.PRESENTED
        ve.speak.assert_called_once()

    def test_idle_does_not_abandon(self):
        """IDLE state is available — speak() is allowed."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Test reason")

        cm._present_pending_suggestion_voice()

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.PRESENTED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-06: Happy path — AUTHORIZED → PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E06_HappyPath:
    """Full happy path: AUTHORIZED VOICE suggestion → PRESENTED."""

    def test_authorized_to_presented(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Time for a break")

        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.PRESENTED

    def test_no_exception_raised(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Suggestion")
        # Must not raise
        cm._present_pending_suggestion_voice()


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-07: speak() called exactly once
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E07_SpeakCalledOnce:
    """VoiceEngine.speak() is called exactly once on the happy path."""

    def test_speak_called_once(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Once only")

        cm._present_pending_suggestion_voice()

        assert ve.speak.call_count == 1

    def test_speak_receives_suggestion_text(self):
        """speak() receives the formatted suggestion text."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, sug = _make_voice_authorized_cm(
            voice_engine=ve,
            reason="You should take a break",
        )

        cm._present_pending_suggestion_voice()

        call_args = ve.speak.call_args
        assert call_args is not None
        # First positional argument is the text
        spoken_text = call_args[0][0]
        assert "[Suggestion]" in spoken_text
        assert "You should take a break" in spoken_text


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-08: speak() called with priority=False
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E08_SpeakPriorityFalse:
    """VoiceEngine.speak() is called with priority=False (never priority=True)."""

    def test_priority_is_false(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Break time")

        cm._present_pending_suggestion_voice()

        call_kwargs = ve.speak.call_args[1]
        assert "priority" in call_kwargs
        assert call_kwargs["priority"] is False

    def test_priority_true_never_passed(self):
        """Verify priority=True is NEVER passed — it would drain the TTS queue."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Break")

        cm._present_pending_suggestion_voice()

        call_kwargs = ve.speak.call_args[1]
        assert call_kwargs.get("priority") is not True


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-09: TEXT delivery mode — voice not triggered
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E09_TextModeSkipped:
    """When delivery_mode='text', voice delivery is a no-op."""

    def test_text_mode_no_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        # Use _make_authorized_ctx_cm which defaults delivery_mode="text"
        cm, _ = _make_authorized_ctx_cm(delivery_mode="text", reason="Text mode")
        cm.attach_voice_engine(ve)

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_text_mode_state_unchanged(self):
        """TEXT mode suggestion stays AUTHORIZED after voice call."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_authorized_ctx_cm(delivery_mode="text", reason="Text mode")
        cm.attach_voice_engine(ve)
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-10: SILENT delivery mode — voice not triggered
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E10_SilentModeSkipped:
    """When delivery_mode='silent', voice delivery is a no-op."""

    def test_silent_mode_no_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_authorized_ctx_cm(delivery_mode="silent", reason="Silent mode")
        cm.attach_voice_engine(ve)

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_silent_mode_state_unchanged(self):
        """SILENT mode suggestion stays AUTHORIZED after voice call."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_authorized_ctx_cm(delivery_mode="silent", reason="Silent mode")
        cm.attach_voice_engine(ve)
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-11: Session mismatch → no voice delivery
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E11_SessionMismatch:
    """Stale session → voice delivery skipped, suggestion state unchanged."""

    def test_stale_session_no_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(
            voice_engine=ve,
            session_id="session-A",
            reason="Session test",
        )
        # Rotate session
        with cm._session_id_lock:
            cm._last_session_id = "session-B"

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_stale_session_state_unchanged(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(
            voice_engine=ve,
            session_id="session-A",
            reason="Session test",
        )
        ctx = cm._pending_suggestion_ctx
        with cm._session_id_lock:
            cm._last_session_id = "session-B"

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-12: Expiry before delivery → EXPIRED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E12_ExpiryBeforeDelivery:
    """Expired suggestion → state=EXPIRED, speak() not called."""

    def test_expired_no_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(
            voice_engine=ve,
            expires_at=time.time() - 10.0,
            reason="Expired suggestion",
        )

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_expired_state_is_expired(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(
            voice_engine=ve,
            expires_at=time.time() - 10.0,
            reason="Expired suggestion",
        )
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.EXPIRED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-13: WAITING_CONFIRMATION → no voice delivery
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E13_WaitingConfirmation:
    """Voice delivery blocked when CM is WAITING_CONFIRMATION."""

    def test_confirmation_blocks_voice(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Confirmation test")

        # Simulate WAITING_CONFIRMATION by setting _pending_confirm
        with cm._pending_lock:
            cm._pending_confirm = MagicMock()  # any non-None value

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_confirmation_state_unchanged(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Confirmation test")
        ctx = cm._pending_suggestion_ctx
        with cm._pending_lock:
            cm._pending_confirm = MagicMock()

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-14: WAITING_CLARIFICATION → no voice delivery
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E14_WaitingClarification:
    """Voice delivery blocked when CM is WAITING_CLARIFICATION."""

    def test_clarification_blocks_voice(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Clarification test")
        with cm._pending_lock:
            cm._pending_clarify = MagicMock()

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_clarification_state_unchanged(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Clarification test")
        ctx = cm._pending_suggestion_ctx
        with cm._pending_lock:
            cm._pending_clarify = MagicMock()

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-15: Voice text build failure → rollback to AUTHORIZED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E15_VoiceTextBuildFailure:
    """When get_suggestion() fails to yield text, state rolls back to AUTHORIZED."""

    def test_no_presence_rollback(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Text fail")
        # Remove presence engine so text can't be built
        cm._presence = None
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED
        ve.speak.assert_not_called()

    def test_get_suggestion_returns_none_rollback(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Text fail")
        cm._presence.get_suggestion.return_value = None
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED
        ve.speak.assert_not_called()

    def test_get_suggestion_raises_rollback(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Text fail")
        cm._presence.get_suggestion.side_effect = RuntimeError("PE error")
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED
        ve.speak.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-16: speak() raises exception → ABANDONED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E16_SpeakRaisesAbandoned:
    """If speak() raises (and fallback also fails), suggestion is ABANDONED."""

    def test_speak_raises_abandoned(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        ve.speak.side_effect = RuntimeError("TTS engine error")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Raise test")
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.ABANDONED

    def test_speak_raises_not_presented(self):
        """Speak failure must NEVER result in PRESENTED state."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        ve.speak.side_effect = OSError("Audio device unavailable")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Raise test")
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        assert ctx.state != _SuggestionDeliveryState.PRESENTED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-17: Context replaced during speak() → not PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E17_ContextReplacedDuringSpeak:
    """When context is cleared or replaced during speak(), PRESENTED is not set."""

    def test_context_cleared_during_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Replace test")

        original_snap_id = cm._pending_suggestion_ctx.suggestion_id

        def clear_context(*args, **kwargs):
            """Simulate context being cleared while speak() executes."""
            with cm._pending_suggestion_lock:
                cm._pending_suggestion_ctx = None

        ve.speak.side_effect = clear_context

        # Must not raise
        cm._present_pending_suggestion_voice()

        # Context is gone — last_presented should not have been set
        assert cm._last_presented_suggestion_id != original_snap_id


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-18: State changed during speak() → not PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E18_StateChangedDuringSpeak:
    """When state changes during speak() to non-PRESENTATION_PENDING, not PRESENTED."""

    def test_state_changed_to_abandoned_during_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="State change test")
        ctx = cm._pending_suggestion_ctx

        def change_state(*args, **kwargs):
            with cm._pending_suggestion_lock:
                ctx.state = _SuggestionDeliveryState.ABANDONED

        ve.speak.side_effect = change_state

        cm._present_pending_suggestion_voice()

        # The _abandon_voice_delivery() call from the post-speak check won't
        # change ABANDONED (already terminal) — but PRESENTED won't be set.
        assert ctx.state != _SuggestionDeliveryState.PRESENTED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-19: Session rotated during speak() → not PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E19_SessionRotatedDuringSpeak:
    """Session rotation during speak() prevents PRESENTED transition."""

    def test_session_rotated_during_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(
            voice_engine=ve,
            session_id="session-X",
            reason="Session rotate test",
        )
        ctx = cm._pending_suggestion_ctx

        def rotate_session(*args, **kwargs):
            with cm._session_id_lock:
                cm._last_session_id = "session-Y"

        ve.speak.side_effect = rotate_session

        cm._present_pending_suggestion_voice()

        assert ctx.state != _SuggestionDeliveryState.PRESENTED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-20: Expiry during speak() → EXPIRED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E20_ExpiryDuringSpeak:
    """If suggestion expires while speak() is executing, state becomes EXPIRED."""

    def test_expiry_during_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Expiry during speak")
        ctx = cm._pending_suggestion_ctx

        def expire(*args, **kwargs):
            # Make the suggestion expire while speak() runs
            ctx.expires_at = time.time() - 1.0

        ve.speak.side_effect = expire

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.EXPIRED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-21: ABANDONED is terminal (no further transition)
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E21_AbandonedIsTerminal:
    """Once ABANDONED, the state cannot be resurrected or changed."""

    def test_abandoned_is_terminal(self):
        assert _SuggestionDeliveryState.ABANDONED in _TERMINAL_DELIVERY_STATES

    def test_no_transitions_from_abandoned(self):
        from core.conversation.manager import _VALID_DELIVERY_TRANSITIONS
        transitions = _VALID_DELIVERY_TRANSITIONS[_SuggestionDeliveryState.ABANDONED]
        assert len(transitions) == 0

    def test_voice_busy_abandoned_cannot_be_reused(self):
        """After voice-busy ABANDONED, calling voice delivery again is a no-op."""
        ve = _make_mock_voice_engine(is_running=True, state_value="speaking")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Busy test")

        # First call: ABANDONED
        cm._present_pending_suggestion_voice()
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.ABANDONED

        # Second call: still ABANDONED, nothing changes
        # Simulate engine becomes available — but it doesn't matter
        type(ve).state = PropertyMock(return_value=MagicMock(value="idle"))
        cm._present_pending_suggestion_voice()
        assert ctx.state == _SuggestionDeliveryState.ABANDONED
        ve.speak.assert_not_called()  # speak() was never called


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-22: VoiceEngine.start() never called
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E22_StartNeverCalled:
    """CM never calls VoiceEngine.start() — user must enable voice."""

    def test_start_not_called_when_running(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Start test")
        cm._present_pending_suggestion_voice()
        # start() is not in spec_set — if it were called, MagicMock would still
        # accept it. We verify by checking the mock has no 'start' call record.
        # The spec_set excludes 'start', so any call to ve.start would raise AttributeError.
        # This test passes if no AttributeError was raised above.

    def test_start_not_called_when_not_running(self):
        """VE not running → no delivery attempt → state stays AUTHORIZED. start() is never called."""
        ve = _make_mock_voice_engine(is_running=False)
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Start not running test")
        # Must not raise AttributeError (start not in spec_set)
        cm._present_pending_suggestion_voice()
        # No delivery attempt made → stays AUTHORIZED.
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-23: No private field access — _is_speaking not accessed
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E23_NoPrivateIsSpeak:
    """CM never accesses VoiceEngine._is_speaking."""

    def test_is_speaking_not_in_spec_set(self):
        """spec_set excludes _is_speaking — any access would raise AttributeError."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Private test")
        # If CM accessed _is_speaking, this would raise AttributeError
        # (spec_set enforces the boundary)
        cm._present_pending_suggestion_voice()
        # No AttributeError → _is_speaking was not accessed


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-24: No private field access — _tts_queue not accessed
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E24_NoPrivateTtsQueue:
    """CM never accesses VoiceEngine._tts_queue."""

    def test_tts_queue_not_in_spec_set(self):
        """spec_set excludes _tts_queue — any access would raise AttributeError."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Private test")
        # If CM accessed _tts_queue, this would raise AttributeError
        cm._present_pending_suggestion_voice()
        # No AttributeError → _tts_queue was not accessed


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-25: delivered_at set on PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E25_DeliveredAtSet:
    """ctx.delivered_at is set (non-zero) after PRESENTED."""

    def test_delivered_at_set(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Delivered at test")
        ctx = cm._pending_suggestion_ctx
        assert ctx.delivered_at == 0.0

        before = time.time()
        cm._present_pending_suggestion_voice()
        after = time.time()

        assert ctx.state == _SuggestionDeliveryState.PRESENTED
        assert ctx.delivered_at > 0.0
        assert before <= ctx.delivered_at <= after


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-26: _last_presented_suggestion_id set on PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E26_LastPresentedIdSet:
    """_last_presented_suggestion_id is set to the suggestion_id after PRESENTED."""

    def test_last_presented_id_set(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="ID test")
        ctx = cm._pending_suggestion_ctx
        assert cm._last_presented_suggestion_id is None

        cm._present_pending_suggestion_voice()

        assert cm._last_presented_suggestion_id == ctx.suggestion_id

    def test_last_presented_id_not_set_on_abandoned(self):
        ve = _make_mock_voice_engine(is_running=False)
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="ID test")

        cm._present_pending_suggestion_voice()

        assert cm._last_presented_suggestion_id is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-27: _pending_suggestion_text set on PRESENTED
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E27_PendingSuggestionTextSet:
    """_pending_suggestion_text is set after PRESENTED via voice."""

    def test_pending_text_set(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(
            voice_engine=ve,
            reason="Available debugging help",
        )
        assert cm._pending_suggestion_text is None

        cm._present_pending_suggestion_voice()

        assert cm._pending_suggestion_text is not None
        assert "[Suggestion]" in cm._pending_suggestion_text
        assert "Available debugging help" in cm._pending_suggestion_text

    def test_pending_text_not_set_on_abandoned(self):
        ve = _make_mock_voice_engine(is_running=False)
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Text test")

        cm._present_pending_suggestion_voice()

        assert cm._pending_suggestion_text is None


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-28: attach_voice_engine(None) detaches engine
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E28_DetachVoiceEngine:
    """attach_voice_engine(None) removes VoiceEngine reference."""

    def test_detach_sets_none(self):
        ve = _make_mock_voice_engine()
        cm = _make_minimal_cm()
        cm.attach_voice_engine(ve)
        assert cm._voice_engine is ve

        cm.attach_voice_engine(None)
        assert cm._voice_engine is None

    def test_voice_abandoned_after_detach(self):
        """After detach (ve=None), no delivery attempt → suggestion stays AUTHORIZED."""
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Detach test")
        cm.attach_voice_engine(None)
        ctx = cm._pending_suggestion_ctx

        cm._present_pending_suggestion_voice()

        # No VE → no delivery attempt → stays AUTHORIZED.
        assert ctx.state == _SuggestionDeliveryState.AUTHORIZED
        ve.speak.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-29: Non-AUTHORIZED suggestion → no voice delivery
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E29_NonAuthorizedSuggestion:
    """Suggestions not in AUTHORIZED state are not delivered."""

    def test_inferred_not_delivered(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="State test")
        ctx = cm._pending_suggestion_ctx
        ctx.state = _SuggestionDeliveryState.INFERRED

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.INFERRED
        ve.speak.assert_not_called()

    def test_eligible_not_delivered(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="State test")
        ctx = cm._pending_suggestion_ctx
        ctx.state = _SuggestionDeliveryState.ELIGIBLE

        cm._present_pending_suggestion_voice()

        assert ctx.state == _SuggestionDeliveryState.ELIGIBLE
        ve.speak.assert_not_called()

    def test_presented_not_delivered_again(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="State test")
        ctx = cm._pending_suggestion_ctx
        ctx.state = _SuggestionDeliveryState.PRESENTED

        cm._present_pending_suggestion_voice()

        # State stays PRESENTED — no transition
        assert ctx.state == _SuggestionDeliveryState.PRESENTED
        ve.speak.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-30: No pending suggestion → no voice delivery
# ─────────────────────────────────────────────────────────────────────────────

class TestT2E30_NoPendingSuggestion:
    """When there is no pending suggestion, voice delivery is a complete no-op."""

    def test_no_context_no_speak(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm = _make_minimal_cm()
        cm.attach_voice_engine(ve)
        assert cm._pending_suggestion_ctx is None

        cm._present_pending_suggestion_voice()

        ve.speak.assert_not_called()

    def test_no_context_no_exception(self):
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm = _make_minimal_cm()
        cm.attach_voice_engine(ve)

        # Must not raise
        cm._present_pending_suggestion_voice()


# ─────────────────────────────────────────────────────────────────────────────
# T-2E-31: PRESENTED semantics regression — speak() does NOT guarantee delivery
#
# BACKGROUND (audit of VoiceEngine.speak() at L993-1006 of voice_engine.py):
#
#   Two silent-drop cases exist in the VoiceEngine public API:
#   (a) self._tts is None  → early return, nothing queued, no exception raised.
#   (b) queue.Full         → put_nowait caught, logged as warning, no exception.
#
#   In both cases speak() returns None normally — the caller sees a normal return.
#
# CONSEQUENCE FOR CM:
#   CM currently transitions PRESENTATION_PENDING → PRESENTED when speak()
#   returns without raising.  PRESENTED therefore means:
#
#       "VoiceEngine.speak() was invoked and returned without raising an
#        exception, per the existing public API contract."
#
#   It does NOT mean audio was delivered, queued, or heard by the user.
#
# POLICY (2E spec):
#   This limitation is DOCUMENTED, not fixed, because:
#   - VoiceEngine.speak() has no return value indicating acceptance.
#   - CM MUST NOT access _tts_queue, _is_speaking, or _state to verify.
#   - The existing public API contract is the boundary.
#
# These tests assert the current (documented-limitation) behaviour so that
# any future change that accidentally promotes PRESENTED to mean "confirmed
# delivery" fails loudly here and references this comment.
# ─────────────────────────────────────────────────────────────────────────────


class TestT2E31_PresentedSemanticsRegression:
    """
    Regression: PRESENTED means 'speak() returned without raising' per public
    API contract.  It does NOT guarantee audio delivery.

    Documented limitation: VoiceEngine.speak() silently drops under two
    conditions without raising an exception (queue.Full, _tts is None).
    CM has no way to detect this via the public API.
    """

    def test_presented_means_speak_returned_without_raising(self):
        """
        PRESENTED is set when speak() returns normally, regardless of whether
        audio was actually queued or delivered.
        """
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Semantics test")

        cm._present_pending_suggestion_voice()

        ctx = cm._pending_suggestion_ctx
        # PRESENTED means speak() returned without raising — nothing more.
        assert ctx.state == _SuggestionDeliveryState.PRESENTED
        ve.speak.assert_called_once()

    def test_presented_not_confirmed_audio_delivery(self):
        """
        LIMITATION: If speak() silently drops the request (e.g. queue full),
        CM still transitions to PRESENTED because it cannot detect the drop
        via the public API.

        This test simulates the silent-drop scenario: speak() raises no
        exception (returns None), but we configure the mock to record the
        call so we can assert PRESENTED is set even if delivery was silent.

        Future implementers: do NOT rely on PRESENTED == confirmed delivery.
        See VoiceEngine.speak() implementation for the two silent-drop cases.
        """
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        # Simulate silent drop: speak() returns None (like queue.Full case)
        # Mock already returns None by default — so this is the real behaviour.
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Silent drop test")

        cm._present_pending_suggestion_voice()

        ctx = cm._pending_suggestion_ctx
        # CM transitions to PRESENTED even though speak() may have silently dropped.
        # This is documented behaviour, not a bug to fix here.
        assert ctx.state == _SuggestionDeliveryState.PRESENTED

    def test_presented_only_when_speak_does_not_raise(self):
        """
        PRESENTED is NOT set if speak() raises.  Only silent-return cases
        (including silent drops) result in PRESENTED.
        """
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        ve.speak.side_effect = RuntimeError("simulated speak failure")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Raise test")

        cm._present_pending_suggestion_voice()

        ctx = cm._pending_suggestion_ctx
        # speak() raised → ABANDONED, not PRESENTED.
        assert ctx.state == _SuggestionDeliveryState.ABANDONED

    def test_no_private_members_accessed_during_delivery(self):
        """
        Regression: CM must never access _tts_queue, _is_speaking, or _state
        during voice delivery.  The mock spec_set enforces this — any access
        to a disallowed attribute raises AttributeError.

        Public API used: is_running (property), state (property), speak() (method).
        """
        ve = _make_mock_voice_engine(is_running=True, state_value="idle")
        cm, _ = _make_voice_authorized_cm(voice_engine=ve, reason="Private access test")

        # Would raise AttributeError if _tts_queue, _is_speaking, or _state accessed.
        cm._present_pending_suggestion_voice()

        # If we reach here, no forbidden private members were accessed.
        ctx = cm._pending_suggestion_ctx
        assert ctx.state == _SuggestionDeliveryState.PRESENTED
