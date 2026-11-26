"""
tests/test_agent_loop.py
========================
Unit tests for AgentLoop (Agent Mode v1).

Tests cover:
- enable / disable
- run_goal: success, partial, failure, empty-plan fallback, oversized-plan fallback
- stop / pause / resume
- confirmation gate: metadata flag, action name, regex
- replanning: triggered on failure, limited to MAX_REPLANS
- _finalize_goal status mapping
- get_status / get_history / clear_history
- _update_agent_metrics graceful degradation
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from core.agent_loop import (
    AgentLoop,
    ExecutionContext,
    GoalRecord,
    GoalStatus,
    MAX_REPLANS,
    MAX_STEPS_PER_GOAL,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

@dataclass
class _FakePlanStep:
    """Minimal stand-in for autonomous_planner.PlanStep."""
    description: str
    action: str                   = "run"
    parameters: Dict[str, Any]    = field(default_factory=dict)
    optional: bool                = False
    can_retry: bool               = False


@dataclass
class _FakePlan:
    """Minimal stand-in for autonomous_planner.ExecutionPlan."""
    goal:   str
    steps:  List[_FakePlanStep]  = field(default_factory=list)
    summary: str                  = ""
    confidence: float             = 0.8
    estimated_steps: int          = 0


def _make_step(desc: str, action: str = "run", optional: bool = False,
               can_retry: bool = False, **params) -> _FakePlanStep:
    return _FakePlanStep(
        description = desc,
        action      = action,
        optional    = optional,
        can_retry   = can_retry,
        parameters  = params,
    )


def _make_runtime(statuses: List[str]) -> MagicMock:
    """Return a mock runtime whose run() cycles through *statuses*."""
    runtime = MagicMock()
    side_effects = [{"status": s, "message": f"step result: {s}"} for s in statuses]
    runtime.run.side_effect = side_effects
    return runtime


def _make_ctx(
    statuses: List[str] = None,
    confirmation_fn=None,
    progress_fn=None,
    metrics=None,
    runtime=None,
) -> ExecutionContext:
    if runtime is None:
        runtime = _make_runtime(statuses or ["success"])
    return ExecutionContext(
        runtime         = runtime,
        confirmation_fn = confirmation_fn,
        progress_fn     = progress_fn,
        metrics         = metrics,
    )


def _build_loop(verbose: bool = False) -> AgentLoop:
    loop = AgentLoop(planner=None, memory=None, verbose=verbose)
    return loop


# ── enable / disable ─────────────────────────────────────────────────────────

def test_enable_disable():
    loop = _build_loop()
    assert not loop.enabled
    loop.enable()
    assert loop.enabled
    loop.disable()
    assert not loop.enabled


def test_disable_does_not_cancel_running_goal():
    """disable() clears the flag but does not set CANCELLED status."""
    loop = _build_loop()
    loop.enable()
    # Simulate a running goal by setting internal state
    loop._status = GoalStatus.RUNNING
    loop._active_goal = "my goal"
    loop.disable()
    assert loop._status == GoalStatus.RUNNING
    assert not loop.enabled


# ── run_goal: fallback cases ─────────────────────────────────────────────────

def test_run_goal_empty_plan_returns_fallback():
    loop = _build_loop()
    plan = _FakePlan(goal="test", steps=[])
    ctx  = _make_ctx(["success"])
    res  = loop.run_goal("test", plan, ctx)
    assert res["status"] == "fallback"


def test_run_goal_oversized_plan_returns_fallback():
    loop  = _build_loop()
    steps = [_make_step(f"step {i}") for i in range(MAX_STEPS_PER_GOAL + 1)]
    plan  = _FakePlan(goal="huge", steps=steps)
    ctx   = _make_ctx(["success"] * (MAX_STEPS_PER_GOAL + 1))
    res   = loop.run_goal("huge", plan, ctx)
    assert res["status"] == "fallback"


# ── run_goal: success ─────────────────────────────────────────────────────────

def test_run_goal_all_steps_succeed():
    loop = _build_loop()
    plan = _FakePlan(goal="g", steps=[_make_step("a"), _make_step("b")])
    ctx  = _make_ctx(["success", "success"])
    res  = loop.run_goal("g", plan, ctx)
    assert res["status"] == "success"
    assert res["steps_passed"] == 2
    assert res["steps_failed"] == 0
    assert "goal_id" in res and res["goal_id"]
    assert res["goal"] == "g"


def test_run_goal_partial_success():
    loop = _build_loop()
    plan = _FakePlan(goal="g", steps=[
        _make_step("a"),
        _make_step("b", optional=True),  # optional — won't abort
    ])
    ctx  = _make_ctx(["success", "error"])
    res  = loop.run_goal("g", plan, ctx)
    assert res["status"] in ("partial", "success")   # optional failure allowed
    assert res["steps_passed"] == 1


def test_run_goal_non_optional_failure_aborts():
    loop = _build_loop()
    plan = _FakePlan(goal="g", steps=[
        _make_step("a"),
        _make_step("b"),  # non-optional, will fail
        _make_step("c"),  # should not be reached
    ])
    ctx  = _make_ctx(["success", "error", "success"])
    res  = loop.run_goal("g", plan, ctx)
    assert res["status"] == "error"
    assert res["steps_passed"] == 1
    assert res["steps_failed"] == 1
    # c must not have been called
    assert ctx.runtime.run.call_count == 2


# ── stop / pause / resume ────────────────────────────────────────────────────

def test_stop_no_active_goal():
    loop = _build_loop()
    msg  = loop.stop()
    assert "No active goal" in msg


def test_stop_wrong_goal_id():
    loop = _build_loop()
    loop._status         = GoalStatus.RUNNING
    loop._active_goal    = "x"
    loop._active_goal_id = "abc123"
    msg = loop.stop(goal_id="wrong_id")
    assert "does not match" in msg
    assert loop._status == GoalStatus.RUNNING   # not cancelled


def test_stop_correct_goal_id():
    loop = _build_loop()
    loop._status         = GoalStatus.RUNNING
    loop._active_goal    = "x"
    loop._active_goal_id = "abc123"
    msg = loop.stop(goal_id="abc123")
    assert loop._status == GoalStatus.CANCELLED
    assert "abc123" in msg


def test_pause_no_running_goal():
    loop = _build_loop()
    msg  = loop.pause()
    assert "No running goal" in msg


def test_resume_no_paused_goal():
    loop = _build_loop()
    ctx  = _make_ctx(["success"])
    res  = loop.resume(ctx)
    assert res["status"] == "error"
    assert "No paused goal" in res["message"]


def test_pause_sets_paused_status():
    loop = _build_loop()
    loop._status       = GoalStatus.RUNNING
    loop._active_goal  = "test"
    loop._current_step = 2
    msg = loop.pause()
    assert loop._status == GoalStatus.PAUSED
    assert "paused at step 2" in msg


# ── confirmation ─────────────────────────────────────────────────────────────

def test_requires_confirmation_from_metadata():
    loop = _build_loop()
    step = _make_step("do something safe", requires_confirmation=True)
    assert loop._step_requires_confirmation(step)


def test_requires_confirmation_from_action_name():
    loop = _build_loop()
    step = _make_step("something", action="delete_file")
    assert loop._step_requires_confirmation(step)


def test_requires_confirmation_from_regex():
    loop = _build_loop()
    step = _make_step("delete all files in /tmp")
    assert loop._step_requires_confirmation(step)


def test_requires_no_confirmation_safe_step():
    loop = _build_loop()
    step = _make_step("open browser", action="open_app")
    assert not loop._step_requires_confirmation(step)


def test_confirmation_denied_cancels_goal():
    """When user denies a dangerous step, the goal is cancelled."""
    loop = _build_loop()
    step = _make_step("delete everything", action="delete_file")
    plan = _FakePlan(goal="risky", steps=[step])
    ctx  = _make_ctx(
        runtime         = _make_runtime([]),
        confirmation_fn = lambda desc: False,   # always deny
    )
    res = loop.run_goal("risky", plan, ctx)
    assert res["status"] == "error"
    assert "cancelled" in res["message"]
    assert ctx.runtime.run.call_count == 0   # step was never executed


def test_confirmation_accepted_executes_step():
    loop = _build_loop()
    step = _make_step("delete file", action="delete_file")
    plan = _FakePlan(goal="risky", steps=[step])
    ctx  = _make_ctx(
        runtime         = _make_runtime(["success"]),
        confirmation_fn = lambda desc: True,    # always accept
    )
    res = loop.run_goal("risky", plan, ctx)
    assert res["status"] == "success"
    assert ctx.runtime.run.call_count == 1


def test_no_confirmation_fn_auto_approves():
    """If no confirmation_fn, dangerous steps MUST fail closed (cancelled)."""
    loop = _build_loop()
    step = _make_step("wipe disk", action="wipe_disk")
    plan = _FakePlan(goal="g", steps=[step])
    ctx  = _make_ctx(runtime=_make_runtime(["success"]))   # no confirmation_fn
    res  = loop.run_goal("g", plan, ctx)
    assert res["status"] == "error"
    assert "cancelled" in res["message"]
    assert ctx.runtime.run.call_count == 0


# ── replanning ────────────────────────────────────────────────────────────────

def test_replan_triggered_on_failure_and_limited():
    """Replan is tried when step.can_retry=True, but at most MAX_REPLANS times.

    The replanned plan itself also produces a can_retry+optional step that
    fails, triggering a second replan.  After MAX_REPLANS the loop stops
    replanning and finishes.
    """
    # Replanned plan: one retryable+optional step (will also fail -> triggers next replan)
    new_step  = _make_step("new step", can_retry=True, optional=True)
    new_plan  = _FakePlan(goal="g", steps=[new_step])
    mock_planner = MagicMock()
    mock_planner.plan.return_value = new_plan

    loop = AgentLoop(planner=mock_planner, memory=None)
    step = _make_step("failing step", can_retry=True, optional=True)
    plan = _FakePlan(goal="g", steps=[step])

    # All calls fail so replanning keeps triggering until MAX_REPLANS
    runtime = MagicMock()
    runtime.run.return_value = {"status": "error", "message": "fail"}
    ctx = ExecutionContext(runtime=runtime)

    loop.run_goal("g", plan, ctx)

    assert mock_planner.plan.call_count == MAX_REPLANS


def test_no_replan_when_planner_unavailable():
    loop = AgentLoop(planner=None, memory=None)
    step = _make_step("fail", can_retry=True, optional=True)
    plan = _FakePlan(goal="g", steps=[step])
    ctx  = _make_ctx(runtime=_make_runtime(["error"]))
    res  = loop.run_goal("g", plan, ctx)
    # No planner — step fails but goal has optional step so finishes
    assert res["steps_failed"] == 1


# ── progress callback ─────────────────────────────────────────────────────────

def test_progress_fn_called_with_correct_args():
    calls = []
    def _progress(step_num, total, desc, status):
        calls.append((step_num, total, desc, status))

    loop = _build_loop()
    plan = _FakePlan(goal="g", steps=[_make_step("alpha"), _make_step("beta")])
    ctx  = _make_ctx(["success", "success"], progress_fn=_progress)
    loop.run_goal("g", plan, ctx)

    # Each step gets "running" then "done" calls
    statuses = [c[3] for c in calls]
    assert "running" in statuses
    assert "done" in statuses
    # step_num / total check
    step_nums = [c[0] for c in calls]
    assert 1 in step_nums
    assert 2 in step_nums


# ── _execute_step_impl ────────────────────────────────────────────────────────

def test_execute_step_uses_description_as_command():
    loop    = _build_loop()
    step    = _make_step("open calculator")
    runtime = _make_runtime(["success"])
    ctx     = ExecutionContext(runtime=runtime)
    success, result, err = loop._execute_step_impl(step, ctx)
    runtime.run.assert_called_once_with("open calculator")
    assert success


def test_execute_step_empty_description_uses_action():
    loop    = _build_loop()
    step    = _make_step("", action="open_app")
    runtime = _make_runtime(["success"])
    ctx     = ExecutionContext(runtime=runtime)
    success, result, err = loop._execute_step_impl(step, ctx)
    call_arg = runtime.run.call_args[0][0]
    assert "open_app" in call_arg


def test_execute_step_handles_runtime_exception():
    loop    = _build_loop()
    step    = _make_step("crash")
    runtime = MagicMock()
    runtime.run.side_effect = RuntimeError("kaboom")
    ctx     = ExecutionContext(runtime=runtime)
    success, result, err = loop._execute_step_impl(step, ctx)
    assert not success
    assert "kaboom" in err


# ── status & history API ──────────────────────────────────────────────────────

def test_get_status_idle():
    loop = _build_loop()
    st   = loop.get_status()
    assert st["enabled"] is False
    assert st["status"] == "idle"
    assert st["active_goal"] is None
    assert st["goal_id"] is None


def test_get_status_after_run():
    loop = _build_loop()
    plan = _FakePlan(goal="g", steps=[_make_step("x")])
    ctx  = _make_ctx(["success"])
    loop.run_goal("g", plan, ctx)
    st = loop.get_status()
    # goal is cleared after completion
    assert st["active_goal"] is None
    assert st["status"] == "completed"


def test_get_history_empty_without_memory():
    loop = _build_loop()
    plan = _FakePlan(goal="g", steps=[_make_step("x")])
    ctx  = _make_ctx(["success"])
    loop.run_goal("g", plan, ctx)
    # No memory — get_history returns []
    assert loop.get_history() == []


def test_get_history_with_mock_memory():
    from unittest.mock import MagicMock
    rec = {"goal_id": "abc", "goal": "g", "status": "completed"}
    mem = MagicMock()
    mem.recall.return_value = json.dumps(rec)
    loop = AgentLoop(memory=mem)
    plan = _FakePlan(goal="g", steps=[_make_step("x")])
    ctx  = ExecutionContext(runtime=_make_runtime(["success"]))
    loop.run_goal("g", plan, ctx)
    hist = loop.get_history()
    assert len(hist) == 1
    assert hist[0]["goal"] == "g"


def test_clear_history():
    loop = _build_loop()
    loop._goal_ids = ["a", "b", "c"]
    loop.clear_history()
    assert loop._goal_ids == []


# ── goal_id ───────────────────────────────────────────────────────────────────

def test_every_run_gets_unique_goal_id():
    loop = _build_loop()
    ids  = []
    for _ in range(3):
        plan = _FakePlan(goal="g", steps=[_make_step("x")])
        ctx  = _make_ctx(["success"])
        res  = loop.run_goal("g", plan, ctx)
        ids.append(res["goal_id"])
    assert len(set(ids)) == 3   # all unique


# ── _update_agent_metrics graceful degradation ────────────────────────────────

def test_update_metrics_graceful_without_new_fields():
    """AgentLoop.run_goal does not crash if AgentMetrics lacks new fields."""
    loop = _build_loop()
    # Simulate an old AgentMetrics without Agent Mode fields
    class _OldMetrics:
        total_requests = 0
    plan = _FakePlan(goal="g", steps=[_make_step("x")])
    ctx  = ExecutionContext(
        runtime = _make_runtime(["success"]),
        metrics = _OldMetrics(),
    )
    # Must not raise AttributeError
    res = loop.run_goal("g", plan, ctx)
    assert res["status"] == "success"


def test_update_metrics_completed_goal():
    loop = _build_loop()
    # Real AgentMetrics-like object with new fields
    class _Metrics:
        active_goal         = None
        iterations          = 0
        replans             = 0
        completed_goals     = 0
        cancelled_goals     = 0
        total_goal_steps    = 0
        total_goal_duration = 0.0
    m    = _Metrics()
    plan = _FakePlan(goal="g", steps=[_make_step("x"), _make_step("y")])
    ctx  = ExecutionContext(runtime=_make_runtime(["success", "success"]), metrics=m)
    loop.run_goal("g", plan, ctx)
    assert m.completed_goals     == 1
    assert m.total_goal_steps    == 2
    assert m.total_goal_duration > 0
    assert m.active_goal is None
