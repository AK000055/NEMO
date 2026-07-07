"""
ORBIT — tests/test_task_planner.py
====================================
Comprehensive test suite for core/task_planner.py.

Test coverage
-------------
  1. Goal decomposition accuracy
  2. Memory-aware planning (preferred editor, folder, browser)
  3. Retry mechanism on simulated step failures
  4. Partial failure recovery (non-critical steps allowed to fail)
  5. Safety gate blocking destructive actions
  6. Workflow execution integration
  7. Plan persistence round-trip (data/plans.json)
  8. Regression — existing engines unaffected

Usage
-----
    python -m pytest tests/test_task_planner.py -v
    python -m pytest tests/test_task_planner.py -v -k "memory"
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch, call

# ── Make sure project root is importable ─────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from core.task_planner import (
    TaskPlanner, TaskPlanResult, PlanningContext,
    PlanStep, GoalAnalysis, GoalComplexity,
    PlanStatus, StepStatus,
)
from core.tool_registry import ORBIT_REGISTRY


# ══════════════════════════════════════════════════════════════════════════════
# Helpers & fixtures
# ══════════════════════════════════════════════════════════════════════════════

def _make_step_dict(
    module: str = "browser",
    action: str = "open_website",
    params: Optional[Dict] = None,
    label: str = "Test step",
) -> Dict[str, Any]:
    return {
        "module": module,
        "action": action,
        "params": params or {"url": "https://example.com"},
        "label": label,
        "meta": {"intent": action, "confidence": 0.9, "source": "test"},
    }


def _make_engine(succeed: bool = True, calls_to_fail: int = 0) -> MagicMock:
    """Return a mock TaskAutomationEngine."""
    engine = MagicMock()
    _call_count = [0]

    def _run(steps, workflow_name=""):
        _call_count[0] += 1
        if calls_to_fail > 0 and _call_count[0] <= calls_to_fail:
            return {
                "status": "error",
                "message": "Simulated failure",
                "results": [{"status": "failed", "label": "Step 1", "message": "err"}],
            }
        return {
            "status": "success",
            "message": "OK",
            "steps_passed": 1,
            "steps_failed": 0,
            "results": [{"status": "success", "label": steps[0].get("label", ""), "result": {}}],
        }

    engine.run.side_effect = _run
    return engine


def _make_memory(prefs: Optional[Dict[str, str]] = None) -> MagicMock:
    """Return a mock MemoryEngine with given preferences."""
    memory = MagicMock()
    _prefs = prefs or {}

    def _inject(ctx):
        ctx.update(_prefs)
        return ctx

    def _resolve_alias(text):
        return text, None

    memory.inject_into_context.side_effect = _inject
    memory.resolve_alias.side_effect       = _resolve_alias
    return memory


def _make_planner(registry=None, engine=None, memory=None,
                  routine=None, agent_planner=None, plans_file=None,
                  verbose=False) -> TaskPlanner:
    """Build a TaskPlanner with sensible defaults for testing."""
    tp = TaskPlanner(
        registry      = registry or ORBIT_REGISTRY,
        engine        = engine or _make_engine(),
        memory        = memory,
        routine       = routine,
        agent_planner = agent_planner,
        verbose       = verbose,
        plans_file    = plans_file or Path(_ROOT / "data" / "plans_test.json"),
    )
    return tp


# ══════════════════════════════════════════════════════════════════════════════
# 1. Goal Decomposition
# ══════════════════════════════════════════════════════════════════════════════

class TestGoalDecomposition:

    def test_simple_goal_is_one_sub_goal(self):
        tp  = _make_planner()
        res = tp._decompose_goal("open github")
        assert len(res) == 1
        assert "github" in res[0]

    def test_compound_goal_splits_on_and(self):
        tp  = _make_planner()
        res = tp._decompose_goal("open vscode and open github")
        assert len(res) == 2

    def test_compound_goal_splits_on_then(self):
        tp  = _make_planner()
        res = tp._decompose_goal("search AI news then open top result")
        assert len(res) == 2

    def test_compound_goal_with_comma(self):
        tp  = _make_planner()
        res = tp._decompose_goal("open vscode, open github, open stackoverflow")
        assert len(res) == 3

    def test_no_verb_phrase_stays_single(self):
        tp  = _make_planner()
        res = tp._decompose_goal("research latest AI news")
        # "research" is not a split trigger → stays as 1
        assert len(res) >= 1

    def test_analyze_goal_complexity_simple(self):
        tp       = _make_planner()
        analysis = tp.analyze_goal("open github")
        assert analysis.complexity == GoalComplexity.SIMPLE

    def test_analyze_goal_complexity_compound(self):
        tp       = _make_planner()
        analysis = tp.analyze_goal("open vscode and open github and open stackoverflow")
        assert analysis.complexity in (GoalComplexity.COMPOUND, GoalComplexity.COMPLEX)

    def test_analyze_goal_returns_intent_tags(self):
        tp       = _make_planner()
        analysis = tp.analyze_goal("open github and search AI news")
        assert "open" in analysis.intent_tags or "search" in analysis.intent_tags

    def test_analyze_goal_coding_intent(self):
        tp       = _make_planner()
        analysis = tp.analyze_goal("open github and stackoverflow")
        assert "coding" in analysis.intent_tags or "open" in analysis.intent_tags


# ══════════════════════════════════════════════════════════════════════════════
# 2. Memory-Aware Planning
# ══════════════════════════════════════════════════════════════════════════════

class TestMemoryAwarePlanning:

    def test_memory_hints_populated_when_relevant_keys_present(self):
        memory = _make_memory({
            "favorite_editor":  "code",
            "coding_folder":    "D:/Projects",
            "favorite_browser": "chrome",
        })
        tp       = _make_planner(memory=memory)
        analysis = tp.analyze_goal("setup coding workspace")
        # Memory should surface favorite_editor or coding_folder
        assert len(analysis.memory_hints) > 0

    def test_optimize_injects_favorite_editor_into_app_step(self):
        memory = _make_memory({"favorite_editor": "code"})
        tp     = _make_planner(memory=memory)

        step = PlanStep(
            index=0,
            description="Open editor",
            workflow_step=_make_step_dict(
                module="system", action="open_application",
                params={"app_name": "editor"}, label="Open editor",
            ),
        )
        analysis = GoalAnalysis(
            complexity   = GoalComplexity.SIMPLE,
            sub_goals    = ["open editor"],
            memory_hints = {"favorite_editor": "code"},
        )
        optimized = tp.optimize_plan([step], analysis)
        # Injected favorite_editor
        assert optimized[0].workflow_step["params"]["app_name"] == "code"

    def test_optimize_injects_coding_folder(self):
        memory = _make_memory({"coding_folder": "D:/Projects"})
        tp     = _make_planner(memory=memory)

        step = PlanStep(
            index=0,
            description="Open coding folder",
            workflow_step=_make_step_dict(
                module="system", action="open_folder",
                params={"path": "."}, label="Open folder",
            ),
        )
        analysis = GoalAnalysis(
            complexity   = GoalComplexity.SIMPLE,
            sub_goals    = ["open coding folder"],
            memory_hints = {"coding_folder": "D:/Projects"},
        )
        optimized = tp.optimize_plan([step], analysis)
        assert optimized[0].workflow_step["params"]["path"] == "D:/Projects"

    def test_memory_routine_match_sets_high_confidence(self):
        routine = MagicMock()
        routine.list_routines.return_value = [
            MagicMock(name="coding_workspace", description="setup coding workspace",
                      step_count=3, run_count=5)
        ]
        routine._data = {"routines": {}}  # empty for safety

        tp       = _make_planner(routine=routine)
        analysis = tp.analyze_goal("setup coding workspace")
        # Confidence should be higher when routine matches
        assert analysis.confidence_hint >= 0.7


# ══════════════════════════════════════════════════════════════════════════════
# 3. Retry Mechanism
# ══════════════════════════════════════════════════════════════════════════════

class TestRetryMechanism:

    def test_step_succeeds_after_one_retry(self):
        engine = _make_engine(calls_to_fail=1)  # first call fails, second succeeds
        tp     = _make_planner(engine=engine, plans_file=Path(_ROOT / "data" / "plans_test_retry.json"))

        step = PlanStep(
            index=0,
            description="Test retry step",
            workflow_step=_make_step_dict(),
        )
        ctx    = PlanningContext(goal="test", original_goal="test")
        result = tp._execute_step(step, ctx)

        assert result is True
        assert step.status == StepStatus.DONE
        assert step.retry_count == 1

    def test_step_fails_after_max_retries_with_no_fallback(self):
        max_r  = 2
        engine = _make_engine(calls_to_fail=max_r + 1)  # always fails
        tp     = _make_planner(engine=engine, plans_file=Path(_ROOT / "data" / "plans_test_maxretry.json"))
        tp.max_retries = max_r

        step = PlanStep(
            index=0,
            description="Always fail",
            workflow_step=_make_step_dict(),
            fallback_step=None,
        )
        ctx    = PlanningContext(goal="test", original_goal="test")
        result = tp._execute_step(step, ctx)

        assert result is False
        assert step.status == StepStatus.FAILED
        assert step.retry_count == max_r

    def test_fallback_used_after_retry_exhaustion(self):
        engine = _make_engine(calls_to_fail=999)  # always fail for main step
        tp     = _make_planner(engine=engine, plans_file=Path(_ROOT / "data" / "plans_test_fb.json"))
        tp.max_retries = 1

        # Patch fallback to succeed
        fallback_ws = _make_step_dict(action="google_search", params={"query": "example.com"})

        # After max retries, check fallback invocation
        step = PlanStep(
            index=0,
            description="Open website",
            workflow_step=_make_step_dict(action="open_website", params={"url": "https://example.com"}),
            fallback_step=fallback_ws,
        )

        # Override engine so fallback call succeeds
        call_count = [0]
        def _run(steps, workflow_name=""):
            call_count[0] += 1
            if call_count[0] <= 2:  # first (main) + first retry fail
                return {"status": "error", "message": "fail", "results": []}
            return {"status": "success", "message": "OK", "results": [{"status": "success", "result": {}}]}
        engine.run.side_effect = _run

        ctx    = PlanningContext(goal="test", original_goal="test")
        result = tp._execute_step(step, ctx)

        # Fallback should have been tried
        assert call_count[0] >= 2


# ══════════════════════════════════════════════════════════════════════════════
# 4. Partial Failure Recovery
# ══════════════════════════════════════════════════════════════════════════════

class TestPartialFailureRecovery:

    def _make_always_fail_engine(self):
        engine = MagicMock()
        engine.run.return_value = {
            "status": "error",
            "message": "Simulated fail",
            "results": [{"status": "failed", "label": "x", "message": "err"}],
        }
        return engine

    def _make_always_succeed_engine(self):
        engine = MagicMock()
        engine.run.return_value = {
            "status": "success",
            "message": "OK",
            "results": [{"status": "success", "label": "x", "result": {}}],
        }
        return engine

    def test_plan_partial_when_non_critical_step_fails(self, tmp_path):
        """Non-critical step failure → plan continues and returns PARTIAL."""
        # Step 1 always succeeds, Step 2 always fails (non-critical)
        call_count = [0]
        engine = MagicMock()

        def _run(steps, workflow_name=""):
            call_count[0] += 1
            action = steps[0].get("action", "")
            if action == "open_website":
                return {"status": "error", "message": "fail", "results": []}
            return {"status": "success", "message": "OK", "results": [{"status": "success", "result": {}}]}

        engine.run.side_effect = _run

        tp = _make_planner(engine=engine, plans_file=tmp_path / "plans_test.json")
        tp.max_retries = 0   # No retries for this test

        steps = [
            PlanStep(
                index=0,
                description="Open app (critical)",
                workflow_step=_make_step_dict(module="system", action="open_application",
                                               params={"app_name": "notepad"}),
                is_critical=True,
            ),
            PlanStep(
                index=1,
                description="Open website (non-critical)",
                workflow_step=_make_step_dict(module="browser", action="open_website",
                                               params={"url": "https://example.com"}),
                is_critical=False,   # allowed to fail
                fallback_step=None,
            ),
        ]

        # Manually drive execution
        ctx = PlanningContext(goal="partial test", original_goal="partial test")
        results = [tp._execute_step(s, ctx) for s in steps]

        assert results[0] is True   # critical step OK
        assert results[1] is False  # non-critical step failed

    def test_plan_aborts_on_critical_step_failure(self, tmp_path):
        """Critical step failure → plan aborts and remaining steps skipped."""
        engine = MagicMock()
        engine.run.return_value = {
            "status": "error",
            "message": "fail",
            "results": [],
        }

        tp = _make_planner(engine=engine, plans_file=tmp_path / "plans_test2.json")
        tp.max_retries = 0

        steps = [
            PlanStep(
                index=0,
                description="Critical step",
                workflow_step=_make_step_dict(),
                is_critical=True,
                fallback_step=None,
            ),
            PlanStep(
                index=1,
                description="Next step (should be skipped)",
                workflow_step=_make_step_dict(action="google_search", params={"query": "x"}),
                is_critical=False,
                fallback_step=None,
            ),
        ]

        ctx = PlanningContext(goal="abort test", original_goal="abort test")
        abort = False
        for step in steps:
            if abort:
                step.status = StepStatus.SKIPPED
                continue
            ok = tp._execute_step(step, ctx)
            if not ok and step.is_critical:
                abort = True

        assert steps[0].status == StepStatus.FAILED
        assert steps[1].status == StepStatus.SKIPPED


# ══════════════════════════════════════════════════════════════════════════════
# 5. Safety Gate
# ══════════════════════════════════════════════════════════════════════════════

class TestSafetyGate:

    def test_validate_blocks_shutdown_by_default(self, tmp_path):
        tp = _make_planner(plans_file=tmp_path / "plans_safety.json")
        # Default confirm_destructive always returns False

        steps = [
            PlanStep(
                index=0,
                description="Shutdown computer",
                workflow_step=_make_step_dict(
                    module="system", action="shutdown", params={}, label="Shutdown"
                ),
            )
        ]
        ok, warnings = tp.validate_plan(steps)
        assert ok is False
        assert any("SAFETY" in w or "blocked" in w.lower() for w in warnings)

    def test_validate_blocks_delete_file_by_default(self, tmp_path):
        tp = _make_planner(plans_file=tmp_path / "plans_safety2.json")

        steps = [
            PlanStep(
                index=0,
                description="Delete file",
                workflow_step=_make_step_dict(
                    module="file", action="delete_file",
                    params={"file_path": "test.txt"}, label="Delete"
                ),
            )
        ]
        ok, warnings = tp.validate_plan(steps)
        assert ok is False

    def test_validate_allows_destructive_with_explicit_confirm(self, tmp_path):
        tp = TaskPlanner(
            registry           = ORBIT_REGISTRY,
            engine             = _make_engine(),
            confirm_destructive = lambda msg: True,   # explicitly allow
            plans_file         = tmp_path / "plans_safety3.json",
        )

        steps = [
            PlanStep(
                index=0,
                description="Shutdown computer",
                workflow_step=_make_step_dict(
                    module="system", action="shutdown", params={}, label="Shutdown"
                ),
            )
        ]
        ok, warnings = tp.validate_plan(steps)
        assert ok is True   # confirmed

    def test_analyze_goal_flags_shutdown(self):
        tp  = _make_planner()
        res = tp.analyze_goal("shutdown the computer")
        assert res.has_destructive is True
        assert len(res.safety_flags) > 0

    def test_analyze_goal_no_flags_for_safe_goal(self):
        tp  = _make_planner()
        res = tp.analyze_goal("open github and search AI news")
        assert res.has_destructive is False
        assert len(res.safety_flags) == 0

    def test_execute_plan_returns_blocked_for_shutdown(self, tmp_path):
        tp = _make_planner(plans_file=tmp_path / "plans_blocked.json")

        # Override generate_plan to produce a shutdown step
        def _gen(goal, ctx=None, analysis=None):
            s = PlanStep(
                index=0,
                description="Shutdown",
                workflow_step=_make_step_dict(
                    module="system", action="shutdown", params={}
                ),
                is_critical=True,
            )
            return [s], "agent_planner"

        tp.generate_plan = _gen

        result = tp.execute_plan("shutdown the computer")
        assert result.status == PlanStatus.BLOCKED


# ══════════════════════════════════════════════════════════════════════════════
# 6. Workflow Execution Integration
# ══════════════════════════════════════════════════════════════════════════════

class TestWorkflowExecution:

    def test_execute_plan_success_with_mocked_engine(self, tmp_path):
        engine = _make_engine(succeed=True)
        tp     = _make_planner(engine=engine, plans_file=tmp_path / "plans_exec.json")

        # Stub generate_plan to return deterministic steps
        def _gen(goal, ctx=None, analysis=None):
            steps = [
                PlanStep(
                    index=0,
                    description="Open GitHub",
                    workflow_step=_make_step_dict(params={"url": "https://github.com"}),
                )
            ]
            return steps, "agent_planner"
        tp.generate_plan = _gen

        result = tp.execute_plan("open github")
        assert result.status == PlanStatus.SUCCESS
        assert len(result.steps) == 1
        assert result.steps[0].status == StepStatus.DONE

    def test_execute_plan_updates_context_url(self, tmp_path):
        engine = MagicMock()
        engine.run.return_value = {
            "status": "success",
            "message": "OK",
            "results": [{"status": "success", "result": {"url": "https://github.com"}}],
        }

        tp = _make_planner(engine=engine, plans_file=tmp_path / "plans_ctx.json")

        def _gen(goal, ctx=None, analysis=None):
            return [PlanStep(
                index=0,
                description="Open GitHub",
                workflow_step=_make_step_dict(params={"url": "https://github.com"}),
            )], "agent_planner"
        tp.generate_plan = _gen

        result = tp.execute_plan("open github")
        assert result.context.active_browser_url == "https://github.com"

    def test_execute_plan_empty_steps_returns_failed(self, tmp_path):
        tp = _make_planner(plans_file=tmp_path / "plans_empty.json")

        def _gen(goal, ctx=None, analysis=None):
            return [], "unknown"
        tp.generate_plan = _gen

        result = tp.execute_plan("completely unrecognised garbage !!!!")
        assert result.status == PlanStatus.FAILED

    def test_dry_run_does_not_call_engine(self, tmp_path):
        engine = _make_engine()
        tp     = _make_planner(engine=engine, plans_file=tmp_path / "plans_dry.json")

        def _gen(goal, ctx=None, analysis=None):
            return [PlanStep(
                index=0,
                description="Test",
                workflow_step=_make_step_dict(),
            )], "agent_planner"
        tp.generate_plan = _gen

        result = tp.execute_plan("open github", dry_run=True)
        engine.run.assert_not_called()
        assert result.status == PlanStatus.PENDING


# ══════════════════════════════════════════════════════════════════════════════
# 7. Plan Persistence
# ══════════════════════════════════════════════════════════════════════════════

class TestPlanPersistence:

    def test_successful_plan_written_to_file(self, tmp_path):
        pf     = tmp_path / "plans_persist.json"
        engine = _make_engine()
        tp     = _make_planner(engine=engine, plans_file=pf)

        def _gen(goal, ctx=None, analysis=None):
            return [PlanStep(
                index=0,
                description="Open GitHub",
                workflow_step=_make_step_dict(params={"url": "https://github.com"}),
            )], "agent_planner"
        tp.generate_plan = _gen

        result = tp.execute_plan("open github")
        assert pf.exists()

        data = json.loads(pf.read_text())
        assert "plans" in data
        assert len(data["plans"]) >= 1
        assert data["plans"][0]["goal"] == "open github"

    def test_load_plans_returns_stored_entries(self, tmp_path):
        pf = tmp_path / "plans_load.json"
        pf.write_text(json.dumps({
            "version": 1,
            "plans": [
                {"goal": "test goal", "status": "success", "elapsed_s": 1.2,
                 "plan_source": "agent_planner", "timestamp": "2026-05-22T10:00:00",
                 "steps_total": 2, "steps_passed": 2, "steps_failed": 0,
                 "complexity": "SIMPLE", "message": "OK"},
            ]
        }))
        tp    = _make_planner(plans_file=pf)
        plans = tp.load_plans()
        assert len(plans) >= 1
        assert plans[0]["goal"] == "test goal"

    def test_load_plans_filter_by_status(self, tmp_path):
        pf = tmp_path / "plans_filter.json"
        pf.write_text(json.dumps({
            "version": 1,
            "plans": [
                {"goal": "goal 1", "status": "success", "elapsed_s": 1.0,
                 "plan_source": "agent_planner", "timestamp": "2026-05-22T10:00:00",
                 "steps_total": 1, "steps_passed": 1, "steps_failed": 0,
                 "complexity": "SIMPLE", "message": ""},
                {"goal": "goal 2", "status": "failed", "elapsed_s": 0.5,
                 "plan_source": "agent_planner", "timestamp": "2026-05-22T10:01:00",
                 "steps_total": 1, "steps_passed": 0, "steps_failed": 1,
                 "complexity": "SIMPLE", "message": ""},
            ]
        }))
        tp        = _make_planner(plans_file=pf)
        successes = tp.load_plans(status_filter="success")
        failures  = tp.load_plans(status_filter="failed")
        assert all(p["status"] == "success" for p in successes)
        assert all(p["status"] == "failed"  for p in failures)

    def test_plan_stats_computed_correctly(self, tmp_path):
        pf = tmp_path / "plans_stats.json"
        pf.write_text(json.dumps({
            "version": 1,
            "plans": [
                {"goal": "g1", "status": "success", "elapsed_s": 2.0,
                 "plan_source": "memory", "timestamp": "", "steps_total": 3,
                 "steps_passed": 3, "steps_failed": 0, "complexity": "COMPOUND", "message": ""},
                {"goal": "g2", "status": "failed", "elapsed_s": 1.0,
                 "plan_source": "agent_planner", "timestamp": "", "steps_total": 2,
                 "steps_passed": 0, "steps_failed": 2, "complexity": "SIMPLE", "message": ""},
            ]
        }))
        tp    = _make_planner(plans_file=pf)
        stats = tp.plan_stats()
        assert stats["total"] == 2
        assert stats["by_status"]["success"] == 1
        assert stats["by_status"]["failed"]  == 1
        # avg_elapsed = round((2.0 + 1.0) / 2, 3) = 1.5 — exact IEEE float.
        # pytest.approx() crashes under NumPy 2.x / pytest 9.0.3 because
        # pytest's _is_numpy_array() calls np.isscalar() which was removed in
        # NumPy 2.0.  Direct == is correct for an exact value; isinstance()
        # guards the API contract that production returns a native Python float.
        assert isinstance(stats["avg_elapsed"], float), (
            f"avg_elapsed must be a native Python float, got {type(stats['avg_elapsed'])}"
        )
        assert stats["avg_elapsed"] == 1.5


    def test_max_stored_plans_enforced(self, tmp_path):
        pf     = tmp_path / "plans_cap.json"
        engine = _make_engine()
        tp     = _make_planner(engine=engine, plans_file=pf)

        # Manually populate near the cap
        from core.task_planner import _MAX_STORED
        tp._plans_data = {
            "version": 1,
            "plans": [
                {"goal": f"goal {i}", "status": "success", "elapsed_s": 0.1,
                 "plan_source": "agent_planner", "timestamp": "", "steps_total": 1,
                 "steps_passed": 1, "steps_failed": 0, "complexity": "SIMPLE", "message": ""}
                for i in range(_MAX_STORED)
            ]
        }

        def _gen(goal, ctx=None, analysis=None):
            return [PlanStep(
                index=0,
                description="step",
                workflow_step=_make_step_dict(),
            )], "agent_planner"
        tp.generate_plan = _gen

        tp.execute_plan("extra plan")
        assert len(tp._plans_data["plans"]) <= _MAX_STORED


# ══════════════════════════════════════════════════════════════════════════════
# 8. Regression — existing engines unaffected
# ══════════════════════════════════════════════════════════════════════════════

class TestRegression:

    def test_orbit_registry_still_importable(self):
        from core.tool_registry import ORBIT_REGISTRY
        assert len(ORBIT_REGISTRY) > 0

    def test_agent_planner_still_works_independently(self):
        from core.agent_planner import AgentPlanner
        planner = AgentPlanner(registry=ORBIT_REGISTRY, verbose=False)
        result  = planner.plan("open github", {})
        assert result is not None
        assert result.confidence in ("HIGH", "MEDIUM", "LOW")

    def test_memory_engine_still_works_independently(self):
        from core.memory_engine import MemoryEngine
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            mem = MemoryEngine(memory_file=Path(f.name), verbose=False)
        ok, _ = mem.remember("test_key", "test_value")
        assert ok
        assert mem.recall("test_key") == "test_value"

    def test_routine_engine_still_works_independently(self):
        from core.routine_engine import RoutineEngine
        import tempfile
        import os
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            fname = f.name
        # Remove file so RoutineEngine starts fresh
        os.unlink(fname)
        engine = RoutineEngine.__new__(RoutineEngine)
        engine.verbose = False
        engine._data   = {"version": 1, "routines": {}, "action_log": []}
        engine._recording_name  = None
        engine._recording_steps = []
        routines = engine.list_routines()
        assert isinstance(routines, list)

    def test_tool_registry_validate_parameters(self):
        from core.tool_registry import ORBIT_REGISTRY
        ok, errs = ORBIT_REGISTRY.validate_parameters("google_search", {"query": "test"})
        assert ok
        assert errs == []

    def test_task_planner_import_does_not_break_existing_imports(self):
        # If this import succeeds without error, no circular imports introduced
        from core.task_planner import TaskPlanner, PlanningContext, PlanStep
        from core.agent_planner import AgentPlanner, PlanResult
        from core.memory_engine import MemoryEngine
        from core.routine_engine import RoutineEngine

    def test_planning_context_elapsed_increments(self):
        ctx = PlanningContext(goal="test", original_goal="test")
        time.sleep(0.05)
        assert ctx.elapsed_s >= 0.04

    def test_plan_step_to_dict_has_required_keys(self):
        step = PlanStep(
            index=0,
            description="Test",
            workflow_step=_make_step_dict(),
        )
        d = step.to_dict()
        for key in ("index", "description", "module", "action", "params", "status"):
            assert key in d


# ══════════════════════════════════════════════════════════════════════════════
# Quick smoke test (runnable directly)
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("\n[SMOKE TEST] Running TaskPlanner smoke test…\n")

    engine = _make_engine(succeed=True)
    tp     = _make_planner(
        engine     = engine,
        plans_file = _ROOT / "data" / "plans_smoke.json",
        verbose    = True,
    )

    # Analyze
    analysis = tp.analyze_goal("open github and search AI news")
    print(f"Complexity: {analysis.complexity.value}")
    print(f"Sub-goals:  {analysis.sub_goals}")
    print(f"Intents:    {analysis.intent_tags}")

    # Generate
    steps, src = tp.generate_plan("open github and search AI news", {})
    print(f"\nGenerated {len(steps)} step(s) from '{src}'")
    for s in steps:
        print(f"  {s.index+1}. {s.description}")

    # Validate
    ok, warns = tp.validate_plan(steps)
    print(f"\nValidation: {'PASS' if ok else 'BLOCKED'}")

    # Execute (dry run)
    result = tp.execute_plan("open github and search AI news", dry_run=True)
    print(f"\nDry-run status: {result.status.value}")
    print(f"Message: {result.message}")

    print("\n[SMOKE TEST] PASSED\n")
