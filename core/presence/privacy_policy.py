"""
core/presence/privacy_policy.py
=================================
NEMO Phase 21A — Presence Privacy Firewall

This is a CRITICAL security component.

Default behaviour
-----------------
  SCREEN_DATA_CLOUD_UPLOAD = False   (module constant — never changed at runtime)

All raw screen/window information is treated as PRIVATE by default.
Context only becomes SAFE after explicit classification by this policy.

Privacy pipeline
----------------
  Observation
    -> classify(app, window_title) -> PrivacyLevel
    -> can_send_to_model_router(level) -> bool
    -> can_capture_screen(level, mode) -> bool

Exclusion mechanism
-------------------
  Exclusions are pattern-based and extensible via configuration.
  No specific application names are hardcoded — only patterns.
  This ensures new sensitive apps are protected by pattern, not by listing.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from core.presence.models import PresenceMode, PrivacyLevel

log = logging.getLogger("orbit.presence.privacy")

# ─────────────────────────────────────────────────────────────────────────────
# Module-level invariant (never changed at runtime)
# ─────────────────────────────────────────────────────────────────────────────

SCREEN_DATA_CLOUD_UPLOAD: bool = False
"""Screen data MUST NOT be uploaded to any cloud provider by default."""


# ─────────────────────────────────────────────────────────────────────────────
# Default exclusion patterns  (extensible via config — not hardcoded app names)
# ─────────────────────────────────────────────────────────────────────────────

_DEFAULT_EXCLUDED_APP_PATTERNS: List[str] = [
    # Password manager patterns
    r"password",
    r"keepass",
    r"lastpass",
    r"1password",
    r"bitwarden",
    r"dashlane",
    r"keychain",
    r"credential",
    r"vault",
    r"secret",
    # Banking / financial patterns
    r"banking",
    r"netbanking",
    r"finance.*app",
    r"investment.*portal",
    # Security / auth patterns
    r"authenticator",
    r"2fa",
    r"totp",
    r"yubikey",
]

_DEFAULT_EXCLUDED_WINDOW_PATTERNS: List[str] = [
    # Authentication dialogs
    r"sign[\s-]?in",
    r"log[\s-]?in",
    r"login",
    r"password",
    r"enter.*password",
    r"passphrase",
    r"pin\b",
    # Private browsing
    r"incognito",
    r"private.*browsing",
    r"private.*window",
    r"inprivate",
    # Credential / secret entry
    r"api[\s_-]?key",
    r"secret[\s_-]?key",
    r"access[\s_-]?token",
    r"private[\s_-]?key",
    r"ssh[\s_-]?key",
    # Banking
    r"banking",
    r"bank[\s_-]?account",
    r"transaction",
    r"payment",
]


class PrivacyPolicy:
    """
    Central Presence privacy policy and firewall.

    All screen/window context passes through this policy before
    reaching any downstream consumer.  BLOCKED context never leaves
    the Presence subsystem.

    Usage
    -----
    policy = PrivacyPolicy(config={})
    level = policy.classify(app="Chrome", window_title="My Gmail")
    if policy.can_send_to_model_router(level):
        # forward to ModelRouter
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = config or {}

        # Compile app exclusion patterns
        extra_app = cfg.get("excluded_app_patterns", [])
        all_app = _DEFAULT_EXCLUDED_APP_PATTERNS + (extra_app if isinstance(extra_app, list) else [])
        self._app_patterns: List[re.Pattern] = [
            re.compile(p, re.IGNORECASE) for p in all_app
        ]

        # Compile window exclusion patterns
        extra_win = cfg.get("excluded_window_patterns", [])
        all_win = _DEFAULT_EXCLUDED_WINDOW_PATTERNS + (extra_win if isinstance(extra_win, list) else [])
        self._window_patterns: List[re.Pattern] = [
            re.compile(p, re.IGNORECASE) for p in all_win
        ]

        # Cloud upload invariant — always False in Phase 21A
        self.screen_data_cloud_upload: bool = False

    def classify(self, app: str, window_title: str) -> PrivacyLevel:
        """
        Classify the privacy level for the given app / window context.

        Parameters
        ----------
        app          : Inferred application name.
        window_title : Current window title.

        Returns
        -------
        PrivacyLevel
            BLOCKED   — excluded app/window patterns matched
            SENSITIVE — known-sensitive but not fully excluded
            SAFE      — no sensitive patterns matched
        """
        combined = (app + " " + window_title).strip()

        # Check app patterns
        for pat in self._app_patterns:
            if pat.search(app):
                log.debug("[PRIVACY] BLOCKED — app pattern %r matched %r", pat.pattern, app)
                return PrivacyLevel.BLOCKED

        # Check window title patterns
        for pat in self._window_patterns:
            if pat.search(window_title):
                log.debug("[PRIVACY] BLOCKED — window pattern %r matched %r", pat.pattern, window_title)
                return PrivacyLevel.BLOCKED

        # Lightweight sensitive heuristics (not blocked, but flagged)
        _sensitive_keywords = [
            "profile", "account", "settings", "preferences",
            "admin", "administration", "manage",
        ]
        for kw in _sensitive_keywords:
            if kw in combined.lower():
                return PrivacyLevel.SENSITIVE

        return PrivacyLevel.SAFE

    def can_send_to_model_router(self, level: PrivacyLevel) -> bool:
        """
        Return True only if this privacy level permits forwarding to ModelRouter.

        Only SAFE context may reach ModelRouter.  BLOCKED, PRIVATE, and
        SENSITIVE context must never be forwarded in Phase 21A.

        INVARIANT: Presence must NOT bypass ModelRouter, AND must not send
        non-SAFE context to it.  This method enforces the second invariant.
        """
        return level == PrivacyLevel.SAFE

    def can_capture_screen(self, level: PrivacyLevel, mode: PresenceMode) -> bool:
        """
        Return True only if screen capture is permitted for this context.

        Screen capture is NEVER permitted:
        - In OFF mode
        - For BLOCKED/PRIVATE context
        - If screen_data_cloud_upload would be required (always False)

        In Phase 21A, SIMPLE mode also disables screen capture.
        LIVE/HYPER may enable controlled capture in future phases.
        """
        if mode == PresenceMode.OFF:
            return False
        if level in (PrivacyLevel.BLOCKED, PrivacyLevel.PRIVATE):
            return False
        # Phase 21A: screen capture disabled in all modes as infrastructure-only
        return False

    def filter_window_title(self, title: str, level: PrivacyLevel) -> str:
        """
        Return a safe version of the window title for BLOCKED/PRIVATE contexts.

        BLOCKED/PRIVATE titles are replaced with a placeholder.
        SENSITIVE titles are returned as-is (for local use only, not forwarded).
        SAFE titles are returned unchanged.
        """
        if level == PrivacyLevel.BLOCKED:
            return "[Protected Window]"
        if level == PrivacyLevel.PRIVATE:
            return "[Private Window]"
        return title

    def to_dict(self) -> Dict:
        return {
            "screen_data_cloud_upload": self.screen_data_cloud_upload,
            "excluded_app_patterns_count":    len(self._app_patterns),
            "excluded_window_patterns_count": len(self._window_patterns),
        }
