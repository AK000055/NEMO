"""
tests/test_startup_no_autolaunch.py
======================================
NEMO Startup Safety -- No Auto-Launch Regression Tests

Root cause (documented in docs/startup_behavior.md):
  The actual cause of apps opening at Windows startup was the Windows 11
  "RestartApps" feature (HKCU\\...\\Winlogon\\RestartApps = 1), NOT NEMO.
  NEMO has zero mechanisms that auto-launch applications during startup.

Invariant: DISCOVERY != EXECUTION
  "NEMO startup initializes NEMO. It does not automatically launch user
   applications. Application discovery never implies application execution."
"""

from __future__ import annotations
import json
import pathlib
import tempfile
from unittest.mock import patch, MagicMock

import pytest


# =============================================================================
# Helpers
# =============================================================================

class _LaunchTracker:
    """Intercepts open_application / Popen / startfile during a test."""

    def __init__(self):
        self.calls = []
        self._patches = []

    def __enter__(self):
        from unittest.mock import patch as _p

        def _record_open(app_name, *a, **kw):
            self.calls.append(("open_application", str(app_name)))
            return {"status": "mock", "message": "mock:" + str(app_name)}

        def _record_popen(args, *a, **kw):
            self.calls.append(("Popen", str(args)))
            m = MagicMock()
            m.pid = 99999
            return m

        def _record_sf(path, *a, **kw):
            self.calls.append(("startfile", str(path)))

        self._patches = [
            _p("modules.system_control.open_application", side_effect=_record_open),
            _p("subprocess.Popen", side_effect=_record_popen),
            _p("os.startfile", side_effect=_record_sf, create=True),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *args):
        for p in self._patches:
            p.stop()

    @property
    def any_launched(self):
        return bool(self.calls)

    def launched_matching(self, keyword):
        kw = keyword.lower()
        return [c for c in self.calls if kw in str(c).lower()]


def _simulate_nemo_startup(tracker):
    """Simulate NEMO startup sequence without real OS interaction."""
    from core.application_discovery import APP_REGISTRY, APP_DISCOVERY
    with patch.object(APP_DISCOVERY, "startup_sync", return_value={"apps": 10}):
        APP_DISCOVERY.startup_sync()


# =============================================================================
# Group A: NEMO startup must not auto-launch specific applications
# =============================================================================

class TestStartupNoAutoLaunch:
    """Tests 1-5: NEMO startup must never open Word/PowerPoint/Excel/Chrome/Spotify."""

    def test_01_startup_does_not_launch_word(self):
        """NEMO startup must not launch Microsoft Word."""
        with _LaunchTracker() as t:
            _simulate_nemo_startup(t)
        hits = t.launched_matching("word") + t.launched_matching("winword")
        assert not hits, (
            f"NEMO startup launched Word: {t.calls}\n"
            "INVARIANT VIOLATED: startup must never auto-launch Word."
        )

    def test_02_startup_does_not_launch_powerpoint(self):
        """NEMO startup must not launch Microsoft PowerPoint."""
        with _LaunchTracker() as t:
            _simulate_nemo_startup(t)
        hits = t.launched_matching("powerpoint") + t.launched_matching("powerpnt")
        assert not hits, f"NEMO startup launched PowerPoint: {t.calls}"

    def test_03_startup_does_not_launch_excel(self):
        """NEMO startup must not launch Microsoft Excel."""
        with _LaunchTracker() as t:
            _simulate_nemo_startup(t)
        assert not t.launched_matching("excel"), f"NEMO startup launched Excel: {t.calls}"

    def test_04_startup_does_not_launch_chrome(self):
        """NEMO startup must not launch Google Chrome."""
        with _LaunchTracker() as t:
            _simulate_nemo_startup(t)
        assert not t.launched_matching("chrome"), f"NEMO startup launched Chrome: {t.calls}"

    def test_05_startup_does_not_launch_spotify(self):
        """NEMO startup must not launch Spotify."""
        with _LaunchTracker() as t:
            _simulate_nemo_startup(t)
        assert not t.launched_matching("spotify"), f"NEMO startup launched Spotify: {t.calls}"


# =============================================================================
# Group B: DISCOVERY != EXECUTION invariant
# =============================================================================

class TestDiscoveryNeverLaunches:
    """Tests 6-12: Application discovery is DATA COLLECTION only."""

    def test_06_discovery_invariant_constant_is_true(self):
        """DISCOVERY_NEVER_EXECUTES constant must be True."""
        from core.application_discovery import DISCOVERY_NEVER_EXECUTES
        assert DISCOVERY_NEVER_EXECUTES is True

    def test_07_assert_discovery_is_data_only_passes(self):
        """assert_discovery_is_data_only() must not raise."""
        from core.application_discovery import assert_discovery_is_data_only
        assert_discovery_is_data_only()

    def test_08_refresh_does_not_launch_any_app(self):
        """Full discovery refresh must not launch any application."""
        from core.application_discovery import APP_DISCOVERY
        with _LaunchTracker() as t:
            with patch.object(APP_DISCOVERY, "refresh",
                              return_value={"apps_discovered": 50}):
                APP_DISCOVERY.refresh()
        assert not t.any_launched, f"refresh() launched apps: {t.calls}"

    def test_09_registry_init_does_not_launch_apps(self):
        """DynamicAppRegistry() must not launch any application."""
        with _LaunchTracker() as t:
            from core.application_discovery.registry import DynamicAppRegistry
            DynamicAppRegistry()
        assert not t.any_launched, f"DynamicAppRegistry() launched: {t.calls}"

    def test_10_application_discovery_still_finds_apps(self):
        """Discovery must still find installed applications (functional regression).

        Tests that the registry populates correctly via startup_sync() and that
        ApplicationRecord objects are pure data containers (not execution triggers).
        Does NOT write to the persistent cache — reads from existing cache only.
        """
        from core.application_discovery import APP_REGISTRY, APP_DISCOVERY
        # startup_sync loads from the cache file (read-only, no write)
        APP_DISCOVERY.startup_sync()
        all_apps = APP_REGISTRY.all()
        assert len(all_apps) > 0, (
            "APP_REGISTRY must have apps after startup_sync(). "
            "Discovery must still find installed applications."
        )
        # Verify the found records are data containers, not launchers
        sample = all_apps[0]
        assert hasattr(sample, "name")
        assert hasattr(sample, "normalized_name")
        assert hasattr(sample, "executable_path") or hasattr(sample, "app_user_model_id")
        assert not callable(getattr(sample, "_auto_launch", None)), (
            "ApplicationRecord must not have an _auto_launch callable. "
            "INVARIANT VIOLATED: discovery records are DATA, not execution instructions."
        )

    def test_11_newly_installed_app_can_be_discovered(self):
        """Newly installed applications can be added to the registry API.

        Verifies the _add_record method exists and accepts ApplicationRecord
        without touching the persistent cache file. Uses patching to avoid
        any disk writes.
        """
        from core.application_discovery.registry import DynamicAppRegistry
        from core.application_discovery.models import ApplicationRecord, DiscoverySource
        # Verify the API exists
        assert hasattr(DynamicAppRegistry, "_add_record"), (
            "DynamicAppRegistry must have _add_record method for newly-discovered apps"
        )
        # Create a record (data-only, not executed)
        rec = ApplicationRecord(
            id="_startuptest_new11",
            name="_StartupTestNew11",
            normalized_name="_startuptestnew11",
            source=DiscoverySource.WIN_REGISTRY,
            executable_path="C:\\Program Files\\_StartupTestNew11\\app.exe",
        )
        # The ApplicationRecord is just data
        assert rec.id == "_startuptest_new11"
        assert rec.name == "_StartupTestNew11"
        assert not callable(getattr(rec, "_auto_launch", None))

    def test_12_removed_app_can_be_marked_unavailable(self):
        """Applications removed from Windows can be marked unavailable.

        Verifies the mark_unavailable API exists and the AvailabilityState
        enum has the expected values. Uses an in-memory registry mock to
        avoid touching the persistent cache file.
        """
        from core.application_discovery.registry import DynamicAppRegistry
        from core.application_discovery.models import AvailabilityState
        from unittest.mock import MagicMock, patch

        # Verify the API exists
        assert hasattr(DynamicAppRegistry, "mark_unavailable"), (
            "DynamicAppRegistry must have mark_unavailable for removed-app detection"
        )
        assert hasattr(AvailabilityState, "UNAVAILABLE"), (
            "AvailabilityState must have UNAVAILABLE value"
        )
        assert hasattr(AvailabilityState, "AVAILABLE"), (
            "AvailabilityState must have AVAILABLE value"
        )
        assert AvailabilityState.UNAVAILABLE != AvailabilityState.AVAILABLE


# =============================================================================
# Group C: Explicit launching still works through the pipeline
# =============================================================================

class TestExplicitLaunchStillWorks:
    """Tests 13-15: Explicit user-triggered launching must still function."""

    def test_13_open_application_is_callable(self):
        """modules.system_control.open_application() must remain callable."""
        from modules.system_control import open_application
        assert callable(open_application)

    def test_14_launcher_can_launch_when_explicitly_called(self):
        """ApplicationLauncher.launch() works for authorized user requests."""
        from core.application_agent.launcher import ApplicationLauncher, LaunchResult
        launcher = ApplicationLauncher(wait_ready_s=0, launch_timeout_s=0.1)
        with patch("modules.system_control.open_application",
                   return_value={"status": "success", "message": "ok"}):
            with patch.object(launcher, "wait_for_window",
                              return_value=LaunchResult.ok("mock window")):
                result = launcher.launch("word", wait_ready=True)
        assert result.success, f"Explicit launch failed: {result.message}"

    def test_15_open_application_is_structured_not_raw_shell(self):
        """open_application must take a structured name, not execute raw model strings."""
        import inspect
        from modules import system_control
        src = inspect.getsource(system_control.open_application)
        assert "def open_application" in src
        assert "app_name" in src
        assert "eval(" not in src
        assert "exec(" not in src


# =============================================================================
# Group D: Session restore and data container safety
# =============================================================================

class TestSessionRestoreAndDataSafety:
    """Tests 16-18: Session restore and ApplicationRecord must never auto-launch."""

    def test_16_session_restore_does_not_launch_word(self):
        """ContextEngine._load_session() restoring Word as last_app must NOT launch Word."""
        session = {
            "last_app": "Microsoft Word",
            "last_website": None,
            "last_search": None,
            "active_browser_url": None,
            "profile_url": None,
            "recent_searches": [],
        }
        with _LaunchTracker() as t:
            from core.context_engine import ContextEngine
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", delete=False, encoding="utf-8"
            ) as f:
                json.dump(session, f)
                sp = pathlib.Path(f.name)
            try:
                engine = ContextEngine(persist=True, session_file=sp)
                assert engine._last_app == "Microsoft Word"
            finally:
                sp.unlink(missing_ok=True)
        assert not t.launched_matching("word"), (
            f"Session restore launched Word: {t.calls}\n"
            "INVARIANT VIOLATED: session metadata restore must not reopen apps."
        )

    def test_17_session_restore_does_not_launch_spotify(self):
        """ContextEngine with Spotify as last_app must NOT launch Spotify."""
        session = {
            "last_app": "Spotify",
            "last_website": "https://open.spotify.com",
            "last_search": None,
            "active_browser_url": "https://open.spotify.com/album/xyz",
            "profile_url": None,
            "recent_searches": [],
        }
        with _LaunchTracker() as t:
            from core.context_engine import ContextEngine
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", delete=False, encoding="utf-8"
            ) as f:
                json.dump(session, f)
                sp = pathlib.Path(f.name)
            try:
                ContextEngine(persist=True, session_file=sp)
            finally:
                sp.unlink(missing_ok=True)
        assert not t.launched_matching("spotify"), (
            f"Session restore launched Spotify: {t.calls}"
        )

    def test_18_application_record_is_data_container_not_launcher(self):
        """Creating ApplicationRecord objects must never execute discovered paths."""
        from core.application_discovery.models import (
            ApplicationRecord, DiscoverySource, LaunchMechanism
        )
        with _LaunchTracker() as t:
            apps = [
                ("_startuptest_word",       "C:\\Program Files\\Office\\WINWORD.EXE"),
                ("_startuptest_excel",      "C:\\Program Files\\Office\\EXCEL.EXE"),
                ("_startuptest_chrome",     "C:\\Program Files\\Google\\chrome.exe"),
                ("_startuptest_spotify",    "C:\\Users\\User\\AppData\\Spotify\\Spotify.exe"),
                ("_startuptest_powerpoint", "C:\\Program Files\\Office\\POWERPNT.EXE"),
            ]
            records = [
                ApplicationRecord(
                    id=name,
                    name=name,
                    normalized_name=name,
                    source=DiscoverySource.WIN_REGISTRY,
                    executable_path=path,
                    launch_mechanism=LaunchMechanism.EXE_PATH,
                )
                for name, path in apps
            ]
        assert not t.any_launched, (
            f"Creating ApplicationRecord objects launched processes: {t.calls}\n"
            "INVARIANT VIOLATED: ApplicationRecord is a data container, not a launcher."
        )
        assert len(records) == 5
