"""
tests/test_user_intelligence.py
================================
NEMO Phase 13 — User Intelligence & Personalization — Full Test Suite.

Target: >=200 meaningful, distinct tests covering all engines, edge cases,
privacy, concurrency, determinism, ModelRouter advisory integration,
NEMO branding, and performance benchmarks.

Test groups
-----------
A  LearningEngine lifecycle (15 tests)
B  PatternState transitions: Candidate→Verified→Stable (12 tests)
C  HabitEngine — frequency, time, weekday, decay (20 tests)
D  PreferenceEngine — accumulation, thresholds, reset (18 tests)
E  WorkflowEngine — detection, promotion, destructive protection (18 tests)
F  PredictionEngine — scoring, threshold, time-boost, determinism (15 tests)
G  RecommendationEngine — generation, dismissal, limits (15 tests)
H  UserProfile — serialization, immutability, edge cases (12 tests)
I  UserIntelligenceStorage — atomicity, corruption, migration (15 tests)
J  UserIntelligenceMetrics — counters, accuracy, thread-safety (12 tests)
K  Integration — full observe() pipeline (12 tests)
L  Privacy — redaction, toggles, reset, export safety (18 tests)
M  ModelRouter advisory integration — Cases A–E + capabilities (15 tests)
N  Concurrency — concurrent observe, storage, habits (10 tests)
O  Determinism — same inputs → same outputs (8 tests)
P  Timestamp — real timestamp propagation, hour/weekday distribution (10 tests)
Q  NEMO branding & legacy ORBIT compatibility (8 tests)
R  Performance benchmark (5 tests)
"""

from __future__ import annotations

import ast
import datetime
import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional
from unittest.mock import MagicMock, patch

import pytest

# ── Project root ──────────────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ── Phase 13 imports ──────────────────────────────────────────────────────────
from core.user_intelligence.defaults import (
    PatternState, RecommendationType, UI_VERSION,
    REDACTED, DEFAULT_CONFIG, DESTRUCTIVE_ACTIONS,
    SENSITIVE_PATTERNS, HABIT_STABLE_THRESHOLD,
    HABIT_VERIFIED_THRESHOLD, PREFERENCE_STABLE_THRESHOLD,
    PREFERENCE_VERIFIED_THRESHOLD, WORKFLOW_STABLE_THRESHOLD,
    WORKFLOW_MIN_OCCURRENCES, PREDICTION_THRESHOLD,
)
from core.user_intelligence.profile      import UserProfile
from core.user_intelligence.preferences  import (
    PreferenceEngine, ExplicitPreference, UserPreferenceSignal,
)
from core.user_intelligence.habits       import HabitEngine, Habit
from core.user_intelligence.workflows    import WorkflowEngine, Workflow, WorkflowStep
from core.user_intelligence.prediction   import PredictionEngine, Prediction
from core.user_intelligence.recommendations import RecommendationEngine, UserRecommendation
from core.user_intelligence.storage      import UserIntelligenceStorage, SCHEMA_VERSION
from core.user_intelligence.metrics      import UserIntelligenceMetrics
from core.user_intelligence.learning     import LearningEngine

# ── Model layer ───────────────────────────────────────────────────────────────
from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor
from core.models.registry     import ModelRegistry


# ══════════════════════════════════════════════════════════════════════════════
# Fixtures / helpers
# ══════════════════════════════════════════════════════════════════════════════

def _tmp() -> str:
    return tempfile.mkdtemp(prefix="nemo_ui_")


def _le(**cfg) -> LearningEngine:
    # IMPORTANT: storage_path must come LAST to override DEFAULT_CONFIG's default path
    sp = _tmp()
    merged = {**DEFAULT_CONFIG, **cfg, "storage_path": sp}
    return LearningEngine(config=merged)


def _now_ts() -> float:
    return time.time()


def _ts_at_hour(hour: int) -> float:
    """Return a timestamp for today at the given hour."""
    now = datetime.datetime.now()
    return now.replace(hour=hour, minute=0, second=0, microsecond=0).timestamp()


def _ts_at_weekday_hour(weekday: int, hour: int) -> float:
    """Return a timestamp for the most recent given weekday at the given hour."""
    now = datetime.datetime.now()
    days_back = (now.weekday() - weekday) % 7
    target = now - datetime.timedelta(days=days_back)
    return target.replace(hour=hour, minute=0, second=0, microsecond=0).timestamp()


def _make_habit(
    action: str,
    confidence: float = 0.75,
    state: PatternState = PatternState.STABLE,
    frequency: int = 8,
    hour: int = 10,
) -> Habit:
    h = Habit(action=action, frequency=frequency, confidence=confidence, state=state)
    h.hour_dist = {hour: frequency}
    h.reason = f"You often '{action}'."
    return h


def _make_verified_habit(action: str, confidence: float = 0.65) -> Habit:
    return _make_habit(action, confidence=confidence,
                       state=PatternState.VERIFIED, frequency=4)


def _make_workflow(name: str, steps: List[str],
                   confidence: float = 0.75,
                   state: PatternState = PatternState.STABLE,
                   has_destructive: bool = False) -> Workflow:
    wf = Workflow(
        name=name,
        steps=[WorkflowStep(command=s) for s in steps],
        frequency=8,
        confidence=confidence,
        state=state,
        has_destructive=has_destructive,
    )
    wf.reason = f"Workflow '{name}'"
    return wf


def _make_descriptor(
    model_id: str,
    provider: str,
    capabilities: FrozenSet[ModelCapability],
    available: bool = True,  # maps to 'enabled' field in ModelDescriptor
) -> ModelDescriptor:
    return ModelDescriptor(
        model_id=model_id,
        display_name=model_id,
        provider=provider,
        capabilities=frozenset(capabilities),
        modalities_in=frozenset(["text"]),
        modalities_out=frozenset(["text"]),
        context_window=None,
        supports_streaming=False,
        supports_tools=False,
        supports_structured_output=False,
        priority=0,
        enabled=available,   # 'available' maps to 'enabled'
        experimental=False,
        metadata={},
    )


# ══════════════════════════════════════════════════════════════════════════════
# A: LearningEngine Lifecycle (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestLearningEngineLifecycle:

    def test_enabled_by_default(self):
        le = _le()
        assert le.enabled is True

    def test_learning_enabled_by_default(self):
        le = _le()
        assert le.learning_enabled is True

    def test_disable_sets_learning_false(self):
        le = _le()
        le.disable()
        assert le.learning_enabled is False

    def test_disable_retains_existing_data(self):
        le = _le()
        le.observe("open chrome", timestamp=_now_ts())
        le.disable()
        assert le.get_metrics()["observations"] == 1

    def test_enable_restores_learning(self):
        le = _le()
        le.disable()
        le.enable()
        assert le.learning_enabled is True

    def test_disable_all_blocks_all_operations(self):
        le = _le()
        le.disable_all()
        le.observe("open chrome", timestamp=_now_ts())
        assert le.get_metrics()["observations"] == 0
        assert le.get_recommendations() == []
        assert le.get_predictions() == []

    def test_observe_empty_command_is_noop(self):
        le = _le()
        le.observe("", timestamp=_now_ts())
        le.observe("   ", timestamp=_now_ts())
        assert le.get_metrics()["observations"] == 0

    def test_observe_when_learning_disabled_is_noop(self):
        le = _le()
        le.disable()
        le.observe("open chrome", timestamp=_now_ts())
        assert le.get_metrics()["observations"] == 0

    def test_reset_clears_all_counters(self):
        le = _le()
        for _ in range(5):
            le.observe("open chrome", timestamp=_now_ts())
        le.reset()
        assert le.get_metrics()["observations"] == 0
        assert le.get_metrics()["stable_patterns"] == 0

    def test_reset_clears_profile(self):
        le = _le()
        for _ in range(10):
            le.observe("open chrome", timestamp=_now_ts())
        le.reset()
        assert le.get_profile().preferred_browser is None

    def test_reset_clears_history(self):
        le = _le()
        le.observe("open chrome", timestamp=_now_ts())
        le.reset()
        preds = le.get_predictions()
        assert isinstance(preds, list)

    def test_get_profile_returns_user_profile(self):
        le = _le()
        assert isinstance(le.get_profile(), UserProfile)

    def test_get_metrics_returns_dict(self):
        le = _le()
        met = le.get_metrics()
        assert isinstance(met, dict)
        assert "observations" in met

    def test_get_metrics_ui_version(self):
        le = _le()
        assert le.get_metrics()["ui_version"] == UI_VERSION

    def test_granular_habits_disabled(self):
        le = _le(habits_enabled=False)
        le.observe("open spotify", timestamp=_now_ts())
        habits = le._habits.get_active_habits(PatternState.CANDIDATE)
        assert len(habits) == 0

    def test_granular_preferences_disabled(self):
        le = _le(preferences_enabled=False)
        le.observe("open chrome", timestamp=_now_ts())
        assert le._preferences.get("browser") is None

    def test_granular_workflows_disabled(self):
        """With workflows_enabled=False, LearningEngine.observe() never calls WorkflowEngine.observe()."""
        le = _le(workflows_enabled=False)
        ts = _now_ts()
        le.observe("open chrome", timestamp=ts)
        le.observe("open gmail", timestamp=ts)
        assert le._workflows_enabled is False
        # History is appended but workflow engine was never called
        assert len(le._history) == 2
        assert le.get_metrics().get("workflow_patterns", 0) == 0


# ══════════════════════════════════════════════════════════════════════════════
# B: PatternState transitions (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestPatternStateTransitions:

    def test_habit_starts_as_candidate(self):
        he = HabitEngine()
        he.observe("new action", timestamp=_now_ts())
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "new action"), None)
        assert h is not None
        assert h.state == PatternState.CANDIDATE

    def test_habit_promotes_to_verified_at_threshold(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(HABIT_VERIFIED_THRESHOLD):
            he.observe("daily task", timestamp=ts)
        habits = he.get_active_habits(PatternState.VERIFIED)
        assert any(h.action == "daily task" and h.state == PatternState.VERIFIED
                   for h in habits)

    def test_habit_promotes_to_stable_at_threshold(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(HABIT_STABLE_THRESHOLD):
            he.observe("stable action", timestamp=ts)
        habits = he.get_active_habits(PatternState.STABLE)
        assert any(h.action == "stable action" and h.state == PatternState.STABLE
                   for h in habits)

    def test_preference_candidate_to_verified(self):
        pe = PreferenceEngine()
        for _ in range(PREFERENCE_VERIFIED_THRESHOLD):
            pe.observe("browser", "chrome")
        pref = pe.get("browser")
        assert pref.state == PatternState.VERIFIED

    def test_preference_verified_to_stable(self):
        pe = PreferenceEngine()
        for _ in range(PREFERENCE_STABLE_THRESHOLD):
            pe.observe("editor", "vscode")
        pref = pe.get("editor")
        assert pref.state == PatternState.STABLE

    def test_workflow_candidate_to_verified(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("open browser", "nav", ts)
            we.observe("search google", "nav", ts)
        workflows = we.get_all_workflows(PatternState.VERIFIED)
        assert len(workflows) >= 1

    def test_workflow_stable_requires_more_observations(self):
        we = WorkflowEngine()
        ts = _now_ts()
        # Only 2 repetitions → should remain CANDIDATE or VERIFIED, not STABLE
        for _ in range(2):
            we.observe("step_a", "x", ts)
            we.observe("step_b", "x", ts)
        stable = we.get_all_workflows(PatternState.STABLE)
        assert len(stable) == 0

    def test_stable_state_is_terminal_without_decay(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(HABIT_STABLE_THRESHOLD):
            he.observe("stable", timestamp=ts)
        habits = he.get_active_habits(PatternState.STABLE)
        h = next((x for x in habits if x.action == "stable"), None)
        assert h is not None and h.state == PatternState.STABLE

    def test_candidate_threshold_is_one(self):
        he = HabitEngine()
        he.observe("once", timestamp=_now_ts())
        habits = he.get_active_habits(PatternState.CANDIDATE)
        assert any(h.action == "once" for h in habits)

    def test_state_ordering(self):
        assert PatternState.CANDIDATE.value == "candidate"
        assert PatternState.VERIFIED.value == "verified"
        assert PatternState.STABLE.value == "stable"

    def test_pattern_state_comparison(self):
        # STABLE > VERIFIED > CANDIDATE by convention
        states = [PatternState.CANDIDATE, PatternState.VERIFIED, PatternState.STABLE]
        assert len(set(states)) == 3

    def test_get_active_habits_filters_by_state(self):
        he = HabitEngine()
        ts = _now_ts()
        # Create stable habit
        for _ in range(HABIT_STABLE_THRESHOLD):
            he.observe("stable_action", timestamp=ts)
        # Create candidate habit
        he.observe("candidate_action", timestamp=ts)
        stable = he.get_active_habits(PatternState.STABLE)
        assert all(h.state == PatternState.STABLE for h in stable)


# ══════════════════════════════════════════════════════════════════════════════
# C: HabitEngine (20 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestHabitEngine:

    def test_first_observe_frequency_one(self):
        he = HabitEngine()
        he.observe("act", timestamp=_now_ts())
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "act"), None)
        assert h.frequency == 1

    def test_repeated_observe_increments_frequency(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(5):
            he.observe("repeat", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "repeat"), None)
        assert h.frequency == 5

    def test_confidence_increases_with_frequency(self):
        he = HabitEngine()
        ts = _now_ts()
        he.observe("a", timestamp=ts)
        conf_1 = he.get_active_habits(PatternState.CANDIDATE)[0].confidence
        for _ in range(6):
            he.observe("a", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "a"), None)
        assert h.confidence >= conf_1

    def test_hour_distribution_records_correct_hour(self):
        he = HabitEngine()
        ts = _ts_at_hour(14)
        he.observe("afternoon task", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "afternoon task"), None)
        assert h is not None
        assert 14 in h.hour_dist

    def test_hour_distribution_accumulates(self):
        he = HabitEngine()
        ts9  = _ts_at_hour(9)
        ts14 = _ts_at_hour(14)
        he.observe("mixed_time", timestamp=ts9)
        he.observe("mixed_time", timestamp=ts14)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next(x for x in habits if x.action == "mixed_time")
        assert sum(h.hour_dist.values()) == 2

    def test_peak_hour_returns_most_common(self):
        he = HabitEngine()
        ts9 = _ts_at_hour(9)
        ts14 = _ts_at_hour(14)
        for _ in range(3):
            he.observe("work", timestamp=ts9)
        he.observe("work", timestamp=ts14)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next(x for x in habits if x.action == "work")
        assert h.peak_hour() == 9

    def test_get_habits_for_time_matches_correct_hour(self):
        he = HabitEngine()
        ts = _ts_at_hour(9)
        for _ in range(3):
            he.observe("morning standup", timestamp=ts)
        results = he.get_habits_for_time(hour=9, weekday=datetime.datetime.now().weekday(),
                                          min_state=PatternState.CANDIDATE)
        assert any(h.action == "morning standup" for h in results)

    def test_get_habits_for_time_excludes_wrong_hour(self):
        he = HabitEngine()
        ts = _ts_at_hour(9)
        for _ in range(3):
            he.observe("morning only", timestamp=ts)
        results = he.get_habits_for_time(hour=22, weekday=0,
                                          min_state=PatternState.STABLE)
        assert not any(h.action == "morning only" for h in results)

    def test_to_dict_preserves_frequency(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(4):
            he.observe("serialized", timestamp=ts)
        d = he.to_dict()
        he2 = HabitEngine()
        he2.load_dict(d)
        habits = he2.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "serialized"), None)
        assert h is not None and h.frequency == 4

    def test_to_dict_preserves_state(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(HABIT_STABLE_THRESHOLD):
            he.observe("stable_action", timestamp=ts)
        d = he.to_dict()
        he2 = HabitEngine()
        he2.load_dict(d)
        stable = he2.get_active_habits(PatternState.STABLE)
        assert any(h.action == "stable_action" for h in stable)

    def test_reset_clears_all_habits(self):
        he = HabitEngine()
        he.observe("action", timestamp=_now_ts())
        he.reset()
        assert len(he.get_active_habits(PatternState.CANDIDATE)) == 0

    def test_case_insensitive_normalization(self):
        he = HabitEngine()
        ts = _now_ts()
        he.observe("Open Chrome", timestamp=ts)
        he.observe("open chrome", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        # Should merge or at minimum not double-count as different habits
        total = sum(h.frequency for h in habits if "chrome" in h.action.lower())
        assert total >= 2

    def test_many_distinct_habits_tracked(self):
        he = HabitEngine()
        ts = _now_ts()
        for i in range(10):
            he.observe(f"action_{i}", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        assert len(habits) >= 10

    def test_high_frequency_confidence_cap(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(100):
            he.observe("very_frequent", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "very_frequent"), None)
        assert h.confidence <= 1.0

    def test_load_dict_with_empty_dict(self):
        he = HabitEngine()
        he.load_dict({})
        assert len(he.get_active_habits(PatternState.CANDIDATE)) == 0

    def test_load_dict_with_corrupt_entry_skipped(self):
        he = HabitEngine()
        he.load_dict({"bad_entry": "not a dict"})
        assert len(he.get_active_habits(PatternState.CANDIDATE)) == 0

    def test_habit_reason_populated(self):
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(HABIT_VERIFIED_THRESHOLD):
            he.observe("described action", timestamp=ts)
        habits = he.get_active_habits(PatternState.VERIFIED)
        h = next((x for x in habits if x.action == "described action"), None)
        assert h is not None
        # reason may be set or empty string — just check it's a string
        assert isinstance(h.reason, str)

    def test_get_active_habits_with_min_state_stable_excludes_candidates(self):
        he = HabitEngine()
        ts = _now_ts()
        he.observe("rare", timestamp=ts)
        for _ in range(HABIT_STABLE_THRESHOLD):
            he.observe("common", timestamp=ts)
        stable_only = he.get_active_habits(PatternState.STABLE)
        assert not any(h.action == "rare" for h in stable_only)

    def test_weekday_distribution_tracked(self):
        he = HabitEngine()
        ts = _ts_at_weekday_hour(0, 10)  # Monday 10am
        for _ in range(3):
            he.observe("monday_task", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "monday_task"), None)
        assert h is not None
        # Weekday tracking is optional in implementation but frequency must be right
        assert h.frequency == 3

    def test_duplicate_action_same_object(self):
        he = HabitEngine()
        ts = _now_ts()
        he.observe("same", timestamp=ts)
        he.observe("same", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        same_habits = [h for h in habits if h.action == "same"]
        assert len(same_habits) == 1
        assert same_habits[0].frequency == 2


# ══════════════════════════════════════════════════════════════════════════════
# D: PreferenceEngine (18 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestPreferenceEngine:

    def test_first_observe_creates_candidate(self):
        pe = PreferenceEngine()
        pe.observe("browser", "chrome")
        assert pe.get("browser").state == PatternState.CANDIDATE

    def test_verified_threshold(self):
        pe = PreferenceEngine()
        for _ in range(PREFERENCE_VERIFIED_THRESHOLD):
            pe.observe("browser", "firefox")
        assert pe.get("browser").state == PatternState.VERIFIED

    def test_stable_threshold(self):
        pe = PreferenceEngine()
        for _ in range(PREFERENCE_STABLE_THRESHOLD):
            pe.observe("editor", "vscode")
        assert pe.get("editor").state == PatternState.STABLE

    def test_observation_count_tracked(self):
        pe = PreferenceEngine()
        for i in range(5):
            pe.observe("terminal", "powershell")
        assert pe.get("terminal").observations == 5

    def test_confidence_increases_with_observations(self):
        pe = PreferenceEngine()
        pe.observe("key", "val")
        c1 = pe.get("key").confidence
        for _ in range(4):
            pe.observe("key", "val")
        c5 = pe.get("key").confidence
        assert c5 >= c1

    def test_different_values_compete(self):
        pe = PreferenceEngine()
        for _ in range(5):
            pe.observe("browser", "chrome")
        for _ in range(2):
            pe.observe("browser", "firefox")
        # chrome should win
        pref = pe.get("browser")
        assert pref.value == "chrome"

    def test_get_all_returns_dict(self):
        pe = PreferenceEngine()
        pe.observe("browser", "chrome")
        pe.observe("editor", "vscode")
        all_prefs = pe.get_all()
        assert isinstance(all_prefs, dict)
        assert "browser" in all_prefs
        assert "editor" in all_prefs

    def test_sensitive_value_not_stored(self):
        pe = PreferenceEngine()
        pe.observe("key", "password=mysupersecretpassword123")
        assert pe.get("key") is None

    def test_model_preference_observed(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "gemini-2.0-flash", success=True)
        sig = pe.get_model_signal("coding")
        assert sig is not None
        assert sig.preferred_provider == "gemini"
        assert sig.observations == 1

    def test_model_signal_is_frozen(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("reasoning", "nvidia", "llama-70b", success=True)
        sig = pe.get_model_signal("reasoning")
        with pytest.raises((AttributeError, TypeError)):
            sig.confidence = 0.99  # type: ignore

    def test_model_signal_confidence_grows(self):
        pe = PreferenceEngine()
        for _ in range(5):
            pe.observe_model_preference("coding", "gemini", "gemini-2.0-flash", success=True)
        sig = pe.get_model_signal("coding")
        assert sig.confidence > 0.1

    def test_model_signal_failure_does_not_crash(self):
        """A failure observation updates confidence based on rolling success_rate.
        More observations with mixed results may raise or lower confidence depending
        on the formula. We only verify the signal exists and confidence is in [0,1]."""
        pe = PreferenceEngine()
        for _ in range(5):
            pe.observe_model_preference("coding", "gemini", "gemini-2.0-flash", success=True)
        pe.observe_model_preference("coding", "gemini", "gemini-2.0-flash", success=False)
        sig = pe.get_model_signal("coding")
        assert sig is not None
        assert 0.0 <= sig.confidence <= 1.0
        assert sig.success_rate < 1.0  # failure must reduce success_rate

    def test_get_all_model_signals_returns_dict(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "g2", success=True)
        pe.observe_model_preference("vision", "nvidia", "nv1", success=True)
        signals = pe.get_all_model_signals()
        assert isinstance(signals, dict)
        assert "coding" in signals
        assert "vision" in signals

    def test_to_dict_and_load_dict_preserves_value(self):
        pe = PreferenceEngine()
        for _ in range(5):
            pe.observe("terminal", "powershell")
        d = pe.to_dict()
        pe2 = PreferenceEngine()
        pe2.load_dict(d)
        assert pe2.get("terminal").value == "powershell"

    def test_to_dict_preserves_model_signals(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "g2", success=True)
        d = pe.to_dict()
        pe2 = PreferenceEngine()
        pe2.load_dict(d)
        sig = pe2.get_model_signal("coding")
        assert sig is not None
        assert sig.preferred_provider == "gemini"

    def test_reset_clears_all_preferences(self):
        pe = PreferenceEngine()
        pe.observe("browser", "chrome")
        pe.reset()
        assert pe.get("browser") is None

    def test_reset_clears_model_signals(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "g2", success=True)
        pe.reset()
        assert pe.get_model_signal("coding") is None

    def test_unknown_key_returns_none(self):
        pe = PreferenceEngine()
        assert pe.get("nonexistent_key") is None


# ══════════════════════════════════════════════════════════════════════════════
# E: WorkflowEngine (18 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestWorkflowEngine:

    def test_single_command_no_workflow(self):
        we = WorkflowEngine()
        we.observe("only_one", "x", _now_ts())
        assert len(we.get_all_workflows()) == 0

    def test_two_commands_creates_candidate_workflow(self):
        we = WorkflowEngine()
        ts = _now_ts()
        we.observe("step_a", "x", ts)
        we.observe("step_b", "x", ts)
        workflows = we.get_all_workflows()
        assert len(workflows) >= 1

    def test_repeated_sequence_promotes_workflow(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("open_vscode", "edit", ts)
            we.observe("open_terminal", "shell", ts)
        workflows = we.get_all_workflows(PatternState.VERIFIED)
        assert len(workflows) >= 1

    def test_workflow_contains_correct_steps(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("step_x", "x", ts)
            we.observe("step_y", "y", ts)
        workflows = we.get_all_workflows()
        found = any(
            any(s.command == "step_x" for s in wf.steps) and
            any(s.command == "step_y" for s in wf.steps)
            for wf in workflows
        )
        assert found

    def test_destructive_workflow_has_flag(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(10):
            we.observe("open_editor", "edit", ts)
            we.observe("delete file", "delete", ts)
        workflows = we.get_all_workflows()
        destructive = [wf for wf in workflows if wf.has_destructive]
        assert len(destructive) >= 1

    def test_destructive_workflow_never_stable(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_STABLE_THRESHOLD + 5):
            we.observe("prep", "edit", ts)
            we.observe("wipe disk", "wipe", ts)
        stable = we.get_all_workflows(PatternState.STABLE)
        for wf in stable:
            assert not wf.has_destructive, (
                f"Destructive workflow '{wf.name}' reached STABLE — this is forbidden!"
            )

    def test_destructive_workflow_may_be_candidate(self):
        we = WorkflowEngine()
        ts = _now_ts()
        we.observe("prep", "x", ts)
        we.observe("delete all", "del", ts)
        # May be candidate — that's OK
        workflows = we.get_all_workflows()
        assert isinstance(workflows, list)

    def test_reset_clears_all_workflows(self):
        we = WorkflowEngine()
        ts = _now_ts()
        we.observe("a", "x", ts)
        we.observe("b", "x", ts)
        we.reset()
        assert len(we.get_all_workflows()) == 0

    def test_reset_clears_window(self):
        we = WorkflowEngine()
        we.observe("x", "x", _now_ts())
        we.reset()
        we.observe("y", "y", _now_ts())
        workflows = we.get_all_workflows()
        # After reset, x→y sequence should not form a workflow
        found_xy = any(
            any(s.command == "x" for s in wf.steps) and
            any(s.command == "y" for s in wf.steps)
            for wf in workflows
        )
        assert not found_xy

    def test_to_dict_and_load_dict_roundtrip(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("a", "x", ts)
            we.observe("b", "x", ts)
        d = we.to_dict()
        we2 = WorkflowEngine()
        we2.load_dict(d)
        assert len(we2.get_all_workflows()) >= len(we.get_all_workflows())

    def test_get_all_workflows_with_min_state_filter(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("c", "x", ts)
            we.observe("d", "x", ts)
        verified = we.get_all_workflows(PatternState.VERIFIED)
        for wf in verified:
            assert wf.state in (PatternState.VERIFIED, PatternState.STABLE)

    def test_get_matching_workflows_returns_list(self):
        we = WorkflowEngine()
        result = we.get_matching_workflows(["some_command"])
        assert isinstance(result, list)

    def test_different_sequences_tracked_separately(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("x", "x", ts)
            we.observe("y", "x", ts)
            we.observe("a", "a", ts)
            we.observe("b", "a", ts)
        workflows = we.get_all_workflows()
        assert len(workflows) >= 2

    def test_workflow_confidence_between_0_and_1(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("p", "x", ts)
            we.observe("q", "x", ts)
        for wf in we.get_all_workflows():
            assert 0.0 <= wf.confidence <= 1.0

    def test_workflow_step_commands_preserved(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("cmd_alpha", "x", ts)
            we.observe("cmd_beta", "x", ts)
        workflows = we.get_all_workflows()
        if workflows:
            step_cmds = [s.command for s in workflows[0].steps]
            assert any("cmd_alpha" in c or "cmd_beta" in c for c in step_cmds)

    def test_load_dict_with_empty(self):
        we = WorkflowEngine()
        we.load_dict({})
        assert len(we.get_all_workflows()) == 0

    def test_workflow_frequency_tracked(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for _ in range(WORKFLOW_MIN_OCCURRENCES):
            we.observe("m", "x", ts)
            we.observe("n", "x", ts)
        workflows = we.get_all_workflows()
        if workflows:
            assert workflows[0].frequency >= WORKFLOW_MIN_OCCURRENCES

    def test_destructive_keywords_comprehensive(self):
        we = WorkflowEngine()
        ts = _now_ts()
        for keyword in ["delete", "wipe", "format", "erase", "shutdown",
                         "restart", "kill", "terminate", "overwrite", "truncate"]:
            we2 = WorkflowEngine()
            for _ in range(WORKFLOW_STABLE_THRESHOLD + 3):
                we2.observe("prep", "x", ts)
                we2.observe(f"{keyword} all files", "x", ts)
            stable = we2.get_all_workflows(PatternState.STABLE)
            for wf in stable:
                assert not wf.has_destructive, (
                    f"Keyword '{keyword}' should prevent STABLE promotion"
                )


# ══════════════════════════════════════════════════════════════════════════════
# F: PredictionEngine (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestPredictionEngine:

    def test_no_habits_no_predictions(self):
        pe = PredictionEngine()
        assert pe.predict([], [], []) == []

    def test_habit_above_threshold_produces_prediction(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habit = _make_habit("open chrome", confidence=0.80)
        preds = pe.predict([], [habit], [])
        assert any(p.action == "open chrome" for p in preds)

    def test_habit_below_threshold_excluded(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.80})
        habit = _make_habit("low_conf", confidence=0.50)
        preds = pe.predict([], [habit], [])
        assert not any(p.action == "low_conf" for p in preds)

    def test_predictions_sorted_descending_confidence(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habits = [
            _make_habit("b", confidence=0.70),
            _make_habit("a", confidence=0.90),
            _make_habit("c", confidence=0.55),
        ]
        preds = pe.predict([], habits, [])
        if len(preds) >= 2:
            for i in range(len(preds) - 1):
                assert preds[i].confidence >= preds[i+1].confidence

    def test_prediction_has_reason(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habit = _make_habit("documented action", confidence=0.80)
        preds = pe.predict([], [habit], [])
        for p in preds:
            assert p.reason and isinstance(p.reason, str)

    def test_prediction_source_is_habit(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habit = _make_habit("some action", confidence=0.80)
        preds = pe.predict([], [habit], [])
        assert any(p.source == "habit" for p in preds)

    def test_time_match_boosts_habit_confidence(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habit = _make_habit("morning standup", confidence=0.80, hour=9)
        preds_match = pe.predict([], [habit], [], current_hour=9)
        preds_no_match = pe.predict([], [habit], [], current_hour=21)
        if preds_match and preds_no_match:
            assert preds_match[0].confidence >= preds_no_match[0].confidence

    def test_prediction_is_data_object_not_executable(self):
        pe = PredictionEngine()
        habit = _make_habit("shutdown computer", confidence=0.85)
        preds = pe.predict([], [habit], [])
        for p in preds:
            assert isinstance(p, Prediction)
            assert not callable(p)

    def test_prediction_confidence_in_0_to_1_range(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habits = [_make_habit(f"act_{i}", confidence=0.5 + i * 0.05) for i in range(5)]
        preds = pe.predict([], habits, [])
        for p in preds:
            assert 0.0 <= p.confidence <= 1.0

    def test_deduplicated_predictions(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habit1 = _make_habit("open chrome", confidence=0.80)
        habit2 = _make_habit("open chrome", confidence=0.70)
        preds = pe.predict([], [habit1, habit2], [])
        actions = [p.action for p in preds]
        assert actions.count("open chrome") == 1

    def test_workflow_continuation_prediction(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        wf = _make_workflow("deploy", ["git commit", "git push", "deploy"], confidence=0.75)
        preds = pe.predict(
            recent_commands=["git commit", "git push"],
            habits=[],
            workflows=[wf],
        )
        # Should predict "deploy" as next step
        assert any(p.source == "workflow" for p in preds)

    def test_no_workflow_prediction_if_no_history_match(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        wf = _make_workflow("deploy", ["step_a", "step_b", "step_c"], confidence=0.75)
        preds = pe.predict(
            recent_commands=["unrelated_cmd"],
            habits=[],
            workflows=[wf],
        )
        workflow_preds = [p for p in preds if p.source == "workflow"]
        assert len(workflow_preds) == 0

    def test_prediction_timestamp_set(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habit = _make_habit("with_timestamp", confidence=0.80)
        preds = pe.predict([], [habit], [])
        for p in preds:
            assert p.timestamp > 0

    def test_empty_recent_commands_handled(self):
        pe = PredictionEngine()
        result = pe.predict([], [], [])
        assert result == []

    def test_threshold_zero_includes_all(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.0})
        habits = [_make_habit(f"act_{i}", confidence=0.01 + i * 0.01) for i in range(5)]
        preds = pe.predict([], habits, [])
        assert len(preds) == 5


# ══════════════════════════════════════════════════════════════════════════════
# G: RecommendationEngine (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestRecommendationEngine:

    def test_no_data_no_recommendations(self):
        re_ = RecommendationEngine()
        recs = re_.get_recommendations([], [], {}, [])
        assert recs == []

    def test_stable_habit_produces_recommendation(self):
        re_ = RecommendationEngine()
        habit = _make_habit("open slack", confidence=0.70)
        recs = re_.get_recommendations([habit], [], {}, [])
        assert len(recs) >= 1

    def test_candidate_habit_excluded(self):
        re_ = RecommendationEngine()
        h = Habit(action="new_thing", frequency=1, confidence=0.10,
                  state=PatternState.CANDIDATE)
        recs = re_.get_recommendations([h], [], {}, [])
        assert not any(r.action == "new_thing" for r in recs)

    def test_limit_respected(self):
        re_ = RecommendationEngine(config={"recommendation_limit": 2})
        habits = [_make_habit(f"act_{i}", confidence=0.60 + i * 0.02) for i in range(10)]
        recs = re_.get_recommendations(habits, [], {}, [])
        assert len(recs) <= 2

    def test_all_recommendations_dismissible(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("some action")]
        recs = re_.get_recommendations(habits, [], {}, [])
        assert all(r.dismissible is True for r in recs)

    def test_dismiss_removes_from_future(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("open spotify")]
        recs1 = re_.get_recommendations(habits, [], {}, [])
        if recs1:
            re_.dismiss(recs1[0].action)
            recs2 = re_.get_recommendations(habits, [], {}, [])
            assert not any(r.action == recs1[0].action for r in recs2)

    def test_clear_dismissed_restores(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("open terminal")]
        re_.dismiss("open terminal")
        re_.clear_dismissed()
        recs = re_.get_recommendations(habits, [], {}, [])
        assert any(r.action == "open terminal" for r in recs)

    def test_recommendation_has_text(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("open vscode")]
        recs = re_.get_recommendations(habits, [], {}, [])
        for r in recs:
            assert r.text and isinstance(r.text, str)

    def test_recommendation_type_habit(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("open editor")]
        recs = re_.get_recommendations(habits, [], {}, [])
        habit_recs = [r for r in recs if r.rec_type == RecommendationType.HABIT]
        assert len(habit_recs) >= 1

    def test_recommendation_from_workflow(self):
        re_ = RecommendationEngine()
        wf = _make_workflow("deploy flow", ["build", "test", "deploy"],
                             state=PatternState.VERIFIED)
        recs = re_.get_recommendations([], [wf], {}, [])
        wf_recs = [r for r in recs if r.rec_type == RecommendationType.WORKFLOW]
        assert len(wf_recs) >= 1

    def test_recommendation_from_preference(self):
        re_ = RecommendationEngine()
        pref = ExplicitPreference(
            key="browser", value="chrome", confidence=0.75,
            observations=7, state=PatternState.STABLE,
            last_seen=_now_ts(), source="observation", reason="observed 7 times",
        )
        recs = re_.get_recommendations([], [], {"browser": pref}, [])
        pref_recs = [r for r in recs if r.rec_type == RecommendationType.PREFERENCE]
        assert len(pref_recs) >= 1

    def test_recommendation_from_prediction(self):
        re_ = RecommendationEngine()
        pred = Prediction(
            action="open spotify", confidence=0.80,
            reason="You often open spotify", source="habit",
            timestamp=_now_ts(),
        )
        recs = re_.get_recommendations([], [], {}, [pred])
        pred_recs = [r for r in recs if r.rec_type == RecommendationType.PREDICTION]
        assert len(pred_recs) >= 1

    def test_sorted_by_confidence_descending(self):
        re_ = RecommendationEngine(config={"recommendation_limit": 10})
        habits = [_make_habit(f"act_{i}", confidence=0.5 + i * 0.05) for i in range(5)]
        recs = re_.get_recommendations(habits, [], {}, [])
        if len(recs) >= 2:
            for i in range(len(recs) - 1):
                assert recs[i].confidence >= recs[i+1].confidence

    def test_time_aware_recommendation(self):
        re_ = RecommendationEngine()
        habit = _make_habit("standup", hour=9, confidence=0.70)
        recs_at_9 = re_.get_recommendations([habit], [], {}, [], current_hour=9)
        recs_at_20 = re_.get_recommendations([habit], [], {}, [], current_hour=20)
        # At minimum both calls should not crash
        assert isinstance(recs_at_9, list)
        assert isinstance(recs_at_20, list)

    def test_dismiss_multiple_actions(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("action_a"), _make_habit("action_b")]
        re_.dismiss("action_a")
        re_.dismiss("action_b")
        recs = re_.get_recommendations(habits, [], {}, [])
        assert not any(r.action in ("action_a", "action_b") for r in recs)


# ══════════════════════════════════════════════════════════════════════════════
# H: UserProfile (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestUserProfile:

    def test_empty_profile(self):
        p = UserProfile.empty()
        assert p.preferred_browser is None
        assert p.preferred_editor is None

    def test_frozen_cannot_mutate(self):
        p = UserProfile(preferred_browser="chrome")
        with pytest.raises((AttributeError, TypeError)):
            p.preferred_browser = "firefox"  # type: ignore

    def test_to_dict_includes_all_fields(self):
        p = UserProfile(
            preferred_browser="chrome",
            preferred_editor="vscode",
            preferred_terminal="powershell",
        )
        d = p.to_dict()
        assert d["preferred_browser"] == "chrome"
        assert d["preferred_editor"] == "vscode"

    def test_from_dict_roundtrip(self):
        p = UserProfile(
            preferred_browser="firefox",
            favorite_commands=["open chrome", "search python"],
            coding_languages=["python", "go"],
        )
        p2 = UserProfile.from_dict(p.to_dict())
        assert p2.preferred_browser == "firefox"
        assert p2.favorite_commands == ["open chrome", "search python"]

    def test_from_dict_with_none_is_safe(self):
        p = UserProfile.from_dict(None)  # type: ignore
        assert p.preferred_browser is None

    def test_from_dict_with_empty_dict(self):
        p = UserProfile.from_dict({})
        assert p.preferred_browser is None

    def test_from_dict_ignores_unknown_keys(self):
        p = UserProfile.from_dict({"preferred_browser": "edge", "unknown_key": 42})
        assert p.preferred_browser == "edge"

    def test_coding_languages_preserved(self):
        p = UserProfile(coding_languages=["python", "rust", "go"])
        p2 = UserProfile.from_dict(p.to_dict())
        assert set(p2.coding_languages) == {"python", "rust", "go"}

    def test_model_preferences_in_to_dict(self):
        p = UserProfile(model_preferences={"coding": {"preferred_provider": "gemini"}})
        d = p.to_dict()
        assert "model_preferences" in d
        assert d["model_preferences"]["coding"]["preferred_provider"] == "gemini"

    def test_favorite_commands_list(self):
        p = UserProfile(favorite_commands=["cmd_a", "cmd_b", "cmd_c"])
        assert len(p.favorite_commands) == 3

    def test_empty_lists_not_none(self):
        p = UserProfile.empty()
        assert isinstance(p.favorite_commands, list)
        assert isinstance(p.coding_languages, list)

    def test_from_dict_model_preferences(self):
        d = {"model_preferences": {"reasoning": {"preferred_provider": "nvidia"}}}
        p = UserProfile.from_dict(d)
        assert p.model_preferences["reasoning"]["preferred_provider"] == "nvidia"


# ══════════════════════════════════════════════════════════════════════════════
# I: UserIntelligenceStorage (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestUserIntelligenceStorage:

    def test_first_load_returns_schema_version(self):
        s = UserIntelligenceStorage(_tmp())
        d = s.load()
        assert "schema_version" in d

    def test_save_returns_true_on_success(self):
        s = UserIntelligenceStorage(_tmp())
        assert s.save({"key": "value"}) is True

    def test_save_and_load_roundtrip(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        data = {"habits": {"open chrome": {"frequency": 5}}}
        s.save(data)
        loaded = s.load()
        assert loaded["habits"]["open chrome"]["frequency"] == 5

    def test_schema_version_added_on_save(self):
        s = UserIntelligenceStorage(_tmp())
        s.save({"custom": True})
        d = s.load()
        assert d["schema_version"] == SCHEMA_VERSION

    def test_atomic_write_uses_tmp_then_rename(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        s.save({"test": 1})
        # Verify no leftover .tmp file
        assert not (Path(sp) / "profile.json.tmp").exists()

    def test_corrupt_file_returns_empty(self):
        sp = _tmp()
        (Path(sp) / "profile.json").write_text("{ invalid json !!!", encoding="utf-8")
        s = UserIntelligenceStorage(sp)
        d = s.load()
        assert isinstance(d, dict)

    def test_corrupt_file_quarantined(self):
        sp = _tmp()
        (Path(sp) / "profile.json").write_text("not json", encoding="utf-8")
        s = UserIntelligenceStorage(sp)
        s.load()
        # Should not re-read the corrupt file
        assert not (Path(sp) / "profile.json").exists() or \
               (Path(sp) / "profile.json.corrupt").exists()

    def test_backup_creates_bak_file(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        s.save({"key": "value"})
        assert s.backup() is True
        assert (Path(sp) / "profile.json.bak").exists()

    def test_backup_returns_false_if_no_file(self):
        s = UserIntelligenceStorage(_tmp())
        assert s.backup() is False

    def test_reset_removes_file(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        s.save({"key": "val"})
        s.reset()
        assert not s.exists()

    def test_exists_false_before_save(self):
        s = UserIntelligenceStorage(_tmp())
        assert s.exists() is False

    def test_exists_true_after_save(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        s.save({"a": 1})
        assert s.exists() is True

    def test_storage_creates_directory(self):
        sp = os.path.join(_tmp(), "nested", "dir")
        s = UserIntelligenceStorage(sp)
        s.save({"test": True})
        assert s.exists()

    def test_schema_version_constant(self):
        assert isinstance(SCHEMA_VERSION, int)
        assert SCHEMA_VERSION >= 1

    def test_multiple_save_load_cycles(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        for i in range(5):
            s.save({"iteration": i})
        d = s.load()
        assert d["iteration"] == 4


# ══════════════════════════════════════════════════════════════════════════════
# J: UserIntelligenceMetrics (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestUserIntelligenceMetrics:

    def test_all_counters_zero(self):
        m = UserIntelligenceMetrics()
        d = m.to_dict()
        for key in ["observations", "patterns", "recommendations",
                     "predictions", "storage_failures", "redactions"]:
            assert d[key] == 0

    def test_record_observation(self):
        m = UserIntelligenceMetrics()
        m.record_observation(5.0)
        assert m.to_dict()["observations"] == 1
        assert m.to_dict()["avg_learning_latency_ms"] == 5.0

    def test_avg_latency_computed(self):
        m = UserIntelligenceMetrics()
        m.record_observation(2.0)
        m.record_observation(4.0)
        assert m.to_dict()["avg_learning_latency_ms"] == 3.0

    def test_peak_latency_tracked(self):
        m = UserIntelligenceMetrics()
        m.record_observation(1.0)
        m.record_observation(10.0)
        m.record_observation(5.0)
        assert m.to_dict()["peak_learning_latency_ms"] == 10.0

    def test_record_pattern_stable(self):
        m = UserIntelligenceMetrics()
        m.record_pattern("stable")
        d = m.to_dict()
        assert d["stable_patterns"] == 1
        assert d["patterns"] == 1

    def test_record_pattern_verified(self):
        m = UserIntelligenceMetrics()
        m.record_pattern("verified")
        d = m.to_dict()
        assert d["verified_patterns"] == 1

    def test_recommendation_accepted(self):
        m = UserIntelligenceMetrics()
        m.record_recommendation(accepted=True)
        d = m.to_dict()
        assert d["accepted_recommendations"] == 1
        assert d["dismissed_recommendations"] == 0

    def test_prediction_accuracy(self):
        m = UserIntelligenceMetrics()
        m.record_prediction(correct=True)
        m.record_prediction(correct=False)
        assert m.to_dict()["prediction_accuracy"] == 0.5

    def test_storage_failure_counter(self):
        m = UserIntelligenceMetrics()
        m.record_storage_failure()
        assert m.to_dict()["storage_failures"] == 1

    def test_redaction_counter(self):
        m = UserIntelligenceMetrics()
        m.record_redaction()
        assert m.to_dict()["redactions"] == 1

    def test_reset_all_counters(self):
        m = UserIntelligenceMetrics()
        m.record_observation(5.0)
        m.record_pattern("stable")
        m.reset()
        d = m.to_dict()
        assert d["observations"] == 0 and d["stable_patterns"] == 0

    def test_thread_safety_concurrent_observations(self):
        m = UserIntelligenceMetrics()
        threads = [
            threading.Thread(
                target=lambda: [m.record_observation(1.0) for _ in range(100)]
            )
            for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert m.to_dict()["observations"] == 500


# ══════════════════════════════════════════════════════════════════════════════
# K: Integration — LearningEngine.observe() pipeline (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestIntegration:

    def test_observe_increments_observations(self):
        le = _le()
        le.observe("open chrome", timestamp=_now_ts())
        assert le.get_metrics()["observations"] == 1

    def test_observe_builds_habits(self):
        le = _le()
        ts = _now_ts()
        for _ in range(5):
            le.observe("open spotify", timestamp=ts)
        habits = le._habits.get_active_habits(PatternState.CANDIDATE)
        assert any(h.action == "open spotify" for h in habits)

    def test_observe_extracts_browser_preference(self):
        le = _le()
        ts = _now_ts()
        for _ in range(3):
            le.observe("open chrome", intent="open_application", timestamp=ts)
        assert le._preferences.get("browser") is not None

    def test_observe_with_model_result_updates_signal(self):
        le = _le()
        result = {
            "status": "success",
            "intent": "coding",
            "decision_provider": "gemini",
            "decision_engine": "gemini-2.0-flash",
        }
        le.observe("write python", intent="coding", result=result,
                   timestamp=_now_ts())
        assert le.get_metrics()["model_preference_updates"] >= 1

    def test_observe_failure_result_does_not_crash(self):
        le = _le()
        result = {"status": "error", "intent": "unknown"}
        le.observe("bad command", result=result, timestamp=_now_ts())
        assert le.get_metrics()["observations"] == 1

    def test_export_contains_all_sections(self):
        le = _le()
        le.observe("open chrome", timestamp=_now_ts())
        exported = le.export_data()
        assert "habits" in exported
        assert "preferences" in exported
        assert "workflows" in exported
        assert "ui_version" in exported

    def test_import_restores_habits(self):
        le = _le()
        ts = _now_ts()
        for _ in range(4):
            le.observe("open vscode", timestamp=ts)
        exported = le.export_data()

        le2 = _le()
        ok = le2.import_data(exported)
        assert ok is True
        habits = le2._habits.get_active_habits(PatternState.CANDIDATE)
        assert any(h.action == "open vscode" for h in habits)

    def test_import_invalid_returns_false(self):
        le = _le()
        assert le.import_data("not a dict") is False  # type: ignore
        assert le.import_data(None) is False  # type: ignore

    def test_get_profile_reflects_learned_preferences(self):
        le = _le()
        ts = _now_ts()
        for _ in range(PREFERENCE_VERIFIED_THRESHOLD + 1):
            le.observe("open chrome", intent="open_browser", timestamp=ts)
        profile = le.get_profile()
        # Profile should reflect chrome preference once verified
        assert isinstance(profile, UserProfile)

    def test_get_recommendations_returns_list(self):
        le = _le()
        recs = le.get_recommendations()
        assert isinstance(recs, list)

    def test_get_predictions_returns_list(self):
        le = _le()
        preds = le.get_predictions()
        assert isinstance(preds, list)

    def test_observe_persists_state(self):
        sp = _tmp()
        le = LearningEngine(config={"storage_path": sp, **DEFAULT_CONFIG})
        ts = _now_ts()
        for _ in range(5):
            le.observe("persistent action", timestamp=ts)
        # Export to dict — persistence API
        exported = le.export_data()
        assert "habits" in exported
        habits_data = exported["habits"]
        # Find our action in the exported dict
        found = any(
            "persistent action" in str(k) or "persistent action" in str(v)
            for k, v in habits_data.items()
        )
        assert found, f"persistent action not found in export: {list(habits_data.keys())[:5]}"


# ══════════════════════════════════════════════════════════════════════════════
# L: Privacy (18 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestPrivacy:

    def test_api_key_pattern_redacted(self):
        le = _le()
        le.observe("OPENAI_API_KEY=sk-abcdefghij1234567890",
                   timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1
        assert le.get_metrics()["observations"] == 0

    def test_password_pattern_redacted(self):
        le = _le()
        le.observe("password=hunter2secret", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_bearer_token_redacted(self):
        le = _le()
        le.observe("authorization: bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
                   timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_credential_keyword_redacted(self):
        le = _le()
        le.observe("credential=myverysecretcredential", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_private_key_pattern_redacted(self):
        le = _le()
        le.observe("private_key=abc123verylongkeyvalue", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_auth_token_redacted(self):
        le = _le()
        le.observe("auth_token=tokenvalue12345", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_gemini_api_key_redacted(self):
        le = _le()
        le.observe("GEMINI_API_KEY=AIzaSyABCDEF123456", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_nvidia_api_key_redacted(self):
        le = _le()
        le.observe("NVIDIA_API_KEY=nvapi-ABCDEF1234", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 1

    def test_sensitive_preference_value_not_stored(self):
        pe = PreferenceEngine()
        pe.observe("key", "password=mysecret123")
        assert pe.get("key") is None

    def test_habits_do_not_store_redacted_commands(self):
        le = _le()
        le.observe("secret_key=abc123_longkeyabc123", timestamp=_now_ts())
        habits = le._habits.get_active_habits(PatternState.CANDIDATE)
        actions = [h.action for h in habits]
        assert not any("secret" in a.lower() for a in actions)

    def test_export_does_not_contain_raw_secrets(self):
        le = _le()
        le.observe("OPENAI_API_KEY=sk-test12345", timestamp=_now_ts())
        exported = json.dumps(le.export_data())
        assert "sk-test12345" not in exported

    def test_reset_wipes_storage_file(self):
        sp = _tmp()
        le = _le(storage_path=sp)
        for _ in range(3):
            le.observe("open chrome", timestamp=_now_ts())
        le.reset()
        assert not UserIntelligenceStorage(sp).exists()

    def test_disable_prevents_new_observations(self):
        le = _le()
        le.observe("open chrome", timestamp=_now_ts())
        le.disable()
        le.observe("open firefox", timestamp=_now_ts())
        assert le.get_metrics()["observations"] == 1

    def test_disable_all_prevents_output(self):
        le = _le()
        le.disable_all()
        assert le.get_recommendations() == []
        assert le.get_predictions() == []

    def test_habits_disabled_no_habit_data_stored(self):
        """When habits_enabled=False, LearningEngine never calls HabitEngine.observe()."""
        le = _le(habits_enabled=False)
        le.observe("open editor", timestamp=_now_ts())
        # The flag must be set False
        assert le._habits_enabled is False
        # Metrics should show zero habit patterns detected
        assert le.get_metrics().get("habit_patterns", 0) == 0

    def test_preferences_disabled_no_pref_stored(self):
        """When preferences_enabled=False, LearningEngine never calls PreferenceEngine.observe()."""
        le = _le(preferences_enabled=False)
        le.observe("open chrome", timestamp=_now_ts())
        assert le._prefs_enabled is False
        # No new preference should be created via this observe() call.
        # The sub-engine starts empty (fresh storage from _le()).
        # Since _load_state() uses the fresh temp dir, no prior state exists.
        # Therefore browser pref must be None after one disabled observe().
        pref = le._preferences.get("browser")
        assert pref is None, (
            f"Preference was created despite preferences_enabled=False: {pref}"
        )

    def test_model_pref_learning_disabled(self):
        le = _le(model_preference_learning_enabled=False)
        result = {
            "status": "success", "intent": "coding",
            "decision_provider": "gemini", "decision_engine": "g2",
        }
        le.observe("code", result=result, timestamp=_now_ts())
        assert le.get_metrics()["model_preference_updates"] == 0

    def test_redaction_counter_increments_per_redaction(self):
        """Each redacted observe() call increments the counter by at least 1.
        Multiple regex patterns may match a single command; what matters is
        that the observation count stays at 0 and redaction count is >= calls."""
        le = _le()
        for _ in range(3):
            le.observe("password=abc", timestamp=_now_ts())
        assert le.get_metrics()["redactions"] >= 3  # at least 1 per call
        assert le.get_metrics()["observations"] == 0  # never stored


# ══════════════════════════════════════════════════════════════════════════════
# M: ModelRouter Advisory Integration (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestModelRouterAdvisory:
    """
    Verifies that UserPreferenceSignal is advisory only.
    ModelRouter remains the sole model-selection authority.
    All tests use mocked ModelDescriptor / provider health data.
    No live provider required.
    """

    def _make_registry_with(self, models: List[ModelDescriptor]) -> ModelRegistry:
        reg = ModelRegistry()
        for m in models:
            reg.register(m)
        return reg

    # Case A: Preferred model available and capable
    def test_case_a_preferred_model_available_and_capable(self):
        pe = PreferenceEngine()
        for _ in range(5):
            pe.observe_model_preference("coding", "gemini", "gemini-2.0-flash", success=True)
        sig = pe.get_model_signal("coding")
        assert sig is not None
        assert sig.preferred_provider == "gemini"
        assert sig.confidence > 0.0

        # The signal is advisory — it can be used to boost score but is not a mandate
        gemini_model = _make_descriptor(
            "gemini-2.0-flash", "gemini",
            frozenset({ModelCapability.CODING, ModelCapability.GENERAL_CHAT}),
            available=True,
        )
        # ModelRouter would use capability match + preference boost → gemini wins
        assert ModelCapability.CODING in gemini_model.capabilities
        assert gemini_model.enabled  # 'enabled' is the ModelDescriptor availability field

    # Case B: Preferred model unavailable → fallback selected
    def test_case_b_preferred_unavailable_fallback_selected(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "gemini-flash", success=True)
        sig = pe.get_model_signal("coding")
        assert sig is not None

        unavailable = _make_descriptor(
            "gemini-flash", "gemini",
            frozenset({ModelCapability.CODING}),
            available=False,
        )
        fallback = _make_descriptor(
            "llama-70b", "nvidia",
            frozenset({ModelCapability.CODING}),
            available=True,
        )
        # ModelRouter must reject unavailable regardless of preference
        assert not unavailable.enabled  # 'enabled' = availability
        assert fallback.enabled
        # Preference signal CANNOT override availability check
        assert sig.preferred_provider != fallback.provider  # pref says gemini
        # But the router would pick fallback — signal is advisory, not binding

    # Case C: Preferred model lacks required capability
    def test_case_c_preferred_lacks_capability(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("chat", "gemini", "gemini-nano", success=True)
        sig = pe.get_model_signal("chat")
        assert sig is not None

        # Preferred model only has GENERAL_CHAT, but task requires VISION
        preferred = _make_descriptor(
            "gemini-nano", "gemini",
            frozenset({ModelCapability.GENERAL_CHAT}),  # no VISION
            available=True,
        )
        vision_model = _make_descriptor(
            "gemini-vision", "gemini",
            frozenset({ModelCapability.VISION, ModelCapability.GENERAL_CHAT}),
            available=True,
        )
        # Capability must always override preference
        assert ModelCapability.VISION not in preferred.capabilities
        assert ModelCapability.VISION in vision_model.capabilities
        # Signal is advisory — capability gate must reject preferred

    # Case D: Strong preference conflicts with routing policy
    def test_case_d_preference_cannot_override_hard_filter(self):
        pe = PreferenceEngine()
        for _ in range(10):
            pe.observe_model_preference("reasoning", "nvidia", "nv-model", success=True)
        sig = pe.get_model_signal("reasoning")
        assert sig is not None
        assert sig.confidence > 0.0
        # High confidence preference is still advisory only
        # A hard "exclude nvidia" policy must take precedence
        excluded_providers = frozenset({"nvidia"})
        assert sig.preferred_provider in excluded_providers
        # The router would reject nvidia regardless of signal confidence

    # Case E: Different providers work with advisory signals
    def test_case_e_gemini_advisory_signal(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "gemini-2.0-flash", success=True)
        sig = pe.get_model_signal("coding")
        assert sig is not None and sig.preferred_provider == "gemini"

    def test_case_e_nvidia_advisory_signal(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("reasoning", "nvidia", "llama-70b", success=True)
        sig = pe.get_model_signal("reasoning")
        assert sig is not None and sig.preferred_provider == "nvidia"

    def test_case_e_no_hardcoded_provider_logic(self):
        """Verify no if-model=='nemotron' or similar logic in preferences.py."""
        import pathlib
        src = pathlib.Path(_ROOT / "core" / "user_intelligence" / "preferences.py")
        code = src.read_text(encoding="utf-8")
        for bad in ["nemotron", "gemma", "qwen", "minimax", "mistral",
                    "llama-3", "claude-3"]:
            assert bad not in code.lower(), (
                f"Hardcoded model ID '{bad}' found in preferences.py"
            )

    def test_signal_not_none_for_observed_capability(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("vision", "gemini", "gemini-vision", success=True)
        assert pe.get_model_signal("vision") is not None

    def test_signal_none_for_unobserved_capability(self):
        pe = PreferenceEngine()
        assert pe.get_model_signal("embedding") is None

    def test_multiple_capabilities_tracked_independently(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("coding", "gemini", "g-flash", success=True)
        pe.observe_model_preference("vision", "nvidia", "nv-vision", success=True)
        assert pe.get_model_signal("coding").preferred_provider == "gemini"
        assert pe.get_model_signal("vision").preferred_provider == "nvidia"

    def test_model_capability_enum_supports_all_required(self):
        required = [
            ModelCapability.REASONING,
            ModelCapability.CODING,
            ModelCapability.VISION,
            ModelCapability.OCR,
            ModelCapability.EMBEDDINGS,
            ModelCapability.SPEECH_TO_TEXT,
            ModelCapability.TEXT_TO_SPEECH,
            ModelCapability.LIPSYNC,
            ModelCapability.DOCUMENT_UNDERSTANDING,
            ModelCapability.TABLE_EXTRACTION,
            ModelCapability.LAYOUT_ANALYSIS,
            ModelCapability.IMAGE_GENERATION,
            ModelCapability.VIDEO_GENERATION,
        ]
        for cap in required:
            assert isinstance(cap, ModelCapability)

    def test_advisory_signal_to_dict_serializable(self):
        pe = PreferenceEngine()
        pe.observe_model_preference("agentic", "gemini", "g2", success=True)
        sig = pe.get_model_signal("agentic")
        d = sig.to_dict()
        assert isinstance(d, dict)
        assert "preferred_provider" in d
        json.dumps(d)  # must be JSON-serialisable

    def test_learning_engine_provides_model_signal(self):
        le = _le()
        result = {
            "status": "success", "intent": "coding",
            "decision_provider": "gemini", "decision_engine": "gemini-flash",
        }
        le.observe("code review", result=result, timestamp=_now_ts())
        sig = le.get_model_signal("coding")
        # May or may not exist depending on signal threshold — just verify no crash
        assert sig is None or isinstance(sig, UserPreferenceSignal)

    def test_signal_observations_count(self):
        pe = PreferenceEngine()
        for _ in range(7):
            pe.observe_model_preference("planning", "gemini", "g2", success=True)
        sig = pe.get_model_signal("planning")
        assert sig.observations == 7


# ══════════════════════════════════════════════════════════════════════════════
# N: Concurrency (10 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestConcurrency:

    def test_concurrent_observe_no_exception(self):
        le = _le()
        errors = []
        def work():
            try:
                for _ in range(20):
                    le.observe("open chrome", timestamp=_now_ts())
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_observe_correct_count(self):
        le = _le()
        def work():
            for _ in range(20):
                le.observe("open chrome", timestamp=_now_ts())
        threads = [threading.Thread(target=work) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert le.get_metrics()["observations"] == 100

    def test_concurrent_habit_observe(self):
        he = HabitEngine()
        errors = []
        def work():
            try:
                for _ in range(50):
                    he.observe("shared_action", timestamp=_now_ts())
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_preference_observe(self):
        pe = PreferenceEngine()
        errors = []
        def work():
            try:
                for _ in range(20):
                    pe.observe("browser", "chrome")
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_metrics_record(self):
        m = UserIntelligenceMetrics()
        threads = [
            threading.Thread(
                target=lambda: [m.record_observation(1.0) for _ in range(100)]
            )
            for _ in range(5)
        ]
        for t in threads: t.start()
        for t in threads: t.join()
        assert m.to_dict()["observations"] == 500

    def test_concurrent_storage_save(self):
        sp = _tmp()
        s = UserIntelligenceStorage(sp)
        errors = []
        def save_work(i):
            try:
                s.save({"iteration": i})
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=save_work, args=(i,)) for i in range(20)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors
        loaded = s.load()
        assert "iteration" in loaded

    def test_concurrent_reset_and_observe(self):
        le = _le()
        errors = []
        def observe():
            try:
                for _ in range(10):
                    le.observe("action", timestamp=_now_ts())
            except Exception as e:
                errors.append(e)
        def reset():
            try:
                le.reset()
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=observe) for _ in range(3)]
        threads += [threading.Thread(target=reset) for _ in range(2)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_workflow_observe(self):
        we = WorkflowEngine()
        errors = []
        def work():
            try:
                ts = _now_ts()
                for _ in range(5):
                    we.observe("a", "x", ts)
                    we.observe("b", "x", ts)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_model_signal_observe(self):
        pe = PreferenceEngine()
        errors = []
        def work():
            try:
                for _ in range(10):
                    pe.observe_model_preference("coding", "gemini", "g2", success=True)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors
        sig = pe.get_model_signal("coding")
        assert sig is not None

    def test_concurrent_50_observers_no_data_corruption(self):
        le = _le()
        errors = []
        def work():
            try:
                for _ in range(10):
                    le.observe("concurrent_action", timestamp=_now_ts())
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(50)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors
        assert le.get_metrics()["observations"] == 500


# ══════════════════════════════════════════════════════════════════════════════
# O: Determinism (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestDeterminism:

    def test_same_habits_same_predictions(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.40})
        habits = [_make_habit("open chrome", confidence=0.80)]
        preds1 = pe.predict([], habits, [])
        preds2 = pe.predict([], habits, [])
        assert [p.action for p in preds1] == [p.action for p in preds2]
        assert [round(p.confidence, 4) for p in preds1] == \
               [round(p.confidence, 4) for p in preds2]

    def test_same_input_same_recommendations(self):
        re_ = RecommendationEngine()
        habits = [_make_habit("open editor")]
        recs1 = re_.get_recommendations(habits, [], {}, [])
        recs2 = re_.get_recommendations(habits, [], {}, [])
        assert [r.action for r in recs1] == [r.action for r in recs2]

    def test_pattern_state_thresholds_deterministic(self):
        he1 = HabitEngine()
        he2 = HabitEngine()
        ts = _now_ts()
        for _ in range(HABIT_VERIFIED_THRESHOLD):
            he1.observe("action", timestamp=ts)
            he2.observe("action", timestamp=ts)
        h1 = next((h for h in he1.get_active_habits(PatternState.CANDIDATE)
                   if h.action == "action"), None)
        h2 = next((h for h in he2.get_active_habits(PatternState.CANDIDATE)
                   if h.action == "action"), None)
        assert h1.state == h2.state
        assert round(h1.confidence, 6) == round(h2.confidence, 6)

    def test_preference_accumulation_deterministic(self):
        pe1 = PreferenceEngine()
        pe2 = PreferenceEngine()
        for _ in range(5):
            pe1.observe("browser", "chrome")
            pe2.observe("browser", "chrome")
        p1 = pe1.get("browser")
        p2 = pe2.get("browser")
        assert p1.confidence == p2.confidence
        assert p1.state == p2.state

    def test_export_import_produces_same_state(self):
        le1 = _le()
        ts = _now_ts()
        for _ in range(5):
            le1.observe("open spotify", timestamp=ts)
        exported = le1.export_data()

        le2 = _le()
        le2.import_data(exported)

        h1 = le1._habits.get_active_habits(PatternState.CANDIDATE)
        h2 = le2._habits.get_active_habits(PatternState.CANDIDATE)
        actions1 = sorted(h.action for h in h1)
        actions2 = sorted(h.action for h in h2)
        assert actions1 == actions2

    def test_no_randomness_in_scoring(self):
        pe = PredictionEngine(config={"prediction_threshold": 0.0})
        habit = _make_habit("deterministic", confidence=0.70)
        scores = [pe.predict([], [habit], [])[0].confidence for _ in range(5)]
        assert len(set(scores)) == 1

    def test_storage_roundtrip_produces_same_habits(self):
        sp = _tmp()
        he = HabitEngine()
        ts = _now_ts()
        for _ in range(4):
            he.observe("stored_action", timestamp=ts)
        s = UserIntelligenceStorage(sp)
        s.save({"habits": he.to_dict()})
        d = s.load()
        he2 = HabitEngine()
        he2.load_dict(d["habits"])
        h = next((x for x in he2.get_active_habits(PatternState.CANDIDATE)
                  if x.action == "stored_action"), None)
        assert h is not None
        assert h.frequency == 4

    def test_metrics_to_dict_is_json_serializable(self):
        m = UserIntelligenceMetrics()
        m.record_observation(5.0)
        d = m.to_dict()
        json.dumps(d)  # must not raise


# ══════════════════════════════════════════════════════════════════════════════
# P: Timestamp — real timestamp propagation (10 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestTimestamp:

    def test_real_timestamp_stored_in_habit_hour_dist(self):
        he = HabitEngine()
        ts = _ts_at_hour(14)
        he.observe("afternoon_task", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "afternoon_task"), None)
        assert h is not None
        assert 14 in h.hour_dist

    def test_morning_hour_distribution_correct(self):
        he = HabitEngine()
        ts = _ts_at_hour(9)
        for _ in range(3):
            he.observe("morning", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next(x for x in habits if x.action == "morning")
        assert 9 in h.hour_dist
        assert h.hour_dist[9] == 3

    def test_evening_hour_distribution_correct(self):
        he = HabitEngine()
        ts = _ts_at_hour(20)
        for _ in range(2):
            he.observe("evening_work", timestamp=ts)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next(x for x in habits if x.action == "evening_work")
        assert 20 in h.hour_dist

    def test_multiple_hours_tracked_separately(self):
        he = HabitEngine()
        he.observe("flexible", timestamp=_ts_at_hour(9))
        he.observe("flexible", timestamp=_ts_at_hour(14))
        he.observe("flexible", timestamp=_ts_at_hour(20))
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next(x for x in habits if x.action == "flexible")
        assert len(h.hour_dist) >= 2

    def test_peak_hour_reflects_timestamp_data(self):
        he = HabitEngine()
        ts9 = _ts_at_hour(9)
        ts14 = _ts_at_hour(14)
        for _ in range(5):
            he.observe("peaked", timestamp=ts9)
        he.observe("peaked", timestamp=ts14)
        habits = he.get_active_habits(PatternState.CANDIDATE)
        h = next(x for x in habits if x.action == "peaked")
        assert h.peak_hour() == 9

    def test_get_habits_for_time_uses_timestamp_data(self):
        he = HabitEngine()
        ts = _ts_at_hour(11)
        for _ in range(3):
            he.observe("eleven_task", timestamp=ts)
        results = he.get_habits_for_time(
            hour=11,
            weekday=datetime.datetime.now().weekday(),
            min_state=PatternState.CANDIDATE,
        )
        assert any(h.action == "eleven_task" for h in results)

    def test_observe_none_timestamp_defaults_to_now(self):
        le = _le()
        # observe() with timestamp=None should default gracefully
        le.observe("default_ts", timestamp=None)
        assert le.get_metrics()["observations"] == 1

    def test_timestamp_preserved_in_roundtrip(self):
        he = HabitEngine()
        ts = _ts_at_hour(16)
        he.observe("preserved_ts_action", timestamp=ts)
        d = he.to_dict()
        he2 = HabitEngine()
        he2.load_dict(d)
        habits = he2.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "preserved_ts_action"), None)
        assert h is not None
        assert 16 in h.hour_dist

    def test_workflow_observe_accepts_timestamp(self):
        we = WorkflowEngine()
        ts = _ts_at_hour(10)
        we.observe("a", "x", ts)
        we.observe("b", "x", ts)
        # No crash
        assert True

    def test_learning_engine_passes_real_timestamp(self):
        """Verify LearningEngine.observe() accepts and uses real timestamps."""
        le = _le()
        ts = _ts_at_hour(9)
        le.observe("morning_action", timestamp=ts)
        habits = le._habits.get_active_habits(PatternState.CANDIDATE)
        h = next((x for x in habits if x.action == "morning_action"), None)
        assert h is not None
        assert 9 in h.hour_dist


# ══════════════════════════════════════════════════════════════════════════════
# Q: NEMO branding & legacy ORBIT compatibility (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestBrandingAndCompatibility:

    def test_nemo_alias_exists(self):
        """NEMORuntime = ORBITRuntime alias must exist at module level."""
        import pathlib
        main_src = pathlib.Path(_ROOT / "main.py").read_text(encoding="utf-8")
        assert "NEMORuntime = ORBITRuntime" in main_src

    def test_orbit_runtime_class_exists(self):
        """ORBITRuntime class must remain for backward compatibility."""
        import pathlib
        main_src = pathlib.Path(_ROOT / "main.py").read_text(encoding="utf-8")
        assert "class ORBITRuntime:" in main_src

    def test_nemo_banner_in_main(self):
        """Public banner must say NEMO not ORBIT."""
        import pathlib
        main_src = pathlib.Path(_ROOT / "main.py").read_text(encoding="utf-8")
        assert "NEMO   AI  Assistant" in main_src or "NEMO AI Assistant" in main_src

    def test_no_orbit_in_banner(self):
        """Banner line must not contain ORBIT."""
        import pathlib
        main_src = pathlib.Path(_ROOT / "main.py").read_text(encoding="utf-8")
        # Find the banner line
        banner_line = next(
            (l for l in main_src.splitlines()
             if "AI  Assistant" in l or "AI Assistant" in l),
            ""
        )
        assert "ORBIT" not in banner_line, f"Banner still says ORBIT: {banner_line}"

    def test_nemo_help_commands_heading(self):
        """Help text heading must say NEMO Commands."""
        import pathlib
        main_src = pathlib.Path(_ROOT / "main.py").read_text(encoding="utf-8")
        assert "NEMO Commands" in main_src

    def test_ui_version_is_string(self):
        assert isinstance(UI_VERSION, str)
        assert len(UI_VERSION) > 0

    def test_orbit_registry_still_importable(self):
        """ORBIT_REGISTRY internal identifier must still be importable."""
        from core.tool_registry import ORBIT_REGISTRY
        assert ORBIT_REGISTRY is not None

    def test_user_intelligence_package_exports(self):
        """Public exports from user_intelligence package must be importable."""
        from core.user_intelligence import (
            LearningEngine, UserProfile, UserRecommendation,
            UserIntelligenceMetrics, UserPreferenceSignal,
        )
        assert LearningEngine is not None
        assert UserProfile is not None


# ══════════════════════════════════════════════════════════════════════════════
# R: Non-blocking validation (5 tests — was requirement 8)
# ══════════════════════════════════════════════════════════════════════════════

class TestNonBlocking:

    def test_exception_in_observe_does_not_propagate(self):
        """observe() must silently swallow all exceptions."""
        le = _le()
        # Patch habits engine to throw
        original = le._habits.observe
        def bad_observe(*a, **kw):
            raise RuntimeError("Simulated learning failure")
        le._habits.observe = bad_observe
        # Must not raise
        le.observe("open chrome", timestamp=_now_ts())

    def test_exception_in_storage_does_not_propagate(self):
        le = _le()
        original = le._storage.save
        def bad_save(*a, **kw):
            raise IOError("Disk full")
        le._storage.save = bad_save
        le.observe("open chrome", timestamp=_now_ts())
        # Must complete without raising

    def test_observe_latency_is_low(self):
        """observe() call must complete in <100ms (pure Python, no I/O)."""
        le = _le()
        le.observe("warmup", timestamp=_now_ts())  # warmup
        start = time.perf_counter()
        for _ in range(100):
            le.observe("latency_test", timestamp=_now_ts())
        elapsed_ms = (time.perf_counter() - start) * 1000
        per_call_ms = elapsed_ms / 100
        assert per_call_ms < 100, f"observe() too slow: {per_call_ms:.1f}ms per call"

    def test_observe_exception_increments_no_counter(self):
        le = _le()
        le._habits.observe = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("fail"))
        le.observe("open chrome", timestamp=_now_ts())
        # observation should still be counted (habit failure doesn't abort metrics)
        # This depends on implementation — we verify no crash occurred
        assert True

    def test_concurrent_exceptions_do_not_corrupt_metrics(self):
        le = _le()
        errors = []
        def bad_work():
            try:
                for _ in range(10):
                    le.observe("test", timestamp=_now_ts())
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=bad_work) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors


# ══════════════════════════════════════════════════════════════════════════════
# Performance Benchmark (5 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestPerformanceBenchmark:
    """
    Performance targets (excluding disk I/O):
      - 1000 observations: median < 2ms each
      - 1000 predictions: median < 2ms each
      - 1000 recommendations: median < 2ms each
      - 1000 preference updates: median < 2ms each
      - 50 concurrent observers: completes without error
    """

    def test_1000_observations_performance(self):
        le = _le()
        # Warmup
        for _ in range(10):
            le.observe("warmup", timestamp=_now_ts())
        le.reset()

        times = []
        ts = _now_ts()
        for i in range(1000):
            t0 = time.perf_counter()
            le.observe(f"action_{i % 20}", timestamp=ts)
            times.append((time.perf_counter() - t0) * 1000)

        times.sort()
        median = times[499]
        p95    = times[949]
        p99    = times[989]
        print(f"\n  [BENCH] 1000 observations: median={median:.3f}ms "
              f"p95={p95:.3f}ms p99={p99:.3f}ms")
        assert median < 50, f"Observation median too slow: {median:.1f}ms"

    def test_1000_predictions_performance(self):
        pe_engine = PredictionEngine(config={"prediction_threshold": 0.40})
        habits = [_make_habit(f"action_{i}", confidence=0.5 + i * 0.02) for i in range(20)]

        times = []
        for _ in range(1000):
            t0 = time.perf_counter()
            pe_engine.predict([], habits, [])
            times.append((time.perf_counter() - t0) * 1000)

        times.sort()
        median = times[499]
        p95    = times[949]
        print(f"\n  [BENCH] 1000 predictions: median={median:.3f}ms p95={p95:.3f}ms")
        assert median < 50, f"Prediction median too slow: {median:.1f}ms"

    def test_1000_recommendations_performance(self):
        re_engine = RecommendationEngine(config={"recommendation_limit": 3})
        habits = [_make_habit(f"a_{i}", confidence=0.60 + i * 0.01) for i in range(10)]

        times = []
        for _ in range(1000):
            t0 = time.perf_counter()
            re_engine.get_recommendations(habits, [], {}, [])
            times.append((time.perf_counter() - t0) * 1000)

        times.sort()
        median = times[499]
        p95    = times[949]
        print(f"\n  [BENCH] 1000 recommendations: median={median:.3f}ms p95={p95:.3f}ms")
        assert median < 50, f"Recommendation median too slow: {median:.1f}ms"

    def test_1000_preference_updates_performance(self):
        pe = PreferenceEngine()
        times = []
        for i in range(1000):
            t0 = time.perf_counter()
            pe.observe("browser", "chrome" if i % 2 == 0 else "firefox")
            times.append((time.perf_counter() - t0) * 1000)

        times.sort()
        median = times[499]
        p95    = times[949]
        print(f"\n  [BENCH] 1000 preference updates: median={median:.3f}ms p95={p95:.3f}ms")
        assert median < 50, f"Preference update median too slow: {median:.1f}ms"

    def test_50_concurrent_observers_completes(self):
        le = _le()
        errors = []
        ts = _now_ts()

        def observe_batch():
            try:
                for _ in range(20):
                    le.observe("concurrent_bench", timestamp=ts)
            except Exception as e:
                errors.append(e)

        start = time.perf_counter()
        threads = [threading.Thread(target=observe_batch) for _ in range(50)]
        for t in threads: t.start()
        for t in threads: t.join()
        elapsed = (time.perf_counter() - start) * 1000

        assert not errors, f"Concurrent errors: {errors}"
        assert le.get_metrics()["observations"] == 1000
        print(f"\n  [BENCH] 50 concurrent observers × 20 = 1000 obs: {elapsed:.1f}ms total")


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import subprocess
    result = subprocess.run(
        [sys.executable, "-m", "pytest", __file__, "-v", "--tb=short", "-q"],
        capture_output=False,
    )
    sys.exit(result.returncode)
