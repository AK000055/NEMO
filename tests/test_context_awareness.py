"""
tests/test_context_awareness.py
================================
Unit tests for ContextAwarenessEngine.

All external dependencies (ContextEngine, MemoryEngine, RoutineEngine,
VisionSystem) are replaced with lightweight fakes so tests run without
any OS or network calls.

Run with:
    python -m pytest tests/test_context_awareness.py -v
"""
from __future__ import annotations

import sys
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

# Ensure project root is on the path so imports work from any CWD
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest

from core.context_awareness import (
    ContextAwarenessEngine,
    ActivityContext,
    ProjectContext,
    ActionRecord,
    ContextSummary,
)


# ─────────────────────────────────────────────────────────────────────────────
# Fake / stub dependencies
# ─────────────────────────────────────────────────────────────────────────────

class FakeContextEngine:
    """Minimal ContextEngine stub."""
    def __init__(
        self,
        last_app:      Optional[str] = None,
        last_website:  Optional[str] = None,
        active_browser: Optional[str] = None,
    ):
        self._last_app      = last_app
        self._last_website  = last_website
        self._active_browser = active_browser

    def get_last_app(self) -> Optional[str]:
        return self._last_app

    def get_last_website(self) -> Optional[str]:
        return self._last_website

    def get_active_browser(self) -> Optional[str]:
        return self._active_browser

    def snapshot(self) -> Dict[str, Any]:
        return {
            "last_app":          self._last_app,
            "last_website":      self._last_website,
            "active_browser_url": self._active_browser,
            "history_count":     0,
            "last_search":       None,
            "profile_url":       None,
        }


class FakeMemoryEngine:
    """Minimal MemoryEngine stub backed by a plain dict."""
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
        self._log = action_log or []

    def suggest_routines(self) -> List[str]:
        return list(self._suggestions)

    def get_action_log(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self._log[:limit]


class FakeVisionSystem:
    """Minimal VisionSystem stub that returns a canned screen summary."""
    def __init__(self, summary: Optional[Dict[str, Any]] = None):
        self._summary = summary or {
            "status":        "success",
            "content_type":  "code_editor",
            "active_window": "main.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code",
            "window_count":  3,
            "ocr_regions":   42,
            "summary":       "Code editor open with Python file",
        }
        self.call_count = 0

    def summarize_screen(self) -> Dict[str, Any]:
        self.call_count += 1
        return dict(self._summary)


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def minimal_engine():
    """ContextAwarenessEngine with no VisionSystem and empty state."""
    return ContextAwarenessEngine(
        context = FakeContextEngine(),
        memory  = FakeMemoryEngine(),
        routine = FakeRoutineEngine(),
    )


@pytest.fixture
def full_engine():
    """ContextAwarenessEngine with all fakes populated."""
    ctx = FakeContextEngine(
        last_app     = "Visual Studio Code",
        last_website = "https://github.com/some-user/orbit",
        active_browser = "https://github.com/some-user/orbit",
    )
    mem = FakeMemoryEngine({
        "favorite_editor":  "vscode",
        "favorite_browser": "chrome",
        "coding_folder":    "C:/Users/LENOVO/orbit",
    })
    routine = FakeRoutineEngine(
        suggestions = ["Open Spotify (you usually open it now)", "Run your 'morning' routine?"],
        action_log  = [
            {"command": "open github", "steps": []},
            {"command": "search AI news", "steps": []},
        ],
    )
    vision = FakeVisionSystem()
    history = [
        {"command": "open vscode", "status": "success", "steps": 1, "elapsed": 0.5},
        {"command": "open github", "status": "success", "steps": 1, "elapsed": 1.2},
    ]
    return ContextAwarenessEngine(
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
    def test_returns_activity_context(self, minimal_engine):
        act = minimal_engine.detect_current_activity()
        assert isinstance(act, ActivityContext)

    def test_app_falls_back_to_desktop_when_empty(self, minimal_engine):
        act = minimal_engine.detect_current_activity()
        # No vision, no context, no memory → fallback to "the desktop"
        assert act.app is not None
        assert isinstance(act.app, str)

    def test_app_resolved_from_vision(self, full_engine):
        act = full_engine.detect_current_activity()
        assert "Visual Studio Code" in act.app

    def test_content_type_code_editor_from_vision(self, full_engine):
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

    def test_browser_url_injected_from_context(self):
        ctx = FakeContextEngine(active_browser="https://github.com")
        engine = ContextAwarenessEngine(
            context = ctx,
            memory  = FakeMemoryEngine(),
            routine = FakeRoutineEngine(),
        )
        act = engine.detect_current_activity()
        assert act.browser_url == "https://github.com"

    def test_app_from_memory_when_no_vision_or_context(self):
        mem = FakeMemoryEngine({"favorite_editor": "pycharm"})
        engine = ContextAwarenessEngine(
            context = FakeContextEngine(),
            memory  = mem,
            routine = FakeRoutineEngine(),
        )
        act = engine.detect_current_activity()
        assert "Pycharm" in act.app or "pycharm" in act.app.lower()


# ─────────────────────────────────────────────────────────────────────────────
# Tests: detect_active_project
# ─────────────────────────────────────────────────────────────────────────────

class TestDetectActiveProject:
    def test_returns_project_or_none(self, minimal_engine):
        result = minimal_engine.detect_active_project()
        assert result is None or isinstance(result, ProjectContext)

    def test_project_extracted_from_vscode_title(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        # The window title contains "orbit"
        assert "orbit" in proj.name.lower()

    def test_file_extracted_from_title(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.file == "main.py"

    def test_language_inferred_from_file_extension(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.language == "Python"

    def test_path_extracted_from_bracket_pattern(self, full_engine):
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert proj.path is not None
        assert "orbit" in proj.path.lower()

    def test_github_url_project_detection(self):
        ctx = FakeContextEngine(last_website="https://github.com/myuser/myproject")
        engine = ContextAwarenessEngine(
            context = ctx,
            memory  = FakeMemoryEngine(),
            routine = FakeRoutineEngine(),
        )
        proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "myproject"

    def test_github_url_with_file(self):
        ctx = FakeContextEngine(
            last_website="https://github.com/user/orbit/blob/main/modules/vision.py"
        )
        engine = ContextAwarenessEngine(
            context = ctx,
            memory  = FakeMemoryEngine(),
            routine = FakeRoutineEngine(),
        )
        proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "orbit"
        assert proj.file == "vision.py"

    def test_fallback_to_coding_folder_memory(self):
        mem = FakeMemoryEngine({"coding_folder": "D:/Projects/myapp"})
        engine = ContextAwarenessEngine(
            context = FakeContextEngine(),
            memory  = mem,
            routine = FakeRoutineEngine(),
        )
        proj = engine.detect_active_project()
        assert proj is not None
        assert proj.name == "myapp"

    def test_no_project_when_no_data(self, minimal_engine):
        proj = minimal_engine.detect_active_project()
        # Should return None or have low confidence
        if proj is not None:
            assert proj.confidence < 0.5


# ─────────────────────────────────────────────────────────────────────────────
# Tests: summarize_context
# ─────────────────────────────────────────────────────────────────────────────

class TestSummarizeContext:
    def test_returns_context_summary(self, full_engine):
        summary = full_engine.summarize_context()
        assert isinstance(summary, ContextSummary)

    def test_headline_is_non_empty_string(self, full_engine):
        summary = full_engine.summarize_context()
        assert isinstance(summary.headline, str)
        assert len(summary.headline) > 10

    def test_headline_contains_app(self, full_engine):
        summary = full_engine.summarize_context()
        assert "Visual Studio Code" in summary.headline

    def test_headline_ends_with_period(self, full_engine):
        summary = full_engine.summarize_context()
        assert summary.headline.endswith(".")

    def test_minimal_engine_produces_summary(self, minimal_engine):
        summary = minimal_engine.summarize_context()
        assert isinstance(summary.headline, str)
        assert len(summary.headline) > 5

    def test_to_dict_is_serialisable(self, full_engine):
        import json
        summary = full_engine.summarize_context()
        d = summary.to_dict()
        s = json.dumps(d)   # should not raise
        assert isinstance(s, str)

    def test_timestamp_is_recent(self, full_engine):
        before = time.time()
        summary = full_engine.summarize_context()
        after   = time.time()
        assert before - 1 <= summary.timestamp <= after + 1


# ─────────────────────────────────────────────────────────────────────────────
# Tests: get_recent_actions
# ─────────────────────────────────────────────────────────────────────────────

class TestGetRecentActions:
    def test_returns_list(self, full_engine):
        actions = full_engine.get_recent_actions()
        assert isinstance(actions, list)

    def test_respects_n_limit(self, full_engine):
        actions = full_engine.get_recent_actions(3)
        assert len(actions) <= 3

    def test_action_records_have_correct_fields(self, full_engine):
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a, ActionRecord)
            assert isinstance(a.command, str)
            assert isinstance(a.status, str)
            assert isinstance(a.elapsed, float)

    def test_pulls_from_runtime_history(self, full_engine):
        actions = full_engine.get_recent_actions(5)
        commands = [a.command for a in actions]
        # Both history entries should appear
        assert "open vscode" in commands
        assert "open github" in commands

    def test_fallback_to_routine_log(self):
        routine = FakeRoutineEngine(
            action_log=[{"command": "search AI news", "steps": []}]
        )
        history = []
        engine = ContextAwarenessEngine(
            context         = FakeContextEngine(),
            memory          = FakeMemoryEngine(),
            routine         = routine,
            runtime_history = history,
        )
        actions = engine.get_recent_actions(5)
        commands = [a.command for a in actions]
        assert "search AI news" in commands

    def test_no_duplicate_commands(self, full_engine):
        # "open github" appears in both history AND routine log
        # It should not be duplicated
        actions = full_engine.get_recent_actions(10)
        commands = [a.command for a in actions]
        assert commands.count("open github") == 1

    def test_empty_history_returns_empty_list(self, minimal_engine):
        actions = minimal_engine.get_recent_actions(5)
        assert isinstance(actions, list)
        assert len(actions) == 0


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

    def test_routine_engine_suggestions_included(self, full_engine):
        hints = full_engine.suggest_next_actions()
        # At least one routine suggestion should appear
        routine_hints = ["Open Spotify (you usually open it now)", "Run your 'morning' routine?"]
        assert any(any(rh.lower()[:15] in h.lower() for h in hints) for rh in routine_hints)

    def test_code_editor_activity_hints(self, full_engine):
        # full_engine has content_type = code_editor
        hints = full_engine.suggest_next_actions()
        hint_text = " ".join(hints).lower()
        # Should suggest terminal or github
        assert "terminal" in hint_text or "github" in hint_text

    def test_no_duplicates(self, full_engine):
        hints = full_engine.suggest_next_actions()
        lower_hints = [h.lower() for h in hints]
        assert len(lower_hints) == len(set(lower_hints))

    def test_memory_based_hint_when_no_editor_active(self):
        mem = FakeMemoryEngine({"favorite_editor": "sublime text"})
        engine = ContextAwarenessEngine(
            context = FakeContextEngine(),
            memory  = mem,
            routine = FakeRoutineEngine(),
        )
        hints = engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "sublime" in joined


# ─────────────────────────────────────────────────────────────────────────────
# Tests: build_planner_context
# ─────────────────────────────────────────────────────────────────────────────

class TestBuildPlannerContext:
    def test_returns_dict(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert isinstance(ctx, dict)

    def test_includes_context_engine_keys(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert "last_app"     in ctx
        assert "last_website" in ctx

    def test_includes_awareness_keys(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert "active_app"   in ctx
        assert "content_type" in ctx

    def test_includes_project_keys_when_project_detected(self, full_engine):
        ctx = full_engine.build_planner_context()
        # full_engine's vision returns a title with "orbit"
        if "active_project" in ctx:
            assert isinstance(ctx["active_project"], str)

    def test_includes_recent_commands(self, full_engine):
        ctx = full_engine.build_planner_context()
        assert "recent_commands" in ctx
        assert isinstance(ctx["recent_commands"], list)

    def test_includes_memory_preferences(self, full_engine):
        ctx = full_engine.build_planner_context()
        # Memory injected via inject_into_context
        assert ctx.get("favorite_editor") == "vscode"
        assert ctx.get("favorite_browser") == "chrome"


# ─────────────────────────────────────────────────────────────────────────────
# Tests: screen summary caching
# ─────────────────────────────────────────────────────────────────────────────

class TestScreenSummaryCache:
    def test_vision_called_once_per_ttl(self, full_engine):
        """Multiple calls within the TTL window should only call VisionSystem once."""
        full_engine._ttl = 60.0   # long TTL for test
        full_engine.invalidate_cache()
        full_engine.detect_current_activity()
        full_engine.detect_current_activity()
        full_engine.detect_current_activity()
        # VisionSystem should only be called once
        assert full_engine._vision.call_count == 1

    def test_cache_invalidated_correctly(self, full_engine):
        full_engine._ttl = 60.0
        full_engine.detect_current_activity()
        n1 = full_engine._vision.call_count
        full_engine.invalidate_cache()
        full_engine.detect_current_activity()
        n2 = full_engine._vision.call_count
        assert n2 == n1 + 1

    def test_no_crash_when_vision_raises(self):
        class FailingVision:
            def summarize_screen(self):
                raise RuntimeError("OCR engine failed")

        engine = ContextAwarenessEngine(
            context = FakeContextEngine(),
            memory  = FakeMemoryEngine(),
            routine = FakeRoutineEngine(),
            vision  = FailingVision(),
        )
        # Should not raise — degrades gracefully
        act = engine.detect_current_activity()
        assert isinstance(act, ActivityContext)


# ─────────────────────────────────────────────────────────────────────────────
# Tests: private helpers
# ─────────────────────────────────────────────────────────────────────────────

class TestInferAppFromWindow:
    @pytest.mark.parametrize("title,expected_fragment", [
        ("main.py — orbit [C:/path] — Visual Studio Code", "Visual Studio Code"),
        ("GitHub - Google Chrome",                         "Google Chrome"),
        ("PowerShell 7 (x64)",                            "PowerShell"),
        ("File Explorer",                                  "File Explorer"),
        ("Spotify Premium",                                "Spotify"),
    ])
    def test_known_apps(self, minimal_engine, title, expected_fragment):
        result = minimal_engine._infer_app_from_window(title)
        assert expected_fragment in result

    def test_empty_title_returns_unknown(self, minimal_engine):
        assert minimal_engine._infer_app_from_window("") == "Unknown"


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
    ])
    def test_extraction(self, minimal_engine, title, exp_name, exp_file, exp_lang):
        proj = minimal_engine._infer_project_from_window(title)
        assert proj is not None
        if exp_name is not None:
            assert exp_name.lower() in proj.name.lower()
        assert proj.file == exp_file
        assert proj.language == exp_lang

    def test_plain_text_title_returns_none(self, minimal_engine):
        proj = minimal_engine._infer_project_from_window("Untitled Document")
        # No file extension → should return None
        assert proj is None


class TestInferProjectFromBrowser:
    @pytest.mark.parametrize("url,exp_repo,exp_file", [
        ("https://github.com/user/orbit", "orbit", None),
        ("https://github.com/user/orbit/blob/main/vision.py", "orbit", "vision.py"),
        ("https://gitlab.com/user/myproject", "myproject", None),
    ])
    def test_github_repos(self, minimal_engine, url, exp_repo, exp_file):
        proj = minimal_engine._infer_project_from_browser(url)
        assert proj is not None
        assert proj.name == exp_repo
        assert proj.file == exp_file

    def test_unrecognised_url_returns_none(self, minimal_engine):
        proj = minimal_engine._infer_project_from_browser("https://www.google.com")
        assert proj is None

    def test_empty_url_returns_none(self, minimal_engine):
        proj = minimal_engine._infer_project_from_browser("")
        assert proj is None
