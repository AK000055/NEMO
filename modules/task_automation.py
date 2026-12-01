"""
ORBIT — modules/task_automation.py
====================================
Task orchestration engine — executes multi-step workflows across ORBIT modules.

Supported modules in workflows:
    "browser"  → modules/browser_automation.py  (BrowserAutomation)
    "file"     → modules/file_manager.py        (FileManager)
    "system"   → modules/system_control.py      (open_application, shutdown, …)
    "context"  → core/context_engine.py         (OrbitContextEngine)

Step schema:
    {
        "module":        str,            # "browser" | "file" | "system"
        "action":        str,            # method / function name
        "params":        dict,           # keyword arguments passed to the action
        "delay":         float,          # seconds to wait AFTER this step (default 0)
        "retry":         int,            # retry attempts on failure (default 0)
        "stop_on_fail":  bool,           # halt workflow if this step fails (default False)
        "label":         str             # optional human-readable step name
    }

Special step types (no "module" / "action" needed):
    {"delay": 2.5}                        — pause 2.5 seconds
    {"log":   "Starting Phase 2…"}        — print a message, always succeeds

All public methods return:
    {
        "status":        "success" | "partial" | "failed",
        "message":       str,
        "steps_total":   int,
        "steps_passed":  int,
        "steps_failed":  int,
        "results":       list[StepResult]
    }

CLI demo:
    python modules/task_automation.py
"""

import sys
import time
import json
import inspect
import logging
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.cancellation import (
    CancellationToken,
    CancelledError,
    EmergencyStop,
    StoppedError,
)
from core.tool_registry import RiskLevel, classify_action_risk

_audit_log_std = logging.getLogger("orbit.task_automation.audit")

# ── Type aliases ──────────────────────────────────────────────────────────────
Result     = Dict[str, Any]
StepResult = Dict[str, Any]
Workflow   = List[Dict[str, Any]]

# ── Registry import (optional — degrades gracefully if unavailable) ───────────
try:
    from core.tool_registry import ORBIT_REGISTRY as _REGISTRY
except Exception:
    _REGISTRY = None  # type: ignore[assignment]


_CRITICAL_POWER_ACTIONS = frozenset({"shutdown", "restart"})
_DANGEROUS_POWER_ACTIONS = frozenset({"sleep"})

_INTENT_TO_AUTHORIZED_ACTIONS: Dict[str, frozenset] = {
    "system.shutdown":    frozenset({"shutdown"}),
    "system.restart":     frozenset({"restart"}),
    "system.sleep":       frozenset({"sleep"}),
    "uia.invoke":             frozenset({"invoke", "invoke_element"}),
    "uia.invoke_element":     frozenset({"invoke", "invoke_element"}),
    "uia.set_value":          frozenset({"set_value"}),
    "uia.toggle":             frozenset({"toggle"}),
    "uia.set_toggle_state":   frozenset({"set_toggle_state"}),
    "uia.select_item":        frozenset({"select_item"}),
    "uia.add_to_selection":   frozenset({"add_to_selection"}),
    "uia.remove_from_selection": frozenset({"remove_from_selection"}),
    "uia.select_combobox_item": frozenset({"select_combobox_item"}),
    "uia.activate_menu_item": frozenset({"activate_menu_item"}),
    "uia.execute_manifest":   frozenset({"execute_manifest"}),
    "filesystem.delete":      frozenset({"delete_file"}),
    "filesystem.write":   frozenset({"write_file"}),
    "filesystem.move":    frozenset({"move_file", "move"}),
    "vision.click":       frozenset({"click_text"}),
}


def _is_emergency_stop_active(emergency_stop: Optional[Any]) -> bool:
    if emergency_stop is None:
        return False
    if hasattr(emergency_stop, "is_active"):
        return bool(emergency_stop.is_active())
    if hasattr(emergency_stop, "is_set"):
        return bool(emergency_stop.is_set())
    return False


def _is_token_cancelled(cancellation_token: Optional[Any]) -> bool:
    if cancellation_token is None:
        return False
    if hasattr(cancellation_token, "is_cancelled"):
        return bool(cancellation_token.is_cancelled())
    return False


def _audit_step_decision(
    *,
    action_name: str,
    module: Optional[str],
    risk_value: str,
    decision: str,
    reason: str,
    audit_log: Optional[Any] = None,
) -> None:
    """Emit structured authorization audit record for TaskAutomationEngine step execution."""
    msg = (
        f"[AUDIT] decision={decision} module={module or 'unknown'} "
        f"action={action_name} risk={risk_value} reason={reason}"
    )
    if decision == "ALLOW":
        _audit_log_std.info(msg)
    else:
        _audit_log_std.warning(msg)

    if audit_log is not None and hasattr(audit_log, "append"):
        try:
            sig = inspect.signature(audit_log.append)
            if "record" in sig.parameters or len(sig.parameters) == 1:
                from core.development.audit_record import AuditEventType, AuditRecord
                rec = AuditRecord(
                    event_type=(
                        AuditEventType.OP_AUTHORIZED
                        if decision == "ALLOW"
                        else AuditEventType.OP_DENIED
                    ),
                    outcome=decision.lower(),
                    agent_id="task_automation_engine",
                    op_type=f"{module or 'unknown'}.{action_name}",
                    failure_reason="" if decision == "ALLOW" else reason,
                    extra={
                        "module": module or "",
                        "action": action_name,
                        "risk": risk_value,
                        "decision": decision,
                        "reason": reason,
                    },
                )
                audit_log.append(rec)
            else:
                audit_log.append(
                    event_type=f"task_automation.step.{decision.lower()}",
                    actor="task_automation_engine",
                    payload={
                        "module": module or "",
                        "action": action_name,
                        "risk": risk_value,
                        "decision": decision,
                        "reason": reason,
                    },
                )
        except Exception as exc:
            _audit_log_std.warning("[AUDIT] Audit log append failed: %s", exc)


def _is_confirmation_bound_to_action(
    confirmation_context: Optional[Dict[str, Any]],
    action_name: str,
    module: Optional[str],
    args: Optional[Dict[str, Any]],
    confirmation_store: Optional[Any],
) -> bool:
    """
    Verify bound authorization for a DANGEROUS/CRITICAL planned step.
    Never accepts bare {"confirmed": True} or environment bypass flags.
    """
    ctx = confirmation_context if isinstance(confirmation_context, dict) else {}
    norm_action = (action_name or "").strip().lower()
    norm_module = (module or "").strip().lower()
    qualified_dot = f"{norm_module}.{norm_action}" if norm_module else norm_action
    qualified_col = f"{norm_module}::{norm_action}" if norm_module else norm_action

    # 1. DurableConfirmationStore single-use token consumption if bound metadata is present
    store = confirmation_store
    binding_id = ctx.get("binding_id") or (args.get("binding_id") if isinstance(args, dict) else None)
    if store is not None and binding_id:
        plan_id = ctx.get("plan_id")
        step_id = ctx.get("step_id")
        op_fp = ctx.get("operation_fingerprint")
        if plan_id and step_id and op_fp:
            outcome = store.consume(
                str(binding_id),
                str(plan_id),
                str(step_id),
                str(op_fp),
            )
            return str(getattr(outcome, "value", outcome)) == "CONSUMED"
        return False

    # 2. Bound confirmation context from Stage 6 / caller
    if ctx.get("confirmed") is not True:
        return False

    confirmed_action = str(ctx.get("confirmed_action") or "").strip().lower()
    if confirmed_action and confirmed_action in (norm_action, qualified_dot, qualified_col):
        return True

    approved_actions = ctx.get("approved_actions")
    if isinstance(approved_actions, (list, tuple, set, frozenset)):
        normalized_approved = {str(a).strip().lower() for a in approved_actions}
        if norm_action in normalized_approved or qualified_dot in normalized_approved or qualified_col in normalized_approved:
            return True

    confirmed_intent = str(ctx.get("confirmed_intent") or "").strip().lower()
    if confirmed_intent:
        if confirmed_intent in (norm_action, qualified_dot):
            return True
        mapped = _INTENT_TO_AUTHORIZED_ACTIONS.get(confirmed_intent)
        if mapped and norm_action in mapped:
            return True
        if "." in confirmed_intent and confirmed_intent.split(".")[-1] == norm_action:
            return True

    return False


def _classify_and_guard_step(
    action_name: str,
    args: Optional[Dict[str, Any]] = None,
    risk_level: Optional[Any] = None,
    confirmation_store: Optional[Any] = None,
    *,
    module: Optional[str] = None,
    registry: Optional[Any] = None,
    emergency_stop: Optional[Any] = None,
    cancellation_token: Optional[Any] = None,
    confirmation_context: Optional[Dict[str, Any]] = None,
    audit_log: Optional[Any] = None,
) -> RiskLevel:
    """
    Phase 26I M1.3: Deterministic authorization guard for planned sub-steps.

    1. Checks EmergencyStop and CancellationToken
    2. Resolves RiskLevel via ToolRegistry (unmapped fails closed -> DANGEROUS)
    3. Requires bound confirmation for DANGEROUS/CRITICAL actions
    4. Audits every ALLOW/DENY decision
    """
    norm_action = (action_name or "").strip().lower()

    if _is_emergency_stop_active(emergency_stop):
        _audit_step_decision(
            action_name=norm_action,
            module=module,
            risk_value="STOPPED",
            decision="DENY",
            reason="emergency_stop_active",
            audit_log=audit_log,
        )
        raise StoppedError("EmergencyStop active — step execution blocked")

    if _is_token_cancelled(cancellation_token):
        _audit_step_decision(
            action_name=norm_action,
            module=module,
            risk_value="CANCELLED",
            decision="DENY",
            reason="cancellation_token_cancelled",
            audit_log=audit_log,
        )
        raise CancelledError("CancellationToken cancelled — step execution blocked")

    resolved_risk: Optional[RiskLevel] = None
    if isinstance(risk_level, RiskLevel):
        resolved_risk = risk_level
    elif isinstance(risk_level, str) and risk_level.strip():
        try:
            resolved_risk = RiskLevel(risk_level.strip().upper())
        except ValueError:
            resolved_risk = RiskLevel.DANGEROUS

    if resolved_risk is None:
        if norm_action in _CRITICAL_POWER_ACTIONS:
            resolved_risk = RiskLevel.CRITICAL
        elif norm_action in _DANGEROUS_POWER_ACTIONS:
            resolved_risk = RiskLevel.DANGEROUS
        else:
            reg = registry if registry is not None else _REGISTRY
            resolved_risk = classify_action_risk(norm_action, module=module, registry=reg)

    if resolved_risk in (RiskLevel.DANGEROUS, RiskLevel.CRITICAL):
        if not _is_confirmation_bound_to_action(
            confirmation_context=confirmation_context,
            action_name=norm_action,
            module=module,
            args=args,
            confirmation_store=confirmation_store,
        ):
            _audit_step_decision(
                action_name=norm_action,
                module=module,
                risk_value=resolved_risk.value,
                decision="DENY",
                reason="missing_or_unbound_confirmation",
                audit_log=audit_log,
            )
            raise PermissionError(
                f"Step '{module or 'unknown'}.{norm_action}' (risk={resolved_risk.value}) "
                "requires explicit bound confirmation."
            )

    _audit_step_decision(
        action_name=norm_action,
        module=module,
        risk_value=resolved_risk.value,
        decision="ALLOW",
        reason=(
            "safe_tool"
            if resolved_risk == RiskLevel.SAFE
            else ("low_risk_tool" if resolved_risk == RiskLevel.LOW else "confirmed_bound_action")
        ),
        audit_log=audit_log,
    )
    return resolved_risk

# ── Helpers ───────────────────────────────────────────────────────────────────

def _ok(message: str, **extra: Any) -> Result:
    return {"status": "success", "message": message, **extra}

def _err(message: str, **extra: Any) -> Result:
    return {"status": "error", "message": message, **extra}

def _step_ok(label: str, result: Any) -> StepResult:
    return {"status": "success", "label": label, "result": result}

def _step_err(label: str, message: str, attempts: int) -> StepResult:
    return {"status": "failed", "label": label, "message": message, "attempts": attempts}

def _step_skipped(label: str, reason: str) -> StepResult:
    return {"status": "skipped", "label": label, "reason": reason}


# ─────────────────────────────────────────────────────────────────────────────
class TaskAutomationEngine:
    """
    Orchestrates multi-step workflows across ORBIT modules.

    Module instances are created lazily and shared across workflow runs so
    that, for example, the browser stays open between workflows.

    Usage:
        engine = TaskAutomationEngine()
        result = engine.run(workflow)
        print(result["status"])
    """

    # ── Init ──────────────────────────────────────────────────────────────────

    def __init__(
        self,
        verbose: bool = True,
        *,
        emergency_stop: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        confirmation_store: Optional[Any] = None,
        audit_log: Optional[Any] = None,
    ) -> None:
        """
        Args:
            verbose: Print step-by-step logs to stdout (default True).
        """
        self.verbose  = verbose
        self.registry = _REGISTRY   # ToolRegistry singleton (may be None)

        # Governance & safety latches (M1.3 / M1.5)
        self._emergency_stop: Optional[Any] = emergency_stop
        self._cancellation_token: Optional[Any] = cancellation_token
        self._confirmation_store: Optional[Any] = confirmation_store
        self._audit_log: Optional[Any] = audit_log
        self._active_confirmation_context: Optional[Dict[str, Any]] = None
        self._step_guard_local: threading.local = threading.local()

        # Lazy module instances — created on first use
        self._browser_instance = None   # BrowserAutomation
        self._file_instance    = None   # FileManager
        self._vision_instance  = None   # VisionSystem
        self._context_engine   = None   # OrbitContextEngine (injected after init)
        self._input_instance   = None   # InputManager
        # system_control is a flat module (functions, not class) — imported on demand

        # Module dispatcher table: maps module name -> callable resolver
        self._resolvers: Dict[str, Callable[[str, dict], Any]] = {
            "browser":  self._call_browser,
            "file":     self._call_file,
            "system":   self._call_system,
            "vision":   self._call_vision,
            "context":  self._call_context,
            "keyboard": self._call_keyboard,
        }

    def attach_emergency_stop(self, emergency_stop: Any) -> None:
        """Attach shared runtime EmergencyStop latch."""
        self._emergency_stop = emergency_stop

    def attach_cancellation_token(self, token: Any) -> None:
        """Attach CancellationToken for cooperative step cancellation."""
        self._cancellation_token = token

    def attach_confirmation_store(self, store: Any) -> None:
        """Attach DurableConfirmationStore for single-use step authorization."""
        self._confirmation_store = store

    def attach_audit_log(self, audit_log: Any) -> None:
        """Attach AuditLog for structured step authorization decisions."""
        self._audit_log = audit_log

    def _classify_and_guard_step(
        self,
        action_name: str,
        args: Optional[Dict[str, Any]] = None,
        risk_level: Optional[Any] = None,
        confirmation_store: Optional[Any] = None,
        *,
        module: Optional[str] = None,
        confirmation_context: Optional[Dict[str, Any]] = None,
    ) -> RiskLevel:
        """Classify step risk and enforce EmergencyStop, cancellation, and bound confirmation."""
        ctx = (
            confirmation_context
            if confirmation_context is not None
            else self._active_confirmation_context
        )
        return _classify_and_guard_step(
            action_name,
            args=args,
            risk_level=risk_level,
            confirmation_store=confirmation_store or self._confirmation_store,
            module=module,
            registry=self.registry,
            emergency_stop=self._emergency_stop,
            cancellation_token=self._cancellation_token,
            confirmation_context=ctx,
            audit_log=self._audit_log,
        )

    # ── Module dispatchers ────────────────────────────────────────────────────

    def _call_browser(self, action: str, params: dict) -> Any:
        """Route to BrowserAutomation. Instance reused across all calls."""
        if not getattr(self._step_guard_local, "guarded", False):
            self._classify_and_guard_step(
                action,
                args=params,
                module="browser",
            )
        if self._browser_instance is None:
            from modules.browser_automation import BrowserAutomation
            self._browser_instance = BrowserAutomation(headless=False)
        bot = self._browser_instance
        method = getattr(bot, action, None)
        if method is None:
            raise AttributeError(
                f"BrowserAutomation has no method '{action}'. "
                f"Available: open_website, google_search, youtube_search, "
                f"open_chatgpt, open_gmail, new_tab, close_tab, close_browser, status"
            )
        return method(**params)

    def _call_file(self, action: str, params: dict) -> Any:
        """Route to modules/file_manager module-level functions.

        All file operations are implemented as top-level functions in
        modules/file_manager.py.  The class-based FileManager delegates to
        those same functions, so we always prefer the functional API.
        """
        _VALID = {
            # Primary tool actions (must match ToolRegistry entries)
            "create_folder", "delete_file", "move_file",
            "list_directory", "read_file", "write_file", "copy",
            # Backward-compat aliases (old names used in tests / planner)
            "move", "list_dir",
        }

        if action not in _VALID:
            raise AttributeError(
                f"FileManager has no action '{action}'. "
                f"Available: {', '.join(sorted(_VALID))}"
            )

        if not getattr(self._step_guard_local, "guarded", False):
            self._classify_and_guard_step(
                action,
                args=params,
                module="file",
            )

        import modules.file_manager as fm_mod
        fn = getattr(fm_mod, action, None)
        if fn is None:
            raise AttributeError(
                f"modules.file_manager is missing function '{action}'."
            )
        return fn(**params)

    def _call_system(self, action: str, params: dict) -> Any:
        """Route to system_control module functions with deterministic step authorization."""
        import modules.system_control as sc

        fn = getattr(sc, action, None)
        if fn is None:
            raise AttributeError(
                f"system_control has no function '{action}'. "
                f"Available: open_application, shutdown, restart, sleep, "
                f"cancel_shutdown, get_running_processes"
            )

        # M1.3: Deterministic authorization gate (no env-var bypass or input() prompt)
        if not getattr(self._step_guard_local, "guarded", False):
            self._classify_and_guard_step(
                action,
                args=params,
                module="system",
            )

        return fn(**params)

    def _call_vision(self, action: str, params: dict) -> Any:
        """Route to VisionSystem. Instance reused across all calls."""
        if not getattr(self._step_guard_local, "guarded", False):
            self._classify_and_guard_step(
                action,
                args=params,
                module="vision",
            )
        if self._vision_instance is None:
            from modules.vision import VisionSystem
            self._vision_instance = VisionSystem()
        vs = self._vision_instance
        method = getattr(vs, action, None)
        if method is None:
            raise AttributeError(
                f"VisionSystem has no method '{action}'. "
                f"Available: capture_screen, extract_text, list_windows, "
                f"find_text_on_screen, click_text, summarize_screen"
            )
        return method(**params)

    def attach_context_engine(self, engine: Any) -> None:
        """
        Inject the OrbitContextEngine reference so that workflow steps with
        module='context' can be dispatched correctly.

        Call this once after ORBITRuntime is fully constructed::

            engine.attach_context_engine(runtime.context_engine)
        """
        self._context_engine = engine

    def _call_context(self, action: str, params: dict) -> Any:
        """
        Route to OrbitContextEngine.

        Supported actions
        -----------------
          detect_current_activity  → ActivitySnapshot (formatted as dict)
          detect_active_project    → Optional[ProjectSnapshot] (formatted as dict)
          get_recent_actions       → list of ActionEntry dicts
          summarize_context        → ContextReport headline string
          suggest_next_actions     → list of suggestion strings
          continue_work            → enriched planner context dict
        """
        if self._context_engine is None:
            raise RuntimeError(
                "Context Engine not attached. Call "
                "TaskAutomationEngine.attach_context_engine(runtime.context_engine) "
                "after constructing ORBITRuntime."
            )

        _VALID_ACTIONS = {
            "detect_current_activity", "detect_active_project",
            "get_recent_actions",      "summarize_context",
            "suggest_next_actions",    "continue_work",
        }
        if action not in _VALID_ACTIONS:
            raise AttributeError(
                f"OrbitContextEngine has no action '{action}'. "
                f"Available: {', '.join(sorted(_VALID_ACTIONS))}"
            )

        engine = self._context_engine

        if action == "detect_current_activity":
            snap = engine.detect_current_activity()
            return snap.to_dict() if hasattr(snap, "to_dict") else vars(snap)

        if action == "detect_active_project":
            proj = engine.detect_active_project()
            if proj is None:
                return {"project": None, "message": "No active project detected."}
            return proj.to_dict() if hasattr(proj, "to_dict") else vars(proj)

        if action == "get_recent_actions":
            n = params.get("n", 10)
            actions = engine.get_recent_actions(int(n))
            return [a.to_dict() if hasattr(a, "to_dict") else vars(a) for a in actions]

        if action == "summarize_context":
            report = engine.summarize_context()
            return {
                "headline":        report.headline,
                "memory_snapshot": report.memory_snapshot,
            }

        if action == "suggest_next_actions":
            return engine.suggest_next_actions()

        if action == "continue_work":
            return engine.build_planner_context()

        # Should never reach here due to _VALID_ACTIONS guard above
        raise AttributeError(f"Unhandled context action: {action!r}")

    def _call_keyboard(self, action_or_step: Any, params_or_context: Any = None) -> Dict[str, Any]:
        """Route to InputManager for keyboard automation (e.g. type_text)."""
        if isinstance(action_or_step, dict):
            step = action_or_step
            action = step.get("action", "type_text")
            params = step.get("params", {}) or {}
            if "text" not in params and "text" in step:
                params = {"text": step["text"]}
        else:
            action = str(action_or_step or "")
            params = params_or_context if isinstance(params_or_context, dict) else {}

        if "text" not in params or params["text"] is None:
            if _is_emergency_stop_active(self._emergency_stop):
                raise RuntimeError("EmergencyStop active — keyboard action denied")
            if self._cancellation_token is not None and getattr(self._cancellation_token, "is_cancelled", lambda: False)():
                raise RuntimeError("Operation cancelled before keyboard action")
            return {"status": "error", "message": "Missing 'text' parameter for keyboard action"}

        if not getattr(self._step_guard_local, "guarded", False):
            self._classify_and_guard_step(
                action or "type_text",
                args=params,
                module="keyboard",
            )

        text = str(params["text"])
        try:
            from core.computer_use.input import InputManager
            mgr = self._input_instance or InputManager()
            res = mgr.type_text(text)
            if hasattr(res, "success") and not res.success:
                return {"status": "error", "message": res.message, "text": text}
            return {
                "status": "success",
                "message": getattr(res, "message", f"Typed {len(text)} characters"),
                "text": text,
            }
        except Exception as exc:
            return {"status": "error", "message": str(exc), "text": text}



    # ── Core execution ────────────────────────────────────────────────────────

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    def _execute_step(
        self,
        step: Dict[str, Any],
        step_num: int,
        total: int,
    ) -> StepResult:
        """
        Execute a single workflow step.

        Returns a StepResult dict with status, label, result or message.
        """
        # ── Special: pure delay ────────────────────────────────────────────
        if "delay" in step and "module" not in step and "action" not in step:
            secs = float(step.get("delay", 0))
            label = step.get("label", f"Step {step_num}: delay {secs}s")
            self._log(f"  [{step_num}/{total}]  DELAY {secs}s — {label}")
            time.sleep(secs)
            return _step_ok(label, {"delayed_seconds": secs})

        # ── Special: log message ───────────────────────────────────────────
        if "log" in step and "module" not in step:
            msg = str(step["log"])
            self._log(f"  [{step_num}/{total}]  LOG — {msg}")
            return _step_ok(f"Step {step_num}: log", {"message": msg})

        # ── Standard action step ───────────────────────────────────────────
        module      = step.get("module", "").lower().strip()
        action      = step.get("action", "").strip()
        params      = step.get("params", {}) or {}
        delay_after = float(step.get("delay", 0))
        max_retries = max(0, int(step.get("retry", 0)))
        label       = step.get("label") or f"Step {step_num}: {module}.{action}"

        if not module:
            return _step_err(label, "Step is missing 'module' field.", 0)
        if not action:
            return _step_err(label, "Step is missing 'action' field.", 0)

        resolver = self._resolvers.get(module)
        if resolver is None:
            known = list(self._resolvers.keys())
            return _step_err(label, f"Unknown module '{module}'. Known: {known}", 0)

        # ── Registry parameter validation (soft-warn, non-blocking) ─────────────
        if self.registry is not None:
            ok, errs = self.registry.validate_parameters(action, params)
            if not ok:
                for e in errs:
                    self._log(f"  [REGISTRY] param warning: {e}")

        # ── Retry loop ───────────────────────────────────────────────────────────
        last_error = ""
        for attempt in range(1, max_retries + 2):  # +1 for the first attempt
            try:
                step_ctx = step.get("confirmation_context")
                if step_ctx is None:
                    step_ctx = self._active_confirmation_context
                self._classify_and_guard_step(
                    action,
                    args=params,
                    risk_level=step.get("risk_level"),
                    module=module,
                    confirmation_context=step_ctx,
                )

                self._log(
                    f"  [{step_num}/{total}]  {label}"
                    + (f" (attempt {attempt})" if attempt > 1 else "")
                )
                self._log(f"  [EXEC] Dispatching tool: {module}.{action}  params={params}")
                self._step_guard_local.guarded = True
                try:
                    result = resolver(action, params)
                finally:
                    self._step_guard_local.guarded = False
                self._log(f"  [EXEC] {module}.{action} -> completed successfully")
                self._log(f"             -> OK")

                if delay_after > 0:
                    self._log(f"             -> waiting {delay_after}s…")
                    time.sleep(delay_after)

                return _step_ok(label, result)

            except (StoppedError, CancelledError):
                raise

            except PermissionError as exc:
                last_error = str(exc)
                self._log(f"  [AUTH] {module}.{action} -> DENIED: {last_error}")
                return _step_err(label, last_error, attempt)

            except Exception as exc:
                last_error = str(exc)
                full_tb = traceback.format_exc()
                self._log(f"  [EXEC] {module}.{action} -> FAILED (attempt {attempt})")
                self._log(f"  [EXEC] Error: {last_error}")
                self._log(f"  [EXEC] Traceback:\n{full_tb}")
                self._log(f"             -> FAILED (attempt {attempt}): {last_error}")
                if attempt <= max_retries:
                    time.sleep(min(2 ** (attempt - 1), 8))  # exponential back-off, cap 8s

        return _step_err(label, last_error, max_retries + 1)

    def run(
        self,
        workflow: Workflow,
        stop_on_fail: bool = False,
        workflow_name: str = "Unnamed Workflow",
        *,
        confirmation_context: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
    ) -> Result:
        """
        Execute a list of workflow steps sequentially.

        Args:
            workflow:             List of step dicts (see module docstring for schema).
            stop_on_fail:         If True, halt the workflow on the first failed step.
                                  Individual steps can also set "stop_on_fail": true.
            workflow_name:        Human-readable name for logging.
            confirmation_context: Optional bound authorization metadata from caller.
            cancellation_token:   Optional CancellationToken scoped to this run.

        Returns:
            {
                "status":       "success" | "partial" | "failed",
                "message":      str,
                "steps_total":  int,
                "steps_passed": int,
                "steps_failed": int,
                "steps_skipped":int,
                "results":      list[StepResult]
            }
        """
        if _is_emergency_stop_active(self._emergency_stop):
            raise StoppedError("EmergencyStop active — workflow aborted")
        active_token = cancellation_token if cancellation_token is not None else self._cancellation_token
        if _is_token_cancelled(active_token):
            raise CancelledError("CancellationToken cancelled — workflow aborted")

        if not workflow:
            return _ok(
                "Empty workflow — nothing to execute.",
                steps_total=0, steps_passed=0, steps_failed=0, steps_skipped=0,
                results=[],
            )

        total    = len(workflow)
        passed   = 0
        failed   = 0
        skipped  = 0
        results: List[StepResult] = []
        halted   = False

        self._log(f"\n{'='*60}")
        self._log(f"  ORBIT Task Engine — {workflow_name}")
        self._log(f"  Steps: {total}")
        self._log(f"{'='*60}")

        t_start = time.perf_counter()
        prev_ctx = self._active_confirmation_context
        prev_token = self._cancellation_token
        self._active_confirmation_context = confirmation_context
        if cancellation_token is not None:
            self._cancellation_token = cancellation_token

        try:
            for idx, step in enumerate(workflow, start=1):
                if _is_emergency_stop_active(self._emergency_stop):
                    raise StoppedError("EmergencyStop triggered during workflow")
                if _is_token_cancelled(self._cancellation_token):
                    raise CancelledError("CancellationToken cancelled during workflow")

                if halted:
                    label = step.get("label") or f"Step {idx}"
                    results.append(_step_skipped(label, "Halted after previous failure."))
                    skipped += 1
                    continue

                step_result = self._execute_step(step, idx, total)
                results.append(step_result)

                if step_result["status"] == "success":
                    passed += 1
                else:
                    failed += 1
                    # Check both global and per-step stop_on_fail
                    step_sof = step.get("stop_on_fail", False)
                    if stop_on_fail or step_sof:
                        self._log(f"  [HALT] stop_on_fail=True — aborting remaining steps.")
                        halted = True
        finally:
            self._active_confirmation_context = prev_ctx
            self._cancellation_token = prev_token

        elapsed = time.perf_counter() - t_start

        # ── Determine overall status ───────────────────────────────────────
        if failed == 0:
            overall = "success"
            summary = f"All {passed} step(s) completed successfully."
        elif passed == 0:
            overall = "failed"
            summary = f"All {failed} step(s) failed."
        else:
            overall = "partial"
            summary = f"{passed} step(s) succeeded, {failed} failed, {skipped} skipped."

        self._log(f"\n  Result : {overall.upper()} — {summary}")
        self._log(f"  Time   : {elapsed:.2f}s")
        self._log(f"{'='*60}\n")

        return {
            "status":        overall,
            "message":       summary,
            "workflow_name": workflow_name,
            "elapsed_s":     round(elapsed, 3),
            "steps_total":   total,
            "steps_passed":  passed,
            "steps_failed":  failed,
            "steps_skipped": skipped,
            "results":       results,
        }

    def run_json(self, json_str: str, **kwargs) -> Result:
        """
        Parse a JSON string as a workflow and execute it.

        Args:
            json_str: JSON array of step dicts.

        Returns:
            Workflow result dict (same as run()).
        """
        try:
            workflow = json.loads(json_str)
        except json.JSONDecodeError as exc:
            return _err(f"Invalid workflow JSON: {exc}")
        if not isinstance(workflow, list):
            return _err("Workflow JSON must be a JSON array [ ... ].")
        return self.run(workflow, **kwargs)

    def shutdown(self) -> None:
        """Clean up all module instances (e.g. close browser)."""
        if self._browser_instance is not None:
            try:
                self._browser_instance.close_browser()
            except Exception:
                pass
            self._browser_instance = None


# ── Built-in sample workflows ─────────────────────────────────────────────────

SAMPLE_WORKFLOWS: Dict[str, Workflow] = {

    "google_and_tab": [
        {"label": "Search AI news on Google",
         "module": "browser", "action": "google_search",
         "params": {"query": "latest AI news 2025"}},
        {"delay": 2},
        {"label": "Open GitHub in new tab",
         "module": "browser", "action": "new_tab",
         "params": {"url": "https://github.com/trending"}},
    ],

    "youtube_then_chatgpt": [
        {"label": "Search YouTube for DBMS tutorial",
         "module": "browser", "action": "youtube_search",
         "params": {"query": "DBMS tutorial for beginners"}},
        {"delay": 1.5},
        {"label": "Open ChatGPT in new tab",
         "module": "browser", "action": "new_tab",
         "params": {"url": "https://chat.openai.com"}},
    ],

    "open_apps": [
        {"label": "Open Notepad",
         "module": "system", "action": "open_application",
         "params": {"app_name": "notepad"}},
        {"delay": 1},
        {"label": "Open Calculator",
         "module": "system", "action": "open_application",
         "params": {"app_name": "calc"}},
    ],

    "browser_status": [
        {"log": "Checking browser session status…"},
        {"label": "Get browser status",
         "module": "browser", "action": "status", "params": {}},
    ],

    "retry_demo": [
        {"label": "This step will fail and retry",
         "module": "system", "action": "open_application",
         "params": {"app_name": "__nonexistent_xyz__"},
         "retry": 2,
         "stop_on_fail": False},
        {"log": "Workflow continues after failed step."},
        {"label": "Open Notepad (should succeed)",
         "module": "system", "action": "open_application",
         "params": {"app_name": "notepad"}},
    ],
}


# ── Interactive CLI ───────────────────────────────────────────────────────────

_HELP = """
ORBIT Task Automation Engine — CLI Commands
--------------------------------------------
  run <name>       Run a built-in sample workflow by name
  list             List all built-in sample workflows
  json             Paste a JSON workflow and execute it
  help             Show this message
  quit             Exit (browser closed on exit)

Built-in workflows:
  google_and_tab       Google search + open GitHub tab
  youtube_then_chatgpt YouTube search + open ChatGPT
  open_apps            Open Notepad + Calculator
  browser_status       Show browser session state
  retry_demo           Demonstrates retry on failure
"""


def _run_cli() -> None:
    engine = TaskAutomationEngine(verbose=True)

    print()
    print("+----------------------------------------------------+")
    print("|   ORBIT Task Automation Engine -- Interactive CLI   |")
    print("+----------------------------------------------------+")
    print("  Type 'help' for commands.  'quit' to exit.")
    print()

    while True:
        try:
            raw = input("> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n[CLI] Shutting down…")
            engine.shutdown()
            break

        if not raw:
            continue

        lower = raw.lower()

        if lower in ("quit", "exit", "q"):
            print("[CLI] Closing browser and exiting…")
            engine.shutdown()
            break

        if lower == "help":
            print(_HELP)
            continue

        if lower == "list":
            print("\n  Built-in workflows:")
            for name, steps in SAMPLE_WORKFLOWS.items():
                print(f"    {name:<28} ({len(steps)} steps)")
            print()
            continue

        # ── run <name> ─────────────────────────────────────────────────────
        if lower.startswith("run "):
            name = raw[4:].strip()
            if name not in SAMPLE_WORKFLOWS:
                print(f"  [x] Unknown workflow '{name}'. Type 'list' to see options.")
                continue
            result = engine.run(
                SAMPLE_WORKFLOWS[name],
                workflow_name=name,
            )
            _print_result(result)
            continue

        # ── json ───────────────────────────────────────────────────────────
        if lower == "json":
            print("  Paste your JSON workflow (single line) and press Enter:")
            try:
                json_input = input("  JSON> ").strip()
            except (KeyboardInterrupt, EOFError):
                print("\n  Cancelled.")
                continue
            result = engine.run_json(json_input, workflow_name="Custom JSON Workflow")
            _print_result(result)
            continue

        print(f"  Unknown command: {raw!r}. Type 'help' for usage.")


def _print_result(result: Result) -> None:
    """Pretty-print a workflow result."""
    status = result.get("status", "error")
    icon   = {"success": "[+]", "partial": "[~]", "failed": "[x]", "error": "[x]"}.get(status, "[?]")

    print()
    print(f"  {icon} Workflow: {status.upper()}")
    print(f"     {result.get('message', '')}")
    print(f"     Steps: {result.get('steps_passed',0)} passed / "
          f"{result.get('steps_failed',0)} failed / "
          f"{result.get('steps_skipped',0)} skipped  "
          f"({result.get('elapsed_s', 0):.2f}s)")

    for i, r in enumerate(result.get("results", []), 1):
        s = r.get("status", "?")
        lbl = r.get("label", f"Step {i}")
        tag = {"success": "+", "failed": "x", "skipped": "-"}.get(s, "?")
        print(f"     [{tag}] Step {i}: {lbl}")
        if s == "failed":
            print(f"          Reason: {r.get('message','')}")
    print()


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Make sure project root is on path when run directly
    _root = str(Path(__file__).resolve().parent.parent)
    if _root not in sys.path:
        sys.path.insert(0, _root)

    _run_cli()
