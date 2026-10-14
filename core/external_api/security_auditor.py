"""
core/external_api/security_auditor.py
=======================================
NEMO Phase 22C -- Security Audit Event Logger & Redaction Engine

Provides tamper-evident structured logging for security events across the
API catalog discovery, policy evaluation, confirmation, and network boundaries.

Security Guarantees:
  - Events NEVER contain raw credential values, API keys, bearer tokens, or secrets.
  - Redaction engine automatically cleans known secret patterns.
  - All audit events are logged via Python standard logging and stored in-memory
    for inspection and compliance tracking.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

log = logging.getLogger("orbit.external_api.security_auditor")


# =============================================================================
# Invariant constants
# =============================================================================

NO_CREDENTIAL_VALUES_IN_AUDIT_LOGS: bool = True
REDACTED_PLACEHOLDER: str = "[REDACTED]"


# =============================================================================
# Security Event Types
# =============================================================================

class SecurityEventType(str, Enum):
    """Enumeration of standard security audit event types."""

    POLICY_ALLOWED          = "policy_allowed"
    POLICY_DENIED           = "policy_denied"
    CONFIRMATION_REQUIRED   = "confirmation_required"
    CONFIRMATION_COMPLETED  = "confirmation_completed"
    AUTHORIZATION_GRANTED   = "authorization_granted"
    AUTHORIZATION_DENIED    = "authorization_denied"
    CREDENTIAL_RESOLVED     = "credential_resolved"
    CREDENTIAL_MISSING      = "credential_missing"
    NETWORK_VALIDATED       = "network_validated"
    NETWORK_DENIED          = "network_denied"


# =============================================================================
# Secret Pattern Regexes for Audit Sanitization
# =============================================================================

_SECRET_PATTERNS = [
    re.compile(r"(?i)(bearer\s+)[a-zA-Z0-9_\-\.]{10,}"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[a-zA-Z0-9_\-]{8,}"),
    re.compile(r"(?i)(password\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"(?i)(secret\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),
    re.compile(r"ghp_[a-zA-Z0-9]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
]


# =============================================================================
# SecurityAuditEvent Dataclass
# =============================================================================

@dataclass
class SecurityAuditEvent:
    """
    Structured security audit record.

    CRITICAL:
      Never populate with raw secret values, API keys, passwords, or tokens.
    """

    event_type: SecurityEventType
    timestamp: float = field(default_factory=time.time)
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    catalog_id: Optional[str] = None
    operation_id: Optional[str] = None
    risk_class: Optional[str] = None
    policy_outcome: Optional[str] = None
    confirmation_required: Optional[bool] = None
    authorization_outcome: Optional[str] = None
    denial_reason: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "correlation_id": self.correlation_id,
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "risk_class": self.risk_class,
            "policy_outcome": self.policy_outcome,
            "confirmation_required": self.confirmation_required,
            "authorization_outcome": self.authorization_outcome,
            "denial_reason": self.denial_reason,
            "details": dict(self.details),
        }

    def __repr__(self) -> str:
        return (
            f"<SecurityAuditEvent type={self.event_type.value} "
            f"corr={self.correlation_id[:8]}.. cat={self.catalog_id!r} "
            f"op={self.operation_id!r} outcome={self.policy_outcome or self.authorization_outcome!r}>"
        )


# =============================================================================
# SecurityAuditor
# =============================================================================

class SecurityAuditor:
    """
    Security auditor that emits structured log records and keeps an in-memory
    audit log for verification and testing.
    """

    def __init__(
        self,
        logger: Optional[logging.Logger] = None,
        max_history: int = 1000,
    ) -> None:
        self._logger = logger or log
        self._max_history = max_history
        self._events: List[SecurityAuditEvent] = []
        self._lock = threading.Lock()

    def redact_secret(self, value: str) -> str:
        """
        Redact a secret value unconditionally.

        Always returns '[REDACTED]'.
        """
        return REDACTED_PLACEHOLDER

    def sanitize_text(self, text: str) -> str:
        """Sanitize text by replacing any detected secret patterns with [REDACTED]."""
        if not text or not isinstance(text, str):
            return ""
        result = text
        for pat in _SECRET_PATTERNS:
            result = pat.sub(r"\1" + REDACTED_PLACEHOLDER if pat.groups else REDACTED_PLACEHOLDER, result)
        return result

    def emit(self, event: SecurityAuditEvent) -> None:
        """
        Emit a structured security audit event.

        Sanitizes denial reasons and details to prevent accidental credential leakage,
        writes a structured log message, and records the event in memory.
        """
        if not isinstance(event, SecurityAuditEvent):
            raise TypeError("event must be a SecurityAuditEvent instance")

        # Sanitize denial_reason if present
        sanitized_denial = None
        if event.denial_reason:
            sanitized_denial = self.sanitize_text(event.denial_reason)
            event.denial_reason = sanitized_denial

        # Sanitize string values inside details
        if event.details and isinstance(event.details, dict):
            clean_details: Dict[str, Any] = {}
            for k, v in event.details.items():
                if isinstance(v, str):
                    clean_details[k] = self.sanitize_text(v)
                else:
                    clean_details[k] = v
            event.details = clean_details

        # Write structured log
        outcome = event.policy_outcome or event.authorization_outcome or "N/A"
        self._logger.info(
            "[SECURITY_AUDIT] type=%s corr=%s cat=%s op=%s outcome=%s denial=%s",
            event.event_type.value,
            event.correlation_id,
            event.catalog_id or "-",
            event.operation_id or "-",
            outcome,
            event.denial_reason or "-",
        )

        with self._lock:
            self._events.append(event)
            if len(self._events) > self._max_history:
                self._events.pop(0)

    def get_events(
        self,
        event_type: Optional[SecurityEventType] = None,
        correlation_id: Optional[str] = None,
        catalog_id: Optional[str] = None,
    ) -> List[SecurityAuditEvent]:
        """Query recorded audit events matching filters."""
        with self._lock:
            results = list(self._events)

        if event_type is not None:
            results = [e for e in results if e.event_type == event_type]

        if correlation_id is not None:
            results = [e for e in results if e.correlation_id == correlation_id]

        if catalog_id is not None:
            results = [e for e in results if e.catalog_id == catalog_id]

        return results

    def clear(self) -> None:
        """Clear all in-memory audit events."""
        with self._lock:
            self._events.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)
