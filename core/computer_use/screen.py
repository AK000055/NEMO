"""
core/computer_use/screen.py
=============================
NEMO Phase 18 -- Universal Desktop Agent: Screen Capture

Provides screenshot and screen capture functionality.
Wraps modules.vision.VisionSystem when available,
falls back to mss or PIL ImageGrab.

All operations return ScreenResult -- never raise.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

log = logging.getLogger("orbit.computer_use.screen")


def _has_mss() -> bool:
    try:
        import mss  # noqa: F401
        return True
    except ImportError:
        return False


def _has_pillow() -> bool:
    try:
        from PIL import ImageGrab  # noqa: F401
        return True
    except ImportError:
        return False


def _has_vision_system() -> bool:
    try:
        from modules.vision import VisionSystem  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class ScreenResult:
    """Result of a screen capture operation."""
    success:   bool
    message:   str
    image:     Optional[Any] = None    # PIL Image or None
    file_path: Optional[str] = None   # temp file path
    width:     int = 0
    height:    int = 0
    latency_s: float = 0.0

    def __bool__(self) -> bool:
        return self.success

    @classmethod
    def ok(cls, image: Any, file_path: str, width: int, height: int,
           latency_s: float = 0.0) -> "ScreenResult":
        return cls(success=True, message=f"Screenshot: {width}x{height}",
                   image=image, file_path=file_path, width=width, height=height,
                   latency_s=latency_s)

    @classmethod
    def fail(cls, error: str, latency_s: float = 0.0) -> "ScreenResult":
        return cls(success=False, message=error, latency_s=latency_s)

    @classmethod
    def unavailable(cls, reason: str) -> "ScreenResult":
        return cls(success=False, message=f"UNAVAILABLE: {reason}")


class ScreenCapture:
    """
    Screen capture with multi-backend fallback.

    Priority:
      1. VisionSystem (existing NEMO module -- wraps mss + OCR)
      2. mss (fast cross-platform)
      3. PIL ImageGrab (Windows only)
    """

    def __init__(self, temp_dir: Optional[str] = None) -> None:
        self._temp_dir = temp_dir or tempfile.gettempdir()
        self._vision: Optional[Any] = None

    def _get_vision(self) -> Optional[Any]:
        if self._vision is None and _has_vision_system():
            try:
                from modules.vision import VisionSystem
                self._vision = VisionSystem()
            except Exception:
                pass
        return self._vision

    def capture(self, region: Optional[Tuple[int, int, int, int]] = None) -> ScreenResult:
        """
        Capture the full screen or a region.

        Parameters
        ----------
        region : (left, top, right, bottom), optional
            Screen region in pixels. None = full screen.

        Returns
        -------
        ScreenResult
        """
        t0 = time.perf_counter()

        # Method 1: VisionSystem
        vision = self._get_vision()
        if vision:
            try:
                if region:
                    img, path = vision.capture_region(*region)
                else:
                    img, path = vision.capture_screen()
                if img:
                    w, h = img.size if hasattr(img, "size") else (0, 0)
                    return ScreenResult.ok(img, path, w, h, time.perf_counter() - t0)
            except Exception as exc:
                log.debug("[SCREEN] VisionSystem capture failed: %s", exc)

        # Method 2: mss
        if _has_mss():
            try:
                import mss as _mss
                from PIL import Image
                with _mss.mss() as sct:
                    monitor = sct.monitors[0]
                    if region:
                        mon = {"left": region[0], "top": region[1],
                               "width": region[2] - region[0],
                               "height": region[3] - region[1]}
                    else:
                        mon = monitor
                    sct_img = sct.grab(mon)
                    img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                    fd, path = tempfile.mkstemp(suffix=".png", dir=self._temp_dir)
                    os.close(fd)
                    img.save(path)
                    return ScreenResult.ok(img, path, img.width, img.height,
                                          time.perf_counter() - t0)
            except Exception as exc:
                log.debug("[SCREEN] mss capture failed: %s", exc)

        # Method 3: PIL ImageGrab
        if _has_pillow():
            try:
                from PIL import ImageGrab
                img = ImageGrab.grab(bbox=region)
                fd, path = tempfile.mkstemp(suffix=".png", dir=self._temp_dir)
                os.close(fd)
                img.save(path)
                return ScreenResult.ok(img, path, img.width, img.height,
                                      time.perf_counter() - t0)
            except Exception as exc:
                log.debug("[SCREEN] PIL ImageGrab failed: %s", exc)

        return ScreenResult.unavailable(
            "No screenshot backend available (mss, PIL, or VisionSystem required)"
        )

    def is_available(self) -> bool:
        return bool(self._get_vision()) or _has_mss() or _has_pillow()
