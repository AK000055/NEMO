"""
core/uia_worker_protocol.py
===========================
NEMO Phase 27B.1 (M2) — Framed JSON IPC protocol for the UIA Worker Process.

Framing:
  4-byte big-endian unsigned integer length + UTF-8 JSON payload.
  Max frame size: 1 MiB (1,048,576 bytes).

Security properties:
  - Strict protocol version validation ("27b1").
  - Explicit MessageType allowlist.
  - Rejects oversized frames before allocation / parsing.
  - Rejects forbidden parent-only governance keys if present in IPC frames.
"""

from __future__ import annotations

import json
import struct
import sys
import uuid
from enum import Enum
from typing import Any, Dict, Optional

PROTOCOL_VERSION: str = "27b1"
MAX_FRAME_SIZE: int = 1024 * 1024  # 1 MiB
_HEADER_STRUCT = struct.Struct(">I")

_FORBIDDEN_IPC_KEYS = frozenset({
    "auth_context",
    "confirmation_token",
    "confirmation_store",
    "durable_confirmation_store",
    "cancellation_token",
    "emergency_stop",
    "audit_log",
    "skill_context",
})


class ProtocolError(ValueError):
    """Raised when an IPC frame violates framing, size, or schema constraints."""


class MessageType(str, Enum):
    HANDSHAKE = "HANDSHAKE"
    HANDSHAKE_ACK = "HANDSHAKE_ACK"
    EXECUTE = "EXECUTE"
    PREPARED = "PREPARED"
    MUTATION_PERMIT = "MUTATION_PERMIT"
    RESULT = "RESULT"
    HEARTBEAT = "HEARTBEAT"
    HEARTBEAT_ACK = "HEARTBEAT_ACK"
    CANCEL = "CANCEL"
    SHUTDOWN = "SHUTDOWN"
    ERROR = "ERROR"


def _assert_no_forbidden_keys(obj: Any, path: str = "") -> None:
    if isinstance(obj, dict):
        for key, val in obj.items():
            k_low = str(key).lower()
            if k_low in _FORBIDDEN_IPC_KEYS:
                raise ProtocolError(
                    f"Forbidden parent-governance key '{key}' in IPC frame at '{path or 'root'}'"
                )
            _assert_no_forbidden_keys(val, f"{path}.{key}" if path else str(key))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_forbidden_keys(item, f"{path}[{idx}]")


def build_message(
    msg_type: MessageType,
    payload: Optional[Dict[str, Any]] = None,
    msg_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Construct a validated protocol envelope dictionary."""
    if not isinstance(msg_type, MessageType):
        msg_type = MessageType(str(msg_type))
    body = dict(payload or {})
    _assert_no_forbidden_keys(body)
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": msg_type.value,
        "msg_id": msg_id or str(uuid.uuid4()),
        "payload": body,
    }


def encode_frame(
    msg_type: MessageType,
    payload: Optional[Dict[str, Any]] = None,
    msg_id: Optional[str] = None,
) -> bytes:
    """Encode a protocol message into a 4-byte length-prefixed UTF-8 JSON frame."""
    envelope = build_message(msg_type=msg_type, payload=payload, msg_id=msg_id)
    raw = json.dumps(envelope, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_FRAME_SIZE:
        raise ProtocolError(f"Frame payload exceeds MAX_FRAME_SIZE ({len(raw)} > {MAX_FRAME_SIZE})")
    return _HEADER_STRUCT.pack(len(raw)) + raw


def decode_frame(raw_payload: bytes) -> Dict[str, Any]:
    """Decode and validate a UTF-8 JSON frame body (without the 4-byte length prefix)."""
    if not isinstance(raw_payload, (bytes, bytearray)):
        raise ProtocolError("Frame payload must be bytes")
    if len(raw_payload) == 0:
        raise ProtocolError("Empty IPC frame")
    if len(raw_payload) > MAX_FRAME_SIZE:
        raise ProtocolError(
            f"Frame size {len(raw_payload)} exceeds MAX_FRAME_SIZE ({MAX_FRAME_SIZE})"
        )
    try:
        obj = json.loads(raw_payload.decode("utf-8"))
    except Exception as exc:
        raise ProtocolError(f"Malformed JSON IPC frame: {exc}") from exc

    if not isinstance(obj, dict):
        raise ProtocolError("IPC frame must decode to a JSON object")

    if obj.get("protocol_version") != PROTOCOL_VERSION:
        raise ProtocolError(
            f"Unsupported protocol_version {obj.get('protocol_version')!r}; expected {PROTOCOL_VERSION!r}"
        )

    raw_type = obj.get("type")
    try:
        MessageType(str(raw_type))
    except ValueError as exc:
        raise ProtocolError(f"Unknown IPC message type: {raw_type!r}") from exc

    if not isinstance(obj.get("msg_id"), str) or not obj["msg_id"].strip():
        raise ProtocolError("IPC frame missing non-empty string msg_id")

    payload = obj.get("payload")
    if not isinstance(payload, dict):
        raise ProtocolError("IPC frame payload must be a JSON object")

    _assert_no_forbidden_keys(payload)
    return obj


# ---------------------------------------------------------------------------
# Win32 Overlapped Pipe Framed I/O (bounded deadline, cancel-safe)
# ---------------------------------------------------------------------------

def _read_exact_overlapped(
    pipe_handle: int,
    nbytes: int,
    timeout_ms: Optional[int],
    abort_event: Optional[int] = None,
) -> bytes:
    """Read exactly `nbytes` from a Win32 pipe opened with FILE_FLAG_OVERLAPPED."""
    import ctypes
    from ctypes import wintypes
    import win32api
    import win32event
    import win32file
    import pywintypes

    if nbytes < 0 or nbytes > MAX_FRAME_SIZE:
        raise ProtocolError(f"Invalid read size {nbytes}")
    if nbytes == 0:
        return b""

    kernel32 = ctypes.windll.kernel32
    chunks = bytearray()
    remaining = nbytes
    import time
    deadline = None if timeout_ms is None else (time.monotonic() + max(0, timeout_ms) / 1000.0)

    while remaining > 0:
        ov = pywintypes.OVERLAPPED()
        ev_h = win32event.CreateEvent(None, True, False, None).Detach()
        ov.hEvent = ev_h
        try:
            hr, buf = win32file.ReadFile(pipe_handle, remaining, ov)
            # hr == 0 -> completed synchronously, or ERROR_IO_PENDING (997)
            if hr == 997:
                wait_handles = [ev_h]
                if abort_event is not None:
                    wait_handles.append(abort_event)

                if deadline is None:
                    wait_ms = win32event.INFINITE
                else:
                    rem_s = deadline - time.monotonic()
                    if rem_s <= 0:
                        kernel32.CancelIoEx(wintypes.HANDLE(int(pipe_handle)), None)
                        raise TimeoutError("Timed out reading IPC frame from pipe")
                    wait_ms = max(1, int(rem_s * 1000))

                rc = win32event.WaitForMultipleObjects(wait_handles, False, wait_ms)
                if rc == win32event.WAIT_TIMEOUT:
                    kernel32.CancelIoEx(wintypes.HANDLE(int(pipe_handle)), None)
                    raise TimeoutError("Timed out reading IPC frame from pipe")
                if abort_event is not None and rc == win32event.WAIT_OBJECT_0 + 1:
                    kernel32.CancelIoEx(wintypes.HANDLE(int(pipe_handle)), None)
                    raise InterruptedError("IPC pipe read aborted")

                n_read = win32file.GetOverlappedResult(pipe_handle, ov, True)
                data = bytes(buf[:n_read])
            else:
                # Synchronous completion on overlapped handle
                data = bytes(buf)

            if not data:
                raise EOFError("Named pipe closed by peer")
            chunks.extend(data)
            remaining -= len(data)
        except pywintypes.error as exc:
            winerr = exc.winerror
            if winerr in (109, 232, 233, 6):  # ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED, INVALID_HANDLE
                raise EOFError(f"Named pipe disconnected (winerror={winerr})") from exc
            if winerr == 995:  # ERROR_OPERATION_ABORTED
                raise InterruptedError("IPC pipe read aborted") from exc
            raise OSError(f"Pipe ReadFile failed: {exc}") from exc
        finally:
            try:
                win32api.CloseHandle(ev_h)
            except Exception:
                pass

    return bytes(chunks)


def _write_all_overlapped(
    pipe_handle: int,
    data: bytes,
    timeout_ms: Optional[int] = 5000,
) -> None:
    """Write all bytes to a Win32 pipe opened with FILE_FLAG_OVERLAPPED."""
    import ctypes
    from ctypes import wintypes
    import win32api
    import win32event
    import win32file
    import pywintypes

    kernel32 = ctypes.windll.kernel32
    view = memoryview(data)
    offset = 0
    import time
    deadline = None if timeout_ms is None else (time.monotonic() + max(0, timeout_ms) / 1000.0)

    while offset < len(data):
        ov = pywintypes.OVERLAPPED()
        ev_h = win32event.CreateEvent(None, True, False, None).Detach()
        ov.hEvent = ev_h
        try:
            hr, written = win32file.WriteFile(pipe_handle, bytes(view[offset:]), ov)
            if hr == 997:
                if deadline is None:
                    wait_ms = win32event.INFINITE
                else:
                    rem_s = deadline - time.monotonic()
                    if rem_s <= 0:
                        kernel32.CancelIoEx(wintypes.HANDLE(int(pipe_handle)), None)
                        raise TimeoutError("Timed out writing IPC frame to pipe")
                    wait_ms = max(1, int(rem_s * 1000))
                rc = win32event.WaitForSingleObject(ev_h, wait_ms)
                if rc == win32event.WAIT_TIMEOUT:
                    kernel32.CancelIoEx(wintypes.HANDLE(int(pipe_handle)), None)
                    raise TimeoutError("Timed out writing IPC frame to pipe")
                written = win32file.GetOverlappedResult(pipe_handle, ov, True)
            if written <= 0:
                raise EOFError("Named pipe write returned 0 bytes")
            offset += written
        except pywintypes.error as exc:
            winerr = exc.winerror
            if winerr in (109, 232, 233, 6):
                raise EOFError(f"Named pipe disconnected on write (winerror={winerr})") from exc
            raise OSError(f"Pipe WriteFile failed: {exc}") from exc
        finally:
            try:
                win32api.CloseHandle(ev_h)
            except Exception:
                pass


def write_pipe_frame(
    pipe_handle: int,
    msg_type: MessageType,
    payload: Optional[Dict[str, Any]] = None,
    msg_id: Optional[str] = None,
    timeout_ms: Optional[int] = 5000,
) -> str:
    """Encode and write a framed message to an overlapped Win32 pipe handle. Returns msg_id."""
    if sys.platform != "win32":
        raise RuntimeError("Named pipe I/O is Windows-only")
    envelope = build_message(msg_type=msg_type, payload=payload, msg_id=msg_id)
    raw = json.dumps(envelope, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_FRAME_SIZE:
        raise ProtocolError(f"Frame payload exceeds MAX_FRAME_SIZE ({len(raw)} > {MAX_FRAME_SIZE})")
    frame = _HEADER_STRUCT.pack(len(raw)) + raw
    _write_all_overlapped(pipe_handle, frame, timeout_ms=timeout_ms)
    return str(envelope["msg_id"])


def read_pipe_frame(
    pipe_handle: int,
    timeout_ms: Optional[int] = None,
    abort_event: Optional[int] = None,
) -> Dict[str, Any]:
    """Read and validate one framed message from an overlapped Win32 pipe handle."""
    if sys.platform != "win32":
        raise RuntimeError("Named pipe I/O is Windows-only")
    import time

    t0 = time.monotonic()
    header = _read_exact_overlapped(pipe_handle, _HEADER_STRUCT.size, timeout_ms, abort_event=abort_event)
    (length,) = _HEADER_STRUCT.unpack(header)
    if length == 0 or length > MAX_FRAME_SIZE:
        raise ProtocolError(f"Invalid incoming frame length {length} (max {MAX_FRAME_SIZE})")

    rem_ms: Optional[int] = None
    if timeout_ms is not None:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        rem_ms = max(1, int(timeout_ms) - elapsed_ms)

    body = _read_exact_overlapped(pipe_handle, length, rem_ms, abort_event=abort_event)
    return decode_frame(body)
