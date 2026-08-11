"""
core/user_intelligence/preferences.py
=======================================
PreferenceEngine — confidence-accumulated explicit preference learning.

Design rules
------------
* Never overwrites a preference immediately.
* Uses observation counting + confidence accumulation.
* Preferences follow the same 1→3→7 lifecycle as habits.
* No LLM. No network. Fully deterministic.
* UserPreferenceSignal is immutable when exposed to ModelRouter.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.user_intelligence.defaults import (
    PatternState, REDACTED, SENSITIVE_PATTERNS,
    PREFERENCE_MIN_OBSERVATIONS, PREFERENCE_VERIFIED_THRESHOLD,
    PREFERENCE_STABLE_THRESHOLD, CONFIDENCE_DECAY_RATE,
    DEFAULT_CONFIG,
)

__all__ = ["PreferenceEngine", "ExplicitPreference", "UserPreferenceSignal"]


_SENSITIVE_RE = re.compile(
    "|".join(SENSITIVE_PATTERNS), re.IGNORECASE
)


def _redact(value: str) -> str:
    """Return REDACTED if the value matches any sensitive pattern."""
    if _SENSITIVE_RE.search(str(value)):
        return REDACTED
    return value


@dataclass
class ExplicitPreference:
    """
    A single learned preference with confidence lifecycle.

    Follows 1→3→7 observation thresholds: CANDIDATE→VERIFIED→STABLE.
    """
    key:          str
    value:        str
    confidence:   float              = 0.10
    observations: int                = 0
    state:        PatternState       = PatternState.CANDIDATE
    last_seen:    float              = field(default_factory=time.time)
    source:       str                = "observation"  # how this was learned
    reason:       str                = ""              # explainability

    def observe(self, new_value: str, cfg: Dict[str, Any]) -> None:
        """
        Record a new observation for this preference key.
        Increments observations, updates confidence, promotes state.
        Does NOT immediately set the value — uses plurality of observations.
        """
        if new_value == self.value:
            self.observations += 1
        else:
            # Different value observed — reduce confidence slightly
            self.observations = max(0, self.observations - 1)
        self.last_seen = time.time()
        self._promote(cfg)
        self._update_confidence(cfg)

    def apply_decay(self, weeks_inactive: float) -> None:
        """Decay confidence by DECAY_RATE per inactive week."""
        decay = CONFIDENCE_DECAY_RATE * weeks_inactive
        self.confidence = max(0.0, self.confidence - decay)
        if self.confidence < 0.10:
            self.state = PatternState.CANDIDATE

    def _promote(self, cfg: Dict[str, Any]) -> None:
        """Promote to VERIFIED or STABLE based on observation count."""
        verified  = cfg.get("preference_verified_threshold",  PREFERENCE_VERIFIED_THRESHOLD)
        stable    = cfg.get("preference_stable_threshold",    PREFERENCE_STABLE_THRESHOLD)
        if self.observations >= stable:
            self.state = PatternState.STABLE
        elif self.observations >= verified:
            self.state = PatternState.VERIFIED
        else:
            self.state = PatternState.CANDIDATE

    def _update_confidence(self, cfg: Dict[str, Any]) -> None:
        """Map observation count to confidence score."""
        stable   = cfg.get("preference_stable_threshold",   PREFERENCE_STABLE_THRESHOLD)
        verified = cfg.get("preference_verified_threshold", PREFERENCE_VERIFIED_THRESHOLD)
        n        = self.observations
        if n >= stable:
            self.confidence = min(1.00, 0.70 + (n - stable) * 0.03)
        elif n >= verified:
            self.confidence = 0.40 + (n - verified) / max(1, stable - verified) * 0.30
        else:
            self.confidence = max(0.10, n * 0.10)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key":          self.key,
            "value":        self.value,
            "confidence":   round(self.confidence, 4),
            "observations": self.observations,
            "state":        self.state.value,
            "last_seen":    self.last_seen,
            "source":       self.source,
            "reason":       self.reason,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ExplicitPreference":
        obj = cls(
            key          = d.get("key", ""),
            value        = d.get("value", ""),
            confidence   = float(d.get("confidence", 0.10)),
            observations = int(d.get("observations", 0)),
            state        = PatternState(d.get("state", "candidate")),
            last_seen    = float(d.get("last_seen", time.time())),
            source       = d.get("source", "observation"),
            reason       = d.get("reason", ""),
        )
        return obj


@dataclass(frozen=True)
class UserPreferenceSignal:
    """
    Immutable preference signal for a specific capability.
    Passed to ModelRouter as an ADVISORY preference — never overrides
    availability, health, capability requirements, or safety restrictions.

    Architecture
    ------------
    User Intelligence → UserPreferenceSignal → ModelRouter
    ModelRouter remains the sole model-selection authority.
    """
    capability:         str            # e.g. "coding", "reasoning", "vision"
    preferred_provider: Optional[str]  # e.g. "gemini", "nvidia"
    preferred_model:    Optional[str]  # e.g. "gemini-2.0-flash"
    confidence:         float          # 0.0–1.0
    observations:       int            # how many times this was observed
    success_rate:       float          # fraction of successful uses
    last_seen:          float          # Unix timestamp
    source:             str            # "habit", "acceptance", "explicit"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "capability":         self.capability,
            "preferred_provider": self.preferred_provider,
            "preferred_model":    self.preferred_model,
            "confidence":         round(self.confidence, 4),
            "observations":       self.observations,
            "success_rate":       round(self.success_rate, 4),
            "last_seen":          self.last_seen,
            "source":             self.source,
        }


class PreferenceEngine:
    """
    Confidence-accumulated explicit preference learning engine.

    Observes user actions and accumulates confidence for preferences.
    Never overwrites immediately — uses observation counting.
    Thread-safe via an internal RLock.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg:    Dict[str, Any]               = {**DEFAULT_CONFIG, **(config or {})}
        self._prefs:  Dict[str, ExplicitPreference] = {}  # key → ExplicitPreference
        self._model:  Dict[str, Dict[str, Any]]    = {}  # capability → model pref
        self._lock    = threading.RLock()

    # ── Public API ────────────────────────────────────────────────────────────

    def observe(self, key: str, value: str, source: str = "observation",
                reason: str = "") -> None:
        """
        Record an observation for a preference.
        Redacts sensitive values before storing.
        """
        safe_value = _redact(str(value))
        if safe_value == REDACTED:
            return  # silently drop sensitive values
        safe_key = str(key).strip()
        if not safe_key or not safe_value:
            return
        with self._lock:
            if safe_key in self._prefs and self._prefs[safe_key].value == safe_value:
                self._prefs[safe_key].observe(safe_value, self._cfg)
            else:
                # New key or different value — create or replace
                existing = self._prefs.get(safe_key)
                if existing is None or self._prefs[safe_key].observations == 0:
                    self._prefs[safe_key] = ExplicitPreference(
                        key    = safe_key,
                        value  = safe_value,
                        source = source,
                        reason = reason,
                    )
                    self._prefs[safe_key].observe(safe_value, self._cfg)
                else:
                    existing.observe(safe_value, self._cfg)

    def observe_model_preference(
        self,
        capability:  str,
        provider:    str,
        model_id:    str,
        success:     bool,
    ) -> None:
        """
        Record a model-selection outcome for a given capability.
        Purely statistical — does not influence ModelRouter directly.
        ModelRouter remains the sole selection authority.
        """
        cap = str(capability).strip().lower()
        if not cap:
            return
        with self._lock:
            rec = self._model.setdefault(cap, {
                "capability":         cap,
                "preferred_provider": provider,
                "preferred_model":    model_id,
                "observations":       0,
                "successes":          0,
                "confidence":         0.10,
                "last_seen":          time.time(),
                "source":             "outcome",
            })
            rec["observations"] += 1
            if success:
                rec["successes"] += 1
            # Update dominant provider/model by simple plurality
            if rec["preferred_provider"] != provider:
                # Different provider — decay existing preference
                rec["confidence"] = max(0.10, rec["confidence"] - 0.05)
            else:
                # Same provider — accumulate confidence
                n = rec["observations"]
                stable   = self._cfg.get("preference_stable_threshold", PREFERENCE_STABLE_THRESHOLD)
                verified = self._cfg.get("preference_verified_threshold", PREFERENCE_VERIFIED_THRESHOLD)
                if n >= stable:
                    rec["confidence"] = min(1.0, 0.70 + (n - stable) * 0.02)
                elif n >= verified:
                    rec["confidence"] = 0.40 + (n - verified) / max(1, stable - verified) * 0.30
                else:
                    rec["confidence"] = max(0.10, n * 0.10)
            rec["last_seen"]    = time.time()
            if success and rec["preferred_model"] != model_id:
                rec["preferred_model"] = model_id

    def get(self, key: str) -> Optional[ExplicitPreference]:
        """Return the preference for `key`, or None if unknown."""
        with self._lock:
            return self._prefs.get(str(key))

    def get_all(self) -> Dict[str, ExplicitPreference]:
        """Return all stored preferences (copy)."""
        with self._lock:
            return dict(self._prefs)

    def get_model_signal(self, capability: str) -> Optional[UserPreferenceSignal]:
        """
        Return an immutable advisory signal for the given capability.
        Returns None if no preference learned yet.
        """
        with self._lock:
            rec = self._model.get(str(capability).lower())
            if rec is None:
                return None
            total = rec["observations"]
            successes = rec["successes"]
            return UserPreferenceSignal(
                capability         = rec["capability"],
                preferred_provider = rec["preferred_provider"],
                preferred_model    = rec["preferred_model"],
                confidence         = round(rec["confidence"], 4),
                observations       = total,
                success_rate       = round(successes / max(1, total), 4),
                last_seen          = rec["last_seen"],
                source             = rec["source"],
            )

    def get_all_model_signals(self) -> Dict[str, UserPreferenceSignal]:
        """Return all task-scoped model preference signals."""
        with self._lock:
            result = {}
            for cap, rec in self._model.items():
                total = rec["observations"]
                successes = rec["successes"]
                result[cap] = UserPreferenceSignal(
                    capability         = rec["capability"],
                    preferred_provider = rec["preferred_provider"],
                    preferred_model    = rec["preferred_model"],
                    confidence         = round(rec["confidence"], 4),
                    observations       = total,
                    success_rate       = round(successes / max(1, total), 4),
                    last_seen          = rec["last_seen"],
                    source             = rec["source"],
                )
            return result

    def to_dict(self) -> Dict[str, Any]:
        """Serialise for storage."""
        with self._lock:
            return {
                "preferences": {k: v.to_dict() for k, v in self._prefs.items()},
                "model_preferences": dict(self._model),
            }

    def load_dict(self, data: Dict[str, Any]) -> None:
        """Restore from stored dict."""
        with self._lock:
            prefs = data.get("preferences", {})
            for k, v in prefs.items():
                try:
                    self._prefs[k] = ExplicitPreference.from_dict(v)
                except Exception:
                    pass
            self._model = data.get("model_preferences", {})

    def reset(self) -> None:
        """Clear all preferences."""
        with self._lock:
            self._prefs.clear()
            self._model.clear()
