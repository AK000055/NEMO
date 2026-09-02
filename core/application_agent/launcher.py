"""
core/application_agent/launcher.py
=====================================
NEMO Phase 20 -- Application Agent: Application Launcher (hardened)

Wraps modules.system_control.open_application() to provide:
  - Structured launch results
  - Wait-for-ready polling using launch_timeout_s (actually used now)
  - DynamicAppRegistry fallback when app not found by primary path
  - Window-ready verification after launch
  - Focus management with real failure signaling
  - Close without force-kill (requires confirmation for force)

Architecture:
  - Uses the existing system_control.open_application() function
  - Falls back to DynamicAppRegistry.find_by_name() if not found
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

    Phase 20 hardening:
    - launch_timeout_s is now actually used: window-ready polling polls
      every 0.5s until the window appears or timeout expires.
    - DynamicAppRegistry fallback: if open_application() returns not-found,
      try to resolve the app name via DynamicAppRegistry before failing.
    - focus() now returns LaunchResult.fail() when pygetwindow is absent
      (previously silently returned ok), so callers can detect true failure.
    - wait_for_window(): new public method for polling until a window appears.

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
            Minimum seconds to wait after launch before declaring the app "ready".
            Used as the initial sleep before window polling begins.
        launch_timeout_s : float
            Maximum seconds to wait for the application window to appear.
            Actually polled now (Phase 20 fix).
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
        title_hint: Optional[str] = None,
    ) -> LaunchResult:
        """
        Launch an application.

        Phase 20: After calling open_application(), polls for the window to
        appear (up to launch_timeout_s). Falls back to DynamicAppRegistry
        resolution if the primary launch reports "not found".

        Parameters
        ----------
        application_id : str
            The application key to pass to ApplicationDiscovery.
        display_name : str, optional
            Human-readable name for log messages.
        wait_ready : bool
            If True, poll for the window to appear within launch_timeout_s.
        title_hint : str, optional
            Window title substring to poll for. If None, uses display_name or
            application_id.

        Returns
        -------
        LaunchResult
        """
        t0 = time.perf_counter()
        name = display_name or application_id
        window_hint = title_hint or display_name or application_id

        try:
            from modules.system_control import open_application
        except ImportError:
            return LaunchResult.unavailable("modules.system_control not available")

        try:
            result = open_application(application_id)
            elapsed = time.perf_counter() - t0

            if result.get("status") == "success":
                if wait_ready:
                    # Brief initial sleep, then poll for window
                    if self._wait_ready_s > 0:
                        time.sleep(min(self._wait_ready_s, 1.0))
                    window_ok = self.wait_for_window(window_hint, self._launch_timeout_s)
                    if not window_ok.success:
                        log.warning(
                            "[LAUNCHER] %s launched but window did not appear within %.0fs",
                            name, self._launch_timeout_s,
                        )
                        return LaunchResult.fail(
                            f"Launch initiated for {name} but window did not appear "
                            f"within {self._launch_timeout_s:.0f}s. "
                            "Application may have started in background.",
                            latency_s=time.perf_counter() - t0,
                        )

                log.info("[LAUNCHER] Launched: %s (%.1fs)", name, time.perf_counter() - t0)
                return LaunchResult.ok(
                    f"Launched {name}",
                    status=AppStatus.READY,
                    latency_s=time.perf_counter() - t0,
                    data={"application": application_id, "display_name": name},
                )

            else:
                # Primary launch failed — try DynamicAppRegistry fallback
                msg = result.get("message", f"Failed to launch {name}")
                if "not found" in msg.lower() or "not installed" in msg.lower():
                    fallback = self._try_registry_fallback(application_id, name)
                    if fallback:
                        return self.launch(
                            fallback, display_name=display_name,
                            wait_ready=wait_ready, title_hint=title_hint,
                        )

                log.warning("[LAUNCHER] Launch failed: %s -- %s", name, msg)
                return LaunchResult.fail(
                    f"launch failed: {msg}",
                    latency_s=time.perf_counter() - t0,
                )

        except Exception as exc:
            elapsed = time.perf_counter() - t0
            log.error("[LAUNCHER] Exception launching %s: %s", name, exc)
            return LaunchResult.fail(f"launch failed: {exc}", latency_s=elapsed)

    # -------------------------------------------------------------------------
    # Window polling
    # -------------------------------------------------------------------------

    def wait_for_window(
        self,
        title_hint: str,
        timeout_s: float = 15.0,
        poll_interval_s: float = 0.5,
    ) -> LaunchResult:
        """
        Poll until a window matching title_hint appears or timeout expires.

        Phase 20: This is the real polling loop that uses launch_timeout_s.
        Previously launch() only called time.sleep(wait_ready_s) with no polling.

        Parameters
        ----------
        title_hint : str
            Substring to match against window titles.
        timeout_s : float
            Maximum seconds to wait.
        poll_interval_s : float
            Seconds between polls.

        Returns
        -------
        LaunchResult
            success=True if window found, success=False if timed out.
        """
        t0 = time.perf_counter()
        deadline = t0 + timeout_s

        try:
            import pygetwindow as _gw
        except ImportError:
            # pygetwindow not available — fall back to passive wait
            time.sleep(min(timeout_s, self._wait_ready_s))
            return LaunchResult.ok(
                f"Window poll skipped (pygetwindow unavailable): {title_hint!r}",
                latency_s=time.perf_counter() - t0,
            )

        hint_lower = title_hint.lower()
        while time.perf_counter() < deadline:
            try:
                titles = [w.title for w in _gw.getAllWindows() if w.title]
                if any(hint_lower in t.lower() for t in titles):
                    elapsed = time.perf_counter() - t0
                    log.debug("[LAUNCHER] Window appeared in %.1fs: %r", elapsed, title_hint)
                    return LaunchResult.ok(
                        f"Window appeared: {title_hint!r}",
                        status=AppStatus.READY,
                        latency_s=elapsed,
                    )
            except Exception as exc:
                log.debug("[LAUNCHER] Window poll error: %s", exc)

            time.sleep(poll_interval_s)

        elapsed = time.perf_counter() - t0
        return LaunchResult.fail(
            f"window did not appear for {title_hint!r} within {timeout_s:.0f}s",
            status=AppStatus.NOT_LAUNCHED,
            latency_s=elapsed,
        )

    # -------------------------------------------------------------------------
    # Focus
    # -------------------------------------------------------------------------

    def focus(self, window_title_hint: str) -> LaunchResult:
        """
        Bring a window to the foreground by title hint.

        Phase 20: Returns LaunchResult.fail() when pygetwindow is absent
        (previously silently returned ok, making callers unable to detect failure).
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
            # Phase 20: signal that focus was not actually performed
            log.debug("[LAUNCHER] focus() skipped: pygetwindow not installed")
            return LaunchResult.fail(
                f"focus skipped: pygetwindow not installed for {window_title_hint!r}",
                status=AppStatus.UNAVAILABLE,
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
            return LaunchResult.fail(
                f"close_gracefully failed: pygetwindow/pyautogui not installed",
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return LaunchResult.fail(str(exc), latency_s=time.perf_counter() - t0)

        return LaunchResult.fail(
            f"Could not close window: {window_title_hint!r} -- window not found",
            latency_s=time.perf_counter() - t0,
        )

    # -------------------------------------------------------------------------
    # Internal helpers
    # -------------------------------------------------------------------------

    def _try_registry_fallback(
        self,
        application_id: str,
        display_name: str,
    ) -> Optional[str]:
        """
        Try to resolve the application ID via DynamicAppRegistry.

        Returns the resolved application_id string if found, None if not.
        This is called when open_application() reports "not found".
        """
        try:
            from core.application_discovery.registry import DynamicAppRegistry
            reg = DynamicAppRegistry()
            record = reg.find_by_name(application_id)
            if record and record.executable_path:
                log.info(
                    "[LAUNCHER] Registry fallback found %r -> %r",
                    application_id, record.application_id,
                )
                return record.application_id
        except Exception as exc:
            log.debug("[LAUNCHER] Registry fallback failed: %s", exc)
        return None

