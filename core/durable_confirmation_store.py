"""
core/durable_confirmation_store.py
===================================
NEMO Phase 25D-1 — Durable Confirmation Replay Protection

Persists confirmation records to disk as individual versioned JSON files
so that a confirmation cannot be reused after a process restart or
orchestration resume.

CONCURRENCY & PROCESS MODEL:
  1. Durable confirmation consumption is designed for the current single-process,
     multi-threaded NEMO runtime.
  2. A threading.Lock serializes operations sharing the same store instance.
  3. Atomic file replacement (os.replace) protects against partially written
     records, but does NOT make cross-process read-modify-write atomic.
  4. Multiple independent store instances or processes sharing the same data
     directory are not supported for concurrent consumption.
  5. OS-level locking or another cross-process atomicity mechanism is required
     before multi-process deployment.

SECURITY PURPOSE & INVARIANTS:
  - In-memory replay protection (_consumed_bindings) is insufficient across
    process restarts.
  - Durable confirmation records guarantee single-use consumption semantics
    across crashes or restarts within the supported single-process runtime model.
  - CONFIRMATION_NEVER_IN_LLM_CONTEXT: Confirmation tokens and sensitive
    lifecycle states are never injected into LLM context prompts.
  - CONFIRMATION_TOKENS_NEVER_IN_LOGS: Confirmation tokens and auth material
    are sanitized and never written to logs or audit traces.
  - PERSISTED_RECORD_IS_NOT_PERMANENT_AUTHORIZATION: Persisted records are
    cryptographic-style bindings and single-use consume gates; they do NOT
    grant perpetual authority. Expiry, cancellation, and fingerprint matching
    are always re-evaluated at consume time.
  - CREDENTIAL_MATERIAL_NEVER_PERSISTED: Credentials, auth headers, access
    tokens, and API response bodies are NEVER written to confirmation files.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# =============================================================================
# Security Invariants & Module Constants
# =============================================================================

CONFIRMATION_NEVER_IN_LLM_CONTEXT: bool = True
CONFIRMATION_TOKENS_NEVER_IN_LOGS: bool = True
SCHEMA_VERSION: str = "25d1"
DEFAULT_CONFIRMATION_TTL_SECONDS: float = 300.0

_log = logging.getLogger("orbit.durable_confirmation_store")


# =============================================================================
# Consume Outcome Enum
# =============================================================================

class ConsumeOutcome(str, Enum):
    """Outcomes for atomic confirmation consumption attempts."""

    CONSUMED = "CONSUMED"
    ALREADY_CONSUMED = "ALREADY_CONSUMED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    FINGERPRINT_MISMATCH = "FINGERPRINT_MISMATCH"
    PLAN_STEP_MISMATCH = "PLAN_STEP_MISMATCH"
    UNKNOWN_BINDING = "UNKNOWN_BINDING"
    STORAGE_ERROR = "STORAGE_ERROR"


# =============================================================================
# Confirmation Record
# =============================================================================

@dataclass
class ConfirmationRecord:
    """
    Persisted metadata for a single confirmation binding.

    Contains only opaque binding references and parameter fingerprints.
    NEVER contains credentials, tokens, or sensitive response data.
    """

    binding_id: str
    plan_id: str
    step_id: str
    operation_fingerprint: str
    created_at: float
    expires_at: float
    consumed_at: Optional[float] = None
    cancelled_at: Optional[float] = None
    schema_version: str = SCHEMA_VERSION

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    @property
    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled_at is not None

    def check_expired(self, current_time: Optional[float] = None) -> bool:
        now = current_time if current_time is not None else time.time()
        return now > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.schema_version,
            "schema_version": self.schema_version,
            "binding_id": self.binding_id,
            "plan_id": self.plan_id,
            "step_id": self.step_id,
            "operation_fingerprint": self.operation_fingerprint,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "consumed_at": self.consumed_at,
            "cancelled_at": self.cancelled_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConfirmationRecord":
        version = data.get("version") or data.get("schema_version")
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"Schema version mismatch: expected {SCHEMA_VERSION!r}, got {version!r}"
            )
        return cls(
            binding_id=str(data["binding_id"]),
            plan_id=str(data["plan_id"]),
            step_id=str(data["step_id"]),
            operation_fingerprint=str(data["operation_fingerprint"]),
            created_at=float(data["created_at"]),
            expires_at=float(data["expires_at"]),
            consumed_at=float(data["consumed_at"]) if data.get("consumed_at") is not None else None,
            cancelled_at=float(data["cancelled_at"]) if data.get("cancelled_at") is not None else None,
            schema_version=str(version),
        )


# =============================================================================
# Helper: Atomic File Write
# =============================================================================

def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
    """
    Atomically write data as JSON to the target path using a temp file and replace.
    On POSIX, os.replace is atomic. On Windows, os.replace safely overwrites target.
    """
    tmp_fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# =============================================================================
# Durable Confirmation Store
# =============================================================================

class DurableConfirmationStore:
    """
    Filesystem-backed durable store for confirmation lifecycle tracking and replay prevention.

    Storage directory: data/confirmation_records/
    File naming: <binding_id>.json
    Concurrency: threading.Lock() serializes access within a single process.
        Atomic os.replace prevents partial writes but does not provide cross-process
        concurrency control.
    """

    VERSION = SCHEMA_VERSION
    SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_\-\.]{1,128}$")

    def __init__(
        self,
        data_dir: Optional[Path | str] = None,
        default_ttl: float = DEFAULT_CONFIRMATION_TTL_SECONDS,
    ) -> None:
        if data_dir is not None:
            self.data_dir = Path(data_dir).resolve()
        else:
            project_root = Path(__file__).resolve().parent.parent
            self.data_dir = project_root / "data" / "confirmation_records"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.default_ttl = default_ttl
        self._lock = threading.Lock()

    def _validate_binding_id(self, binding_id: str) -> None:
        """Validate binding_id format to prevent path traversal and shell injection."""
        if (
            not isinstance(binding_id, str)
            or not self.SAFE_ID_PATTERN.match(binding_id)
            or ".." in binding_id
            or binding_id.startswith(".")
        ):
            raise ValueError(f"Invalid binding_id format: {binding_id!r}")

    def _binding_path(self, binding_id: str) -> Path:
        """Return canonical path for a binding_id."""
        self._validate_binding_id(binding_id)
        return self.data_dir / f"{binding_id}.json"

    def register(
        self,
        binding_id: str,
        plan_id: str,
        step_id: str,
        operation_fingerprint: str,
        created_at: Optional[float] = None,
        expires_at: Optional[float] = None,
        ttl_seconds: Optional[float] = None,
    ) -> bool:
        """
        Register a new confirmation record.

        Fails if binding_id already exists (does not silently overwrite).
        Raises ValueError if binding_id already registered or malformed.
        """
        self._validate_binding_id(binding_id)
        now = created_at if created_at is not None else time.time()
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        exp = expires_at if expires_at is not None else (now + ttl)

        record = ConfirmationRecord(
            binding_id=binding_id,
            plan_id=plan_id,
            step_id=step_id,
            operation_fingerprint=operation_fingerprint,
            created_at=now,
            expires_at=exp,
            consumed_at=None,
            cancelled_at=None,
            schema_version=self.VERSION,
        )

        path = self._binding_path(binding_id)
        with self._lock:
            if path.exists():
                raise ValueError(
                    f"Confirmation binding {binding_id!r} is already registered."
                )
            try:
                _atomic_write(path, record.to_dict())
            except Exception as exc:
                _log.error("[DURABLE_CONFIRM] Failed to write record for %r: %s", binding_id, exc)
                raise
        return True

    def consume(
        self,
        binding_id: str,
        plan_id: str,
        step_id: str,
        operation_fingerprint: str,
        current_time: Optional[float] = None,
    ) -> ConsumeOutcome:
        """
        Atomically consume a confirmation binding.

        Enforces all verification rules:
          - UNKNOWN_BINDING if record does not exist
          - STORAGE_ERROR if record file is corrupted or schema version mismatch
          - ALREADY_CONSUMED if previously consumed
          - CANCELLED if cancelled_at is set
          - EXPIRED if expires_at in the past
          - PLAN_STEP_MISMATCH if plan_id or step_id differs
          - FINGERPRINT_MISMATCH if operation_fingerprint differs
          - CONSUMED on successful first consumption (marks consumed_at and writes atomically)
        """
        try:
            self._validate_binding_id(binding_id)
            path = self._binding_path(binding_id)
        except ValueError:
            return ConsumeOutcome.UNKNOWN_BINDING

        with self._lock:
            if not path.is_file():
                return ConsumeOutcome.UNKNOWN_BINDING

            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning("[DURABLE_CONFIRM] Failed to read record for %r: %s", binding_id, exc)
                return ConsumeOutcome.STORAGE_ERROR

            if not isinstance(data, dict):
                return ConsumeOutcome.STORAGE_ERROR

            # Schema version check
            version = data.get("version") or data.get("schema_version")
            if version != self.VERSION:
                _log.warning(
                    "[DURABLE_CONFIRM] Schema version mismatch for %r: expected %s, got %s",
                    binding_id, self.VERSION, version,
                )
                return ConsumeOutcome.STORAGE_ERROR

            # Verify required fields
            required_fields = (
                "binding_id",
                "plan_id",
                "step_id",
                "operation_fingerprint",
                "created_at",
                "expires_at",
            )
            for rf in required_fields:
                if rf not in data:
                    _log.warning("[DURABLE_CONFIRM] Missing field %r in record %r", rf, binding_id)
                    return ConsumeOutcome.STORAGE_ERROR

            # Replay check (already consumed)
            if data.get("consumed_at") is not None:
                return ConsumeOutcome.ALREADY_CONSUMED

            # Cancellation check
            if data.get("cancelled_at") is not None:
                return ConsumeOutcome.CANCELLED

            # Expiration check
            now = current_time if current_time is not None else time.time()
            try:
                expires_at = float(data["expires_at"])
            except (TypeError, ValueError):
                return ConsumeOutcome.STORAGE_ERROR

            if now > expires_at:
                return ConsumeOutcome.EXPIRED

            # Plan and step bound check
            if data.get("plan_id") != plan_id or data.get("step_id") != step_id:
                _log.warning(
                    "[DURABLE_CONFIRM] Plan/step mismatch for %r: record has (%s, %s), caller passed (%s, %s)",
                    binding_id, data.get("plan_id"), data.get("step_id"), plan_id, step_id,
                )
                return ConsumeOutcome.PLAN_STEP_MISMATCH

            # Operation fingerprint check
            if data.get("operation_fingerprint") != operation_fingerprint:
                _log.warning(
                    "[DURABLE_CONFIRM] Fingerprint mismatch for %r: record has %s, caller passed %s",
                    binding_id,
                    str(data.get("operation_fingerprint"))[:12],
                    str(operation_fingerprint)[:12],
                )
                return ConsumeOutcome.FINGERPRINT_MISMATCH

            # Mark consumed and atomically update on disk
            data["consumed_at"] = now
            try:
                _atomic_write(path, data)
            except Exception as write_exc:
                _log.error(
                    "[DURABLE_CONFIRM] Storage write error during consume for %r: %s",
                    binding_id, write_exc,
                )
                return ConsumeOutcome.STORAGE_ERROR

            _log.info("[DURABLE_CONFIRM] Successfully consumed binding %r for plan=%s step=%s", binding_id, plan_id, step_id)
            return ConsumeOutcome.CONSUMED

    def cancel(self, binding_id: str, current_time: Optional[float] = None) -> bool:
        """
        Mark confirmation binding as cancelled.

        Idempotent: if already cancelled, returns True without error.
        Returns False if record does not exist or storage failure occurs.
        """
        try:
            self._validate_binding_id(binding_id)
            path = self._binding_path(binding_id)
        except ValueError:
            return False

        with self._lock:
            if not path.is_file():
                return False

            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                return False

            if not isinstance(data, dict):
                return False

            version = data.get("version") or data.get("schema_version")
            if version != self.VERSION:
                return False

            if data.get("consumed_at") is not None:
                return False  # Cannot cancel already consumed binding

            if data.get("cancelled_at") is not None:
                return True  # Idempotent

            now = current_time if current_time is not None else time.time()
            data["cancelled_at"] = now
            try:
                _atomic_write(path, data)
                return True
            except Exception as exc:
                _log.error("[DURABLE_CONFIRM] Failed to write cancelled state for %r: %s", binding_id, exc)
                return False

    def is_consumed(self, binding_id: str) -> bool:
        """Check if a binding has been consumed without modifying it."""
        rec = self.load(binding_id)
        return rec is not None and rec.is_consumed

    def load(self, binding_id: str) -> Optional[ConfirmationRecord]:
        """
        Load and validate a confirmation record.

        Returns None if not found, malformed, or schema version mismatch.
        """
        try:
            self._validate_binding_id(binding_id)
            path = self._binding_path(binding_id)
        except ValueError:
            return None

        with self._lock:
            if not path.is_file():
                return None

            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning("[DURABLE_CONFIRM] Failed to read record for %r: %s", binding_id, exc)
                return None

            if not isinstance(data, dict):
                return None

            try:
                return ConfirmationRecord.from_dict(data)
            except Exception as exc:
                _log.warning("[DURABLE_CONFIRM] Failed to parse record for %r: %s", binding_id, exc)
                return None

    def delete(self, binding_id: str) -> bool:
        """
        Remove the confirmation record file.

        Called on terminal plan states (COMPLETED/FAILED/CANCELLED/DEADLINE_EXHAUSTED).
        Returns True if deleted or did not exist, False on OS error.
        """
        try:
            self._validate_binding_id(binding_id)
            path = self._binding_path(binding_id)
        except ValueError:
            return False

        with self._lock:
            try:
                if path.is_file():
                    path.unlink()
                    return True
                return False
            except OSError as exc:
                _log.warning("[DURABLE_CONFIRM] Failed to delete record for %r: %s", binding_id, exc)
                return False

    def prune_expired(
        self,
        current_time: Optional[float] = None,
        max_age_seconds: float = 86400.0,
    ) -> int:
        """
        Lazily remove expired confirmation records older than max_age_seconds.

        Returns count of removed record files.
        """
        now = current_time if current_time is not None else time.time()
        removed = 0
        with self._lock:
            if not self.data_dir.exists():
                return 0
            for entry in self.data_dir.glob("*.json"):
                try:
                    with open(entry, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if data.get("consumed_at") is not None:
                        continue  # Retain consumed records for replay audit
                    expires_at = float(data.get("expires_at", 0.0))
                    if now > (expires_at + max_age_seconds):
                        entry.unlink()
                        removed += 1
                except Exception:
                    continue
        return removed
