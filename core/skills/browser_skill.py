"""
core/skills/browser_skill.py
============================
BrowserSkill — handles browser.* intents.
Wraps modules.browser_automation directly via native action handlers.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet, Optional
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


class BrowserSkill(Skill):
    """Handles all browser-related user requests natively via BrowserAutomation."""
    name               = "browser"
    description        = "Open browser, search the web, open URLs, search YouTube"
    version            = "1.0.0"
    priority           = 70
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = ["browser.search", "browser.open", "browser.*"]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.BROWSER, SkillCapability.NETWORK})

    def __init__(self, browser_service: Optional[Any] = None) -> None:
        super().__init__()
        self.browser_service = browser_service
        self._browser: Optional[Any] = None

    def _get_browser(self, context: SkillContext) -> Any:
        if self.browser_service is not None:
            return self.browser_service
        if context and hasattr(context, "configuration") and isinstance(context.configuration, dict):
            if "browser_service" in context.configuration:
                return context.configuration["browser_service"]
        if context and hasattr(context, "runtime") and context.runtime:
            engine = getattr(context.runtime, "engine", None)
            if engine is not None and hasattr(engine, "_browser_instance") and engine._browser_instance is not None:
                return engine._browser_instance
        if self._browser is None:
            from modules.browser_automation import BrowserAutomation
            self._browser = BrowserAutomation(headless=False)
            if context and hasattr(context, "runtime") and context.runtime:
                engine = getattr(context.runtime, "engine", None)
                if engine is not None and hasattr(engine, "_browser_instance") and engine._browser_instance is None:
                    engine._browser_instance = self._browser
        return self._browser

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        t_start = time.perf_counter()
        es = getattr(context, "emergency_stop", None) if context else None
        if es is not None and (es.is_active() if hasattr(es, "is_active") else bool(es.is_set())):
            from core.cancellation import StoppedError
            raise StoppedError("EmergencyStop active — browser skill execution blocked")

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

        norm_action = (action or "").strip().lower()

        # Action inference from intent if not explicitly set
        if not norm_action:
            if request.intent == "browser.search":
                norm_action = "google_search"
            elif request.intent == "browser.open":
                norm_action = "open_website"

        browser = self._get_browser(context)

        try:
            if norm_action in ("open_website", "navigate", "open_url", "open"):
                url = args.get("url") or args.get("website") or args.get("target") or request.text
                if not url or not str(url).strip():
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] open_website requires 'url'.",
                        data       = {"status": "error", "error": "Missing required argument 'url'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = browser.open_website(url)
                return self._build_response(res, t_start)

            elif norm_action in ("google_search", "search"):
                query = args.get("query") or args.get("q") or args.get("search_query") or args.get("text") or request.text
                if not query or not str(query).strip():
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] google_search requires 'query'.",
                        data       = {"status": "error", "error": "Missing required argument 'query'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = browser.google_search(query)
                return self._build_response(res, t_start)

            elif norm_action in ("youtube_search", "youtube"):
                query = args.get("query") or args.get("q") or args.get("search_query") or args.get("text") or request.text
                if not query or not str(query).strip():
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] youtube_search requires 'query'.",
                        data       = {"status": "error", "error": "Missing required argument 'query'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = browser.youtube_search(query)
                return self._build_response(res, t_start)

            elif norm_action in ("open_chatgpt", "chatgpt"):
                res = browser.open_chatgpt()
                return self._build_response(res, t_start)

            elif norm_action in ("open_gmail", "gmail"):
                res = browser.open_gmail()
                return self._build_response(res, t_start)

            elif norm_action in ("new_tab",):
                url = args.get("url")
                res = browser.new_tab(url=url)
                return self._build_response(res, t_start)

            elif norm_action in ("close_tab",):
                res = browser.close_tab()
                return self._build_response(res, t_start)

            elif norm_action in ("close_browser", "quit"):
                res = browser.close_browser()
                return self._build_response(res, t_start)

            elif norm_action in ("status",):
                res = browser.status()
                return self._build_response(res, t_start)

            else:
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Unknown browser action: {action!r}",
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
            import modules.browser_automation  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.browser_automation"
        m["actions"] = [
            "google_search", "youtube_search", "open_website",
            "open_chatgpt", "open_gmail", "new_tab", "close_tab", "close_browser",
        ]
        return m
