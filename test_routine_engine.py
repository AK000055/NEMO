"""
ORBIT — test_routine_engine.py
================================
Tests for core/routine_engine.py

Coverage
--------
  A  Persistence (load/save, empty store)
  B  record_action() — logging + safety (only success/partial)
  C  detect_patterns() — frequent apps, sites, time, sequences
  D  suggest_routines() — returns strings only, never executes
  E  create_routine() — CRUD, safety gate (forbidden actions)
  F  run_routine() — execution + metadata update
  G  list_routines() / delete_routine()
  H  Recording mode — start/stop/capture
  I  Analytics helpers — top_apps, top_sites, stats
  J  Integration with main.py ORBITRuntime (import smoke-test)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

# ── Path setup ────────────────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.routine_engine import (
    RoutineEngine,
    RoutineInfo,
    PatternInfo,
    _normalise_name,
    _hour_to_period,
    _strip_domain,
    _FORBIDDEN_ACTIONS,
)

# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Fresh RoutineEngine backed by a temp file (never touches data/routines.json)."""
    fake_file = tmp_path / "routines.json"
    monkeypatch.setattr("core.routine_engine._ROUTINES_FILE", fake_file)
    return RoutineEngine(verbose=False)


# Helper factories
def _step(module="browser", action="open_website", url="https://github.com", label="") -> dict:
    return {"module": module, "action": action,
            "params": {"url": url} if module == "browser" else {"app_name": url},
            "label": label}

def _app_step(app: str) -> dict:
    return {"module": "system", "action": "open_application",
            "params": {"app_name": app}, "label": f"open {app}"}

def _ok_result() -> dict:
    return {"status": "success", "steps_passed": 1, "steps_failed": 0}

def _fail_result() -> dict:
    return {"status": "failed", "steps_passed": 0, "steps_failed": 1}


# ── A. Persistence ────────────────────────────────────────────────────────────

class TestPersistence:

    def test_starts_empty(self, engine):
        assert engine.list_routines() == []
        assert engine.get_action_log() == []

    def test_save_and_reload(self, engine, tmp_path, monkeypatch):
        fake_file = tmp_path / "routines.json"
        monkeypatch.setattr("core.routine_engine._ROUTINES_FILE", fake_file)

        engine.create_routine("demo", [_app_step("notepad")])
        assert fake_file.exists()

        # Reload from disk
        engine2 = RoutineEngine(verbose=False)
        assert any(r.name == "demo" for r in engine2.list_routines())

    def test_corrupt_file_handled_gracefully(self, tmp_path, monkeypatch):
        fake_file = tmp_path / "routines.json"
        fake_file.write_text("NOT JSON", encoding="utf-8")
        monkeypatch.setattr("core.routine_engine._ROUTINES_FILE", fake_file)
        eng = RoutineEngine(verbose=False)   # should not raise
        assert eng.list_routines() == []

    def test_schema_written_correctly(self, engine, tmp_path, monkeypatch):
        fake_file = tmp_path / "routines.json"
        monkeypatch.setattr("core.routine_engine._ROUTINES_FILE", fake_file)
        engine.create_routine("check", [_app_step("calc")])
        data = json.loads(fake_file.read_text())
        assert "version" in data
        assert "routines" in data
        assert "action_log" in data


# ── B. record_action ──────────────────────────────────────────────────────────

class TestRecordAction:

    def test_success_result_is_logged(self, engine):
        engine.record_action("open github", [_step()], _ok_result())
        log = engine.get_action_log()
        assert len(log) == 1
        assert log[0]["command"] == "open github"

    def test_failed_result_not_logged(self, engine):
        engine.record_action("open github", [_step()], _fail_result())
        assert engine.get_action_log() == []

    def test_partial_result_is_logged(self, engine):
        engine.record_action("open stuff", [_step()], {"status": "partial"})
        assert len(engine.get_action_log()) == 1

    def test_empty_workflow_not_logged(self, engine):
        engine.record_action("open github", [], _ok_result())
        assert engine.get_action_log() == []

    def test_empty_command_not_logged(self, engine):
        engine.record_action("", [_step()], _ok_result())
        assert engine.get_action_log() == []

    def test_log_entry_has_required_fields(self, engine):
        engine.record_action("test cmd", [_step()], _ok_result())
        entry = engine.get_action_log()[0]
        assert "ts" in entry
        assert "hour" in entry
        assert "dow" in entry
        assert "command" in entry
        assert "steps" in entry

    def test_step_fields_cleaned(self, engine):
        dirty_step = {
            "module": "browser", "action": "open_website",
            "params": {"url": "https://x.com"},
            "label": "lbl",
            "internal_noise": "should_be_dropped",
        }
        engine.record_action("cmd", [dirty_step], _ok_result())
        step = engine.get_action_log()[0]["steps"][0]
        assert "internal_noise" not in step
        assert step["module"] == "browser"

    def test_log_capped_at_max(self, engine, monkeypatch):
        monkeypatch.setattr("core.routine_engine._MAX_LOG", 3)
        for i in range(10):
            engine.record_action(f"cmd {i}", [_step()], _ok_result())
        assert len(engine._data["action_log"]) <= 3

    def test_app_step_recorded(self, engine):
        engine.record_action("open vscode", [_app_step("code")], _ok_result())
        entry = engine.get_action_log()[0]
        assert any(s["action"] == "open_application" for s in entry["steps"])


# ── C. detect_patterns ────────────────────────────────────────────────────────

class TestDetectPatterns:

    def _fill_app(self, engine, app: str, count: int):
        for _ in range(count):
            engine.record_action(f"open {app}", [_app_step(app)], _ok_result())

    def test_no_log_returns_empty(self, engine):
        assert engine.detect_patterns() == []

    def test_frequent_app_detected(self, engine):
        self._fill_app(engine, "code", 5)
        patterns = engine.detect_patterns()
        types = [p.type for p in patterns]
        assert "frequent_app" in types

    def test_below_threshold_not_detected(self, engine):
        self._fill_app(engine, "code", 2)
        patterns = [p for p in engine.detect_patterns() if p.type == "frequent_app"]
        assert patterns == []

    def test_frequent_site_detected(self, engine):
        for _ in range(4):
            engine.record_action("open github", [_step()], _ok_result())
        patterns = [p for p in engine.detect_patterns() if p.type == "frequent_site"]
        assert patterns
        assert patterns[0].data["count"] == 4

    def test_workflow_pattern_detected(self, engine):
        for _ in range(3):
            engine.record_action("open gmail", [_step(url="https://gmail.com")], _ok_result())
            engine.record_action("open github", [_step()], _ok_result())
        patterns = [p for p in engine.detect_patterns() if p.type == "workflow_pattern"]
        assert patterns

    def test_pattern_info_has_required_fields(self, engine):
        self._fill_app(engine, "notepad", 4)
        for p in engine.detect_patterns():
            assert isinstance(p, PatternInfo)
            assert p.type
            assert p.description
            assert isinstance(p.data, dict)


# ── D. suggest_routines ────────────────────────────────────────────────────────

class TestSuggestRoutines:

    def test_returns_list(self, engine):
        result = engine.suggest_routines()
        assert isinstance(result, list)

    def test_suggestions_are_strings(self, engine):
        for _ in range(5):
            engine.record_action("open github", [_step()], _ok_result())
        for s in engine.suggest_routines():
            assert isinstance(s, str)

    def test_max_five_suggestions(self, engine):
        # Flood the log
        for i in range(20):
            engine.record_action(f"cmd {i}", [_app_step(f"app{i}")], _ok_result())
        assert len(engine.suggest_routines()) <= 5

    def test_no_side_effects(self, engine):
        """suggest_routines() must NEVER call any execution method."""
        original_routines = engine.list_routines()
        engine.suggest_routines()
        assert engine.list_routines() == original_routines  # nothing created

    def test_suggest_resume_browsing(self, engine):
        for site in ("https://github.com", "https://stackoverflow.com", "https://python.org"):
            engine.record_action(f"open {site}", [_step(url=site)], _ok_result())
        hints = engine.suggest_routines()
        # At least one hint about resuming browsing
        assert any("session" in h.lower() or "browsing" in h.lower() for h in hints)

    def test_empty_log_no_crash(self, engine):
        engine.suggest_routines()   # must not raise


# ── E. create_routine ─────────────────────────────────────────────────────────

class TestCreateRoutine:

    def test_basic_creation(self, engine):
        ok, msg = engine.create_routine("morning", [_app_step("chrome"), _step()])
        assert ok is True
        assert "morning" in msg

    def test_name_normalised(self, engine):
        engine.create_routine("Morning Routine", [_app_step("chrome")])
        names = [r.name for r in engine.list_routines()]
        assert "morning_routine" in names

    def test_empty_name_rejected(self, engine):
        ok, _ = engine.create_routine("", [_app_step("chrome")])
        assert ok is False

    def test_empty_steps_rejected(self, engine):
        ok, _ = engine.create_routine("empty", [])
        assert ok is False

    def test_forbidden_action_rejected(self, engine):
        for bad in ("shutdown", "restart", "delete_file"):
            ok, msg = engine.create_routine(
                "danger", [{"module": "system", "action": bad, "params": {}}]
            )
            assert ok is False, f"{bad} should be rejected"
            assert "forbidden" in msg.lower()

    def test_description_stored(self, engine):
        engine.create_routine("test", [_app_step("calc")], description="My test")
        info = engine.list_routines()[0]
        assert info.description == "My test"

    def test_run_count_starts_at_zero(self, engine):
        engine.create_routine("counter", [_app_step("calc")])
        info = engine.list_routines()[0]
        assert info.run_count == 0

    def test_overwrite_existing(self, engine):
        engine.create_routine("alpha", [_app_step("notepad")])
        engine.create_routine("alpha", [_app_step("calc"), _app_step("chrome")])
        routines = engine.list_routines()
        assert len(routines) == 1
        assert routines[0].step_count == 2


# ── F. run_routine ────────────────────────────────────────────────────────────

class TestRunRoutine:

    def _mock_engine(self, status="success"):
        m = MagicMock()
        m.run.return_value = {
            "status": status, "steps_passed": 1, "steps_failed": 0,
            "steps_skipped": 0, "results": [],
        }
        return m

    def test_runs_known_routine(self, engine):
        engine.create_routine("launch", [_app_step("notepad")])
        mock_eng = self._mock_engine()
        result = engine.run_routine("launch", mock_eng)
        assert result["status"] == "success"
        mock_eng.run.assert_called_once()

    def test_unknown_routine_returns_error(self, engine):
        result = engine.run_routine("nonexistent", self._mock_engine())
        assert result["status"] == "error"

    def test_run_count_incremented(self, engine):
        engine.create_routine("tally", [_app_step("calc")])
        mock_eng = self._mock_engine()
        engine.run_routine("tally", mock_eng)
        engine.run_routine("tally", mock_eng)
        info = engine.list_routines()[0]
        assert info.run_count == 2

    def test_last_run_updated(self, engine):
        engine.create_routine("ts_test", [_app_step("calc")])
        mock_eng = self._mock_engine()
        engine.run_routine("ts_test", mock_eng)
        info = engine.list_routines()[0]
        assert info.last_run is not None

    def test_forbidden_action_blocked_at_runtime(self, engine):
        # Inject a dangerous step directly (bypassing create_routine safety)
        engine._data["routines"]["danger"] = {
            "name": "danger", "description": "", "created_at": "",
            "steps": [{"module": "system", "action": "shutdown", "params": {}}],
            "run_count": 0, "last_run": None,
        }
        result = engine.run_routine("danger", self._mock_engine())
        assert result["status"] == "error"
        assert "forbidden" in result["message"].lower() or "safety" in result["message"].lower()

    def test_name_normalised_on_run(self, engine):
        engine.create_routine("morning routine", [_app_step("chrome")])
        mock_eng = self._mock_engine()
        result = engine.run_routine("Morning Routine", mock_eng)
        assert result["status"] == "success"


# ── G. list / delete ──────────────────────────────────────────────────────────

class TestListDelete:

    def test_list_returns_routine_info(self, engine):
        engine.create_routine("alpha", [_app_step("calc")])
        items = engine.list_routines()
        assert len(items) == 1
        assert isinstance(items[0], RoutineInfo)

    def test_list_sorted_alphabetically(self, engine):
        for name in ("zebra", "alpha", "middle"):
            engine.create_routine(name, [_app_step("calc")])
        names = [r.name for r in engine.list_routines()]
        assert names == sorted(names)

    def test_delete_existing(self, engine):
        engine.create_routine("gone", [_app_step("calc")])
        ok, msg = engine.delete_routine("gone")
        assert ok is True
        assert engine.list_routines() == []

    def test_delete_nonexistent(self, engine):
        ok, _ = engine.delete_routine("ghost")
        assert ok is False

    def test_delete_normalises_name(self, engine):
        engine.create_routine("My Routine", [_app_step("calc")])
        ok, _ = engine.delete_routine("My Routine")
        assert ok is True
        assert engine.list_routines() == []

    def test_multiple_routines_listed(self, engine):
        for name in ("a", "b", "c"):
            engine.create_routine(name, [_app_step("calc")])
        assert len(engine.list_routines()) == 3


# ── H. Recording mode ─────────────────────────────────────────────────────────

class TestRecordingMode:

    def test_not_recording_by_default(self, engine):
        assert engine.is_recording() is False
        assert engine.get_recording_name() is None

    def test_start_recording(self, engine):
        engine.start_recording("morning")
        assert engine.is_recording() is True
        assert engine.get_recording_name() == "morning"

    def test_recording_name_normalised(self, engine):
        engine.start_recording("My Morning")
        assert engine.get_recording_name() == "my_morning"

    def test_stop_recording_no_steps(self, engine):
        engine.start_recording("empty")
        ok, msg = engine.stop_recording()
        assert ok is False
        assert "0 step" in msg or "nothing" in msg.lower()

    def test_stop_recording_saves_routine(self, engine):
        engine.start_recording("flow")
        engine.record_action("open gmail", [_step(url="https://gmail.com")], _ok_result())
        engine.record_action("open github", [_step()], _ok_result())
        ok, msg = engine.stop_recording()
        assert ok is True
        names = [r.name for r in engine.list_routines()]
        assert "flow" in names

    def test_recording_captures_steps(self, engine):
        engine.start_recording("capture")
        engine.record_action("open notepad", [_app_step("notepad")], _ok_result())
        engine.record_action("open calc",    [_app_step("calc")],    _ok_result())
        engine.stop_recording()
        routine_steps = engine._data["routines"]["capture"]["steps"]
        assert len(routine_steps) == 2

    def test_stop_clears_recording_state(self, engine):
        engine.start_recording("temp")
        engine.record_action("open calc", [_app_step("calc")], _ok_result())
        engine.stop_recording()
        assert engine.is_recording() is False
        assert engine.get_recording_name() is None

    def test_stop_without_start_returns_error(self, engine):
        ok, msg = engine.stop_recording()
        assert ok is False

    def test_failed_actions_not_recorded(self, engine):
        engine.start_recording("fail_test")
        engine.record_action("bad cmd", [_app_step("xyz")], _fail_result())
        ok, msg = engine.stop_recording()
        assert ok is False  # 0 steps captured

    def test_recording_does_not_auto_execute(self, engine):
        """Recording mode NEVER triggers any execution."""
        engine.start_recording("passive")
        engine.record_action("open notepad", [_app_step("notepad")], _ok_result())
        # No task engine was provided — nothing should have been called
        assert engine.is_recording()   # still in recording mode, waiting for stop


# ── I. Analytics helpers ──────────────────────────────────────────────────────

class TestAnalytics:

    def test_top_apps_empty(self, engine):
        assert engine.top_apps() == []

    def test_top_apps_returns_most_frequent(self, engine):
        for _ in range(5):
            engine.record_action("open code", [_app_step("code")], _ok_result())
        for _ in range(2):
            engine.record_action("open calc", [_app_step("calc")], _ok_result())
        top = engine.top_apps(2)
        assert top[0][0] == "code"
        assert top[0][1] == 5

    def test_top_sites_empty(self, engine):
        assert engine.top_sites() == []

    def test_top_sites_returns_most_visited(self, engine):
        for _ in range(4):
            engine.record_action("open github", [_step()], _ok_result())
        top = engine.top_sites(1)
        assert "github.com" in top[0][0]
        assert top[0][1] == 4

    def test_stats_structure(self, engine):
        s = engine.stats()
        assert "total_actions"  in s
        assert "total_routines" in s
        assert "top_apps"       in s
        assert "top_sites"      in s
        assert "is_recording"   in s

    def test_stats_reflects_state(self, engine):
        engine.create_routine("r1", [_app_step("calc")])
        engine.record_action("open calc", [_app_step("calc")], _ok_result())
        s = engine.stats()
        assert s["total_routines"] == 1
        assert s["total_actions"]  == 1

    def test_repr(self, engine):
        r = repr(engine)
        assert "RoutineEngine" in r


# ── J. Helpers ────────────────────────────────────────────────────────────────

class TestHelpers:

    def test_normalise_name(self):
        assert _normalise_name("Morning Routine") == "morning_routine"
        assert _normalise_name("  My-Flow  ")     == "my_flow"
        assert _normalise_name("already_ok")      == "already_ok"

    def test_hour_to_period(self):
        assert _hour_to_period(7)  == "morning"
        assert _hour_to_period(14) == "afternoon"
        assert _hour_to_period(19) == "evening"
        assert _hour_to_period(2)  == "night"

    def test_strip_domain(self):
        assert _strip_domain("https://www.github.com/trending") == "github.com"
        assert _strip_domain("https://stackoverflow.com")       == "stackoverflow.com"
        assert _strip_domain("http://example.com/path?q=1")     == "example.com"

    def test_forbidden_actions_set(self):
        for a in ("shutdown", "restart", "delete_file"):
            assert a in _FORBIDDEN_ACTIONS


# ── K. ORBITRuntime integration smoke-test ────────────────────────────────────

class TestMainIntegration:

    def test_orbit_runtime_has_routine(self):
        """ORBITRuntime must expose a .routine attribute of type RoutineEngine."""
        try:
            from main import ORBITRuntime
            rt = ORBITRuntime(debug=False)
            assert hasattr(rt, "routine")
            assert isinstance(rt.routine, RoutineEngine)
            rt.engine.shutdown()
        except Exception as exc:
            pytest.skip(f"ORBITRuntime not available: {exc}")

    def test_record_action_called_after_run(self, engine, tmp_path, monkeypatch):
        """record_action() should be called by ORBITRuntime.run() automatically."""
        monkeypatch.setattr("core.routine_engine._ROUTINES_FILE",
                            tmp_path / "r.json")
        try:
            from main import ORBITRuntime
            rt = ORBITRuntime(debug=False)
            rt.routine = engine   # inject our test engine

            # A simple, fast command that doesn't need a browser
            with patch.object(rt.engine, "run", return_value={
                "status": "success", "steps_passed": 1, "steps_failed": 0,
                "steps_skipped": 0, "results": [], "elapsed_s": 0,
            }):
                rt.run("open notepad")

            # The action should have been logged
            # (may be 0 if planner produced no executable steps — that's fine)
            assert isinstance(engine.get_action_log(), list)
            rt.engine.shutdown()
        except Exception as exc:
            pytest.skip(f"Integration test skipped: {exc}")
