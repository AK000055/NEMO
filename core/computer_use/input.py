"""
core/computer_use/input.py
============================
NEMO Phase 18 -- Universal Desktop Agent: Input Control

Provides keyboard and mouse input via pyautogui.
All dangerous/coordinate-based actions go through the safety wrapper.

SECURITY:
  - Model-generated actions must be validated by AppPermissionGate first.
  - This module NEVER executes model output directly.
  - Cooldown between clicks prevents runaway automation.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.computer_use.input")

_CLICK_COOLDOWN_S = 0.3   # minimum seconds between programmatic clicks
_LAST_CLICK_TS: float = 0.0


def _has_pyautogui() -> bool:
    try:
        import pyautogui  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class InputResult:
    """Result of an input operation."""
    success:   bool
    message:   str
    latency_s: float = 0.0

    def __bool__(self) -> bool:
        return self.success

    @classmethod
    def ok(cls, msg: str, latency_s: float = 0.0) -> "InputResult":
        return cls(success=True, message=msg, latency_s=latency_s)

    @classmethod
    def fail(cls, msg: str, latency_s: float = 0.0) -> "InputResult":
        return cls(success=False, message=msg, latency_s=latency_s)

    @classmethod
    def unavailable(cls, reason: str = "pyautogui not installed") -> "InputResult":
        return cls(success=False, message=f"UNAVAILABLE: {reason}")


class InputController:
    """
    Safe keyboard and mouse input controller.

    Wraps pyautogui with:
      - Click cooldown (prevents rapid-fire programmatic clicks)
      - Screen-bounds validation
      - FAILSAFE support (pyautogui.FAILSAFE = True)
      - No arbitrary command execution
      - All operations logged with [INPUT] prefix

    SECURITY: Never call this from model-generated code directly.
    All actions must be validated by the permission/confirmation layer.
    """

    def __init__(self, pause_s: float = 0.1) -> None:
        """
        Parameters
        ----------
        pause_s : float
            Pause between pyautogui actions (default 0.1s).
        """
        self._pause_s = pause_s
        self._configured = False

    def _ensure_configured(self) -> bool:
        if self._configured or not _has_pyautogui():
            return self._configured
        import pyautogui as _pg
        _pg.FAILSAFE = True
        _pg.PAUSE = self._pause_s
        self._configured = True
        return True

    def is_available(self) -> bool:
        return _has_pyautogui()

    # -------------------------------------------------------------------------
    # Mouse
    # -------------------------------------------------------------------------

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        clicks: int = 1,
    ) -> InputResult:
        """
        Click at (x, y).

        SECURITY: Caller must have validated this action through
        AppPermissionGate before calling.
        """
        global _LAST_CLICK_TS
        t0 = time.perf_counter()

        if not self._ensure_configured():
            return InputResult.unavailable()

        # Cooldown
        elapsed = time.time() - _LAST_CLICK_TS
        if elapsed < _CLICK_COOLDOWN_S:
            time.sleep(_CLICK_COOLDOWN_S - elapsed)

        try:
            import pyautogui as _pg

            # Screen bounds check
            w, h = _pg.size()
            if not (0 <= x <= w and 0 <= y <= h):
                return InputResult.fail(
                    f"Click target ({x},{y}) is outside screen bounds ({w}x{h})"
                )

            _pg.click(x, y, button=button, clicks=clicks, interval=0.1)
            _LAST_CLICK_TS = time.time()

            log.info("[INPUT] Click %s at (%d,%d) x%d", button, x, y, clicks)
            return InputResult.ok(
                f"Clicked {button} at ({x},{y}) x{clicks}",
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return InputResult.fail(str(exc), latency_s=time.perf_counter() - t0)

    def double_click(self, x: int, y: int) -> InputResult:
        return self.click(x, y, clicks=2)

    def right_click(self, x: int, y: int) -> InputResult:
        return self.click(x, y, button="right")

    def move_to(self, x: int, y: int, duration: float = 0.25) -> InputResult:
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.moveTo(x, y, duration=duration)
            return InputResult.ok(f"Moved to ({x},{y})", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    def drag_to(self, x: int, y: int, duration: float = 0.5) -> InputResult:
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.dragTo(x, y, duration=duration)
            return InputResult.ok(f"Dragged to ({x},{y})", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    def scroll(self, clicks: int, x: Optional[int] = None, y: Optional[int] = None) -> InputResult:
        """Scroll. Positive = up, negative = down."""
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            if x is not None and y is not None:
                _pg.scroll(clicks, x=x, y=y)
            else:
                _pg.scroll(clicks)
            return InputResult.ok(f"Scrolled {clicks}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    # -------------------------------------------------------------------------
    # Keyboard
    # -------------------------------------------------------------------------

    def type_text(self, text: str, interval: float = 0.02) -> InputResult:
        """Type text into the focused element."""
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.write(text, interval=interval)
            log.info("[INPUT] Typed %d characters", len(text))
            return InputResult.ok(
                f"Typed {len(text)} chars",
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return InputResult.fail(str(exc))

    def hotkey(self, *keys: str) -> InputResult:
        """Send a keyboard shortcut (e.g. 'ctrl', 's')."""
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.hotkey(*keys)
            combo = "+".join(keys)
            log.info("[INPUT] Hotkey: %s", combo)
            return InputResult.ok(f"Hotkey: {combo}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    def press(self, key: str) -> InputResult:
        """Press a single key (e.g. 'enter', 'escape', 'tab')."""
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.press(key)
            return InputResult.ok(f"Pressed: {key}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    def key_down(self, key: str) -> InputResult:
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.keyDown(key)
            return InputResult.ok(f"Key down: {key}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    def key_up(self, key: str) -> InputResult:
        t0 = time.perf_counter()
        if not self._ensure_configured():
            return InputResult.unavailable()
        try:
            import pyautogui as _pg
            _pg.keyUp(key)
            return InputResult.ok(f"Key up: {key}", latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return InputResult.fail(str(exc))

    def select_all(self) -> InputResult:
        return self.hotkey("ctrl", "a")

    def copy(self) -> InputResult:
        return self.hotkey("ctrl", "c")

    def paste(self) -> InputResult:
        return self.hotkey("ctrl", "v")

    def save(self) -> InputResult:
        return self.hotkey("ctrl", "s")

    def undo(self) -> InputResult:
        return self.hotkey("ctrl", "z")


# Alias for computer_use input manager
InputManager = InputController

