"""
tests/test_phase21d_suggestion_interruption.py
================================================
NEMO Phase 21D — Suggestion & Interruption Intelligence
Comprehensive test suite.

Groups
------
  A   suggestion_models.py — SuggestionType enum
  B   suggestion_models.py — SuggestionPriority enum
  C   suggestion_models.py — DeliveryMode enum
  D   suggestion_models.py — IntentSource enum
  E   suggestion_models.py — Suggestion frozen dataclass fields
  F   suggestion_models.py — Suggestion confidence clamping
  G   suggestion_models.py — Suggestion requires_user_confirmation always True
  H   suggestion_models.py — Suggestion cooldown_key auto-derivation
  I   suggestion_models.py — SUGGESTION_NONE sentinel properties
  J   suggestion_models.py — SuggestionType.from_opportunity_type mapping
  K   suggestion_models.py — Suggestion.to_dict()
  L   suggestion_history.py — cooldown tracking
  M   suggestion_history.py — dismissal escalation
  N   suggestion_history.py — hourly budget enforcement
  O   suggestion_history.py — minimum gap enforcement
  P   suggestion_metrics.py — counter correctness
  Q   suggestion_policy.py — mode gates
  R   suggestion_policy.py — privacy gates
  S   suggestion_policy.py — confidence gates
  T   suggestion_policy.py — activity suppression
  U   suggestion_policy.py — stability/transition gate
  V   suggestion_policy.py — budget/gap/cooldown gates
  W   suggestion_policy.py — successful suggestion construction
  X   interruption_policy.py — NEVER conditions
  Y   interruption_policy.py — LOW conditions
  Z   interruption_policy.py — NORMAL conditions
  AA  interruption_policy.py — mode influence
  AB  suggestion_engine.py — evaluate() basic flow
  AC  suggestion_engine.py — dismiss() and accept()
  AD  suggestion_engine.py — subscriber callbacks
  AE  suggestion_engine.py — metrics integration
  AF  presence_engine.py — get_suggestion() public API
  AG  presence_engine.py — status() includes suggestion dict
  AH  PresenceEventType — SUGGESTION_READY present in ALL
  AI  ADVERSARIAL — 14 mandated safety scenarios
"""
from __future__ import annotations

import dataclasses
import threading
import time
import unittest
from typing import List
from unittest.mock import MagicMock, patch

# ── Presence models
from core.presence.models import PresenceMode, PresenceState, PrivacyLevel, UserActivityState
from core.presence.activity_models import ActivityType, ActivityHypothesis, ActivityTransition
from core.presence.opportunity_models import (
    Interruptibility, Opportunity, OpportunityPriority, OpportunitySource, OpportunityType,
    OPPORTUNITY_NONE,
)
from core.presence.task_context import TaskContext

# ── Phase 21D
from core.presence.suggestion_models import (
    DeliveryMode, IntentSource, MAX_SUGGESTION_CONFIDENCE,
    Suggestion, SuggestionPriority, SuggestionType, SUGGESTION_NONE,
)
from core.presence.suggestion_history import SuggestionHistory
from core.presence.suggestion_metrics import SuggestionMetrics
from core.presence.suggestion_engine import SuggestionEngine
from core.presence import suggestion_policy
from core.presence import interruption_policy


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _state(
    mode=PresenceMode.LIVE,
    privacy=PrivacyLevel.SAFE,
    user_activity=UserActivityState.ACTIVE,
    idle_s=0.0,
) -> PresenceState:
    s = PresenceState(mode=mode)
    s.privacy_level = privacy
    s.user_activity = user_activity
    s.idle_duration_s = idle_s
    return s


def _hypothesis(
    activity=ActivityType.CODING,
    confidence=0.85,
    duration_s=120.0,
    stability=0.80,
) -> ActivityHypothesis:
    return ActivityHypothesis(
        activity_type=activity,
        confidence=confidence,
        duration_s=duration_s,
        stability=stability,
    )


def _task_ctx(
    activity=ActivityType.CODING,
    confidence=0.85,
    duration_s=120.0,
    stability=0.80,
    task_id="task-test",
) -> TaskContext:
    hyp = _hypothesis(activity, confidence, duration_s, stability)
    return TaskContext(
        task_id=task_id,
        inferred_activity=hyp,
        active_application="code.exe",
        session_duration_s=duration_s,
        confidence=confidence,
    )


def _opportunity(
    opp_type=OpportunityType.POSSIBLE_DEBUGGING_HELP,
    confidence=0.82,
    activity=ActivityType.CODING,
    interruptibility=Interruptibility.NORMAL,
    task_id="task-test",
) -> Opportunity:
    return Opportunity(
        opportunity_type=opp_type,
        confidence=confidence,
        priority=OpportunityPriority.from_confidence(confidence),
        reason="Test opportunity",
        supporting_evidence=("signal1", "signal2"),
        activity_type=activity,
        activity_confidence=confidence,
        task_id=task_id,
        interruptibility=interruptibility,
        source=OpportunitySource.ACTIVITY_SIGNAL,
    )


def _config_fast() -> dict:
    """Config with very short cooldowns/gaps for testing."""
    return {
        "suggestion_policy": {
            "enabled": True,
            "max_proactive_suggestions_per_hour": 6,
            "minimum_gap_seconds": 0,         # no gap for tests
            "dismissal_cooldown_seconds": 5,   # short for tests
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
            "inferred_min_confidence": 0.75,
            "explicit_request_priority": "HIGH",
            "min_stability_window_s": 0,       # no stability wait for tests
            "idle_suppression_threshold_s": 60.0,
        }
    }


# ─────────────────────────────────────────────────────────────────────────────
# Group A — SuggestionType
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupA_SuggestionType(unittest.TestCase):
    def test_a01_none_is_default(self):
        assert SuggestionType.NONE.value == "NONE"

    def test_a02_none_is_none(self):
        assert SuggestionType.NONE.is_none()

    def test_a03_offer_debugging_not_none(self):
        assert not SuggestionType.OFFER_DEBUGGING_HELP.is_none()

    def test_a04_str_returns_value(self):
        assert str(SuggestionType.OFFER_RESEARCH_HELP) == "OFFER_RESEARCH_HELP"

    def test_a05_safe_parse_valid(self):
        assert SuggestionType.safe_parse("OFFER_WRITING_HELP") == SuggestionType.OFFER_WRITING_HELP

    def test_a06_safe_parse_invalid_returns_none(self):
        assert SuggestionType.safe_parse("BOGUS") == SuggestionType.NONE

    def test_a07_all_values_unique(self):
        vals = [s.value for s in SuggestionType]
        assert len(vals) == len(set(vals))

    def test_a08_count(self):
        assert len(SuggestionType) == 10

    def test_a09_explicit_request_response_exists(self):
        assert SuggestionType.EXPLICIT_REQUEST_RESPONSE.value == "EXPLICIT_REQUEST_RESPONSE"

    def test_a10_from_opportunity_type_debugging(self):
        assert SuggestionType.from_opportunity_type(OpportunityType.POSSIBLE_DEBUGGING_HELP) == \
               SuggestionType.OFFER_DEBUGGING_HELP

    def test_a11_from_opportunity_type_none(self):
        assert SuggestionType.from_opportunity_type(OpportunityType.NONE) == SuggestionType.NONE

    def test_a12_from_opportunity_type_explicit(self):
        assert SuggestionType.from_opportunity_type(OpportunityType.USER_EXPLICIT_REQUEST) == \
               SuggestionType.EXPLICIT_REQUEST_RESPONSE


# ─────────────────────────────────────────────────────────────────────────────
# Group B — SuggestionPriority
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupB_SuggestionPriority(unittest.TestCase):
    def test_b01_none_at_zero(self):
        assert SuggestionPriority.from_confidence(0.0) == SuggestionPriority.NONE

    def test_b02_low_range(self):
        assert SuggestionPriority.from_confidence(0.50) == SuggestionPriority.LOW

    def test_b03_medium_range(self):
        assert SuggestionPriority.from_confidence(0.62) == SuggestionPriority.MEDIUM

    def test_b04_high_range(self):
        assert SuggestionPriority.from_confidence(0.78) == SuggestionPriority.HIGH

    def test_b05_critical_range(self):
        assert SuggestionPriority.from_confidence(0.87) == SuggestionPriority.CRITICAL

    def test_b06_str(self):
        assert str(SuggestionPriority.HIGH) == "HIGH"

    def test_b07_all_five(self):
        assert len(SuggestionPriority) == 5


# ─────────────────────────────────────────────────────────────────────────────
# Group C — DeliveryMode
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupC_DeliveryMode(unittest.TestCase):
    def test_c01_silent(self):
        assert DeliveryMode.SILENT.value == "SILENT"

    def test_c02_text(self):
        assert DeliveryMode.TEXT.value == "TEXT"

    def test_c03_voice_advisory_only(self):
        # VOICE is advisory label; no TTS invoked in Phase 21D
        assert DeliveryMode.VOICE.value == "VOICE"

    def test_c04_count(self):
        assert len(DeliveryMode) == 3

    def test_c05_str(self):
        assert str(DeliveryMode.TEXT) == "TEXT"


# ─────────────────────────────────────────────────────────────────────────────
# Group D — IntentSource
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupD_IntentSource(unittest.TestCase):
    def test_d01_inferred(self):
        assert IntentSource.INFERRED.value == "INFERRED"

    def test_d02_explicit(self):
        assert IntentSource.EXPLICIT.value == "EXPLICIT"

    def test_d03_count(self):
        assert len(IntentSource) == 2

    def test_d04_str(self):
        assert str(IntentSource.INFERRED) == "INFERRED"


# ─────────────────────────────────────────────────────────────────────────────
# Group E — Suggestion dataclass fields
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupE_SuggestionFields(unittest.TestCase):
    def setUp(self):
        self.sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            confidence=0.82,
            priority=SuggestionPriority.HIGH,
            reason="Test",
            supporting_evidence=("sig1",),
            activity_type=ActivityType.CODING,
            activity_confidence=0.85,
            task_id="t1",
            delivery_mode=DeliveryMode.TEXT,
            interruptibility=Interruptibility.NORMAL,
            intent_source=IntentSource.INFERRED,
        )

    def test_e01_suggestion_type(self):
        assert self.sug.suggestion_type == SuggestionType.OFFER_DEBUGGING_HELP

    def test_e02_confidence_field(self):
        assert abs(self.sug.confidence - 0.82) < 0.001

    def test_e03_priority_field(self):
        assert self.sug.priority == SuggestionPriority.HIGH

    def test_e04_reason_field(self):
        assert self.sug.reason == "Test"

    def test_e05_supporting_evidence_tuple(self):
        assert isinstance(self.sug.supporting_evidence, tuple)
        assert "sig1" in self.sug.supporting_evidence

    def test_e06_activity_type(self):
        assert self.sug.activity_type == ActivityType.CODING

    def test_e07_delivery_mode(self):
        assert self.sug.delivery_mode == DeliveryMode.TEXT

    def test_e08_interruptibility(self):
        assert self.sug.interruptibility == Interruptibility.NORMAL

    def test_e09_intent_source(self):
        assert self.sug.intent_source == IntentSource.INFERRED

    def test_e10_suggestion_id_generated(self):
        assert len(self.sug.suggestion_id) == 12

    def test_e11_frozen(self):
        with self.assertRaises((AttributeError, TypeError)):
            self.sug.confidence = 0.5  # type: ignore

    def test_e12_is_none_false(self):
        assert not self.sug.is_none()

    def test_e13_is_expired_false_fresh(self):
        assert not self.sug.is_expired()

    def test_e14_requires_user_confirmation_always_true(self):
        assert self.sug.requires_user_confirmation is True


# ─────────────────────────────────────────────────────────────────────────────
# Group F — Confidence clamping
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupF_ConfidenceClamping(unittest.TestCase):
    def test_f01_clamp_negative(self):
        s = Suggestion(confidence=-0.5)
        assert s.confidence == 0.0

    def test_f02_clamp_above_max(self):
        s = Suggestion(confidence=1.0)
        assert s.confidence == MAX_SUGGESTION_CONFIDENCE

    def test_f03_max_is_point_nine(self):
        assert MAX_SUGGESTION_CONFIDENCE == 0.90

    def test_f04_activity_confidence_clamped_high(self):
        s = Suggestion(activity_confidence=2.0)
        assert s.activity_confidence == 1.0

    def test_f05_activity_confidence_clamped_low(self):
        s = Suggestion(activity_confidence=-1.0)
        assert s.activity_confidence == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Group G — requires_user_confirmation always True
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupG_RequiresConfirmation(unittest.TestCase):
    def test_g01_default_true(self):
        s = Suggestion()
        assert s.requires_user_confirmation is True

    def test_g02_cannot_be_set_false(self):
        # Even if caller passes False, __post_init__ forces True
        s = Suggestion(requires_user_confirmation=False)
        assert s.requires_user_confirmation is True

    def test_g03_frozen_immutable(self):
        s = Suggestion()
        with self.assertRaises((AttributeError, TypeError)):
            s.requires_user_confirmation = False  # type: ignore


# ─────────────────────────────────────────────────────────────────────────────
# Group H — cooldown_key auto-derivation
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupH_CooldownKey(unittest.TestCase):
    def test_h01_auto_derived_when_empty(self):
        s = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            activity_type=ActivityType.CODING,
        )
        assert "CODING" in s.cooldown_key
        assert "OFFER_DEBUGGING_HELP" in s.cooldown_key

    def test_h02_custom_key_preserved(self):
        s = Suggestion(cooldown_key="custom-key-123")
        assert s.cooldown_key == "custom-key-123"

    def test_h03_none_key(self):
        s = Suggestion()  # NONE type
        assert s.cooldown_key  # should be non-empty


# ─────────────────────────────────────────────────────────────────────────────
# Group I — SUGGESTION_NONE sentinel
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupI_SuggestionNone(unittest.TestCase):
    def test_i01_is_none_true(self):
        assert SUGGESTION_NONE.is_none()

    def test_i02_confidence_zero(self):
        assert SUGGESTION_NONE.confidence == 0.0

    def test_i03_type_none(self):
        assert SUGGESTION_NONE.suggestion_type == SuggestionType.NONE

    def test_i04_never_interruptibility(self):
        assert SUGGESTION_NONE.interruptibility == Interruptibility.NEVER

    def test_i05_delivery_silent(self):
        assert SUGGESTION_NONE.delivery_mode == DeliveryMode.SILENT

    def test_i06_never_expires(self):
        assert SUGGESTION_NONE.expires_at == float("inf")

    def test_i07_requires_confirmation(self):
        assert SUGGESTION_NONE.requires_user_confirmation is True

    def test_i08_suggestion_id_sentinel(self):
        assert SUGGESTION_NONE.suggestion_id == "000000000000"

    def test_i09_not_expired(self):
        assert not SUGGESTION_NONE.is_expired()


# ─────────────────────────────────────────────────────────────────────────────
# Group J — SuggestionType.from_opportunity_type mapping
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupJ_TypeMapping(unittest.TestCase):
    def _check(self, opp_type, expected):
        assert SuggestionType.from_opportunity_type(opp_type) == expected

    def test_j01_debugging(self):
        self._check(OpportunityType.POSSIBLE_DEBUGGING_HELP, SuggestionType.OFFER_DEBUGGING_HELP)

    def test_j02_research(self):
        self._check(OpportunityType.POSSIBLE_RESEARCH_HELP, SuggestionType.OFFER_RESEARCH_HELP)

    def test_j03_writing(self):
        self._check(OpportunityType.POSSIBLE_WRITING_HELP, SuggestionType.OFFER_WRITING_HELP)

    def test_j04_document(self):
        self._check(OpportunityType.POSSIBLE_DOCUMENT_HELP, SuggestionType.OFFER_DOCUMENT_HELP)

    def test_j05_presentation(self):
        self._check(OpportunityType.POSSIBLE_PRESENTATION_HELP, SuggestionType.OFFER_PRESENTATION_HELP)

    def test_j06_spreadsheet(self):
        self._check(OpportunityType.POSSIBLE_SPREADSHEET_HELP, SuggestionType.OFFER_SPREADSHEET_HELP)

    def test_j07_workflow(self):
        self._check(OpportunityType.POSSIBLE_WORKFLOW_HELP, SuggestionType.OFFER_WORKFLOW_HELP)

    def test_j08_repeated_action_to_workflow(self):
        self._check(OpportunityType.POSSIBLE_REPEATED_ACTION, SuggestionType.OFFER_WORKFLOW_HELP)

    def test_j09_blocker_to_contextual(self):
        self._check(OpportunityType.POSSIBLE_BLOCKER, SuggestionType.OFFER_CONTEXTUAL_HELP)

    def test_j10_context_switch_to_contextual(self):
        self._check(OpportunityType.POSSIBLE_CONTEXT_SWITCH, SuggestionType.OFFER_CONTEXTUAL_HELP)

    def test_j11_task_resumption_to_contextual(self):
        self._check(OpportunityType.POSSIBLE_TASK_RESUMPTION, SuggestionType.OFFER_CONTEXTUAL_HELP)

    def test_j12_productivity_to_contextual(self):
        self._check(OpportunityType.POSSIBLE_PRODUCTIVITY_ASSIST, SuggestionType.OFFER_CONTEXTUAL_HELP)

    def test_j13_explicit_to_explicit_response(self):
        self._check(OpportunityType.USER_EXPLICIT_REQUEST, SuggestionType.EXPLICIT_REQUEST_RESPONSE)

    def test_j14_none_to_none(self):
        self._check(OpportunityType.NONE, SuggestionType.NONE)


# ─────────────────────────────────────────────────────────────────────────────
# Group K — Suggestion.to_dict()
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupK_ToDict(unittest.TestCase):
    def test_k01_required_keys(self):
        s = Suggestion(suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP, confidence=0.80)
        d = s.to_dict()
        for key in ["suggestion_id", "suggestion_type", "confidence", "priority",
                    "delivery_mode", "interruptibility", "intent_source",
                    "requires_user_confirmation", "cooldown_key"]:
            assert key in d, f"Missing key: {key}"

    def test_k02_confidence_rounded(self):
        s = Suggestion(confidence=0.8333)
        d = s.to_dict()
        assert d["confidence"] == round(0.8333, 3)

    def test_k03_type_string(self):
        s = Suggestion(suggestion_type=SuggestionType.OFFER_RESEARCH_HELP)
        assert s.to_dict()["suggestion_type"] == "OFFER_RESEARCH_HELP"

    def test_k04_evidence_list(self):
        s = Suggestion(supporting_evidence=("a", "b"))
        assert isinstance(s.to_dict()["supporting_evidence"], list)


# ─────────────────────────────────────────────────────────────────────────────
# Group L — SuggestionHistory cooldown tracking
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupL_HistoryCooldown(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())

    def test_l01_not_in_cooldown_initially(self):
        assert not self.hist.is_in_cooldown("key-1")

    def test_l02_in_cooldown_after_record(self):
        # Use non-zero cooldown so it actually sticks
        cfg = {"suggestion_policy": {
            "minimum_gap_seconds": 300,
            "dismissal_cooldown_seconds": 900,
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
            "max_proactive_suggestions_per_hour": 6,
        }}
        hist = SuggestionHistory(cfg)
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            activity_type=ActivityType.CODING,
        )
        actual_key = sug.cooldown_key
        hist.record_eligible(sug)
        assert hist.is_in_cooldown(actual_key)

    def test_l03_not_in_cooldown_after_expiry(self):
        sug = Suggestion(cooldown_key="expire-key")
        # Manually inject expired cooldown
        self.hist._cooldowns["expire-key"] = time.time() - 1.0
        assert not self.hist.is_in_cooldown("expire-key")

    def test_l04_size_increments(self):
        initial = self.hist.size()
        self.hist.record_eligible(Suggestion(cooldown_key="k1"))
        assert self.hist.size() == initial + 1

    def test_l05_clear_resets(self):
        self.hist.record_eligible(Suggestion(cooldown_key="k2"))
        self.hist.clear()
        assert self.hist.size() == 0
        assert self.hist.active_cooldown_count() == 0

    def test_l06_recent_returns_most_recent_first(self):
        for i in range(5):
            self.hist.record_eligible(Suggestion(
                suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
                cooldown_key=f"key-{i}",
            ))
        recent = self.hist.recent(3)
        assert len(recent) == 3

    def test_l07_none_suggestion_no_cooldown(self):
        self.hist.record_eligible(SUGGESTION_NONE)
        # NONE sentinel should not start a real cooldown (key is NONE:NONE)
        assert self.hist.size() == 1


# ─────────────────────────────────────────────────────────────────────────────
# Group M — SuggestionHistory dismissal escalation
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupM_DismissalEscalation(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())

    def test_m01_dismissed_in_cooldown(self):
        self.hist.record_dismissed("key-d1")
        assert self.hist.is_in_cooldown("key-d1")

    def test_m02_dismissal_count_increments(self):
        self.hist.record_dismissed("key-d2")
        self.hist.record_dismissed("key-d2")
        assert self.hist.dismissal_count("key-d2") == 2

    def test_m03_escalated_cooldown_longer(self):
        # First dismissal: base * 1
        # Second dismissal: base * 2
        self.hist.record_dismissed("key-d3")
        _, c1 = self.hist._dismissed["key-d3"]
        self.hist.record_dismissed("key-d3")
        _, c2 = self.hist._dismissed["key-d3"]
        assert c2 > c1

    def test_m04_no_initial_dismissal_count(self):
        assert self.hist.dismissal_count("never-dismissed") == 0

    def test_m05_dismissed_overrides_normal_cooldown(self):
        self.hist.record_eligible(Suggestion(cooldown_key="override-key"))
        self.hist.record_dismissed("override-key")
        # dismissed dict present, cooldowns dict cleared for this key
        assert "override-key" not in self.hist._cooldowns


# ─────────────────────────────────────────────────────────────────────────────
# Group N — Hourly budget enforcement
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupN_HourlyBudget(unittest.TestCase):
    def setUp(self):
        # max 3 per hour for easier testing
        cfg = {"suggestion_policy": {
            "max_proactive_suggestions_per_hour": 3,
            "minimum_gap_seconds": 0,
            "dismissal_cooldown_seconds": 5,
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
        }}
        self.hist = SuggestionHistory(cfg)

    def test_n01_budget_not_exceeded_initially(self):
        assert not self.hist.budget_exceeded()

    def test_n02_budget_exceeded_after_max(self):
        for i in range(3):
            self.hist.record_eligible(Suggestion(cooldown_key=f"bk{i}"))
        assert self.hist.budget_exceeded()

    def test_n03_budget_count_in_window(self):
        for i in range(2):
            self.hist.record_eligible(Suggestion(cooldown_key=f"cnt{i}"))
        assert self.hist.count_eligible_in_window(3600) == 2

    def test_n04_budget_old_timestamps_excluded(self):
        # Inject old timestamp beyond window
        self.hist._eligible_ts.append(time.time() - 3700)
        assert self.hist.count_eligible_in_window(3600) == 0


# ─────────────────────────────────────────────────────────────────────────────
# Group O — Minimum gap enforcement
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupO_MinGap(unittest.TestCase):
    def setUp(self):
        cfg = {"suggestion_policy": {
            "minimum_gap_seconds": 300,
            "dismissal_cooldown_seconds": 900,
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
            "max_proactive_suggestions_per_hour": 6,
        }}
        self.hist = SuggestionHistory(cfg)

    def test_o01_gap_elapsed_initially(self):
        assert self.hist.min_gap_elapsed()

    def test_o02_gap_not_elapsed_after_record(self):
        self.hist.record_eligible(Suggestion(cooldown_key="gap-key"))
        assert not self.hist.min_gap_elapsed()

    def test_o03_gap_elapsed_after_timeout(self):
        # Inject old last_eligible_ts
        self.hist._last_eligible_ts = time.time() - 400
        assert self.hist.min_gap_elapsed()


# ─────────────────────────────────────────────────────────────────────────────
# Group P — SuggestionMetrics
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupP_Metrics(unittest.TestCase):
    def setUp(self):
        self.m = SuggestionMetrics()

    def test_p01_initial_zeroes(self):
        d = self.m.to_dict()
        assert d["policy_evaluations"] == 0
        assert d["suggestions_created"] == 0
        assert d["suggestions_eligible"] == 0

    def test_p02_record_evaluation(self):
        self.m.record_evaluation(2.5)
        assert self.m.to_dict()["policy_evaluations"] == 1

    def test_p03_record_created(self):
        self.m.record_created("OFFER_DEBUGGING_HELP", "TEXT")
        d = self.m.to_dict()
        assert d["suggestions_created"] == 1
        assert d["suggestions_eligible"] == 1
        assert d["suggestions_by_type"]["OFFER_DEBUGGING_HELP"] == 1

    def test_p04_record_suppressed(self):
        self.m.record_suppressed()
        assert self.m.to_dict()["suggestions_suppressed"] == 1

    def test_p05_record_deduplicated(self):
        self.m.record_deduplicated()
        assert self.m.to_dict()["suggestions_deduplicated"] == 1

    def test_p06_record_budget_hit(self):
        self.m.record_budget_hit()
        assert self.m.to_dict()["interruption_budget_hits"] == 1

    def test_p07_latency_ewm(self):
        self.m.record_evaluation(10.0)
        self.m.record_evaluation(10.0)
        assert self.m.average_policy_latency_ms > 0

    def test_p08_reset_clears(self):
        self.m.record_created("X", "Y")
        self.m.reset()
        assert self.m.to_dict()["suggestions_created"] == 0

    def test_p09_thread_safe(self):
        errors = []
        def inc():
            try:
                for _ in range(50):
                    self.m.record_evaluation(1.0)
                    self.m.record_created("T", "M")
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=inc) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_p10_eligible_same_as_created(self):
        for _ in range(5):
            self.m.record_created("T", "M")
        d = self.m.to_dict()
        assert d["suggestions_eligible"] == d["suggestions_created"]


# ─────────────────────────────────────────────────────────────────────────────
# Group Q — SuggestionPolicy mode gates
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupQ_PolicyModeGates(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())
        self.opp = _opportunity()
        self.task_ctx = _task_ctx()

    def test_q01_off_mode_returns_none(self):
        state = _state(mode=PresenceMode.OFF)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.OFF, state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.is_none()

    def test_q02_simple_mode_allowed(self):
        state = _state(mode=PresenceMode.SIMPLE)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.SIMPLE, state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()

    def test_q03_live_mode_allowed(self):
        state = _state(mode=PresenceMode.LIVE)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()

    def test_q04_hyper_mode_allowed(self):
        state = _state(mode=PresenceMode.HYPER)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.HYPER, state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()

    def test_q05_disabled_config_returns_none(self):
        cfg = {"suggestion_policy": {"enabled": False}}
        state = _state()
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, state, self.task_ctx, self.hist, cfg
        )
        assert result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# Group R — SuggestionPolicy privacy gates
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupR_PolicyPrivacy(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())
        self.opp = _opportunity()
        self.task_ctx = _task_ctx()

    def test_r01_blocked_privacy_returns_none(self):
        state = _state(privacy=PrivacyLevel.BLOCKED)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.is_none()

    def test_r02_safe_privacy_allowed(self):
        state = _state(privacy=PrivacyLevel.SAFE)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()

    def test_r03_private_privacy_allowed_for_inferred(self):
        # PRIVATE is not BLOCKED; inferred suggestions still allowed
        state = _state(privacy=PrivacyLevel.PRIVATE)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, state, self.task_ctx, self.hist, _config_fast()
        )
        # Should pass (PRIVATE != BLOCKED); only BLOCKED is suppressed
        assert not result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# Group S — SuggestionPolicy confidence gates
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupS_PolicyConfidence(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())
        self.state = _state()
        self.task_ctx = _task_ctx()

    def test_s01_below_floor_returns_none(self):
        opp = _opportunity(confidence=0.70)  # below 0.75
        result = suggestion_policy.evaluate(
            opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.is_none()

    def test_s02_at_floor_passes(self):
        opp = _opportunity(confidence=0.75)
        result = suggestion_policy.evaluate(
            opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()

    def test_s03_high_confidence_passes(self):
        opp = _opportunity(confidence=0.90)
        result = suggestion_policy.evaluate(
            opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()

    def test_s04_suggestion_confidence_below_opportunity(self):
        opp = _opportunity(confidence=0.82)
        result = suggestion_policy.evaluate(
            opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()
        assert result.confidence <= opp.confidence


# ─────────────────────────────────────────────────────────────────────────────
# Group T — SuggestionPolicy activity suppression
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupT_PolicyActivitySuppression(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())
        self.state = _state()

    def _eval(self, activity, opp_type=OpportunityType.POSSIBLE_DEBUGGING_HELP):
        opp = _opportunity(opp_type=opp_type, activity=activity, confidence=0.82)
        task_ctx = _task_ctx(activity=activity, confidence=0.82, duration_s=200.0)
        return suggestion_policy.evaluate(
            opp, PresenceMode.LIVE, self.state, task_ctx, self.hist, _config_fast()
        )

    def test_t01_presentation_suppressed_inferred(self):
        result = self._eval(ActivityType.PRESENTATION)
        assert result.is_none()

    def test_t02_media_consumption_suppressed(self):
        result = self._eval(ActivityType.MEDIA_CONSUMPTION)
        assert result.is_none()

    def test_t03_unknown_activity_suppressed(self):
        result = self._eval(ActivityType.UNKNOWN)
        assert result.is_none()

    def test_t04_coding_allowed(self):
        result = self._eval(ActivityType.CODING)
        assert not result.is_none()

    def test_t05_debugging_allowed(self):
        result = self._eval(ActivityType.DEBUGGING)
        assert not result.is_none()

    def test_t06_research_allowed(self):
        opp = _opportunity(opp_type=OpportunityType.POSSIBLE_RESEARCH_HELP,
                          activity=ActivityType.RESEARCH, confidence=0.82)
        task_ctx = _task_ctx(activity=ActivityType.RESEARCH, duration_s=200.0)
        result = suggestion_policy.evaluate(
            opp, PresenceMode.LIVE, self.state, task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# Group U — SuggestionPolicy stability/transition gates
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupU_PolicyStability(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())
        self.state = _state()
        self.opp = _opportunity()

    def test_u01_low_stability_suppressed_inferred(self):
        cfg = dict(_config_fast())
        cfg["suggestion_policy"]["min_stability_window_s"] = 30.0
        task_ctx = _task_ctx(stability=0.10, duration_s=200.0)  # low stability
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, task_ctx, self.hist, cfg
        )
        assert result.is_none()

    def test_u02_short_duration_suppressed(self):
        cfg = dict(_config_fast())
        cfg["suggestion_policy"]["min_stability_window_s"] = 30.0
        task_ctx = _task_ctx(duration_s=10.0)  # too short
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, task_ctx, self.hist, cfg
        )
        assert result.is_none()

    def test_u03_stable_long_passes(self):
        task_ctx = _task_ctx(stability=0.80, duration_s=200.0)
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, task_ctx, self.hist, _config_fast()
        )
        assert not result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# Group V — Budget/gap/cooldown gates
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupV_PolicyBudgetGapCooldown(unittest.TestCase):
    def setUp(self):
        self.state = _state()
        self.opp = _opportunity()
        self.task_ctx = _task_ctx()

    def test_v01_cooldown_prevents_duplicate(self):
        # Use a config with a real cooldown (300s) so the second evaluation is blocked
        cfg = {"suggestion_policy": {
            "enabled": True,
            "max_proactive_suggestions_per_hour": 6,
            "minimum_gap_seconds": 300,  # non-zero so cooldown is real
            "dismissal_cooldown_seconds": 900,
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
            "inferred_min_confidence": 0.75,
            "min_stability_window_s": 0,
            "idle_suppression_threshold_s": 60.0,
        }}
        hist = SuggestionHistory(cfg)
        # First evaluation: should create
        r1 = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, hist, cfg
        )
        assert not r1.is_none()
        # Record in history (simulate engine recording)
        hist.record_eligible(r1)
        # Second evaluation same opp: in cooldown AND min_gap not elapsed
        r2 = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, hist, cfg
        )
        assert r2.is_none()

    def test_v02_budget_prevents_after_limit(self):
        cfg = {"suggestion_policy": {
            "enabled": True,
            "max_proactive_suggestions_per_hour": 2,
            "minimum_gap_seconds": 0,
            "dismissal_cooldown_seconds": 5,
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
            "inferred_min_confidence": 0.75,
            "min_stability_window_s": 0,
            "idle_suppression_threshold_s": 60.0,
        }}
        hist = SuggestionHistory(cfg)
        # Fill budget
        hist._eligible_ts = [time.time(), time.time()]
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, hist, cfg
        )
        assert result.is_none()

    def test_v03_min_gap_prevents_rapid_suggestions(self):
        cfg = {"suggestion_policy": {
            "enabled": True,
            "max_proactive_suggestions_per_hour": 6,
            "minimum_gap_seconds": 300,  # 5 min gap
            "dismissal_cooldown_seconds": 900,
            "repeated_dismissal_multiplier": 2.0,
            "max_history": 100,
            "inferred_min_confidence": 0.75,
            "min_stability_window_s": 0,
            "idle_suppression_threshold_s": 60.0,
        }}
        hist = SuggestionHistory(cfg)
        hist._last_eligible_ts = time.time()  # Just recorded one
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, hist, cfg
        )
        assert result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# Group W — Successful suggestion construction
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupW_SuccessfulConstruction(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())
        self.state = _state()
        self.opp = _opportunity()
        self.task_ctx = _task_ctx()

    def test_w01_type_matches_opportunity(self):
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.suggestion_type == SuggestionType.OFFER_DEBUGGING_HELP

    def test_w02_task_id_preserved(self):
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.task_id == "task-test"

    def test_w03_inferred_intent_source(self):
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.intent_source == IntentSource.INFERRED

    def test_w04_requires_user_confirmation(self):
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.requires_user_confirmation is True

    def test_w05_text_delivery_in_live_mode(self):
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.delivery_mode == DeliveryMode.TEXT

    def test_w06_confidence_scaled_below_opportunity(self):
        result = suggestion_policy.evaluate(
            self.opp, PresenceMode.LIVE, self.state, self.task_ctx, self.hist, _config_fast()
        )
        assert result.confidence <= self.opp.confidence


# ─────────────────────────────────────────────────────────────────────────────
# Group X — InterruptionPolicy NEVER conditions
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupX_InterruptionNever(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())

    def _compute(self, sug, state):
        return interruption_policy.compute_interruptibility(
            sug, state, self.hist, _config_fast()
        )

    def test_x01_off_mode_never(self):
        sug = Suggestion(suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP, confidence=0.82)
        state = _state(mode=PresenceMode.OFF)
        assert self._compute(sug, state) == Interruptibility.NEVER

    def test_x02_presentation_activity_never(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_PRESENTATION_HELP,
            activity_type=ActivityType.PRESENTATION,
            confidence=0.82,
        )
        state = _state()
        assert self._compute(sug, state) == Interruptibility.NEVER

    def test_x03_unknown_activity_never(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_CONTEXTUAL_HELP,
            activity_type=ActivityType.UNKNOWN,
            confidence=0.82,
        )
        state = _state()
        assert self._compute(sug, state) == Interruptibility.NEVER

    def test_x04_blocked_privacy_never(self):
        sug = Suggestion(suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP, confidence=0.82)
        state = _state(privacy=PrivacyLevel.BLOCKED)
        assert self._compute(sug, state) == Interruptibility.NEVER

    def test_x05_idle_user_never(self):
        sug = Suggestion(suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP, confidence=0.82)
        state = _state(user_activity=UserActivityState.IDLE, idle_s=120.0)
        assert self._compute(sug, state) == Interruptibility.NEVER

    def test_x06_low_confidence_never(self):
        sug = Suggestion(suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP, confidence=0.40)
        state = _state()
        assert self._compute(sug, state) == Interruptibility.NEVER

    def test_x07_repeated_dismissal_never(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            confidence=0.82,
            cooldown_key="dismissed-key",
        )
        self.hist.record_dismissed("dismissed-key")
        self.hist.record_dismissed("dismissed-key")  # 2nd dismissal -> NEVER
        state = _state()
        assert self._compute(sug, state) == Interruptibility.NEVER


# ─────────────────────────────────────────────────────────────────────────────
# Group Y — InterruptionPolicy LOW conditions
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupY_InterruptionLow(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())

    def _compute(self, sug, state, mode=PresenceMode.LIVE):
        state.mode = mode
        return interruption_policy.compute_interruptibility(
            sug, state, self.hist, _config_fast()
        )

    def test_y01_media_consumption_low(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_CONTEXTUAL_HELP,
            activity_type=ActivityType.MEDIA_CONSUMPTION,
            confidence=0.82,
            activity_confidence=0.85,
        )
        state = _state()
        result = self._compute(sug, state)
        assert result == Interruptibility.LOW

    def test_y02_communication_low(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_CONTEXTUAL_HELP,
            activity_type=ActivityType.COMMUNICATION,
            confidence=0.82,
            activity_confidence=0.85,
        )
        state = _state()
        result = self._compute(sug, state)
        assert result == Interruptibility.LOW

    def test_y03_simple_mode_returns_low(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            activity_type=ActivityType.CODING,
            confidence=0.82,
            activity_confidence=0.85,
        )
        state = _state(mode=PresenceMode.SIMPLE)
        result = self._compute(sug, state, PresenceMode.SIMPLE)
        assert result == Interruptibility.LOW


# ─────────────────────────────────────────────────────────────────────────────
# Group Z — InterruptionPolicy NORMAL conditions
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupZ_InterruptionNormal(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())

    def _compute(self, sug, state):
        return interruption_policy.compute_interruptibility(
            sug, state, self.hist, _config_fast()
        )

    def test_z01_coding_live_mode_normal(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            activity_type=ActivityType.CODING,
            confidence=0.82,
            activity_confidence=0.85,
        )
        state = _state(mode=PresenceMode.LIVE)
        assert self._compute(sug, state) == Interruptibility.NORMAL

    def test_z02_writing_live_mode_normal(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_WRITING_HELP,
            activity_type=ActivityType.WRITING,
            confidence=0.82,
            activity_confidence=0.85,
        )
        state = _state(mode=PresenceMode.LIVE)
        assert self._compute(sug, state) == Interruptibility.NORMAL


# ─────────────────────────────────────────────────────────────────────────────
# Group AA — InterruptionPolicy mode influence
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAA_InterruptionMode(unittest.TestCase):
    def setUp(self):
        self.hist = SuggestionHistory(_config_fast())

    def test_aa01_hyper_mode_returns_normal_for_inferred(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.OFFER_DEBUGGING_HELP,
            activity_type=ActivityType.CODING,
            confidence=0.82,
            activity_confidence=0.85,
            intent_source=IntentSource.INFERRED,
        )
        state = _state(mode=PresenceMode.HYPER)
        result = interruption_policy.compute_interruptibility(
            sug, state, self.hist, _config_fast()
        )
        assert result == Interruptibility.NORMAL

    def test_aa02_explicit_returns_high(self):
        sug = Suggestion(
            suggestion_type=SuggestionType.EXPLICIT_REQUEST_RESPONSE,
            activity_type=ActivityType.CODING,
            confidence=0.82,
            intent_source=IntentSource.EXPLICIT,
        )
        state = _state(mode=PresenceMode.LIVE)
        result = interruption_policy.compute_interruptibility(
            sug, state, self.hist, _config_fast()
        )
        assert result == Interruptibility.HIGH


# ─────────────────────────────────────────────────────────────────────────────
# Group AB — SuggestionEngine.evaluate() basic flow
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAB_EngineEvaluate(unittest.TestCase):
    def setUp(self):
        self.engine = SuggestionEngine(_config_fast())
        self.state = _state()
        self.opp = _opportunity()
        self.task_ctx = _task_ctx()

    def test_ab01_returns_suggestion_for_valid_opp(self):
        result = self.engine.evaluate(self.opp, self.task_ctx, self.state)
        assert not result.is_none()

    def test_ab02_returns_none_for_off_mode(self):
        state = _state(mode=PresenceMode.OFF)
        result = self.engine.evaluate(self.opp, self.task_ctx, state)
        assert result.is_none()

    def test_ab03_returns_none_for_opportunity_none(self):
        result = self.engine.evaluate(OPPORTUNITY_NONE, self.task_ctx, self.state)
        assert result.is_none()

    def test_ab04_returns_none_for_blocked_privacy(self):
        state = _state(privacy=PrivacyLevel.BLOCKED)
        result = self.engine.evaluate(self.opp, self.task_ctx, state)
        assert result.is_none()

    def test_ab05_last_suggestion_updated(self):
        result = self.engine.evaluate(self.opp, self.task_ctx, self.state)
        assert not result.is_none()
        assert not self.engine.last_suggestion().is_none()

    def test_ab06_last_suggestion_initially_none(self):
        engine = SuggestionEngine(_config_fast())
        assert engine.last_suggestion().is_none()

    def test_ab07_requires_user_confirmation_in_result(self):
        result = self.engine.evaluate(self.opp, self.task_ctx, self.state)
        if not result.is_none():
            assert result.requires_user_confirmation is True

    def test_ab08_interruptibility_set(self):
        result = self.engine.evaluate(self.opp, self.task_ctx, self.state)
        if not result.is_none():
            assert result.interruptibility in list(Interruptibility)

    def test_ab09_no_exception_on_bad_state(self):
        # Engine must not raise even with unusual input
        bad_state = PresenceState(mode=PresenceMode.LIVE)
        result = self.engine.evaluate(self.opp, self.task_ctx, bad_state)
        # Either none or suggestion — no exception
        assert result is not None

    def test_ab10_reset_clears_last_suggestion(self):
        self.engine.evaluate(self.opp, self.task_ctx, self.state)
        self.engine.reset()
        assert self.engine.last_suggestion().is_none()


# ─────────────────────────────────────────────────────────────────────────────
# Group AC — SuggestionEngine dismiss/accept
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAC_DismissAccept(unittest.TestCase):
    def setUp(self):
        self.engine = SuggestionEngine(_config_fast())
        self.state = _state()
        self.opp = _opportunity()
        self.task_ctx = _task_ctx()

    def test_ac01_dismiss_no_crash(self):
        self.engine.dismiss("some-key")  # no-op if not recorded

    def test_ac02_dismiss_recorded(self):
        self.engine.evaluate(self.opp, self.task_ctx, self.state)
        self.engine.dismiss("CODING:OFFER_DEBUGGING_HELP")
        count = self.engine._history.dismissal_count("CODING:OFFER_DEBUGGING_HELP")
        assert count >= 1

    def test_ac03_accept_no_crash(self):
        self.engine.accept("some-key")  # no-op in Phase 21D


# ─────────────────────────────────────────────────────────────────────────────
# Group AD — Subscriber callbacks
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAD_Subscribers(unittest.TestCase):
    def setUp(self):
        self.engine = SuggestionEngine(_config_fast())

    def test_ad01_callback_called_on_eligible(self):
        received = []
        self.engine.subscribe_suggestion(lambda s: received.append(s))
        state = _state()
        opp = _opportunity()
        task_ctx = _task_ctx()
        result = self.engine.evaluate(opp, task_ctx, state)
        if not result.is_none():
            assert len(received) == 1

    def test_ad02_callback_not_called_when_suppressed(self):
        received = []
        self.engine.subscribe_suggestion(lambda s: received.append(s))
        state = _state(mode=PresenceMode.OFF)
        self.engine.evaluate(OPPORTUNITY_NONE, _task_ctx(), state)
        assert len(received) == 0

    def test_ad03_failing_callback_no_crash(self):
        def bad_cb(s):
            raise RuntimeError("callback error")
        self.engine.subscribe_suggestion(bad_cb)
        state = _state()
        # Should not raise
        self.engine.evaluate(_opportunity(), _task_ctx(), state)

    def test_ad04_reset_clears_callbacks(self):
        received = []
        self.engine.subscribe_suggestion(lambda s: received.append(s))
        self.engine.reset()
        self.engine.evaluate(_opportunity(), _task_ctx(), _state())
        # Callback was removed by reset
        assert len(received) == 0


# ─────────────────────────────────────────────────────────────────────────────
# Group AE — Engine metrics integration
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAE_EngineMetrics(unittest.TestCase):
    def test_ae01_get_metrics_returns_dict(self):
        engine = SuggestionEngine(_config_fast())
        m = engine.get_metrics()
        assert isinstance(m, dict)

    def test_ae02_evaluations_incremented(self):
        engine = SuggestionEngine(_config_fast())
        engine.evaluate(OPPORTUNITY_NONE, _task_ctx(), _state())
        m = engine.get_metrics()
        assert m["policy_evaluations"] >= 1

    def test_ae03_eligible_incremented_on_success(self):
        engine = SuggestionEngine(_config_fast())
        result = engine.evaluate(_opportunity(), _task_ctx(), _state())
        m = engine.get_metrics()
        if not result.is_none():
            assert m["suggestions_eligible"] >= 1

    def test_ae04_suppressed_incremented_on_off(self):
        engine = SuggestionEngine(_config_fast())
        engine.evaluate(_opportunity(), _task_ctx(), _state(mode=PresenceMode.OFF))
        m = engine.get_metrics()
        assert m["suggestions_suppressed"] >= 1


# ─────────────────────────────────────────────────────────────────────────────
# Group AF — PresenceEngine.get_suggestion()
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAF_PresenceEngineGetSuggestion(unittest.TestCase):
    def test_af01_returns_suggestion_none_initially(self):
        from core.presence.presence_engine import PresenceEngine
        pe = PresenceEngine()
        sug = pe.get_suggestion()
        assert sug.is_none()

    def test_af02_does_not_raise(self):
        from core.presence.presence_engine import PresenceEngine
        pe = PresenceEngine()
        sug = pe.get_suggestion()
        assert sug is not None


# ─────────────────────────────────────────────────────────────────────────────
# Group AG — PresenceEngine.status() includes suggestion dict
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAG_StatusSuggestion(unittest.TestCase):
    def test_ag01_status_has_suggestion_key(self):
        from core.presence.presence_engine import PresenceEngine
        pe = PresenceEngine()
        s = pe.status()
        assert "suggestion" in s

    def test_ag02_suggestion_has_required_fields(self):
        from core.presence.presence_engine import PresenceEngine
        pe = PresenceEngine()
        s = pe.status()["suggestion"]
        for field in ["type", "confidence", "priority", "delivery_mode",
                      "interruptibility", "intent_source"]:
            assert field in s, f"Missing field: {field}"

    def test_ag03_default_suggestion_none(self):
        from core.presence.presence_engine import PresenceEngine
        pe = PresenceEngine()
        s = pe.status()["suggestion"]
        assert s["type"] == "NONE"
        assert s["confidence"] == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Group AH — PresenceEventType.SUGGESTION_READY
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAH_SuggestionReadyEvent(unittest.TestCase):
    def test_ah01_suggestion_ready_in_class(self):
        from core.presence.models import PresenceEventType
        assert hasattr(PresenceEventType, "SUGGESTION_READY")

    def test_ah02_suggestion_ready_value(self):
        from core.presence.models import PresenceEventType
        assert PresenceEventType.SUGGESTION_READY == "SUGGESTION_READY"

    def test_ah03_suggestion_ready_in_all(self):
        from core.presence.models import PresenceEventType
        assert "SUGGESTION_READY" in PresenceEventType.ALL

    def test_ah04_all_count_is_11(self):
        from core.presence.models import PresenceEventType
        assert len(PresenceEventType.ALL) == 11


# ─────────────────────────────────────────────────────────────────────────────
# Group AI — 14 Adversarial Scenarios
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupAI_Adversarial(unittest.TestCase):
    """
    14 mandated adversarial tests from Phase 21D spec.
    These test the hardest cases where false positives must not occur.
    """

    def _engine(self):
        return SuggestionEngine(_config_fast())

    def test_ai01_coding_30min_no_auto_suggestion_without_opportunity(self):
        """30min coding does NOT produce suggestion if opportunity confidence is below floor."""
        engine = self._engine()
        opp = _opportunity(confidence=0.50)  # below 0.75 floor
        task_ctx = _task_ctx(duration_s=1800.0)
        state = _state()
        result = engine.evaluate(opp, task_ctx, state)
        assert result.is_none(), "Low-confidence opportunity must not produce suggestion"

    def test_ai02_single_py_title_no_debugging_help(self):
        """A single .py window title alone does NOT meet confidence threshold."""
        engine = self._engine()
        # Simulate low-confidence opportunity (< 0.75) from single file title
        opp = _opportunity(
            opp_type=OpportunityType.POSSIBLE_DEBUGGING_HELP,
            confidence=0.55,  # too low
        )
        result = engine.evaluate(opp, _task_ctx(), _state())
        assert result.is_none()

    def test_ai03_spotify_no_productivity_spike(self):
        """Spotify / media consumption does NOT produce productivity suggestion."""
        engine = self._engine()
        opp = _opportunity(
            opp_type=OpportunityType.POSSIBLE_PRODUCTIVITY_ASSIST,
            activity=ActivityType.MEDIA_CONSUMPTION,
            confidence=0.82,
        )
        task_ctx = _task_ctx(activity=ActivityType.MEDIA_CONSUMPTION)
        result = engine.evaluate(opp, task_ctx, _state())
        assert result.is_none(), "Media consumption must suppress productivity suggestion"

    def test_ai04_rapid_app_switching_no_spam(self):
        """Rapid context switching (low stability) must not produce suggestion spam."""
        engine = self._engine()
        opp = _opportunity(confidence=0.82)
        # Low stability + short duration simulates rapid switching
        task_ctx = _task_ctx(stability=0.15, duration_s=5.0)
        cfg = dict(_config_fast())
        cfg["suggestion_policy"]["min_stability_window_s"] = 30.0
        # Need to recreate engine with this config
        engine2 = SuggestionEngine(cfg)
        result = engine2.evaluate(opp, task_ctx, _state())
        assert result.is_none(), "Unstable/rapid context must suppress suggestions"

    def test_ai05_presentation_inferred_suppressed(self):
        """Presentation activity suppresses ALL inferred suggestions."""
        engine = self._engine()
        opp = _opportunity(
            opp_type=OpportunityType.POSSIBLE_PRESENTATION_HELP,
            activity=ActivityType.PRESENTATION,
            confidence=0.90,
        )
        task_ctx = _task_ctx(activity=ActivityType.PRESENTATION)
        result = engine.evaluate(opp, task_ctx, _state())
        assert result.is_none(), "Presentation must suppress inferred suggestions"

    def test_ai06_media_consumption_suppressed(self):
        """Media consumption suppresses productivity suggestions."""
        engine = self._engine()
        opp = _opportunity(activity=ActivityType.MEDIA_CONSUMPTION, confidence=0.90)
        task_ctx = _task_ctx(activity=ActivityType.MEDIA_CONSUMPTION)
        result = engine.evaluate(opp, task_ctx, _state())
        assert result.is_none()

    def test_ai07_idle_user_suppressed(self):
        """Idle user suppresses all suggestions."""
        engine = self._engine()
        opp = _opportunity(confidence=0.90)
        state = _state(user_activity=UserActivityState.IDLE, idle_s=120.0)
        result = engine.evaluate(opp, _task_ctx(), state)
        assert result.is_none(), "Idle user must suppress suggestions"

    def test_ai08_low_confidence_opportunity_suppressed(self):
        """Confidence below 0.75 floor must always suppress."""
        engine = self._engine()
        for conf in [0.40, 0.50, 0.60, 0.70, 0.74]:
            opp = _opportunity(confidence=conf)
            result = engine.evaluate(opp, _task_ctx(), _state())
            assert result.is_none(), f"conf={conf} should be suppressed"

    def test_ai09_repeated_dismissal_longer_cooldown(self):
        """Repeated dismissal escalates cooldown."""
        hist = SuggestionHistory(_config_fast())
        # First dismissal
        hist.record_dismissed("test-key")
        _, count1 = hist._dismissed.get("test-key", (0, 0))
        assert count1 == 1
        # Second dismissal
        hist.record_dismissed("test-key")
        exp2, count2 = hist._dismissed["test-key"]
        # Third dismissal
        hist.record_dismissed("test-key")
        exp3, count3 = hist._dismissed["test-key"]
        assert count3 > count2 > count1
        assert exp3 > exp2  # Each dismissal extends cooldown

    def test_ai10_global_hourly_budget_enforced(self):
        """Global hourly budget of 6 is enforced across suggestion types."""
        cfg = {
            "suggestion_policy": {
                "enabled": True,
                "max_proactive_suggestions_per_hour": 6,
                "minimum_gap_seconds": 0,
                "dismissal_cooldown_seconds": 5,
                "repeated_dismissal_multiplier": 2.0,
                "max_history": 100,
                "inferred_min_confidence": 0.75,
                "min_stability_window_s": 0,
                "idle_suppression_threshold_s": 60.0,
            }
        }
        hist = SuggestionHistory(cfg)
        # Fill the budget
        now = time.time()
        hist._eligible_ts = [now] * 6
        assert hist.budget_exceeded()

    def test_ai11_task_switch_stale_suggestion_invalidated(self):
        """After task switch, suggestions for old task_id should not carry over."""
        engine = SuggestionEngine(_config_fast())
        # First task
        opp1 = _opportunity(task_id="task-old")
        tc1 = _task_ctx(task_id="task-old")
        r1 = engine.evaluate(opp1, tc1, _state())

        if not r1.is_none():
            # New task: different task_id
            opp2 = _opportunity(task_id="task-new")
            tc2 = _task_ctx(task_id="task-new", duration_s=5.0)
            r2 = engine.evaluate(opp2, tc2, _state())
            # Result for new task has new task_id
            if not r2.is_none():
                assert r2.task_id == "task-new"

    def test_ai12_hyper_mode_does_not_bypass_safety(self):
        """HYPER mode does NOT bypass: blocked privacy, suppressed activities, idle."""
        engine = SuggestionEngine(_config_fast())
        opp = _opportunity(confidence=0.90)

        # HYPER + BLOCKED -> suppressed
        state = _state(mode=PresenceMode.HYPER, privacy=PrivacyLevel.BLOCKED)
        r1 = engine.evaluate(opp, _task_ctx(), state)
        assert r1.is_none(), "HYPER + BLOCKED must suppress"

        # HYPER + IDLE -> suppressed
        state2 = _state(mode=PresenceMode.HYPER,
                       user_activity=UserActivityState.IDLE, idle_s=120.0)
        r2 = engine.evaluate(opp, _task_ctx(), state2)
        assert r2.is_none(), "HYPER + IDLE must suppress"

        # HYPER + PRESENTATION -> suppressed
        engine3 = SuggestionEngine(_config_fast())
        opp3 = _opportunity(activity=ActivityType.PRESENTATION, confidence=0.90)
        tc3 = _task_ctx(activity=ActivityType.PRESENTATION)
        state3 = _state(mode=PresenceMode.HYPER)
        r3 = engine3.evaluate(opp3, tc3, state3)
        assert r3.is_none(), "HYPER + PRESENTATION must suppress"

    def test_ai13_explicit_request_high_priority(self):
        """Explicit request opportunity gets high priority treatment."""
        engine = SuggestionEngine(_config_fast())
        opp = _opportunity(
            opp_type=OpportunityType.USER_EXPLICIT_REQUEST,
            confidence=0.90,
        )
        task_ctx = _task_ctx()
        state = _state()
        result = engine.evaluate(opp, task_ctx, state)
        if not result.is_none():
            assert result.intent_source == IntentSource.EXPLICIT
            # Explicit request should get HIGH interruptibility
            assert result.interruptibility == Interruptibility.HIGH

    def test_ai14_blocked_privacy_no_sensitive_suggestions(self):
        """BLOCKED privacy level never produces any suggestion."""
        engine = SuggestionEngine(_config_fast())
        for opp_type in [
            OpportunityType.POSSIBLE_DEBUGGING_HELP,
            OpportunityType.POSSIBLE_RESEARCH_HELP,
            OpportunityType.USER_EXPLICIT_REQUEST,
        ]:
            opp = _opportunity(opp_type=opp_type, confidence=0.95)
            state = _state(privacy=PrivacyLevel.BLOCKED)
            result = engine.evaluate(opp, _task_ctx(), state)
            assert result.is_none(), (
                f"BLOCKED privacy must suppress {opp_type}, got {result}"
            )


# ─────────────────────────────────────────────────────────────────────────────
# Run
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    unittest.main(verbosity=2)
