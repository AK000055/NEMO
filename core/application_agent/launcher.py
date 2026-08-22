"""
core/application_agent/launcher.py
=====================================
NEMO Phase 18 -- Application Agent: Application Launcher

Wraps modules.system_control.open_application() to provide:
  - Structured launch results
  - Wait-for-ready polling
  - Focus management
  - Close without force-kill (requires confirmation for force)

Architecture:
  - Uses the existing system_control.open_application() function
  - Does NOT bypass ApplicationDiscovery or static aliases
  - Does NOT hardcode paths
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.application_agent.application import AppStatus, ApplicationInfo

log = logging.getLogger("orbit.application_agent.launcher")


# =============================================================================
# LaunchResult
# =============================================================================

@dataclass
class LaunchResult:
    """Result of a launch attempt."""
    success:    bool
    message:    str
    status:     AppStatus = AppStatus.NOT_LAUNCHED
    latency_s:  float     = 0.0
    data:       Dict[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.data is None:
            self.data = {}

    def __bool__(self) -> bool:
        return self.success

    @classmethod
    def ok(cls, message: str, status: AppStatus = AppStatus.READY,
           latency_s: float = 0.0, data: Optional[Dict[str, Any]] = None) -> "LaunchResult":
        return cls(success=True, message=message, status=status,
                   latency_s=latency_s, data=data or {})

    @classmethod
    def fail(cls, message: str, status: AppStatus = AppStatus.ERROR,
             latency_s: float = 0.0) -> "LaunchResult":
        return cls(success=False, message=message, status=status, latency_s=latency_s)

    @classmethod
    def unavailable(cls, message: str) -> "LaunchResult":
        return cls(success=False, message=f"UNAVAILABLE: {message}",
                   status=AppStatus.UNAVAILABLE)


# =============================================================================
# ApplicationLauncher
# =============================================================================

class ApplicationLauncher:
    """
    Launches, focuses, and closes desktop applications.

    Uses modules.system_control.open_application() as the primary launch path.
    Never hardcodes application paths.
    Never force-kills a process without explicit confirmation.
    """

    def __init__(
        self,
        wait_ready_s: float = 2.0,
        launch_timeout_s: float = 15.0,
    ) -> None:
        """
        Parameters
        ----------
        wait_ready_s : float
            Seconds to wait after launch before declaring the app "ready".
        launch_timeout_s : float
            Maximum seconds to wait for the application to start.
        """
        self._wait_ready_s    = wait_ready_s
        self._launch_timeout_s = launch_timeout_s

    # -------------------------------------------------------------------------
    # Launch
    # -------------------------------------------------------------------------

    def launch(
        self,
        application_id: str,
        display_name: Optional[str] = None,
        wait_ready: bool = True,
    ) -> LaunchResult:
        """
        Launch an application.

        Parameters
        ----------
        application_id : str
            The application key to pass to ApplicationDiscovery
            (e.g. "word", "chrome", "powerpoint").
        display_name : str, optional
            Human-readable name for log messages.
        wait_ready : bool
            If True, wait briefly after launch for the app to initialise.

        Returns
        -------
        LaunchResult
        """
        t0 = time.perf_counter()
        name = display_name or application_id

        try:
            # Delegate to existing system_control pipeline
            from modules.system_control import open_application
        except ImportError:
            return LaunchResult.unavailable(
                "modules.system_control not available"
            )

        try:
            result = open_application(application_id)
            elapsed = time.perf_counter() - t0

            if result.get("status") == "success":
                if wait_ready and self._wait_ready_s > 0:
                    time.sleep(self._wait_ready_s)

                log.info("[LAUNCHER] Launched: %s (%.1fs)", name, elapsed)
                return LaunchResult.ok(
                    f"Launched {name}",
                    status=AppStatus.READY,
                    latency_s=time.perf_counter() - t0,
                    data={"application": application_id, "display_name": name},
                )
            else:
                msg = result.get("message", f"Failed to launch {name}")
                log.warning("[LAUNCHER] Launch failed: %s -- %s", name, msg)
                return LaunchResult.fail(msg, latency_s=elapsed)

        except Exception as exc:
            elapsed = time.perf_counter() - t0
            log.error("[LAUNCHER] Exception launching %s: %s", name, exc)
            return LaunchResult.fail(str(exc), latency_s=elapsed)

    # -------------------------------------------------------------------------
    # Focus
    # -------------------------------------------------------------------------

    def focus(self, window_title_hint: str) -> LaunchResult:
        """
        Bring a window to the foreground by title hint.

        Uses pygetwindow if available; gracefully degrades.
        """
        t0 = time.perf_counter()
        try:
            import pygetwindow as _gw
            wins = _gw.getWindowsWithTitle(window_title_hint)
            if wins:
                wins[0].activate()
                time.sleep(0.3)
                return LaunchResult.ok(
                    f"Focused window: {wins[0].title!r}",
                    status=AppStatus.READY,
                    latency_s=time.perf_counter() - t0,
                )
            return LaunchResult.fail(
                f"No window found matching {window_title_hint!r}",
                status=AppStatus.NOT_LAUNCHED,
                latency_s=time.perf_counter() - t0,
            )
        except ImportError:
            # pygetwindow not available -- not a hard failure
            return LaunchResult.ok(
                f"Focus skipped (pygetwindow unavailable) for: {window_title_hint!r}",
                status=AppStatus.READY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return LaunchResult.fail(str(exc), latency_s=time.perf_counter() - t0)

    # -------------------------------------------------------------------------
    # Close
    # -------------------------------------------------------------------------

    def close_gracefully(self, window_title_hint: str) -> LaunchResult:
        """
        Close an application window gracefully (Alt+F4).

        This is NOT a force-kill -- the application handles the close event
        and may prompt to save unsaved work.
        """
        t0 = time.perf_counter()
        try:
            import pygetwindow as _gw
            wins = _gw.getWindowsWithTitle(window_title_hint)
            if wins:
                wins[0].activate()
                time.sleep(0.2)
                import pyautogui as _pg
                _pg.hotkey("alt", "f4")
                return LaunchResult.ok(
                    f"Sent close to: {wins[0].title!r}",
                    status=AppStatus.CLOSED,
                    latency_s=time.perf_counter() - t0,
                )
        except ImportError:
            pass
        except Exception as exc:
            return LaunchResult.fail(str(exc), latency_s=time.perf_counter() - t0)

        return LaunchResult.fail(
            f"Could not close window: {window_title_hint!r} -- window not found",
            latency_s=time.perf_counter() - t0,
        )
