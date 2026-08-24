"""
core/computer_use/accessibility.py
=====================================
NEMO Phase 19 -- Windows Accessibility / UI Automation

Discovers windows, controls and accessible UI elements using the Windows
Accessibility API (IAccessible via ctypes + win32gui/win32api) and the
UI Automation COM interface via pywin32.

Design principles:
  - READ / OBSERVE FIRST -- this module discovers, it does not click.
  - All element interaction must go through ActionDispatcher.
  - Graceful degradation: falls back to window list if full COM fails.
  - No hard dependency: missing win32 → availability = False, all methods
    return safe empty results.

Security: No action triggers any click/key press. The caller must use
ComputerController.input to act on discovered elements.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.computer_use.accessibility")


# ---------------------------------------------------------------------------
# Dependency detection
# ---------------------------------------------------------------------------

def _has_win32() -> bool:
    try:
        import win32gui  # noqa: F401
        return True
    except ImportError:
        return False


def _has_win32com() -> bool:
    try:
        import win32com.client  # noqa: F401
        return True
    except (ImportError, AttributeError):
        return False


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class ControlInfo:
    """Description of a UI control discovered via accessibility APIs."""
    hwnd: int = 0
    name: str = ""
    control_type: str = ""        # Button, Edit, List, etc.
    class_name: str = ""
    is_enabled: bool = True
    is_visible: bool = True
    rect: Tuple[int, int, int, int] = (0, 0, 0, 0)   # left, top, right, bottom
    parent_hwnd: int = 0
    children: List["ControlInfo"] = field(default_factory=list)
    accessible_name: str = ""
    value: str = ""
    role: str = ""

    @property
    def center(self) -> Tuple[int, int]:
        """Center point of the control's bounding rect."""
        l, t, r, b = self.rect
        return ((l + r) // 2, (t + b) // 2)

    @property
    def width(self) -> int:
        return max(0, self.rect[2] - self.rect[0])

    @property
    def height(self) -> int:
        return max(0, self.rect[3] - self.rect[1])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "name": self.name,
            "control_type": self.control_type,
            "class_name": self.class_name,
            "is_enabled": self.is_enabled,
            "is_visible": self.is_visible,
            "rect": list(self.rect),
            "center": list(self.center),
            "accessible_name": self.accessible_name,
            "value": self.value,
            "role": self.role,
        }


@dataclass
class AccessibilityResult:
    """Result of an accessibility discovery operation."""
    success: bool
    message: str = ""
    windows: List[ControlInfo] = field(default_factory=list)
    elements: List[ControlInfo] = field(default_factory=list)
    latency_s: float = 0.0

    @classmethod
    def ok(cls, message: str, windows=None, elements=None, latency_s: float = 0.0) -> "AccessibilityResult":
        return cls(success=True, message=message,
                   windows=windows or [], elements=elements or [],
                   latency_s=latency_s)

    @classmethod
    def fail(cls, message: str) -> "AccessibilityResult":
        return cls(success=False, message=message)


# ---------------------------------------------------------------------------
# Windows control type map (common class names → logical types)
# ---------------------------------------------------------------------------

_CLASS_TO_TYPE: Dict[str, str] = {
    "Button":              "Button",
    "Edit":                "Edit",
    "RichEdit20W":         "RichEdit",
    "RichEditD2DPT":       "RichEdit",
    "Static":              "Label",
    "ListBox":             "List",
    "ComboBox":            "ComboBox",
    "msctls_trackbar32":   "Slider",
    "msctls_progress32":   "ProgressBar",
    "SysTabControl32":     "TabControl",
    "SysTreeView32":       "TreeView",
    "SysListView32":       "ListView",
    "ToolbarWindow32":     "Toolbar",
    "ScrollBar":           "ScrollBar",
    "Dialog":              "Dialog",
    "NETUI0":              "RibbonButton",
    "NETUI2":              "RibbonGroup",
}


def _classify(class_name: str) -> str:
    for prefix, ctype in _CLASS_TO_TYPE.items():
        if class_name.startswith(prefix):
            return ctype
    return class_name or "Unknown"


# ---------------------------------------------------------------------------
# AccessibilityController
# ---------------------------------------------------------------------------

class AccessibilityController:
    """
    Read-oriented Windows accessibility discovery.

    All methods return AccessibilityResult or ControlInfo objects.
    Nothing in this class clicks or types — that goes through ActionDispatcher.
    """

    def __init__(self) -> None:
        self._win32_ok = _has_win32()
        self._com_ok   = _has_win32com()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        return self._win32_ok

    def availability_report(self) -> Dict[str, Any]:
        return {
            "win32gui": self._win32_ok,
            "win32com": self._com_ok,
            "available": self._win32_ok,
        }

    def discover_windows(self) -> AccessibilityResult:
        """Return all visible top-level windows."""
        t0 = time.perf_counter()
        if not self._win32_ok:
            return AccessibilityResult.fail("win32gui not available")
        try:
            import win32gui, win32con  # noqa
            windows: List[ControlInfo] = []

            def _enum(hwnd: int, _: Any) -> bool:
                if win32gui.IsWindowVisible(hwnd):
                    try:
                        title = win32gui.GetWindowText(hwnd)
                        cls   = win32gui.GetClassName(hwnd)
                        rect  = win32gui.GetWindowRect(hwnd)
                        ci = ControlInfo(
                            hwnd=hwnd,
                            name=title,
                            class_name=cls,
                            control_type=_classify(cls),
                            rect=rect,
                            is_visible=True,
                        )
                        windows.append(ci)
                    except Exception:
                        pass
                return True

            win32gui.EnumWindows(_enum, None)
            windows = [w for w in windows if w.name.strip()]
            return AccessibilityResult.ok(
                f"Discovered {len(windows)} windows",
                windows=windows,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            log.debug("discover_windows error: %s", exc)
            return AccessibilityResult.fail(str(exc))

    def find_window(self, title_fragment: str) -> Optional[ControlInfo]:
        """Find first visible window whose title contains title_fragment (case-insensitive)."""
        result = self.discover_windows()
        frag = title_fragment.lower()
        for w in result.windows:
            if frag in w.name.lower():
                return w
        return None

    def get_window_children(self, hwnd: int, max_depth: int = 3) -> List[ControlInfo]:
        """Enumerate child controls of a window up to max_depth levels."""
        if not self._win32_ok:
            return []
        try:
            import win32gui
            return self._enum_children(hwnd, max_depth=max_depth, current_depth=0)
        except Exception as exc:
            log.debug("get_window_children error: %s", exc)
            return []

    def find_control(
        self,
        parent_hwnd: int,
        *,
        name: Optional[str] = None,
        control_type: Optional[str] = None,
        class_name: Optional[str] = None,
    ) -> Optional[ControlInfo]:
        """
        Find a child control matching the given criteria.
        Returns the first match or None.
        """
        children = self.get_window_children(parent_hwnd, max_depth=4)
        for ctrl in children:
            name_match  = (name is None) or (name.lower() in ctrl.name.lower())
            type_match  = (control_type is None) or (ctrl.control_type.lower() == control_type.lower())
            class_match = (class_name is None) or (ctrl.class_name.lower() == class_name.lower())
            if name_match and type_match and class_match:
                return ctrl
        return None

    def get_focused_window(self) -> Optional[ControlInfo]:
        """Return the currently focused (foreground) window."""
        if not self._win32_ok:
            return None
        try:
            import win32gui
            hwnd  = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd)
            cls   = win32gui.GetClassName(hwnd)
            rect  = win32gui.GetWindowRect(hwnd)
            return ControlInfo(
                hwnd=hwnd, name=title, class_name=cls,
                control_type=_classify(cls), rect=rect, is_visible=True,
            )
        except Exception as exc:
            log.debug("get_focused_window error: %s", exc)
            return None

    def is_window_open(self, title_fragment: str) -> bool:
        """Return True if any visible window title contains the fragment."""
        return self.find_window(title_fragment) is not None

    def get_element_tree(self, hwnd: int, max_depth: int = 3) -> Dict[str, Any]:
        """
        Return a structured dict representation of the control tree
        suitable for agent reasoning.
        """
        children = self.get_window_children(hwnd, max_depth=max_depth)
        return {
            "hwnd": hwnd,
            "children": [c.to_dict() for c in children[:50]],   # cap at 50
        }

    def describe_active_window(self) -> str:
        """
        Return a human-readable description of the active window
        for inclusion in agent context / observation.
        """
        win = self.get_focused_window()
        if not win:
            return "No active window detected."
        children = self.get_window_children(win.hwnd, max_depth=2)
        lines = [f"Active window: '{win.name}' (class={win.class_name})"]
        visible = [c for c in children if c.is_visible and c.name.strip()][:20]
        if visible:
            lines.append(f"Controls ({len(visible)}):")
            for c in visible:
                lines.append(f"  [{c.control_type}] {c.name!r}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _enum_children(
        self,
        hwnd: int,
        max_depth: int,
        current_depth: int,
    ) -> List[ControlInfo]:
        if current_depth >= max_depth:
            return []
        import win32gui
        children: List[ControlInfo] = []

        def _cb(child_hwnd: int, _: Any) -> bool:
            try:
                title = win32gui.GetWindowText(child_hwnd)
                cls   = win32gui.GetClassName(child_hwnd)
                rect  = win32gui.GetWindowRect(child_hwnd)
                is_vis = bool(win32gui.IsWindowVisible(child_hwnd))
                ci = ControlInfo(
                    hwnd=child_hwnd,
                    name=title,
                    class_name=cls,
                    control_type=_classify(cls),
                    rect=rect,
                    is_visible=is_vis,
                    parent_hwnd=hwnd,
                )
                # Recurse
                if current_depth + 1 < max_depth:
                    ci.children = self._enum_children(
                        child_hwnd, max_depth, current_depth + 1
                    )
                children.append(ci)
            except Exception:
                pass
            return True

        try:
            win32gui.EnumChildWindows(hwnd, _cb, None)
        except Exception:
            pass
        return children


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_CONTROLLER: Optional[AccessibilityController] = None


def get_accessibility() -> AccessibilityController:
    global _CONTROLLER
    if _CONTROLLER is None:
        _CONTROLLER = AccessibilityController()
    return _CONTROLLER
