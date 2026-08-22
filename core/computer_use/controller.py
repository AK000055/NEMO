"""
core/computer_use/controller.py
==================================
NEMO Phase 18 -- Universal Desktop Agent: Computer Controller

The ComputerController is the unified facade for all computer interaction.

It provides the generic computer capabilities that allow NEMO to operate
any application — including ones it has never seen before.

Architecture:
  ComputerController
    ├── ScreenCapture     (screenshot, capture_region)
    ├── InputController   (click, type, hotkey, scroll)
    ├── WindowManager     (list, focus, active_title)
    ├── ScreenObserver    (observe, find_text)
    ├── VisionController  (find UI elements via OCR)
    ├── ComputerVerifier  (verify action outcomes)
    └── RecoveryEngine    (bounded failure recovery)

SECURITY: All click/type actions go through the InputController which
has FAILSAFE=True and click cooldown. Model-generated actions must be
validated by AppPermissionGate before reaching this controller.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from core.computer_use.input import InputController, InputResult
from core.computer_use.observation import ScreenObservation, ScreenObserver
from core.computer_use.recovery import RecoveryEngine, RecoveryResult
from core.computer_use.screen import ScreenCapture, ScreenResult
from core.computer_use.verification import ComputerVerifier, VerificationResult
from core.computer_use.vision import UIElement, VisionController, VisionResult
from core.computer_use.window import WindowManager, WindowResult

log = logging.getLogger("orbit.computer_use.controller")


class ComputerController:
    """
    Unified interface for universal computer interaction.

    This is the primary entry point for any code that needs to interact
    with the desktop environment in a generic, application-agnostic way.

    Capabilities
    ------------
    - Screenshot + OCR
    - Window listing + focus
    - Keyboard + mouse input (with safety gates)
    - Vision-guided element finding
    - Post-action verification
    - Bounded failure recovery

    Usage
    -----
        cc = ComputerController()

        # Observe current state
        obs = cc.observe()

        # Find UI element
        element = cc.find_text_on_screen("New Document")

        # Click it (MUST be validated by permission gate before calling)
        if element:
            cc.click(element.x, element.y)

        # Verify
        result = cc.verify({"strategy": "window_visible", "title": "Untitled"})
    """

    def __init__(
        self,
        max_recovery_attempts: int = 2,
        input_pause_s: float = 0.1,
    ) -> None:
        self._screen     = ScreenCapture()
        self._input      = InputController(pause_s=input_pause_s)
        self._windows    = WindowManager()
        self._observer   = ScreenObserver()
        self._vision     = VisionController()
        self._verifier   = ComputerVerifier()
        self._recovery   = RecoveryEngine(max_attempts=max_recovery_attempts)

    # -------------------------------------------------------------------------
    # Screen
    # -------------------------------------------------------------------------

    def screenshot(self, region: Optional[Tuple[int, int, int, int]] = None) -> ScreenResult:
        """Capture the full screen or a region."""
        return self._screen.capture(region)

    # -------------------------------------------------------------------------
    # Observation
    # -------------------------------------------------------------------------

    def observe(
        self,
        capture_screenshot: bool = True,
        extract_text: bool = False,
    ) -> ScreenObservation:
        """
        Observe the current desktop state.

        Returns ScreenObservation with window list, active title,
        optional screenshot path and OCR text.
        """
        return self._observer.observe(
            capture_screenshot=capture_screenshot,
            extract_text=extract_text,
        )

    def find_text_on_screen(
        self,
        text: str,
        min_confidence: float = 0.5,
    ) -> Optional[UIElement]:
        """
        Find text on screen using vision/OCR.

        Returns UIElement with coordinates, or None if not found.
        Does NOT click — caller must validate and call click().
        """
        result = self._vision.find_text(text, min_confidence=min_confidence)
        return result.best if result else None

    # -------------------------------------------------------------------------
    # Windows
    # -------------------------------------------------------------------------

    def list_windows(self, title_filter: Optional[str] = None) -> WindowResult:
        return self._windows.list_windows(title_filter=title_filter)

    def focus_window(self, title_hint: str) -> WindowResult:
        return self._windows.focus(title_hint)

    def active_window_title(self) -> str:
        return self._windows.active_window_title()

    def application_visible(self, app_hint: str) -> bool:
        return self._windows.application_running(app_hint)

    # -------------------------------------------------------------------------
    # Input (SECURITY: validate via AppPermissionGate before calling)
    # -------------------------------------------------------------------------

    def click(self, x: int, y: int, button: str = "left") -> InputResult:
        """Click at screen coordinates. Permission check is caller's responsibility."""
        return self._input.click(x, y, button=button)

    def double_click(self, x: int, y: int) -> InputResult:
        return self._input.double_click(x, y)

    def right_click(self, x: int, y: int) -> InputResult:
        return self._input.right_click(x, y)

    def type_text(self, text: str, interval: float = 0.02) -> InputResult:
        return self._input.type_text(text, interval=interval)

    def hotkey(self, *keys: str) -> InputResult:
        return self._input.hotkey(*keys)

    def press(self, key: str) -> InputResult:
        return self._input.press(key)

    def scroll(self, clicks: int, x: Optional[int] = None, y: Optional[int] = None) -> InputResult:
        return self._input.scroll(clicks, x, y)

    # ── Convenience shortcuts ─────────────────────────────────────────────────

    def save(self) -> InputResult:
        """Send Ctrl+S."""
        return self._input.save()

    def select_all(self) -> InputResult:
        return self._input.select_all()

    def copy(self) -> InputResult:
        return self._input.copy()

    def paste(self) -> InputResult:
        return self._input.paste()

    def undo(self) -> InputResult:
        return self._input.undo()

    # -------------------------------------------------------------------------
    # Click on visible text (vision-guided + permission-wrapped)
    # -------------------------------------------------------------------------

    def click_text(
        self,
        text: str,
        min_confidence: float = 0.5,
        button: str = "left",
    ) -> InputResult:
        """
        Find text on screen using vision and click it.

        SECURITY: Only use this for generic UI interaction.
        Permission gate must have been passed by the caller before this.
        """
        t0 = time.perf_counter()
        element = self.find_text_on_screen(text, min_confidence=min_confidence)
        if not element:
            return InputResult.fail(
                f"Text not found on screen: {text!r}. Cannot click.",
                latency_s=time.perf_counter() - t0,
            )
        result = self.click(element.x, element.y, button=button)
        log.info("[COMPUTER] Clicked text %r at (%d,%d)", text, element.x, element.y)
        return result

    # -------------------------------------------------------------------------
    # Verification
    # -------------------------------------------------------------------------

    def verify(
        self,
        spec: Dict[str, Any],
        step_result: Optional[Dict[str, Any]] = None,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> VerificationResult:
        """Verify a computer state against a spec."""
        return self._verifier.verify(spec, step_result, task_context)

    def infer_verification(
        self,
        action: str,
        step_result: Optional[Dict[str, Any]] = None,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Infer a verification spec from action + context."""
        return self._verifier.infer_spec(action, step_result, task_context)

    # -------------------------------------------------------------------------
    # Recovery
    # -------------------------------------------------------------------------

    def recover(
        self,
        step: Any,
        failure_reason: str,
        attempt: int,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> RecoveryResult:
        """Select and execute a recovery strategy for a failed step."""
        return self._recovery.recover(step, failure_reason, attempt, task_context)

    # -------------------------------------------------------------------------
    # Availability summary
    # -------------------------------------------------------------------------

    def availability_report(self) -> Dict[str, bool]:
        """Return which capabilities are available on this system."""
        return {
            "screenshot":    self._screen.is_available(),
            "window_mgmt":   self._windows.is_available(),
            "input":         self._input.is_available(),
            "vision":        self._vision.is_available(),
            "observer":      True,
            "verification":  True,
            "recovery":      True,
        }

    def is_available(self) -> bool:
        """Return True if at least basic computer control is available."""
        return self._input.is_available() or self._screen.is_available()

    def __repr__(self) -> str:
        avail = self.availability_report()
        available_caps = [k for k, v in avail.items() if v]
        return f"<ComputerController caps={available_caps}>"
