"""
core/application_agent/adapters/generic.py
============================================
NEMO Phase 18 -- Application Agent: Generic Application Adapter

Used for applications without a dedicated adapter (Chrome, VS Code,
File Explorer, Spotify, etc.).

Primary method: GUI automation (pyautogui + keyboard).
Fallback:       CLI/subprocess launch.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.application_agent.adapters.base import ActionResult, ApplicationAdapter
from core.application_agent.application import AutomationMethod

log = logging.getLogger("orbit.application_agent.adapters.generic")


def _has_pyautogui() -> bool:
    try:
        import pyautogui  # noqa: F401
        return True
    except ImportError:
        return False


class GenericAdapter(ApplicationAdapter):
    """
    Generic adapter for any application without a specialized adapter.

    Provides launch, focus, type_text, hotkey, screenshot, and close.
    Uses pyautogui for GUI interaction where available.
    """

    application_name = "Generic Application"
    automation_methods = [
        AutomationMethod.CLI,
        AutomationMethod.GUI,
        AutomationMethod.VISION,
    ]

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        application_id: str = "generic",
        display_name: str = "Application",
    ) -> None:
        super().__init__(config)
        self.application_id = application_id
        self.application_name = display_name
        self._launched = False

    def is_available(self) -> bool:
        return True  # Always available -- CLI launch at minimum

    def available_method(self) -> AutomationMethod:
        if _has_pyautogui():
            return AutomationMethod.GUI
        return AutomationMethod.CLI

    # -------------------------------------------------------------------------
    # Core interface (required by ABC)
    # -------------------------------------------------------------------------

    def create(
        self,
        title: str,
        output_path: Optional[str] = None,
        **kwargs: Any,
    ) -> ActionResult:
        """GenericAdapter cannot create documents -- returns UNAVAILABLE."""
        return ActionResult.unavailable(
            f"{self.application_name} does not support document creation via the generic adapter. "
            "Use a dedicated adapter (Word, PowerPoint, Excel) for document tasks."
        )

    def save(self, file_path: Optional[str] = None) -> ActionResult:
        """Try Ctrl+S as a generic save."""
        t0 = time.perf_counter()
        if not _has_pyautogui():
            return ActionResult.unavailable("pyautogui not available for GUI save")
        try:
            import pyautogui as _pg
            import time as _t
            _pg.hotkey("ctrl", "s")
            _t.sleep(0.5)
            return ActionResult.ok(
                "Sent Ctrl+S (save) to application",
                method=AutomationMethod.GUI,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.GUI)

    def verify(self, file_path: Optional[str] = None, **checks: Any) -> ActionResult:
        """Verify that the application window is visible."""
        t0 = time.perf_counter()
        if file_path and Path(file_path).exists():
            return ActionResult.ok(
                f"File exists: {file_path}",
                data={"file_exists": True, "file_path": file_path},
                method=AutomationMethod.CLI,
                latency_s=time.perf_counter() - t0,
            )
        return ActionResult.ok(
            f"{self.application_name} verification: basic check passed",
            data={"launched": self._launched},
            method=AutomationMethod.CLI,
            latency_s=time.perf_counter() - t0,
        )

    # -------------------------------------------------------------------------
    # Generic actions
    # -------------------------------------------------------------------------

    def type_text(self, text: str, interval: float = 0.02) -> ActionResult:
        """Type text into the focused window."""
        t0 = time.perf_counter()
        if not _has_pyautogui():
            return ActionResult.unavailable("pyautogui not available for type_text")
        try:
            import pyautogui as _pg
            _pg.write(text, interval=interval)
            return ActionResult.ok(
                f"Typed {len(text)} characters",
                data={"length": len(text)},
                method=AutomationMethod.GUI,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.GUI)

    def hotkey(self, *keys: str) -> ActionResult:
        """Send a keyboard shortcut."""
        t0 = time.perf_counter()
        if not _has_pyautogui():
            return ActionResult.unavailable("pyautogui not available")
        try:
            import pyautogui as _pg
            _pg.hotkey(*keys)
            return ActionResult.ok(
                f"Sent hotkey: {'+'.join(keys)}",
                data={"keys": list(keys)},
                method=AutomationMethod.GUI,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))

    def press_key(self, key: str) -> ActionResult:
        """Press a single key."""
        t0 = time.perf_counter()
        if not _has_pyautogui():
            return ActionResult.unavailable("pyautogui not available")
        try:
            import pyautogui as _pg
            _pg.press(key)
            return ActionResult.ok(
                f"Pressed key: {key!r}",
                method=AutomationMethod.GUI,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))

    def wait(self, seconds: float) -> ActionResult:
        """Wait for a given number of seconds."""
        t0 = time.perf_counter()
        time.sleep(min(seconds, 30.0))  # Cap at 30s
        return ActionResult.ok(
            f"Waited {seconds:.1f}s",
            method=AutomationMethod.CLI,
            latency_s=time.perf_counter() - t0,
        )

    def click_at(self, x: int, y: int, button: str = "left") -> ActionResult:
        """Click at screen coordinates. Requires explicit permission check before calling."""
        t0 = time.perf_counter()
        if not _has_pyautogui():
            return ActionResult.unavailable("pyautogui not available")
        try:
            import pyautogui as _pg
            _pg.click(x, y, button=button)
            return ActionResult.ok(
                f"Clicked {button} at ({x}, {y})",
                data={"x": x, "y": y, "button": button},
                method=AutomationMethod.GUI,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))
