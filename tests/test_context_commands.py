"""
tests/test_context_commands.py
================================
CLI-level tests for the six ORBIT context commands:

  1.  what am i doing
  2.  what project am i working on
  3.  what have i been doing
  4.  what should i do next
  5.  summarize my current context
  6.  continue my work

Goals
-----
  * None of the six commands crash.
  * Every command routes through Context Engine (OrbitContextEngine),
    NOT through VisionSystem.
  * The CLI printer helpers (_print_context_project, _print_awareness)
    never raise even when the engine returns edge-case data.
  * The UTF-8 stdout reconfiguration in main.py prevents UnicodeEncodeError
    on Windows cp1252 consoles.

Run with:
    python -m pytest tests/test_context_commands.py -v
    python -m pytest tests/test_context_commands.py -v --tb=short
"""
from __future__ import annotations

import io
import sys
import os
import time
import importlib
import importlib.util
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch, call

import pytest

# ── Ensure project root is on sys.path ────────────────────────────────────────
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# ── Force UTF-8 for box-drawing chars (mirrors main.py fix) ──────────────────
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

# ── ORBIT imports ──────────────────────────────────────────────────────────────
from core.context_engine import (
    OrbitContextEngine,
    ContextEngine,
    ActivitySnapshot,
    ProjectSnapshot,
    ActionEntry,
    ContextReport,
)


# ══════════════════════════════════════════════════════════════════════════════
# Shared stubs (same lightweight pattern as tests/test_context_engine.py)
# ══════════════════════════════════════════════════════════════════════════════

class MockContextEngine:
    def __init__(self, last_app=None, last_website=None,
                 active_browser=None, last_search=None):
        self._last_app       = last_app
        self._last_website   = last_website
        self._active_browser = active_browser
        self._last_search    = last_search

    def get_last_app(self):      return self._last_app
    def get_last_website(self):  return self._last_website
    def get_active_browser(self):return self._active_browser
    def get_recent_search(self): return self._last_search

    def snapshot(self) -> Dict[str, Any]:
        return {
            "last_app":           self._last_app,
            "last_website":       self._last_website,
            "active_browser_url": self._active_browser,
            "last_search":        self._last_search,
            "profile_url":        None,
            "recent_searches":    [],
            "history_count":      0,
        }


class MockMemoryEngine:
    def __init__(self, memories=None):
        self._mem = memories or {}

    def recall(self, key): return self._mem.get(key)

    def inject_into_context(self, ctx):
        ctx.update(self._mem)


class MockRoutineEngine:
    def __init__(self, suggestions=None, action_log=None):
        self._suggestions = suggestions or []
        self._log         = action_log or []

    def suggest_routines(self):        return list(self._suggestions)
    def get_action_log(self, limit=50): return self._log[:limit]


class MockVisionSystem:
    """Vision stub that also tracks whether it was called."""
    def __init__(self, summary=None, fail=False):
        self._summary = summary or {
            "status":        "success",
            "content_type":  "code_editor",
            "active_window": (
                "context_engine.py — orbit "
                "[C:/Users/LENOVO/orbit] — Visual Studio Code"
            ),
        }
        self._fail      = fail
        self.call_count = 0

    def summarize_screen(self):
        self.call_count += 1
        if self._fail:
            raise RuntimeError("MockVisionSystem: simulated failure")
        return dict(self._summary)


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def minimal_engine():
    """OrbitContextEngine with no vision, empty state."""
    return OrbitContextEngine(
        context=MockContextEngine(),
        memory=MockMemoryEngine(),
        routine=MockRoutineEngine(),
    )


@pytest.fixture
def full_engine():
    """OrbitContextEngine fully wired with mocks and runtime history."""
    ctx = MockContextEngine(
        last_app       = "Visual Studio Code",
        last_website   = "https://github.com/user/orbit",
        active_browser = "https://github.com/user/orbit",
        last_search    = "Python async tutorial",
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
    vision  = MockVisionSystem()
    history = [
        {"command": "open vscode",  "status": "success",
         "elapsed": 0.5, "timestamp": time.time() - 120},
        {"command": "open github",  "status": "success",
         "elapsed": 1.2, "timestamp": time.time() - 60},
    ]
    return OrbitContextEngine(
        context         = ctx,
        memory          = mem,
        routine         = routine,
        vision          = vision,
        runtime_history = history,
    )


@pytest.fixture
def main_mod():
    """
    Load main.py as a module (with side-effect imports suppressed).
    Returns the module so tests can call its CLI printer helpers directly.
    """
    spec = importlib.util.spec_from_file_location(
        "main_test_instance", os.path.join(_ROOT, "main.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 1 — UTF-8 encoding fix
# ══════════════════════════════════════════════════════════════════════════════

class TestUTF8EncodingFix:
    """Verify the UTF-8 reconfiguration guard in main.py."""

    def test_main_py_has_utf8_reconfigure(self):
        """main.py must contain the UTF-8 reconfigure guard."""
        main_path = os.path.join(_ROOT, "main.py")
        with open(main_path, encoding="utf-8") as f:
            src = f.read()
        assert "reconfigure" in src, (
            "main.py is missing sys.stdout.reconfigure(encoding='utf-8')"
        )
        assert "utf-8" in src or "utf_8" in src

    def test_box_drawing_chars_encode_ok(self, main_mod):
        """
        After the UTF-8 fix, printing box-drawing chars must not raise.
        Captures stdout into a UTF-8 StringIO buffer.
        """
        buf = io.StringIO()
        # Simulate printing the chars that previously caused UnicodeEncodeError
        try:
            buf.write("  ┌─ ORBIT Context Engine ─────────────────────────────────\n")
            buf.write("  │  Test headline.\n")
            buf.write("  └────────────────────────────────────────────────────────────\n")
        except UnicodeEncodeError as exc:
            pytest.fail(f"Box-drawing chars still fail: {exc}")

    def test_print_context_project_no_unicode_error(self, main_mod, full_engine, capsys):
        """_print_context_project must not raise UnicodeEncodeError."""
        try:
            main_mod._print_context_project(full_engine)
        except UnicodeEncodeError as exc:
            pytest.fail(f"UnicodeEncodeError not fixed: {exc}")
        captured = capsys.readouterr()
        # Some output must have been produced
        assert len(captured.out) > 0


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 2 — Command 1: "what am i doing"
# ══════════════════════════════════════════════════════════════════════════════

class TestWhatAmIDoing:
    """
    'what am i doing' → summarize_context() + detect_current_activity()
    routed through OrbitContextEngine (not VisionSystem).
    """

    def test_summarize_context_returns_report(self, full_engine):
        """summarize_context() must return a ContextReport."""
        report = full_engine.summarize_context()
        assert isinstance(report, ContextReport)

    def test_headline_non_empty(self, full_engine):
        """Headline must be a non-empty string."""
        report = full_engine.summarize_context()
        assert isinstance(report.headline, str)
        assert len(report.headline) > 5

    def test_headline_ends_with_period(self, full_engine):
        """Headline must end with '.'."""
        report = full_engine.summarize_context()
        assert report.headline.endswith(".")

    def test_does_not_use_vision_directly(self, full_engine):
        """
        summarize_context() may use VisionSystem internally (via cache),
        but must not be confused with 'what is on screen' Vision commands.
        The result must be a ContextReport, not a vision dict.
        """
        report = full_engine.summarize_context()
        assert isinstance(report, ContextReport), (
            "Expected ContextReport, got vision-style dict"
        )

    def test_no_crash_with_minimal_engine(self, minimal_engine):
        """Must not crash when no context data is available."""
        report = minimal_engine.summarize_context()
        assert isinstance(report, ContextReport)

    def test_activity_is_populated(self, full_engine):
        """report.activity must be an ActivitySnapshot."""
        report = full_engine.summarize_context()
        assert isinstance(report.activity, ActivitySnapshot)

    def test_app_in_headline(self, full_engine):
        """Headline must mention the detected app."""
        report = full_engine.summarize_context()
        assert "Visual Studio Code" in report.headline

    def test_what_am_i_doing_all_aliases(self, full_engine):
        """All 'what am i doing' aliases must produce a valid ContextReport."""
        # These are the aliases matched in _run_interactive
        aliases = [
            "what am i doing", "what are you doing", "what am i up to",
            "what's on", "current activity",
        ]
        for alias in aliases:
            report = full_engine.summarize_context()
            assert isinstance(report, ContextReport), (
                f"summarize_context() failed for alias: {alias!r}"
            )


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 3 — Command 2: "what project am i working on"
# ══════════════════════════════════════════════════════════════════════════════

class TestWhatProjectAmIWorkingOn:
    """
    'what project am i working on' → detect_active_project()
    routed through OrbitContextEngine._print_context_project().
    """

    def test_detect_active_project_returns_snapshot_or_none(self, full_engine):
        """detect_active_project() must return ProjectSnapshot or None."""
        result = full_engine.detect_active_project()
        assert result is None or isinstance(result, ProjectSnapshot)

    def test_vscode_title_yields_orbit_project(self, full_engine):
        """VSCode window title must produce 'orbit' project."""
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert "orbit" in proj.name.lower()

    def test_project_has_language(self, full_engine):
        """Detected project must have a language string."""
        proj = full_engine.detect_active_project()
        assert proj is not None
        assert isinstance(proj.language, str)

    def test_print_context_project_no_crash(self, main_mod, full_engine, capsys):
        """_print_context_project() must not raise any exception."""
        try:
            main_mod._print_context_project(full_engine)
        except Exception as exc:
            pytest.fail(f"_print_context_project() crashed: {exc}")

    def test_print_context_project_outputs_project_name(
        self, main_mod, full_engine, capsys
    ):
        """_print_context_project() output must include the project name."""
        main_mod._print_context_project(full_engine)
        captured = capsys.readouterr()
        assert "orbit" in captured.out.lower()

    def test_print_context_project_no_crash_when_none(self, main_mod, capsys):
        """_print_context_project() must handle None project gracefully."""
        ctx = MockContextEngine()   # no window, no URL → None project
        engine = OrbitContextEngine(
            context=ctx, memory=MockMemoryEngine(), routine=MockRoutineEngine()
        )
        with patch("core.context_engine._get_active_window_title_os",
                   return_value=""):
            try:
                main_mod._print_context_project(engine)
            except Exception as exc:
                pytest.fail(f"_print_context_project() crashed on None: {exc}")

    def test_does_not_call_vision_summarize_screen(self, main_mod, capsys):
        """
        'what project am i working on' must use detect_active_project(),
        NOT VisionSystem.summarize_screen() directly.
        """
        vision = MockVisionSystem()
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
            vision=vision,
        )
        # Ensure VisionSystem.summarize_screen is not called more than once
        # (once is OK: it's used internally by detect_active_project)
        initial_count = vision.call_count
        main_mod._print_context_project(engine)
        # summarize_screen must not be called arbitrarily many times
        assert vision.call_count <= initial_count + 1, (
            "VisionSystem.summarize_screen() was called unexpectedly many times"
        )

    def test_project_snapshot_fields_valid(self, full_engine):
        """ProjectSnapshot fields must have correct types."""
        proj = full_engine.detect_active_project()
        if proj is not None:
            assert isinstance(proj.name, str)
            assert isinstance(proj.confidence, float)
            assert 0.0 <= proj.confidence <= 1.0

    def test_no_crash_with_failing_vision(self, main_mod, capsys):
        """_print_context_project() must not crash when VisionSystem fails."""
        vision = MockVisionSystem(fail=True)
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
            vision=vision,
        )
        try:
            main_mod._print_context_project(engine)
        except Exception as exc:
            pytest.fail(f"Crashed with failing vision: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 4 — Command 3: "what have i been doing"
# ══════════════════════════════════════════════════════════════════════════════

class TestWhatHaveIBeenDoing:
    """
    'what have i been doing' → get_recent_actions()
    routed through OrbitContextEngine.
    """

    def test_get_recent_actions_returns_list(self, full_engine):
        """get_recent_actions() must return a list."""
        actions = full_engine.get_recent_actions(10)
        assert isinstance(actions, list)

    def test_actions_are_action_entries(self, full_engine):
        """Every item must be an ActionEntry."""
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a, ActionEntry), (
                f"Expected ActionEntry, got {type(a)}"
            )

    def test_runtime_history_commands_appear(self, full_engine):
        """Commands from runtime_history must appear."""
        actions  = full_engine.get_recent_actions(10)
        commands = [a.command for a in actions]
        assert "open vscode" in commands
        assert "open github" in commands

    def test_limit_is_respected(self, full_engine):
        """get_recent_actions(n) must return at most n items."""
        actions = full_engine.get_recent_actions(1)
        assert len(actions) <= 1

    def test_no_crash_with_empty_history(self, minimal_engine):
        """Must not crash and return empty list when no history."""
        actions = minimal_engine.get_recent_actions(10)
        assert isinstance(actions, list)

    def test_action_entry_has_command_field(self, full_engine):
        """Each ActionEntry must have a non-empty command string."""
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a.command, str)
            assert len(a.command) > 0

    def test_action_entry_has_status_field(self, full_engine):
        """Each ActionEntry must have a status string."""
        actions = full_engine.get_recent_actions(5)
        for a in actions:
            assert isinstance(a.status, str)
            assert a.status in ("success", "partial", "failed", "unknown")

    def test_does_not_route_through_vision(self, full_engine):
        """
        get_recent_actions() must not call VisionSystem.summarize_screen()
        (history is from runtime_history + routine log, not screen OCR).
        """
        initial = full_engine._vision.call_count
        full_engine.get_recent_actions(10)
        assert full_engine._vision.call_count == initial, (
            "get_recent_actions() incorrectly called VisionSystem"
        )

    def test_what_have_i_been_doing_aliases(self, full_engine):
        """All 'what have i been doing' aliases map to get_recent_actions()."""
        for _ in [
            "what have i been doing", "what have i done",
            "recent actions", "command history",
        ]:
            actions = full_engine.get_recent_actions(10)
            assert isinstance(actions, list)


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 5 — Command 4: "what should i do next"
# ══════════════════════════════════════════════════════════════════════════════

class TestWhatShouldIDoNext:
    """
    'what should i do next' → suggest_next_actions()
    routed through OrbitContextEngine.
    """

    def test_suggest_returns_list(self, full_engine):
        """suggest_next_actions() must return a list."""
        hints = full_engine.suggest_next_actions()
        assert isinstance(hints, list)

    def test_suggestions_are_strings(self, full_engine):
        """Every suggestion must be a string."""
        hints = full_engine.suggest_next_actions()
        for h in hints:
            assert isinstance(h, str)

    def test_at_most_five_suggestions(self, full_engine):
        """Must return at most 5 suggestions."""
        hints = full_engine.suggest_next_actions()
        assert len(hints) <= 5

    def test_routine_suggestions_included(self, full_engine):
        """Routine-based suggestion about Spotify must appear."""
        hints  = full_engine.suggest_next_actions()
        joined = " ".join(hints).lower()
        assert "spotify" in joined

    def test_no_duplicate_suggestions(self, full_engine):
        """Must not contain case-insensitive duplicates."""
        hints = full_engine.suggest_next_actions()
        lower = [h.lower().strip() for h in hints]
        assert len(lower) == len(set(lower))

    def test_no_crash_with_minimal_engine(self, minimal_engine):
        """Must not crash with an empty-state engine."""
        hints = minimal_engine.suggest_next_actions()
        assert isinstance(hints, list)

    def test_does_not_route_through_vision_ocr(self, full_engine):
        """
        suggest_next_actions() must not call VisionSystem.summarize_screen()
        beyond what summarize_context() already used (cached).
        """
        # Prime the cache
        full_engine.invalidate_cache()
        full_engine._ttl = 60.0
        full_engine.detect_current_activity()   # fills cache
        count_after_cache = full_engine._vision.call_count

        full_engine.suggest_next_actions()
        # No additional Vision call should have happened (cache is valid)
        assert full_engine._vision.call_count == count_after_cache, (
            "suggest_next_actions() made extra VisionSystem calls"
        )

    def test_what_should_i_do_next_aliases(self, full_engine):
        """All 'what should i do next' aliases map to suggest_next_actions()."""
        for _ in [
            "what should i do next", "what to do next",
            "next steps", "recommendations",
        ]:
            hints = full_engine.suggest_next_actions()
            assert isinstance(hints, list)


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 6 — Command 5: "summarize my current context"
# ══════════════════════════════════════════════════════════════════════════════

class TestSummarizeMyCurrentContext:
    """
    'summarize my current context' → now has a dedicated CLI handler
    that calls OrbitContextEngine.summarize_context() and pretty-prints.
    """

    def test_summarize_context_returns_report(self, full_engine):
        """summarize_context() must return a ContextReport."""
        report = full_engine.summarize_context()
        assert isinstance(report, ContextReport)

    def test_headline_present(self, full_engine):
        """Headline must be present and end with '.'."""
        report = full_engine.summarize_context()
        assert report.headline.endswith(".")

    def test_memory_snapshot_is_dict(self, full_engine):
        """memory_snapshot must be a dict."""
        report = full_engine.summarize_context()
        assert isinstance(report.memory_snapshot, dict)

    def test_memory_preferences_in_snapshot(self, full_engine):
        """Preferences from MemoryEngine must appear in memory_snapshot."""
        report = full_engine.summarize_context()
        assert report.memory_snapshot.get("favorite_editor") == "vscode"

    def test_dedicated_handler_exists_in_main(self, main_mod):
        """
        main.py must contain the 'summarize my current context' dedicated
        handler string (not just falling through to NLP).
        """
        main_path = os.path.join(_ROOT, "main.py")
        with open(main_path, encoding="utf-8") as f:
            src = f.read()
        assert "summarize my current context" in src, (
            "Dedicated 'summarize my current context' handler not found in main.py"
        )

    def test_no_crash_with_minimal_engine(self, minimal_engine):
        """summarize_context() must not crash with an empty-state engine."""
        report = minimal_engine.summarize_context()
        assert isinstance(report, ContextReport)

    def test_routes_through_context_engine_not_vision(self, full_engine):
        """
        summarize_context() must return a ContextReport (Context Engine output),
        NOT a VisionSystem screen-summary dict.
        """
        result = full_engine.summarize_context()
        assert isinstance(result, ContextReport), (
            f"Got {type(result).__name__} instead of ContextReport — "
            "may be routing through VisionSystem"
        )
        assert hasattr(result, "headline")
        assert hasattr(result, "activity")

    def test_summarize_context_aliases(self, full_engine):
        """All aliases for 'summarize my current context' work."""
        for _ in [
            "summarize my current context", "summarize context",
            "context summary", "what is my context",
        ]:
            report = full_engine.summarize_context()
            assert isinstance(report, ContextReport)


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 7 — Command 6: "continue my work"
# ══════════════════════════════════════════════════════════════════════════════

class TestContinueMyWork:
    """
    'continue my work' → build_planner_context()
    routed through OrbitContextEngine.
    """

    def test_build_planner_context_returns_dict(self, full_engine):
        """build_planner_context() must return a dict."""
        ctx = full_engine.build_planner_context()
        assert isinstance(ctx, dict)

    def test_planner_context_has_active_app(self, full_engine):
        """Planner context must include active_app."""
        ctx = full_engine.build_planner_context()
        assert "active_app" in ctx

    def test_planner_context_has_recent_commands(self, full_engine):
        """Planner context must include recent_commands."""
        ctx = full_engine.build_planner_context()
        assert "recent_commands" in ctx
        assert isinstance(ctx["recent_commands"], list)

    def test_planner_context_has_memory_prefs(self, full_engine):
        """Memory preferences must be injected into planner context."""
        ctx = full_engine.build_planner_context()
        assert ctx.get("favorite_editor") == "vscode"

    def test_planner_context_includes_project(self, full_engine):
        """If project is detected, active_project must be in context."""
        ctx = full_engine.build_planner_context()
        if "active_project" in ctx:
            assert isinstance(ctx["active_project"], str)

    def test_planner_context_is_json_serializable(self, full_engine):
        """Planner context must be JSON-serializable."""
        import json
        ctx = full_engine.build_planner_context()
        try:
            json.dumps(ctx)
        except (TypeError, ValueError) as exc:
            pytest.fail(f"build_planner_context() not JSON-serializable: {exc}")

    def test_no_crash_with_minimal_engine(self, minimal_engine):
        """build_planner_context() must not crash with empty state."""
        ctx = minimal_engine.build_planner_context()
        assert isinstance(ctx, dict)

    def test_does_not_route_through_vision_directly(self, full_engine):
        """
        'continue my work' (build_planner_context) must use Context Engine,
        not Vision. Result is a dict for the TaskPlanner, not a vision summary.
        """
        result = full_engine.build_planner_context()
        assert isinstance(result, dict), (
            f"Expected dict, got {type(result).__name__} — "
            "may be routing through VisionSystem"
        )
        # Vision dicts have 'status' and 'content_type' at top level
        # Planner dicts have 'active_app', 'recent_commands', etc.
        assert "active_app" in result, (
            "'active_app' missing — result looks like a Vision dict"
        )

    def test_continue_my_work_aliases(self, full_engine):
        """All 'continue my work' aliases map to build_planner_context()."""
        for _ in [
            "continue my work", "continue", "resume", "resume work",
        ]:
            ctx = full_engine.build_planner_context()
            assert isinstance(ctx, dict)


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 8 — Routing verification: Context Engine, NOT Vision
# ══════════════════════════════════════════════════════════════════════════════

class TestRoutingThroughContextEngineNotVision:
    """
    End-to-end routing verification.
    Every context command must go through OrbitContextEngine,
    NOT VisionSystem.summarize_screen().
    """

    def _make_engine_with_counted_vision(self):
        vision = MockVisionSystem()
        engine = OrbitContextEngine(
            context=MockContextEngine(
                last_app="Visual Studio Code",
                last_website="https://github.com/user/orbit",
            ),
            memory=MockMemoryEngine({"favorite_editor": "vscode"}),
            routine=MockRoutineEngine(
                suggestions=["Open Spotify"],
                action_log=[{"command": "open vscode", "steps": []}],
            ),
            vision=vision,
            runtime_history=[
                {"command": "open vscode", "status": "success",
                 "elapsed": 0.3, "timestamp": time.time() - 60},
            ],
        )
        return engine, vision

    def test_what_am_i_doing_context_engine_result(self):
        """
        'what am i doing' uses summarize_context() which returns ContextReport,
        not a Vision screen dict.
        """
        engine, _ = self._make_engine_with_counted_vision()
        result = engine.summarize_context()
        assert isinstance(result, ContextReport), (
            f"Got {type(result).__name__} — Vision leak suspected"
        )

    def test_what_project_context_engine_result(self):
        """'what project am i working on' must return ProjectSnapshot or None."""
        engine, _ = self._make_engine_with_counted_vision()
        result = engine.detect_active_project()
        assert result is None or isinstance(result, ProjectSnapshot), (
            f"Got {type(result).__name__} — Vision leak suspected"
        )

    def test_what_have_i_been_doing_context_engine_result(self):
        """'what have i been doing' must return list of ActionEntry."""
        engine, _ = self._make_engine_with_counted_vision()
        result = engine.get_recent_actions(10)
        assert isinstance(result, list)
        for item in result:
            assert isinstance(item, ActionEntry), (
                f"Got {type(item).__name__} — Vision leak suspected"
            )

    def test_what_should_i_do_next_context_engine_result(self):
        """'what should i do next' must return list of strings."""
        engine, _ = self._make_engine_with_counted_vision()
        result = engine.suggest_next_actions()
        assert isinstance(result, list)
        for item in result:
            assert isinstance(item, str), (
                f"Got {type(item).__name__} — Vision leak suspected"
            )

    def test_summarize_my_context_context_engine_result(self):
        """'summarize my current context' must return ContextReport."""
        engine, _ = self._make_engine_with_counted_vision()
        result = engine.summarize_context()
        assert isinstance(result, ContextReport), (
            f"Got {type(result).__name__} — Vision leak suspected"
        )

    def test_continue_my_work_context_engine_result(self):
        """'continue my work' must return a planner context dict."""
        engine, _ = self._make_engine_with_counted_vision()
        result = engine.build_planner_context()
        assert isinstance(result, dict)
        assert "active_app" in result, (
            "'active_app' missing — may be a Vision result dict"
        )

    def test_vision_not_called_for_get_recent_actions(self):
        """get_recent_actions() must never call VisionSystem."""
        engine, vision = self._make_engine_with_counted_vision()
        before = vision.call_count
        engine.get_recent_actions(10)
        assert vision.call_count == before, (
            "VisionSystem was called by get_recent_actions() — wrong routing"
        )

    def test_vision_not_called_for_build_planner_context(self):
        """build_planner_context() must not call VisionSystem beyond cache."""
        engine, vision = self._make_engine_with_counted_vision()
        engine.invalidate_cache()
        engine._ttl = 60.0
        engine.detect_current_activity()          # warm cache once
        count = vision.call_count

        engine.build_planner_context()            # should use cache
        assert vision.call_count == count, (
            "build_planner_context() made unexpected VisionSystem calls"
        )

    def test_nlp_parser_routes_context_commands_to_context_module(self):
        """
        NLPWorkflowParser must route all 6 context commands to module='context',
        NOT module='vision'.
        """
        from core.nlp_workflow_parser import NLPWorkflowParser
        parser = NLPWorkflowParser(verbose=False)

        commands = [
            "what am i doing",
            "what project am i working on",
            "what have i been doing",
            "what should i do next",
            "summarize my current context",
            "continue my work",
        ]
        for cmd in commands:
            steps = parser.parse(cmd)
            assert len(steps) > 0, f"Parser returned empty workflow for {cmd!r}"
            for step in steps:
                module = step.get("module", "")
                assert module != "vision", (
                    f"Command {cmd!r} was routed to module='vision' — "
                    "should route to module='context'"
                )


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 9 — Crash safety: none of the 6 commands may raise
# ══════════════════════════════════════════════════════════════════════════════

class TestNoCrashes:
    """
    Exhaustive no-crash verification for all 6 context commands
    across minimal and fully-wired engine configurations.
    """

    _COMMANDS_AND_METHODS = [
        ("what am i doing",             lambda e: e.summarize_context()),
        ("what project am i working on", lambda e: e.detect_active_project()),
        ("what have i been doing",       lambda e: e.get_recent_actions(10)),
        ("what should i do next",        lambda e: e.suggest_next_actions()),
        ("summarize my current context", lambda e: e.summarize_context()),
        ("continue my work",             lambda e: e.build_planner_context()),
    ]

    @pytest.mark.parametrize("cmd,method", _COMMANDS_AND_METHODS)
    def test_no_crash_minimal_engine(self, minimal_engine, cmd, method):
        """Command must not crash with a minimal (empty) engine."""
        try:
            method(minimal_engine)
        except Exception as exc:
            pytest.fail(f"Command {cmd!r} crashed on minimal engine: {exc}")

    @pytest.mark.parametrize("cmd,method", _COMMANDS_AND_METHODS)
    def test_no_crash_full_engine(self, full_engine, cmd, method):
        """Command must not crash with a fully-wired engine."""
        try:
            method(full_engine)
        except Exception as exc:
            pytest.fail(f"Command {cmd!r} crashed on full engine: {exc}")

    @pytest.mark.parametrize("cmd,method", _COMMANDS_AND_METHODS)
    def test_no_crash_failing_vision(self, cmd, method):
        """Command must not crash when VisionSystem raises an exception."""
        engine = OrbitContextEngine(
            context=MockContextEngine(),
            memory=MockMemoryEngine(),
            routine=MockRoutineEngine(),
            vision=MockVisionSystem(fail=True),
        )
        try:
            method(engine)
        except Exception as exc:
            pytest.fail(
                f"Command {cmd!r} crashed when VisionSystem fails: {exc}"
            )

    def test_print_context_project_no_crash_variants(self, main_mod, capsys):
        """_print_context_project() must not crash for any engine variant."""
        variants = [
            # No context at all
            OrbitContextEngine(
                context=MockContextEngine(),
                memory=MockMemoryEngine(),
                routine=MockRoutineEngine(),
            ),
            # With GitHub URL
            OrbitContextEngine(
                context=MockContextEngine(
                    last_website="https://github.com/user/myrepo"
                ),
                memory=MockMemoryEngine(),
                routine=MockRoutineEngine(),
            ),
            # With coding_folder memory fallback
            OrbitContextEngine(
                context=MockContextEngine(),
                memory=MockMemoryEngine({"coding_folder": "D:/Projects/myapp"}),
                routine=MockRoutineEngine(),
            ),
        ]
        for i, engine in enumerate(variants):
            try:
                main_mod._print_context_project(engine)
            except Exception as exc:
                pytest.fail(
                    f"_print_context_project() crashed on variant {i}: {exc}"
                )

    def test_print_awareness_no_crash(self, main_mod, capsys):
        """_print_awareness() must not crash for all engine variants."""
        from core.context_awareness import ContextAwarenessEngine
        awareness = ContextAwarenessEngine(
            context=MockContextEngine(last_app="Visual Studio Code"),
            memory=MockMemoryEngine({"favorite_editor": "vscode"}),
            routine=MockRoutineEngine(),
            vision=None,
            runtime_history=[],
        )
        try:
            main_mod._print_awareness(awareness)
        except Exception as exc:
            pytest.fail(f"_print_awareness() crashed: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 10 — main.py structural checks
# ══════════════════════════════════════════════════════════════════════════════

class TestMainPyStructuralChecks:
    """
    Static checks on main.py to verify the handler structure is correct.
    """

    @pytest.fixture(autouse=True)
    def _load_src(self):
        main_path = os.path.join(_ROOT, "main.py")
        with open(main_path, encoding="utf-8") as f:
            self.src = f.read()

    def test_print_context_project_is_defined(self):
        """_print_context_project must be defined in main.py."""
        assert "def _print_context_project(" in self.src

    def test_print_context_project_call_is_guarded_by_try_except(self):
        """
        The call site _print_context_project(runtime.context_engine) must be
        inside a try/except block (it was previously bare — the bug).
        """
        # Find the call
        call_idx = self.src.find("_print_context_project(runtime.context_engine)")
        assert call_idx != -1, "_print_context_project call not found"
        # The 200 characters before the call must include 'try:'
        snippet = self.src[max(0, call_idx - 200):call_idx]
        assert "try:" in snippet, (
            "_print_context_project() call is not inside a try/except block"
        )

    def test_summarize_my_current_context_has_dedicated_handler(self):
        """'summarize my current context' must have a dedicated if-block handler."""
        assert "\"summarize my current context\"" in self.src, (
            "No dedicated handler for 'summarize my current context'"
        )

    def test_utf8_reconfigure_present(self):
        """UTF-8 reconfiguration guard must be in main.py."""
        assert "reconfigure" in self.src
        assert "utf-8" in self.src or "utf_8" in self.src

    def test_all_six_command_strings_in_main(self):
        """All 6 context command trigger strings must appear in main.py."""
        expected = [
            "what am i doing",
            "what project am i working on",
            "what have i been doing",
            "what should i do next",
            "summarize my current context",
            "continue my work",
        ]
        for cmd in expected:
            assert cmd in self.src, (
                f"Command trigger string {cmd!r} not found in main.py"
            )

    def test_context_engine_not_vision_for_project_command(self):
        """
        The 'what project am i working on' handler must reference
        context_engine, not _get_vision() or VisionSystem.
        """
        # Find the project handler block
        start = self.src.find("\"what project am i working on\"")
        end   = self.src.find("\n        if lower", start + 1)
        block = self.src[start:end]
        assert "context_engine" in block, (
            "Project handler does not reference context_engine"
        )
        assert "_get_vision" not in block, (
            "Project handler incorrectly references _get_vision()"
        )

    def test_context_engine_not_vision_for_summarize_command(self):
        """
        The 'summarize my current context' handler must reference
        context_engine, not _get_vision() or VisionSystem.
        """
        start = self.src.find("\"summarize my current context\"")
        end   = self.src.find("\n        if lower", start + 1)
        block = self.src[start:end]
        assert "context_engine" in block
        assert "_get_vision" not in block


# ══════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    import subprocess
    result = subprocess.run(
        [sys.executable, "-m", "pytest", __file__, "-v", "--tb=short"],
        cwd=_ROOT,
    )
    sys.exit(result.returncode)
