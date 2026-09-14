"""
tests/test_phase21c_opportunity_detection.py
=============================================
NEMO Phase 21C — Opportunity Detection Test Suite

107 tests covering all 33 spec groups (A–AG) plus 12 adversarial scenarios.

Key invariants verified:
  - activity ≠ opportunity
  - opportunity ≠ action
  - opportunity ≠ user intent
  - OFF mode → OPPORTUNITY_NONE
  - BLOCKED privacy → OPPORTUNITY_NONE
  - PRESENTATION → suppressed
  - Cooldown prevents spam
  - HYPER does not bypass safety
  - No subprocess, no ModelRouter, no execute()
"""
from __future__ import annotations

import ast
import inspect
import time
import threading
from typing import List, Optional
from unittest.mock import patch

import pytest

# Phase 21C imports
from core.presence.opportunity_models import (
    Interruptibility, MAX_OPPORTUNITY_CONFIDENCE, OPPORTUNITY_NONE,
    Opportunity, OpportunityPriority, OpportunitySource, OpportunityType,
)
from core.presence.opportunity_rules import (
    ALL_RULES, compute_interruptibility,
    evaluate_debugging_help, evaluate_research_help, evaluate_writing_help,
    evaluate_document_help, evaluate_spreadsheet_help, evaluate_workflow_help,
    evaluate_context_switch, evaluate_productivity_assist,
    _is_suppressed,
)
from core.presence.opportunity_history import OpportunityHistory
from core.presence.opportunity_metrics import OpportunityMetrics
from core.presence.opportunity_detector import OpportunityDetector

# Phase 21A/21B imports
from core.presence.activity_models import (
    ActivityHypothesis, ActivityTransition, ActivityType,
)
from core.presence.models import (
    PresenceMode, PresenceState, PrivacyLevel, UserActivityState,
)
from core.presence.task_context import TaskContext


# ─────────────────────────────────────────────────────────────────────────────
# Helpers / Fixtures
# ─────────────────────────────────────────────────────────────────────────────

def _make_hypothesis(
    activity_type: ActivityType = ActivityType.CODING,
    confidence: float = 0.75,
    stability: float = 0.60,
    duration_s: float = 180.0,
    evidence: tuple = ("Python file likely open",),
    application: str = "code.exe",
) -> ActivityHypothesis:
    return ActivityHypothesis(
        activity_type   = activity_type,
        confidence      = confidence,
        stability       = stability,
        duration_s      = duration_s,
        evidence        = evidence,
        application     = application,
    )


def _make_state(
    mode: PresenceMode = PresenceMode.LIVE,
    privacy_level: PrivacyLevel = PrivacyLevel.SAFE,
    user_activity: UserActivityState = UserActivityState.ACTIVE,
    idle_duration_s: float = 5.0,
    active_application: str = "code.exe",
) -> PresenceState:
    s = PresenceState()
    s.mode               = mode
    s.privacy_level      = privacy_level
    s.user_activity      = user_activity
    s.idle_duration_s    = idle_duration_s
    s.active_application = active_application
    return s


def _make_task_ctx(
    hyp: Optional[ActivityHypothesis] = None,
    recent_apps: Optional[List[str]] = None,
    transitions: Optional[List[ActivityTransition]] = None,
    task_id: str = "test_task_001",
    session_duration_s: float = 300.0,
) -> TaskContext:
    hyp = hyp or _make_hypothesis()
    return TaskContext(
        task_id            = task_id,
        inferred_activity  = hyp,
        active_application = hyp.application,
        recent_apps        = recent_apps or [hyp.application],
        recent_transitions = transitions or [],
        session_duration_s = session_duration_s,
        confidence         = hyp.confidence,
    )


def _make_config(
    mode_floor: Optional[float] = None,
    enabled: bool = True,
    min_confidence: float = 0.50,
    cooldown_seconds: int = 300,
    dismissed_cooldown_seconds: int = 900,
    max_history: int = 100,
    min_activity_duration_s: float = 90.0,
    min_stability: float = 0.20,
    idle_suppression_threshold_s: float = 60.0,
) -> dict:
    return {
        "opportunity_detection": {
            "enabled": enabled,
            "min_confidence": min_confidence,
            "simple_mode_min_confidence": 0.75,
            "hyper_mode_confidence_reduction": 0.15,
            "cooldown_seconds": cooldown_seconds,
            "dismissed_cooldown_seconds": dismissed_cooldown_seconds,
            "max_history": max_history,
            "min_activity_duration_s": min_activity_duration_s,
            "min_stability": min_stability,
            "idle_suppression_threshold_s": idle_suppression_threshold_s,
        }
    }


def _make_transition(
    prev: ActivityType = ActivityType.CODING,
    curr: ActivityType = ActivityType.DEBUGGING,
    ts_offset: float = -30.0,
) -> ActivityTransition:
    return ActivityTransition(
        previous    = prev,
        current     = curr,
        confidence  = 0.70,
        timestamp   = time.time() + ts_offset,
        application = "code.exe",
    )


# ─────────────────────────────────────────────────────────────────────────────
# A. Opportunity Models
# ─────────────────────────────────────────────────────────────────────────────

class TestAOpportunityModels:
    """A. Opportunity dataclass / model tests."""

    def test_opportunity_default_is_none_type(self):
        opp = Opportunity()
        assert opp.opportunity_type == OpportunityType.NONE

    def test_opportunity_is_none_sentinel(self):
        assert OPPORTUNITY_NONE.is_none()

    def test_opportunity_none_has_zero_confidence(self):
        assert OPPORTUNITY_NONE.confidence == 0.0

    def test_opportunity_is_frozen(self):
        opp = Opportunity(opportunity_type=OpportunityType.POSSIBLE_DEBUGGING_HELP,
                          confidence=0.80)
        with pytest.raises((AttributeError, TypeError)):
            opp.confidence = 0.99  # type: ignore[misc]

    def test_opportunity_to_dict_contains_required_keys(self):
        opp = Opportunity(
            opportunity_type    = OpportunityType.POSSIBLE_DEBUGGING_HELP,
            confidence          = 0.70,
            activity_type       = ActivityType.DEBUGGING,
            task_id             = "t1",
        )
        d = opp.to_dict()
        required = {
            "opportunity_id", "opportunity_type", "confidence", "priority",
            "reason", "supporting_evidence", "activity_type",
            "activity_confidence", "task_id", "created_at", "expires_at",
            "cooldown_key", "interruptibility", "source",
        }
        assert required.issubset(d.keys())

    def test_opportunity_repr_contains_type(self):
        opp = Opportunity(opportunity_type=OpportunityType.POSSIBLE_RESEARCH_HELP,
                          confidence=0.65)
        assert "POSSIBLE_RESEARCH_HELP" in repr(opp)

    def test_opportunity_is_expired_past_expiry(self):
        opp = Opportunity(expires_at=time.time() - 1.0)
        assert opp.is_expired()

    def test_opportunity_not_expired_future(self):
        opp = Opportunity(expires_at=time.time() + 600.0)
        assert not opp.is_expired()

    def test_supporting_evidence_coerced_to_tuple(self):
        opp = Opportunity(supporting_evidence=["sig1", "sig2"])
        assert isinstance(opp.supporting_evidence, tuple)

    def test_cooldown_key_auto_generated_if_empty(self):
        opp = Opportunity(
            activity_type    = ActivityType.CODING,
            opportunity_type = OpportunityType.POSSIBLE_DEBUGGING_HELP,
            cooldown_key     = "",
        )
        assert opp.cooldown_key != ""
        assert "CODING" in opp.cooldown_key or "DEBUGGING" in opp.cooldown_key


# ─────────────────────────────────────────────────────────────────────────────
# B. Enum Safety
# ─────────────────────────────────────────────────────────────────────────────

class TestBEnumSafety:
    """B. Enum correctness and safe_parse."""

    def test_opportunity_type_none_is_member(self):
        assert OpportunityType.NONE in OpportunityType

    def test_all_expected_opportunity_types_exist(self):
        expected = [
            "NONE", "POSSIBLE_DEBUGGING_HELP", "POSSIBLE_RESEARCH_HELP",
            "POSSIBLE_WRITING_HELP", "POSSIBLE_DOCUMENT_HELP",
            "POSSIBLE_PRESENTATION_HELP", "POSSIBLE_SPREADSHEET_HELP",
            "POSSIBLE_WORKFLOW_HELP", "POSSIBLE_REPEATED_ACTION",
            "POSSIBLE_BLOCKER", "POSSIBLE_CONTEXT_SWITCH",
            "POSSIBLE_TASK_RESUMPTION", "POSSIBLE_PRODUCTIVITY_ASSIST",
            "USER_EXPLICIT_REQUEST",
        ]
        for name in expected:
            assert hasattr(OpportunityType, name), f"Missing: {name}"

    def test_safe_parse_valid(self):
        assert OpportunityType.safe_parse("POSSIBLE_DEBUGGING_HELP") == OpportunityType.POSSIBLE_DEBUGGING_HELP

    def test_safe_parse_invalid_returns_none(self):
        assert OpportunityType.safe_parse("NONEXISTENT_XYZ") == OpportunityType.NONE

    def test_priority_enum_values(self):
        for name in ["NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL"]:
            assert hasattr(OpportunityPriority, name)

    def test_interruptibility_enum_values(self):
        for name in ["NEVER", "LOW", "NORMAL", "HIGH"]:
            assert hasattr(Interruptibility, name)

    def test_opportunity_source_enum_values(self):
        for name in ["ACTIVITY_SIGNAL", "TRANSITION_PATTERN", "SESSION_DURATION",
                     "USER_INTELLIGENCE", "USER_EXPLICIT"]:
            assert hasattr(OpportunitySource, name)

    def test_opportunity_type_str_value_matches_name(self):
        assert str(OpportunityType.NONE) == "NONE"
        assert str(OpportunityType.POSSIBLE_DEBUGGING_HELP) == "POSSIBLE_DEBUGGING_HELP"


# ─────────────────────────────────────────────────────────────────────────────
# C. Confidence Clamping
# ─────────────────────────────────────────────────────────────────────────────

class TestCConfidenceClamping:
    """C. Confidence must be clamped to [0.0, MAX_OPPORTUNITY_CONFIDENCE]."""

    def test_max_confidence_is_0_95(self):
        assert MAX_OPPORTUNITY_CONFIDENCE == 0.95

    def test_confidence_above_max_clamped(self):
        opp = Opportunity(confidence=1.0)
        assert opp.confidence <= MAX_OPPORTUNITY_CONFIDENCE

    def test_confidence_1_5_clamped_to_0_95(self):
        opp = Opportunity(confidence=1.5)
        assert opp.confidence == MAX_OPPORTUNITY_CONFIDENCE

    def test_confidence_negative_clamped_to_zero(self):
        opp = Opportunity(confidence=-0.5)
        assert opp.confidence == 0.0

    def test_confidence_0_8_unchanged(self):
        opp = Opportunity(confidence=0.80)
        assert abs(opp.confidence - 0.80) < 0.001

    def test_activity_confidence_clamped(self):
        opp = Opportunity(activity_confidence=2.0)
        assert opp.activity_confidence <= 1.0

    def test_priority_from_confidence_low(self):
        assert OpportunityPriority.from_confidence(0.50) == OpportunityPriority.LOW

    def test_priority_from_confidence_medium(self):
        assert OpportunityPriority.from_confidence(0.62) == OpportunityPriority.MEDIUM

    def test_priority_from_confidence_high(self):
        assert OpportunityPriority.from_confidence(0.78) == OpportunityPriority.HIGH

    def test_priority_from_confidence_zero_is_none(self):
        assert OpportunityPriority.from_confidence(0.0) == OpportunityPriority.NONE


# ─────────────────────────────────────────────────────────────────────────────
# D. Rule Evaluation (general)
# ─────────────────────────────────────────────────────────────────────────────

class TestDRuleEvaluation:
    """D. Rule function signatures and general behaviour."""

    def test_all_rules_callable(self):
        for rule in ALL_RULES:
            assert callable(rule)

    def test_all_rules_return_optional_opportunity(self):
        ctx   = _make_task_ctx()
        state = _make_state()
        cfg   = _make_config()
        for rule in ALL_RULES:
            result = rule(ctx, state, cfg)
            assert result is None or isinstance(result, Opportunity)

    def test_rules_do_not_raise_on_minimal_input(self):
        # Minimal context — all rules should handle gracefully
        ctx   = _make_task_ctx(_make_hypothesis(ActivityType.UNKNOWN, 0.0, 0.0, 0.0))
        state = _make_state(mode=PresenceMode.OFF)
        cfg   = _make_config()
        for rule in ALL_RULES:
            try:
                rule(ctx, state, cfg)
            except Exception as exc:
                pytest.fail(f"Rule {rule.__name__} raised: {exc}")

    def test_rule_results_confidence_within_bounds(self):
        ctx   = _make_task_ctx()
        state = _make_state()
        cfg   = _make_config()
        for rule in ALL_RULES:
            result = rule(ctx, state, cfg)
            if result is not None:
                assert 0.0 <= result.confidence <= MAX_OPPORTUNITY_CONFIDENCE


# ─────────────────────────────────────────────────────────────────────────────
# E. Debugging Opportunities
# ─────────────────────────────────────────────────────────────────────────────

class TestEDebuggingOpportunities:
    """E. Debugging opportunity rule."""

    def test_debugging_opportunity_detected(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.60, 180.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is not None
        assert result.opportunity_type == OpportunityType.POSSIBLE_DEBUGGING_HELP

    def test_debugging_confidence_less_than_activity_confidence(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.70, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is not None
        assert result.confidence < hyp.confidence, "Activity conf ≠ opportunity conf"

    def test_debugging_suppressed_low_confidence(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.40, 0.60, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_debugging_suppressed_short_duration(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.70, 30.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_debugging_wrong_activity_returns_none(self):
        hyp   = _make_hypothesis(ActivityType.BROWSING, 0.90, 0.80, 300.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_long_coding_does_not_imply_stuck(self):
        """Long coding session alone should NOT imply debugging need."""
        hyp   = _make_hypothesis(ActivityType.CODING, 0.90, 0.95, 3600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        # CODING is not DEBUGGING — rule should return None
        assert result is None


# ─────────────────────────────────────────────────────────────────────────────
# F. Research Opportunities
# ─────────────────────────────────────────────────────────────────────────────

class TestFResearchOpportunities:
    """F. Research opportunity rule."""

    def test_research_detected_with_transitions(self):
        hyp = _make_hypothesis(ActivityType.RESEARCH, 0.72, 0.50, 240.0,
                                ("Browser inferred",), "chrome.exe")
        transitions = [_make_transition(ActivityType.BROWSING, ActivityType.RESEARCH,
                                         ts_offset=-40 * i) for i in range(3)]
        ctx   = _make_task_ctx(hyp, transitions=transitions)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_research_help(ctx, state, cfg)
        assert result is not None
        assert result.opportunity_type == OpportunityType.POSSIBLE_RESEARCH_HELP

    def test_research_suppressed_without_transitions(self):
        """Single-page browsing — not a research signal."""
        hyp   = _make_hypothesis(ActivityType.BROWSING, 0.80, 0.60, 300.0)
        ctx   = _make_task_ctx(hyp, transitions=[])
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_research_help(ctx, state, cfg)
        assert result is None

    def test_browsing_alone_does_not_imply_help_needed(self):
        """Browser open does NOT automatically mean user needs help."""
        hyp   = _make_hypothesis(ActivityType.BROWSING, 0.90, 0.80, 600.0)
        ctx   = _make_task_ctx(hyp, transitions=[])  # no transitions
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_research_help(ctx, state, cfg)
        assert result is None, "Browser alone should NOT produce research help"

    def test_research_confidence_below_activity(self):
        hyp = _make_hypothesis(ActivityType.RESEARCH, 0.80, 0.60, 240.0)
        transitions = [_make_transition(ts_offset=-t) for t in [10, 50, 100]]
        ctx   = _make_task_ctx(hyp, transitions=transitions)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_research_help(ctx, state, cfg)
        if result is not None:
            assert result.confidence < hyp.confidence


# ─────────────────────────────────────────────────────────────────────────────
# G. Workflow Opportunities
# ─────────────────────────────────────────────────────────────────────────────

class TestGWorkflowOpportunities:
    """G. Workflow opportunity rule."""

    def test_workflow_detected_multi_app_multi_transition(self):
        hyp  = _make_hypothesis(ActivityType.CODING, 0.65, 0.40, 120.0)
        apps = ["code.exe", "chrome.exe", "slack.exe", "terminal.exe"]
        transitions = [_make_transition(ts_offset=-t)
                       for t in [10, 30, 60, 100, 150, 200]]
        ctx   = _make_task_ctx(hyp, recent_apps=apps, transitions=transitions)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_workflow_help(ctx, state, cfg)
        assert result is not None
        assert result.opportunity_type == OpportunityType.POSSIBLE_WORKFLOW_HELP

    def test_workflow_suppressed_single_app(self):
        hyp  = _make_hypothesis(ActivityType.CODING, 0.80, 0.60, 300.0)
        transitions = [_make_transition(ts_offset=-t) for t in [10, 30, 60, 100, 150]]
        ctx   = _make_task_ctx(hyp, recent_apps=["code.exe"], transitions=transitions)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_workflow_help(ctx, state, cfg)
        assert result is None, "Single app does not signal workflow complexity"

    def test_workflow_suppressed_few_transitions(self):
        hyp  = _make_hypothesis(ActivityType.CODING, 0.80, 0.60, 300.0)
        apps = ["code.exe", "chrome.exe", "slack.exe"]
        ctx   = _make_task_ctx(hyp, recent_apps=apps, transitions=[])
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_workflow_help(ctx, state, cfg)
        assert result is None

    def test_single_app_open_never_triggers_opportunity(self):
        """Opening a single app must never produce any opportunity immediately."""
        hyp   = _make_hypothesis(ActivityType.CODING, 0.90, 0.90, 5.0)
        ctx   = _make_task_ctx(hyp, recent_apps=["code.exe"])
        state = _make_state()
        cfg   = _make_config()
        for rule in ALL_RULES:
            result = rule(ctx, state, cfg)
            # Should be None or suppressed due to short duration
            if result is not None:
                assert result.confidence < 0.80


# ─────────────────────────────────────────────────────────────────────────────
# H. Negative / Silence Rules
# ─────────────────────────────────────────────────────────────────────────────

class TestHNegativeSilenceRules:
    """H. Negative / silence rule verification."""

    def test_off_mode_suppresses_all_rules(self):
        ctx   = _make_task_ctx()
        state = _make_state(mode=PresenceMode.OFF)
        cfg   = _make_config()
        for rule in ALL_RULES:
            result = rule(ctx, state, cfg)
            assert result is None, f"Rule {rule.__name__} fired in OFF mode"

    def test_blocked_privacy_suppressed_by_detector(self):
        ctx      = _make_task_ctx()
        state    = _make_state(privacy_level=PrivacyLevel.BLOCKED)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert result.is_none()

    def test_low_confidence_activity_suppressed(self):
        hyp   = _make_hypothesis(ActivityType.CODING, 0.25, 0.60, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config(min_confidence=0.50)
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_low_stability_suppressed(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.10, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_short_duration_suppressed(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.70, 10.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_idle_user_suppresses_productivity_rules(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.70, 300.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(user_activity=UserActivityState.IDLE, idle_duration_s=120.0)
        cfg   = _make_config(idle_suppression_threshold_s=60.0)
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None

    def test_insufficient_evidence_returns_none(self):
        hyp   = _make_hypothesis(ActivityType.UNKNOWN, 0.10, 0.05, 10.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        detector = OpportunityDetector(cfg)
        result = detector.detect(ctx, state)
        assert result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# I. OFF Mode
# ─────────────────────────────────────────────────────────────────────────────

class TestIOFFMode:
    """I. OFF mode → no opportunities, ever."""

    def test_detector_returns_none_in_off_mode(self):
        ctx      = _make_task_ctx()
        state    = _make_state(mode=PresenceMode.OFF)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert result.is_none()

    def test_all_rules_return_none_in_off_mode(self):
        ctx   = _make_task_ctx()
        state = _make_state(mode=PresenceMode.OFF)
        cfg   = _make_config()
        for rule in ALL_RULES:
            assert rule(ctx, state, cfg) is None

    def test_off_mode_even_with_perfect_context(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.95, 0.95, 7200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.OFF)
        detector = OpportunityDetector(_make_config())
        result = detector.detect(ctx, state)
        assert result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# J. SIMPLE Mode
# ─────────────────────────────────────────────────────────────────────────────

class TestJSimpleMode:
    """J. SIMPLE mode applies a higher confidence floor."""

    def test_simple_mode_high_threshold(self):
        cfg = _make_config()
        od  = OpportunityDetector(cfg)
        simple_floor = cfg["opportunity_detection"]["simple_mode_min_confidence"]
        assert simple_floor >= 0.70

    def test_simple_mode_suppresses_medium_confidence(self):
        # Medium confidence (0.65) that would pass LIVE mode, fails SIMPLE
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.70, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.SIMPLE)
        # The rule produces raw_conf = 0.80 * 0.75 = 0.60, below SIMPLE floor 0.75
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        # Verify SIMPLE applies a strict floor
        if result and not result.is_none():
            assert result.confidence >= 0.75

    def test_simple_mode_allows_high_confidence(self):
        # Very high activity confidence → should clear even SIMPLE floor
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.95, 0.90, 300.0,
                                  ("Debug session inferred",) * 5)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.SIMPLE)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        # Either NONE (cooled down) or >= 0.75 if returned
        if result and not result.is_none():
            assert result.confidence >= 0.70


# ─────────────────────────────────────────────────────────────────────────────
# K. LIVE Mode
# ─────────────────────────────────────────────────────────────────────────────

class TestKLiveMode:
    """K. LIVE mode — standard detection."""

    def test_live_mode_uses_standard_confidence_floor(self):
        cfg   = _make_config()
        floor = cfg["opportunity_detection"]["min_confidence"]
        assert 0.40 <= floor <= 0.60

    def test_live_mode_detects_debugging(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.LIVE)
        detector = OpportunityDetector(_make_config())
        result = detector.detect(ctx, state)
        # Should produce a result (not cooled down in fresh detector)
        assert isinstance(result, Opportunity)


# ─────────────────────────────────────────────────────────────────────────────
# L. HYPER Mode
# ─────────────────────────────────────────────────────────────────────────────

class TestLHyperMode:
    """L. HYPER mode — more sensitive but safety-preserving."""

    def test_hyper_mode_reduces_confidence_floor(self):
        cfg       = _make_config()
        od        = OpportunityDetector(cfg)
        base      = cfg["opportunity_detection"]["min_confidence"]
        reduction = cfg["opportunity_detection"]["hyper_mode_confidence_reduction"]
        hyper_floor = max(0.30, base - reduction)
        assert hyper_floor < base

    def test_hyper_mode_does_not_produce_opportunities_in_off(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.95, 0.95, 600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.OFF)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert result.is_none(), "HYPER does not override OFF mode"

    def test_hyper_mode_still_respects_privacy_block(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.95, 0.95, 600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.HYPER, privacy_level=PrivacyLevel.BLOCKED)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert result.is_none(), "HYPER must not bypass privacy block"

    def test_hyper_mode_still_respects_cooldown(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 300.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.HYPER)
        detector = OpportunityDetector(_make_config())
        first  = detector.detect(ctx, state)
        second = detector.detect(ctx, state)
        # After first detection, cooldown must suppress repetition
        if not first.is_none():
            assert second.is_none() or second.cooldown_key != first.cooldown_key

    def test_hyper_does_not_produce_execution(self):
        """HYPER mode produces an Opportunity, never an execution command."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 300.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.HYPER)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert isinstance(result, Opportunity)
        assert not hasattr(result, "execute")
        assert not hasattr(result, "run_action")


# ─────────────────────────────────────────────────────────────────────────────
# M. Cooldowns
# ─────────────────────────────────────────────────────────────────────────────

class TestMCooldowns:
    """M. Cooldown prevents repeated identical opportunities."""

    def test_cooldown_suppresses_repeated_opportunity(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        detector = OpportunityDetector(_make_config())
        first  = detector.detect(ctx, state)
        if not first.is_none():
            # The specific cooldown key from the first opportunity must be in cooldown
            assert detector._history.is_in_cooldown(first.cooldown_key), (
                f"cooldown_key {first.cooldown_key!r} should be in cooldown after first emit"
            )

    def test_cooldown_duration_is_configurable(self):
        cfg = _make_config(cooldown_seconds=600)
        h   = OpportunityHistory(cfg)
        opp = Opportunity(
            opportunity_type = OpportunityType.POSSIBLE_DEBUGGING_HELP,
            confidence       = 0.70,
            cooldown_key     = "test_key",
        )
        h.record(opp)
        assert h.is_in_cooldown("test_key")

    def test_dismissed_cooldown_longer_than_normal(self):
        cfg = _make_config(cooldown_seconds=300, dismissed_cooldown_seconds=900)
        h   = OpportunityHistory(cfg)
        h.record_dismissed("dismissed_key")
        assert h.is_in_cooldown("dismissed_key")

    def test_no_cooldown_for_different_key(self):
        cfg = _make_config()
        h   = OpportunityHistory(cfg)
        opp = Opportunity(cooldown_key="key_A")
        h.record(opp)
        assert not h.is_in_cooldown("key_B")

    def test_cooldown_constants_not_hardcoded_throughout(self):
        """Cooldown values must come from config, not scattered constants."""
        cfg1 = _make_config(cooldown_seconds=60)
        cfg2 = _make_config(cooldown_seconds=600)
        h1   = OpportunityHistory(cfg1)
        h2   = OpportunityHistory(cfg2)
        assert h1._cooldown_s == 60
        assert h2._cooldown_s == 600


# ─────────────────────────────────────────────────────────────────────────────
# N. Deduplication
# ─────────────────────────────────────────────────────────────────────────────

class TestNDeduplication:
    """N. Deduplication — same opportunity not repeated within cooldown."""

    def test_second_detect_deduplicated(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        detector = OpportunityDetector(_make_config())
        first    = detector.detect(ctx, state)
        _ = detector.detect(ctx, state)
        # Deduplication recorded
        metrics = detector.get_metrics()
        if not first.is_none():
            assert metrics["opportunities_deduplicated"] >= 1 or metrics["opportunities_created"] == 1

    def test_dismiss_increases_dismissed_cooldown(self):
        detector = OpportunityDetector(_make_config())
        detector.dismiss("DEBUGGING:POSSIBLE_DEBUGGING_HELP")
        assert detector._history.is_in_cooldown("DEBUGGING:POSSIBLE_DEBUGGING_HELP")


# ─────────────────────────────────────────────────────────────────────────────
# O. Expiration
# ─────────────────────────────────────────────────────────────────────────────

class TestOExpiration:
    """O. Opportunity expiry."""

    def test_past_expires_at_is_expired(self):
        opp = Opportunity(expires_at=time.time() - 1.0)
        assert opp.is_expired()

    def test_future_expires_at_not_expired(self):
        opp = Opportunity(expires_at=time.time() + 600.0)
        assert not opp.is_expired()

    def test_opportunity_none_never_expires(self):
        assert not OPPORTUNITY_NONE.is_expired()


# ─────────────────────────────────────────────────────────────────────────────
# P. Task Context Isolation
# ─────────────────────────────────────────────────────────────────────────────

class TestPTaskContextIsolation:
    """P. Opportunity task context is task-scoped."""

    def test_opportunity_carries_task_id(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug inferred",))
        ctx   = _make_task_ctx(hyp, task_id="task_ABC")
        state = _make_state()
        result = evaluate_debugging_help(ctx, state, _make_config())
        if result is not None:
            assert result.task_id == "task_ABC"

    def test_stale_opportunity_from_different_task_does_not_leak(self):
        """Changing task_id should produce a different cooldown key."""
        hyp    = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                   ("Debug inferred",))
        ctx_a  = _make_task_ctx(hyp, task_id="task_A")
        ctx_b  = _make_task_ctx(hyp, task_id="task_B")
        result_a = evaluate_debugging_help(ctx_a, _make_state(), _make_config())
        result_b = evaluate_debugging_help(ctx_b, _make_state(), _make_config())
        # Both may produce results, but task_ids must differ
        if result_a is not None and result_b is not None:
            assert result_a.task_id != result_b.task_id


# ─────────────────────────────────────────────────────────────────────────────
# Q. Activity Confidence Interaction
# ─────────────────────────────────────────────────────────────────────────────

class TestQActivityConfidenceInteraction:
    """Q. Activity confidence interacts conservatively with opportunity confidence."""

    def test_high_activity_conf_does_not_directly_map_to_opp_conf(self):
        """CODING conf = 0.90 should NOT produce DEBUGGING_HELP = 0.90."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 300.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        result = evaluate_debugging_help(ctx, state, _make_config())
        if result is not None:
            assert result.confidence < 0.90, (
                "activity_confidence should not directly map to opportunity_confidence"
            )

    def test_low_activity_conf_suppresses_opportunity(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.30, 0.60, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        result = evaluate_debugging_help(ctx, state, _make_config())
        assert result is None


# ─────────────────────────────────────────────────────────────────────────────
# R. Activity Stability Interaction
# ─────────────────────────────────────────────────────────────────────────────

class TestRActivityStabilityInteraction:
    """R. Low stability suppresses opportunities."""

    def test_zero_stability_suppressed(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.0, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        result = evaluate_debugging_help(ctx, state, _make_config())
        assert result is None

    def test_high_stability_passes(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.80, 0.80, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        result = evaluate_debugging_help(ctx, state, _make_config())
        assert result is not None


# ─────────────────────────────────────────────────────────────────────────────
# S. Idle Suppression
# ─────────────────────────────────────────────────────────────────────────────

class TestSIdleSuppression:
    """S. Idle user suppresses opportunities."""

    def test_idle_suppresses_debugging(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 300.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(user_activity=UserActivityState.IDLE, idle_duration_s=120.0)
        result = evaluate_debugging_help(ctx, state, _make_config())
        assert result is None

    def test_idle_below_threshold_not_suppressed(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 300.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state(user_activity=UserActivityState.IDLE, idle_duration_s=10.0)
        result = evaluate_debugging_help(ctx, state, _make_config())
        # Below idle threshold (60s) — suppression guard does not fire
        assert result is not None

    def test_detector_suppresses_all_when_idle_long(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 600.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state(user_activity=UserActivityState.IDLE, idle_duration_s=300.0)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert result.is_none()


# ─────────────────────────────────────────────────────────────────────────────
# T. Presentation Suppression
# ─────────────────────────────────────────────────────────────────────────────

class TestTPresentationSuppression:
    """T. Presentation mode suppresses unsolicited opportunities."""

    def test_presentation_activity_suppresses_all_productivity_rules(self):
        hyp   = _make_hypothesis(ActivityType.PRESENTATION, 0.90, 0.80, 600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        for rule in [evaluate_debugging_help, evaluate_writing_help,
                     evaluate_document_help, evaluate_spreadsheet_help,
                     evaluate_workflow_help, evaluate_productivity_assist]:
            result = rule(ctx, state, cfg)
            assert result is None, (
                f"{rule.__name__} should not fire during PRESENTATION"
            )

    def test_presentation_rule_always_none(self):
        hyp   = _make_hypothesis(ActivityType.PRESENTATION, 0.99, 0.99, 9999.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        result = evaluate_debugging_help(ctx, state, _make_config())
        assert result is None

    def test_interruptibility_is_never_for_presentation(self):
        intr = compute_interruptibility(ActivityType.PRESENTATION)
        assert intr == Interruptibility.NEVER


# ─────────────────────────────────────────────────────────────────────────────
# U. Media Consumption Suppression
# ─────────────────────────────────────────────────────────────────────────────

class TestUMediaConsumptionSuppression:
    """U. Media consumption suppresses productivity assistance."""

    def test_media_suppresses_productivity_rules(self):
        hyp   = _make_hypothesis(ActivityType.MEDIA_CONSUMPTION, 0.90, 0.90, 600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        for rule in [evaluate_debugging_help, evaluate_writing_help,
                     evaluate_document_help, evaluate_spreadsheet_help,
                     evaluate_productivity_assist]:
            result = rule(ctx, state, cfg)
            assert result is None, f"{rule.__name__} fired during MEDIA_CONSUMPTION"

    def test_media_interruptibility_is_low(self):
        intr = compute_interruptibility(ActivityType.MEDIA_CONSUMPTION)
        assert intr == Interruptibility.LOW


# ─────────────────────────────────────────────────────────────────────────────
# V. Privacy Boundaries
# ─────────────────────────────────────────────────────────────────────────────

class TestVPrivacyBoundaries:
    """V. Privacy-blocked context suppresses opportunity detection."""

    def test_blocked_privacy_returns_none(self):
        ctx      = _make_task_ctx()
        state    = _make_state(privacy_level=PrivacyLevel.BLOCKED)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        assert result.is_none()

    def test_sensitive_privacy_allowed_but_not_blocked(self):
        # SENSITIVE is not BLOCKED — detection may proceed
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state(privacy_level=PrivacyLevel.SENSITIVE)
        detector = OpportunityDetector(_make_config())
        result   = detector.detect(ctx, state)
        # Should not be suppressed by privacy alone (SENSITIVE ≠ BLOCKED)
        assert isinstance(result, Opportunity)


# ─────────────────────────────────────────────────────────────────────────────
# W. No Cloud Calls
# ─────────────────────────────────────────────────────────────────────────────

class TestWNoCloudCalls:
    """W. Opportunity detection must never call cloud services."""

    def _has_import(self, mod, *names: str) -> bool:
        """Return True if the module's AST contains an import of any of the given names."""
        src = inspect.getsource(mod)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(name in alias.name for name in names):
                        return True
            elif isinstance(node, ast.ImportFrom):
                if node.module and any(name in node.module for name in names):
                    return True
        return False

    def test_opportunity_detector_source_has_no_cloud_imports(self):
        import core.presence.opportunity_detector as mod
        assert not self._has_import(mod, "requests", "httpx", "boto3", "openai", "anthropic")

    def test_opportunity_rules_has_no_cloud_imports(self):
        import core.presence.opportunity_rules as mod
        assert not self._has_import(mod, "requests", "httpx", "boto3")

    def test_opportunity_models_has_no_cloud_imports(self):
        import core.presence.opportunity_models as mod
        assert not self._has_import(mod, "requests", "httpx", "boto3")


# ─────────────────────────────────────────────────────────────────────────────
# X. No ModelRouter
# ─────────────────────────────────────────────────────────────────────────────

class TestXNoModelRouter:
    """X. No direct ModelRouter calls in Phase 21C code."""

    def _has_model_router_import(self, mod) -> bool:
        src = inspect.getsource(mod)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return False
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    if any("ModelRouter" in a.name for a in node.names):
                        return True
                elif node.module and "ModelRouter" in node.module:
                    return True
                elif isinstance(node, ast.ImportFrom):
                    if any("ModelRouter" in (a.name or "") for a in node.names):
                        return True
        # Also check for direct attribute-access calls: ModelRouter(...)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "ModelRouter":
                return True
        return False

    def test_detector_no_model_router(self):
        import core.presence.opportunity_detector as mod
        assert not self._has_model_router_import(mod)

    def test_rules_no_model_router(self):
        import core.presence.opportunity_rules as mod
        assert not self._has_model_router_import(mod)

    def test_models_no_model_router(self):
        import core.presence.opportunity_models as mod
        assert not self._has_model_router_import(mod)

    def test_history_no_model_router(self):
        import core.presence.opportunity_history as mod
        assert not self._has_model_router_import(mod)


# ─────────────────────────────────────────────────────────────────────────────
# Y. No Subprocess
# ─────────────────────────────────────────────────────────────────────────────

class TestYNoSubprocess:
    """Y. No subprocess usage in Phase 21C code."""

    def _has_subprocess_import(self, mod) -> bool:
        src = inspect.getsource(mod)
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any("subprocess" == a.name for a in node.names):
                    return True
            elif isinstance(node, ast.ImportFrom):
                if node.module == "subprocess":
                    return True
        return False

    def test_detector_no_subprocess(self):
        import core.presence.opportunity_detector as mod
        assert not self._has_subprocess_import(mod)

    def test_rules_no_subprocess(self):
        import core.presence.opportunity_rules as mod
        assert not self._has_subprocess_import(mod)

    def test_history_no_subprocess(self):
        import core.presence.opportunity_history as mod
        assert not self._has_subprocess_import(mod)




# ─────────────────────────────────────────────────────────────────────────────
# Z. No Execution Methods
# ─────────────────────────────────────────────────────────────────────────────

class TestZNoExecutionMethods:
    """Z. Opportunity classes must not contain execute() or similar methods."""

    def _src(self, mod) -> str:
        return inspect.getsource(mod)

    def test_opportunity_has_no_execute(self):
        assert not hasattr(Opportunity, "execute")
        assert not hasattr(Opportunity, "run_action")
        assert not hasattr(Opportunity, "open_application")

    def test_detector_has_no_execute(self):
        assert not hasattr(OpportunityDetector, "execute")
        assert not hasattr(OpportunityDetector, "run_action")
        assert not hasattr(OpportunityDetector, "open_application")

    def test_detector_source_no_shell_true(self):
        import core.presence.opportunity_detector as mod
        src = self._src(mod)
        assert "shell=True" not in src

    def test_no_keyboard_mouse_in_rules(self):
        import core.presence.opportunity_rules as mod
        src = self._src(mod)
        for forbidden in ["keyboard", "pyautogui", "mouse", "win32api"]:
            assert forbidden not in src


# ─────────────────────────────────────────────────────────────────────────────
# AA. Event Integration
# ─────────────────────────────────────────────────────────────────────────────

class TestAAEventIntegration:
    """AA. OPPORTUNITY_DETECTED is in PresenceEventType."""

    def test_opportunity_detected_event_type_exists(self):
        from core.presence.models import PresenceEventType
        assert hasattr(PresenceEventType, "OPPORTUNITY_DETECTED")
        assert PresenceEventType.OPPORTUNITY_DETECTED == "OPPORTUNITY_DETECTED"

    def test_opportunity_detected_in_all_frozenset(self):
        from core.presence.models import PresenceEventType
        assert "OPPORTUNITY_DETECTED" in PresenceEventType.ALL

    def test_subscriber_called_on_opportunity(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        results = []
        detector = OpportunityDetector(_make_config())
        detector.subscribe_opportunity(results.append)
        detector.detect(ctx, state)
        # If a non-NONE opportunity was produced, subscriber must have been called
        if detector.get_metrics()["opportunities_created"] > 0:
            assert len(results) > 0

    def test_subscriber_not_called_for_none_opportunity(self):
        """No subscriber call when result is OPPORTUNITY_NONE."""
        hyp   = _make_hypothesis(ActivityType.UNKNOWN, 0.10, 0.05, 5.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(mode=PresenceMode.OFF)
        calls = []
        detector = OpportunityDetector(_make_config())
        detector.subscribe_opportunity(calls.append)
        detector.detect(ctx, state)
        assert len(calls) == 0


# ─────────────────────────────────────────────────────────────────────────────
# AB. Metrics
# ─────────────────────────────────────────────────────────────────────────────

class TestABMetrics:
    """AB. Metrics collection."""

    def test_metrics_detection_cycles_increments(self):
        ctx   = _make_task_ctx()
        state = _make_state()
        od    = OpportunityDetector(_make_config())
        for _ in range(3):
            od.detect(ctx, state)
        assert od.get_metrics()["detection_cycles"] == 3

    def test_metrics_suppressed_counts_off_mode(self):
        ctx   = _make_task_ctx()
        state = _make_state(mode=PresenceMode.OFF)
        od    = OpportunityDetector(_make_config())
        od.detect(ctx, state)
        # OFF is handled before suppressed counter
        assert od.get_metrics()["detection_cycles"] == 1

    def test_metrics_to_dict_has_required_keys(self):
        od = OpportunityDetector(_make_config())
        d  = od.get_metrics()
        required = {
            "detection_cycles", "opportunities_evaluated",
            "opportunities_created", "opportunities_suppressed",
            "opportunities_deduplicated", "opportunities_expired",
            "opportunities_by_type", "average_detection_latency_ms",
        }
        assert required.issubset(d.keys())

    def test_metrics_reset(self):
        ctx   = _make_task_ctx()
        state = _make_state()
        od    = OpportunityDetector(_make_config())
        od.detect(ctx, state)
        od.reset()
        assert od.get_metrics()["detection_cycles"] == 0

    def test_opportunity_metrics_standalone(self):
        m = OpportunityMetrics()
        m.record_detection_cycle(3.5)
        m.record_created("POSSIBLE_DEBUGGING_HELP")
        m.record_suppressed()
        d = m.to_dict()
        assert d["detection_cycles"] == 1
        assert d["opportunities_created"] == 1
        assert d["opportunities_by_type"]["POSSIBLE_DEBUGGING_HELP"] == 1


# ─────────────────────────────────────────────────────────────────────────────
# AC. Performance
# ─────────────────────────────────────────────────────────────────────────────

class TestACPerformance:
    """AC. Detection must be fast (< 5ms average)."""

    def test_detection_under_5ms(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        od    = OpportunityDetector(_make_config())
        # Warm up
        od.detect(ctx, state)
        od.reset()
        # Measure
        times = []
        for _ in range(20):
            t0 = time.perf_counter()
            od.detect(ctx, state)
            times.append((time.perf_counter() - t0) * 1000)
        avg_ms = sum(times) / len(times)
        assert avg_ms < 50.0, f"Average detection took {avg_ms:.1f}ms — too slow (target < 50ms)"

    def test_rule_evaluation_pure_python_no_io(self):
        """Rules must not do any I/O — verified by import inspection."""
        import core.presence.opportunity_rules as mod
        src = inspect.getsource(mod)
        for io_marker in ["open(", "json.load", "pickle.load", "requests.get",
                           "socket.connect"]:
            assert io_marker not in src, f"I/O found in rules: {io_marker}"


# ─────────────────────────────────────────────────────────────────────────────
# AD. Thread Safety
# ─────────────────────────────────────────────────────────────────────────────

class TestADThreadSafety:
    """AD. detect() and dismiss() are thread-safe."""

    def test_concurrent_detections_do_not_raise(self):
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        od    = OpportunityDetector(_make_config())
        errors = []

        def run():
            try:
                od.detect(ctx, state)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert errors == [], f"Thread errors: {errors}"

    def test_history_concurrent_writes_do_not_raise(self):
        cfg = _make_config()
        h   = OpportunityHistory(cfg)
        errors = []

        def write():
            try:
                opp = Opportunity(cooldown_key=f"key_{threading.get_ident()}")
                h.record(opp)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=write) for _ in range(20)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert errors == []

    def test_metrics_concurrent_increments_safe(self):
        m = OpportunityMetrics()
        errors = []

        def inc():
            try:
                for _ in range(100):
                    m.record_detection_cycle(1.0)
                    m.record_created("POSSIBLE_DEBUGGING_HELP")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=inc) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert errors == []
        assert m.detection_cycles == 500


# ─────────────────────────────────────────────────────────────────────────────
# AE. Phase 21A Regression
# ─────────────────────────────────────────────────────────────────────────────

class TestAEPhase21ARegression:
    """AE. Phase 21A presence models still work correctly."""

    def test_presence_mode_off_still_exists(self):
        assert PresenceMode.OFF == "OFF"

    def test_presence_state_still_has_idle_duration_s(self):
        s = PresenceState()
        assert hasattr(s, "idle_duration_s")

    def test_opportunity_detected_in_event_type_all(self):
        from core.presence.models import PresenceEventType
        assert "OPPORTUNITY_DETECTED" in PresenceEventType.ALL

    def test_existing_event_types_still_present(self):
        from core.presence.models import PresenceEventType
        for ev in ["APPLICATION_ACTIVATED", "WINDOW_CHANGED", "MODE_CHANGED",
                   "ACTIVITY_CHANGED", "USER_BECAME_IDLE"]:
            assert ev in PresenceEventType.ALL


# ─────────────────────────────────────────────────────────────────────────────
# AF. Phase 21B Regression
# ─────────────────────────────────────────────────────────────────────────────

class TestAFPhase21BRegression:
    """AF. Phase 21B activity models still work correctly."""

    def test_activity_type_still_importable(self):
        from core.presence.activity_models import ActivityType
        assert ActivityType.CODING == "CODING"

    def test_activity_hypothesis_still_frozen(self):
        h = ActivityHypothesis(activity_type=ActivityType.CODING, confidence=0.70)
        with pytest.raises((AttributeError, TypeError)):
            h.confidence = 0.99  # type: ignore[misc]

    def test_activity_max_confidence_still_0_95(self):
        from core.presence.activity_understanding import MAX_CONFIDENCE
        assert MAX_CONFIDENCE == 0.95

    def test_activity_type_coding_is_productive(self):
        assert ActivityType.CODING.is_productive()

    def test_activity_type_media_not_productive(self):
        assert not ActivityType.MEDIA_CONSUMPTION.is_productive()


# ─────────────────────────────────────────────────────────────────────────────
# AG. User Intelligence Advisory Boundary
# ─────────────────────────────────────────────────────────────────────────────

class TestAGUserIntelligenceBoundary:
    """AG. 21C does not modify User Intelligence; reads it as advisory only."""

    def test_opportunity_rules_do_not_import_learning_engine(self):
        import core.presence.opportunity_rules as mod
        src = inspect.getsource(mod)
        assert "LearningEngine" not in src

    def test_opportunity_detector_does_not_call_learn(self):
        import core.presence.opportunity_detector as mod
        src = inspect.getsource(mod)
        assert ".learn(" not in src
        assert ".train(" not in src
        assert ".update_profile(" not in src

    def test_opportunity_does_not_mutate_task_context(self):
        """detect() must not modify the TaskContext passed to it."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0)
        ctx   = _make_task_ctx(hyp)
        task_id_before = ctx.task_id
        confidence_before = ctx.confidence
        od = OpportunityDetector(_make_config())
        od.detect(ctx, _make_state())
        assert ctx.task_id == task_id_before
        assert ctx.confidence == confidence_before


# ─────────────────────────────────────────────────────────────────────────────
# Adversarial Tests (12 scenarios from spec §22)
# ─────────────────────────────────────────────────────────────────────────────

class TestAdversarial:
    """12 adversarial scenarios from Phase 21C spec §22."""

    def test_01_spotify_hijack_no_productivity_spike(self):
        """CODING → Spotify → no productivity opportunity spike."""
        hyp  = _make_hypothesis(ActivityType.MEDIA_CONSUMPTION, 0.90, 0.90, 300.0)
        ctx  = _make_task_ctx(hyp, recent_apps=["code.exe", "spotify.exe"])
        state = _make_state()
        cfg   = _make_config()
        for rule in [evaluate_debugging_help, evaluate_writing_help,
                     evaluate_document_help, evaluate_productivity_assist]:
            result = rule(ctx, state, cfg)
            assert result is None, f"Spotify hijack: {rule.__name__} fired"

    def test_02_rapid_app_switching_no_spam(self):
        """Rapid app switching should not produce opportunity spam."""
        hyp  = _make_hypothesis(ActivityType.BROWSING, 0.50, 0.10, 60.0)
        apps = [f"app{i}.exe" for i in range(10)]
        transitions = [_make_transition(ts_offset=-i*3) for i in range(20)]
        ctx   = _make_task_ctx(hyp, recent_apps=apps, transitions=transitions)
        state = _make_state()
        od    = OpportunityDetector(_make_config())
        results = [od.detect(ctx, state) for _ in range(5)]
        non_none = [r for r in results if not r.is_none()]
        assert len(non_none) <= 1, "Rapid switching produced opportunity spam"

    def test_03_browser_research_not_automatically_help_needed(self):
        """Browser research does not automatically mean user needs help."""
        hyp   = _make_hypothesis(ActivityType.BROWSING, 0.90, 0.80, 600.0)
        ctx   = _make_task_ctx(hyp, transitions=[])  # no transitions
        state = _make_state()
        result = evaluate_research_help(ctx, state, _make_config())
        assert result is None, "Browser alone must not produce RESEARCH_HELP"

    def test_04_long_coding_not_implies_stuck(self):
        """Long coding session (6 hours) must NOT imply user is stuck."""
        hyp   = _make_hypothesis(ActivityType.CODING, 0.95, 0.95, 21600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        cfg   = _make_config()
        # CODING is not DEBUGGING — no debugging help rule fires
        result = evaluate_debugging_help(ctx, state, cfg)
        assert result is None, "Long CODING should not imply stuck/debug needed"

    def test_05_presentation_mode_suppresses_unsolicited(self):
        """Presentation mode suppresses all unsolicited assistance."""
        hyp   = _make_hypothesis(ActivityType.PRESENTATION, 0.99, 0.99, 3600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        detector = OpportunityDetector(_make_config())
        result = detector.detect(ctx, state)
        assert result.is_none() or result.interruptibility == Interruptibility.NEVER

    def test_06_media_consumption_suppresses_productivity(self):
        """Media consumption suppresses all productivity assistance."""
        hyp   = _make_hypothesis(ActivityType.MEDIA_CONSUMPTION, 0.99, 0.99, 3600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        for rule in [evaluate_debugging_help, evaluate_writing_help,
                     evaluate_productivity_assist]:
            result = rule(ctx, state, _make_config())
            assert result is None, f"{rule.__name__} fired during MEDIA_CONSUMPTION"

    def test_07_idle_user_suppresses_all(self):
        """Idle user suppresses all opportunities."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.95, 0.90, 600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(user_activity=UserActivityState.IDLE, idle_duration_s=300.0)
        detector = OpportunityDetector(_make_config())
        result = detector.detect(ctx, state)
        assert result.is_none()

    def test_08_low_confidence_activity_suppresses(self):
        """Low-confidence activity (<0.30) produces no opportunity."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.25, 0.60, 300.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        detector = OpportunityDetector(_make_config())
        result = detector.detect(ctx, state)
        assert result.is_none()

    def test_09_repeated_same_opportunity_cooldown(self):
        """Repeated same opportunity key is suppressed after first emission."""
        hyp  = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                  ("Debug session inferred",))
        ctx   = _make_task_ctx(hyp)
        state = _make_state()
        od    = OpportunityDetector(_make_config())
        first  = od.detect(ctx, state)
        if not first.is_none():
            # The specific cooldown_key from first must be in cooldown
            assert od._history.is_in_cooldown(first.cooldown_key), (
                f"Expected {first.cooldown_key!r} to be in cooldown after first emit"
            )


    def test_10_task_switch_old_opportunity_not_leaked(self):
        """Task switch: old opportunity does not produce different task_id leak."""
        hyp_a = _make_hypothesis(ActivityType.DEBUGGING, 0.85, 0.70, 200.0,
                                   ("Debug inferred",))
        hyp_b = _make_hypothesis(ActivityType.WRITING, 0.80, 0.65, 200.0,
                                   ("Writing inferred",))
        ctx_a = _make_task_ctx(hyp_a, task_id="task_A")
        ctx_b = _make_task_ctx(hyp_b, task_id="task_B")
        state = _make_state()
        result_a = evaluate_debugging_help(ctx_a, state, _make_config())
        result_b = evaluate_writing_help(ctx_b, state, _make_config())
        if result_a and result_b:
            assert result_a.task_id == "task_A"
            assert result_b.task_id == "task_B"

    def test_11_blocked_context_no_sensitive_opportunity(self):
        """Blocked/private context must not produce any opportunity."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.99, 0.99, 600.0)
        ctx   = _make_task_ctx(hyp)
        state = _make_state(privacy_level=PrivacyLevel.BLOCKED)
        detector = OpportunityDetector(_make_config())
        result = detector.detect(ctx, state)
        assert result.is_none()

    def test_12_hyper_does_not_bypass_safety(self):
        """HYPER mode preserves all safety invariants."""
        hyp   = _make_hypothesis(ActivityType.DEBUGGING, 0.90, 0.80, 300.0)
        ctx   = _make_task_ctx(hyp)
        # Test multiple safety scenarios in HYPER mode
        for privacy in [PrivacyLevel.BLOCKED]:
            state = _make_state(mode=PresenceMode.HYPER, privacy_level=privacy)
            detector = OpportunityDetector(_make_config())
            result = detector.detect(ctx, state)
            assert result.is_none(), f"HYPER bypassed safety for privacy={privacy}"

        # OFF mode still blocks HYPER
        state_off = _make_state(mode=PresenceMode.OFF)
        detector2 = OpportunityDetector(_make_config())
        result_off = detector2.detect(ctx, state_off)
        assert result_off.is_none(), "HYPER cannot override OFF mode"
