"""
core/computer_use/recovery.py
================================
NEMO Phase 18 -- Universal Desktop Agent: Recovery Strategies

Provides bounded error recovery for failed task steps.

Philosophy:
  - Recovery is based on the OBSERVED failure, not blind retry.
  - Each failure type has a diagnostic + suggested recovery action.
  - Recovery is ALWAYS bounded (max_attempts enforced).
  - Never blindly repeat the same action.

Recovery strategy selector:
  1. Analyze failure reason
  2. Select appropriate strategy
  3. Execute recovery action
  4. Re-verify
  5. If still failing → escalate or ask user

Recovery does NOT escalate without limit.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional

log = logging.getLogger("orbit.computer_use.recovery")


# =============================================================================
# Recovery strategy enum
# =============================================================================

class RecoveryStrategy(str, Enum):
    """Recovery strategies for failed task steps."""
    RETRY              = "retry"              # Retry same action
    REFOCUS_WINDOW     = "refocus_window"     # Re-focus the application window
    RELAUNCH_APP       = "relaunch_app"       # Close + relaunch app
    FIND_UI_ELEMENT    = "find_ui_element"    # Re-locate UI element via vision
    USE_KEYBOARD_SHORTCUT = "use_keyboard_shortcut"  # Switch from click to hotkey
    SWITCH_TO_NATIVE_API  = "switch_to_native_api"   # Fall back to python-docx etc.
    SWITCH_TO_GUI         = "switch_to_gui"           # Fall back to GUI automation
    SWITCH_TO_VISION      = "switch_to_vision"        # Fall back to vision-guided
    REPLAN                = "replan"          # Replan from current state
    ASK_USER              = "ask_user"        # Request clarification / permission
    FAIL_GRACEFULLY       = "fail_gracefully" # Stop with clear explanation


# =============================================================================
# Recovery result
# =============================================================================

@dataclass
class RecoveryResult:
    """Result of a recovery attempt."""
    strategy:        RecoveryStrategy
    success:         bool
    message:         str
    action_taken:    str    = ""
    should_retry:    bool   = False
    should_replan:   bool   = False
    should_ask_user: bool   = False
    should_fail:     bool   = False
    latency_s:       float  = 0.0

    @classmethod
    def retry(cls, msg: str, action_taken: str = "") -> "RecoveryResult":
        return cls(strategy=RecoveryStrategy.RETRY, success=True, message=msg,
                   action_taken=action_taken, should_retry=True)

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


# =============================================================================
# RecoveryEngine
# =============================================================================

class RecoveryEngine:
    """
    Bounded error recovery for task steps.

    Analyzes the failure reason and selects the appropriate recovery strategy.
    Tracks attempt counts per step to enforce bounds.

    IMPORTANT:
      - Maximum recovery_attempts is enforced per step (from task config).
      - Recovery never calls the dangerous-action gate -- that's for new actions.
      - Recovery never re-executes model-generated code directly.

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
            # execute step again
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
        step: Any,          # TaskStep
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
        """
        t0 = time.perf_counter()

        # Enforce max attempts
        if attempt > self._max_attempts:
            return RecoveryResult.fail(
                f"Step {step.label!r} failed after {attempt} attempts. "
                f"Max recovery attempts ({self._max_attempts}) exceeded. "
                f"Last error: {failure_reason}"
            )

        reason_lower = failure_reason.lower()
        action = step.action if hasattr(step, "action") else ""

        log.info("[RECOVERY] Attempt %d for step %r: %s",
                 attempt, getattr(step, "label", "?"), failure_reason[:80])

        # Strategy selection based on failure reason

        # Window / focus issues
        if any(kw in reason_lower for kw in ["window", "focus", "foreground", "active"]):
            title_hint = (task_context or {}).get("display_name", "")
            if title_hint:
                self._try_refocus(title_hint)
            return RecoveryResult.retry(
                f"Refocused window and will retry: {step.label!r}",
                action_taken="refocus_window",
            )

        # Element not found → try vision
        if any(kw in reason_lower for kw in ["not found", "element", "button", "text not"]):
            if attempt == 1:
                return RecoveryResult(
                    strategy=RecoveryStrategy.SWITCH_TO_VISION,
                    success=True,
                    message=f"UI element not found via normal path. Will try vision-guided.",
                    action_taken="switch_to_vision",
                    should_retry=True,
                )
            else:
                return RecoveryResult.replan(
                    f"UI element still not found after vision attempt. Replanning from: {step.label!r}"
                )

        # Library unavailable → try GUI
        if any(kw in reason_lower for kw in ["unavailable", "not installed", "import", "module"]):
            if attempt == 1:
                return RecoveryResult(
                    strategy=RecoveryStrategy.SWITCH_TO_GUI,
                    success=True,
                    message=f"Library unavailable. Switching to GUI automation.",
                    action_taken="switch_to_gui",
                    should_retry=True,
                )
            return RecoveryResult.ask_user(
                f"Required library is unavailable and GUI fallback also failed. "
                f"Task step requires: {step.label!r}. "
                "Please install missing dependencies or clarify how to proceed."
            )

        # COM / Office error → try python-docx
        if any(kw in reason_lower for kw in ["com", "dispatch", "office", "win32"]):
            return RecoveryResult(
                strategy=RecoveryStrategy.SWITCH_TO_NATIVE_API,
                success=True,
                message="COM failed. Switching to native Python library.",
                action_taken="switch_to_native_api",
                should_retry=True,
            )

        # Auth / permission error → ask user
        if any(kw in reason_lower for kw in ["permission", "access denied", "auth", "captcha"]):
            return RecoveryResult.ask_user(
                f"Step requires permission or authentication: {step.label!r}. "
                f"Please resolve: {failure_reason}"
            )

        # Timeout → retry once
        if "timeout" in reason_lower or "timed out" in reason_lower:
            if attempt <= 1:
                time.sleep(1.0)
                return RecoveryResult.retry(
                    f"Timeout on attempt {attempt}. Waiting and retrying.",
                    action_taken="wait_and_retry",
                )
            return RecoveryResult.fail(
                f"Step {step.label!r} timed out repeatedly. Cannot complete."
            )

        # Generic unknown error
        if attempt == 1:
            return RecoveryResult.retry(
                f"Unknown error on attempt 1. Retrying: {step.label!r}",
                action_taken="generic_retry",
            )

        # Second unknown error → replan
        return RecoveryResult.replan(
            f"Step {step.label!r} failed twice. Attempting to replan."
        )

    def _try_refocus(self, window_hint: str) -> None:
        """Attempt to refocus the application window (best-effort)."""
        try:
            from core.computer_use.window import WindowManager
            wm = WindowManager()
            wm.focus(window_hint)
            time.sleep(0.5)
        except Exception:
            pass

    def should_escalate_to_model(
        self,
        step: Any,
        failure_reason: str,
    ) -> bool:
        """
        Return True if this failure warrants asking the LLM for a recovery suggestion.

        Escalate when the failure is unexpected and not covered by heuristics.
        """
        known_heuristics = [
            "window", "element", "unavailable", "com", "timeout",
            "permission", "module", "import",
        ]
        reason_lower = failure_reason.lower()
        return not any(kw in reason_lower for kw in known_heuristics)
