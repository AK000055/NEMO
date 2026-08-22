"""
core/computer_use/window.py
=============================
NEMO Phase 18 -- Universal Desktop Agent: Window Management

Provides window listing, focus, title inspection, and close operations.
Uses pygetwindow when available; falls back to win32gui on Windows.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

log = logging.getLogger("orbit.computer_use.window")


def _has_pygetwindow() -> bool:
    try:
        import pygetwindow  # noqa: F401
        return True
    except ImportError:
        return False


def _has_win32gui() -> bool:
    try:
        import win32gui  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class WindowInfo:
    """Information about a desktop window."""
    title:   str
    left:    int = 0
    top:     int = 0
    width:   int = 0
    height:  int = 0
    handle:  Any = None    # platform-specific window handle

    def to_dict(self) -> Dict[str, Any]:
        return {"title": self.title, "left": self.left, "top": self.top,
                "width": self.width, "height": self.height}

    def __repr__(self) -> str:
        return f"WindowInfo(title={self.title!r}, {self.width}x{self.height})"


@dataclass
class WindowResult:
    """Result of a window operation."""
    success:  bool
    message:  str
    windows:  List[WindowInfo] = field(default_factory=list)
    latency_s: float = 0.0

    def __bool__(self) -> bool:
        return self.success

    @classmethod
    def ok(cls, msg: str, windows: Optional[List[WindowInfo]] = None,
           latency_s: float = 0.0) -> "WindowResult":
        return cls(success=True, message=msg, windows=windows or [], latency_s=latency_s)

    @classmethod
    def fail(cls, msg: str, latency_s: float = 0.0) -> "WindowResult":
        return cls(success=False, message=msg, latency_s=latency_s)


class WindowManager:
    """
    Window listing, focus, and title inspection.

    Priority:
      1. pygetwindow
      2. win32gui (pywin32)
    """

    def is_available(self) -> bool:
        return _has_pygetwindow() or _has_win32gui()

    def list_windows(
        self,
        title_filter: Optional[str] = None,
        exclude_empty: bool = True,
    ) -> WindowResult:
        """
        List all visible desktop windows.

        Parameters
        ----------
        title_filter : str, optional
            Case-insensitive substring filter.
        exclude_empty : bool
            Skip windows with empty titles.

        Returns
        -------
        WindowResult with windows list.
        """
        t0 = time.perf_counter()

        if _has_pygetwindow():
            try:
                import pygetwindow as _gw
                all_wins = _gw.getAllWindows()
                result = []
                for w in all_wins:
                    title = w.title or ""
                    if exclude_empty and not title.strip():
                        continue
                    if title_filter and title_filter.lower() not in title.lower():
                        continue
                    result.append(WindowInfo(
                        title=title,
                        left=w.left, top=w.top,
                        width=w.width, height=w.height,
                        handle=w,
                    ))
                return WindowResult.ok(
                    f"Found {len(result)} windows",
                    windows=result,
                    latency_s=time.perf_counter() - t0,
                )
            except Exception as exc:
                log.debug("[WINDOW] pygetwindow list failed: %s", exc)

        if _has_win32gui():
            try:
                import win32gui
                result = []

                def callback(hwnd, _):
                    if win32gui.IsWindowVisible(hwnd):
                        title = win32gui.GetWindowText(hwnd)
                        if exclude_empty and not title.strip():
                            return True
                        if title_filter and title_filter.lower() not in title.lower():
                            return True
                        rect = win32gui.GetWindowRect(hwnd)
                        result.append(WindowInfo(
                            title=title,
                            left=rect[0], top=rect[1],
                            width=rect[2] - rect[0],
                            height=rect[3] - rect[1],
                            handle=hwnd,
                        ))
                    return True

                win32gui.EnumWindows(callback, None)
                return WindowResult.ok(
                    f"Found {len(result)} windows",
                    windows=result,
                    latency_s=time.perf_counter() - t0,
                )
            except Exception as exc:
                log.debug("[WINDOW] win32gui list failed: %s", exc)

        return WindowResult.fail(
            "Window listing unavailable (pygetwindow or pywin32 required)"
        )

    def find_window(self, title_hint: str) -> Optional[WindowInfo]:
        """Find the first window whose title contains title_hint."""
        result = self.list_windows(title_filter=title_hint)
        return result.windows[0] if result.windows else None

    def focus(self, title_hint: str) -> WindowResult:
        """Bring a window matching title_hint to the foreground."""
        t0 = time.perf_counter()

        if _has_pygetwindow():
            try:
                import pygetwindow as _gw
                wins = _gw.getWindowsWithTitle(title_hint)
                if not wins:
                    # Try partial match
                    wins = [w for w in _gw.getAllWindows()
                            if title_hint.lower() in (w.title or "").lower()]
                if wins:
                    wins[0].activate()
                    time.sleep(0.3)
                    return WindowResult.ok(
                        f"Focused: {wins[0].title!r}",
                        windows=[WindowInfo(title=wins[0].title)],
                        latency_s=time.perf_counter() - t0,
                    )
            except Exception as exc:
                log.debug("[WINDOW] focus failed: %s", exc)

        return WindowResult.fail(
            f"Could not focus window matching: {title_hint!r}",
            latency_s=time.perf_counter() - t0,
        )

    def active_window_title(self) -> str:
        """Return the title of the currently active window."""
        if _has_pygetwindow():
            try:
                import pygetwindow as _gw
                w = _gw.getActiveWindow()
                return w.title if w else ""
            except Exception:
                pass

        if _has_win32gui():
            try:
                import win32gui
                hwnd = win32gui.GetForegroundWindow()
                return win32gui.GetWindowText(hwnd)
            except Exception:
                pass

        return ""

    def application_running(self, app_hint: str) -> bool:
        """Return True if any visible window title contains app_hint."""
        result = self.list_windows(title_filter=app_hint)
        return bool(result.windows)
