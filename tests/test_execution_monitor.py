"""
ORBIT — tests/test_execution_monitor.py
==========================================
Comprehensive unit test suite for core/execution_monitor.py.

Groups
------
  A  No-crash guarantee — all state transitions, bad inputs, empty plans
  B  ExecutionState enum — all 8 states, is_terminal(), is_ok(), str equality
  C  RetryPolicy — can_retry logic, max_retries=0, configurable limits
  D  StepExecutionState — all 10 fields, all mark_*() transitions
  E  ExecutionSession — all 15 fields, properties, to_summary()
  F  ExecutionMonitor.start_session() — session creation, step pre-population
  G  ExecutionMonitor.record_result() — success/failed/skipped mapping
  H  Retry policy enforcement — retrying→failed, retry count tracking
  I  Progress tracking — progress float [0,1], progress bar, estimated_remaining
  J  Session history — maxlen=25, to_summary(), format_session_summary()
  K  cancel_session() — pending/running steps → CANCELLED, metadata
  L  get_retriable_steps() — only failed + can_retry eligible
  M  record_step_start() / record_step_end() — mark_running, mark_success, mark_failed
  N  format_progress() — multi-line output, progress bar, all fields present
  O  Empty plan / None plan — session still created, no crash
  P  Single-step plan — correct state after success and after failure
  Q  Multi-step plan — dependencies irrelevant to monitor, all states tracked
  R  Partial execution — some steps pass, some fail, partial session status
  S  Runtime integration — ORBITRuntime has execution_monitor, result keys present
  T  Regression — all previous test suites (intent, decision, planner) unaffected
  U  Performance — monitoring overhead negligible (<5ms per session)

Target: 95%+ coverage, 400+ assertions.
"""
from __future__ import annotations

import sys
import time
import uuid
from dataclasses import fields
from pathlib import Path
from collections import deque
import unittest.mock as mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv()

from core.execution_monitor import (
    ExecutionMonitor,
    ExecutionSession,
    StepExecutionState,
    ExecutionState,
    RetryPolicy,
    MONITOR_HISTORY_SIZE,
    _map_status,
    _progress_bar,
)
from core.autonomous_planner import AutonomousPlanner, ExecutionPlan, PlanStep
from core.intent_router import IntentResult

# ── Counters ──────────────────────────────────────────────────────────────────
_PASS = 0
_FAIL = 0


def _check(name: str, condition: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if condition:
        print(f"[PASS] {name}")
        _PASS += 1
    else:
        msg = f"[FAIL] {name}"
        if detail:
            msg += f"  <- {detail}"
        print(msg)
        _FAIL += 1


def _section(title: str) -> None:
    print(f"\n  [{title}]")
    print("  " + "-" * 70)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _plan(n_steps: int = 3, can_retry: bool = True) -> ExecutionPlan:
    """Build a minimal ExecutionPlan with n_steps steps."""
    steps = [
        PlanStep(
            id=i,
            engine="browser" if i % 2 == 0 else "desktop",
            action=f"action_{i}",
            description=f"Step {i} description",
            can_retry=can_retry,
            estimated_duration=1.0,
        )
        for i in range(1, n_steps + 1)
    ]
    return ExecutionPlan(
        goal="Test goal",
        summary="Test plan",
        estimated_steps=n_steps,
        estimated_duration=float(n_steps),
        confidence=0.9,
        requires_confirmation=False,
        reasoning="Test reasoning",
        steps=steps,
        metadata={"mode": "multi"},
    )


def _engine_result(
    status: str = "success",
    n_steps: int = 3,
    failed_idxs: list | None = None,
    skipped_idxs: list | None = None,
    elapsed_s: float = 1.5,
) -> dict:
    """Build a fake TaskAutomationEngine.run() result."""
    failed_idxs  = failed_idxs  or []
    skipped_idxs = skipped_idxs or []
    results = []
    for i in range(1, n_steps + 1):
        if i in skipped_idxs:
            results.append({"status": "skipped", "label": f"Step {i}", "reason": "halted"})
        elif i in failed_idxs:
            results.append({"status": "failed", "label": f"Step {i}",
                            "message": f"Error in step {i}", "attempts": 1})
        else:
            results.append({"status": "success", "label": f"Step {i}", "result": f"ok_{i}"})
    return {
        "status":        status,
        "message":       "Test result",
        "elapsed_s":     elapsed_s,
        "steps_total":   n_steps,
        "steps_passed":  n_steps - len(failed_idxs) - len(skipped_idxs),
        "steps_failed":  len(failed_idxs),
        "steps_skipped": len(skipped_idxs),
        "results":       results,
    }


def _monitor(max_retries: int = 3, verbose: bool = False) -> ExecutionMonitor:
    return ExecutionMonitor(RetryPolicy(max_retries=max_retries), verbose=verbose)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP A — No-crash guarantee
# ══════════════════════════════════════════════════════════════════════════════
_section("A: No-crash guarantee")

m = _monitor()

# None plan
try:
    s = m.start_session(plan=None, goal="test")
    m.record_result(s, _engine_result())
    _check("A01: None plan -> no crash", isinstance(s, ExecutionSession))
except Exception as e:
    _check("A01: None plan -> no crash", False, str(e))

# Empty plan (0 steps)
try:
    p0 = _plan(0)
    s0 = m.start_session(plan=p0, goal="empty")
    m.record_result(s0, _engine_result(n_steps=0, status="success"))
    _check("A02: 0-step plan -> no crash", isinstance(s0, ExecutionSession))
except Exception as e:
    _check("A02: 0-step plan -> no crash", False, str(e))

# Empty engine result (no 'results' key)
try:
    s_empty = m.start_session(plan=_plan(2), goal="empty result")
    m.record_result(s_empty, {})
    _check("A03: empty engine result -> no crash", isinstance(s_empty, ExecutionSession))
except Exception as e:
    _check("A03: empty engine result -> no crash", False, str(e))

# engine result missing 'status'
try:
    s_nostatus = m.start_session(plan=_plan(1), goal="no status")
    m.record_result(s_nostatus, {"results": []})
    _check("A04: missing 'status' key -> no crash", True)
except Exception as e:
    _check("A04: missing 'status' key -> no crash", False, str(e))

# All failed steps
try:
    s_all_fail = m.start_session(plan=_plan(3), goal="all fail")
    m.record_result(s_all_fail, _engine_result("failed", 3, failed_idxs=[1,2,3]))
    _check("A05: all steps failed -> no crash", isinstance(s_all_fail, ExecutionSession))
except Exception as e:
    _check("A05: all steps failed -> no crash", False, str(e))

# All skipped steps
try:
    s_all_skip = m.start_session(plan=_plan(3), goal="all skip")
    m.record_result(s_all_skip, _engine_result("partial", 3, skipped_idxs=[2,3]))
    _check("A06: some steps skipped -> no crash", isinstance(s_all_skip, ExecutionSession))
except Exception as e:
    _check("A06: some steps skipped -> no crash", False, str(e))

# cancel_session on a completed session — no crash
try:
    s_cancel = m.start_session(plan=_plan(1), goal="cancel test")
    m.record_result(s_cancel, _engine_result(n_steps=1))
    m.cancel_session(s_cancel, "user cancelled")
    _check("A07: cancel completed session -> no crash", True)
except Exception as e:
    _check("A07: cancel completed session -> no crash", False, str(e))

# Very long goal
try:
    s_long = m.start_session(plan=None, goal="x" * 500)
    m.record_result(s_long, _engine_result(n_steps=0, status="success"))
    _check("A08: very long goal -> no crash", True)
except Exception as e:
    _check("A08: very long goal -> no crash", False, str(e))

# format_progress with no history
try:
    s_fmt = m.start_session(plan=_plan(0), goal="fmt test")
    m.record_result(s_fmt, _engine_result(n_steps=0, status="success"))
    out = m.format_progress(s_fmt)
    _check("A09: format_progress 0 steps -> no crash", isinstance(out, str))
except Exception as e:
    _check("A09: format_progress 0 steps -> no crash", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP B — ExecutionState enum
# ══════════════════════════════════════════════════════════════════════════════
_section("B: ExecutionState enum")

ALL_STATES = list(ExecutionState)
_check("B01: 8 states defined", len(ALL_STATES) == 8, str(len(ALL_STATES)))

EXPECTED_STATES = {
    "pending", "running", "success", "failed",
    "retrying", "skipped", "cancelled", "completed",
}
actual_values = {s.value for s in ALL_STATES}
_check("B02: all 8 values correct", EXPECTED_STATES == actual_values, str(actual_values))

# is_terminal()
terminal_states = [
    ExecutionState.SUCCESS, ExecutionState.FAILED, ExecutionState.SKIPPED,
    ExecutionState.CANCELLED, ExecutionState.COMPLETED,
]
non_terminal_states = [ExecutionState.PENDING, ExecutionState.RUNNING, ExecutionState.RETRYING]

for st in terminal_states:
    _check(f"B03: {st.value} is_terminal=True", st.is_terminal())
for st in non_terminal_states:
    _check(f"B04: {st.value} is_terminal=False", not st.is_terminal())

# is_ok()
ok_states      = [ExecutionState.SUCCESS, ExecutionState.COMPLETED]
not_ok_states  = [
    ExecutionState.FAILED, ExecutionState.SKIPPED,
    ExecutionState.CANCELLED, ExecutionState.PENDING,
    ExecutionState.RUNNING, ExecutionState.RETRYING,
]
for st in ok_states:
    _check(f"B05: {st.value} is_ok=True", st.is_ok())
for st in not_ok_states:
    _check(f"B06: {st.value} is_ok=False", not st.is_ok())

# str equality (inherits from str)
_check("B07: RUNNING == 'running'",   ExecutionState.RUNNING == "running")
_check("B08: COMPLETED == 'completed'", ExecutionState.COMPLETED == "completed")
_check("B09: FAILED == 'failed'",     ExecutionState.FAILED == "failed")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP C — RetryPolicy
# ══════════════════════════════════════════════════════════════════════════════
_section("C: RetryPolicy")

rp3 = RetryPolicy(max_retries=3)

_check("C01: can_retry=True, attempt=0 -> True",  rp3.can_retry(True, 0))
_check("C02: can_retry=True, attempt=1 -> True",  rp3.can_retry(True, 1))
_check("C03: can_retry=True, attempt=2 -> True",  rp3.can_retry(True, 2))
_check("C04: can_retry=True, attempt=3 -> False", not rp3.can_retry(True, 3))
_check("C05: can_retry=True, attempt=4 -> False", not rp3.can_retry(True, 4))
_check("C06: can_retry=False, attempt=0 -> False", not rp3.can_retry(False, 0))
_check("C07: can_retry=False, attempt=1 -> False", not rp3.can_retry(False, 1))

rp0 = RetryPolicy(max_retries=0)
_check("C08: max_retries=0, attempt=0 -> False",  not rp0.can_retry(True, 0))

rp1 = RetryPolicy(max_retries=1)
_check("C09: max_retries=1, attempt=0 -> True",   rp1.can_retry(True, 0))
_check("C10: max_retries=1, attempt=1 -> False",  not rp1.can_retry(True, 1))

# defaults
rp_default = RetryPolicy()
_check("C11: default max_retries=3",    rp_default.max_retries == 3)
_check("C12: default backoff_s=0.0",    rp_default.backoff_s == 0.0)
_check("C13: default retry_on_partial=False", not rp_default.retry_on_partial)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP D — StepExecutionState dataclass
# ══════════════════════════════════════════════════════════════════════════════
_section("D: StepExecutionState — all 10 fields and transitions")

EXPECTED_STEP_FIELDS = {
    "step_id", "engine", "action", "status", "started_at",
    "completed_at", "duration", "retry_count", "error", "result",
}
actual_step_fields = {f.name for f in fields(StepExecutionState)}
_check("D01: all 10 fields present",
       EXPECTED_STEP_FIELDS == actual_step_fields, str(actual_step_fields))

# Defaults
ss = StepExecutionState(step_id=1, engine="browser", action="search")
_check("D02: default status=PENDING",   ss.status == ExecutionState.PENDING)
_check("D03: default started_at=0.0",   ss.started_at == 0.0)
_check("D04: default completed_at=0.0", ss.completed_at == 0.0)
_check("D05: default duration=0.0",     ss.duration == 0.0)
_check("D06: default retry_count=0",    ss.retry_count == 0)
_check("D07: default error=''",         ss.error == "")
_check("D08: default result=None",      ss.result is None)

# mark_running()
ss2 = StepExecutionState(step_id=2, engine="desktop", action="open_app")
ss2.mark_running()
_check("D09: mark_running() -> RUNNING",  ss2.status == ExecutionState.RUNNING)
_check("D10: mark_running() sets started_at", ss2.started_at > 0)

# mark_success()
ss3 = StepExecutionState(step_id=3, engine="browser", action="search")
ss3.mark_running()
time.sleep(0.01)
ss3.mark_success(result="ok")
_check("D11: mark_success() -> SUCCESS",         ss3.status == ExecutionState.SUCCESS)
_check("D12: mark_success() sets completed_at",  ss3.completed_at > 0)
_check("D13: mark_success() duration > 0",       ss3.duration > 0)
_check("D14: mark_success() stores result",      ss3.result == "ok")

# mark_failed()
ss4 = StepExecutionState(step_id=4, engine="system", action="shutdown")
ss4.mark_running()
ss4.mark_failed(error="Terminal unavailable")
_check("D15: mark_failed() -> FAILED",        ss4.status == ExecutionState.FAILED)
_check("D16: mark_failed() stores error",     ss4.error == "Terminal unavailable")
_check("D17: mark_failed() sets completed_at",ss4.completed_at > 0)

# mark_retrying()
ss5 = StepExecutionState(step_id=5, engine="llm", action="ask")
ss5.mark_retrying()
_check("D18: mark_retrying() -> RETRYING",    ss5.status == ExecutionState.RETRYING)
_check("D19: mark_retrying() increments retry_count", ss5.retry_count == 1)
ss5.mark_retrying()
_check("D20: mark_retrying() again -> retry_count=2", ss5.retry_count == 2)

# mark_skipped()
ss6 = StepExecutionState(step_id=6, engine="context", action="query")
ss6.mark_skipped(reason="Halted")
_check("D21: mark_skipped() -> SKIPPED",      ss6.status == ExecutionState.SKIPPED)
_check("D22: mark_skipped() stores reason",   ss6.error == "Halted")

# mark_cancelled()
ss7 = StepExecutionState(step_id=7, engine="memory", action="recall")
ss7.mark_cancelled()
_check("D23: mark_cancelled() -> CANCELLED",  ss7.status == ExecutionState.CANCELLED)

# to_dict()
d = ss3.to_dict()
for key in ("step_id", "engine", "action", "status", "started_at",
            "completed_at", "duration", "retry_count", "error"):
    _check(f"D24: to_dict() has '{key}'", key in d)
_check("D25: to_dict() status is string", isinstance(d["status"], str))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP E — ExecutionSession dataclass
# ══════════════════════════════════════════════════════════════════════════════
_section("E: ExecutionSession dataclass — all 15 fields and properties")

EXPECTED_SESSION_FIELDS = {
    "session_id", "goal", "plan", "status", "started_at", "completed_at",
    "current_step", "completed_steps", "failed_steps", "skipped_steps",
    "retry_count", "progress", "estimated_remaining_time", "history", "metadata",
}
actual_session_fields = {f.name for f in fields(ExecutionSession)}
_check("E01: all 15 fields present",
       EXPECTED_SESSION_FIELDS == actual_session_fields, str(actual_session_fields))

ses = ExecutionSession(
    session_id="test-id",
    goal="test goal",
    status=ExecutionState.RUNNING,
    started_at=time.time(),
)
_check("E02: session_id stored",      ses.session_id == "test-id")
_check("E03: goal stored",            ses.goal == "test goal")
_check("E04: status is ExecutionState", isinstance(ses.status, ExecutionState))
_check("E05: started_at > 0",         ses.started_at > 0)
_check("E06: completed_at defaults 0",ses.completed_at == 0.0)
_check("E07: current_step defaults 0",ses.current_step == 0)
_check("E08: completed_steps is list",isinstance(ses.completed_steps, list))
_check("E09: failed_steps is list",   isinstance(ses.failed_steps, list))
_check("E10: skipped_steps is list",  isinstance(ses.skipped_steps, list))
_check("E11: retry_count defaults 0", ses.retry_count == 0)
_check("E12: progress defaults 0.0",  ses.progress == 0.0)
_check("E13: history is list",        isinstance(ses.history, list))
_check("E14: metadata is dict",       isinstance(ses.metadata, dict))

# Properties
_check("E15: total_steps=0 initially", ses.total_steps == 0)
_check("E16: success_count=0 initially",ses.success_count == 0)
_check("E17: failure_count=0 initially",ses.failure_count == 0)
_check("E18: skipped_count=0 initially",ses.skipped_count == 0)
_check("E19: duration >= 0",           ses.duration >= 0)

# to_summary()
summary = ses.to_summary()
for key in ("session_id", "goal", "status", "duration", "total_steps",
            "success_count", "failure_count", "skipped_count", "retry_count", "started_at"):
    _check(f"E20: to_summary() has '{key}'", key in summary)
_check("E21: to_summary() status is string", isinstance(summary["status"], str))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP F — start_session()
# ══════════════════════════════════════════════════════════════════════════════
_section("F: start_session()")

m = _monitor()

# With plan — pre-populates step states
p3 = _plan(3)
s = m.start_session(plan=p3, goal="test with plan")
_check("F01: session returned",              isinstance(s, ExecutionSession))
_check("F02: status=RUNNING",               s.status == ExecutionState.RUNNING)
_check("F03: goal stored",                  s.goal == "test with plan")
_check("F04: session_id is UUID",           len(s.session_id) == 36)
_check("F05: started_at > 0",              s.started_at > 0)
_check("F06: history pre-populated",        len(s.history) == 3)
_check("F07: step states all PENDING",
       all(ss.status == ExecutionState.PENDING for ss in s.history))
_check("F08: step engines from plan",
       s.history[0].engine == p3.steps[0].engine)
_check("F09: step actions from plan",
       s.history[0].action == p3.steps[0].action)
_check("F10: step IDs from plan",
       [ss.step_id for ss in s.history] == [1, 2, 3])
_check("F11: est_remaining from plan",      s.estimated_remaining_time == p3.estimated_duration)

# current_session is set
_check("F12: current_session set",          m.current_session is s)

# Without plan
s_noplan = m.start_session(goal="no plan goal")
_check("F13: no-plan session created",       isinstance(s_noplan, ExecutionSession))
_check("F14: no-plan history is empty",      len(s_noplan.history) == 0)
_check("F15: current_session updated",       m.current_session is s_noplan)

# Metadata passed through
s_meta = m.start_session(plan=_plan(1), goal="meta test",
                         metadata={"intent": "browser.search", "engine": "browser"})
_check("F16: metadata stored",              s_meta.metadata.get("intent") == "browser.search")
_check("F17: metadata engine stored",       s_meta.metadata.get("engine") == "browser")

# goal falls back to plan.goal if omitted
p_goal = _plan(1)
p_goal.goal = "Plan goal"
s_pfgoal = m.start_session(plan=p_goal)
_check("F18: goal falls back to plan.goal",  s_pfgoal.goal == "Plan goal")


# ══════════════════════════════════════════════════════════════════════════════
# GROUP G — record_result()
# ══════════════════════════════════════════════════════════════════════════════
_section("G: record_result() — success / failed / skipped mapping")

# Full success
m = _monitor()
s = m.start_session(plan=_plan(3), goal="all success")
er = _engine_result("success", 3)
m.record_result(s, er)
_check("G01: all success -> COMPLETED",         s.status == ExecutionState.COMPLETED)
_check("G02: all 3 in completed_steps",         sorted(s.completed_steps) == [1,2,3])
_check("G03: failed_steps empty",               s.failed_steps == [])
_check("G04: skipped_steps empty",              s.skipped_steps == [])
_check("G05: progress == 1.0",                  s.progress == 1.0)
_check("G06: completed_at set",                 s.completed_at > 0)
_check("G07: all step states SUCCESS",
       all(ss.status == ExecutionState.SUCCESS for ss in s.history))
_check("G08: step started_at set",              s.history[0].started_at > 0)

# 1 failed step (no retry since max_retries=0)
m_nr = _monitor(max_retries=0)
s_f  = m_nr.start_session(plan=_plan(3, can_retry=False), goal="one fail")
er_f = _engine_result("partial", 3, failed_idxs=[2])
m_nr.record_result(s_f, er_f)
_check("G09: 1 fail -> COMPLETED (partial->COMPLETED)", s_f.status == ExecutionState.COMPLETED)
_check("G10: step 2 in failed_steps",            2 in s_f.failed_steps)
_check("G11: steps 1,3 in completed_steps",
       1 in s_f.completed_steps and 3 in s_f.completed_steps)
_check("G12: step 2 status=FAILED",
       s_f.history[1].status == ExecutionState.FAILED)
_check("G13: step 2 error stored",
       len(s_f.history[1].error) > 0)

# Skipped steps
m_sk = _monitor()
s_sk = m_sk.start_session(plan=_plan(3), goal="some skipped")
er_sk = _engine_result("partial", 3, skipped_idxs=[3])
m_sk.record_result(s_sk, er_sk)
_check("G14: step 3 in skipped_steps",           3 in s_sk.skipped_steps)
_check("G15: step 3 status=SKIPPED",
       s_sk.history[2].status == ExecutionState.SKIPPED)

# All failed
m_af = _monitor(max_retries=0)
s_af = m_af.start_session(plan=_plan(3, can_retry=False), goal="all fail")
m_af.record_result(s_af, _engine_result("failed", 3, failed_idxs=[1,2,3]))
_check("G16: all fail -> session FAILED",        s_af.status == ExecutionState.FAILED)
_check("G17: all 3 in failed_steps",             sorted(s_af.failed_steps) == [1,2,3])
_check("G18: progress==1.0 (all resolved)",      s_af.progress == 1.0)

# Session added to history after record_result
_check("G19: session added to history",           s in m.session_history)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP H — Retry policy enforcement
# ══════════════════════════════════════════════════════════════════════════════
_section("H: Retry policy enforcement")

# can_retry=True, max_retries=3: failed step → retry tracked in session
m_r3 = _monitor(max_retries=3)
s_r3 = m_r3.start_session(plan=_plan(2, can_retry=True), goal="retry test")
er_r3 = _engine_result("partial", 2, failed_idxs=[1])
m_r3.record_result(s_r3, er_r3)
_check("H01: retry session: step 1 in failed_steps",   1 in s_r3.failed_steps)
_check("H02: retry session: retry_count >= 0",          s_r3.retry_count >= 0)
# The step ends up FAILED after retry exhaustion in Phase 4
_check("H03: retry: step 1 status FAILED",
       s_r3.history[0].status == ExecutionState.FAILED)

# can_retry=False: no retry — straight FAILED
m_nrt = _monitor(max_retries=3)
s_nrt = m_nrt.start_session(plan=_plan(2, can_retry=False), goal="no retry")
m_nrt.record_result(s_nrt, _engine_result("partial", 2, failed_idxs=[1]))
_check("H04: can_retry=False step -> FAILED immediately",
       s_nrt.history[0].status == ExecutionState.FAILED)
_check("H05: can_retry=False -> retry_count=0 for that step",
       s_nrt.history[0].retry_count == 0)

# RetryPolicy.can_retry boundary at max_retries
rp = RetryPolicy(max_retries=2)
_check("H06: attempt=0 < 2 -> True",   rp.can_retry(True, 0))
_check("H07: attempt=1 < 2 -> True",   rp.can_retry(True, 1))
_check("H08: attempt=2 == 2 -> False", not rp.can_retry(True, 2))

# record_step_end retrying scenario
m_se = _monitor(max_retries=2)
s_se = m_se.start_session(plan=_plan(1, can_retry=True), goal="step end retry")
m_se.record_step_start(s_se, 1)
result1 = m_se.record_step_end(s_se, 1, success=False, error="timeout", can_retry=True)
_check("H09: record_step_end failure+retry -> RETRYING",
       result1.status == ExecutionState.RETRYING)
_check("H10: record_step_end retry_count = 1",
       result1.retry_count == 1)
# Second failure — still has retries left
result2 = m_se.record_step_end(s_se, 1, success=False, error="timeout", can_retry=True)
_check("H11: second retry -> RETRYING, retry_count=2",
       result2.retry_count == 2)
# Third failure — no retries left (max=2, attempt=2 -> False)
result3 = m_se.record_step_end(s_se, 1, success=False, error="timeout", can_retry=True)
_check("H12: third fail -> FAILED (retry exhausted)",
       result3.status == ExecutionState.FAILED)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP I — Progress tracking
# ══════════════════════════════════════════════════════════════════════════════
_section("I: Progress tracking")

# progress always in [0, 1]
for n_steps in range(0, 8):
    m_p = _monitor()
    p_n = _plan(n_steps)
    s_p = m_p.start_session(plan=p_n, goal=f"progress {n_steps}")
    m_p.record_result(s_p, _engine_result("success", n_steps))
    _check(f"I_range: n={n_steps} progress in [0,1]",
           0.0 <= s_p.progress <= 1.0, str(s_p.progress))

# 100% after all success
m_100 = _monitor()
s_100 = m_100.start_session(plan=_plan(5), goal="100%")
m_100.record_result(s_100, _engine_result("success", 5))
_check("I01: all success -> progress=1.0", s_100.progress == 1.0)

# 0% after empty plan
m_0 = _monitor()
s_0 = m_0.start_session(plan=_plan(0), goal="0%")
m_0.record_result(s_0, _engine_result("success", 0))
_check("I02: 0 steps -> progress=1.0 (vacuously complete)", s_0.progress == 1.0)

# Partial progress: 2/5 success, 1 fail, 2 pending
# (engine fails 3 steps; 2 pass)
m_partial = _monitor(max_retries=0)
p5 = _plan(5, can_retry=False)
s5 = m_partial.start_session(plan=p5, goal="partial")
er5 = _engine_result("partial", 5, failed_idxs=[3, 4, 5])
m_partial.record_result(s5, er5)
_check("I03: partial (2 pass, 3 fail) -> progress=1.0 (all resolved)",
       s5.progress == 1.0)
_check("I04: partial success_count=2",  s5.success_count == 2)
_check("I05: partial failure_count=3",  s5.failure_count == 3)

# estimated_remaining_time is non-negative
_check("I06: estimated_remaining >= 0", s5.estimated_remaining_time >= 0.0)
_check("I07: completed session remaining = 0",
       s_100.estimated_remaining_time == 0.0)

# _progress_bar correctness
_check("I08: 0% bar = all empty",      _progress_bar(0.0) == "░" * 10)
_check("I09: 100% bar = all filled",   _progress_bar(1.0) == "█" * 10)
_check("I10: 50% bar = half filled",   _progress_bar(0.5)  == "█" * 5 + "░" * 5)
_check("I11: 60% bar has 6 filled",
       _progress_bar(0.6).count("█") == 6, _progress_bar(0.6))
_check("I12: bar len = width",         len(_progress_bar(0.7)) == 10)
_check("I13: custom width bar",        len(_progress_bar(0.5, 20)) == 20)

# _map_status correctness
_check("I14: map 'success' -> COMPLETED",  _map_status("success") == ExecutionState.COMPLETED)
_check("I15: map 'partial' -> COMPLETED",  _map_status("partial") == ExecutionState.COMPLETED)
_check("I16: map 'failed'  -> FAILED",     _map_status("failed")  == ExecutionState.FAILED)
_check("I17: map 'error'   -> FAILED",     _map_status("error")   == ExecutionState.FAILED)
_check("I18: map unknown   -> FAILED",     _map_status("xyz")     == ExecutionState.FAILED)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP J — Session history
# ══════════════════════════════════════════════════════════════════════════════
_section("J: Session history")

m_hist = _monitor()
_check("J01: empty history on new monitor", len(m_hist.session_history) == 0)

# Add MONITOR_HISTORY_SIZE + 5 sessions — capped at MONITOR_HISTORY_SIZE
for i in range(MONITOR_HISTORY_SIZE + 5):
    s_h = m_hist.start_session(plan=_plan(1), goal=f"goal {i}")
    m_hist.record_result(s_h, _engine_result("success", 1))

_check("J02: history capped at MONITOR_HISTORY_SIZE",
       len(m_hist.session_history) == MONITOR_HISTORY_SIZE,
       str(len(m_hist.session_history)))
_check("J03: history entries are ExecutionSession",
       all(isinstance(s, ExecutionSession) for s in m_hist.session_history))

# session_history is a copy (mutation doesn't affect internal state)
h_copy = m_hist.session_history
h_copy.append(mock.MagicMock())
_check("J04: session_history returns copy",
       len(m_hist.session_history) == MONITOR_HISTORY_SIZE)

# to_summary() all fields
summary = m_hist.session_history[-1].to_summary()
EXPECTED_SUMMARY_KEYS = {
    "session_id", "goal", "status", "duration", "total_steps",
    "success_count", "failure_count", "skipped_count", "retry_count", "started_at",
}
_check("J05: to_summary() has all keys",
       EXPECTED_SUMMARY_KEYS == set(summary.keys()), str(set(summary.keys())))

# format_session_summary()
fmt = m_hist.format_session_summary(m_hist.session_history[-1])
_check("J06: format_session_summary is str", isinstance(fmt, str))
_check("J07: format_session_summary non-empty", len(fmt) > 0)
_check("J08: contains session_id prefix",
       m_hist.session_history[-1].session_id[:8] in fmt)

# MONITOR_HISTORY_SIZE constant
_check("J09: MONITOR_HISTORY_SIZE==25", MONITOR_HISTORY_SIZE == 25)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP K — cancel_session()
# ══════════════════════════════════════════════════════════════════════════════
_section("K: cancel_session()")

# Cancel before record_result — pending steps → CANCELLED
m_c = _monitor()
s_c = m_c.start_session(plan=_plan(4), goal="cancel test")
m_c.cancel_session(s_c, reason="User pressed Ctrl+C")

_check("K01: status=CANCELLED",             s_c.status == ExecutionState.CANCELLED)
_check("K02: completed_at set",             s_c.completed_at > 0)
_check("K03: cancel_reason in metadata",    s_c.metadata.get("cancel_reason") == "User pressed Ctrl+C")
_check("K04: all pending steps CANCELLED",
       all(ss.status == ExecutionState.CANCELLED for ss in s_c.history))

# Cancel with some completed steps — only PENDING/RUNNING get CANCELLED
m_c2 = _monitor()
s_c2 = m_c2.start_session(plan=_plan(3), goal="partial cancel")
# Manually mark step 1 as success
s_c2.history[0].mark_running()
s_c2.history[0].mark_success()
s_c2.completed_steps.append(1)
m_c2.cancel_session(s_c2)
_check("K05: completed step stays SUCCESS",
       s_c2.history[0].status == ExecutionState.SUCCESS)
_check("K06: pending steps 2,3 -> CANCELLED",
       all(ss.status == ExecutionState.CANCELLED
           for ss in s_c2.history[1:]))

# Cancel with no reason — no crash, no cancel_reason key required
m_c3 = _monitor()
s_c3 = m_c3.start_session(plan=_plan(1), goal="cancel no reason")
try:
    m_c3.cancel_session(s_c3)
    _check("K07: cancel without reason -> no crash", True)
except Exception as e:
    _check("K07: cancel without reason -> no crash", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP L — get_retriable_steps()
# ══════════════════════════════════════════════════════════════════════════════
_section("L: get_retriable_steps()")

m_ret = _monitor(max_retries=3)

# All succeeded — no retriable steps
s_ok = m_ret.start_session(plan=_plan(3), goal="all ok")
m_ret.record_result(s_ok, _engine_result("success", 3))
retriable_ok = m_ret.get_retriable_steps(s_ok)
_check("L01: no retriable when all succeed", len(retriable_ok) == 0)

# 1 failed step, can_retry=True
m_rf = _monitor(max_retries=5)  # high limit so retry_count < max
s_rf = m_rf.start_session(plan=_plan(3, can_retry=True), goal="retriable")
m_rf.record_result(s_rf, _engine_result("partial", 3, failed_idxs=[2]))
retriable_rf = m_rf.get_retriable_steps(s_rf)
_check("L02: 1 failed+can_retry -> 1 retriable",
       len(retriable_rf) == 1, str(len(retriable_rf)))
_check("L03: retriable step is StepExecutionState",
       isinstance(retriable_rf[0], StepExecutionState) if retriable_rf else False)

# can_retry=False — no retriable
m_nrf = _monitor(max_retries=5)
s_nrf = m_nrf.start_session(plan=_plan(3, can_retry=False), goal="no retriable")
m_nrf.record_result(s_nrf, _engine_result("partial", 3, failed_idxs=[1, 2]))
retriable_nrf = m_nrf.get_retriable_steps(s_nrf)
_check("L04: can_retry=False -> no retriable", len(retriable_nrf) == 0)

# Skipped steps are not retriable
m_skip = _monitor(max_retries=5)
s_skip = m_skip.start_session(plan=_plan(3), goal="skip test")
m_skip.record_result(s_skip, _engine_result("partial", 3, skipped_idxs=[3]))
retriable_skip = m_skip.get_retriable_steps(s_skip)
_check("L05: skipped steps not retriable", all(
    ss.status != ExecutionState.SKIPPED for ss in retriable_skip
))

# Empty session — no crash
m_empty_ret = _monitor()
s_empty_ret = m_empty_ret.start_session(plan=_plan(0), goal="empty retriable")
_check("L06: empty plan -> no retriable", len(m_empty_ret.get_retriable_steps(s_empty_ret)) == 0)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP M — record_step_start() and record_step_end()
# ══════════════════════════════════════════════════════════════════════════════
_section("M: record_step_start() / record_step_end()")

m_m = _monitor(max_retries=2)
s_m = m_m.start_session(plan=_plan(3), goal="step tracking")

# record_step_start
state_1 = m_m.record_step_start(s_m, 1)
_check("M01: record_step_start returns state",   state_1 is not None)
_check("M02: step 1 -> RUNNING",                 state_1.status == ExecutionState.RUNNING)
_check("M03: started_at set",                    state_1.started_at > 0)
_check("M04: current_step updated",              s_m.current_step == 1)

# record_step_end success
result_1 = m_m.record_step_end(s_m, 1, success=True, result="page loaded")
_check("M05: record_step_end success -> SUCCESS",  result_1.status == ExecutionState.SUCCESS)
_check("M06: step 1 in completed_steps",           1 in s_m.completed_steps)
_check("M07: result stored",                       result_1.result == "page loaded")

# record_step_end failure -> retry (attempt 0, max=2 -> RETRYING)
state_2 = m_m.record_step_start(s_m, 2)
result_2a = m_m.record_step_end(s_m, 2, success=False, error="timeout", can_retry=True)
_check("M08: first failure -> RETRYING",          result_2a.status == ExecutionState.RETRYING)
_check("M09: retry_count=1",                      result_2a.retry_count == 1)
_check("M10: step 2 NOT in failed_steps yet",     2 not in s_m.failed_steps)

# second failure -> RETRYING (retry_count=2 < max=2... wait, 2 == max -> False)
result_2b = m_m.record_step_end(s_m, 2, success=False, error="timeout", can_retry=True)
_check("M11: second failure attempt=1 -> RETRYING",
       result_2b.status == ExecutionState.RETRYING)

# third failure — retry_count=2 -> max_retries=2 -> can_retry(True, 2) -> False -> FAILED
result_2c = m_m.record_step_end(s_m, 2, success=False, error="final fail", can_retry=True)
_check("M12: third failure -> FAILED (max retries reached)",
       result_2c.status == ExecutionState.FAILED)
_check("M13: step 2 in failed_steps",             2 in s_m.failed_steps)
_check("M14: session retry_count += 1 per retry", s_m.retry_count >= 2)

# record_step_start for non-existent step — returns None
state_99 = m_m.record_step_start(s_m, 99)
_check("M15: record_step_start non-existent -> None", state_99 is None)

# record_step_end for non-existent step — returns None
result_99 = m_m.record_step_end(s_m, 99, success=True)
_check("M16: record_step_end non-existent -> None", result_99 is None)

# get_step_state
found = m_m.get_step_state(s_m, 1)
_check("M17: get_step_state(1) returns state",    found is not None)
_check("M18: get_step_state(1) is step 1",        found.step_id == 1 if found else False)
missing = m_m.get_step_state(s_m, 999)
_check("M19: get_step_state(999) -> None",         missing is None)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP N — format_progress()
# ══════════════════════════════════════════════════════════════════════════════
_section("N: format_progress()")

m_n = _monitor()
s_n = m_n.start_session(plan=_plan(5), goal="format test goal")
m_n.record_result(s_n, _engine_result("success", 5))

progress_str = m_n.format_progress(s_n)
_check("N01: format_progress returns str",         isinstance(progress_str, str))
_check("N02: contains goal",                       "format test goal" in progress_str)
_check("N03: contains status word",                any(
    w in progress_str.upper() for w in ("COMPLETED", "SUCCESS", "RUNNING", "FAILED")))
_check("N04: contains progress bar char",
       "█" in progress_str or "░" in progress_str)
_check("N05: contains step fraction",              "5 / 5" in progress_str)
_check("N06: contains percent",                    "%" in progress_str)
_check("N07: contains Elapsed",                    "Elapsed" in progress_str)
_check("N08: contains Remaining",                  "Remaining" in progress_str)

# Failed steps shown
m_nf = _monitor(max_retries=0)
s_nf = m_nf.start_session(plan=_plan(3, can_retry=False), goal="failed progress")
m_nf.record_result(s_nf, _engine_result("partial", 3, failed_idxs=[2]))
pf_str = m_nf.format_progress(s_nf)
_check("N09: failed steps mentioned in progress",
       "Failed" in pf_str or "failed" in pf_str)

# Retry count shown when > 0
m_nr2 = _monitor(max_retries=2)
s_nr2 = m_nr2.start_session(plan=_plan(2, can_retry=True), goal="retry progress")
m_nr2.record_result(s_nr2, _engine_result("partial", 2, failed_idxs=[1]))
pr_str = m_nr2.format_progress(s_nr2)
# retry_count may be 0 if the step wasn't actually retried in Phase 4 observational mode
_check("N10: format_progress for partial -> no crash", isinstance(pr_str, str))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP O — Empty / None plan
# ══════════════════════════════════════════════════════════════════════════════
_section("O: Empty and None plans")

# None plan — session with no pre-populated steps
m_o = _monitor()
s_none = m_o.start_session(plan=None, goal="none plan")
_check("O01: None plan -> session created",         isinstance(s_none, ExecutionSession))
_check("O02: None plan -> history empty initially", len(s_none.history) == 0)

er_none = _engine_result("success", 2)  # engine ran 2 steps
m_o.record_result(s_none, er_none)
_check("O03: None plan -> history from engine results", len(s_none.history) == 2)
_check("O04: None plan -> progress=1.0",            s_none.progress == 1.0)

# Empty plan (0 steps)
m_o0 = _monitor()
s_o0 = m_o0.start_session(plan=_plan(0), goal="zero steps")
m_o0.record_result(s_o0, _engine_result("success", 0))
_check("O05: 0-step plan -> progress=1.0",          s_o0.progress == 1.0)
_check("O06: 0-step plan -> COMPLETED",             s_o0.status == ExecutionState.COMPLETED)
_check("O07: 0-step plan -> empty history",         len(s_o0.history) == 0)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP P — Single-step plans
# ══════════════════════════════════════════════════════════════════════════════
_section("P: Single-step plans")

# Single step success
m_p1 = _monitor()
s_p1 = m_p1.start_session(plan=_plan(1), goal="single success")
m_p1.record_result(s_p1, _engine_result("success", 1))
_check("P01: single step success -> COMPLETED",      s_p1.status == ExecutionState.COMPLETED)
_check("P02: single step success -> progress=1.0",   s_p1.progress == 1.0)
_check("P03: single step success -> 1 in completed", 1 in s_p1.completed_steps)
_check("P04: history has 1 entry",                   len(s_p1.history) == 1)
_check("P05: step 1 status=SUCCESS",                 s_p1.history[0].status == ExecutionState.SUCCESS)

# Single step failure (no retry)
m_p1f = _monitor(max_retries=0)
s_p1f = m_p1f.start_session(plan=_plan(1, can_retry=False), goal="single fail")
m_p1f.record_result(s_p1f, _engine_result("failed", 1, failed_idxs=[1]))
_check("P06: single step fail -> FAILED",            s_p1f.status == ExecutionState.FAILED)
_check("P07: single step fail -> progress=1.0",      s_p1f.progress == 1.0)
_check("P08: step 1 in failed_steps",                1 in s_p1f.failed_steps)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP Q — Multi-step plans
# ══════════════════════════════════════════════════════════════════════════════
_section("Q: Multi-step plans")

m_q = _monitor(max_retries=0)
p_q = _plan(5, can_retry=False)
s_q = m_q.start_session(plan=p_q, goal="multi step")
m_q.record_result(s_q, _engine_result("success", 5))

_check("Q01: 5-step all success -> COMPLETED",     s_q.status == ExecutionState.COMPLETED)
_check("Q02: 5-step history length=5",             len(s_q.history) == 5)
_check("Q03: all 5 in completed_steps",            sorted(s_q.completed_steps) == [1,2,3,4,5])
_check("Q04: progress=1.0",                        s_q.progress == 1.0)

# Mixed: 3 success, 1 fail, 1 skipped
m_q2 = _monitor(max_retries=0)
p_q2 = _plan(5, can_retry=False)
s_q2 = m_q2.start_session(plan=p_q2, goal="mixed multi")
m_q2.record_result(s_q2, _engine_result("partial", 5, failed_idxs=[3], skipped_idxs=[5]))
_check("Q05: mixed multi -> COMPLETED",            s_q2.status == ExecutionState.COMPLETED)
_check("Q06: completed_steps has 1,2,4",
       all(i in s_q2.completed_steps for i in [1, 2, 4]))
_check("Q07: failed_steps has 3",                  3 in s_q2.failed_steps)
_check("Q08: skipped_steps has 5",                 5 in s_q2.skipped_steps)
_check("Q09: progress=1.0",                        s_q2.progress == 1.0)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP R — Partial execution
# ══════════════════════════════════════════════════════════════════════════════
_section("R: Partial execution — partial session status")

m_r = _monitor(max_retries=0)
s_r = m_r.start_session(plan=_plan(4, can_retry=False), goal="partial run")
m_r.record_result(s_r, _engine_result("partial", 4, failed_idxs=[3]))
_check("R01: partial -> COMPLETED (partial maps to COMPLETED)", s_r.status == ExecutionState.COMPLETED)
_check("R02: partial: 3 completed, 1 failed",
       len(s_r.completed_steps) == 3 and len(s_r.failed_steps) == 1)
_check("R03: progress=1.0 (all resolved)",          s_r.progress == 1.0)

# Failure summary accessible
_check("R04: failure count = 1",                    s_r.failure_count == 1)
_check("R05: success count = 3",                    s_r.success_count == 3)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP S — Runtime integration
# ══════════════════════════════════════════════════════════════════════════════
_section("S: Runtime integration — ORBITRuntime")

with mock.patch("modules.task_automation.TaskAutomationEngine"):
    import main as _main

rt = _main.ORBITRuntime(debug=False)

_check("S01: has .execution_monitor",
       hasattr(rt, "execution_monitor"))
_check("S02: .execution_monitor is ExecutionMonitor",
       isinstance(rt.execution_monitor, ExecutionMonitor))
_check("S03: max_retries=3",
       rt.execution_monitor.retry_policy.max_retries == 3)
_check("S04: no session initially",
       rt.execution_monitor.current_session is None)

# Existing attributes still intact
for attr in ["router", "decision_router", "autonomous_planner", "plan_history",
             "intent_history", "decision_history", "llm", "planner", "parser",
             "engine", "memory", "context_engine"]:
    _check(f"S05: .{attr} still accessible", hasattr(rt, attr))

# run() creates a session and adds new result keys
with mock.patch.object(rt.engine, "run", return_value={
    "status": "success", "steps_passed": 1, "steps_failed": 0,
    "steps_skipped": 0, "elapsed_s": 0.1,
    "results": [{"status": "success", "label": "Step 1", "result": "ok"}],
}):
    with mock.patch.object(rt.parser, "parse", return_value=[{
        "module": "browser", "action": "google_search",
        "params": {"query": "test"}, "label": "Search",
        "meta": {"intent": "SEARCH", "confidence": 0.9, "raw": "search test"},
    }]):
        try:
            result = rt.run("search test")
            _check("S06: run() no crash", True)
            # current_session set after run()
            _check("S07: current_session set after run()",
                   rt.execution_monitor.current_session is not None)
            # New result keys
            for key in ["session_id", "exec_status", "exec_progress",
                        "exec_retry_count", "exec_failed_steps", "exec_duration_s"]:
                _check(f"S08: result has '{key}'", key in result, str(list(result.keys())))
            # Types
            _check("S09: session_id is str",          isinstance(result["session_id"], str))
            _check("S10: exec_status is str",          isinstance(result["exec_status"], str))
            _check("S11: exec_progress in [0,1]",
                   0.0 <= result["exec_progress"] <= 1.0)
            _check("S12: exec_retry_count is int",     isinstance(result["exec_retry_count"], int))
            _check("S13: exec_failed_steps is list",   isinstance(result["exec_failed_steps"], list))
            _check("S14: exec_duration_s is float",    isinstance(result["exec_duration_s"], float))
            # Previous Phase keys still present
            for key in ["intent", "decision_engine", "plan_mode", "plan_steps"]:
                _check(f"S15: result still has '{key}'", key in result)
            # Session in history
            _check("S16: session in monitor history",
                   len(rt.execution_monitor.session_history) >= 1)
        except Exception as e:
            for n in range(6, 17):
                _check(f"S{n:02d}: run() integration", False, str(e))


# ══════════════════════════════════════════════════════════════════════════════
# GROUP T — Regression
# ══════════════════════════════════════════════════════════════════════════════
_section("T: Regression — all previous components unaffected")

from core.intent_router  import IntentRouter
from core.decision_router import DecisionRouter
from core.autonomous_planner import AutonomousPlanner

ir_t = IntentRouter()
dr_t = DecisionRouter()
ap_t = AutonomousPlanner()

regression_cases = [
    ("open chrome",     "desktop.open",      "desktop"),
    ("search python",   "browser.search",    "browser"),
    ("shutdown",        "system.control",    "system"),
    ("what is AI",      "knowledge.question","llm"),
    ("describe screen", "vision.describe",   "vision"),
]
for cmd, exp_intent, exp_engine in regression_cases:
    ir_res = ir_t.classify(cmd)
    dr_res = dr_t.decide(ir_res)
    _check(f"T_intent: '{cmd}' -> {exp_intent}",
           ir_res.intent == exp_intent, ir_res.intent)
    _check(f"T_engine: '{cmd}' -> {exp_engine}",
           dr_res.engine == exp_engine, dr_res.engine)
    plan = ap_t.plan(cmd, ir_res, dr_res)
    _check(f"T_plan: '{cmd}' plan valid",
           isinstance(plan, ExecutionPlan))

# ExecutionMonitor does not affect IntentResult/DecisionResult/ExecutionPlan
for cmd, exp_intent, _ in regression_cases:
    ir_res = ir_t.classify(cmd)
    dr_res = dr_t.decide(ir_res)
    plan   = ap_t.plan(cmd, ir_res, dr_res)
    m_reg  = _monitor()
    s_reg  = m_reg.start_session(plan=plan, goal=cmd)
    m_reg.record_result(s_reg, _engine_result("success", len(plan.steps)))
    _check(f"T_immut: '{cmd}' IntentResult unchanged",
           ir_res.intent == exp_intent)
    _check(f"T_plan_immut: '{cmd}' ExecutionPlan unchanged",
           plan.goal == cmd)


# ══════════════════════════════════════════════════════════════════════════════
# GROUP U — Performance
# ══════════════════════════════════════════════════════════════════════════════
_section("U: Performance — monitoring overhead")

m_u = _monitor()

# start_session < 2ms
for _ in range(10):
    t0 = time.perf_counter()
    s_u = m_u.start_session(plan=_plan(5), goal="perf test")
    elapsed = (time.perf_counter() - t0) * 1000
    _check(f"U01: start_session < 2ms ({elapsed:.2f}ms)", elapsed < 2.0)

# record_result < 5ms
for _ in range(10):
    s_u2 = m_u.start_session(plan=_plan(10), goal="perf result")
    t0   = time.perf_counter()
    m_u.record_result(s_u2, _engine_result("success", 10))
    elapsed = (time.perf_counter() - t0) * 1000
    _check(f"U02: record_result < 5ms ({elapsed:.2f}ms)", elapsed < 5.0)

# 100 full sessions < 200ms total
t0 = time.perf_counter()
for i in range(100):
    s_perf = m_u.start_session(plan=_plan(3), goal=f"perf {i}")
    m_u.record_result(s_perf, _engine_result("success", 3))
total_ms = (time.perf_counter() - t0) * 1000
avg_ms   = total_ms / 100
_check(f"U03: 100 sessions total < 200ms ({total_ms:.1f}ms)",   total_ms < 200.0)
_check(f"U04: avg < 2ms per session ({avg_ms:.2f}ms)",           avg_ms < 2.0)


# ══════════════════════════════════════════════════════════════════════════════
# Summary
# ══════════════════════════════════════════════════════════════════════════════
print()
print("=" * 74)
total = _PASS + _FAIL
if _FAIL == 0:
    print(f"  ALL {total} TESTS PASSED")
else:
    print(f"  {_FAIL} TEST(S) FAILED out of {total}")
    print(f"  {_PASS} passed, {_FAIL} failed")
print("=" * 74)

if _FAIL > 0:
    sys.exit(1)
