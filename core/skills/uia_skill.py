"""
core/skills/uia_skill.py
========================
NEMO Phase 27A — Windows UI Automation Skill.

Implements structured accessible UI interaction via UI Automation (UIA).
Follows the Phase 26B native skill pattern:
  - Direct execution via execute() / _handle_native()
  - Zero runtime re-entry
  - Durable-only confirmation requirement with SHA-256 operation fingerprint binding
    for consequential actions (invoke_element, set_value)
  - Persistent hash-chained audit logging across all authorization & execution events
  - Cooperative cancellation (Phase 26A CancellationToken)
  - EmergencyStop checking before and after element operations
  - Untrusted content tagging for all UI data
"""

from __future__ import annotations

import hmac
import logging
import sys
import time
import uuid
from typing import Any, Dict, FrozenSet, List, Optional

from core.cancellation import (
    CancellationToken,
    CancelledError,
    EmergencyStop,
    StoppedError,
)
from core.skills.base import (
    Skill,
    SkillCapability,
    SkillContext,
    SkillPriorityGroup,
    SkillRequest,
    SkillResponse,
)
from core.uia_adapter import (
    UIA_OPERATION_RISK,
    UIAAdapter,
    UIAAmbiguousLocatorError,
    UIACancelledError,
    UIAElementInfo,
    UIAElementNotFoundError,
    UIAEmergencyStopError,
    UIAError,
    UIALocator,
    UIALocatorError,
    UIANotAvailableError,
    UIAPatternNotSupportedError,
    UIASecurityError,
    UIAStaleElementError,
    UIAWindowInfo,
    _CtypesUIABackend,
    _is_emergency_stop_active,
    compute_uia_operation_fingerprint,
)
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import (
    UIALocator as ContractUIALocator,
    UIAOperationRequest,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_worker_client import UIAWorkerClient

log = logging.getLogger("orbit.skills.uia")


class UIASkill(Skill):
    """
    Windows UI Automation skill — structured accessible UI interaction.
    """

    name: str = "uia"
    description: str = "Inspect and interact with Windows application UI through accessibility APIs"
    version: str = "1.0.0"
    priority: int = 60
    priority_group: SkillPriorityGroup = SkillPriorityGroup.BUILTIN

    supported_intents: List[str] = [
        "uia",
        "uia.*",
        "ui_automation",
    ]

    capabilities: FrozenSet[SkillCapability] = frozenset({
        SkillCapability.SYSTEM,
        SkillCapability.AUTOMATION,
    })

    requires_dev_authorization: bool = False

    def __init__(
        self,
        adapter: Optional[UIAAdapter] = None,
        audit_logger: Optional[UIAAuditLogger] = None,
        audit_log_path: Optional[Any] = None,
        worker_client: Optional[UIAWorkerClient] = None,
    ) -> None:
        super().__init__()
        self._adapter: Optional[UIAAdapter] = adapter
        self._audit_logger: Optional[UIAAuditLogger] = audit_logger
        self._audit_log_path: Optional[Any] = audit_log_path
        self._worker_client: Optional[UIAWorkerClient] = worker_client
        self._owns_worker_client: bool = False

    def initialize(self) -> None:
        """Lifecycle hook: initialize skill."""
        log.info("[UIA_SKILL] Initialized")

    def shutdown(self) -> None:
        """Lifecycle hook: clean up resources."""
        if self._worker_client is not None and self._owns_worker_client:
            try:
                self._worker_client.shutdown(graceful=True)
            except Exception:
                pass
            self._worker_client = None
            self._owns_worker_client = False
        self._adapter = None

    def _uses_worker(self) -> bool:
        """Return True when real Windows execution should use UIAWorkerClient."""
        if self._worker_client is not None:
            return True
        if sys.platform != "win32":
            return False
        if self._adapter is None:
            return True
        backend = getattr(self._adapter, "_backend", None)
        return backend is None or isinstance(backend, _CtypesUIABackend)

    def _get_worker_client(self, context: Optional[SkillContext]) -> UIAWorkerClient:
        """Return or lazily create the persistent UIAWorkerClient."""
        estop = self._resolve_emergency_stop(context)
        audit_logger = self._get_audit_logger(context)
        if self._worker_client is None:
            self._worker_client = UIAWorkerClient(
                emergency_stop=estop,
                audit_logger=audit_logger,
            )
            self._owns_worker_client = True
        else:
            if estop is not None and getattr(self._worker_client, "_emergency_stop", None) is None:
                self._worker_client._emergency_stop = estop
            if getattr(self._worker_client, "_audit_logger", None) is None:
                self._worker_client._audit_logger = audit_logger
        return self._worker_client

    def health_check(self) -> bool:
        """Check if UIA adapter is available."""
        try:
            adapter = self._adapter or UIAAdapter()
            return adapter.is_available()
        except Exception:
            return False

    def _resolve_emergency_stop(self, context: Optional[SkillContext]) -> Optional[Any]:
        """Resolve the shared EmergencyStop instance from context or runtime."""
        if context is not None:
            estop = getattr(context, "emergency_stop", None)
            if estop is not None:
                return estop
            runtime = getattr(context, "runtime", None)
            if runtime is not None:
                estop = getattr(runtime, "emergency_stop", None) or getattr(runtime, "_emergency_stop", None)
                if estop is not None:
                    return estop
        return None

    def _get_audit_logger(self, context: Optional[SkillContext] = None) -> UIAAuditLogger:
        """Return persistent hash-chained UIAAuditLogger bound to context or default log."""
        if self._audit_logger is not None:
            return self._audit_logger
        ctx_audit = getattr(context, "audit_log", None) if context is not None else None
        if ctx_audit is not None:
            if isinstance(ctx_audit, UIAAuditLogger):
                return ctx_audit
            return UIAAuditLogger(audit_log=ctx_audit)
        if self._adapter is not None and getattr(self._adapter, "_audit_logger", None) is not None:
            self._audit_logger = self._adapter._audit_logger
            return self._audit_logger
        self._audit_logger = UIAAuditLogger(log_path=self._audit_log_path)
        return self._audit_logger

    def _get_adapter(self, context: Optional[SkillContext]) -> UIAAdapter:
        """Lazily initialize or return UIAAdapter bound to runtime EmergencyStop and audit logger."""
        emergency_stop = self._resolve_emergency_stop(context)
        audit_logger = self._get_audit_logger(context)
        if self._adapter is None:
            self._adapter = UIAAdapter(
                emergency_stop=emergency_stop,
                audit_logger=audit_logger,
            )
        else:
            if emergency_stop is not None and getattr(self._adapter, "_emergency_stop", None) is None:
                self._adapter._emergency_stop = emergency_stop
                backend = getattr(self._adapter, "_backend", None)
                if backend is not None and hasattr(backend, "_emergency_stop") and getattr(backend, "_emergency_stop", None) is None:
                    backend._emergency_stop = emergency_stop
            if getattr(self._adapter, "_audit_logger", None) is None:
                self._adapter._audit_logger = audit_logger
        return self._adapter

    def can_handle(self, request: SkillRequest) -> bool:
        """Return True if this skill handles the request intent or action."""
        if any(request.intent == s or request.intent.startswith("uia.") for s in self.supported_intents):
            return True
        action = request.action or ""
        if action.startswith("uia::") or action.startswith("uia."):
            return True
        if action in ("discover_windows", "inspect_window", "inspect_element", "set_focus", "invoke_element", "set_value"):
            return True
        return False

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        """Execute request natively without runtime re-entry."""
        t_start = time.perf_counter()
        audit = self._get_audit_logger(context)
        action_raw = request.action or ""
        norm_action = action_raw.replace("uia::", "").replace("uia.", "").strip().lower()
        args = request.action_args or {}
        meta = request.metadata or {}

        if not norm_action:
            if "discover" in request.intent or "discover" in request.text.lower():
                norm_action = "discover_windows"
            elif "inspect" in request.intent or "inspect" in request.text.lower():
                norm_action = "inspect_window"

        raw_hwnd = args.get("hwnd")
        safe_hwnd: Optional[int] = None
        if raw_hwnd is not None and not isinstance(raw_hwnd, bool):
            try:
                safe_hwnd = int(raw_hwnd)
            except (TypeError, ValueError):
                safe_hwnd = None

        token = request.cancellation_token or getattr(context, "cancellation_token", None)
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            reason = getattr(token, "reason", "Operation cancelled")
            try:
                audit.log_cancellation(action=norm_action or "unknown", reason=str(reason), hwnd=safe_hwnd)
            except Exception as audit_exc:
                log.warning("[UIA_SKILL] Cancellation audit error: %s", audit_exc)
            return SkillResponse(
                success=False,
                message=f"[{self.name}] Operation cancelled before execution: {reason}",
                data={"status": "cancelled", "reason": reason},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        adapter = self._get_adapter(context)
        estop = self._resolve_emergency_stop(context) or getattr(adapter, "_emergency_stop", None)
        if _is_emergency_stop_active(estop):
            reason = getattr(estop, "reason", "EmergencyStop active")
            log.warning("[UIA_SKILL] EmergencyStop active on entry: %s", reason)
            try:
                audit.log_emergency_stop(action=norm_action or "unknown", reason=str(reason), hwnd=safe_hwnd)
            except Exception as audit_exc:
                log.warning("[UIA_SKILL] EmergencyStop audit error: %s", audit_exc)
            return SkillResponse(
                success=False,
                message=f"[{self.name}] Operation blocked by EmergencyStop: {reason}",
                data={"status": "stopped", "reason": reason},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        current_fp = ""
        resolved_pid: Optional[int] = None

        try:
            # Dispatch actions
            if norm_action == "discover_windows":
                audit.log_exec_start(action="discover_windows")
                windows = adapter.discover_windows(cancellation_token=token)
                audit.log_exec_success(
                    action="discover_windows",
                    outcome_summary=f"discovered:{len(windows)}",
                )
                return SkillResponse(
                    success=True,
                    message=f"Discovered {len(windows)} eligible top-level windows",
                    data={
                        "windows": [w.__dict__ for w in windows],
                        "count": len(windows),
                        "is_untrusted": True,
                    },
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t_start,
                )

            elif norm_action == "inspect_window":
                hwnd = args.get("hwnd")
                if hwnd is None:
                    return SkillResponse(
                        success=False,
                        message="inspect_window requires integer 'hwnd' parameter",
                        data={"error": "missing_hwnd"},
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )
                target_hwnd = int(hwnd)
                max_depth = args.get("max_depth", 5)
                audit.log_exec_start(action="inspect_window", hwnd=target_hwnd)
                tree = adapter.inspect_window(target_hwnd, max_depth=int(max_depth), cancellation_token=token)
                audit.log_exec_success(
                    action="inspect_window",
                    outcome_summary=f"elements:{tree.get('element_count', 0)}",
                    hwnd=target_hwnd,
                )
                return SkillResponse(
                    success=True,
                    message=f"Inspected window {hwnd} ({tree.get('element_count', 0)} elements)",
                    data=tree,
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t_start,
                )

            elif norm_action == "inspect_element":
                hwnd = args.get("hwnd")
                if hwnd is None:
                    return SkillResponse(
                        success=False,
                        message="inspect_element requires 'hwnd' parameter",
                        data={"error": "missing_hwnd"},
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )
                target_hwnd = int(hwnd)
                locator = self._parse_locator(args)
                audit.log_exec_start(
                    action="inspect_element",
                    hwnd=target_hwnd,
                    automation_id=str(locator.automation_id or ""),
                    control_type=str(locator.control_type or ""),
                )
                info = adapter.inspect_element(target_hwnd, locator, cancellation_token=token)
                elem_data = info.get("element", {})
                audit.log_exec_success(
                    action="inspect_element",
                    outcome_summary="inspected",
                    hwnd=target_hwnd,
                    process_id=elem_data.get("process_id"),
                )
                return SkillResponse(
                    success=True,
                    message=f"Inspected element '{elem_data.get('name')}' in window {hwnd}",
                    data=info,
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t_start,
                )

            elif norm_action == "set_focus":
                hwnd = args.get("hwnd")
                if hwnd is None:
                    return SkillResponse(
                        success=False,
                        message="set_focus requires 'hwnd' parameter",
                        data={"error": "missing_hwnd"},
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )
                target_hwnd = int(hwnd)
                locator = self._parse_locator(args)
                audit.log_exec_start(
                    action="set_focus",
                    hwnd=target_hwnd,
                    automation_id=str(locator.automation_id or ""),
                    control_type=str(locator.control_type or ""),
                )
                res = adapter.set_focus(target_hwnd, locator, cancellation_token=token)
                elem_data = res.get("element", {})
                audit.log_exec_success(
                    action="set_focus",
                    outcome_summary=f"success:{bool(res.get('success'))}",
                    hwnd=target_hwnd,
                    process_id=elem_data.get("process_id"),
                )
                return SkillResponse(
                    success=True,
                    message=f"Focused element in window {hwnd}",
                    data=res,
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t_start,
                )

            elif norm_action in ("invoke_element", "set_value"):
                hwnd = args.get("hwnd")
                if hwnd is None:
                    return SkillResponse(
                        success=False,
                        message=f"{norm_action} requires 'hwnd' parameter",
                        data={"error": "missing_hwnd"},
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )
                if norm_action == "set_value" and "value" not in args:
                    return SkillResponse(
                        success=False,
                        message="set_value requires 'value' parameter",
                        data={"error": "missing_value"},
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )

                target_hwnd = int(hwnd)
                val_to_set: Optional[str] = str(args["value"]) if norm_action == "set_value" else None
                locator = self._parse_locator(args)
                req_id = args.get("request_id") or meta.get("request_id")

                if self._uses_worker():
                    return self._execute_consequential_via_worker(
                        norm_action=norm_action,
                        target_hwnd=target_hwnd,
                        locator=locator,
                        val_to_set=val_to_set,
                        req_id=req_id,
                        args=args,
                        meta=meta,
                        context=context,
                        audit=audit,
                        token=token,
                        estop=estop,
                        t_start=t_start,
                    )

                # Mock-backend fallback (Phase 27A unit tests with injected _FakeBackend)
                resolved_elem = adapter.resolve_element(target_hwnd, locator, cancellation_token=token)
                resolved_pid = int(resolved_elem.process_id)
                recomputed_fp = compute_uia_operation_fingerprint(
                    action=norm_action,
                    resolved_element=resolved_elem,
                    locator=locator,
                    value=val_to_set,
                    request_id=str(req_id) if req_id else None,
                )
                current_fp = recomputed_fp

                ok, reason, token_ref = self._validate_durable_confirmation(
                    action=norm_action,
                    target_hwnd=target_hwnd,
                    recomputed_fp=recomputed_fp,
                    args=args,
                    metadata=meta,
                    context=context,
                    audit=audit,
                    process_id=resolved_pid,
                )
                if not ok:
                    if token_ref is None:
                        audit.log_auth_request(
                            action=norm_action,
                            risk_level=UIA_OPERATION_RISK.get(norm_action, "consequential"),
                            process_id=resolved_pid,
                            hwnd=target_hwnd,
                            fingerprint=recomputed_fp,
                            request_id=str(req_id or ""),
                        )
                        if args.get("confirmed") is True or meta.get("confirmed") is True:
                            audit.log_auth_denied(
                                action=norm_action,
                                reason="boolean_confirmation_disabled_durable_required",
                                fingerprint=recomputed_fp,
                                process_id=resolved_pid,
                                hwnd=target_hwnd,
                            )
                    return SkillResponse(
                        success=False,
                        message=f"Action '{norm_action}' requires durable user confirmation before execution.",
                        data={
                            "needs_confirmation": True,
                            "requires_confirmation": True,
                            "action": norm_action,
                            "hwnd": target_hwnd,
                            "process_id": resolved_pid,
                            "control_type": resolved_elem.control_type,
                            "automation_id": locator.automation_id or resolved_elem.automation_id,
                            "operation_fingerprint": recomputed_fp,
                            "request_id": req_id,
                            "reason": reason,
                            "confirmation_prompt": (
                                f"This will {norm_action} control ({resolved_elem.control_type or 'UI'}) "
                                f"on window {target_hwnd} (pid {resolved_pid}). Confirm?"
                            ),
                        },
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )

                audit.log_exec_start(
                    action=norm_action,
                    hwnd=target_hwnd,
                    process_id=resolved_pid,
                    control_type=resolved_elem.control_type,
                    automation_id=resolved_elem.automation_id,
                    element_name=resolved_elem.name,
                    fingerprint=recomputed_fp,
                )
                if norm_action == "invoke_element":
                    res = adapter.invoke_element(target_hwnd, locator, cancellation_token=token)
                    audit.log_exec_success(
                        action="invoke_element",
                        outcome_summary=f"invoked:{bool(res.get('success'))}",
                        hwnd=target_hwnd,
                        process_id=resolved_pid,
                        fingerprint=recomputed_fp,
                    )
                    return SkillResponse(
                        success=True,
                        message=f"Invoked element in window {hwnd}",
                        data=res,
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )
                else:
                    res = adapter.set_value(target_hwnd, locator, val_to_set or "", cancellation_token=token)
                    audit.log_exec_success(
                        action="set_value",
                        outcome_summary=f"value_set:{bool(res.get('success'))}",
                        hwnd=target_hwnd,
                        process_id=resolved_pid,
                        fingerprint=recomputed_fp,
                    )
                    return SkillResponse(
                        success=True,
                        message=f"Set value on element in window {hwnd}",
                        data=res,
                        skill_name=self.name,
                        latency_s=time.perf_counter() - t_start,
                    )

            else:
                return SkillResponse(
                    success=False,
                    message=f"Unknown UIA action: '{norm_action}'",
                    data={"action": norm_action},
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t_start,
                )

        except UIAEmergencyStopError as exc:
            log.warning("[UIA_SKILL] Emergency stop denied operation '%s': %s", norm_action, exc)
            try:
                audit.log_emergency_stop(action=norm_action or "unknown", reason=str(exc), hwnd=safe_hwnd)
            except Exception:
                pass
            return SkillResponse(
                success=False,
                message=str(exc),
                data={"status": "stopped", "reason": str(exc)},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        except (UIACancelledError, CancelledError) as exc:
            log.info("[UIA_SKILL] Operation '%s' cancelled: %s", norm_action, exc)
            try:
                audit.log_cancellation(action=norm_action or "unknown", reason=str(exc), hwnd=safe_hwnd)
            except Exception:
                pass
            return SkillResponse(
                success=False,
                message=str(exc),
                data={"status": "cancelled", "reason": str(exc)},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        except UIASecurityError as exc:
            log.warning("[UIA_SKILL] Security boundary error on '%s': %s", norm_action, exc)
            try:
                audit.log_exec_failure(
                    action=norm_action or "unknown",
                    error_type="UIASecurityError",
                    reason=str(exc),
                    hwnd=safe_hwnd,
                    process_id=resolved_pid,
                    fingerprint=current_fp,
                )
            except Exception:
                pass
            return SkillResponse(
                success=False,
                message=f"UIA security violation: {exc}",
                data={"status": "security_error", "error": str(exc)},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        except UIAError as exc:
            log.warning("[UIA_SKILL] UIA error on '%s': %s", norm_action, exc)
            try:
                audit.log_exec_failure(
                    action=norm_action or "unknown",
                    error_type=type(exc).__name__,
                    reason=str(exc),
                    hwnd=safe_hwnd,
                    process_id=resolved_pid,
                    fingerprint=current_fp,
                )
            except Exception:
                pass
            return SkillResponse(
                success=False,
                message=f"UIA error: {exc}",
                data={"status": "error", "error": str(exc)},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        except Exception as exc:
            log.error("[UIA_SKILL] Unexpected error on '%s': %s", norm_action, exc, exc_info=True)
            try:
                audit.log_exec_failure(
                    action=norm_action or "unknown",
                    error_type=type(exc).__name__,
                    reason=str(exc),
                    hwnd=safe_hwnd,
                    process_id=resolved_pid,
                    fingerprint=current_fp,
                )
            except Exception:
                pass
            return SkillResponse(
                success=False,
                message=f"Unexpected error: {exc}",
                data={"status": "unexpected_error", "error": str(exc)},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

    def _execute_consequential_via_worker(
        self,
        *,
        norm_action: str,
        target_hwnd: int,
        locator: UIALocator,
        val_to_set: Optional[str],
        req_id: Optional[Any],
        args: Dict[str, Any],
        meta: Dict[str, Any],
        context: Optional[SkillContext],
        audit: UIAAuditLogger,
        token: Optional[Any],
        estop: Optional[Any],
        t_start: float,
    ) -> SkillResponse:
        """
        Execute invoke_element / set_value through UIAWorkerClient with strict
        parent-side governance at PREPARED before sending MUTATION_PERMIT.
        """
        worker_client = self._get_worker_client(context)
        pattern = UIAPatternType.INVOKE if norm_action == "invoke_element" else UIAPatternType.VALUE
        req_args: Dict[str, Any] = {}
        if norm_action == "set_value":
            req_args["value"] = val_to_set or ""

        op_req = UIAOperationRequest.create(
            operation_type=norm_action,
            control_pattern=pattern,
            locator=ContractUIALocator.from_legacy(locator, hwnd_override=target_hwnd),
            arguments=req_args,
            deadline_ms=int(args.get("deadline_ms", 5000)),
            verify_state_after=True,
        )

        gate_state: Dict[str, Any] = {
            "needs_confirmation_data": None,
            "security_error": None,
            "fingerprint": "",
            "process_id": None,
        }

        def _validate_at_prepared(elem_info: Dict[str, Any], _req: UIAOperationRequest) -> Dict[str, Any]:
            elem_obj = UIAElementInfo(
                control_type=str(elem_info.get("control_type") or ""),
                name=str(elem_info.get("name") or ""),
                automation_id=str(elem_info.get("automation_id") or ""),
                class_name=str(elem_info.get("class_name") or ""),
                is_enabled=bool(elem_info.get("is_enabled", True)),
                is_offscreen=bool(elem_info.get("is_offscreen", False)),
                is_password=bool(elem_info.get("is_password", False)),
                supported_patterns=list(elem_info.get("supported_patterns") or []),
                value=elem_info.get("value"),
                hwnd=int(elem_info.get("hwnd") or target_hwnd),
                process_id=int(elem_info.get("process_id") or 0),
                depth=int(elem_info.get("depth") or 0),
            )
            pid = int(elem_obj.process_id)
            gate_state["process_id"] = pid

            if norm_action == "set_value" and elem_obj.is_password:
                audit.log_exec_failure(
                    action="set_value",
                    error_type="UIASecurityError",
                    reason="Cannot set value on password control",
                    hwnd=target_hwnd,
                    process_id=pid,
                )
                gate_state["security_error"] = "Cannot set value on password control"
                return {
                    "authorized": False,
                    "status": UIAOperationStatus.ACCESS_DENIED.value,
                    "reason": "Cannot set value on password control",
                }

            recomputed_fp = compute_uia_operation_fingerprint(
                action=norm_action,
                resolved_element=elem_obj,
                locator=locator,
                value=val_to_set,
                request_id=str(req_id) if req_id else None,
            )
            gate_state["fingerprint"] = recomputed_fp

            try:
                ok, reason, token_ref = self._validate_durable_confirmation(
                    action=norm_action,
                    target_hwnd=target_hwnd,
                    recomputed_fp=recomputed_fp,
                    args=args,
                    metadata=meta,
                    context=context,
                    audit=audit,
                    process_id=pid,
                )
            except UIASecurityError as sec_exc:
                gate_state["security_error"] = str(sec_exc)
                return {
                    "authorized": False,
                    "status": UIAOperationStatus.ACCESS_DENIED.value,
                    "reason": str(sec_exc),
                    "fingerprint": recomputed_fp,
                }

            if not ok:
                if token_ref is None:
                    audit.log_auth_request(
                        action=norm_action,
                        risk_level=UIA_OPERATION_RISK.get(norm_action, "consequential"),
                        process_id=pid,
                        hwnd=target_hwnd,
                        fingerprint=recomputed_fp,
                        request_id=str(req_id or ""),
                    )
                    if args.get("confirmed") is True or meta.get("confirmed") is True:
                        audit.log_auth_denied(
                            action=norm_action,
                            reason="boolean_confirmation_disabled_durable_required",
                            fingerprint=recomputed_fp,
                            process_id=pid,
                            hwnd=target_hwnd,
                        )
                gate_state["needs_confirmation_data"] = {
                    "needs_confirmation": True,
                    "requires_confirmation": True,
                    "action": norm_action,
                    "hwnd": target_hwnd,
                    "process_id": pid,
                    "control_type": elem_obj.control_type,
                    "automation_id": locator.automation_id or elem_obj.automation_id,
                    "operation_fingerprint": recomputed_fp,
                    "request_id": req_id,
                    "reason": reason,
                    "confirmation_prompt": (
                        f"This will {norm_action} control ({elem_obj.control_type or 'UI'}) "
                        f"on window {target_hwnd} (pid {pid}). Confirm?"
                    ),
                }
                return {
                    "authorized": False,
                    "status": UIAOperationStatus.CONFIRMATION_REQUIRED.value,
                    "reason": reason,
                    "fingerprint": recomputed_fp,
                }

            audit.log_exec_start(
                action=norm_action,
                hwnd=target_hwnd,
                process_id=pid,
                control_type=elem_obj.control_type,
                automation_id=elem_obj.automation_id,
                element_name=elem_obj.name,
                fingerprint=recomputed_fp,
            )
            return {"authorized": True, "fingerprint": recomputed_fp}

        result: UIAOperationResult = worker_client.execute(
            op_req,
            cancellation_token=token,
            emergency_stop=estop,
            audit_logger=audit,
            confirmation_validator=_validate_at_prepared,
        )

        if gate_state["security_error"] is not None:
            raise UIASecurityError(gate_state["security_error"])

        if result.status == UIAOperationStatus.CONFIRMATION_REQUIRED and gate_state["needs_confirmation_data"] is not None:
            return SkillResponse(
                success=False,
                message=f"Action '{norm_action}' requires durable user confirmation before execution.",
                data=gate_state["needs_confirmation_data"],
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        if result.status == UIAOperationStatus.INDETERMINATE:
            return SkillResponse(
                success=False,
                message=f"UIA operation '{norm_action}' is INDETERMINATE: {result.error_message}",
                data={
                    "status": "indeterminate",
                    "may_have_mutated": True,
                    "requires_reinspection": bool(result.requires_reinspection),
                    "last_known_state": result.last_known_state,
                    "error": result.error_message,
                    "element": result.element_info,
                    "is_untrusted": True,
                },
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        if result.status == UIAOperationStatus.EMERGENCY_STOP:
            audit.log_emergency_stop(
                action=norm_action,
                reason=str(result.error_message or "EmergencyStop"),
                hwnd=target_hwnd,
            )
            return SkillResponse(
                success=False,
                message=str(result.error_message or "Operation blocked by EmergencyStop"),
                data={"status": "stopped", "reason": result.error_message},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        if result.status == UIAOperationStatus.CANCELLED:
            audit.log_cancellation(
                action=norm_action,
                reason=str(result.error_message or "Cancelled"),
                hwnd=target_hwnd,
            )
            return SkillResponse(
                success=False,
                message=str(result.error_message or "Operation cancelled"),
                data={"status": "cancelled", "reason": result.error_message},
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        if result.status == UIAOperationStatus.ACCESS_DENIED:
            raise UIASecurityError(result.error_message or "Access denied by UIA boundary")

        if result.status == UIAOperationStatus.SUCCESS:
            pid = gate_state["process_id"] or (result.element_info or {}).get("process_id")
            fp = gate_state["fingerprint"]
            summary_prefix = "invoked" if norm_action == "invoke_element" else "value_set"
            audit.log_exec_success(
                action=norm_action,
                outcome_summary=f"{summary_prefix}:True",
                hwnd=target_hwnd,
                process_id=pid,
                fingerprint=fp,
            )
            verb = "Invoked element" if norm_action == "invoke_element" else "Set value on element"
            return SkillResponse(
                success=True,
                message=f"{verb} in window {target_hwnd}",
                data={
                    "success": True,
                    "action": norm_action,
                    "hwnd": target_hwnd,
                    "element": result.element_info or {},
                    "verified_state": result.verified_state,
                    "is_untrusted": True,
                },
                skill_name=self.name,
                latency_s=time.perf_counter() - t_start,
            )

        audit.log_exec_failure(
            action=norm_action,
            error_type=result.status.value,
            reason=str(result.error_message or result.status.value),
            hwnd=target_hwnd,
            process_id=gate_state["process_id"],
            fingerprint=gate_state["fingerprint"],
        )
        return SkillResponse(
            success=False,
            message=f"UIA error ({result.status.value}): {result.error_message}",
            data={
                "status": result.status.value,
                "error": result.error_message,
                "may_have_mutated": result.may_have_mutated,
                "requires_reinspection": result.requires_reinspection,
            },
            skill_name=self.name,
            latency_s=time.perf_counter() - t_start,
        )

    def _parse_locator(self, args: Dict[str, Any]) -> UIALocator:
        """Parse UIALocator from request arguments or sub-dict."""
        if "locator" in args and isinstance(args["locator"], UIALocator):
            return args["locator"]

        loc_data = args.get("locator") if isinstance(args.get("locator"), dict) else args

        return UIALocator(
            process_id=loc_data.get("process_id"),
            hwnd=loc_data.get("hwnd") or args.get("hwnd"),
            control_type=loc_data.get("control_type"),
            automation_id=loc_data.get("automation_id"),
            name=loc_data.get("name") or loc_data.get("control_name"),
            class_name=loc_data.get("class_name"),
            index=loc_data.get("index"),
        )

    def _validate_durable_confirmation(
        self,
        *,
        action: str,
        target_hwnd: int,
        recomputed_fp: str,
        args: Dict[str, Any],
        metadata: Dict[str, Any],
        context: Optional[SkillContext],
        audit: UIAAuditLogger,
        process_id: Optional[int] = None,
    ) -> tuple[bool, Optional[str], Optional[str]]:
        """
        Durable-only confirmation verification for consequential UIA operations.

        Path B (boolean confirmed=True + confirmed_action + confirmed_hwnd) is
        permanently disabled. Only an unconsumed DurableConfirmationStore token
        bound to the recomputed SHA-256 operation fingerprint authorizes execution.

        Raises UIASecurityError if a token is supplied and the recomputed
        operation fingerprint does not match the bound/expected fingerprint.
        """
        meta = metadata or {}
        norm_action = str(action).strip().lower()
        token_val = (
            args.get("confirmation_token")
            or meta.get("confirmation_token")
            or args.get("binding_id")
            or meta.get("binding_id")
        )
        if not token_val:
            return False, "Action requires durable user confirmation token", None

        # Verify optional explicit caller expected fingerprint against recomputed target fingerprint
        expected_fp = args.get("operation_fingerprint") or meta.get("operation_fingerprint")
        if expected_fp is not None and not hmac.compare_digest(str(expected_fp), recomputed_fp):
            audit.log_auth_denied(
                action=norm_action,
                reason="operation_fingerprint_mismatch",
                token_value=str(token_val),
                fingerprint=recomputed_fp,
                process_id=process_id,
                hwnd=target_hwnd,
            )
            raise UIASecurityError(
                "UIA operation fingerprint mismatch after element re-resolution"
            )

        # Reject inconsistent optional binding metadata if supplied
        if "confirmed_action" in args or "confirmed_action" in meta:
            ca = args.get("confirmed_action") if "confirmed_action" in args else meta.get("confirmed_action")
            if not ca or str(ca).strip().lower() != norm_action:
                reason = f"Confirmation action mismatch: expected '{action}', got '{ca}'"
                audit.log_auth_denied(
                    action=norm_action,
                    reason=reason,
                    token_value=str(token_val),
                    fingerprint=recomputed_fp,
                    process_id=process_id,
                    hwnd=target_hwnd,
                )
                return False, reason, str(token_val)
        if "confirmed_hwnd" in args or "confirmed_hwnd" in meta:
            ch = args.get("confirmed_hwnd") if "confirmed_hwnd" in args else meta.get("confirmed_hwnd")
            try:
                if ch is None or isinstance(ch, bool) or int(ch) != int(target_hwnd):
                    reason = f"Confirmation target mismatch: expected hwnd {target_hwnd}, got {ch}"
                    audit.log_auth_denied(
                        action=norm_action,
                        reason=reason,
                        token_value=str(token_val),
                        fingerprint=recomputed_fp,
                        process_id=process_id,
                        hwnd=target_hwnd,
                    )
                    return False, reason, str(token_val)
            except (TypeError, ValueError):
                reason = f"Invalid confirmed_hwnd: {ch!r}"
                audit.log_auth_denied(
                    action=norm_action,
                    reason=reason,
                    token_value=str(token_val),
                    fingerprint=recomputed_fp,
                    process_id=process_id,
                    hwnd=target_hwnd,
                )
                return False, reason, str(token_val)

        plan_id = args.get("plan_id") or meta.get("plan_id")
        step_id = args.get("step_id") or meta.get("step_id")
        if not (plan_id and step_id):
            reason = "Durable confirmation token missing plan_id or step_id"
            audit.log_auth_denied(
                action=norm_action,
                reason=reason,
                token_value=str(token_val),
                fingerprint=recomputed_fp,
                process_id=process_id,
                hwnd=target_hwnd,
            )
            return False, reason, str(token_val)

        from core.durable_confirmation_store import (
            ConsumeOutcome,
            DurableConfirmationStore,
        )
        store = (
            args.get("confirmation_store")
            or meta.get("confirmation_store")
            or (getattr(context, "confirmation_store", None) if context is not None else None)
        )
        if store is None:
            store = DurableConfirmationStore()

        outcome = store.consume(
            binding_id=str(token_val),
            plan_id=str(plan_id),
            step_id=str(step_id),
            operation_fingerprint=recomputed_fp,
        )
        if outcome == ConsumeOutcome.FINGERPRINT_MISMATCH:
            audit.log_auth_denied(
                action=norm_action,
                reason="durable_fingerprint_mismatch",
                token_value=str(token_val),
                fingerprint=recomputed_fp,
                process_id=process_id,
                hwnd=target_hwnd,
            )
            raise UIASecurityError(
                "Durable confirmation fingerprint mismatch — target element or parameters changed"
            )
        if outcome != ConsumeOutcome.CONSUMED:
            reason = f"Durable confirmation rejected: {outcome.value}"
            audit.log_auth_denied(
                action=norm_action,
                reason=reason,
                token_value=str(token_val),
                fingerprint=recomputed_fp,
                process_id=process_id,
                hwnd=target_hwnd,
            )
            return False, reason, str(token_val)

        audit.log_auth_granted(
            action=norm_action,
            token_value=str(token_val),
            fingerprint=recomputed_fp,
            process_id=process_id,
            hwnd=target_hwnd,
            plan_id=str(plan_id),
            step_id=str(step_id),
        )
        return True, None, str(token_val)

    def _is_confirmed(
        self,
        action: str,
        args: Dict[str, Any],
        metadata: Dict[str, Any],
    ) -> tuple[bool, Optional[str]]:
        """
        Validate durable confirmation binding without Path B boolean fallback.
        Note: Prefer execute() / _validate_durable_confirmation() which also
        re-resolves the target UIA element and recomputes its SHA-256 fingerprint.
        """
        meta = metadata or {}
        token_val = (
            args.get("confirmation_token")
            or meta.get("confirmation_token")
            or args.get("binding_id")
            or meta.get("binding_id")
        )
        if not token_val:
            return False, "Action requires durable confirmation_token / binding_id"
        plan_id = args.get("plan_id") or meta.get("plan_id")
        step_id = args.get("step_id") or meta.get("step_id")
        op_fp = args.get("operation_fingerprint") or meta.get("operation_fingerprint")
        if not (plan_id and step_id and op_fp):
            return False, "Durable confirmation binding missing plan_id, step_id, or operation_fingerprint"

        from core.durable_confirmation_store import (
            ConsumeOutcome,
            DurableConfirmationStore,
        )
        store = args.get("confirmation_store") or meta.get("confirmation_store") or DurableConfirmationStore()
        outcome = store.consume(
            binding_id=str(token_val),
            plan_id=str(plan_id),
            step_id=str(step_id),
            operation_fingerprint=str(op_fp),
        )
        if outcome == ConsumeOutcome.CONSUMED:
            return True, None
        return False, f"Durable confirmation rejected: {outcome.value}"
