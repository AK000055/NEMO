"""
core/user_intelligence/defaults.py
====================================
Constants, enums, and default configuration for the User Intelligence System.

Design rules
------------
* No I/O, no network, no LLM calls.
* Every constant is a named symbol — no magic numbers in engine code.
* Missing config never breaks startup (all keys have defaults).
* Thresholds are configurable via config.json `user_intelligence` block.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict

__all__ = [
    "PatternState",
    "RecommendationType",
    "LearningCategory",
    "UI_VERSION",
    "DEFAULT_CONFIG",
    "HABIT_MIN_OCCURRENCES",
    "HABIT_STABLE_THRESHOLD",
    "WORKFLOW_MIN_LENGTH",
    "WORKFLOW_MIN_OCCURRENCES",
    "CONFIDENCE_DECAY_RATE",
    "PREFERENCE_MIN_OBSERVATIONS",
    "PREFERENCE_STABLE_THRESHOLD",
    "REDACTED",
    "DESTRUCTIVE_ACTIONS",
    "SENSITIVE_PATTERNS",
]

# ── Version ────────────────────────────────────────────────────────────────────
UI_VERSION = "1.0"

# ── Redaction sentinel ────────────────────────────────────────────────────────
REDACTED = "[REDACTED]"

# ── Pattern Lifecycle ─────────────────────────────────────────────────────────

class PatternState(str, Enum):
    """
    Confidence lifecycle for learned patterns.

    Transitions
    -----------
    (1 observation)  → CANDIDATE  [confidence 0.10–0.39]
    (3 observations) → VERIFIED   [confidence 0.40–0.69]
    (7 observations) → STABLE     [confidence 0.70–1.00]

    Confidence decays by CONFIDENCE_DECAY_RATE per week of inactivity.
    A pattern must NEVER be reported as STABLE before reaching the stable threshold.
    """
    CANDIDATE = "candidate"
    VERIFIED  = "verified"
    STABLE    = "stable"

    def label(self) -> str:
        return self.value.title()


class RecommendationType(str, Enum):
    """Category of a user recommendation."""
    HABIT      = "habit"
    PREFERENCE = "preference"
    WORKFLOW   = "workflow"
    PREDICTION = "prediction"

    def label(self) -> str:
        return self.value.title()


class LearningCategory(str, Enum):
    """
    Independently controllable learning categories (privacy controls).
    Each can be enabled/disabled individually via config.
    """
    PROFILE             = "profile"
    HABITS              = "habits"
    PREFERENCES         = "preferences"
    WORKFLOWS           = "workflows"
    MODEL_PREFERENCES   = "model_preferences"
    RECOMMENDATIONS     = "recommendations"


# ── Threshold Constants ───────────────────────────────────────────────────────
# These are the DEFAULT values.  All are overridden by config.json.

# Habits: min occurrences per state
HABIT_MIN_OCCURRENCES:  int   = 1   # CANDIDATE requires this many
HABIT_STABLE_THRESHOLD: int   = 7   # STABLE requires this many
HABIT_VERIFIED_THRESHOLD: int = 3   # VERIFIED requires this many

# Preferences: confidence accumulation
PREFERENCE_MIN_OBSERVATIONS: int   = 1    # first observation creates CANDIDATE
PREFERENCE_STABLE_THRESHOLD: int   = 7    # STABLE requires this many
PREFERENCE_VERIFIED_THRESHOLD: int = 3    # VERIFIED requires this many

# Workflows: sequence detection
WORKFLOW_MIN_LENGTH:      int   = 2    # minimum steps in a workflow
WORKFLOW_MIN_OCCURRENCES: int   = 3    # VERIFIED workflow requires this many
WORKFLOW_STABLE_THRESHOLD: int  = 7    # STABLE workflow requires this many

# Confidence decay (per week of inactivity)
CONFIDENCE_DECAY_RATE: float = 0.05

# Prediction threshold (minimum confidence to include in results)
PREDICTION_THRESHOLD: float = 0.40

# Recommendation limit per call
RECOMMENDATION_LIMIT: int = 3


# ── Destructive actions (never auto-promote to workflow) ──────────────────────
DESTRUCTIVE_ACTIONS: frozenset = frozenset({
    "delete_file", "delete_folder", "delete_directory",
    "format_disk", "format_drive", "wipe_disk",
    "shutdown_computer", "restart_computer", "reboot_computer",
    "power_off", "kill_process", "terminate_process",
    "overwrite_file", "truncate_file", "drop_database",
    "drop_table", "purge_files", "rm_rf", "rmdir",
    "delete", "remove", "wipe", "format", "shutdown", "restart",
})

# ── Sensitive data patterns (redact before storing) ───────────────────────────
# NOTE: No inline (?i) flags — callers compile with re.IGNORECASE.
# Python 3.13+ requires global flags only at the start of the full joined pattern.
SENSITIVE_PATTERNS: tuple = (
    # API keys and tokens
    r"(api[_-]?key|apikey|access[_-]?key|secret[_-]?key)",
    r"(bearer\s+[A-Za-z0-9\-._~+/]+=*)",
    r"(authorization\s*:\s*[A-Za-z0-9\-._~+/]+=*)",
    # Passwords and credentials
    r"(password|passwd|pwd|secret|credential|private[_-]?key)",
    r"(auth[_-]?token|client[_-]?secret|refresh[_-]?token)",
    # Environment variable patterns
    r"(OPENAI_API_KEY|GEMINI_API_KEY|ANTHROPIC_API_KEY|NVIDIA_API_KEY)",
    # Generic token patterns (long alphanumeric strings > 20 chars with separators)
    r"[A-Za-z0-9]{20,}[._-][A-Za-z0-9]{10,}",
)


# ── Default Configuration ─────────────────────────────────────────────────────
DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled":                       True,
    "learning_enabled":              True,
    # Granular privacy controls
    "profile_enabled":               True,
    "habits_enabled":                True,
    "preferences_enabled":           True,
    "workflows_enabled":             True,
    "model_preference_learning_enabled": True,
    "recommendations_enabled":       True,
    # Thresholds (configurable)
    "habit_min_occurrences":         HABIT_MIN_OCCURRENCES,
    "habit_verified_threshold":      HABIT_VERIFIED_THRESHOLD,
    "habit_stable_threshold":        HABIT_STABLE_THRESHOLD,
    "preference_min_observations":   PREFERENCE_MIN_OBSERVATIONS,
    "preference_verified_threshold": PREFERENCE_VERIFIED_THRESHOLD,
    "preference_stable_threshold":   PREFERENCE_STABLE_THRESHOLD,
    "workflow_min_length":           WORKFLOW_MIN_LENGTH,
    "workflow_min_occurrences":      WORKFLOW_MIN_OCCURRENCES,
    "workflow_stable_threshold":     WORKFLOW_STABLE_THRESHOLD,
    "confidence_decay_rate":         CONFIDENCE_DECAY_RATE,
    "prediction_threshold":          PREDICTION_THRESHOLD,
    "recommendation_limit":          RECOMMENDATION_LIMIT,
    # Storage
    "storage_path":                  "data/user_intelligence",
    "max_history_entries":           1000,
    "max_workflow_history":          200,
}
