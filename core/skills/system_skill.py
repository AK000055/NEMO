"""
core/skills/system_skill.py
============================
SystemSkill — handles system.control and desktop.* intents.
Wraps modules.system_control directly via native action handlers.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet, Optional
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


class SystemSkill(Skill):
    """Handles OS power controls and desktop application management natively."""
    name               = "system"
    description        = "Shutdown, restart, brightness, volume, open/close apps"
    version            = "1.0.0"
    priority           = 65
    priority_group     = SkillPriorityGroup.SYSTEM   # OS-level -> SYSTEM group
    supported_intents  = [
        "system.control", "desktop.open", "desktop.close", "desktop.settings",
    ]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.SYSTEM})

    def __init__(self, system_service: Optional[Any] = None) -> None:
        super().__init__()
        self.system_service = system_service

    def _get_service(self) -> Any:
        if self.system_service is not None:
            return self.system_service
        import modules.system_control as sc
        return sc

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        t_start = time.perf_counter()
        es = getattr(context, "emergency_stop", None) if context else None
        if es is not None and (es.is_active() if hasattr(es, "is_active") else bool(es.is_set())):
            from core.cancellation import StoppedError
            raise StoppedError("EmergencyStop active — system skill execution blocked")

        action = request.action
        args = request.action_args

        # Native execution path: structured action or args provided
        if action is not None or args is not None:
            return self._execute_native(
                action=action or "",
                args=args or {},
                request=request,
                context=context,
                t_start=t_start,
            )

        # Fail closed instead of silently falling back to runtime.run()
        return SkillResponse(
            success=False,
            message=(
                f"Action '{request.action}' is not supported by "
                f"{self.__class__.__name__}. Please rephrase your request."
            ),
            data={"status": "error", "error_code": "UNSUPPORTED_ACTION"},
            skill_name=self.name,
            latency_s=time.perf_counter() - t_start,
        )

    def _execute_native(
        self,
        action: str,
        args: Dict[str, Any],
        request: SkillRequest,
        context: SkillContext,
        t_start: float,
    ) -> SkillResponse:
        token = getattr(request, "cancellation_token", None) or getattr(context, "cancellation_token", None)
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                data       = {"status": "cancelled", "reason": getattr(token, "reason", "")},
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )

        svc = self._get_service()
        norm_action = (action or "").strip().lower()

        # Action inference from intent if not explicitly set
        if not norm_action:
            if request.intent == "desktop.open":
                norm_action = "open_application"
            elif request.intent == "desktop.settings":
                norm_action = "open_application"
                if "app_name" not in args:
                    args = dict(args)
                    args["app_name"] = "settings"

        try:
            if norm_action in ("open_application", "launch_app", "open_app"):
                app_name = (
                    args.get("app_name")
                    or args.get("app")
                    or args.get("name")
                    or args.get("application")
                    or request.text
                )
                if not app_name or not str(app_name).strip():
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] open_application requires 'app_name'.",
                        data       = {"status": "error", "error": "Missing required argument 'app_name'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = svc.open_application(app_name)
                return self._build_response(res, t_start)

            elif norm_action in ("shutdown",):
                delay_s = int(args.get("delay_s") or args.get("delay") or 60)
                res = svc.shutdown(delay_s=delay_s)
                return self._build_response(res, t_start)

            elif norm_action in ("restart",):
                delay_s = int(args.get("delay_s") or args.get("delay") or 60)
                res = svc.restart(delay_s=delay_s)
                return self._build_response(res, t_start)

            elif norm_action in ("sleep",):
                res = svc.sleep()
                return self._build_response(res, t_start)

            elif norm_action in ("cancel_shutdown",):
                res = svc.cancel_shutdown()
                return self._build_response(res, t_start)

            elif norm_action in ("get_running_processes", "processes", "list_processes"):
                limit = int(args.get("limit") or 10)
                res = svc.get_running_processes(limit=limit)
                return self._build_response(res, t_start)

            elif norm_action in ("open_folder",):
                path = args.get("path")
                if not path:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] open_folder requires 'path'.",
                        data       = {"status": "error", "error": "Missing required argument 'path'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = svc.open_folder(path)
                return self._build_response(res, t_start)

            else:
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Unknown system action: {action!r}",
                    data       = {"status": "error", "error": f"Unknown action: {action}"},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

        except Exception as exc:
            from core.cancellation import CancelledError
            if isinstance(exc, CancelledError):
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Operation cancelled: {exc}",
                    data       = {"status": "cancelled", "reason": str(exc)},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] Action '{action}' failed: {exc}",
                data       = {"status": "error", "error": str(exc)},
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        finally:
            if token is not None and getattr(token, "is_cancelled", lambda: False)():
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                    data       = {"status": "cancelled", "reason": getattr(token, "reason", "")},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

    def _build_response(self, res: Any, t_start: float) -> SkillResponse:
        if isinstance(res, dict):
            status = res.get("status", "success")
            success = status in ("success", "partial")
            return SkillResponse(
                success    = success,
                message    = res.get("message", "Done." if success else "Failed."),
                data       = res,
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        return SkillResponse(
            success    = True,
            message    = str(res),
            data       = {"result": res, "status": "success"},
            skill_name = self.name,
            latency_s  = time.perf_counter() - t_start,
        )

    def health_check(self) -> bool:
        try:
            import modules.system_control  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.system_control"
        m["actions"] = [
            "open_application", "shutdown", "restart",
            "sleep", "cancel_shutdown", "get_running_processes",
        ]
        return m
