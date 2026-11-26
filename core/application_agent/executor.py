"""
core/application_agent/executor.py
=====================================
NEMO Phase 20 -- Universal Desktop Agent: Task Executor (hardened)

Executes an ApplicationTask step-by-step using the ACT→OBSERVE→VERIFY→REPLAN loop.

Loop for each step:
  1. Check permission gate
  2. ACT: dispatch action via ActionDispatcher
  3. OBSERVE: capture screen state (rich on verify failure)
  4. VERIFY: check expected outcome
  5. If failed: DIAGNOSE → RECOVER → merge context_updates → RETRY or REPLAN
  6. Continue to next step

Phase 20 additions:
  - State tracker fully wired: step timing, recovery_attempt, recovery_action,
    verification_status, final_result, current_application updates
  - Recovery context_updates merged into task context after each recovery
  - Rich observation (capture_screenshot=True) enabled when verify fails
  - _should_continue_after_failure: real logic based on allow_failure flag
  - WorkflowPlanner.replan() called when recovery signals replan
  - set_final_result() called at task end with structured summary

Design principles:
  - Bounded: max_recovery_attempts per step is enforced
  - Safe: permission gate checked before every action
  - Observable: screen state captured; all steps logged to state tracker
  - Recoverable: multiple recovery strategies tried before failing
  - Non-destructive: dangerous actions require pre-confirmation (caller's responsibility)

SECURITY: All actions pass through AppPermissionGate.check() before execution.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional

from core.application_agent.task import ApplicationTask, StepStatus, TaskState, TaskStep

log = logging.getLogger("orbit.application_agent.executor")


class TaskExecutor:
    """
    Executes an ApplicationTask using the ACT→OBSERVE→VERIFY→REPLAN loop.

    Usage
    -----
        executor = TaskExecutor(dispatcher=dispatcher, computer=computer)
        result = executor.execute(task, on_confirm=confirm_fn)

    Parameters
    ----------
    dispatcher : ActionDispatcher
        Routes actions to adapters.
    computer : ComputerController, optional
        Generic computer interaction (observation, verification, recovery).
    permission_gate : AppPermissionGate, optional
        Pre-action permission checker.
    state_tracker : ApplicationStateTracker, optional
        Mutable state tracker — receives step timing, recovery, verification events.
    on_progress : callable, optional
        Called after each step: on_progress(task, step, result).
    observe_after_action : bool
        If True, take a lightweight observation after every successful action.
        Rich observation (screenshot+OCR) is always taken on verify failure.
    verify_all_steps : bool
        If True, attempt verification for every step (default: True).
    """

    def __init__(
        self,
        dispatcher: Any,
        computer: Optional[Any] = None,
        permission_gate: Optional[Any] = None,
        state_tracker: Optional[Any] = None,
        on_progress: Optional[Callable] = None,
        observe_after_action: bool = False,   # lightweight mode by default
        verify_all_steps: bool = True,
    ) -> None:
        self._dispatcher     = dispatcher
        self._computer       = computer
        self._perm_gate      = permission_gate
        self._state          = state_tracker
        self._on_progress    = on_progress
        self._observe_after  = observe_after_action
        self._verify_all     = verify_all_steps

    # -------------------------------------------------------------------------
    # Main execution entry point
    # -------------------------------------------------------------------------

    def execute(
        self,
        task: ApplicationTask,
        on_confirm: Optional[Callable[[str, Dict], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Execute all steps in an ApplicationTask.

        Parameters
        ----------
        task : ApplicationTask
            The task to execute.
        on_confirm : callable, optional
            Called for steps requiring confirmation.
            Signature: on_confirm(label: str, parameters: dict) -> bool
            Return True to allow, False to cancel.

        Returns
        -------
        dict
            Execution summary with task state and step results.
        """
        task.mark_started()
        if self._state:
            self._state.start_task(task)

        log.info(
            "[EXECUTOR] Starting task %r: %s (%d steps)",
            task.task_id, task.goal[:80], task.total_steps,
        )

        try:
            for step in task.steps:
                if task.state == TaskState.CANCELLED:
                    step.mark_skipped("Task was cancelled")
                    continue

                # Update current application in state tracker if known
                if self._state and step.parameters.get("application_id"):
                    self._state.set_application(step.parameters["application_id"])

                # Execute step with retry loop
                self._execute_step_with_recovery(step, task, on_confirm)

                # Check if task should halt
                if (
                    step.status == StepStatus.FAILED
                    and not step.allow_failure
                    and not self._should_continue_after_failure(step, task)
                ):
                    remaining = [
                        s for s in task.steps if s.status == StepStatus.PENDING
                    ]
                    for s in remaining:
                        s.mark_skipped("Task halted after step failure")
                    task.mark_failed(f"Step failed: {step.label!r} — {step.error}")
                    break

            else:
                # All steps completed
                if task.failed_steps == 0:
                    task.mark_success()
                elif task.completed_steps > 0:
                    task.mark_success()  # partial success
                else:
                    task.mark_failed("All steps failed")

        except Exception as exc:
            log.error("[EXECUTOR] Unexpected exception in task %r: %s", task.task_id, exc)
            task.mark_failed(f"Unexpected executor exception: {exc}")

        finally:
            # Record final result in state tracker
            if self._state:
                summary = task.summary()
                final = (
                    f"Task {task.state.value}: "
                    f"{task.completed_steps}/{task.total_steps} steps succeeded"
                )
                if task.context.get("output_file"):
                    final += f". Output: {task.context['output_file']}"
                elif task.context.get("output_path"):
                    final += f". Output: {task.context['output_path']}"
                self._state.set_final_result(final)
                self._state.complete_task(task)

            # Shutdown adapters
            try:
                self._dispatcher.shutdown()
            except Exception:
                pass

        summary = task.summary()
        log.info(
            "[EXECUTOR] Task %r %s: %d/%d steps completed in %.1fs",
            task.task_id, task.state.value,
            task.completed_steps, task.total_steps, task.duration_s,
        )
        return summary

    # -------------------------------------------------------------------------
    # Step execution with recovery loop
    # -------------------------------------------------------------------------

    def _execute_step_with_recovery(
        self,
        step: TaskStep,
        task: ApplicationTask,
        on_confirm: Optional[Callable],
    ) -> None:
        """Execute a step with bounded retry/recovery."""
        max_attempts = task.max_recovery_attempts + 1
        step_id = getattr(step, "step_id", step.label)

        # Record step start timing
        if self._state:
            self._state.record_step_start(step_id)

        for attempt in range(1, max_attempts + 1):
            # 1. Permission gate
            if step.requires_confirmation:
                confirmed = self._request_confirmation(step, on_confirm)
                if not confirmed:
                    step.mark_skipped("User did not confirm dangerous action")
                    log.info("[EXECUTOR] Step cancelled by user: %r", step.label)
                    if self._on_progress:
                        self._on_progress(task, step, None)
                    if self._state:
                        self._state.record_step_end(step_id)
                    return

            # 2. Check permission gate for this specific action
            if self._perm_gate:
                perm = self._perm_gate.check(step.action, step.parameters)
                if perm.requires_confirmation and not step.requires_confirmation:
                    confirmed = self._request_confirmation(step, on_confirm)
                    if not confirmed:
                        step.mark_skipped("Permission gate: confirmation denied")
                        if self._state:
                            self._state.record_step_end(step_id)
                        return

            # 3. ACT
            step.mark_started()
            log.info("[EXECUTOR] Step %d/%d (attempt %d): %s",
                     task.steps.index(step) + 1, task.total_steps, attempt, step.label)

            action_result = self._act(step, task.context)

            # 4. Update context with action result data
            if action_result.success and action_result.data:
                for k, v in action_result.data.items():
                    if k not in ("content",) and isinstance(v, (str, int, float, bool, list, dict)):
                        task.context[k] = v

            # 5. OBSERVE (lightweight after action; rich if verify may fail)
            if self._observe_after or not action_result.success:
                self._observe(task.context, rich=not action_result.success)

            # 6. VERIFY
            verified = self._verify(step, action_result, task.context)

            # Record verification status in state tracker
            if verified is not None and self._state:
                self._state.record_verification(step_id, verified.passed)

            # 7. Assess outcome
            if action_result.success and (verified is None or verified.passed):
                step.mark_success(action_result.to_dict())
                if self._on_progress:
                    self._on_progress(task, step, action_result)
                if self._state:
                    self._state.record_step_end(step_id)
                return

            # 8. RECOVER
            failure_reason = action_result.error or (
                "" if verified is None else (verified.message if not verified.passed else "")
            )
            if not failure_reason:
                failure_reason = "Action returned failure without specific error"

            if attempt <= task.max_recovery_attempts:
                recovery = self._recover(step, failure_reason, attempt, task.context)

                # Update state tracker with recovery info
                if self._state:
                    self._state.record_recovery_attempt(step_id)
                    if recovery.action_taken:
                        self._state.record_recovery_action(step_id, recovery.action_taken)

                # Merge recovery context updates into task context
                if recovery.context_updates:
                    task.context.update(recovery.context_updates)
                    log.debug("[EXECUTOR] Merged recovery context: %s",
                              list(recovery.context_updates.keys()))

                if recovery.should_fail:
                    step.mark_failed(recovery.message)
                    break

                if recovery.should_ask_user:
                    # Surface clarification request
                    step.mark_failed(f"Requires clarification: {recovery.message}")
                    task.context["clarification_needed"] = recovery.message
                    break

                if recovery.should_replan:
                    # Attempt real replanning via WorkflowPlanner
                    replanned = self._replan(step, recovery.message, task)
                    if not replanned:
                        step.mark_failed(f"Needs replanning (replan unavailable): {recovery.message}")
                    else:
                        step.mark_failed(f"Step replanned: {recovery.message}")
                    break

                # should_retry — take rich observation and continue loop
                log.info("[EXECUTOR] Recovery %d: %s", attempt, recovery.message)

                # On retry: take a rich observation to inform next attempt
                if recovery.context_updates.get("recovery_hint") == "enable_rich_observation":
                    self._observe(task.context, rich=True)

                time.sleep(0.5 * attempt)  # backoff
                continue

            # Max attempts exhausted
            step.mark_failed(f"Failed after {attempt} attempts: {failure_reason}")
            break

        if self._state:
            self._state.record_step_end(step_id)

        if self._on_progress:
            self._on_progress(task, step, None)

    # -------------------------------------------------------------------------
    # Sub-operations
    # -------------------------------------------------------------------------

    def _act(self, step: TaskStep, context: Dict) -> Any:
        """Execute the step action via ActionDispatcher."""
        try:
            return self._dispatcher.dispatch(
                action=step.action,
                parameters=step.parameters,
                task_context=context,
            )
        except Exception as exc:
            from core.application_agent.adapters.base import ActionResult
            return ActionResult.fail(f"Dispatcher exception: {exc}")

    def _observe(self, context: Dict, rich: bool = False) -> None:
        """
        Take a screen observation and update context.

        Parameters
        ----------
        rich : bool
            If True, capture screenshot and extract OCR text.
            If False, lightweight mode (no screenshot, no OCR).
        """
        if self._computer:
            try:
                obs = self._computer.observe(
                    capture_screenshot=rich,
                    extract_text=rich,
                )
                context["_last_active_window"] = obs.active_title
                context["_window_count"] = len(obs.windows)
                if rich and obs.ocr_text:
                    context["_last_ocr_text"] = obs.ocr_text
                if rich and obs.screenshot_path:
                    context["_last_screenshot"] = obs.screenshot_path
                if rich:
                    log.debug("[EXECUTOR] Rich observation: window=%r, ocr_len=%d",
                              obs.active_title, len(obs.ocr_text or ""))
            except Exception as exc:
                log.debug("[EXECUTOR] Observe failed: %s", exc)

    def _verify(
        self,
        step: TaskStep,
        action_result: Any,
        context: Dict,
    ) -> Optional[Any]:
        """Verify step outcome. Returns None if no verification spec."""
        if not self._verify_all:
            return None

        # Use explicit spec or infer from action
        spec = dict(step.verification) if step.verification else {}

        if not spec and self._computer:
            spec = self._computer.infer_verification(
                step.action,
                action_result.data if action_result.success else {},
                context,
            )

        if not spec:
            return None

        # Merge context into spec
        merged_spec = {**context, **spec}

        if self._computer:
            return self._computer.verify(merged_spec, action_result.data, context)

        # Fallback: file_exists check
        from core.computer_use.verification import ComputerVerifier
        return ComputerVerifier().verify(merged_spec, action_result.data, context)

    def _recover(
        self,
        step: TaskStep,
        failure_reason: str,
        attempt: int,
        context: Dict,
    ) -> Any:
        """Select and execute a recovery strategy."""
        if self._computer:
            return self._computer.recover(step, failure_reason, attempt, context)

        from core.computer_use.recovery import RecoveryEngine
        return RecoveryEngine().recover(step, failure_reason, attempt, context)

    def _replan(
        self,
        failed_step: TaskStep,
        failure_message: str,
        task: ApplicationTask,
    ) -> bool:
        """
        Attempt to replan the remaining steps after a step failure.

        Uses WorkflowPlanner.replan() if available.
        Returns True if replanning was attempted, False if unavailable.
        """
        try:
            from core.application_agent.workflow import WorkflowPlanner
            planner = WorkflowPlanner()
            remaining_goal = task.goal
            new_plan = planner.replan(
                goal=remaining_goal,
                failed_step_label=failed_step.label,
                failure_reason=failure_message,
                current_context=task.context,
            )
            if new_plan and new_plan.steps:
                log.info(
                    "[EXECUTOR] Replan produced %d new steps for task %r",
                    len(new_plan.steps), task.task_id,
                )
                # Store replan hint in context for outer orchestration
                task.context["replan_triggered"] = True
                task.context["replan_goal"] = remaining_goal
                task.context["replan_steps"] = len(new_plan.steps)
                return True
            return False
        except Exception as exc:
            log.debug("[EXECUTOR] Replan failed: %s", exc)
            return False

    def _request_confirmation(
        self,
        step: TaskStep,
        on_confirm: Optional[Callable],
    ) -> bool:
        """Request user confirmation. Returns True if confirmed, False if denied (fail-closed)."""
        if on_confirm is None:
            log.warning("[EXECUTOR] Denied step: %r (no confirmation handler — fail closed)", step.label)
            return False
        try:
            return bool(on_confirm(step.label, step.parameters))
        except Exception as exc:
            log.warning("[EXECUTOR] Confirmation handler raised for %r: %s — denying fail closed", step.label, exc)
            return False

    def _should_continue_after_failure(
        self,
        step: TaskStep,
        task: ApplicationTask,
    ) -> bool:
        """
        Decide whether to continue after a step failure.

        Rules:
        - If clarification is needed, halt and surface to user.
        - If step has allow_failure=True, continue to next step.
        - If replanning was triggered, halt current loop (outer orchestration handles).
        - Otherwise, halt the task.
        """
        if "clarification_needed" in task.context:
            return False

        if task.context.get("replan_triggered"):
            return False

        if getattr(step, "allow_failure", False):
            return True

        return False
