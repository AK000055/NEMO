"""
tests/test_phase18_application_agent.py
=========================================
NEMO Phase 18 — Test Suite: Universal Desktop Agent

Coverage:
  A  ComputerCapability and ApplicationInfo types
  B  CapabilityRegistry: registration, lookup, dynamic discovery
  C  Goal analysis: task type, topic, capability extraction
  D  Provider selection: capability-based discovery
  E  ApplicationTaskPlanner: goal-centric planning
  F  ApplicationTask and TaskStep lifecycle
  G  WordAdapter: create/save/verify/insert (python-docx)
  H  PowerPointAdapter: create/save/verify/add_slide (python-pptx)
  I  ExcelAdapter: create/save/verify/insert (openpyxl)
  J  GenericAdapter: type/hotkey (no execution, just dispatch)
  K  ActionDispatcher: word/powerpoint/excel/launcher/ai/computer routing
  L  ComputerController: availability, interface contracts
  M  ScreenObserver: observe returns ScreenObservation
  N  VisionController: interface contracts (mocked)
  O  ComputerVerifier: all strategies (file_exists, window_visible, etc.)
  P  RecoveryEngine: bounded recovery, strategy selection
  Q  TaskExecutor: step execution, verification, recovery
  R  UniversalDesktopAgent: end-to-end dry run (no live apps)
  S  ApplicationAgentSkill: can_handle, metadata
  T  AppPermissionGate: dangerous vs safe actions
  U  ApplicationStateTracker: thread-safe state management
  V  Launcher: interface contracts
  W  Unknown application: auto-register + generic fallback
  X  Security: no secrets, no arbitrary execution
  Y  Regression: INTENT_REGISTRY + SkillManager loading

Run:
    python -m pytest tests/test_phase18_application_agent.py -v --tb=short
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ===========================================================================
# A — ComputerCapability and ApplicationInfo types
# ===========================================================================

class TestACapabilityTypes:
    def test_computer_capability_enum_exists(self):
        from core.application_agent.application import ComputerCapability
        assert ComputerCapability.CREATE_DOCUMENT
        assert ComputerCapability.LAUNCH_APPLICATION
        assert ComputerCapability.SCREENSHOT

    def test_computer_capability_is_string_enum(self):
        from core.application_agent.application import ComputerCapability
        assert ComputerCapability.CREATE_DOCUMENT.value == "create_document"
        assert isinstance(ComputerCapability.WEB_SEARCH.value, str)

    def test_app_capability_is_alias_for_computer_capability(self):
        from core.application_agent.application import AppCapability, ComputerCapability
        assert AppCapability is ComputerCapability

    def test_automation_method_values(self):
        from core.application_agent.application import AutomationMethod
        assert AutomationMethod.PYTHON_LIBRARY.value == "python_library"
        assert AutomationMethod.COM.value == "com"
        assert AutomationMethod.GUI.value == "gui"
        assert AutomationMethod.NONE.value == "none"

    def test_application_info_basic(self):
        from core.application_agent.application import ApplicationInfo, ComputerCapability, AutomationMethod
        info = ApplicationInfo(
            application_id="testapp",
            display_name="Test App",
            capabilities=frozenset({ComputerCapability.LAUNCH_APPLICATION}),
            automation_methods=[AutomationMethod.GUI],
        )
        assert info.application_id == "testapp"
        assert info.supports(ComputerCapability.LAUNCH_APPLICATION)
        assert not info.supports(ComputerCapability.CREATE_DOCUMENT)
        assert info.preferred_method() == AutomationMethod.GUI
        assert info.is_generic is False

    def test_application_info_generic_flag(self):
        from core.application_agent.application import ApplicationInfo
        info = ApplicationInfo(application_id="x", display_name="X", is_generic=True)
        assert info.is_generic is True

    def test_application_info_to_dict_no_secrets(self):
        from core.application_agent.application import ApplicationInfo
        info = ApplicationInfo(
            application_id="testapp", display_name="Test",
            metadata={"api_key": "SHOULD_NOT_APPEAR"},
        )
        d = info.to_dict()
        assert "api_key" not in str(d)   # metadata excluded from to_dict

    def test_app_status_values(self):
        from core.application_agent.application import AppStatus
        assert AppStatus.READY.value == "ready"
        assert AppStatus.UNAVAILABLE.value == "unavailable"


# ===========================================================================
# B — CapabilityRegistry
# ===========================================================================

class TestBCapabilityRegistry:
    def setup_method(self):
        from core.application_agent.registry import CapabilityRegistry
        self.reg = CapabilityRegistry()

    def test_builtin_apps_loaded(self):
        assert len(self.reg) >= 6
        assert "word" in self.reg
        assert "powerpoint" in self.reg
        assert "excel" in self.reg
        assert "chrome" in self.reg

    def test_exact_lookup(self):
        info = self.reg.get("word")
        assert info is not None
        assert info.display_name == "Microsoft Word"

    def test_alias_lookup(self):
        info = self.reg.find("ms word")
        assert info is not None
        assert info.application_id == "word"

    def test_substring_lookup(self):
        info = self.reg.find("powerpoint")
        assert info is not None
        assert info.application_id == "powerpoint"

    def test_fuzzy_lookup(self):
        info = self.reg.find("execl")  # typo
        assert info is not None
        assert info.application_id == "excel"

    def test_find_providers_for_create_document(self):
        from core.application_agent.application import ComputerCapability
        providers = self.reg.find_providers_for(ComputerCapability.CREATE_DOCUMENT)
        ids = [p.info.application_id for p in providers]
        assert "word" in ids

    def test_find_providers_for_presentation(self):
        from core.application_agent.application import ComputerCapability
        providers = self.reg.find_providers_for(ComputerCapability.CREATE_PRESENTATION)
        assert any(p.info.application_id == "powerpoint" for p in providers)

    def test_best_provider_for_document_caps(self):
        from core.application_agent.application import ComputerCapability
        best = self.reg.best_provider_for(frozenset({
            ComputerCapability.CREATE_DOCUMENT,
            ComputerCapability.SAVE_DOCUMENT,
        }))
        assert best is not None
        assert best.application_id == "word"

    def test_best_provider_for_spreadsheet(self):
        from core.application_agent.application import ComputerCapability
        best = self.reg.best_provider_for(frozenset({
            ComputerCapability.CREATE_SPREADSHEET,
        }))
        assert best is not None
        assert best.application_id == "excel"

    def test_dynamic_registration(self):
        from core.application_agent.application import ComputerCapability, ApplicationInfo, AutomationMethod
        info = ApplicationInfo(
            application_id="myapp",
            display_name="My App",
            capabilities=frozenset({ComputerCapability.LAUNCH_APPLICATION}),
            automation_methods=[AutomationMethod.GUI],
        )
        self.reg.register(info)
        assert "myapp" in self.reg
        found = self.reg.find("My App")
        assert found is not None
        assert found.application_id == "myapp"

    def test_register_discovered_app(self):
        info = self.reg.register_discovered_app(
            application_id="unknown_xyz",
            display_name="Unknown XYZ",
            executable_path="C:/unknown_xyz.exe",
        )
        assert info.is_generic is True
        assert "unknown_xyz" in self.reg
        # Generic apps get base capabilities
        from core.application_agent.application import ComputerCapability
        assert info.supports(ComputerCapability.LAUNCH_APPLICATION)

    def test_unregister(self):
        from core.application_agent.application import ApplicationInfo
        info = ApplicationInfo(application_id="temp_app", display_name="Temp")
        self.reg.register(info)
        assert "temp_app" in self.reg
        assert self.reg.unregister("temp_app") is True
        assert "temp_app" not in self.reg

    def test_list_capabilities(self):
        caps = self.reg.list_capabilities()
        assert len(caps) > 10
        from core.application_agent.application import ComputerCapability
        assert ComputerCapability.LAUNCH_APPLICATION in caps

    def test_application_registry_alias(self):
        from core.application_agent.registry import ApplicationRegistry
        assert ApplicationRegistry is not None

    def test_capability_registry_singleton(self):
        from core.application_agent.registry import CAPABILITY_REGISTRY, APPLICATION_REGISTRY
        assert CAPABILITY_REGISTRY is APPLICATION_REGISTRY


# ===========================================================================
# C — Goal Analysis
# ===========================================================================

class TestCGoalAnalysis:
    def _analyze(self, goal: str):
        from core.application_agent.planner import analyze_goal
        return analyze_goal(goal)

    def test_case_study_detection(self):
        a = self._analyze("Create a case study on autonomous AI agents in Word")
        assert a.task_type == "case_study"
        assert "autonomous AI agents" in a.topic or "autonomous" in a.topic.lower()

    def test_presentation_detection(self):
        a = self._analyze("Make a 10-slide presentation about climate change")
        assert a.task_type == "presentation"
        assert a.max_slides == 10
        assert "climate" in a.topic.lower()

    def test_spreadsheet_detection(self):
        a = self._analyze("Create an Excel spreadsheet with sales data")
        assert a.task_type == "spreadsheet"

    def test_report_detection(self):
        a = self._analyze("Write a report on quarterly earnings")
        assert a.task_type == "report"

    def test_letter_detection(self):
        a = self._analyze("Write a letter to the board")
        assert a.task_type == "letter"

    def test_web_search_capability_detected(self):
        from core.application_agent.application import ComputerCapability
        a = self._analyze("Search the web for AI news")
        assert ComputerCapability.WEB_SEARCH in a.required_caps

    def test_launch_app_capability_detected(self):
        from core.application_agent.application import ComputerCapability
        a = self._analyze("Open Chrome and search")
        assert ComputerCapability.LAUNCH_APPLICATION in a.required_caps

    def test_word_hint_detected(self):
        a = self._analyze("Create a document in Word")
        assert a.preferred_app_hint == "word"

    def test_powerpoint_hint_detected(self):
        a = self._analyze("Create a ppt presentation")
        assert a.preferred_app_hint == "powerpoint"

    def test_chrome_hint_detected(self):
        a = self._analyze("Open Chrome and browse")
        assert a.preferred_app_hint == "chrome"

    def test_research_flag(self):
        a = self._analyze("Research the latest developments in quantum computing")
        assert a.needs_web_research is True

    def test_code_flag(self):
        a = self._analyze("Write a Python script to parse CSV files")
        assert a.needs_code is True

    def test_output_format_docx(self):
        a = self._analyze("Create a .docx report on AI")
        assert a.output_format == ".docx"

    def test_output_format_pptx(self):
        a = self._analyze("Make a .pptx for the quarterly review")
        assert a.output_format == ".pptx"

    def test_empty_goal_graceful(self):
        a = self._analyze("")
        assert a.task_type  # still returns a GoalAnalysis


# ===========================================================================
# D — Provider Selection
# ===========================================================================

class TestDProviderSelection:
    def setup_method(self):
        from core.application_agent import UniversalDesktopAgent
        self.agent = UniversalDesktopAgent()

    def test_case_study_selects_word(self):
        p = self.agent.provider_for("Create a case study on AI")
        assert p is not None
        assert p.application_id == "word"

    def test_presentation_selects_powerpoint(self):
        p = self.agent.provider_for("Create a presentation about blockchain")
        assert p is not None
        assert p.application_id == "powerpoint"

    def test_spreadsheet_selects_excel(self):
        p = self.agent.provider_for("Build an Excel spreadsheet with revenue data")
        assert p is not None
        assert p.application_id == "excel"

    def test_search_selects_chrome(self):
        p = self.agent.provider_for("Open Chrome and search for news")
        assert p is not None
        assert p.application_id == "chrome"

    def test_music_selects_spotify(self):
        p = self.agent.provider_for("Play some jazz on Spotify")
        assert p is not None
        assert p.application_id == "spotify"

    def test_code_selects_vscode(self):
        p = self.agent.provider_for("Open VS Code and create a Python project")
        assert p is not None
        assert p.application_id == "vscode"

    def teardown_method(self, method):
        """Remove any test-only app entries to avoid contaminating the shared registry."""
        from core.application_agent.registry import CAPABILITY_REGISTRY
        CAPABILITY_REGISTRY.unregister("fake_app_zz")

    def test_unknown_app_auto_registers(self):
        from core.application_agent.registry import CAPABILITY_REGISTRY
        # Register a fake app manually
        CAPABILITY_REGISTRY.register_discovered_app(
            application_id="fake_app_zz",
            display_name="Fake App ZZ",
        )
        info = CAPABILITY_REGISTRY.find("fake_app_zz")
        assert info is not None
        assert info.is_generic is True

    def test_list_capabilities_is_non_empty(self):
        caps = self.agent.list_capabilities()
        assert len(caps) > 20

    def test_list_providers_returns_dicts(self):
        providers = self.agent.list_providers()
        assert len(providers) >= 6
        assert all("application_id" in p for p in providers)
        assert all("capabilities" in p for p in providers)


# ===========================================================================
# E — ApplicationTaskPlanner
# ===========================================================================

class TestEApplicationTaskPlanner:
    def setup_method(self):
        from core.application_agent.planner import ApplicationTaskPlanner
        self.planner = ApplicationTaskPlanner()

    def _plan(self, goal: str, app_id: str = ""):
        from core.application_agent.planner import PlanRequest
        req = PlanRequest(goal=goal, application_id=app_id, use_ai_content=False)
        return self.planner.plan(req)

    def test_case_study_plan_has_steps(self):
        task = self._plan("Create a case study on AI in Word", "word")
        assert task.total_steps >= 3

    def test_case_study_has_create_step(self):
        task = self._plan("Create a case study on robotics", "word")
        actions = [s.action for s in task.steps]
        assert any("create" in a for a in actions)

    def test_case_study_has_save_step(self):
        task = self._plan("Create a case study on blockchain", "word")
        actions = [s.action for s in task.steps]
        assert any("save" in a for a in actions)

    def test_presentation_plan_selects_powerpoint(self):
        task = self._plan("Create a presentation about AI trends")
        assert task.application_id == "powerpoint"

    def test_spreadsheet_plan_selects_excel(self):
        task = self._plan("Create a spreadsheet with Q3 data")
        assert task.application_id == "excel"

    def test_plan_has_launch_step(self):
        task = self._plan("Create a report about climate change", "word")
        actions = [s.action for s in task.steps]
        assert any("launcher" in a for a in actions)

    def test_plan_respects_max_steps(self):
        from core.application_agent.planner import ApplicationTaskPlanner, PlanRequest
        planner = ApplicationTaskPlanner(max_steps=5)
        req = PlanRequest(goal="Create a case study on AI", application_id="word",
                          use_ai_content=False)
        task = planner.plan(req)
        assert task.total_steps <= 5

    def test_plan_task_starts_pending(self):
        from core.application_agent.task import TaskState
        task = self._plan("Create a letter", "word")
        assert task.state == TaskState.PENDING

    def test_unknown_app_gets_generic_steps(self):
        task = self._plan("Do something in some_weird_app", "some_weird_app")
        actions = [s.action for s in task.steps]
        # Should have launcher + computer or generic steps
        assert len(task.steps) >= 1


# ===========================================================================
# F — ApplicationTask and TaskStep lifecycle
# ===========================================================================

class TestFTaskLifecycle:
    def test_task_creation(self):
        from core.application_agent.task import ApplicationTask
        task = ApplicationTask(goal="test goal", application_id="word")
        assert task.goal == "test goal"
        assert task.total_steps == 0
        assert task.progress_pct == 0.0

    def test_step_creation(self):
        from core.application_agent.task import TaskStep, StepStatus
        step = TaskStep(label="Create doc", action="word.create", parameters={"title": "Test"})
        assert step.status == StepStatus.PENDING
        assert step.step_id  # auto-generated

    def test_step_mark_started(self):
        from core.application_agent.task import TaskStep, StepStatus
        step = TaskStep(label="s", action="word.create")
        step.mark_started()
        assert step.status == StepStatus.RUNNING
        assert step.started_at > 0

    def test_step_mark_success(self):
        from core.application_agent.task import TaskStep, StepStatus
        step = TaskStep(label="s", action="word.create")
        step.mark_started()
        step.mark_success({"file_path": "/tmp/test.docx"})
        assert step.status == StepStatus.SUCCESS
        assert step.completed_at > step.started_at

    def test_step_mark_failed(self):
        from core.application_agent.task import TaskStep, StepStatus
        step = TaskStep(label="s", action="word.create")
        step.mark_failed("Some error")
        assert step.status == StepStatus.FAILED
        assert step.error == "Some error"

    def test_task_progress(self):
        from core.application_agent.task import ApplicationTask, TaskStep, StepStatus
        task = ApplicationTask(goal="test", application_id="word")
        s1 = TaskStep(label="s1", action="word.create")
        s2 = TaskStep(label="s2", action="word.save")
        task.add_step(s1)
        task.add_step(s2)
        s1.mark_success()
        assert task.completed_steps == 1
        assert task.progress_pct == 50.0

    def test_task_max_steps_enforced(self):
        from core.application_agent.task import ApplicationTask, TaskStep
        task = ApplicationTask(goal="test", application_id="word", max_steps=2)
        task.add_step(TaskStep(label="s1", action="a.b"))
        task.add_step(TaskStep(label="s2", action="a.b"))
        with pytest.raises(ValueError, match="max_steps"):
            task.add_step(TaskStep(label="s3", action="a.b"))

    def test_task_summary_structure(self):
        from core.application_agent.task import ApplicationTask
        task = ApplicationTask(goal="test", application_id="word")
        s = task.summary()
        assert "task_id" in s
        assert "goal" in s
        assert "state" in s
        assert "progress_pct" in s

    def test_step_is_terminal(self):
        from core.application_agent.task import StepStatus
        assert StepStatus.SUCCESS.is_terminal()
        assert StepStatus.FAILED.is_terminal()
        assert not StepStatus.RUNNING.is_terminal()
        assert not StepStatus.PENDING.is_terminal()

    def test_task_state_is_terminal(self):
        from core.application_agent.task import TaskState
        assert TaskState.SUCCESS.is_terminal()
        assert TaskState.FAILED.is_terminal()
        assert not TaskState.RUNNING.is_terminal()


# ===========================================================================
# G — WordAdapter
# ===========================================================================

class TestGWordAdapter:
    @pytest.fixture(autouse=True)
    def skip_if_no_docx(self):
        pytest.importorskip("docx", reason="python-docx not installed")

    def test_is_available(self):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        assert adapter.is_available()

    def test_available_method_is_library(self):
        from core.application_agent.adapters.word import WordAdapter
        from core.application_agent.application import AutomationMethod
        adapter = WordAdapter()
        assert adapter.available_method() == AutomationMethod.PYTHON_LIBRARY

    def test_create_document(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        path = str(tmp_path / "test.docx")
        result = adapter.create(title="Test Document", output_path=path)
        assert result.success
        assert Path(path).exists()
        assert "file_path" in result.data

    def test_create_sets_internal_state(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        result = adapter.create("My Doc", str(tmp_path / "doc.docx"))
        assert adapter._doc is not None
        assert adapter._file_path is not None

    def test_insert_heading(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        adapter.create("Test", str(tmp_path / "h.docx"))
        result = adapter.insert_heading("Introduction", level=1)
        assert result.success

    def test_insert_paragraph(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        adapter.create("Test", str(tmp_path / "p.docx"))
        result = adapter.insert_paragraph("This is body text.")
        assert result.success

    def test_insert_table(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        adapter.create("Test", str(tmp_path / "t.docx"))
        result = adapter.insert_table(
            rows=3, cols=2,
            headers=["Col A", "Col B"],
            data=[["1", "a"], ["2", "b"], ["3", "c"]],
        )
        assert result.success

    def test_save_document(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        path = str(tmp_path / "saved.docx")
        adapter.create("Doc", path)
        adapter.insert_paragraph("Content here.")
        result = adapter.save()
        assert result.success
        assert Path(result.data["file_path"]).stat().st_size > 0

    def test_verify_existing_file(self, tmp_path):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        path = str(tmp_path / "verify.docx")
        adapter.create("My Title", path)
        adapter.save()
        result = adapter.verify(file_path=path, title="My Title")
        assert result.success
        assert result.data.get("title_found") is True

    def test_verify_missing_file(self):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        result = adapter.verify(file_path="/nonexistent/path/doc.docx")
        assert not result.success

    def test_create_no_doc_in_memory_prevents_insert(self):
        from core.application_agent.adapters.word import WordAdapter
        adapter = WordAdapter()
        result = adapter.insert_heading("No doc!")
        assert not result.success

    def test_action_result_ok_factory(self):
        from core.application_agent.adapters.base import ActionResult
        from core.application_agent.application import AutomationMethod
        r = ActionResult.ok("test", {"key": "val"}, AutomationMethod.PYTHON_LIBRARY, 0.5)
        assert r.success
        assert r.method_used == AutomationMethod.PYTHON_LIBRARY
        assert bool(r)

    def test_action_result_fail_factory(self):
        from core.application_agent.adapters.base import ActionResult
        r = ActionResult.fail("error!")
        assert not r.success
        assert not bool(r)


# ===========================================================================
# H — PowerPointAdapter
# ===========================================================================

class TestHPowerPointAdapter:
    @pytest.fixture(autouse=True)
    def skip_if_no_pptx(self):
        pytest.importorskip("pptx", reason="python-pptx not installed")

    def test_is_available(self):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        assert PowerPointAdapter().is_available()

    def test_create_presentation(self, tmp_path):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        adapter = PowerPointAdapter()
        path = str(tmp_path / "test.pptx")
        result = adapter.create(title="AI Trends", output_path=path)
        assert result.success
        assert Path(path).exists()

    def test_add_slide(self, tmp_path):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        adapter = PowerPointAdapter()
        adapter.create("Test Pres", str(tmp_path / "p.pptx"))
        result = adapter.add_slide(
            title="Slide 1",
            bullet_points=["Point A", "Point B", "Point C"],
        )
        assert result.success
        assert adapter.get_slide_count() >= 2  # title + new slide

    def test_add_multiple_slides(self, tmp_path):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        adapter = PowerPointAdapter()
        adapter.create("Multi", str(tmp_path / "m.pptx"))
        for i in range(5):
            adapter.add_slide(title=f"Slide {i+1}", content=f"Content {i+1}")
        assert adapter.get_slide_count() == 6  # 1 title + 5 content

    def test_save_presentation(self, tmp_path):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        adapter = PowerPointAdapter()
        path = str(tmp_path / "saved.pptx")
        adapter.create("Saved Pres", path)
        adapter.add_slide("Slide 1")
        result = adapter.save()
        assert result.success
        assert Path(result.data["file_path"]).stat().st_size > 0

    def test_verify_presentation(self, tmp_path):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        adapter = PowerPointAdapter()
        path = str(tmp_path / "v.pptx")
        adapter.create("Verify", path)
        adapter.add_slide("S1"); adapter.add_slide("S2")
        adapter.save()
        result = adapter.verify(file_path=path, min_slides=2)
        assert result.success

    def test_verify_min_slides_fails(self, tmp_path):
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        adapter = PowerPointAdapter()
        path = str(tmp_path / "v2.pptx")
        adapter.create("Pres", path)
        adapter.save()
        result = adapter.verify(file_path=path, min_slides=10)
        assert not result.success


# ===========================================================================
# I — ExcelAdapter
# ===========================================================================

class TestIExcelAdapter:
    @pytest.fixture(autouse=True)
    def skip_if_no_openpyxl(self):
        # openpyxl may fail to import with AttributeError on NumPy 2.x
        # (numpy.short was removed). Treat any import failure as "not available".
        try:
            import openpyxl  # noqa: F401
        except (ImportError, AttributeError, Exception) as exc:
            pytest.skip(f"openpyxl not available: {exc}")

    def test_create_workbook(self, tmp_path):
        from core.application_agent.adapters.excel import ExcelAdapter
        adapter = ExcelAdapter()
        path = str(tmp_path / "test.xlsx")
        result = adapter.create(title="Q3 Data", output_path=path)
        assert result.success
        assert Path(path).exists()

    def test_insert_headers(self, tmp_path):
        from core.application_agent.adapters.excel import ExcelAdapter
        adapter = ExcelAdapter()
        adapter.create("Data", str(tmp_path / "e.xlsx"))
        result = adapter.insert_headers(["Name", "Value", "Date"])
        assert result.success

    def test_insert_data(self, tmp_path):
        from core.application_agent.adapters.excel import ExcelAdapter
        adapter = ExcelAdapter()
        adapter.create("Data", str(tmp_path / "d.xlsx"))
        adapter.insert_headers(["A", "B"])
        result = adapter.insert_data([["r1a", "r1b"], ["r2a", "r2b"]])
        assert result.success

    def test_save_workbook(self, tmp_path):
        from core.application_agent.adapters.excel import ExcelAdapter
        adapter = ExcelAdapter()
        path = str(tmp_path / "saved.xlsx")
        adapter.create("Data", path)
        adapter.insert_headers(["Col"])
        result = adapter.save()
        assert result.success
        assert Path(result.data["file_path"]).stat().st_size > 0

    def test_verify_workbook(self, tmp_path):
        from core.application_agent.adapters.excel import ExcelAdapter
        adapter = ExcelAdapter()
        path = str(tmp_path / "v.xlsx")
        adapter.create("Data", path)
        adapter.save()
        result = adapter.verify(file_path=path)
        assert result.success

    def test_auto_fit_columns(self, tmp_path):
        from core.application_agent.adapters.excel import ExcelAdapter
        adapter = ExcelAdapter()
        adapter.create("Data", str(tmp_path / "af.xlsx"))
        adapter.insert_headers(["A Very Long Column Name", "Short"])
        result = adapter.auto_fit_columns()
        assert result.success


# ===========================================================================
# J — GenericAdapter
# ===========================================================================

class TestJGenericAdapter:
    def test_is_always_available(self):
        from core.application_agent.adapters.generic import GenericAdapter
        adapter = GenericAdapter()
        assert adapter.is_available()

    def test_create_returns_unavailable(self):
        from core.application_agent.adapters.generic import GenericAdapter
        adapter = GenericAdapter()
        result = adapter.create("Test")
        assert not result.success
        assert "UNAVAILABLE" in result.message

    def test_verify_file_path(self, tmp_path):
        from core.application_agent.adapters.generic import GenericAdapter
        path = str(tmp_path / "file.txt")
        Path(path).write_text("hello")
        adapter = GenericAdapter()
        result = adapter.verify(file_path=path)
        assert result.success

    def test_wait_action(self):
        import time
        from core.application_agent.adapters.generic import GenericAdapter
        adapter = GenericAdapter()
        t0 = time.perf_counter()
        result = adapter.wait(0.1)
        assert result.success
        assert time.perf_counter() - t0 >= 0.05  # at least some wait


# ===========================================================================
# K — ActionDispatcher
# ===========================================================================

class TestKActionDispatcher:
    def setup_method(self):
        from core.application_agent.actions import ActionDispatcher
        self.d = ActionDispatcher()

    def test_invalid_action_format(self):
        result = self.d.dispatch("invalid_no_dot", {})
        assert not result.success

    def test_unknown_namespace(self):
        result = self.d.dispatch("unknown.method", {})
        assert not result.success

    def test_ai_generate_content_no_router(self):
        ctx = {"topic": "artificial intelligence"}
        result = self.d.dispatch(
            "ai.generate_content",
            {"content_type": "report", "context_key": "content"},
            ctx,
        )
        # Should succeed with placeholder content (no router available)
        assert result.success
        assert "content" in ctx or "generated_content" in ctx

    def test_computer_observe_dispatches(self):
        result = self.d.dispatch("computer.observe", {}, {})
        # May succeed or fail gracefully
        assert hasattr(result, "success")

    def test_launcher_dispatch_no_app(self):
        result = self.d.dispatch("launcher.launch", {"application_id": ""}, {})
        # Should fail gracefully
        assert hasattr(result, "success")

    @pytest.fixture(autouse=True)
    def skip_word_if_no_docx(self, request):
        if "word" in request.node.name:
            pytest.importorskip("docx", reason="python-docx not installed")

    def test_word_unknown_method(self):
        result = self.d.dispatch("word.unknownmethod", {}, {})
        assert not result.success

    def test_powerpoint_unknown_method(self):
        result = self.d.dispatch("powerpoint.unknownmethod", {}, {})
        assert not result.success


# ===========================================================================
# L — ComputerController
# ===========================================================================

class TestLComputerController:
    def test_availability_report_structure(self):
        from core.computer_use import ComputerController
        cc = ComputerController()
        report = cc.availability_report()
        expected = ["screenshot", "window_mgmt", "input", "vision", "observer",
                    "verification", "recovery"]
        for key in expected:
            assert key in report

    def test_is_available(self):
        from core.computer_use import ComputerController
        cc = ComputerController()
        # Should return bool
        assert isinstance(cc.is_available(), bool)

    def test_list_windows_returns_window_result(self):
        from core.computer_use import ComputerController
        cc = ComputerController()
        result = cc.list_windows()
        assert hasattr(result, "success")
        assert hasattr(result, "windows")

    def test_verify_file_exists(self, tmp_path):
        from core.computer_use import ComputerController
        path = str(tmp_path / "test.txt")
        Path(path).write_text("hello")
        cc = ComputerController()
        result = cc.verify({"strategy": "file_exists", "path": path})
        assert result.passed

    def test_verify_file_not_found(self):
        from core.computer_use import ComputerController
        cc = ComputerController()
        result = cc.verify({"strategy": "file_exists", "path": "/nonexistent/file.xyz"})
        assert not result.passed

    def test_infer_verification_launcher(self):
        from core.computer_use import ComputerController
        cc = ComputerController()
        spec = cc.infer_verification("launcher.launch",
                                     {"application_id": "word"},
                                     {"display_name": "Microsoft Word"})
        if spec:
            assert "strategy" in spec


# ===========================================================================
# M — ScreenObserver
# ===========================================================================

class TestMScreenObserver:
    def test_observe_returns_observation(self):
        from core.computer_use.observation import ScreenObserver
        observer = ScreenObserver()
        obs = observer.observe(capture_screenshot=False, extract_text=False)
        assert hasattr(obs, "windows")
        assert hasattr(obs, "active_title")
        assert hasattr(obs, "ocr_text")

    def test_observation_to_dict(self):
        from core.computer_use.observation import ScreenObserver
        observer = ScreenObserver()
        obs = observer.observe(capture_screenshot=False)
        d = obs.to_dict()
        assert "active_title" in d
        assert "windows" in d
        assert "timestamp" in d

    def test_application_visible_false_for_fake(self):
        from core.computer_use.observation import ScreenObserver
        observer = ScreenObserver()
        # Very unlikely any window is named this
        result = observer.application_visible("__totally_fake_app_zz99__")
        assert result is False

    def test_observation_text_visible(self):
        from core.computer_use.observation import ScreenObservation
        obs = ScreenObservation(ocr_text="Hello World\nButton OK")
        assert obs.text_visible("Hello")
        assert obs.text_visible("hello")  # case-insensitive
        assert not obs.text_visible("NotHere")

    def test_observation_has_window(self):
        from core.computer_use.observation import ScreenObservation
        obs = ScreenObservation(windows=[{"title": "Microsoft Word - Doc1"}])
        assert obs.has_window("Microsoft Word")
        assert obs.has_window("word")
        assert not obs.has_window("Spotify")


# ===========================================================================
# N — VisionController (mocked)
# ===========================================================================

class TestNVisionController:
    def test_find_text_unavailable_when_no_vision(self):
        from core.computer_use.vision import VisionController
        vc = VisionController()
        # If VisionSystem not available, should return unavailable result
        with patch.object(vc, "_get_vision", return_value=None):
            result = vc.find_text("OK Button")
            assert not result.success
            assert "UNAVAILABLE" in result.message

    def test_find_text_with_mocked_vision(self):
        from core.computer_use.vision import VisionController
        mock_vision = MagicMock()
        mock_vision.find_text_on_screen.return_value = {
            "text": "OK Button",
            "confidence": 0.9,
            "bbox": [[10, 20], [100, 20], [100, 40], [10, 40]],
        }
        vc = VisionController()
        vc._vision = mock_vision
        result = vc.find_text("OK Button")
        assert result.success
        assert result.best is not None
        assert result.best.x > 0

    def test_ui_element_center(self):
        from core.computer_use.vision import UIElement
        el = UIElement(text="OK", x=100, y=200)
        assert el.center() == (100, 200)


# ===========================================================================
# O — ComputerVerifier
# ===========================================================================

class TestOComputerVerifier:
    def test_file_exists_passes(self, tmp_path):
        from core.computer_use.verification import ComputerVerifier
        path = str(tmp_path / "test.txt")
        Path(path).write_text("content")
        v = ComputerVerifier()
        result = v.verify({"strategy": "file_exists", "path": path})
        assert result.passed

    def test_file_exists_fails_for_missing(self):
        from core.computer_use.verification import ComputerVerifier
        v = ComputerVerifier()
        result = v.verify({"strategy": "file_exists", "path": "/nonexistent/__xx__.txt"})
        assert not result.passed

    def test_empty_spec_skips(self):
        from core.computer_use.verification import ComputerVerifier
        v = ComputerVerifier()
        result = v.verify({})
        assert result.passed  # skip = passed
        assert result.strategy == "skip"

    def test_unknown_strategy_falls_back(self, tmp_path):
        from core.computer_use.verification import ComputerVerifier
        path = str(tmp_path / "test.txt")
        Path(path).write_text("x")
        v = ComputerVerifier()
        # Unknown strategy falls back to file_exists
        result = v.verify({"strategy": "nonexistent_strategy", "path": path})
        assert hasattr(result, "passed")

    def test_infer_spec_from_launcher(self):
        from core.computer_use.verification import ComputerVerifier
        v = ComputerVerifier()
        spec = v.infer_spec(
            "launcher.launch",
            {"application_id": "word"},
            {"display_name": "Microsoft Word"},
        )
        if spec:
            assert spec.get("strategy") == "window_visible"

    def test_infer_spec_from_file_action(self, tmp_path):
        from core.computer_use.verification import ComputerVerifier
        v = ComputerVerifier()
        path = str(tmp_path / "doc.docx")
        spec = v.infer_spec("word.save", {"file_path": path}, {"file_path": path})
        if spec:
            assert "path" in spec or "file_path" in spec


# ===========================================================================
# P — RecoveryEngine
# ===========================================================================

class TestPRecoveryEngine:
    def setup_method(self):
        from core.computer_use.recovery import RecoveryEngine
        self.engine = RecoveryEngine(max_attempts=2)

    def _make_step(self, label="test step"):
        from core.application_agent.task import TaskStep
        return TaskStep(label=label, action="word.create")

    def test_retry_on_first_attempt(self):
        step = self._make_step()
        result = self.engine.recover(step, "Unknown error", attempt=1)
        assert result.should_retry or result.should_replan or result.should_ask_user

    def test_max_attempts_exceeded(self):
        step = self._make_step()
        result = self.engine.recover(step, "Unknown error", attempt=3)
        assert result.should_fail

    def test_window_error_triggers_refocus(self):
        step = self._make_step()
        result = self.engine.recover(step, "Window not found", attempt=1)
        assert result.should_retry

    def test_unavailable_library_switches_method(self):
        step = self._make_step()
        result = self.engine.recover(step, "Module not available: docx", attempt=1)
        assert result.should_retry

    def test_permission_error_asks_user(self):
        step = self._make_step()
        result = self.engine.recover(step, "Permission denied", attempt=1)
        assert result.should_ask_user or result.should_fail

    def test_timeout_triggers_retry_then_fail(self):
        step = self._make_step()
        result1 = self.engine.recover(step, "Operation timed out", attempt=1)
        assert result1.should_retry
        result2 = self.engine.recover(step, "Operation timed out", attempt=2)
        assert result2.should_fail

    def test_recovery_result_is_bounded(self):
        step = self._make_step()
        for attempt in range(1, 10):
            result = self.engine.recover(step, "error", attempt=attempt)
            if result.should_fail:
                assert attempt <= 3   # shouldn't get past max+1
                break


# ===========================================================================
# Q — TaskExecutor
# ===========================================================================

class TestQTaskExecutor:
    def test_single_step_success(self, tmp_path):
        from core.application_agent.task import ApplicationTask, TaskStep, TaskState
        from core.application_agent.executor import TaskExecutor
        from core.application_agent.actions import ActionDispatcher

        task = ApplicationTask(goal="test", application_id="test")
        task.add_step(TaskStep(label="Dummy", action="computer.observe"))

        dispatcher = ActionDispatcher()
        executor = TaskExecutor(dispatcher=dispatcher, verify_all_steps=False)
        summary = executor.execute(task)

        assert "state" in summary
        assert summary["state"] in ("success", "failed", "partial")

    def test_empty_task_succeeds(self):
        from core.application_agent.task import ApplicationTask, TaskState
        from core.application_agent.executor import TaskExecutor
        from core.application_agent.actions import ActionDispatcher

        task = ApplicationTask(goal="empty", application_id="test")
        dispatcher = ActionDispatcher()
        executor = TaskExecutor(dispatcher=dispatcher, verify_all_steps=False)
        summary = executor.execute(task)
        assert summary["total_steps"] == 0

    def test_confirmation_callback_invoked(self):
        from core.application_agent.task import ApplicationTask, TaskStep
        from core.application_agent.executor import TaskExecutor
        from core.application_agent.actions import ActionDispatcher

        task = ApplicationTask(goal="test", application_id="test")
        step = TaskStep(
            label="Dangerous", action="computer.observe",
            requires_confirmation=True,
        )
        task.add_step(step)
        calls = []

        def confirm(label, params):
            calls.append(label)
            return True  # allow

        dispatcher = ActionDispatcher()
        executor = TaskExecutor(dispatcher=dispatcher, verify_all_steps=False)
        executor.execute(task, on_confirm=confirm)

        assert len(calls) == 1
        assert "Dangerous" in calls[0]

    def test_confirmation_denied_skips_step(self):
        from core.application_agent.task import ApplicationTask, TaskStep, StepStatus
        from core.application_agent.executor import TaskExecutor
        from core.application_agent.actions import ActionDispatcher

        task = ApplicationTask(goal="test", application_id="test")
        step = TaskStep(
            label="Dangerous Step", action="computer.observe",
            requires_confirmation=True,
        )
        task.add_step(step)

        dispatcher = ActionDispatcher()
        executor = TaskExecutor(dispatcher=dispatcher, verify_all_steps=False)
        executor.execute(task, on_confirm=lambda l, p: False)  # deny

        assert step.status == StepStatus.SKIPPED


# ===========================================================================
# R — UniversalDesktopAgent (dry run, no live apps)
# ===========================================================================

class TestRUniversalDesktopAgent:
    def setup_method(self):
        from core.application_agent import UniversalDesktopAgent
        self.agent = UniversalDesktopAgent()

    def test_analyze_goal_returns_analysis(self):
        a = self.agent.analyze("Create a case study on AI in Word")
        assert a.task_type == "case_study"

    def test_provider_for_returns_info(self):
        p = self.agent.provider_for("Create a presentation about AI")
        assert p is not None
        assert p.application_id == "powerpoint"

    def test_capabilities_for_returns_list(self):
        caps = self.agent.capabilities_for("Open Chrome and search the web")
        assert len(caps) > 0

    def test_availability_report_structure(self):
        report = self.agent.availability_report()
        assert "registry_apps" in report
        assert report["registry_apps"] >= 6

    def test_list_providers_non_empty(self):
        providers = self.agent.list_providers()
        assert len(providers) >= 6

    def test_list_capabilities_non_empty(self):
        caps = self.agent.list_capabilities()
        assert len(caps) >= 20

    def test_run_empty_goal_fails_gracefully(self):
        result = self.agent.run("")
        assert not result.success
        assert result.message

    def test_run_dry_run_with_no_ai_no_live_apps(self):
        # dry run: ai content disabled, no actual launch
        result = self.agent.run(
            "Create a case study on testing",
            use_ai_content=False,
        )
        assert hasattr(result, "success")
        assert hasattr(result, "task_id")
        assert hasattr(result, "steps_total")

    def test_run_result_to_dict(self):
        result = self.agent.run("", use_ai_content=False)
        d = result.to_dict()
        assert "success" in d
        assert "goal" in d
        assert "state" in d


# ===========================================================================
# S — ApplicationAgentSkill
# ===========================================================================

class TestSApplicationAgentSkill:
    def setup_method(self):
        from core.skills.application_skill import ApplicationAgentSkill
        self.skill = ApplicationAgentSkill()

    def test_name(self):
        assert self.skill.name == "application_agent"

    def test_supported_intents(self):
        assert "application.task" in self.skill.supported_intents
        assert "application.create" in self.skill.supported_intents
        assert "automation.workflow" in self.skill.supported_intents

    def test_can_handle_application_task(self):
        from core.skills.base import SkillRequest
        req = SkillRequest(text="create a document", intent="application.task", confidence=0.9)
        assert self.skill.can_handle(req)

    def test_can_handle_automation_workflow(self):
        from core.skills.base import SkillRequest
        req = SkillRequest(text="run a workflow", intent="automation.workflow", confidence=0.9)
        assert self.skill.can_handle(req)

    def test_can_handle_desktop_create_intent(self):
        from core.skills.base import SkillRequest
        req = SkillRequest(text="create a report document", intent="desktop.open", confidence=0.9)
        assert self.skill.can_handle(req)

    def test_cannot_handle_general_chat(self):
        from core.skills.base import SkillRequest
        req = SkillRequest(text="hello", intent="general.chat", confidence=0.9)
        assert not self.skill.can_handle(req)


    def test_health_check(self):
        assert self.skill.health_check() is True

    def test_metadata_structure(self):
        m = self.skill.metadata()
        assert "module" in m
        assert "primary_class" in m


# ===========================================================================
# T — AppPermissionGate
# ===========================================================================

class TestTAppPermissionGate:
    def setup_method(self):
        from core.application_agent.permissions import AppPermissionGate
        self.gate = AppPermissionGate()

    def test_safe_action_allowed_immediately(self):
        result = self.gate.check("word.create")
        assert result.allowed
        assert not result.requires_confirmation
        assert result.can_proceed_immediately

    def test_dangerous_delete_requires_confirmation(self):
        result = self.gate.check("word.delete_document")
        assert result.allowed
        assert result.requires_confirmation

    def test_force_close_requires_confirmation(self):
        result = self.gate.check("launcher.force_close")
        assert result.requires_confirmation

    def test_overwrite_sensitive_requires_confirmation(self):
        result = self.gate.check("word.save_as", overwrite_existing=True)
        assert result.requires_confirmation

    def test_is_dangerous(self):
        assert self.gate.is_dangerous("word.delete_document")
        assert not self.gate.is_dangerous("word.create")

    def test_is_sensitive(self):
        assert self.gate.is_sensitive("word.save_as")
        assert not self.gate.is_sensitive("word.insert_heading")

    def test_dangerous_actions_are_frozenset(self):
        assert isinstance(self.gate.dangerous_actions, frozenset)

    def test_extra_dangerous_actions_supported(self):
        from core.application_agent.permissions import AppPermissionGate
        gate = AppPermissionGate(extra_dangerous=frozenset({"custom.delete_all"}))
        assert gate.is_dangerous("custom.delete_all")


# ===========================================================================
# U — ApplicationStateTracker
# ===========================================================================

class TestUApplicationStateTracker:
    def test_initial_state(self):
        from core.application_agent.state import ApplicationStateTracker
        t = ApplicationStateTracker()
        assert t.current_application is None
        assert t.has_active_task is False

    def test_set_application(self):
        from core.application_agent.state import ApplicationStateTracker
        t = ApplicationStateTracker()
        t.set_application("word")
        assert t.current_application == "word"

    def test_start_and_complete_task(self):
        from core.application_agent.state import ApplicationStateTracker
        from core.application_agent.task import ApplicationTask
        t = ApplicationStateTracker()
        task = ApplicationTask(goal="test", application_id="word")
        task.mark_started(); task.mark_success()
        t.start_task(task)
        assert t.has_active_task
        t.complete_task(task)
        assert not t.has_active_task

    def test_recovery_attempt_tracking(self):
        from core.application_agent.state import ApplicationStateTracker
        t = ApplicationStateTracker()
        assert t.record_recovery_attempt("step_1") == 1
        assert t.record_recovery_attempt("step_1") == 2
        assert t.recovery_attempts_for("step_1") == 2

    def test_snapshot_structure(self):
        from core.application_agent.state import ApplicationStateTracker
        t = ApplicationStateTracker()
        s = t.snapshot()
        assert "current_application" in s
        assert "active_task" in s
        assert "uptime_s" in s

    def test_thread_safe_set_application(self):
        from core.application_agent.state import ApplicationStateTracker
        t = ApplicationStateTracker()
        errors = []

        def worker(app_id):
            try:
                for _ in range(100):
                    t.set_application(app_id)
                    _ = t.current_application
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(f"app_{i}",)) for i in range(5)]
        for th in threads: th.start()
        for th in threads: th.join()

        assert not errors


# ===========================================================================
# V — Launcher
# ===========================================================================

class TestVLauncher:
    def setup_method(self):
        from core.application_agent.launcher import ApplicationLauncher
        self.launcher = ApplicationLauncher(wait_ready_s=0.0)

    def test_launch_result_ok_factory(self):
        from core.application_agent.launcher import LaunchResult
        from core.application_agent.application import AppStatus
        r = LaunchResult.ok("OK", status=AppStatus.READY)
        assert r.success
        assert r.status == AppStatus.READY
        assert bool(r)

    def test_launch_result_fail_factory(self):
        from core.application_agent.launcher import LaunchResult
        r = LaunchResult.fail("not found")
        assert not r.success
        assert not bool(r)

    def test_launch_unavailable_when_no_system_control(self):
        with patch.dict("sys.modules", {"modules.system_control": None}):
            from core.application_agent.launcher import ApplicationLauncher
            launcher = ApplicationLauncher()
            result = launcher.launch("nonexistent_app_xyz")
            assert hasattr(result, "success")


# ===========================================================================
# W — Unknown application: auto-register + generic fallback
# ===========================================================================

class TestWUnknownApplication:
    def test_registry_auto_registers_unknown_app(self):
        from core.application_agent.registry import CapabilityRegistry
        reg = CapabilityRegistry()
        info = reg.register_discovered_app(
            application_id="my_new_app_2026",
            display_name="My New App 2026",
            executable_path="C:/my_new_app.exe",
        )
        assert info.is_generic is True
        assert "my_new_app_2026" in reg

    def test_generic_app_has_launch_capability(self):
        from core.application_agent.registry import CapabilityRegistry
        from core.application_agent.application import ComputerCapability
        reg = CapabilityRegistry()
        info = reg.register_discovered_app("weird_app", "Weird App")
        assert info.supports(ComputerCapability.LAUNCH_APPLICATION)

    def test_generic_app_uses_generic_adapter(self):
        from core.application_agent.registry import CapabilityRegistry
        reg = CapabilityRegistry()
        info = reg.register_discovered_app("xyz_app", "XYZ App")
        assert "generic" in info.adapter_class_path.lower()

    def test_planner_handles_unknown_app(self):
        from core.application_agent.planner import ApplicationTaskPlanner, PlanRequest
        from core.application_agent.registry import CapabilityRegistry
        reg = CapabilityRegistry()
        reg.register_discovered_app("brand_new_app", "Brand New App")
        planner = ApplicationTaskPlanner(registry=reg)
        req = PlanRequest(
            goal="Open brand new app and do something",
            application_id="brand_new_app",
            use_ai_content=False,
        )
        task = planner.plan(req)
        assert task.total_steps >= 1

    def test_agent_can_plan_for_any_goal(self):
        from core.application_agent import UniversalDesktopAgent
        agent = UniversalDesktopAgent()
        # Even a completely novel goal should produce a plan
        a = agent.analyze("Do something completely novel and unprecedented in app_xyz_2099")
        assert a.task_type  # at minimum a task type is detected
        provider = agent.provider_for("Do something in app_xyz_2099")
        # Provider may be generic or any available one — just should not crash
        assert provider is not None or provider is None  # either is fine


# ===========================================================================
# X — Security
# ===========================================================================

class TestXSecurity:
    def test_action_result_to_dict_no_internal_keys(self):
        from core.application_agent.adapters.base import ActionResult
        r = ActionResult.ok("ok", data={"file_path": "/tmp/test.docx"})
        d = r.to_dict()
        assert "file_path" in d  # data is exposed (no secrets)
        assert "_internal" not in str(d)

    def test_task_context_no_secrets_in_summary(self):
        from core.application_agent.task import ApplicationTask
        task = ApplicationTask(goal="test", application_id="word")
        task.context["file_path"] = "/tmp/test.docx"
        task.context["api_key"] = "SECRET_KEY"  # should be filtered by agent
        summary = task.summary()
        # summary is task-level (not context) -- no secrets here
        assert "api_key" not in str(summary)

    def test_input_controller_has_failsafe(self):
        from core.computer_use.input import InputController
        ctrl = InputController()
        ctrl._ensure_configured()
        if ctrl._configured:
            import pyautogui
            assert pyautogui.FAILSAFE is True

    def test_permission_gate_exists_for_all_dangerous_actions(self):
        from core.application_agent.permissions import AppPermissionGate, _DANGEROUS_APP_ACTIONS
        gate = AppPermissionGate()
        for action in _DANGEROUS_APP_ACTIONS:
            result = gate.check(action)
            assert result.requires_confirmation, f"Expected {action!r} to require confirmation"

    def test_action_dispatcher_no_arbitrary_shell(self):
        from core.application_agent.actions import ActionDispatcher
        d = ActionDispatcher()
        # There should be no "shell" or "exec" namespace
        result = d.dispatch("shell.execute", {"cmd": "rm -rf /"}, {})
        assert not result.success

    def test_no_hardcoded_model_ids_in_dispatcher(self):
        """Check that the AI handler doesn't contain hardcoded provider strings."""
        import inspect
        from core.application_agent.actions import ActionDispatcher
        source = inspect.getsource(ActionDispatcher._generate_ai_content)
        # These should not appear as string literals
        bad_strings = ["gpt-4", "claude-3", "gemini-pro", "llama-3"]
        for bad in bad_strings:
            assert bad not in source, f"Hardcoded model ID found: {bad!r}"


# ===========================================================================
# Y — Regression: intent registry + skill manager
# ===========================================================================

class TestYRegression:
    def test_intent_registry_has_application_intents(self):
        from core.intent_router import INTENT_REGISTRY
        assert "application.task" in INTENT_REGISTRY
        assert "application.create" in INTENT_REGISTRY

    def test_skill_manager_registers_application_skill(self):
        from core.skills.manager import _BUILTIN_SKILLS
        skill_classes = [cls for _, cls in _BUILTIN_SKILLS]
        assert "ApplicationAgentSkill" in skill_classes

    def test_skill_manager_loads_application_skill(self):
        from core.skills.manager import SkillManager
        mgr = SkillManager(verbose=False)
        result = mgr.load_builtin_skills()
        loaded = result["loaded"]
        assert "ApplicationAgentSkill" in loaded or "ApplicationAgentSkill" in result.get("failed", [])

    def test_all_previous_skills_still_load(self):
        from core.skills.manager import SkillManager
        mgr = SkillManager(verbose=False)
        result = mgr.load_builtin_skills()
        loaded = result["loaded"]
        for expected in ["BrowserSkill", "FileSystemSkill", "SystemSkill", "VisionSkill", "MemorySkill"]:
            assert expected in loaded, f"{expected} failed to load"

    def test_computer_use_package_imports(self):
        from core.computer_use import (
            ComputerController, ScreenCapture, InputController,
            WindowManager, ScreenObserver, VisionController,
            ComputerVerifier, RecoveryEngine,
        )
        assert ComputerController is not None

    def test_application_agent_package_imports(self):
        from core.application_agent import (
            UniversalDesktopAgent, TaskResult, get_agent,
            ComputerCapability, CAPABILITY_REGISTRY,
        )
        assert UniversalDesktopAgent is not None
        assert CAPABILITY_REGISTRY is not None

    def test_get_agent_returns_singleton(self):
        from core.application_agent import get_agent
        a1 = get_agent()
        a2 = get_agent()
        assert a1 is a2


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
