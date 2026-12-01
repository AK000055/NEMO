"""
core/uia_worker_client.py
=========================
NEMO Phase 27B.1 (M2 + M3) — Parent-side Worker Lifecycle, IPC Client & Governance Gate.

Security & Supervision:
  - Lazy persistent worker process (Q2: recycled at 1,000 idle ops or resource cap).
  - Named Pipe `\\\\.\\pipe\\nemo_uia_<hex>_<pid>` with User-SID-only DACL and
    `PIPE_REJECT_REMOTE_CLIENTS`.
  - Startup nonce (32 random bytes) + pipe/event names delivered via inheritable
    anonymous pipe handle ONLY (no env vars, no secrets on argv).
  - Verifies worker PID authoritatively via `GetNamedPipeClientProcessId`.
  - Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + 256 MB memory limit).
  - Win32 Named Events for `EmergencyStop` and per-op `CancellationToken`.
  - Full two-phase Mutation Dispatch Handshake (`PREPARED -> MUTATION_PERMIT`)
    with parent-side fingerprint validation, durable confirmation consumption,
    and post-dispatch `INDETERMINATE` crash/timeout classification.
"""

from __future__ import annotations

import ctypes
from ctypes import byref, wintypes
import hmac
import json
import logging
import os
import queue
import secrets
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from core.cancellation import CancelledError, StoppedError
from core.uia_adapter import (
    UIA_OPERATION_RISK,
    UIAElementInfo,
    UIALocator as LegacyUIALocator,
    _is_emergency_stop_active,
    compute_uia_operation_fingerprint,
)
from core.uia_contracts import (
    AuthContext,
    MutationDispatchState,
    POST_MUTATION_ARMED_STATES,
    UIAIndeterminateError,
    UIALocator,
    UIAOperationRequest,
    UIAOperationResult,
    UIAOperationStatus,
)
from core.uia_worker_protocol import (
    MessageType,
    ProtocolError,
    read_pipe_frame,
    write_pipe_frame,
)
from core.uia_worker_supervisor import (
    MEMORY_LIMIT_MB,
    UIAWorkerSupervisor,
)

log = logging.getLogger("nemo.uia_worker_client")

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
_CONSEQUENTIAL_OPS = frozenset({
    "invoke_element",
    "set_value",
    "toggle",
    "set_toggle_state",
    "select_item",
    "add_to_selection",
    "remove_from_selection",
    "select_combobox_item",
    "activate_menu_item",
})


def build_current_user_security_attributes(*, inherit: bool = False):
    """Build Win32 SECURITY_ATTRIBUTES granting GENERIC_ALL only to current user's SID."""
    import win32api
    import win32con
    import win32security

    h_tok = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
    )
    try:
        user_sid, _ = win32security.GetTokenInformation(h_tok, win32security.TokenUser)
    finally:
        h_tok.Close()

    sd = win32security.SECURITY_DESCRIPTOR()
    sd.Initialize()
    sd.SetSecurityDescriptorOwner(user_sid, False)
    dacl = win32security.ACL()
    dacl.Initialize()
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, win32con.GENERIC_ALL, user_sid)
    sd.SetSecurityDescriptorDacl(1, dacl, 0)

    sa = win32security.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = sd
    sa.bInheritHandle = 1 if inherit else 0
    return sa, user_sid


class UIAWorkerClient:
    """
    Parent-side manager and governed IPC client for the dedicated UIA MTA worker.
    """

    def __init__(
        self,
        *,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        worker_script_module: str = "core.uia_worker",
        startup_timeout_s: float = 8.0,
        heartbeat_interval_s: float = 2.0,
        heartbeat_timeout_s: float = 5.0,
        recycle_op_count: int = 1000,
    ) -> None:
        self._emergency_stop = emergency_stop
        self._audit_logger = audit_logger
        self._worker_module = worker_script_module
        self._startup_timeout_s = float(startup_timeout_s)

        self.supervisor = UIAWorkerSupervisor(
            heartbeat_interval_s=heartbeat_interval_s,
            heartbeat_timeout_s=heartbeat_timeout_s,
            recycle_op_count=recycle_op_count,
        )

        self._lifecycle_lock = threading.RLock()
        self._exec_lock = threading.Lock()
        self._write_lock = threading.Lock()

        self._proc: Optional[subprocess.Popen] = None
        self._job_handle: Optional[int] = None
        self._pipe_handle: Optional[int] = None
        self._pipe_name: str = ""
        self._estop_handle: Optional[int] = None
        self._estop_event_name: str = ""
        self._reader_abort_event: Optional[int] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._hb_thread: Optional[threading.Thread] = None
        self._stopping = threading.Event()

        self._pending_lock = threading.Lock()
        self._pending_queues: Dict[str, queue.Queue] = {}
        self._worker_generation: int = 0

    @property
    def worker_pid(self) -> Optional[int]:
        with self._lifecycle_lock:
            return self._proc.pid if self._proc and self._proc.poll() is None else None

    @property
    def is_running(self) -> bool:
        return self.worker_pid is not None

    @property
    def worker_generation(self) -> int:
        with self._lifecycle_lock:
            return self._worker_generation

    def sync_emergency_stop(self, emergency_stop: Optional[Any] = None) -> bool:
        """Mirror parent EmergencyStop state onto the Win32 Named Event."""
        estop = emergency_stop if emergency_stop is not None else self._emergency_stop
        active = _is_emergency_stop_active(estop)
        if self._estop_handle is not None:
            try:
                import win32event
                if active:
                    win32event.SetEvent(self._estop_handle)
                else:
                    win32event.ResetEvent(self._estop_handle)
            except Exception as exc:
                log.warning("Failed to sync EmergencyStop named event: %s", exc)
        return active

    def ensure_started(self) -> int:
        """Lazily start the persistent worker if not running or recycle threshold reached."""
        with self._lifecycle_lock:
            if self._proc is not None and self._proc.poll() is None:
                recycle, reason = self.supervisor.should_recycle()
                if recycle:
                    log.info("[UIA_WORKER_CLIENT] Recycling idle worker (%s)", reason)
                    self._stop_worker_locked(graceful=True)
                else:
                    return int(self._proc.pid)
            elif self._proc is not None:
                self._stop_worker_locked(graceful=False)

            return self._start_worker_locked()

    def _create_job_object(self, proc_handle: int) -> int:
        import win32job

        h_job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(h_job, win32job.JobObjectExtendedLimitInformation)
        flags = (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | win32job.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        )
        info["BasicLimitInformation"]["LimitFlags"] |= flags
        info["ProcessMemoryLimit"] = int(MEMORY_LIMIT_MB) * 1024 * 1024
        win32job.SetInformationJobObject(h_job, win32job.JobObjectExtendedLimitInformation, info)
        win32job.AssignProcessToJobObject(h_job, proc_handle)
        return int(h_job.Detach())

    def _start_worker_locked(self) -> int:
        if sys.platform != "win32":
            raise RuntimeError("UIA worker process is Windows-only")

        import pywintypes
        import win32api
        import win32con
        import win32event
        import win32file
        import win32pipe

        self._stopping.clear()
        pipe_sa, _user_sid = build_current_user_security_attributes(inherit=False)
        boot_sa, _ = build_current_user_security_attributes(inherit=True)

        token_hex = secrets.token_hex(16)
        pid = os.getpid()
        self._pipe_name = f"\\\\.\\pipe\\nemo_uia_{token_hex}_{pid}"
        self._estop_event_name = f"Local\\nemo_uia_estop_{token_hex}_{pid}"
        startup_nonce = secrets.token_hex(32)

        self._estop_handle = int(
            win32event.CreateEvent(
                pipe_sa,
                True,
                bool(_is_emergency_stop_active(self._emergency_stop)),
                self._estop_event_name,
            ).Detach()
        )
        self._reader_abort_event = int(win32event.CreateEvent(None, True, False, None).Detach())

        pipe_mode = (
            win32pipe.PIPE_TYPE_BYTE
            | win32pipe.PIPE_READMODE_BYTE
            | win32pipe.PIPE_WAIT
            | win32pipe.PIPE_REJECT_REMOTE_CLIENTS
        )
        self._pipe_handle = int(
            win32pipe.CreateNamedPipe(
                self._pipe_name,
                win32pipe.PIPE_ACCESS_DUPLEX | win32con.FILE_FLAG_OVERLAPPED,
                pipe_mode,
                1,
                65536,
                65536,
                0,
                pipe_sa,
            ).Detach()
        )

        # Prepare overlapped ConnectNamedPipe before spawning child
        conn_ov = pywintypes.OVERLAPPED()
        conn_ev_h = int(win32event.CreateEvent(None, True, False, None).Detach())
        conn_ov.hEvent = conn_ev_h
        already_connected = False
        try:
            rc = win32pipe.ConnectNamedPipe(self._pipe_handle, conn_ov)
            if rc == 0:
                already_connected = True
        except pywintypes.error as exc:
            if exc.winerror == 535:  # ERROR_PIPE_CONNECTED
                already_connected = True
            elif exc.winerror != 997:  # ERROR_IO_PENDING
                raise

        r_boot_obj, w_boot_obj = win32pipe.CreatePipe(boot_sa, 0)
        r_boot = int(r_boot_obj.Detach())
        w_boot = int(w_boot_obj.Detach())
        # Ensure write end is NOT inherited by child
        win32api.SetHandleInformation(w_boot, win32con.HANDLE_FLAG_INHERIT, 0)

        from core.uia_worker import get_current_winsta_and_desktop
        _winsta, parent_desktop = get_current_winsta_and_desktop()

        bootstrap_json = json.dumps(
            {
                "pipe_name": self._pipe_name,
                "estop_event_name": self._estop_event_name,
                "nonce": startup_nonce,
                "parent_pid": pid,
                "expected_desktop": parent_desktop,
            },
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
        bootstrap_frame = struct.pack(">I", len(bootstrap_json)) + bootstrap_json

        try:
            win32file.WriteFile(w_boot, bootstrap_frame)
            win32api.CloseHandle(w_boot)

            self._proc = subprocess.Popen(
                [sys.executable, "-m", self._worker_module, "--bootstrap-handle", str(r_boot)],
                cwd=_REPO_ROOT,
                close_fds=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        finally:
            try:
                win32api.CloseHandle(r_boot)
            except Exception:
                pass

        try:
            self._job_handle = self._create_job_object(int(self._proc._handle))

            if not already_connected:
                wait_rc = win32event.WaitForSingleObject(
                    conn_ev_h, int(self._startup_timeout_s * 1000)
                )
                if wait_rc != win32event.WAIT_OBJECT_0:
                    raise TimeoutError("Timed out waiting for UIA worker to connect to named pipe")
                win32file.GetOverlappedResult(self._pipe_handle, conn_ov, True)

            # Verify connecting client PID authoritatively via Win32
            client_pid = wintypes.ULONG(0)
            ok_pid = ctypes.windll.kernel32.GetNamedPipeClientProcessId(
                wintypes.HANDLE(self._pipe_handle), byref(client_pid)
            )
            if not ok_pid or int(client_pid.value) != int(self._proc.pid):
                raise RuntimeError(
                    f"NamedPipe client PID mismatch: got {client_pid.value}, expected {self._proc.pid}"
                )

            # Perform synchronous nonce handshake before starting async reader thread
            hs = read_pipe_frame(
                self._pipe_handle,
                timeout_ms=int(self._startup_timeout_s * 1000),
                abort_event=self._reader_abort_event,
            )
            if hs["type"] != MessageType.HANDSHAKE.value:
                raise ProtocolError(f"Expected HANDSHAKE, got {hs['type']}")
            got_nonce = str(hs["payload"].get("nonce") or "")
            if not hmac.compare_digest(got_nonce, startup_nonce):
                raise RuntimeError("UIA worker startup nonce verification failed")

            self._send_pipe(MessageType.HANDSHAKE_ACK, {"accepted": True}, msg_id=hs["msg_id"])
            self.supervisor.attach_worker(self._proc.pid)
            self._worker_generation += 1

            self._reader_thread = threading.Thread(
                target=self._reader_loop, name="uia_worker_pipe_reader", daemon=True
            )
            self._reader_thread.start()

            self._hb_thread = threading.Thread(
                target=self._heartbeat_loop, name="uia_worker_supervisor_hb", daemon=True
            )
            self._hb_thread.start()

            log.info("[UIA_WORKER_CLIENT] Started worker pid=%s gen=%s", self._proc.pid, self._worker_generation)
            return int(self._proc.pid)
        except Exception:
            self._stop_worker_locked(graceful=False)
            raise
        finally:
            try:
                win32api.CloseHandle(conn_ev_h)
            except Exception:
                pass

    def _send_pipe(
        self,
        msg_type: MessageType,
        payload: Optional[Dict[str, Any]] = None,
        msg_id: Optional[str] = None,
    ) -> str:
        with self._write_lock:
            if self._pipe_handle is None:
                raise EOFError("Worker pipe is closed")
            return write_pipe_frame(self._pipe_handle, msg_type, payload, msg_id=msg_id)

    def _reader_loop(self) -> None:
        pipe_h = self._pipe_handle
        abort_ev = self._reader_abort_event
        if pipe_h is None:
            return
        while not self._stopping.is_set():
            try:
                msg = read_pipe_frame(pipe_h, timeout_ms=None, abort_event=abort_ev)
            except (EOFError, InterruptedError, OSError, ProtocolError):
                break

            mtype = msg["type"]
            payload = msg["payload"]

            if mtype == MessageType.HEARTBEAT_ACK.value:
                self.supervisor.record_heartbeat(
                    memory_mb=payload.get("memory_mb"),
                    handle_count=payload.get("handle_count"),
                )
                continue

            rid = str(payload.get("request_id") or "")
            with self._pending_lock:
                q = self._pending_queues.get(rid)
                if q is not None:
                    q.put(msg)

        # Pipe closed unexpectedly or shutting down -> notify all pending waiters
        with self._pending_lock:
            for q in self._pending_queues.values():
                q.put({"type": "_PIPE_EOF", "payload": {}})

    def _heartbeat_loop(self) -> None:
        while not self._stopping.wait(timeout=self.supervisor.heartbeat_interval_s):
            if self._proc is None or self._proc.poll() is not None:
                break
            try:
                self._send_pipe(MessageType.HEARTBEAT, {"ts": time.time()})
            except Exception:
                break
            if self.supervisor.is_heartbeat_stale():
                log.warning("[UIA_WORKER_CLIENT] Worker heartbeat stale; active_ops=%s", self.supervisor.operation_monitor.active_count())
                if self.supervisor.operation_monitor.active_count() == 0:
                    with self._lifecycle_lock:
                        self._stop_worker_locked(graceful=False)
                    break

    def shutdown(self, graceful: bool = True) -> None:
        with self._lifecycle_lock:
            self._stop_worker_locked(graceful=graceful)

    def kill_worker(self) -> None:
        """Immediately terminate worker process and clean up handles."""
        with self._lifecycle_lock:
            self._stop_worker_locked(graceful=False)

    def _stop_worker_locked(self, *, graceful: bool) -> None:
        import win32api
        import win32event

        self._stopping.set()
        if graceful and self._pipe_handle is not None and self._proc is not None and self._proc.poll() is None:
            try:
                self._send_pipe(MessageType.SHUTDOWN, {})
            except Exception:
                pass
            try:
                self._proc.wait(timeout=1.5)
            except Exception:
                pass

        if self._reader_abort_event is not None:
            try:
                win32event.SetEvent(self._reader_abort_event)
            except Exception:
                pass

        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=2.0)
            except Exception:
                pass

        for attr in ("_pipe_handle", "_job_handle", "_estop_handle", "_reader_abort_event"):
            h = getattr(self, attr)
            if h is not None:
                try:
                    win32api.CloseHandle(h)
                except Exception:
                    pass
                setattr(self, attr, None)

        if self._proc is not None and self._proc.stderr is not None:
            try:
                self._proc.stderr.close()
            except Exception:
                pass

        self._proc = None
        self.supervisor.detach_worker()

        with self._pending_lock:
            for q in self._pending_queues.values():
                q.put({"type": "_PIPE_EOF", "payload": {}})

        if self._reader_thread is not None and self._reader_thread.is_alive():
            if threading.current_thread() is not self._reader_thread:
                self._reader_thread.join(timeout=1.0)
        self._reader_thread = None

        if self._hb_thread is not None and self._hb_thread.is_alive():
            if threading.current_thread() is not self._hb_thread:
                self._hb_thread.join(timeout=1.0)
        self._hb_thread = None

    # -----------------------------------------------------------------------
    # Governed Execution (M2 + M3 Two-Phase Mutation Handshake)
    # -----------------------------------------------------------------------

    def _handle_indeterminate(
        self,
        *,
        request: UIAOperationRequest,
        last_known_state: str,
        reason: str,
        element_info: Optional[Dict[str, Any]],
        audit_logger: Optional[Any],
        fingerprint: str = "",
        execution_ms: float = 0.0,
    ) -> UIAOperationResult:
        """Fail closed into INDETERMINATE — never auto-retry."""
        logger = audit_logger or self._audit_logger
        if logger is not None:
            try:
                logger.log_exec_failure(
                    action=request.operation_type,
                    error_type="UIAIndeterminateError",
                    reason=f"{reason} (state={last_known_state})",
                    hwnd=request.locator.hwnd,
                    process_id=(element_info or {}).get("process_id"),
                    fingerprint=fingerprint,
                )
            except Exception:
                pass
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.INDETERMINATE,
            may_have_mutated=True,
            requires_reinspection=True,
            element_info=element_info,
            error_message=reason,
            last_known_state=last_known_state,
            execution_ms=round(execution_ms, 3),
        )

    def execute(
        self,
        request: UIAOperationRequest,
        *,
        auth_context: Optional[AuthContext] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmation_validator: Optional[Callable[[Dict[str, Any], UIAOperationRequest], Dict[str, Any]]] = None,
        _fault_injector: Optional[Callable[[str, "UIAWorkerClient"], None]] = None,
    ) -> UIAOperationResult:
        """
        Execute a UIAOperationRequest on the dedicated worker process.

        For consequential operations (`invoke_element`, `set_value`), runs the
        mandatory two-phase Mutation Dispatch Handshake:
          RECEIVED -> VALIDATED -> PREPARED -> AUTHORIZED ->
          MUTATION_DISPATCH_ARMED -> MUTATION_DISPATCHED -> COMPLETED
        """
        t0 = time.perf_counter()
        estop = emergency_stop if emergency_stop is not None else self._emergency_stop
        logger = audit_logger or self._audit_logger

        if self.sync_emergency_stop(estop):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.EMERGENCY_STOP,
                may_have_mutated=False,
                requires_reinspection=False,
                error_message="EmergencyStop active before dispatch",
                last_known_state=MutationDispatchState.RECEIVED.value,
                execution_ms=0.0,
            )

        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.CANCELLED,
                may_have_mutated=False,
                requires_reinspection=False,
                error_message=str(getattr(cancellation_token, "reason", "Cancelled before dispatch")),
                last_known_state=MutationDispatchState.RECEIVED.value,
                execution_ms=0.0,
            )

        requires_permit = request.operation_type in _CONSEQUENTIAL_OPS

        with self._exec_lock:
            self.ensure_started()
            tracked = self.supervisor.operation_monitor.register(
                request.request_id,
                request.operation_type,
                requires_permit=requires_permit,
                deadline_ms=request.deadline_ms,
            )

            resp_queue: queue.Queue = queue.Queue()
            with self._pending_lock:
                self._pending_queues[request.request_id] = resp_queue

            cancel_event_name = ""
            cancel_handle: Optional[int] = None
            last_elem_info: Optional[Dict[str, Any]] = None
            computed_fp: str = ""

            try:
                import win32api
                import win32event

                if cancellation_token is not None:
                    cancel_sa, _ = build_current_user_security_attributes(inherit=False)
                    cancel_event_name = f"Local\\nemo_uia_cancel_{secrets.token_hex(8)}_{request.request_id[:8]}"
                    cancel_handle = int(
                        win32event.CreateEvent(
                            cancel_sa,
                            True,
                            bool(cancellation_token.is_cancelled()),
                            cancel_event_name,
                        ).Detach()
                    )

                    def _on_cancel_cb() -> None:
                        try:
                            if cancel_handle is not None:
                                win32event.SetEvent(cancel_handle)
                        except Exception:
                            pass
                        try:
                            self._send_pipe(MessageType.CANCEL, {"request_id": request.request_id})
                        except Exception:
                            pass
                        resp_queue.put({"type": "_CANCEL_SIGNALLED", "payload": {}})

                    if hasattr(cancellation_token, "on_cancelled"):
                        cancellation_token.on_cancelled(_on_cancel_cb)

                tracked.transition(MutationDispatchState.VALIDATED)
                self._send_pipe(
                    MessageType.EXECUTE,
                    {
                        "request": request.to_dict(),
                        "requires_permit": requires_permit,
                        "cancel_event_name": cancel_event_name,
                    },
                )

                deadline_mono = time.monotonic() + (float(request.deadline_ms) / 1000.0)
                while True:
                    rem_s = deadline_mono - time.monotonic()
                    if rem_s <= 0:
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        was_post_dispatch = tracked.mutation_dispatched
                        state_name = tracked.dispatch_state.value
                        # Hung COM target cannot unblock safely — kill worker immediately
                        self.kill_worker()
                        if was_post_dispatch:
                            return self._handle_indeterminate(
                                request=request,
                                last_known_state=state_name,
                                reason=f"Operation timed out after {request.deadline_ms}ms after mutation dispatch",
                                element_info=last_elem_info,
                                audit_logger=logger,
                                fingerprint=computed_fp,
                                execution_ms=elapsed_ms,
                            )
                        return UIAOperationResult(
                            request_id=request.request_id,
                            operation_id=request.operation_id,
                            status=UIAOperationStatus.TIMEOUT,
                            may_have_mutated=False,
                            requires_reinspection=False,
                            element_info=last_elem_info,
                            error_message=f"Operation timed out after {request.deadline_ms}ms",
                            last_known_state=state_name,
                            execution_ms=round(elapsed_ms, 3),
                        )

                    # Poll every <= 25ms so synchronous EmergencyStop latch is caught fast
                    try:
                        msg = resp_queue.get(timeout=min(0.025, rem_s))
                    except queue.Empty:
                        if self.sync_emergency_stop(estop):
                            try:
                                self._send_pipe(MessageType.CANCEL, {"request_id": request.request_id})
                            except Exception:
                                pass
                            if not tracked.mutation_dispatched:
                                # Wait briefly for worker pre-mutation confirmation, else safe kill
                                try:
                                    ack = resp_queue.get(timeout=0.15)
                                    if ack["type"] == MessageType.RESULT.value:
                                        return UIAOperationResult.from_dict(ack["payload"])
                                except queue.Empty:
                                    self.kill_worker()
                                return UIAOperationResult(
                                    request_id=request.request_id,
                                    operation_id=request.operation_id,
                                    status=UIAOperationStatus.EMERGENCY_STOP,
                                    may_have_mutated=False,
                                    requires_reinspection=False,
                                    element_info=last_elem_info,
                                    error_message="EmergencyStop activated prior to mutation dispatch",
                                    last_known_state=tracked.dispatch_state.value,
                                    execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                                )
                            # Post-dispatch EmergencyStop -> cannot know if COM call landed; mark INDETERMINATE
                            self.kill_worker()
                            return self._handle_indeterminate(
                                request=request,
                                last_known_state=tracked.dispatch_state.value,
                                reason="EmergencyStop activated while COM mutation was in-flight",
                                element_info=last_elem_info,
                                audit_logger=logger,
                                fingerprint=computed_fp,
                                execution_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                        continue

                    mtype = msg["type"]
                    payload = msg.get("payload", {})

                    if mtype == "_CANCEL_SIGNALLED":
                        if not tracked.mutation_dispatched:
                            try:
                                ack = resp_queue.get(timeout=0.15)
                                if ack["type"] == MessageType.RESULT.value:
                                    return UIAOperationResult.from_dict(ack["payload"])
                            except queue.Empty:
                                pass
                            return UIAOperationResult(
                                request_id=request.request_id,
                                operation_id=request.operation_id,
                                status=UIAOperationStatus.CANCELLED,
                                may_have_mutated=False,
                                requires_reinspection=False,
                                element_info=last_elem_info,
                                error_message="Operation cancelled before mutation dispatch",
                                last_known_state=tracked.dispatch_state.value,
                                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                            )
                        # Cancelled AFTER MUTATION_DISPATCHED — wait up to remaining short grace or return INDETERMINATE
                        self.kill_worker()
                        return self._handle_indeterminate(
                            request=request,
                            last_known_state=tracked.dispatch_state.value,
                            reason="Operation cancelled after mutation dispatch",
                            element_info=last_elem_info,
                            audit_logger=logger,
                            fingerprint=computed_fp,
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )

                    if mtype == "_PIPE_EOF":
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        was_post_dispatch = tracked.mutation_dispatched
                        state_name = tracked.dispatch_state.value
                        self.kill_worker()
                        if was_post_dispatch:
                            return self._handle_indeterminate(
                                request=request,
                                last_known_state=state_name,
                                reason="Worker disconnected/crashed after mutation dispatch",
                                element_info=last_elem_info,
                                audit_logger=logger,
                                fingerprint=computed_fp,
                                execution_ms=elapsed_ms,
                            )
                        return UIAOperationResult(
                            request_id=request.request_id,
                            operation_id=request.operation_id,
                            status=UIAOperationStatus.FAILED,
                            may_have_mutated=False,
                            requires_reinspection=False,
                            element_info=last_elem_info,
                            error_message="Worker disconnected before mutation dispatch",
                            last_known_state=state_name,
                            execution_ms=round(elapsed_ms, 3),
                        )

                    if mtype == MessageType.PREPARED.value:
                        tracked.transition(MutationDispatchState.PREPARED)
                        last_elem_info = payload.get("element_info")
                        if last_elem_info is not None:
                            last_elem_info["is_untrusted"] = True

                        if _fault_injector is not None:
                            _fault_injector("PREPARED", self)

                        # Parent-side governance gate BEFORE MUTATION_PERMIT
                        permit_ok, deny_status, deny_reason, fp = self._authorize_prepared_operation(
                            request=request,
                            element_info=last_elem_info or {},
                            auth_context=auth_context,
                            confirmation_store=confirmation_store,
                            cancellation_token=cancellation_token,
                            emergency_stop=estop,
                            audit_logger=logger,
                            confirmation_validator=confirmation_validator,
                        )
                        computed_fp = fp
                        if not permit_ok:
                            try:
                                self._send_pipe(
                                    MessageType.MUTATION_PERMIT,
                                    {"request_id": request.request_id, "granted": False},
                                )
                            except Exception:
                                pass
                            # Drain worker's pre-mutation abort RESULT briefly
                            try:
                                resp_queue.get(timeout=0.3)
                            except queue.Empty:
                                pass
                            return UIAOperationResult(
                                request_id=request.request_id,
                                operation_id=request.operation_id,
                                status=deny_status,
                                may_have_mutated=False,
                                requires_reinspection=False,
                                element_info=last_elem_info,
                                error_message=deny_reason,
                                last_known_state=MutationDispatchState.PREPARED.value,
                                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                            )

                        tracked.transition(MutationDispatchState.AUTHORIZED)
                        tracked.transition(MutationDispatchState.MUTATION_DISPATCH_ARMED)

                        if _fault_injector is not None:
                            _fault_injector("MUTATION_DISPATCH_ARMED", self)

                        # Re-check cancellation/estop right before writing permit
                        if self.sync_emergency_stop(estop):
                            try:
                                self._send_pipe(
                                    MessageType.MUTATION_PERMIT,
                                    {"request_id": request.request_id, "granted": False},
                                )
                            except Exception:
                                pass
                            return UIAOperationResult(
                                request_id=request.request_id,
                                operation_id=request.operation_id,
                                status=UIAOperationStatus.EMERGENCY_STOP,
                                may_have_mutated=False,
                                requires_reinspection=False,
                                element_info=last_elem_info,
                                error_message="EmergencyStop active before MUTATION_PERMIT write",
                                last_known_state=MutationDispatchState.MUTATION_DISPATCH_ARMED.value,
                                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                            )
                        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
                            try:
                                self._send_pipe(
                                    MessageType.MUTATION_PERMIT,
                                    {"request_id": request.request_id, "granted": False},
                                )
                            except Exception:
                                pass
                            return UIAOperationResult(
                                request_id=request.request_id,
                                operation_id=request.operation_id,
                                status=UIAOperationStatus.CANCELLED,
                                may_have_mutated=False,
                                requires_reinspection=False,
                                element_info=last_elem_info,
                                error_message="Cancelled before MUTATION_PERMIT write",
                                last_known_state=MutationDispatchState.MUTATION_DISPATCH_ARMED.value,
                                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                            )

                        # Transition to MUTATION_DISPATCHED and send permit
                        tracked.transition(MutationDispatchState.MUTATION_DISPATCHED)
                        self._send_pipe(
                            MessageType.MUTATION_PERMIT,
                            {"request_id": request.request_id, "granted": True},
                        )

                        if _fault_injector is not None:
                            _fault_injector("MUTATION_DISPATCHED", self)
                        continue

                    if mtype == MessageType.RESULT.value:
                        res = UIAOperationResult.from_dict(payload)
                        if res.status == UIAOperationStatus.SUCCESS:
                            tracked.transition(MutationDispatchState.COMPLETED)
                        self.supervisor.record_operation_completed()
                        self.supervisor.sample_process_resources()
                        return res

            finally:
                self.supervisor.operation_monitor.complete(request.request_id)
                with self._pending_lock:
                    self._pending_queues.pop(request.request_id, None)
                if cancel_handle is not None:
                    try:
                        win32api.CloseHandle(cancel_handle)
                    except Exception:
                        pass

    def _authorize_prepared_operation(
        self,
        *,
        request: UIAOperationRequest,
        element_info: Dict[str, Any],
        auth_context: Optional[AuthContext],
        confirmation_store: Optional[Any],
        cancellation_token: Optional[Any],
        emergency_stop: Optional[Any],
        audit_logger: Optional[Any],
        confirmation_validator: Optional[Callable[[Dict[str, Any], UIAOperationRequest], Dict[str, Any]]],
    ) -> tuple[bool, UIAOperationStatus, str, str]:
        """Parent-side governance check at PREPARED stage before MUTATION_PERMIT."""
        if self.sync_emergency_stop(emergency_stop):
            return False, UIAOperationStatus.EMERGENCY_STOP, "EmergencyStop active at PREPARED gate", ""
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            return False, UIAOperationStatus.CANCELLED, "Cancelled at PREPARED gate", ""

        # Recompute canonical Phase 27A fingerprint in parent from worker's untrusted element_info
        elem_obj = UIAElementInfo(
            control_type=str(element_info.get("control_type") or ""),
            name=str(element_info.get("name") or ""),
            automation_id=str(element_info.get("automation_id") or ""),
            class_name=str(element_info.get("class_name") or ""),
            is_enabled=bool(element_info.get("is_enabled", True)),
            is_offscreen=bool(element_info.get("is_offscreen", False)),
            is_password=bool(element_info.get("is_password", False)),
            supported_patterns=list(element_info.get("supported_patterns") or []),
            value=element_info.get("value"),
            hwnd=int(element_info.get("hwnd") or (request.locator.hwnd or 0)),
            process_id=int(element_info.get("process_id") or 0),
            depth=int(element_info.get("depth") or 0),
        )
        legacy_loc = LegacyUIALocator(
            process_id=request.locator.pid,
            hwnd=request.locator.hwnd,
            control_type=str(request.locator.control_type) if request.locator.control_type is not None else None,
            automation_id=request.locator.automation_id,
            name=request.locator.element_name,
            class_name=request.locator.class_name,
            index=request.locator.index,
        )
        val_str = str(request.arguments.get("value", "")) if request.operation_type == "set_value" else None
        if auth_context is not None and auth_context.fp_request_id is not None:
            req_id_for_fp = auth_context.fp_request_id
        else:
            req_id_for_fp = (request.arguments or {}).get("_fp_request_id")

        if request.operation_type in ("toggle", "set_toggle_state"):
            from core.uia_engine import TogglePatternHandler, parse_toggle_state

            cur_state_raw = element_info.get("toggle_state")
            if cur_state_raw is None:
                return (
                    False,
                    UIAOperationStatus.FAILED,
                    "Resolved element missing toggle_state at PREPARED gate",
                    "",
                )
            cur_state = int(cur_state_raw)
            if request.operation_type == "set_toggle_state":
                desired_state = parse_toggle_state(request.arguments.get("desired_state"))
            else:
                desired_state = 1 if cur_state == 0 else 0
            fp_elem_info = dict(element_info)
            if not fp_elem_info.get("process_name"):
                fp_elem_info["process_name"] = request.locator.process_name or ""
            fp = TogglePatternHandler.build_confirmation_fingerprint(
                request, cur_state, desired_state, element_info=fp_elem_info
            )
        elif request.operation_type in (
            "select_item",
            "add_to_selection",
            "remove_from_selection",
            "select_combobox_item",
        ):
            from core.uia_engine import SelectionPatternHandler

            fp = SelectionPatternHandler.build_confirmation_fingerprint(
                request,
                element_info=element_info,
                request_id=str(req_id_for_fp) if req_id_for_fp else None,
            )
        elif request.operation_type == "activate_menu_item":
            from core.uia_engine import MenuPatternHandler

            fp = MenuPatternHandler.build_confirmation_fingerprint(
                request,
                element_info=element_info,
                request_id=str(req_id_for_fp) if req_id_for_fp else None,
            )
        else:
            fp = compute_uia_operation_fingerprint(
                action=request.operation_type,
                resolved_element=elem_obj,
                locator=legacy_loc,
                value=val_str,
                request_id=str(req_id_for_fp) if req_id_for_fp else None,
            )

        # Custom validator hook (used by UIASkill for legacy + request-id bound fingerprints)
        if confirmation_validator is not None:
            verdict = confirmation_validator(element_info, request)
            if not verdict.get("authorized"):
                return (
                    False,
                    UIAOperationStatus(verdict.get("status", UIAOperationStatus.CONFIRMATION_REQUIRED.value)),
                    str(verdict.get("reason", "Confirmation required")),
                    str(verdict.get("fingerprint", fp)),
                )
            return True, UIAOperationStatus.SUCCESS, "", str(verdict.get("fingerprint", fp))

        if auth_context is None:
            return (
                False,
                UIAOperationStatus.CONFIRMATION_REQUIRED,
                "Consequential UIA operation requires durable AuthContext confirmation",
                fp,
            )

        if auth_context.operation_fingerprint and not hmac.compare_digest(
            auth_context.operation_fingerprint, fp
        ):
            if audit_logger is not None:
                try:
                    audit_logger.log_auth_denied(
                        action=request.operation_type,
                        reason="fingerprint_mismatch_at_prepared",
                        token_value=auth_context.confirmation_token or auth_context.binding_id,
                        fingerprint=fp,
                        process_id=elem_obj.process_id,
                        hwnd=elem_obj.hwnd,
                    )
                except Exception:
                    pass
            return (
                False,
                UIAOperationStatus.CONFIRMATION_REQUIRED,
                "Operation fingerprint mismatch against resolved element",
                fp,
            )

        # Validate & consume durable confirmation token if confirmation_store provided
        if confirmation_store is not None:
            tok = auth_context.confirmation_token or auth_context.binding_id
            if not tok:
                return (
                    False,
                    UIAOperationStatus.CONFIRMATION_REQUIRED,
                    "Missing confirmation_token in AuthContext",
                    fp,
                )
            consume_fn = getattr(confirmation_store, "consume", None)
            if callable(consume_fn):
                from core.durable_confirmation_store import ConsumeOutcome

                if auth_context.plan_id and auth_context.step_id:
                    outcome = confirmation_store.consume(
                        binding_id=str(tok),
                        plan_id=str(auth_context.plan_id),
                        step_id=str(auth_context.step_id),
                        operation_fingerprint=fp,
                    )
                    if outcome != ConsumeOutcome.CONSUMED:
                        if audit_logger is not None:
                            try:
                                audit_logger.log_auth_denied(
                                    action=request.operation_type,
                                    reason=f"durable_confirmation_rejected:{outcome.value}",
                                    token_value=str(tok),
                                    fingerprint=fp,
                                    process_id=elem_obj.process_id,
                                    hwnd=elem_obj.hwnd,
                                )
                            except Exception:
                                pass
                        return (
                            False,
                            UIAOperationStatus.CONFIRMATION_REQUIRED,
                            f"Durable confirmation rejected: {outcome.value}",
                            fp,
                        )
                else:
                    co_vars = getattr(getattr(consume_fn, "__code__", None), "co_varnames", ())
                    if "binding_id" in co_vars and "operation_fingerprint" in co_vars:
                        return (
                            False,
                            UIAOperationStatus.CONFIRMATION_REQUIRED,
                            "Durable confirmation token missing plan_id or step_id",
                            fp,
                        )
                    consumed = (
                        consume_fn(tok, expected_fingerprint=fp)
                        if "expected_fingerprint" in co_vars
                        else consume_fn(tok)
                    )
                    if not consumed:
                        return (
                            False,
                            UIAOperationStatus.CONFIRMATION_REQUIRED,
                            "Durable confirmation token rejected or already consumed",
                            fp,
                        )
        if audit_logger is not None:
            try:
                audit_logger.log_auth_granted(
                    action=request.operation_type,
                    token_value=auth_context.confirmation_token,
                    fingerprint=fp,
                    process_id=elem_obj.process_id,
                    hwnd=elem_obj.hwnd,
                )
            except Exception:
                pass
        return True, UIAOperationStatus.SUCCESS, "", fp
