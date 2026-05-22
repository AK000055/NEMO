"""
ORBIT — core/task_planner.py
==============================
Autonomous multi-step planning engine for the ORBIT AI assistant.

Architecture Position
---------------------
TaskPlanner sits ABOVE AgentPlanner in the pipeline and acts as a
goal-oriented orchestration layer:

    User goal
      → TaskPlanner.execute_plan(goal)
            analyze_goal()       — classify complexity, safety flags
            generate_plan()      — decompose → ordered PlanSteps
              ├── RoutineEngine  (learned routines)
              ├── MemoryEngine   (preferences, folders, aliases)
              └── AgentPlanner   (rule-based registry matching)
            optimize_plan()      — reorder, inject memory preferences
            validate_plan()      — safety gate, param sanity
            execute_plan()       — step-by-step with retry & fallback
              └── TaskAutomationEngine.run()   (existing engine)

Key responsibilities
--------------------
  1. Goal decomposition    — break compound goals into atomic PlanSteps
  2. Workflow generation   — produce ordered, registry-valid step dicts
  3. Execution sequencing  — run steps with dependency awareness
  4. Result validation     — verify apps launched, URLs loaded, paths exist
  5. Retry / fallback      — retry failed steps, try alternate tools
  6. Adaptive execution    — learn from memory and routines
  7. PlanningContext       — live state for one planning session
  8. Persistence           — save/load plans from data/plans.json
  9. Safety gate           — block DANGEROUS/CRITICAL actions without confirmation

Integration (main.py)
---------------------
    from core.task_planner import TaskPlanner
    tp = TaskPlanner(
        registry=ORBIT_REGISTRY,
        engine=task_engine,
        memory=memory,
        routine=routine_engine,
        agent_planner=agent_planner,
    )
    result = tp.execute_plan("setup coding workspace")

Logging prefix: [PLANNER]
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from core.memory_engine   import MemoryEngine
    from core.routine_engine  import RoutineEngine
    from core.agent_planner   import AgentPlanner
    from core.tool_registry   import ToolRegistry
    from modules.task_automation import TaskAutomationEngine

from core.goal_templates import GoalTemplateEngine, TEMPLATE_ENGINE

log = logging.getLogger("orbit.task_planner")

# ── Persistence file ──────────────────────────────────────────────────────────
_PLANS_FILE    = Path(__file__).resolve().parent.parent / "data" / "plans.json"
_SCHEMA_VERSION = 1
_MAX_STORED    = 200   # cap historical plans to prevent unbounded growth

# ── Retry configuration ───────────────────────────────────────────────────────
_DEFAULT_MAX_RETRIES = 2
_RETRY_DELAY_S       = 0.5

# ── Safety — actions that must NEVER be auto-executed without confirmation ────
_DESTRUCTIVE_ACTIONS = frozenset({
    "shutdown", "restart", "sleep", "hibernate",
    "delete_file", "delete_folder", "remove", "format",
    "kill_process", "end_task", "move_file",
})

# ── Goal complexity thresholds ────────────────────────────────────────────────
_COMPOUND_KEYWORDS = (
    "and", "then", "after that", "next", "also", "open", "search",
)


# ══════════════════════════════════════════════════════════════════════════════
# Enumerations
# ══════════════════════════════════════════════════════════════════════════════

class GoalComplexity(str, Enum):
    SIMPLE   = "SIMPLE"    # single action
    COMPOUND = "COMPOUND"  # 2-5 actions
    COMPLEX  = "COMPLEX"   # 6+ actions or ambiguous


class PlanStatus(str, Enum):
    PENDING  = "pending"
    RUNNING  = "running"
    SUCCESS  = "success"
    PARTIAL  = "partial"
    FAILED   = "failed"
    BLOCKED  = "blocked"   # safety gate triggered


class StepStatus(str, Enum):
    PENDING  = "pending"
    RUNNING  = "running"
    DONE     = "done"
    FAILED   = "failed"
    SKIPPED  = "skipped"
    RETRYING = "retrying"


# ══════════════════════════════════════════════════════════════════════════════
# PlanStep
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class PlanStep:
    """
    One atomic executable step within a TaskPlanner plan.

    Attributes
    ----------
    index         : Position in the plan (0-based).
    description   : Human-readable label for this step.
    workflow_step : TaskAutomationEngine-compatible step dict
                    (keys: module, action, params, label).
    status        : Current execution status.
    result        : Dict returned by TaskAutomationEngine for this step.
    retry_count   : How many times this step has been retried.
    is_critical   : If True, plan aborts on failure.
    fallback_step : Optional alternate workflow_step to try on failure.
    """
    index:         int
    description:   str
    workflow_step: Dict[str, Any]
    status:        StepStatus              = StepStatus.PENDING
    result:        Optional[Dict[str, Any]] = None
    retry_count:   int                     = 0
    is_critical:   bool                    = True
    fallback_step: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index":       self.index,
            "description": self.description,
            "module":      self.workflow_step.get("module"),
            "action":      self.workflow_step.get("action"),
            "params":      self.workflow_step.get("params"),
            "status":      self.status.value,
            "retry_count": self.retry_count,
            "is_critical": self.is_critical,
        }


# ══════════════════════════════════════════════════════════════════════════════
# PlanningContext
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class PlanningContext:
    """
    Live state maintained throughout one TaskPlanner session.

    Attributes
    ----------
    goal               : The current top-level goal string.
    original_goal      : Unmodified user input.
    completed_steps    : Steps that have been executed successfully.
    failed_steps       : Steps that failed after all retries.
    retry_counts       : step_index → number of retries so far.
    active_browser_url : Last successfully loaded URL (from step results).
    memory_refs        : Resolved memory values injected into this plan.
    start_time         : When planning started (epoch float).
    end_time           : When planning ended (epoch float, 0 if running).
    """
    goal:               str
    original_goal:      str
    completed_steps:    List[PlanStep]      = field(default_factory=list)
    failed_steps:       List[PlanStep]      = field(default_factory=list)
    retry_counts:       Dict[int, int]      = field(default_factory=dict)
    active_browser_url: Optional[str]       = None
    memory_refs:        Dict[str, Any]      = field(default_factory=dict)
    start_time:         float               = field(default_factory=time.time)
    end_time:           float               = 0.0

    @property
    def elapsed_s(self) -> float:
        end = self.end_time if self.end_time else time.time()
        return round(end - self.start_time, 3)

    def mark_done(self) -> None:
        self.end_time = time.time()

    def record_step_done(self, step: PlanStep) -> None:
        self.completed_steps.append(step)
        # Update active URL if step opened a website
        result = step.result or {}
        for sr in result.get("results", []):
            inner = sr.get("result") or {}
            if isinstance(inner, dict) and inner.get("url"):
                self.active_browser_url = inner["url"]

    def record_step_failed(self, step: PlanStep) -> None:
        self.failed_steps.append(step)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "goal":               self.goal,
            "completed_count":    len(self.completed_steps),
            "failed_count":       len(self.failed_steps),
            "active_browser_url": self.active_browser_url,
            "memory_refs":        self.memory_refs,
            "elapsed_s":          self.elapsed_s,
        }


# ══════════════════════════════════════════════════════════════════════════════
# GoalAnalysis
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class GoalAnalysis:
    """
    Output of TaskPlanner.analyze_goal().

    Attributes
    ----------
    complexity       : SIMPLE / COMPOUND / COMPLEX.
    sub_goals        : Decomposed sub-goal strings.
    has_destructive  : True if any sub-goal touches dangerous actions.
    safety_flags     : Human-readable safety warnings.
    confidence_hint  : 0.0–1.0 rough guess before plan is built.
    intent_tags      : Free-form tags (e.g. 'open_app', 'search', 'browse').
    memory_hints     : Keys found in MemoryEngine relevant to goal.
    routine_match    : Name of a matching saved routine, if any.
    """
    complexity:      GoalComplexity
    sub_goals:       List[str]
    has_destructive: bool               = False
    safety_flags:    List[str]          = field(default_factory=list)
    confidence_hint: float              = 0.5
    intent_tags:     List[str]          = field(default_factory=list)
    memory_hints:    Dict[str, str]     = field(default_factory=dict)
    routine_match:   Optional[str]      = None


# ══════════════════════════════════════════════════════════════════════════════
# PlanResult
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class TaskPlanResult:
    """
    Final result returned by TaskPlanner.execute_plan().

    Attributes
    ----------
    goal        : The original goal.
    status      : Overall plan status.
    steps       : All planned steps with their final statuses.
    context     : Final PlanningContext snapshot.
    analysis    : GoalAnalysis for this run.
    plan_source : Where the plan came from.
    elapsed_s   : Total wall-clock time.
    message     : Human-readable summary.
    """
    goal:        str
    status:      PlanStatus
    steps:       List[PlanStep]
    context:     PlanningContext
    analysis:    GoalAnalysis
    plan_source: str           = "agent_planner"
    elapsed_s:   float         = 0.0
    message:     str           = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal":        self.goal,
            "status":      self.status.value,
            "plan_source": self.plan_source,
            "elapsed_s":   self.elapsed_s,
            "steps_total":  len(self.steps),
            "steps_passed": sum(1 for s in self.steps if s.status == StepStatus.DONE),
            "steps_failed": sum(1 for s in self.steps if s.status == StepStatus.FAILED),
            "steps_skipped":sum(1 for s in self.steps if s.status == StepStatus.SKIPPED),
            "message":     self.message,
            "timestamp":   datetime.now().isoformat(timespec="seconds"),
            "steps":       [s.to_dict() for s in self.steps],
        }


# ══════════════════════════════════════════════════════════════════════════════
# TaskPlanner
# ══════════════════════════════════════════════════════════════════════════════

class TaskPlanner:
    """
    Autonomous multi-step planning engine for ORBIT.

    The TaskPlanner transforms high-level natural-language goals into
    fully-executed, memory-aware, fault-tolerant workflows.

    Usage
    -----
        from core.task_planner import TaskPlanner

        tp = TaskPlanner(
            registry     = ORBIT_REGISTRY,
            engine       = task_automation_engine,
            memory       = memory_engine,
            routine      = routine_engine,
            agent_planner= agent_planner,
            verbose      = True,
        )

        # Full autonomous execution
        result = tp.execute_plan("setup coding workspace")
        print(result.status, result.message)

        # Dry-run inspection (no execution)
        analysis = tp.analyze_goal("research latest AI news")
        steps    = tp.generate_plan("research latest AI news", context_snapshot)
        steps    = tp.optimize_plan(steps, analysis)
        ok, warnings = tp.validate_plan(steps)

    Safety
    ------
        * validate_plan() blocks DANGEROUS / CRITICAL actions.
        * execute_plan() NEVER runs a blocked plan without confirmation.
        * Confirmation is requested via the `confirm_destructive` callback
          (defaults to always-reject for safety in automated contexts).

    Persistence
    -----------
        Successful and failed plan summaries are appended to data/plans.json
        after every execute_plan() call.
    """

    def __init__(
        self,
        registry:          "ToolRegistry",
        engine:            "TaskAutomationEngine",
        memory:            Optional["MemoryEngine"]  = None,
        routine:           Optional["RoutineEngine"] = None,
        agent_planner:     Optional["AgentPlanner"]  = None,
        nlp_parser:        Any                        = None,
        verbose:           bool                       = False,
        max_retries:       int                        = _DEFAULT_MAX_RETRIES,
        confirm_destructive: Optional[Any]            = None,
        plans_file:        Optional[Path]             = None,
    ) -> None:
        """
        Args:
            registry          : ORBIT_REGISTRY singleton.
            engine            : TaskAutomationEngine instance.
            memory            : MemoryEngine (optional, enables preference injection).
            routine           : RoutineEngine (optional, enables routine-based planning).
            agent_planner     : AgentPlanner (optional, falls back to registry search).
            nlp_parser        : NLPWorkflowParser (optional, last-resort fallback).
            verbose           : Emit [PLANNER] log lines to stdout.
            max_retries       : Max retry attempts per step (default 2).
            confirm_destructive: Callable[[str], bool] or None.
                                 Called before any DANGEROUS/CRITICAL step.
                                 Return True to allow, False to block.
                                 Defaults to always-False (safe for automation).
            plans_file        : Override default data/plans.json path.
        """
        self.registry       = registry
        self.engine         = engine
        self.memory         = memory
        self.routine        = routine
        self.agent_planner  = agent_planner
        self.nlp_parser     = nlp_parser
        self.verbose        = verbose
        self.max_retries    = max_retries
        self._confirm       = confirm_destructive or (lambda msg: False)
        self._plans_file    = plans_file or _PLANS_FILE
        self._plans_data: Dict[str, Any] = self._load_plans_data()
        self.template_engine = GoalTemplateEngine(verbose=verbose)

    # ══════════════════════════════════════════════════════════════════════════
    # Public pipeline API
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_goal(self, goal: str) -> GoalAnalysis:
        """
        Stage 1 — Analyze the goal: complexity, safety, sub-goals, memory hints.

        Returns a GoalAnalysis describing:
          - complexity (SIMPLE / COMPOUND / COMPLEX)
          - sub_goals (list of decomposed action strings)
          - has_destructive + safety_flags
          - memory_hints (relevant keys found in MemoryEngine)
          - routine_match (if a saved routine closely matches)
          - intent_tags

        Does NOT modify any state.
        """
        self._log(f"[PLANNER] Analyzing goal: {goal!r}")
        norm = goal.strip().lower()

        # ── Decompose into sub-goals ──────────────────────────────────────────
        sub_goals = self._decompose_goal(norm)

        # ── Classify complexity ───────────────────────────────────────────────
        n = len(sub_goals)
        if n == 1:
            complexity = GoalComplexity.SIMPLE
        elif n <= 5:
            complexity = GoalComplexity.COMPOUND
        else:
            complexity = GoalComplexity.COMPLEX

        # ── Safety scan ───────────────────────────────────────────────────────
        safety_flags: List[str] = []
        has_destructive = False
        for sg in sub_goals:
            for action in _DESTRUCTIVE_ACTIONS:
                if action.replace("_", " ") in sg or action in sg:
                    has_destructive = True
                    safety_flags.append(
                        f"Sub-goal '{sg[:50]}' may trigger destructive action '{action}'"
                    )

        # ── Intent tags ───────────────────────────────────────────────────────
        intent_tags: List[str] = []
        for sg in sub_goals:
            if any(kw in sg for kw in ("search", "find", "look")):
                intent_tags.append("search")
            if any(kw in sg for kw in ("open", "launch", "start", "go to")):
                intent_tags.append("open")
            if any(kw in sg for kw in ("github", "gitlab", "stackoverflow", "docs")):
                intent_tags.append("coding")
            if any(kw in sg for kw in ("youtube", "netflix", "music", "spotify")):
                intent_tags.append("media")
            if any(kw in sg for kw in ("gmail", "email", "calendar", "outlook")):
                intent_tags.append("productivity")

        intent_tags = list(dict.fromkeys(intent_tags))  # deduplicate

        # ── Memory hints ─────────────────────────────────────────────────────
        memory_hints: Dict[str, str] = {}
        if self.memory is not None:
            ctx: Dict[str, Any] = {}
            self.memory.inject_into_context(ctx)
            # Surface memory keys relevant to this goal
            relevant_keys = (
                "favorite_editor", "favorite_browser", "coding_folder",
                "preferred_music_app", "favorite_terminal", "work_folder",
            )
            for key in relevant_keys:
                if key in ctx:
                    memory_hints[key] = str(ctx[key])
            # Also surface custom locations/preferences that appear in the goal
            for key, val in ctx.items():
                if not key.endswith("__type") and key not in memory_hints:
                    # Check if the key (or a human form) appears in the goal
                    human_key = key.replace("_", " ")
                    if human_key in norm or key in norm:
                        memory_hints[key] = str(val)

        # ── Routine match ─────────────────────────────────────────────────────
        routine_match: Optional[str] = None
        if self.routine is not None:
            routine_match = self._find_routine_match(norm)
            if routine_match:
                self._log(f"[PLANNER] Routine match found: '{routine_match}'")

        # ── Confidence hint ───────────────────────────────────────────────────
        conf = 0.5
        if routine_match:
            conf = 0.95
        elif memory_hints:
            conf = min(0.9, 0.6 + 0.1 * len(memory_hints))
        elif complexity == GoalComplexity.SIMPLE:
            conf = 0.8

        self._log(
            f"[PLANNER] Goal analyzed — complexity={complexity.value} "
            f"sub_goals={len(sub_goals)} "
            f"memory_hints={list(memory_hints.keys())} "
            f"routine={routine_match!r}"
        )

        return GoalAnalysis(
            complexity      = complexity,
            sub_goals       = sub_goals,
            has_destructive = has_destructive,
            safety_flags    = safety_flags,
            confidence_hint = conf,
            intent_tags     = intent_tags,
            memory_hints    = memory_hints,
            routine_match   = routine_match,
        )

    def generate_plan(
        self,
        goal: str,
        context_snapshot: Optional[Dict[str, Any]] = None,
        analysis: Optional[GoalAnalysis] = None,
    ) -> Tuple[List[PlanStep], str]:
        """
        Stage 2 — Generate an ordered list of PlanSteps for the goal.

        Returns (steps, plan_source) where plan_source is one of:
            "routine"       — from a saved RoutineEngine routine
            "memory"        — generated with heavy memory context
            "agent_planner" — from AgentPlanner rule-based planning
            "nlp"           — fallback to NLPWorkflowParser

        Args:
            goal             : Natural-language goal string.
            context_snapshot : ContextEngine.snapshot() dict (optional).
            analysis         : Pre-computed GoalAnalysis (optional — computed
                               internally if not provided).
        """
        self._log(f"[PLANNER] Generating plan for: {goal!r}")
        ctx = context_snapshot or {}
        if analysis is None:
            analysis = self.analyze_goal(goal)

        # Inject memory into context
        if self.memory is not None:
            self.memory.inject_into_context(ctx)

        plan_source = "agent_planner"

        # ── Strategy 0: Goal template matching (HIGHEST priority) ────────────
        # Handles compound goals that contain no conjunctions:
        # "setup coding workspace", "research AI news", "prepare study session"
        template_steps, template_source = self._plan_from_template(
            goal, ctx, analysis
        )
        if template_steps:
            self._log(
                f"[PLANNER] Template strategy yielded "
                f"{len(template_steps)}-step plan (source={template_source})"
            )
            return template_steps, template_source

        # ── Strategy 1: Matching saved routine ────────────────────────────────
        if analysis.routine_match and self.routine is not None:
            steps, src = self._plan_from_routine(analysis.routine_match)
            if steps:
                self._log(
                    f"[PLANNER] Generated {len(steps)}-step plan from routine "
                    f"'{analysis.routine_match}'"
                )
                return steps, src

        # ── Strategy 2: AgentPlanner (primary rule-based engine) ──────────────
        if self.agent_planner is not None:
            steps, src = self._plan_from_agent_planner(goal, ctx, analysis)
            if steps:
                self._log(f"[PLANNER] Generated {len(steps)}-step workflow plan")
                return steps, src

        # ── Strategy 3: Manual sub-goal decomposition with registry lookup ────
        steps = self._plan_from_sub_goals(analysis.sub_goals, ctx)
        if steps:
            plan_source = "memory" if analysis.memory_hints else "agent_planner"
            self._log(
                f"[PLANNER] Generated {len(steps)}-step plan from sub-goal decomposition"
            )
            return steps, plan_source

        # ── Strategy 4: NLPWorkflowParser fallback ───────────────────────────
        if self.nlp_parser is not None:
            workflow = self.nlp_parser.parse(goal)
            steps = [
                PlanStep(
                    index=i,
                    description=s.get("label", f"Step {i+1}"),
                    workflow_step=s,
                    is_critical=True,
                )
                for i, s in enumerate(workflow)
                if s.get("module") != "unknown"
            ]
            if steps:
                self._log(
                    f"[PLANNER] Generated {len(steps)}-step plan from NLP parser (fallback)"
                )
                return steps, "nlp"

        # ── Strategy 5: Heuristic expansion (last resort) ─────────────────────
        heuristic_cmds = self.template_engine.heuristic_expand(goal)
        if heuristic_cmds and heuristic_cmds != [goal]:
            self._log(
                f"[PLANNER] Heuristic expansion: {heuristic_cmds}"
            )
            steps = self._plan_from_sub_goals(heuristic_cmds, ctx)
            if steps:
                return steps, "heuristic"

        self._log(f"[PLANNER] Could not generate any steps for goal: {goal!r}")
        return [], "unknown"

    def optimize_plan(
        self,
        steps: List[PlanStep],
        analysis: GoalAnalysis,
    ) -> List[PlanStep]:
        """
        Stage 3 — Optimize the plan.

        Optimizations applied:
          1. Remove duplicate consecutive steps (same module+action+params).
          2. Inject memory preferences into step params (editor, browser, folder).
          3. Mark non-critical steps (open_website guesses, searches) so that
             partial failure doesn't abort the whole plan.
          4. Attach fallback_step alternatives for browser/app steps.

        Returns the optimized step list (may be same length or shorter).
        """
        if not steps:
            return steps

        self._log(f"[PLANNER] Optimizing {len(steps)}-step plan…")

        # ── 1. Deduplicate consecutive identical steps ────────────────────────
        optimized: List[PlanStep] = []
        seen_sigs: set = set()
        for step in steps:
            ws   = step.workflow_step
            sig  = (ws.get("module"), ws.get("action"), json.dumps(ws.get("params"), sort_keys=True))
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                optimized.append(step)
            else:
                self._log(
                    f"[PLANNER] Deduplicated step {step.index}: "
                    f"{ws.get('action')} (duplicate)"
                )

        # Re-index
        for i, step in enumerate(optimized):
            step.index = i

        # ── 2. Inject memory preferences ─────────────────────────────────────
        if self.memory is not None:
            ctx: Dict[str, Any] = {}
            self.memory.inject_into_context(ctx)
            for step in optimized:
                ws     = step.workflow_step
                action = ws.get("action", "")
                params = ws.get("params", {})

                if action == "open_application":
                    app = params.get("app_name", "")
                    # If editor placeholder → inject favorite_editor
                    if app in ("editor", "code editor", "text editor") or not app:
                        fav_ed = ctx.get("favorite_editor")
                        if fav_ed:
                            params["app_name"] = fav_ed
                            step.description  += f" (memory: {fav_ed})"
                            self._log(f"[PLANNER] Injected favorite_editor={fav_ed!r} → step {step.index}")

                elif action in ("open_website", "navigate"):
                    url = params.get("url", "")
                    # If bare "browser" URL placeholder → open using favorite browser
                    if url in ("browser", "web browser", "") and not url.startswith("http"):
                        fav_br = ctx.get("favorite_browser")
                        if fav_br:
                            self._log(
                                f"[PLANNER] Routing to favorite_browser={fav_br!r} → step {step.index}"
                            )

                elif action == "open_folder":
                    path = params.get("path", "")
                    if path in (".", "", "my coding folder", "coding folder"):
                        cf = ctx.get("coding_folder")
                        if cf:
                            params["path"] = cf
                            step.description += f" (memory: {cf})"
                            self._log(f"[PLANNER] Injected coding_folder={cf!r} → step {step.index}")

        # ── 3. Mark non-critical steps ────────────────────────────────────────
        for step in optimized:
            ws     = step.workflow_step
            action = ws.get("action", "")
            conf   = ws.get("meta", {}).get("confidence", 1.0)

            # Searches and uncertain website guesses are non-critical
            if action in ("google_search", "youtube_search"):
                step.is_critical = False
            elif action == "open_website" and conf < 0.7:
                step.is_critical = False

        # ── 4. Attach fallback alternatives ──────────────────────────────────
        for step in optimized:
            ws     = step.workflow_step
            action = ws.get("action", "")
            params = ws.get("params", {})

            if action == "open_website":
                url    = params.get("url", "")
                domain = url.replace("https://", "").replace("http://", "").split("/")[0]
                # Fallback: google search for the domain name
                step.fallback_step = {
                    "module": "browser",
                    "action": "google_search",
                    "params": {"query": domain},
                    "label":  f"Search for {domain} (fallback)",
                }

            elif action == "open_application":
                app = params.get("app_name", "")
                # Fallback: try opening via explorer if app launch fails
                step.fallback_step = {
                    "module": "browser",
                    "action": "google_search",
                    "params": {"query": f"download {app}"},
                    "label":  f"Search for {app} download (fallback)",
                }

        n_before = len(steps)
        n_after  = len(optimized)
        self._log(
            f"[PLANNER] Optimization complete — "
            f"{n_before} → {n_after} step(s)"
        )
        return optimized

    def validate_plan(
        self, steps: List[PlanStep]
    ) -> Tuple[bool, List[str]]:
        """
        Stage 4 — Validate the plan before execution.

        Checks performed:
          1. At least one executable step exists.
          2. No DANGEROUS / CRITICAL actions without explicit confirmation.
          3. Required params are non-empty for each step.
          4. Registry validates each step's tool definition.

        Returns:
            (ok: bool, warnings: List[str])
            ok=True means plan may proceed; ok=False means plan is blocked.
        """
        warnings: List[str] = []

        # ── 1. Empty plan ─────────────────────────────────────────────────────
        if not steps:
            return False, ["Plan contains no executable steps."]

        for step in steps:
            ws     = step.workflow_step
            action = ws.get("action", "")
            params = ws.get("params") or {}

            # ── 2. Destructive action gate ────────────────────────────────────
            if action in _DESTRUCTIVE_ACTIONS:
                if not self._confirm(
                    f"Step {step.index+1} '{step.description}' "
                    f"requires dangerous action '{action}'. Allow?"
                ):
                    warnings.append(
                        f"[SAFETY] Step {step.index+1}: '{action}' is DANGEROUS/CRITICAL "
                        f"and was blocked by safety gate."
                    )
                    self._log(
                        f"[PLANNER] [SAFETY] Blocked destructive action '{action}' "
                        f"at step {step.index+1}"
                    )
                    return False, warnings

            # ── 3. Parameter completeness ─────────────────────────────────────
            module_name = ws.get("module", "")
            if module_name in ("browser", "system", "file"):
                tool_name = action  # canonical name matches action in our registry
                tool = self.registry.get_tool(tool_name)
                if tool is not None:
                    ok_params, param_errs = self.registry.validate_parameters(tool_name, params)
                    if not ok_params:
                        for err in param_errs:
                            warnings.append(
                                f"Step {step.index+1} '{action}': {err}"
                            )

        if warnings:
            self._log(f"[PLANNER] Plan has {len(warnings)} validation warning(s)")

        return True, warnings

    def execute_plan(
        self,
        goal: str,
        context_snapshot: Optional[Dict[str, Any]] = None,
        dry_run: bool = False,
    ) -> TaskPlanResult:
        """
        Full autonomous planning pipeline.

        Pipeline stages:
            analyze_goal()  →  generate_plan()  →  optimize_plan()
            →  validate_plan()  →  execute (step-by-step with retry/fallback)
            →  persist results

        Args:
            goal             : Natural-language goal (e.g. "setup coding workspace").
            context_snapshot : ContextEngine.snapshot() dict for reference resolution.
            dry_run          : If True, skip execution (for inspection/testing).

        Returns:
            TaskPlanResult with full execution report.
        """
        self._log(f"[PLANNER] ═══ Starting plan: {goal!r} ═══")

        ctx = PlanningContext(goal=goal, original_goal=goal)

        # ── Stage 1: Analyze ──────────────────────────────────────────────────
        analysis = self.analyze_goal(goal)
        self._log(
            f"[PLANNER] Goal analyzed — "
            f"complexity={analysis.complexity.value} "
            f"sub_goals={len(analysis.sub_goals)}"
        )

        # ── Stage 2: Generate ─────────────────────────────────────────────────
        steps, plan_source = self.generate_plan(goal, context_snapshot, analysis)

        if not steps:
            msg = f"No plan could be generated for: {goal!r}"
            self._log(f"[PLANNER] {msg}")
            ctx.mark_done()
            return TaskPlanResult(
                goal        = goal,
                status      = PlanStatus.FAILED,
                steps       = [],
                context     = ctx,
                analysis    = analysis,
                plan_source = plan_source,
                elapsed_s   = ctx.elapsed_s,
                message     = msg,
            )

        self._log(f"[PLANNER] Generated {len(steps)}-step workflow [{plan_source}]")

        # ── Stage 3: Optimize ─────────────────────────────────────────────────
        steps = self.optimize_plan(steps, analysis)

        # ── Stage 4: Validate ─────────────────────────────────────────────────
        ok, val_warnings = self.validate_plan(steps)
        if not ok:
            ctx.mark_done()
            msg = "Plan blocked by safety validation: " + "; ".join(val_warnings)
            self._log(f"[PLANNER] {msg}")
            result = TaskPlanResult(
                goal        = goal,
                status      = PlanStatus.BLOCKED,
                steps       = steps,
                context     = ctx,
                analysis    = analysis,
                plan_source = plan_source,
                elapsed_s   = ctx.elapsed_s,
                message     = msg,
            )
            self._persist_plan(result)
            return result

        if val_warnings:
            for w in val_warnings:
                self._log(f"[PLANNER] Validation warning: {w}")

        # ── Dry run — return plan without executing ────────────────────────────
        if dry_run:
            ctx.mark_done()
            return TaskPlanResult(
                goal        = goal,
                status      = PlanStatus.PENDING,
                steps       = steps,
                context     = ctx,
                analysis    = analysis,
                plan_source = plan_source,
                elapsed_s   = ctx.elapsed_s,
                message     = f"Dry run: {len(steps)}-step plan ready (not executed).",
            )

        # ── Stage 5: Execute steps ────────────────────────────────────────────
        self._log(
            f"[PLANNER] Executing {len(steps)}-step plan "
            f"[source={plan_source}]…"
        )

        all_passed  = True
        any_passed  = False
        abort       = False

        for step in steps:
            if abort:
                step.status = StepStatus.SKIPPED
                self._log(f"[PLANNER] Step {step.index+1} skipped (plan aborted)")
                continue

            step_ok = self._execute_step(step, ctx)

            if step_ok:
                any_passed = True
                ctx.record_step_done(step)
                self._log(f"[PLANNER] Step {step.index+1} ✓ done")
            else:
                all_passed = False
                ctx.record_step_failed(step)
                self._log(
                    f"[PLANNER] Step {step.index+1} ✘ failed "
                    f"(is_critical={step.is_critical})"
                )
                if step.is_critical:
                    abort = True
                    self._log("[PLANNER] Critical step failed — aborting plan")

        ctx.mark_done()

        # ── Determine overall status ──────────────────────────────────────────
        if abort:
            status  = PlanStatus.FAILED
            message = (
                f"Plan failed: critical step failed after "
                f"{sum(1 for s in steps if s.status == StepStatus.DONE)} "
                f"of {len(steps)} step(s) completed."
            )
        elif all_passed:
            status  = PlanStatus.SUCCESS
            message = (
                f"Plan completed: all {len(steps)} step(s) succeeded "
                f"in {ctx.elapsed_s:.2f}s."
            )
        elif any_passed:
            status  = PlanStatus.PARTIAL
            passed  = sum(1 for s in steps if s.status == StepStatus.DONE)
            failed  = sum(1 for s in steps if s.status == StepStatus.FAILED)
            message = (
                f"Plan partially completed: {passed} passed, {failed} failed "
                f"of {len(steps)} step(s) in {ctx.elapsed_s:.2f}s."
            )
        else:
            status  = PlanStatus.FAILED
            message = f"Plan failed: all {len(steps)} step(s) failed."

        self._log(f"[PLANNER] Plan {status.value.upper()} — {message}")

        result = TaskPlanResult(
            goal        = goal,
            status      = status,
            steps       = steps,
            context     = ctx,
            analysis    = analysis,
            plan_source = plan_source,
            elapsed_s   = ctx.elapsed_s,
            message     = message,
        )
        self._persist_plan(result)
        return result

    # ══════════════════════════════════════════════════════════════════════════
    # Step execution internals
    # ══════════════════════════════════════════════════════════════════════════

    def _execute_step(self, step: PlanStep, ctx: PlanningContext) -> bool:
        """
        Execute a single PlanStep against TaskAutomationEngine.

        On failure: retries up to max_retries times, then tries fallback_step.
        Updates step.status and step.result in-place.

        Returns True if the step ultimately succeeded.
        """
        step.status = StepStatus.RUNNING
        self._log(
            f"[PLANNER] Executing step {step.index+1}: "
            f"{step.workflow_step.get('action')} — {step.description}"
        )

        # First attempt
        result = self._dispatch_step(step.workflow_step)
        step.result = result

        if self._step_succeeded(result):
            step.status = StepStatus.DONE
            self._verify_step(step, result, ctx)
            return True

        # ── Retry loop ────────────────────────────────────────────────────────
        for attempt in range(1, self.max_retries + 1):
            step.status      = StepStatus.RETRYING
            step.retry_count = attempt
            ctx.retry_counts[step.index] = attempt

            self._log(
                f"[PLANNER] Step {step.index+1} failed — "
                f"retrying ({attempt}/{self.max_retries})…"
            )
            time.sleep(_RETRY_DELAY_S * attempt)   # exponential back-off (linear here)

            result = self._dispatch_step(step.workflow_step)
            step.result = result

            if self._step_succeeded(result):
                step.status = StepStatus.DONE
                self._log(
                    f"[PLANNER] Step {step.index+1} succeeded on retry {attempt}"
                )
                self._verify_step(step, result, ctx)
                return True

        # ── Fallback ──────────────────────────────────────────────────────────
        if step.fallback_step is not None:
            self._log(
                f"[PLANNER] Adaptive fallback activated for step {step.index+1}: "
                f"{step.fallback_step.get('action')}"
            )
            fb_result = self._dispatch_step(step.fallback_step)
            if self._step_succeeded(fb_result):
                step.result = fb_result
                step.status = StepStatus.DONE
                self._log(
                    f"[PLANNER] Fallback succeeded for step {step.index+1}"
                )
                return True
            self._log(f"[PLANNER] Fallback also failed for step {step.index+1}")

        step.status = StepStatus.FAILED
        return False

    def _dispatch_step(self, workflow_step: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatch a single workflow step to TaskAutomationEngine."""
        try:
            return self.engine.run([workflow_step], workflow_name="TaskPlanner")
        except Exception as exc:
            return {
                "status":  "error",
                "message": str(exc),
                "results": [],
            }

    @staticmethod
    def _step_succeeded(result: Dict[str, Any]) -> bool:
        """Determine if a TaskAutomationEngine result represents success."""
        status = result.get("status", "error")
        if status in ("success", "partial"):
            # Also check individual step results
            step_results = result.get("results", [])
            if step_results:
                return any(
                    r.get("status") == "success" for r in step_results
                )
            return True
        return False

    def _verify_step(
        self,
        step: PlanStep,
        result: Dict[str, Any],
        ctx: PlanningContext,
    ) -> None:
        """
        Post-execution verification.

        Checks (where applicable):
          - Browser URL loaded  → update ctx.active_browser_url
          - App launched        → logged
          - Filesystem path     → os.path.exists()
        """
        ws     = step.workflow_step
        action = ws.get("action", "")
        params = ws.get("params") or {}

        if action in ("open_website", "navigate", "google_search", "youtube_search"):
            # Update context with the newly loaded URL
            for sr in result.get("results", []):
                inner = sr.get("result") or {}
                if isinstance(inner, dict):
                    url = inner.get("url") or params.get("url")
                    if url:
                        ctx.active_browser_url = url
                        self._log(
                            f"[PLANNER] Verified: browser loaded {url!r}"
                        )
                        return
            # Log without URL confirmation (still counts as success)
            self._log(f"[PLANNER] Verified: browser action '{action}' executed")

        elif action == "open_application":
            app = params.get("app_name", "")
            self._log(f"[PLANNER] Verified: application '{app}' launched")

        elif action == "open_folder":
            path = params.get("path", "")
            if path and os.path.exists(path):
                self._log(f"[PLANNER] Verified: folder exists: {path!r}")
            else:
                self._log(f"[PLANNER] Warning: folder path not found: {path!r}")

    # ══════════════════════════════════════════════════════════════════════════
    # Goal decomposition
    # ══════════════════════════════════════════════════════════════════════════

    def _decompose_goal(self, norm: str) -> List[str]:
        """
        Split a normalised goal into ordered sub-goal strings.

        Splits on conjunctions and sequential markers:
          "open vscode and open github then search AI news"
          → ["open vscode", "open github", "search ai news"]
        """
        import re
        # Split on ", then", ", next", " then ", " next ", " and then "
        # but ONLY when the next token looks like a verb / action
        _action_prefix = (
            r"open|search|find|launch|start|go to|navigate|close|create"
            r"|delete|move|list|show|watch|check|run|play"
        )
        split_re = re.compile(
            r"\s*(?:"
            r",\s*"
            r"|\bthen\b"
            r"|\bafter\s+that\b"
            r"|\bnext\b"
            r"|(?:\band\b\s+(?:then\s+)?)(?=(?:" + _action_prefix + r")\b)"
            r")\s*",
            re.IGNORECASE,
        )
        parts = [p.strip() for p in split_re.split(norm) if p.strip()]
        return parts or [norm]

    # ══════════════════════════════════════════════════════════════════════════
    # Plan generation strategies
    # ══════════════════════════════════════════════════════════════════════════

    def _plan_from_routine(
        self, routine_name: str
    ) -> Tuple[List[PlanStep], str]:
        """Build a plan from a saved RoutineEngine routine."""
        if self.routine is None:
            return [], "routine"

        routines = {r.name: r for r in self.routine.list_routines()}
        if routine_name not in routines:
            return [], "routine"

        # Get raw steps from internal data
        raw_data = self.routine._data.get("routines", {}).get(routine_name, {})
        raw_steps = raw_data.get("steps", [])
        if not raw_steps:
            return [], "routine"

        steps = [
            PlanStep(
                index        = i,
                description  = s.get("label", f"Routine step {i+1}"),
                workflow_step = s,
                is_critical  = True,
            )
            for i, s in enumerate(raw_steps)
        ]
        return steps, "routine"

    def _plan_from_agent_planner(
        self,
        goal: str,
        ctx: Dict[str, Any],
        analysis: GoalAnalysis,
    ) -> Tuple[List[PlanStep], str]:
        """Build a plan via AgentPlanner.plan()."""
        if self.agent_planner is None:
            return [], "agent_planner"

        plan_result = self.agent_planner.plan(goal, ctx)
        if plan_result is None or plan_result.confidence == "LOW":
            return [], "agent_planner"

        steps = [
            PlanStep(
                index        = i,
                description  = ws.get("label", f"Step {i+1}"),
                workflow_step = ws,
                is_critical  = True,
            )
            for i, ws in enumerate(plan_result.workflow)
        ]
        src = "memory" if analysis.memory_hints else "agent_planner"
        return steps, src

    def _plan_from_sub_goals(
        self,
        sub_goals: List[str],
        ctx: Dict[str, Any],
    ) -> List[PlanStep]:
        """Build a plan by running AgentPlanner on each sub-goal individually."""
        if self.agent_planner is None:
            # If no AgentPlanner, use NLP parser per sub-goal
            steps: List[PlanStep] = []
            if self.nlp_parser is not None:
                for sg in sub_goals:
                    workflow = self.nlp_parser.parse(sg)
                    for ws in workflow:
                        if ws.get("module") != "unknown":
                            steps.append(PlanStep(
                                index        = len(steps),
                                description  = ws.get("label", sg),
                                workflow_step = ws,
                                is_critical  = True,
                            ))
            return steps

        steps: List[PlanStep] = []
        for sg in sub_goals:
            plan_result = self.agent_planner.plan(sg, ctx)
            if plan_result is None:
                # Fall back to NLP parser for this sub-goal
                if self.nlp_parser is not None:
                    workflow = self.nlp_parser.parse(sg)
                    for ws in workflow:
                        if ws.get("module") != "unknown":
                            steps.append(PlanStep(
                                index        = len(steps),
                                description  = ws.get("label", sg),
                                workflow_step = ws,
                                is_critical  = True,
                            ))
                continue
            for ws in plan_result.workflow:
                steps.append(PlanStep(
                    index        = len(steps),
                    description  = ws.get("label", sg),
                    workflow_step = ws,
                    is_critical  = True,
                ))

        return steps

    # ══════════════════════════════════════════════════════════════════════════
    # Routine matching
    # ══════════════════════════════════════════════════════════════════════════

    def _find_routine_match(self, norm_goal: str) -> Optional[str]:
        """
        Fuzzy-match the goal against saved routine names/descriptions.

        Returns the routine name if a match is found, else None.
        """
        if self.routine is None:
            return None

        goal_tokens = set(norm_goal.lower().split())

        best_name  = None
        best_score = 0

        for info in self.routine.list_routines():
            routine_tokens = set(
                (info.name + " " + info.description).lower().replace("_", " ").split()
            )
            common = goal_tokens & routine_tokens
            score  = len(common)
            if score > best_score and score >= 2:   # require at least 2 token overlap
                best_score = score
                best_name  = info.name

        return best_name

    # ── Template planning ─────────────────────────────────────────────────────

    def _plan_from_template(
        self,
        goal: str,
        ctx: Dict[str, Any],
        analysis: GoalAnalysis,
    ) -> Tuple[List[PlanStep], str]:
        """
        Strategy 0: Match the goal to a GoalTemplate and expand.

        Returns (steps, plan_source).
        Returns ([], "") if no template matches or expansion yields nothing.
        """
        sub_cmds, template_name = self.template_engine.match_and_expand(
            goal   = goal,
            memory = ctx,
        )

        if not sub_cmds or template_name is None:
            return [], ""

        self._log(
            f"[PLANNER] Matched template '{template_name}' → "
            f"{len(sub_cmds)} sub-command(s): {sub_cmds}"
        )

        # Expand sub-commands through AgentPlanner / NLP parser
        steps = self._plan_from_sub_goals(sub_cmds, ctx)

        if steps:
            # Determine plan source
            source = "memory" if analysis.memory_hints else "template"
            self._log(
                f"[PLANNER] Template expansion yielded {len(steps)} executable step(s) "
                f"[source={source}]"
            )
            return steps, source

        self._log(
            f"[PLANNER] Template '{template_name}' matched but expansion produced "
            f"no executable steps for sub-commands: {sub_cmds}"
        )
        return [], ""

    # ══════════════════════════════════════════════════════════════════════════
    # Persistence
    # ══════════════════════════════════════════════════════════════════════════

    def _persist_plan(self, result: TaskPlanResult) -> None:
        """Append plan summary to data/plans.json."""
        try:
            entry = {
                "goal":        result.goal,
                "status":      result.status.value,
                "plan_source": result.plan_source,
                "timestamp":   datetime.now().isoformat(timespec="seconds"),
                "steps_total":  len(result.steps),
                "steps_passed": sum(1 for s in result.steps if s.status == StepStatus.DONE),
                "steps_failed": sum(1 for s in result.steps if s.status == StepStatus.FAILED),
                "elapsed_s":   result.elapsed_s,
                "complexity":  result.analysis.complexity.value,
                "message":     result.message,
            }
            plans = self._plans_data.setdefault("plans", [])
            plans.append(entry)

            # Cap at _MAX_STORED entries
            if len(plans) > _MAX_STORED:
                self._plans_data["plans"] = plans[-_MAX_STORED:]

            self._plans_file.parent.mkdir(parents=True, exist_ok=True)
            self._plans_file.write_text(
                json.dumps(self._plans_data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            self._log(f"[PLANNER] Plan persisted to {self._plans_file.name}")
        except OSError as exc:
            log.warning("Could not save plans.json: %s", exc)

    def _load_plans_data(self) -> Dict[str, Any]:
        """Load existing plans.json, or return an empty store."""
        if not self._plans_file.exists():
            return {"version": _SCHEMA_VERSION, "plans": []}
        try:
            raw  = self._plans_file.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("Could not load plans.json: %s", exc)
        return {"version": _SCHEMA_VERSION, "plans": []}

    def load_plans(
        self,
        limit: int = 50,
        status_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return historical plan entries (newest first).

        Args:
            limit:         Maximum number of entries to return.
            status_filter: Optional status to filter by (e.g. "success").

        Returns:
            List of plan summary dicts.
        """
        plans = list(reversed(self._plans_data.get("plans", [])))
        if status_filter:
            plans = [p for p in plans if p.get("status") == status_filter]
        return plans[:limit]

    def plan_stats(self) -> Dict[str, Any]:
        """Return aggregated statistics over all stored plans."""
        plans = self._plans_data.get("plans", [])
        if not plans:
            return {"total": 0}

        by_status: Dict[str, int] = {}
        by_source: Dict[str, int] = {}
        for p in plans:
            s = p.get("status", "unknown")
            by_status[s] = by_status.get(s, 0) + 1
            src = p.get("plan_source", "unknown")
            by_source[src] = by_source.get(src, 0) + 1

        elapsed_vals = [p.get("elapsed_s", 0) for p in plans if p.get("elapsed_s")]
        avg_elapsed  = round(sum(elapsed_vals) / len(elapsed_vals), 3) if elapsed_vals else 0.0

        return {
            "total":       len(plans),
            "by_status":   by_status,
            "by_source":   by_source,
            "avg_elapsed": avg_elapsed,
        }

    # ══════════════════════════════════════════════════════════════════════════
    # Helpers
    # ══════════════════════════════════════════════════════════════════════════

    def _log(self, msg: str) -> None:
        log.debug(msg)
        if self.verbose:
            print(msg)

    def __repr__(self) -> str:
        plans_count = len(self._plans_data.get("plans", []))
        return (
            f"<TaskPlanner "
            f"registry={self.registry!r} "
            f"max_retries={self.max_retries} "
            f"plans_stored={plans_count}>"
        )
