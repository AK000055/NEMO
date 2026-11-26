"""
ORBIT — core/autonomous_planner.py
====================================
Autonomous Planner: Phase 3 of the ORBIT Brain.

Converts a user goal into a structured ExecutionPlan using all available
ORBIT intelligence sources:  Intent Router → Decision Router → Context Engine
→ Memory Engine → Vision state → LLM (when needed).

Architecture
------------

    User goal
      └─ IntentResult      (from IntentRouter     — Phase 1)
           └─ DecisionResult  (from DecisionRouter  — Phase 2)
                └─ AutonomousPlanner.plan()       (Phase 3)
                     └─ ExecutionPlan  ─► Execution Engine (unchanged)

The planner is NOT an execution engine.
  • It produces plans — it never runs them.
  • Execution remains entirely in TaskAutomationEngine / AgentPlanner.
  • In Phase 3 the plan is attached as metadata and logged; the existing
    execution pipeline continues to run unchanged (zero-risk integration).

Planning modes
--------------
  SINGLE    Simple one-step goals with high-confidence intent.
            Deterministic, < 5 ms, no LLM required.

  MULTI     Multi-step goals with known structure (e.g. "open my workspace").
            Template-driven, < 15 ms, no LLM required.

  COMPLEX   Vague or context-rich goals (e.g. "continue developing ORBIT").
            LLM-assisted reasoning.  Falls back to rule-based if LLM unavailable.

  UNKNOWN   Unrecognised goal — minimal plan that routes to AgentPlanner.

Planning rules
--------------
  ✓ Avoid duplicate actions (check context for already-running apps)
  ✓ Reuse already-running applications
  ✓ Skip completed / irrelevant steps
  ✓ Respect step dependencies
  ✓ Estimate execution durations
  ✓ Produce human-readable reasoning
  ✓ Flag dangerous operations → requires_confirmation = True
  ✓ Never execute anything

Dangerous actions (always set requires_confirmation = True)
-----------------------------------------------------------
  delete, format, shutdown, restart, kill (multiple procs), wipe, remove dir

Confidence calculation
----------------------
  BASE  = intent confidence × decision confidence
  +0.10 if Memory provided useful context
  +0.10 if ContextEngine provided active state
  +0.05 if Vision data present
  -0.20 if goal is ambiguous / unknown
  clamped to [0.0, 1.0]

Future compatibility
--------------------
This planner is designed as the foundation for ORBIT Agent Mode.
Interfaces are stable and will be consumed by:
  Execution Monitor, Agent Controller, Self-Replanning,
  Long-Term Semantic Memory, Vision Reasoner, Autonomous Goal Completion.

Usage
-----
  from core.autonomous_planner import AutonomousPlanner, ExecutionPlan

  planner = AutonomousPlanner(llm=llm_engine, verbose=True)
  plan    = planner.plan(
      goal           = "open my ORBIT workspace",
      intent_result  = intent_result,
      decision_result= decision_result,
      context        = context_engine,
      memory         = memory_engine,
      runtime_state  = {"history": [...]},
  )
  print(plan.summary)
  print(plan.confidence)
  for step in plan.steps:
      print(f"  {step.id}. [{step.engine}] {step.action} — {step.description}")
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from core.llm_engine    import LLMEngine
    from core.intent_router  import IntentResult
    from core.decision_router import DecisionResult
    from core.context_engine  import ContextEngine, OrbitContextEngine
    from core.memory_engine   import MemoryEngine

_log = logging.getLogger("orbit.autonomous_planner")


# ══════════════════════════════════════════════════════════════════════════════
# Constants
# ══════════════════════════════════════════════════════════════════════════════

# Planning mode identifiers
MODE_SINGLE  = "single"
MODE_MULTI   = "multi"
MODE_COMPLEX = "complex"
MODE_UNKNOWN = "unknown"

# Dangerous action keywords that always require confirmation
_DANGEROUS_PATTERNS = re.compile(
    r"\b("
    r"delete|remove|rm\b|wipe|format|erase|purge"
    r"|shutdown|restart|reboot|power.?off"
    r"|kill all|terminate all"
    r")\b",
    re.IGNORECASE,
)

# High-confidence threshold (mirrors intent_router)
HIGH_CONFIDENCE = 0.85
LOW_CONFIDENCE  = 0.60

# Default durations (seconds) per engine / action type
_DURATION_MAP: Dict[str, float] = {
    "browser":      2.0,
    "desktop":      1.5,
    "filesystem":   1.0,
    "vision":       3.0,
    "memory":       0.1,
    "context":      0.1,
    "automation":   5.0,
    "calendar":     1.5,
    "communication":2.0,
    "media":        1.0,
    "system":       1.0,
    "uia":          1.5,
    "llm":          4.0,
    "planner":      0.5,
    "unknown":      2.0,
}


# ══════════════════════════════════════════════════════════════════════════════
# PlanStep dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class PlanStep:
    """
    A single step in an :class:`ExecutionPlan`.

    Attributes
    ----------
    id : int
        Step index (1-based) within the plan.
    engine : str
        ORBIT engine that will execute this step (from ENGINE_REGISTRY).
    action : str
        Specific action name within the engine.
    description : str
        Human-readable description of what this step does.
    parameters : Dict[str, Any]
        Parameters to pass to the engine action.
    depends_on : List[int]
        Step IDs that must complete before this step runs.
    can_retry : bool
        Whether the execution engine may retry this step on failure.
    optional : bool
        Whether the plan succeeds even if this step fails.
    estimated_duration : float
        Estimated wall-clock time in seconds.
    """

    id:                 int
    engine:             str
    action:             str
    description:        str
    parameters:         Dict[str, Any]  = field(default_factory=dict)
    depends_on:         List[int]       = field(default_factory=list)
    can_retry:          bool            = True
    optional:           bool            = False
    estimated_duration: float           = 1.0

    def __repr__(self) -> str:          # pragma: no cover
        return (
            f"PlanStep(id={self.id}, engine={self.engine!r}, "
            f"action={self.action!r}, duration={self.estimated_duration:.1f}s)"
        )


# ══════════════════════════════════════════════════════════════════════════════
# ExecutionPlan dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class ExecutionPlan:
    """
    Structured execution plan produced by :class:`AutonomousPlanner`.

    Attributes
    ----------
    goal : str
        The original user goal string.
    summary : str
        One-sentence plain-English summary of what the plan will do.
    estimated_steps : int
        Total number of steps in the plan.
    estimated_duration : float
        Estimated total wall-clock execution time in seconds.
    confidence : float
        Planner confidence in [0.0, 1.0].
    requires_confirmation : bool
        True if any step is dangerous — must be confirmed before execution.
    reasoning : str
        Multi-line human-readable reasoning explaining planning decisions.
    steps : List[PlanStep]
        Ordered list of execution steps.
    metadata : Dict[str, Any]
        Arbitrary planner metadata (mode, sources used, timing, …).
    """

    goal:                  str
    summary:               str
    estimated_steps:       int
    estimated_duration:    float
    confidence:            float
    requires_confirmation: bool
    reasoning:             str
    steps:                 List[PlanStep]   = field(default_factory=list)
    metadata:              Dict[str, Any]   = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Clamp confidence
        self.confidence = max(0.0, min(1.0, self.confidence))
        # Keep steps list mutable but default-safe
        if self.steps is None:
            self.steps = []
        if self.metadata is None:
            self.metadata = {}

    @property
    def is_dangerous(self) -> bool:
        """True when any step is not optional and requires_confirmation is set."""
        return self.requires_confirmation

    @property
    def total_duration(self) -> float:
        """Sum of all step estimated durations."""
        return sum(s.estimated_duration for s in self.steps)

    def __repr__(self) -> str:          # pragma: no cover
        return (
            f"ExecutionPlan(goal={self.goal!r}, steps={self.estimated_steps}, "
            f"confidence={self.confidence:.2f}, mode={self.metadata.get('mode', '?')!r})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Planner context bundle (internal — not exposed publicly)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class _PlannerContext:
    """Collects all intelligence inputs for a single planning call."""

    goal:            str
    intent_result:   Optional["IntentResult"]   = None
    decision_result: Optional["DecisionResult"] = None
    # Snapshot dicts (safe to pickle / pass around)
    ctx_snapshot:    Dict[str, Any]             = field(default_factory=dict)
    mem_snapshot:    Dict[str, Any]             = field(default_factory=dict)
    preferences:     Dict[str, str]             = field(default_factory=dict)
    top_apps:        List[str]                  = field(default_factory=list)
    recent_searches: List[str]                  = field(default_factory=list)
    vision_state:    Dict[str, Any]             = field(default_factory=dict)
    runtime_state:   Dict[str, Any]             = field(default_factory=dict)
    # Derived
    intent:          str                        = "unknown"
    engine:          str                        = "unknown"
    planner_required:bool                       = True
    intent_confidence: float                    = 0.0
    decision_confidence: float                  = 0.0


# ══════════════════════════════════════════════════════════════════════════════
# AutonomousPlanner
# ══════════════════════════════════════════════════════════════════════════════

class AutonomousPlanner:
    """
    Phase 3 of the ORBIT Brain — converts a user goal into a structured
    :class:`ExecutionPlan` using all available intelligence sources.

    Parameters
    ----------
    llm : LLMEngine, optional
        Shared :class:`~core.llm_engine.LLMEngine` instance.
        Used only for COMPLEX mode reasoning — never for simple plans.
    verbose : bool
        Emit ``[PLAN]`` debug lines to stdout for every plan generated.

    Thread safety
    -------------
    :meth:`plan` is stateless and safe to call from multiple threads.
    """

    def __init__(
        self,
        llm:     Optional["LLMEngine"] = None,
        verbose: bool = False,
    ) -> None:
        self._llm     = llm
        self._verbose = verbose

    # ── Public API ────────────────────────────────────────────────────────────

    def plan(
        self,
        goal:            str,
        intent_result:   Optional["IntentResult"]   = None,
        decision_result: Optional["DecisionResult"] = None,
        context:         Optional[Any]              = None,
        memory:          Optional[Any]              = None,
        vision_state:    Optional[Dict[str, Any]]   = None,
        runtime_state:   Optional[Dict[str, Any]]   = None,
    ) -> ExecutionPlan:
        """
        Produce a structured :class:`ExecutionPlan` for *goal*.

        Always returns a valid plan — never raises.

        Parameters
        ----------
        goal : str
            Raw user goal string (resolved, not raw CLI input).
        intent_result : IntentResult, optional
            Phase 1 classification from IntentRouter.
        decision_result : DecisionResult, optional
            Phase 2 decision from DecisionRouter.
        context : ContextEngine | OrbitContextEngine, optional
            Live context engine for active-state awareness.
        memory : MemoryEngine, optional
            Live memory engine for preference / alias resolution.
        vision_state : dict, optional
            Vision system snapshot (active_window, content_type, …).
        runtime_state : dict, optional
            Arbitrary runtime metadata (history, active_provider, …).

        Returns
        -------
        ExecutionPlan
        """
        t0 = time.perf_counter()
        try:
            plan = self._plan_internal(
                goal, intent_result, decision_result,
                context, memory, vision_state or {}, runtime_state or {},
            )
        except Exception as exc:
            _log.warning("[PLAN] Unexpected error in plan(): %s", exc)
            plan = self._fallback_plan(goal, str(exc))

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        plan.metadata["planning_time_ms"] = elapsed_ms

        self._log_plan(plan)
        return plan

    # ── Internal orchestration ────────────────────────────────────────────────

    def _plan_internal(
        self,
        goal:            str,
        intent_result:   Optional[Any],
        decision_result: Optional[Any],
        context:         Optional[Any],
        memory:          Optional[Any],
        vision_state:    Dict[str, Any],
        runtime_state:   Dict[str, Any],
    ) -> ExecutionPlan:
        """Main planning pipeline — three stages."""

        # ── 1. Gather intelligence ────────────────────────────────────────────
        pc = self._gather_context(
            goal, intent_result, decision_result,
            context, memory, vision_state, runtime_state,
        )

        # ── 2. Select planning mode ───────────────────────────────────────────
        mode = self._select_mode(pc)

        # ── 3. Generate plan ──────────────────────────────────────────────────
        if mode == MODE_SINGLE:
            return self._plan_single(pc)
        if mode == MODE_MULTI:
            return self._plan_multi(pc)
        if mode == MODE_COMPLEX:
            return self._plan_complex(pc)
        return self._plan_unknown(pc)

    # ── Stage 1: Gather intelligence ─────────────────────────────────────────

    def _gather_context(
        self,
        goal:            str,
        intent_result:   Optional[Any],
        decision_result: Optional[Any],
        context:         Optional[Any],
        memory:          Optional[Any],
        vision_state:    Dict[str, Any],
        runtime_state:   Dict[str, Any],
    ) -> _PlannerContext:
        """Collect all available intelligence into a _PlannerContext bundle."""

        pc = _PlannerContext(goal=goal)
        pc.vision_state   = vision_state or {}
        pc.runtime_state  = runtime_state or {}

        # ── Intent / Decision ─────────────────────────────────────────────────
        if intent_result is not None:
            pc.intent_result       = intent_result
            pc.intent              = intent_result.intent
            pc.intent_confidence   = intent_result.confidence

        if decision_result is not None:
            pc.decision_result       = decision_result
            pc.engine                = decision_result.engine
            pc.planner_required      = decision_result.planner_required
            pc.decision_confidence   = decision_result.confidence

        # ── Context Engine snapshot ───────────────────────────────────────────
        if context is not None:
            try:
                # Supports both ContextEngine.snapshot() and OrbitContextEngine.snapshot()
                if hasattr(context, "snapshot"):
                    pc.ctx_snapshot = context.snapshot() or {}
            except Exception as exc:
                _log.debug("[PLAN] context.snapshot() failed: %s", exc)

        # ── Memory Engine ─────────────────────────────────────────────────────
        if memory is not None:
            try:
                pc.preferences = memory.get_preferences() or {}
            except Exception:
                pass
            try:
                mem_all = memory.list_memories() or {}
                pc.mem_snapshot = {
                    "preferences": mem_all.get("preferences", {}),
                    "locations":   mem_all.get("locations", {}),
                    "aliases":     mem_all.get("aliases", {}),
                }
            except Exception:
                pass
            try:
                pc.top_apps = [name for name, _ in (memory.top_apps(5) or [])]
            except Exception:
                pass
            try:
                pc.recent_searches = memory.recent_searches(5) or []
            except Exception:
                pass

        return pc

    # ── Stage 2: Select planning mode ────────────────────────────────────────

    def _select_mode(self, pc: _PlannerContext) -> str:
        """
        Determine which planning mode to use based on intent and context.

        Rules
        -----
        SINGLE   : high-confidence intent + engine is simple (1 step)
        MULTI    : structured multi-step intents (workspace, filesystem, etc.)
        COMPLEX  : low confidence, vague goal, or complex intent
        UNKNOWN  : no intent or ambiguous with confidence < LOW_CONFIDENCE
        """
        intent = pc.intent
        conf   = pc.intent_confidence

        # No intent information at all
        if not intent or intent == "unknown":
            return MODE_UNKNOWN

        # Ambiguous below threshold
        if intent == "ambiguous" and conf < LOW_CONFIDENCE:
            return MODE_UNKNOWN

        # Intents that always produce complex plans
        _COMPLEX_INTENTS = {
            "automation.workflow", "context.query", "ambiguous",
        }
        if intent in _COMPLEX_INTENTS:
            return MODE_COMPLEX

        # Multi-step intents
        _MULTI_INTENTS = {
            "filesystem", "calendar", "communication",
            "memory.query", "coding",
        }
        if intent in _MULTI_INTENTS:
            return MODE_MULTI

        # Check if goal is long / compound (multiple clauses)
        goal_lower = pc.goal.lower()
        if (
            len(goal_lower) > 80
            or " and then " in goal_lower
            or " after " in goal_lower
            or goal_lower.count(" and ") >= 2
        ):
            return MODE_MULTI

        # High confidence single-step intents
        _SINGLE_INTENTS = {
            "browser.search", "browser.open",
            "desktop.open", "desktop.close", "desktop.settings",
            "vision.describe", "vision.find", "vision.click",
            "media", "system.control",
            "knowledge.question", "general.chat",
        }
        if intent in _SINGLE_INTENTS and conf >= HIGH_CONFIDENCE:
            return MODE_SINGLE

        # Moderate confidence → multi-step for safety
        if conf >= LOW_CONFIDENCE:
            return MODE_MULTI

        return MODE_COMPLEX

    # ── Stage 3a: Single-step planner ────────────────────────────────────────

    def _plan_single(self, pc: _PlannerContext) -> ExecutionPlan:
        """Generate a one-step deterministic plan."""
        goal    = pc.goal
        engine  = pc.engine or "unknown"
        intent  = pc.intent
        conf    = self._calc_confidence(pc, mode=MODE_SINGLE)

        # Derive action name from intent
        action = self._intent_to_action(intent, goal)
        params = self._extract_params(intent, goal, pc)
        dur    = _DURATION_MAP.get(engine, 2.0)

        # Check for dangerous operations
        dangerous = bool(_DANGEROUS_PATTERNS.search(goal))

        step = PlanStep(
            id=1,
            engine=engine,
            action=action,
            description=f"{_describe_action(intent, goal)}",
            parameters=params,
            depends_on=[],
            can_retry=not dangerous,
            optional=False,
            estimated_duration=dur,
        )

        # Build reasoning
        reasoning_parts = [f"Goal: {goal!r}"]
        reasoning_parts.append(f"Intent identified: {intent} (confidence: {pc.intent_confidence:.2f})")
        if pc.ctx_snapshot.get("last_app"):
            reasoning_parts.append(f"Last active app: {pc.ctx_snapshot['last_app']}")
        reasoning_parts.append(f"Single-step plan selected — deterministic routing to {engine!r} engine.")
        if dangerous:
            reasoning_parts.append("WARNING: Dangerous operation detected — confirmation required.")

        return ExecutionPlan(
            goal                  = goal,
            summary               = f"Execute: {step.description}",
            estimated_steps       = 1,
            estimated_duration    = dur,
            confidence            = conf,
            requires_confirmation = dangerous,
            reasoning             = "\n".join(reasoning_parts),
            steps                 = [step],
            metadata={
                "mode":            MODE_SINGLE,
                "intent":          intent,
                "engine":          engine,
                "sources_used":    self._sources_used(pc),
                "planning_time_ms": 0.0,
            },
        )

    # ── Stage 3b: Multi-step planner ─────────────────────────────────────────

    def _plan_multi(self, pc: _PlannerContext) -> ExecutionPlan:
        """Generate a multi-step deterministic plan using templates."""
        goal   = pc.goal
        intent = pc.intent
        conf   = self._calc_confidence(pc, mode=MODE_MULTI)
        steps: List[PlanStep] = []
        reasoning_parts: List[str] = []
        dangerous = bool(_DANGEROUS_PATTERNS.search(goal))

        reasoning_parts.append(f"Goal: {goal!r}")
        reasoning_parts.append(f"Intent: {intent} | Engine: {pc.engine}")

        # ── Template selection ────────────────────────────────────────────────

        # Workspace / coding setup
        if intent == "coding" or (
            intent not in ("filesystem", "calendar", "communication", "memory.query")
            and any(
                kw in goal.lower()
                for kw in ("workspace", "project", "develop", "coding session")
            )
        ):
            steps, reasoning_parts = self._template_workspace(pc, reasoning_parts)

        # File system operations
        elif intent == "filesystem":
            steps, reasoning_parts = self._template_filesystem(pc, goal, reasoning_parts)

        # Calendar / scheduling
        elif intent == "calendar":
            steps, reasoning_parts = self._template_calendar(pc, goal, reasoning_parts)

        # Communication (email / message)
        elif intent == "communication":
            steps, reasoning_parts = self._template_communication(pc, goal, reasoning_parts)

        # Memory query
        elif intent == "memory.query":
            steps, reasoning_parts = self._template_memory_query(pc, goal, reasoning_parts)

        # Generic multi-step fallback
        else:
            steps, reasoning_parts = self._template_generic_multi(pc, goal, reasoning_parts)

        if not steps:
            # Safety net
            steps = [PlanStep(
                id=1, engine=pc.engine or "unknown",
                action=self._intent_to_action(intent, goal),
                description=f"Execute: {goal}",
                parameters=self._extract_params(intent, goal, pc),
                estimated_duration=_DURATION_MAP.get(pc.engine or "unknown", 2.0),
            )]

        total_dur = sum(s.estimated_duration for s in steps)
        if dangerous:
            reasoning_parts.append("WARNING: Dangerous operation detected — confirmation required.")

        return ExecutionPlan(
            goal                  = goal,
            summary               = f"Multi-step plan: {len(steps)} steps to complete {goal!r}",
            estimated_steps       = len(steps),
            estimated_duration    = total_dur,
            confidence            = conf,
            requires_confirmation = dangerous,
            reasoning             = "\n".join(reasoning_parts),
            steps                 = steps,
            metadata={
                "mode":            MODE_MULTI,
                "intent":          intent,
                "engine":          pc.engine,
                "sources_used":    self._sources_used(pc),
                "planning_time_ms": 0.0,
            },
        )

    # ── Stage 3c: Complex planner ─────────────────────────────────────────────

    def _plan_complex(self, pc: _PlannerContext) -> ExecutionPlan:
        """
        Generate a complex plan using LLM reasoning when available,
        or fall back to an enriched multi-step template.
        """
        goal = pc.goal
        conf = self._calc_confidence(pc, mode=MODE_COMPLEX)

        # Try LLM-assisted planning if available
        if self._llm is not None and self._llm.is_available():
            try:
                return self._plan_with_llm(pc, conf)
            except Exception as exc:
                _log.warning("[PLAN] LLM planning failed: %s — falling back", exc)

        # Fallback: enriched rule-based complex plan
        return self._plan_complex_fallback(pc, conf)

    def _plan_with_llm(self, pc: _PlannerContext, conf: float) -> ExecutionPlan:
        """Ask the LLM to produce a reasoning chain, then parse it into steps."""
        goal = pc.goal

        # Build a concise context summary for the LLM
        ctx_lines = []
        if pc.ctx_snapshot.get("last_app"):
            ctx_lines.append(f"Last active app: {pc.ctx_snapshot['last_app']}")
        if pc.ctx_snapshot.get("last_website"):
            ctx_lines.append(f"Last website: {pc.ctx_snapshot['last_website']}")
        if pc.preferences.get("favorite_editor"):
            ctx_lines.append(f"Preferred editor: {pc.preferences['favorite_editor']}")
        if pc.top_apps:
            ctx_lines.append(f"Frequently used apps: {', '.join(pc.top_apps[:3])}")
        if pc.mem_snapshot.get("locations"):
            locs = list(pc.mem_snapshot["locations"].items())[:3]
            ctx_lines.append(f"Known locations: {dict(locs)}")

        ctx_str = "\n".join(ctx_lines) if ctx_lines else "No context available."

        prompt = (
            "You are an ORBIT AI assistant planning an execution sequence.\n"
            "Do NOT execute anything. Only produce a numbered plan.\n\n"
            f"Goal: {goal}\n\n"
            f"Current context:\n{ctx_str}\n\n"
            "Produce a concise numbered execution plan. "
            "For each step write: N. [ENGINE] ACTION — description\n"
            "Engines available: browser, desktop, filesystem, vision, memory, "
            "context, automation, calendar, communication, media, system, llm\n"
            "End with one line: REASONING: <brief explanation>\n"
            "Keep the plan to 8 steps maximum."
        )

        raw = self._llm.ask(prompt)
        if not raw or raw.startswith("[LLM ERROR]") or raw.startswith("[LLM]"):
            raise ValueError(f"LLM returned unusable response: {raw!r}")

        steps, reasoning_text = self._parse_llm_plan(raw, pc)
        if not steps:
            raise ValueError("LLM plan parsing produced zero steps")

        dangerous = bool(_DANGEROUS_PATTERNS.search(goal))
        total_dur = sum(s.estimated_duration for s in steps)

        return ExecutionPlan(
            goal                  = goal,
            summary               = f"LLM-assisted plan: {len(steps)} steps for {goal!r}",
            estimated_steps       = len(steps),
            estimated_duration    = total_dur,
            confidence            = min(conf + 0.05, 1.0),  # slight boost for LLM
            requires_confirmation = dangerous,
            reasoning             = reasoning_text,
            steps                 = steps,
            metadata={
                "mode":            MODE_COMPLEX,
                "source":          "llm",
                "intent":          pc.intent,
                "engine":          pc.engine,
                "sources_used":    self._sources_used(pc) + ["llm"],
                "planning_time_ms": 0.0,
            },
        )

    def _parse_llm_plan(
        self, raw: str, pc: _PlannerContext
    ) -> tuple[List[PlanStep], str]:
        """Parse numbered LLM output into PlanStep objects."""
        steps: List[PlanStep] = []
        reasoning = ""

        lines = raw.strip().splitlines()
        step_pat = re.compile(
            r"^\s*(\d+)\.\s*(?:\[(\w+)\]\s*)?(.+?)(?:\s*[—–-]+\s*(.+))?$",
            re.IGNORECASE,
        )
        reasoning_pat = re.compile(r"^reasoning:\s*(.+)", re.IGNORECASE)

        for line in lines:
            rm = reasoning_pat.match(line.strip())
            if rm:
                reasoning = rm.group(1).strip()
                continue

            m = step_pat.match(line)
            if not m:
                continue

            step_num = int(m.group(1))
            engine   = (m.group(2) or pc.engine or "unknown").lower().strip()
            action   = (m.group(3) or "execute").strip()
            desc     = (m.group(4) or action).strip()

            # Validate engine
            from core.decision_router import ENGINE_REGISTRY
            if engine not in ENGINE_REGISTRY:
                engine = pc.engine or "unknown"

            dur = _DURATION_MAP.get(engine, 2.0)
            steps.append(PlanStep(
                id=step_num,
                engine=engine,
                action=re.sub(r"\s+", "_", action.lower())[:40],
                description=desc,
                parameters={},
                depends_on=[step_num - 1] if step_num > 1 else [],
                estimated_duration=dur,
            ))

        if not reasoning and steps:
            reasoning = f"LLM-generated plan for: {pc.goal!r}"

        return steps, reasoning

    def _plan_complex_fallback(self, pc: _PlannerContext, conf: float) -> ExecutionPlan:
        """Rule-based complex plan when LLM is unavailable."""
        goal  = pc.goal
        steps: List[PlanStep] = []
        reasoning_parts: List[str] = []

        reasoning_parts.append(f"Goal: {goal!r} (complex — LLM unavailable)")
        reasoning_parts.append(f"Intent: {pc.intent} | Confidence: {pc.intent_confidence:.2f}")

        # Context enrichment reasoning
        if pc.preferences.get("favorite_editor"):
            reasoning_parts.append(
                f"Preferred editor detected: {pc.preferences['favorite_editor']}"
            )
        if pc.ctx_snapshot.get("last_app"):
            reasoning_parts.append(
                f"Last active app: {pc.ctx_snapshot['last_app']} — will reuse if applicable."
            )

        # For "continue my work" / project-style goals
        goal_lower = goal.lower()
        if any(kw in goal_lower for kw in (
            "continue", "resume", "pick up", "carry on",
            "my project", "my work", "developing", "working on",
        )):
            steps, reasoning_parts = self._template_workspace(pc, reasoning_parts)
        else:
            # Generic complex plan
            steps.append(PlanStep(
                id=1, engine="context", action="query_current_state",
                description="Query current system state and context",
                estimated_duration=0.2,
            ))
            steps.append(PlanStep(
                id=2, engine="memory", action="retrieve_relevant_memories",
                description="Retrieve relevant preferences and locations from memory",
                parameters={"goal": goal},
                depends_on=[1], estimated_duration=0.1,
            ))
            # Primary action step
            engine = pc.engine or "unknown"
            steps.append(PlanStep(
                id=3, engine=engine,
                action=self._intent_to_action(pc.intent, goal),
                description=f"Execute primary action: {goal}",
                parameters=self._extract_params(pc.intent, goal, pc),
                depends_on=[1, 2],
                estimated_duration=_DURATION_MAP.get(engine, 2.0),
            ))
            reasoning_parts.append("3-step plan: context query → memory retrieval → execution.")

        dangerous = bool(_DANGEROUS_PATTERNS.search(goal))
        if dangerous:
            reasoning_parts.append("WARNING: Dangerous operation detected — confirmation required.")

        total_dur = sum(s.estimated_duration for s in steps)
        return ExecutionPlan(
            goal                  = goal,
            summary               = f"Complex plan: {len(steps)} steps for {goal!r}",
            estimated_steps       = len(steps),
            estimated_duration    = total_dur,
            confidence            = conf,
            requires_confirmation = dangerous,
            reasoning             = "\n".join(reasoning_parts),
            steps                 = steps,
            metadata={
                "mode":            MODE_COMPLEX,
                "source":          "rule",
                "intent":          pc.intent,
                "engine":          pc.engine,
                "sources_used":    self._sources_used(pc),
                "planning_time_ms": 0.0,
            },
        )

    def _plan_unknown(self, pc: _PlannerContext) -> ExecutionPlan:
        """Minimal plan for unrecognised goals — routes to AgentPlanner."""
        goal      = pc.goal
        dangerous = bool(_DANGEROUS_PATTERNS.search(goal))
        return ExecutionPlan(
            goal                  = goal,
            summary               = f"Unknown goal — routing to AgentPlanner: {goal!r}",
            estimated_steps       = 1,
            estimated_duration    = 2.0,
            confidence            = max(0.0, pc.intent_confidence * 0.6),
            requires_confirmation = dangerous,
            reasoning             = (
                f"Goal {goal!r} could not be classified with sufficient confidence "
                f"(intent={pc.intent!r}, conf={pc.intent_confidence:.2f}). "
                "Delegating to AgentPlanner for rule-based resolution."
            ),
            steps=[PlanStep(
                id=1, engine="planner",
                action="delegate_to_agent_planner",
                description=f"Delegate to AgentPlanner: {goal}",
                parameters={"goal": goal},
                estimated_duration=2.0,
            )],
            metadata={
                "mode":    MODE_UNKNOWN,
                "intent":  pc.intent,
                "engine":  "planner",
                "sources_used": self._sources_used(pc),
                "planning_time_ms": 0.0,
            },
        )

    def _fallback_plan(self, goal: str, error: str) -> ExecutionPlan:
        """Emergency plan when _plan_internal raises."""
        return ExecutionPlan(
            goal                  = goal,
            summary               = f"Fallback plan (error occurred): {goal}",
            estimated_steps       = 1,
            estimated_duration    = 2.0,
            confidence            = 0.0,
            requires_confirmation = False,
            reasoning             = f"Planning error: {error}",
            steps=[PlanStep(
                id=1, engine="planner",
                action="delegate_to_agent_planner",
                description=f"Fallback delegation: {goal}",
                parameters={"goal": goal},
                estimated_duration=2.0,
            )],
            metadata={"mode": "fallback", "error": error, "planning_time_ms": 0.0},
        )

    # ══════════════════════════════════════════════════════════════════════════
    # Plan templates
    # ══════════════════════════════════════════════════════════════════════════

    def _template_workspace(
        self,
        pc: _PlannerContext,
        reasoning: List[str],
    ) -> tuple[List[PlanStep], List[str]]:
        """Multi-step template for coding workspace setup."""
        steps: List[PlanStep] = []
        editor = (
            pc.preferences.get("favorite_editor")
            or pc.preferences.get("favorite_ide")
            or "code"
        )
        project = (
            pc.mem_snapshot.get("locations", {}).get("coding_folder")
            or pc.mem_snapshot.get("locations", {}).get("workspace_folder")
            or pc.mem_snapshot.get("locations", {}).get("workspace")
            or ""
        )
        last_app = pc.ctx_snapshot.get("last_app", "")

        # Step 1: Check / open editor
        editor_running = last_app and editor.lower() in last_app.lower()
        if editor_running:
            reasoning.append(f"{editor} already running — will focus existing window.")
            steps.append(PlanStep(
                id=1, engine="desktop",
                action="focus_window",
                description=f"Focus existing {editor} window (already running)",
                parameters={"app_name": editor},
                optional=True,
                estimated_duration=0.5,
            ))
        else:
            steps.append(PlanStep(
                id=1, engine="desktop",
                action="open_application",
                description=f"Launch {editor}",
                parameters={"app_name": editor},
                estimated_duration=3.0,
            ))

        # Step 2: Open project folder if known
        if project:
            reasoning.append(f"Project folder identified from memory: {project}")
            steps.append(PlanStep(
                id=2, engine="filesystem",
                action="open_folder",
                description=f"Open project folder: {project}",
                parameters={"path": project, "editor": editor},
                depends_on=[1],
                estimated_duration=1.0,
            ))
        else:
            reasoning.append("No project folder in memory — skipping folder open.")

        # Step 3: Open integrated terminal
        steps.append(PlanStep(
            id=len(steps) + 1,
            engine="desktop",
            action="open_terminal",
            description=f"Open integrated terminal in {editor}",
            parameters={"app_name": editor},
            depends_on=[1],
            optional=True,
            estimated_duration=1.0,
        ))

        # Step 4: Activate virtual environment (Python/coding)
        steps.append(PlanStep(
            id=len(steps) + 1,
            engine="system",
            action="activate_venv",
            description="Activate Python virtual environment (if present)",
            parameters={"path": project or "."},
            depends_on=[len(steps)],
            optional=True,
            can_retry=False,
            estimated_duration=1.0,
        ))

        reasoning.append(
            f"Workspace plan: {len(steps)} steps "
            f"(editor={editor}, project={project or 'unknown'})."
        )
        return steps, reasoning

    def _template_filesystem(
        self,
        pc: _PlannerContext,
        goal: str,
        reasoning: List[str],
    ) -> tuple[List[PlanStep], List[str]]:
        """Multi-step template for filesystem operations."""
        steps: List[PlanStep] = []
        goal_lower = goal.lower()
        dangerous = bool(_DANGEROUS_PATTERNS.search(goal))

        # Detect operation type
        if any(kw in goal_lower for kw in ("create", "make", "new folder", "mkdir")):
            op = "create_folder"
            desc = f"Create folder as requested: {goal}"
        elif any(kw in goal_lower for kw in ("delete", "remove", "rm")):
            op = "delete_item"
            desc = f"Delete item: {goal}"
        elif any(kw in goal_lower for kw in ("move", "cut")):
            op = "move_item"
            desc = f"Move item: {goal}"
        elif any(kw in goal_lower for kw in ("copy", "duplicate")):
            op = "copy_item"
            desc = f"Copy item: {goal}"
        elif any(kw in goal_lower for kw in ("open", "show", "navigate", "browse")):
            op = "open_folder"
            desc = f"Open location: {goal}"
        else:
            op = "filesystem_operation"
            desc = f"File system operation: {goal}"

        # Step 1: Validate target path
        steps.append(PlanStep(
            id=1, engine="filesystem",
            action="validate_path",
            description="Validate target path exists / is accessible",
            parameters={"goal": goal},
            optional=True,
            estimated_duration=0.2,
        ))
        # Step 2: Execute operation
        steps.append(PlanStep(
            id=2, engine="filesystem",
            action=op,
            description=desc,
            parameters={"goal": goal, "dangerous": dangerous},
            depends_on=[1],
            can_retry=not dangerous,
            estimated_duration=1.0,
        ))
        reasoning.append(f"Filesystem plan: validate → {op}.")
        return steps, reasoning

    def _template_calendar(
        self,
        pc: _PlannerContext,
        goal: str,
        reasoning: List[str],
    ) -> tuple[List[PlanStep], List[str]]:
        """Multi-step template for calendar operations."""
        steps = [
            PlanStep(
                id=1, engine="browser",
                action="open_website",
                description="Open calendar application",
                parameters={"url": "https://calendar.google.com"},
                estimated_duration=2.0,
            ),
            PlanStep(
                id=2, engine="automation",
                action="calendar_action",
                description=f"Execute calendar action: {goal}",
                parameters={"goal": goal},
                depends_on=[1],
                estimated_duration=2.0,
            ),
        ]
        reasoning.append("Calendar plan: open calendar → execute action.")
        return steps, reasoning

    def _template_communication(
        self,
        pc: _PlannerContext,
        goal: str,
        reasoning: List[str],
    ) -> tuple[List[PlanStep], List[str]]:
        """Multi-step template for email / messaging."""
        steps = [
            PlanStep(
                id=1, engine="browser",
                action="open_website",
                description="Open email/messaging application",
                parameters={"url": "https://mail.google.com"},
                estimated_duration=2.0,
            ),
            PlanStep(
                id=2, engine="automation",
                action="communication_action",
                description=f"Execute communication action: {goal}",
                parameters={"goal": goal},
                depends_on=[1],
                estimated_duration=2.0,
            ),
        ]
        reasoning.append("Communication plan: open email → execute action.")
        return steps, reasoning

    def _template_memory_query(
        self,
        pc: _PlannerContext,
        goal: str,
        reasoning: List[str],
    ) -> tuple[List[PlanStep], List[str]]:
        """Multi-step template for memory queries."""
        steps = [
            PlanStep(
                id=1, engine="memory",
                action="query_memory",
                description=f"Search memory for: {goal}",
                parameters={"query": goal},
                estimated_duration=0.1,
            ),
            PlanStep(
                id=2, engine="llm",
                action="format_response",
                description="Format and present memory query result",
                parameters={"goal": goal},
                depends_on=[1],
                optional=True,
                estimated_duration=1.0,
            ),
        ]
        reasoning.append("Memory query plan: query → format response.")
        return steps, reasoning

    def _template_generic_multi(
        self,
        pc: _PlannerContext,
        goal: str,
        reasoning: List[str],
    ) -> tuple[List[PlanStep], List[str]]:
        """Generic multi-step template for other intent types."""
        engine = pc.engine or "unknown"
        steps = [
            PlanStep(
                id=1, engine="context",
                action="query_current_state",
                description="Assess current system state",
                optional=True,
                estimated_duration=0.2,
            ),
            PlanStep(
                id=2, engine=engine,
                action=self._intent_to_action(pc.intent, goal),
                description=f"Execute: {goal}",
                parameters=self._extract_params(pc.intent, goal, pc),
                depends_on=[1],
                estimated_duration=_DURATION_MAP.get(engine, 2.0),
            ),
        ]
        reasoning.append(f"Generic multi-step plan for intent={pc.intent!r}.")
        return steps, reasoning

    # ══════════════════════════════════════════════════════════════════════════
    # Helpers
    # ══════════════════════════════════════════════════════════════════════════

    def _calc_confidence(self, pc: _PlannerContext, mode: str) -> float:
        """Calculate plan confidence incorporating all sources."""
        base = pc.intent_confidence * max(pc.decision_confidence, 0.5)

        # Bonuses for intelligence sources
        if pc.mem_snapshot.get("preferences") or pc.mem_snapshot.get("locations"):
            base += 0.10
        if pc.ctx_snapshot:
            base += 0.10
        if pc.vision_state:
            base += 0.05

        # Mode penalties
        if mode == MODE_COMPLEX:
            base -= 0.10
        if mode == MODE_UNKNOWN:
            base -= 0.20

        return round(max(0.0, min(1.0, base)), 4)

    def _intent_to_action(self, intent: str, goal: str) -> str:
        """Map an intent string to a concrete action name."""
        _MAP = {
            "browser.search":      "google_search",
            "browser.open":        "open_website",
            "desktop.open":        "open_application",
            "desktop.close":       "close_application",
            "desktop.settings":    "open_settings",
            "filesystem":          "filesystem_operation",
            "vision.describe":     "describe_screen",
            "vision.find":         "find_element",
            "vision.click":        "click_element",
            "memory.query":        "query_memory",
            "context.query":       "query_context",
            "automation.workflow": "run_workflow",
            "calendar":            "calendar_action",
            "communication":       "communication_action",
            "media":               "media_control",
            "system.control":      "system_command",
            "coding":              "coding_assistance",
            "knowledge.question":  "answer_question",
            "general.chat":        "chat_response",
            "unknown":             "delegate_to_agent_planner",
            "ambiguous":           "delegate_to_agent_planner",
        }
        return _MAP.get(intent, "execute")

    def _extract_params(
        self, intent: str, goal: str, pc: _PlannerContext
    ) -> Dict[str, Any]:
        """Extract relevant parameters from the goal and context."""
        params: Dict[str, Any] = {"goal": goal}

        if intent == "browser.search":
            # Strip common search prefixes
            query = re.sub(
                r"^(search|google|look up|find|search for|google for)\s+",
                "", goal, flags=re.IGNORECASE,
            ).strip()
            params["query"] = query

        elif intent == "browser.open":
            # Try to extract URL / domain from goal
            url_m = re.search(
                r"(https?://\S+|[\w-]+\.(com|org|net|io|dev|ai|co)[\S]*)",
                goal, re.IGNORECASE,
            )
            if url_m:
                url = url_m.group(0)
                if not url.startswith("http"):
                    url = "https://" + url
                params["url"] = url

        elif intent in ("desktop.open", "desktop.close"):
            # Extract app name (entities from intent router if available)
            entities = (pc.intent_result.entities if pc.intent_result else [])
            if entities:
                params["app_name"] = entities[0]
            # Also check memory preferences
            if not params.get("app_name") and pc.preferences.get("favorite_editor"):
                if "editor" in goal.lower() or "code" in goal.lower():
                    params["app_name"] = pc.preferences["favorite_editor"]

        elif intent == "system.control":
            params["command"] = goal

        return params

    def _sources_used(self, pc: _PlannerContext) -> List[str]:
        """Return list of intelligence sources that contributed to the plan."""
        sources = ["intent_router", "decision_router"]
        if pc.ctx_snapshot:
            sources.append("context_engine")
        if pc.mem_snapshot.get("preferences") or pc.mem_snapshot.get("locations"):
            sources.append("memory_engine")
        if pc.vision_state:
            sources.append("vision")
        if pc.runtime_state:
            sources.append("runtime_state")
        return sources

    def _log_plan(self, plan: ExecutionPlan) -> None:
        """Emit structured [PLAN] log."""
        mode = plan.metadata.get("mode", "?")
        msg = (
            f"[PLAN] Goal: {plan.goal!r}  "
            f"Mode: {mode}  "
            f"Steps: {plan.estimated_steps}  "
            f"Duration: {plan.estimated_duration:.1f}s  "
            f"Confidence: {plan.confidence:.2f}  "
            f"Confirm: {plan.requires_confirmation}"
        )
        _log.info(msg)
        if self._verbose:
            print(f"  {msg}")
            if plan.reasoning:
                for line in plan.reasoning.splitlines()[:5]:
                    print(f"    {line}")

    def __repr__(self) -> str:          # pragma: no cover
        llm_state = (
            "llm=available"
            if self._llm and self._llm.is_available()
            else "llm=unavailable"
        )
        return f"AutonomousPlanner({llm_state})"


# ══════════════════════════════════════════════════════════════════════════════
# Module-level helpers (non-planner utilities used by CLI / tests)
# ══════════════════════════════════════════════════════════════════════════════

def _describe_action(intent: str, goal: str) -> str:
    """Return a short human-readable action description for a single-step plan."""
    _DESC = {
        "browser.search":      "Search the web",
        "browser.open":        "Open website",
        "desktop.open":        "Launch application",
        "desktop.close":       "Close application",
        "desktop.settings":    "Open settings",
        "filesystem":          "File system operation",
        "vision.describe":     "Describe the screen",
        "vision.find":         "Find UI element on screen",
        "vision.click":        "Click UI element on screen",
        "memory.query":        "Query memory",
        "context.query":       "Query context",
        "automation.workflow": "Run automated workflow",
        "calendar":            "Calendar operation",
        "communication":       "Send message/email",
        "media":               "Media control",
        "system.control":      "System command",
        "coding":              "Coding assistance",
        "knowledge.question":  "Answer question",
        "general.chat":        "Respond to message",
        "unknown":             "Delegate to planner",
        "ambiguous":           "Delegate to planner",
    }
    base = _DESC.get(intent, "Execute")
    # Append first 40 chars of goal as detail
    detail = goal[:40] + ("…" if len(goal) > 40 else "")
    return f"{base}: {detail}"
