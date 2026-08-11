"""
core/user_intelligence/profile.py
===================================
UserProfile — immutable snapshot of the user's learned identity.

Design rules
------------
* Frozen dataclass — immutable after creation.
* No secrets, API keys, tokens, or passwords.
* All fields are optional — profile starts empty and grows through learning.
* to_dict() produces a JSON-serialisable dict.
* from_dict() validates and reconstructs from stored JSON.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional

__all__ = ["UserProfile"]


@dataclass(frozen=True)
class UserProfile:
    """
    Immutable snapshot of the user's learned preferences and identity.

    All fields are optional — the profile starts empty and grows as the
    system observes the user's behaviour over time.

    No field may contain secrets, API keys, passwords, or tokens.
    """
    # ── Application preferences (learned, not assumed) ────────────────────────
    preferred_browser:       Optional[str]        = None  # e.g. 'chrome', 'firefox'
    preferred_editor:        Optional[str]        = None  # e.g. 'vscode', 'notepad'
    preferred_terminal:      Optional[str]        = None  # e.g. 'powershell', 'cmd'
    preferred_music_app:     Optional[str]        = None  # e.g. 'spotify'
    preferred_shell:         Optional[str]        = None  # e.g. 'powershell', 'bash'

    # ── LLM / model preferences (task-scoped, advisory only) ─────────────────
    # Dict mapping capability name → {preferred_provider, preferred_model, confidence, observations}
    # Example: {"coding": {"preferred_provider": "gemini", "confidence": 0.8, "observations": 12}}
    # NEVER used to override ModelRouter — advisory signal only.
    model_preferences:       Dict[str, Any]       = field(default_factory=dict)

    # ── Workspace preferences ─────────────────────────────────────────────────
    preferred_download_folder: Optional[str]      = None
    preferred_workspace:       Optional[str]      = None

    # ── Behavioural patterns ──────────────────────────────────────────────────
    favorite_commands:       List[str]            = field(default_factory=list)
    coding_languages:        List[str]            = field(default_factory=list)
    active_projects:         List[str]            = field(default_factory=list)
    recent_projects:         List[str]            = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a JSON-safe dict."""
        return {
            "preferred_browser":        self.preferred_browser,
            "preferred_editor":         self.preferred_editor,
            "preferred_terminal":       self.preferred_terminal,
            "preferred_music_app":      self.preferred_music_app,
            "preferred_shell":          self.preferred_shell,
            "model_preferences":        dict(self.model_preferences),
            "preferred_download_folder": self.preferred_download_folder,
            "preferred_workspace":      self.preferred_workspace,
            "favorite_commands":        list(self.favorite_commands),
            "coding_languages":         list(self.coding_languages),
            "active_projects":          list(self.active_projects),
            "recent_projects":          list(self.recent_projects),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UserProfile":
        """Reconstruct from a stored dict. Unknown keys are ignored."""
        if not isinstance(data, dict):
            return cls()
        return cls(
            preferred_browser        = data.get("preferred_browser"),
            preferred_editor         = data.get("preferred_editor"),
            preferred_terminal       = data.get("preferred_terminal"),
            preferred_music_app      = data.get("preferred_music_app"),
            preferred_shell          = data.get("preferred_shell"),
            model_preferences        = data.get("model_preferences") or {},
            preferred_download_folder = data.get("preferred_download_folder"),
            preferred_workspace      = data.get("preferred_workspace"),
            favorite_commands        = list(data.get("favorite_commands") or []),
            coding_languages         = list(data.get("coding_languages") or []),
            active_projects          = list(data.get("active_projects") or []),
            recent_projects          = list(data.get("recent_projects") or []),
        )

    @classmethod
    def empty(cls) -> "UserProfile":
        """Return an empty profile."""
        return cls()
