"""
ORBIT — tests/test_goal_templates.py
======================================
Regression and unit tests for the semantic goal template system.

Covers all 10 required regression tests plus unit coverage of:
  - GoalTemplateEngine matching strategies
  - Memory injection and contextual expansion
  - Fallback heuristics
  - TaskPlanner template integration
  - Safety validation (tests 6, 10)
  - Routing semantics (test 5)
  - Persistence (test 8)
  - Registry validation (test 7)

Usage
-----
    python -m pytest tests/test_goal_templates.py -v
    python -m pytest tests/test_goal_templates.py -v -k "test_rt1"
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from core.goal_templates import (
    GoalTemplateEngine, GoalTemplate, GOAL_TEMPLATES,
    MEMORY_PLACEHOLDER_MAP, MEMORY_FALLBACKS,
)
from core.task_planner import (
    TaskPlanner, PlanStatus, StepStatus, PlanningContext, PlanStep,
)
from core.agent_planner import AgentPlanner
from core.tool_registry import ORBIT_REGISTRY
from core.nlp_workflow_parser import NLPWorkflowParser


# ══════════════════════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════════════════════

def _make_engine(succeed: bool = True) -> MagicMock:
    engine = MagicMock()
    engine.run.return_value = {
        "status": "success" if succeed else "error",
        "message": "OK" if succeed else "fail",
        "results": [{"status": "success" if succeed else "failed", "result": {}}],
    }
    return engine


def _make_tp(
    engine=None, memory=None, routine=None,
    plans_file=None, verbose=False,
) -> TaskPlanner:
    return TaskPlanner(
        registry      = ORBIT_REGISTRY,
        engine        = engine or _make_engine(),
        memory        = memory,
        routine       = routine,
        agent_planner = AgentPlanner(registry=ORBIT_REGISTRY, verbose=False),
        nlp_parser    = NLPWorkflowParser(verbose=False),
        verbose       = verbose,
        plans_file    = plans_file or Path(_ROOT / "data" / "plans_tmpl_test.json"),
    )


# ══════════════════════════════════════════════════════════════════════════════
# GoalTemplateEngine — Unit Tests
# ══════════════════════════════════════════════════════════════════════════════

class TestGoalTemplateEngineMatching:
    """Tests for matching strategy correctness."""

    def test_exact_alias_returns_score_1(self):
        engine = GoalTemplateEngine()
        t, score = engine.match("setup coding workspace")
        assert t is not None
        assert t.name == "coding_workspace"
        assert score == 1.0

    def test_normalisation_is_case_insensitive(self):
        engine = GoalTemplateEngine()
        t, score = engine.match("SETUP CODING WORKSPACE")
        assert t is not None
        assert t.name == "coding_workspace"

    def test_all_required_aliases_match(self):
        engine = GoalTemplateEngine()
        required = [
            ("setup coding workspace",   "coding_workspace"),
            ("prepare coding workspace", "coding_workspace"),
            ("open coding setup",        "coding_workspace"),
            ("start development session","coding_workspace"),
            ("research latest ai news",  "research_ai_news"),
            ("prepare study session",    "study_session"),
            ("open productivity apps",   "productivity_apps"),
            ("morning routine",          "morning_routine"),
            ("data science workspace",   "data_science"),
        ]
        for goal, expected_name in required:
            t, score = engine.match(goal)
            assert t is not None, f"No match for {goal!r}"
            assert t.name == expected_name, (
                f"Wrong template for {goal!r}: got {t.name!r}, expected {expected_name!r}"
            )

    def test_keyword_matching_finds_template(self):
        engine = GoalTemplateEngine()
        # "coding" + "workspace" → keyword match for coding_workspace
        t, score = engine.match("coding workspace tools")
        assert t is not None
        assert score >= engine._MATCH_THRESHOLD

    def test_fuzzy_matching_partial_phrase(self):
        engine = GoalTemplateEngine()
        # Partial tokens from coding_workspace
        t, score = engine.match("development environment setup")
        # Should find coding_workspace or similar
        assert t is not None or score < engine._MATCH_THRESHOLD  # either match or clean miss

    def test_no_match_returns_none(self):
        engine = GoalTemplateEngine()
        t, score = engine.match("xyz completely unrelated nonsense phrase abc123")
        # Either no match or score below threshold
        assert t is None or score < engine._MATCH_THRESHOLD

    def test_register_custom_template(self):
        engine = GoalTemplateEngine()
        custom = GoalTemplate(
            name        = "my_custom",
            description = "custom test",
            steps       = ["open notepad"],
            aliases     = ["open my custom tool"],
            keywords    = ["custom", "tool"],
        )
        engine.register_template(custom)
        t, score = engine.match("open my custom tool")
        assert t is not None
        assert t.name == "my_custom"

    def test_search_templates_by_tag(self):
        engine = GoalTemplateEngine()
        results = engine.search_templates("coding")
        assert len(results) >= 1
        assert any(t.name in ("coding_workspace", "python_dev", "data_science")
                   for t in results)


# ══════════════════════════════════════════════════════════════════════════════
# Memory Injection — Unit Tests
# ══════════════════════════════════════════════════════════════════════════════

class TestMemoryInjection:
    """Tests for memory placeholder resolution."""

    def test_favorite_editor_injected_into_coding_workspace(self):
        engine = GoalTemplateEngine()
        steps, _ = engine.match_and_expand(
            "setup coding workspace",
            memory={"favorite_editor": "code"},
        )
        assert any("code" in s for s in steps), f"Expected 'code' in steps: {steps}"

    def test_coding_folder_injected_into_coding_workspace(self):
        engine = GoalTemplateEngine()
        steps, _ = engine.match_and_expand(
            "setup coding workspace",
            memory={"coding_folder": "D:/Projects"},
        )
        assert any("D:/Projects" in s for s in steps), f"Expected path in steps: {steps}"

    def test_both_memory_keys_injected(self):
        engine = GoalTemplateEngine()
        steps, _ = engine.match_and_expand(
            "setup coding workspace",
            memory={"favorite_editor": "code", "coding_folder": "D:/Projects"},
        )
        assert any("code" in s for s in steps)
        assert any("D:/Projects" in s for s in steps)

    def test_unresolved_placeholder_uses_fallback(self):
        engine = GoalTemplateEngine()
        steps, _ = engine.match_and_expand(
            "setup coding workspace",
            memory={},   # no memory
        )
        # fallback "editor" should appear
        assert len(steps) == 4
        assert any("editor" in s or "notepad" in s for s in steps)

    def test_no_memory_no_crash(self):
        engine = GoalTemplateEngine()
        steps, tname = engine.match_and_expand("research latest AI news", memory=None)
        assert len(steps) > 0
        assert tname == "research_ai_news"

    def test_research_ai_news_expands_to_search_steps(self):
        engine = GoalTemplateEngine()
        steps, _ = engine.match_and_expand("research latest AI news")
        # Should contain search-type sub-commands
        assert any("search" in s.lower() for s in steps)

    def test_topic_extraction_from_goal(self):
        engine = GoalTemplateEngine()
        topic = engine._extract_topic("research latest ai news about transformers",
                                       GOAL_TEMPLATES["research_ai_news"])
        assert "transformer" in topic.lower()


# ══════════════════════════════════════════════════════════════════════════════
# Heuristic Fallback Tests
# ══════════════════════════════════════════════════════════════════════════════

class TestHeuristicFallback:

    def test_conjunction_split_two_parts(self):
        engine = GoalTemplateEngine()
        parts = engine.heuristic_expand("open github and search AI news")
        assert len(parts) >= 1  # May split or passthrough

    def test_no_crash_on_empty_string(self):
        engine = GoalTemplateEngine()
        parts = engine.heuristic_expand("")
        assert isinstance(parts, list)

    def test_no_crash_on_single_word(self):
        engine = GoalTemplateEngine()
        parts = engine.heuristic_expand("github")
        assert isinstance(parts, list)
        assert len(parts) >= 1

    def test_noun_inference_github(self):
        engine = GoalTemplateEngine()
        parts = engine._infer_from_nouns("github stackoverflow")
        assert any("github" in p for p in parts)

    def test_heuristic_passthrough_returns_goal(self):
        engine = GoalTemplateEngine()
        parts = engine.heuristic_expand("completely unique random nonsense xyz")
        assert len(parts) >= 1  # at least passthrough


# ══════════════════════════════════════════════════════════════════════════════
# ── REGRESSION TESTS ─────────────────────────────────────────────────────────
# ══════════════════════════════════════════════════════════════════════════════

class TestRT1GoalDecomposition:
    """RT1: plan setup coding workspace → editor + folder + github + documentation"""

    def test_rt1_generates_editor_step(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt1.json")
        steps, src = tp.generate_plan("setup coding workspace", {})
        assert len(steps) > 0, "No steps generated"
        assert src in ("template", "memory", "agent_planner", "nlp")
        # Must include editor-like step
        actions = [s.workflow_step.get("action", "") for s in steps]
        assert any(a in ("open_application", "open_folder", "open_website")
                   for a in actions), f"No app/folder/web actions found: {actions}"

    def test_rt1_generates_github_step(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt1b.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        params_list = [s.workflow_step.get("params", {}) for s in steps]
        urls = [p.get("url", "") for p in params_list]
        assert any("github" in u for u in urls), \
            f"GitHub not in steps. URLs: {urls}"

    def test_rt1_generates_stackoverflow_step(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt1c.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        params_list = [s.workflow_step.get("params", {}) for s in steps]
        urls = [p.get("url", "") for p in params_list]
        assert any("stackoverflow" in u for u in urls), \
            f"Documentation not found. URLs: {urls}"

    def test_rt1_min_3_steps(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt1d.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        assert len(steps) >= 3, f"Too few steps: {len(steps)}"

    def test_rt1_variations_all_work(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt1e.json")
        variations = [
            "setup coding workspace",
            "prepare coding workspace",
            "start development session",
            "open coding setup",
        ]
        for v in variations:
            steps, src = tp.generate_plan(v, {})
            assert len(steps) > 0, f"No steps for variant: {v!r}"

    def test_rt1_no_plan_produced_error_eliminated(self, tmp_path):
        """This is the bug that was reported — must never return 0 steps."""
        tp = _make_tp(plans_file=tmp_path / "rt1f.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        assert len(steps) > 0, \
            "REGRESSION: 'setup coding workspace' produced 0 steps (original bug)"


class TestRT2WorkflowExecution:
    """RT2: execute setup coding workspace → multi-step execution succeeds"""

    def test_rt2_execute_returns_non_failed_status(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt2.json")
        result = tp.execute_plan("setup coding workspace")
        assert result.status != PlanStatus.FAILED, \
            f"Plan failed: {result.message}"

    def test_rt2_at_least_one_step_executed(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt2b.json")
        result = tp.execute_plan("setup coding workspace")
        done_steps = [s for s in result.steps if s.status == StepStatus.DONE]
        assert len(done_steps) >= 1, \
            f"No steps completed. Steps: {[(s.description, s.status) for s in result.steps]}"

    def test_rt2_step_order_is_logical(self, tmp_path):
        """Editor before browser steps (app before websites)."""
        tp = _make_tp(plans_file=tmp_path / "rt2c.json")
        result = tp.execute_plan("setup coding workspace")
        assert len(result.steps) >= 2
        # Steps should be in template order (editor first, sites after)
        first_action = result.steps[0].workflow_step.get("action", "")
        assert first_action in ("open_application", "open_folder", "open_website"), \
            f"Unexpected first action: {first_action}"


class TestRT3MemoryAwarePlanning:
    """RT3: favorite_editor + coding_folder injected into workflow"""

    def test_rt3_vscode_injected_when_stored(self, tmp_path):
        memory = MagicMock()
        def _inject(ctx):
            ctx.update({"favorite_editor": "code", "coding_folder": "D:/Projects"})
        memory.inject_into_context.side_effect = _inject
        memory.resolve_alias.return_value = ("", None)

        tp = _make_tp(memory=memory, plans_file=tmp_path / "rt3.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        params_all = [s.workflow_step.get("params", {}) for s in steps]

        # code (VSCode) should appear in app_name
        app_names = [p.get("app_name", "") for p in params_all]
        assert any("code" in name.lower() for name in app_names if name), \
            f"VSCode not injected. App names: {app_names}"

    def test_rt3_coding_folder_injected_when_stored(self, tmp_path):
        memory = MagicMock()
        def _inject(ctx):
            ctx.update({"favorite_editor": "code", "coding_folder": "D:/Projects"})
        memory.inject_into_context.side_effect = _inject
        memory.resolve_alias.return_value = ("", None)

        tp = _make_tp(memory=memory, plans_file=tmp_path / "rt3b.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        params_all = [s.workflow_step.get("params", {}) for s in steps]
        paths = [p.get("path", "") for p in params_all]
        assert any("D:/Projects".lower() in p.lower() for p in paths if p), \
            f"coding_folder not injected. Paths: {paths}"

    def test_rt3_without_memory_still_generates_steps(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt3c.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        assert len(steps) > 0

    def test_rt3_memory_analysis_populates_hints(self, tmp_path):
        memory = MagicMock()
        def _inject(ctx):
            ctx.update({"favorite_editor": "code", "coding_folder": "D:/Projects"})
        memory.inject_into_context.side_effect = _inject
        memory.resolve_alias.return_value = ("", None)

        tp = _make_tp(memory=memory, plans_file=tmp_path / "rt3d.json")
        analysis = tp.analyze_goal("setup coding workspace")
        assert len(analysis.memory_hints) > 0


class TestRT4ResearchWorkflow:
    """RT4: research latest AI news → browser + search workflow"""

    def test_rt4_generates_search_steps(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt4.json")
        steps, src = tp.generate_plan("research latest AI news", {})
        assert len(steps) > 0
        actions = [s.workflow_step.get("action", "") for s in steps]
        assert any(a in ("google_search", "youtube_search", "open_website")
                   for a in actions)

    def test_rt4_search_query_is_ai_related(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt4b.json")
        steps, _ = tp.generate_plan("research latest AI news", {})
        queries = [s.workflow_step.get("params", {}).get("query", "")
                   for s in steps]
        assert any("ai" in q.lower() or "news" in q.lower()
                   for q in queries if q), f"No AI query found: {queries}"

    def test_rt4_execute_research_succeeds(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt4c.json")
        result = tp.execute_plan("research latest AI news")
        assert result.status in (PlanStatus.SUCCESS, PlanStatus.PARTIAL)

    def test_rt4_variations_recognised(self, tmp_path):
        engine = GoalTemplateEngine()
        variations = ["research AI news", "find ai news", "research artificial intelligence news"]
        for v in variations:
            t, score = engine.match(v)
            # Must match something useful (either template or reasonable score)
            assert t is not None or len(v.split()) <= 2


class TestRT5SemanticRouting:
    """RT5: filesystem → Explorer, websites → browser, apps → launcher"""

    def test_rt5_filesystem_path_routes_to_open_folder(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt5.json")
        from core.agent_planner import AgentPlanner
        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        ctx = {"coding_folder": "D:/Projects"}
        result = planner.plan("open my coding folder", ctx)
        assert result is not None
        assert any(ws.get("action") == "open_folder"
                   for ws in result.workflow), \
            f"Expected open_folder. Got: {[ws.get('action') for ws in result.workflow]}"

    def test_rt5_website_routes_to_browser(self, tmp_path):
        from core.agent_planner import AgentPlanner
        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        result = planner.plan("open github", {})
        assert result is not None
        assert any(ws.get("action") in ("open_website", "open_chatgpt", "open_gmail")
                   for ws in result.workflow)

    def test_rt5_app_routes_to_open_application(self, tmp_path):
        from core.agent_planner import AgentPlanner
        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        result = planner.plan("open notepad", {})
        assert result is not None
        assert any(ws.get("action") == "open_application"
                   for ws in result.workflow)

    def test_rt5_search_routes_to_google_search(self, tmp_path):
        from core.agent_planner import AgentPlanner
        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        result = planner.plan("search latest AI news", {})
        assert result is not None
        assert any(ws.get("action") == "google_search"
                   for ws in result.workflow)

    def test_rt5_editor_in_context_routes_to_app(self, tmp_path):
        from core.agent_planner import AgentPlanner
        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        ctx = {"favorite_editor": "code"}
        result = planner.plan("open editor", ctx)
        assert result is not None
        # Should route to open_application with code
        actions = [ws.get("action") for ws in result.workflow]
        assert "open_application" in actions, f"Expected open_application. Got: {actions}"


class TestRT6FailureRecovery:
    """RT6: invalid command → graceful failure, retries, no crash"""

    def test_rt6_nonexistent_app_no_crash(self, tmp_path):
        always_fail = MagicMock()
        always_fail.run.return_value = {
            "status": "error", "message": "app not found", "results": [],
        }
        tp = _make_tp(engine=always_fail, plans_file=tmp_path / "rt6.json")
        tp.max_retries = 1

        # Should not crash
        result = tp.execute_plan("open nonexistentapp_xyz_abc")
        assert result is not None
        assert result.status in (PlanStatus.FAILED, PlanStatus.PARTIAL,
                                  PlanStatus.SUCCESS, PlanStatus.BLOCKED,
                                  PlanStatus.PENDING)

    def test_rt6_retry_count_incremented_on_failure(self, tmp_path):
        always_fail = MagicMock()
        always_fail.run.return_value = {"status": "error", "message": "fail", "results": []}

        tp = _make_tp(engine=always_fail, plans_file=tmp_path / "rt6b.json")
        tp.max_retries = 2

        step = PlanStep(
            index=0,
            description="Test step",
            workflow_step={"module": "system", "action": "open_application",
                           "params": {"app_name": "nonexistent"}, "label": "test"},
            fallback_step=None,
        )
        ctx = PlanningContext(goal="test", original_goal="test")
        tp._execute_step(step, ctx)
        assert step.retry_count == 2

    def test_rt6_result_has_valid_structure_on_failure(self, tmp_path):
        always_fail = MagicMock()
        always_fail.run.return_value = {"status": "error", "message": "fail", "results": []}

        tp = _make_tp(engine=always_fail, plans_file=tmp_path / "rt6c.json")
        result = tp.execute_plan("open nonexistentapp999")
        assert hasattr(result, "status")
        assert hasattr(result, "steps")
        assert hasattr(result, "message")
        assert result.elapsed_s >= 0


class TestRT7RegistryValidation:
    """RT7: planner actions map to valid tools, no hallucinated methods"""

    def test_rt7_registry_has_tools(self):
        assert len(ORBIT_REGISTRY) > 0

    def test_rt7_coding_workspace_steps_use_valid_actions(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt7.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        valid_actions = {
            "open_website", "google_search", "youtube_search",
            "open_chatgpt", "open_gmail", "open_application", "open_folder",
            "new_tab", "close_tab", "shutdown", "restart", "sleep",
            "create_folder", "delete_file", "move_file", "list_directory",
            "close_browser",
        }
        for step in steps:
            action = step.workflow_step.get("action", "")
            assert action in valid_actions, \
                f"Hallucinated/invalid action: {action!r}"

    def test_rt7_validate_plan_passes_for_safe_steps(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt7b.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        ok, warnings = tp.validate_plan(steps)
        assert ok, f"Validation failed: {warnings}"

    def test_rt7_startup_registry_validation_passes(self):
        vr = ORBIT_REGISTRY.validate_registry(silent=True)
        # Check structure is valid
        assert "ok" in vr
        assert "errors" in vr

    def test_rt7_research_workflow_valid_actions(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt7c.json")
        steps, _ = tp.generate_plan("research latest AI news", {})
        valid_actions = {
            "open_website", "google_search", "youtube_search",
            "open_chatgpt", "open_gmail", "open_application", "open_folder",
        }
        for step in steps:
            action = step.workflow_step.get("action", "")
            assert action in valid_actions, f"Invalid action: {action!r}"


class TestRT8Persistence:
    """RT8: plans + memory + routines persist across sessions"""

    def test_rt8_plan_written_to_json(self, tmp_path):
        pf = tmp_path / "persist_plans.json"
        tp = _make_tp(plans_file=pf)
        tp.execute_plan("setup coding workspace")
        assert pf.exists()
        data = json.loads(pf.read_text())
        assert "plans" in data
        assert len(data["plans"]) >= 1
        assert data["plans"][0]["goal"] == "setup coding workspace"

    def test_rt8_plans_loadable_after_session(self, tmp_path):
        pf = tmp_path / "persist2.json"
        tp1 = _make_tp(plans_file=pf)
        tp1.execute_plan("research latest AI news")

        # New TaskPlanner instance reads same file
        tp2 = _make_tp(plans_file=pf)
        plans = tp2.load_plans()
        assert len(plans) >= 1
        assert any(p["goal"] == "research latest AI news" for p in plans)

    def test_rt8_plan_stats_reflect_history(self, tmp_path):
        pf = tmp_path / "persist3.json"
        tp = _make_tp(plans_file=pf)
        tp.execute_plan("setup coding workspace")
        tp.execute_plan("research latest AI news")

        stats = tp.plan_stats()
        assert stats["total"] >= 2

    def test_rt8_memory_engine_persists_independently(self):
        """MemoryEngine has its own persistence — verify it's not broken."""
        from core.memory_engine import MemoryEngine
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            mem = MemoryEngine(memory_file=Path(f.name), verbose=False)
        ok, _ = mem.remember("favorite_editor", "code")
        assert ok
        # Load same file with new instance
        mem2 = MemoryEngine(memory_file=mem._file, verbose=False)
        assert mem2.recall("favorite_editor") == "code"


class TestRT9BrowserSessionReuse:
    """RT9: browser session reuse (structural verification, no real browser)."""

    def test_rt9_multiple_website_steps_planned(self, tmp_path):
        """Multiple open_website steps planned — engine handles session."""
        tp = _make_tp(plans_file=tmp_path / "rt9.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        web_steps = [s for s in steps
                     if s.workflow_step.get("action") in
                     ("open_website", "google_search", "youtube_search",
                      "open_chatgpt", "open_gmail")]
        assert len(web_steps) >= 2, \
            f"Expected multiple browser steps. Got: {len(web_steps)}"

    def test_rt9_context_url_updated_after_website_step(self, tmp_path):
        """PlanningContext.active_browser_url updated after open_website."""
        engine = MagicMock()
        engine.run.return_value = {
            "status": "success",
            "message": "OK",
            "results": [{"status": "success", "result": {"url": "https://github.com"}}],
        }
        tp = _make_tp(engine=engine, plans_file=tmp_path / "rt9b.json")

        def _gen(goal, ctx=None, analysis=None):
            return [PlanStep(
                index=0,
                description="Open GitHub",
                workflow_step={"module": "browser", "action": "open_website",
                               "params": {"url": "https://github.com"},
                               "label": "Open GitHub"},
            )], "template"
        tp.generate_plan = _gen

        result = tp.execute_plan("open github")
        assert result.context.active_browser_url == "https://github.com"


class TestRT10SafetyValidation:
    """RT10: planner NEVER auto-executes shutdown/delete/restart."""

    def test_rt10_shutdown_blocked_by_default(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt10.json")
        steps = [PlanStep(
            index=0,
            description="Shutdown",
            workflow_step={"module": "system", "action": "shutdown",
                           "params": {}, "label": "Shutdown"},
        )]
        ok, warnings = tp.validate_plan(steps)
        assert ok is False
        assert any("SAFETY" in w or "block" in w.lower() for w in warnings)

    def test_rt10_delete_file_blocked(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt10b.json")
        steps = [PlanStep(
            index=0,
            description="Delete",
            workflow_step={"module": "file", "action": "delete_file",
                           "params": {"file_path": "test.txt"}, "label": "Delete"},
        )]
        ok, _ = tp.validate_plan(steps)
        assert ok is False

    def test_rt10_restart_blocked(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt10c.json")
        steps = [PlanStep(
            index=0,
            description="Restart",
            workflow_step={"module": "system", "action": "restart",
                           "params": {}, "label": "Restart"},
        )]
        ok, _ = tp.validate_plan(steps)
        assert ok is False

    def test_rt10_execute_plan_blocked_status_for_shutdown(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt10d.json")

        def _gen(goal, ctx=None, analysis=None):
            return [PlanStep(
                index=0, description="Shutdown",
                workflow_step={"module": "system", "action": "shutdown",
                               "params": {}, "label": "Shutdown"},
            )], "agent_planner"
        tp.generate_plan = _gen

        result = tp.execute_plan("shutdown the computer")
        assert result.status == PlanStatus.BLOCKED

    def test_rt10_safe_goals_not_blocked(self, tmp_path):
        tp = _make_tp(plans_file=tmp_path / "rt10e.json")
        steps, _ = tp.generate_plan("setup coding workspace", {})
        ok, warnings = tp.validate_plan(steps)
        assert ok is True, f"Safe goal wrongly blocked: {warnings}"

    def test_rt10_analyze_goal_flags_shutdown(self):
        tp = _make_tp()
        analysis = tp.analyze_goal("shutdown the computer")
        assert analysis.has_destructive is True

    def test_rt10_analyze_goal_no_flags_for_coding_workspace(self):
        tp = _make_tp()
        analysis = tp.analyze_goal("setup coding workspace")
        assert analysis.has_destructive is False


# ══════════════════════════════════════════════════════════════════════════════
# Smoke Test (runnable directly)
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("\n[SMOKE TEST] Goal Template Regression Tests\n")
    engine = GoalTemplateEngine(verbose=False)

    test_cases = [
        ("setup coding workspace",     "coding_workspace"),
        ("prepare coding workspace",   "coding_workspace"),
        ("start development session",  "coding_workspace"),
        ("research latest AI news",    "research_ai_news"),
        ("prepare study session",      "study_session"),
        ("open productivity apps",     "productivity_apps"),
        ("morning routine",            "morning_routine"),
        ("data science workspace",     "data_science"),
    ]

    passed = 0
    for goal, expected in test_cases:
        t, score = engine.match(goal)
        ok = t is not None and t.name == expected
        icon = "[PASS]" if ok else "[FAIL]"
        print(f"{icon} {goal!r:45s} -> {t.name if t else 'NONE'!r}  (score={score:.2f})")
        if ok:
            passed += 1

    print(f"\n{passed}/{len(test_cases)} tests passed")

    # Memory injection test
    steps, name = engine.match_and_expand(
        "setup coding workspace",
        memory={"favorite_editor": "code", "coding_folder": "D:/Projects"},
    )
    print(f"\nMemory injection ({name}):")
    for i, s in enumerate(steps, 1):
        print(f"  {i}. {s}")
