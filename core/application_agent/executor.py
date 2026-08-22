"""
core/application_agent/executor.py
=====================================
NEMO Phase 18 -- Universal Desktop Agent: Task Executor

Executes an ApplicationTask step-by-step using the ACT→OBSERVE→VERIFY→REPLAN loop.

Loop for each step:
  1. Check permission gate
  2. ACT: dispatch action via ActionDispatcher
  3. OBSERVE: capture screen state
  4. VERIFY: check expected outcome
  5. If failed: DIAGNOSE → RECOVER → RETRY or REPLAN
  6. Continue to next step

Design principles:
  - Bounded: max_recovery_attempts per step is enforced
  - Safe: permission gate checked before every action
  - Observable: screen state captured after each significant action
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
    computer : ComputerController
        Generic computer interaction (observation, verification, recovery).
    permission_gate : AppPermissionGate, optional
        Pre-action permission checker.
    state_tracker : ApplicationStateTracker, optional
        Mutable state tracker.
    on_progress : callable, optional
        Called after each step: on_progress(task, step, result).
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
            if self._state:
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

        for attempt in range(1, max_attempts + 1):
            # 1. Permission gate
            if step.requires_confirmation:
                confirmed = self._request_confirmation(step, on_confirm)
                if not confirmed:
                    step.mark_skipped("User did not confirm dangerous action")
                    log.info("[EXECUTOR] Step cancelled by user: %r", step.label)
                    if self._on_progress:
                        self._on_progress(task, step, None)
                    return

            # 2. Check permission gate for this specific action
            if self._perm_gate:
                perm = self._perm_gate.check(step.action, step.parameters)
                if perm.requires_confirmation and not step.requires_confirmation:
                    confirmed = self._request_confirmation(step, on_confirm)
                    if not confirmed:
                        step.mark_skipped("Permission gate: confirmation denied")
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

            # 5. OBSERVE (lightweight — only when enabled or on failure)
            if self._observe_after or not action_result.success:
                self._observe(task.context)

            # 6. VERIFY
            verified = self._verify(step, action_result, task.context)

            # 7. Assess outcome
            if action_result.success and (verified is None or verified.passed):
                step.mark_success(action_result.to_dict())
                if self._on_progress:
                    self._on_progress(task, step, action_result)
                return

            # 8. RECOVER
            failure_reason = action_result.error or (
                "" if verified is None else (verified.message if not verified.passed else "")
            )
            if not failure_reason:
                failure_reason = "Action returned failure without specific error"

            if attempt <= task.max_recovery_attempts:
                recovery = self._recover(step, failure_reason, attempt, task.context)

                if recovery.should_fail:
                    step.mark_failed(recovery.message)
                    break

                if recovery.should_ask_user:
                    # Surface clarification request
                    step.mark_failed(f"Requires clarification: {recovery.message}")
                    task.context["clarification_needed"] = recovery.message
                    break

                if recovery.should_replan:
                    # Mark as failed but allow task-level handling
                    step.mark_failed(f"Needs replanning: {recovery.message}")
                    break

                # should_retry — continue loop
                log.info("[EXECUTOR] Recovery %d: %s", attempt, recovery.message)
                time.sleep(0.5 * attempt)  # backoff
                continue

            # Max attempts exhausted
            step.mark_failed(f"Failed after {attempt} attempts: {failure_reason}")
            break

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

    def _observe(self, context: Dict) -> None:
        """Take a lightweight screen observation and update context."""
        if self._computer:
            try:
                obs = self._computer.observe(capture_screenshot=False, extract_text=False)
                context["_last_active_window"] = obs.active_title
                context["_window_count"] = len(obs.windows)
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

    def _request_confirmation(
        self,
        step: TaskStep,
        on_confirm: Optional[Callable],
    ) -> bool:
        """Request user confirmation. Returns True if confirmed, False if denied."""
        if on_confirm:
            return bool(on_confirm(step.label, step.parameters))
        # Default: allow (when no confirmation function provided)
        log.info("[EXECUTOR] Auto-confirmed step: %r (no confirmation handler)", step.label)
        return True

    def _should_continue_after_failure(
        self,
        step: TaskStep,
        task: ApplicationTask,
    ) -> bool:
        """Decide whether to continue after a step failure."""
        # Continue if clarification is needed (the step itself handles it)
        if "clarification_needed" in task.context:
            return False
        return False
