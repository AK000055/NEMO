"""
core/computer_use/observation.py
===================================
NEMO Phase 18 -- Universal Desktop Agent: Screen Observation

Observes the current screen state to support the ACT→OBSERVE→VERIFY loop.

Provides:
  - Window listing (what's on screen)
  - Active window title
  - OCR text extraction
  - UI element search
  - Screen state summary

Wraps existing VisionSystem when available.
Never directly executes actions -- observation only.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.computer_use.observation")


@dataclass
class ScreenObservation:
    """
    A snapshot of the current screen state.

    Attributes
    ----------
    windows : list[dict]
        Visible windows: [{"title": str, "width": int, "height": int}]
    active_title : str
        Title of the currently active window.
    ocr_text : str
        OCR-extracted text from the screen (may be empty).
    ui_elements : list[dict]
        Detected UI elements from OCR/accessibility.
    screenshot_path : str
        Path to the screenshot file (may be empty).
    timestamp : float
        Unix timestamp of the observation.
    error : str
        Set if observation partially failed.
    """
    windows:         List[Dict[str, Any]] = field(default_factory=list)
    active_title:    str                  = ""
    ocr_text:        str                  = ""
    ui_elements:     List[Dict[str, Any]] = field(default_factory=list)
    screenshot_path: str                  = ""
    timestamp:       float                = field(default_factory=time.time)
    latency_s:       float                = 0.0
    error:           str                  = ""

    def has_window(self, title_hint: str) -> bool:
        """Return True if any visible window contains title_hint."""
        h = title_hint.lower()
        return any(h in w.get("title", "").lower() for w in self.windows)

    def text_visible(self, text: str) -> bool:
        """Return True if text appears in OCR output."""
        return text.lower() in self.ocr_text.lower()

    def to_summary(self) -> str:
        """Compact human-readable summary for debugging."""
        return (
            f"ObservedAt={time.strftime('%H:%M:%S', time.localtime(self.timestamp))} "
            f"ActiveWindow={self.active_title!r} "
            f"Windows={len(self.windows)} "
            f"OCRchars={len(self.ocr_text)}"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "active_title":    self.active_title,
            "windows":         self.windows[:10],  # cap for safety
            "ocr_text_length": len(self.ocr_text),
            "ocr_preview":     self.ocr_text[:200] if self.ocr_text else "",
            "screenshot_path": self.screenshot_path,
            "timestamp":       self.timestamp,
            "error":           self.error,
        }


class ScreenObserver:
    """
    Observes the current desktop state.

    The observer is used in the ACT→OBSERVE→VERIFY→REPLAN loop to:
      1. Check whether an action produced the expected result
      2. Discover current UI state for adaptive planning
      3. Feed screen context to the vision-guided interaction layer

    Observation is read-only -- no side effects.
    """

    def __init__(self) -> None:
        self._vision: Optional[Any] = None
        self._window_mgr: Optional[Any] = None

    def _get_vision(self) -> Optional[Any]:
        if self._vision is None:
            try:
                from modules.vision import VisionSystem
                self._vision = VisionSystem()
            except Exception:
                pass
        return self._vision

    def _get_window_mgr(self) -> Any:
        if self._window_mgr is None:
            from core.computer_use.window import WindowManager
            self._window_mgr = WindowManager()
        return self._window_mgr

    def observe(
        self,
        capture_screenshot: bool = True,
        extract_text: bool = False,
    ) -> ScreenObservation:
        """
        Take a screen observation.

        Parameters
        ----------
        capture_screenshot : bool
            Take a screenshot (requires mss/PIL/VisionSystem).
        extract_text : bool
            Run OCR on the screenshot (slow, ~1-3s; only when needed).

        Returns
        -------
        ScreenObservation
        """
        t0 = time.perf_counter()
        obs = ScreenObservation()

        # Collect window list
        wm = self._get_window_mgr()
        win_result = wm.list_windows(exclude_empty=True)
        obs.windows = [w.to_dict() for w in win_result.windows[:20]]
        obs.active_title = wm.active_window_title()

        if capture_screenshot:
            vision = self._get_vision()
            if vision:
                try:
                    img, path = vision.capture_screen()
                    obs.screenshot_path = path or ""
                except Exception as exc:
                    obs.error = f"Screenshot failed: {exc}"
            else:
                try:
                    from core.computer_use.screen import ScreenCapture
                    cap = ScreenCapture()
                    result = cap.capture()
                    if result.success:
                        obs.screenshot_path = result.file_path or ""
                except Exception as exc:
                    obs.error = f"Screenshot fallback failed: {exc}"

        if extract_text and obs.screenshot_path:
            vision = self._get_vision()
            if vision:
                try:
                    blocks = vision.extract_text(obs.screenshot_path)
                    if isinstance(blocks, list):
                        texts = []
                        for b in blocks:
                            if isinstance(b, dict):
                                texts.append(b.get("text", ""))
                            elif isinstance(b, str):
                                texts.append(b)
                        obs.ocr_text = "\n".join(t for t in texts if t)
                        obs.ui_elements = [
                            {"text": b.get("text", ""), "bbox": b.get("bbox", [])}
                            for b in blocks if isinstance(b, dict) and b.get("text")
                        ]
                    elif isinstance(blocks, str):
                        obs.ocr_text = blocks
                except Exception as exc:
                    log.debug("[OBSERVER] OCR failed: %s", exc)

        obs.latency_s = time.perf_counter() - t0
        log.debug("[OBSERVER] %s", obs.to_summary())
        return obs

    def find_text_on_screen(self, text: str) -> Optional[Dict[str, Any]]:
        """
        Search for text on screen using OCR.

        Returns dict with "text", "bbox", "confidence" or None.
        Uses VisionSystem.find_text_on_screen() if available.
        """
        vision = self._get_vision()
        if vision:
            try:
                result = vision.find_text_on_screen(text)
                return result if result else None
            except Exception:
                pass
        return None

    def application_visible(self, app_hint: str) -> bool:
        """Return True if a window containing app_hint is visible."""
        wm = self._get_window_mgr()
        return wm.application_running(app_hint)

    def is_available(self) -> bool:
        return True  # Always available (degrades gracefully)
