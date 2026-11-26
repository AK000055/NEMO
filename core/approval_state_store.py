"""
core/approval_state_store.py
============================
NEMO Phase 25D-4A — Approval State Store

Provides durable approval-intent records for the Stage 7.7a resume path so
that crash-safety analysis can determine which part of the consume→persist
protocol was interrupted.

CRASH-SAFETY MODEL
------------------
The Stage 7.7a resume protocol executes these critical steps in sequence:

  1. Validate binding (replay check, fingerprint check, plan/step check)
  2. [CRASH WINDOW A] — binding validated but consume() not yet called
  3. consume() → DurableConfirmationStore marks binding consumed on disk
  4. [CRASH WINDOW B] — binding consumed but plan_store.update() not yet done
  5. plan_store.update() → plan persisted with new authorised state
  6. [CRASH WINDOW C] — plan updated but OrchestrationEngine.execute_plan() not yet called
  7. execute_plan() → dispatch occurs

An ``ApprovalStateRecord`` is written at Step 2 (PENDING_CONSUME) and
advanced through CONSUMED (after Step 3) and PLAN_UPDATED (after Step 5).

On restart, a recovery scanner reads these records:

- ``PENDING_CONSUME``: The crash occurred in Window A.  The binding *may or
  may not* have been consumed (it could not have been — crash was before consume).
  If the binding record still exists and is un-consumed, the approval state is an
  orphan and can safely be deleted.  If the binding is ALREADY_CONSUMED the plan
  is stranded and manual recovery is required.

- ``CONSUMED``: The crash occurred in Window B.  The binding was definitely
  consumed, so it cannot be re-consumed on the next resume attempt.  The plan
  cannot be resumed automatically.  Manual recovery is required.

- ``PLAN_UPDATED``: The crash occurred in Window C.  Both consume and plan
  persist completed.  Whether dispatch happened is unknown (Phase 25D-4B concern).
  The plan can potentially be re-dispatched — Phase 25D-4B handles this.

FILE LAYOUT
-----------
  data/approval_states/{plan_id}_{binding_id}.json

  Keyed on (plan_id, binding_id) rather than (plan_id, step_id) because
  step_id is not guaranteed to be unique across plan resumptions.

SCHEMA VERSION
--------------
  "25d4a1"

ATOMICITY
---------
All writes use tempfile.mkstemp(dir=same_directory, suffix=".tmp") followed by
os.replace(), which is atomic on POSIX and safe-overwrite on Windows (NTFS).

THREAD SAFETY
-------------
A single threading.Lock serialises all operations within one store instance.
Cross-process safety is NOT provided by this module (unlike
DurableConfirmationStore).  Approval state records are written by exactly one
controller instance per plan, so cross-process locking is not required.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.atomic_io import atomic_replace as _atomic_replace

_log = logging.getLogger("orbit.approval_state_store")

SCHEMA_VERSION: str = "25d4a1"
_DIR_NAME: str = "approval_states"


def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write *data* as indented JSON to *path* via temp-file + os.replace."""
    tmp_fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        _atomic_replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class ApprovalStateStore:
    """
    Durable store for approval-intent records used in crash-safety analysis
    of the Stage 7.7a resume protocol.

    See module docstring for the full crash-safety model.

    Parameters
    ----------
    data_dir : Path
        Root data directory.  The store creates ``data_dir/approval_states/``
        on construction if it does not already exist.
    """

    def __init__(self, data_dir: Path) -> None:
        self._base_dir: Path = Path(data_dir).resolve()
        self._store_dir: Path = self._base_dir / _DIR_NAME
        self._store_dir.mkdir(parents=True, exist_ok=True)
        self._lock: threading.Lock = threading.Lock()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _record_path(self, plan_id: str, binding_id: str) -> Path:
        """Return canonical file path for a (plan_id, binding_id) record."""
        return self._store_dir / f"{plan_id}_{binding_id}.json"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def write_pending(
        self,
        plan_id: str,
        step_id: str,
        binding_id: str,
        operation_fingerprint: str,
        created_at: Optional[float] = None,
    ) -> None:
        """
        Write a PENDING_CONSUME record atomically.

        Called immediately before :py:meth:`DurableConfirmationStore.consume`
        so that a crash between validation and consumption can be detected on
        restart.

        Parameters
        ----------
        plan_id : str
        step_id : str
        binding_id : str
        operation_fingerprint : str
        created_at : float, optional
            Unix timestamp.  Defaults to ``time.time()``.
        """
        now = created_at if created_at is not None else time.time()
        record: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "plan_id": str(plan_id),
            "step_id": str(step_id),
            "binding_id": str(binding_id),
            "operation_fingerprint": str(operation_fingerprint),
            "state": "PENDING_CONSUME",
            "created_at": now,
            "consumed_at": None,
            "plan_updated_at": None,
        }
        path = self._record_path(plan_id, binding_id)
        with self._lock:
            # Guard: reject overwriting an active (non-PLAN_UPDATED) record.
            if path.is_file():
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        existing: Dict[str, Any] = json.load(fh)
                    existing_state = existing.get("state", "")
                    if existing_state != "PLAN_UPDATED":
                        raise ValueError(
                            f"ApprovalStateStore.write_pending: cannot overwrite active record"
                            f" in state {existing_state!r} for plan={plan_id} binding={binding_id}."
                            f" Only PLAN_UPDATED records may be re-registered for a new approval cycle."
                        )
                    # PLAN_UPDATED is terminal for the prior cycle — allow overwrite.
                except (json.JSONDecodeError, OSError) as exc:
                    raise ValueError(
                        f"ApprovalStateStore.write_pending: failed to read existing record"
                        f" at {path}: {exc}"
                    ) from exc
            _atomic_write(path, record)

    def mark_consumed(
        self,
        plan_id: str,
        binding_id: str,
        consumed_at: Optional[float] = None,
    ) -> bool:
        """
        Transition record state from PENDING_CONSUME to CONSUMED.

        Called immediately after a successful :py:meth:`DurableConfirmationStore.consume`.

        The store enforces the state-machine ordering:
          - Transition is only allowed from ``PENDING_CONSUME``.
          - Any other current state (including ``CONSUMED`` or ``PLAN_UPDATED``)
            causes this method to return ``False`` without writing.

        Returns
        -------
        bool
            ``True`` if the record was in PENDING_CONSUME and was updated to
            CONSUMED; ``False`` if not found or current state is not
            PENDING_CONSUME.
        """
        now = consumed_at if consumed_at is not None else time.time()
        path = self._record_path(plan_id, binding_id)
        with self._lock:
            if not path.is_file():
                return False
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    record: Dict[str, Any] = json.load(fh)
            except Exception as exc:
                _log.warning(
                    "ApprovalStateStore.mark_consumed: failed to read %s: %s", path, exc
                )
                return False
            # Enforce state-machine: only PENDING_CONSUME -> CONSUMED is valid.
            if record.get("state") != "PENDING_CONSUME":
                _log.warning(
                    "ApprovalStateStore.mark_consumed: rejected transition from %r"
                    " (expected PENDING_CONSUME) for plan=%s binding=%s",
                    record.get("state"), plan_id, binding_id,
                )
                return False
            record["state"] = "CONSUMED"
            record["consumed_at"] = now
            _atomic_write(path, record)
        return True

    def mark_plan_updated(
        self,
        plan_id: str,
        binding_id: str,
        plan_updated_at: Optional[float] = None,
    ) -> bool:
        """
        Transition record state from CONSUMED to PLAN_UPDATED.

        Called immediately after a successful :py:meth:`PlanExecutionStore.update`
        that follows a consume.

        The store enforces the state-machine ordering:
          - Transition is only allowed from ``CONSUMED``.
          - Any other current state (including ``PENDING_CONSUME`` or
            ``PLAN_UPDATED``) causes this method to return ``False`` without
            writing.

        Returns
        -------
        bool
            ``True`` if the record was in CONSUMED and was updated to
            PLAN_UPDATED; ``False`` if not found or current state is not
            CONSUMED.
        """
        now = plan_updated_at if plan_updated_at is not None else time.time()
        path = self._record_path(plan_id, binding_id)
        with self._lock:
            if not path.is_file():
                return False
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    record: Dict[str, Any] = json.load(fh)
            except Exception as exc:
                _log.warning(
                    "ApprovalStateStore.mark_plan_updated: failed to read %s: %s", path, exc
                )
                return False
            # Enforce state-machine: only CONSUMED -> PLAN_UPDATED is valid.
            if record.get("state") != "CONSUMED":
                _log.warning(
                    "ApprovalStateStore.mark_plan_updated: rejected transition from %r"
                    " (expected CONSUMED) for plan=%s binding=%s",
                    record.get("state"), plan_id, binding_id,
                )
                return False
            record["state"] = "PLAN_UPDATED"
            record["plan_updated_at"] = now
            _atomic_write(path, record)
        return True

    def load(self, plan_id: str, binding_id: str) -> Optional[Dict[str, Any]]:
        """
        Return the parsed JSON dict for (plan_id, binding_id), or ``None`` if not found.
        """
        path = self._record_path(plan_id, binding_id)
        with self._lock:
            if not path.is_file():
                return None
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except Exception as exc:
                _log.warning(
                    "ApprovalStateStore.load: failed to read %s: %s", path, exc
                )
                return None

    def load_all_for_plan(self, plan_id: str) -> List[Dict[str, Any]]:
        """
        Return all records whose filename begins with ``{plan_id}_``.

        Parameters
        ----------
        plan_id : str
            The plan ID prefix to glob for.  Pass ``"*"`` to list all records
            (handled by scanning the directory directly).

        Returns
        -------
        list[dict]
            Parsed JSON dicts; corrupt files are silently skipped.
        """
        results: List[Dict[str, Any]] = []
        with self._lock:
            if not self._store_dir.exists():
                return results
            if plan_id == "*":
                pattern = "*.json"
            else:
                pattern = f"{plan_id}_*.json"
            for entry in self._store_dir.glob(pattern):
                try:
                    with open(entry, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    if isinstance(data, dict):
                        results.append(data)
                except Exception:
                    continue
        return results

    def delete(self, plan_id: str, binding_id: str) -> bool:
        """
        Remove the record file for (plan_id, binding_id).

        Returns
        -------
        bool
            ``True`` if the file existed and was removed; ``False`` if not found.
        """
        path = self._record_path(plan_id, binding_id)
        with self._lock:
            if not path.is_file():
                return False
            try:
                path.unlink()
                return True
            except OSError as exc:
                _log.warning(
                    "ApprovalStateStore.delete: failed to remove %s: %s", path, exc
                )
                return False

    def delete_all_for_plan(self, plan_id: str) -> int:
        """
        Remove all records for the given plan_id.

        Returns
        -------
        int
            Number of files successfully deleted.
        """
        count = 0
        with self._lock:
            if not self._store_dir.exists():
                return 0
            for entry in list(self._store_dir.glob(f"{plan_id}_*.json")):
                try:
                    entry.unlink()
                    count += 1
                except OSError as exc:
                    _log.warning(
                        "ApprovalStateStore.delete_all_for_plan: failed to remove %s: %s",
                        entry, exc,
                    )
        return count
