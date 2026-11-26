"""
core.development — Secure development foundation for NEMO autonomous coding.

DEV-1 provides the security and authorisation infrastructure:

  :class:`ProjectScope`           — operator-approved project boundary
  :class:`WorkScope`              — per-task permission envelope
  :class:`ScopeEnforcer`          — path and operation validation
  :class:`WorkScopeRegistry`      — trusted token-based scope resolution
  :class:`ExecutionPolicy`        — operation type definitions and validation
  :class:`AuditLog`               — structured append-oriented audit records
  :func:`compute_dev_fingerprint` — canonical operation fingerprinting (dfp2)

DEV-1.2 security closure additions:

  :class:`DevTaskContext`         — trusted internal task/agent/request binding (SEC-3)
  :class:`LiveAuthHandle`         — live registry-backed authorization handle (SEC-4)
  :class:`LiveAuthError`          — raised when live authorization fails
  :func:`compute_dev_fingerprint_legacy` — dfp1 legacy fingerprint for compatibility
  :func:`get_shared_audit_log`    — shared AuditLog instance per path (multi-instance safety)

DEV-1.4 production hardening additions:

  :class:`AuditWriteError`        — raised when audit write fails under require_audit=True
  :class:`DevelopmentTaskStore`   — production ownership boundary for task registration
  :class:`DevIOBroker`            — authorised I/O boundary for development skills
  :class:`DevIOBrokerError`       — raised when I/O authorization fails

No code execution, subprocess management, or Git operations are
implemented here (DEV-2+).
"""
from __future__ import annotations

from core.development.project_scope import ProjectScope
from core.development.work_scope import WorkScope, WorkScopeState
from core.development.scope_enforcer import ScopeEnforcer, AuthorizationError
from core.development.execution_policy import OperationType, ExecutionPolicy
from core.development.fingerprint import (
    compute_dev_fingerprint,
    compute_dev_fingerprint_legacy,
    FingerprintResult,
)
from core.development.audit_record import (
    AuditRecord,
    AuditLog,
    AuditEventType,
    AuditWriteError,
    get_shared_audit_log,
)
from core.development.work_scope_registry import WorkScopeRegistry
from core.development.dev_task_context import DevTaskContext
from core.development.live_auth_handle import LiveAuthHandle, LiveAuthError
from core.development.task_store import DevelopmentTaskStore
from core.development.io_broker import DevIOBroker, DevIOBrokerError

__all__ = [
    # DEV-1 core
    "ProjectScope",
    "WorkScope",
    "WorkScopeState",
    "ScopeEnforcer",
    "AuthorizationError",
    "OperationType",
    "ExecutionPolicy",
    "compute_dev_fingerprint",
    "FingerprintResult",
    "AuditRecord",
    "AuditLog",
    "AuditEventType",
    "WorkScopeRegistry",
    # DEV-1.2 security closure
    "DevTaskContext",
    "LiveAuthHandle",
    "LiveAuthError",
    "compute_dev_fingerprint_legacy",
    "get_shared_audit_log",
    # DEV-1.4 production hardening
    "AuditWriteError",
    "DevelopmentTaskStore",
    "DevIOBroker",
    "DevIOBrokerError",
]
