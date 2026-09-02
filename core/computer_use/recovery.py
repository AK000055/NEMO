"""
core/computer_use/recovery.py
================================
NEMO Phase 20 -- Universal Desktop Agent: Recovery Strategies (hardened)

Provides bounded error recovery for failed task steps.

Philosophy:
  - Recovery is based on the OBSERVED failure, not blind retry.
  - Each failure type has a diagnostic + suggested recovery action.
  - Recovery is ALWAYS bounded (max_attempts enforced).
  - Never blindly repeat the same action.
  - SWITCH_TO_VISION / SWITCH_TO_GUI set a context hint so the executor
    can change the dispatch mode on the next attempt.

Failure taxonomy covered (Phase 20):
   1. wrong_window        -- different window is active than expected
   2. window_focus        -- window not found / focus lost
   3. app_not_found       -- application not installed / not discoverable
   4. launch_failed       -- application failed to start
   5. unexpected_dialog   -- a blocking dialog appeared
   6. process_crash       -- application crashed / process ended
   7. stale_state         -- screen state did not change after action
   8. model_failure       -- AI provider / ModelRouter failure
   9. file_save_failure   -- file could not be saved / verified
  10. verification_failure -- explicit verification step failed
  11. element_not_found   -- UI element could not be located
  12. library_unavailable -- required Python library not installed
  13. com_error           -- COM / win32 failure
  14. auth_permission     -- permission denied / authentication needed
  15. timeout             -- operation timed out
  16. generic_unknown     -- catch-all; retry once then replan

Recovery does NOT escalate without limit.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

log = logging.getLogger("orbit.computer_use.recovery")


# =============================================================================
# Recovery strategy enum
# =============================================================================

class RecoveryStrategy(str, Enum):
    """Recovery strategies for failed task steps."""
    RETRY                 = "retry"
    REFOCUS_WINDOW        = "refocus_window"
    RELAUNCH_APP          = "relaunch_app"
    FIND_UI_ELEMENT       = "find_ui_element"
    USE_KEYBOARD_SHORTCUT = "use_keyboard_shortcut"
    SWITCH_TO_NATIVE_API  = "switch_to_native_api"
    SWITCH_TO_GUI         = "switch_to_gui"
    SWITCH_TO_VISION      = "switch_to_vision"
    DISMISS_DIALOG        = "dismiss_dialog"
    WAIT_FOR_PROCESS      = "wait_for_process"
    USE_TEMPLATE_CONTENT  = "use_template_content"
    SAVE_ALTERNATIVE_PATH = "save_alternative_path"
    REVERIFY_OUTCOME      = "reverify_outcome"
    REPLAN                = "replan"
    ASK_USER              = "ask_user"
    FAIL_GRACEFULLY       = "fail_gracefully"


# =============================================================================
# Recovery result
# =============================================================================

@dataclass
class RecoveryResult:
    """
    Result of a recovery attempt.

    `context_updates` is a dict that the executor should merge into task
    context after a recovery. This is how SWITCH_TO_VISION / SWITCH_TO_GUI
    communicate their intent to the executor without directly touching adapters.
    """
    strategy:        RecoveryStrategy
    success:         bool
    message:         str
    action_taken:    str             = ""
    should_retry:    bool            = False
    should_replan:   bool            = False
    should_ask_user: bool            = False
    should_fail:     bool            = False
    latency_s:       float           = 0.0
    context_updates: Dict[str, Any]  = field(default_factory=dict)

    @classmethod
    def retry(cls, msg: str, action_taken: str = "", **ctx_updates) -> "RecoveryResult":
        return cls(
            strategy=RecoveryStrategy.RETRY, success=True, message=msg,
            action_taken=action_taken, should_retry=True,
            context_updates=dict(ctx_updates),
        )

    @classmethod
    def replan(cls, msg: str) -> "RecoveryResult":
        return cls(strategy=RecoveryStrategy.REPLAN, success=True, message=msg,
                   should_replan=True)

    @classmethod
    def ask_user(cls, msg: str) -> "RecoveryResult":
        return cls(strategy=RecoveryStrategy.ASK_USER, success=True, message=msg,
                   should_ask_user=True)

    @classmethod
    def fail(cls, msg: str) -> "RecoveryResult":
        return cls(strategy=RecoveryStrategy.FAIL_GRACEFULLY, success=False,
                   message=msg, should_fail=True)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy": self.strategy.value,
            "message": self.message,
            "action_taken": self.action_taken,
            "should_retry": self.should_retry,
            "should_replan": self.should_replan,
            "should_ask_user": self.should_ask_user,
            "should_fail": self.should_fail,
        }


# =============================================================================
# RecoveryEngine
# =============================================================================

class RecoveryEngine:
    """
    Bounded error recovery for task steps (Phase 20 hardened).

    Analyzes the failure reason and selects the appropriate recovery strategy.
    16-category failure taxonomy with explicit recovery paths for each.

    IMPORTANT:
      - Maximum recovery_attempts is enforced per step.
      - Recovery never calls the dangerous-action gate.
      - Recovery never re-executes model-generated code directly.
      - SWITCH_TO_VISION / SWITCH_TO_GUI set context_updates hints so the
        executor can change the dispatch adapter on the next attempt; they do
        NOT themselves change the adapter.
      - Destructive-action retries are never blindly repeated.

    Usage
    -----
        engine = RecoveryEngine(max_attempts=2)
        result = engine.recover(
            step=step,
            failure_reason="Window not found",
            attempt=1,
            task_context=task.context,
        )
        if result.should_retry:
            # Merge result.context_updates into task context, then retry
        elif result.should_replan:
            # ask planner for new steps
        elif result.should_ask_user:
            # surface clarification request
        elif result.should_fail:
            # task failed
    """

    def __init__(self, max_attempts: int = 2) -> None:
        self._max_attempts = max_attempts

    def recover(
        self,
        step: Any,           # TaskStep
        failure_reason: str,
        attempt: int,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> RecoveryResult:
        """
        Select and execute a recovery strategy for a failed step.

        Parameters
        ----------
        step : TaskStep
            The failed step.
        failure_reason : str
            The error message / failure description.
        attempt : int
            Current attempt number (1-indexed).
        task_context : dict, optional
            Shared task context for decision-making.

        Returns
        -------
        RecoveryResult
            Describes what was done and what the executor should do next.
            `context_updates` should be merged into task context by the executor.
        """
        t0 = time.perf_counter()
        ctx = task_context or {}

        # Enforce max attempts
        if attempt > self._max_attempts:
            result = RecoveryResult.fail(
                f"Step {getattr(step, 'label', '?')!r} failed after {attempt} attempts. "
                f"Max recovery attempts ({self._max_attempts}) exceeded. "
                f"Last error: {failure_reason}"
            )
            result.latency_s = time.perf_counter() - t0
            return result

        reason_lower = failure_reason.lower()
        label = getattr(step, "label", "?")

        log.info(
            "[RECOVERY] Attempt %d for step %r | reason: %s",
            attempt, label, failure_reason[:120],
        )

        result = self._classify_and_recover(label, reason_lower, attempt, ctx)
        result.latency_s = time.perf_counter() - t0
        return result

    # ------------------------------------------------------------------
    # Strategy classification
    # ------------------------------------------------------------------

    def _classify_and_recover(
        self,
        label: str,
        reason_lower: str,
        attempt: int,
        ctx: Dict[str, Any],
    ) -> RecoveryResult:

        # 1. Wrong window
        if any(kw in reason_lower for kw in [
            "wrong window", "wrong application", "unexpected window",
            "expected window", "different window",
        ]):
            app_hint = ctx.get("display_name", ctx.get("application_id", ""))
            if app_hint:
                self._try_refocus(app_hint)
            return RecoveryResult.retry(
                f"Wrong window detected for {label!r}. Refocused expected window.",
                action_taken="refocus_expected_window",
                recovery_hint="wrong_window_recovered",
            )

        # 2. Window / focus (generic)
        if any(kw in reason_lower for kw in [
            "window not found", "no window", "window closed",
            "focus", "foreground", "active window",
        ]):
            app_hint = ctx.get("display_name", ctx.get("application_id", ""))
            if app_hint:
                self._try_refocus(app_hint)
            return RecoveryResult.retry(
                f"Window/focus issue on {label!r}. Attempted refocus.",
                action_taken="refocus_window",
            )

        # 3. Application not found
        if any(kw in reason_lower for kw in [
            "application not found", "app not found", "not installed",
            "no application", "could not find application",
            "not registered", "not in registry",
        ]):
            if attempt == 1:
                return RecoveryResult.retry(
                    f"Application not found for {label!r}. Triggering dynamic discovery.",
                    action_taken="trigger_dynamic_discovery",
                    recovery_hint="use_dynamic_discovery",
                )
            return RecoveryResult.ask_user(
                f"Application required for {label!r} could not be found even after "
                "dynamic discovery. Please install the application or clarify which "
                "application should be used."
            )

        # 4. Launch failed
        if any(kw in reason_lower for kw in [
            "launch failed", "failed to launch", "failed to start",
            "process failed", "could not open", "could not launch",
            "window never appeared", "window did not appear",
        ]):
            if attempt == 1:
                time.sleep(1.5)
                return RecoveryResult.retry(
                    f"Launch failed for {label!r}. Waiting and retrying launch.",
                    action_taken="wait_and_relaunch",
                    recovery_hint="retry_launch",
                )
            return RecoveryResult.replan(
                f"Application launch failed twice for {label!r}. "
                "Replanning to use a fallback application or native API."
            )

        # 5. Unexpected dialog
        if any(kw in reason_lower for kw in [
            "dialog", "popup", "modal", "alert", "unexpected prompt",
            "save dialog", "open dialog", "file dialog",
        ]):
            self._try_dismiss_dialog()
            return RecoveryResult.retry(
                f"Unexpected dialog on {label!r}. Attempted to dismiss.",
                action_taken="dismiss_dialog",
                recovery_hint="dialog_dismissed",
            )

        # 6. Process crash
        if any(kw in reason_lower for kw in [
            "crash", "crashed", "process ended", "application closed",
            "process not running", "not responding",
        ]):
            if attempt == 1:
                return RecoveryResult.retry(
                    f"Process crash detected for {label!r}. Will relaunch.",
                    action_taken="relaunch_after_crash",
                    recovery_hint="relaunch_app",
                )
            return RecoveryResult.replan(
                f"Application crashed twice during {label!r}. "
                "Replanning to use an alternative approach."
            )

        # 7. Stale state
        if any(kw in reason_lower for kw in [
            "stale", "no change", "screen did not change",
            "state unchanged", "no effect",
        ]):
            if attempt == 1:
                time.sleep(0.5)
                return RecoveryResult.retry(
                    f"Stale state after {label!r}. Waiting and retrying.",
                    action_taken="wait_for_state_change",
                )
            return RecoveryResult.replan(
                f"Screen state remained stale after {label!r}. Replanning."
            )

        # 8. Model / AI provider failure
        if any(kw in reason_lower for kw in [
            "model", "provider", "api error", "llm", "router",
            "generation failed", "ai failed", "content generation",
            "all providers", "quota", "rate limit",
        ]):
            if attempt == 1:
                return RecoveryResult.retry(
                    f"AI/model failure on {label!r}. Falling back to template content.",
                    action_taken="use_template_content",
                    recovery_hint="use_template_content",
                )
            return RecoveryResult.ask_user(
                f"AI content generation failed for {label!r} and template fallback "
                "also failed. Please check model provider configuration."
            )

        # 9. File save failure
        if any(kw in reason_lower for kw in [
            "save failed", "file not saved", "write failed", "could not save",
            "save error", "file save", "disk full",
        ]):
            if attempt == 1:
                alt_path = self._get_alternative_save_path(ctx)
                return RecoveryResult.retry(
                    f"File save failed for {label!r}. Trying alternative path.",
                    action_taken="save_to_alternative_path",
                    recovery_hint="use_alternative_path",
                    alternative_output_path=alt_path,
                )
            return RecoveryResult.ask_user(
                f"File save failed twice for {label!r}. "
                "Please check disk space and permissions."
            )

        # 10. Verification failure
        if any(kw in reason_lower for kw in [
            "verification failed", "verify failed", "not verified",
            "file not found after", "content not found", "assertion failed",
        ]):
            if attempt == 1:
                return RecoveryResult.retry(
                    f"Verification failed for {label!r}. Re-observing and re-verifying.",
                    action_taken="reverify_with_rich_observation",
                    recovery_hint="enable_rich_observation",
                )
            return RecoveryResult.replan(
                f"Verification failed twice for {label!r}. Replanning."
            )

        # 11. UI element not found → vision → accessibility
        if any(kw in reason_lower for kw in [
            "not found", "element", "button", "text not", "field not",
            "cannot find", "could not find element",
        ]):
            if attempt == 1:
                return RecoveryResult(
                    strategy=RecoveryStrategy.SWITCH_TO_VISION,
                    success=True,
                    message=f"UI element not found via normal path for {label!r}. "
                            "Switching to vision-guided interaction.",
                    action_taken="switch_to_vision",
                    should_retry=True,
                    context_updates={"recovery_hint": "use_vision_guidance"},
                )
            elif attempt == 2:
                return RecoveryResult(
                    strategy=RecoveryStrategy.SWITCH_TO_GUI,
                    success=True,
                    message=f"Vision guidance failed for {label!r}. "
                            "Switching to accessibility/GUI automation.",
                    action_taken="switch_to_accessibility",
                    should_retry=True,
                    context_updates={"recovery_hint": "use_accessibility"},
                )
            return RecoveryResult.replan(
                f"Element still not found after vision and accessibility for {label!r}."
            )

        # 12. Library unavailable → try GUI
        if any(kw in reason_lower for kw in [
            "unavailable", "not installed", "import error",
            "module not found", "importerror", "no module",
        ]):
            if attempt == 1:
                return RecoveryResult(
                    strategy=RecoveryStrategy.SWITCH_TO_GUI,
                    success=True,
                    message=f"Required library unavailable for {label!r}. "
                            "Switching to GUI automation.",
                    action_taken="switch_to_gui",
                    should_retry=True,
                    context_updates={"recovery_hint": "use_gui_automation"},
                )
            return RecoveryResult.ask_user(
                f"Required library is unavailable and GUI fallback also failed "
                f"for {label!r}. Please install missing dependencies."
            )

        # 13. COM / Office error → native Python library
        if any(kw in reason_lower for kw in [
            "com", "dispatch", "win32com", "office", "win32",
        ]):
            return RecoveryResult(
                strategy=RecoveryStrategy.SWITCH_TO_NATIVE_API,
                success=True,
                message=f"COM/Office error for {label!r}. Switching to native Python library.",
                action_taken="switch_to_native_api",
                should_retry=True,
                context_updates={"recovery_hint": "use_native_api"},
            )

        # 14. Auth / permission
        if any(kw in reason_lower for kw in [
            "permission", "access denied", "auth", "captcha",
            "unauthorized", "forbidden",
        ]):
            return RecoveryResult.ask_user(
                f"Step {label!r} requires permission or authentication."
            )

        # 15. Timeout
        if any(kw in reason_lower for kw in ["timeout", "timed out", "took too long"]):
            if attempt <= 1:
                time.sleep(2.0)
                return RecoveryResult.retry(
                    f"Timeout on attempt {attempt} for {label!r}. Waited 2s.",
                    action_taken="wait_and_retry_timeout",
                )
            return RecoveryResult.fail(
                f"Step {label!r} timed out repeatedly. Cannot complete."
            )

        # 16. Generic unknown
        if attempt == 1:
            return RecoveryResult.retry(
                f"Unknown error on attempt 1 for {label!r}. Retrying once.",
                action_taken="generic_retry",
            )
        return RecoveryResult.replan(
            f"Step {label!r} failed twice with unknown error. Attempting to replan."
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _try_refocus(self, window_hint: str) -> None:
        """Attempt to refocus the application window (best-effort)."""
        try:
            from core.computer_use.window import WindowManager
            wm = WindowManager()
            wm.focus(window_hint)
            time.sleep(0.5)
            log.debug("[RECOVERY] Refocused window: %r", window_hint)
        except Exception as exc:
            log.debug("[RECOVERY] Refocus attempt failed: %s", exc)

    def _try_dismiss_dialog(self) -> None:
        """Attempt to dismiss a blocking dialog via Escape (best-effort)."""
        try:
            import pyautogui
            pyautogui.press("escape")
            time.sleep(0.3)
            log.debug("[RECOVERY] Pressed Escape to dismiss dialog")
        except Exception:
            try:
                import pyautogui  # noqa: F811
                pyautogui.press("enter")
                time.sleep(0.3)
            except Exception as exc:
                log.debug("[RECOVERY] Dialog dismiss failed: %s", exc)

    def _get_alternative_save_path(self, ctx: Dict[str, Any]) -> str:
        """Compute an alternative save path when the primary path failed."""
        import os
        import tempfile
        original = ctx.get("output_path", ctx.get("file_path", ""))
        if original:
            base, ext = os.path.splitext(original)
            return f"{base}_recovery{ext}"
        return os.path.join(tempfile.gettempdir(), "nemo_recovery_output.docx")

    def should_escalate_to_model(
        self,
        step: Any,
        failure_reason: str,
    ) -> bool:
        """
        Return True if this failure warrants asking the LLM for a recovery suggestion.

        Escalate for:
        - verification failures (LLM may suggest alternate approach)
        - stale state (LLM can suggest different action sequence)
        - unknown errors on attempt > 1

        Do NOT escalate for:
        - window / element / library / COM / auth / timeout (clear heuristic paths)
        """
        reason_lower = failure_reason.lower()

        if any(kw in reason_lower for kw in [
            "verification failed", "verify failed", "assertion failed",
        ]):
            return True

        if any(kw in reason_lower for kw in ["stale", "no change", "no effect"]):
            return True

        non_escalation = [
            "window", "element", "unavailable", "com", "timeout",
            "permission", "module", "import", "dialog", "launch",
            "auth", "access denied", "crash", "model", "provider",
        ]
        return not any(kw in reason_lower for kw in non_escalation)
