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
