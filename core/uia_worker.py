"""
core/uia_worker.py
==================
NEMO Phase 27B.1 (M2) — Dedicated, untrusted MTA COM Worker Process.

Entrypoint:
  python -m core.uia_worker --bootstrap-handle <int>

Architecture & Security:
  - Runs as a separate process under a Win32 Job Object (kill-on-close, 256 MB cap).
  - Validates interactive session (>= 1), WinSta0\\Default desktop, and non-SYSTEM
    integrity level BEFORE initializing COM or connecting to IPC (fails closed).
  - Receives pipe name, EmergencyStop event name, parent PID, and 32-byte nonce via
    an inherited anonymous pipe handle (never environment variables or CLI args).
  - Opens EmergencyStop and per-op Cancellation Win32 Named Events READ-ONLY
    (`EVENT_SYNCHRONIZE`) so it can observe signals without tampering.
  - Dedicated MTA COM thread (`CoInitializeEx(None, COINIT_MULTITHREADED)`) owns
    `IUIAutomation` and executes single-walk resolution, UIACapabilityProbe,
    strict password bans, two-phase `PREPARED -> MUTATION_PERMIT` gating, and
    post-operation state verification.
  - Pipe/control thread stays decoupled from COM so `HEARTBEAT`, `CANCEL`, and
    `SHUTDOWN` remain responsive even if a target application hangs COM.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import POINTER, Structure, byref, c_double, c_int, c_long, c_ubyte, c_ulong, c_void_p, c_wchar_p, create_unicode_buffer, wintypes
import hashlib
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Ensure repo root is importable when invoked as `python -m core.uia_worker`
_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core import uia_com_defs as com_defs
from core.uia_adapter import (
    MAX_ELEMENTS,
    MAX_PROPERTY_LENGTH,
    MAX_TREE_DEPTH,
    MAX_WINDOWS_TO_DISCOVER,
    UIA_CONTROL_TYPE_NAMES,
)
from core.uia_contracts import (
    UIALocator,
    UIAOperationRequest,
    UIAOperationStatus,
    UIAPatternType,
    select_unique_match,
)
from core.uia_worker_protocol import (
    MessageType,
    ProtocolError,
    read_pipe_frame,
    write_pipe_frame,
)

# Exit codes for fail-closed environment checks
EXIT_OK = 0
EXIT_BOOTSTRAP_ERROR = 10
EXIT_SESSION_ZERO_DENIED = 11
EXIT_DESKTOP_DENIED = 12
EXIT_SYSTEM_INTEGRITY_DENIED = 13
EXIT_PIPE_AUTH_FAILED = 14
EXIT_COM_INIT_FAILED = 15

EVENT_SYNCHRONIZE = 0x00100000
SECURITY_MANDATORY_SYSTEM_RID = 0x00004000
TOKEN_QUERY = 0x0008
TokenIntegrityLevel = 25


# ---------------------------------------------------------------------------
# Startup Environment Security Checks (Fail Closed)
# ---------------------------------------------------------------------------

def get_current_session_id() -> int:
    """Return Windows Terminal Services session ID for the current process."""
    if sys.platform != "win32":
        return -1
    sid = wintypes.DWORD(0)
    ok = ctypes.windll.kernel32.ProcessIdToSessionId(
        ctypes.windll.kernel32.GetCurrentProcessId(), byref(sid)
    )
    if not ok:
        raise OSError(f"ProcessIdToSessionId failed: {ctypes.GetLastError()}")
    return int(sid.value)


def get_current_winsta_and_desktop() -> Tuple[str, str]:
    """Return (window_station_name, desktop_name) for the current process/thread."""
    if sys.platform != "win32":
        return ("", "")
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    user32.GetThreadDesktop.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE, c_int, c_void_p, wintypes.DWORD, POINTER(wintypes.DWORD)
    ]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL

    def _obj_name(handle: int) -> str:
        if not handle:
            return ""
        buf = create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        # UOI_NAME = 2
        if user32.GetUserObjectInformationW(handle, 2, buf, ctypes.sizeof(buf), byref(needed)):
            return str(buf.value)
        return ""

    hwinsta = user32.GetProcessWindowStation()
    hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
    return (_obj_name(hwinsta), _obj_name(hdesk))


def get_current_integrity_rid() -> int:
    """Return Windows mandatory integrity level RID (e.g. 0x2000 Medium, 0x3000 High, 0x4000 System)."""
    if sys.platform != "win32":
        return 0
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, c_int, c_void_p, wintypes.DWORD, POINTER(wintypes.DWORD)
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL

    h_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, byref(h_token)):
        raise OSError(f"OpenProcessToken failed: {ctypes.GetLastError()}")

    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(h_token, TokenIntegrityLevel, None, 0, byref(needed))
        if needed.value == 0:
            raise OSError(f"GetTokenInformation size failed: {ctypes.GetLastError()}")

        buf = (c_ubyte * needed.value)()
        if not advapi32.GetTokenInformation(h_token, TokenIntegrityLevel, buf, needed.value, byref(needed)):
            raise OSError(f"GetTokenInformation failed: {ctypes.GetLastError()}")

        class _SID_AND_ATTRIBUTES(Structure):
            _fields_ = [("Sid", c_void_p), ("Attributes", wintypes.DWORD)]

        class _TOKEN_MANDATORY_LABEL(Structure):
            _fields_ = [("Label", _SID_AND_ATTRIBUTES)]

        tml = _TOKEN_MANDATORY_LABEL.from_buffer(buf)
        advapi32.GetSidSubAuthorityCount.argtypes = [c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = POINTER(c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [c_void_p, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = POINTER(wintypes.DWORD)

        count_ptr = advapi32.GetSidSubAuthorityCount(tml.Label.Sid)
        count = int(count_ptr.contents.value)
        if count <= 0:
            return 0
        rid_ptr = advapi32.GetSidSubAuthority(tml.Label.Sid, count - 1)
        return int(rid_ptr.contents.value)
    finally:
        kernel32.CloseHandle(h_token)


_DENIED_DESKTOPS = frozenset({"", "winlogon", "screen-saver", "disconnect"})


def validate_worker_environment(
    *,
    session_id: Optional[int] = None,
    winsta_desktop: Optional[Tuple[str, str]] = None,
    integrity_rid: Optional[int] = None,
    expected_desktop: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Validate worker process environment and fail closed on unsafe context.
    Raises RuntimeError with exit_code attribute if validation fails.
    """
    sid = get_current_session_id() if session_id is None else int(session_id)
    if sid < 1:
        err = RuntimeError(f"Session 0 / non-interactive session denied (session_id={sid})")
        setattr(err, "exit_code", EXIT_SESSION_ZERO_DENIED)
        raise err

    winsta, desktop = get_current_winsta_and_desktop() if winsta_desktop is None else winsta_desktop
    d_low = desktop.lower()
    if winsta.lower() != "winsta0" or d_low in _DENIED_DESKTOPS:
        err = RuntimeError(
            f"Unsupported WindowStation/Desktop '{winsta}\\{desktop}'; denied interactive/secure boundary"
        )
        setattr(err, "exit_code", EXIT_DESKTOP_DENIED)
        raise err

    allowed_desktops = {"default"}
    if expected_desktop:
        allowed_desktops.add(expected_desktop.lower())
    if d_low not in allowed_desktops:
        err = RuntimeError(
            f"Unsupported WindowStation/Desktop '{winsta}\\{desktop}'; expected {sorted(allowed_desktops)}"
        )
        setattr(err, "exit_code", EXIT_DESKTOP_DENIED)
        raise err

    rid = get_current_integrity_rid() if integrity_rid is None else int(integrity_rid)
    if rid >= SECURITY_MANDATORY_SYSTEM_RID:
        err = RuntimeError(f"SYSTEM integrity level denied (rid={hex(rid)})")
        setattr(err, "exit_code", EXIT_SYSTEM_INTEGRITY_DENIED)
        raise err

    return {
        "session_id": sid,
        "window_station": winsta,
        "desktop": desktop,
        "integrity_rid": rid,
    }


def _is_secure_desktop_window(hwnd: int, title: str, class_name: str, process_name: str) -> bool:
    """Reject secure desktop / UAC / Winlogon / lock screen targets."""
    low_title = (title or "").lower()
    low_cls = (class_name or "").lower()
    low_proc = (process_name or "").lower()
    if any(t in low_proc for t in ("consent.exe", "winlogon.exe", "logonui.exe")):
        return True
    if any(t in low_cls for t in ("credential dialog", "uac")):
        return True
    if "user account control" in low_title:
        return True
    return False


def _is_password_element(
    control_type_str: str,
    name: str,
    class_name: str,
    automation_id: str,
    is_password_flag: bool,
) -> bool:
    if is_password_flag:
        return True
    if control_type_str == "PasswordEdit":
        return True
    combined = f"{name} {class_name} {automation_id}".lower()
    return any(term in combined for term in ("password", "passwd", "pin"))


def _is_password_info(info: Mapping[str, Any]) -> bool:
    return _is_password_element(
        str(info.get("control_type") or ""),
        str(info.get("name") or ""),
        str(info.get("class_name") or ""),
        str(info.get("automation_id") or ""),
        bool(info.get("is_password", False)),
    )


# ---------------------------------------------------------------------------
# Worker COM Executor (MTA thread only)
# ---------------------------------------------------------------------------

class _MTACOMExecutor:
    """Executes single-walk UIA resolution, probing, pattern execution, and verification on MTA."""

    def __init__(self, estop_event_handle: Optional[int] = None) -> None:
        self._estop_handle = estop_event_handle
        self._p_uia: Optional[c_void_p] = None
        self._probe = com_defs.UIACapabilityProbe()

    def init_com(self) -> None:
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.restype = c_long
        hr = ole32.CoInitializeEx(None, com_defs.COINIT_MULTITHREADED)
        if hr not in (0, 1, com_defs.RPC_E_CHANGED_MODE, -2147417850):
            raise RuntimeError(f"CoInitializeEx(MTA) failed: hr={hex(hr & 0xFFFFFFFF)}")

        p_uia = c_void_p()
        ole32.CoCreateInstance.restype = c_long
        hr = ole32.CoCreateInstance(
            byref(com_defs.CLSID_CUIAutomation),
            None,
            com_defs.CLSCTX_INPROC_SERVER,
            byref(com_defs.IID_IUIAutomation),
            byref(p_uia),
        )
        if com_defs.hr_failed(hr) or not p_uia.value:
            raise RuntimeError(f"CoCreateInstance(CUIAutomation) failed: hr={hex(hr & 0xFFFFFFFF)}")
        self._p_uia = p_uia

    def uninit_com(self) -> None:
        if self._p_uia is not None:
            com_defs.release_com(self._p_uia)
            self._p_uia = None
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass

    def _ensure_automation(self) -> Tuple[c_void_p, c_void_p]:
        """Ensure COM MTA UIAutomation instance and return `(p_uia, p_walker)`; caller must Release `p_walker`."""
        if self._p_uia is None:
            self.init_com()
        assert self._p_uia is not None
        uia_vtbl = ctypes.cast(self._p_uia, POINTER(POINTER(c_void_p))).contents
        get_walker = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.get_ControlViewWalker]
        )
        p_walker = c_void_p()
        hr_w = get_walker(self._p_uia, byref(p_walker))
        if com_defs.hr_failed(hr_w) or not p_walker.value:
            raise RuntimeError(f"get_ControlViewWalker failed: hr={hex(com_defs.hr_to_uint32(hr_w))}")
        return self._p_uia, p_walker

    @staticmethod
    def is_event_signalled(handle: Optional[int]) -> bool:
        if not handle:
            return False
        rc = ctypes.windll.kernel32.WaitForSingleObject(wintypes.HANDLE(int(handle)), 0)
        return rc == 0  # WAIT_OBJECT_0

    def check_abort(self, cancel_handle: Optional[int], cancel_flag: Optional[threading.Event]) -> Optional[Tuple[UIAOperationStatus, str]]:
        if self.is_event_signalled(self._estop_handle):
            return (UIAOperationStatus.EMERGENCY_STOP, "EmergencyStop named event signalled")
        if self.is_event_signalled(cancel_handle) or (cancel_flag is not None and cancel_flag.is_set()):
            return (UIAOperationStatus.CANCELLED, "Cancellation signalled")
        return None

    def get_process_name(self, hwnd: int) -> str:
        try:
            import win32process
            import psutil

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == 0:
                return "System"
            return psutil.Process(pid).name()
        except Exception:
            return "unknown"

    def discover_windows(
        self,
        max_count: int = MAX_WINDOWS_TO_DISCOVER,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[Tuple[UIAOperationStatus, str]]]:
        abort = self.check_abort(cancel_handle, cancel_flag)
        if abort:
            return None, abort

        import win32gui
        import win32process

        windows: List[Dict[str, Any]] = []
        seen = set()

        def _enum_cb(hwnd: int, _: Any) -> bool:
            if self.check_abort(cancel_handle, cancel_flag) is not None:
                return False
            if len(windows) >= max_count:
                return False
            if hwnd in seen:
                return True
            seen.add(hwnd)
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid == 0:
                    return True
                title = (win32gui.GetWindowText(hwnd) or "")[:MAX_PROPERTY_LENGTH]
                cls_name = (win32gui.GetClassName(hwnd) or "")[:MAX_PROPERTY_LENGTH]
                proc_name = self.get_process_name(hwnd)
                if _is_secure_desktop_window(hwnd, title, cls_name, proc_name):
                    return True
                if not title.strip() and cls_name in ("Default", "Progman"):
                    return True
                windows.append({
                    "hwnd": int(hwnd),
                    "process_id": int(pid),
                    "process_name": proc_name,
                    "window_title": title,
                    "class_name": cls_name,
                    "is_visible": True,
                    "is_enabled": bool(win32gui.IsWindowEnabled(hwnd)),
                    "automation_id": "",
                    "provenance": {"source": "uia_worker", "is_untrusted": True, "hwnd": int(hwnd)},
                })
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception:
            pass

        abort = self.check_abort(cancel_handle, cancel_flag)
        if abort:
            return None, abort
        return windows[:max_count], None

    def _read_locator_probe_info(
        self,
        p_elem: c_void_p,
        hwnd: int,
        depth: int,
        *,
        read_runtime_id: bool = False,
    ) -> Dict[str, Any]:
        """Lightweight locator-only COM read used during BFS before full pattern enrichment."""
        vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
        get_pid = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentProcessId]
        )
        get_ctype = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentControlType]
        )
        get_name = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentName]
        )
        get_autoid = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentAutomationId]
        )
        get_cls = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentClassName]
        )

        pid = c_int(0)
        hr_pid = get_pid(p_elem, byref(pid))
        if com_defs.is_stale_hresult(hr_pid):
            raise RuntimeError(f"STALE:{hex(hr_pid & 0xFFFFFFFF)}")

        ctype = c_int(0)
        get_ctype(p_elem, byref(ctype))
        ctype_str = UIA_CONTROL_TYPE_NAMES.get(ctype.value, f"Custom_{ctype.value}")
        name = com_defs.read_bstr_call(get_name, p_elem)[:MAX_PROPERTY_LENGTH]
        auto_id = com_defs.read_bstr_call(get_autoid, p_elem)[:MAX_PROPERTY_LENGTH]
        cls_name = com_defs.read_bstr_call(get_cls, p_elem)[:MAX_PROPERTY_LENGTH]

        runtime_id: List[int] = []
        if read_runtime_id:
            get_runtime_id = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
                vtbl[com_defs.IUIAutomationElementVtbl.GetRuntimeId]
            )
            psa_rid = c_void_p()
            hr_rid = get_runtime_id(p_elem, byref(psa_rid))
            if not com_defs.hr_failed(hr_rid) and psa_rid.value:
                runtime_id = com_defs.read_safearray_int32(psa_rid, destroy=True)

        return {
            "control_type": ctype_str,
            "control_type_id": int(ctype.value),
            "name": name,
            "automation_id": auto_id,
            "class_name": cls_name,
            "hwnd": int(hwnd),
            "process_id": int(pid.value),
            "depth": int(depth),
            "runtime_id": runtime_id,
        }

    def _read_element_info_and_runtime_id(
        self,
        p_elem: c_void_p,
        hwnd: int,
        depth: int,
    ) -> Dict[str, Any]:
        vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
        get_pid = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentProcessId]
        )
        get_ctype = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentControlType]
        )
        get_name = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentName]
        )
        get_enabled = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentIsEnabled]
        )
        get_autoid = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentAutomationId]
        )
        get_cls = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentClassName]
        )
        get_ispwd = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentIsPassword]
        )
        get_offscreen = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentIsOffscreen]
        )
        get_has_focus = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            vtbl[com_defs.IUIAutomationElementVtbl.get_CurrentHasKeyboardFocus]
        )
        get_runtime_id = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.GetRuntimeId]
        )

        pid = c_int(0)
        hr_pid = get_pid(p_elem, byref(pid))
        if com_defs.is_stale_hresult(hr_pid):
            raise RuntimeError(f"STALE:{hex(hr_pid & 0xFFFFFFFF)}")

        ctype = c_int(0)
        get_ctype(p_elem, byref(ctype))
        ctype_str = UIA_CONTROL_TYPE_NAMES.get(ctype.value, f"Custom_{ctype.value}")

        name = com_defs.read_bstr_call(get_name, p_elem)[:MAX_PROPERTY_LENGTH]
        auto_id = com_defs.read_bstr_call(get_autoid, p_elem)[:MAX_PROPERTY_LENGTH]
        cls_name = com_defs.read_bstr_call(get_cls, p_elem)[:MAX_PROPERTY_LENGTH]

        is_enabled = c_int(1)
        get_enabled(p_elem, byref(is_enabled))
        is_offscreen = c_int(0)
        get_offscreen(p_elem, byref(is_offscreen))
        is_pwd = c_int(0)
        get_ispwd(p_elem, byref(is_pwd))
        has_focus = c_int(0)
        get_has_focus(p_elem, byref(has_focus))

        is_password_val = _is_password_element(
            ctype_str, name, cls_name, auto_id, bool(is_pwd.value)
        )

        psa_rid = c_void_p()
        runtime_id: List[int] = []
        hr_rid = get_runtime_id(p_elem, byref(psa_rid))
        if not com_defs.hr_failed(hr_rid) and psa_rid.value:
            runtime_id = com_defs.read_safearray_int32(psa_rid, destroy=True)

        probed = self._probe.probe_patterns(
            p_elem,
            [
                UIAPatternType.INVOKE,
                UIAPatternType.VALUE,
                UIAPatternType.SCROLL,
                UIAPatternType.SCROLL_ITEM,
                UIAPatternType.EXPAND_COLLAPSE,
                UIAPatternType.TOGGLE,
                UIAPatternType.ITEM_CONTAINER,
                UIAPatternType.VIRTUALIZED_ITEM,
                UIAPatternType.SELECTION,
                UIAPatternType.SELECTION_ITEM,
            ],
            verify_qi=False,
        )
        patterns: List[str] = []
        if probed.get(UIAPatternType.INVOKE):
            patterns.append("InvokePattern")
        if probed.get(UIAPatternType.VALUE):
            patterns.append("ValuePattern")
        if probed.get(UIAPatternType.SCROLL):
            patterns.append("ScrollPattern")
        if probed.get(UIAPatternType.SCROLL_ITEM):
            patterns.append("ScrollItemPattern")
        if probed.get(UIAPatternType.EXPAND_COLLAPSE):
            patterns.append("ExpandCollapsePattern")
        if probed.get(UIAPatternType.TOGGLE):
            patterns.append("TogglePattern")
        if probed.get(UIAPatternType.ITEM_CONTAINER):
            patterns.append("ItemContainerPattern")
        if probed.get(UIAPatternType.VIRTUALIZED_ITEM):
            patterns.append("VirtualizedItemPattern")
        if probed.get(UIAPatternType.SELECTION):
            patterns.append("SelectionPattern")
        if probed.get(UIAPatternType.SELECTION_ITEM):
            patterns.append("SelectionItemPattern")

        val_str: Optional[str] = None
        if probed.get(UIAPatternType.VALUE) and not is_password_val:
            val_raw = self._probe.probe_property(p_elem, com_defs.UIA_ValueValuePropertyId)
            if val_raw is not None:
                val_str = str(val_raw)[:MAX_PROPERTY_LENGTH]

        extra: Dict[str, Any] = {}
        if probed.get(UIAPatternType.EXPAND_COLLAPSE):
            ec_state = self._probe.probe_property(
                p_elem, com_defs.UIA_ExpandCollapseExpandCollapseStatePropertyId
            )
            if ec_state is not None:
                extra["expand_collapse_state"] = int(ec_state)
        if probed.get(UIAPatternType.TOGGLE):
            tog_state = self._probe.probe_property(
                p_elem, com_defs.UIA_ToggleToggleStatePropertyId
            )
            if tog_state is not None:
                extra["toggle_state"] = int(tog_state)
        if probed.get(UIAPatternType.SELECTION):
            can_m = self._probe.probe_property(p_elem, com_defs.UIA_SelectionCanSelectMultiplePropertyId)
            req_s = self._probe.probe_property(p_elem, com_defs.UIA_SelectionIsSelectionRequiredPropertyId)
            if can_m is not None:
                extra["can_select_multiple"] = bool(can_m)
            if req_s is not None:
                extra["is_selection_required"] = bool(req_s)
        if probed.get(UIAPatternType.SELECTION_ITEM):
            is_sel = self._probe.probe_property(p_elem, com_defs.UIA_SelectionItemIsSelectedPropertyId)
            if is_sel is not None:
                extra["is_selected"] = bool(is_sel)
        if probed.get(UIAPatternType.SCROLL):
            h_sc = self._probe.probe_property(p_elem, com_defs.UIA_ScrollHorizontallyScrollablePropertyId)
            v_sc = self._probe.probe_property(p_elem, com_defs.UIA_ScrollVerticallyScrollablePropertyId)
            h_pct = self._probe.probe_property(p_elem, com_defs.UIA_ScrollHorizontalScrollPercentPropertyId)
            v_pct = self._probe.probe_property(p_elem, com_defs.UIA_ScrollVerticalScrollPercentPropertyId)
            if isinstance(h_sc, (bool, int)):
                extra["horizontally_scrollable"] = bool(h_sc)
            if isinstance(v_sc, (bool, int)):
                extra["vertically_scrollable"] = bool(v_sc)
            if isinstance(h_pct, (int, float)) and not isinstance(h_pct, bool):
                extra["horizontal_scroll_percent"] = float(h_pct)
            if isinstance(v_pct, (int, float)) and not isinstance(v_pct, bool):
                extra["vertical_scroll_percent"] = float(v_pct)

        info_dict: Dict[str, Any] = {
            "control_type": ctype_str,
            "control_type_id": int(ctype.value),
            "name": name,
            "automation_id": auto_id,
            "class_name": cls_name,
            "is_enabled": bool(is_enabled.value),
            "is_offscreen": bool(is_offscreen.value),
            "has_keyboard_focus": bool(has_focus.value),
            "is_password": is_password_val,
            "supported_patterns": patterns,
            "value": None if is_password_val else val_str,
            "hwnd": int(hwnd),
            "process_id": int(pid.value),
            "depth": int(depth),
            "runtime_id": runtime_id,
            "is_stale": False,
            "is_untrusted": True,
        }
        info_dict.update(extra)
        return info_dict

    @staticmethod
    def _matches_locator(elem: Dict[str, Any], locator: UIALocator) -> bool:
        if locator.automation_id is not None and elem["automation_id"] != locator.automation_id:
            return False
        if locator.element_name is not None and elem["name"] != locator.element_name:
            return False
        if locator.control_type is not None:
            if isinstance(locator.control_type, int):
                if elem.get("control_type_id") != locator.control_type:
                    return False
            else:
                if elem["control_type"].lower() != str(locator.control_type).lower():
                    return False
        if locator.class_name is not None and elem["class_name"] != locator.class_name:
            return False
        if locator.pid is not None and elem["process_id"] != locator.pid:
            return False
        if locator.runtime_id is not None and elem.get("runtime_id") != list(locator.runtime_id):
            return False
        return True

    def inspect_window(
        self,
        hwnd: int,
        max_depth: int = MAX_TREE_DEPTH,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[UIAOperationStatus, str]]]:
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return None, (UIAOperationStatus.TARGET_UNAVAILABLE, f"Window HWND {hwnd} does not exist")

        proc_name = self.get_process_name(hwnd)
        title = win32gui.GetWindowText(hwnd) or ""
        cls = win32gui.GetClassName(hwnd) or ""
        if _is_secure_desktop_window(hwnd, title, cls, proc_name):
            return None, (UIAOperationStatus.ACCESS_DENIED, "Target is a protected/secure desktop window")

        effective_depth = min(max(1, int(max_depth)), MAX_TREE_DEPTH)
        uia_vtbl = ctypes.cast(self._p_uia, POINTER(POINTER(c_void_p))).contents
        elem_from_hwnd = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.ElementFromHandle]
        )
        get_walker = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.get_ControlViewWalker]
        )

        p_walker = c_void_p()
        acquired: List[c_void_p] = []
        try:
            p_root = c_void_p()
            hr = elem_from_hwnd(self._p_uia, c_void_p(hwnd), byref(p_root))
            if com_defs.hr_failed(hr) or not p_root.value:
                return None, (UIAOperationStatus.TARGET_UNAVAILABLE, f"ElementFromHandle failed hr={hex(hr & 0xFFFFFFFF)}")
            acquired.append(p_root)

            hr_w = get_walker(self._p_uia, byref(p_walker))
            if com_defs.hr_failed(hr_w) or not p_walker.value:
                return None, (UIAOperationStatus.FAILED, f"get_ControlViewWalker failed hr={hex(hr_w & 0xFFFFFFFF)}")

            w_vtbl = ctypes.cast(p_walker, POINTER(POINTER(c_void_p))).contents
            first_child = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
                w_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetFirstChildElement]
            )
            next_sibling = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
                w_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetNextSiblingElement]
            )

            elements: List[Dict[str, Any]] = []
            try:
                elements.append(self._read_element_info_and_runtime_id(p_root, hwnd, 0))
            except Exception:
                pass

            bfs: List[Tuple[c_void_p, int]] = [(p_root, 0)]
            while bfs and len(elements) < MAX_ELEMENTS:
                abort = self.check_abort(cancel_handle, cancel_flag)
                if abort:
                    return None, abort
                curr, depth = bfs.pop(0)
                if depth >= effective_depth:
                    continue
                p_child = c_void_p()
                hr_c = first_child(p_walker, curr, byref(p_child))
                while not com_defs.hr_failed(hr_c) and p_child.value and len(elements) < MAX_ELEMENTS:
                    abort = self.check_abort(cancel_handle, cancel_flag)
                    if abort:
                        acquired.append(p_child)
                        return None, abort
                    acquired.append(p_child)
                    try:
                        elements.append(self._read_element_info_and_runtime_id(p_child, hwnd, depth + 1))
                        bfs.append((p_child, depth + 1))
                    except Exception:
                        pass
                    p_next = c_void_p()
                    hr_c = next_sibling(p_walker, p_child, byref(p_next))
                    p_child = p_next
                if p_child.value and p_child not in acquired:
                    acquired.append(p_child)

            return {
                "hwnd": int(hwnd),
                "process_name": proc_name,
                "element_count": len(elements),
                "elements": elements[:MAX_ELEMENTS],
                "is_untrusted": True,
                "provenance": {
                    "source": "uia_worker",
                    "hwnd": int(hwnd),
                    "process_name": proc_name,
                    "is_untrusted": True,
                    "timestamp": time.time(),
                },
            }, None
        finally:
            for ptr in reversed(acquired):
                com_defs.release_com(ptr)
            if p_walker.value:
                com_defs.release_com(p_walker)

    def resolve_element_once(
        self,
        hwnd: int,
        locator: UIALocator,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[Optional[c_void_p], Optional[Dict[str, Any]], Optional[Tuple[UIAOperationStatus, str]]]:
        """Single BFS walk resolving exactly one element. Caller owns returned p_elem."""
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return None, None, (UIAOperationStatus.TARGET_UNAVAILABLE, f"Window HWND {hwnd} does not exist")
        if locator.hwnd is not None and locator.hwnd != hwnd:
            return None, None, (UIAOperationStatus.ACCESS_DENIED, "Cross-window locator hwnd mismatch")

        proc_name = self.get_process_name(hwnd)
        title = win32gui.GetWindowText(hwnd) or ""
        cls = win32gui.GetClassName(hwnd) or ""
        if _is_secure_desktop_window(hwnd, title, cls, proc_name):
            return None, None, (UIAOperationStatus.ACCESS_DENIED, "Target is a protected/secure desktop window")

        if locator.expected_window_title and locator.expected_window_title not in title:
            return None, None, (
                UIAOperationStatus.TARGET_UNAVAILABLE,
                "Window title changed; expected_window_title mismatch",
            )

        uia_vtbl = ctypes.cast(self._p_uia, POINTER(POINTER(c_void_p))).contents
        elem_from_hwnd = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.ElementFromHandle]
        )
        get_walker = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.get_ControlViewWalker]
        )

        p_walker = c_void_p()
        acquired: List[c_void_p] = []
        chosen_elem: Optional[c_void_p] = None
        try:
            p_root = c_void_p()
            hr = elem_from_hwnd(self._p_uia, c_void_p(hwnd), byref(p_root))
            if com_defs.hr_failed(hr) or not p_root.value:
                return None, None, (UIAOperationStatus.TARGET_UNAVAILABLE, f"ElementFromHandle failed hr={hex(hr & 0xFFFFFFFF)}")
            acquired.append(p_root)

            hr_w = get_walker(self._p_uia, byref(p_walker))
            if com_defs.hr_failed(hr_w) or not p_walker.value:
                return None, None, (UIAOperationStatus.FAILED, f"get_ControlViewWalker failed hr={hex(hr_w & 0xFFFFFFFF)}")

            w_vtbl = ctypes.cast(p_walker, POINTER(POINTER(c_void_p))).contents
            first_child = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
                w_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetFirstChildElement]
            )
            next_sibling = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
                w_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetNextSiblingElement]
            )

            matches: List[Tuple[c_void_p, Dict[str, Any]]] = []
            visited = 0

            need_rid = locator.runtime_id is not None
            try:
                root_basic = self._read_locator_probe_info(p_root, hwnd, 0, read_runtime_id=need_rid)
                visited += 1
                if self._matches_locator(root_basic, locator):
                    root_info = self._read_element_info_and_runtime_id(p_root, hwnd, 0)
                    matches.append((p_root, root_info))
            except Exception:
                pass

            bfs: List[Tuple[c_void_p, int]] = [(p_root, 0)]
            while bfs and visited < MAX_ELEMENTS:
                abort = self.check_abort(cancel_handle, cancel_flag)
                if abort:
                    return None, None, abort
                curr, depth = bfs.pop(0)
                if depth >= MAX_TREE_DEPTH:
                    continue
                p_child = c_void_p()
                hr_c = first_child(p_walker, curr, byref(p_child))
                while not com_defs.hr_failed(hr_c) and p_child.value and visited < MAX_ELEMENTS:
                    abort = self.check_abort(cancel_handle, cancel_flag)
                    if abort:
                        acquired.append(p_child)
                        return None, None, abort
                    acquired.append(p_child)
                    visited += 1
                    try:
                        basic = self._read_locator_probe_info(
                            p_child, hwnd, depth + 1, read_runtime_id=need_rid
                        )
                        if self._matches_locator(basic, locator):
                            info = self._read_element_info_and_runtime_id(p_child, hwnd, depth + 1)
                            matches.append((p_child, info))
                        bfs.append((p_child, depth + 1))
                    except Exception:
                        pass
                    p_next = c_void_p()
                    hr_c = next_sibling(p_walker, p_child, byref(p_next))
                    p_child = p_next
                if p_child.value and p_child not in acquired:
                    acquired.append(p_child)

            chosen, err_status, err_msg = select_unique_match(matches, locator)
            if err_status is not None or chosen is None:
                return None, None, (
                    err_status or UIAOperationStatus.ELEMENT_NOT_FOUND,
                    err_msg or f"No element matched locator in hwnd={hwnd}",
                )

            chosen_elem, chosen_info = chosen
            chosen_info["process_name"] = proc_name
            return chosen_elem, chosen_info, None
        finally:
            for ptr in reversed(acquired):
                if chosen_elem is not None and ptr is chosen_elem:
                    continue
                com_defs.release_com(ptr)
            if p_walker.value:
                com_defs.release_com(p_walker)

    def execute_set_focus(self, p_elem: c_void_p, elem_info: Dict[str, Any]) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
        set_focus = ctypes.WINFUNCTYPE(c_long, c_void_p)(vtbl[com_defs.IUIAutomationElementVtbl.SetFocus])
        hr = set_focus(p_elem)
        if com_defs.hr_failed(hr):
            status = (
                UIAOperationStatus.STALE_ELEMENT
                if com_defs.is_stale_hresult(hr)
                else UIAOperationStatus.FAILED
            )
            return status, hr, f"SetFocus failed: hr={hex(hr & 0xFFFFFFFF)}", None

        # Post-op state verification
        has_focus = self._probe.probe_property(p_elem, com_defs.UIA_HasKeyboardFocusPropertyId)
        verified = {
            "operation": "set_focus",
            "has_keyboard_focus": bool(has_focus) if has_focus is not None else True,
            "runtime_id": elem_info.get("runtime_id", []),
        }
        return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified

    def execute_invoke(self, p_elem: c_void_p, elem_info: Dict[str, Any]) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_InvokePatternId, "InvokePattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:

            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            invoke_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationInvokePatternVtbl.Invoke]
            )
            hr_inv = invoke_fn(p_pat)
            if com_defs.hr_failed(hr_inv):
                u_hr = com_defs.hr_to_uint32(hr_inv)
                if com_defs.is_stale_hresult(hr_inv):
                    status = UIAOperationStatus.STALE_ELEMENT
                elif u_hr == com_defs.E_ACCESSDENIED:
                    status = UIAOperationStatus.ACCESS_DENIED
                else:
                    status = UIAOperationStatus.FAILED
                return status, hr_inv, f"Invoke failed: hr={hex(u_hr)}", None

            # Post-op check (element may disappear after closing dialog/button — handle gracefully)
            still_enabled = self._probe.probe_property(p_elem, com_defs.UIA_IsEnabledPropertyId)
            verified = {
                "operation": "invoke_element",
                "invoked": True,
                "post_is_enabled": still_enabled,
                "runtime_id": elem_info.get("runtime_id", []),
            }
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            if p_pat.value:
                com_defs.release_com(p_pat)

    def execute_set_value(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        value: str,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        if elem_info.get("is_password"):
            return UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Cannot set value on password control", None

        vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
        get_pat = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.GetCurrentPattern]
        )
        oleaut32 = ctypes.windll.oleaut32
        oleaut32.SysAllocString.argtypes = [c_wchar_p]
        oleaut32.SysAllocString.restype = c_void_p
        oleaut32.SysFreeString.argtypes = [c_void_p]

        p_pat = c_void_p()
        bstr_val = None
        try:
            hr = get_pat(p_elem, com_defs.UIA_ValuePatternId, byref(p_pat))
            if com_defs.hr_failed(hr) or not p_pat.value:
                if com_defs.is_stale_hresult(hr):
                    return UIAOperationStatus.STALE_ELEMENT, hr, f"Element stale: hr={hex(hr & 0xFFFFFFFF)}", None
                return UIAOperationStatus.UNSUPPORTED_PATTERN, hr, "ValuePattern not supported", None

            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            is_ro_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                pat_vtbl[com_defs.IUIAutomationValuePatternVtbl.get_CurrentIsReadOnly]
            )
            ro_flag = c_int(0)
            if not com_defs.hr_failed(is_ro_fn(p_pat, byref(ro_flag))) and ro_flag.value:
                return UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Target element ValuePattern is read-only", None

            bstr_val = oleaut32.SysAllocString(str(value))
            if not bstr_val:
                return UIAOperationStatus.FAILED, com_defs.E_FAIL, "SysAllocString returned NULL", None

            set_val_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationValuePatternVtbl.SetValue]
            )
            hr_set = set_val_fn(p_pat, c_void_p(bstr_val))
            if com_defs.hr_failed(hr_set):
                u_hr = com_defs.hr_to_uint32(hr_set)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_set) else UIAOperationStatus.FAILED
                return status, hr_set, f"SetValue failed: hr={hex(u_hr)}", None

            # Post-op state verification via ValuePattern::get_CurrentValue
            get_val_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
                pat_vtbl[com_defs.IUIAutomationValuePatternVtbl.get_CurrentValue]
            )
            readback = com_defs.read_bstr_call(get_val_fn, p_pat)
            expected = str(value)
            matched = readback == expected
            verified = {
                "operation": "set_value",
                "value_matched": matched,
                "readback_sha256": hashlib.sha256(readback.encode("utf-8")).hexdigest()[:16],
                "readback_len": len(readback),
                "expected_len": len(expected),
                "runtime_id": elem_info.get("runtime_id", []),
            }
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            if bstr_val:
                oleaut32.SysFreeString(c_void_p(bstr_val))
            if p_pat.value:
                com_defs.release_com(p_pat)

    def _get_pattern(
        self,
        p_elem: c_void_p,
        pattern_id: int,
        pattern_name: str,
    ) -> Tuple[Optional[c_void_p], Optional[Tuple[UIAOperationStatus, Optional[int], str]]]:
        vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
        get_pat = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, POINTER(c_void_p))(
            vtbl[com_defs.IUIAutomationElementVtbl.GetCurrentPattern]
        )
        p_pat = c_void_p()
        hr = get_pat(p_elem, c_int(pattern_id), byref(p_pat))
        if com_defs.hr_failed(hr) or not p_pat.value:
            if p_pat.value:
                com_defs.release_com(p_pat)
            if com_defs.is_stale_hresult(hr):
                return None, (UIAOperationStatus.STALE_ELEMENT, hr, f"Element stale: hr={hex(hr & 0xFFFFFFFF)}")
            return None, (UIAOperationStatus.UNSUPPORTED_PATTERN, hr, f"{pattern_name} not supported")
        return p_pat, None

    @staticmethod
    def _read_scroll_metrics(p_pat: c_void_p) -> Dict[str, Any]:
        pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
        get_h_pct = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_double))(
            pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.get_CurrentHorizontalScrollPercent]
        )
        get_v_pct = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_double))(
            pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.get_CurrentVerticalScrollPercent]
        )
        get_h_view = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_double))(
            pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.get_CurrentHorizontalViewSize]
        )
        get_v_view = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_double))(
            pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.get_CurrentVerticalViewSize]
        )
        get_h_sc = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.get_CurrentHorizontallyScrollable]
        )
        get_v_sc = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.get_CurrentVerticallyScrollable]
        )

        h_pct, v_pct = c_double(com_defs.UIA_ScrollPatternNoScroll), c_double(com_defs.UIA_ScrollPatternNoScroll)
        h_view, v_view = c_double(100.0), c_double(100.0)
        h_sc, v_sc = c_int(0), c_int(0)
        get_h_pct(p_pat, byref(h_pct))
        get_v_pct(p_pat, byref(v_pct))
        get_h_view(p_pat, byref(h_view))
        get_v_view(p_pat, byref(v_view))
        get_h_sc(p_pat, byref(h_sc))
        get_v_sc(p_pat, byref(v_sc))
        return {
            "horizontal_scroll_percent": round(float(h_pct.value), 4),
            "vertical_scroll_percent": round(float(v_pct.value), 4),
            "horizontal_view_size": round(float(h_view.value), 4),
            "vertical_view_size": round(float(v_view.value), 4),
            "horizontally_scrollable": bool(h_sc.value),
            "vertically_scrollable": bool(v_sc.value),
        }

    def execute_get_scroll_state(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_ScrollPatternId, "ScrollPattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:
            metrics = self._read_scroll_metrics(p_pat)
            metrics["operation"] = "get_scroll_state"
            metrics["runtime_id"] = elem_info.get("runtime_id", [])
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, metrics
        finally:
            com_defs.release_com(p_pat)

    def execute_scroll(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        *,
        op: str,
        horizontal_amount: int,
        vertical_amount: int,
        steps: int = 1,
        require_horizontal: bool = False,
        require_vertical: bool = False,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_ScrollPatternId, "ScrollPattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:
            pre = self._read_scroll_metrics(p_pat)
            if require_vertical and not pre["vertically_scrollable"]:
                return UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, "Element is not vertically scrollable", None
            if require_horizontal and not pre["horizontally_scrollable"]:
                return UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, "Element is not horizontally scrollable", None

            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            scroll_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, c_int)(
                pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.Scroll]
            )
            step_count = max(1, min(int(steps), 50))
            for _ in range(step_count):
                abort = self.check_abort(cancel_handle, cancel_flag)
                if abort:
                    return abort[0], None, abort[1], None
                hr = scroll_fn(p_pat, c_int(horizontal_amount), c_int(vertical_amount))
                if com_defs.hr_failed(hr):
                    u_hr = com_defs.hr_to_uint32(hr)
                    status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr) else UIAOperationStatus.FAILED
                    return status, hr, f"Scroll failed: hr={hex(u_hr)}", None

            post = self._read_scroll_metrics(p_pat)
            verified = dict(post)
            verified.update({
                "operation": op,
                "pre_horizontal_percent": pre["horizontal_scroll_percent"],
                "pre_vertical_percent": pre["vertical_scroll_percent"],
                "scrolled": True,
                "steps": step_count,
                "runtime_id": elem_info.get("runtime_id", []),
            })
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            com_defs.release_com(p_pat)

    def execute_set_scroll_percent(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        *,
        horizontal_percent: float,
        vertical_percent: float,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_ScrollPatternId, "ScrollPattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:
            pre = self._read_scroll_metrics(p_pat)
            if horizontal_percent != com_defs.UIA_ScrollPatternNoScroll and not pre["horizontally_scrollable"]:
                return UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, "Element is not horizontally scrollable", None
            if vertical_percent != com_defs.UIA_ScrollPatternNoScroll and not pre["vertically_scrollable"]:
                return UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, "Element is not vertically scrollable", None

            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            set_pct_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, c_double, c_double)(
                pat_vtbl[com_defs.IUIAutomationScrollPatternVtbl.SetScrollPercent]
            )
            hr = set_pct_fn(p_pat, c_double(horizontal_percent), c_double(vertical_percent))
            if com_defs.hr_failed(hr):
                u_hr = com_defs.hr_to_uint32(hr)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr) else UIAOperationStatus.FAILED
                return status, hr, f"SetScrollPercent failed: hr={hex(u_hr)}", None

            post = self._read_scroll_metrics(p_pat)
            tol_ok = True
            if horizontal_percent != com_defs.UIA_ScrollPatternNoScroll:
                if abs(post["horizontal_scroll_percent"] - horizontal_percent) > 2.0:
                    tol_ok = False
            if vertical_percent != com_defs.UIA_ScrollPatternNoScroll:
                if abs(post["vertical_scroll_percent"] - vertical_percent) > 2.0:
                    tol_ok = False

            verified = dict(post)
            verified.update({
                "operation": "set_scroll_percent",
                "requested_horizontal_percent": float(horizontal_percent),
                "requested_vertical_percent": float(vertical_percent),
                "within_tolerance": tol_ok,
                "pre_horizontal_percent": pre["horizontal_scroll_percent"],
                "pre_vertical_percent": pre["vertical_scroll_percent"],
                "runtime_id": elem_info.get("runtime_id", []),
            })
            if not tol_ok:
                return (
                    UIAOperationStatus.FAILED,
                    com_defs.E_FAIL,
                    (
                        f"SetScrollPercent out of +/-2% tolerance: requested=({horizontal_percent}, {vertical_percent}), "
                        f"actual=({post['horizontal_scroll_percent']}, {post['vertical_scroll_percent']})"
                    ),
                    verified,
                )
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            com_defs.release_com(p_pat)

    def execute_scroll_into_view(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_ScrollItemPatternId, "ScrollItemPattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:
            pre_offscreen = self._probe.probe_property(p_elem, com_defs.UIA_IsOffscreenPropertyId)
            pre_rect = self._probe.probe_property(p_elem, com_defs.UIA_BoundingRectanglePropertyId)

            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            siv_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationScrollItemPatternVtbl.ScrollIntoView]
            )
            hr = siv_fn(p_pat)
            if com_defs.hr_failed(hr):
                u_hr = com_defs.hr_to_uint32(hr)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr) else UIAOperationStatus.FAILED
                return status, hr, f"ScrollIntoView failed: hr={hex(u_hr)}", None

            post_offscreen = self._probe.probe_property(p_elem, com_defs.UIA_IsOffscreenPropertyId)
            post_rect = self._probe.probe_property(p_elem, com_defs.UIA_BoundingRectanglePropertyId)
            in_viewport = post_offscreen is False or (
                isinstance(post_rect, list) and len(post_rect) == 4 and post_rect[2] > 0 and post_rect[3] > 0
            )
            verified = {
                "operation": "scroll_into_view",
                "scrolled_into_view": True,
                "is_offscreen": bool(post_offscreen) if post_offscreen is not None else False,
                "pre_is_offscreen": bool(pre_offscreen) if pre_offscreen is not None else None,
                "bounding_rectangle": post_rect,
                "pre_bounding_rectangle": pre_rect,
                "in_viewport": bool(in_viewport),
                "runtime_id": elem_info.get("runtime_id", []),
            }
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            com_defs.release_com(p_pat)

    def execute_expand_collapse(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        op: str,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_ExpandCollapsePatternId, "ExpandCollapsePattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:
            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            get_state_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                pat_vtbl[com_defs.IUIAutomationExpandCollapsePatternVtbl.get_CurrentExpandCollapseState]
            )
            expand_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationExpandCollapsePatternVtbl.Expand]
            )
            collapse_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationExpandCollapsePatternVtbl.Collapse]
            )

            cur_state = c_int(-1)
            hr_st = get_state_fn(p_pat, byref(cur_state))
            if com_defs.hr_failed(hr_st):
                u_hr = com_defs.hr_to_uint32(hr_st)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_st) else UIAOperationStatus.FAILED
                return status, hr_st, f"get_CurrentExpandCollapseState failed: hr={hex(u_hr)}", None

            pre_val = int(cur_state.value)
            state_names = {0: "Collapsed", 1: "Expanded", 2: "PartiallyExpanded", 3: "LeafNode"}

            if op == "get_expand_state":
                return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, {
                    "operation": "get_expand_state",
                    "expand_collapse_state": pre_val,
                    "state_name": state_names.get(pre_val, str(pre_val)),
                    "is_leaf_node": pre_val == int(com_defs.ExpandCollapseState.LEAF_NODE),
                    "runtime_id": elem_info.get("runtime_id", []),
                }

            if pre_val == int(com_defs.ExpandCollapseState.LEAF_NODE):
                return UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, "Element is a LeafNode and cannot expand or collapse", None

            if op == "expand" and pre_val == int(com_defs.ExpandCollapseState.EXPANDED):
                return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, {
                    "operation": "expand",
                    "expand_collapse_state": pre_val,
                    "pre_expand_collapse_state": pre_val,
                    "state_name": "Expanded",
                    "noop": True,
                    "already_in_state": True,
                    "runtime_id": elem_info.get("runtime_id", []),
                }
            if op == "collapse" and pre_val == int(com_defs.ExpandCollapseState.COLLAPSED):
                return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, {
                    "operation": "collapse",
                    "expand_collapse_state": pre_val,
                    "pre_expand_collapse_state": pre_val,
                    "state_name": "Collapsed",
                    "noop": True,
                    "already_in_state": True,
                    "runtime_id": elem_info.get("runtime_id", []),
                }

            do_expand = (op == "expand") or (op == "toggle_expand" and pre_val == int(com_defs.ExpandCollapseState.COLLAPSED))
            hr_op = expand_fn(p_pat) if do_expand else collapse_fn(p_pat)
            if com_defs.hr_failed(hr_op):
                u_hr = com_defs.hr_to_uint32(hr_op)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_op) else UIAOperationStatus.FAILED
                return status, hr_op, f"{'Expand' if do_expand else 'Collapse'} failed: hr={hex(u_hr)}", None

            post_c = c_int(-1)
            hr_post = get_state_fn(p_pat, byref(post_c))
            if com_defs.hr_failed(hr_post):
                return UIAOperationStatus.FAILED, hr_post, f"Post-op state read failed: hr={hex(com_defs.hr_to_uint32(hr_post))}", None
            post_val = int(post_c.value)

            ok = (
                post_val in (int(com_defs.ExpandCollapseState.EXPANDED), int(com_defs.ExpandCollapseState.PARTIALLY_EXPANDED))
                if do_expand
                else post_val == int(com_defs.ExpandCollapseState.COLLAPSED)
            )
            verified = {
                "operation": op,
                "expand_collapse_state": post_val,
                "pre_expand_collapse_state": pre_val,
                "state_name": state_names.get(post_val, str(post_val)),
                "noop": False,
                "already_in_state": False,
                "runtime_id": elem_info.get("runtime_id", []),
            }
            if not ok:
                return UIAOperationStatus.FAILED, com_defs.E_FAIL, f"Post-op ExpandCollapseState {post_val} did not match expected state", verified
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            com_defs.release_com(p_pat)

    def execute_toggle(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        op: str,
        *,
        desired_state: Optional[int] = None,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        p_pat, err = self._get_pattern(p_elem, com_defs.UIA_TogglePatternId, "TogglePattern")
        if err or p_pat is None:
            return err[0], err[1], err[2], None  # type: ignore[index]
        try:
            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            get_state_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                pat_vtbl[com_defs.IUIAutomationTogglePatternVtbl.get_CurrentToggleState]
            )
            toggle_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationTogglePatternVtbl.Toggle]
            )
            state_names = {0: "Off", 1: "On", 2: "Indeterminate"}

            cur_c = c_int(-1)
            hr_st = get_state_fn(p_pat, byref(cur_c))
            if com_defs.hr_failed(hr_st):
                u_hr = com_defs.hr_to_uint32(hr_st)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_st) else UIAOperationStatus.FAILED
                return status, hr_st, f"get_CurrentToggleState failed: hr={hex(u_hr)}", None
            pre_val = int(cur_c.value)

            if op == "get_toggle_state":
                return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, {
                    "operation": "get_toggle_state",
                    "toggle_state": pre_val,
                    "state_name": state_names.get(pre_val, str(pre_val)),
                    "runtime_id": elem_info.get("runtime_id", []),
                }

            if op == "set_toggle_state":
                assert desired_state is not None
                if pre_val == int(desired_state):
                    return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, {
                        "operation": "set_toggle_state",
                        "toggle_state": pre_val,
                        "pre_toggle_state": pre_val,
                        "desired_state": int(desired_state),
                        "state_name": state_names.get(pre_val, str(pre_val)),
                        "noop": True,
                        "already_in_state": True,
                        "toggles_executed": 0,
                        "runtime_id": elem_info.get("runtime_id", []),
                    }

                post_val = pre_val
                toggles_done = 0
                for _ in range(2):
                    hr_t = toggle_fn(p_pat)
                    if com_defs.hr_failed(hr_t):
                        u_hr = com_defs.hr_to_uint32(hr_t)
                        status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_t) else UIAOperationStatus.FAILED
                        return status, hr_t, f"Toggle failed: hr={hex(u_hr)}", None
                    toggles_done += 1
                    post_c = c_int(-1)
                    hr_p = get_state_fn(p_pat, byref(post_c))
                    if com_defs.hr_failed(hr_p):
                        return UIAOperationStatus.FAILED, hr_p, f"Post-toggle state read failed: hr={hex(com_defs.hr_to_uint32(hr_p))}", None
                    post_val = int(post_c.value)
                    if post_val == int(desired_state):
                        break

                verified = {
                    "operation": "set_toggle_state",
                    "toggle_state": post_val,
                    "pre_toggle_state": pre_val,
                    "desired_state": int(desired_state),
                    "state_name": state_names.get(post_val, str(post_val)),
                    "noop": False,
                    "already_in_state": False,
                    "toggles_executed": toggles_done,
                    "runtime_id": elem_info.get("runtime_id", []),
                }
                if post_val != int(desired_state):
                    return (
                        UIAOperationStatus.FAILED,
                        com_defs.E_FAIL,
                        f"Toggle state {post_val} did not reach desired state {desired_state} after {toggles_done} toggles",
                        verified,
                    )
                return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified

            # op == "toggle"
            hr_t = toggle_fn(p_pat)
            if com_defs.hr_failed(hr_t):
                u_hr = com_defs.hr_to_uint32(hr_t)
                status = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_t) else UIAOperationStatus.FAILED
                return status, hr_t, f"Toggle failed: hr={hex(u_hr)}", None
            post_c = c_int(-1)
            hr_p = get_state_fn(p_pat, byref(post_c))
            if com_defs.hr_failed(hr_p):
                return UIAOperationStatus.FAILED, hr_p, f"Post-toggle state read failed: hr={hex(com_defs.hr_to_uint32(hr_p))}", None
            post_val = int(post_c.value)
            verified = {
                "operation": "toggle",
                "toggle_state": post_val,
                "pre_toggle_state": pre_val,
                "state_name": state_names.get(post_val, str(post_val)),
                "toggles_executed": 1,
                "runtime_id": elem_info.get("runtime_id", []),
            }
            if post_val == pre_val:
                return UIAOperationStatus.FAILED, com_defs.E_FAIL, f"Toggle state remained {post_val} after Toggle()", verified
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            com_defs.release_com(p_pat)

    @staticmethod
    def _match_virtual_probe(
        probe: Dict[str, Any],
        *,
        target_name: Optional[str],
        target_auto_id: Optional[str],
        target_ctype: Optional[Union[int, str]],
    ) -> bool:
        if target_auto_id is not None and str(probe.get("automation_id") or "") != str(target_auto_id):
            return False
        if target_name is not None and str(probe.get("name") or "") != str(target_name):
            return False
        if target_ctype is not None:
            want_ct = str(target_ctype).strip().lower()
            actual_ct = str(probe.get("control_type") or "").strip().lower()
            if isinstance(target_ctype, int):
                want_name = UIA_CONTROL_TYPE_NAMES.get(target_ctype, "").lower()
                if want_name and actual_ct != want_name:
                    return False
            elif actual_ct != want_ct:
                return False
        return True

    def execute_realize_virtualized_item(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        hwnd: int,
        *,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Realize a virtualized UIA element and perform fresh post-realization resolution."""
        if _is_password_info(elem_info):
            return (
                UIAOperationStatus.ACCESS_DENIED,
                com_defs.E_ACCESSDENIED,
                "Password control prohibited for VirtualizedItemPattern",
                None,
                None,
            )

        p_pat, err = self._get_pattern(
            p_elem,
            com_defs.UIA_VirtualizedItemPatternId,
            "VirtualizedItemPattern",
        )
        if err or p_pat is None:
            return err[0], err[1], err[2], None, None  # type: ignore[index]

        pre_runtime_id = list(elem_info.get("runtime_id") or [])
        pre_rect = list(elem_info.get("bounding_rect") or [])
        pre_offscreen = bool(elem_info.get("is_offscreen", False))
        depth = int(elem_info.get("depth", 1))

        try:
            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            realize_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                pat_vtbl[com_defs.IUIAutomationVirtualizedItemPatternVtbl.Realize]
            )
            hr = realize_fn(p_pat)
            if com_defs.hr_failed(hr):
                u_hr = com_defs.hr_to_uint32(hr)
                status = (
                    UIAOperationStatus.STALE_ELEMENT
                    if com_defs.is_stale_hresult(hr)
                    else UIAOperationStatus.FAILED
                )
                return status, hr, f"VirtualizedItemPattern::Realize failed: hr={hex(u_hr)}", None, None
        finally:
            com_defs.release_com(p_pat)

        abort = self.check_abort(cancel_handle, cancel_flag)
        if abort:
            return abort[0], com_defs.E_ABORT, abort[1], None, None

        # Fresh post-realization resolution (never trust stale pre-realization properties)
        re_resolved_in_tree = False
        fresh_info: Optional[Dict[str, Any]] = None
        proc_name = str(elem_info.get("process_name") or self.get_process_name(hwnd))

        try:
            fresh_probe = self._read_locator_probe_info(
                p_elem, hwnd, depth, read_runtime_id=True
            )
            fresh_rid = list(fresh_probe.get("runtime_id") or pre_runtime_id)
        except Exception:
            fresh_probe = {}
            fresh_rid = pre_runtime_id

        # Attempt fresh tree resolution using RuntimeId / AutomationId / Name
        fresh_loc: Optional[UIALocator] = None
        if fresh_rid:
            fresh_loc = UIALocator(
                hwnd=hwnd,
                runtime_id=fresh_rid,
                automation_id=fresh_probe.get("automation_id") or elem_info.get("automation_id") or None,
                element_name=fresh_probe.get("name") or elem_info.get("name") or None,
                require_unique=True,
            )
        elif fresh_probe.get("automation_id") or elem_info.get("automation_id"):
            fresh_loc = UIALocator(
                hwnd=hwnd,
                automation_id=str(fresh_probe.get("automation_id") or elem_info.get("automation_id")),
                element_name=fresh_probe.get("name") or elem_info.get("name") or None,
                require_unique=True,
            )
        elif fresh_probe.get("name") or elem_info.get("name"):
            fresh_loc = UIALocator(
                hwnd=hwnd,
                element_name=str(fresh_probe.get("name") or elem_info.get("name")),
                control_type=fresh_probe.get("control_type") or elem_info.get("control_type") or None,
                require_unique=True,
            )

        if fresh_loc is not None:
            p_fresh, tree_info, tree_err = self.resolve_element_once(
                hwnd,
                fresh_loc,
                cancel_handle=cancel_handle,
                cancel_flag=cancel_flag,
            )
            if p_fresh is not None and tree_info is not None and tree_err is None:
                try:
                    fresh_info = tree_info
                    fresh_info.setdefault("process_name", proc_name)
                    re_resolved_in_tree = True
                finally:
                    com_defs.release_com(p_fresh)

        if fresh_info is None:
            # Re-read live element state directly when item sits deeper than tree walk cap
            try:
                fresh_info = self._read_element_info_and_runtime_id(p_elem, hwnd, depth)
                fresh_info["process_name"] = proc_name
            except Exception as exc:
                return (
                    UIAOperationStatus.STALE_ELEMENT,
                    com_defs.UIA_E_ELEMENTNOTAVAILABLE,
                    f"Post-realization element read failed (stale item): {exc}",
                    None,
                    None,
                )

        if _is_password_info(fresh_info):
            return (
                UIAOperationStatus.ACCESS_DENIED,
                com_defs.E_ACCESSDENIED,
                "Realized control resolved to a password field (prohibited)",
                None,
                None,
            )

        post_rid = list(fresh_info.get("runtime_id") or [])
        if not post_rid and not fresh_info.get("name") and not fresh_info.get("automation_id"):
            return (
                UIAOperationStatus.STALE_ELEMENT,
                com_defs.UIA_E_ELEMENTNOTAVAILABLE,
                "Post-realization element identity became unavailable",
                None,
                None,
            )
        if elem_info.get("automation_id") and str(fresh_info.get("automation_id") or "") != str(elem_info.get("automation_id")):
            return (
                UIAOperationStatus.STALE_ELEMENT,
                com_defs.UIA_E_ELEMENTNOTAVAILABLE,
                "Virtualized item recycled: post-realization automation_id drifted",
                None,
                None,
            )
        if elem_info.get("name") and str(fresh_info.get("name") or "") != str(elem_info.get("name")):
            return (
                UIAOperationStatus.STALE_ELEMENT,
                com_defs.UIA_E_ELEMENTNOTAVAILABLE,
                "Virtualized item recycled: post-realization name drifted",
                None,
                None,
            )

        verified = {
            "operation": "realize_virtualized_item",
            "realized": True,
            "reread_fresh": True,
            "re_resolved_in_tree": re_resolved_in_tree,
            "pre_runtime_id": pre_runtime_id,
            "runtime_id": post_rid,
            "pre_is_offscreen": pre_offscreen,
            "is_offscreen": bool(fresh_info.get("is_offscreen", False)),
            "pre_bounding_rectangle": pre_rect,
            "bounding_rectangle": list(fresh_info.get("bounding_rect") or []),
            "supported_patterns": list(fresh_info.get("supported_patterns") or []),
        }
        return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, fresh_info, verified

    def execute_find_virtualized_item(
        self,
        p_container: c_void_p,
        container_info: Dict[str, Any],
        hwnd: int,
        *,
        arguments: Dict[str, Any],
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Bounded virtualized child resolution using ItemContainerPattern::FindItemByProperty."""
        p_pat, err = self._get_pattern(
            p_container,
            com_defs.UIA_ItemContainerPatternId,
            "ItemContainerPattern",
        )
        if err or p_pat is None:
            return err[0], err[1], err[2], None, None  # type: ignore[index]

        target_name = (
            arguments.get("target_name")
            if arguments.get("target_name") is not None
            else (arguments.get("item_name") if arguments.get("item_name") is not None else arguments.get("name"))
        )
        target_auto_id = (
            arguments.get("target_automation_id")
            if arguments.get("target_automation_id") is not None
            else arguments.get("automation_id")
        )
        target_ctype = (
            arguments.get("target_control_type")
            if arguments.get("target_control_type") is not None
            else arguments.get("control_type")
        )
        raw_index = arguments.get("index")
        index = int(raw_index) if raw_index is not None else None
        realize = bool(arguments.get("realize", True))
        max_items = min(max(1, int(arguments.get("max_items", 50) or 50)), 200)
        has_filter = any(x is not None for x in (target_name, target_auto_id, target_ctype))

        acquired: List[c_void_p] = []
        proc_name = str(container_info.get("process_name") or self.get_process_name(hwnd))
        base_depth = int(container_info.get("depth", 1))

        try:
            pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
            find_fn = ctypes.WINFUNCTYPE(
                c_long,
                c_void_p,
                c_void_p,
                c_int,
                com_defs.VARIANT,
                POINTER(c_void_p),
            )(pat_vtbl[com_defs.IUIAutomationItemContainerPatternVtbl.FindItemByProperty])

            def _scan_with_property(prop_id: int, var_builder: Callable[[], com_defs.VARIANT]) -> Tuple[Optional[int], List[Tuple[c_void_p, Dict[str, Any]]], bool]:
                found_items: List[Tuple[c_void_p, Dict[str, Any]]] = []
                p_prev: Optional[c_void_p] = None
                truncated = False
                for _step_i in range(max_items + 1):
                    abort = self.check_abort(cancel_handle, cancel_flag)
                    if abort:
                        return com_defs.E_ABORT, [], False
                    var = var_builder()
                    p_found = c_void_p()
                    try:
                        hr_f = find_fn(p_pat, p_prev, c_int(prop_id), var, byref(p_found))
                    finally:
                        com_defs.clear_variant(var)
                    if com_defs.hr_failed(hr_f):
                        return hr_f, found_items, False
                    if not p_found.value:
                        break
                    if len(found_items) >= max_items:
                        com_defs.release_com(p_found)
                        truncated = True
                        break
                    acquired.append(p_found)
                    try:
                        probe = self._read_locator_probe_info(
                            p_found, hwnd, base_depth + 1, read_runtime_id=True
                        )
                    except Exception:
                        probe = {
                            "name": "",
                            "control_type": "",
                            "automation_id": "",
                            "class_name": "",
                            "hwnd": int(hwnd),
                            "process_id": int(container_info.get("process_id", 0)),
                            "depth": base_depth + 1,
                            "runtime_id": [],
                        }
                    probe["process_name"] = proc_name
                    found_items.append((p_found, probe))
                    p_prev = p_found
                return None, found_items, truncated

            hr_err: Optional[int] = None
            raw_candidates: List[Tuple[c_void_p, Dict[str, Any]]] = []
            truncated = False

            # Fast provider-indexed lookup when querying single AutomationId or Name
            used_indexed = False
            if target_auto_id is not None and target_name is None and target_ctype is None:
                used_indexed = True
                hr_err, raw_candidates, truncated = _scan_with_property(
                    com_defs.UIA_AutomationIdPropertyId,
                    lambda: com_defs.make_bstr_variant(str(target_auto_id)),
                )
            elif target_name is not None and target_auto_id is None and target_ctype is None:
                used_indexed = True
                hr_err, raw_candidates, truncated = _scan_with_property(
                    com_defs.UIA_NamePropertyId,
                    lambda: com_defs.make_bstr_variant(str(target_name)),
                )

            # Fallback to bounded sequential enumeration if indexed property unsupported or empty
            if not used_indexed or hr_err is not None or (has_filter and not raw_candidates):
                if hr_err == com_defs.E_ABORT:
                    return UIAOperationStatus.CANCELLED, com_defs.E_ABORT, "Aborted during virtualized item scan", None, None
                raw_candidates = []
                hr_err, raw_candidates, truncated = _scan_with_property(
                    0,
                    com_defs.make_empty_variant,
                )

            if hr_err == com_defs.E_ABORT:
                return UIAOperationStatus.CANCELLED, com_defs.E_ABORT, "Aborted during virtualized item scan", None, None
            if hr_err is not None and com_defs.hr_failed(hr_err) and not raw_candidates:
                u_hr = com_defs.hr_to_uint32(hr_err)
                st = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_err) else UIAOperationStatus.FAILED
                return st, hr_err, f"FindItemByProperty failed: hr={hex(u_hr)}", None, None

            scanned = len(raw_candidates)

            if not has_filter:
                items_out: List[Dict[str, Any]] = []
                for p_it, pr in raw_candidates:
                    if _is_password_info(pr):
                        continue
                    vpat = self._probe.probe_virtualized_item_pattern(p_it)
                    items_out.append({
                        "name": pr.get("name", "")[:MAX_PROPERTY_LENGTH],
                        "automation_id": pr.get("automation_id", ""),
                        "control_type": pr.get("control_type", ""),
                        "class_name": pr.get("class_name", ""),
                        "runtime_id": pr.get("runtime_id", []),
                        "is_virtualized": bool(vpat.get("supported", False)),
                    })
                return (
                    UIAOperationStatus.SUCCESS,
                    com_defs.S_OK,
                    None,
                    container_info,
                    {
                        "operation": "find_virtualized_item",
                        "pattern": "ItemContainerPattern",
                        "count": len(items_out),
                        "scanned": scanned,
                        "truncated": truncated,
                        "items": items_out,
                    },
                )

            matches = [
                (p_it, pr)
                for (p_it, pr) in raw_candidates
                if self._match_virtual_probe(
                    pr,
                    target_name=str(target_name) if target_name is not None else None,
                    target_auto_id=str(target_auto_id) if target_auto_id is not None else None,
                    target_ctype=target_ctype,
                )
            ]

            if not matches:
                return (
                    UIAOperationStatus.ELEMENT_NOT_FOUND,
                    com_defs.S_OK,
                    f"Virtualized item not found within container (scanned={scanned}, truncated={truncated})",
                    None,
                    None,
                )

            if len(matches) > 1 and index is None:
                return (
                    UIAOperationStatus.AMBIGUOUS_ELEMENT,
                    com_defs.S_OK,
                    f"Ambiguous virtualized lookup: matched {len(matches)} items inside container without index",
                    None,
                    None,
                )

            if index is not None:
                if index < 0 or index >= len(matches):
                    return (
                        UIAOperationStatus.ELEMENT_NOT_FOUND,
                        com_defs.S_OK,
                        f"Virtualized item index {index} out of range for {len(matches)} matches",
                        None,
                        None,
                    )
                chosen_elem, chosen_probe = matches[index]
            else:
                chosen_elem, chosen_probe = matches[0]

            if _is_password_info(chosen_probe):
                return (
                    UIAOperationStatus.ACCESS_DENIED,
                    com_defs.E_ACCESSDENIED,
                    "Virtualized target resolved to a password field (prohibited)",
                    None,
                    None,
                )

            vpat_probe = self._probe.probe_virtualized_item_pattern(chosen_elem)
            supports_vitem = bool(vpat_probe.get("supported", False))

            if realize and supports_vitem:
                st, hr_r, emsg, fresh_info, r_ver = self.execute_realize_virtualized_item(
                    chosen_elem,
                    chosen_probe,
                    hwnd,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                if st != UIAOperationStatus.SUCCESS or fresh_info is None:
                    return st, hr_r, emsg, None, None
                v_out = dict(r_ver or {})
                v_out["operation"] = "find_virtualized_item"
                v_out["found_via"] = "ItemContainerPattern"
                v_out["scanned"] = scanned
                return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, fresh_info, v_out

            # Either realize=False or provider returned an already-realized item
            full_info = self._read_element_info_and_runtime_id(chosen_elem, hwnd, base_depth + 1)
            full_info["process_name"] = proc_name
            if _is_password_info(full_info):
                return (
                    UIAOperationStatus.ACCESS_DENIED,
                    com_defs.E_ACCESSDENIED,
                    "Virtualized target resolved to a password field (prohibited)",
                    None,
                    None,
                )
            return (
                UIAOperationStatus.SUCCESS,
                com_defs.S_OK,
                None,
                full_info,
                {
                    "operation": "find_virtualized_item",
                    "found_via": "ItemContainerPattern",
                    "realized": False,
                    "supports_virtualized_item": supports_vitem,
                    "already_realized": not supports_vitem,
                    "scanned": scanned,
                    "runtime_id": list(full_info.get("runtime_id") or []),
                },
            )
        finally:
            for ptr in acquired:
                com_defs.release_com(ptr)
            com_defs.release_com(p_pat)

    def _read_selection_array(
        self,
        p_sel_pat: c_void_p,
        hwnd: int,
        *,
        max_items: int = 50,
    ) -> Tuple[Optional[int], List[Dict[str, Any]], int, bool]:
        """Read selected elements from IUIAutomationSelectionPattern::GetCurrentSelection."""
        pat_vtbl = ctypes.cast(p_sel_pat, POINTER(POINTER(c_void_p))).contents
        get_sel_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            pat_vtbl[com_defs.IUIAutomationSelectionPatternVtbl.GetCurrentSelection]
        )
        p_arr = c_void_p()
        hr = get_sel_fn(p_sel_pat, byref(p_arr))
        if com_defs.hr_failed(hr):
            return hr, [], 0, False
        if not p_arr.value:
            return None, [], 0, False

        items: List[Dict[str, Any]] = []
        total_len = 0
        truncated = False
        try:
            arr_vtbl = ctypes.cast(p_arr, POINTER(POINTER(c_void_p))).contents
            get_len = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                arr_vtbl[com_defs.IUIAutomationElementArrayVtbl.get_Length]
            )
            get_el = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, POINTER(c_void_p))(
                arr_vtbl[com_defs.IUIAutomationElementArrayVtbl.GetElement]
            )
            len_c = c_int(0)
            hr_len = get_len(p_arr, byref(len_c))
            if com_defs.hr_failed(hr_len):
                return hr_len, [], 0, False
            total_len = max(0, int(len_c.value))
            cap = min(total_len, max(1, min(int(max_items), 200)))
            truncated = total_len > cap
            for idx in range(cap):
                p_item = c_void_p()
                hr_el = get_el(p_arr, c_int(idx), byref(p_item))
                if com_defs.hr_failed(hr_el) or not p_item.value:
                    if p_item.value:
                        com_defs.release_com(p_item)
                    continue
                try:
                    pr = self._read_locator_probe_info(p_item, hwnd, 1, read_runtime_id=True)
                    if _is_password_info(pr):
                        items.append({"name": "<REDACTED>", "control_type": pr.get("control_type", ""), "is_password": True})
                    else:
                        items.append({
                            "name": str(pr.get("name") or "")[:MAX_PROPERTY_LENGTH],
                            "automation_id": str(pr.get("automation_id") or ""),
                            "control_type": str(pr.get("control_type") or ""),
                            "runtime_id": list(pr.get("runtime_id") or []),
                        })
                finally:
                    com_defs.release_com(p_item)
            return None, items, total_len, truncated
        finally:
            com_defs.release_com(p_arr)

    def _read_selection_container_meta(
        self,
        p_sel_item_pat: c_void_p,
        hwnd: int,
    ) -> Dict[str, Any]:
        """Inspect a SelectionItem's SelectionContainer capabilities and selection count."""
        pat_vtbl = ctypes.cast(p_sel_item_pat, POINTER(POINTER(c_void_p))).contents
        get_cont = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            pat_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.get_CurrentSelectionContainer]
        )
        p_cont = c_void_p()
        hr = get_cont(p_sel_item_pat, byref(p_cont))
        if com_defs.hr_failed(hr) or not p_cont.value:
            if p_cont.value:
                com_defs.release_com(p_cont)
            return {}
        try:
            c_probe = self._read_locator_probe_info(p_cont, hwnd, 1, read_runtime_id=True)
            sel_caps = self._probe.probe_selection_pattern(p_cont)
            out: Dict[str, Any] = {
                "container_name": c_probe.get("name", ""),
                "container_automation_id": c_probe.get("automation_id", ""),
                "container_control_type": c_probe.get("control_type", ""),
                "container_runtime_id": c_probe.get("runtime_id", []),
                "can_select_multiple": sel_caps.get("can_select_multiple"),
                "is_selection_required": sel_caps.get("is_selection_required"),
                "selected_count": None,
                "selected_items": [],
            }
            p_sel_pat, s_err = self._get_pattern(
                p_cont, com_defs.UIA_SelectionPatternId, "SelectionPattern"
            )
            if p_sel_pat is not None and not s_err:
                try:
                    hr_arr, items, total_len, _trunc = self._read_selection_array(p_sel_pat, hwnd, max_items=50)
                    if hr_arr is None:
                        out["selected_count"] = int(total_len)
                        out["selected_items"] = items
                finally:
                    com_defs.release_com(p_sel_pat)
            return out
        finally:
            com_defs.release_com(p_cont)

    def _resolve_child_item_in_subtree(
        self,
        p_root: c_void_p,
        root_info: Dict[str, Any],
        hwnd: int,
        *,
        target_name: Optional[str] = None,
        target_auto_id: Optional[str] = None,
        target_ctype: Optional[Union[int, str]] = None,
        require_pattern: Optional[UIAPatternType] = None,
        index: Optional[int] = None,
        max_nodes: int = 200,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[Optional[c_void_p], Optional[Dict[str, Any]], Optional[Tuple[UIAOperationStatus, str]]]:
        """Bounded BFS subtree search under `p_root`; skips root itself."""
        _, p_walker = self._ensure_automation()
        walker_vtbl = ctypes.cast(p_walker, POINTER(POINTER(c_void_p))).contents
        first_child = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            walker_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetFirstChildElement]
        )
        next_sibling = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            walker_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetNextSiblingElement]
        )
        acquired: List[c_void_p] = []
        matches: List[Tuple[c_void_p, Dict[str, Any]]] = []
        base_depth = int(root_info.get("depth", 1))
        proc_name = str(root_info.get("process_name") or self.get_process_name(hwnd))
        chosen_ptr_val: Optional[int] = None

        try:
            q: List[Tuple[c_void_p, int]] = [(p_root, 0)]
            visited = 0
            while q and visited < max_nodes:
                abort = self.check_abort(cancel_handle, cancel_flag)
                if abort:
                    return None, None, abort
                cur_ptr, rel_d = q.pop(0)
                if rel_d >= MAX_TREE_DEPTH:
                    continue
                p_child = c_void_p()
                hr_c = first_child(p_walker, cur_ptr, byref(p_child))
                while not com_defs.hr_failed(hr_c) and p_child.value and visited < max_nodes:
                    visited += 1
                    acquired.append(p_child)
                    try:
                        pr = self._read_locator_probe_info(
                            p_child, hwnd, base_depth + rel_d + 1, read_runtime_id=True
                        )
                    except Exception:
                        pr = {"name": "", "automation_id": "", "control_type": "", "class_name": "", "runtime_id": []}
                    pr["process_name"] = proc_name
                    if self._match_virtual_probe(
                        pr,
                        target_name=target_name,
                        target_auto_id=target_auto_id,
                        target_ctype=target_ctype,
                    ):
                        if require_pattern is not None:
                            pat_map = self._probe.probe_patterns(p_child, [require_pattern], verify_qi=False)
                            if pat_map.get(require_pattern):
                                matches.append((p_child, pr))
                        else:
                            matches.append((p_child, pr))
                    q.append((p_child, rel_d + 1))
                    p_next = c_void_p()
                    hr_c = next_sibling(p_walker, p_child, byref(p_next))
                    p_child = p_next
                if p_child.value and p_child not in acquired:
                    acquired.append(p_child)

            if not matches:
                return None, None, (
                    UIAOperationStatus.ELEMENT_NOT_FOUND,
                    f"Child item not found within subtree (visited={visited})",
                )
            if len(matches) > 1 and index is None:
                return None, None, (
                    UIAOperationStatus.AMBIGUOUS_ELEMENT,
                    f"Ambiguous child item: {len(matches)} matches without index",
                )
            if index is not None:
                if index < 0 or index >= len(matches):
                    return None, None, (
                        UIAOperationStatus.ELEMENT_NOT_FOUND,
                        f"Child index {index} out of range for {len(matches)} matches",
                    )
                chosen_el, chosen_pr = matches[index]
            else:
                chosen_el, chosen_pr = matches[0]

            if _is_password_info(chosen_pr):
                return None, None, (UIAOperationStatus.ACCESS_DENIED, "Target child item is a password field")

            full_info = self._read_element_info_and_runtime_id(chosen_el, hwnd, int(chosen_pr.get("depth", base_depth + 1)))
            full_info["process_name"] = proc_name
            if _is_password_info(full_info):
                return None, None, (UIAOperationStatus.ACCESS_DENIED, "Target child item is a password field")
            chosen_ptr_val = chosen_el.value
            return chosen_el, full_info, None
        finally:
            com_defs.release_com(p_walker)
            for ptr in acquired:
                if ptr.value and ptr.value != chosen_ptr_val:
                    com_defs.release_com(ptr)

    def execute_selection_readonly(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        hwnd: int,
        op: str,
        *,
        max_items: int = 50,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        """Execute SAFE read-only selection queries (`get_selection`, `get_selection_capabilities`)."""
        pats = list(elem_info.get("supported_patterns") or [])
        has_sel = "SelectionPattern" in pats
        has_item = "SelectionItemPattern" in pats

        if not has_sel and not has_item:
            return (
                UIAOperationStatus.UNSUPPORTED_PATTERN,
                com_defs.E_NOTIMPL,
                "Element supports neither SelectionPattern nor SelectionItemPattern",
                None,
            )

        verified: Dict[str, Any] = {
            "operation": op,
            "supports_selection": has_sel,
            "supports_selection_item": has_item,
            "supports_expand_collapse": "ExpandCollapsePattern" in pats,
            "runtime_id": list(elem_info.get("runtime_id") or []),
        }
        if "expand_collapse_state" in elem_info:
            verified["expand_collapse_state"] = elem_info["expand_collapse_state"]

        if has_sel:
            p_sel, err = self._get_pattern(p_elem, com_defs.UIA_SelectionPatternId, "SelectionPattern")
            if err or p_sel is None:
                return err[0], err[1], err[2], None  # type: ignore[index]
            try:
                sel_vtbl = ctypes.cast(p_sel, POINTER(POINTER(c_void_p))).contents
                get_multi = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                    sel_vtbl[com_defs.IUIAutomationSelectionPatternVtbl.get_CurrentCanSelectMultiple]
                )
                get_req = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                    sel_vtbl[com_defs.IUIAutomationSelectionPatternVtbl.get_CurrentIsSelectionRequired]
                )
                cm_c, req_c = c_int(0), c_int(0)
                get_multi(p_sel, byref(cm_c))
                get_req(p_sel, byref(req_c))
                verified["can_select_multiple"] = bool(cm_c.value)
                verified["is_selection_required"] = bool(req_c.value)

                hr_arr, items, total_len, trunc = self._read_selection_array(p_sel, hwnd, max_items=max_items)
                if hr_arr is not None and com_defs.hr_failed(hr_arr):
                    u_hr = com_defs.hr_to_uint32(hr_arr)
                    st = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_arr) else UIAOperationStatus.FAILED
                    return st, hr_arr, f"GetCurrentSelection failed: hr={hex(u_hr)}", None
                verified["selected_items"] = items
                verified["count"] = int(total_len)
                verified["truncated"] = bool(trunc)
            finally:
                com_defs.release_com(p_sel)

        if has_item:
            p_si, err_i = self._get_pattern(p_elem, com_defs.UIA_SelectionItemPatternId, "SelectionItemPattern")
            if err_i or p_si is None:
                return err_i[0], err_i[1], err_i[2], None  # type: ignore[index]
            try:
                si_vtbl = ctypes.cast(p_si, POINTER(POINTER(c_void_p))).contents
                get_isel = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                    si_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.get_CurrentIsSelected]
                )
                isel_c = c_int(0)
                hr_is = get_isel(p_si, byref(isel_c))
                if com_defs.hr_failed(hr_is):
                    u_hr = com_defs.hr_to_uint32(hr_is)
                    st = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_is) else UIAOperationStatus.FAILED
                    return st, hr_is, f"get_CurrentIsSelected failed: hr={hex(u_hr)}", None
                verified["is_selected"] = bool(isel_c.value)
                if not has_sel:
                    c_meta = self._read_selection_container_meta(p_si, hwnd)
                    if c_meta:
                        verified.update(c_meta)
                        verified["count"] = c_meta.get("selected_count", 0)
            finally:
                com_defs.release_com(p_si)

        return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified

    def prepare_selection_target(
        self,
        p_elem: c_void_p,
        elem_info: Dict[str, Any],
        hwnd: int,
        op: str,
        args: Dict[str, Any],
        *,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[
        Optional[Tuple[UIAOperationStatus, Optional[int], str]],
        c_void_p,
        Dict[str, Any],
        Dict[str, Any],
    ]:
        """
        Resolve target SelectionItem (handling ComboBox safe Expand or container item lookup)
        and enforce SelectionPattern capabilities BEFORE sending PREPARED / MUTATION_PERMIT.
        Caller takes ownership of any newly returned target COM pointer in ctx_meta['owned_ptrs'].
        """
        owned_ptrs: List[c_void_p] = []
        ctx_meta: Dict[str, Any] = {
            "owned_ptrs": owned_ptrs,
            "p_combobox": None,
            "expanded_by_us": False,
        }
        p_target = p_elem
        target_info = dict(elem_info)

        t_name = (
            args.get("target_name")
            if args.get("target_name") is not None
            else args.get("item_name")
        )
        t_auto_id = args.get("target_automation_id")
        t_idx = args.get("index")
        index_val = int(t_idx) if t_idx is not None else None
        realize_virt = bool(args.get("realize_if_virtualized", True))

        if op == "select_combobox_item":
            if t_name is None and t_auto_id is None and index_val is None and "SelectionItemPattern" not in target_info.get("supported_patterns", []):
                return (
                    (
                        UIAOperationStatus.FAILED,
                        com_defs.E_INVALIDARG,
                        "select_combobox_item requires item_name, target_name, target_automation_id, or index",
                    ),
                    p_target,
                    target_info,
                    ctx_meta,
                )

            if "SelectionItemPattern" not in target_info.get("supported_patterns", []):
                ctx_meta["p_combobox"] = p_elem
                p_child, child_info, child_err = self._resolve_child_item_in_subtree(
                    p_elem,
                    target_info,
                    hwnd,
                    target_name=str(t_name) if t_name is not None else None,
                    target_auto_id=str(t_auto_id) if t_auto_id is not None else None,
                    require_pattern=UIAPatternType.SELECTION_ITEM,
                    index=index_val,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                if p_child is None and child_err is not None and child_err[0] == UIAOperationStatus.ELEMENT_NOT_FOUND:
                    # Safe LOW-risk ComboBox expansion ONLY to reveal popup/dropdown items
                    if "ExpandCollapsePattern" in target_info.get("supported_patterns", []):
                        ec_cur = target_info.get("expand_collapse_state")
                        if ec_cur is None or int(ec_cur) == int(com_defs.ExpandCollapseState.COLLAPSED):
                            st_e, _hr_e, _msg_e, _ver_e = self.execute_expand_collapse(p_elem, target_info, "expand")
                            if st_e == UIAOperationStatus.SUCCESS:
                                ctx_meta["expanded_by_us"] = True
                                p_child, child_info, child_err = self._resolve_child_item_in_subtree(
                                    p_elem,
                                    target_info,
                                    hwnd,
                                    target_name=str(t_name) if t_name is not None else None,
                                    target_auto_id=str(t_auto_id) if t_auto_id is not None else None,
                                    require_pattern=UIAPatternType.SELECTION_ITEM,
                                    index=index_val,
                                    cancel_handle=cancel_handle,
                                    cancel_flag=cancel_flag,
                                )
                    # Fallback to ItemContainerPattern virtualized lookup if ComboBox/list virtualized
                    if (
                        p_child is None
                        and realize_virt
                        and "ItemContainerPattern" in target_info.get("supported_patterns", [])
                    ):
                        v_args = {
                            "target_name": t_name,
                            "target_automation_id": t_auto_id,
                            "index": index_val,
                            "max_items": int(args.get("max_items", 50) or 50),
                            "realize": True,
                        }
                        st_v, hr_v, msg_v, f_info, _v_ver = self.execute_find_virtualized_item(
                            p_elem, target_info, hwnd, arguments=v_args, cancel_handle=cancel_handle, cancel_flag=cancel_flag
                        )
                        if st_v == UIAOperationStatus.SUCCESS and f_info is not None:
                            rid = f_info.get("runtime_id") or []
                            re_loc = UIALocator(
                                hwnd=hwnd,
                                runtime_id=rid if rid else None,
                                automation_id=f_info.get("automation_id") or None,
                                element_name=f_info.get("name") or None,
                                require_unique=True,
                            )
                            p_child, child_info, child_err = self.resolve_element_once(
                                hwnd, re_loc, cancel_handle=cancel_handle, cancel_flag=cancel_flag
                            )
                        elif st_v != UIAOperationStatus.SUCCESS:
                            child_err = (st_v, msg_v or "Virtualized lookup failed")

                if p_child is None or child_info is None or child_err is not None:
                    st_f, msg_f = child_err if child_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, "ComboBox item not found")
                    return (st_f, com_defs.E_FAIL, msg_f), p_target, target_info, ctx_meta

                owned_ptrs.append(p_child)
                p_target = p_child
                target_info = child_info

        elif op in ("select_item", "add_to_selection", "remove_from_selection"):
            # Allow container locator + item_name/target_name OR direct item locator
            if "SelectionItemPattern" not in target_info.get("supported_patterns", []):
                if t_name is not None or t_auto_id is not None or index_val is not None:
                    p_child, child_info, child_err = self._resolve_child_item_in_subtree(
                        p_elem,
                        target_info,
                        hwnd,
                        target_name=str(t_name) if t_name is not None else None,
                        target_auto_id=str(t_auto_id) if t_auto_id is not None else None,
                        require_pattern=UIAPatternType.SELECTION_ITEM,
                        index=index_val,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                    if (
                        p_child is None
                        and realize_virt
                        and "ItemContainerPattern" in target_info.get("supported_patterns", [])
                    ):
                        v_args = {
                            "target_name": t_name,
                            "target_automation_id": t_auto_id,
                            "index": index_val,
                            "max_items": int(args.get("max_items", 50) or 50),
                            "realize": True,
                        }
                        st_v, _hr_v, msg_v, f_info, _v_ver = self.execute_find_virtualized_item(
                            p_elem, target_info, hwnd, arguments=v_args, cancel_handle=cancel_handle, cancel_flag=cancel_flag
                        )
                        if st_v == UIAOperationStatus.SUCCESS and f_info is not None:
                            rid = f_info.get("runtime_id") or []
                            re_loc = UIALocator(
                                hwnd=hwnd,
                                runtime_id=rid if rid else None,
                                automation_id=f_info.get("automation_id") or None,
                                element_name=f_info.get("name") or None,
                                require_unique=True,
                            )
                            p_child, child_info, child_err = self.resolve_element_once(
                                hwnd, re_loc, cancel_handle=cancel_handle, cancel_flag=cancel_flag
                            )
                        elif st_v != UIAOperationStatus.SUCCESS:
                            child_err = (st_v, msg_v or "Virtualized item lookup failed")

                    if p_child is None or child_info is None or child_err is not None:
                        st_f, msg_f = child_err if child_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, "Selection item not found")
                        return (st_f, com_defs.E_FAIL, msg_f), p_target, target_info, ctx_meta
                    owned_ptrs.append(p_child)
                    p_target = p_child
                    target_info = child_info

        if _is_password_info(target_info):
            return (
                (UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Password control prohibited for selection"),
                p_target,
                target_info,
                ctx_meta,
            )

        if "SelectionItemPattern" not in target_info.get("supported_patterns", []):
            return (
                (
                    UIAOperationStatus.UNSUPPORTED_PATTERN,
                    com_defs.E_NOTIMPL,
                    f"Element ({target_info.get('control_type', '')}) does not support SelectionItemPattern",
                ),
                p_target,
                target_info,
                ctx_meta,
            )

        # Read pre-selection state + container capabilities BEFORE PREPARED/permit
        p_si, err_si = self._get_pattern(p_target, com_defs.UIA_SelectionItemPatternId, "SelectionItemPattern")
        if err_si or p_si is None:
            return err_si, p_target, target_info, ctx_meta
        try:
            si_vtbl = ctypes.cast(p_si, POINTER(POINTER(c_void_p))).contents
            get_isel = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                si_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.get_CurrentIsSelected]
            )
            isel_c = c_int(0)
            hr_is = get_isel(p_si, byref(isel_c))
            if com_defs.hr_failed(hr_is):
                u_hr = com_defs.hr_to_uint32(hr_is)
                st_s = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_is) else UIAOperationStatus.FAILED
                return (st_s, hr_is, f"get_CurrentIsSelected failed: hr={hex(u_hr)}"), p_target, target_info, ctx_meta
            pre_selected = bool(isel_c.value)
            target_info["is_selected"] = pre_selected
            target_info["pre_is_selected"] = pre_selected

            c_meta = self._read_selection_container_meta(p_si, hwnd)
            if c_meta:
                target_info["can_select_multiple"] = c_meta.get("can_select_multiple")
                target_info["is_selection_required"] = c_meta.get("is_selection_required")
                target_info["pre_selection_count"] = c_meta.get("selected_count")
                target_info["selection_container"] = {
                    "name": c_meta.get("container_name", ""),
                    "automation_id": c_meta.get("container_automation_id", ""),
                    "control_type": c_meta.get("container_control_type", ""),
                }

            # Capability validation BEFORE MUTATION_PERMIT
            if op == "add_to_selection":
                if c_meta.get("can_select_multiple") is False:
                    return (
                        (
                            UIAOperationStatus.UNSUPPORTED_PATTERN,
                            com_defs.E_NOTIMPL,
                            "Container does not support multiple selection (CanSelectMultiple=False)",
                        ),
                        p_target,
                        target_info,
                        ctx_meta,
                    )
            elif op == "remove_from_selection":
                if c_meta.get("is_selection_required") is True:
                    cnt = c_meta.get("selected_count")
                    if (pre_selected and cnt is not None and int(cnt) <= 1) or (not pre_selected and cnt is not None and int(cnt) == 0):
                        return (
                            (
                                UIAOperationStatus.FAILED,
                                com_defs.E_FAIL,
                                "Cannot remove last selected item when IsSelectionRequired=True",
                            ),
                            p_target,
                            target_info,
                            ctx_meta,
                        )
        finally:
            com_defs.release_com(p_si)

        return None, p_target, target_info, ctx_meta

    def execute_selection_mutation(
        self,
        p_target: c_void_p,
        target_info: Dict[str, Any],
        hwnd: int,
        op: str,
        *,
        p_combobox: Optional[c_void_p] = None,
        collapse_after: bool = True,
        expanded_by_us: bool = False,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        """Execute Select / AddToSelection / RemoveFromSelection after MUTATION_PERMIT + verify."""
        p_si, err = self._get_pattern(p_target, com_defs.UIA_SelectionItemPatternId, "SelectionItemPattern")
        if err or p_si is None:
            return err[0], err[1], err[2], None  # type: ignore[index]

        pre_selected = bool(target_info.get("pre_is_selected", target_info.get("is_selected", False)))
        try:
            si_vtbl = ctypes.cast(p_si, POINTER(POINTER(c_void_p))).contents
            if op in ("select_item", "select_combobox_item"):
                mut_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                    si_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.Select]
                )
            elif op == "add_to_selection":
                mut_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                    si_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.AddToSelection]
                )
            elif op == "remove_from_selection":
                mut_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                    si_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.RemoveFromSelection]
                )
            else:
                return UIAOperationStatus.FAILED, com_defs.E_INVALIDARG, f"Unknown selection op: {op}", None

            hr = mut_fn(p_si)
            if com_defs.hr_failed(hr):
                u_hr = com_defs.hr_to_uint32(hr)
                st = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr) else UIAOperationStatus.FAILED
                return st, hr, f"{op} failed: hr={hex(u_hr)}", None

            # Post-selection verification
            get_isel = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                si_vtbl[com_defs.IUIAutomationSelectionItemPatternVtbl.get_CurrentIsSelected]
            )
            post_c = c_int(-1)
            hr_post = get_isel(p_si, byref(post_c))
            if com_defs.hr_failed(hr_post):
                u_hr = com_defs.hr_to_uint32(hr_post)
                st = UIAOperationStatus.STALE_ELEMENT if com_defs.is_stale_hresult(hr_post) else UIAOperationStatus.FAILED
                return st, hr_post, f"Post-selection get_CurrentIsSelected failed: hr={hex(u_hr)}", None
            post_selected = bool(post_c.value)
            want_selected = op != "remove_from_selection"
            c_meta = self._read_selection_container_meta(p_si, hwnd)

            collapsed_done = False
            if op == "select_combobox_item" and collapse_after and p_combobox is not None:
                p_ec, _ec_err = self._get_pattern(
                    p_combobox, com_defs.UIA_ExpandCollapsePatternId, "ExpandCollapsePattern"
                )
                if p_ec is not None:
                    try:
                        ec_vtbl = ctypes.cast(p_ec, POINTER(POINTER(c_void_p))).contents
                        get_ec = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
                            ec_vtbl[com_defs.IUIAutomationExpandCollapsePatternVtbl.get_CurrentExpandCollapseState]
                        )
                        coll_fn = ctypes.WINFUNCTYPE(c_long, c_void_p)(
                            ec_vtbl[com_defs.IUIAutomationExpandCollapsePatternVtbl.Collapse]
                        )
                        cur_ec = c_int(-1)
                        get_ec(p_ec, byref(cur_ec))
                        if int(cur_ec.value) != int(com_defs.ExpandCollapseState.COLLAPSED):
                            if not com_defs.hr_failed(coll_fn(p_ec)):
                                collapsed_done = True
                    finally:
                        com_defs.release_com(p_ec)

            verified = {
                "operation": op,
                "is_selected": post_selected,
                "pre_is_selected": pre_selected,
                "selected_name": target_info.get("name", ""),
                "selected_automation_id": target_info.get("automation_id", ""),
                "selected_items": c_meta.get("selected_items", []),
                "selected_count": c_meta.get("selected_count"),
                "can_select_multiple": c_meta.get("can_select_multiple"),
                "is_selection_required": c_meta.get("is_selection_required"),
                "expanded_for_discovery": bool(expanded_by_us),
                "collapsed_after": bool(collapsed_done),
                "noop": bool(post_selected == pre_selected and op == "remove_from_selection" and not pre_selected),
                "runtime_id": list(target_info.get("runtime_id") or []),
            }
            if post_selected != want_selected:
                return (
                    UIAOperationStatus.FAILED,
                    com_defs.E_FAIL,
                    f"Post-selection state mismatch: expected is_selected={want_selected}, got {post_selected}",
                    verified,
                )
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, verified
        finally:
            com_defs.release_com(p_si)

    def _check_window_menu_safety(
        self,
        hwnd: int,
        locator: Optional[UIALocator] = None,
    ) -> Tuple[Optional[str], int, Optional[Tuple[UIAOperationStatus, str]]]:
        """Validate target window existence, security boundaries, and PID/title pins."""
        import win32gui
        import win32process

        if not win32gui.IsWindow(hwnd):
            return None, 0, (UIAOperationStatus.TARGET_UNAVAILABLE, f"Window HWND {hwnd} does not exist")
        if locator is not None and locator.hwnd is not None and locator.hwnd != hwnd:
            return None, 0, (UIAOperationStatus.ACCESS_DENIED, "Cross-window locator hwnd mismatch")
        proc_name = self.get_process_name(hwnd)
        title = win32gui.GetWindowText(hwnd) or ""
        cls = win32gui.GetClassName(hwnd) or ""
        if _is_secure_desktop_window(hwnd, title, cls, proc_name):
            return None, 0, (UIAOperationStatus.ACCESS_DENIED, "Target is a protected/secure desktop window")
        try:
            _, target_pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            target_pid = 0
        if locator is not None:
            if locator.pid is not None and target_pid != locator.pid:
                return None, 0, (
                    UIAOperationStatus.TARGET_UNAVAILABLE,
                    f"Process PID mismatch: expected {locator.pid}, window has {target_pid}",
                )
            if locator.process_name and proc_name and proc_name.lower() != locator.process_name.lower():
                return None, 0, (
                    UIAOperationStatus.TARGET_UNAVAILABLE,
                    f"Process name mismatch: expected {locator.process_name!r}, window has {proc_name!r}",
                )
            if locator.expected_window_title and locator.expected_window_title not in title:
                return None, 0, (
                    UIAOperationStatus.TARGET_UNAVAILABLE,
                    "Window title changed; expected_window_title mismatch",
                )
        return proc_name, int(target_pid), None

    def _get_window_element(self, hwnd: int) -> Tuple[Optional[c_void_p], Optional[str]]:
        if self._p_uia is None:
            self.init_com()
        assert self._p_uia is not None
        p_uia = self._p_uia
        uia_vtbl = ctypes.cast(p_uia, POINTER(POINTER(c_void_p))).contents
        elem_from_hwnd = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.ElementFromHandle]
        )
        p_root = c_void_p()
        hr = elem_from_hwnd(p_uia, c_void_p(hwnd), byref(p_root))
        if com_defs.hr_failed(hr) or not p_root.value:
            if p_root.value:
                com_defs.release_com(p_root)
            return None, f"ElementFromHandle failed hr={hex(com_defs.hr_to_uint32(hr))}"
        return p_root, None

    def _collect_menu_children(
        self,
        p_scope_root: c_void_p,
        hwnd: int,
        *,
        target_pid: int,
        proc_name: str,
        max_depth: int = 3,
        max_items: int = 100,
        include_transient_popups: bool = True,
        menu_types_only: bool = True,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[List[Tuple[c_void_p, Dict[str, Any]]], bool, Optional[Tuple[UIAOperationStatus, str]]]:
        """
        Bounded BFS collecting child menu items under `p_scope_root` (plus optional
        same-PID transient `#32768` / UIA `Menu` popups). Caller owns all returned
        COM pointers and MUST release them.
        """
        p_uia, p_walker = self._ensure_automation()
        w_vtbl = ctypes.cast(p_walker, POINTER(POINTER(c_void_p))).contents
        first_child = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            w_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetFirstChildElement]
        )
        next_sibling = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(
            w_vtbl[com_defs.IUIAutomationTreeWalkerVtbl.GetNextSiblingElement]
        )
        cap_items = min(max(1, int(max_items)), 200)
        cap_depth = min(max(1, int(max_depth)), 6)
        acquired: List[c_void_p] = []
        retained_vals: Set[int] = set()
        seen_runtime_ids: Set[Tuple[int, ...]] = set()
        results: List[Tuple[c_void_p, Dict[str, Any]]] = []
        truncated = False
        visited = 0

        def _walk_subtree(root_ptr: c_void_p, walk_depth: int, skip_non_menu: bool) -> Optional[Tuple[UIAOperationStatus, str]]:
            nonlocal visited, truncated
            q: List[Tuple[c_void_p, int]] = [(root_ptr, 0)]
            while q and visited < 250 and len(results) < cap_items:
                abort = self.check_abort(cancel_handle, cancel_flag)
                if abort:
                    return abort
                cur_p, d = q.pop(0)
                if d >= walk_depth:
                    continue
                p_child = c_void_p()
                hr_c = first_child(p_walker, cur_p, byref(p_child))
                while not com_defs.hr_failed(hr_c) and p_child.value and visited < 250:
                    visited += 1
                    acquired.append(p_child)
                    try:
                        pr = self._read_locator_probe_info(p_child, hwnd, d + 1, read_runtime_id=True)
                    except Exception:
                        pr = {"name": "", "automation_id": "", "control_type": "", "class_name": "", "runtime_id": []}
                    pr["process_name"] = proc_name
                    ctype = str(pr.get("control_type") or "")
                    is_menu_ct = ctype in ("MenuItem", "Menu", "MenuBar")
                    if is_menu_ct or not skip_non_menu:
                        if ctype == "MenuItem" or (not skip_non_menu and is_menu_ct):
                            rid_key = tuple(int(x) for x in (pr.get("runtime_id") or []))
                            # Deduplicate identical COM runtime_id projections without collapsing distinct duplicate items
                            if not rid_key or rid_key not in seen_runtime_ids:
                                if rid_key:
                                    seen_runtime_ids.add(rid_key)
                                if len(results) < cap_items:
                                    results.append((p_child, pr))
                                    if p_child.value:
                                        retained_vals.add(int(p_child.value))
                                else:
                                    truncated = True
                                    break
                    # Descend into MenuBar/Menu/Pane/Group, or into MenuItem only when max_depth > 1
                    if ctype in ("MenuBar", "Menu", "Pane", "Group", "Custom", "Window") or (d == 0 and ctype != "MenuItem"):
                        q.append((p_child, d + 1))
                    elif ctype == "MenuItem" and walk_depth > 1 and not menu_types_only:
                        q.append((p_child, d + 1))
                    p_next = c_void_p()
                    hr_c = next_sibling(p_walker, p_child, byref(p_next))
                    p_child = p_next
                if p_child.value and p_child not in acquired:
                    acquired.append(p_child)
            if visited >= 250:
                truncated = True
            return None

        try:
            abort_err = _walk_subtree(p_scope_root, cap_depth, skip_non_menu=menu_types_only)
            if abort_err:
                return [], False, abort_err

            # Inspect detached same-PID popup menus (#32768 / WPF Popup Menu) ONLY when p_scope_root itself yielded no menu items
            if include_transient_popups and target_pid > 0 and len(results) == 0 and len(results) < cap_items:
                uia_vtbl = ctypes.cast(p_uia, POINTER(POINTER(c_void_p))).contents
                get_root_fn = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
                    uia_vtbl[com_defs.IUIAutomationVtbl.GetRootElement]
                )
                p_desktop = c_void_p()
                hr_r = get_root_fn(p_uia, byref(p_desktop))
                if not com_defs.hr_failed(hr_r) and p_desktop.value:
                    acquired.append(p_desktop)
                    p_win = c_void_p()
                    hr_w = first_child(p_walker, p_desktop, byref(p_win))
                    win_checked = 0
                    while not com_defs.hr_failed(hr_w) and p_win.value and win_checked < 30:
                        win_checked += 1
                        acquired.append(p_win)
                        try:
                            w_pr = self._read_locator_probe_info(p_win, hwnd, 0, read_runtime_id=False)
                            w_hwnd = self._probe.probe_property(p_win, com_defs.UIA_NativeWindowHandlePropertyId)
                        except Exception:
                            w_pr = {}
                            w_hwnd = 0
                        if (
                            int(w_pr.get("process_id") or 0) == target_pid
                            and int(w_hwnd or 0) != int(hwnd)
                            and (
                                w_pr.get("control_type") in ("Menu", "Window", "Pane")
                                or w_pr.get("class_name") in ("#32768", "Popup")
                            )
                        ):
                            pre_cnt = len(results)
                            abort_err2 = _walk_subtree(p_win, 3, skip_non_menu=True)
                            if abort_err2:
                                return [], False, abort_err2
                            if len(results) > pre_cnt:
                                break
                        p_wnext = c_void_p()
                        hr_w = next_sibling(p_walker, p_win, byref(p_wnext))
                        p_win = p_wnext
                    if p_win.value and p_win not in acquired:
                        acquired.append(p_win)

            return results, truncated, None
        except Exception as exc:
            for ptr in acquired:
                com_defs.release_com(ptr)
            retained_vals.clear()
            return [], False, (UIAOperationStatus.FAILED, f"Menu discovery error: {exc}")
        finally:
            com_defs.release_com(p_walker)
            for ptr in acquired:
                if ptr.value and int(ptr.value) not in retained_vals:
                    com_defs.release_com(ptr)

    @staticmethod
    def _match_menu_segment(
        candidates: List[Tuple[c_void_p, Dict[str, Any]]],
        segment_label: str,
        *,
        index: Optional[int] = None,
    ) -> Tuple[Optional[Tuple[c_void_p, Dict[str, Any]]], Optional[Tuple[UIAOperationStatus, str]]]:
        want = str(segment_label or "").strip()
        exact = [
            (p, pr)
            for (p, pr) in candidates
            if str(pr.get("name") or "").strip() == want or str(pr.get("automation_id") or "").strip() == want
        ]
        if not exact:
            # Support standard Win32 '&File' accelerator stripped match ONLY if unambiguous
            exact = [
                (p, pr)
                for (p, pr) in candidates
                if str(pr.get("name") or "").replace("&", "").strip() == want
            ]
        if not exact:
            return None, (
                UIAOperationStatus.ELEMENT_NOT_FOUND,
                f"Menu item {segment_label!r} not found among {len(candidates)} visible items",
            )
        if len(exact) > 1 and index is None:
            return None, (
                UIAOperationStatus.AMBIGUOUS_ELEMENT,
                f"Ambiguous menu item {segment_label!r}: matched {len(exact)} items without index",
            )
        if index is not None:
            if index < 0 or index >= len(exact):
                return None, (
                    UIAOperationStatus.ELEMENT_NOT_FOUND,
                    f"Menu item index {index} out of range for {len(exact)} matches",
                )
            chosen = exact[index]
        else:
            chosen = exact[0]
        if _is_password_info(chosen[1]):
            return None, (UIAOperationStatus.ACCESS_DENIED, f"Menu item {segment_label!r} is password/PIN restricted")
        return chosen, None

    def _summarize_menu_candidates(
        self,
        candidates: List[Tuple[c_void_p, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for p_item, pr in candidates:
            if _is_password_info(pr):
                continue
            ec_probe = self._probe.probe_expand_collapse_pattern(p_item)
            inv_probe = self._probe.probe_patterns(p_item, [UIAPatternType.INVOKE, UIAPatternType.TOGGLE], verify_qi=False)
            pats: List[str] = []
            if ec_probe.get("supported"):
                pats.append("ExpandCollapsePattern")
            if inv_probe.get(UIAPatternType.INVOKE):
                pats.append("InvokePattern")
            if inv_probe.get(UIAPatternType.TOGGLE):
                pats.append("TogglePattern")
            out.append({
                "name": str(pr.get("name") or "")[:MAX_PROPERTY_LENGTH],
                "automation_id": str(pr.get("automation_id") or ""),
                "control_type": str(pr.get("control_type") or ""),
                "runtime_id": list(pr.get("runtime_id") or []),
                "expand_collapse_state": ec_probe.get("expand_collapse_state"),
                "has_submenu": bool(ec_probe.get("supported") and not ec_probe.get("is_leaf_node")),
                "supported_patterns": pats,
            })
        return out

    def execute_find_menu_items(
        self,
        hwnd: int,
        locator: UIALocator,
        args: Dict[str, Any],
        *,
        p_resolved_scope: Optional[c_void_p] = None,
        resolved_info: Optional[Dict[str, Any]] = None,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """SAFE read-only discovery of hierarchical menu items without invoking consequential items."""
        proc_name, target_pid, w_err = self._check_window_menu_safety(hwnd, locator)
        if w_err or proc_name is None:
            st, msg = w_err if w_err else (UIAOperationStatus.TARGET_UNAVAILABLE, "Window check failed")
            return st, com_defs.E_FAIL, msg, None, None

        max_items = min(max(1, int(args.get("max_items", 100) or 100)), 200)
        max_depth = min(max(1, int(args.get("max_depth", 3) or 3)), 6)
        menu_path = args.get("menu_path")

        if menu_path:
            # Pure navigation down submenu path ONLY before reading leaf children
            st_n, hr_n, msg_n, nav_elem, nav_ver = self.execute_navigate_menu_path(
                hwnd,
                locator,
                {
                    "menu_path": list(menu_path),
                    "max_items": max_items,
                    "collapse_after": bool(args.get("collapse_after", False)),
                    "expand_last": True,
                },
                p_resolved_scope=p_resolved_scope,
                resolved_info=resolved_info,
                cancel_handle=cancel_handle,
                cancel_flag=cancel_flag,
            )
            if st_n != UIAOperationStatus.SUCCESS or nav_ver is None:
                return st_n, hr_n, msg_n, None, None
            items = list(nav_ver.get("submenu_items") or [])
            return (
                UIAOperationStatus.SUCCESS,
                com_defs.S_OK,
                None,
                nav_elem,
                {
                    "operation": "find_menu_items",
                    "menu_path": list(menu_path),
                    "items": items,
                    "count": len(items),
                    "truncated": bool(nav_ver.get("truncated", False)),
                },
            )

        own_root = False
        scope_ptr = p_resolved_scope
        if scope_ptr is None:
            scope_ptr, r_err = self._get_window_element(hwnd)
            if r_err or scope_ptr is None:
                return UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, r_err or "Cannot inspect window menus", None, None
            own_root = True

        try:
            cands, truncated, c_err = self._collect_menu_children(
                scope_ptr,
                hwnd,
                target_pid=target_pid,
                proc_name=proc_name,
                max_depth=max_depth,
                max_items=max_items,
                include_transient_popups=True,
                cancel_handle=cancel_handle,
                cancel_flag=cancel_flag,
            )
            if c_err:
                return c_err[0], com_defs.E_FAIL, c_err[1], None, None
            try:
                items = self._summarize_menu_candidates(cands)
            finally:
                for p_c, _ in cands:
                    com_defs.release_com(p_c)
            out_elem = resolved_info or {
                "hwnd": int(hwnd),
                "process_id": target_pid,
                "process_name": proc_name,
                "control_type": "MenuBar",
                "name": "",
                "automation_id": "",
                "is_password": False,
            }
            return (
                UIAOperationStatus.SUCCESS,
                com_defs.S_OK,
                None,
                out_elem,
                {
                    "operation": "find_menu_items",
                    "items": items,
                    "count": len(items),
                    "truncated": bool(truncated),
                },
            )
        finally:
            if own_root and scope_ptr is not None:
                com_defs.release_com(scope_ptr)

    def execute_navigate_menu_path(
        self,
        hwnd: int,
        locator: UIALocator,
        args: Dict[str, Any],
        *,
        p_resolved_scope: Optional[c_void_p] = None,
        resolved_info: Optional[Dict[str, Any]] = None,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
        return_leaf_ptr: bool = False,
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """
        Bounded LOW-risk hierarchical menu navigation (`ExpandCollapsePattern::Expand()` ONLY;
        NEVER calls Invoke/Toggle during navigation). Re-resolves fresh handles on every
        submenu transition including dynamically populated submenus and same-PID popups.
        """
        proc_name, target_pid, w_err = self._check_window_menu_safety(hwnd, locator)
        if w_err or proc_name is None:
            st, msg = w_err if w_err else (UIAOperationStatus.TARGET_UNAVAILABLE, "Window check failed")
            return st, com_defs.E_FAIL, msg, None, None

        menu_path = [str(s).strip() for s in (args.get("menu_path") or []) if str(s).strip()]
        if not menu_path or len(menu_path) > 6:
            return UIAOperationStatus.FAILED, com_defs.E_INVALIDARG, "navigate_menu_path requires 1..6 non-empty segments", None, None
        for seg in menu_path:
            if any(t in seg.lower() for t in ("password", "passwd", "passcode", "pin")):
                return UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, f"Menu segment {seg!r} is restricted", None, None

        max_items = min(max(1, int(args.get("max_items", 100) or 100)), 200)
        expand_last = bool(args.get("expand_last", True))
        collapse_after = bool(args.get("collapse_after", False))
        index_arg = args.get("index")
        index_val = int(index_arg) if index_arg is not None else None

        owned_ptrs: List[c_void_p] = []
        expanded_nodes: List[c_void_p] = []
        cur_scope = p_resolved_scope
        if cur_scope is None:
            cur_scope, r_err = self._get_window_element(hwnd)
            if r_err or cur_scope is None:
                return UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, r_err or "Cannot resolve window menu root", None, None
            owned_ptrs.append(cur_scope)

        traversed: List[str] = []
        leaf_ptr: Optional[c_void_p] = None
        leaf_info: Optional[Dict[str, Any]] = None
        submenu_items: List[Dict[str, Any]] = []
        truncated_final = False

        try:
            for seg_idx, seg_name in enumerate(menu_path):
                abort = self.check_abort(cancel_handle, cancel_flag)
                if abort:
                    return abort[0], com_defs.E_ABORT, abort[1], None, None

                walk_depth = (4 if p_resolved_scope is None else 3) if seg_idx == 0 else 3
                cands, _trunc, c_err = self._collect_menu_children(
                    cur_scope,
                    hwnd,
                    target_pid=target_pid,
                    proc_name=proc_name,
                    max_depth=walk_depth,
                    max_items=max_items,
                    include_transient_popups=(seg_idx > 0 or p_resolved_scope is None),
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                if c_err:
                    return c_err[0], com_defs.E_FAIL, c_err[1], None, None

                use_idx = index_val if seg_idx == len(menu_path) - 1 else None
                chosen, m_err = self._match_menu_segment(cands, seg_name, index=use_idx)
                chosen_ptr = chosen[0] if chosen is not None else None
                for p_c, _ in cands:
                    if chosen_ptr is None or int(p_c.value) != int(chosen_ptr.value):
                        com_defs.release_com(p_c)
                if m_err or chosen is None or chosen_ptr is None:
                    st_m, msg_m = m_err if m_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, f"Menu segment {seg_name!r} not found")
                    return st_m, com_defs.S_OK, msg_m, None, None

                owned_ptrs.append(chosen_ptr)
                traversed.append(seg_name)
                try:
                    fresh_info = self._read_element_info_and_runtime_id(chosen_ptr, hwnd, seg_idx + 1)
                except Exception as exc_r:
                    st_r = UIAOperationStatus.STALE_ELEMENT if "STALE:" in str(exc_r) else UIAOperationStatus.TARGET_UNAVAILABLE
                    return st_r, com_defs.E_FAIL, f"Failed reading menu item {seg_name!r}: {exc_r}", None, None
                fresh_info["process_name"] = proc_name
                if _is_password_info(fresh_info):
                    return UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Menu item is password/PIN restricted", None, None

                is_last = seg_idx == len(menu_path) - 1
                supports_ec = "ExpandCollapsePattern" in (fresh_info.get("supported_patterns") or [])

                if (not is_last) or (is_last and expand_last and supports_ec):
                    if not supports_ec:
                        return (
                            UIAOperationStatus.UNSUPPORTED_PATTERN,
                            com_defs.E_NOTIMPL,
                            f"Submenu {seg_name!r} does not support ExpandCollapsePattern",
                            None,
                            None,
                        )
                    ec_state_before = fresh_info.get("expand_collapse_state")
                    if ec_state_before != int(com_defs.ExpandCollapseState.LEAF_NODE):
                        if ec_state_before != int(com_defs.ExpandCollapseState.EXPANDED):
                            st_e, hr_e, msg_e, _v_e = self.execute_expand_collapse(chosen_ptr, fresh_info, "expand")
                            if st_e != UIAOperationStatus.SUCCESS:
                                return st_e, hr_e, msg_e, None, None
                            expanded_nodes.append(chosen_ptr)

                        # Wait briefly for dynamically populated submenu items while checking abort
                        poll_end = time.perf_counter() + 0.35
                        sub_cands: List[Tuple[c_void_p, Dict[str, Any]]] = []
                        while True:
                            abort = self.check_abort(cancel_handle, cancel_flag)
                            if abort:
                                return abort[0], com_defs.E_ABORT, abort[1], None, None
                            sub_cands, truncated_final, sub_err = self._collect_menu_children(
                                chosen_ptr,
                                hwnd,
                                target_pid=target_pid,
                                proc_name=proc_name,
                                max_depth=2,
                                max_items=max_items,
                                include_transient_popups=True,
                                cancel_handle=cancel_handle,
                                cancel_flag=cancel_flag,
                            )
                            if sub_err or sub_cands or time.perf_counter() >= poll_end:
                                break
                            time.sleep(0.02)
                        try:
                            submenu_items = self._summarize_menu_candidates(sub_cands) if is_last else []
                        finally:
                            for p_sc, _ in sub_cands:
                                com_defs.release_com(p_sc)

                        # Refresh info after expansion
                        try:
                            fresh_info = self._read_element_info_and_runtime_id(chosen_ptr, hwnd, seg_idx + 1)
                        except Exception as exc_r:
                            st_r = UIAOperationStatus.STALE_ELEMENT if "STALE:" in str(exc_r) else UIAOperationStatus.TARGET_UNAVAILABLE
                            return st_r, com_defs.E_FAIL, f"Failed refreshing submenu {seg_name!r}: {exc_r}", None, None
                        fresh_info["process_name"] = proc_name

                if is_last:
                    leaf_ptr = chosen_ptr
                    leaf_info = fresh_info
                else:
                    cur_scope = chosen_ptr

            if collapse_after:
                for p_exp in reversed(expanded_nodes):
                    try:
                        self.execute_expand_collapse(p_exp, {}, "collapse")
                    except Exception:
                        pass

            verified_out: Dict[str, Any] = {
                "operation": "navigate_menu_path",
                "traversed_path": list(traversed),
                "depth": len(traversed),
                "leaf_name": (leaf_info or {}).get("name", ""),
                "leaf_automation_id": (leaf_info or {}).get("automation_id", ""),
                "expand_collapse_state": (leaf_info or {}).get("expand_collapse_state"),
                "runtime_id": list((leaf_info or {}).get("runtime_id") or []),
                "submenu_items": submenu_items,
                "submenu_count": len(submenu_items),
                "truncated": bool(truncated_final),
                "collapsed_after": bool(collapse_after),
                "invoked_consequential": False,
            }
            if return_leaf_ptr and leaf_ptr is not None:
                verified_out["_leaf_ptr"] = leaf_ptr
            return UIAOperationStatus.SUCCESS, com_defs.S_OK, None, leaf_info, verified_out
        finally:
            keep_val = int(leaf_ptr.value) if (return_leaf_ptr and leaf_ptr is not None and leaf_ptr.value) else None
            for ptr in owned_ptrs:
                if ptr.value and int(ptr.value) != keep_val:
                    com_defs.release_com(ptr)

    def prepare_menu_activation(
        self,
        hwnd: int,
        locator: UIALocator,
        args: Dict[str, Any],
        *,
        p_resolved_elem: Optional[c_void_p] = None,
        resolved_elem_info: Optional[Dict[str, Any]] = None,
        leaf_locator: Optional[UIALocator] = None,
        cancel_handle: Optional[int] = None,
        cancel_flag: Optional[threading.Event] = None,
    ) -> Tuple[
        Optional[Tuple[UIAOperationStatus, Optional[int], str]],
        Optional[c_void_p],
        Dict[str, Any],
        List[c_void_p],
    ]:
        """
        Navigate prerequisite submenus using LOW-risk Expand() ONLY (never Invoke)
        along `menu_path` starting at the scoped menu root (`root_locator` or
        `locator` when it identifies a menu container, otherwise window root) to
        resolve the exact target MenuItem BEFORE sending PREPARED / MUTATION_PERMIT.
        """
        owned_ptrs: List[c_void_p] = []
        raw_path = args.get("menu_path")
        menu_path = [str(s).strip() for s in raw_path if str(s).strip()] if isinstance(raw_path, list) else []

        target_ptr = p_resolved_elem
        target_info = dict(resolved_elem_info or {})

        if menu_path:
            bounds_loc = leaf_locator or locator
            proc_name_w, target_pid_w, w_err = self._check_window_menu_safety(hwnd, bounds_loc)
            if w_err or proc_name_w is None:
                st_w, msg_w = w_err if w_err else (UIAOperationStatus.TARGET_UNAVAILABLE, "Window check failed")
                return (st_w, com_defs.E_FAIL, msg_w), None, target_info, owned_ptrs

            scope_ptr = p_resolved_elem
            scope_info = resolved_elem_info
            scope_loc = locator

            raw_root = args.get("root_locator")
            if scope_ptr is None and isinstance(raw_root, dict):
                try:
                    rl_dict = dict(raw_root)
                    if rl_dict.get("hwnd") is None:
                        rl_dict["hwnd"] = int(hwnd)
                    root_loc = UIALocator.from_dict(rl_dict)
                except Exception as exc:
                    return (UIAOperationStatus.FAILED, com_defs.E_INVALIDARG, f"Invalid root_locator: {exc}"), None, target_info, owned_ptrs
                if root_loc.hwnd is not None and root_loc.hwnd != hwnd:
                    return (UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Cross-window root_locator hwnd mismatch"), None, target_info, owned_ptrs
                if root_loc.pid is not None and bounds_loc.pid is not None and root_loc.pid != bounds_loc.pid:
                    return (UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, "root_locator pid mismatch"), None, target_info, owned_ptrs
                if root_loc.pid is not None and root_loc.pid != target_pid_w:
                    return (UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, f"Process PID mismatch: expected {root_loc.pid}, window has {target_pid_w}"), None, target_info, owned_ptrs
                if root_loc.process_name and proc_name_w and root_loc.process_name.lower() != proc_name_w.lower():
                    return (UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, f"Process name mismatch: expected {root_loc.process_name!r}, window has {proc_name_w!r}"), None, target_info, owned_ptrs
                if (
                    root_loc.process_name
                    and bounds_loc.process_name
                    and root_loc.process_name.lower() != bounds_loc.process_name.lower()
                ):
                    return (UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, "root_locator process_name mismatch"), None, target_info, owned_ptrs

                p_root_scope, r_info, r_err = self.resolve_element_once(
                    hwnd,
                    root_loc,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                if r_err or p_root_scope is None or r_info is None:
                    st_r, msg_r = r_err if r_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, "Menu root_locator not found")
                    return (st_r, com_defs.E_FAIL, msg_r), None, target_info, owned_ptrs
                owned_ptrs.append(p_root_scope)
                scope_ptr = p_root_scope
                scope_info = r_info
                scope_loc = root_loc
            elif scope_ptr is None:
                is_container_loc = (
                    bool(locator.automation_id)
                    and str(locator.element_name or "").strip() != menu_path[-1]
                    and (
                        str(locator.control_type or "").lower() in ("menubar", "menu")
                        or locator.element_name is None
                    )
                )
                if is_container_loc and locator.is_specific_enough():
                    p_root_scope, r_info, r_err = self.resolve_element_once(
                        hwnd,
                        locator,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                    if r_err or p_root_scope is None or r_info is None:
                        st_r, msg_r = r_err if r_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, "Menu root not found")
                        return (st_r, com_defs.E_FAIL, msg_r), None, target_info, owned_ptrs
                    owned_ptrs.append(p_root_scope)
                    scope_ptr = p_root_scope
                    scope_info = r_info
                    scope_loc = locator

            st_n, hr_n, msg_n, nav_info, nav_ver = self.execute_navigate_menu_path(
                hwnd,
                scope_loc,
                {
                    "menu_path": menu_path,
                    "max_items": int(args.get("max_items", 100) or 100),
                    "index": args.get("index"),
                    "expand_last": False,
                    "collapse_after": False,
                },
                p_resolved_scope=scope_ptr,
                resolved_info=scope_info,
                cancel_handle=cancel_handle,
                cancel_flag=cancel_flag,
                return_leaf_ptr=True,
            )
            if st_n != UIAOperationStatus.SUCCESS or nav_ver is None or nav_info is None:
                return (st_n, hr_n, msg_n or "Menu path resolution failed"), None, target_info, owned_ptrs
            leaf_ptr = nav_ver.pop("_leaf_ptr", None)
            if leaf_ptr is None:
                return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "Target leaf MenuItem not resolved"), None, target_info, owned_ptrs
            owned_ptrs.append(leaf_ptr)
            target_ptr = leaf_ptr
            target_info = dict(nav_info)
            target_info["menu_path"] = list(menu_path)

            if leaf_locator is not None:
                leaf_is_container = (scope_loc is locator and scope_ptr is not None)
                if leaf_locator.hwnd is not None and int(target_info.get("hwnd") or 0) != int(leaf_locator.hwnd):
                    return (UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Resolved leaf HWND mismatch"), target_ptr, target_info, owned_ptrs
                if leaf_locator.pid is not None and int(target_info.get("process_id") or 0) != int(leaf_locator.pid):
                    return (UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, "Resolved leaf PID mismatch"), target_ptr, target_info, owned_ptrs
                if leaf_locator.process_name:
                    actual_pn = str(target_info.get("process_name") or "").lower()
                    if actual_pn and actual_pn != leaf_locator.process_name.lower():
                        return (UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, "Resolved leaf process_name mismatch"), target_ptr, target_info, owned_ptrs
                if not leaf_is_container:
                    if leaf_locator.control_type is not None:
                        if isinstance(leaf_locator.control_type, int):
                            if target_info.get("control_type_id") != leaf_locator.control_type:
                                return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "Resolved menu leaf control_type_id mismatch"), target_ptr, target_info, owned_ptrs
                        elif str(target_info.get("control_type") or "").lower() != str(leaf_locator.control_type).lower():
                            return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "Resolved menu leaf control_type mismatch"), target_ptr, target_info, owned_ptrs
                    if leaf_locator.element_name is not None:
                        want_n = str(leaf_locator.element_name).strip()
                        got_raw = str(target_info.get("name") or "").strip()
                        got_clean = got_raw.replace("&", "").strip()
                        if want_n != got_raw and want_n != got_clean:
                            return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, f"Resolved menu leaf {got_raw!r} did not match requested {want_n!r}"), target_ptr, target_info, owned_ptrs
                    if leaf_locator.automation_id is not None and (not isinstance(raw_root, dict) or leaf_locator.automation_id != raw_root.get("automation_id")):
                        if str(target_info.get("automation_id") or "") != leaf_locator.automation_id:
                            return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "Resolved menu leaf automation_id mismatch"), target_ptr, target_info, owned_ptrs
                    if leaf_locator.class_name is not None and str(target_info.get("class_name") or "") != leaf_locator.class_name:
                        return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "Resolved menu leaf class_name mismatch"), target_ptr, target_info, owned_ptrs
                    if leaf_locator.runtime_id is not None and list(target_info.get("runtime_id") or []) != list(leaf_locator.runtime_id):
                        return (UIAOperationStatus.STALE_ELEMENT, com_defs.E_FAIL, "Resolved menu leaf runtime_id mismatch"), target_ptr, target_info, owned_ptrs

        if target_ptr is None:
            return (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "MenuItem not resolved"), None, target_info, owned_ptrs

        if _is_password_info(target_info):
            return (UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Menu item is password/PIN restricted"), target_ptr, target_info, owned_ptrs

        pats = list(target_info.get("supported_patterns") or [])
        if "InvokePattern" not in pats and "TogglePattern" not in pats:
            return (
                UIAOperationStatus.UNSUPPORTED_PATTERN,
                com_defs.E_NOTIMPL,
                f"MenuItem {target_info.get('name', '')!r} supports neither InvokePattern nor TogglePattern",
            ), target_ptr, target_info, owned_ptrs

        return None, target_ptr, target_info, owned_ptrs

    def execute_activate_menu_item(
        self,
        p_target: c_void_p,
        target_info: Dict[str, Any],
        args: Dict[str, Any],
    ) -> Tuple[UIAOperationStatus, Optional[int], Optional[str], Optional[Dict[str, Any]]]:
        """Revalidate leaf target identity/state after MUTATION_PERMIT and activate via InvokePattern or TogglePattern."""
        exp_hwnd = int(target_info.get("hwnd") or 0)
        exp_depth = int(target_info.get("depth") or 1)
        try:
            fresh = self._read_element_info_and_runtime_id(p_target, exp_hwnd, exp_depth)
        except Exception as exc:
            err_s = str(exc)
            if "STALE:" in err_s:
                return UIAOperationStatus.STALE_ELEMENT, com_defs.E_FAIL, f"Menu target became stale before activation: {err_s}", None
            return UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, f"Menu target validation failed before activation: {err_s}", None

        if _is_password_info(fresh):
            return UIAOperationStatus.ACCESS_DENIED, com_defs.E_ACCESSDENIED, "Menu item is password/PIN restricted", None
        exp_pid = target_info.get("process_id")
        if exp_pid and fresh.get("process_id") and int(fresh["process_id"]) != int(exp_pid):
            return UIAOperationStatus.TARGET_UNAVAILABLE, com_defs.E_FAIL, "Menu target PID drifted before activation", None
        exp_rid = list(target_info.get("runtime_id") or [])
        fresh_rid = list(fresh.get("runtime_id") or [])
        if exp_rid and fresh_rid and fresh_rid != exp_rid:
            return UIAOperationStatus.STALE_ELEMENT, com_defs.E_FAIL, "Menu target runtime_id drifted before activation", None
        exp_name = target_info.get("name")
        if exp_name is not None and str(fresh.get("name") or "") != str(exp_name):
            return UIAOperationStatus.STALE_ELEMENT, com_defs.E_FAIL, "Menu target label changed before activation", None
        if fresh.get("is_enabled") is False:
            return UIAOperationStatus.FAILED, com_defs.E_FAIL, f"Menu item {exp_name!r} is disabled before activation", None

        pats = list(fresh.get("supported_patterns") or target_info.get("supported_patterns") or [])
        if "InvokePattern" in pats:
            st, hr, msg, ver = self.execute_invoke(p_target, fresh)
            act_pat = "InvokePattern"
        elif "TogglePattern" in pats:
            st, hr, msg, ver = self.execute_toggle(p_target, fresh, "toggle")
            act_pat = "TogglePattern"
        else:
            return UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, "No activation pattern supported", None

        if st != UIAOperationStatus.SUCCESS:
            return st, hr, msg, ver
        out_v = dict(ver or {})
        out_v["operation"] = "activate_menu_item"
        out_v["activated"] = True
        out_v["activation_pattern"] = act_pat
        out_v["menu_path"] = list(args.get("menu_path") or target_info.get("menu_path") or [])
        out_v["runtime_id"] = list(fresh_rid or exp_rid)
        return UIAOperationStatus.SUCCESS, hr, msg, out_v


# ---------------------------------------------------------------------------
# UIAWorkerProcess
# ---------------------------------------------------------------------------

class UIAWorkerProcess:
    """Dedicated MTA UIA Worker Process controller."""

    def __init__(
        self,
        *,
        pipe_name: str,
        estop_event_name: str,
        nonce: str,
        parent_pid: int,
        expected_desktop: Optional[str] = None,
    ) -> None:
        self._pipe_name = pipe_name
        self._estop_event_name = estop_event_name
        self._nonce = nonce
        self._parent_pid = int(parent_pid)
        self._expected_desktop = expected_desktop

        self._pipe_handle: Optional[int] = None
        self._estop_handle: Optional[int] = None
        self._send_lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._abort_io_event: Optional[int] = None

        self._request_queue: queue.Queue[Optional[Tuple[str, Dict[str, Any]]]] = queue.Queue(maxsize=10)
        self._op_lock = threading.Lock()
        self._cancel_flags: Dict[str, threading.Event] = {}
        self._permit_events: Dict[str, Tuple[threading.Event, Dict[str, bool]]] = {}

        self._com_executor: Optional[_MTACOMExecutor] = None
        self._com_ready = threading.Event()
        self._com_init_error: Optional[str] = None
        self._env_info: Dict[str, Any] = {}

    def _send(self, msg_type: MessageType, payload: Dict[str, Any], msg_id: Optional[str] = None) -> None:
        if self._pipe_handle is None:
            return
        with self._send_lock:
            write_pipe_frame(self._pipe_handle, msg_type, payload, msg_id=msg_id)

    def _open_event_readonly(self, event_name: str) -> Optional[int]:
        if not event_name:
            return None
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, c_wchar_p]
        kernel32.OpenEventW.restype = wintypes.HANDLE
        h = kernel32.OpenEventW(EVENT_SYNCHRONIZE, False, event_name)
        return int(h) if h else None

    def _close_win_handle(self, h: Optional[int]) -> None:
        if h:
            try:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(int(h)))
            except Exception:
                pass

    def _connect_and_handshake(self) -> None:
        import win32con
        import win32event
        import win32file

        self._abort_io_event = int(win32event.CreateEvent(None, True, False, None).Detach())
        self._estop_handle = self._open_event_readonly(self._estop_event_name)
        if not self._estop_handle:
            raise RuntimeError(f"Failed to open EmergencyStop event read-only: {self._estop_event_name}")

        handle = win32file.CreateFile(
            self._pipe_name,
            win32con.GENERIC_READ | win32con.GENERIC_WRITE,
            0,
            None,
            win32con.OPEN_EXISTING,
            win32con.FILE_FLAG_OVERLAPPED,
            None,
        )
        self._pipe_handle = int(handle.Detach())

        # Verify authoritative server PID via Win32 GetNamedPipeServerProcessId
        server_pid = wintypes.ULONG(0)
        ok = ctypes.windll.kernel32.GetNamedPipeServerProcessId(
            wintypes.HANDLE(self._pipe_handle), byref(server_pid)
        )
        if not ok or int(server_pid.value) != self._parent_pid:
            raise RuntimeError(
                f"Pipe server PID mismatch: got {server_pid.value}, expected {self._parent_pid}"
            )

        self._send(
            MessageType.HANDSHAKE,
            {
                "nonce": self._nonce,
                "worker_pid": os.getpid(),
                "session_id": self._env_info["session_id"],
                "desktop": f"{self._env_info['window_station']}\\{self._env_info['desktop']}",
                "integrity_rid": self._env_info["integrity_rid"],
            },
        )

        ack = read_pipe_frame(self._pipe_handle, timeout_ms=5000, abort_event=self._abort_io_event)
        if ack["type"] != MessageType.HANDSHAKE_ACK.value or not ack["payload"].get("accepted"):
            raise RuntimeError(f"Parent rejected worker handshake: {ack}")

    def _com_thread_main(self) -> None:
        executor = _MTACOMExecutor(estop_event_handle=self._estop_handle)
        self._com_executor = executor
        try:
            executor.init_com()
        except Exception as exc:
            self._com_init_error = str(exc)
            self._com_ready.set()
            return
        self._com_ready.set()

        try:
            while not self._shutdown_event.is_set():
                try:
                    item = self._request_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    break
                msg_id, req_payload = item
                self._execute_single_request(executor, msg_id, req_payload)
        finally:
            executor.uninit_com()

    def _send_result(
        self,
        *,
        request_id: str,
        operation_id: str,
        status: UIAOperationStatus,
        may_have_mutated: bool,
        requires_reinspection: bool = False,
        element_info: Optional[Dict[str, Any]] = None,
        error_code: Optional[int] = None,
        error_message: Optional[str] = None,
        last_known_state: Optional[str] = None,
        verified_state: Optional[Dict[str, Any]] = None,
        execution_ms: float = 0.0,
    ) -> None:
        if element_info is not None:
            element_info = dict(element_info)
            element_info["is_untrusted"] = True
        payload = {
            "request_id": request_id,
            "operation_id": operation_id,
            "status": status.value,
            "may_have_mutated": bool(may_have_mutated),
            "requires_reinspection": bool(requires_reinspection),
            "element_info": element_info,
            "error_code": error_code,
            "error_message": error_message,
            "last_known_state": last_known_state,
            "verified_state": verified_state,
            "execution_ms": round(execution_ms, 3),
        }
        try:
            self._send(MessageType.RESULT, payload)
        except Exception:
            pass

    def _execute_single_request(
        self,
        executor: _MTACOMExecutor,
        msg_id: str,
        payload: Dict[str, Any],
    ) -> None:
        t0 = time.perf_counter()
        req_dict = payload.get("request", {})
        requires_permit = bool(payload.get("requires_permit", False))
        cancel_event_name = str(payload.get("cancel_event_name") or "")

        try:
            req = UIAOperationRequest.from_dict(req_dict)
        except Exception as exc:
            self._send_result(
                request_id=str(req_dict.get("request_id", "unknown")),
                operation_id=str(req_dict.get("operation_id", "unknown")),
                status=UIAOperationStatus.FAILED,
                may_have_mutated=False,
                error_message=f"Invalid request schema: {exc}",
                last_known_state="RECEIVED",
                execution_ms=(time.perf_counter() - t0) * 1000.0,
            )
            return

        cancel_handle = self._open_event_readonly(cancel_event_name) if cancel_event_name else None
        with self._op_lock:
            cancel_flag = self._cancel_flags.setdefault(req.request_id, threading.Event())
            permit_event = threading.Event()
            permit_box: Dict[str, bool] = {"granted": False}
            self._permit_events[req.request_id] = (permit_event, permit_box)

        p_elem: Optional[c_void_p] = None
        cleanup_ptrs: List[c_void_p] = []
        try:
            abort = executor.check_abort(cancel_handle, cancel_flag)
            if abort:
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=abort[0],
                    may_have_mutated=False,
                    error_message=abort[1],
                    last_known_state="RECEIVED",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            op = req.operation_type
            args = dict(req.arguments or {})

            if op == "discover_windows":
                max_count = min(int(args.get("max_count", MAX_WINDOWS_TO_DISCOVER)), MAX_WINDOWS_TO_DISCOVER)
                windows, abort_err = executor.discover_windows(
                    max_count=max_count,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                if abort_err:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=abort_err[0],
                        may_have_mutated=False,
                        error_message=abort_err[1],
                        last_known_state="RECEIVED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=UIAOperationStatus.SUCCESS,
                    may_have_mutated=False,
                    verified_state={"operation": "discover_windows", "windows": windows or [], "count": len(windows or [])},
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            target_hwnd = req.locator.hwnd
            if target_hwnd is None:
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=UIAOperationStatus.FAILED,
                    may_have_mutated=False,
                    error_message=f"Operation '{op}' requires locator.hwnd",
                    last_known_state="RECEIVED",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op == "inspect_window":
                max_depth = int(args.get("max_depth", 5))
                tree, err = executor.inspect_window(
                    target_hwnd,
                    max_depth=max_depth,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                if err:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=err[0],
                        may_have_mutated=False,
                        error_message=err[1],
                        last_known_state="RECEIVED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=UIAOperationStatus.SUCCESS,
                    may_have_mutated=False,
                    verified_state={"operation": "inspect_window", "tree": tree},
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op in ("find_menu_items", "navigate_menu_path"):
                p_scope: Optional[c_void_p] = None
                s_info: Optional[Dict[str, Any]] = None
                if req.locator.is_specific_enough():
                    p_scope, s_info, s_err = executor.resolve_element_once(
                        target_hwnd,
                        req.locator,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                    if s_err and s_err[0] != UIAOperationStatus.ELEMENT_NOT_FOUND:
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=s_err[0],
                            may_have_mutated=False,
                            error_message=s_err[1],
                            last_known_state="RECEIVED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return
                    if p_scope is not None:
                        cleanup_ptrs.append(p_scope)
                if op == "find_menu_items":
                    st, hres, emsg, out_elem, verified = executor.execute_find_menu_items(
                        target_hwnd,
                        req.locator,
                        args,
                        p_resolved_scope=p_scope,
                        resolved_info=s_info,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                else:
                    st, hres, emsg, out_elem, verified = executor.execute_navigate_menu_path(
                        target_hwnd,
                        req.locator,
                        args,
                        p_resolved_scope=p_scope,
                        resolved_info=s_info,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=st,
                    may_have_mutated=False,
                    element_info=out_elem,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if st == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            # Single-walk resolution for element-targeted operations
            target_resolve_locator = req.locator
            extra_args = dict(args)
            if op == "find_virtualized_item" and isinstance(args.get("container_locator"), dict):
                target_resolve_locator = UIALocator.from_dict(args["container_locator"])
                if extra_args.get("target_name") is None and extra_args.get("name") is None and req.locator.element_name:
                    extra_args["target_name"] = req.locator.element_name
                if extra_args.get("target_automation_id") is None and extra_args.get("automation_id") is None and req.locator.automation_id:
                    extra_args["target_automation_id"] = req.locator.automation_id
                if extra_args.get("target_control_type") is None and extra_args.get("control_type") is None and req.locator.control_type is not None:
                    extra_args["target_control_type"] = req.locator.control_type
                if extra_args.get("index") is None and req.locator.index is not None:
                    extra_args["index"] = req.locator.index

            is_hierarchical_menu_activate = (
                op == "activate_menu_item"
                and isinstance(args.get("menu_path"), list)
                and len(args["menu_path"]) >= 1
            )
            if is_hierarchical_menu_activate:
                # Hierarchical path resolution MUST take precedence over unrestricted global leaf-name lookup.
                proc_n, t_pid, m_w_err = executor._check_window_menu_safety(target_hwnd, req.locator)
                if m_w_err is not None:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=m_w_err[0],
                        may_have_mutated=False,
                        error_message=m_w_err[1],
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                p_elem = None
                elem_info = {
                    "hwnd": int(target_hwnd),
                    "process_id": int(t_pid or 0),
                    "process_name": str(proc_n or ""),
                    "control_type": "MenuBar",
                    "is_password": False,
                }
                err = None
            else:
                p_elem, elem_info, err = executor.resolve_element_once(
                    target_hwnd,
                    target_resolve_locator,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
            if err or (p_elem is None and not is_hierarchical_menu_activate) or elem_info is None:
                if (
                    op == "realize_virtualized_item"
                    and isinstance(args.get("container_locator"), dict)
                    and err is not None
                    and err[0] == UIAOperationStatus.ELEMENT_NOT_FOUND
                ):
                    c_loc = UIALocator.from_dict(args["container_locator"])
                    p_cont, cont_info, c_err = executor.resolve_element_once(
                        target_hwnd,
                        c_loc,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                    if p_cont is not None and cont_info is not None and c_err is None:
                        try:
                            f_args = {
                                "target_name": args.get("target_name") or req.locator.element_name,
                                "target_automation_id": args.get("target_automation_id") or req.locator.automation_id,
                                "target_control_type": args.get("target_control_type") or req.locator.control_type,
                                "index": args.get("index") if args.get("index") is not None else req.locator.index,
                                "max_items": args.get("max_items", 50),
                                "realize": True,
                            }
                            st, hres, emsg, f_elem, f_ver = executor.execute_find_virtualized_item(
                                p_cont,
                                cont_info,
                                target_hwnd,
                                arguments=f_args,
                                cancel_handle=cancel_handle,
                                cancel_flag=cancel_flag,
                            )
                            if isinstance(f_ver, dict):
                                f_ver = dict(f_ver)
                                f_ver["operation"] = "realize_virtualized_item"
                            self._send_result(
                                request_id=req.request_id,
                                operation_id=req.operation_id,
                                status=st,
                                may_have_mutated=False,
                                element_info=f_elem,
                                error_code=hres,
                                error_message=emsg,
                                last_known_state="COMPLETED" if st == UIAOperationStatus.SUCCESS else "PREPARED",
                                verified_state=f_ver,
                                execution_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            return
                        finally:
                            com_defs.release_com(p_cont)

                status, msg = err if err else (UIAOperationStatus.ELEMENT_NOT_FOUND, "Element not found")
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=False,
                    error_message=msg,
                    last_known_state="RECEIVED",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op == "inspect_element":
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=UIAOperationStatus.SUCCESS,
                    may_have_mutated=False,
                    element_info=elem_info,
                    verified_state={"operation": "inspect_element", "inspected": True},
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op == "set_focus":
                abort = executor.check_abort(cancel_handle, cancel_flag)
                if abort:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=abort[0],
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_message=abort[1],
                        last_known_state="PREPARED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                status, hres, emsg, verified = executor.execute_set_focus(p_elem, elem_info)
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=False,
                    element_info=elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op in (
                "scroll_vertical",
                "scroll_horizontal",
                "set_scroll_percent",
                "scroll_into_view",
                "get_scroll_state",
            ):
                req_pat = "ScrollItemPattern" if op == "scroll_into_view" else "ScrollPattern"
                if req_pat not in elem_info.get("supported_patterns", []):
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_code=com_defs.E_NOTIMPL,
                        error_message=f"Element does not support {req_pat}",
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return

                if op != "get_scroll_state":
                    abort = executor.check_abort(cancel_handle, cancel_flag)
                    if abort:
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=abort[0],
                            may_have_mutated=False,
                            element_info=elem_info,
                            error_message=abort[1],
                            last_known_state="PREPARED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return

                if op == "get_scroll_state":
                    status, hres, emsg, verified = executor.execute_get_scroll_state(p_elem, elem_info)
                elif op == "scroll_into_view":
                    status, hres, emsg, verified = executor.execute_scroll_into_view(p_elem, elem_info)
                elif op == "set_scroll_percent":
                    h_pct = float(args.get("horizontal_percent", com_defs.UIA_ScrollPatternNoScroll))
                    v_pct = float(args.get("vertical_percent", com_defs.UIA_ScrollPatternNoScroll))
                    status, hres, emsg, verified = executor.execute_set_scroll_percent(
                        p_elem,
                        elem_info,
                        horizontal_percent=h_pct,
                        vertical_percent=v_pct,
                    )
                else:
                    raw_amt = args.get("amount", args.get("direction", int(com_defs.ScrollAmount.SMALL_INCREMENT)))
                    if isinstance(raw_amt, int) and not isinstance(raw_amt, bool):
                        amt_int = int(raw_amt)
                    else:
                        from core.uia_engine import parse_scroll_amount

                        amt_int = int(parse_scroll_amount(raw_amt, default=com_defs.ScrollAmount.SMALL_INCREMENT))
                    steps = int(args.get("steps", 1))
                    if op == "scroll_vertical":
                        status, hres, emsg, verified = executor.execute_scroll(
                            p_elem,
                            elem_info,
                            op=op,
                            horizontal_amount=int(com_defs.ScrollAmount.NO_AMOUNT),
                            vertical_amount=amt_int,
                            steps=steps,
                            require_vertical=True,
                            cancel_handle=cancel_handle,
                            cancel_flag=cancel_flag,
                        )
                    else:
                        status, hres, emsg, verified = executor.execute_scroll(
                            p_elem,
                            elem_info,
                            op=op,
                            horizontal_amount=amt_int,
                            vertical_amount=int(com_defs.ScrollAmount.NO_AMOUNT),
                            steps=steps,
                            require_horizontal=True,
                            cancel_handle=cancel_handle,
                            cancel_flag=cancel_flag,
                        )

                mutated = bool(op != "get_scroll_state" and status == UIAOperationStatus.SUCCESS)
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=mutated,
                    element_info=elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op in ("expand", "collapse", "toggle_expand", "get_expand_state"):
                if "ExpandCollapsePattern" not in elem_info.get("supported_patterns", []):
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_code=com_defs.E_NOTIMPL,
                        error_message="Element does not support ExpandCollapsePattern",
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return

                if op != "get_expand_state" and elem_info.get("expand_collapse_state") == int(com_defs.ExpandCollapseState.LEAF_NODE):
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_code=com_defs.E_NOTIMPL,
                        error_message="Element is a LeafNode and cannot expand or collapse",
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return

                if op != "get_expand_state":
                    abort = executor.check_abort(cancel_handle, cancel_flag)
                    if abort:
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=abort[0],
                            may_have_mutated=False,
                            element_info=elem_info,
                            error_message=abort[1],
                            last_known_state="PREPARED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return

                status, hres, emsg, verified = executor.execute_expand_collapse(p_elem, elem_info, op)
                mutated = bool(
                    op != "get_expand_state"
                    and status == UIAOperationStatus.SUCCESS
                    and not bool((verified or {}).get("noop"))
                )
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=mutated,
                    element_info=elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op == "get_toggle_state":
                if "TogglePattern" not in elem_info.get("supported_patterns", []):
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_code=com_defs.E_NOTIMPL,
                        error_message="Element does not support TogglePattern",
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                status, hres, emsg, verified = executor.execute_toggle(p_elem, elem_info, "get_toggle_state")
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=False,
                    element_info=elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op == "find_virtualized_item":
                if "ItemContainerPattern" not in elem_info.get("supported_patterns", []):
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_code=com_defs.E_NOTIMPL,
                        error_message="Container element does not support ItemContainerPattern",
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                abort = executor.check_abort(cancel_handle, cancel_flag)
                if abort:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=abort[0],
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_message=abort[1],
                        last_known_state="PREPARED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                status, hres, emsg, out_elem, verified = executor.execute_find_virtualized_item(
                    p_elem,
                    elem_info,
                    target_hwnd,
                    arguments=extra_args,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=False,
                    element_info=out_elem or elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op == "realize_virtualized_item":
                if "VirtualizedItemPattern" not in elem_info.get("supported_patterns", []):
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_code=com_defs.E_NOTIMPL,
                        error_message="Element does not support VirtualizedItemPattern",
                        last_known_state="VALIDATED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                abort = executor.check_abort(cancel_handle, cancel_flag)
                if abort:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=abort[0],
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_message=abort[1],
                        last_known_state="PREPARED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                status, hres, emsg, out_elem, verified = executor.execute_realize_virtualized_item(
                    p_elem,
                    elem_info,
                    target_hwnd,
                    cancel_handle=cancel_handle,
                    cancel_flag=cancel_flag,
                )
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=False,
                    element_info=out_elem or elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op in ("get_selection", "get_selection_capabilities"):
                abort = executor.check_abort(cancel_handle, cancel_flag)
                if abort:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=abort[0],
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_message=abort[1],
                        last_known_state="PREPARED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return
                max_it = int(args.get("max_items", 50) or 50)
                status, hres, emsg, verified = executor.execute_selection_readonly(
                    p_elem, elem_info, target_hwnd, op, max_items=max_it
                )
                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=False,
                    element_info=elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "PREPARED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            if op in (
                "invoke_element",
                "set_value",
                "toggle",
                "set_toggle_state",
                "select_item",
                "add_to_selection",
                "remove_from_selection",
                "select_combobox_item",
                "activate_menu_item",
            ):
                # Pre-check password, pattern support, and capability checks BEFORE PREPARED
                sel_ctx: Dict[str, Any] = {}
                if op == "activate_menu_item":
                    has_menu_path = isinstance(args.get("menu_path"), list) and len(args["menu_path"]) >= 1
                    m_err, p_m_target, m_elem_info, m_owned = executor.prepare_menu_activation(
                        target_hwnd,
                        req.locator,
                        args,
                        p_resolved_elem=p_elem,
                        resolved_elem_info=elem_info,
                        leaf_locator=req.locator if has_menu_path else None,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                    cleanup_ptrs.extend(m_owned)
                    if m_err is not None or p_m_target is None:
                        st_m, hr_m, msg_m = m_err if m_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, com_defs.E_FAIL, "MenuItem not resolved")
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=st_m,
                            may_have_mutated=False,
                            element_info=m_elem_info,
                            error_code=hr_m,
                            error_message=msg_m,
                            last_known_state="VALIDATED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return
                    p_target_exec = p_m_target
                    elem_info = m_elem_info
                elif op in ("select_item", "add_to_selection", "remove_from_selection", "select_combobox_item"):
                    prep_err, p_sel_target, sel_elem_info, sel_ctx = executor.prepare_selection_target(
                        p_elem,
                        elem_info,
                        target_hwnd,
                        op,
                        extra_args,
                        cancel_handle=cancel_handle,
                        cancel_flag=cancel_flag,
                    )
                    cleanup_ptrs.extend(sel_ctx.get("owned_ptrs") or [])
                    if prep_err is not None:
                        st_p, hr_p, msg_p = prep_err
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=st_p,
                            may_have_mutated=False,
                            element_info=sel_elem_info,
                            error_code=hr_p,
                            error_message=msg_p,
                            last_known_state="VALIDATED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return
                    p_target_exec = p_sel_target
                    elem_info = sel_elem_info
                else:
                    p_target_exec = p_elem
                    if op == "set_value" and elem_info.get("is_password"):
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=UIAOperationStatus.ACCESS_DENIED,
                            may_have_mutated=False,
                            element_info=elem_info,
                            error_code=com_defs.E_ACCESSDENIED,
                            error_message="Cannot set value on password control",
                            last_known_state="VALIDATED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return

                    required_pat = {
                        "invoke_element": "InvokePattern",
                        "set_value": "ValuePattern",
                        "toggle": "TogglePattern",
                        "set_toggle_state": "TogglePattern",
                    }[op]
                    if required_pat not in elem_info.get("supported_patterns", []):
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                            may_have_mutated=False,
                            element_info=elem_info,
                            error_code=com_defs.E_NOTIMPL,
                            error_message=f"Element does not support {required_pat}",
                            last_known_state="VALIDATED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return

                desired_toggle_state: Optional[int] = None
                if op in ("toggle", "set_toggle_state"):
                    if elem_info.get("toggle_state") is None:
                        _, _, _, t_probe = executor.execute_toggle(p_target_exec, elem_info, "get_toggle_state")
                        if isinstance(t_probe, dict) and "toggle_state" in t_probe:
                            elem_info["toggle_state"] = int(t_probe["toggle_state"])
                    if op == "set_toggle_state":
                        from core.uia_engine import parse_toggle_state

                        desired_toggle_state = parse_toggle_state(
                            args.get("desired_state") if "desired_state" in args else args.get("state")
                        )
                        cur_t = elem_info.get("toggle_state")
                        if cur_t is not None and int(cur_t) == desired_toggle_state:
                            state_names = {0: "Off", 1: "On", 2: "Indeterminate"}
                            self._send_result(
                                request_id=req.request_id,
                                operation_id=req.operation_id,
                                status=UIAOperationStatus.SUCCESS,
                                may_have_mutated=False,
                                element_info=elem_info,
                                error_code=com_defs.S_OK,
                                last_known_state="COMPLETED",
                                verified_state={
                                    "operation": "set_toggle_state",
                                    "toggle_state": int(cur_t),
                                    "pre_toggle_state": int(cur_t),
                                    "desired_state": desired_toggle_state,
                                    "state_name": state_names.get(int(cur_t), str(cur_t)),
                                    "noop": True,
                                    "already_in_state": True,
                                    "toggles_executed": 0,
                                    "runtime_id": elem_info.get("runtime_id", []),
                                },
                                execution_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            return

                if requires_permit:
                    # Two-phase handshake: report PREPARED and wait for MUTATION_PERMIT
                    self._send(
                        MessageType.PREPARED,
                        {
                            "request_id": req.request_id,
                            "operation_id": req.operation_id,
                            "element_info": elem_info,
                        },
                    )
                    deadline_s = max(0.05, float(req.deadline_ms) / 1000.0)
                    while not permit_event.is_set():
                        abort = executor.check_abort(cancel_handle, cancel_flag)
                        if abort:
                            self._send_result(
                                request_id=req.request_id,
                                operation_id=req.operation_id,
                                status=abort[0],
                                may_have_mutated=False,
                                element_info=elem_info,
                                error_message=abort[1],
                                last_known_state="PREPARED",
                                execution_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            return
                        if self._shutdown_event.is_set():
                            self._send_result(
                                request_id=req.request_id,
                                operation_id=req.operation_id,
                                status=UIAOperationStatus.CANCELLED,
                                may_have_mutated=False,
                                element_info=elem_info,
                                error_message="Worker shutting down before permit",
                                last_known_state="PREPARED",
                                execution_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            return
                        if (time.perf_counter() - t0) > deadline_s:
                            self._send_result(
                                request_id=req.request_id,
                                operation_id=req.operation_id,
                                status=UIAOperationStatus.TIMEOUT,
                                may_have_mutated=False,
                                element_info=elem_info,
                                error_message="Timed out waiting for MUTATION_PERMIT",
                                last_known_state="PREPARED",
                                execution_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            return
                        permit_event.wait(timeout=0.01)

                    if not permit_box.get("granted"):
                        self._send_result(
                            request_id=req.request_id,
                            operation_id=req.operation_id,
                            status=UIAOperationStatus.CANCELLED,
                            may_have_mutated=False,
                            element_info=elem_info,
                            error_message="Mutation permit denied by parent",
                            last_known_state="PREPARED",
                            execution_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                        return

                # Final pre-COM abort check (still guaranteed pre-mutation)
                abort = executor.check_abort(cancel_handle, cancel_flag)
                if abort:
                    self._send_result(
                        request_id=req.request_id,
                        operation_id=req.operation_id,
                        status=abort[0],
                        may_have_mutated=False,
                        element_info=elem_info,
                        error_message=abort[1],
                        last_known_state="MUTATION_DISPATCH_ARMED",
                        execution_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                    return

                if op == "invoke_element":
                    status, hres, emsg, verified = executor.execute_invoke(p_target_exec, elem_info)
                elif op == "set_value":
                    val = str(args.get("value", ""))
                    status, hres, emsg, verified = executor.execute_set_value(p_target_exec, elem_info, val)
                elif op in ("select_item", "add_to_selection", "remove_from_selection", "select_combobox_item"):
                    status, hres, emsg, verified = executor.execute_selection_mutation(
                        p_target_exec,
                        elem_info,
                        target_hwnd,
                        op,
                        p_combobox=sel_ctx.get("p_combobox"),
                        collapse_after=bool(args.get("collapse_after", True)),
                        expanded_by_us=bool(sel_ctx.get("expanded_by_us", False)),
                    )
                elif op == "activate_menu_item":
                    status, hres, emsg, verified = executor.execute_activate_menu_item(
                        p_target_exec, elem_info, args
                    )
                else:
                    status, hres, emsg, verified = executor.execute_toggle(
                        p_target_exec,
                        elem_info,
                        op,
                        desired_state=desired_toggle_state,
                    )

                self._send_result(
                    request_id=req.request_id,
                    operation_id=req.operation_id,
                    status=status,
                    may_have_mutated=bool(
                        op in (
                            "invoke_element",
                            "set_value",
                            "toggle",
                            "set_toggle_state",
                            "select_item",
                            "add_to_selection",
                            "remove_from_selection",
                            "select_combobox_item",
                            "activate_menu_item",
                        )
                        and status == UIAOperationStatus.SUCCESS
                        and not bool((verified or {}).get("noop"))
                    ),
                    element_info=elem_info,
                    error_code=hres,
                    error_message=emsg,
                    last_known_state="COMPLETED" if status == UIAOperationStatus.SUCCESS else "COM_RETURNED",
                    verified_state=verified,
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )
                return

            self._send_result(
                request_id=req.request_id,
                operation_id=req.operation_id,
                status=UIAOperationStatus.FAILED,
                may_have_mutated=False,
                error_message=f"Unsupported UIA worker operation '{op}'",
                last_known_state="VALIDATED",
                execution_ms=(time.perf_counter() - t0) * 1000.0,
            )
        except Exception as exc:
            self._send_result(
                request_id=req.request_id,
                operation_id=req.operation_id,
                status=UIAOperationStatus.FAILED,
                may_have_mutated=False,
                error_message=f"Worker COM execution error: {exc}",
                last_known_state="FAILED",
                execution_ms=(time.perf_counter() - t0) * 1000.0,
            )
        finally:
            for cptr in cleanup_ptrs:
                try:
                    if cptr and cptr.value and (p_elem is None or cptr.value != p_elem.value):
                        com_defs.release_com(cptr)
                except Exception:
                    pass
            if p_elem is not None:
                com_defs.release_com(p_elem)
            self._close_win_handle(cancel_handle)
            with self._op_lock:
                self._cancel_flags.pop(req.request_id, None)
                self._permit_events.pop(req.request_id, None)

    def _sample_self_resources(self) -> Dict[str, Any]:
        try:
            import psutil

            proc = psutil.Process(os.getpid())
            return {
                "pid": os.getpid(),
                "memory_mb": round(proc.memory_info().rss / (1024.0 * 1024.0), 2),
                "handle_count": int(proc.num_handles()) if hasattr(proc, "num_handles") else 0,
                "ts": time.time(),
            }
        except Exception:
            return {"pid": os.getpid(), "memory_mb": 0.0, "handle_count": 0, "ts": time.time()}

    def run(self) -> int:
        try:
            self._env_info = validate_worker_environment(
                expected_desktop=self._expected_desktop
            )
        except Exception as exc:
            sys.stderr.write(f"[uia_worker] environment check failed: {exc}\n")
            return int(getattr(exc, "exit_code", EXIT_BOOTSTRAP_ERROR))

        try:
            self._connect_and_handshake()
        except Exception as exc:
            sys.stderr.write(f"[uia_worker] pipe/handshake failed: {exc}\n")
            return EXIT_PIPE_AUTH_FAILED

        com_thread = threading.Thread(target=self._com_thread_main, name="uia_worker_mta", daemon=True)
        com_thread.start()
        self._com_ready.wait(timeout=5.0)
        if self._com_init_error:
            try:
                self._send(MessageType.ERROR, {"error": self._com_init_error})
            except Exception:
                pass
            return EXIT_COM_INIT_FAILED

        try:
            while not self._shutdown_event.is_set():
                try:
                    msg = read_pipe_frame(self._pipe_handle, timeout_ms=None, abort_event=self._abort_io_event)
                except (EOFError, InterruptedError, OSError):
                    break
                except ProtocolError as exc:
                    try:
                        self._send(MessageType.ERROR, {"error": str(exc)})
                    except Exception:
                        break
                    continue

                mtype = msg["type"]
                payload = msg["payload"]
                msg_id = msg["msg_id"]

                if mtype == MessageType.HEARTBEAT.value:
                    self._send(MessageType.HEARTBEAT_ACK, self._sample_self_resources(), msg_id=msg_id)

                elif mtype == MessageType.SHUTDOWN.value:
                    self._shutdown_event.set()
                    with self._op_lock:
                        for ev, box in self._permit_events.values():
                            box["granted"] = False
                            ev.set()
                    try:
                        self._request_queue.put_nowait(None)
                    except queue.Full:
                        pass
                    break

                elif mtype == MessageType.CANCEL.value:
                    rid = str(payload.get("request_id") or "")
                    with self._op_lock:
                        flag = self._cancel_flags.setdefault(rid, threading.Event())
                        flag.set()
                        if rid in self._permit_events:
                            ev, box = self._permit_events[rid]
                            box["granted"] = False
                            ev.set()

                elif mtype == MessageType.MUTATION_PERMIT.value:
                    rid = str(payload.get("request_id") or "")
                    granted = bool(payload.get("granted", False))
                    with self._op_lock:
                        entry = self._permit_events.get(rid)
                        if entry is not None:
                            ev, box = entry
                            box["granted"] = granted
                            ev.set()

                elif mtype == MessageType.EXECUTE.value:
                    try:
                        self._request_queue.put_nowait((msg_id, payload))
                    except queue.Full:
                        req = payload.get("request", {})
                        self._send_result(
                            request_id=str(req.get("request_id", "unknown")),
                            operation_id=str(req.get("operation_id", "unknown")),
                            status=UIAOperationStatus.FAILED,
                            may_have_mutated=False,
                            error_message="Worker request_queue full (maxsize=10)",
                            last_known_state="RECEIVED",
                        )
        finally:
            self._shutdown_event.set()
            try:
                self._request_queue.put_nowait(None)
            except Exception:
                pass
            com_thread.join(timeout=2.0)
            self._close_win_handle(self._pipe_handle)
            self._close_win_handle(self._estop_handle)
            self._close_win_handle(self._abort_io_event)

        return EXIT_OK


def _read_bootstrap_from_handle(handle_int: int) -> Dict[str, Any]:
    """Read bootstrap config JSON from inherited anonymous pipe handle and close it."""
    import struct
    import win32api
    import win32file

    try:
        _, len_bytes = win32file.ReadFile(handle_int, 4)
        if len(len_bytes) != 4:
            raise RuntimeError("Incomplete bootstrap length header")
        (nbytes,) = struct.unpack(">I", bytes(len_bytes))
        if nbytes <= 0 or nbytes > 65536:
            raise RuntimeError(f"Invalid bootstrap payload length {nbytes}")
        chunks = bytearray()
        while len(chunks) < nbytes:
            _, part = win32file.ReadFile(handle_int, nbytes - len(chunks))
            if not part:
                break
            chunks.extend(part)
        if len(chunks) != nbytes:
            raise RuntimeError("Truncated bootstrap payload")
        return json.loads(bytes(chunks).decode("utf-8"))
    finally:
        try:
            win32api.CloseHandle(handle_int)
        except Exception:
            pass


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NEMO Phase 27B.1 MTA UIA Worker")
    parser.add_argument("--bootstrap-handle", type=int, required=True)
    args = parser.parse_args(argv)

    try:
        cfg = _read_bootstrap_from_handle(args.bootstrap_handle)
        worker = UIAWorkerProcess(
            pipe_name=str(cfg["pipe_name"]),
            estop_event_name=str(cfg["estop_event_name"]),
            nonce=str(cfg["nonce"]),
            parent_pid=int(cfg["parent_pid"]),
            expected_desktop=cfg.get("expected_desktop"),
        )
    except Exception as exc:
        sys.stderr.write(f"[uia_worker] bootstrap failed: {exc}\n")
        return EXIT_BOOTSTRAP_ERROR

    return worker.run()


if __name__ == "__main__":
    raise SystemExit(main())
