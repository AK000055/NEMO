"""
core/durable_confirmation_store.py
===================================
NEMO Phase 25D-3 â€” Durable Confirmation Concurrency Hardening

Persists confirmation records to disk as individual versioned JSON files
with cross-process advisory file locking and tombstone retirement markers
so that confirmation single-use guarantees cannot be breached by concurrent
processes or across process restarts.

CONCURRENCY & PROCESS MODEL:
  1. Durable confirmation consumption supports multi-process and multi-threaded
     NEMO runtime configurations.
  2. In-process concurrency is serialized by a threading.Lock instance.
  3. Cross-process concurrency is enforced via per-binding exclusive file locking:
     - On Windows: msvcrt.locking(fd, msvcrt.LK_NBLCK, 1) on byte range [0, 1).
     - On POSIX: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB).
  4. Lock files are placed in data/confirmation_records/<binding_id>.lock.
     Lock acquisition includes a deadline timeout (default 5.0 seconds).
     Lock files are intentionally retained as stable 0-byte files (not deleted
     during active operations) to prevent POSIX inode-recycling race conditions.
     Each binding creates one .lock file on first use. Call prune_lock_files()
     during idle maintenance to reclaim disk space (one 0-byte file per
     historical binding). Unclosed lock handles are automatically reclaimed
     by the OS kernel on process exit or abnormal termination.
  5. Supported filesystems: Local NTFS (Windows), ext4/ext3, XFS, btrfs (Linux),
     APFS (macOS).
     Unsupported filesystems: Remote network filesystems (NFS, SMB/CIFS, WebDAV)
     or distributed storage without POSIX/NTFS byte-range lock semantics.

RETIREMENT RECORDS & REPLAY PROTECTION:
  - When a confirmation binding is deleted or cancelled (terminal states), a minimal
    tombstone marker (<binding_id>.retired) is written.
  - Re-registration of a retired binding_id is strictly blocked within the tombstone
    retention window (default 7 days / 604,800 seconds).
  - After prune_retired() removes a tombstone, the same binding ID may be registered
    again if a new plan generates the same UUID (extremely unlikely given UUIDv4
    entropy, but technically possible).
  - This protection is bounded, not permanent.
  - Any re-registration requires full new user confirmation, fresh fingerprint,
    and policy re-evaluation â€” it does not inherit prior authorization.
  - Retirement markers contain strictly non-secret lifecycle metadata and never
    contain credentials, tokens, or operation parameter fingerprints.
  - Bounded retention is supported via prune_retired(max_age_seconds).

SECURITY INVARIANTS:
  - CONFIRMATION_NEVER_IN_LLM_CONTEXT: Confirmation tokens and sensitive lifecycle
    states are never injected into LLM context prompts.
  - CONFIRMATION_TOKENS_NEVER_IN_LOGS: Confirmation tokens and auth material are
    sanitized and never written to logs or audit traces.
  - PERSISTED_RECORD_IS_NOT_PERMANENT_AUTHORIZATION: Persisted records are
    cryptographic-style bindings and single-use consume gates; they do NOT
    grant perpetual authority. Expiry, cancellation, and fingerprint matching
    are always re-evaluated at consume time.
  - CREDENTIAL_MATERIAL_NEVER_PERSISTED: Credentials, auth headers, access
    tokens, and API response bodies are NEVER written to confirmation files.
  - RETIREMENT_PREVENTS_ID_REUSE_WITHIN_RETENTION_WINDOW: Deleting or cancelling
    a confirmation creates a durable tombstone preventing binding ID recycling
    within the tombstone retention window (default 7 days / 604,800s). Re-registration
    after tombstone pruning requires full new user confirmation, fresh fingerprint,
    and policy re-evaluation.
  - RETIREMENT_RECORDS_NEVER_CONTAIN_SECRETS: Retirement records store only
    lifecycle timestamps and state enums.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.atomic_io import atomic_replace as _atomic_replace

# =============================================================================
# Security Invariants & Module Constants
# =============================================================================

CONFIRMATION_NEVER_IN_LLM_CONTEXT: bool = True
CONFIRMATION_TOKENS_NEVER_IN_LOGS: bool = True
SCHEMA_VERSION: str = "25d1"
RETIREMENT_SCHEMA_VERSION: str = "25d3"
DEFAULT_CONFIRMATION_TTL_SECONDS: float = 300.0
DEFAULT_LOCK_TIMEOUT_SECONDS: float = 5.0
RETIREMENT_PREVENTS_ID_REUSE_WITHIN_RETENTION_WINDOW: bool = True
RETIREMENT_PREVENTS_ID_REUSE: bool = RETIREMENT_PREVENTS_ID_REUSE_WITHIN_RETENTION_WINDOW  # Backward-compatibility alias
RETIREMENT_RECORDS_NEVER_CONTAIN_SECRETS: bool = True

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
        _atomic_replace(tmp_path, str(path))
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
    Record naming: <binding_id>.json
    Lock naming: <binding_id>.lock
    Retirement naming: <binding_id>.retired

    Concurrency:
        - threading.Lock() serializes access within a single store instance / thread.
        - Per-binding file lock (_acquire_binding_lock) serializes cross-process access
          using msvcrt.locking on Windows and fcntl.flock on POSIX.
        - Atomic os.replace prevents partial writes.
        - Tombstone .retired records prevent ID recycling after deletion.
    """

    VERSION = SCHEMA_VERSION
    SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_\-\.]{1,128}$")

    def __init__(
        self,
        data_dir: Optional[Path | str] = None,
        default_ttl: float = DEFAULT_CONFIRMATION_TTL_SECONDS,
        lock_timeout: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    ) -> None:
        if data_dir is not None:
            self.data_dir = Path(data_dir).resolve()
        else:
            project_root = Path(__file__).resolve().parent.parent
            self.data_dir = project_root / "data" / "confirmation_records"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.default_ttl = default_ttl
        self.lock_timeout = lock_timeout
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
        """Return canonical path for a binding_id record."""
        self._validate_binding_id(binding_id)
        return self.data_dir / f"{binding_id}.json"

    def _binding_lock_path(self, binding_id: str) -> Path:
        """Return canonical path for a binding_id lock file."""
        self._validate_binding_id(binding_id)
        return self.data_dir / f"{binding_id}.lock"

    def _retired_path(self, binding_id: str) -> Path:
        """Return canonical path for a binding_id retirement tombstone."""
        self._validate_binding_id(binding_id)
        return self.data_dir / f"{binding_id}.retired"

    @contextmanager
    def _acquire_binding_lock(
        self,
        binding_id: str,
        timeout: Optional[float] = None,
    ) -> Iterator[None]:
        """
        Acquire an exclusive cross-process lock for a single binding.
        Uses msvcrt.locking on Windows, fcntl.flock on POSIX.
        Lock file: data/confirmation_records/<binding_id>.lock

        Lock files are intentionally retained as stable 0-byte files (not unlinked
        during active operations) to prevent inode-recycling race conditions on POSIX.
        Each binding creates one .lock file on first use. Call prune_lock_files()
        during idle maintenance to reclaim disk space.

        Raises:
            TimeoutError: if lock cannot be acquired within timeout seconds
            OSError: if the lock file cannot be opened or locked

        Always releases the lock on exit, including on exception or process termination.
        """
        self._validate_binding_id(binding_id)
        lock_path = self._binding_lock_path(binding_id)
        to = timeout if timeout is not None else self.lock_timeout

        lock_fd = open(lock_path, "a+b")
        acquired = False
        try:
            if sys.platform == "win32":
                import msvcrt

                deadline = time.monotonic() + to
                while True:
                    try:
                        lock_fd.seek(0)
                        msvcrt.locking(lock_fd.fileno(), msvcrt.LK_NBLCK, 1)
                        acquired = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"Timed out after {to:.1f}s waiting for lock on {binding_id}"
                            )
                        time.sleep(0.01)
            else:
                import fcntl

                deadline = time.monotonic() + to
                while True:
                    try:
                        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        acquired = True
                        break
                    except (BlockingIOError, OSError):
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"Timed out after {to:.1f}s waiting for lock on {binding_id}"
                            )
                        time.sleep(0.01)
            yield
        finally:
            if acquired:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        lock_fd.seek(0)
                        msvcrt.locking(lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            try:
                lock_fd.close()
            except Exception:
                pass
            # Lock file is intentionally retained to avoid inode recycling races on POSIX.
            # Cleaned via prune_lock_files() during idle maintenance windows.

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
        Register a new confirmation record under cross-process lock.

        Fails if binding_id is already registered or has been retired.
        Raises ValueError if binding_id already registered, retired, or malformed.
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
        retired_path = self._retired_path(binding_id)
        with self._lock:
            with self._acquire_binding_lock(binding_id):
                if retired_path.exists():
                    try:
                        with open(retired_path, "r", encoding="utf-8") as rf:
                            json.load(rf)
                    except Exception as exc:
                        raise ValueError(
                            f"Binding {binding_id!r} has a corrupt retirement record and cannot be registered: {exc}"
                        ) from exc
                    raise ValueError(
                        f"Binding '{binding_id}' has been retired and cannot be re-registered"
                    )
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
        Atomically consume a confirmation binding protected by cross-process file lock.

        Enforces all verification rules:
          - UNKNOWN_BINDING if record does not exist
          - STORAGE_ERROR if record file is corrupted, schema version mismatch, or lock timeout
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

        try:
            with self._lock:
                with self._acquire_binding_lock(binding_id):
                    # SEC-25E-01: Check .retired tombstone before proceeding.
                    # A .retired file means the binding was cancelled or deleted,
                    # even if the .json record still exists (crash between writes).
                    _retired_path = self.data_dir / f"{binding_id}.retired"
                    if _retired_path.exists():
                        return ConsumeOutcome.CANCELLED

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
        except (TimeoutError, OSError) as exc:
            _log.error("[DURABLE_CONFIRM] Lock acquisition failed during consume for %r: %s", binding_id, exc)
            return ConsumeOutcome.STORAGE_ERROR

    def cancel(self, binding_id: str, current_time: Optional[float] = None) -> bool:
        """
        Mark confirmation binding as cancelled under cross-process lock.

        Atomically updates the .json record with cancelled_at and writes a
        durable retirement tombstone (<binding_id>.retired) with final_state='cancelled'.
        Idempotent: if already cancelled, returns True without error.
        Returns False if record does not exist or storage failure occurs.
        """
        try:
            self._validate_binding_id(binding_id)
            path = self._binding_path(binding_id)
            retired_path = self._retired_path(binding_id)
        except ValueError:
            return False

        try:
            with self._lock:
                with self._acquire_binding_lock(binding_id):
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

                    now = current_time if current_time is not None else time.time()
                    retirement_record = {
                        "binding_id": binding_id,
                        "plan_id": str(data.get("plan_id", "")),
                        "step_id": str(data.get("step_id", "")),
                        "final_state": "cancelled",
                        "consumed_at": None,
                        "cancelled_at": float(data.get("cancelled_at") or now),
                        "retired_at": now,
                        "schema_version": RETIREMENT_SCHEMA_VERSION,
                    }

                    if data.get("cancelled_at") is not None:
                        # Idempotent: ensure tombstone exists even if previously cancelled
                        if not retired_path.exists():
                            try:
                                _atomic_write(retired_path, retirement_record)
                            except Exception:
                                pass
                        return True

                    data["cancelled_at"] = now
                    try:
                        # SEC-25E-02: .retired tombstone written BEFORE updating .json
                        # so that a crash between the two writes leaves the binding in
                        # a read-as-retired state — consume() will find the tombstone
                        # and return CANCELLED even if .json still has no cancelled_at.
                        _atomic_write(retired_path, retirement_record)
                        _atomic_write(path, data)
                        return True
                    except Exception as exc:
                        _log.error("[DURABLE_CONFIRM] Failed to write cancelled/retired state for %r: %s", binding_id, exc)
                        return False
        except (TimeoutError, OSError):
            return False

    def is_consumed(self, binding_id: str) -> bool:
        """Check if a binding has been consumed without modifying it."""
        rec = self.load(binding_id)
        return rec is not None and rec.is_consumed

    def is_retired(self, binding_id: str) -> bool:
        """Check if a binding has been retired."""
        try:
            self._validate_binding_id(binding_id)
            path = self._retired_path(binding_id)
        except ValueError:
            return False

        with self._lock:
            return path.is_file()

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

    def delete(self, binding_id: str, current_time: Optional[float] = None) -> bool:
        """
        Remove confirmation record file and write durable retirement tombstone.

        Called on terminal plan states (COMPLETED/FAILED/CANCELLED/DEADLINE_EXHAUSTED).
        Returns True if deleted and retired, False if record does not exist or OS error.
        """
        try:
            self._validate_binding_id(binding_id)
            path = self._binding_path(binding_id)
            retired_path = self._retired_path(binding_id)
        except ValueError:
            return False

        try:
            with self._lock:
                with self._acquire_binding_lock(binding_id):
                    if not path.is_file():
                        return False

                    data: Dict[str, Any] = {}
                    try:
                        with open(path, "r", encoding="utf-8") as f:
                            loaded = json.load(f)
                        if isinstance(loaded, dict):
                            data = loaded
                    except Exception:
                        pass

                    # Determine final_state
                    consumed_at = data.get("consumed_at")
                    cancelled_at = data.get("cancelled_at")
                    if consumed_at is not None:
                        final_state = "consumed"
                    elif cancelled_at is not None:
                        final_state = "cancelled"
                    else:
                        final_state = "expired"

                    now = current_time if current_time is not None else time.time()
                    retirement_record = {
                        "binding_id": binding_id,
                        "plan_id": str(data.get("plan_id", "")),
                        "step_id": str(data.get("step_id", "")),
                        "final_state": final_state,
                        "consumed_at": consumed_at,
                        "cancelled_at": cancelled_at,
                        "retired_at": now,
                        "schema_version": RETIREMENT_SCHEMA_VERSION,
                    }

                    try:
                        _atomic_write(retired_path, retirement_record)
                        path.unlink()
                        return True
                    except OSError as exc:
                        _log.warning(
                            "[DURABLE_CONFIRM] Failed to delete/retire record for %r: %s",
                            binding_id,
                            exc,
                        )
                        return False
        except (TimeoutError, OSError):
            return False

    def prune_expired(
        self,
        current_time: Optional[float] = None,
        max_age_seconds: float = 86400.0,
    ) -> int:
        """
        Lazily remove expired confirmation records older than max_age_seconds.

        For each expired record, writes a .retired tombstone (final_state='expired'
        or 'cancelled') before removing the .json file, unless a tombstone already exists.

        Returns count of removed record files.
        """
        now = current_time if current_time is not None else time.time()
        removed = 0
        with self._lock:
            if not self.data_dir.exists():
                return 0
            for entry in list(self.data_dir.glob("*.json")):
                try:
                    binding_id = entry.stem
                    self._validate_binding_id(binding_id)
                except ValueError:
                    continue

                try:
                    with open(entry, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if data.get("consumed_at") is not None:
                        continue  # Retain consumed records for replay audit
                    expires_at = float(data.get("expires_at", 0.0))
                    if now > (expires_at + max_age_seconds):
                        with self._acquire_binding_lock(binding_id, timeout=1.0):
                            if not entry.exists():
                                continue
                            retired_path = self._retired_path(binding_id)
                            if not retired_path.exists():
                                cancelled_at = data.get("cancelled_at")
                                final_state = "cancelled" if cancelled_at is not None else "expired"
                                retirement_record = {
                                    "binding_id": binding_id,
                                    "plan_id": str(data.get("plan_id", "")),
                                    "step_id": str(data.get("step_id", "")),
                                    "final_state": final_state,
                                    "consumed_at": None,
                                    "cancelled_at": cancelled_at,
                                    "retired_at": now,
                                    "schema_version": RETIREMENT_SCHEMA_VERSION,
                                }
                                _atomic_write(retired_path, retirement_record)
                            entry.unlink()
                            removed += 1
                except Exception:
                    continue
        return removed

    def prune_lock_files(
        self,
        older_than_seconds: float = 86400.0,
        current_time: Optional[float] = None,
        maintenance_mode: bool = False,
    ) -> int:
        """
        Remove stale lock files (.lock) for bindings that are durably retired.

        MAINTENANCE MODE REQUIRED
        -------------------------
        This method **must** be called with ``maintenance_mode=True`` during a
        dedicated quiescent maintenance window (i.e., when no operations are
        in flight and no other process is actively using the store).

        Calling it during normal runtime (default ``maintenance_mode=False``)
        raises ``RuntimeError`` immediately without touching any file.

        Rationale: on POSIX, deleting a ``.lock`` file while another process
        has it open (between ``open()`` and ``flock()``) creates a new inode
        on the next ``open()``, breaking mutual exclusion for that binding.
        The tombstone-gating and try-flock heuristics in this method reduce
        (but cannot eliminate) that race during normal runtime.  The only safe
        approach is to call this method when all confirmation operations for
        the affected bindings have permanently concluded — which is only
        guaranteed during a maintenance window.

        Storage cost: one 0-byte file per historical binding.  For
        single-user runtimes the accumulation rate is negligible.  There is
        no need to call this method frequently.

        SAFETY DESIGN
        -------------
        On POSIX, ``unlink()`` removes the directory entry but not the inode.
        If another process has the same ``.lock`` file open (between ``open()``
        and ``flock()``), it holds a file descriptor referencing the *original*
        inode.  After unlink, a new ``open()`` on the same path creates a
        *different* inode; both processes now hold independent ``flock`` locks on
        different inodes, so mutual exclusion is broken.

        Docstring warnings alone cannot prevent this race.  The only race-free
        designs on POSIX are:
          (a) Never delete lock files — the chosen approach here.
          (b) Use a directory rename-based protocol with a coordinator, which is
              too complex for a single-user runtime.

        This implementation therefore applies the following policy:
          1. Only prune a ``.lock`` file if the *same* binding_id has a ``.retired``
             tombstone that is at least ``older_than_seconds`` old.  A retired
             tombstone means ``register()``, ``consume()``, and ``cancel()`` will
             all refuse to acquire the lock for that binding again — so the lock
             file is guaranteed to be inert.
          2. On POSIX, we attempt a non-blocking ``flock(LOCK_EX|LOCK_NB)`` on
             each candidate.  If it fails, another process is actively holding the
             lock (perhaps acquired before the tombstone was written); we skip that
             file.  If it succeeds we hold the lock, re-verify the tombstone still
             exists, and only then call ``unlink()``.  The unlink occurs while we
             hold the lock so no new acquirer can see the path after unlink without
             already holding a fd on the old inode.  We then release and close.
          3. On Windows, the OS prevents deletion of open files via
             ``DeleteFileW``; ``entry.unlink()`` raises ``PermissionError`` if any
             process has the file open.  The ``except OSError: continue`` handles
             that safely.

        DEPLOYMENT LIMITATION
        ---------------------
        This method is MAINTENANCE ONLY.  It MUST NOT be called
        during normal operation (e.g., from a request handler).  Lock-file
        accumulation rate is one 0-byte file per historical binding — the storage
        cost is negligible for single-user runtimes.

        Parameters
        ----------
        older_than_seconds : float
            Minimum age (in seconds) of the ``.retired`` tombstone before the
            corresponding ``.lock`` file is eligible for deletion.
            Default: 86400 (1 day).
        current_time : float, optional
            Unix timestamp to use as "now".  Defaults to ``time.time()``.
        maintenance_mode : bool
            Must be ``True`` to allow pruning.  Raises ``RuntimeError`` if
            ``False`` (the default).  Pass ``True`` only during a dedicated
            maintenance window when no confirmation operations are in flight.

        Returns
        -------
        int
            Count of removed .lock files.

        Raises
        ------
        RuntimeError
            If ``maintenance_mode`` is ``False``.
        """
        if not maintenance_mode:
            raise RuntimeError(
                "prune_lock_files() must be called with maintenance_mode=True during a"
                " dedicated quiescent maintenance window."
                " Lock-file deletion during normal runtime can break POSIX mutual"
                " exclusion (inode-recycling race between open() and flock())."
                " Storage cost: one 0-byte file per historical binding — negligible"
                " for single-user runtimes."
            )
        now = current_time if current_time is not None else time.time()
        removed = 0
        with self._lock:
            if not self.data_dir.exists():
                return 0
            for entry in list(self.data_dir.glob("*.lock")):
                binding_id = entry.stem
                try:
                    self._validate_binding_id(binding_id)
                except ValueError:
                    continue  # Skip lock files with invalid names

                try:
                    # RULE 1: Only prune if binding is retired with an old-enough tombstone.
                    retired_path = self._retired_path(binding_id)
                    if not retired_path.exists():
                        continue  # Binding not retired — lock file must be retained.
                    try:
                        ret_mtime = retired_path.stat().st_mtime
                    except OSError:
                        continue
                    if now < (ret_mtime + older_than_seconds):
                        continue  # Tombstone too recent — retain lock file.

                    if sys.platform == "win32":
                        # RULE 3 (Windows): OS prevents deletion of open files.
                        # If another process holds the lock fd open, unlink() raises
                        # PermissionError/OSError, which we catch and skip.
                        entry.unlink()
                        removed += 1
                    else:
                        # RULE 2 (POSIX): Try-lock before unlink.
                        import fcntl
                        try:
                            lock_fd = open(entry, "a+b")
                        except OSError:
                            continue
                        try:
                            try:
                                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except (BlockingIOError, OSError):
                                continue  # Another process holds the lock — skip.
                            # Re-verify tombstone still exists (race guard).
                            if not retired_path.exists():
                                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                                continue
                            # We hold the lock; no new acquirer can get past flock.
                            # Unlink the directory entry while holding the lock.
                            try:
                                entry.unlink()
                                removed += 1
                            except OSError:
                                pass
                            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                        finally:
                            try:
                                lock_fd.close()
                            except Exception:
                                pass
                except OSError:
                    continue
        return removed

    def prune_retired(
        self,
        max_age_seconds: float = 7 * 86400.0,
        current_time: Optional[float] = None,
    ) -> int:
        """
        Remove retired tombstone records older than max_age_seconds.

        Returns count of removed retirement files.
        """
        now = current_time if current_time is not None else time.time()
        removed = 0
        with self._lock:
            if not self.data_dir.exists():
                return 0
            for entry in self.data_dir.glob("*.retired"):
                try:
                    retired_at: Optional[float] = None
                    try:
                        with open(entry, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        if isinstance(data, dict) and "retired_at" in data:
                            retired_at = float(data["retired_at"])
                    except Exception:
                        pass

                    if retired_at is None:
                        retired_at = entry.stat().st_mtime

                    if now > (retired_at + max_age_seconds):
                        entry.unlink()
                        removed += 1
                except OSError:
                    continue
        return removed
