"""
core/agent_loop.py
==================
ORBIT Agent Mode v1 -- Goal-Oriented Autonomous Execution.

The AgentLoop is responsible for iterative execution only.
It does NOT plan, classify intent, route decisions, or execute tools directly.
All execution is delegated to the existing runtime.run() pipeline.

Responsibilities
----------------
* Maintain the active goal and current progress.
* Execute one plan step at a time via runtime.run().
* Observe results after each step.
* Decide whether another iteration is required.
* Request replanning only when needed (failure only, max MAX_REPLANS per goal).
* Request user confirmation before dangerous steps.
* Stop when the goal is complete or cancelled.
* Record completed goals in MemoryEngine (not a second persistence system).
* Update AgentMetrics with goal-level statistics.

Integration
-----------
AgentController.handle()
  Stage 8 : AutonomousPlanner.plan()    -> ExecutionPlan
  Stage 10: if loop.enabled and plan.steps:
                ctx = ExecutionContext(runtime, confirmation_fn, progress_fn, metrics)
                AgentLoop.run_goal(goal, plan, ctx)
            else:
                runtime.run(request.text)   [existing single-shot path]

V2 upgrade path (only _execute_step_impl needs to change):
  if hasattr(ctx.runtime, 'execute_step'):
      result = ctx.runtime.execute_step(step)
  else:
      result = ctx.runtime.run(command)

Design rules
------------
* AgentLoop.run_goal() never calls AgentController.handle().
* Replanning limited to MAX_REPLANS (2) per goal.
* Confirmation: step.parameters['requires_confirmation'] > action name set > regex.
* History: stored in MemoryEngine; only a lightweight ID index lives in-process.
* Goal IDs: every goal gets a UUID (prepares for multi-goal v2).
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from core.autonomous_planner import AutonomousPlanner, ExecutionPlan, PlanStep
    from core.memory_engine import MemoryEngine

_log = logging.getLogger("orbit.agent_loop")

# -- Constants -----------------------------------------------------------------
MAX_REPLANS        = 2
LOOP_HISTORY_SIZE  = 50
MAX_STEPS_PER_GOAL = 30

# Dangerous action names (explicit set -- preferred over regex)
_DANGEROUS_ACTIONS: frozenset = frozenset({
    "delete_file",       "delete_folder",    "delete_directory",
    "format_disk",       "format_drive",     "wipe_disk",
    "shutdown",          "restart",          "sleep",
    "shutdown_computer", "restart_computer", "reboot_computer",
    "power_off",         "kill_process",     "terminate_process",
    "overwrite_file",    "truncate_file",    "drop_database",
    "drop_table",        "purge_files",
    "invoke_element",    "set_value",        "toggle",          "set_toggle_state",
    "select_item",       "add_to_selection", "remove_from_selection",
    "select_combobox_item", "activate_menu_item", "execute_manifest",
    "uia.invoke_element","uia.set_value",    "uia.invoke",
    "uia.toggle",        "uia.set_toggle_state",
    "uia.select_item",   "uia.add_to_selection", "uia.remove_from_selection",
    "uia.select_combobox_item", "uia.activate_menu_item", "uia.execute_manifest",
})

# Regex fallback -- only fires when action name does not signal danger
_DANGEROUS_PATTERNS = re.compile(
    r"\b(delete|remove\s+all|wipe|format|erase|purge"
    r"|shutdown|restart|reboot|power.?off"
    r"|kill\s+all|terminate\s+all|overwrite|truncate"
    r"|drop\s+table|drop\s+database)\b",
    re.IGNORECASE,
)


# ==============================================================================
# ExecutionContext
# ==============================================================================

@dataclass
class ExecutionContext:
    """
    Encapsulates all runtime services and callbacks for one goal execution.

    Adding new services in v2 only requires a new field here -- no changes to
    run_goal(), _execute_from(), or resume().

    Parameters
    ----------
    runtime:
        ORBITRuntime instance. Execution delegated to runtime.run() in v1.
    confirmation_fn:
        f(description: str) -> bool. Called before dangerous steps.
        If None, dangerous steps fail closed (denied).
    progress_fn:
        f(step_num, total, description, status). Called after each step.
        status: 'running' | 'done' | 'failed'.
    metrics:
        AgentMetrics instance to update with goal-level counters.
    emergency_stop:
        Shared EmergencyStop latch checked before each step.
    cancellation_token:
        Shared CancellationToken checked before each step.
    """
    runtime:            Any
    confirmation_fn:    Optional[Callable[[str], bool]]               = None
    progress_fn:        Optional[Callable[[int, int, str, str], None]] = None
    metrics:            Optional[Any]                                  = None
    emergency_stop:     Optional[Any]                                  = None
    cancellation_token: Optional[Any]                                  = None


# ==============================================================================
# GoalStatus
# ==============================================================================

class GoalStatus(str, Enum):
    """Lifecycle states of a single goal in the AgentLoop."""
    IDLE      = "idle"
    RUNNING   = "running"
    PAUSED    = "paused"
    COMPLETED = "completed"
    FAILED    = "failed"
    CANCELLED = "cancelled"

    def is_terminal(self) -> bool:
        """Return True if this status represents a finished goal."""
        return self in (GoalStatus.COMPLETED, GoalStatus.FAILED, GoalStatus.CANCELLED)


# ==============================================================================
# GoalRecord
# ==============================================================================

@dataclass
class GoalRecord:
    """
    Immutable record of one completed (or cancelled / failed) goal.

    Stored in MemoryEngine under key orbit_goal_{goal_id}.
    The in-process index only stores goal_id strings (no duplicate persistence).
    """
    goal_id:         str
    goal:            str
    status:          GoalStatus
    started_at:      float
    completed_at:    float
    duration:        float
    total_steps:     int
    completed_steps: int
    failed_steps:    int
    replans:         int
    plan_summary:    str
    failures:        List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id":         self.goal_id,
            "goal":            self.goal,
            "status":          self.status.value,
            "started_at":      self.started_at,
            "completed_at":    self.completed_at,
            "duration_s":      round(self.duration, 2),
            "total_steps":     self.total_steps,
            "completed_steps": self.completed_steps,
            "failed_steps":    self.failed_steps,
            "replans":         self.replans,
            "plan_summary":    self.plan_summary,
            "failures":        self.failures,
        }


# ==============================================================================
# AgentLoop
# ==============================================================================

class AgentLoop:
    """
    Goal-oriented autonomous execution loop for ORBIT Agent Mode v1.

    Executes one plan step at a time, observes results, and decides whether
    to continue, replan, or stop. Never plans, routes, or executes tools
    directly -- those belong to the existing Brain pipeline.

    Usage (wired by ORBITRuntime)::

        loop = AgentLoop(planner=runtime.autonomous_planner, memory=runtime.memory)
        runtime.agent_controller.attach_loop(loop)

    Enabled/disabled via loop.enable() / loop.disable().
    When disabled, AgentController falls back to runtime.run() (existing path).
    """

    def __init__(
        self,
        planner:        Optional["AutonomousPlanner"] = None,
        memory:         Optional["MemoryEngine"]      = None,
        verbose:        bool                          = False,
        emergency_stop: Optional[Any]                 = None,
    ) -> None:
        self._planner        = planner
        self._memory         = memory
        self._verbose        = verbose
        self._emergency_stop = emergency_stop

        self.enabled: bool = False

        self._status:          GoalStatus                = GoalStatus.IDLE
        self._active_goal:     Optional[str]             = None
        self._active_goal_id:  Optional[str]             = None
        self._active_plan:     Optional["ExecutionPlan"] = None
        self._current_step:    int                       = 0

        self._paused_state: Optional[Dict[str, Any]] = None
        self._goal_ids: List[str] = []   # lightweight ID index (records in MemoryEngine)

        self._replans_this_goal:    int = 0
        self._iterations_this_goal: int = 0

    # -- Mode control ----------------------------------------------------------

    def enable(self) -> None:
        """Enable Agent Mode."""
        self.enabled = True
        _log.info("[LOOP] Agent Mode ENABLED")

    def disable(self) -> None:
        """Disable Agent Mode (does not cancel an active goal)."""
        self.enabled = False
        _log.info("[LOOP] Agent Mode DISABLED")

    # -- Goal control ----------------------------------------------------------

    def stop(self, goal_id: Optional[str] = None) -> str:
        """
        Cancel the active goal.

        Parameters
        ----------
        goal_id : str, optional
            If provided and does not match the active goal, returns error.
        """
        if self._status not in (GoalStatus.RUNNING, GoalStatus.PAUSED):
            return "No active goal to stop."
        if goal_id is not None and goal_id != self._active_goal_id:
            return (
                f"Goal ID {goal_id!r} does not match the active goal "
                f"({self._active_goal_id!r})."
            )
        self._status = GoalStatus.CANCELLED
        self._paused_state = None
        goal = self._active_goal or "unknown"
        gid  = self._active_goal_id or ""
        _log.info("[LOOP] Goal cancelled: %r (id=%s)", goal, gid)
        return f"Goal cancelled: {goal!r}  (id: {gid})"

    def pause(self) -> str:
        """Request a pause between steps."""
        if self._status == GoalStatus.RUNNING:
            self._status = GoalStatus.PAUSED
            return (
                f"Goal paused at step {self._current_step}. "
                "Type 'agent_resume' to continue."
            )
        return "No running goal to pause."

    def resume(
        self,
        ctx:     ExecutionContext,
        goal_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Resume a paused goal.

        Parameters
        ----------
        ctx : ExecutionContext
            Fresh context with runtime + callbacks (callbacks cannot be serialised).
        goal_id : str, optional
            Validate before resuming.
        """
        if self._status != GoalStatus.PAUSED or self._paused_state is None:
            return {
                "status": "error", "message": "No paused goal to resume.",
                "steps_passed": 0, "steps_failed": 0, "steps_skipped": 0,
                "elapsed_s": 0.0, "parse_ms": 0,
            }
        if goal_id is not None and goal_id != self._active_goal_id:
            return {
                "status": "error",
                "message": (
                    f"Goal ID {goal_id!r} does not match paused goal "
                    f"({self._active_goal_id!r})."
                ),
                "steps_passed": 0, "steps_failed": 0, "steps_skipped": 0,
                "elapsed_s": 0.0, "parse_ms": 0,
            }
        state = self._paused_state
        self._paused_state = None
        self._status = GoalStatus.RUNNING
        return self._execute_from(
            goal           = state["goal"],
            steps          = state["remaining_steps"],
            step_start_idx = state["step_idx"],
            ctx            = ctx,
            t_start        = state["t_start"],
            accumulated    = state["accumulated"],
        )

    # -- Main entry point ------------------------------------------------------

    def run_goal(
        self,
        goal: str,
        plan: "ExecutionPlan",
        ctx:  ExecutionContext,
    ) -> Dict[str, Any]:
        """
        Execute goal iteratively through the steps in plan.

        Returns a dict matching engine-result shape expected by AgentController
        Stage 10.  Returns {'status': 'fallback'} when plan has no concrete steps.
        """
        steps = list(plan.steps) if plan.steps else []

        if not steps:
            _log.info("[LOOP] Plan has no concrete steps -- signalling fallback.")
            return {"status": "fallback", "message": "No plan steps -- using standard execution."}

        if len(steps) > MAX_STEPS_PER_GOAL:
            _log.warning("[LOOP] Plan has %d steps (> MAX=%d) -- signalling fallback.",
                         len(steps), MAX_STEPS_PER_GOAL)
            return {
                "status": "fallback",
                "message": f"Plan has too many steps ({len(steps)}) -- using standard execution.",
            }

        goal_id = str(uuid.uuid4())[:12]
        t_start = time.perf_counter()

        self._active_goal          = goal
        self._active_goal_id       = goal_id
        self._active_plan          = plan
        self._current_step         = 0
        self._status               = GoalStatus.RUNNING
        self._replans_this_goal    = 0
        self._iterations_this_goal = 0

        if ctx.metrics is not None:
            try:
                ctx.metrics.active_goal = goal
            except AttributeError:
                pass

        _log.info("[LOOP] Starting goal %r  id=%s  steps=%d", goal, goal_id, len(steps))
        accumulated: Dict[str, Any] = {"passed": 0, "failed": 0, "results": []}
        return self._execute_from(
            goal=goal, steps=steps, step_start_idx=0,
            ctx=ctx, t_start=t_start, accumulated=accumulated,
        )

    # -- Core iteration loop ---------------------------------------------------

    def _execute_from(
        self,
        goal:           str,
        steps:          List["PlanStep"],
        step_start_idx: int,
        ctx:            ExecutionContext,
        t_start:        float,
        accumulated:    Dict[str, Any],
    ) -> Dict[str, Any]:
        """Core step-by-step iteration -- shared by run_goal() and resume()."""
        step_idx = step_start_idx

        while step_idx < len(steps):
            step = steps[step_idx]
            self._current_step = step_idx + 1

            if self._status == GoalStatus.CANCELLED:
                break

            if self._status == GoalStatus.PAUSED:
                self._paused_state = {
                    "goal":            goal,
                    "remaining_steps": steps,
                    "step_idx":        step_idx,
                    "t_start":         t_start,
                    "accumulated":     accumulated,
                }
                break

            _es = ctx.emergency_stop if ctx.emergency_stop is not None else self._emergency_stop
            if _es is not None:
                _es_active = (
                    _es.is_active()
                    if hasattr(_es, "is_active")
                    else bool(_es.is_set())
                )
                if _es_active:
                    from core.cancellation import StoppedError
                    raise StoppedError("EmergencyStop triggered during AgentLoop step execution")

            if ctx.cancellation_token is not None and getattr(ctx.cancellation_token, "is_cancelled", lambda: False)():
                from core.cancellation import CancelledError
                raise CancelledError("CancellationToken cancelled during AgentLoop step")

            if self._step_requires_confirmation(step):
                confirmed = self._request_confirmation(step, ctx)
                if not confirmed:
                    _log.info("[LOOP] User declined step %d: %r",
                              self._current_step, step.description)
                    self._status = GoalStatus.CANCELLED
                    break

            if ctx.progress_fn is not None:
                try:
                    ctx.progress_fn(self._current_step, len(steps), step.description, "running")
                except Exception:
                    pass

            if self._verbose:
                _log.info("[LOOP] Step %d/%d: %r", self._current_step, len(steps), step.description)

            success, step_result, error_msg = self._execute_step_impl(
                step, ctx, already_confirmed=True
            )
            self._iterations_this_goal += 1

            if success:
                accumulated["passed"] += 1
                accumulated["results"].append({
                    "step": step_idx + 1, "description": step.description, "status": "success",
                })
                if ctx.progress_fn is not None:
                    try:
                        ctx.progress_fn(self._current_step, len(steps), step.description, "done")
                    except Exception:
                        pass
            else:
                accumulated["failed"] += 1
                is_indeterminate = bool(
                    isinstance(step_result, dict)
                    and (
                        step_result.get("status") == "indeterminate"
                        or step_result.get("may_have_mutated") is True
                    )
                )
                if is_indeterminate:
                    accumulated["results"].append({
                        "step": step_idx + 1,
                        "description": step.description,
                        "status": "indeterminate",
                        "error": error_msg,
                        "may_have_mutated": True,
                        "requires_reinspection": bool(
                            step_result.get("requires_reinspection", True)
                        ),
                    })
                    if ctx.progress_fn is not None:
                        try:
                            ctx.progress_fn(self._current_step, len(steps), step.description, "failed")
                        except Exception:
                            pass
                    _log.error(
                        "[LOOP] Step %d returned INDETERMINATE state -- aborting immediately without retry/replan.",
                        self._current_step,
                    )
                    self._status = GoalStatus.FAILED
                    break

                accumulated["results"].append({
                    "step": step_idx + 1, "description": step.description,
                    "status": "failed", "error": error_msg,
                })
                if ctx.progress_fn is not None:
                    try:
                        ctx.progress_fn(self._current_step, len(steps), step.description, "failed")
                    except Exception:
                        pass

                if step.can_retry and self._replans_this_goal < MAX_REPLANS:
                    new_steps = self._try_replan(goal, step_idx, steps, step_result)
                    if new_steps:
                        self._replans_this_goal += 1
                        steps    = new_steps
                        step_idx = 0
                        _log.info("[LOOP] Replanned -> %d new steps", len(steps))
                        continue

                if not step.optional:
                    _log.warning("[LOOP] Non-optional step %d failed -- aborting.", self._current_step)
                    self._status = GoalStatus.FAILED
                    break

            step_idx += 1

        return self._finalize_goal(goal=goal, steps=steps, accumulated=accumulated,
                                   t_start=t_start, ctx=ctx)

    # -- Step execution -- V2 upgrade point ------------------------------------

    def _execute_step_impl(
        self,
        step: "PlanStep",
        ctx:  ExecutionContext,
        *,
        already_confirmed: bool = False,
    ) -> Tuple[bool, Dict[str, Any], str]:
        """
        Execute a single PlanStep via the existing runtime pipeline.

        Enforces EmergencyStop, CancellationToken, and per-step risk
        classification / confirmation before delegating to ctx.runtime.run().

        Returns (success, result_dict, error_message).
        """
        _es = ctx.emergency_stop if ctx.emergency_stop is not None else self._emergency_stop
        if _es is not None:
            _es_active = (
                _es.is_active()
                if hasattr(_es, "is_active")
                else bool(_es.is_set())
            )
            if _es_active:
                from core.cancellation import StoppedError
                raise StoppedError("EmergencyStop triggered before AgentLoop step execution")

        if ctx.cancellation_token is not None and getattr(ctx.cancellation_token, "is_cancelled", lambda: False)():
            from core.cancellation import CancelledError
            raise CancelledError("CancellationToken cancelled before AgentLoop step execution")

        if not already_confirmed and self._step_requires_confirmation(step):
            if not self._request_confirmation(step, ctx):
                return (
                    False,
                    {"status": "cancelled", "message": "Step confirmation denied"},
                    "Step confirmation denied",
                )

        command = step.description.strip()
        if not command:
            param_vals = " ".join(str(v) for v in step.parameters.values())
            command = f"{step.action} {param_vals}".strip() or step.action

        try:
            result  = ctx.runtime.run(command)
            if isinstance(result, dict) and (
                result.get("status") == "indeterminate"
                or result.get("may_have_mutated") is True
            ):
                err = result.get("message") or result.get("error") or "Operation state INDETERMINATE"
                return False, {
                    **result,
                    "status": "indeterminate",
                    "may_have_mutated": True,
                    "requires_reinspection": bool(result.get("requires_reinspection", True)),
                }, err
            success = result.get("status") in ("success", "partial")
            error   = "" if success else result.get("message", "Step failed")
            return success, result, error
        except Exception as exc:
            try:
                from core.uia_contracts import UIAIndeterminateError
                if isinstance(exc, UIAIndeterminateError):
                    _log.error("[LOOP] Step raised UIAIndeterminateError: %s", exc)
                    return False, {
                        "status": "indeterminate",
                        "message": str(exc),
                        "may_have_mutated": True,
                        "requires_reinspection": True,
                    }, str(exc)
            except Exception:
                pass
            _log.error("[LOOP] Step execution exception: %s", exc)
            return False, {"status": "error", "message": str(exc)}, str(exc)

    # -- Confirmation helpers --------------------------------------------------

    def _step_requires_confirmation(self, step: "PlanStep") -> bool:
        """
        Return True if this step requires confirmation before executing.

        Priority (highest to lowest):
        1. step.parameters['requires_confirmation'] = True  (planner-set -- preferred)
        2. step.action in _DANGEROUS_ACTIONS  (known dangerous action names)
        3. ToolRegistry risk level (DANGEROUS / CRITICAL when registered)
        4. _DANGEROUS_PATTERNS regex on step.description  (last resort)
        """
        if step.parameters.get("requires_confirmation", False):
            return True
        if step.action in _DANGEROUS_ACTIONS:
            return True
        try:
            from core.tool_registry import ORBIT_REGISTRY, RiskLevel
            tool = ORBIT_REGISTRY.get_tool(step.action or "")
            if tool is None and step.action:
                for t in ORBIT_REGISTRY._tools.values():
                    if t.action == step.action:
                        tool = t
                        break
            if tool is not None and tool.risk in (RiskLevel.DANGEROUS, RiskLevel.CRITICAL):
                return True
        except Exception:
            pass
        return bool(_DANGEROUS_PATTERNS.search(step.description))

    def _request_confirmation(self, step: "PlanStep", ctx: ExecutionContext) -> bool:
        """Call ctx.confirmation_fn. Fails closed (returns False) if no fn provided."""
        if ctx.confirmation_fn is None:
            _log.warning(
                "[LOOP] No confirmation_fn available -- denying step %d (%r) fail-closed.",
                self._current_step,
                getattr(step, "action", step.description),
            )
            return False
        total = len(self._active_plan.steps) if self._active_plan else 0
        desc  = f"Step {self._current_step}/{total}: {step.description}"
        try:
            return bool(ctx.confirmation_fn(desc))
        except Exception as exc:
            _log.warning("[LOOP] confirmation_fn raised: %s -- defaulting to deny.", exc)
            return False

    # -- Replanning ------------------------------------------------------------

    def _try_replan(
        self,
        goal:          str,
        failed_idx:    int,
        current_steps: List["PlanStep"],
        failed_result: Dict[str, Any],
    ) -> Optional[List["PlanStep"]]:
        """Attempt replanning after step failure.  Returns new steps or None."""
        if self._planner is None:
            return None

        failed_step = current_steps[failed_idx]
        remaining   = [s.description for s in current_steps[failed_idx:] if s.description][:5]
        replan_goal = (
            f"Continue: {goal}. "
            f"Failed at: {failed_step.description!r}. "
            f"Error: {failed_result.get('message', 'unknown')}. "
            f"Remaining: {', '.join(remaining)}."
        )

        try:
            _log.info("[LOOP] Replanning (attempt %d): %r", self._replans_this_goal + 1, goal)
            new_plan = self._planner.plan(goal=replan_goal)
            if new_plan and new_plan.steps and 0 < len(new_plan.steps) <= MAX_STEPS_PER_GOAL:
                _log.info("[LOOP] Replan succeeded -> %d steps", len(new_plan.steps))
                return new_plan.steps
            _log.info("[LOOP] Replan produced no usable steps.")
        except Exception as exc:
            _log.warning("[LOOP] Replan exception: %s", exc)
        return None

    # -- Goal finalization -----------------------------------------------------

    def _finalize_goal(
        self,
        goal:        str,
        steps:       List["PlanStep"],
        accumulated: Dict[str, Any],
        t_start:     float,
        ctx:         ExecutionContext,
    ) -> Dict[str, Any]:
        """Build final result dict, update metrics, persist to MemoryEngine."""
        duration = time.perf_counter() - t_start
        passed   = accumulated["passed"]
        failed   = accumulated["failed"]
        results  = accumulated["results"]
        goal_id  = self._active_goal_id or str(uuid.uuid4())[:12]

        has_indeterminate = any(
            r.get("status") == "indeterminate" or r.get("may_have_mutated") is True
            for r in results
        )

        if self._status == GoalStatus.CANCELLED:
            overall, msg, final_status = "error", f"Goal cancelled: {goal}", GoalStatus.CANCELLED
        elif has_indeterminate:
            overall, msg, final_status = (
                "indeterminate",
                f"Goal halted in INDETERMINATE state (re-inspection required): {goal}",
                GoalStatus.FAILED,
            )
        elif self._status == GoalStatus.FAILED:
            overall, msg, final_status = "error", f"Goal failed: {goal}", GoalStatus.FAILED
        elif failed == 0 and passed > 0:
            overall, msg, final_status = "success", f"Goal completed: {goal}", GoalStatus.COMPLETED
        elif passed > 0:
            overall = "partial"
            msg = f"Goal partially completed ({passed}/{passed + failed} steps): {goal}"
            final_status = GoalStatus.COMPLETED
        else:
            overall, msg, final_status = "error", f"Goal failed -- no steps succeeded: {goal}", GoalStatus.FAILED

        self._status = final_status
        failures = [r["error"] for r in results if r.get("status") in ("failed", "indeterminate") and r.get("error")]
        record = GoalRecord(
            goal_id         = goal_id,
            goal            = goal,
            status          = final_status,
            started_at      = t_start,
            completed_at    = time.time(),
            duration        = duration,
            total_steps     = len(steps),
            completed_steps = passed,
            failed_steps    = failed,
            replans         = self._replans_this_goal,
            plan_summary    = self._active_plan.summary if self._active_plan else "",
            failures        = failures,
        )
        self._persist_goal(goal_id, record)
        self._update_agent_metrics(ctx.metrics, final_status, len(steps), duration)

        self._active_goal    = None
        self._active_goal_id = None
        self._active_plan    = None

        _log.info("[LOOP] Goal %s: %s  %.1fs  %d/%d steps",
                  goal_id, final_status.value, duration, passed, passed + failed)

        return {
            "status":        overall,
            "message":       msg,
            "steps_passed":  passed,
            "steps_failed":  failed,
            "steps_skipped": 0,
            "elapsed_s":     round(duration, 3),
            "parse_ms":      0,
            "results":       results,
            "goal":          goal,
            "goal_id":       goal_id,
            "replans":       self._replans_this_goal,
            "may_have_mutated": has_indeterminate,
            "requires_reinspection": has_indeterminate,
        }

    # -- Persistence: MemoryEngine (not a second store) ------------------------

    def _persist_goal(self, goal_id: str, record: GoalRecord) -> None:
        """
        Persist a GoalRecord to MemoryEngine and update the ID index.

        Only the goal_id string lives in self._goal_ids (lightweight).
        Full record lives in MemoryEngine under orbit_goal_{goal_id}.
        """
        self._goal_ids.append(goal_id)
        if len(self._goal_ids) > LOOP_HISTORY_SIZE:
            self._goal_ids = self._goal_ids[-LOOP_HISTORY_SIZE:]
        if self._memory is None:
            return
        try:
            self._memory.remember(
                "orbit_goal_" + goal_id,
                json.dumps(record.to_dict()),
                category="custom",
                semantic_type="string",
            )
        except Exception as exc:
            _log.warning("[LOOP] Failed to persist goal %s: %s", goal_id, exc)

    # -- Metrics update --------------------------------------------------------

    def _update_agent_metrics(
        self,
        metrics:      Optional[Any],
        final_status: GoalStatus,
        total_steps:  int,
        duration:     float,
    ) -> None:
        """Update AgentMetrics goal counters.  Graceful if new fields are absent."""
        if metrics is None:
            return
        try:
            metrics.active_goal = None
            metrics.iterations += self._iterations_this_goal
            metrics.replans    += self._replans_this_goal
            if final_status == GoalStatus.COMPLETED:
                metrics.completed_goals     += 1
                metrics.total_goal_steps    += total_steps
                metrics.total_goal_duration += duration
            elif final_status == GoalStatus.CANCELLED:
                metrics.cancelled_goals += 1
        except AttributeError:
            pass

    # -- Status & history API --------------------------------------------------

    def get_status(self) -> Dict[str, Any]:
        """Return current loop state.  goal_id is exposed for CLI commands."""
        total = len(self._active_plan.steps) if self._active_plan else 0
        return {
            "enabled":      self.enabled,
            "status":       self._status.value,
            "active_goal":  self._active_goal,
            "goal_id":      self._active_goal_id,
            "current_step": self._current_step,
            "total_steps":  total,
            "replans":      self._replans_this_goal,
        }

    def get_history(self) -> List[Dict[str, Any]]:
        """Return completed goal records (most recent first) from MemoryEngine."""
        if self._memory is None or not self._goal_ids:
            return []
        records: List[Dict[str, Any]] = []
        for gid in reversed(self._goal_ids):
            try:
                raw = self._memory.recall("orbit_goal_" + gid)
                if raw:
                    records.append(json.loads(raw))
            except Exception:
                pass
        return records

    def clear_history(self) -> None:
        """Clear the in-process goal ID index (MemoryEngine records are kept)."""
        self._goal_ids.clear()

    @property
    def active_goal(self) -> Optional[str]:
        """Currently active goal string, or None."""
        return self._active_goal

    @property
    def active_goal_id(self) -> Optional[str]:
        """Currently active goal UUID, or None."""
        return self._active_goal_id

    @property
    def status(self) -> GoalStatus:
        """Current GoalStatus."""
        return self._status
