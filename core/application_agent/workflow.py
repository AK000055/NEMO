"""
core/application_agent/workflow.py
=====================================
NEMO Phase 19 -- Cross-Application Workflow Planner

Detects and decomposes multi-application goals into a sequenced
list of ApplicationTask objects that share a common context.

Examples of cross-app goals:
  "Research AI on the web, summarize it, create a Word case study,
   then create a PowerPoint from the case study."

  "Take the Excel sales data, analyze it, create charts,
   then put the findings into PowerPoint."

The WorkflowPlanner does NOT hardcode known combinations.
It dynamically detects which applications/capabilities are needed,
sequences them, and wires the shared context (output of step N
becomes input of step N+1).

Architecture:
  Goal → detect cross-app? → yes → decompose into sub-goals
       → plan each sub-goal via ApplicationTaskPlanner
       → execute sequentially via TaskExecutor
       → shared context threaded through all steps

Security: Same PermissionGate, ModelRouter authority, confirmation
gates as single-app tasks. No bypass.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.application_agent.workflow")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class WorkflowStep:
    """One step in a cross-application workflow."""
    step_index: int
    goal: str                       # Sub-goal for this step
    application_id: str = ""        # Preferred application (empty = auto-discover)
    capability_hints: List[str] = field(default_factory=list)
    depends_on: List[int] = field(default_factory=list)   # Step indices this step needs
    context_input_keys: List[str] = field(default_factory=list)   # Keys to read from shared ctx
    context_output_keys: List[str] = field(default_factory=list)  # Keys to write to shared ctx
    use_ai_content: bool = True


@dataclass
class WorkflowPlan:
    """A sequenced plan for a cross-application task."""
    goal: str
    steps: List[WorkflowStep] = field(default_factory=list)
    shared_context: Dict[str, Any] = field(default_factory=dict)
    is_cross_app: bool = False
    detected_apps: List[str] = field(default_factory=list)

    @property
    def total_steps(self) -> int:
        return len(self.steps)


@dataclass
class WorkflowResult:
    """Result of executing a cross-application workflow."""
    success: bool
    goal: str
    steps_completed: int = 0
    steps_total: int = 0
    step_results: List[Dict[str, Any]] = field(default_factory=list)
    shared_context: Dict[str, Any] = field(default_factory=dict)
    output_files: List[str] = field(default_factory=list)
    message: str = ""
    duration_s: float = 0.0

    @classmethod
    def ok(cls, goal: str, **kwargs) -> "WorkflowResult":
        return cls(success=True, goal=goal, **kwargs)

    @classmethod
    def fail(cls, goal: str, message: str) -> "WorkflowResult":
        return cls(success=False, goal=goal, message=message)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "goal": self.goal,
            "steps_completed": self.steps_completed,
            "steps_total": self.steps_total,
            "output_files": self.output_files,
            "message": self.message,
            "duration_s": round(self.duration_s, 2),
        }


# ---------------------------------------------------------------------------
# Cross-app detection signals
# ---------------------------------------------------------------------------

# Connector words that imply sequential multi-app action
_CONNECTORS = [
    r"\bthen\b", r"\bafter\s+that\b", r"\bafterwards\b", r"\bnext\b",
    r"\bfollowed\s+by\b", r"\band\s+then\b", r"\balso\s+create\b",
    r"\bput\s+(?:it|that|the\s+\w+)\s+(?:into|in)\b",
    r"\buse\s+(?:it|that|the\s+\w+)\s+(?:to|for)\b",
    r"\btransfer\b", r"\bcopy\s+(?:to|into)\b",
    r"\bconvert\s+(?:to|into)\b",
]

# App/capability keywords
_APP_SIGNALS: Dict[str, List[str]] = {
    "browser":    ["web", "browser", "search", "chrome", "firefox", "internet", "google", "bing"],
    "word":       ["word", "document", "doc", "case study", "report", "letter", "essay", "write"],
    "powerpoint": ["powerpoint", "presentation", "ppt", "slides", "slide deck"],
    "excel":      ["excel", "spreadsheet", "xlsx", "workbook", "data", "chart", "table"],
    "vscode":     ["vscode", "code", "vs code", "script", "program"],
    "spotify":    ["spotify", "music", "playlist", "song"],
    "notepad":    ["notepad", "text file", ".txt"],
}


def detect_cross_app_workflow(goal: str) -> Tuple[bool, List[str]]:
    """
    Detect if a goal requires multiple applications.

    Returns: (is_cross_app, detected_apps)
    """
    g = goal.lower()

    # Count distinct app mentions
    detected: List[str] = []
    for app, signals in _APP_SIGNALS.items():
        if any(sig in g for sig in signals):
            detected.append(app)

    # Multiple apps detected → likely cross-app
    # OR connector words present with any app
    has_connector = any(re.search(pat, g) for pat in _CONNECTORS)

    is_cross = (len(detected) >= 2) or (len(detected) >= 1 and has_connector)
    return is_cross, detected


# ---------------------------------------------------------------------------
# WorkflowPlanner
# ---------------------------------------------------------------------------

class WorkflowPlanner:
    """
    Decomposes a cross-application goal into a WorkflowPlan.

    Does NOT hardcode specific app sequences.
    Dynamically determines which apps/capabilities are needed and
    in what order, based on goal analysis.
    """

    def __init__(self, registry: Optional[Any] = None) -> None:
        self._registry = registry

    def plan(self, goal: str, use_ai_content: bool = True) -> WorkflowPlan:
        """
        Decompose a goal into a WorkflowPlan.

        If the goal is single-app, returns a WorkflowPlan with one step.
        If multi-app, returns sequenced steps with context threading.
        """
        is_cross, detected_apps = detect_cross_app_workflow(goal)

        plan = WorkflowPlan(
            goal=goal,
            is_cross_app=is_cross,
            detected_apps=detected_apps,
        )

        if not is_cross:
            # Single-app: one workflow step
            app = detected_apps[0] if detected_apps else ""
            plan.steps.append(WorkflowStep(
                step_index=0,
                goal=goal,
                application_id=app,
                use_ai_content=use_ai_content,
            ))
            return plan

        # Multi-app: decompose into ordered sub-goals
        sub_goals = self._decompose(goal, detected_apps)
        for i, (sub_goal, app_id, ctx_in, ctx_out) in enumerate(sub_goals):
            plan.steps.append(WorkflowStep(
                step_index=i,
                goal=sub_goal,
                application_id=app_id,
                depends_on=list(range(i)) if i > 0 else [],
                context_input_keys=ctx_in,
                context_output_keys=ctx_out,
                use_ai_content=use_ai_content,
            ))

        return plan

    def replan(
        self,
        goal: str,
        failed_step_label: str,
        failure_reason: str,
        current_context: Optional[Dict[str, Any]] = None,
    ) -> "WorkflowPlan":
        """
        Generate a revised WorkflowPlan after a step failure.

        The replan strategy:
        1. Re-detect which apps/capabilities are still needed for the goal.
        2. Skip the failed step's application if it caused a launch failure.
        3. Preserve context already accumulated.
        4. Return a new plan with the remaining work.

        Parameters
        ----------
        goal : str
            The original top-level goal.
        failed_step_label : str
            Label of the step that failed.
        failure_reason : str
            Why the step failed (used to decide whether to skip that app).
        current_context : dict, optional
            Accumulated context so far (kept for next steps).

        Returns
        -------
        WorkflowPlan
            Revised plan. May have fewer steps if some work was already done.
        """
        ctx = current_context or {}
        is_cross, detected_apps = detect_cross_app_workflow(goal)
        reason_lower = failure_reason.lower()

        # If the failure was a launch failure, skip that app
        failed_app = None
        if any(kw in reason_lower for kw in ["launch", "not found", "not installed"]):
            label_lower = failed_step_label.lower()
            for app in list(detected_apps):
                if app in label_lower:
                    failed_app = app
                    break

        if failed_app:
            detected_apps = [a for a in detected_apps if a != failed_app]
            log.info("[REPLAN] Skipping failed app %r; remaining: %s", failed_app, detected_apps)

        # Skip apps whose output is already in context
        completed_apps = []
        for app in list(detected_apps):
            output_keys = {
                "browser": ["browser_content", "browser_summary"],
                "word": ["word_file_path"],
                "powerpoint": ["pptx_file_path"],
                "excel": ["excel_file_path"],
            }.get(app, [])
            if output_keys and all(k in ctx for k in output_keys[:1]):
                completed_apps.append(app)
                log.info("[REPLAN] App %r already completed (context has %r)", app, output_keys[0])

        remaining_apps = [a for a in detected_apps if a not in completed_apps]

        if not remaining_apps:
            # Nothing left to do — return empty plan
            plan = WorkflowPlan(goal=goal, is_cross_app=False, detected_apps=[])
            log.info("[REPLAN] No remaining work after replan")
            return plan

        # Build a revised plan for remaining apps only
        revised_plan = WorkflowPlan(
            goal=goal,
            is_cross_app=len(remaining_apps) > 1,
            detected_apps=remaining_apps,
            shared_context=dict(ctx),
        )

        sub_goals = self._decompose(goal, remaining_apps)
        for i, (sub_goal, app_id, ctx_in, ctx_out) in enumerate(sub_goals):
            revised_plan.steps.append(WorkflowStep(
                step_index=i,
                goal=sub_goal,
                application_id=app_id,
                depends_on=list(range(i)) if i > 0 else [],
                context_input_keys=ctx_in,
                context_output_keys=ctx_out,
                use_ai_content=True,
            ))

        log.info("[REPLAN] Revised plan: %d steps for goal %r", len(revised_plan.steps), goal[:60])
        return revised_plan

    def execute_plan(
        self,
        plan: "WorkflowPlan",
        agent: Any,
        on_confirm: Optional[Callable] = None,
        max_step_retries: int = 2,
    ) -> "WorkflowResult":
        """
        Execute a WorkflowPlan by running each step through the agent.

        Features:
        - Dependency gating: a step runs only after all steps it depends_on
          have completed successfully.
        - Context threading: output keys from completed steps are passed as
          input context to later steps.
        - Per-step retries (up to max_step_retries).
        - Replanning on step failure if possible.
        - Workflow-level result tracking.

        Parameters
        ----------
        plan : WorkflowPlan
            The workflow to execute.
        agent : UniversalDesktopAgent
            The agent that executes individual step goals.
        on_confirm : callable, optional
            Confirmation handler (same signature as TaskExecutor).
        max_step_retries : int
            Maximum per-step retries at the workflow level (separate from
            per-action retries inside the step's TaskExecutor).

        Returns
        -------
        WorkflowResult
        """
        t0 = time.time()
        shared_ctx = dict(plan.shared_context)
        step_results: List[Dict[str, Any]] = []
        output_files: List[str] = []
        completed_step_indices: set = set()

        log.info(
            "[WORKFLOW] Executing plan: %d steps for goal %r",
            plan.total_steps, plan.goal[:60],
        )

        for ws in plan.steps:
            # 1. Dependency gating: skip if a dependency failed
            if ws.depends_on:
                failed_deps = [
                    d for d in ws.depends_on
                    if d not in completed_step_indices
                ]
                if failed_deps:
                    log.warning(
                        "[WORKFLOW] Skipping step %d %r — dependencies not met: %s",
                        ws.step_index, ws.goal[:50], failed_deps,
                    )
                    step_results.append({
                        "step_index": ws.step_index,
                        "goal": ws.goal,
                        "status": "skipped",
                        "reason": f"Dependencies {failed_deps} not completed",
                    })
                    continue

            # 2. Thread context inputs from shared context to step
            step_input_ctx = {k: shared_ctx[k] for k in ws.context_input_keys if k in shared_ctx}

            # 3. Build step goal enriched with context
            enriched_goal = ws.goal
            if step_input_ctx:
                summary_parts = []
                for k, v in step_input_ctx.items():
                    if isinstance(v, str) and len(v) < 200:
                        summary_parts.append(f"{k}: {v[:100]}")
                if summary_parts:
                    enriched_goal = f"{ws.goal} [context: {'; '.join(summary_parts[:2])}]"

            # 4. Execute step (with per-step retries)
            step_succeeded = False
            step_result = None

            for retry in range(max_step_retries + 1):
                try:
                    result = agent.execute(
                        goal=enriched_goal,
                        context=dict(shared_ctx),
                        on_confirm=on_confirm,
                    )
                    step_result = result if isinstance(result, dict) else (
                        result.to_dict() if hasattr(result, "to_dict") else {"success": bool(result)}
                    )
                    if step_result.get("success", False):
                        step_succeeded = True
                        break
                    else:
                        log.warning(
                            "[WORKFLOW] Step %d failed (retry %d/%d): %s",
                            ws.step_index, retry, max_step_retries,
                            step_result.get("message", ""),
                        )
                        if retry < max_step_retries:
                            time.sleep(1.0 * (retry + 1))
                except Exception as exc:
                    log.error("[WORKFLOW] Step %d exception: %s", ws.step_index, exc)
                    step_result = {"success": False, "message": str(exc)}
                    if retry < max_step_retries:
                        time.sleep(1.0 * (retry + 1))

            # 5. Thread context outputs from step back to shared context
            if step_result:
                for k in ws.context_output_keys:
                    if k in step_result:
                        shared_ctx[k] = step_result[k]
                    elif k in (step_result.get("context") or {}):
                        shared_ctx[k] = step_result["context"][k]

                # Also pick up output files
                for file_key in ["output_file", "file_path", "word_file_path",
                                 "pptx_file_path", "excel_file_path"]:
                    if step_result.get(file_key):
                        output_files.append(step_result[file_key])

            step_results.append({
                "step_index": ws.step_index,
                "goal": ws.goal,
                "status": "success" if step_succeeded else "failed",
                "result": step_result,
                "retries": max_step_retries - (max_step_retries if step_succeeded else 0),
            })

            if step_succeeded:
                completed_step_indices.add(ws.step_index)
            else:
                log.warning(
                    "[WORKFLOW] Step %d %r failed after %d retries",
                    ws.step_index, ws.goal[:40], max_step_retries,
                )

        # 6. Compute overall result
        total = len(plan.steps)
        completed = len(completed_step_indices)
        duration = time.time() - t0

        success = completed == total
        partial = 0 < completed < total

        if success:
            msg = f"Workflow completed: all {total} steps succeeded"
        elif partial:
            msg = f"Workflow partially completed: {completed}/{total} steps succeeded"
        else:
            msg = f"Workflow failed: 0/{total} steps succeeded"

        log.info("[WORKFLOW] %s in %.1fs", msg, duration)

        return WorkflowResult(
            success=success or partial,
            goal=plan.goal,
            steps_completed=completed,
            steps_total=total,
            step_results=step_results,
            shared_context=shared_ctx,
            output_files=list(set(output_files)),
            message=msg,
            duration_s=duration,
        )

    def _decompose(
        self,
        goal: str,
        detected_apps: List[str],
    ) -> List[Tuple[str, str, List[str], List[str]]]:
        """
        Return list of (sub_goal, app_id, ctx_input_keys, ctx_output_keys).

        Ordering: knowledge/research → content → document → presentation → media
        """
        g = goal.lower()
        steps: List[Tuple[str, str, List[str], List[str]]] = []

        # Determine natural execution order from detected apps
        ordered = _order_apps(detected_apps, g)

        for app in ordered:
            sub_goal, ctx_in, ctx_out = _build_sub_goal(app, goal, g, steps)
            steps.append((sub_goal, app, ctx_in, ctx_out))

        return steps


# ---------------------------------------------------------------------------
# Sub-goal builders
# ---------------------------------------------------------------------------

def _order_apps(detected: List[str], goal_lower: str) -> List[str]:
    """
    Determine natural execution order.
    Priority: browser (research) → excel (data) → word (doc) → powerpoint (presentation)
    """
    priority = {
        "browser": 0, "excel": 1, "word": 2, "powerpoint": 3,
        "vscode": 4, "notepad": 5, "spotify": 10,
    }
    return sorted(detected, key=lambda a: priority.get(a, 99))


def _build_sub_goal(
    app: str,
    original_goal: str,
    goal_lower: str,
    previous_steps: List,
) -> Tuple[str, List[str], List[str]]:
    """Build a sub-goal string and context key declarations for an app."""
    prev_apps = [s[1] for s in previous_steps]

    if app == "browser":
        topic = _extract_topic_hint(goal_lower)
        return (
            f"Search the web for information about {topic} and extract key findings",
            [],
            ["browser_content", "browser_summary"],
        )

    elif app == "word":
        ctx_in = []
        if "browser" in prev_apps:
            ctx_in = ["browser_summary", "browser_content"]
        topic = _extract_topic_hint(goal_lower)
        action = "create a case study" if "case study" in goal_lower else "create a professional document"
        src = " using the researched information" if ctx_in else ""
        return (
            f"Open Word and {action} about {topic}{src}",
            ctx_in,
            ["word_file_path", "word_content"],
        )

    elif app == "powerpoint":
        ctx_in = []
        if "word" in prev_apps:
            ctx_in = ["word_content", "word_file_path"]
        elif "browser" in prev_apps:
            ctx_in = ["browser_summary"]
        topic = _extract_topic_hint(goal_lower)
        src = " based on the document content" if "word" in prev_apps else ""
        n = _extract_slide_count(goal_lower) or 10
        return (
            f"Open PowerPoint and create a {n}-slide presentation about {topic}{src}",
            ctx_in,
            ["pptx_file_path", "pptx_slide_count"],
        )

    elif app == "excel":
        ctx_in = []
        if "browser" in prev_apps:
            ctx_in = ["browser_content"]
        topic = _extract_topic_hint(goal_lower)
        return (
            f"Open Excel and create a structured spreadsheet with data about {topic}",
            ctx_in,
            ["excel_file_path", "excel_data"],
        )

    elif app == "vscode":
        topic = _extract_topic_hint(goal_lower)
        return (
            f"Open VS Code and create a project for {topic}",
            [],
            ["vscode_project_path"],
        )

    else:
        topic = _extract_topic_hint(goal_lower)
        return (
            f"Open {app} and complete the task related to {topic}",
            [],
            [f"{app}_result"],
        )


def _extract_topic_hint(goal_lower: str) -> str:
    """Extract topic from goal string."""
    for prep in ["about", "on", "for", "regarding", "covering"]:
        idx = goal_lower.find(f" {prep} ")
        if idx >= 0:
            rest = goal_lower[idx + len(prep) + 2:]
            # Stop at connector words
            for stop in ["and then", "then", "after", "followed", "using", "into", ","]:
                si = rest.find(stop)
                if si > 0:
                    rest = rest[:si]
            return rest.strip()[:80]
    return "the requested topic"


def _extract_slide_count(goal_lower: str) -> Optional[int]:
    m = re.search(r"(\d+)[- ]?slide", goal_lower)
    if m:
        return int(m.group(1))
    return None
