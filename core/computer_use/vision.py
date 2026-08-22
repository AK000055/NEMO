"""
core/computer_use/vision.py
=============================
NEMO Phase 18 -- Universal Desktop Agent: Vision-Guided Interaction

Provides vision-based UI element location and interaction.

Architecture:
  Vision
   ↓
  Observation (screenshot + OCR)
   ↓
  Element identification
   ↓
  Action proposal
   ↓
  Permission validation (CALLER'S RESPONSIBILITY)
   ↓
  InputController.click()

The vision module NEVER directly executes clicks.
It proposes coordinates; the caller validates and executes.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.computer_use.vision")


@dataclass
class UIElement:
    """A detected UI element on screen."""
    text:       str
    x:          int   = 0    # center x
    y:          int   = 0    # center y
    width:      int   = 0
    height:     int   = 0
    confidence: float = 0.0
    element_type: str = "text"  # "text", "button", "input", "icon"

    def center(self) -> Tuple[int, int]:
        return (self.x, self.y)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text, "x": self.x, "y": self.y,
            "width": self.width, "height": self.height,
            "confidence": round(self.confidence, 3),
            "type": self.element_type,
        }


@dataclass
class VisionResult:
    """Result of a vision operation."""
    success:   bool
    message:   str
    elements:  List[UIElement] = field(default_factory=list)
    best:      Optional[UIElement] = None
    latency_s: float = 0.0

    def __bool__(self) -> bool:
        return self.success

    @classmethod
    def ok(cls, msg: str, elements: Optional[List[UIElement]] = None,
           latency_s: float = 0.0) -> "VisionResult":
        elems = elements or []
        best = elems[0] if elems else None
        return cls(success=True, message=msg, elements=elems,
                   best=best, latency_s=latency_s)

    @classmethod
    def fail(cls, msg: str, latency_s: float = 0.0) -> "VisionResult":
        return cls(success=False, message=msg, latency_s=latency_s)

    @classmethod
    def unavailable(cls, reason: str = "vision not available") -> "VisionResult":
        return cls(success=False, message=f"UNAVAILABLE: {reason}")


class VisionController:
    """
    Vision-guided UI element finder.

    Uses the existing VisionSystem (modules/vision.py) for OCR-based
    element detection. Returns element proposals -- never executes them.

    Pipeline:
      1. Capture screen (VisionSystem or ScreenCapture)
      2. Extract text blocks with positions
      3. Match requested text/button
      4. Return UIElement with coordinates
      5. Caller validates + calls InputController.click()
    """

    def __init__(self) -> None:
        self._vision: Optional[Any] = None

    def _get_vision(self) -> Optional[Any]:
        if self._vision is None:
            try:
                from modules.vision import VisionSystem
                self._vision = VisionSystem()
            except Exception:
                pass
        return self._vision

    def is_available(self) -> bool:
        return self._get_vision() is not None

    def find_text(
        self,
        text: str,
        min_confidence: float = 0.5,
    ) -> VisionResult:
        """
        Find UI element containing text on screen.

        Returns VisionResult with UIElement(s) containing coordinates.
        Does NOT click -- caller must validate and call InputController.

        Parameters
        ----------
        text : str
            Text to search for (case-insensitive).
        min_confidence : float
            Minimum OCR confidence threshold.

        Returns
        -------
        VisionResult with elements sorted by confidence.
        """
        t0 = time.perf_counter()
        vision = self._get_vision()
        if not vision:
            return VisionResult.unavailable(
                "VisionSystem not available (check easyocr and mss)"
            )

        try:
            result = vision.find_text_on_screen(text)
            if not result:
                return VisionResult.fail(
                    f"Text not found on screen: {text!r}",
                    latency_s=time.perf_counter() - t0,
                )

            # Normalize result
            if isinstance(result, dict):
                results = [result]
            elif isinstance(result, list):
                results = result
            else:
                results = []

            elements = []
            for r in results:
                conf = r.get("confidence", 0.0)
                if conf < min_confidence:
                    continue
                bbox = r.get("bbox", [])
                if bbox and len(bbox) >= 4:
                    # bbox is [[x1,y1],[x2,y1],[x2,y2],[x1,y2]]
                    xs = [p[0] for p in bbox]
                    ys = [p[1] for p in bbox]
                    cx = int((min(xs) + max(xs)) / 2)
                    cy = int((min(ys) + max(ys)) / 2)
                    w = int(max(xs) - min(xs))
                    h = int(max(ys) - min(ys))
                else:
                    cx = r.get("x", 0)
                    cy = r.get("y", 0)
                    w = r.get("width", 0)
                    h = r.get("height", 0)

                elements.append(UIElement(
                    text=r.get("text", text),
                    x=cx, y=cy,
                    width=w, height=h,
                    confidence=conf,
                ))

            elements.sort(key=lambda e: -e.confidence)

            if not elements:
                return VisionResult.fail(
                    f"Text found but below confidence threshold: {text!r}",
                    latency_s=time.perf_counter() - t0,
                )

            return VisionResult.ok(
                f"Found {len(elements)} match(es) for: {text!r}",
                elements=elements,
                latency_s=time.perf_counter() - t0,
            )

        except Exception as exc:
            return VisionResult.fail(str(exc), latency_s=time.perf_counter() - t0)

    def describe_screen(self) -> VisionResult:
        """Return a summary description of the current screen."""
        t0 = time.perf_counter()
        vision = self._get_vision()
        if not vision:
            return VisionResult.unavailable()
        try:
            summary = vision.summarize_screen()
            return VisionResult.ok(
                summary or "Screen described",
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return VisionResult.fail(str(exc), latency_s=time.perf_counter() - t0)

    def find_button(self, label: str) -> VisionResult:
        """Find a button with the given label."""
        result = self.find_text(label)
        if result and result.best:
            result.best.element_type = "button"
        return result

    def find_input_field(self, label_hint: str = "") -> VisionResult:
        """
        Locate an input field.
        For now, uses OCR to find label and returns nearby coordinates.
        """
        if label_hint:
            return self.find_text(label_hint)
        return VisionResult.fail("Input field location requires label_hint or accessibility")
