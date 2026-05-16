"""
ORBIT - test_routine_regression.py
====================================
Regression tests for the ToolRegistry synchronization bug fix.

Verifies:
  R01  ToolRegistry.validate_registry() - all tools have callable handlers
  R02  create_folder registered AND callable via TaskAutomationEngine
  R03  "create morning routine" starts recording mode (no filesystem calls)
  R04  Commands recorded correctly while in recording mode
  R05  "run morning routine" executes steps sequentially via mock engine
  R06  Routine flow does NOT invoke create_folder unless explicitly in steps
  R07  validate_registry finds no missing handlers in ORBIT_REGISTRY
  R08  Full end-to-end routine workflow smoke test
"""
from __future__ import annotations

import sys
import tempfile
import os
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.tool_registry import ORBIT_REGISTRY, ToolRegistry, ToolDefinition, Category, RiskLevel, ParamSpec
from core.routine_engine import RoutineEngine, _normalise_name


@pytest.fixture
def routine(tmp_path, monkeypatch):
    monkeypatch.setattr("core.routine_engine._ROUTINES_FILE", tmp_path / "routines.json")
    return RoutineEngine(verbose=False)


def _mock_task_engine(status="success"):
    m = MagicMock()
    m.run.return_value = {
        "status": status, "message": "ok",
        "steps_passed": 1, "steps_failed": 0,
        "steps_skipped": 0, "results": [], "elapsed_s": 0.1,
    }
    return m


def _app_step(app):
    return {"module": "system", "action": "open_application",
            "params": {"app_name": app}, "label": f"open {app}"}

def _browser_step(url):
    return {"module": "browser", "action": "open_website",
            "params": {"url": url}, "label": f"open {url}"}

def _ok_result():
    return {"status": "success", "steps_passed": 1, "steps_failed": 0}


class TestValidateRegistry:

    def test_returns_dict(self):
        result = ORBIT_REGISTRY.validate_registry(silent=True)
        assert isinstance(result, dict)
        for key in ("ok", "verified", "errors"):
            assert key in result

    def test_ok_for_orbit_registry(self):
        result = ORBIT_REGISTRY.validate_registry(silent=True)
        assert result["ok"] is True, f"Broken tools: {result['errors']}"

    def test_errors_empty(self):
        result = ORBIT_REGISTRY.validate_registry(silent=True)
        assert result["errors"] == [], f"Unexpected broken tools: {result['errors']}"

    def test_create_folder_verified(self):
        result = ORBIT_REGISTRY.validate_registry(silent=True)
        assert "create_folder" in result["verified"]

    def test_detects_missing_handler(self):
        bad = ToolRegistry()
        bad.register_tool(ToolDefinition(
            name="ghost_tool", module="file", action="nonexistent_xyz",
            description="ghost", category=Category.FILE, risk=RiskLevel.SAFE,
        ))
        result = bad.validate_registry(silent=True)
        assert result["ok"] is False
        assert "ghost_tool" in result["errors"]

    def test_raise_on_error(self):
        bad = ToolRegistry()
        bad.register_tool(ToolDefinition(
            name="broken_tool", module="file", action="no_such_fn",
            description="broken", category=Category.FILE, risk=RiskLevel.SAFE,
        ))
        with pytest.raises(RuntimeError, match="broken_tool"):
            bad.validate_registry(silent=True, raise_on_error=True)

    def test_silent_no_output(self, capsys):
        ORBIT_REGISTRY.validate_registry(silent=True)
        assert capsys.readouterr().out == ""

    def test_verbose_prints_lines(self, capsys):
        ORBIT_REGISTRY.validate_registry(silent=False)
        assert "[TOOL VALIDATION]" in capsys.readouterr().out


class TestCreateFolderTool:

    def test_registered(self):
        tool = ORBIT_REGISTRY.get_tool("create_folder")
        assert tool is not None
        assert tool.module == "file" and tool.action == "create_folder"

    def test_param_schema(self):
        tool = ORBIT_REGISTRY.get_tool("create_folder")
        req = tool.required_params()
        assert len(req) == 1 and req[0].name == "folder_path" and req[0].type == "str"

    def test_callable_in_file_manager(self):
        import modules.file_manager as fm
        assert callable(getattr(fm, "create_folder", None))

    def test_creates_directory(self, tmp_path):
        from modules.file_manager import create_folder
        target = str(tmp_path / "new_dir")
        result = create_folder(target)
        assert result["status"] == "success"
        assert Path(target).is_dir()

    def test_creates_nested_dirs(self, tmp_path):
        from modules.file_manager import create_folder
        target = str(tmp_path / "a" / "b" / "c")
        create_folder(target)
        assert Path(target).is_dir()

    def test_empty_path_raises(self):
        from modules.file_manager import create_folder
        with pytest.raises(ValueError):
            create_folder("")

    def test_idempotent(self, tmp_path):
        from modules.file_manager import create_folder
        target = str(tmp_path / "exists")
        create_folder(target)
        result = create_folder(target)
        assert result["status"] == "success"

    def test_result_has_schema_keys(self, tmp_path):
        from modules.file_manager import create_folder
        result = create_folder(str(tmp_path / "schema"))
        assert all(k in result for k in ("status", "path", "message"))

    def test_via_task_engine(self, tmp_path):
        from modules.task_automation import TaskAutomationEngine
        engine = TaskAutomationEngine(verbose=False)
        target = str(tmp_path / "engine_test")
        workflow = [{"module": "file", "action": "create_folder",
                     "params": {"folder_path": target}, "label": "create test folder"}]
        result = engine.run(workflow, workflow_name="R02 regression")
        assert result["status"] == "success"
        assert Path(target).is_dir()

    def test_alias_mkdir_resolves(self):
        assert ORBIT_REGISTRY.get_tool("mkdir") is not None
        assert ORBIT_REGISTRY.get_tool("mkdir").name == "create_folder"

    def test_filemanager_class_method(self, tmp_path):
        from modules.file_manager import FileManager
        from config import Config
        fm = FileManager(Config())
        result = fm.create_folder(str(tmp_path / "class_test"))
        assert result["status"] == "success"


class TestCreateRoutineRecordingMode:

    def test_starts_recording(self, routine):
        msg = routine.start_recording("morning routine")
        assert routine.is_recording() is True
        assert routine.get_recording_name() == "morning_routine"
        assert "morning_routine" in msg

    def test_no_file_tool_invoked(self, routine):
        with patch("modules.file_manager.create_folder") as mock_cf:
            routine.start_recording("morning")
            mock_cf.assert_not_called()

    def test_name_normalised(self, routine):
        routine.start_recording("Morning Routine")
        assert routine.get_recording_name() == "morning_routine"

    def test_message_mentions_stop(self, routine):
        msg = routine.start_recording("morning")
        assert msg
        assert "stop" in msg.lower() or "recording" in msg.lower()


class TestRecordStepsDuringRecording:

    def test_open_gmail_recorded(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail", [_browser_step("https://gmail.com")], _ok_result())
        assert len(routine._recording_steps) == 1
        assert routine._recording_steps[0]["action"] == "open_website"

    def test_open_github_recorded(self, routine):
        routine.start_recording("morning")
        routine.record_action("open github", [_browser_step("https://github.com")], _ok_result())
        assert "github" in routine._recording_steps[0]["params"]["url"]

    def test_open_vscode_recorded(self, routine):
        routine.start_recording("morning")
        routine.record_action("open vscode", [_app_step("code")], _ok_result())
        assert routine._recording_steps[0]["params"]["app_name"] == "code"

    def test_three_commands_recorded(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail",  [_browser_step("https://gmail.com")],  _ok_result())
        routine.record_action("open github", [_browser_step("https://github.com")], _ok_result())
        routine.record_action("open vscode", [_app_step("code")],                   _ok_result())
        assert len(routine._recording_steps) == 3

    def test_failed_action_not_recorded(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail", [_browser_step("https://gmail.com")],
                              {"status": "failed", "steps_passed": 0})
        assert len(routine._recording_steps) == 0

    def test_stop_saves_routine_with_3_steps(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail",  [_browser_step("https://gmail.com")],  _ok_result())
        routine.record_action("open github", [_browser_step("https://github.com")], _ok_result())
        routine.record_action("open vscode", [_app_step("code")],                   _ok_result())
        ok, msg = routine.stop_recording()
        assert ok is True
        saved = routine._data["routines"]["morning"]["steps"]
        assert len(saved) == 3

    def test_stop_clears_state(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail", [_browser_step("https://gmail.com")], _ok_result())
        routine.stop_recording()
        assert not routine.is_recording()
        assert routine.get_recording_name() is None


class TestRunMorningRoutine:

    def _build(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail",  [_browser_step("https://gmail.com")],  _ok_result())
        routine.record_action("open github", [_browser_step("https://github.com")], _ok_result())
        routine.record_action("open vscode", [_app_step("code")],                   _ok_result())
        ok, _ = routine.stop_recording()
        assert ok is True

    def test_calls_task_engine(self, routine):
        self._build(routine)
        mock_eng = _mock_task_engine()
        result = routine.run_routine("morning", mock_eng)
        mock_eng.run.assert_called_once()
        assert result["status"] == "success"

    def test_passes_all_steps(self, routine):
        self._build(routine)
        mock_eng = _mock_task_engine()
        routine.run_routine("morning", mock_eng)
        assert len(mock_eng.run.call_args[0][0]) == 3

    def test_step_order_preserved(self, routine):
        self._build(routine)
        mock_eng = _mock_task_engine()
        routine.run_routine("morning", mock_eng)
        steps = mock_eng.run.call_args[0][0]
        assert steps[0]["action"] == "open_website"
        assert steps[1]["action"] == "open_website"
        assert steps[2]["action"] == "open_application"

    def test_unknown_routine_returns_error(self, routine):
        result = routine.run_routine("nonexistent_xyz", _mock_task_engine())
        assert result["status"] == "error"

    def test_run_count_increments(self, routine):
        self._build(routine)
        mock_eng = _mock_task_engine()
        routine.run_routine("morning", mock_eng)
        routine.run_routine("morning", mock_eng)
        assert routine.list_routines()[0].run_count == 2

    def test_last_run_updated(self, routine):
        self._build(routine)
        routine.run_routine("morning", _mock_task_engine())
        assert routine.list_routines()[0].last_run is not None


class TestRoutineNoFilesystemCalls:

    def test_start_recording_no_create_folder(self):
        with tempfile.TemporaryDirectory() as td:
            import core.routine_engine as re_mod
            original = re_mod._ROUTINES_FILE
            try:
                import pathlib
                re_mod._ROUTINES_FILE = pathlib.Path(td) / "r.json"
                eng = RoutineEngine(verbose=False)
                with patch("modules.file_manager.create_folder") as mock_cf:
                    eng.start_recording("morning")
                    mock_cf.assert_not_called()
            finally:
                re_mod._ROUTINES_FILE = original

    def test_stop_recording_no_create_folder(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail", [_browser_step("https://gmail.com")], _ok_result())
        with patch("modules.file_manager.create_folder") as mock_cf:
            routine.stop_recording()
            mock_cf.assert_not_called()

    def test_run_routine_no_implicit_create_folder(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail", [_browser_step("https://gmail.com")], _ok_result())
        routine.stop_recording()
        mock_eng = _mock_task_engine()
        with patch("modules.file_manager.create_folder") as mock_cf:
            routine.run_routine("morning", mock_eng)
            mock_cf.assert_not_called()


class TestRegistryHandlerConsistency:

    def test_all_file_tools_callable(self):
        import modules.file_manager as fm
        for tool in ORBIT_REGISTRY.list_tools(category="file"):
            fn = getattr(fm, tool.action, None)
            assert fn is not None and callable(fn), (
                f"file_manager missing '{tool.action}' for tool '{tool.name}'"
            )

    def test_all_system_tools_callable(self):
        import modules.system_control as sc
        for tool in ORBIT_REGISTRY.list_tools(category="system"):
            fn = getattr(sc, tool.action, None)
            assert fn is not None and callable(fn), (
                f"system_control missing '{tool.action}' for tool '{tool.name}'"
            )

    def test_task_engine_valid_set_covers_file_tools(self):
        import inspect
        from modules.task_automation import TaskAutomationEngine
        src = inspect.getsource(TaskAutomationEngine._call_file)
        for tool in ORBIT_REGISTRY.list_tools(category="file"):
            assert tool.action in src, (
                f"TaskAutomationEngine._call_file does not list action '{tool.action}'"
                f" (required by tool '{tool.name}')"
            )


class TestEndToEndRoutineWorkflow:

    def test_full_workflow(self, routine):
        # 1. Start recording
        routine.start_recording("morning routine")
        assert routine.is_recording()

        # 2-4. Record three commands
        routine.record_action("open gmail",  [_browser_step("https://gmail.com")],  _ok_result())
        routine.record_action("open github", [_browser_step("https://github.com")], _ok_result())
        routine.record_action("open vscode", [_app_step("code")],                   _ok_result())
        assert len(routine._recording_steps) == 3

        # 5. Stop recording
        ok, msg = routine.stop_recording()
        assert ok is True
        assert not routine.is_recording()

        # 6. Run the routine
        mock_eng = _mock_task_engine()
        result = routine.run_routine("morning_routine", mock_eng)
        assert result["status"] == "success"
        mock_eng.run.assert_called_once()

        steps = mock_eng.run.call_args[0][0]
        assert len(steps) == 3
        assert any(s["action"] == "open_website"     for s in steps)
        assert any(s["action"] == "open_application" for s in steps)

    def test_listed_after_save(self, routine):
        routine.start_recording("morning")
        routine.record_action("open gmail", [_browser_step("https://gmail.com")], _ok_result())
        routine.stop_recording()
        routines = routine.list_routines()
        assert any(r.name == "morning" for r in routines)
        info = next(r for r in routines if r.name == "morning")
        assert info.step_count == 1
        assert info.run_count  == 0
        assert info.last_run   is None
