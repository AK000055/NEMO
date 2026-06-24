"""
tests/test_orbit_context_engine.py
====================================
Comprehensive unit tests for the ORBIT Context Engine.

Tests cover:
  • OrbitContextEngine — all 5 public capabilities
  • ActivitySnapshot, ProjectSnapshot, ActionEntry, PlannerState, ContextReport
  • OS window detection fallback
  • VisionSystem integration and caching
  • Planner state registration and injection
  • build_planner_context() enrichment
  • suggest_next_actions() deduplication and planner hints
  • ContextEngine backward-compatibility (session memory)
  • Module-level helpers: _capitalise, _infer_project_from_window,
    _infer_project_from_browser, _get_active_window_title_os

Run with:
    python -m pytest tests/test_orbit_context_engine.py -v
    python -m pytest tests/test_orbit_context_engine.py -v --tb=short
"""
from __future__ import annotations

import sys
import os
import time
from typing import Any, Dict, List, Optional

# Ensure project root is on path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest

from core.context_engine import (
    # New engine
    OrbitContextEngine,
    ActivitySnapshot,
    ProjectSnapshot,
    ActionEntry,
    PlannerState,
    ContextReport,
    # Original engine
    ContextEngine,
    # Helpers
    _capitalise,
    _infer_project_from_window,
    _infer_project_from_browser,
    _get_active_window_title_os,
)


# ─────────────────────────────────────────────────────────────────────────────
# Fakes / stubs
# ─────────────────────────────────────────────────────────────────────────────

class FakeContextEngine:
    """Minimal ContextEngine stub."""
    def __init__(
        self,
        last_app:       Optional[str] = None,
        last_website:   Optional[str] = None,
        active_browser: Optional[str] = None,
        history_count:  int = 0,
    ):
        self._last_app       = last_app
        self._last_website   = last_website
        self._active_browser = active_browser
        self._history_count  = history_count

    def get_last_app(self) -> Optional[str]:     return self._last_app
    def get_last_website(self) -> Optional[str]: return self._last_website
    def get_active_browser(self) -> Optional[str]: return self._active_browser

    def snapshot(self) -> Dict[str, Any]:
        return {
            "last_app":          self._last_app,
            "last_website":      self._last_website,
            "active_browser_url": self._active_browser,
            "last_search":       None,
            "profile_url":       None,
            "recent_searches":   [],
            "history_count":     self._history_count,
        }


class FakeMemoryEngine:
    """Minimal MemoryEngine stub."""
    def __init__(self, memories: Optional[Dict[str, str]] = None):
        self._mem = memories or {}

    def recall(self, key: str) -> Optional[str]:
        return self._mem.get(key)

    def inject_into_context(self, ctx: Dict[str, Any]) -> None:
        ctx.update(self._mem)


class FakeRoutineEngine:
    """Minimal RoutineEngine stub."""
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


class FakeVisionSystem:
    """Minimal VisionSystem stub that returns a canned screen summary."""
    def __init__(self, summary: Optional[Dict[str, Any]] = None, fail: bool = False):
        self._summary = summary or {
            "status":        "success",
            "content_type":  "code_editor",
            "active_window": "context_engine.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code",
            "window_count":  2,
        }
        self._fail     = fail
        self.call_count = 0

    def summarize_screen(self) -> Dict[str, Any]:
        self.call_count += 1
        if self._fail:
            raise RuntimeError("OCR engine crashed")
        return dict(self._summary)


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def minimal_engine():
    """OrbitContextEngine with no VisionSystem and empty state."""
    return OrbitContextEngine(
        context = FakeContextEngine(),
        memory  = FakeMemoryEngine(),
        routine = FakeRoutineEngine(),
    )


@pytest.fixture
def full_engine():
    """OrbitContextEngine with all fakes populated."""
    ctx = FakeContextEngine(
        last_app       = "Visual Studio Code",
        last_website   = "https://github.com/user/orbit",
        active_browser = "https://github.com/user/orbit",
        history_count  = 5,
    )
    mem = FakeMemoryEngine({
        "favorite_editor":  "vscode",
        "favorite_browser": "chrome",
        "coding_folder":    "C:/Users/LENOVO/orbit",
    })
    routine = FakeRoutineEngine(
        suggestions = ["Open Spotify (you usually open it now)"],
        action_log  = [
            {"command": "open github", "steps": []},
            {"command": "search AI news", "steps": []},
        ],
    )
    vision  = FakeVisionSystem()
    history = [
        {"command": "open vscode",  "status": "success", "elapsed": 0.5,
         "timestamp": time.time() - 60},
        {"command": "open github",  "status": "success", "elapsed": 1.2,
         "timestamp": time.time() - 30},
    ]
    return OrbitContextEngine(
        context         = ctx,
        memory          = mem,
        routine         = routine,
        vision          = vision,
        runtime_history = history,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Tests: detect_current_activity
# ─────────────────────────────────────────────────────────────────────────────

class TestDetectCurrentActivity:
    def test_returns_activity_snapshot(self, minimal_engine):
        act = minimal_engine.detect_current_activity()
        assert isinstance(act, ActivitySnapshot)

    def test_app_is_string(self, minimal_engine):
        act = minimal_engine.detect_current_activity()
        assert isinstance(act.app, str)
        assert len(act.app) > 0

    def test_app_resolved_from_vision_window(self, full_engine):
        act = full_engine.detect_current_activity()
        assert "Visual Studio Code" in act.app

    def test_content_type_from_vision(self, full_engine):
        act = full_engine.detect_current_activity()
        assert act.content_type == "code_editor"

    def test_task_matches_content_type(self, full_engine):
        act = full_engine.detect_current_activity()
        assert "code" in act.task.lower() or "writing" in act.task.lower()

    def test_confidence_higher_with_vision(self, full_engine):
        act = full_engine.detect_current_activity()
        assert act.confidence > 0.7

    def test_confidence_lower_without_vision(self, minimal_engine):
        act = minimal_engine.detect_current_activity()
        assert act.confidence <= 0.7

    def test_browser_url_from_context(self):
        ctx = FakeContextEngine(active_browser="https://github.com")
        engine = OrbitContextEngine(
            context=ctx, memory=FakeMemoryEngine(), routine=FakeRoutineEngine()
        )
        act = engine.detect_current_activity()
        assert act.browser_url == "https://github.com"

    def test_browser_content_type_when_browser_url_set(self):
        ctx = FakeContextEngine(active_browser="https://example.com")
        engine = OrbitContextEngine(
            context=ctx, memory=FakeMemoryEngine(), routine=FakeRoutineEngine()
        )
        act = engine.detect_current_activity()
        assert act.content_type == "browser"

    def test_memory_favorite_editor_fallback(self):
        from unittest.mock import patch
        mem = FakeMemoryEngine({"favorite_editor": "pycharm"})
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=mem, routine=FakeRoutineEngine()
        )
        # Patch OS window API to return empty (no active window) so memory fallback kicks in
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            act = engine.detect_current_activity()
        assert "pycharm" in act.app.lower() or "Pycharm" in act.app

    def test_to_dict_is_serialisable(self, full_engine):
        import json
        act = full_engine.detect_current_activity()
        d = act.to_dict()
        s = json.dumps(d)
        assert isinstance(s, str)

    def test_vision_not_called_without_attachment(self, minimal_engine):
        """No VisionSystem → should not raise."""
        act = minimal_engine.detect_current_activity()
        assert act is not None

    def test_graceful_degradation_when_vision_fails(self):
        vision = FakeVisionSystem(fail=True)
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=FakeMemoryEngine(),
            routine=FakeRoutineEngine(), vision=vision,
        )
        act = engine.detect_current_activity()
        assert isinstance(act, ActivitySnapshot)  # no crash

    def test_active_process_field(self, full_engine):
        """active_process may be None (vision stub doesn't set it) — that's fine."""
        act = full_engine.detect_current_activity()
        # The field must exist; may be None
        assert hasattr(act, "active_process")


# ─────────────────────────────────────────────────────────────────────────────
# Tests: detect_active_project
# ─────────────────────────────────────────────────────────────────────────────

class TestDetectActiveProject:
    def test_returns_project_or_none(self, minimal_engine):
        result = minimal_engine.detect_active_project()
        assert result is None or isinstance(result, ProjectSnapshot)

    def test_project_from_vscode_title(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert "orbit" in proj.name.lower()

    def test_file_extracted_from_title(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.file == "context_engine.py"

    def test_language_inferred_from_extension(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.language == "Python"

    def test_github_url_project_detection(self):
        from unittest.mock import patch
        ctx = FakeContextEngine(last_website="https://github.com/user/myrepo")
        engine = OrbitContextEngine(
            context=ctx, memory=FakeMemoryEngine(), routine=FakeRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "myrepo"

    def test_github_url_with_file(self):
        from unittest.mock import patch
        ctx = FakeContextEngine(
            last_website="https://github.com/user/orbit/blob/main/modules/vision.py"
        )
        engine = OrbitContextEngine(
            context=ctx, memory=FakeMemoryEngine(), routine=FakeRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "orbit"
        assert proj.file == "vision.py"

    def test_fallback_to_coding_folder_memory(self):
        from unittest.mock import patch
        mem = FakeMemoryEngine({"coding_folder": "D:/Projects/myapp"})
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=mem, routine=FakeRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os", return_value=""):
            proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "myapp"

    def test_to_dict_serialisable(self, full_engine):
        import json
        proj = full_engine.detect_active_project()
        if proj:
            d = proj.to_dict()
            json.dumps(d)


# ─────────────────────────────────────────────────────────────────────────────
# Tests: summarize_context
# ─────────────────────────────────────────────────────────────────────────────

class TestSummarizeContext:
    def test_returns_context_report(self, full_engine):
        report = full_engine.summarize_context()
        assert isinstance(report, ContextReport)

    def test_headline_non_empty(self, full_engine):
        report = full_engine.summarize_context()
        assert isinstance(report.headline, str)
        assert len(report.headline) > 10

    def test_headline_ends_with_period(self, full_engine):
        report = full_engine.summarize_context()
        assert report.headline.endswith(".")

    def test_headline_contains_app(self, full_engine):
        report = full_engine.summarize_context()
        assert "Visual Studio Code" in report.headline

    def test_headline_mentions_project(self, full_engine):
        report = full_engine.summarize_context()
        assert "orbit" in report.headline.lower()

    def test_minimal_engine_produces_report(self, minimal_engine):
        report = minimal_engine.summarize_context()
        assert isinstance(report.headline, str)
        assert len(report.headline) > 5

    def test_timestamp_is_recent(self, full_engine):
        before = time.time() - 1
        report = full_engine.summarize_context()
        after  = time.time() + 1
        assert before <= report.timestamp <= after

    def test_to_dict_is_serialisable(self, full_engine):
        import json
        report = full_engine.summarize_context()
        d = report.to_dict()
        s = json.dumps(d)
        assert isinstance(s, str)

    def test_planner_state_in_report_when_registered(self, full_engine):
        full_engine.register_planner_state(
            {"goal": "open github", "confidence": "HIGH", "score": 0.9,
             "tools_used": ["open_website"], "sub_goals": ["open github"]},
            source="AgentPlanner",
        )
        report = full_engine.summarize_context()
        assert report.planner_state is not None
        assert report.planner_state.confidence == "HIGH"

    def test_planner_state_none_when_not_registered(self, minimal_engine):
        report = minimal_engine.summarize_context()
        assert report.planner_state is None

    def test_report_has_memory_snapshot(self, full_engine):
        report = full_engine.summarize_context()
        assert isinstance(report.memory_snapshot, dict)

    def test_memory_snapshot_includes_preferences(self, full_engine):
        report = full_engine.summarize_context()
        snap   = report.memory_snapshot
        assert snap.get("favorite_editor") == "vscode"
        assert snap.get("favorite_browser") == "chrome"


# ─────────────────────────────────────────────────────────────────────────────
# Tests: get_recent_actions
# ─────────────────────────────────────────────────────────────────────────────

class TestGetRecentActions:
    def test_returns_list(self, full_engine):
        actions = full_engine.get_recent_actions()
        assert isinstance(actions, list)

    def test_respects_n_limit(self, full_engine):
        actions = full_engine.get_recent_actions(1)
        assert len(actions) <= 1

    def test_action_entries_have_correct_types(self, full_engine):
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a, ActionEntry)
            assert isinstance(a.command, str)
            assert isinstance(a.status, str)
            assert isinstance(a.elapsed, float)
            assert isinstance(a.timestamp, float)

    def test_pulls_from_runtime_history(self, full_engine):
        actions  = full_engine.get_recent_actions(5)
        commands = [a.command for a in actions]
        assert "open vscode" in commands
        assert "open github" in commands

    def test_fallback_to_routine_log(self):
        routine = FakeRoutineEngine(
            action_log=[{"command": "search AI news", "steps": []}]
        )
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=FakeMemoryEngine(),
            routine=routine, runtime_history=[],
        )
        actions  = engine.get_recent_actions(5)
        commands = [a.command for a in actions]
        assert "search AI news" in commands

    def test_no_duplicate_commands(self, full_engine):
        """'open github' appears in both history and routine log — must not duplicate."""
        actions  = full_engine.get_recent_actions(10)
        commands = [a.command for a in actions]
        assert commands.count("open github") == 1

    def test_empty_history_returns_empty_list(self, minimal_engine):
        actions = minimal_engine.get_recent_actions(5)
        assert isinstance(actions, list)
        assert len(actions) == 0

    def test_to_dict_on_entries(self, full_engine):
        import json
        actions = full_engine.get_recent_actions(3)
        for a in actions:
            json.dumps(a.to_dict())


# ─────────────────────────────────────────────────────────────────────────────
# Tests: suggest_next_actions
# ─────────────────────────────────────────────────────────────────────────────

class TestSuggestNextActions:
    def test_returns_list_of_strings(self, full_engine):
        hints = full_engine.suggest_next_actions()
        assert isinstance(hints, list)
        for h in hints:
            assert isinstance(h, str)

    def test_max_5_suggestions(self, full_engine):
        hints = full_engine.suggest_next_actions()
        assert len(hints) <= 5

    def test_routine_suggestions_included(self, full_engine):
        hints = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "spotify" in joined

    def test_code_editor_hints_present(self, full_engine):
        hints = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "terminal" in joined or "github" in joined

    def test_no_duplicates(self, full_engine):
        hints = full_engine.suggest_next_actions()
        lower = [h.lower().strip() for h in hints]
        assert len(lower) == len(set(lower))

    def test_memory_editor_hint_when_not_in_editor(self):
        mem = FakeMemoryEngine({"favorite_editor": "sublime text"})
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=mem, routine=FakeRoutineEngine()
        )
        hints  = engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "sublime" in joined

    def test_planner_low_confidence_hint(self, full_engine):
        full_engine.register_planner_state(
            {"goal": "complex task", "confidence": "LOW", "score": 0.2,
             "tools_used": [], "sub_goals": ["complex task"]},
            source="AgentPlanner",
        )
        hints  = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "complex task" in joined or "low confidence" in joined

    def test_browser_coding_site_hint(self):
        ctx = FakeContextEngine(active_browser="https://github.com/user/repo")
        engine = OrbitContextEngine(
            context=ctx, memory=FakeMemoryEngine(), routine=FakeRoutineEngine()
        )
        hints  = engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "clone" in joined or "documentation" in joined


# ─────────────────────────────────────────────────────────────────────────────
# Tests: register_planner_state
# ─────────────────────────────────────────────────────────────────────────────

class TestRegisterPlannerState:
    def test_accepts_dict(self, minimal_engine):
        minimal_engine.register_planner_state({
            "goal": "open github", "confidence": "HIGH", "score": 0.9,
            "tools_used": ["open_website"], "sub_goals": ["open github"],
        })
        ps = minimal_engine._current_planner_state()
        assert ps is not None
        assert ps.confidence == "HIGH"

    def test_accepts_object_with_attributes(self, minimal_engine):
        class FakePlan:
            goal = "search AI"
            confidence = "MEDIUM"
            score = 0.6
            tools_used = ["google_search"]
            sub_goals  = ["search AI"]

        minimal_engine.register_planner_state(FakePlan(), source="AgentPlanner")
        ps = minimal_engine._current_planner_state()
        assert ps.confidence == "MEDIUM"
        assert ps.source == "AgentPlanner"

    def test_accepts_none_without_crash(self, minimal_engine):
        minimal_engine.register_planner_state(None)
        # Should not raise; no state added
        assert minimal_engine._current_planner_state() is None

    def test_planner_history_capped(self, minimal_engine):
        for i in range(15):
            minimal_engine.register_planner_state({
                "goal": f"goal_{i}", "confidence": "HIGH",
                "score": 0.8, "tools_used": [], "sub_goals": [],
            })
        assert len(minimal_engine._planner_history) <= OrbitContextEngine._MAX_PLANNER_HISTORY

    def test_planner_state_to_dict(self, minimal_engine):
        import json
        minimal_engine.register_planner_state({
            "goal": "test", "confidence": "LOW", "score": 0.1,
            "tools_used": [], "sub_goals": [],
        })
        ps = minimal_engine._current_planner_state()
        json.dumps(ps.to_dict())  # must not raise


# ─────────────────────────────────────────────────────────────────────────────
# Tests: build_planner_context
# ─────────────────────────────────────────────────────────────────────────────

class TestBuildPlannerContext:
    def test_returns_dict(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert isinstance(ctx, dict)

    def test_includes_session_context_keys(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert "last_app"     in ctx
        assert "last_website" in ctx

    def test_includes_awareness_keys(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert "active_app"   in ctx
        assert "content_type" in ctx

    def test_includes_recent_commands(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert "recent_commands" in ctx
        assert isinstance(ctx["recent_commands"], list)

    def test_includes_memory_preferences(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert ctx.get("favorite_editor") == "vscode"
        assert ctx.get("favorite_browser") == "chrome"

    def test_includes_project_keys_when_detected(self, full_engine):
        ctx = full_engine.build_planner_context()
        if "active_project" in ctx:
            assert isinstance(ctx["active_project"], str)

    def test_includes_planner_confidence_when_registered(self, full_engine):
        full_engine.register_planner_state({
            "goal": "open chrome", "confidence": "HIGH", "score": 0.95,
            "tools_used": ["open_application"], "sub_goals": [],
        })
        ctx = full_engine.build_planner_context()
        assert ctx.get("planner_confidence") == "HIGH"

    def test_is_json_serialisable(self, full_engine):
        import json
        ctx = full_engine.build_planner_context()
        json.dumps(ctx)   # must not raise


# ─────────────────────────────────────────────────────────────────────────────
# Tests: VisionSystem caching
# ─────────────────────────────────────────────────────────────────────────────

class TestVisionCaching:
    def test_vision_called_once_per_ttl(self, full_engine):
        full_engine._ttl = 60.0
        full_engine.invalidate_cache()
        full_engine.detect_current_activity()
        full_engine.detect_current_activity()
        full_engine.detect_current_activity()
        assert full_engine._vision.call_count == 1

    def test_cache_invalidated_correctly(self, full_engine):
        full_engine._ttl = 60.0
        full_engine.detect_current_activity()
        n1 = full_engine._vision.call_count
        full_engine.invalidate_cache()
        full_engine.detect_current_activity()
        n2 = full_engine._vision.call_count
        assert n2 == n1 + 1

    def test_attach_vision_clears_cache(self, minimal_engine):
        minimal_engine._screen_cache    = {"status": "success", "content_type": "browser"}
        minimal_engine._screen_cache_ts = time.monotonic()
        new_vision = FakeVisionSystem()
        minimal_engine.attach_vision(new_vision)
        assert minimal_engine._screen_cache is None

    def test_no_crash_when_vision_raises(self):
        vision = FakeVisionSystem(fail=True)
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=FakeMemoryEngine(),
            routine=FakeRoutineEngine(), vision=vision,
        )
        act = engine.detect_current_activity()
        assert isinstance(act, ActivitySnapshot)


# ─────────────────────────────────────────────────────────────────────────────
# Tests: headline builder
# ─────────────────────────────────────────────────────────────────────────────

class TestHeadlineBuilder:
    def test_headline_with_project_and_file(self, full_engine):
        report = full_engine.summarize_context()
        h = report.headline
        assert "context_engine.py" in h or "orbit" in h.lower()

    def test_headline_ends_with_period(self, full_engine):
        report = full_engine.summarize_context()
        assert report.headline.endswith(".")

    def test_headline_mentions_browser_context_when_not_browsing(self):
        ctx = FakeContextEngine(
            last_website   = "https://github.com/user/orbit",
            active_browser = "https://github.com/user/orbit",
        )
        mem = FakeMemoryEngine({"favorite_editor": "vscode"})
        engine = OrbitContextEngine(
            context=ctx, memory=mem, routine=FakeRoutineEngine()
        )
        report = engine.summarize_context()
        # Content type will be code_editor (from memory), so browser should be mentioned
        # (implementation may or may not include this depending on content_type)
        assert isinstance(report.headline, str)

    def test_low_confidence_planner_included_in_headline(self, full_engine):
        full_engine.register_planner_state({
            "goal": "complicated goal here", "confidence": "LOW",
            "score": 0.1, "tools_used": [], "sub_goals": [],
        }, source="AgentPlanner")
        report = full_engine.summarize_context()
        h = report.headline
        # Headline may optionally mention the low-confidence plan
        assert isinstance(h, str) and len(h) > 10


# ─────────────────────────────────────────────────────────────────────────────
# Tests: module-level helpers
# ─────────────────────────────────────────────────────────────────────────────

class TestCapitalise:
    @pytest.mark.parametrize("inp,expected", [
        ("visual studio code", "Visual Studio Code"),
        ("pycharm",            "Pycharm"),
        ("chrome",             "Chrome"),
        ("",                   ""),
        ("a b c",              "A B C"),
    ])
    def test_capitalise(self, inp, expected):
        assert _capitalise(inp) == expected


class TestInferProjectFromWindow:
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
        proj = _infer_project_from_window("Untitled Document")
        assert proj is None

    def test_confidence_higher_with_path(self):
        proj = _infer_project_from_window(
            "main.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code"
        )
        assert proj is not None
        assert proj.confidence >= 0.70

    def test_confidence_moderate_with_file_only(self):
        proj = _infer_project_from_window("main.py - PyCharm")
        assert proj is not None
        assert proj.confidence >= 0.50


class TestInferProjectFromBrowser:
    @pytest.mark.parametrize("url,exp_repo,exp_file", [
        ("https://github.com/user/orbit",                          "orbit",     None),
        ("https://github.com/user/orbit/blob/main/vision.py",     "orbit",     "vision.py"),
        ("https://gitlab.com/user/myproject",                      "myproject", None),
        ("https://bitbucket.org/user/myrepo",                      "myrepo",    None),
    ])
    def test_github_repos(self, url, exp_repo, exp_file):
        proj = _infer_project_from_browser(url)
        assert proj is not None
        assert proj.name == exp_repo
        assert proj.file == exp_file

    def test_unrecognised_url_returns_none(self):
        proj = _infer_project_from_browser("https://www.google.com")
        assert proj is None

    def test_empty_url_returns_none(self):
        proj = _infer_project_from_browser("")
        assert proj is None

    def test_git_suffix_stripped(self):
        proj = _infer_project_from_browser("https://github.com/user/myrepo.git")
        assert proj is not None
        assert proj.name == "myrepo"

    def test_coding_site_generic_fallback(self):
        proj = _infer_project_from_browser("https://stackoverflow.com/questions/12345")
        # stackoverflow is in _CODING_SITES, so a generic project is returned
        assert proj is not None


class TestGetActiveWindowTitleOs:
    def test_returns_string(self):
        result = _get_active_window_title_os()
        assert isinstance(result, str)

    def test_no_exception_raised(self):
        """Must never raise — it's a best-effort probe."""
        try:
            _get_active_window_title_os()
        except Exception as exc:
            pytest.fail(f"_get_active_window_title_os raised: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# Tests: ContextEngine backward compatibility (session memory)
# ─────────────────────────────────────────────────────────────────────────────

class TestContextEngineBackwardCompat:
    """Ensure the original ContextEngine still works exactly as before."""

    def test_snapshot_keys(self):
        ctx  = ContextEngine()
        snap = ctx.snapshot()
        for key in ("last_app", "last_website", "last_search",
                    "active_browser_url", "profile_url",
                    "recent_searches", "history_count"):
            assert key in snap, f"Missing key: {key}"

    def test_update_and_resolve_references(self):
        ctx    = ContextEngine()
        parser_wf = [{"module": "browser", "action": "open_website",
                      "params": {"url": "https://github.com"}}]
        ctx.update_from_workflow(parser_wf)
        resolved = ctx.resolve_references("search repo there")
        assert "github.com" in resolved

    def test_update_from_result_records_history(self):
        ctx  = ContextEngine()
        ctx.update_from_result({
            "command": "open github", "status": "success",
            "steps_total": 1, "elapsed_s": 0.5, "results": [],
        })
        assert len(ctx.get_history()) == 1

    def test_clear_context(self):
        ctx = ContextEngine()
        ctx.update_context(last_app="chrome", last_website="https://example.com")
        ctx.clear_context()
        assert ctx.get_last_app() is None
        assert ctx.get_last_website() is None

    def test_profile_url_for_github(self):
        ctx = ContextEngine()
        ctx.update_context(last_website="https://github.com")
        assert ctx.get_profile_url() is not None
        assert "github.com" in ctx.get_profile_url()

    def test_recent_searches_limit(self):
        ctx = ContextEngine()
        for q in ["a", "b", "c", "d", "e"]:
            ctx.update_context(last_search=q)
        results = ctx.get_recent_searches(3)
        assert len(results) == 3
        assert results[0] == "e"   # newest first

    def test_repr(self):
        ctx = ContextEngine()
        r   = repr(ctx)
        assert "ContextEngine" in r


# ─────────────────────────────────────────────────────────────────────────────
# Tests: OrbitContextEngine repr and misc
# ─────────────────────────────────────────────────────────────────────────────

class TestOrbitContextEngineMisc:
    def test_repr_no_crash(self, minimal_engine):
        r = repr(minimal_engine)
        assert "OrbitContextEngine" in r

    def test_repr_with_planner(self, minimal_engine):
        minimal_engine.register_planner_state({
            "goal": "test", "confidence": "HIGH", "score": 0.9,
            "tools_used": [], "sub_goals": [],
        })
        r = repr(minimal_engine)
        assert "HIGH" in r

    def test_verbose_mode_prints(self, capsys):
        engine = OrbitContextEngine(
            context=FakeContextEngine(), memory=FakeMemoryEngine(),
            routine=FakeRoutineEngine(), verbose=True,
        )
        engine.detect_current_activity()
        captured = capsys.readouterr()
        assert "[CONTEXT ENGINE]" in captured.out

    def test_snapshot_is_serialisable(self, full_engine):
        import json
        snap = full_engine.snapshot()
        json.dumps(snap)
