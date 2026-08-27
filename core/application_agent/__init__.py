"""
core/application_agent/__init__.py
=====================================
NEMO Phase 18 -- Universal Desktop Agent

The UniversalDesktopAgent is NEMO's primary interface for accomplishing
arbitrary computer tasks given in natural language.

PRIMARY ABSTRACTION: THE GOAL (not the application).

Architecture:
  User Goal
    ↓
  UniversalDesktopAgent.run(goal)
    ↓
  GoalAnalysis (understand goal + capabilities needed)
    ↓
  CapabilityRegistry (discover available providers)
    ↓
  ApplicationTaskPlanner (plan steps)
    ↓
  TaskExecutor (ACT → OBSERVE → VERIFY → REPLAN loop)
    ↓
  ActionDispatcher → Adapters / ComputerController
    ↓
  Verification
    ↓
  TaskResult

The agent NEVER requires a specialized adapter to operate an application.
Specialized adapters (Word, PowerPoint, Excel) are OPTIMIZATIONS, not
prerequisites. Unknown applications are handled via the generic ComputerUse layer.

SECURITY:
  All dangerous actions go through AppPermissionGate + AgentController confirmation.
  Model-generated actions are treated as untrusted proposals requiring validation.
  No secrets in task state or logs.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from core.application_agent.application import ComputerCapability
from core.application_agent.planner import ApplicationTaskPlanner, GoalAnalysis, PlanRequest, analyze_goal
from core.application_agent.registry import CAPABILITY_REGISTRY, CapabilityRegistry
from core.application_agent.task import ApplicationTask, TaskState

log = logging.getLogger("orbit.application_agent")


# =============================================================================
# TaskResult
# =============================================================================

@dataclass
class TaskResult:
    """
    Result of a UniversalDesktopAgent.run() call.

    Attributes
    ----------
    success : bool
    goal : str
    task_id : str
    state : str
    message : str
    steps_total : int
    steps_completed : int
    steps_failed : int
    duration_s : float
    output_file : str or None
        Path to any file created/modified by the task.
    clarification_needed : str or None
        Non-empty if the agent stopped because it needs user input.
    context : dict
        Shared task context (no secrets).
    """
    success:             bool
    goal:                str
    task_id:             str              = ""
    state:               str              = ""
    message:             str              = ""
    steps_total:         int              = 0
    steps_completed:     int              = 0
    steps_failed:        int              = 0
    duration_s:          float            = 0.0
    output_file:         Optional[str]    = None
    clarification_needed: Optional[str]  = None
    context:             Dict[str, Any]   = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.success

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success":             self.success,
            "goal":                self.goal,
            "task_id":             self.task_id,
            "state":               self.state,
            "message":             self.message,
            "steps_total":         self.steps_total,
            "steps_completed":     self.steps_completed,
            "steps_failed":        self.steps_failed,
            "duration_s":          round(self.duration_s, 2),
            "output_file":         self.output_file,
            "clarification_needed": self.clarification_needed,
        }

    def __repr__(self) -> str:
        return (
            f"TaskResult(success={self.success}, "
            f"state={self.state!r}, "
            f"steps={self.steps_completed}/{self.steps_total})"
        )


# =============================================================================
# UniversalDesktopAgent
# =============================================================================

class UniversalDesktopAgent:
    """
    NEMO's Universal Desktop Agent.

    Accomplishes arbitrary natural language goals by:
      1. Analyzing the goal to identify required capabilities
      2. Discovering the best available provider
      3. Planning execution steps
      4. Executing with verification and recovery
      5. Returning a structured result

    The agent does NOT require specialized adapters for all applications.
    Unknown applications are handled via the generic ComputerUse layer.

    Parameters
    ----------
    registry : CapabilityRegistry, optional
        Capability-to-provider registry. Defaults to the module singleton.
    model_router : Any, optional
        Existing ModelRouter instance for AI content generation.
    config : dict, optional
        Configuration from config.json "application_agent" section.
    permission_gate : Any, optional
        AppPermissionGate for pre-action checks.
    state_tracker : Any, optional
        ApplicationStateTracker for runtime state.
    max_recovery_attempts : int
        Maximum recovery attempts per step (default 2).
    observe_after_action : bool
        Take screen observation after every action (default False -- lightweight mode).
    """

    def __init__(
        self,
        registry: Optional[CapabilityRegistry] = None,
        model_router: Optional[Any] = None,
        config: Optional[Dict[str, Any]] = None,
        permission_gate: Optional[Any] = None,
        state_tracker: Optional[Any] = None,
        max_recovery_attempts: int = 2,
        observe_after_action: bool = False,
    ) -> None:
        self._registry  = registry or CAPABILITY_REGISTRY
        self._router    = model_router
        self._config    = config or {}
        self._perm_gate = permission_gate
        self._state     = state_tracker
        self._max_rec   = max_recovery_attempts
        self._observe   = observe_after_action

        # Lazy planner / computer
        self._planner:  Optional[ApplicationTaskPlanner] = None
        self._computer: Optional[Any] = None

    # -------------------------------------------------------------------------
    # Primary API
    # -------------------------------------------------------------------------

    def run(
        self,
        goal: str,
        application_hint: Optional[str] = None,
        output_path: Optional[str] = None,
        on_confirm: Optional[Callable[[str, Dict], bool]] = None,
        on_progress: Optional[Callable] = None,
        use_ai_content: bool = True,
    ) -> TaskResult:
        """
        Execute an arbitrary natural language goal.

        Phase 19: Automatically detects cross-application workflows and
        delegates to run_workflow() when needed.
        """
        t0 = time.perf_counter()

        if not goal or not goal.strip():
            return TaskResult(
                success=False, goal=goal or "",
                message="Goal cannot be empty.",
                state="failed",
            )

        log.info("[AGENT] Goal: %r", goal[:100])

        # Phase 19: detect cross-app workflow
        try:
            from core.application_agent.workflow import detect_cross_app_workflow
            is_cross, detected_apps = detect_cross_app_workflow(goal)
            if is_cross and len(detected_apps) >= 2:
                log.info("[AGENT] Cross-app workflow detected: %s", detected_apps)
                return self.run_workflow(
                    goal=goal,
                    output_path=output_path,
                    on_confirm=on_confirm,
                    on_progress=on_progress,
                    use_ai_content=use_ai_content,
                )
        except Exception as wf_exc:
            log.debug("[AGENT] Workflow detection skipped: %s", wf_exc)

        try:
            # 1. Analyze goal
            analysis = analyze_goal(goal)

            # 2. Resolve provider (user hint > goal analysis > capability discovery)
            provider_info = None
            if application_hint:
                provider_info = self._registry.find(application_hint, auto_register_unknown=True)
            if not provider_info and analysis.preferred_app_hint:
                provider_info = self._registry.find(
                    analysis.preferred_app_hint, auto_register_unknown=True
                )
            if not provider_info and analysis.required_caps:
                provider_info = self._registry.best_provider_for(analysis.required_caps)

            provider_id = provider_info.application_id if provider_info else "generic"

            log.info(
                "[AGENT] Provider: %s (%s) | task_type: %s | caps: %d",
                provider_id,
                provider_info.display_name if provider_info else "generic",
                analysis.task_type,
                len(analysis.required_caps),
            )

            # 3. Plan
            planner = self._get_planner()
            request = PlanRequest(
                goal=goal,
                application_id=provider_id,
                application_info=provider_info,
                output_path=output_path,
                use_ai_content=use_ai_content,
                model_router=self._router,
                analysis=analysis,
            )
            task = planner.plan(request)

            # 4. Execute
            from core.application_agent.actions import ActionDispatcher
            from core.application_agent.executor import TaskExecutor

            dispatcher = ActionDispatcher(
                config=self._config,
                model_router=self._router,
            )
            computer = self._get_computer()

            executor = TaskExecutor(
                dispatcher=dispatcher,
                computer=computer,
                permission_gate=self._perm_gate,
                state_tracker=self._state,
                on_progress=on_progress,
                observe_after_action=self._observe,
                verify_all_steps=True,
            )

            summary = executor.execute(task, on_confirm=on_confirm)

            # 5. Build result
            duration = time.perf_counter() - t0
            output_file = task.context.get("file_path")
            clarification = task.context.get("clarification_needed")

            success = task.state in (TaskState.SUCCESS,) or (
                task.completed_steps > 0 and task.state != TaskState.FAILED
            )

            message = self._build_completion_message(task, output_file)

            return TaskResult(
                success=success,
                goal=goal,
                task_id=task.task_id,
                state=task.state.value,
                message=message,
                steps_total=task.total_steps,
                steps_completed=task.completed_steps,
                steps_failed=task.failed_steps,
                duration_s=duration,
                output_file=output_file,
                clarification_needed=clarification,
                context={
                    k: v for k, v in task.context.items()
                    if not k.startswith("_") and isinstance(v, (str, int, float, bool))
                },
            )

        except Exception as exc:
            log.error("[AGENT] Unhandled exception for goal %r: %s", goal[:50], exc, exc_info=True)
            return TaskResult(
                success=False,
                goal=goal,
                message=f"Internal error: {exc}",
                state="failed",
                duration_s=time.perf_counter() - t0,
            )

    def run_workflow(
        self,
        goal: str,
        output_path: Optional[str] = None,
        on_confirm: Optional[Callable[[str, Dict], bool]] = None,
        on_progress: Optional[Callable] = None,
        use_ai_content: bool = True,
    ) -> TaskResult:
        """
        Execute a cross-application workflow goal.

        Phase 19: Decomposes multi-app goals into sequenced sub-tasks,
        executes them in order, and threads shared context between steps.

        Examples
        --------
        "Research AI on the web, write a Word case study, then make a PowerPoint"
        "Analyze Excel sales data and create a PowerPoint summary"
        """
        t0 = time.perf_counter()
        log.info("[AGENT] Workflow mode: %r", goal[:100])

        try:
            from core.application_agent.workflow import WorkflowPlanner, WorkflowResult
            from core.application_agent.actions import ActionDispatcher
            from core.application_agent.executor import TaskExecutor

            wf_planner = WorkflowPlanner(registry=self._registry)
            wf_plan = wf_planner.plan(goal, use_ai_content=use_ai_content)

            dispatcher = ActionDispatcher(config=self._config, model_router=self._router)
            computer   = self._get_computer()
            executor   = TaskExecutor(
                dispatcher=dispatcher,
                computer=computer,
                permission_gate=self._perm_gate,
                state_tracker=self._state,
                on_progress=on_progress,
                observe_after_action=self._observe,
                verify_all_steps=True,
            )

            # Execute each step, threading shared context
            shared_ctx: Dict[str, Any] = {}
            step_results: List[Dict] = []
            all_output_files: List[str] = []
            steps_done = 0

            for step in wf_plan.steps:
                # Inject outputs from previous steps
                step_goal = step.goal

                # Plan the sub-goal as a single-app task
                sub_analysis = analyze_goal(step_goal)
                provider_info = None
                if step.application_id:
                    provider_info = self._registry.find(step.application_id, auto_register_unknown=True)
                if not provider_info and sub_analysis.preferred_app_hint:
                    provider_info = self._registry.find(
                        sub_analysis.preferred_app_hint, auto_register_unknown=True
                    )
                if not provider_info and sub_analysis.required_caps:
                    provider_info = self._registry.best_provider_for(sub_analysis.required_caps)

                provider_id = provider_info.application_id if provider_info else "generic"

                planner = self._get_planner()
                req = PlanRequest(
                    goal=step_goal,
                    application_id=provider_id,
                    application_info=provider_info,
                    output_path=output_path,
                    use_ai_content=use_ai_content,
                    model_router=self._router,
                    analysis=sub_analysis,
                )
                task = planner.plan(req)

                # Seed task context with shared context from previous steps
                task.context.update(shared_ctx)

                # Execute
                executor.execute(task, on_confirm=on_confirm)

                # Harvest outputs into shared context
                shared_ctx.update({
                    k: v for k, v in task.context.items()
                    if k in step.context_output_keys or k in (
                        "browser_content", "browser_summary",
                        "word_file_path", "pptx_file_path", "excel_file_path",
                        "generated_content", "document_content", "presentation_content",
                        "file_path",
                    )
                })

                if task.context.get("file_path"):
                    all_output_files.append(task.context["file_path"])

                steps_done += 1
                step_results.append({
                    "step": step.step_index,
                    "goal": step_goal[:60],
                    "provider": provider_id,
                    "success": task.state in (TaskState.SUCCESS,) or task.completed_steps > 0,
                    "steps_done": task.completed_steps,
                })

            duration = time.perf_counter() - t0
            success = all(r["success"] for r in step_results)
            output_file = all_output_files[-1] if all_output_files else None

            return TaskResult(
                success=success,
                goal=goal,
                task_id=f"workflow_{int(t0)}",
                state="success" if success else "partial",
                message=(
                    f"Workflow complete: {steps_done}/{wf_plan.total_steps} steps. "
                    f"Files: {', '.join(all_output_files) or 'none'}"
                ),
                steps_total=wf_plan.total_steps,
                steps_completed=steps_done,
                steps_failed=wf_plan.total_steps - steps_done,
                duration_s=duration,
                output_file=output_file,
                context={
                    k: str(v) for k, v in shared_ctx.items()
                    if isinstance(v, (str, int, float, bool))
                },
            )

        except Exception as exc:
            log.error("[AGENT] Workflow error: %s", exc, exc_info=True)
            return TaskResult(
                success=False,
                goal=goal,
                message=f"Workflow error: {exc}",
                state="failed",
                duration_s=time.perf_counter() - t0,
            )

    # -------------------------------------------------------------------------
    # Introspection
    # -------------------------------------------------------------------------

    def analyze(self, goal: str) -> GoalAnalysis:
        """Analyze a goal without executing it. Useful for debugging and testing."""
        return analyze_goal(goal)

    def capabilities_for(self, goal: str) -> List[ComputerCapability]:
        """Return the capabilities NEMO would need to execute this goal."""
        analysis = analyze_goal(goal)
        return list(analysis.required_caps)

    def provider_for(self, goal: str) -> Optional[Any]:
        """Return the ApplicationInfo of the provider NEMO would select."""
        analysis = analyze_goal(goal)
        if analysis.preferred_app_hint:
            info = self._registry.find(analysis.preferred_app_hint)
            if info:
                return info
        if analysis.required_caps:
            return self._registry.best_provider_for(analysis.required_caps)
        return None

    def is_cross_app_workflow(self, goal: str) -> bool:
        """Return True if the goal requires multiple applications."""
        from core.application_agent.workflow import detect_cross_app_workflow
        is_cross, _ = detect_cross_app_workflow(goal)
        return is_cross

    def list_capabilities(self) -> List[str]:
        """Return all capabilities available in the registry."""
        return [c.value for c in self._registry.list_capabilities()]

    def list_providers(self) -> List[Dict]:
        """Return all registered providers as dicts."""
        return [p.to_dict() for p in self._registry.list_all()]

    def availability_report(self) -> Dict[str, Any]:
        """Return what's available on this system."""
        computer = self._get_computer()
        report: Dict[str, Any] = {
            "registry_apps":   len(self._registry),
            "computer_use":    computer.availability_report() if computer else {},
            "model_router":    self._router is not None,
            "permission_gate": self._perm_gate is not None,
            "state_tracker":   self._state is not None,
        }
        # Phase 19: accessibility + browser
        try:
            from core.computer_use.accessibility import AccessibilityController
            acc = AccessibilityController()
            report["accessibility"] = acc.availability_report()
        except Exception:
            report["accessibility"] = {"available": False}
        try:
            from core.computer_use.browser import BrowserController
            br = BrowserController()
            report["browser"] = br.availability_report()
        except Exception:
            report["browser"] = {"available": False}
        # Phase 19B: dynamic discovery registry
        try:
            from core.application_discovery import APP_REGISTRY
            stats = APP_REGISTRY.stats()
            report["dynamic_discovery"] = {
                "available": True,
                "total_discovered": stats["total"],
                "available_apps": stats["available"],
                "unknown_apps": stats["unknown"],
            }
        except Exception:
            report["dynamic_discovery"] = {"available": False}
        return report

    # -------------------------------------------------------------------------
    # Phase 19B: Application Discovery Integration
    # -------------------------------------------------------------------------

    def resolve_application(self, name: str) -> Optional[Any]:
        """
        Resolve an application name to an ApplicationRecord via DynamicAppRegistry.

        Flow:
          1. Check CapabilityRegistry (fast)
          2. Check DynamicAppRegistry (loaded from cache, fast)
          3. Targeted refresh if not found (moderate, < 5s)
          4. Return None if genuinely unavailable

        Returns ApplicationRecord or None.
        Does NOT launch anything — resolve only.
        """
        # 1. Already in CapabilityRegistry?
        known = self._registry.find(name, auto_register_unknown=False)
        if known:
            # Try to get richer record from DynamicAppRegistry
            try:
                from core.application_discovery import APP_REGISTRY
                rich = APP_REGISTRY.find_by_name(name)
                if rich:
                    return rich
            except Exception:
                pass
            return known  # Return ApplicationInfo as fallback

        # 2. DynamicAppRegistry lookup (cache, fast)
        try:
            from core.application_discovery import APP_DISCOVERY
            record = APP_DISCOVERY.find_or_refresh(name)
            if record:
                # Also register in CapabilityRegistry for planner access
                try:
                    from core.application_discovery.synchronizer import AppDiscoverySynchronizer
                    sync = AppDiscoverySynchronizer(
                        dynamic_registry=None,
                        capability_registry=self._registry,
                    )
                    from core.application_discovery import APP_REGISTRY
                    sync._register_in_capability_registry(self._registry, record)
                except Exception as e:
                    log.debug("[AGENT] Could not sync record to CapabilityRegistry: %s", e)
                return record
        except Exception as exc:
            log.debug("[AGENT] resolve_application failed for %r: %s", name, exc)

        return None

    def startup_discovery_sync(self) -> dict:
        """
        Fast startup sync of application discovery (cache-only, no OS scan).

        Should be called once at startup. Safe to call multiple times.
        Never blocks for more than ~200ms.
        """
        try:
            from core.application_discovery import APP_DISCOVERY
            result = APP_DISCOVERY.startup_sync()
            # Also run legacy enrichment
            try:
                from core.application_agent.discovery import enrich_registry_from_discovery
                enrich_registry_from_discovery(self._registry)
            except Exception:
                pass
            return result
        except Exception as exc:
            log.debug("[AGENT] startup_discovery_sync failed: %s", exc)
            return {"status": "error", "error": str(exc)}

    def refresh_app_discovery(self) -> dict:
        """
        Trigger a full application discovery refresh.

        Scans all Windows sources (registry, Start Menu, UWP, PATH).
        Syncs results into CapabilityRegistry.
        May take 10-30 seconds. Consider calling in a background thread.
        """
        try:
            from core.application_discovery import APP_DISCOVERY
            result = APP_DISCOVERY.refresh()
            # Re-enrich CapabilityRegistry after full scan
            try:
                from core.application_discovery import APP_REGISTRY
                from core.application_discovery.synchronizer import AppDiscoverySynchronizer
                sync = AppDiscoverySynchronizer(
                    dynamic_registry=APP_REGISTRY,
                    capability_registry=self._registry,
                )
                sync._sync_to_capability_registry(APP_REGISTRY)
            except Exception as e:
                log.debug("[AGENT] Post-refresh sync failed: %s", e)
            return result
        except Exception as exc:
            log.debug("[AGENT] refresh_app_discovery failed: %s", exc)
            return {"status": "error", "error": str(exc)}


    # -------------------------------------------------------------------------
    # Private helpers
    # -------------------------------------------------------------------------

    def _get_planner(self) -> ApplicationTaskPlanner:
        if self._planner is None:
            self._planner = ApplicationTaskPlanner(
                registry=self._registry,
                model_router=self._router,
                max_recovery_attempts=self._max_rec,
            )
        return self._planner

    def _get_computer(self) -> Optional[Any]:
        if self._computer is None:
            try:
                from core.computer_use.controller import ComputerController
                self._computer = ComputerController(
                    max_recovery_attempts=self._max_rec
                )
            except Exception as exc:
                log.warning("[AGENT] ComputerController init failed: %s", exc)
        return self._computer

    def _build_completion_message(
        self,
        task: ApplicationTask,
        output_file: Optional[str],
    ) -> str:
        """Build a natural language completion message for the user."""
        state = task.state

        if state == TaskState.SUCCESS:
            msg = f"Task completed successfully: {task.goal[:80]!r}"
            if output_file:
                msg += f"\nFile saved to: {output_file}"
            return msg

        if state == TaskState.FAILED:
            failed = [s for s in task.steps if s.status.value == "failed"]
            reasons = [f.error for f in failed[:3] if f.error]
            msg = f"Task failed: {task.goal[:80]!r}"
            if reasons:
                msg += f"\nReasons: {'; '.join(reasons)}"
            return msg

        if task.completed_steps > 0:
            return (
                f"Task partially completed ({task.completed_steps}/{task.total_steps} steps). "
                f"Goal: {task.goal[:80]!r}"
            )

        return f"Task {state.value}: {task.goal[:80]!r}"

    def __repr__(self) -> str:
        return (
            f"<UniversalDesktopAgent "
            f"providers={len(self._registry)} "
            f"ai={'yes' if self._router else 'no'}>"
        )



# =============================================================================
# Module-level singleton
# =============================================================================
_AGENT: Optional[UniversalDesktopAgent] = None


def get_agent(
    model_router: Optional[Any] = None,
    config: Optional[Dict[str, Any]] = None,
) -> UniversalDesktopAgent:
    """
    Get or create the module-level UniversalDesktopAgent singleton.

    Parameters
    ----------
    model_router : Any, optional
        Existing ModelRouter (injected at startup via main.py wiring).
    config : dict, optional
        Configuration from config.json.
    """
    global _AGENT
    if _AGENT is None:
        _AGENT = UniversalDesktopAgent(
            model_router=model_router,
            config=config or {},
        )
    return _AGENT


__all__ = [
    "UniversalDesktopAgent",
    "TaskResult",
    "get_agent",
    "ComputerCapability",
    "CAPABILITY_REGISTRY",
    "CapabilityRegistry",
    # Phase 19
    "WorkflowPlanner",
    "WorkflowPlan",
    "WorkflowResult",
    # Phase 19B — Application Discovery
    "resolve_application",
    "startup_discovery_sync",
    "refresh_app_discovery",
]
