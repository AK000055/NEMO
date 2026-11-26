"""
core/uia_audit.py
=================
NEMO Phase 27A — Persistent Hash-Chained UIA Audit Wrapper.

Thin wrapper over the frozen ``core.development.audit_record`` append-only
JSONL + SHA-256 hash-chain engine so UIASkill, UIAAdapter, and ToolRegistry
persist every UIA authorization and execution lifecycle event across restarts
without modifying ``core/development/``.

Security guarantees:
  - Never persists raw passwords, credential fields, raw set_value payloads,
    raw locators that may contain sensitive strings, or confirmation token
    values (only a non-reversible SHA-256 reference ``dcs-ref:<16 hex>``).
  - Fails closed if the underlying AuditLog raises ``AuditWriteError``.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from core.development.audit_record import (
    AuditEventType,
    AuditLog,
    AuditRecord,
    AuditWriteError,
    get_shared_audit_log,
)

_log = logging.getLogger("nemo.uia_audit")

_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_UIA_AUDIT_PATH: Path = _ROOT / "data" / "uia_audit.jsonl"

_SENSITIVE_KEY_TERMS = (
    "token",
    "secret",
    "password",
    "passwd",
    "pin",
    "credential",
    "api_key",
    "value",
    "raw_value",
    "locator",
    "confirmation_token",
    "binding_id",
)


def make_confirmation_ref(token_value: Optional[str]) -> str:
    """Return a non-reversible audit reference for a confirmation token."""
    if not token_value:
        return ""
    digest = hashlib.sha256(str(token_value).encode("utf-8")).hexdigest()[:16]
    return f"dcs-ref:{digest}"


def hash_untrusted_text(text: Optional[str]) -> str:
    """Hash untrusted UI text (such as control names) for safe audit correlation."""
    if text is None:
        return ""
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]


def _redact_extra(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Strip or redact sensitive keys recursively before persisting to JSONL."""
    if not isinstance(data, dict):
        return {}
    clean: Dict[str, Any] = {}
    for k, v in data.items():
        k_low = str(k).lower()
        if any(term in k_low for term in _SENSITIVE_KEY_TERMS):
            clean[str(k)] = "<REDACTED>"
        elif isinstance(v, dict):
            clean[str(k)] = _redact_extra(v)
        elif isinstance(v, list):
            clean[str(k)] = [
                _redact_extra(item) if isinstance(item, dict) else str(item)[:200]
                for item in v[:20]
            ]
        elif isinstance(v, str):
            clean[str(k)] = v[:300]
        else:
            clean[str(k)] = v
    return clean


class UIAAuditLogger:
    """Persistent hash-chained audit logger for UIA authorization & execution."""

    def __init__(
        self,
        log_path: Optional[Union[str, Path]] = None,
        audit_log: Optional[AuditLog] = None,
    ) -> None:
        if audit_log is not None:
            self._audit_log: AuditLog = audit_log
            self._log_path: Path = Path(getattr(audit_log, "_path", log_path or DEFAULT_UIA_AUDIT_PATH))
        else:
            resolved = Path(log_path) if log_path is not None else DEFAULT_UIA_AUDIT_PATH
            self._log_path = resolved
            self._audit_log = get_shared_audit_log(resolved, enable_hash_chain=True)

    @property
    def log_path(self) -> Path:
        return self._log_path

    @property
    def audit_log(self) -> AuditLog:
        return self._audit_log

    def read_all(self) -> List[AuditRecord]:
        return self._audit_log.read_all()

    def verify_chain(self):
        return self._audit_log.verify_chain()

    def _append(
        self,
        *,
        event_type: AuditEventType,
        outcome: str,
        action: str,
        fingerprint: str = "",
        confirmation_ref: str = "",
        failure_reason: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        record = AuditRecord(
            event_type=event_type,
            outcome=outcome,
            agent_id="uia_subsystem",
            op_type=f"uia.{action}",
            fingerprint=str(fingerprint or ""),
            confirmation_ref=str(confirmation_ref or ""),
            failure_reason=str(failure_reason or "")[:300],
            extra=_redact_extra(extra),
        )
        self._audit_log.append(record)

    def log_auth_request(
        self,
        *,
        action: str,
        risk_level: str,
        process_id: Optional[int] = None,
        hwnd: Optional[int] = None,
        fingerprint: str = "",
        request_id: str = "",
    ) -> None:
        self._append(
            event_type=AuditEventType.FINGERPRINT_COMPUTED,
            outcome="requested",
            action=action,
            fingerprint=fingerprint,
            extra={
                "uia_event": "auth_request",
                "action": action,
                "risk_level": risk_level,
                "process_id": process_id,
                "hwnd": hwnd,
                "request_id": request_id,
            },
        )

    def log_auth_granted(
        self,
        *,
        action: str,
        token_value: Optional[str] = None,
        fingerprint: str = "",
        process_id: Optional[int] = None,
        hwnd: Optional[int] = None,
        plan_id: str = "",
        step_id: str = "",
    ) -> None:
        self._append(
            event_type=AuditEventType.AUTH_GRANTED,
            outcome="granted",
            action=action,
            fingerprint=fingerprint,
            confirmation_ref=make_confirmation_ref(token_value),
            extra={
                "uia_event": "auth_granted",
                "action": action,
                "process_id": process_id,
                "hwnd": hwnd,
                "plan_id": plan_id,
                "step_id": step_id,
            },
        )

    def log_auth_denied(
        self,
        *,
        action: str,
        reason: str,
        token_value: Optional[str] = None,
        fingerprint: str = "",
        process_id: Optional[int] = None,
        hwnd: Optional[int] = None,
    ) -> None:
        self._append(
            event_type=AuditEventType.AUTH_DENIED,
            outcome="denied",
            action=action,
            fingerprint=fingerprint,
            confirmation_ref=make_confirmation_ref(token_value),
            failure_reason=reason,
            extra={
                "uia_event": "auth_denied",
                "action": action,
                "process_id": process_id,
                "hwnd": hwnd,
            },
        )

    def log_exec_start(
        self,
        *,
        action: str,
        hwnd: Optional[int] = None,
        process_id: Optional[int] = None,
        control_type: str = "",
        automation_id: str = "",
        element_name: Optional[str] = None,
        fingerprint: str = "",
    ) -> None:
        self._append(
            event_type=AuditEventType.AUDIT_START,
            outcome="started",
            action=action,
            fingerprint=fingerprint,
            extra={
                "uia_event": "exec_start",
                "action": action,
                "target_identity": {
                    "hwnd": hwnd,
                    "process_id": process_id,
                    "control_type": control_type,
                    "automation_id": automation_id,
                    "element_name_hash": hash_untrusted_text(element_name),
                },
            },
        )

    def log_exec_success(
        self,
        *,
        action: str,
        outcome_summary: str,
        hwnd: Optional[int] = None,
        process_id: Optional[int] = None,
        fingerprint: str = "",
    ) -> None:
        self._append(
            event_type=AuditEventType.OP_AUTHORIZED,
            outcome="success",
            action=action,
            fingerprint=fingerprint,
            extra={
                "uia_event": "exec_success",
                "action": action,
                "outcome_summary": outcome_summary,
                "hwnd": hwnd,
                "process_id": process_id,
            },
        )

    def log_exec_failure(
        self,
        *,
        action: str,
        error_type: str,
        reason: str = "",
        hwnd: Optional[int] = None,
        process_id: Optional[int] = None,
        fingerprint: str = "",
    ) -> None:
        self._append(
            event_type=AuditEventType.AUDIT_ERROR,
            outcome="failure",
            action=action,
            fingerprint=fingerprint,
            failure_reason=reason,
            extra={
                "uia_event": "exec_failure",
                "action": action,
                "error_type": error_type,
                "hwnd": hwnd,
                "process_id": process_id,
            },
        )

    def log_emergency_stop(
        self,
        *,
        action: str,
        reason: str = "",
        hwnd: Optional[int] = None,
    ) -> None:
        self._append(
            event_type=AuditEventType.OP_DENIED,
            outcome="emergency_stop",
            action=action,
            failure_reason=reason,
            extra={
                "uia_event": "emergency_stop",
                "action": action,
                "hwnd": hwnd,
            },
        )

    def log_cancellation(
        self,
        *,
        action: str,
        reason: str = "",
        hwnd: Optional[int] = None,
    ) -> None:
        self._append(
            event_type=AuditEventType.OP_DENIED,
            outcome="cancelled",
            action=action,
            failure_reason=reason,
            extra={
                "uia_event": "cancellation",
                "action": action,
                "hwnd": hwnd,
            },
        )


__all__ = [
    "AuditWriteError",
    "DEFAULT_UIA_AUDIT_PATH",
    "UIAAuditLogger",
    "hash_untrusted_text",
    "make_confirmation_ref",
]
