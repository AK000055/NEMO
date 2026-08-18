"""
NEMO — core/production/errors.py
===================================
Unified NEMO error taxonomy.

Extends the existing LLMProviderError/ProviderErrorCategory from
core/providers/base.py without replacing them.

All NEMO subsystems should raise NEMOError (or a subclass) with an
appropriate category so that the caller can:
  1. Log the technical_detail at DEBUG level
  2. Show user_message at INFO/WARNING level
  3. Decide whether to retry based on retryable
  4. Know which subsystem failed from subsystem

SECURITY: technical_detail MUST NOT contain API keys, passwords, or
any secret-bearing content. Callers are responsible for filtering.
"""
from __future__ import annotations

from enum import Enum, auto
from typing import Optional


class NEMOErrorCategory(Enum):
    """
    Unified error category taxonomy for all NEMO subsystems.

    Categories are grouped by subsystem for clarity.
    """
    # ── Provider ──────────────────────────────────────────────────────────────
    PROVIDER_AUTH         = auto()  # Authentication failure
    PROVIDER_RATE_LIMIT   = auto()  # Rate limited or quota exhausted
    PROVIDER_UNAVAILABLE  = auto()  # Model or provider down
    PROVIDER_TIMEOUT      = auto()  # Request timed out
    PROVIDER_INVALID      = auto()  # Bad request sent to provider

    # ── Storage ───────────────────────────────────────────────────────────────
    STORAGE_READ          = auto()  # File read failure
    STORAGE_WRITE         = auto()  # File write failure
    STORAGE_CORRUPT       = auto()  # Data integrity failure
    STORAGE_PERMISSION    = auto()  # File permission denied

    # ── Configuration ─────────────────────────────────────────────────────────
    CONFIG_INVALID        = auto()  # Schema validation failure
    CONFIG_MISSING        = auto()  # Required key absent

    # ── Plugin / Skill ────────────────────────────────────────────────────────
    SKILL_LOAD_FAILED     = auto()  # Plugin failed to load
    SKILL_INVALID         = auto()  # Metadata validation failure
    SKILL_PERMISSION      = auto()  # Undeclared capability attempted
    SKILL_HEALTH          = auto()  # Health check failure

    # ── Subsystem ─────────────────────────────────────────────────────────────
    SUBSYSTEM_INIT        = auto()  # Failed to initialize
    SUBSYSTEM_DEGRADED    = auto()  # Partial functionality only

    # ── Resource ──────────────────────────────────────────────────────────────
    RESOURCE_LIMIT        = auto()  # Configurable limit exceeded
    RESOURCE_TEMP         = auto()  # Temp file operation failed

    # ── Security ──────────────────────────────────────────────────────────────
    SECURITY_PATH         = auto()  # Path traversal attempt detected
    SECURITY_PERMISSION   = auto()  # Action denied by permission model

    # ── Unknown ───────────────────────────────────────────────────────────────
    UNKNOWN               = auto()  # Unclassified error


# Retryable categories — callers may safely retry on these
_RETRYABLE_CATEGORIES: frozenset = frozenset({
    NEMOErrorCategory.PROVIDER_RATE_LIMIT,
    NEMOErrorCategory.PROVIDER_TIMEOUT,
    NEMOErrorCategory.PROVIDER_UNAVAILABLE,
    NEMOErrorCategory.STORAGE_READ,
    NEMOErrorCategory.STORAGE_WRITE,
})


class NEMOError(Exception):
    """
    Base exception for all NEMO production errors.

    Attributes
    ----------
    category : NEMOErrorCategory
        Structured error category for programmatic handling.
    subsystem : str
        Name of the failing subsystem, e.g. "storage", "provider.gemini".
    retryable : bool
        Whether the caller may safely retry the operation.
    user_message : str
        Concise, human-friendly message. Safe to display to the user.
        MUST NOT contain secrets or credentials.
    technical_detail : str
        Detailed technical description for logs and diagnostics.
        MUST NOT contain API keys, passwords, or credentials.
    """

    def __init__(
        self,
        message:          str,
        category:         NEMOErrorCategory   = NEMOErrorCategory.UNKNOWN,
        subsystem:        str                 = "nemo",
        user_message:     Optional[str]       = None,
        technical_detail: Optional[str]       = None,
        retryable:        Optional[bool]      = None,
    ) -> None:
        super().__init__(message)
        self.category         = category
        self.subsystem        = subsystem
        self.user_message     = user_message or message
        self.technical_detail = technical_detail or message
        self.retryable        = retryable if retryable is not None else (
            category in _RETRYABLE_CATEGORIES
        )

    def to_dict(self) -> dict:
        """Serialise for diagnostics output. Never includes secrets."""
        return {
            "error":            type(self).__name__,
            "category":         self.category.name,
            "subsystem":        self.subsystem,
            "retryable":        self.retryable,
            "user_message":     self.user_message,
            "technical_detail": self.technical_detail,
        }


class NEMOStorageError(NEMOError):
    """Raised for data storage failures."""
    def __init__(self, message: str, category: NEMOErrorCategory = NEMOErrorCategory.STORAGE_WRITE, **kwargs) -> None:
        super().__init__(message, category=category, subsystem="storage", **kwargs)


class NEMOConfigError(NEMOError):
    """Raised for configuration validation failures."""
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, category=NEMOErrorCategory.CONFIG_INVALID, subsystem="config", **kwargs)


class NEMOSkillError(NEMOError):
    """Raised for skill/plugin lifecycle failures."""
    def __init__(self, message: str, category: NEMOErrorCategory = NEMOErrorCategory.SKILL_LOAD_FAILED, **kwargs) -> None:
        super().__init__(message, category=category, subsystem="skill", **kwargs)


class NEMOResourceError(NEMOError):
    """Raised when a configurable resource limit is exceeded."""
    def __init__(self, message: str, **kwargs) -> None:
        super().__init__(message, category=NEMOErrorCategory.RESOURCE_LIMIT, subsystem="resource", **kwargs)


class NEMOSecurityError(NEMOError):
    """Raised for security violations (path traversal, permission denied)."""
    def __init__(self, message: str, category: NEMOErrorCategory = NEMOErrorCategory.SECURITY_PERMISSION, **kwargs) -> None:
        super().__init__(message, category=category, subsystem="security", **kwargs)
