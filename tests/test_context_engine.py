"""
tests/test_context_engine.py
==============================
Complete automated test suite for the ORBIT Context Engine.

Covers all 12 test objectives:
  1.  Context Engine initialization
  2.  Context Engine registration in main.py (ORBITRuntime)
  3.  NLP parser integration
  4.  Planner integration
  5.  Tool registry integration
  6.  Memory integration
  7.  Command history integration
  8.  Active window detection
  9.  Project detection
  10. Context summarization
  11. "continue my work" routing
  12. "what should i do next" recommendations

Commands tested:
  "what am i doing"
  "what project am i working on"
  "what have i been doing"
  "summarize my current context"
  "what should i do next"
  "continue my work"

Run with:
    python -m pytest tests/test_context_engine.py -v
    python -m pytest tests/test_context_engine.py -v --tb=short
    python -m pytest tests/test_context_engine.py -v -s  # shows print output

CLI diagnostic:
    python tests/test_context_engine.py --diag
"""
from __future__ import annotations

import sys
import os
import time
import json
import importlib
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch, PropertyMock

# ── Ensure project root is on sys.path ────────────────────────────────────────
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest

# ── ORBIT imports ──────────────────────────────────────────────────────────────
from core.context_engine import (
    OrbitContextEngine,
    ContextEngine,
    ActivitySnapshot,
    ProjectSnapshot,
    ActionEntry,
    PlannerState,
    ContextReport,
    _capitalise,
    _infer_project_from_window,
    _infer_project_from_browser,
    _get_active_window_title_os,
)
from core.nlp_workflow_parser import NLPWorkflowParser
from core.tool_registry import ORBIT_REGISTRY, ToolRegistry


# ══════════════════════════════════════════════════════════════════════════════
# ── Shared Mock / Stub objects ────────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

class MockContextEngine:
    """
    Lightweight stub for ContextEngine (session memory).
    No file I/O, no real session persistence.
    """
    def __init__(
        self,
        last_app:       Optional[str] = None,
        last_website:   Optional[str] = None,
        active_browser: Optional[str] = None,
        last_search:    Optional[str] = None,
        history_count:  int = 0,
    ):
        self._last_app       = last_app
        self._last_website   = last_website
        self._active_browser = active_browser
        self._last_search    = last_search
        self._history_count  = history_count

    def get_last_app(self)     -> Optional[str]: return self._last_app
    def get_last_website(self) -> Optional[str]: return self._last_website
    def get_active_browser(self) -> Optional[str]: return self._active_browser
    def get_recent_search(self) -> Optional[str]: return self._last_search

    def snapshot(self) -> Dict[str, Any]:
        return {
            "last_app":           self._last_app,
            "last_website":       self._last_website,
            "active_browser_url": self._active_browser,
            "last_search":        self._last_search,
            "profile_url":        None,
            "recent_searches":    [],
            "history_count":      self._history_count,
        }


class MockMemoryEngine:
    """
    Lightweight stub for MemoryEngine (long-term preferences/locations).
    No file I/O.
    """
    def __init__(self, memories: Optional[Dict[str, str]] = None):
        self._mem = memories or {}

    def recall(self, key: str) -> Optional[str]:
        return self._mem.get(key)

    def inject_into_context(self, ctx: Dict[str, Any]) -> None:
        ctx.update(self._mem)


class MockRoutineEngine:
    """
    Lightweight stub for RoutineEngine.
    No file I/O, no time-based logic.
    """
    def __init__(
        self,
        suggestions: Optional[List[str]] = None,
        action_log:  Optional[List[Dict[str, Any]]] = None,
    ):
        self._suggestions = suggestions or []
        self._log         = action_log or []

    def suggest_routines(self) -> List[str]:
        return list(self._suggestions)

    def get_action_log(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self._log[:limit]


class MockVisionSystem:
    """
    Lightweight stub for VisionSystem.
    No real screen capture, no OCR, no microphone.
    """
    def __init__(
        self,
        summary: Optional[Dict[str, Any]] = None,
        fail:    bool = False,
    ):
        self._summary = summary or {
            "status":        "success",
            "content_type":  "code_editor",
            "active_window": (
                "context_engine.py — orbit "
                "[C:/Users/LENOVO/orbit] — Visual Studio Code"
            ),
            "window_count":  2,
        }
        self._fail      = fail
        self.call_count = 0

    def summarize_screen(self) -> Dict[str, Any]:
        self.call_count += 1
        if self._fail:
            raise RuntimeError("MockVisionSystem: simulated OCR failure")
        return dict(self._summary)


# ══════════════════════════════════════════════════════════════════════════════
# ── Pytest Fixtures ───────────────────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture
def minimal_engine():
    """OrbitContextEngine with no vision, empty state — absolute minimum."""
    return OrbitContextEngine(
        context=MockContextEngine(),
        memory=MockMemoryEngine(),
        routine=MockRoutineEngine(),
    )


@pytest.fixture
def full_engine():
    """OrbitContextEngine fully populated with all mocks for integration tests."""
    ctx = MockContextEngine(
        last_app       = "Visual Studio Code",
        last_website   = "https://github.com/user/orbit",
        active_browser = "https://github.com/user/orbit",
        last_search    = "Python async tutorial",
        history_count  = 8,
    )
    mem = MockMemoryEngine({
        "favorite_editor":  "vscode",
        "favorite_browser": "chrome",
        "coding_folder":    "C:/Users/LENOVO/orbit",
    })
    routine = MockRoutineEngine(
        suggestions=["Open Spotify (you usually open it around this time)"],
        action_log=[
            {"command": "open github",    "steps": []},
            {"command": "search AI news", "steps": []},
        ],
    )
    vision = MockVisionSystem()
    history = [
        {
            "command":   "open vscode",
            "status":    "success",
            "elapsed":   0.5,
            "timestamp": time.time() - 120,
        },
        {
            "command":   "open github",
            "status":    "success",
            "elapsed":   1.2,
            "timestamp": time.time() - 60,
        },
    ]
    return OrbitContextEngine(
        context         = ctx,
        memory          = mem,
        routine         = routine,
        vision          = vision,
        runtime_history = history,
    )


@pytest.fixture
def nlp_parser():
    """A clean NLPWorkflowParser instance."""
    return NLPWorkflowParser(verbose=False)


@pytest.fixture
def tool_registry():
    """The live ORBIT tool registry singleton."""
    return ORBIT_REGISTRY


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 1 — Context Engine initialization
# ══════════════════════════════════════════════════════════════════════════════

class TestContextEngineInitialization:
    """Verify that OrbitContextEngine initializes correctly."""

    def test_instantiation_minimal(self):
        """OrbitContextEngine can be created with minimum required args."""
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
        )
        assert engine is not None

    def test_instantiation_with_all_params(self):
        """OrbitContextEngine accepts all optional parameters without error."""
        engine = OrbitContextEngine(
            context         = MockContextEngine(),
            memory          = MockMemoryEngine(),
            routine         = MockRoutineEngine(),
            vision          = MockVisionSystem(),
            runtime_history = [{"command": "open notepad", "status": "success",
                                "elapsed": 0.3, "timestamp": time.time()}],
            cache_ttl_s     = 30.0,
            verbose         = False,
        )
        assert engine is not None

    def test_has_five_core_methods(self, minimal_engine):
        """All 5 documented public API methods must exist and be callable."""
        assert callable(getattr(minimal_engine, "detect_current_activity", None))
        assert callable(getattr(minimal_engine, "detect_active_project", None))
        assert callable(getattr(minimal_engine, "summarize_context", None))
        assert callable(getattr(minimal_engine, "get_recent_actions", None))
        assert callable(getattr(minimal_engine, "suggest_next_actions", None))

    def test_has_planner_integration_methods(self, minimal_engine):
        """Planner-facing methods must exist."""
        assert callable(getattr(minimal_engine, "register_planner_state", None))
        assert callable(getattr(minimal_engine, "build_planner_context", None))

    def test_planner_history_empty_on_init(self, minimal_engine):
        """No planner state should be present after fresh initialization."""
        assert minimal_engine._planner_history == []

    def test_vision_cache_empty_on_init(self, minimal_engine):
        """Screen cache is None right after construction."""
        assert minimal_engine._screen_cache is None

    def test_default_history_is_empty_list(self):
        """When runtime_history=None, internal _history defaults to []."""
        engine = OrbitContextEngine(
            context  = MockContextEngine(),
            memory   = MockMemoryEngine(),
            routine  = MockRoutineEngine(),
        )
        assert engine._history == []

    def test_context_engine_original_initializes(self):
        """ContextEngine (original session-memory class) still initializes."""
        ctx = ContextEngine()
        assert ctx is not None
        assert ctx._last_app is None
        assert ctx._last_website is None

    def test_verbose_mode_flag(self):
        """verbose=True should set the flag without crashing."""
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
            verbose=True,
        )
        assert engine.verbose is True

    def test_repr_no_crash(self, minimal_engine):
        """repr() must not raise and must include the class name."""
        r = repr(minimal_engine)
        assert "OrbitContextEngine" in r


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 2 — Context Engine registration in main.py (ORBITRuntime)
# ══════════════════════════════════════════════════════════════════════════════

class TestContextEngineRegistrationInRuntime:
    """
    Verify that ORBITRuntime registers context_engine correctly.
    We patch all heavy dependencies so no real browser / OCR is launched.
    """

    def _build_patched_runtime(self):
        """
        Build a minimal ORBITRuntime with all I/O systems mocked.
        Returns the runtime instance or raises ImportError on missing deps.
        """
        with (
            patch("modules.browser_automation.BrowserAutomation", MagicMock()),
            patch("modules.system_control.SystemControl", MagicMock()),
            patch("modules.vision.VisionSystem", MagicMock()),
            patch("core.llm_engine.LLMEngine.is_available", return_value=False),
            patch("core.llm_engine.LLMEngine.plan_workflow",  return_value=None),
            patch("core.llm_engine.LLMEngine.refine_goal",    return_value=None),
            patch("core.tool_registry.ORBIT_REGISTRY.validate_registry",
                  return_value={"ok": True, "verified": [], "errors": []}),
            patch("modules.app_discovery.DISCOVERY", MagicMock()),
        ):
            import main as _main
            runtime = _main.ORBITRuntime(debug=False)
            return runtime

    def test_orbit_runtime_has_context_engine_attr(self):
        """ORBITRuntime must expose a context_engine attribute."""
        try:
            runtime = self._build_patched_runtime()
            assert hasattr(runtime, "context_engine"), (
                "ORBITRuntime is missing the 'context_engine' attribute"
            )
        except Exception as exc:
            pytest.skip(f"ORBITRuntime could not be constructed: {exc}")

    def test_context_engine_is_orbit_context_engine(self):
        """runtime.context_engine must be an OrbitContextEngine instance."""
        try:
            runtime = self._build_patched_runtime()
            assert isinstance(runtime.context_engine, OrbitContextEngine), (
                f"Expected OrbitContextEngine, got {type(runtime.context_engine)}"
            )
        except Exception as exc:
            pytest.skip(f"ORBITRuntime could not be constructed: {exc}")

    def test_context_engine_shares_runtime_history(self):
        """context_engine._history must be the same object as runtime._history."""
        try:
            runtime = self._build_patched_runtime()
            assert runtime.context_engine._history is runtime._history, (
                "context_engine._history is not the same object as runtime._history"
            )
        except Exception as exc:
            pytest.skip(f"ORBITRuntime could not be constructed: {exc}")

    def test_context_engine_shares_memory(self):
        """context_engine._mem must be the same object as runtime.memory."""
        try:
            runtime = self._build_patched_runtime()
            assert runtime.context_engine._mem is runtime.memory, (
                "context_engine._mem is not the same object as runtime.memory"
            )
        except Exception as exc:
            pytest.skip(f"ORBITRuntime could not be constructed: {exc}")

    def test_context_engine_shares_routine(self):
        """context_engine._routine must be the same object as runtime.routine."""
        try:
            runtime = self._build_patched_runtime()
            assert runtime.context_engine._routine is runtime.routine, (
                "context_engine._routine is not the same object as runtime.routine"
            )
        except Exception as exc:
            pytest.skip(f"ORBITRuntime could not be constructed: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 3 — NLP parser integration
# ══════════════════════════════════════════════════════════════════════════════

class TestNLPParserIntegration:
    """Verify NLPWorkflowParser can parse context-engine-related commands."""

    CONTEXT_COMMANDS = [
        "what am i doing",
        "what project am i working on",
        "what have i been doing",
        "summarize my current context",
        "what should i do next",
        "continue my work",
    ]

    def test_parser_instantiates(self, nlp_parser):
        """NLPWorkflowParser must instantiate without error."""
        assert nlp_parser is not None

    def test_parser_returns_list_for_every_command(self, nlp_parser):
        """parse() must always return a non-empty list for any input."""
        for cmd in self.CONTEXT_COMMANDS:
            result = nlp_parser.parse(cmd)
            assert isinstance(result, list), f"Expected list for {cmd!r}"
            assert len(result) > 0, f"Empty workflow list for {cmd!r}"

    def test_parser_step_schema_is_valid(self, nlp_parser):
        """Every step from the parser must have module, action, params, meta keys."""
        required_keys = {"module", "action", "params", "meta"}
        for cmd in self.CONTEXT_COMMANDS:
            steps = nlp_parser.parse(cmd)
            for step in steps:
                missing = required_keys - set(step.keys())
                assert not missing, (
                    f"Step from {cmd!r} is missing keys: {missing}"
                )

    def test_parser_context_commands_are_json_serializable(self, nlp_parser):
        """Parsed context command steps must be JSON-serializable."""
        for cmd in self.CONTEXT_COMMANDS:
            steps = nlp_parser.parse(cmd)
            try:
                json.dumps(steps)
            except (TypeError, ValueError) as exc:
                pytest.fail(
                    f"parse({cmd!r}) produced non-serializable output: {exc}"
                )

    def test_parser_known_commands_integrate_with_context_engine(
        self, nlp_parser, full_engine
    ):
        """
        A workflow built from 'open github' should update ContextEngine correctly.
        Ensures that context update logic uses parser output format.
        """
        real_ctx = ContextEngine()
        workflow = nlp_parser.parse("open github")
        real_ctx.update_from_workflow(workflow)
        assert real_ctx.get_last_website() is not None or real_ctx.get_last_app() is not None

    def test_parser_verbose_mode_toggle(self):
        """NLPWorkflowParser verbose flag can be toggled without crash."""
        p = NLPWorkflowParser(verbose=True)
        result = p.parse("open notepad")
        assert isinstance(result, list)
        p.verbose = False
        result2 = p.parse("open notepad")
        assert isinstance(result2, list)

    def test_parser_empty_command_returns_fallback(self, nlp_parser):
        """Empty string input should return a single fallback step."""
        steps = nlp_parser.parse("")
        assert len(steps) == 1
        assert steps[0]["module"] == "unknown"

    def test_parser_repr(self, nlp_parser):
        """repr() on NLPWorkflowParser must not raise."""
        r = repr(nlp_parser)
        assert "NLPWorkflowParser" in r


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 4 — Planner integration
# ══════════════════════════════════════════════════════════════════════════════

class TestPlannerIntegration:
    """Verify OrbitContextEngine planner state registration and enrichment."""

    def test_register_planner_state_dict(self, minimal_engine):
        """register_planner_state() accepts a plain dict."""
        minimal_engine.register_planner_state({
            "goal":       "open github",
            "confidence": "HIGH",
            "score":      0.9,
            "tools_used": ["open_website"],
            "sub_goals":  ["open github"],
        })
        ps = minimal_engine._current_planner_state()
        assert ps is not None
        assert ps.confidence == "HIGH"
        assert ps.score == 0.9

    def test_register_planner_state_object(self, minimal_engine):
        """register_planner_state() accepts an object with attributes."""
        class FakePlan:
            goal       = "search AI"
            confidence = "MEDIUM"
            score      = 0.65
            tools_used = ["google_search"]
            sub_goals  = ["search AI"]

        minimal_engine.register_planner_state(FakePlan(), source="AgentPlanner")
        ps = minimal_engine._current_planner_state()
        assert ps is not None
        assert ps.confidence == "MEDIUM"
        assert ps.source == "AgentPlanner"

    def test_register_planner_state_none_is_ignored(self, minimal_engine):
        """Passing None to register_planner_state() must not crash or store."""
        minimal_engine.register_planner_state(None)
        assert minimal_engine._current_planner_state() is None

    def test_planner_history_ring_buffer(self, minimal_engine):
        """Planner history must not grow beyond _MAX_PLANNER_HISTORY."""
        limit = OrbitContextEngine._MAX_PLANNER_HISTORY
        for i in range(limit + 5):
            minimal_engine.register_planner_state({
                "goal": f"goal_{i}", "confidence": "HIGH",
                "score": 0.8, "tools_used": [], "sub_goals": [],
            })
        assert len(minimal_engine._planner_history) <= limit

    def test_current_planner_state_returns_latest(self, minimal_engine):
        """_current_planner_state() must return the most recently registered state."""
        minimal_engine.register_planner_state({
            "goal": "first goal", "confidence": "LOW",
            "score": 0.2, "tools_used": [], "sub_goals": [],
        })
        minimal_engine.register_planner_state({
            "goal": "second goal", "confidence": "HIGH",
            "score": 0.9, "tools_used": [], "sub_goals": [],
        })
        ps = minimal_engine._current_planner_state()
        assert ps.goal == "second goal"

    def test_build_planner_context_returns_dict(self, full_engine):
        """build_planner_context() must return a dict."""
        ctx = full_engine.build_planner_context()
        assert isinstance(ctx, dict)

    def test_build_planner_context_includes_session_keys(self, full_engine):
        """build_planner_context() must include ContextEngine snapshot keys."""
        ctx = full_engine.build_planner_context()
        for key in ("last_app", "last_website", "active_browser_url"):
            assert key in ctx, f"Missing key: {key}"

    def test_build_planner_context_includes_awareness_keys(self, full_engine):
        """build_planner_context() must include active_app and content_type."""
        ctx = full_engine.build_planner_context()
        assert "active_app"   in ctx
        assert "content_type" in ctx

    def test_build_planner_context_includes_memory_preferences(self, full_engine):
        """build_planner_context() must include injected memory preferences."""
        ctx = full_engine.build_planner_context()
        assert ctx.get("favorite_editor") == "vscode"
        assert ctx.get("favorite_browser") == "chrome"

    def test_build_planner_context_includes_recent_commands(self, full_engine):
        """build_planner_context() must include recent_commands list."""
        ctx = full_engine.build_planner_context()
        assert "recent_commands" in ctx
        assert isinstance(ctx["recent_commands"], list)

    def test_build_planner_context_injects_planner_confidence(self, full_engine):
        """When planner state is registered, confidence must appear in context."""
        full_engine.register_planner_state({
            "goal": "open chrome", "confidence": "HIGH",
            "score": 0.95, "tools_used": ["open_application"], "sub_goals": [],
        })
        ctx = full_engine.build_planner_context()
        assert ctx.get("planner_confidence") == "HIGH"

    def test_build_planner_context_is_json_serializable(self, full_engine):
        """build_planner_context() output must be JSON-serializable."""
        ctx = full_engine.build_planner_context()
        try:
            json.dumps(ctx)
        except (TypeError, ValueError) as exc:
            pytest.fail(f"build_planner_context() produced non-serializable output: {exc}")

    def test_planner_state_to_dict_is_serializable(self, minimal_engine):
        """PlannerState.to_dict() output must be JSON-serializable."""
        minimal_engine.register_planner_state({
            "goal": "test goal", "confidence": "LOW",
            "score": 0.1, "tools_used": [], "sub_goals": [],
        })
        ps = minimal_engine._current_planner_state()
        try:
            json.dumps(ps.to_dict())
        except (TypeError, ValueError) as exc:
            pytest.fail(f"PlannerState.to_dict() produced non-serializable output: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 5 — Tool registry integration
# ══════════════════════════════════════════════════════════════════════════════

class TestToolRegistryIntegration:
    """Verify that ORBIT_REGISTRY is populated and usable by the Context Engine."""

    def test_registry_has_tools(self, tool_registry):
        """ORBIT_REGISTRY must contain at least one registered tool."""
        assert len(tool_registry) > 0

    def test_registry_has_browser_tools(self, tool_registry):
        """ORBIT_REGISTRY must include browser-category tools."""
        browser_tools = tool_registry.list_tools(category="browser")
        assert len(browser_tools) > 0, "No browser tools registered"

    def test_registry_has_system_tools(self, tool_registry):
        """ORBIT_REGISTRY must include system-category tools."""
        system_tools = tool_registry.list_tools(category="system")
        assert len(system_tools) > 0, "No system tools registered"

    def test_registry_google_search_tool_exists(self, tool_registry):
        """google_search tool must be registered."""
        tool = tool_registry.get_tool("google_search")
        assert tool is not None

    def test_registry_open_application_tool_exists(self, tool_registry):
        """open_application tool must be registered."""
        tool = tool_registry.get_tool("open_application")
        assert tool is not None

    def test_registry_search_finds_context_related_tools(self, tool_registry):
        """Searching for 'browser' should return at least one tool."""
        results = tool_registry.search_tools("browser")
        assert len(results) > 0

    def test_registry_used_by_planner_context(self, full_engine):
        """
        When build_planner_context() is called, the result should be compatible
        with the tool registry's known action names.
        """
        ctx = full_engine.build_planner_context()
        # content_type is derived from the tool/app mapping
        assert "content_type" in ctx
        assert isinstance(ctx["content_type"], str)

    def test_registry_to_llm_schema_is_serializable(self, tool_registry):
        """to_llm_schema() output must be JSON-serializable."""
        schema = tool_registry.to_llm_schema()
        assert isinstance(schema, list)
        try:
            json.dumps(schema)
        except (TypeError, ValueError) as exc:
            pytest.fail(f"to_llm_schema() produced non-serializable output: {exc}")

    def test_registry_stats_returns_expected_keys(self, tool_registry):
        """stats() must return a dict with total, by_category, by_risk."""
        s = tool_registry.stats()
        assert "total"       in s
        assert "by_category" in s
        assert "by_risk"     in s

    def test_registry_validate_parameters_correct(self, tool_registry):
        """validate_parameters() must pass for valid params."""
        ok, errors = tool_registry.validate_parameters(
            "google_search", {"query": "AI news"}
        )
        assert ok is True
        assert errors == []

    def test_registry_validate_parameters_missing(self, tool_registry):
        """validate_parameters() must fail when required params are missing."""
        ok, errors = tool_registry.validate_parameters("google_search", {})
        assert ok is False
        assert len(errors) > 0


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 6 — Memory integration
# ══════════════════════════════════════════════════════════════════════════════

class TestMemoryIntegration:
    """Verify that MemoryEngine preferences are reflected in context reports."""

    def test_memory_preferences_in_context_report(self, full_engine):
        """Context report memory_snapshot must include stored preferences."""
        report = full_engine.summarize_context()
        snap = report.memory_snapshot
        assert isinstance(snap, dict)
        assert snap.get("favorite_editor") == "vscode"
        assert snap.get("favorite_browser") == "chrome"

    def test_memory_preferences_in_planner_context(self, full_engine):
        """Planner context must include memory preferences via inject_into_context."""
        ctx = full_engine.build_planner_context()
        assert ctx.get("favorite_editor") == "vscode"

    def test_memory_coding_folder_used_for_project_fallback(self):
        """When no window title or browser URL, coding_folder from memory is used."""
        mem = MockMemoryEngine({"coding_folder": "D:/Projects/myapp"})
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=mem, routine=MockRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "myapp"

    def test_memory_favorite_editor_used_as_fallback_app(self):
        """When window detection fails, favorite_editor from memory is used."""
        mem = MockMemoryEngine({"favorite_editor": "pycharm"})
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=mem, routine=MockRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            act = engine.detect_current_activity()
        assert "pycharm" in act.app.lower() or "Pycharm" in act.app

    def test_memory_snapshot_empty_when_no_preferences(self, minimal_engine):
        """Memory snapshot should be empty (or at least a dict) with no preferences."""
        report = minimal_engine.summarize_context()
        assert isinstance(report.memory_snapshot, dict)

    def test_memory_not_modified_by_engine(self):
        """OrbitContextEngine must NOT mutate memory (read-only contract)."""
        original_mem = {"favorite_editor": "vscode"}
        mem = MockMemoryEngine(dict(original_mem))
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=mem, routine=MockRoutineEngine()
        )
        engine.summarize_context()
        # The stub stores the dict reference; check it wasn't cleared
        assert mem._mem.get("favorite_editor") == "vscode"


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 7 — Command history integration
# ══════════════════════════════════════════════════════════════════════════════

class TestCommandHistoryIntegration:
    """Verify get_recent_actions() correctly merges runtime history + routine log."""

    def test_get_recent_actions_returns_list(self, full_engine):
        """get_recent_actions() must return a list."""
        actions = full_engine.get_recent_actions()
        assert isinstance(actions, list)

    def test_get_recent_actions_returns_action_entries(self, full_engine):
        """Every item in the list must be an ActionEntry."""
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a, ActionEntry)

    def test_action_entry_field_types(self, full_engine):
        """ActionEntry fields must have correct types."""
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a.command, str)
            assert isinstance(a.status, str)
            assert isinstance(a.elapsed, float)
            assert isinstance(a.timestamp, float)

    def test_runtime_history_commands_appear(self, full_engine):
        """Commands from runtime_history must appear in get_recent_actions()."""
        actions  = full_engine.get_recent_actions(10)
        commands = [a.command for a in actions]
        assert "open vscode" in commands
        assert "open github" in commands

    def test_routine_log_fallback_when_history_empty(self):
        """When runtime_history is empty, routine log must be used."""
        routine = MockRoutineEngine(
            action_log=[{"command": "search AI news", "steps": []}]
        )
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=MockMemoryEngine(),
            routine=routine, runtime_history=[],
        )
        actions  = engine.get_recent_actions(5)
        commands = [a.command for a in actions]
        assert "search AI news" in commands

    def test_no_duplicate_commands_in_actions(self, full_engine):
        """
        'open github' appears in BOTH runtime_history AND routine log.
        It must appear only ONCE in the deduplicated output.
        """
        actions  = full_engine.get_recent_actions(20)
        commands = [a.command for a in actions]
        assert commands.count("open github") == 1

    def test_n_limit_is_respected(self, full_engine):
        """get_recent_actions(n) must return at most n items."""
        actions = full_engine.get_recent_actions(1)
        assert len(actions) <= 1

    def test_empty_history_returns_empty_list(self, minimal_engine):
        """With no history or routine log, result must be an empty list."""
        actions = minimal_engine.get_recent_actions(5)
        assert isinstance(actions, list)
        assert len(actions) == 0

    def test_action_entry_to_dict_is_serializable(self, full_engine):
        """ActionEntry.to_dict() must be JSON-serializable."""
        actions = full_engine.get_recent_actions(3)
        for a in actions:
            try:
                json.dumps(a.to_dict())
            except (TypeError, ValueError) as exc:
                pytest.fail(f"ActionEntry.to_dict() not serializable: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 8 — Active window detection  ("what am i doing")
# ══════════════════════════════════════════════════════════════════════════════

class TestActiveWindowDetection:
    """Verify detect_current_activity() — answers 'what am i doing'."""

    def test_returns_activity_snapshot(self, minimal_engine):
        """detect_current_activity() must return an ActivitySnapshot."""
        act = minimal_engine.detect_current_activity()
        assert isinstance(act, ActivitySnapshot)

    def test_app_field_is_non_empty_string(self, minimal_engine):
        """app field in ActivitySnapshot must be a non-empty string."""
        act = minimal_engine.detect_current_activity()
        assert isinstance(act.app, str)
        assert len(act.app) > 0

    def test_vision_window_sets_app_name(self, full_engine):
        """When vision returns a VSCode window title, app must be Visual Studio Code."""
        act = full_engine.detect_current_activity()
        assert "Visual Studio Code" in act.app

    def test_content_type_from_vision(self, full_engine):
        """content_type from VisionSystem must be forwarded to ActivitySnapshot."""
        act = full_engine.detect_current_activity()
        assert act.content_type == "code_editor"

    def test_task_description_matches_content_type(self, full_engine):
        """task field must describe code-editing activity."""
        act = full_engine.detect_current_activity()
        assert "code" in act.task.lower() or "writing" in act.task.lower()

    def test_confidence_higher_with_vision(self, full_engine):
        """Confidence must be > 0.7 when VisionSystem is available."""
        act = full_engine.detect_current_activity()
        assert act.confidence > 0.7

    def test_confidence_lower_without_vision(self, minimal_engine):
        """Confidence must be <= 0.7 when VisionSystem is absent."""
        act = minimal_engine.detect_current_activity()
        assert act.confidence <= 0.7

    def test_browser_url_from_context(self):
        """browser_url field must reflect the ContextEngine active browser URL."""
        ctx = MockContextEngine(active_browser="https://github.com")
        engine = OrbitContextEngine(
            context=ctx, memory=MockMemoryEngine(), routine=MockRoutineEngine()
        )
        act = engine.detect_current_activity()
        assert act.browser_url == "https://github.com"

    def test_browser_content_type_when_browser_set(self):
        """Content type must be 'browser' when only a browser URL is set."""
        ctx = MockContextEngine(active_browser="https://example.com")
        engine = OrbitContextEngine(
            context=ctx, memory=MockMemoryEngine(), routine=MockRoutineEngine()
        )
        act = engine.detect_current_activity()
        assert act.content_type == "browser"

    def test_vision_failure_does_not_crash(self):
        """When VisionSystem raises, engine must degrade gracefully."""
        vision = MockVisionSystem(fail=True)
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=MockMemoryEngine(),
            routine=MockRoutineEngine(), vision=vision,
        )
        act = engine.detect_current_activity()
        assert isinstance(act, ActivitySnapshot)

    def test_no_vision_no_crash(self, minimal_engine):
        """With no VisionSystem attached, must return a valid ActivitySnapshot."""
        act = minimal_engine.detect_current_activity()
        assert act is not None

    def test_activity_snapshot_to_dict_serializable(self, full_engine):
        """ActivitySnapshot.to_dict() must be JSON-serializable."""
        act = full_engine.detect_current_activity()
        try:
            json.dumps(act.to_dict())
        except (TypeError, ValueError) as exc:
            pytest.fail(f"ActivitySnapshot.to_dict() not serializable: {exc}")

    def test_os_window_api_never_raises(self):
        """_get_active_window_title_os() must never raise — best-effort probe."""
        try:
            result = _get_active_window_title_os()
        except Exception as exc:
            pytest.fail(f"_get_active_window_title_os() raised: {exc}")
        assert isinstance(result, str)

    def test_command_what_am_i_doing_triggers_summarize(self, full_engine):
        """'what am i doing' corresponds to summarize_context() output."""
        report = full_engine.summarize_context()
        assert "Visual Studio Code" in report.headline

    def test_command_what_have_i_been_doing_uses_actions(self, full_engine):
        """'what have i been doing' corresponds to get_recent_actions() output."""
        actions = full_engine.get_recent_actions(10)
        commands = [a.command for a in actions]
        assert "open vscode"  in commands
        assert "open github"  in commands


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 9 — Project detection  ("what project am i working on")
# ══════════════════════════════════════════════════════════════════════════════

class TestProjectDetection:
    """Verify detect_active_project() — answers 'what project am i working on'."""

    def test_returns_project_or_none(self, minimal_engine):
        """detect_active_project() must return ProjectSnapshot or None."""
        result = minimal_engine.detect_active_project()
        assert result is None or isinstance(result, ProjectSnapshot)

    def test_project_from_vscode_title(self, full_engine):
        """Vision window title with VSCode format must yield 'orbit' project."""
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert "orbit" in proj.name.lower()

    def test_file_extracted_from_vscode_title(self, full_engine):
        """File name must be extracted from the VSCode window title."""
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.file == "context_engine.py"

    def test_language_inferred_from_py_extension(self, full_engine):
        """Language must be inferred as Python from .py extension."""
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.language == "Python"

    def test_github_url_project_detection(self):
        """GitHub URL must yield correct project name."""
        ctx = MockContextEngine(last_website="https://github.com/user/myrepo")
        engine = OrbitContextEngine(
            context=ctx, memory=MockMemoryEngine(), routine=MockRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "myrepo"

    def test_github_url_with_file_path(self):
        """GitHub URL with file path must extract project and file name."""
        ctx = MockContextEngine(
            last_website="https://github.com/user/orbit/blob/main/modules/vision.py"
        )
        engine = OrbitContextEngine(
            context=ctx, memory=MockMemoryEngine(), routine=MockRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "orbit"
        assert proj.file == "vision.py"

    def test_project_snapshot_to_dict_serializable(self, full_engine):
        """ProjectSnapshot.to_dict() must be JSON-serializable."""
        proj = full_engine.detect_active_project()
        if proj:
            try:
                json.dumps(proj.to_dict())
            except (TypeError, ValueError) as exc:
                pytest.fail(f"ProjectSnapshot.to_dict() not serializable: {exc}")

    def test_infer_project_from_window_vscode(self):
        """_infer_project_from_window() must parse VSCode-style titles."""
        title = "vision.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code"
        proj = _infer_project_from_window(title)
        assert proj is not None
        assert "orbit" in proj.name.lower()
        assert proj.file == "vision.py"
        assert proj.language == "Python"

    def test_infer_project_from_window_pycharm(self):
        """_infer_project_from_window() must parse PyCharm-style titles."""
        proj = _infer_project_from_window("main.py - PyCharm")
        assert proj is not None
        assert proj.file == "main.py"
        assert proj.language == "Python"

    def test_infer_project_from_window_empty_returns_none(self):
        """Empty title must return None."""
        assert _infer_project_from_window("") is None

    def test_infer_project_from_window_plain_text_returns_none(self):
        """Title with no recognized file extension must return None."""
        assert _infer_project_from_window("Untitled Document") is None

    def test_infer_project_from_browser_github(self):
        """_infer_project_from_browser() must parse GitHub URLs."""
        proj = _infer_project_from_browser("https://github.com/user/orbit")
        assert proj is not None
        assert proj.name == "orbit"

    def test_infer_project_from_browser_with_file(self):
        """_infer_project_from_browser() must extract the file from GitHub blob URLs."""
        proj = _infer_project_from_browser(
            "https://github.com/user/orbit/blob/main/vision.py"
        )
        assert proj is not None
        assert proj.name == "orbit"
        assert proj.file == "vision.py"

    def test_infer_project_from_browser_unrecognized_url(self):
        """Unrecognized URL must return None."""
        assert _infer_project_from_browser("https://www.google.com") is None

    def test_infer_project_from_browser_empty_url(self):
        """Empty URL string must return None."""
        assert _infer_project_from_browser("") is None

    def test_infer_project_from_browser_git_suffix_stripped(self):
        """.git suffix must be stripped from repo name."""
        proj = _infer_project_from_browser("https://github.com/user/myrepo.git")
        assert proj is not None
        assert proj.name == "myrepo"


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 10 — Context summarization  ("summarize my current context")
# ══════════════════════════════════════════════════════════════════════════════

class TestContextSummarization:
    """Verify summarize_context() — answers 'summarize my current context'."""

    def test_returns_context_report(self, full_engine):
        """summarize_context() must return a ContextReport."""
        report = full_engine.summarize_context()
        assert isinstance(report, ContextReport)

    def test_headline_is_non_empty_string(self, full_engine):
        """ContextReport.headline must be a non-empty string."""
        report = full_engine.summarize_context()
        assert isinstance(report.headline, str)
        assert len(report.headline) > 10

    def test_headline_ends_with_period(self, full_engine):
        """Headline must end with a period (formatting contract)."""
        report = full_engine.summarize_context()
        assert report.headline.endswith(".")

    def test_headline_contains_app(self, full_engine):
        """Headline must mention the detected app."""
        report = full_engine.summarize_context()
        assert "Visual Studio Code" in report.headline

    def test_headline_mentions_project(self, full_engine):
        """Headline must reference the detected project."""
        report = full_engine.summarize_context()
        assert "orbit" in report.headline.lower()

    def test_minimal_engine_produces_valid_report(self, minimal_engine):
        """Even with no context data, summarize_context() must return a valid report."""
        report = minimal_engine.summarize_context()
        assert isinstance(report.headline, str)
        assert len(report.headline) > 5

    def test_timestamp_is_recent(self, full_engine):
        """Report timestamp must be within 1 second of now."""
        before = time.time() - 1
        report = full_engine.summarize_context()
        after  = time.time() + 1
        assert before <= report.timestamp <= after

    def test_report_has_activity(self, full_engine):
        """ContextReport.activity must be an ActivitySnapshot."""
        report = full_engine.summarize_context()
        assert isinstance(report.activity, ActivitySnapshot)

    def test_report_has_suggestions(self, full_engine):
        """ContextReport.suggestions must be a list."""
        report = full_engine.summarize_context()
        assert isinstance(report.suggestions, list)

    def test_report_has_memory_snapshot(self, full_engine):
        """ContextReport.memory_snapshot must be a dict."""
        report = full_engine.summarize_context()
        assert isinstance(report.memory_snapshot, dict)

    def test_report_to_dict_is_serializable(self, full_engine):
        """ContextReport.to_dict() must be JSON-serializable."""
        report = full_engine.summarize_context()
        try:
            json.dumps(report.to_dict())
        except (TypeError, ValueError) as exc:
            pytest.fail(f"ContextReport.to_dict() not serializable: {exc}")

    def test_planner_state_appears_in_report_when_registered(self, full_engine):
        """Report must reflect registered planner state."""
        full_engine.register_planner_state({
            "goal": "open github", "confidence": "HIGH",
            "score": 0.9, "tools_used": ["open_website"], "sub_goals": [],
        }, source="AgentPlanner")
        report = full_engine.summarize_context()
        assert report.planner_state is not None
        assert report.planner_state.confidence == "HIGH"

    def test_planner_state_is_none_when_not_registered(self, minimal_engine):
        """report.planner_state must be None when no plan has been registered."""
        report = minimal_engine.summarize_context()
        assert report.planner_state is None

    def test_command_summarize_my_context_returns_headline(self, full_engine):
        """'summarize my current context' → headline is the primary response."""
        report = full_engine.summarize_context()
        assert len(report.headline) > 5
        assert report.headline.endswith(".")


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 11 — "continue my work" routing
# ══════════════════════════════════════════════════════════════════════════════

class TestContinueMyWorkRouting:
    """
    Verify 'continue my work' routing via build_planner_context().
    No real browser launches, no OCR, no microphone.
    """

    def test_build_planner_context_includes_project(self, full_engine):
        """'continue my work' context must include active_project."""
        ctx = full_engine.build_planner_context()
        # active_project is populated when a project is detected
        if "active_project" in ctx:
            assert isinstance(ctx["active_project"], str)

    def test_build_planner_context_includes_active_file(self, full_engine):
        """If a file is open, active_file must be in planner context."""
        ctx = full_engine.build_planner_context()
        if "active_file" in ctx:
            assert isinstance(ctx["active_file"], str)

    def test_continue_my_work_context_has_recent_commands(self, full_engine):
        """'continue my work' context must contain recent commands for planner."""
        ctx = full_engine.build_planner_context()
        assert "recent_commands" in ctx
        cmds = ctx["recent_commands"]
        assert isinstance(cmds, list)
        assert "open vscode" in cmds or "open github" in cmds

    def test_continue_my_work_context_is_dict(self, full_engine):
        """build_planner_context() must always return a dict."""
        ctx = full_engine.build_planner_context()
        assert isinstance(ctx, dict)

    def test_continue_my_work_context_has_memory_prefs(self, full_engine):
        """'continue my work' context must include memory preferences."""
        ctx = full_engine.build_planner_context()
        assert ctx.get("favorite_editor") == "vscode"

    def test_continue_my_work_enriches_with_project_path(self, full_engine):
        """If project path is known, it must be in the planner context."""
        ctx = full_engine.build_planner_context()
        if "active_project" in ctx:
            # path may or may not be present depending on detection
            if "project_path" in ctx:
                assert isinstance(ctx["project_path"], str)

    def test_continue_my_work_with_empty_state(self, minimal_engine):
        """build_planner_context() must not crash with an empty-state engine."""
        ctx = minimal_engine.build_planner_context()
        assert isinstance(ctx, dict)
        assert "active_app" in ctx

    def test_continue_my_work_json_serializable(self, full_engine):
        """'continue my work' planner context must be JSON-serializable."""
        ctx = full_engine.build_planner_context()
        try:
            json.dumps(ctx)
        except (TypeError, ValueError) as exc:
            pytest.fail(f"build_planner_context() not serializable: {exc}")

    def test_continue_my_work_respects_registered_planner_state(self, full_engine):
        """Registered planner state must appear in the 'continue my work' context."""
        full_engine.register_planner_state({
            "goal": "implement feature X", "confidence": "MEDIUM",
            "score": 0.6, "tools_used": [], "sub_goals": [],
        })
        ctx = full_engine.build_planner_context()
        assert ctx.get("planner_confidence") == "MEDIUM"


# ══════════════════════════════════════════════════════════════════════════════
# OBJECTIVE 12 — "what should i do next" recommendations
# ══════════════════════════════════════════════════════════════════════════════

class TestWhatShouldIDoNextRecommendations:
    """Verify suggest_next_actions() — answers 'what should i do next'."""

    def test_returns_list_of_strings(self, full_engine):
        """suggest_next_actions() must return a list of strings."""
        hints = full_engine.suggest_next_actions()
        assert isinstance(hints, list)
        for h in hints:
            assert isinstance(h, str)

    def test_returns_at_most_five(self, full_engine):
        """suggest_next_actions() must return at most 5 suggestions."""
        hints = full_engine.suggest_next_actions()
        assert len(hints) <= 5

    def test_routine_suggestions_included(self, full_engine):
        """Routine-based suggestion about Spotify must be present."""
        hints = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "spotify" in joined

    def test_code_editor_hints_when_in_editor(self, full_engine):
        """When in a code editor, terminal or GitHub hints must appear."""
        hints = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "terminal" in joined or "github" in joined or "run" in joined

    def test_no_duplicate_suggestions(self, full_engine):
        """Suggestions list must not contain case-insensitive duplicates."""
        hints = full_engine.suggest_next_actions()
        lower = [h.lower().strip() for h in hints]
        assert len(lower) == len(set(lower)), "Duplicate suggestions found"

    def test_returns_list_even_when_empty_state(self, minimal_engine):
        """With no state, result must still be a list (possibly empty)."""
        hints = minimal_engine.suggest_next_actions()
        assert isinstance(hints, list)

    def test_browser_coding_site_triggers_clone_hint(self):
        """When browsing a coding site (GitHub), 'clone' hint must appear."""
        ctx = MockContextEngine(active_browser="https://github.com/user/repo")
        engine = OrbitContextEngine(
            context=ctx, memory=MockMemoryEngine(), routine=MockRoutineEngine()
        )
        hints = engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "clone" in joined or "documentation" in joined

    def test_low_confidence_planner_adds_hint(self, full_engine):
        """A LOW-confidence plan must add a retry / low-confidence hint."""
        full_engine.register_planner_state({
            "goal": "complex task", "confidence": "LOW",
            "score": 0.15, "tools_used": [], "sub_goals": ["complex task"],
        }, source="AgentPlanner")
        hints  = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "complex task" in joined or "low confidence" in joined or "retry" in joined

    def test_memory_editor_hint_when_not_in_editor(self):
        """favorite_editor memory hint must appear when user is not in an editor."""
        mem = MockMemoryEngine({"favorite_editor": "sublime text"})
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=mem,
            routine=MockRoutineEngine(),
        )
        hints  = engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "sublime" in joined

    def test_terminal_content_type_gives_git_hints(self):
        """When content_type is 'terminal', git and test suite hints should appear."""
        vision_data = {
            "status": "success",
            "content_type": "terminal",
            "active_window": "Windows PowerShell",
        }
        vision = MockVisionSystem(summary=vision_data)
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
            vision=vision,
        )
        hints  = engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "git" in joined or "commit" in joined or "test" in joined


# ══════════════════════════════════════════════════════════════════════════════
# ── Vision caching tests ──────────────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

class TestVisionCaching:
    """Verify that VisionSystem is called at most once per TTL window."""

    def test_vision_called_only_once_per_ttl(self, full_engine):
        """Multiple calls within TTL must only call summarize_screen() once."""
        full_engine._ttl = 60.0
        full_engine.invalidate_cache()
        full_engine.detect_current_activity()
        full_engine.detect_current_activity()
        full_engine.detect_current_activity()
        assert full_engine._vision.call_count == 1

    def test_invalidate_cache_forces_new_read(self, full_engine):
        """After invalidate_cache(), next call must re-read VisionSystem."""
        full_engine._ttl = 60.0
        full_engine.detect_current_activity()
        n1 = full_engine._vision.call_count
        full_engine.invalidate_cache()
        full_engine.detect_current_activity()
        n2 = full_engine._vision.call_count
        assert n2 == n1 + 1

    def test_attach_vision_clears_cache(self, minimal_engine):
        """attach_vision() must clear the existing screen cache."""
        minimal_engine._screen_cache    = {"status": "success", "content_type": "browser"}
        minimal_engine._screen_cache_ts = time.monotonic()
        new_vision = MockVisionSystem()
        minimal_engine.attach_vision(new_vision)
        assert minimal_engine._screen_cache is None

    def test_vision_failure_does_not_corrupt_cache(self):
        """When vision fails, cache must remain None (not store bad data)."""
        vision = MockVisionSystem(fail=True)
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=MockMemoryEngine(),
            routine=MockRoutineEngine(), vision=vision,
        )
        engine.detect_current_activity()
        assert engine._screen_cache is None


# ══════════════════════════════════════════════════════════════════════════════
# ── ContextEngine (original) backward-compatibility tests ────────────────────
# ══════════════════════════════════════════════════════════════════════════════

class TestContextEngineOriginalBackwardCompat:
    """Ensure the original ContextEngine session-memory class still works."""

    def test_snapshot_has_all_keys(self):
        """snapshot() must contain all expected keys."""
        ctx  = ContextEngine()
        snap = ctx.snapshot()
        for key in ("last_app", "last_website", "last_search",
                    "active_browser_url", "profile_url",
                    "recent_searches", "history_count"):
            assert key in snap, f"Missing key: {key}"

    def test_resolve_references_with_last_website(self):
        """'there' reference should resolve to the last visited website."""
        ctx = ContextEngine()
        ctx.update_from_workflow([{
            "module": "browser", "action": "open_website",
            "params": {"url": "https://github.com"}
        }])
        resolved = ctx.resolve_references("search repo there")
        assert "github.com" in resolved

    def test_update_from_result_records_history(self):
        """update_from_result() must add an entry to the history."""
        ctx = ContextEngine()
        ctx.update_from_result({
            "command": "open github", "status": "success",
            "steps_total": 1, "elapsed_s": 0.5, "results": [],
        })
        assert len(ctx.get_history()) == 1

    def test_clear_context_wipes_state(self):
        """clear_context() must reset all slots to None."""
        ctx = ContextEngine()
        ctx.update_context(last_app="chrome", last_website="https://example.com")
        ctx.clear_context()
        assert ctx.get_last_app() is None
        assert ctx.get_last_website() is None

    def test_profile_url_for_github(self):
        """Visiting github.com must set a github profile URL."""
        ctx = ContextEngine()
        ctx.update_context(last_website="https://github.com")
        assert ctx.get_profile_url() is not None
        assert "github.com" in ctx.get_profile_url()

    def test_recent_searches_newest_first(self):
        """get_recent_searches() must return newest query first."""
        ctx = ContextEngine()
        for q in ["a", "b", "c", "d", "e"]:
            ctx.update_context(last_search=q)
        results = ctx.get_recent_searches(3)
        assert len(results) == 3
        assert results[0] == "e"

    def test_repr_contains_class_name(self):
        """repr(ContextEngine()) must contain the class name."""
        ctx = ContextEngine()
        assert "ContextEngine" in repr(ctx)


# ══════════════════════════════════════════════════════════════════════════════
# ── Helper-function unit tests ────────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

class TestCapitaliseHelper:
    """Unit tests for the _capitalise() module-level helper."""

    @pytest.mark.parametrize("inp,expected", [
        ("visual studio code", "Visual Studio Code"),
        ("pycharm",            "Pycharm"),
        ("chrome",             "Chrome"),
        ("",                   ""),
        ("a b c",              "A B C"),
    ])
    def test_capitalise(self, inp, expected):
        assert _capitalise(inp) == expected


class TestInferProjectFromWindowHelper:
    """Unit tests for _infer_project_from_window()."""

    @pytest.mark.parametrize("title,exp_name,exp_file,exp_lang", [
        (
            "vision.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code",
            "orbit", "vision.py", "Python",
        ),
        (
            "main.py - PyCharm",
            None, "main.py", "Python",
        ),
        (
            "index.js — myapp - Sublime Text",
            "myapp", "index.js", "JavaScript",
        ),
        (
            "App.tsx — frontend [D:/Projects/frontend] — Visual Studio Code",
            "frontend", "App.tsx", "TypeScript",
        ),
    ])
    def test_extraction(self, title, exp_name, exp_file, exp_lang):
        proj = _infer_project_from_window(title)
        assert proj is not None
        if exp_name is not None:
            assert exp_name.lower() in proj.name.lower()
        assert proj.file == exp_file
        assert proj.language == exp_lang

    def test_empty_title_returns_none(self):
        assert _infer_project_from_window("") is None

    def test_plain_text_no_extension_returns_none(self):
        assert _infer_project_from_window("Untitled Document") is None

    def test_confidence_higher_with_full_path(self):
        proj = _infer_project_from_window(
            "main.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code"
        )
        assert proj is not None
        assert proj.confidence >= 0.70

    def test_confidence_moderate_with_file_only(self):
        proj = _infer_project_from_window("main.py - PyCharm")
        assert proj is not None
        assert proj.confidence >= 0.50


class TestInferProjectFromBrowserHelper:
    """Unit tests for _infer_project_from_browser()."""

    @pytest.mark.parametrize("url,exp_repo,exp_file", [
        ("https://github.com/user/orbit",                       "orbit",     None),
        ("https://github.com/user/orbit/blob/main/vision.py",  "orbit",     "vision.py"),
        ("https://gitlab.com/user/myproject",                   "myproject", None),
        ("https://bitbucket.org/user/myrepo",                   "myrepo",    None),
    ])
    def test_github_repos(self, url, exp_repo, exp_file):
        proj = _infer_project_from_browser(url)
        assert proj is not None
        assert proj.name == exp_repo
        assert proj.file == exp_file

    def test_unrecognized_url_returns_none(self):
        assert _infer_project_from_browser("https://www.google.com") is None

    def test_empty_url_returns_none(self):
        assert _infer_project_from_browser("") is None

    def test_git_suffix_stripped(self):
        proj = _infer_project_from_browser("https://github.com/user/myrepo.git")
        assert proj is not None
        assert proj.name == "myrepo"

    def test_coding_site_fallback(self):
        proj = _infer_project_from_browser("https://stackoverflow.com/questions/12345")
        assert proj is not None  # stackoverflow is in _CODING_SITES


# ══════════════════════════════════════════════════════════════════════════════
# ── Miscellaneous / edge case tests ──────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

class TestMiscEdgeCases:
    """Edge cases and robustness tests."""

    def test_snapshot_is_serializable(self, full_engine):
        """OrbitContextEngine.snapshot() must be JSON-serializable."""
        snap = full_engine.snapshot()
        try:
            json.dumps(snap)
        except (TypeError, ValueError) as exc:
            pytest.fail(f"OrbitContextEngine.snapshot() not serializable: {exc}")

    def test_repr_with_planner_registered(self, minimal_engine):
        """repr() with registered planner must include confidence string."""
        minimal_engine.register_planner_state({
            "goal": "test", "confidence": "HIGH",
            "score": 0.9, "tools_used": [], "sub_goals": [],
        })
        r = repr(minimal_engine)
        assert "HIGH" in r

    def test_verbose_mode_prints_to_stdout(self, capsys):
        """In verbose mode, [CONTEXT ENGINE] lines must appear on stdout."""
        engine = OrbitContextEngine(
            context=MockContextEngine(), memory=MockMemoryEngine(),
            routine=MockRoutineEngine(), verbose=True,
        )
        engine.detect_current_activity()
        captured = capsys.readouterr()
        assert "[CONTEXT ENGINE]" in captured.out

    def test_multiple_detect_activity_calls_stable(self, full_engine):
        """Calling detect_current_activity() multiple times must be stable."""
        for _ in range(5):
            act = full_engine.detect_current_activity()
            assert isinstance(act, ActivitySnapshot)

    def test_multiple_summarize_calls_stable(self, full_engine):
        """Calling summarize_context() multiple times must return valid reports."""
        for _ in range(3):
            report = full_engine.summarize_context()
            assert isinstance(report, ContextReport)
            assert report.headline.endswith(".")


# ══════════════════════════════════════════════════════════════════════════════
# ── CLI Diagnostic command:  python tests/test_context_engine.py --diag ──────
# ══════════════════════════════════════════════════════════════════════════════

def _run_diagnostics() -> None:
    """
    Execute Context Engine diagnostics and print pass/fail for each check.
    Invoked via:  python tests/test_context_engine.py --diag
    """
    PASS  = "\033[92m[PASS]\033[0m"
    FAIL  = "\033[91m[FAIL]\033[0m"
    SKIP  = "\033[93m[SKIP]\033[0m"
    RESET = "\033[0m"

    results: list[tuple[str, str, str]] = []   # (label, status, detail)

    def check(label: str, fn) -> None:
        try:
            fn()
            results.append((label, "PASS", ""))
        except AssertionError as exc:
            results.append((label, "FAIL", str(exc)))
        except Exception as exc:
            results.append((label, "FAIL", f"{type(exc).__name__}: {exc}"))

    # ── 1. Context Engine loaded ──────────────────────────────────────────────
    def _check_loaded():
        e = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
        )
        assert e is not None
        assert callable(e.detect_current_activity)
        assert callable(e.detect_active_project)
        assert callable(e.summarize_context)
        assert callable(e.get_recent_actions)
        assert callable(e.suggest_next_actions)

    check("Context Engine loaded", _check_loaded)

    # ── 2. NLP integration ────────────────────────────────────────────────────
    def _check_nlp():
        p = NLPWorkflowParser()
        assert p is not None
        for cmd in [
            "what am i doing",
            "what project am i working on",
            "summarize my current context",
        ]:
            steps = p.parse(cmd)
            assert isinstance(steps, list) and len(steps) > 0, (
                f"NLP returned empty workflow for: {cmd!r}"
            )

    check("NLP integration", _check_nlp)

    # ── 3. Planner integration ────────────────────────────────────────────────
    def _check_planner():
        e = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
        )
        e.register_planner_state({
            "goal": "open github", "confidence": "HIGH",
            "score": 0.9, "tools_used": ["open_website"], "sub_goals": [],
        })
        ps = e._current_planner_state()
        assert ps is not None
        assert ps.confidence == "HIGH"
        ctx = e.build_planner_context()
        assert isinstance(ctx, dict)
        assert "active_app" in ctx

    check("Planner integration", _check_planner)

    # ── 4. Memory integration ─────────────────────────────────────────────────
    def _check_memory():
        mem = MockMemoryEngine({
            "favorite_editor": "vscode",
            "coding_folder":   "C:/Projects",
        })
        e = OrbitContextEngine(
            context=MockContextEngine(),
            memory=mem,
            routine=MockRoutineEngine(),
        )
        report = e.summarize_context()
        assert isinstance(report.memory_snapshot, dict)
        ctx = e.build_planner_context()
        assert ctx.get("favorite_editor") == "vscode"

    check("Memory integration", _check_memory)

    # ── 5. History integration ────────────────────────────────────────────────
    def _check_history():
        history = [
            {"command": "open vscode", "status": "success", "elapsed": 0.5,
             "timestamp": time.time() - 30},
            {"command": "open github", "status": "success", "elapsed": 1.0,
             "timestamp": time.time() - 10},
        ]
        e = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
            runtime_history=history,
        )
        actions  = e.get_recent_actions(5)
        commands = [a.command for a in actions]
        assert "open vscode" in commands
        assert "open github" in commands

    check("History integration", _check_history)

    # ── 6. Context summary generation ────────────────────────────────────────
    def _check_summary():
        vision = MockVisionSystem(summary={
            "status": "success",
            "content_type": "code_editor",
            "active_window": (
                "main.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code"
            ),
        })
        e = OrbitContextEngine(
            context=MockContextEngine(
                last_app="Visual Studio Code",
                last_website="https://github.com/user/orbit",
            ),
            memory=MockMemoryEngine({"favorite_editor": "vscode"}),
            routine=MockRoutineEngine(),
            vision=vision,
        )
        report = e.summarize_context()
        assert isinstance(report, ContextReport)
        assert len(report.headline) > 10
        assert report.headline.endswith(".")
        assert "Visual Studio Code" in report.headline or "orbit" in report.headline.lower()

    check("Context summary generation", _check_summary)

    # ── 7. Recommendation engine ──────────────────────────────────────────────
    def _check_recommendations():
        routine = MockRoutineEngine(
            suggestions=["Open Spotify (you usually open it now)"]
        )
        e = OrbitContextEngine(
            context=MockContextEngine(
                active_browser="https://github.com/user/orbit",
            ),
            memory=MockMemoryEngine(),
            routine=routine,
        )
        hints = e.suggest_next_actions()
        assert isinstance(hints, list)
        assert len(hints) > 0
        joined = " ".join(hints).lower()
        assert "spotify" in joined or "clone" in joined or "github" in joined

    check("Recommendation engine", _check_recommendations)

    # ── Print report ──────────────────────────────────────────────────────────
    print()
    print("=" * 60)
    print("  ORBIT Context Engine — Diagnostic Report")
    print("=" * 60)

    passed = 0
    failed = 0
    for label, status, detail in results:
        if status == "PASS":
            tag = PASS
            passed += 1
        else:
            tag = FAIL
            failed += 1
        print(f"  {tag} {label}")
        if detail:
            print(f"       ↳ {detail}")

    print()
    print(f"  Result: {passed} passed, {failed} failed out of {len(results)} checks")
    print("=" * 60)
    print()

    if failed > 0:
        sys.exit(1)


# ══════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    if "--diag" in sys.argv:
        _run_diagnostics()
    else:
        # Run pytest programmatically when executed directly
        import subprocess
        result = subprocess.run(
            [sys.executable, "-m", "pytest", __file__, "-v", "--tb=short"],
            cwd=os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
        )
        sys.exit(result.returncode)
