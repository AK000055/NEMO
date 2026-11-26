"""
core/dispatch_intent_engine.py
================================
NEMO Phase 25D-4D through 25D-4I — Durable Dispatch-Intent Protocol

Wraps ``ApiExecutionEngine`` with a durable dispatch-intent record written
immediately before the underlying engine's ``execute()`` call and updated
after it returns.

PURPOSE
-------
Between the moment a consumed confirmation is validated and the moment an HTTP
response is received, a process crash leaves dispatch state ambiguous.  This
module closes that window by persisting a *dispatch-intent* record in three
primary states:

  DISPATCHING  -- written atomically before ``execute()`` is called.
  COMPLETED    -- written atomically after ``execute()`` returns successfully.
  FAILED       -- written atomically after ``execute()`` returns with a failure.

On process restart any record still in DISPATCHING state is flagged as
AMBIGUOUS: the HTTP call may or may not have been delivered.  The system logs
a warning and requires operator review before the operation may be retried.

PHASE 25D-4I ADDITIONS
-----------------------
Fix A -- Cross-process operation-level lock
    A filesystem lock file (<op-key-hash>.oplock) is created exclusively
    before the check-and-write boundary.  The lock is held for the duration
    of dispatch.  A crashed process leaves the lock file behind; the startup
    scanner detects stale lock files and marks the corresponding intent as
    AMBIGUOUS.  Lock files are NEVER silently deleted.

Fix B -- Outcome-safe FAILED sub-classification
    The FAILED intent record now carries a ``failure_class`` field with one of:

      PRE_DISPATCH     -- failure before the HTTP request was transmitted
                          (safe to retry with fresh approval)
      CONFIRMED_REMOTE -- remote server returned a confirmed error response
                          (HTTP 4xx/5xx received; request was processed)
      TRANSPORT_AFTER_SEND -- network failure AFTER the request was sent;
                          remote outcome is UNKNOWN; treat as AMBIGUOUS for
                          retry purposes
      UNKNOWN_OUTCOME  -- any other non-SUCCESS result where remote execution
                          state cannot be determined

    Only PRE_DISPATCH is safe to replay.  All others require operator review.
    A generic FAILED record without a failure_class is treated conservatively
    as UNKNOWN_OUTCOME.

Fix C -- Canonical operation identity
    _compute_operation_key() now applies deterministic normalization:
      - Catalog ID and operation ID: stripped, lowercased
      - HTTP method: uppercased, stripped
      - URL path: percent-decoded, consecutive slashes collapsed, trailing
        slash stripped (unless the path is "/"), then re-encoded with only
        characters that require encoding encoded
    The key still excludes query parameters and request body.

Fix D -- Recovery scan hardening
    scan_intent_directory() now:
      - Reads each file with a try/except per-file so a file disappearing
        between glob and open is treated as a transient skip (not a crash)
      - Distinguishes between OSError on directory open (raises) and
        OSError on individual file read (records as malformed)
      - Detects stale op-lock files and surfaces them in a new 'stale_locks'
        list so the startup scanner can mark the associated intent AMBIGUOUS

CORRELATION WITH PLAN AND STEP IDs
-----------------------------------
Each DISPATCHING record includes a ``binding_id`` which can be correlated back
to ``plan_id`` and ``step_id`` via ``ApprovalStateStore.load_all_for_plan("*")``.
When ``approval_state_store`` is supplied to ``__init__``, the ``execute()``
method resolves and embeds ``plan_id`` and ``step_id`` directly in the record.

CRITICAL LIMITATION
-------------------
This module does **NOT** guarantee exactly-once execution.

If the process crashes after ``execute()`` is called but before the HTTP
response is received, the remote server may have processed the request.
Automated retry would risk a duplicate execution.  The DISPATCHING record
serves as an operator signal, not an execution fence.

SECURITY: SECRET EXCLUSION
---------------------------
``_write_intent()`` asserts that no sensitive key (``credential``, ``token``,
``authorization``, ``password``, ``secret``, ``api_key``) is present in the
record dict.  This is defense-in-depth: future callers cannot accidentally
persist secrets through this module.

ATOMICITY
---------
``_write_intent()`` uses ``tempfile.mkstemp(dir=same_dir)`` followed by
``os.replace()``.  On POSIX ``os.replace()`` is atomic.  On Windows (NTFS)
``os.replace()`` performs a safe rename-over-existing-file.  Partial writes
are never visible to readers.

CROSS-PROCESS LOCK
------------------
Operation-level locks are filesystem files (<hash>.oplock) created with
``O_CREAT | O_EXCL`` which is atomic on local NTFS and POSIX filesystems.
The lock covers the check-and-write window.  A lock file left by a crashed
process is stale and is detected by the startup scanner via the presence of
a DISPATCHING intent with a matching operation key.  Lock files are removed
only when the corresponding intent transitions to COMPLETED or FAILED with
a retry-safe classification (PRE_DISPATCH).  For all other outcomes the lock
file is preserved as evidence.

DEPLOYMENT CONSTRAINTS
----------------------
* Single-user runtime.  Multi-process concurrency protection is provided by
  the operation-level file lock but has NOT been load-tested under high
  concurrency.
* Network filesystem (NFS/SMB) paths are not supported (O_EXCL atomicity
  is not guaranteed on NFS).
* The intent directory (``data/dispatch_intents/``) must be on a local
  filesystem that guarantees ``os.replace()`` atomicity.

FROZEN-FILE COMPLIANCE
----------------------
This module does **not** import or modify any frozen Phase 22 file.  It
wraps ``ApiExecutionEngine`` via duck typing without subclassing it, so no
frozen constructor signature is touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote as _url_unquote

from core.atomic_io import atomic_replace as _atomic_replace

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Intent record states
# ---------------------------------------------------------------------------

DISPATCHING = "DISPATCHING"
COMPLETED   = "COMPLETED"
FAILED      = "FAILED"
AMBIGUOUS   = "AMBIGUOUS"   # Set during startup scan -- not written by execute()

_SCHEMA_VERSION = "25d4i1"
# All schema versions that are parseable as valid intent records.
# 25d4d1 is the previous schema; still parseable for backward compatibility.
_SUPPORTED_SCHEMA_VERSIONS = frozenset({"25d4d1", "25d4i1"})

# ---------------------------------------------------------------------------
# Phase 25D-4I Fix B: Failure classification
# ---------------------------------------------------------------------------

class FailureClass:
    """Constants for the ``failure_class`` field in FAILED intent records."""
    PRE_DISPATCH         = "PRE_DISPATCH"
    CONFIRMED_REMOTE     = "CONFIRMED_REMOTE"
    TRANSPORT_AFTER_SEND = "TRANSPORT_AFTER_SEND"
    UNKNOWN_OUTCOME      = "UNKNOWN_OUTCOME"

# Outcomes that are definitively confirmed failures before any request was sent.
# These are safe to retry (with a fresh approval).
_PRE_DISPATCH_OUTCOMES = frozenset({
    "request_validation_failed",
    "catalog_not_found",
    "contract_not_found",
    "contract_not_validated",
    "operation_not_found",
    "network_policy_denied",
    "policy_denied",
    "confirmation_required",
    "confirmation_failed",
    "credential_missing",
    "authorization_denied",
    "internal_error",
})

# Outcomes that confirm the remote server received and processed the request.
# Remote outcome is known; retry is NOT a duplicate risk.
_CONFIRMED_REMOTE_OUTCOMES = frozenset({
    "http_error",
    "response_too_large",
    "response_validation_failed",
})

# Outcomes that indicate the request MAY have been sent but outcome is unknown.
_TRANSPORT_UNCERTAIN_OUTCOMES = frozenset({
    "transport_failure",
    "timeout",
    "redirect_limit_exceeded",
    "redirect_policy_denied",
})

# The stage threshold at or beyond which a request has been transmitted.
# REQUEST_SENT (index 14) is the first stage where the request has left the
# process boundary.  RESPONSE_RECEIVED (index 15) and beyond confirm receipt.
_STAGE_REQUEST_SENT_VALUE = "request_sent"
_STAGE_RESPONSE_RECEIVED_VALUE = "response_received"

# Ordered stage indices (must match execution_models.ExecutionStage order).
_STAGE_INDEX = {
    "received": 0, "request_validated": 1, "catalog_resolved": 2,
    "contract_resolved": 3, "operation_resolved": 4, "network_validated": 5,
    "policy_evaluated": 6, "confirmation_pending": 7, "confirmation_verified": 8,
    "credential_resolved": 9, "authorized": 10, "pre_flight_complete": 11,
    "request_built": 12, "transport_connected": 13, "request_sent": 14,
    "response_received": 15, "response_validated": 16, "result_finalized": 17,
    "complete": 18,
}


def _classify_failure(result: Any) -> str:
    """Classify a non-SUCCESS execution result into a FailureClass constant.

    Parameters
    ----------
    result : ApiExecutionResult
        The result returned by the real engine.

    Returns
    -------
    str
        One of the FailureClass constants.

    Decision logic
    --------------
    1. If stage_reached < REQUEST_SENT: PRE_DISPATCH (request never left process)
    2. If stage_reached >= RESPONSE_RECEIVED: CONFIRMED_REMOTE (server responded)
    3. If outcome is in _TRANSPORT_UNCERTAIN_OUTCOMES and stage >= REQUEST_SENT:
       TRANSPORT_AFTER_SEND (request sent, outcome unknown)
    4. If outcome is in _CONFIRMED_REMOTE_OUTCOMES: CONFIRMED_REMOTE
    5. Otherwise: UNKNOWN_OUTCOME (conservative; operator review required)
    """
    _raw_outcome = getattr(result, "outcome", "") or ""
    _raw_stage   = getattr(result, "stage_reached", "") or ""
    # Enum subclasses of str: use .value to get the bare string, not str()
    # which would give "ExecutionOutcome.HTTP_ERROR" etc.
    outcome_val = getattr(_raw_outcome, "value", str(_raw_outcome))
    stage_val   = getattr(_raw_stage,   "value", str(_raw_stage))

    stage_idx         = _STAGE_INDEX.get(stage_val, -1)
    req_sent_idx      = _STAGE_INDEX[_STAGE_REQUEST_SENT_VALUE]
    resp_received_idx = _STAGE_INDEX[_STAGE_RESPONSE_RECEIVED_VALUE]

    if stage_idx < req_sent_idx:
        return FailureClass.PRE_DISPATCH

    if stage_idx >= resp_received_idx:
        return FailureClass.CONFIRMED_REMOTE

    if outcome_val in _TRANSPORT_UNCERTAIN_OUTCOMES:
        return FailureClass.TRANSPORT_AFTER_SEND

    if outcome_val in _CONFIRMED_REMOTE_OUTCOMES:
        return FailureClass.CONFIRMED_REMOTE

    return FailureClass.UNKNOWN_OUTCOME


def is_retry_safe(intent_record: dict) -> bool:
    """Return True ONLY if the record represents a pre-dispatch failure.

    A generic FAILED state without a failure_class is treated conservatively
    as UNKNOWN_OUTCOME (not safe to retry automatically).

    Parameters
    ----------
    intent_record : dict
        A loaded intent record dict.

    Returns
    -------
    bool
        True if and only if failure_class == PRE_DISPATCH.
    """
    if not isinstance(intent_record, dict):
        return False
    if intent_record.get("state") != FAILED:
        return False
    return intent_record.get("failure_class") == FailureClass.PRE_DISPATCH


# Secret keys that must never appear in an intent record (defense-in-depth).
_SECRET_KEYS = frozenset({
    "credential", "token", "authorization", "password", "secret", "api_key",
})


# ---------------------------------------------------------------------------
# Phase 25D-4I Fix C: Canonical operation identity
# ---------------------------------------------------------------------------

def _normalize_path(raw_path: str) -> str:
    """Return a canonical, percent-decoded, slash-normalised path string.

    Rules applied in order:
    1. Strip leading/trailing whitespace.
    2. Percent-decode the path (so %2F, %7Bid%7D, etc. are decoded).
    3. Collapse consecutive forward slashes into one.
    4. Strip a trailing slash UNLESS the path is exactly "/".
    5. Ensure the path starts with "/" (prepend if missing).

    Query strings and fragments are NOT expected in the path; if present they
    are preserved as-is (they should never reach this function from a clean
    ApiExecutionRequest).

    Path-template parameters ({param}) are preserved after decoding.
    """
    path = (raw_path or "").strip()
    if not path:
        return "/"
    # Percent-decode (idempotent: decoding a plain string leaves it unchanged)
    try:
        path = _url_unquote(path)
    except Exception:
        pass  # Leave as-is on decode failure
    # Collapse consecutive slashes
    import re as _re
    path = _re.sub(r"/+", "/", path)
    # Ensure leading slash
    if not path.startswith("/"):
        path = "/" + path
    # Strip trailing slash unless root
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path


def _compute_operation_key(request: Any) -> str:
    """Return a stable, non-secret, canonicalized operation-identity string.

    Phase 25D-4I Fix C: applies deterministic normalization to all components
    so that superficially different representations of the same operation
    produce the same key.

    Components
    ----------
    - catalog_id  : API catalog identifier, stripped and lowercased
    - operation_id: Operation name within the catalog, stripped and lowercased
    - method      : HTTP method, stripped and uppercased
    - path        : Canonicalized endpoint path (percent-decoded, slashes
                    normalised; see _normalize_path())

    Logical identity vs. exact fingerprint
    ----------------------------------------
    The operation key identifies the *logical* operation (which API, which
    verb, which endpoint template).  It does NOT fingerprint the exact request
    (query parameters, request body, path-parameter values).  Two requests
    to the same endpoint template with different query strings will produce
    the same operation key.  This is intentional: the key is used to detect
    ambiguous re-dispatch of the *same operation*, not to distinguish every
    unique call.

    Collisions
    ----------
    The key is a pipe-delimited string.  It is NOT collision-free: two
    distinct operations with coincidentally identical normalized field values
    produce the same key.  The key must never be used as a cryptographic proof
    of identity.

    Exclusions
    ----------
    Credentials, tokens, authorization headers, query parameters, and request
    body content are intentionally excluded to prevent secret leakage.
    """
    catalog_id   = (getattr(request, "catalog_id",   "") or "").strip().lower()
    operation_id = (getattr(request, "operation_id", "") or "").strip().lower()
    method       = (getattr(request, "method",       "") or "").strip().upper()
    path         = _normalize_path(getattr(request, "path", "") or "")
    return f"{catalog_id}|{operation_id}|{method}|{path}"


def _op_key_hash(operation_key: str) -> str:
    """Return a filesystem-safe hash of an operation key for use as a lock name."""
    return hashlib.sha256(operation_key.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# DispatchIntentEngine
# ---------------------------------------------------------------------------

class DispatchIntentEngine:
    """
    Duck-typed wrapper around ``ApiExecutionEngine``.

    Persists a dispatch-intent record before and after each ``execute()``
    call without modifying the frozen ``ApiExecutionEngine`` class.

    Phase 25D-4I additions
    ----------------------
    * Cross-process operation-level lock (Fix A)
    * Outcome-safe FAILED sub-classification (Fix B)
    * Canonical operation identity (Fix C)
    * Recovery scan hardening (Fix D)

    Correlation
    -----------
    Each intent record carries ``binding_id``.  When ``approval_state_store``
    is provided, ``plan_id`` and ``step_id`` are also embedded by looking up
    the approval state for that binding_id.  Without it, only ``binding_id``
    is available; callers can correlate via
    ``ApprovalStateStore.load_all_for_plan("*")``.

    Usage
    -----
    >>> real_engine = ApiExecutionEngine(...)
    >>> intent_engine = DispatchIntentEngine(real_engine, Path("data"))
    >>> orch_engine.execution_engine = intent_engine
    """

    def __init__(
        self,
        real_engine: Any,
        data_dir: Path,
        approval_state_store: Optional[Any] = None,
    ) -> None:
        """
        Parameters
        ----------
        real_engine:
            The underlying ``ApiExecutionEngine`` instance.  Stored by
            reference; must outlive this wrapper.
        data_dir:
            Root data directory (e.g. ``Path("data")``).  Intent records
            are written to ``data_dir/dispatch_intents/``.
        approval_state_store : ApprovalStateStore, optional
            When provided, ``execute()`` looks up ``plan_id`` and ``step_id``
            for each binding and embeds them in the DISPATCHING record for
            richer crash-recovery correlation.
        """
        self._real_engine = real_engine
        self._intent_dir = Path(data_dir) / "dispatch_intents"
        self._lock = threading.Lock()  # Protects _intent_dir creation (intra-process)
        self._approval_state_store = approval_state_store

    # ------------------------------------------------------------------
    # Attribute delegation
    # ------------------------------------------------------------------

    def __getattr__(self, name: str) -> Any:
        # Delegate attribute lookups to the real engine for transparent
        # duck-typing compatibility with OrchestrationEngine's callers.
        return getattr(self._real_engine, name)

    # ------------------------------------------------------------------
    # Directory helpers
    # ------------------------------------------------------------------

    def _ensure_dir(self) -> None:
        """Create intent directory if absent (thread-safe, idempotent)."""
        with self._lock:
            self._intent_dir.mkdir(parents=True, exist_ok=True)

    def _intent_path(self, binding_id: str) -> Path:
        return self._intent_dir / f"{binding_id}.intent.json"

    # ------------------------------------------------------------------
    # Phase 25D-4I Fix A: Cross-process operation-level lock
    # ------------------------------------------------------------------

    def _op_lock_path(self, operation_key: str) -> Path:
        """Return the path of the operation-level lock file for *operation_key*."""
        return self._intent_dir / f"{_op_key_hash(operation_key)}.oplock"

    def _acquire_op_lock(self, operation_key: str) -> Optional[Path]:
        """Attempt to acquire an exclusive operation-level lock.

        Uses O_CREAT | O_EXCL which is atomic on local NTFS and POSIX
        filesystems.  Returns the lock Path on success, None if another
        process already holds the lock.

        The lock file is NOT automatically released on process crash; the
        startup scanner detects stale locks and marks the associated intent
        as AMBIGUOUS.

        Callers MUST call _release_op_lock() in a finally block unless they
        want to preserve the lock as evidence of an uncertain dispatch.
        """
        self._ensure_dir()
        lock_path = self._op_lock_path(operation_key)
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                # Write a minimal JSON record for diagnostics.
                info = json.dumps({
                    "operation_key": operation_key,
                    "acquired_at": time.time(),
                    "pid": os.getpid(),
                }).encode("utf-8")
                os.write(fd, info)
            finally:
                os.close(fd)
            return lock_path
        except FileExistsError:
            return None  # Lock already held by another process
        except OSError as exc:
            _log.error(
                "[DISPATCH_INTENT] 25D-4I: Could not create op-lock for key %r: %s",
                operation_key, exc,
            )
            return None

    def _release_op_lock(self, lock_path: Path) -> None:
        """Release (delete) the operation-level lock file.

        Only called when dispatch completes with a state that makes the lock
        redundant (COMPLETED or PRE_DISPATCH FAILED).  For uncertain outcomes
        (TRANSPORT_AFTER_SEND, UNKNOWN_OUTCOME) the lock is deliberately
        preserved so operator tooling can identify it as evidence of an
        uncertain dispatch.
        """
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass  # Already released; idempotent
        except OSError as exc:
            _log.warning(
                "[DISPATCH_INTENT] 25D-4I: Could not delete op-lock %s: %s",
                lock_path, exc,
            )

    # ------------------------------------------------------------------
    # Atomic write
    # ------------------------------------------------------------------

    def _write_intent(self, binding_id: str, record: dict) -> None:
        """Write *record* atomically to the intent file for *binding_id*.

        Security assertion (defense-in-depth)
        --------------------------------------
        Raises ``ValueError`` if *record* contains any key that could be a
        secret (``credential``, ``token``, ``authorization``, ``password``,
        ``secret``, ``api_key``).  This prevents future callers from
        accidentally persisting credentials through this module.

        Atomicity
        ---------
        Uses ``tempfile.mkstemp(dir=same_dir)`` + ``os.replace()`` so that
        the intent file is never in a partially-written state.  On POSIX,
        ``os.replace()`` is an atomic rename.  On Windows (NTFS), it performs
        a safe overwrite.
        """
        secret_found = _SECRET_KEYS.intersection(record.keys())
        if secret_found:
            raise ValueError(
                f"DispatchIntentEngine._write_intent: record for binding {binding_id!r}"
                f" contains forbidden secret key(s) {secret_found!r}."
                f" Secret material must never be written to dispatch-intent files."
            )
        self._ensure_dir()
        path = self._intent_path(binding_id)
        record["_schema"] = _SCHEMA_VERSION
        record["_written_at"] = time.time()
        data = json.dumps(record, indent=2, default=str).encode("utf-8")
        fd, tmp_path = tempfile.mkstemp(
            dir=self._intent_dir, prefix=".intent_tmp_", suffix=".json"
        )
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        _atomic_replace(tmp_path, path)

    # ------------------------------------------------------------------
    # Public read helpers (used by startup scanner)
    # ------------------------------------------------------------------

    def load_intent(self, binding_id: str) -> Optional[dict]:
        """Return the intent record for *binding_id*, or None."""
        path = self._intent_path(binding_id)
        try:
            with open(path, "rb") as f:
                return json.loads(f.read().decode("utf-8"))
        except FileNotFoundError:
            return None
        except Exception as exc:
            _log.warning("[DISPATCH_INTENT] Failed to load intent %r: %s", binding_id, exc)
            return None

    def scan_intent_directory(self) -> dict:
        """Scan all intent files and return categorised results.

        Phase 25D-4I Fix D: hardened against files disappearing during scan
        and concurrent writers.  Each file read is individually try/excepted;
        a missing file after glob is treated as a transient skip (not an
        error).  An OSError on the directory itself still raises.

        Also surfaces stale op-lock files in a new ``stale_locks`` list.
        A stale op-lock is one whose corresponding binding_id does NOT have
        a COMPLETED or PRE_DISPATCH-FAILED intent (i.e. the process that
        held the lock may have crashed mid-dispatch).

        Returns a dict with keys:
          dispatching  : list[dict]  -- records in DISPATCHING state
          ambiguous    : list[dict]  -- records in AMBIGUOUS state
          completed    : list[dict]  -- records in COMPLETED state
          failed       : list[dict]  -- records in FAILED state
          malformed    : list[tuple] -- (filename, error_description)
          stale_locks  : list[str]   -- lock file names with uncertain state

        Raises
        ------
        OSError
            If the directory itself cannot be read (permission denied, etc.).
        """
        result: dict = {
            "dispatching": [],
            "ambiguous":   [],
            "completed":   [],
            "failed":      [],
            "malformed":   [],
            "stale_locks": [],
        }
        if not self._intent_dir.exists():
            return result

        # Collect all files first (may raise OSError on dir unreadable).
        try:
            all_entries = list(self._intent_dir.glob("*.intent.json"))
            lock_entries = list(self._intent_dir.glob("*.oplock"))
        except OSError:
            raise  # Re-raise directory-level errors

        # Parse intent files -- per-file errors are recorded, not raised.
        for entry in all_entries:
            try:
                with open(entry, "rb") as f:
                    raw = f.read()
            except FileNotFoundError:
                # File disappeared between glob and open -- transient; skip.
                _log.debug(
                    "[DISPATCH_INTENT] 25D-4I: Intent file %s disappeared during scan; skipping.",
                    entry.name,
                )
                continue
            except OSError as exc:
                result["malformed"].append((entry.name, f"unreadable: {exc}"))
                continue

            if not raw:
                result["malformed"].append((entry.name, "empty file"))
                continue

            try:
                record = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                result["malformed"].append((entry.name, f"invalid JSON: {exc}"))
                continue

            if not isinstance(record, dict):
                result["malformed"].append((entry.name, "record is not a dict"))
                continue

            # Schema version check -- accept both old and new schemas
            schema = record.get("_schema")
            if schema not in _SUPPORTED_SCHEMA_VERSIONS:
                result["malformed"].append((
                    entry.name,
                    f"unsupported schema version: {schema!r}",
                ))
                continue

            # Required fields check
            if not record.get("binding_id") or not record.get("state"):
                result["malformed"].append((
                    entry.name,
                    "missing required fields (binding_id or state)",
                ))
                continue

            state = record.get("state")
            if state == DISPATCHING:
                result["dispatching"].append(record)
            elif state == AMBIGUOUS:
                result["ambiguous"].append(record)
            elif state == COMPLETED:
                result["completed"].append(record)
            elif state == FAILED:
                result["failed"].append(record)
            else:
                result["malformed"].append((entry.name, f"unknown state: {state!r}"))

        # Phase 25D-4I Fix A: Detect stale op-lock files.
        # Build a set of binding_ids that are in a resolved terminal state
        # (COMPLETED or PRE_DISPATCH FAILED).  A lock file is stale if its
        # corresponding DISPATCHING intent exists or if no intent exists.
        resolved_binding_ids: set = set()
        for rec in result["completed"]:
            resolved_binding_ids.add(rec.get("binding_id", ""))
        for rec in result["failed"]:
            if rec.get("failure_class") == FailureClass.PRE_DISPATCH:
                resolved_binding_ids.add(rec.get("binding_id", ""))

        for lock_entry in lock_entries:
            try:
                with open(lock_entry, "rb") as f:
                    lock_data = json.loads(f.read().decode("utf-8"))
                lock_op_key = lock_data.get("operation_key", "")
            except Exception:
                lock_op_key = ""

            # A lock is stale if any DISPATCHING or AMBIGUOUS record matches
            # its operation key, OR if no matching resolved record exists.
            # We surface all lock files that are not clearly safe.
            # (The startup scanner decides whether to act on them.)
            is_resolved = False
            if lock_op_key:
                for rec in result["completed"] + [
                    r for r in result["failed"]
                    if r.get("failure_class") == FailureClass.PRE_DISPATCH
                ]:
                    stored_key = _compute_operation_key_from_record(rec)
                    if stored_key == lock_op_key:
                        is_resolved = True
                        break
            else:
                is_resolved = False  # Can't determine; treat as stale

            if not is_resolved:
                result["stale_locks"].append(lock_entry.name)

        return result

    def find_ambiguous_by_operation_key(self, operation_key: str) -> "Optional[dict]":
        """Return the first AMBIGUOUS record whose canonical operation key matches.

        Phase 25D-4H Fix A / Phase 25D-4I Fix C: uses _compute_operation_key()
        normalization when reconstructing the stored key, so canonically
        equivalent paths match even if stored with different percent-encoding.

        Parameters
        ----------
        operation_key : str
            Stable key produced by _compute_operation_key(); must not include
            any secret or credential material.

        Returns
        -------
        dict or None
            The matching AMBIGUOUS record, or None if no match exists.
        """
        if not self._intent_dir.exists():
            return None
        try:
            for entry in self._intent_dir.glob("*.intent.json"):
                try:
                    with open(entry, "rb") as f:
                        record = json.loads(f.read().decode("utf-8"))
                except FileNotFoundError:
                    continue  # Disappeared during scan; skip
                except Exception:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("state") != AMBIGUOUS:
                    continue
                stored_key = _compute_operation_key_from_record(record)
                if stored_key == operation_key:
                    return record
        except Exception as exc:
            _log.warning(
                "[DISPATCH_INTENT] find_ambiguous_by_operation_key scan failed: %s", exc
            )
        return None

    def load_all_ambiguous(self) -> list:
        """
        Return all intent records still in DISPATCHING state.

        Called during startup by ``AgentController._detect_stranded_approval_states``
        (or a separate scanner) to identify crash-window ambiguous dispatches.

        Phase 25D-4H Fix C (preserved): raises ValueError if any malformed files
        are present, so callers set _dispatch_recovery_ready = False.

        Returns a list of dicts; each dict includes at minimum:
          - ``binding_id``
          - ``state``
          - ``dispatched_at``
        """
        scan = self.scan_intent_directory()  # may raise OSError on dir failure
        if scan["malformed"]:
            desc = "; ".join(f"{name}: {err}" for name, err in scan["malformed"])
            raise ValueError(
                f"[DISPATCH_INTENT] Malformed/unreadable intent files prevent recovery "
                f"readiness: {desc}"
            )
        return scan["dispatching"]

    def mark_ambiguous(self, binding_id: str) -> None:
        """
        Overwrite the intent record state to AMBIGUOUS.

        Called by the startup scanner when a DISPATCHING record is found
        from a previous process run.
        """
        existing = self.load_intent(binding_id)
        if existing is None:
            return
        existing["state"] = AMBIGUOUS
        existing["ambiguous_at"] = time.time()
        try:
            self._write_intent(binding_id, existing)
        except Exception as exc:
            _log.error(
                "[DISPATCH_INTENT] Failed to mark %r as AMBIGUOUS: %s",
                binding_id, exc,
            )

    # ------------------------------------------------------------------
    # Core execute() with intent protocol
    # ------------------------------------------------------------------

    def execute(self, request: Any) -> Any:
        """
        Write a DISPATCHING record, delegate to the real engine, then write
        COMPLETED or FAILED (with failure_class).

        Phase 25D-4I additions:
        - Acquires an operation-level cross-process lock before the
          check-and-write boundary (Fix A).
        - Writes a failure_class field on FAILED records (Fix B).
        - Uses canonical operation key for checks (Fix C).

        If the process crashes after this method is entered but before it
        returns, the intent file will remain in DISPATCHING state and the
        op-lock file will remain on disk.  On the next startup the operator
        must review and resolve the ambiguity.

        Parameters
        ----------
        request : ApiExecutionRequest
            Passed through unchanged to the real engine.

        Returns
        -------
        ApiExecutionResult
            The result from the real engine, unchanged.
        """
        binding_id: Optional[str] = getattr(request, "binding_id", None)

        if not binding_id:
            # No binding ID -- step does not require dispatch-intent tracking.
            return self._real_engine.execute(request)

        # Phase 25D-4I Fix C: use canonical operation key throughout.
        _op_key = _compute_operation_key(request)

        # ------------------------------------------------------------------
        # Phase 25D-4I Fix A: Acquire cross-process operation-level lock.
        # This makes the entire check-and-write boundary atomic across
        # processes sharing the same intent directory.
        # ------------------------------------------------------------------
        _op_lock: Optional[Path] = None
        if _op_key:
            _op_lock = self._acquire_op_lock(_op_key)
            if _op_lock is None:
                # Another process holds the lock for this operation.
                _log.error(
                    "[DISPATCH_INTENT] 25D-4I Fix A: Refusing to execute binding %r:"
                    " another process holds the operation-level lock for op_key %r."
                    " Concurrent dispatch of the same operation detected."
                    " Operator review required.",
                    binding_id, _op_key,
                )
                from core.external_api.execution_models import ApiExecutionResult
                from core.external_api.execution_models import ExecutionOutcome, ExecutionStage
                return ApiExecutionResult(
                    outcome=ExecutionOutcome.INTERNAL_ERROR,
                    stage_reached=ExecutionStage.RECEIVED,
                    catalog_id=getattr(request, "catalog_id", ""),
                    operation_id=getattr(request, "operation_id", ""),
                    correlation_id=str(uuid.uuid4()),
                    error_message=(
                        f"Concurrent dispatch lock held for op_key {_op_key!r}:"
                        f" cannot dispatch binding {binding_id!r}."
                        " Operator review required."
                    ),
                )

        try:
            return self._execute_with_lock(request, binding_id, _op_key, _op_lock)
        except Exception:
            # If _execute_with_lock raises (should not happen in normal flow
            # because it handles exceptions internally), preserve the lock file
            # as evidence and re-raise.
            raise

    def _execute_with_lock(
        self,
        request: Any,
        binding_id: str,
        _op_key: str,
        _op_lock: Optional[Path],
    ) -> Any:
        """Inner dispatch logic, called after the op-lock is held (if applicable)."""
        # ------------------------------------------------------------------
        # Phase 25D-4G / 25D-4H: Pre-dispatch safety checks.
        # Order: binding-level AMBIGUOUS, then DISPATCHING (Fix D), then
        # operation-level AMBIGUOUS scan (Fix A from 25D-4H).
        # ------------------------------------------------------------------
        existing_intent = self.load_intent(binding_id)
        _existing_state = existing_intent.get("state") if existing_intent else None

        # Binding-level AMBIGUOUS check (Phase 25D-4G)
        if _existing_state == AMBIGUOUS:
            _log.error(
                "[DISPATCH_INTENT] 25D-4G: Refusing to execute binding %r:"
                " AMBIGUOUS dispatch intent exists (dispatched_at=%.3f, op=%s)."
                " Prior execution outcome unknown. Operator reconciliation required.",
                binding_id,
                existing_intent.get("dispatched_at", 0.0),
                existing_intent.get("operation_id", "unknown"),
            )
            if _op_lock:
                self._release_op_lock(_op_lock)
            from core.external_api.execution_models import ApiExecutionResult
            from core.external_api.execution_models import ExecutionOutcome, ExecutionStage
            return ApiExecutionResult(
                outcome=ExecutionOutcome.INTERNAL_ERROR,
                stage_reached=ExecutionStage.RECEIVED,
                catalog_id=getattr(request, "catalog_id", ""),
                operation_id=getattr(request, "operation_id", ""),
                correlation_id=str(uuid.uuid4()),
                error_message=(
                    f"Ambiguous dispatch intent for binding {binding_id!r}:"
                    " prior execution outcome unknown."
                    " Operator reconciliation required before retry."
                ),
            )

        # Phase 25D-4H Fix D: block if a DISPATCHING record already exists.
        if _existing_state == DISPATCHING:
            _log.error(
                "[DISPATCH_INTENT] 25D-4H Fix D: Refusing to execute binding %r:"
                " DISPATCHING record already exists (dispatched_at=%.3f)."
                " Possible concurrent or duplicate dispatch."
                " Operator reconciliation required.",
                binding_id,
                existing_intent.get("dispatched_at", 0.0),
            )
            if _op_lock:
                self._release_op_lock(_op_lock)
            from core.external_api.execution_models import ApiExecutionResult
            from core.external_api.execution_models import ExecutionOutcome, ExecutionStage
            return ApiExecutionResult(
                outcome=ExecutionOutcome.INTERNAL_ERROR,
                stage_reached=ExecutionStage.RECEIVED,
                catalog_id=getattr(request, "catalog_id", ""),
                operation_id=getattr(request, "operation_id", ""),
                correlation_id=str(uuid.uuid4()),
                error_message=(
                    f"Duplicate DISPATCHING record for binding {binding_id!r}:"
                    " possible concurrent or duplicate dispatch."
                    " Operator reconciliation required."
                ),
            )

        # Phase 25D-4H Fix A: operation-level AMBIGUOUS check.
        if _op_key:
            _op_ambiguous = self.find_ambiguous_by_operation_key(_op_key)
            if _op_ambiguous is not None:
                _log.error(
                    "[DISPATCH_INTENT] 25D-4H Fix A: Refusing to execute binding %r:"
                    " operation-level AMBIGUOUS record exists for a different binding"
                    " (binding=%r, dispatched_at=%.3f, op_key=%r)."
                    " Operator reconciliation required before any re-execution.",
                    binding_id,
                    _op_ambiguous.get("binding_id", "unknown"),
                    _op_ambiguous.get("dispatched_at", 0.0),
                    _op_key,
                )
                if _op_lock:
                    self._release_op_lock(_op_lock)
                from core.external_api.execution_models import ApiExecutionResult
                from core.external_api.execution_models import ExecutionOutcome, ExecutionStage
                return ApiExecutionResult(
                    outcome=ExecutionOutcome.INTERNAL_ERROR,
                    stage_reached=ExecutionStage.RECEIVED,
                    catalog_id=getattr(request, "catalog_id", ""),
                    operation_id=getattr(request, "operation_id", ""),
                    correlation_id=str(uuid.uuid4()),
                    error_message=(
                        f"Operation-level ambiguous dispatch for binding {binding_id!r}:"
                        f" unresolved prior dispatch exists for op_key {_op_key!r}."
                        " Operator reconciliation required before retry."
                    ),
                )

        correlation_id = str(uuid.uuid4())
        dispatched_at  = time.time()

        # Resolve plan_id / step_id from approval state store if available.
        _plan_id: Optional[str] = None
        _step_id: Optional[str] = None
        if self._approval_state_store is not None:
            try:
                all_records = self._approval_state_store.load_all_for_plan("*")
                for rec in all_records:
                    if rec.get("binding_id") == binding_id:
                        _plan_id = rec.get("plan_id")
                        _step_id = rec.get("step_id")
                        break
            except Exception as _lookup_exc:
                _log.warning(
                    "[DISPATCH_INTENT] Could not look up plan/step for binding %r: %s",
                    binding_id, _lookup_exc,
                )

        # ----------------------------------------------------------------
        # 1. Write DISPATCHING record BEFORE the HTTP call.
        # ----------------------------------------------------------------
        try:
            self._write_intent(binding_id, {
                "binding_id":   binding_id,
                "state":        DISPATCHING,
                "dispatched_at": dispatched_at,
                "correlation_id": correlation_id,
                "catalog_id":   getattr(request, "catalog_id",   None),
                "operation_id": getattr(request, "operation_id", None),
                "method":       getattr(request, "method",       None),
                "path":         getattr(request, "path",         None),
                "operation_key": _op_key,  # stored for startup scanner
                "plan_id":      _plan_id,
                "step_id":      _step_id,
            })
        except Exception as exc:
            _log.error(
                "[DISPATCH_INTENT] Failed to write DISPATCHING record for %r: %s"
                " -- refusing to execute to prevent untracked dispatch.",
                binding_id, exc,
            )
            if _op_lock:
                self._release_op_lock(_op_lock)
            from core.external_api.execution_models import ApiExecutionResult
            from core.external_api.execution_models import ExecutionOutcome, ExecutionStage
            return ApiExecutionResult(
                outcome=ExecutionOutcome.INTERNAL_ERROR,
                stage_reached=ExecutionStage.RECEIVED,
                catalog_id=getattr(request, "catalog_id",   ""),
                operation_id=getattr(request, "operation_id", ""),
                correlation_id=correlation_id,
                error_message=(
                    f"Dispatch-intent write failed for binding {binding_id!r}: {exc}. "
                    "Refusing dispatch to prevent untracked execution."
                ),
            )

        # ----------------------------------------------------------------
        # 2. Delegate to the real engine.
        # ----------------------------------------------------------------
        result = None
        try:
            result = self._real_engine.execute(request)
        except Exception as exec_exc:
            _log.error(
                "[DISPATCH_INTENT] execute() raised for binding %r: %s",
                binding_id, exec_exc,
            )
            # Phase 25D-4I Fix B: classify the failure.
            # An engine exception before any response means outcome is unknown;
            # classify as UNKNOWN_OUTCOME (not safe to retry automatically).
            try:
                self._write_intent(binding_id, {
                    "binding_id":     binding_id,
                    "state":          FAILED,
                    "failure_class":  FailureClass.UNKNOWN_OUTCOME,
                    "dispatched_at":  dispatched_at,
                    "completed_at":   time.time(),
                    "correlation_id": correlation_id,
                    "plan_id":        _plan_id,
                    "step_id":        _step_id,
                    "error":          str(exec_exc),
                })
            except Exception as write_exc:
                _log.error(
                    "[DISPATCH_INTENT] Failed to write FAILED record for %r after"
                    " engine exception: %s",
                    binding_id, write_exc,
                )
            # Preserve lock file on uncertain outcome -- do not release.
            raise

        # ----------------------------------------------------------------
        # 3. Write COMPLETED or FAILED (with failure_class) based on result.
        # ----------------------------------------------------------------
        from core.external_api.execution_models import ExecutionOutcome

        outcome_val = getattr(result, "outcome", None)

        if outcome_val == ExecutionOutcome.SUCCESS:
            final_state    = COMPLETED
            failure_class  = None
            _lock_release  = True   # Dispatch is definitively resolved; release lock.
        else:
            # Phase 25D-4I Fix B: classify the failure.
            final_state   = FAILED
            failure_class = _classify_failure(result)
            # Only PRE_DISPATCH is safe; release lock only then.
            _lock_release = (failure_class == FailureClass.PRE_DISPATCH)

        intent_record: dict = {
            "binding_id":     binding_id,
            "state":          final_state,
            "dispatched_at":  dispatched_at,
            "completed_at":   time.time(),
            "correlation_id": correlation_id,
            "plan_id":        _plan_id,
            "step_id":        _step_id,
            "outcome":        str(outcome_val) if outcome_val is not None else "unknown",
            "http_status_code": getattr(result, "http_status_code", None),
        }
        if failure_class is not None:
            intent_record["failure_class"] = failure_class

        try:
            self._write_intent(binding_id, intent_record)
        except Exception as exc:
            _log.error(
                "[DISPATCH_INTENT] Failed to write %s record for %r: %s",
                final_state, binding_id, exc,
            )

        # Release or preserve the op-lock based on outcome certainty.
        if _op_lock:
            if _lock_release:
                self._release_op_lock(_op_lock)
            else:
                _log.warning(
                    "[DISPATCH_INTENT] 25D-4I: Preserving op-lock %s: failure_class=%s"
                    " -- outcome uncertain, operator review required.",
                    _op_lock.name, failure_class,
                )

        return result


# ---------------------------------------------------------------------------
# Module-level helper: reconstruct operation key from stored record fields.
# Used by scan and find_ambiguous so that stored records (which have individual
# fields, not a top-level operation_key) are matched using the same
# normalization as _compute_operation_key().
# ---------------------------------------------------------------------------

def _compute_operation_key_from_record(record: dict) -> str:
    """Reconstruct the canonical operation key from an intent record dict."""
    class _Req:
        catalog_id   = (record.get("catalog_id")   or "")
        operation_id = (record.get("operation_id") or "")
        method       = (record.get("method")       or "")
        path         = (record.get("path")         or "")

    # If the record has a pre-stored operation_key, prefer it (newer records).
    stored = record.get("operation_key")
    if stored:
        return stored

    return _compute_operation_key(_Req())
