"""
core/uia_adapter.py
====================
NEMO Phase 27A — Native Windows UI Automation (UIA) Foundation.

Narrowly scoped Windows UI Automation adapter.

Security properties:
  - All UI content is untrusted (window titles, control names, values).
  - Password controls are detected and values redacted.
  - Application boundaries enforced (can only target approved processes if configured).
  - Consequential operations require confirmation per NEMO policy.
  - EmergencyStop checked before each operation.
  - Cooperative CancellationToken checked at interruption boundaries.
  - COM initialized per-thread.
  - Bounded resource traversal (MAX_TREE_DEPTH, MAX_ELEMENTS, MAX_PROPERTY_LENGTH, MAX_WINDOWS_TO_DISCOVER).
  - Secure desktop / UAC non-interaction enforced.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Union

_log = logging.getLogger("nemo.uia_adapter")

# Platform & Library Detection
# Prohibition: Do NOT import third-party UIA wrappers (uiautomation, pywinauto, comtypes).
# Use ctypes and pywin32 only for Windows UI Automation COM interaction.
_UIA_AVAILABLE: bool = sys.platform == "win32"
_UIA_LIBRARY: Optional[str] = "ctypes_uia" if _UIA_AVAILABLE else None
if _UIA_AVAILABLE:
    _log.info("uia_adapter: using direct ctypes UIAutomation COM")


# Bounds & Safety Limits
MAX_TREE_DEPTH: int = 8
MAX_ELEMENTS: int = 200
MAX_PROPERTY_LENGTH: int = 500
MAX_WINDOWS_TO_DISCOVER: int = 50
OPERATION_TIMEOUT_MS: int = 5000  # Expected max time per operation for responsive targets

# Operation Risk Classification
# Fail-closed invariant: any unknown/unmapped UIA operation defaults to "consequential" (DANGEROUS).
UIA_OPERATION_RISK: Dict[str, str] = {
    "discover_windows":          "read_only",
    "inspect_window":            "read_only",
    "inspect_element":           "read_only",
    "get_scroll_state":          "read_only",
    "get_expand_state":          "read_only",
    "get_toggle_state":          "read_only",
    "get_selection":             "read_only",
    "get_selection_capabilities":"read_only",
    "find_menu_items":           "read_only",
    "set_focus":                 "low_risk",
    "scroll_vertical":           "low_risk",
    "scroll_horizontal":         "low_risk",
    "set_scroll_percent":        "low_risk",
    "scroll_into_view":          "low_risk",
    "expand":                    "low_risk",
    "collapse":                  "low_risk",
    "toggle_expand":             "low_risk",
    "expand_collapse":           "low_risk",
    "find_virtualized_item":     "low_risk",
    "realize_virtualized_item":  "low_risk",
    "navigate_menu_path":        "low_risk",
    "select_item":               "consequential",   # requires confirmation (DANGEROUS)
    "add_to_selection":          "consequential",   # requires confirmation (DANGEROUS)
    "remove_from_selection":     "consequential",   # requires confirmation (DANGEROUS)
    "select_combobox_item":      "consequential",   # requires confirmation (DANGEROUS)
    "activate_menu_item":        "consequential",   # requires confirmation (DANGEROUS)
    "execute_manifest":          "consequential",   # requires manifest confirmation if any step consequential
    "invoke_element":            "consequential",   # requires confirmation
    "set_value":                 "consequential",   # requires confirmation
    "toggle":                    "consequential",   # requires confirmation
    "set_toggle_state":          "consequential",   # requires confirmation
}


def get_uia_operation_risk(operation_type: str) -> str:
    """Return canonical UIA risk tier, failing closed to 'consequential'."""
    norm = str(operation_type or "").replace("uia::", "").replace("uia.", "").strip().lower()
    return UIA_OPERATION_RISK.get(norm, "consequential")

# Control Type IDs (UIA standard) -> String names
UIA_CONTROL_TYPE_NAMES: Dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
    50039: "SemanticZoom",
    50040: "AppBar",
}

# Pattern IDs (UIA standard) -> String names
UIA_PATTERN_NAMES: Dict[int, str] = {
    10000: "InvokePattern",
    10001: "SelectionPattern",
    10002: "ValuePattern",
    10003: "RangeValuePattern",
    10004: "ScrollPattern",
    10005: "ExpandCollapsePattern",
    10006: "GridPattern",
    10007: "GridItemPattern",
    10008: "MultipleViewPattern",
    10009: "WindowPattern",
    10010: "SelectionItemPattern",
    10011: "DockPattern",
    10012: "TablePattern",
    10013: "TableItemPattern",
    10014: "TextPattern",
    10015: "TogglePattern",
    10016: "TransformPattern",
    10017: "ScrollItemPattern",
    10018: "LegacyIAccessiblePattern",
    10019: "ItemContainerPattern",
    10020: "VirtualizedItemPattern",
    10021: "SynchronizedInputPattern",
}

_SENSITIVE_AUDIT_KEYS = frozenset({
    "password", "secret", "token", "key", "credential", "auth", "val", "value"
})


def compute_uia_operation_fingerprint(
    action: str,
    resolved_element: UIAElementInfo,
    locator: UIALocator,
    value: Optional[str] = None,
    request_id: Optional[str] = None,
    item_name: Optional[str] = None,
    target_automation_id: Optional[str] = None,
) -> str:
    """
    Compute canonical SHA-256 operation fingerprint binding a consequential UIA
    operation to the exact resolved target element, window, process, and payload.

    Untrusted element names and sensitive payload values are SHA-256 hashed
    before inclusion so fingerprints never embed raw secrets or UI strings.
    """
    norm_action = str(action or "").strip().lower()
    raw_name = getattr(resolved_element, "name", None)
    element_name_hash = (
        hashlib.sha256(str(raw_name).encode("utf-8")).hexdigest()
        if raw_name is not None
        else None
    )
    value_hash = (
        hashlib.sha256(str(value).encode("utf-8")).hexdigest()
        if (norm_action == "set_value" and value is not None)
        else None
    )
    automation_id = (
        locator.automation_id
        if getattr(locator, "automation_id", None) is not None
        else getattr(resolved_element, "automation_id", None)
    )
    fingerprint_data: Dict[str, Any] = {
        "action": norm_action,
        "process_id": int(resolved_element.process_id),
        "hwnd": int(resolved_element.hwnd),
        "automation_id": automation_id or "",
        "control_type": getattr(resolved_element, "control_type", "") or "",
        "element_name_hash": element_name_hash,
        "value_hash": value_hash,
        "request_id": str(request_id) if request_id else None,
    }
    if norm_action in ("select_item", "add_to_selection", "remove_from_selection", "select_combobox_item"):
        fingerprint_data["item_name_hash"] = (
            hashlib.sha256(str(item_name).encode("utf-8")).hexdigest()
            if item_name is not None
            else None
        )
        fingerprint_data["target_automation_id"] = str(target_automation_id or "")
    canonical = json.dumps(fingerprint_data, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sanitize_audit_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """Sanitize dictionary for audit logging, redacting sensitive keys."""
    out: Dict[str, Any] = {}
    for k, v in data.items():
        k_low = k.lower()
        if any(s in k_low for s in _SENSITIVE_AUDIT_KEYS):
            out[k] = "[REDACTED]"
        elif isinstance(v, dict):
            out[k] = _sanitize_audit_dict(v)
        elif isinstance(v, list):
            out[k] = [
                _sanitize_audit_dict(item) if isinstance(item, dict) else item
                for item in v
            ]
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class UIAError(Exception):
    """Base exception for all UI Automation errors."""
    pass


class UIANotAvailableError(UIAError):
    """Raised when UIA is not available on the current platform or library missing."""
    pass


class UIAElementNotFoundError(UIAError):
    """Raised when an element matching a locator cannot be found."""
    pass


class UIAAmbiguousLocatorError(UIAError):
    """Raised when a locator matches multiple elements and cannot be resolved unambiguously."""
    pass


class UIAPatternNotSupportedError(UIAError):
    """Raised when an element does not support the pattern required for an operation."""
    pass


class UIAStaleElementError(UIAError):
    """Raised when an element handle is stale and re-resolution failed."""
    pass


class UIALocatorError(UIAError):
    """Raised when a locator is invalid or insufficiently specific."""
    pass


class UIASecurityError(UIAError):
    """Raised when an operation violates security boundaries (UAC, cross-window, unapproved app)."""
    pass


class UIAEmergencyStopError(UIAError):
    """Raised when an operation is denied because EmergencyStop is active."""
    pass


class UIACancelledError(UIAError):
    """Raised when an operation is cancelled via cooperative cancellation token."""
    pass


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class UIAWindowInfo:
    """Information about a discoverable top-level window."""
    hwnd: int
    process_id: int
    process_name: str
    window_title: str           # treated as untrusted content
    class_name: str
    is_visible: bool
    is_enabled: bool
    automation_id: str

    # Provenance — identifies source application
    provenance: dict = field(default_factory=dict)


@dataclass(frozen=True)
class UIAElementInfo:
    """Accessibility information for a specific UI element."""
    control_type: str
    name: str                   # accessible name — untrusted
    automation_id: str
    class_name: str
    is_enabled: bool
    is_offscreen: bool
    is_password: bool           # True if PasswordEdit or protected
    supported_patterns: list[str]
    value: Optional[str]        # None if password, None if unavailable

    # Provenance
    hwnd: int
    process_id: int
    depth: int
    is_stale: bool = False


@dataclass
class UIALocator:
    """Deterministic element locator based on accessibility properties."""
    process_id: Optional[int] = None
    hwnd: Optional[int] = None
    control_type: Optional[str] = None
    automation_id: Optional[str] = None
    name: Optional[str] = None           # exact match only
    class_name: Optional[str] = None
    index: Optional[int] = None          # 0-based among matches, only if automation_id unavailable

    def is_specific_enough(self) -> bool:
        """
        Return True if locator is specific enough to avoid ambiguous resolution.
        Requires either automation_id or (name and (hwnd or process_id)).
        """
        return bool(self.automation_id) or bool(self.name and (self.hwnd or self.process_id))


# ---------------------------------------------------------------------------
# Direct ctypes UIAutomation COM Backend
# ---------------------------------------------------------------------------

def _is_emergency_stop_active(emergency_stop: Optional[Any]) -> bool:
    """Return True if an EmergencyStop object is active (supports is_active/is_set)."""
    if emergency_stop is None:
        return False
    for attr in ("is_active", "is_set"):
        fn = getattr(emergency_stop, attr, None)
        if callable(fn):
            try:
                if fn() is True:
                    return True
            except Exception:
                return True
    return getattr(emergency_stop, "active", False) is True


class _CtypesUIABackend:
    """
    Direct Windows UI Automation COM backend using ctypes and pywin32.
    Provides real Windows UIA interaction when third-party packages are absent.

    Limitation: synchronous Win32 COM calls block the calling thread until COM
    returns. EmergencyStop is enforced before entry, across BFS traversal steps,
    and after COM calls return.
    """

    def __init__(self, emergency_stop: Optional[Any] = None) -> None:
        self._thread_local = threading.local()
        self._emergency_stop = emergency_stop
        self._initialized = False
        if _UIA_AVAILABLE:
            p_uia = None
            try:
                self._ensure_com()
                p_uia = self._get_uia_interface()
                if p_uia and p_uia.value:
                    self._initialized = True
            except Exception as exc:
                _log.warning("Failed to initialize ctypes UIA backend: %s", exc)
            finally:
                if p_uia and p_uia.value:
                    self._release_com(p_uia)

    def is_available(self) -> bool:
        return self._initialized

    def _check_emergency_stop(self, operation: str) -> None:
        if _is_emergency_stop_active(self._emergency_stop):
            reason = getattr(self._emergency_stop, "reason", "Emergency stop active")
            raise UIAEmergencyStopError(
                f"Emergency stop active — UIA backend '{operation}' denied: {reason}"
            )

    @staticmethod
    def _release_com(p_obj: Any) -> None:
        """Safely invoke IUnknown::Release (vtable slot 2) on a COM pointer."""
        if p_obj is None or not getattr(p_obj, "value", None):
            return
        try:
            import ctypes
            from ctypes import POINTER, c_ulong, c_void_p

            vtbl = ctypes.cast(p_obj, POINTER(POINTER(c_void_p))).contents
            release_fn = ctypes.WINFUNCTYPE(c_ulong, c_void_p)(vtbl[2])
            release_fn(p_obj)
        except Exception:
            pass

    def _ensure_com(self) -> None:
        if not getattr(self._thread_local, "com_initialized", False):
            import ctypes
            from ctypes import c_long

            ole32 = ctypes.windll.ole32
            ole32.CoInitialize.restype = c_long
            hr = ole32.CoInitialize(None)
            # S_OK (0), S_FALSE (1), RPC_E_CHANGED_MODE (-2147417850: MTA already active)
            if hr not in (0, 1, -2147417850):
                raise UIANotAvailableError(f"CoInitialize failed: hr={hex(hr & 0xFFFFFFFF)}")
            self._thread_local.com_initialized = True

    def _get_uia_interface(self):
        self._ensure_com()
        import ctypes
        from ctypes import Structure, byref, c_long, c_void_p, wintypes

        class GUID(Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_byte * 8),
            ]

        CLSID_CUIAutomation = GUID(
            0xFF48DBA4,
            0x60EF,
            0x4201,
            (ctypes.c_byte * 8)(0xAA, 0x87, 0x54, 0x10, 0x3E, 0xEF, 0x59, 0x4E),
        )
        IID_IUIAutomation = GUID(
            0x30CBE57D,
            0xD9D0,
            0x452A,
            (ctypes.c_byte * 8)(0xAB, 0x13, 0x7A, 0xC5, 0xAC, 0x48, 0x25, 0xEE),
        )

        p_uia = c_void_p()
        ole32 = ctypes.windll.ole32
        ole32.CoCreateInstance.restype = c_long
        hr = ole32.CoCreateInstance(
            byref(CLSID_CUIAutomation),
            None,
            1,
            byref(IID_IUIAutomation),
            byref(p_uia),
        )
        if hr < 0 or not p_uia.value:
            raise UIANotAvailableError(
                f"CoCreateInstance(CUIAutomation) failed: hr={hex(hr & 0xFFFFFFFF)}"
            )
        return p_uia

    def _attach_thread_desktop(self) -> None:
        """Attach current thread to Default desktop only when needed, closing opened handle."""
        hdesk = None
        try:
            import ctypes
            from ctypes import byref, create_unicode_buffer, wintypes

            kernel32 = ctypes.windll.kernel32
            user32 = ctypes.windll.user32
            user32.GetThreadDesktop.restype = wintypes.HANDLE
            user32.OpenDesktopW.restype = wintypes.HANDLE
            user32.CloseDesktop.argtypes = [wintypes.HANDLE]
            user32.CloseDesktop.restype = wintypes.BOOL

            curr_desk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
            if curr_desk:
                name_buf = create_unicode_buffer(256)
                needed = wintypes.DWORD(0)
                # UOI_NAME = 2
                if user32.GetUserObjectInformationW(
                    curr_desk, 2, name_buf, ctypes.sizeof(name_buf), byref(needed)
                ):
                    if name_buf.value.lower() == "default":
                        return

            hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                user32.SetThreadDesktop(hdesk)
        except Exception as exc:
            _log.debug("_attach_thread_desktop skipped: %s", exc)
        finally:
            if hdesk:
                try:
                    import ctypes
                    ctypes.windll.user32.CloseDesktop(hdesk)
                except Exception:
                    pass

    def get_process_name(self, hwnd: int) -> str:
        """Resolve process name for an HWND."""
        try:
            import win32process
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == 0:
                return "System"
            try:
                import psutil
                proc = psutil.Process(pid)
                return proc.name()
            except Exception:
                return f"pid_{pid}"
        except Exception:
            return "unknown"

    def discover_windows(self, max_count: int = MAX_WINDOWS_TO_DISCOVER) -> list[UIAWindowInfo]:
        """Enumerate top-level visible windows using win32gui + UIA."""
        self._check_emergency_stop("discover_windows")
        self._attach_thread_desktop()
        import win32gui
        import win32process

        results: list[UIAWindowInfo] = []
        visited_hwnds: Set[int] = set()

        def _enum_cb(hwnd: int, _: Any) -> bool:
            if _is_emergency_stop_active(self._emergency_stop):
                return False
            if len(results) >= max_count:
                return False
            if hwnd in visited_hwnds:
                return True
            visited_hwnds.add(hwnd)

            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True

                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid == 0:
                    return True

                title = win32gui.GetWindowText(hwnd) or ""
                cls_name = win32gui.GetClassName(hwnd) or ""
                is_enabled = bool(win32gui.IsWindowEnabled(hwnd))
                proc_name = self.get_process_name(hwnd)

                # Skip windows without title unless standard application window
                if not title.strip() and cls_name in ("Default", "Progman"):
                    return True

                info = UIAWindowInfo(
                    hwnd=hwnd,
                    process_id=pid,
                    process_name=proc_name,
                    window_title=title[:MAX_PROPERTY_LENGTH],
                    class_name=cls_name[:MAX_PROPERTY_LENGTH],
                    is_visible=True,
                    is_enabled=is_enabled,
                    automation_id="",
                    provenance={"source": "uia_live", "is_untrusted": True, "hwnd": hwnd},
                )
                results.append(info)
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception as exc:
            _log.debug("EnumWindows finished or interrupted: %s", exc)

        self._check_emergency_stop("discover_windows")
        return results[:max_count]

    def _read_bstr(self, p_func, p_elem) -> str:
        import ctypes
        from ctypes import byref, c_void_p

        oleaut32 = ctypes.windll.oleaut32
        oleaut32.SysFreeString.argtypes = [c_void_p]
        ptr = c_void_p()
        try:
            hr = p_func(p_elem, byref(ptr))
            if hr >= 0 and ptr.value:
                return ctypes.wstring_at(ptr.value)
            return ""
        finally:
            if ptr.value:
                oleaut32.SysFreeString(ptr)

    def _read_element_info(self, p_elem, hwnd: int, depth: int) -> UIAElementInfo:
        import ctypes
        from ctypes import POINTER, byref, c_int, c_long, c_void_p

        vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents

        get_CurrentProcessId = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vtbl[20])
        get_CurrentControlType = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vtbl[21])
        get_CurrentName = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(vtbl[23])
        get_CurrentIsEnabled = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vtbl[28])
        get_CurrentAutomationId = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(vtbl[29])
        get_CurrentClassName = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(vtbl[30])
        get_CurrentIsPassword = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vtbl[35])
        get_CurrentIsOffscreen = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vtbl[38])
        GetCurrentPattern = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, POINTER(c_void_p))(vtbl[16])

        pid = c_int()
        get_CurrentProcessId(p_elem, byref(pid))

        ctype = c_int()
        get_CurrentControlType(p_elem, byref(ctype))
        control_type_str = UIA_CONTROL_TYPE_NAMES.get(ctype.value, f"Custom_{ctype.value}")

        name = self._read_bstr(get_CurrentName, p_elem)
        auto_id = self._read_bstr(get_CurrentAutomationId, p_elem)
        cls_name = self._read_bstr(get_CurrentClassName, p_elem)

        is_enabled = c_int(1)
        get_CurrentIsEnabled(p_elem, byref(is_enabled))

        is_offscreen = c_int(0)
        get_CurrentIsOffscreen(p_elem, byref(is_offscreen))

        is_pwd = c_int(0)
        get_CurrentIsPassword(p_elem, byref(is_pwd))
        is_password_val = bool(is_pwd.value)

        # Detect password by name/type/class
        low_name = name.lower()
        low_cls = cls_name.lower()
        if "password" in low_name or "password" in low_cls or control_type_str == "PasswordEdit":
            is_password_val = True

        # Check supported patterns and release every COM pattern interface
        patterns: list[str] = []
        val_str: Optional[str] = None
        for pat_id, pat_name in (
            (10000, "InvokePattern"),
            (10002, "ValuePattern"),
            (10005, "ExpandCollapsePattern"),
        ):
            p_pat = c_void_p()
            try:
                hr = GetCurrentPattern(p_elem, pat_id, byref(p_pat))
                if hr >= 0 and p_pat.value:
                    patterns.append(pat_name)
                    if pat_id == 10002 and not is_password_val:
                        val_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
                        get_CurrentValue = ctypes.WINFUNCTYPE(
                            c_long, c_void_p, POINTER(c_void_p)
                        )(val_vtbl[4])
                        val_str = self._read_bstr(get_CurrentValue, p_pat)
            finally:
                if p_pat.value:
                    self._release_com(p_pat)

        return UIAElementInfo(
            control_type=control_type_str[:MAX_PROPERTY_LENGTH],
            name=name[:MAX_PROPERTY_LENGTH],
            automation_id=auto_id[:MAX_PROPERTY_LENGTH],
            class_name=cls_name[:MAX_PROPERTY_LENGTH],
            is_enabled=bool(is_enabled.value),
            is_offscreen=bool(is_offscreen.value),
            is_password=is_password_val,
            supported_patterns=patterns,
            value=val_str[:MAX_PROPERTY_LENGTH] if val_str is not None else None,
            hwnd=hwnd,
            process_id=pid.value,
            depth=depth,
        )

    def inspect_window_elements(
        self,
        hwnd: int,
        max_depth: int = MAX_TREE_DEPTH,
        max_elements: int = MAX_ELEMENTS,
    ) -> list[UIAElementInfo]:
        """Traverse element tree for an HWND up to max_depth and max_elements."""
        self._check_emergency_stop("inspect_window_elements")
        self._attach_thread_desktop()
        import ctypes
        from ctypes import POINTER, byref, c_long, c_void_p

        p_uia = None
        p_root = None
        p_walker = None
        acquired_elems: list[c_void_p] = []

        try:
            p_uia = self._get_uia_interface()
            uia_vtbl = ctypes.cast(p_uia, POINTER(POINTER(c_void_p))).contents
            ElementFromHandle = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_void_p, POINTER(c_void_p)
            )(uia_vtbl[6])
            get_ControlViewWalker = ctypes.WINFUNCTYPE(
                c_long, c_void_p, POINTER(c_void_p)
            )(uia_vtbl[14])

            p_root = c_void_p()
            hr = ElementFromHandle(p_uia, c_void_p(hwnd), byref(p_root))
            if hr < 0 or not p_root.value:
                return []
            acquired_elems.append(p_root)

            p_walker = c_void_p()
            hr = get_ControlViewWalker(p_uia, byref(p_walker))
            if hr < 0 or not p_walker.value:
                return []

            walker_vtbl = ctypes.cast(p_walker, POINTER(POINTER(c_void_p))).contents
            GetFirstChildElement = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_void_p, POINTER(c_void_p)
            )(walker_vtbl[4])
            GetNextSiblingElement = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_void_p, POINTER(c_void_p)
            )(walker_vtbl[6])

            elements: list[UIAElementInfo] = []
            try:
                elements.append(self._read_element_info(p_root, hwnd, depth=0))
            except Exception:
                pass

            queue: list[tuple[c_void_p, int]] = [(p_root, 0)]

            while queue and len(elements) < max_elements:
                self._check_emergency_stop("inspect_window_elements")
                curr_elem, curr_depth = queue.pop(0)
                if curr_depth >= max_depth:
                    continue

                p_child = c_void_p()
                hr = GetFirstChildElement(p_walker, curr_elem, byref(p_child))
                while hr >= 0 and p_child.value and len(elements) < max_elements:
                    self._check_emergency_stop("inspect_window_elements")
                    acquired_elems.append(p_child)
                    try:
                        info = self._read_element_info(p_child, hwnd, depth=curr_depth + 1)
                        elements.append(info)
                        queue.append((p_child, curr_depth + 1))
                    except Exception:
                        pass

                    p_next = c_void_p()
                    hr = GetNextSiblingElement(p_walker, p_child, byref(p_next))
                    p_child = p_next

                if p_child.value and p_child not in acquired_elems:
                    acquired_elems.append(p_child)

            return elements[:max_elements]
        finally:
            for elem_ptr in reversed(acquired_elems):
                self._release_com(elem_ptr)
            if p_walker and p_walker.value:
                self._release_com(p_walker)
            if p_uia and p_uia.value:
                self._release_com(p_uia)

    @staticmethod
    def _matches_locator(elem: UIAElementInfo, locator: UIALocator) -> bool:
        if locator.automation_id is not None and elem.automation_id != locator.automation_id:
            return False
        if locator.name is not None and elem.name != locator.name:
            return False
        if locator.control_type is not None and elem.control_type.lower() != locator.control_type.lower():
            return False
        if locator.class_name is not None and elem.class_name != locator.class_name:
            return False
        if locator.process_id is not None and elem.process_id != locator.process_id:
            return False
        return True

    def _find_com_element(
        self,
        hwnd: int,
        locator: UIALocator,
        max_depth: int = MAX_TREE_DEPTH,
        max_elements: int = MAX_ELEMENTS,
    ) -> tuple[Any, UIAElementInfo]:
        """
        Walk the live COM tree for hwnd and return (chosen_p_elem, element_info).
        The caller owns chosen_p_elem and MUST release it via _release_com().
        All non-selected COM element pointers, walker, and UIA interface are released here.
        """
        import ctypes
        from ctypes import POINTER, byref, c_long, c_void_p

        p_uia = None
        p_walker = None
        acquired_elems: list[c_void_p] = []
        chosen_elem: Optional[c_void_p] = None

        try:
            p_uia = self._get_uia_interface()
            uia_vtbl = ctypes.cast(p_uia, POINTER(POINTER(c_void_p))).contents
            ElementFromHandle = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_void_p, POINTER(c_void_p)
            )(uia_vtbl[6])
            get_ControlViewWalker = ctypes.WINFUNCTYPE(
                c_long, c_void_p, POINTER(c_void_p)
            )(uia_vtbl[14])

            p_root = c_void_p()
            hr = ElementFromHandle(p_uia, c_void_p(hwnd), byref(p_root))
            if hr < 0 or not p_root.value:
                raise UIAElementNotFoundError(
                    f"ElementFromHandle failed for hwnd={hwnd}: hr={hex(hr & 0xFFFFFFFF)}"
                )
            acquired_elems.append(p_root)

            p_walker = c_void_p()
            hr = get_ControlViewWalker(p_uia, byref(p_walker))
            if hr < 0 or not p_walker.value:
                raise UIAError(
                    f"get_ControlViewWalker failed for hwnd={hwnd}: hr={hex(hr & 0xFFFFFFFF)}"
                )

            walker_vtbl = ctypes.cast(p_walker, POINTER(POINTER(c_void_p))).contents
            GetFirstChildElement = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_void_p, POINTER(c_void_p)
            )(walker_vtbl[4])
            GetNextSiblingElement = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_void_p, POINTER(c_void_p)
            )(walker_vtbl[6])

            matches: list[tuple[c_void_p, UIAElementInfo]] = []
            visited = 0

            try:
                root_info = self._read_element_info(p_root, hwnd, depth=0)
                visited += 1
                if self._matches_locator(root_info, locator):
                    matches.append((p_root, root_info))
            except Exception:
                pass

            queue: list[tuple[c_void_p, int]] = [(p_root, 0)]
            while queue and visited < max_elements:
                self._check_emergency_stop("_find_com_element")
                curr_elem, curr_depth = queue.pop(0)
                if curr_depth >= max_depth:
                    continue

                p_child = c_void_p()
                hr = GetFirstChildElement(p_walker, curr_elem, byref(p_child))
                while hr >= 0 and p_child.value and visited < max_elements:
                    self._check_emergency_stop("_find_com_element")
                    acquired_elems.append(p_child)
                    visited += 1
                    try:
                        info = self._read_element_info(p_child, hwnd, depth=curr_depth + 1)
                        if self._matches_locator(info, locator):
                            matches.append((p_child, info))
                        queue.append((p_child, curr_depth + 1))
                    except Exception:
                        pass

                    p_next = c_void_p()
                    hr = GetNextSiblingElement(p_walker, p_child, byref(p_next))
                    p_child = p_next

                if p_child.value and p_child not in acquired_elems:
                    acquired_elems.append(p_child)

            if not matches:
                raise UIAElementNotFoundError(
                    f"No live COM element matching locator found in window {hwnd}"
                )

            if len(matches) > 1:
                if locator.index is not None:
                    if 0 <= locator.index < len(matches):
                        chosen_elem, chosen_info = matches[locator.index]
                    else:
                        raise UIAElementNotFoundError(
                            f"Locator index {locator.index} out of range for {len(matches)} matches"
                        )
                else:
                    raise UIAAmbiguousLocatorError(
                        f"Ambiguous locator: matched {len(matches)} live elements in window {hwnd}"
                    )
            else:
                chosen_elem, chosen_info = matches[0]

            return chosen_elem, chosen_info
        finally:
            for elem_ptr in reversed(acquired_elems):
                if chosen_elem is not None and elem_ptr is chosen_elem:
                    continue
                self._release_com(elem_ptr)
            if p_walker and p_walker.value:
                self._release_com(p_walker)
            if p_uia and p_uia.value:
                self._release_com(p_uia)

    def invoke(self, hwnd: int, locator: UIALocator) -> bool:
        """Invoke an element in window via IUIAutomationInvokePattern::Invoke."""
        self._check_emergency_stop("invoke")
        self._attach_thread_desktop()
        import ctypes
        from ctypes import POINTER, byref, c_int, c_long, c_void_p

        p_elem = None
        p_pattern = c_void_p()
        try:
            p_elem, info = self._find_com_element(hwnd, locator)
            if "InvokePattern" not in info.supported_patterns:
                raise UIAPatternNotSupportedError(
                    f"Element '{info.name}' does not support InvokePattern"
                )

            elem_vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
            GetCurrentPattern = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_int, POINTER(c_void_p)
            )(elem_vtbl[16])
            hr = GetCurrentPattern(p_elem, 10000, byref(p_pattern))
            if hr < 0 or not p_pattern.value:
                raise UIAPatternNotSupportedError(
                    f"GetCurrentPattern(InvokePattern) failed: hr={hex(hr & 0xFFFFFFFF)}"
                )

            pat_vtbl = ctypes.cast(p_pattern, POINTER(POINTER(c_void_p))).contents
            Invoke = ctypes.WINFUNCTYPE(c_long, c_void_p)(pat_vtbl[3])
            self._check_emergency_stop("invoke")
            hr = Invoke(p_pattern)
            if hr < 0:
                raise UIAError(
                    f"IUIAutomationInvokePattern::Invoke failed: hr={hex(hr & 0xFFFFFFFF)}"
                )
            self._check_emergency_stop("invoke")
            return True
        finally:
            if p_pattern.value:
                self._release_com(p_pattern)
            if p_elem is not None:
                self._release_com(p_elem)

    def set_value(self, hwnd: int, locator: UIALocator, value: str) -> bool:
        """Set value on an element in window via IUIAutomationValuePattern::SetValue."""
        self._check_emergency_stop("set_value")
        self._attach_thread_desktop()
        import ctypes
        from ctypes import POINTER, byref, c_int, c_long, c_void_p, c_wchar_p

        oleaut32 = ctypes.windll.oleaut32
        oleaut32.SysAllocString.argtypes = [c_wchar_p]
        oleaut32.SysAllocString.restype = c_void_p
        oleaut32.SysFreeString.argtypes = [c_void_p]

        p_elem = None
        p_pattern = c_void_p()
        bstr_val = None
        try:
            p_elem, info = self._find_com_element(hwnd, locator)
            if info.is_password:
                raise UIASecurityError("Cannot set value on password control")
            if "ValuePattern" not in info.supported_patterns:
                raise UIAPatternNotSupportedError(
                    f"Element '{info.name}' does not support ValuePattern"
                )

            elem_vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
            GetCurrentPattern = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_int, POINTER(c_void_p)
            )(elem_vtbl[16])
            hr = GetCurrentPattern(p_elem, 10002, byref(p_pattern))
            if hr < 0 or not p_pattern.value:
                raise UIAPatternNotSupportedError(
                    f"GetCurrentPattern(ValuePattern) failed: hr={hex(hr & 0xFFFFFFFF)}"
                )

            bstr_val = oleaut32.SysAllocString(str(value))
            if not bstr_val:
                raise UIAError("SysAllocString returned NULL during set_value")

            pat_vtbl = ctypes.cast(p_pattern, POINTER(POINTER(c_void_p))).contents
            SetValue = ctypes.WINFUNCTYPE(c_long, c_void_p, c_void_p)(pat_vtbl[3])
            self._check_emergency_stop("set_value")
            hr = SetValue(p_pattern, c_void_p(bstr_val))
            if hr < 0:
                raise UIAError(
                    f"IUIAutomationValuePattern::SetValue failed: hr={hex(hr & 0xFFFFFFFF)}"
                )
            self._check_emergency_stop("set_value")
            return True
        finally:
            if bstr_val:
                oleaut32.SysFreeString(c_void_p(bstr_val))
            if p_pattern.value:
                self._release_com(p_pattern)
            if p_elem is not None:
                self._release_com(p_elem)

    def set_focus(self, hwnd: int, locator: UIALocator) -> bool:
        """Set focus to an element in window via IUIAutomationElement::SetFocus."""
        self._check_emergency_stop("set_focus")
        self._attach_thread_desktop()
        import ctypes
        from ctypes import POINTER, c_long, c_void_p

        p_elem = None
        try:
            p_elem, _info = self._find_com_element(hwnd, locator)
            elem_vtbl = ctypes.cast(p_elem, POINTER(POINTER(c_void_p))).contents
            SetFocus = ctypes.WINFUNCTYPE(c_long, c_void_p)(elem_vtbl[3])
            self._check_emergency_stop("set_focus")
            hr = SetFocus(p_elem)
            if hr < 0:
                raise UIAError(
                    f"IUIAutomationElement::SetFocus failed: hr={hex(hr & 0xFFFFFFFF)}"
                )
            self._check_emergency_stop("set_focus")
            return True
        finally:
            if p_elem is not None:
                self._release_com(p_elem)


# ---------------------------------------------------------------------------
# Core UIAAdapter
# ---------------------------------------------------------------------------

class UIAAdapter:
    """
    Narrowly scoped Windows UI Automation adapter.

    Security properties:
    - All UI content is untrusted (window titles, control names, values).
    - Password controls are detected and values redacted.
    - Application boundaries enforced (can only target approved processes).
    - Operations require authorization + confirmation per existing NEMO policy.
    - EmergencyStop checked before each operation and after COM returns.
    - COM initialized per-thread.

    COM BLOCKING NOTE:
    - Underlying Win32 UIAutomation COM calls are synchronous and block the
      calling thread until Windows returns (typically bounded by
      OPERATION_TIMEOUT_MS=5000ms for responsive targets).
    - EmergencyStop and CancellationToken are checked at every COM boundary
      and between tree-walk elements, not mid-COM-invocation.
    - If a target application is hung or non-responsive, COM calls may block
      until Win32 times out internally.
    - Do not invoke multiple UIA calls concurrently on the same COM apartment;
      each thread initializes its own COM apartment via thread-local state.
    """

    def __init__(
        self,
        emergency_stop: Optional[Any] = None,
        approved_app_names: Optional[list[str]] = None,
        audit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        backend: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        audit_log_path: Optional[Union[str, Path]] = None,
    ) -> None:
        self._emergency_stop = emergency_stop
        self._approved_app_names: Set[str] = {
            a.lower().strip() for a in (approved_app_names or []) if a.strip()
        }
        self._audit_callback = audit_callback
        self._audit_records: list[Dict[str, Any]] = []
        self._audit_logger = audit_logger
        if self._audit_logger is None and audit_log_path is not None:
            from core.uia_audit import UIAAuditLogger
            self._audit_logger = UIAAuditLogger(log_path=audit_log_path)

        is_win = (sys.platform == "win32") and _UIA_AVAILABLE
        if backend is not None:
            self._backend = backend
            self._available = True
        else:
            self._backend = _CtypesUIABackend(emergency_stop=emergency_stop) if is_win else None
            self._available = is_win and self._backend is not None and self._backend.is_available()

    def is_available(self) -> bool:
        """Return True if UIA is available on this platform and backend initialized."""
        return bool(self._available and (sys.platform == "win32"))

    @property
    def audit_records(self) -> list[Dict[str, Any]]:
        """Return shallow copy of recorded audit events."""
        return list(self._audit_records)

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def discover_windows(self, cancellation_token: Optional[Any] = None) -> list[UIAWindowInfo]:
        """
        Discover eligible visible top-level windows.
        Returns bounded list (MAX_WINDOWS_TO_DISCOVER).
        Window titles and class names are untrusted content.
        Does NOT return windows from UAC secure desktop.
        """
        if not self._available:
            return []

        self._check_emergency_stop("discover_windows")
        self._check_cancellation(cancellation_token, "discover_windows")

        raw_windows = self._backend.discover_windows(max_count=MAX_WINDOWS_TO_DISCOVER)

        self._check_emergency_stop("discover_windows")
        self._check_cancellation(cancellation_token, "discover_windows")
        filtered: list[UIAWindowInfo] = []

        for win in raw_windows:
            if win.process_id == 0:
                continue
            if self._is_secure_desktop_window(
                hwnd=win.hwnd,
                title=win.window_title,
                class_name=win.class_name,
                process_name=win.process_name,
            ):
                continue
            if self._approved_app_names:
                p_name = win.process_name.lower()
                if not any(app in p_name for app in self._approved_app_names):
                    continue

            # Ensure untrusted content marking and truncation
            title_clean = win.window_title[:MAX_PROPERTY_LENGTH]
            provenance = dict(win.provenance)
            provenance["is_untrusted"] = True
            provenance["source"] = "uia"

            safe_info = UIAWindowInfo(
                hwnd=win.hwnd,
                process_id=win.process_id,
                process_name=win.process_name,
                window_title=title_clean,
                class_name=win.class_name[:MAX_PROPERTY_LENGTH],
                is_visible=win.is_visible,
                is_enabled=win.is_enabled,
                automation_id=win.automation_id[:MAX_PROPERTY_LENGTH],
                provenance=provenance,
            )
            filtered.append(safe_info)

            if len(filtered) >= MAX_WINDOWS_TO_DISCOVER:
                break

        self._audit("uia_discover_windows", {"count": len(filtered)})
        return filtered

    def inspect_window(
        self,
        hwnd: int,
        max_depth: int = MAX_TREE_DEPTH,
        cancellation_token: Optional[Any] = None,
    ) -> dict:
        """
        Return bounded accessibility tree for a window.
        Respects MAX_TREE_DEPTH and MAX_ELEMENTS.
        Password control values are redacted.
        Result is untrusted content.
        """
        if not self._available:
            raise UIANotAvailableError("UIA not available on this platform")

        self._check_emergency_stop("inspect_window")
        self._check_cancellation(cancellation_token, "inspect_window")

        proc_name = getattr(self._backend, "get_process_name", lambda h: "unknown")(hwnd)
        self._check_security_boundaries(hwnd, proc_name, operation="inspect_window")

        effective_depth = min(max(1, max_depth), MAX_TREE_DEPTH)
        elements: list[UIAElementInfo] = self._backend.inspect_window_elements(
            hwnd=hwnd,
            max_depth=effective_depth,
            max_elements=MAX_ELEMENTS,
        )

        self._check_emergency_stop("inspect_window")
        self._check_cancellation(cancellation_token, "inspect_window")

        safe_elements = [self._sanitize_element_info(e) for e in elements[:MAX_ELEMENTS]]

        result = {
            "hwnd": hwnd,
            "process_name": proc_name,
            "element_count": len(safe_elements),
            "elements": [e.__dict__ for e in safe_elements],
            "is_untrusted": True,
            "provenance": {
                "source": "uia",
                "hwnd": hwnd,
                "process_name": proc_name,
                "is_untrusted": True,
                "timestamp": time.time(),
            },
        }

        self._audit("uia_inspect_window", {"hwnd": hwnd, "element_count": len(safe_elements)})
        return result

    def resolve_element(
        self,
        hwnd: int,
        locator: UIALocator,
        cancellation_token: Optional[Any] = None,
    ) -> UIAElementInfo:
        """
        Resolve locator to exactly one element.
        Raises UIALocatorError if locator is not specific enough.
        Raises UIAAmbiguousLocatorError if multiple elements match without index.
        Raises UIAElementNotFoundError if no element matches.
        Validates against hwnd to prevent cross-window targeting.
        Re-validates element is not stale before returning.
        """
        if not self._available:
            raise UIANotAvailableError("UIA not available on this platform")

        if not locator.is_specific_enough():
            raise UIALocatorError("Locator is not specific enough to resolve unambiguously")

        if locator.hwnd is not None and locator.hwnd != hwnd:
            raise UIASecurityError(
                f"Cross-window target mismatch: locator hwnd={locator.hwnd} does not match target hwnd={hwnd}"
            )

        self._check_emergency_stop("resolve_element")
        self._check_cancellation(cancellation_token, "resolve_element")

        proc_name = getattr(self._backend, "get_process_name", lambda h: "unknown")(hwnd)
        self._check_security_boundaries(hwnd, proc_name, operation="resolve_element")

        # Resolve via backend inspect_window_elements
        elements = self._backend.inspect_window_elements(
            hwnd=hwnd,
            max_depth=MAX_TREE_DEPTH,
            max_elements=MAX_ELEMENTS,
        )

        self._check_emergency_stop("resolve_element")
        self._check_cancellation(cancellation_token, "resolve_element")

        matches = self._filter_elements(elements, locator)

        # Handle potential stale element retry
        if not matches:
            # Re-read once in case elements changed
            elements = self._backend.inspect_window_elements(
                hwnd=hwnd,
                max_depth=MAX_TREE_DEPTH,
                max_elements=MAX_ELEMENTS,
            )
            self._check_emergency_stop("resolve_element")
            self._check_cancellation(cancellation_token, "resolve_element")
            matches = self._filter_elements(elements, locator)

        if not matches:
            raise UIAElementNotFoundError(f"No element matching locator found in window {hwnd}")

        if len(matches) > 1:
            if locator.index is not None:
                if 0 <= locator.index < len(matches):
                    chosen = matches[locator.index]
                else:
                    raise UIAElementNotFoundError(
                        f"Locator index {locator.index} out of range for {len(matches)} matches"
                    )
            else:
                raise UIAAmbiguousLocatorError(
                    f"Ambiguous locator: matched {len(matches)} elements in window {hwnd}"
                )
        else:
            chosen = matches[0]

        # Verify not stale
        if getattr(chosen, "is_stale", False):
            raise UIAStaleElementError(f"Resolved element is stale in window {hwnd}")

        return self._sanitize_element_info(chosen)

    def invoke_element(
        self,
        hwnd: int,
        locator: UIALocator,
        cancellation_token: Optional[Any] = None,
    ) -> dict:
        """
        Invoke a control (requires InvokePattern support).
        CONSEQUENTIAL — requires confirmation via existing NEMO approval flow.
        Checks EmergencyStop and cancellation before and after resolution.
        """
        self._check_emergency_stop("invoke_element")
        self._check_cancellation(cancellation_token, "invoke_element")

        element = self.resolve_element(hwnd, locator)

        if "InvokePattern" not in element.supported_patterns:
            raise UIAPatternNotSupportedError(
                f"Element '{element.name}' does not support InvokePattern (patterns: {element.supported_patterns})"
            )

        self._check_cancellation(cancellation_token, "invoke_element")
        self._check_emergency_stop("invoke_element")

        success = self._backend.invoke(hwnd, locator)
        self._check_emergency_stop("invoke_element")
        self._check_cancellation(cancellation_token, "invoke_element")
        res = {
            "success": bool(success),
            "action": "invoke_element",
            "hwnd": hwnd,
            "element": element.__dict__,
            "is_untrusted": True,
        }
        self._audit("uia_invoke_element", {"hwnd": hwnd, "element": element.__dict__})
        return res

    def set_value(
        self,
        hwnd: int,
        locator: UIALocator,
        value: str,
        cancellation_token: Optional[Any] = None,
    ) -> dict:
        """
        Set value on a control (requires ValuePattern support).
        CONSEQUENTIAL — requires confirmation.
        Never set value on password controls.
        """
        self._check_emergency_stop("set_value")
        self._check_cancellation(cancellation_token, "set_value")

        element = self.resolve_element(hwnd, locator)

        if element.is_password:
            self._audit("uia_denial", {"reason": "set_value on password control denied", "hwnd": hwnd})
            raise UIASecurityError("Cannot set value on password control")

        if "ValuePattern" not in element.supported_patterns:
            raise UIAPatternNotSupportedError(
                f"Element '{element.name}' does not support ValuePattern (patterns: {element.supported_patterns})"
            )

        self._check_cancellation(cancellation_token, "set_value")
        self._check_emergency_stop("set_value")

        success = self._backend.set_value(hwnd, locator, value)
        self._check_emergency_stop("set_value")
        self._check_cancellation(cancellation_token, "set_value")
        res = {
            "success": bool(success),
            "action": "set_value",
            "hwnd": hwnd,
            "element": element.__dict__,
            "is_untrusted": True,
        }
        # Sensitive values masked in audit
        is_sensitive = element.is_password or (bool(locator.name) and "password" in locator.name.lower())
        self._audit("uia_set_value", {
            "hwnd": hwnd,
            "locator": locator.__dict__,
            "value": "[REDACTED]" if is_sensitive else "[SET_VALUE]"
        })
        return res

    def set_focus(
        self,
        hwnd: int,
        locator: UIALocator,
        cancellation_token: Optional[Any] = None,
    ) -> dict:
        """Focus an element. Low risk — still checks EmergencyStop and cancellation."""
        self._check_emergency_stop("set_focus")
        self._check_cancellation(cancellation_token, "set_focus")

        element = self.resolve_element(hwnd, locator)
        self._check_cancellation(cancellation_token, "set_focus")
        self._check_emergency_stop("set_focus")

        success = self._backend.set_focus(hwnd, locator)
        self._check_emergency_stop("set_focus")
        self._check_cancellation(cancellation_token, "set_focus")
        res = {
            "success": bool(success),
            "action": "set_focus",
            "hwnd": hwnd,
            "element": element.__dict__,
            "is_untrusted": True,
        }
        self._audit("uia_set_focus", {"hwnd": hwnd, "element": element.__dict__})
        return res

    def inspect_element(
        self,
        hwnd: int,
        locator: UIALocator,
        cancellation_token: Optional[Any] = None,
    ) -> dict:
        """Inspect single element properties without invoking."""
        element = self.resolve_element(hwnd, locator, cancellation_token=cancellation_token)
        return {
            "success": True,
            "action": "inspect_element",
            "element": element.__dict__,
            "is_untrusted": True,
        }

    # -----------------------------------------------------------------------
    # Security & Audit Checks
    # -----------------------------------------------------------------------

    def _check_emergency_stop(self, operation: str) -> None:
        """Check EmergencyStop latch and fail closed if active."""
        if _is_emergency_stop_active(self._emergency_stop):
            reason = getattr(self._emergency_stop, "reason", "Emergency stop active")
            self._audit("uia_emergency_stop_denial", {"operation": operation, "reason": reason})
            raise UIAEmergencyStopError(f"Emergency stop active — UIA operation '{operation}' denied: {reason}")

    def _check_cancellation(self, token: Optional[Any], operation: str) -> None:
        """Check cooperative cancellation token."""
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            reason = getattr(token, "reason", "Operation cancelled")
            self._audit("uia_cancellation", {"operation": operation, "reason": reason})
            raise UIACancelledError(f"UIA operation '{operation}' cancelled: {reason}")

    def _check_security_boundaries(self, hwnd: int, process_name: str, operation: str) -> None:
        """Enforce secure desktop, UAC, and application allowlist boundaries."""
        if self._is_secure_desktop_window(hwnd=hwnd, process_name=process_name):
            self._audit("uia_denial", {"reason": "secure_desktop_or_uac", "hwnd": hwnd, "operation": operation})
            raise UIASecurityError(f"Window {hwnd} ({process_name}) belongs to secure desktop / UAC prompt. Automation denied.")

        if self._approved_app_names:
            p_name = (process_name or "").lower().strip()
            if not any(app in p_name for app in self._approved_app_names):
                self._audit("uia_denial", {"reason": "unapproved_application", "process_name": process_name, "hwnd": hwnd})
                raise UIASecurityError(
                    f"Process '{process_name}' (hwnd {hwnd}) is not in approved application allowlist: {sorted(self._approved_app_names)}"
                )

    @staticmethod
    def _is_secure_desktop_window(
        hwnd: int,
        title: str = "",
        class_name: str = "",
        process_name: str = "",
    ) -> bool:
        """Detect if a window belongs to the Windows secure desktop (UAC / logon)."""
        p_name = (process_name or "").lower()
        if p_name in ("consent.exe", "logonui.exe", "winlogon.exe"):
            return True

        t_low = (title or "").lower()
        cls_low = (class_name or "").lower()

        if "user account control" in t_low or "windows security" in t_low:
            return True
        if "credential dialog" in cls_low or "secureresults" in cls_low:
            return True
        return False

    @staticmethod
    def _is_password_control(element: Any) -> bool:
        """Detect password/protected controls to prevent value exposure."""
        if getattr(element, "is_password", False):
            return True
        c_type = getattr(element, "control_type", "").lower()
        if c_type in ("passwordedit", "password"):
            return True
        c_name = getattr(element, "name", "").lower()
        cls_name = getattr(element, "class_name", "").lower()
        auto_id = getattr(element, "automation_id", "").lower()
        for term in ("password", "passwd", "pin"):
            if term in c_name or term in cls_name or term in auto_id:
                return True
        return False

    def _sanitize_element_info(self, element: UIAElementInfo) -> UIAElementInfo:
        """Redact password values and truncate string properties to bounds."""
        is_pwd = self._is_password_control(element)
        val = None if is_pwd else (
            element.value[:MAX_PROPERTY_LENGTH] if element.value is not None else None
        )
        sanitized = UIAElementInfo(
            control_type=element.control_type[:MAX_PROPERTY_LENGTH],
            name=element.name[:MAX_PROPERTY_LENGTH],
            automation_id=element.automation_id[:MAX_PROPERTY_LENGTH],
            class_name=element.class_name[:MAX_PROPERTY_LENGTH],
            is_enabled=element.is_enabled,
            is_offscreen=element.is_offscreen,
            is_password=is_pwd,
            supported_patterns=list(element.supported_patterns),
            value=val,
            hwnd=element.hwnd,
            process_id=element.process_id,
            depth=element.depth,
            is_stale=getattr(element, "is_stale", False),
        )
        for extra_attr in (
            "horizontally_scrollable",
            "vertically_scrollable",
            "horizontal_scroll_percent",
            "vertical_scroll_percent",
            "expand_collapse_state",
            "toggle_state",
            "process_name",
        ):
            if extra_attr in getattr(element, "__dict__", {}):
                object.__setattr__(sanitized, extra_attr, element.__dict__[extra_attr])
        return sanitized

    def _filter_elements(self, elements: list[UIAElementInfo], locator: UIALocator) -> list[UIAElementInfo]:
        """Filter element list strictly by locator criteria."""
        matches: list[UIAElementInfo] = []
        for elem in elements:
            if locator.automation_id is not None and elem.automation_id != locator.automation_id:
                continue
            if locator.name is not None and elem.name != locator.name:
                continue
            if locator.control_type is not None and elem.control_type.lower() != locator.control_type.lower():
                continue
            if locator.class_name is not None and elem.class_name != locator.class_name:
                continue
            if locator.process_id is not None and elem.process_id != locator.process_id:
                continue
            matches.append(elem)
        return matches

    def _audit(self, event_type: str, data: Dict[str, Any]) -> None:
        """Record sanitized audit event in-memory and to persistent UIAAuditLogger."""
        sanitized = _sanitize_audit_dict(data)
        record = {
            "event": event_type,
            "timestamp": time.time(),
            "data": sanitized,
        }
        self._audit_records.append(record)
        _log.info("[UIA AUDIT] %s: %s", event_type, sanitized)
        if self._audit_logger is None:
            try:
                from core.uia_audit import UIAAuditLogger
                self._audit_logger = UIAAuditLogger()
            except Exception as exc:
                _log.warning("Failed to initialize persistent UIAAuditLogger: %s", exc)
        if self._audit_logger is not None:
            hwnd = sanitized.get("hwnd")
            op = str(sanitized.get("operation") or event_type.replace("uia_", ""))
            if event_type == "uia_emergency_stop_denial":
                self._audit_logger.log_emergency_stop(
                    action=op,
                    reason=str(sanitized.get("reason", "")),
                    hwnd=hwnd,
                )
            elif event_type == "uia_cancellation":
                self._audit_logger.log_cancellation(
                    action=op,
                    reason=str(sanitized.get("reason", "")),
                    hwnd=hwnd,
                )
            elif event_type == "uia_denial":
                self._audit_logger.log_auth_denied(
                    action=op,
                    reason=str(sanitized.get("reason", "security_boundary_denied")),
                    hwnd=hwnd,
                )
            else:
                self._audit_logger.log_exec_success(
                    action=op,
                    outcome_summary=event_type,
                    hwnd=hwnd,
                )
        if self._audit_callback is not None:
            try:
                self._audit_callback(event_type, record)
            except Exception as exc:
                _log.warning("Audit callback failed: %s", exc)
