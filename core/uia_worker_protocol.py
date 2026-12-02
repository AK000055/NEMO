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

# core.uia_contracts only imports stdlib modules, so importing UIALocator here
# introduces no circular dependency while keeping EXECUTE frame validation strict.
from core.uia_contracts import UIALocator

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

PHASE27B1_IPC_OPERATIONS = frozenset({
    "discover_windows",
    "inspect_window",
    "inspect_element",
    "set_focus",
    "invoke_element",
    "set_value",
})

SCROLL_IPC_OPERATIONS = frozenset({
    "scroll_vertical",
    "scroll_horizontal",
    "set_scroll_percent",
    "scroll_into_view",
    "get_scroll_state",
})

EXPAND_COLLAPSE_IPC_OPERATIONS = frozenset({
    "expand",
    "collapse",
    "toggle_expand",
    "get_expand_state",
})

TOGGLE_IPC_OPERATIONS = frozenset({
    "set_toggle_state",
    "toggle",
    "get_toggle_state",
})

VIRTUALIZED_IPC_OPERATIONS = frozenset({
    "find_virtualized_item",
    "realize_virtualized_item",
})

SELECTION_IPC_OPERATIONS = frozenset({
    "get_selection",
    "get_selection_capabilities",
    "select_item",
    "add_to_selection",
    "remove_from_selection",
    "select_combobox_item",
})

MENU_IPC_OPERATIONS = frozenset({
    "find_menu_items",
    "navigate_menu_path",
    "activate_menu_item",
})

ALLOWED_IPC_OPERATIONS = (
    PHASE27B1_IPC_OPERATIONS
    | SCROLL_IPC_OPERATIONS
    | EXPAND_COLLAPSE_IPC_OPERATIONS
    | TOGGLE_IPC_OPERATIONS
    | VIRTUALIZED_IPC_OPERATIONS
    | SELECTION_IPC_OPERATIONS
    | MENU_IPC_OPERATIONS
)

_VALID_SCROLL_AMOUNT_NAMES = frozenset({
    "large_decrement",
    "small_decrement",
    "no_amount",
    "no_change",
    "large_increment",
    "small_increment",
    "largedecrement",
    "smalldecrement",
    "noamount",
    "nochange",
    "largeincrement",
    "smallincrement",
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


def _validate_scroll_percent_arg(val: Any, name: str) -> None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ProtocolError(f"Invalid {name} type: {type(val).__name__}")
    fval = float(val)
    if fval != -1.0 and not (0.0 <= fval <= 100.0):
        raise ProtocolError(f"Invalid {name}={fval}: must be 0.0..100.0 or -1.0 (NoScroll)")


def validate_execute_payload(payload: Dict[str, Any]) -> None:
    """Validate EXECUTE frame schema for Phase 27B.1 and 27B.2 operations."""
    req = payload.get("request")
    if req is None:
        return
    if not isinstance(req, dict):
        raise ProtocolError("EXECUTE payload 'request' must be a JSON object")
    if "operation_type" not in req:
        return

    op = req.get("operation_type")
    if not isinstance(op, str) or op not in ALLOWED_IPC_OPERATIONS:
        raise ProtocolError(f"Operation {op!r} is not in ALLOWED_IPC_OPERATIONS")

    args = req.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ProtocolError("EXECUTE request 'arguments' must be a JSON object")

    if op == "set_scroll_percent":
        if "horizontal_percent" in args and args["horizontal_percent"] is not None:
            _validate_scroll_percent_arg(args["horizontal_percent"], "horizontal_percent")
        if "vertical_percent" in args and args["vertical_percent"] is not None:
            _validate_scroll_percent_arg(args["vertical_percent"], "vertical_percent")
    elif op in ("scroll_vertical", "scroll_horizontal"):
        if "amount" in args and args["amount"] is not None:
            amt = args["amount"]
            if isinstance(amt, bool):
                raise ProtocolError("scroll amount cannot be bool")
            if isinstance(amt, int):
                if amt not in (0, 1, 2, 3, 4):
                    raise ProtocolError(f"Invalid ScrollAmount int: {amt}")
            elif isinstance(amt, str):
                if amt.strip().lower() not in _VALID_SCROLL_AMOUNT_NAMES:
                    raise ProtocolError(f"Invalid ScrollAmount name: {amt!r}")
            else:
                raise ProtocolError(f"Invalid ScrollAmount type: {type(amt).__name__}")
        if "steps" in args and args["steps"] is not None:
            st = args["steps"]
            if isinstance(st, bool) or not isinstance(st, int) or not (1 <= st <= 20):
                raise ProtocolError(f"Invalid scroll steps: {st!r} (must be 1..20)")
    elif op == "set_toggle_state":
        if "desired_state" not in args:
            raise ProtocolError("set_toggle_state requires 'desired_state' in arguments")
        ds = args["desired_state"]
        if isinstance(ds, bool):
            raise ProtocolError("desired_state cannot be bool; use ToggleState int 0/1/2")
        if isinstance(ds, int):
            if ds not in (0, 1, 2):
                raise ProtocolError(f"Invalid desired_state {ds}; expected 0, 1, or 2")
        elif isinstance(ds, str):
            if ds.strip().lower() not in ("off", "on", "indeterminate"):
                raise ProtocolError(f"Invalid desired_state {ds!r}")
        else:
            raise ProtocolError(f"Invalid desired_state type: {type(ds).__name__}")
    elif op in VIRTUALIZED_IPC_OPERATIONS:
        if "max_items" in args and args["max_items"] is not None:
            mi = args["max_items"]
            if isinstance(mi, bool) or not isinstance(mi, int) or not (1 <= mi <= 200):
                raise ProtocolError(f"Invalid max_items: {mi!r} (must be 1..200)")
        if "realize" in args and args["realize"] is not None:
            if not isinstance(args["realize"], bool):
                raise ProtocolError("find_virtualized_item 'realize' must be bool")
        if "index" in args and args["index"] is not None:
            ix = args["index"]
            if isinstance(ix, bool) or not isinstance(ix, int) or ix < 0:
                raise ProtocolError(f"Invalid virtualized index: {ix!r}")
    elif op in SELECTION_IPC_OPERATIONS:
        if "index" in args and args["index"] is not None:
            ix = args["index"]
            if isinstance(ix, bool) or not isinstance(ix, int) or ix < 0:
                raise ProtocolError(f"Invalid selection index: {ix!r}")
        if "max_items" in args and args["max_items"] is not None:
            mi = args["max_items"]
            if isinstance(mi, bool) or not isinstance(mi, int) or not (1 <= mi <= 200):
                raise ProtocolError(f"Invalid selection max_items: {mi!r}")
        for _bkey in ("collapse_after", "realize_if_virtualized"):
            if _bkey in args and args[_bkey] is not None and not isinstance(args[_bkey], bool):
                raise ProtocolError(f"Selection '{_bkey}' must be bool")
        for _skey in ("item_name", "target_name", "target_automation_id"):
            if _skey in args and args[_skey] is not None and not isinstance(args[_skey], str):
                raise ProtocolError(f"Selection '{_skey}' must be string")
    elif op in MENU_IPC_OPERATIONS:
        if "menu_path" in args and args["menu_path"] is not None:
            mp = args["menu_path"]
            if not isinstance(mp, list) or not (1 <= len(mp) <= 6):
                raise ProtocolError("menu_path must be a non-empty list of 1..6 segments")
            for seg in mp:
                if not isinstance(seg, str) or not seg.strip() or len(seg) > 256:
                    raise ProtocolError(f"Invalid menu_path segment: {seg!r}")
        if "max_items" in args and args["max_items"] is not None:
            mi = args["max_items"]
            if isinstance(mi, bool) or not isinstance(mi, int) or not (1 <= mi <= 200):
                raise ProtocolError(f"Invalid menu max_items: {mi!r}")
        if "max_depth" in args and args["max_depth"] is not None:
            md = args["max_depth"]
            if isinstance(md, bool) or not isinstance(md, int) or not (1 <= md <= 6):
                raise ProtocolError(f"Invalid menu max_depth: {md!r}")
        if "collapse_after" in args and args["collapse_after"] is not None:
            if not isinstance(args["collapse_after"], bool):
                raise ProtocolError("Menu 'collapse_after' must be bool")
        if "index" in args and args["index"] is not None:
            ix = args["index"]
            if isinstance(ix, bool) or not isinstance(ix, int) or ix < 0:
                raise ProtocolError(f"Invalid menu index: {ix!r}")
        if "root_locator" in args and args["root_locator"] is not None:
            rl = args["root_locator"]
            if not isinstance(rl, dict):
                raise ProtocolError("Menu 'root_locator' must be a dict")
            try:
                root_loc = UIALocator.from_dict(rl)
            except Exception as exc:
                raise ProtocolError(f"Invalid menu 'root_locator': {exc}") from exc
            raw_loc = req.get("locator")
            if isinstance(raw_loc, dict):
                try:
                    req_loc = UIALocator.from_dict(raw_loc)
                except Exception as exc:
                    raise ProtocolError(f"Invalid menu request 'locator': {exc}") from exc
                if req_loc.hwnd is not None and root_loc.hwnd is not None and req_loc.hwnd != root_loc.hwnd:
                    raise ProtocolError("Menu 'root_locator' hwnd mismatch against request locator")
                if req_loc.pid is not None and root_loc.pid is not None and req_loc.pid != root_loc.pid:
                    raise ProtocolError("Menu 'root_locator' pid mismatch against request locator")
                if (
                    req_loc.process_name
                    and root_loc.process_name
                    and req_loc.process_name.lower() != root_loc.process_name.lower()
                ):
                    raise ProtocolError("Menu 'root_locator' process_name mismatch against request locator")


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
    if msg_type == MessageType.EXECUTE:
        validate_execute_payload(body)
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
    if MessageType(str(raw_type)) == MessageType.EXECUTE:
        validate_execute_payload(payload)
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
