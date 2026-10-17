"""
core/user_intelligence/learning.py
====================================
LearningEngine — central orchestrator for the User Intelligence System.

Design rules
------------
* observe() is the ONLY ingestion point — called from ORBITRuntime.run().
* Non-blocking: errors in learning NEVER propagate to the caller.
* Learning can be disabled globally or per-category.
* Sensitive data is redacted before storage.
* ModelRouter remains the sole model-selection authority.
* No LLM. No network. No cloud.
"""
from __future__ import annotations

import datetime
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.user_intelligence.defaults import (
    DEFAULT_CONFIG, UI_VERSION, REDACTED, SENSITIVE_PATTERNS,
    PatternState, DESTRUCTIVE_ACTIONS,
)
from core.user_intelligence.profile        import UserProfile
from core.user_intelligence.preferences    import PreferenceEngine, UserPreferenceSignal
from core.user_intelligence.habits         import HabitEngine
from core.user_intelligence.workflows      import WorkflowEngine
from core.user_intelligence.prediction     import PredictionEngine
from core.user_intelligence.recommendations import RecommendationEngine, UserRecommendation
from core.user_intelligence.storage        import UserIntelligenceStorage
from core.user_intelligence.metrics        import UserIntelligenceMetrics

__all__ = ["LearningEngine"]

_log = logging.getLogger("orbit.user_intelligence")

_SENSITIVE_RE = re.compile("|".join(SENSITIVE_PATTERNS), re.IGNORECASE)


class LearningEngine:
    """
    Central orchestrator for NEMO's User Intelligence & Personalization System.

    Public methods
    --------------
    observe()                — ingest one command observation (non-blocking)
    get_recommendations()    — get current advisory recommendations
    get_predictions()        — get next-action predictions
    get_profile()            — get current UserProfile snapshot
    get_model_signal()       — get task-scoped model preference signal
    enable() / disable()     — toggle learning globally
    reset()                  — wipe all learned data
    export_data()            — export to JSON-serialisable dict
    import_data()            — import from previously exported dict
    get_metrics()            — get performance counters
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg     = {**DEFAULT_CONFIG, **(config or {})}
        self._enabled = bool(self._cfg.get("enabled", True))
        self._learning_enabled = bool(self._cfg.get("learning_enabled", True))

        # Granular privacy controls
        self._habits_enabled   = bool(self._cfg.get("habits_enabled",   True))
        self._prefs_enabled    = bool(self._cfg.get("preferences_enabled", True))
        self._workflows_enabled = bool(self._cfg.get("workflows_enabled", True))
        self._model_pref_enabled = bool(self._cfg.get("model_preference_learning_enabled", True))
        self._recs_enabled     = bool(self._cfg.get("recommendations_enabled", True))

        storage_path = self._cfg.get("storage_path", "data/user_intelligence")

        # Sub-engines
        self._habits         = HabitEngine(self._cfg)
        self._preferences    = PreferenceEngine(self._cfg)
        self._workflows      = WorkflowEngine(self._cfg)
        self._prediction     = PredictionEngine(self._cfg)
        self._recommendations = RecommendationEngine(self._cfg)
        self._storage        = UserIntelligenceStorage(storage_path)
        self._metrics        = UserIntelligenceMetrics()

        # Rolling command history for workflow/prediction context
        self._history:  List[str]         = []
        self._max_hist: int               = int(self._cfg.get("max_history_entries", 1000))
        self._lock                        = threading.RLock()

        # Load persisted state
        self._load_state()

        _log.debug(
            "[UI] LearningEngine v%s initialised  enabled=%s  learning=%s",
            UI_VERSION, self._enabled, self._learning_enabled,
        )

    # ── Properties ─────────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        """True if the user intelligence system is active."""
        return self._enabled

    @property
    def learning_enabled(self) -> bool:
        """True if active learning (pattern detection) is active."""
        return self._enabled and self._learning_enabled

    # ── Observation pipeline ───────────────────────────────────────────────────

    def observe(
        self,
        command:   str,
        intent:    str     = "",
        result:    Optional[Dict[str, Any]] = None,
        timestamp: Optional[float] = None,
    ) -> None:
        """
        Ingest one command observation.

        This is the ONLY entry point for learning from user behaviour.
        Called from ORBITRuntime.run() in a non-blocking try/except.
        Errors never propagate to the main execution path.

        Sanitizes sensitive data before any storage.
        """
        if not self._enabled or not self._learning_enabled:
            return
        if not command or not str(command).strip():
            return

        t0    = time.perf_counter()
        ts    = timestamp if timestamp is not None else time.time()
        clean = self._redact(str(command).strip())
        if not clean or clean == REDACTED:
            self._metrics.record_redaction()
            return

        with self._lock:
            # Rolling history
            self._history.append(clean)
            if len(self._history) > self._max_hist:
                self._history.pop(0)

        success = (result or {}).get("status", "") in ("success", "partial")
        provider = (result or {}).get("decision_provider", "")
        task_cat = (result or {}).get("intent", intent or "").split(".")[0]

        # ── Habits ───────────────────────────────────────────────────────────────
        if self._habits_enabled:
            try:
                self._habits.observe(clean, ts)
            except Exception as exc:
                _log.debug("[UI] HabitEngine.observe failed: %s", exc)

        # ── Preferences (extract app/tool signals from intent) ─────────────────
        if self._prefs_enabled:
            try:
                self._extract_preferences(clean, intent, result or {})
            except Exception as exc:
                _log.debug("[UI] PreferenceEngine.observe failed: %s", exc)

        # ── Workflows ──────────────────────────────────────────────────────────
        if self._workflows_enabled:
            try:
                self._workflows.observe(clean, intent, ts)
            except Exception as exc:
                _log.debug("[UI] WorkflowEngine.observe failed: %s", exc)

        # ── Model preference learning ──────────────────────────────────────────
        if self._model_pref_enabled and provider and task_cat:
            try:
                model_id = (result or {}).get("decision_engine", "")
                self._preferences.observe_model_preference(
                    capability = task_cat,
                    provider   = provider,
                    model_id   = model_id,
                    success    = success,
                )
                self._metrics.record_preference_update(is_model_pref=True)
            except Exception as exc:
                _log.debug("[UI] ModelPreference.observe failed: %s", exc)

        elapsed_ms = (time.perf_counter() - t0) * 1000
        self._metrics.record_observation(elapsed_ms)

        # Persist state
        try:
            self._save_state()
        except Exception as exc:
            _log.debug("[UI] State save failed: %s", exc)
            self._metrics.record_storage_failure()

    # ── Retrieval API ──────────────────────────────────────────────────────────

    def get_recommendations(
        self,
        current_hour:    Optional[int] = None,
        current_weekday: Optional[int] = None,
    ) -> List[UserRecommendation]:
        """
        Return advisory recommendations.
        NEVER executed automatically. Advisory only.
        """
        if not self._enabled or not self._recs_enabled:
            return []
        now = datetime.datetime.now()
        hour    = current_hour    if current_hour    is not None else now.hour
        weekday = current_weekday if current_weekday is not None else now.weekday()

        habits    = self._habits.get_active_habits(PatternState.VERIFIED)
        workflows = self._workflows.get_all_workflows(PatternState.VERIFIED)
        prefs     = self._preferences.get_all()
        preds     = self.get_predictions()

        return self._recommendations.get_recommendations(
            habits       = habits,
            workflows    = workflows,
            preferences  = prefs,
            predictions  = preds,
            current_hour    = hour,
            current_weekday = weekday,
        )

    def get_predictions(
        self,
        current_hour:    Optional[int] = None,
        current_weekday: Optional[int] = None,
    ) -> list:
        """Return advisory next-action predictions. NEVER executed."""
        if not self._enabled:
            return []
        now = datetime.datetime.now()
        hour    = current_hour    if current_hour    is not None else now.hour
        weekday = current_weekday if current_weekday is not None else now.weekday()

        habits    = self._habits.get_habits_for_time(hour, weekday)
        workflows = self._workflows.get_matching_workflows(
            self._history[-10:] if self._history else []
        )
        with self._lock:
            recent = list(self._history[-10:])

        return self._prediction.predict(
            recent_commands = recent,
            habits          = habits,
            workflows       = workflows,
            current_hour    = hour,
            current_weekday = weekday,
        )

    def get_habits(self, min_state: Optional[PatternState] = None) -> List[Habit]:
        """Return detected habits, optionally filtered by min_state."""
        if not self._enabled or not self._habits_enabled:
            return []
        if min_state is not None:
            return self._habits.get_active_habits(min_state)
        return self._habits.get_active_habits(PatternState.CANDIDATE)

    def get_verified_observations(self) -> List[Habit]:
        """Return verified and stable habits with confidence >= 0.7, bounded to max 5."""
        habits = self.get_habits(PatternState.VERIFIED)
        return [
            h for h in habits
            if getattr(h, "state", None) in (PatternState.VERIFIED, PatternState.STABLE, "verified", "stable")
            and getattr(h, "confidence", 0.0) >= 0.70
        ][:5]

    def get_profile(self) -> UserProfile:
        """Return an immutable snapshot of the current user profile."""
        all_prefs = self._preferences.get_all()
        return UserProfile(
            preferred_browser    = self._get_pref_value(all_prefs, "browser"),
            preferred_editor     = self._get_pref_value(all_prefs, "editor"),
            preferred_terminal   = self._get_pref_value(all_prefs, "terminal"),
            preferred_music_app  = self._get_pref_value(all_prefs, "music_app"),
            preferred_shell      = self._get_pref_value(all_prefs, "shell"),
            model_preferences    = {
                cap: sig.to_dict()
                for cap, sig in self._preferences.get_all_model_signals().items()
            },
            favorite_commands    = [
                h.action for h in self._habits.get_active_habits(PatternState.VERIFIED)[:10]
            ],
        )

    def get_model_signal(self, capability: str) -> Optional[UserPreferenceSignal]:
        """
        Return an immutable preference signal for the given capability.
        Advisory only — ModelRouter remains the sole selection authority.
        """
        return self._preferences.get_model_signal(capability)

    def get_metrics(self) -> Dict[str, Any]:
        """Return performance counters."""
        return self._metrics.to_dict()

    # ── Privacy controls ───────────────────────────────────────────────────────

    def enable(self) -> None:
        """Enable the User Intelligence System."""
        self._enabled = True
        self._learning_enabled = True
        _log.info("[UI] Learning enabled.")

    def disable(self) -> None:
        """Disable learning (data is retained, no new observations)."""
        self._learning_enabled = False
        _log.info("[UI] Learning disabled.")

    def disable_all(self) -> None:
        """Fully disable the User Intelligence System."""
        self._enabled = False
        _log.info("[UI] User Intelligence System disabled.")

    def reset(self) -> None:
        """
        Wipe all learned data.
        Privacy-first: clears habits, preferences, workflows, and storage.
        """
        with self._lock:
            self._habits.reset()
            self._preferences.reset()
            self._workflows.reset()
            self._history.clear()
            self._storage.reset()
            self._metrics.reset()
        _log.info("[UI] All learning data reset.")

    # ── Export / Import ────────────────────────────────────────────────────────

    def export_data(self) -> Dict[str, Any]:
        """Export all intelligence data to a JSON-serialisable dict."""
        return {
            "ui_version":  UI_VERSION,
            "habits":      self._habits.to_dict(),
            "preferences": self._preferences.to_dict(),
            "workflows":   self._workflows.to_dict(),
            "profile":     self.get_profile().to_dict(),
            "metrics":     self._metrics.to_dict(),
        }

    def import_data(self, data: Dict[str, Any]) -> bool:
        """
        Import previously exported data.
        Validates structure before applying. Returns True on success.
        """
        if not isinstance(data, dict):
            return False
        try:
            if "habits" in data:
                self._habits.load_dict(data["habits"])
            if "preferences" in data:
                self._preferences.load_dict(data["preferences"])
            if "workflows" in data:
                self._workflows.load_dict(data["workflows"])
            self._save_state()
            return True
        except Exception as exc:
            _log.error("[UI] import_data failed: %s", exc)
            return False

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _redact(self, text: str) -> str:
        """Redact sensitive data from text before storage."""
        if _SENSITIVE_RE.search(text):
            self._metrics.record_redaction()
            return REDACTED
        return text

    def _extract_preferences(
        self, command: str, intent: str, result: Dict[str, Any]
    ) -> None:
        """Extract preference signals from command + intent."""
        intent_lower = intent.lower()
        cmd_lower    = command.lower()

        # Browser preference
        for browser in ("chrome", "firefox", "edge", "brave", "safari", "opera", "vivaldi"):
            if browser in cmd_lower or browser in intent_lower:
                self._preferences.observe("browser", browser, reason=f"Opened {browser}")
                self._metrics.record_preference_update()
                break

        # Editor preference
        for editor in ("code", "vscode", "notepad", "vim", "nvim", "sublime", "pycharm", "atom"):
            if editor in cmd_lower:
                self._preferences.observe("editor", editor, reason=f"Opened {editor}")
                self._metrics.record_preference_update()
                break

        # Music app preference
        for app in ("spotify", "apple music", "itunes", "youtube music", "tidal"):
            if app in cmd_lower:
                self._preferences.observe("music_app", app, reason=f"Opened {app}")
                self._metrics.record_preference_update()
                break

    def _get_pref_value(self, prefs: Dict[str, Any], key: str) -> Optional[str]:
        """Return the value of a VERIFIED+ preference, or None."""
        pref = prefs.get(key)
        if pref is None:
            return None
        if pref.state == PatternState.CANDIDATE:
            return None  # don't report unconfirmed preferences
        return pref.value

    def _save_state(self) -> None:
        """Persist current state to disk."""
        data = {
            "ui_version":  UI_VERSION,
            "habits":      self._habits.to_dict(),
            "preferences": self._preferences.to_dict(),
            "workflows":   self._workflows.to_dict(),
        }
        ok = self._storage.save(data)
        if not ok:
            self._metrics.record_storage_failure()

    def _load_state(self) -> None:
        """Load persisted state from disk."""
        try:
            data = self._storage.load()
            if "habits" in data:
                self._habits.load_dict(data["habits"])
            if "preferences" in data:
                self._preferences.load_dict(data["preferences"])
            if "workflows" in data:
                self._workflows.load_dict(data["workflows"])
        except Exception as exc:
            _log.warning("[UI] State load failed: %s", exc)
