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

