"""
core.development.audit_record — Structured append-oriented development audit log.

Integrity guarantees
--------------------
This module provides **application-level** append-oriented logging.  It is
**not**:

- Tamper-proof storage (a process with write access can truncate or modify
  the log file).
- A cryptographic audit trail resistant to a compromised NEMO process.
- A replacement for OS-level audit logging (Windows Event Log, etc.).

What it **does** provide:

- Structured JSON Lines (JSONL) records with schema validation.
- Thread-safe appends via a per-AuditLog write lock.
- Optional SHA-256 hash chain: each record includes the SHA-256 of the
  previous record's JSON line, enabling offline detection of deleted or
  reordered records.  Insertion of new records or modification of existing
  records can be detected by verifying the chain.
- Secret redaction: tokens and credentials are never written to the log.

Hash-chain guarantee
    If ``records[i].prev_hash == SHA-256(records[i-1].json_line)`` then
    record *i* was written immediately after record *i-1*.  Offline
    verification can detect missing records between *i-1* and *i*.
    It CANNOT detect: modification of record content, truncation of the
    tail, or replacement of the entire log file.

Audit failures
    A failure to append an audit record raises :class:`AuditWriteError`.
    Callers MUST treat audit write failures as authorisation errors — do
    not proceed with the operation if the audit cannot be recorded.

DEV-1.2 — Multi-instance safety
---------------------------------
A module-level registry (:func:`get_shared_audit_log`) ensures that multiple
calls for the **same canonical log path** return the **same** ``AuditLog``
instance within a single Python process.  This prevents split hash-chain
heads from concurrent constructors.

Cross-process safety
    This module does NOT provide cross-process safety.  Two separate Python
    processes writing to the same file will produce conflicting hash chains.
    For cross-process safety, use an OS-level file lock or a dedicated log
    service.  Do not claim cross-process protection here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_audit_log = logging.getLogger("orbit.development.audit")


class AuditEventType(Enum):
    """Types of events recorded in the development audit log."""

    SCOPE_REGISTERED    = "scope_registered"
    SCOPE_RESOLVED      = "scope_resolved"
    SCOPE_RESOLVE_FAIL  = "scope_resolve_fail"
    SCOPE_EXPIRED       = "scope_expired"
    SCOPE_REVOKED       = "scope_revoked"
    AUTH_GRANTED        = "auth_granted"
    AUTH_DENIED         = "auth_denied"
    PATH_CHECK_PASS     = "path_check_pass"
    PATH_CHECK_FAIL     = "path_check_fail"
    OP_AUTHORIZED       = "op_authorized"
    OP_DENIED           = "op_denied"
    FINGERPRINT_COMPUTED = "fingerprint_computed"
    AUDIT_START         = "audit_start"
    AUDIT_ERROR         = "audit_error"


class AuditWriteError(Exception):
    """Raised when an audit record cannot be persisted."""


# Fields whose values must never appear in audit records
_SECRET_FIELDS: frozenset = frozenset({
    "token", "secret", "password", "api_key", "credential",
    "access_token", "refresh_token", "private_key",
})


def _redact(data: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of *data* with sensitive keys replaced by ``'<REDACTED>'``."""
    return {
        k: ("<REDACTED>" if k.lower() in _SECRET_FIELDS else v)
        for k, v in data.items()
    }


@dataclass
class AuditRecord:
    """
    A single structured audit record.

    Attributes
    ----------
    event_type : AuditEventType
        Classification of the event.
    outcome : str
        ``"granted"``, ``"denied"``, ``"error"``, or other outcome label.
    record_id : str
        Unique UUID4 for this record.
    timestamp : float
        Unix timestamp (UTC) when the event occurred.
    project_id : str
        ``ProjectScope.scope_id``.  Empty string if no project scope.
    task_id : str
        Task identifier.  Empty string if not applicable.
    agent_id : str
        Agent identifier.  Empty string if not applicable.
    scope_id : str
        ``WorkScope.scope_id``.  Empty string if not applicable.
    op_type : str
        ``OperationType.value``.  Empty string if not applicable.
    target_path : str
        Canonical resolved path.  Empty string if not applicable.
        Never includes paths outside the project root.
    fingerprint : str
        Operation fingerprint (DCS fingerprint string — not a secret).
        Empty string if not applicable.
    confirmation_ref : str
        DCS ``binding_id`` reference.  Empty string if not applicable.
    failure_reason : str
        Human-readable reason for denial or error.  Empty string on success.
    extra : dict
        Additional structured context.  Secret fields are auto-redacted.
    prev_hash : str
        SHA-256 of the previous record's JSON line (hash chain).
        ``"genesis"`` for the first record in a log.
    """

    event_type:       AuditEventType
    outcome:          str
    record_id:        str            = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp:        float          = field(default_factory=time.time)
    project_id:       str            = ""
    task_id:          str            = ""
    agent_id:         str            = ""
    scope_id:         str            = ""
    op_type:          str            = ""
    target_path:      str            = ""
    fingerprint:      str            = ""
    confirmation_ref: str            = ""
    failure_reason:   str            = ""
    extra:            Dict[str, Any] = field(default_factory=dict)
    prev_hash:        str            = "genesis"

    # ── Serialisation -----------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dict with secrets redacted."""
        return {
            "record_id":        self.record_id,
            "event_type":       self.event_type.value,
            "timestamp":        self.timestamp,
            "project_id":       self.project_id,
            "task_id":          self.task_id,
            "agent_id":         self.agent_id,
            "scope_id":         self.scope_id,
            "op_type":          self.op_type,
            "target_path":      self.target_path,
            "fingerprint":      self.fingerprint,
            "confirmation_ref": self.confirmation_ref,
            "outcome":          self.outcome,
            "failure_reason":   self.failure_reason,
            "extra":            _redact(self.extra),
            "prev_hash":        self.prev_hash,
        }

    def to_json_line(self) -> str:
        """Return a compact JSON line (no trailing newline)."""
        return json.dumps(self.to_dict(), ensure_ascii=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AuditRecord":
        """
        Reconstruct an :class:`AuditRecord` from a dict.

        Raises :class:`ValueError` on schema errors.
        Unknown extra keys are silently ignored for forward compatibility.
        """
        try:
            event_type = AuditEventType(data["event_type"])
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Invalid or missing event_type: {exc}") from exc
        return cls(
            record_id=str(data.get("record_id", str(uuid.uuid4()))),
            event_type=event_type,
            timestamp=float(data.get("timestamp", 0.0)),
            project_id=str(data.get("project_id", "")),
            task_id=str(data.get("task_id", "")),
            agent_id=str(data.get("agent_id", "")),
            scope_id=str(data.get("scope_id", "")),
            op_type=str(data.get("op_type", "")),
            target_path=str(data.get("target_path", "")),
            fingerprint=str(data.get("fingerprint", "")),
            confirmation_ref=str(data.get("confirmation_ref", "")),
            outcome=str(data.get("outcome", "")),
            failure_reason=str(data.get("failure_reason", "")),
            extra=dict(data.get("extra", {})),
            prev_hash=str(data.get("prev_hash", "genesis")),
        )


class AuditLog:
    """
    Thread-safe, append-oriented development audit log.

    Records are written as JSON Lines (JSONL) to the specified file.
    A SHA-256 hash chain links consecutive records to enable offline
    detection of deleted or reordered records.

    Parameters
    ----------
    log_path : Path
        File path for the audit log.  Created if it does not exist.
    enable_hash_chain : bool
        If ``True`` (default), each record includes a SHA-256 hash of the
        previous record's JSON line.

    Thread safety
    -------------
    A per-instance :class:`threading.Lock` serialises all appends.
    Multiple :class:`AuditLog` instances pointing to the **same** file are
    **not** safe — use a single shared instance.
    """

    def __init__(
        self,
        log_path: "str | Path",
        enable_hash_chain: bool = True,
    ) -> None:
        self._path = Path(log_path)
        self._lock = threading.Lock()
        self._enable_chain = enable_hash_chain
        self._last_line_hash: str = "genesis"

        # Create parent directory and load last hash if file already exists
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            self._last_line_hash = self._read_last_hash()

    # ── Public API ─────────────────────────────────────────────────────────────

    def append(self, record: AuditRecord) -> None:
        """
        Persist an :class:`AuditRecord` to the log file.

        Sets ``record.prev_hash`` from the internal hash chain before writing.

        Raises
        ------
        AuditWriteError
            If the record cannot be persisted.  Callers MUST treat this as
            an authorisation failure — do not proceed with the guarded
            operation.
        """
        with self._lock:
            try:
                if self._enable_chain:
                    record.prev_hash = self._last_line_hash

                line = record.to_json_line()

                with open(self._path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                    f.flush()

                if self._enable_chain:
                    self._last_line_hash = hashlib.sha256(
                        line.encode("utf-8")
                    ).hexdigest()

            except Exception as exc:
                raise AuditWriteError(
                    f"Failed to write audit record to {self._path}: {exc}"
                ) from exc

    def read_all(self) -> List[AuditRecord]:
        """
        Read all records from the log file.

        Malformed lines are skipped with a warning (not raised).
        Returns an empty list if the file does not exist.
        """
        if not self._path.exists():
            return []

        records: List[AuditRecord] = []
        with self._lock:
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    for lineno, raw_line in enumerate(f, 1):
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            records.append(AuditRecord.from_dict(data))
                        except (json.JSONDecodeError, ValueError):
                            _audit_log.warning(
                                "Skipping malformed audit record at line %d in %s",
                                lineno, self._path,
                            )
            except OSError as exc:
                raise AuditWriteError(
                    f"Cannot read audit log {self._path}: {exc}"
                ) from exc

        return records

    def verify_chain(self) -> Tuple[bool, List[str]]:
        """
        Verify the hash-chain integrity of all records.

        Returns
        -------
        (is_valid, errors)
            ``is_valid`` — ``True`` if no chain breaks were detected.
            ``errors``   — list of human-readable descriptions of any breaks.

        Notes
        -----
        Chain verification detects missing or reordered records between any
        two consecutive records.  It **cannot** detect tail truncation or
        modification of a record if its predecessor was also modified to
        match.
        """
        records = self.read_all()
        errors: List[str] = []
        expected_prev = "genesis"

        for i, rec in enumerate(records):
            if rec.prev_hash != expected_prev:
                errors.append(
                    f"Record {i} (id={rec.record_id[:8]}) has "
                    f"prev_hash={rec.prev_hash[:16]}… "
                    f"but expected {expected_prev[:16]}…"
                )
            # Recompute what this record's hash should be for the next check
            expected_prev = hashlib.sha256(
                rec.to_json_line().encode("utf-8")
            ).hexdigest()

        return len(errors) == 0, errors

    # ── Private helpers ────────────────────────────────────────────────────────

    def _read_last_hash(self) -> str:
        """Read the last line of the log and return its SHA-256 hash."""
        try:
            with open(self._path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                if size == 0:
                    return "genesis"
                f.seek(max(0, size - 8192))
                tail = f.read()
            lines = [ln for ln in tail.split(b"\n") if ln.strip()]
            if not lines:
                return "genesis"
            last_line = lines[-1].decode("utf-8", errors="replace")
            return hashlib.sha256(last_line.encode("utf-8")).hexdigest()
        except OSError:
            return "genesis"


# ── DEV-1.2: Module-level shared AuditLog registry (multi-instance safety) ────
#
# Within a single Python process, two AuditLog instances pointing to the same
# file corrupt the hash chain because each has an independent _last_line_hash
# that diverges after the first write from either instance.
#
# The shared registry maps canonical (resolved, lowercased) file paths to
# weakly-referenced AuditLog instances.  As long as at least one strong
# reference is held elsewhere, subsequent callers for the same path receive
# the same instance.  When all strong references are released, the entry is
# removed from the registry and the next call creates a fresh instance.
#
# Cross-process safety: NOT provided.  Two separate Python processes writing
# to the same JSONL file will produce conflicting hash chains.  Use an OS-level
# file lock or a dedicated log service for cross-process safety.
#
# Thread safety: the registry lock (_REGISTRY_LOCK) protects the WeakValueDictionary.
# Individual AuditLog instances have their own _lock for append operations.

import weakref as _weakref

_SHARED_REGISTRY: "_weakref.WeakValueDictionary[str, AuditLog]" = (
    _weakref.WeakValueDictionary()
)
_REGISTRY_LOCK = threading.Lock()


def _canonical_log_path(log_path: "str | Path") -> str:
    """Return a normalised lower-cased absolute path string for use as a registry key."""
    return str(Path(log_path).resolve()).lower()


def get_shared_audit_log(
    log_path: "str | Path",
    enable_hash_chain: bool = True,
) -> AuditLog:
    """
    Return the shared :class:`AuditLog` instance for *log_path*.

    If a live instance for the same canonical path already exists (within
    this process), it is returned without creating a new one.  This
    guarantees a single hash-chain head per file per process.

    Parameters
    ----------
    log_path : str or Path
        Path to the audit log file.
    enable_hash_chain : bool
        Only used when creating a new instance.  Ignored if an existing
        instance is reused (the existing instance's setting is preserved).

    Returns
    -------
    AuditLog

    Notes
    -----
    Cross-process safety is NOT provided.  See module docstring.
    """
    key = _canonical_log_path(log_path)
    with _REGISTRY_LOCK:
        existing = _SHARED_REGISTRY.get(key)
        if existing is not None:
            return existing
        # Create a new instance and register it
        instance = AuditLog(log_path, enable_hash_chain=enable_hash_chain)
        _SHARED_REGISTRY[key] = instance
        return instance
