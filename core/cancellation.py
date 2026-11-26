"""
core/cancellation.py
====================
NEMO Phase 26A — Cooperative Cancellation and Emergency Stop.

Thread-safe cancellation token and emergency stop latch for NEMO.

Design:
  - CancellationToken: per-request cooperative cancellation signal.
    Operations check this at safe boundaries.
  - EmergencyStop: application-level latch that blocks new consequential dispatch.
    Requires explicit reset to recover.
  - StoppedError: raised when an operation cannot proceed because emergency stop is active.
  - CancelledError: raised when a cooperative operation is cancelled in-flight.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, List, Optional

_log = logging.getLogger("nemo.cancellation")


class CancelledError(Exception):
    """Raised when an in-flight cooperative operation is cancelled."""


class StoppedError(Exception):
    """Raised when new execution is submitted while EmergencyStop is active."""


class CancellationToken:
    """
    Cooperative cancellation token for in-flight NEMO requests.

    Thread-safe. Callers can poll `is_cancelled()`, register callbacks via
    `on_cancelled()`, or call `check()` to raise `CancelledError` at safe
    interruption boundaries.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: List[Callable[[], None]] = []
        self._cancelled_at: Optional[float] = None
        self._reason: str = ""

    def cancel(self, reason: str = "Operation cancelled by user/caller") -> None:
        """
        Signal cooperative cancellation to any in-flight workers observing this token.

        Idempotent: calling cancel() multiple times is safe and preserves the
        first cancellation timestamp.
        """
        with self._lock:
            if self._event.is_set():
                return
            self._reason = reason
            self._cancelled_at = time.time()
            self._event.set()
            callbacks_to_run = list(self._callbacks)

        _log.info("[CANCELLATION] Token cancelled: %s", reason)
        for cb in callbacks_to_run:
            try:
                cb()
            except Exception as exc:
                _log.warning("[CANCELLATION] Callback error: %s", exc)

    def is_cancelled(self) -> bool:
        """Return True if cancellation has been signalled. Thread-safe, non-raising."""
        return self._event.is_set()

    def check(self) -> None:
        """
        Raise CancelledError if cancellation has been signalled.

        Call this at safe interruption points (e.g., between workflow steps,
        before network requests, before file writes).
        """
        if self._event.is_set():
            raise CancelledError(self._reason or "Operation was cancelled.")

    def on_cancelled(self, callback: Callable[[], None]) -> None:
        """
        Register a callback to be invoked immediately upon cancellation.
        If already cancelled, runs immediately.
        """
        run_now = False
        with self._lock:
            if self._event.is_set():
                run_now = True
            else:
                self._callbacks.append(callback)
        if run_now:
            try:
                callback()
            except Exception as exc:
                _log.warning("[CANCELLATION] Callback error on registration: %s", exc)

    @property
    def reason(self) -> str:
        """Reason provided when cancelled, or empty string."""
        with self._lock:
            return self._reason

    @property
    def cancelled_at(self) -> Optional[float]:
        """Unix timestamp when cancelled, or None."""
        with self._lock:
            return self._cancelled_at

    def __repr__(self) -> str:
        status = "CANCELLED" if self.is_cancelled() else "ACTIVE"
        return f"<CancellationToken status={status} reason={self._reason!r}>"


class EmergencyStop:
    """
    Application-level emergency stop latch for NEMO.

    When active:
      - Blocks all new consequential dispatches and workflow executions.
      - Remains active across operations until explicitly cleared via `reset()`.
      - Safe under concurrent access across multiple threads.
      - Can record audit hooks when triggered.
    """

    def __init__(self, audit_hook: Optional[Callable[[str, float], None]] = None) -> None:
        self._lock = threading.Lock()
        self._active: bool = False
        self._activated_at: Optional[float] = None
        self._activated_by: str = ""
        self._reason: str = ""
        self._audit_hook = audit_hook

    def activate(self, reason: str = "Emergency stop activated", initiator: str = "operator") -> None:
        """
        Activate the emergency stop latch.

        Idempotent: calling activate() multiple times is safe.
        """
        hook_to_call = None
        t_now = time.time()
        with self._lock:
            if not self._active:
                self._active = True
                self._activated_at = t_now
                self._activated_by = initiator
                self._reason = reason
                hook_to_call = self._audit_hook
                _log.critical("[EMERGENCY_STOP] ACTIVATED by %s: %s", initiator, reason)

        if hook_to_call is not None:
            try:
                hook_to_call(reason, t_now)
            except Exception as exc:
                _log.warning("[EMERGENCY_STOP] Audit hook failed: %s", exc)

    def is_active(self) -> bool:
        """Return True if emergency stop is currently latched. Thread-safe."""
        with self._lock:
            return self._active

    def reset(self, initiator: str = "operator") -> None:
        """
        Reset the emergency stop latch, allowing new operations to proceed.

        Requires an explicit call to recover.
        """
        with self._lock:
            if self._active:
                _log.info("[EMERGENCY_STOP] RESET by %s (was active: %s)", initiator, self._reason)
                self._active = False
                self._activated_at = None
                self._activated_by = ""
                self._reason = ""

    def check(self) -> None:
        """
        Raise StoppedError if the emergency stop latch is active.
        """
        with self._lock:
            if self._active:
                raise StoppedError(
                    f"Emergency stop is active: {self._reason} (activated by {self._activated_by})"
                )

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    @property
    def activated_at(self) -> Optional[float]:
        with self._lock:
            return self._activated_at

    @property
    def activated_by(self) -> str:
        with self._lock:
            return self._activated_by

    def set_audit_hook(self, hook: Callable[[str, float], None]) -> None:
        """Set or update the audit logging hook."""
        with self._lock:
            self._audit_hook = hook

    def __repr__(self) -> str:
        with self._lock:
            status = "ACTIVE" if self._active else "STANDBY"
            return f"<EmergencyStop status={status} reason={self._reason!r}>"
