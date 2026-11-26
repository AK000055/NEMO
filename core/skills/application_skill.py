"""
core/skills/application_skill.py
===================================
NEMO Phase 18 -- Application Agent Skill

Integrates the UniversalDesktopAgent into NEMO's Skill System.

Handles intents:
  - application.task    : arbitrary computer goal ("do X in Y")
  - application.create  : create document/presentation/spreadsheet
  - application.open    : open a file in an application
  - application.status  : query active task status
  - application.cancel  : cancel an active task

Routes through existing AgentController pipeline:
  User → AgentController → IntentRouter → CognitiveStrategyEngine →
  Confirmation → DecisionRouter → ModelRouter → ApplicationAgentSkill →
  UniversalDesktopAgent → TaskExecutor → Result

Does NOT create a parallel routing pipeline.
Voice is handled by the existing voice pipeline (text in → text out).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, FrozenSet, Optional

from core.skills.base import (
    Skill,
    SkillCapability,
    SkillContext,
    SkillPriorityGroup,
    SkillRequest,
    SkillResponse,
)

log = logging.getLogger("orbit.skills.application")


class ApplicationAgentSkill(Skill):
    """
    Universal Desktop Agent integration skill.

    Routes application-level goals to the UniversalDesktopAgent.
    The agent determines the target application, capabilities needed,
    and generates the execution plan dynamically.

    This skill does NOT hardcode specific applications.
    It delegates ALL routing decisions to the UniversalDesktopAgent.
    """

    name           = "application_agent"
    description    = "Universal desktop agent: accomplish computer tasks via natural language"
    version        = "1.0.0"
    priority       = 55
    priority_group = SkillPriorityGroup.BUILTIN

    supported_intents = [
        "application.task",
        "application.create",
        "application.open",
        "application.edit",
        "application.save",
        "application.status",
        "application.cancel",
        "automation.workflow",   # Also handles generic automation
    ]

    capabilities: FrozenSet[SkillCapability] = frozenset({
        SkillCapability.AUTOMATION,
        SkillCapability.SYSTEM,
    })

    def __init__(self) -> None:
        super().__init__()
        self._agent: Optional[Any] = None

    # -------------------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------------------

    def initialize(self) -> None:
        """Lazy agent initialization — deferred until first use."""
        log.info("[APPLICATION_SKILL] Initialized (agent lazy-loaded on first use)")

    def shutdown(self) -> None:
        if self._agent:
            try:
                computer = getattr(self._agent, "_computer", None)
                if computer:
                    pass  # ComputerController has no explicit shutdown needed
            except Exception:
                pass

    def health_check(self) -> bool:
        try:
            from core.application_agent import UniversalDesktopAgent  # noqa: F401
            return True
        except ImportError:
            return False

    # -------------------------------------------------------------------------
    # Routing
    # -------------------------------------------------------------------------

    def can_handle(self, request: SkillRequest) -> bool:
        """
        Handle application.* and automation.workflow intents.

        Also handles ambiguous requests that mention application keywords
        when the intent is desktop.* and the text implies multi-step work.
        """
        if self._intent_matches(request):
            return True

        # Also intercept desktop.* intents that look like multi-step tasks
        intent = request.intent or ""
        text   = request.text.lower()
        if intent.startswith("desktop.") and any(
            kw in text
            for kw in ["create", "write", "make", "draft", "compose", "presentation",
                       "spreadsheet", "report", "case study", "analyze", "build"]
        ):
            return True

        return False

    # -------------------------------------------------------------------------
    # Execution
    # -------------------------------------------------------------------------

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        t0 = time.perf_counter()
        es = getattr(context, "emergency_stop", None) if context else None
        if es is not None and (es.is_active() if hasattr(es, "is_active") else bool(es.is_set())):
            from core.cancellation import StoppedError
            raise StoppedError("EmergencyStop active — application skill execution blocked")

        token = getattr(request, "cancellation_token", None) or getattr(context, "cancellation_token", None)
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            return SkillResponse(
                success=False,
                message=f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                data={"status": "cancelled", "reason": getattr(token, "reason", "")},
                skill_name=self.name,
                latency_s=time.perf_counter() - t0,
            )
        intent = request.intent or "application.task"

        # Status / cancel queries
        if intent == "application.status":
            return self._handle_status(request, context, t0)
        if intent == "application.cancel":
            return self._handle_cancel(request, context, t0)

        # All other intents: run the goal
        return self._handle_run_goal(request, context, t0)

    # -------------------------------------------------------------------------
    # Handlers
    # -------------------------------------------------------------------------

    def _handle_run_goal(
        self,
        request: SkillRequest,
        context: SkillContext,
        t0: float,
    ) -> SkillResponse:
        """Run an arbitrary goal via the UniversalDesktopAgent."""
        goal = request.text.strip()
        if not goal:
            return SkillResponse(
                success=False,
                message="No goal specified. Please describe what you'd like to accomplish.",
                skill_name=self.name,
                latency_s=time.perf_counter() - t0,
            )

        agent = self._get_agent(context)

        # M1.6: Fail closed when no real confirmation handler is provided
        meta = getattr(request, "metadata", None) or {}
        on_confirm = meta.get("confirmation_fn") if isinstance(meta, dict) else None

        try:
            result = agent.run(
                goal=goal,
                on_confirm=on_confirm,
                use_ai_content=True,
            )

            if result.clarification_needed:
                return SkillResponse(
                    success=False,
                    message=result.clarification_needed,
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t0,
                    data={"state": "waiting_for_clarification", "goal": goal},
                )

            return SkillResponse(
                success=result.success,
                message=result.message,
                skill_name=self.name,
                latency_s=time.perf_counter() - t0,
                data=result.to_dict(),
            )

        except Exception as exc:
            log.error("[APPLICATION_SKILL] Exception: %s", exc, exc_info=True)
            return SkillResponse(
                success=False,
                message=f"Application agent error: {exc}",
                skill_name=self.name,
                latency_s=time.perf_counter() - t0,
            )

    def _handle_status(
        self,
        request: SkillRequest,
        context: SkillContext,
        t0: float,
    ) -> SkillResponse:
        agent = self._get_agent(context)
        state_tracker = getattr(agent, "_state", None)
        if state_tracker:
            snapshot = state_tracker.snapshot()
            task = snapshot.get("active_task")
            if task:
                return SkillResponse(
                    success=True,
                    message=f"Active task: {task.get('goal', '?')!r} — "
                            f"{task.get('state', '?')} "
                            f"({task.get('progress_pct', 0)}%)",
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t0,
                    data=snapshot,
                )
        return SkillResponse(
            success=True,
            message="No active task.",
            skill_name=self.name,
            latency_s=time.perf_counter() - t0,
        )

    def _handle_cancel(
        self,
        request: SkillRequest,
        context: SkillContext,
        t0: float,
    ) -> SkillResponse:
        agent = self._get_agent(context)
        state_tracker = getattr(agent, "_state", None)
        if state_tracker and state_tracker.has_active_task:
            task = state_tracker.active_task
            if task:
                task.mark_cancelled()
                return SkillResponse(
                    success=True,
                    message=f"Task {task.task_id!r} cancelled.",
                    skill_name=self.name,
                    latency_s=time.perf_counter() - t0,
                )
        return SkillResponse(
            success=True,
            message="No active task to cancel.",
            skill_name=self.name,
            latency_s=time.perf_counter() - t0,
        )

    # -------------------------------------------------------------------------
    # Agent initialization
    # -------------------------------------------------------------------------

    def _get_agent(self, context: SkillContext) -> Any:
        if self._agent is None:
            from core.application_agent import UniversalDesktopAgent, get_agent
            from core.application_agent.permissions import AppPermissionGate
            from core.application_agent.state import ApplicationStateTracker

            # Get ModelRouter from skill context if available
            model_router = None
            if context and hasattr(context, "runtime") and context.runtime:
                model_router = getattr(context.runtime, "model_router", None)
                if model_router is None:
                    model_router = getattr(context.runtime, "_model_router", None)

            # Get config
            config = {}
            if context and hasattr(context, "configuration") and context.configuration:
                cfg = context.configuration
                config = cfg.get("application_agent", {}) if hasattr(cfg, "get") else {}

            state_tracker = ApplicationStateTracker()
            perm_gate     = AppPermissionGate()

            self._agent = UniversalDesktopAgent(
                model_router=model_router,
                config=config,
                permission_gate=perm_gate,
                state_tracker=state_tracker,
            )
            log.info("[APPLICATION_SKILL] UniversalDesktopAgent initialized")

        return self._agent

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m.update({
            "module":         "core.application_agent",
            "primary_class":  "UniversalDesktopAgent",
            "specializations": ["word", "powerpoint", "excel"],
            "generic_fallback": "ComputerController (any app via GUI/vision)",
        })
        return m
