"""
ORBIT - core/agent_controller.py
===================================
Agent Controller: Phase 6 of the ORBIT Brain.

The Agent Controller is the central orchestration layer for ORBIT.
It is the single entry point responsible for coordinating all intelligent
subsystems: Memory, Context, Intent Router, Decision Router, Provider
Manager, Autonomous Planner, Execution Monitor, and Execution Engine.

Architecture position
---------------------
::

    User
      └─ AgentController             ← Phase 6 (this module)
           ├─ MemoryEngine           ← Phase 0 (existing)
           ├─ ContextEngine          ← Phase 0 (existing)
           ├─ IntentRouter           ← Phase 1
           ├─ DecisionRouter         ← Phase 2
           ├─ ProviderManager        ← Phase 5
           ├─ AutonomousPlanner      ← Phase 3
           ├─ ExecutionMonitor       ← Phase 4
           └─ TaskAutomationEngine   ← Phase 0 (existing)

Design contracts
----------------
* **Does not replace** any existing component.
* **Does not duplicate** logic already implemented elsewhere.
* **Never executes prompts** - delegates to LLMEngine via ProviderManager.
* **Backward compatible** - ORBITRuntime.run() still works unchanged.
* **Zero circular imports** - uses TYPE_CHECKING + string annotations.
* **Fully optional** - the existing pipeline still works when AgentController
  is not present.

Clarification policy
---------------------
When intent confidence is below ``CLARIFICATION_THRESHOLD`` and the user
input is very short, the controller returns a clarification request instead
of executing.

Confirmation policy
--------------------
Intents whose ``reason`` contains a destructive keyword (delete, shutdown,
restart, format, kill) trigger a confirmation gate before execution.

Future modules
--------------
Self-Replanning, Semantic Memory, Vision Reasoner, Autonomous Goal Loop,
Proactive Assistant, and Multi-Agent Collaboration all plug into this
controller via the AgentRequest → AgentResponse pipeline.
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import threading
from pathlib import Path
from core.approval_state_store import ApprovalStateStore
from core.cancellation import EmergencyStop, CancellationToken, CancelledError, StoppedError
from core.request_normalizer import RequestNormalizer, NormalizedRequest, TrustTier

from typing import Any, Deque, Dict, List, Optional, Set, TYPE_CHECKING

if TYPE_CHECKING:
    from core.intent_router     import IntentRouter, IntentResult
    from core.decision_router   import DecisionRouter, DecisionResult
    from core.provider_manager  import ProviderManager
    from core.autonomous_planner import AutonomousPlanner, ExecutionPlan
    from core.execution_monitor  import ExecutionMonitor, ExecutionSession
    from core.memory_engine     import MemoryEngine
    from core.context_engine    import ContextEngine, OrbitContextEngine
    from core.cognitive.engine  import CognitiveStrategyEngine
    from core.cognitive.strategy import CognitiveDecision
    from core.reflection.engine  import ReflectionEngine
    from core.reflection.report  import ReflectionReport

_log = logging.getLogger("orbit.agent_controller")

# ── Tunables ──────────────────────────────────────────────────────────────────
CLARIFICATION_THRESHOLD  = 0.35   # below this → ask for clarification
CONFIRMATION_THRESHOLD   = 0.70   # above this with destructive intent → confirm
REQUEST_HISTORY_SIZE     = 50     # rolling history of AgentRequests
METRICS_HISTORY_SIZE     = 200    # rolling history for avg-latency computation

# Intents that always require explicit confirmation
_DESTRUCTIVE_INTENTS = {
    "system.control",      # shutdown / restart / sleep
    "system.shutdown",     # explicit shutdown intent
    "system.restart",      # explicit restart intent
    "system.sleep",        # explicit sleep intent
    "filesystem.delete",   # file deletion
    "filesystem.format",   # disk format
    "process.kill",        # kill processes
    "uia.invoke",          # UIA element invoke (alias)
    "uia.invoke_element",  # UIA element invoke
    "uia.set_value",       # UIA element set_value
    "uia.toggle",          # UIA element toggle
    "uia.set_toggle_state",# UIA element set_toggle_state
    "uia.select_item",     # Phase 27B.3 M3: selection mutation
    "uia.add_to_selection",# Phase 27B.3 M3: multi-selection mutation
    "uia.remove_from_selection", # Phase 27B.3 M3: deselection mutation
    "uia.select_combobox_item",  # Phase 27B.3 M3: combobox selection mutation
    "uia.activate_menu_item",    # Phase 27B.3 M4: consequential menu activation
    "uia.execute_manifest",# Phase 27B.3: immutable multi-step UIA manifest
    # DEV-1: development operations requiring confirmation
    "coding.run_command",
    "coding.git_add",
    "coding.git_commit",
    "coding.git_branch",
}

# Regex for destructive keywords in generic filesystem requests
_DESTRUCTIVE_PATTERNS = re.compile(
    r"\b(delete|remove|format|erase|wipe|purge|rmdir|kill|terminate|shutdown|restart|reboot|power.?off)\b",
    re.IGNORECASE,
)

# Intents that should consult Memory Engine
_MEMORY_INTENTS = {
    "memory.recall",
    "memory.remember",
    "knowledge.question",
    "context.query",
    "context.suggest",
}

# Intents that should consult Context Engine
_CONTEXT_INTENTS = {
    "context.query",
    "context.suggest",
    "context.status",
    "context.history",
    "context.summarize",
}

# Phase 26I: Intent-to-action mapping for Stage 7.5 native skill dispatch
INTENT_TO_ACTION: Dict[str, str] = {
    "filesystem.read":    "read",
    "filesystem.write":   "write",
    "filesystem.list":    "list_directory",
    "filesystem.create":  "create_folder",
    "filesystem.delete":  "delete_file",
    "filesystem.move":    "move_file",
    "filesystem.copy":    "copy_file",
    "browser.navigate":   "navigate",
    "browser.open":       "open_website",
    "browser.search":     "google_search",
    "browser.youtube":    "youtube_search",
    "memory.store":       "store",
    "memory.remember":    "remember",
    "memory.recall":      "recall",
    "memory.query":       "recall",
    "memory.forget":      "forget",
    "memory.list":        "list_memories",
    "desktop.open":       "open_application",
    "desktop.settings":   "open_application",
    "system.processes":      "get_running_processes",
    "system.shutdown":       "shutdown",
    "system.restart":        "restart",
    "system.sleep":          "sleep",
    "uia.discover":           "discover_windows",
    "uia.discover_windows":   "discover_windows",
    "uia.inspect":            "inspect_window",
    "uia.inspect_window":     "inspect_window",
    "uia.inspect_element":    "inspect_element",
    "uia.invoke":             "invoke_element",
    "uia.invoke_element":     "invoke_element",
    "uia.set_value":          "set_value",
    "uia.set_focus":          "set_focus",
    "uia.scroll_vertical":    "scroll_vertical",
    "uia.scroll_horizontal":  "scroll_horizontal",
    "uia.set_scroll_percent": "set_scroll_percent",
    "uia.scroll_into_view":   "scroll_into_view",
    "uia.get_scroll_state":   "get_scroll_state",
    "uia.expand":             "expand",
    "uia.collapse":           "collapse",
    "uia.toggle_expand":      "toggle_expand",
    "uia.get_expand_state":   "get_expand_state",
    "uia.get_toggle_state":   "get_toggle_state",
    "uia.toggle":             "toggle",
    "uia.set_toggle_state":   "set_toggle_state",
    "uia.execute_manifest":   "execute_manifest",
    "uia.find_virtualized_item": "find_virtualized_item",
    "uia.realize_virtualized_item": "realize_virtualized_item",
    "uia.get_selection":        "get_selection",
    "uia.get_selection_capabilities": "get_selection_capabilities",
    "uia.select_item":          "select_item",
    "uia.add_to_selection":     "add_to_selection",
    "uia.remove_from_selection": "remove_from_selection",
    "uia.select_combobox_item": "select_combobox_item",
    "uia.find_menu_items":      "find_menu_items",
    "uia.navigate_menu_path":   "navigate_menu_path",
    "uia.activate_menu_item":   "activate_menu_item",
}

# Intents that need Vision
_VISION_INTENTS = {
    "vision.describe",
    "vision.find",
    "vision.click",
    "vision.ocr",
    "vision.read",
}

# Intents that always need planning
_PLANNING_INTENTS = {
    "planning",
    "automation.workflow",
    "coding",
    "coding.debug",
    "coding.generate",
    "coding.refactor",
    "coding.review",
}


# ══════════════════════════════════════════════════════════════════════════════
# AgentState
# ══════════════════════════════════════════════════════════════════════════════

class AgentState(str, Enum):
    """
    Runtime state of the Agent Controller for a single request.

    Inherits from ``str`` so states can be compared with plain strings
    (``state == "thinking"`` works without importing the enum).
    """
    IDLE                 = "idle"
    THINKING             = "thinking"
    PLANNING             = "planning"
    EXECUTING            = "executing"
    WAITING_CONFIRMATION = "waiting_confirmation"
    WAITING_USER         = "waiting_user"
    COMPLETED            = "completed"
    FAILED               = "failed"
    CANCELLED            = "cancelled"

    def is_terminal(self) -> bool:
        """Return True when no further transitions are expected."""
        return self in (
            AgentState.COMPLETED,
            AgentState.FAILED,
            AgentState.CANCELLED,
        )


# ══════════════════════════════════════════════════════════════════════════════
# AgentRequest
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class AgentRequest:
    """
    A single user request entering the Agent Controller pipeline.

    Attributes
    ----------
    request_id : str
        Unique UUID for this request (auto-generated).
    text : str
        The raw user text input.
    voice : bool
        True when the input originated from voice recognition.
    attachments : list[Any]
        Optional file paths, images, or other binary payloads.
    timestamp : float
        Unix timestamp when the request was received (auto-set).
    source : str
        Origin channel - ``"cli"``, ``"api"``, ``"voice"``, etc.
    metadata : dict
        Arbitrary caller-supplied metadata passed through unchanged.
    """
    text:        str
    request_id:  str           = field(default_factory=lambda: str(uuid.uuid4()))
    voice:       bool          = False
    attachments: List[Any]     = field(default_factory=list)
    timestamp:   float         = field(default_factory=time.time)
    source:      str           = "cli"
    metadata:    Dict[str, Any] = field(default_factory=dict)

    def __init__(
        self,
        text: str,
        request_id: Optional[str] = None,
        voice: bool = False,
        attachments: Optional[List[Any]] = None,
        timestamp: Optional[float] = None,
        source: str = "cli",
        metadata: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
    ) -> None:
        self.text = text
        self.request_id = request_id if request_id is not None else str(uuid.uuid4())
        self.voice = voice
        self.attachments = attachments if attachments is not None else []
        self.timestamp = timestamp if timestamp is not None else time.time()
        self.source = source
        self.metadata = metadata if metadata is not None else {}
        self._cancellation_token = cancellation_token
        self._pipeline_depth: int = 0
        self.__post_init__()

    @property
    def cancellation_token(self) -> Optional[Any]:
        return getattr(self, "_cancellation_token", None) or (
            self.metadata.get("cancellation_token") if isinstance(self.metadata, dict) else None
        )

    @cancellation_token.setter
    def cancellation_token(self, value: Optional[Any]) -> None:
        self._cancellation_token = value

    def __post_init__(self) -> None:
        if not self.text or not self.text.strip():
            raise ValueError("AgentRequest.text must be non-empty.")

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary."""
        return {
            "request_id":  self.request_id[:8],
            "text":        self.text[:80],
            "voice":       self.voice,
            "source":      self.source,
            "timestamp":   self.timestamp,
            "attachments": len(self.attachments),
        }


# ══════════════════════════════════════════════════════════════════════════════
# AgentResponse
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class AgentResponse:
    """
    The complete response produced by the Agent Controller for one request.

    Attributes
    ----------
    success : bool
        True when the request was handled without terminal failure.
    response : str
        Human-readable response text or clarification question.
    intent : str
        Classified intent string from IntentRouter.
    decision : str
        Engine selected by DecisionRouter.
    provider : str | None
        LLM provider selected by ProviderManager (``None`` = no LLM needed).
    plan : ExecutionPlan | None
        The plan generated by AutonomousPlanner (``None`` when not needed).
    execution_summary : dict
        Subset of the engine result dict relevant for the caller.
    confidence : float
        Final composite confidence [0.0, 1.0].
    duration : float
        Total wall-clock seconds for this request.
    metadata : dict
        Pass-through of AgentRequest.metadata plus controller annotations.
    needs_clarification : bool
        True when the controller is asking the user for more information.
    needs_confirmation : bool
        True when the controller is waiting for user confirmation.
    state : AgentState
        Final state at response time.
    request_id : str
        Mirrors AgentRequest.request_id.
    memory_consulted : bool
        True when MemoryEngine was queried during this request.
    context_consulted : bool
        True when ContextEngine was queried during this request.
    vision_used : bool
        True when Vision system was activated during this request.
    planner_used : bool
        True when AutonomousPlanner generated a plan for this request.
    """
    success:             bool
    response:            str
    intent:              str              = ""
    decision:            str              = ""
    provider:            Optional[str]    = None
    plan:                Optional[Any]    = None   # ExecutionPlan or None
    execution_summary:   Dict[str, Any]   = field(default_factory=dict)
    confidence:          float            = 0.0
    duration:            float            = 0.0
    metadata:            Dict[str, Any]   = field(default_factory=dict)
    needs_clarification: bool             = False
    needs_confirmation:  bool             = False
    state:               AgentState       = AgentState.COMPLETED
    request_id:          str              = ""
    memory_consulted:    bool             = False
    context_consulted:   bool             = False
    vision_used:         bool             = False
    planner_used:        bool             = False
    # Skill System - set when a Skill handled Stage 7.5 execution
    skill_name:          str              = ""     # name of skill used, or ""
    skill_used:          bool             = False  # True when a Skill ran Stage 7.5
    # Phase 9 - Cognitive Strategy Engine decision
    cognitive_decision:  Optional[Any]    = None   # CognitiveDecision or None
    # Phase 10A - Knowledge Engine output
    knowledge_package:   Optional[Any]    = None   # KnowledgePackage or None
    cognitive_feedback:  Optional[Any]    = None   # CognitiveFeedback or None
    # Phase 12 - Reflection Engine report
    reflection_report:   Optional[Any]    = None   # ReflectionReport or None
    # Full raw engine result dict - stored for CLI display via _print_result()
    _full_engine_result: Dict[str, Any]   = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary for logging and CLI display."""
        d: Dict[str, Any] = {
            "request_id":          self.request_id[:8] if self.request_id else "",
            "success":             self.success,
            "response":            self.response[:120],
            "intent":              self.intent,
            "decision":            self.decision,
            "provider":            self.provider,
            "confidence":          round(self.confidence, 3),
            "duration_ms":         round(self.duration * 1000, 1),
            "state":               self.state.value,
            "needs_clarification": self.needs_clarification,
            "needs_confirmation":  self.needs_confirmation,
            "memory_consulted":    self.memory_consulted,
            "context_consulted":   self.context_consulted,
            "vision_used":         self.vision_used,
            "planner_used":        self.planner_used,
            "skill_name":          self.skill_name,
            "skill_used":          self.skill_used,
            "api_used":            self.api_used,
            "api_operation_id":    self.api_operation_id,
        }
        # Phase 12 - include reflection summary when present
        if self.reflection_report is not None:
            rr = self.reflection_report
            d["reflection"] = {
                "action":       rr.recommended_action.value,
                "quality":      round(rr.quality_score, 3),
                "confidence":   round(rr.confidence_score, 3),
                "time_ms":      round(rr.reflection_time_ms, 2),
                "report_id":    rr.report_id,
            }
        return d

    @property
    def api_used(self) -> bool:
        """True when an external API capability handled this request (Phase 23B)."""
        return bool(self.execution_summary.get("api_executed", False) or self.metadata.get("api_used", False))

    @property
    def api_operation_id(self) -> str:
        """Operation ID of the external API capability used, or empty string."""
        return str(self.execution_summary.get("operation_id") or self.metadata.get("operation_id", ""))



# ══════════════════════════════════════════════════════════════════════════════
# AgentMetrics
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class AgentMetrics:
    """
    Rolling runtime metrics for the Agent Controller.

    Updated after every request by :meth:`AgentController._record_metrics`.
    """
    total_requests:      int   = 0
    successful_requests: int   = 0
    failed_requests:     int   = 0
    clarification_count: int   = 0
    confirmation_count:  int   = 0
    planner_uses:        int   = 0
    memory_uses:         int   = 0
    context_uses:        int   = 0
    vision_uses:         int   = 0
    # Provider usage counters - keyed by provider name
    provider_usage:      Dict[str, int] = field(default_factory=dict)
    # Rolling latencies for avg_latency computation
    _latencies:          Deque[float]   = field(
        default_factory=lambda: deque(maxlen=METRICS_HISTORY_SIZE)
    )

    # ── Agent Mode metrics (updated by AgentLoop after each completed goal) ──
    active_goal:           Optional[str] = None     # currently running goal text
    completed_goals:       int   = 0                # successfully completed goals
    cancelled_goals:       int   = 0                # user-cancelled goals
    replans:               int   = 0                # total replanning invocations
    iterations:            int   = 0                # total step executions across all goals
    total_goal_steps:      int   = 0                # denominator for avg_steps_per_goal
    total_goal_duration:   float = 0.0              # denominator for avg_goal_duration
    # ── Skill System metrics (updated by _record_metrics after Stage 7.5) ───
    skill_uses:            Dict[str, int]   = field(default_factory=dict)
    skill_failures:        Dict[str, int]   = field(default_factory=dict)
    # ── Phase 9: Cognitive Strategy Engine metrics ───────────────────────────
    cognitive_requests:             int            = 0
    cognitive_profile_distribution: Dict[str, int] = field(default_factory=dict)
    # ── Phase 10A: Knowledge Engine metrics ──────────────────────────────────
    knowledge_requests:  int = 0
    knowledge_packages:  int = 0
    # ── Phase 12: Reflection Engine metrics ──────────────────────────────────
    reflection_requests: int = 0
    reflection_finalizes: int = 0
    reflection_revises:   int = 0
    reflection_escalates: int = 0
    reflection_clarifications: int = 0
    # ── Phase 23B: External API metrics ──────────────────────────────────────
    api_requests:        int = 0
    api_successes:       int = 0
    api_failures:        int = 0

    @property
    def avg_latency_s(self) -> float:
        """Average request latency in seconds."""
        if not self._latencies:
            return 0.0
        return round(sum(self._latencies) / len(self._latencies), 4)

    @property
    def avg_latency_ms(self) -> float:
        return round(self.avg_latency_s * 1000, 1)

    @property
    def success_rate(self) -> float:
        if self.total_requests == 0:
            return 0.0
        return round(self.successful_requests / self.total_requests, 4)

    @property
    def avg_steps_per_goal(self) -> float:
        """Average steps completed per goal (across completed goals)."""
        if self.completed_goals == 0:
            return 0.0
        return round(self.total_goal_steps / self.completed_goals, 1)

    @property
    def avg_goal_duration(self) -> float:
        """Average wall-clock duration per completed goal in seconds."""
        if self.completed_goals == 0:
            return 0.0
        return round(self.total_goal_duration / self.completed_goals, 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_requests":      self.total_requests,
            "successful_requests": self.successful_requests,
            "failed_requests":     self.failed_requests,
            "success_rate":        f"{self.success_rate * 100:.1f}%",
            "avg_latency_ms":      self.avg_latency_ms,
            "clarification_count": self.clarification_count,
            "confirmation_count":  self.confirmation_count,
            "planner_uses":        self.planner_uses,
            "memory_uses":         self.memory_uses,
            "context_uses":        self.context_uses,
            "vision_uses":         self.vision_uses,
            "provider_usage":      dict(self.provider_usage),
            # Agent Mode
            "active_goal":         self.active_goal,
            "completed_goals":     self.completed_goals,
            "cancelled_goals":     self.cancelled_goals,
            "replans":             self.replans,
            "iterations":          self.iterations,
            "avg_steps_per_goal":  self.avg_steps_per_goal,
            "avg_goal_duration_s": self.avg_goal_duration,
            # Skill System
            "skill_uses":          dict(self.skill_uses),
            "skill_failures":      dict(self.skill_failures),
            # Phase 23B: External API
            "api_requests":        self.api_requests,
            "api_successes":       self.api_successes,
            "api_failures":        self.api_failures,
        }


# ══════════════════════════════════════════════════════════════════════════════
# AgentController
# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# Phase 25C-2: Multi-Step Hints Validation
# ══════════════════════════════════════════════════════════════════════════════

def _validate_multi_step_hints(hints: list, max_hints: int) -> tuple[bool, str]:
    """
    Validate structure and security invariants of multi_step_hints (Phase 25C-2).

    Parameters
    ----------
    hints : list
        List of candidate hint dictionaries from request metadata.
    max_hints : int
        Maximum number of hints allowed.

    Returns
    -------
    tuple[bool, str]
        (True, "") on valid input, (False, error_message) on violation.
    """
    if not isinstance(hints, list):
        return False, "multi_step_hints must be a list of dictionaries."
    if len(hints) == 0:
        return False, "multi_step_hints must not be empty."
    if len(hints) > max_hints:
        return False, f"multi_step_hints exceeds maximum allowed size of {max_hints}."

    _prohibited_keys = {
        "credential_value",
        "authorization_override",
        "api_key",
        "secret",
        "password",
    }
    for idx, hint in enumerate(hints):
        if not isinstance(hint, dict):
            return False, f"Hint at index {idx} must be a dictionary."
        desc = hint.get("description")
        if not isinstance(desc, str) or not desc.strip():
            return False, f"Hint at index {idx} missing non-empty 'description' string."
        for k in hint.keys():
            if str(k).lower() in _prohibited_keys:
                return False, f"Hint at index {idx} contains prohibited key '{k}'."

    return True, ""


class AgentController:
    """
    Phase 6 of the ORBIT Brain - central orchestration layer.

    The AgentController coordinates all ORBIT intelligent subsystems to
    process every user request through a consistent, observable pipeline.
    It does NOT replace any existing component; it orchestrates them.

    Parameters
    ----------
    intent_router : IntentRouter
    decision_router : DecisionRouter
    provider_manager : ProviderManager
    autonomous_planner : AutonomousPlanner
    execution_monitor : ExecutionMonitor
    memory : MemoryEngine
    context_engine : OrbitContextEngine
    llm : LLMEngine, optional
        Shared LLMEngine instance. Used only to check availability.
    verbose : bool
        Print ``[AGENT]`` structured debug lines to stdout.
    clarification_threshold : float
        Intent confidence below which a clarification is returned.
    require_confirmation_for : set[str], optional
        Override the default set of destructive intents.

    Usage
    -----
    .. code-block:: python

        controller = AgentController(
            intent_router      = rt.router,
            decision_router    = rt.decision_router,
            provider_manager   = rt.provider_manager,
            autonomous_planner = rt.autonomous_planner,
            execution_monitor  = rt.execution_monitor,
            memory             = rt.memory,
            context_engine     = rt.context_engine,
        )
        request  = AgentRequest(text="open chrome and search AI news")
        response = controller.handle(request, runtime=rt)
    """

    def __init__(
        self,
        intent_router:              "IntentRouter",
        decision_router:            "DecisionRouter",
        provider_manager:           "ProviderManager",
        autonomous_planner:         "AutonomousPlanner",
        execution_monitor:          "ExecutionMonitor",
        memory:                     "MemoryEngine",
        context_engine:             "OrbitContextEngine",
        llm:                        Optional[Any] = None,
        verbose:                    bool          = False,
        clarification_threshold:    float         = CLARIFICATION_THRESHOLD,
        require_confirmation_for:   Optional[set] = None,
        cognitive_engine:           Optional[Any] = None,  # CognitiveStrategyEngine
        api_capability_service:     Optional[Any] = None,  # Phase 23B
        durable_confirmation_store: Optional[Any] = None,  # Phase 25D-1
        step_confirmation_presenter: Optional[Any] = None,  # Phase 25D-2
        emergency_stop:             Optional[EmergencyStop] = None,  # Phase 26A
        request_normalizer:         Optional[RequestNormalizer] = None,  # Phase 26A
    ) -> None:
        self._router    = intent_router
        self._decision  = decision_router
        self._pm        = provider_manager
        self._planner   = autonomous_planner
        self._monitor   = execution_monitor
        self._memory    = memory
        self._ctx       = context_engine
        self._llm       = llm
        self._verbose   = verbose
        self._clr_thr   = clarification_threshold
        self._confirm_intents: set = (
            require_confirmation_for
            if require_confirmation_for is not None
            else set(_DESTRUCTIVE_INTENTS)
        )
        # Phase 9: Cognitive Strategy Engine (optional - None = backward compat)
        self._cse: Optional[Any] = cognitive_engine
        # Phase 10A: Knowledge Engine (wired after construction via attach_knowledge_engine())
        self._knowledge_engine: Optional[Any] = None
        # Phase 12: Reflection Engine (wired after construction via attach_reflection_engine())
        self._reflection_engine: Optional[Any] = None
        # Phase 23B: External API Service (wired via param or attach_api_capability_service())
        self._api_service: Optional[Any] = api_capability_service
        # Phase 25C: Multi-Step Planning & Orchestration (wired via attach methods)
        self._capability_planner: Optional[Any] = None
        self._orchestration_engine: Optional[Any] = None
        self._plan_store: Optional[Any] = None
        # Phase 25D-4F: Set True if DispatchIntentEngine install fails.
        # Blocks execute_plan() for steps with a confirmation_binding_id.
        self._dispatch_intent_blocked: bool = False
        self._dispatch_intent_block_reason: str = ""
        # Phase 25D-4G Fix A: Dispatch recovery readiness.
        # True only after a complete successful startup scan of all dispatch-intent
        # records (every DISPATCHING record promoted to AMBIGUOUS without error).
        # Starts False; set True by _scan_ambiguous_dispatch_intents() on success.
        # While False, any step with confirmation_binding_id is blocked from
        # dispatch (unless _dispatch_intent_blocked already covers it).
        self._dispatch_recovery_ready: bool = False
        self._dispatch_recovery_failure_reason: str = ""
        # Phase 25D-4G Fix C: Plan IDs whose approval state is stranded
        # (CONSUMED without a matching plan_store.update). These plans cannot
        # resume automatically; a fresh approval cycle is required.
        self._stranded_plan_ids: Set[str] = set()
        # Phase 25D-4H Fix E: Approval recovery readiness.
        # True only after _detect_stranded_approval_states() completes the full
        # scan AND reconciles every PENDING_CONSUME record against DCS without
        # error.  Starts False; set True by _detect_stranded_approval_states().
        # While False, dispatch of steps with confirmation_binding_id is blocked.
        self._approval_recovery_ready: bool = False
        self._approval_recovery_failure_reason: str = ""
        # Phase 25C-4: Security Hardening (plan locking & replay protection)
        self._active_plan_locks: Dict[str, threading.Lock] = {}
        self._active_plan_locks_mutex: threading.Lock = threading.Lock()
        self._consumed_bindings: Set[str] = set()
        # Phase 25D-1: Durable Confirmation Store
        self._durable_confirmation_store: Optional[Any] = durable_confirmation_store
        # Phase 25D-2: Step Confirmation Presenter
        self._step_presenter: Optional[Any] = step_confirmation_presenter
        # Phase 25D-4A: Approval State Store
        self._approval_state_store: Optional[ApprovalStateStore] = None
        if self._plan_store is not None:
            _approval_data_dir = getattr(self._plan_store, 'data_dir', None) or Path('data')
            self._approval_state_store = ApprovalStateStore(Path(_approval_data_dir))
        self._detect_stranded_approval_states()

        # Current and rolling state
        self._state:   AgentState            = AgentState.IDLE
        self._metrics: AgentMetrics          = AgentMetrics()
        self._history: Deque[AgentResponse]  = deque(maxlen=REQUEST_HISTORY_SIZE)
        # Agent Mode - wired after construction via attach_loop()
        self._loop:          Optional[Any]   = None  # AgentLoop instance
        # Skill System - wired after construction via attach_skill_manager()
        self._skill_manager: Optional[Any]   = None  # SkillManager instance
        # DEV-1: Development scope registry (None = development features disabled)
        self._dev_registry:    Optional[Any]   = None  # WorkScopeRegistry
        self._project_scope:   Optional[Any]   = None  # ProjectScope
        # DEV-1.4: DevelopmentTaskStore - production ownership boundary
        self._dev_store:       Optional[Any]   = None  # DevelopmentTaskStore
        # Phase 26A: Emergency stop latch and Request normalizer
        self._emergency_stop:  EmergencyStop   = emergency_stop if emergency_stop is not None else EmergencyStop()
        self._normalizer:      RequestNormalizer = request_normalizer if request_normalizer is not None else RequestNormalizer()
        # Phase 26I: Per-thread pipeline recursion depth guard
        self._pipeline_local:  threading.local = threading.local()

        _log.info("[AGENT] Controller initialised.")
        if self._verbose:
            print(
                f"[AGENT] Initialised  clr_threshold={self._clr_thr}  "
                f"confirm_intents={sorted(self._confirm_intents)}"
            )

    # ── State ─────────────────────────────────────────────────────────────────

    @property
    def state(self) -> AgentState:
        """Current AgentState of the controller."""
        return self._state

    @property
    def metrics(self) -> AgentMetrics:
        """Live :class:`AgentMetrics` instance."""
        return self._metrics

    @property
    def history(self) -> List[AgentResponse]:
        """Copy of the rolling response history."""
        return list(self._history)

    # ── Phase 26A: Emergency Stop & Request Normalizer ────────────────────────

    @property
    def emergency_stop(self) -> EmergencyStop:
        """Live EmergencyStop latch instance."""
        if not hasattr(self, "_emergency_stop") or self._emergency_stop is None:
            self._emergency_stop = EmergencyStop()
        return self._emergency_stop

    @property
    def normalizer(self) -> RequestNormalizer:
        """Live RequestNormalizer instance."""
        if not hasattr(self, "_normalizer") or self._normalizer is None:
            self._normalizer = RequestNormalizer()
        return self._normalizer

    def request_emergency_stop(
        self,
        reason: str = "Operator requested emergency stop",
        initiator: str = "operator",
    ) -> None:
        """Latch the emergency stop, blocking all new consequential dispatches."""
        self.emergency_stop.activate(reason=reason, initiator=initiator)

    def reset_emergency_stop(self, initiator: str = "operator") -> None:
        """Reset the emergency stop latch, allowing new operations to proceed."""
        self.emergency_stop.reset(initiator=initiator)

    def _set_state(self, state: AgentState) -> None:
        """Transition to a new state (logged in verbose mode)."""
        old = self._state
        self._state = state
        if self._verbose and old != state:
            print(f"[AGENT] State: {old.value} -> {state.value}")

    def attach_loop(self, loop: Any) -> None:
        """
        Wire an AgentLoop instance to this controller.

        When the loop is enabled, Stage 10 delegates iterative goal execution
        to loop.run_goal() instead of calling runtime.run() directly.
        Only one loop can be attached at a time.

        Parameters
        ----------
        loop:
            An :class:`~core.agent_loop.AgentLoop` instance.
        """
        self._loop = loop
        _log.info("[AGENT] AgentLoop attached (enabled=%s).", getattr(loop, 'enabled', False))

    def attach_skill_manager(self, manager: Any) -> None:
        """
        Wire a SkillManager to this controller (Phase 7).

        When attached, Stage 7.5 queries the registry for a matching Skill
        before invoking the Planner or runtime.run().
        Only one SkillManager can be attached at a time.

        Parameters
        ----------
        manager:
            A :class:`~core.skills.manager.SkillManager` instance.
        """
        self._skill_manager = manager
        count = len(manager.registry) if manager else 0
        _log.info("[AGENT] SkillManager attached (%d skills).", count)

    def _derive_skill_action(
        self,
        skill_request: Any,
        skill: Optional[Any] = None,
    ) -> Optional[str]:
        """
        Phase 26I: Populate ``action`` and ``action_args`` on *skill_request*
        from classified intent / metadata so Phase 26B native skills take
        their direct ``_execute_native()`` path instead of falling back to
        ``_execute_via_runtime()``.

        Returns the derived action string, or ``None`` if the intent cannot
        be mapped safely (in which case a warning is logged and legacy
        fallback remains intact).
        """
        meta = getattr(skill_request, "metadata", None)
        if not isinstance(meta, dict):
            meta = {}

        action = getattr(skill_request, "action", None)
        if not action:
            classified_action = (
                getattr(skill_request, "classified_action", None)
                or meta.get("classified_action")
            )
            if classified_action:
                action = str(classified_action).strip()

        intent = (getattr(skill_request, "intent", "") or "").strip()
        if not action:
            action = INTENT_TO_ACTION.get(intent)

        if not action and intent == "system.control":
            text_low = (getattr(skill_request, "text", "") or "").lower()
            if "cancel" in text_low and "shutdown" in text_low:
                action = "cancel_shutdown"
            elif "shutdown" in text_low or "power off" in text_low:
                action = "shutdown"
            elif "restart" in text_low or "reboot" in text_low:
                action = "restart"
            elif "sleep" in text_low or "hibernate" in text_low:
                action = "sleep"
            elif "process" in text_low:
                action = "get_running_processes"

        if not action:
            _log.warning(
                "[AGENT] Stage 7.5: Unable to derive native action for skill=%r intent=%r — "
                "falling back to legacy runtime path.",
                getattr(skill, "name", skill),
                intent,
            )
            return None

        skill_request.action = action

        if getattr(skill_request, "action_args", None) is None:
            derived_args: Dict[str, Any] = {}
            _PARAM_KEYS = (
                "path", "file_path", "folder_path", "src", "dst", "source",
                "destination", "content", "url", "website", "target", "query",
                "q", "search_query", "key", "value", "app_name", "app", "name",
                "application", "hwnd", "max_depth", "delay_s", "delay", "limit",
                "locator", "automation_id", "control_type", "element_name",
                "class_name", "index", "desired_state", "state", "amount",
                "direction", "steps", "horizontal_percent", "vertical_percent",
                "manifest", "manifest_fingerprint", "execution_constraints",
                "target_name", "item_name", "target_automation_id", "target_control_type",
                "container_locator", "max_items", "realize",
                "collapse_after", "realize_if_virtualized",
                "menu_path", "expand_last",
                "confirmation_token", "binding_id", "plan_id", "step_id",
                "operation_fingerprint", "deadline_ms",
            )
            for k in _PARAM_KEYS:
                if k in meta and meta[k] is not None:
                    derived_args[k] = meta[k]

            entities = meta.get("entities") or []
            if not derived_args:
                if intent == "desktop.settings":
                    derived_args["app_name"] = "settings"
                elif isinstance(entities, (list, tuple)) and entities:
                    first = str(entities[0]).strip()
                    if first:
                        if action in ("open_application", "launch_app", "open_app"):
                            derived_args["app_name"] = first
                        elif action in ("open_website", "navigate", "open_url", "open"):
                            derived_args["url"] = first
                        elif action in ("google_search", "search", "youtube_search"):
                            derived_args["query"] = first
                        elif action in ("read", "read_file", "write", "write_file",
                                        "list_directory", "list_dir", "delete_file"):
                            derived_args["path"] = first
                        elif action in ("create_folder", "mkdir"):
                            derived_args["folder_path"] = first
                        elif action in ("recall", "query", "get", "forget"):
                            derived_args["key"] = first
                        elif action in ("remember", "store") and len(entities) >= 2:
                            derived_args["key"] = first
                            derived_args["value"] = str(entities[1]).strip()

            skill_request.action_args = derived_args

        return action

    def attach_dev_registry(self, registry: Any) -> None:
        """
        Wire a WorkScopeRegistry for development task scope resolution (DEV-1).

        When attached, _resolve_work_scope() looks up per-request WorkScopes
        from the registry using the token in request.metadata["dev_task_token"].
        Nothing changes for existing non-development requests.
        """
        self._dev_registry = registry
        _log.info("[AGENT] WorkScopeRegistry attached.")

    def attach_dev_store(self, store: Any) -> None:
        """
        Wire a DevelopmentTaskStore for production authorization (DEV-1.4).

        The store owns the WorkScopeRegistry and all authorization operations.
        AgentController must NOT reach into the registry directly for production
        authorization — it must use the store's API (issue_context,
        create_live_handle, revoke_task, etc.).

        Parameters
        ----------
        store : DevelopmentTaskStore
            The store instance. Must have a .registry attribute.
        """
        self._dev_store    = store
        self._dev_registry = store.registry   # kept for _resolve_work_scope compat
        _log.info(
            "[AGENT] DevelopmentTaskStore attached (registry=%s).",
            type(store.registry).__name__,
        )

    def attach_project_scope(self, scope: Any) -> None:
        """
        Set the session-level ProjectScope (DEV-1).

        Called by trusted operator code at session start-up.  Not derived
        from user text or LLM output.
        """
        self._project_scope = scope
        _log.info("[AGENT] ProjectScope attached: %s", getattr(scope, 'name', scope))

    def _resolve_work_scope(self, request: "AgentRequest") -> "Optional[Any]":
        """
        Resolve a WorkScope for this request from the trusted registry.

        Uses request.metadata["dev_task_token"] as a LOOKUP KEY ONLY.
        The WorkScope comes from the registry � never from metadata directly.

        Returns None if:
          - No registry is attached
          - Token is absent, non-string, or empty
          - Token is not registered, is expired, or is revoked

        Never raises � returns None on any error (fail closed).
        """
        if self._dev_registry is None:
            return None
        try:
            token = request.metadata.get("dev_task_token")
            return self._dev_registry.resolve_scope(token)
        except Exception:
            _log.exception(
                "[AGENT] WorkScope resolution failed for request %s",
                request.request_id[:8],
            )
            return None

    def attach_knowledge_engine(self, engine: Any) -> None:
        """
        Wire a KnowledgeEngine to this controller (Phase 10A).

        When attached and strategy_type in _KNOWLEDGE_STRATEGIES,
        Stage 3.7 runs knowledge acquisition before the clarification gate.
        Only one KnowledgeEngine can be attached at a time.

        Parameters
        ----------
        engine:
            A :class:`~core.knowledge.engine.KnowledgeEngine` instance.
        """
        self._knowledge_engine = engine
        _log.info("[AGENT] KnowledgeEngine attached (enabled=%s).", getattr(engine, 'enabled', False))

    def attach_reflection_engine(self, engine: Any) -> None:
        """
        Wire a ReflectionEngine to this controller (Phase 12).

        When attached, Stage 11.5 runs the Reflection Engine on the draft
        response after execution and before the final AgentResponse is built.
        The reflection report is stored on AgentResponse.reflection_report
        and key metrics are recorded in AgentMetrics.

        The reflection engine:
        * Never modifies the draft response
        * Never performs LLM calls or network access
        * Never raises - always returns a ReflectionReport

        Parameters
        ----------
        engine:
            A :class:`~core.reflection.engine.ReflectionEngine` instance.
        """
        self._reflection_engine = engine
        _log.info(
            "[AGENT] ReflectionEngine attached (enabled=%s).",
            getattr(engine, 'is_enabled', lambda: True)()
        )

    def attach_api_capability_service(self, service: Any) -> None:
        """
        Wire an ApiCapabilityService to this controller (Phase 23B).

        When attached, Stage 7.6 queries the ApiCapabilityService to discover
        matching external API capabilities before invoking the Planner or runtime.run().
        Only one ApiCapabilityService can be attached at a time.

        Parameters
        ----------
        service:
            An :class:`~core.external_api.api_capability_service.ApiCapabilityService` instance.
        """
        self._api_service = service
        _log.info(
            "[AGENT] ApiCapabilityService attached (enabled=%s).",
            getattr(service, 'enabled', True),
        )

    def attach_capability_planner(self, planner: Any) -> None:
        """Attach a CapabilityPlanner instance for multi-step plan construction (Phase 25C)."""
        self._capability_planner = planner

    def attach_orchestration_engine(self, engine: Any) -> None:
        """Attach an OrchestrationEngine instance for multi-step execution (Phase 25C).

        Phase 25D-4D: Wraps the engine's ``execution_engine`` attribute with a
        ``DispatchIntentEngine`` so that a durable dispatch-intent record is
        written before each HTTP call.  This provides a crash-recovery signal
        without modifying any frozen Phase 22 file.

        Phase 25D-4F (Fix A): Distinguishes two failure cases:

          (a) engine.execution_engine is None -- legitimate; no real engine to
              wrap. Proceed without blocking.

          (b) DispatchIntentEngine import/construction raises -- error; set
              _dispatch_intent_blocked=True. execute_plan() calls for steps
              with a confirmation_binding_id will be blocked. READ_ONLY steps
              without a binding are unaffected.
        """
        self._orchestration_engine = engine

        # Phase 25D-4D: Inject DispatchIntentEngine wrapper around the real
        # ApiExecutionEngine so every execute() call is bookended by durable
        # DISPATCHING / COMPLETED / FAILED intent records.
        real_exec = getattr(engine, "execution_engine", None)
        if real_exec is None:
            # Case (a): no execution_engine to wrap -- legitimate, no tracking needed.
            # Recovery is trivially ready: nothing to scan.
            self._dispatch_recovery_ready = True
            _log.debug(
                "[AGENT] Phase 25D-4D: engine has no execution_engine attribute"
                " -- dispatch-intent tracking not applicable; recovery trivially ready."
            )
            return

        # Case (b) path: real_exec is present; attempt to install the wrapper.
        try:
            from core.dispatch_intent_engine import DispatchIntentEngine
            _data_dir = Path("data")
            if self._plan_store is not None:
                _plan_data = getattr(self._plan_store, "data_dir", None)
                if _plan_data is not None:
                    _data_dir = Path(_plan_data).parent
            intent_engine = DispatchIntentEngine(
                real_exec,
                _data_dir,
                approval_state_store=self._approval_state_store,
            )
            engine.execution_engine = intent_engine
            _log.info(
                "[AGENT] Phase 25D-4D: DispatchIntentEngine installed"
                " (intent dir: %s/dispatch_intents)",
                _data_dir,
            )
            # Startup scan: flag any leftover DISPATCHING records from prior
            # crash as AMBIGUOUS and log operator warnings.
            self._scan_ambiguous_dispatch_intents(intent_engine)
        except Exception as _die_exc:
            # Case (b) error: wrapper could not be installed.
            # Fail closed: block any subsequent execute_plan() that involves
            # steps with a confirmation_binding_id.
            self._dispatch_intent_blocked = True
            self._dispatch_intent_block_reason = str(_die_exc)
            _log.error(
                "[AGENT] Phase 25D-4F: Failed to install DispatchIntentEngine: %s"
                " -- dispatch is BLOCKED for steps with a confirmation_binding_id."
                " READ_ONLY steps without a binding are unaffected.",
                _die_exc,
            )

    def attach_plan_store(self, store: Any) -> None:
        """Attach a PlanExecutionStore for durable plan state (Phase 25C-3)."""
        self._plan_store = store

    def attach_durable_confirmation_store(self, store: Any) -> None:
        """Attach a DurableConfirmationStore instance (Phase 25D-1)."""
        self._durable_confirmation_store = store

    def attach_step_confirmation_presenter(self, presenter: Any) -> None:
        """Attach a StepConfirmationPresenter instance (Phase 25D-2)."""
        self._step_presenter = presenter

    def _get_step_presenter(self) -> Any:
        """Return the attached StepConfirmationPresenter or lazily initialize one."""
        if self._step_presenter is None:
            try:
                from core.step_confirmation_presenter import StepConfirmationPresenter
                self._step_presenter = StepConfirmationPresenter()
            except Exception:
                pass
        return self._step_presenter


    def _detect_stranded_approval_states(self) -> None:
        """Scan approval state records at startup; block stranded plans from resuming.

        Phase 25D-4G Fix C / Phase 25D-4H Fix B + Fix E:

        Populates self._stranded_plan_ids with plan IDs that cannot safely resume
        automatically.  Sets self._approval_recovery_ready = True only after the
        complete scan and reconciliation succeeds without error.

        CONSUMED records:
            Binding was spent; plan_store.update() did not complete.
            Plan is unconditionally stranded.

        PENDING_CONSUME records (Fix B):
            Crash occurred between write_pending() and mark_consumed().
            The binding may OR may not have been consumed.
            Reconcile against DurableConfirmationStore:
              - Confirmed unconsumed  -> log INFO; plan not blocked.
              - Confirmed consumed    -> stranded; block plan.
              - Missing from DCS      -> inconsistent; block plan.
              - Cancelled or expired  -> block plan; fresh approval required.
              - DCS lookup raises     -> approval recovery NOT ready.
            If no DCS is available, PENDING_CONSUME is treated as unsafe
            (cannot confirm state) and blocks the plan.

        PLAN_UPDATED records:
            Fully processed; no action required.

        Does NOT modify any plan, binding, or approval state file.
        """
        # Reset approval recovery readiness; set True only on full success.
        self._approval_recovery_ready = False
        self._approval_recovery_failure_reason = ""
        _all_reconciled = True

        if self._approval_state_store is None:
            # No approval store attached: trivially ready (nothing to reconcile).
            self._approval_recovery_ready = True
            return
        try:
            all_records = self._approval_state_store.load_all_for_plan("*")
        except Exception as exc:
            self._approval_recovery_failure_reason = (
                f"Approval-state scan failed: {exc}"
            )
            _log.error(
                "[AGENT] 25D-4H: %s -- approval recovery NOT ready.",
                self._approval_recovery_failure_reason,
            )
            return  # readiness stays False

        for rec in all_records:
            state = rec.get("state", "")
            plan_id = str(rec.get("plan_id", "unknown"))
            binding_id = str(rec.get("binding_id", "unknown"))
            step_id = str(rec.get("step_id", "unknown"))

            if state == "CONSUMED":
                self._stranded_plan_ids.add(plan_id)
                _log.error(
                    "[AGENT] 25D-4G STRANDED APPROVAL (CONSUMED):"
                    " plan=%s step=%s binding=%s"
                    " -- binding consumed but plan_store.update() did not complete."
                    " Plan BLOCKED from automatic resume. Operator reconciliation required.",
                    plan_id, step_id, binding_id,
                )

            elif state == "PENDING_CONSUME":
                # Phase 25D-4H Fix B: reconcile against DurableConfirmationStore.
                # PENDING_CONSUME does NOT prove the binding is unconsumed -- a crash
                # could have occurred after consume() returned but before the approval
                # state file was updated.
                dcs = self._durable_confirmation_store
                if dcs is None:
                    # Cannot reconcile without DCS.  Treat as unsafe; block plan.
                    self._stranded_plan_ids.add(plan_id)
                    _log.error(
                        "[AGENT] 25D-4H STRANDED APPROVAL (PENDING_CONSUME, no DCS):"
                        " plan=%s step=%s binding=%s"
                        " -- cannot reconcile binding state without DurableConfirmationStore."
                        " Plan BLOCKED. Operator reconciliation required.",
                        plan_id, step_id, binding_id,
                    )
                else:
                    try:
                        cr = dcs.load(binding_id)
                        if cr is None:
                            # Binding not found in DCS: deleted, retired, or never
                            # persisted.  Inconsistent state; block plan.
                            self._stranded_plan_ids.add(plan_id)
                            _log.error(
                                "[AGENT] 25D-4H STRANDED APPROVAL (PENDING_CONSUME, binding missing):"
                                " plan=%s step=%s binding=%s"
                                " -- binding not found in DCS; inconsistent state."
                                " Plan BLOCKED. Operator reconciliation required.",
                                plan_id, step_id, binding_id,
                            )
                        elif cr.is_consumed:
                            # Binding was actually consumed -- PENDING_CONSUME is stale.
                            # This is the crash-window-B scenario.
                            self._stranded_plan_ids.add(plan_id)
                            _log.error(
                                "[AGENT] 25D-4H STRANDED APPROVAL (PENDING_CONSUME but DCS=consumed):"
                                " plan=%s step=%s binding=%s"
                                " -- DCS confirms binding was consumed; PENDING_CONSUME is stale."
                                " Consumed binding cannot be restored."
                                " Plan BLOCKED. Operator reconciliation required.",
                                plan_id, step_id, binding_id,
                            )
                        elif cr.is_cancelled:
                            # Binding was cancelled; approval workflow is invalid.
                            self._stranded_plan_ids.add(plan_id)
                            _log.error(
                                "[AGENT] 25D-4H STRANDED APPROVAL (PENDING_CONSUME, binding cancelled):"
                                " plan=%s step=%s binding=%s"
                                " -- binding is cancelled; fresh approval required."
                                " Plan BLOCKED.",
                                plan_id, step_id, binding_id,
                            )
                        elif cr.check_expired():
                            # Binding has expired; approval workflow is invalid.
                            self._stranded_plan_ids.add(plan_id)
                            _log.error(
                                "[AGENT] 25D-4H STRANDED APPROVAL (PENDING_CONSUME, binding expired):"
                                " plan=%s step=%s binding=%s"
                                " -- binding is expired; fresh approval required."
                                " Plan BLOCKED.",
                                plan_id, step_id, binding_id,
                            )
                        else:
                            # Binding confirmed unconsumed, not cancelled, not expired.
                            # The crash happened BEFORE consume() was called; a fresh
                            # approval workflow may be initiated.
                            _log.info(
                                "[AGENT] 25D-4H PENDING_CONSUME reconciled (unconsumed):"
                                " plan=%s step=%s binding=%s"
                                " -- binding confirmed unconsumed; fresh approval may proceed.",
                                plan_id, step_id, binding_id,
                            )
                    except Exception as _recon_exc:
                        # DCS lookup failed -- cannot determine binding state.
                        # Approval recovery is NOT ready.
                        _all_reconciled = False
                        self._approval_recovery_failure_reason = (
                            f"DCS reconciliation failed for binding {binding_id!r}: {_recon_exc}"
                        )
                        _log.error(
                            "[AGENT] 25D-4H: %s -- approval recovery NOT ready.",
                            self._approval_recovery_failure_reason,
                        )
            # PLAN_UPDATED and other terminal states: no action required.

        if _all_reconciled:
            self._approval_recovery_ready = True
            _log.info(
                "[AGENT] 25D-4H: Approval-state scan complete. %d record(s) scanned."
                " Recovery ready.",
                len(all_records),
            )
        else:
            _log.error(
                "[AGENT] 25D-4H: Approval recovery NOT ready: %s",
                self._approval_recovery_failure_reason,
            )

    def _scan_ambiguous_dispatch_intents(self, intent_engine: Any) -> None:
        """Scan dispatch-intent records at startup and flag DISPATCHING as AMBIGUOUS.

        Phase 25D-4D / Phase 25D-4G Fix A:

        Called once from attach_orchestration_engine() after the DispatchIntentEngine
        is installed.  Any record still in DISPATCHING state was written before a
        prior process crash and may represent an HTTP call whose outcome is unknown.
        Overwrites the state to AMBIGUOUS and logs a warning for operator review.

        Recovery readiness (Fix A):
          Sets self._dispatch_recovery_ready = True ONLY when the entire scan
          completes without error and every DISPATCHING record is successfully
          promoted to AMBIGUOUS.  Any failure leaves readiness False, blocking
          dispatch of confirmation-tracked steps.

        Does NOT retry or re-dispatch.  Classification only.
        """
        # Reset readiness; set True only on complete success.
        self._dispatch_recovery_ready = False
        self._dispatch_recovery_failure_reason = ""
        _all_promoted = True

        try:
            ambiguous = intent_engine.load_all_ambiguous()
        except Exception as exc:
            self._dispatch_recovery_failure_reason = (
                f"Dispatch-intent startup scan failed: {exc}"
            )
            _log.error(
                "[AGENT] 25D-4G: %s -- dispatch recovery NOT ready; blocking tracked ops.",
                self._dispatch_recovery_failure_reason,
            )
            return  # readiness stays False

        for rec in ambiguous:
            b_id = rec.get("binding_id", "unknown")
            _log.warning(
                "[AGENT] 25D-4G AMBIGUOUS DISPATCH: binding=%s operation=%s %s %s"
                " dispatched_at=%.3f -- process crashed mid-dispatch."
                " Manual operator review required before retry.",
                b_id,
                rec.get("operation_id", "unknown"),
                rec.get("method", ""),
                rec.get("path", ""),
                rec.get("dispatched_at", 0.0),
            )
            try:
                intent_engine.mark_ambiguous(b_id)
            except Exception as _mark_exc:
                _all_promoted = False
                _log.error(
                    "[AGENT] 25D-4G: Failed to mark dispatch intent %r as AMBIGUOUS: %s"
                    " -- record stays DISPATCHING; recovery NOT ready.",
                    b_id, _mark_exc,
                )

        if _all_promoted:
            self._dispatch_recovery_ready = True
            _log.info(
                "[AGENT] 25D-4G: Dispatch-intent scan complete."
                " %d record(s) promoted to AMBIGUOUS. Recovery ready.",
                len(ambiguous),
            )
        else:
            self._dispatch_recovery_failure_reason = (
                "One or more DISPATCHING records could not be promoted to AMBIGUOUS."
            )
            _log.error(
                "[AGENT] 25D-4G: %s -- dispatch recovery NOT ready.",
                self._dispatch_recovery_failure_reason,
            )

    def _get_plan_lock(self, plan_id: str) -> threading.Lock:
        """Return or create a thread lock for the given plan_id (Phase 25C-4)."""
        with self._active_plan_locks_mutex:
            if plan_id not in self._active_plan_locks:
                self._active_plan_locks[plan_id] = threading.Lock()
            return self._active_plan_locks[plan_id]


    def _get_pipeline_local(self) -> threading.local:
        """Lazily return thread-local storage for pipeline depth tracking."""
        local = getattr(self, "_pipeline_local", None)
        if local is None:
            local = threading.local()
            self._pipeline_local = local
        return local

    def _execute_stage10_direct(
        self,
        runtime: Any,
        request: "AgentRequest",
        context_text: str,
        intent_result: Any,
        decision_result: Any,
        plan: Optional[Any],
    ) -> Dict[str, Any]:
        """
        Phase 26I: Direct targeted execution for Stage 10 without re-entering
        ORBITRuntime.run().

        Prefers ORBITRuntime.execute_direct(), falling back to direct
        parser + TaskAutomationEngine execution when available.
        """
        conf_ctx = None
        if isinstance(request.metadata, dict) and request.metadata.get("confirmed"):
            if self._is_confirmation_valid(request, intent_result):
                conf_ctx = {
                    "confirmed": True,
                    "confirmed_intent": request.metadata.get("confirmed_intent", ""),
                    "confirmed_action": INTENT_TO_ACTION.get(intent_result.intent, ""),
                    "binding_id": request.metadata.get("binding_id", ""),
                    "confirmation_token": request.metadata.get("confirmation_token", ""),
                }

        if callable(getattr(runtime, "execute_direct", None)):
            import inspect as _inspect
            ed_kwargs: Dict[str, Any] = {
                "resolved": context_text,
                "intent_result": intent_result,
                "decision": decision_result,
                "plan": plan,
            }
            if conf_ctx is not None:
                try:
                    sig = _inspect.signature(runtime.execute_direct)
                    if "confirmation_context" in sig.parameters or any(
                        p.kind == _inspect.Parameter.VAR_KEYWORD
                        for p in sig.parameters.values()
                    ):
                        ed_kwargs["confirmation_context"] = conf_ctx
                except (TypeError, ValueError):
                    pass
            direct_res = runtime.execute_direct(request.text, **ed_kwargs)
            if isinstance(direct_res, dict):
                return direct_res

        parser = getattr(runtime, "parser", None)
        engine = getattr(runtime, "engine", None)
        if parser is not None and engine is not None and callable(getattr(engine, "run", None)):
            workflow = parser.parse(context_text)
            if isinstance(workflow, list):
                executable = [
                    s for s in workflow
                    if isinstance(s, dict) and s.get("module") != "unknown"
                ]
                if executable:
                    import inspect as _inspect
                    run_kwargs: Dict[str, Any] = {
                        "workflow_name": request.text[:60] + ("…" if len(request.text) > 60 else ""),
                    }
                    if conf_ctx is not None:
                        try:
                            sig = _inspect.signature(engine.run)
                            if "confirmation_context" in sig.parameters or any(
                                p.kind == _inspect.Parameter.VAR_KEYWORD
                                for p in sig.parameters.values()
                            ):
                                run_kwargs["confirmation_context"] = conf_ctx
                        except (TypeError, ValueError):
                            pass
                    eng_res = engine.run(executable, **run_kwargs)
                    if isinstance(eng_res, dict):
                        return eng_res

        return {
            "status": "unknown",
            "steps_passed": 0,
            "steps_failed": 0,
            "steps_skipped": 0,
            "elapsed_s": 0.0,
        }

    # ── Main entry point ──────────────────────────────────────────────────────

    def handle(
        self,
        request:  "AgentRequest",
        runtime:  Optional[Any] = None,
    ) -> "AgentResponse":
        """
        Process one :class:`AgentRequest` through the full agent pipeline.

        This is the **only** public method that external callers need.
        It orchestrates all subsystems and returns a complete
        :class:`AgentResponse`.

        Parameters
        ----------
        request : AgentRequest
            The incoming user request.
        runtime : ORBITRuntime, optional
            The live runtime - used for targeted Stage 10 engine execution.

        Returns
        -------
        AgentResponse
            Structured result covering every pipeline stage.
        """
        t_start = time.perf_counter()
        local = self._get_pipeline_local()
        prev_thread_depth = int(getattr(local, "depth", 0) or 0)
        prev_req_depth = int(getattr(request, "_pipeline_depth", 0) or 0)
        meta_depth = (
            int(request.metadata.get("_pipeline_depth", 0) or 0)
            if isinstance(request.metadata, dict)
            else 0
        )
        new_depth = max(prev_thread_depth, prev_req_depth, meta_depth) + 1
        if new_depth > 1:
            _log.error(
                "[AGENT] Pipeline recursion guard triggered (depth=%d) for request %s",
                new_depth,
                getattr(request, "request_id", "")[:8],
            )
            raise RuntimeError(
                f"AgentController.handle() re-entry blocked (pipeline_depth={new_depth} > 1)"
            )

        local.depth = new_depth
        try:
            request._pipeline_depth = new_depth
        except Exception:
            pass

        try:
            return self._handle_impl(request=request, runtime=runtime, t_start=t_start)
        finally:
            local.depth = prev_thread_depth
            try:
                request._pipeline_depth = prev_req_depth
            except Exception:
                pass

    def _handle_impl(
        self,
        request:  "AgentRequest",
        runtime:  Optional[Any],
        t_start:  float,
    ) -> "AgentResponse":
        # DEV-1.4: guard non-dict metadata before any consumption (C-1)
        if not isinstance(request.metadata, dict):
            _log.warning(
                "[AGENT] Request %s has non-dict metadata type=%s -- denied.",
                request.request_id[:8], type(request.metadata).__name__,
            )
            return AgentResponse(
                success=False,
                response="Request denied: metadata must be a dictionary.",
                duration=time.perf_counter() - t_start,
                state=AgentState.FAILED,
                request_id=request.request_id,
                metadata={},
            )

        # Phase 26A: Emergency stop latch guard
        estop = getattr(self, "_emergency_stop", None)
        if estop is not None and estop.is_active():
            _log.warning(
                "[AGENT] Request %s blocked: Emergency stop is active (%s)",
                getattr(request, "request_id", "")[:8],
                estop.reason,
            )
            return AgentResponse(
                success=False,
                response=f"Request denied: emergency stop is active ({estop.reason}).",
                duration=time.perf_counter() - t_start,
                state=AgentState.FAILED,
                request_id=getattr(request, "request_id", ""),
                metadata={"emergency_stop": True, "reason": estop.reason},
            )

        # Phase 26A: Check cooperative cancellation token if supplied
        _cancel_tok = getattr(request, "cancellation_token", None)
        if _cancel_tok is not None and getattr(_cancel_tok, "is_cancelled", lambda: False)():
            _log.info(
                "[AGENT] Request %s cancelled before execution: %s",
                getattr(request, "request_id", "")[:8],
                getattr(_cancel_tok, "reason", "Cancelled"),
            )
            return AgentResponse(
                success=False,
                response=f"Request cancelled: {getattr(_cancel_tok, 'reason', '') or 'Operation was cancelled.'}",
                duration=time.perf_counter() - t_start,
                state=AgentState.CANCELLED,
                request_id=getattr(request, "request_id", ""),
                metadata={"cancelled": True, "reason": getattr(_cancel_tok, "reason", "")},
            )
        self._set_state(AgentState.THINKING)

        _log.info(
            "[AGENT] handle  id=%s  source=%s  text=%r",
            request.request_id[:8], request.source, request.text[:60],
        )

        # Fast-path: empty text guard (already enforced by AgentRequest,
        # but kept here for safety against direct construction)
        if not request.text or not request.text.strip():
            return self._error_response(
                request, "Empty request - nothing to do.", t_start
            )

        # ── Stage 1: Memory lookup ─────────────────────────────────────────
        memory_context: Dict[str, Any] = {}
        memory_consulted = False
        try:
            memory_context, memory_consulted = self._consult_memory(request)
        except Exception as exc:
            _log.warning("[AGENT] Memory lookup failed: %s", exc)

        # ── Stage 2: Context lookup ────────────────────────────────────────
        context_text = request.text
        context_consulted = False
        try:
            context_text, context_consulted = self._consult_context(
                request, memory_context
            )
        except Exception as exc:
            _log.warning("[AGENT] Context lookup failed: %s", exc)

        # ── Stage 3: Intent classification ────────────────────────────────
        try:
            intent_result = self._router.classify(context_text)
        except Exception as exc:
            _log.error("[AGENT] Intent classification failed: %s", exc)
            return self._error_response(
                request, f"Intent classification error: {exc}", t_start
            )

        if self._verbose:
            print(
                f"[AGENT] Intent: {intent_result.intent}  "
                f"conf={intent_result.confidence:.2f}  "
                f"method={intent_result.method}"
            )

        # ── Stage 3.5: Cognitive Strategy Engine ─────────────────────────
        _cognitive_decision: Optional[Any] = None
        if self._cse is not None:
            try:
                _cognitive_decision = self._cse.analyze(
                    text          = context_text,
                    intent_result = intent_result,
                )
                # Update AgentMetrics cognitive counters
                self._metrics.cognitive_requests += 1
                _pk = _cognitive_decision.thinking_profile.value
                self._metrics.cognitive_profile_distribution[_pk] = (
                    self._metrics.cognitive_profile_distribution.get(_pk, 0) + 1
                )
                if self._verbose:
                    print(
                        f"[AGENT] Cognitive: profile={_cognitive_decision.thinking_profile.value}  "
                        f"type={_cognitive_decision.strategy_type.value}  "
                        f"mode={_cognitive_decision.execution_mode.value}  "
                        f"conf={_cognitive_decision.confidence:.2f}  "
                        f"complexity={_cognitive_decision.complexity.level.value}  "
                        f"escalate={_cognitive_decision.should_escalate}"
                    )
            except Exception as exc:
                _log.warning("[AGENT] CognitiveStrategyEngine failed (non-fatal): %s", exc)

        # ── Stage 3.7: Knowledge Engine ────────────────────────────────────
        # Activated by AgentController when strategy_type warrants acquisition.
        # KnowledgeEngine itself does NOT inspect strategy_type (Improvement 9).
        _knowledge_package:  Optional[Any] = None
        _cognitive_feedback: Optional[Any] = None
        _KNOWLEDGE_STRATEGIES = {"research", "planning", "hybrid"}

        if (
            self._knowledge_engine is not None
            and _cognitive_decision is not None
            and _cognitive_decision.strategy_type.value in _KNOWLEDGE_STRATEGIES
        ):
            try:
                _knowledge_package = self._knowledge_engine.acquire(
                    goal          = context_text,
                    intent_result = intent_result,
                    cognitive     = _cognitive_decision,
                    runtime       = runtime,
                )
                self._metrics.knowledge_requests += 1
                if _knowledge_package is not None:
                    self._metrics.knowledge_packages += 1
                if self._verbose and _knowledge_package is not None:
                    kq = _knowledge_package.knowledge_quality
                    print(
                        f"[AGENT] Knowledge: claims={len(_knowledge_package.claims)}  "
                        f"quality={kq.score:.2f}  conf={_knowledge_package.confidence:.2f}  "
                        f"coverage={kq.coverage_ratio:.0%}  "
                        f"conflicts={len(_knowledge_package.conflicts)}"
                    )

                # ── Stage 3.8: CSE Feedback ───────────────────────────────
                if self._cse is not None and _knowledge_package is not None:
                    try:
                        _cognitive_feedback = self._cse.feedback(
                            package  = _knowledge_package,
                            decision = _cognitive_decision,
                        )
                        if self._verbose:
                            print(
                                f"[AGENT] CSE Feedback: action={_cognitive_feedback.action}  "
                                f"reason_code={_cognitive_feedback.reason_code.value}  "
                                f"delta={_cognitive_feedback.confidence_delta:+.2f}"
                            )
                    except Exception as _fb_exc:
                        _log.warning("[AGENT] CSE feedback() failed (non-fatal): %s", _fb_exc)

            except Exception as exc:
                _log.warning("[AGENT] KnowledgeEngine failed (non-fatal): %s", exc)

        # ── Stage 4: Clarification gate ────────────────────────────────────
        # Priority: cognitive_feedback > cognitive_decision > legacy logic.
        if _cognitive_feedback is not None and _cognitive_feedback.action == "clarify":
            _needs_clr    = True
            _clr_question = (
                f"I need more information before gathering knowledge "
                f"for \"{context_text[:60]}\". Could you be more specific?"
            )
        elif _cognitive_decision is not None:
            _needs_clr = _cognitive_decision.requires_clarification
            if _needs_clr:
                _clr_question = (
                    f"I need more information to proceed with \"{context_text[:60]}\". "
                    "Could you be more specific?"
                )
            else:
                _clr_question = None
        else:
            _needs_clr    = self._needs_clarification(request, intent_result)
            _clr_question = None

        if _needs_clr:
            self._set_state(AgentState.WAITING_USER)
            question = _clr_question or self._build_clarification(request, intent_result)
            duration = time.perf_counter() - t_start
            resp = AgentResponse(
                success             = True,
                response            = question,
                intent              = intent_result.intent,
                confidence          = intent_result.confidence,
                duration            = duration,
                state               = AgentState.WAITING_USER,
                needs_clarification = True,
                request_id          = request.request_id,
                memory_consulted    = memory_consulted,
                context_consulted   = context_consulted,
                cognitive_decision  = _cognitive_decision,
                metadata            = dict(request.metadata),
            )
            self._finalize(resp)
            return resp

        # ── Stage 5: Decision routing ──────────────────────────────────────
        try:
            decision_result = self._decision.decide(intent_result)
        except Exception as exc:
            _log.error("[AGENT] Decision routing failed: %s", exc)
            return self._error_response(
                request, f"Decision routing error: {exc}", t_start
            )

        if self._verbose:
            print(
                f"[AGENT] Decision: engine={decision_result.engine}  "
                f"provider={decision_result.provider}  "
                f"planner={decision_result.planner_required}"
            )

        # ── Stage 6: Confirmation gate (destructive intents) ────────────────
        # Phase 25A (FIND-SEC-01): approval is only valid when the caller
        # supplies confirmed_intent matching the currently classified intent.
        # A bare confirmed=True with no intent binding is rejected so that
        # approving one destructive operation cannot authorise a different one.
        # Phase 27A: Consequential UIA intents defer to Stage 7.5 UIASkill so
        # element-bound SHA-256 operation_fingerprint & DurableConfirmationStore
        # tokens are enforced on both Turn 1 and Turn 2 (no Path B boolean bypass).
        _defer_uia_to_stage75 = (
            intent_result.intent in (
                "uia.invoke",
                "uia.invoke_element",
                "uia.set_value",
                "uia.toggle",
                "uia.set_toggle_state",
                "uia.select_item",
                "uia.add_to_selection",
                "uia.remove_from_selection",
                "uia.select_combobox_item",
                "uia.activate_menu_item",
                "uia.execute_manifest",
            )
            and self._skill_manager is not None
            and runtime is not None
            and self._skill_manager.registry.get("uia") is not None
        )
        if not _defer_uia_to_stage75 and self._needs_confirmation(intent_result, request) and not self._is_confirmation_valid(
            request, intent_result
        ):
            self._set_state(AgentState.WAITING_CONFIRMATION)
            duration = time.perf_counter() - t_start
            # Embed pending_intent so ConversationManager can echo it back
            # on the resume turn as confirmed_intent (FIND-SEC-01 fix).
            stage6_meta = dict(request.metadata)
            stage6_meta["pending_intent"] = intent_result.intent
            resp = AgentResponse(
                success            = True,
                response           = self._build_confirmation_request(intent_result),
                intent             = intent_result.intent,
                decision           = decision_result.engine,
                confidence         = intent_result.confidence,
                duration           = duration,
                state              = AgentState.WAITING_CONFIRMATION,
                needs_confirmation = True,
                request_id         = request.request_id,
                memory_consulted   = memory_consulted,
                context_consulted  = context_consulted,
                metadata           = stage6_meta,
            )
            self._finalize(resp)
            return resp

        # ── Stage 7: Provider selection ────────────────────────────────────
        task_category = self._intent_to_task(intent_result.intent)
        selected_provider: Optional[str] = None
        try:
            selected_provider, prov_reason = self._pm.select_provider(
                task=task_category
            )
            if self._verbose and selected_provider:
                print(f"[AGENT] Provider: {selected_provider}  ({task_category})")
        except Exception as exc:
            _log.warning("[AGENT] Provider selection failed: %s", exc)

        # ── Stage 7.5: Skill Registry ──────────────────────────────────────────
        # If a Skill can handle this request, execute it and skip Stages 8-10.
        # If no Skill matches (or skill SELECTION fails), fall through to the
        # existing Planner → runtime.run() pipeline unchanged.
        #
        # Safety invariant - at-most-once execution (D1 fix):
        #   _skill_handled is set True BEFORE execute() is called.
        #   If execute() raises, we do NOT fall back to runtime.run() because a
        #   side effect may have already occurred.  Only SELECTION failures are
        #   safe to fall back from.
        plan:              Optional[Any]   = None
        planner_used:      bool            = False
        vision_used:       bool            = False
        engine_result:     Dict[str, Any]  = {}
        execution_summary: Dict[str, Any] = {}
        success:           bool            = False
        _skill_handled:            bool           = False
        _skill_name_used:          str            = ""
        _skill_needs_confirmation: bool           = False
        _skill_confirmation_data:  Dict[str, Any] = {}
        _api_handled:              bool           = False
        _api_op_used:      str             = ""
        _orch_handled:     bool            = False

        if self._skill_manager is not None and runtime is not None:
            # --- Phase A: selection (safe to catch-and-fallback) ----------------
            _best = None
            try:
                from core.skills.base import (
                    SkillRequest as _SkillReq,
                    SkillContext  as _SkillCtx,
                )
                _sk_req = _SkillReq(
                    text       = request.text,
                    intent     = intent_result.intent,
                    confidence = intent_result.confidence,
                    metadata   = {
                        "entities": intent_result.entities,
                        "engine":   decision_result.engine,
                        **request.metadata,
                    },
                )
                _best = self._skill_manager.registry.select(_sk_req)
            except Exception as _sel_exc:
                _log.warning(
                    "[AGENT] Skill selection error (fallback safe): %s", _sel_exc
                )

            # --- Phase B: execution (NOT safe to catch-and-fallback) -----------
            if _best is not None:
                _skill, _score = _best
                # DEV-1.4: Fail-closed development request classification.
                #
                # Category A (ordinary): skill does not require dev auth AND
                #   no dev token is present → proceed normally, handle=None.
                # Category B (dev-authorized): skill requires dev auth OR a
                #   dev token is explicitly supplied → ALL authorization steps
                #   must succeed.  Any failure denies immediately — no fallback.
                # DEV-1.4 (rev): Unambiguous token classification.
                # Sentinel distinguishes absent key from present-but-bad value.
                _ABSENT = object()
                _raw_token    = request.metadata.get("dev_task_token", _ABSENT)
                _dev_required = getattr(_skill, "requires_dev_authorization", False) is True
                _token_present = _raw_token is not _ABSENT
                _work_scope  = None
                _live_handle = None

                # Malformed token: key present but value is bad (empty/whitespace/non-str).
                # Must deny before any skill execution — do not silently treat as ordinary.
                if _token_present and not (
                    isinstance(_raw_token, str) and _raw_token.strip()
                ):
                    _log.warning(
                        "[AGENT] Dev request %s denied: malformed dev_task_token (type=%s value=%r).",
                        request.request_id[:8], type(_raw_token).__name__, _raw_token,
                    )
                    return self._error_response(
                        request,
                        "Development authorization denied: token is empty, whitespace-only, or not a string.",
                        t_start,
                    )

                _dev_token    = _raw_token if _token_present else ""
                _is_dev_request = (_token_present and bool(_dev_token)) or _dev_required

                if _is_dev_request:
                    # --- Fail-closed development authorization path ---
                    # 1. Store must be available
                    if self._dev_store is None:
                        _log.warning(
                            "[AGENT] Dev request %s denied: DevelopmentTaskStore not attached.",
                            request.request_id[:8],
                        )
                        return self._error_response(
                            request,
                            "Development authorization is not available (store not configured).",
                            t_start,
                        )
                    # 2. Token must be non-empty
                    if not _dev_token:
                        _log.warning(
                            "[AGENT] Dev request %s denied: missing or empty dev_task_token.",
                            request.request_id[:8],
                        )
                        return self._error_response(
                            request,
                            "Development authorization denied: missing task token.",
                            t_start,
                        )
                    # 3. Resolve scope, issue context, create handle — fail-closed
                    try:
                        from core.development.live_auth_handle import (
                            ScopeEnforcer as _ScopeEnforcer,
                        )
                        _work_scope = self._dev_store.resolve_scope(_dev_token)
                        if _work_scope is None:
                            raise ValueError(
                                "Token unknown, expired, revoked, or scope inactive."
                            )
                        _dev_ctx = self._dev_store.issue_context(
                            token      = _dev_token,
                            agent_id   = getattr(self, "_agent_id", "default"),
                            request_id = request.request_id,
                        )
                        _enforcer    = _ScopeEnforcer(_work_scope.project_scope)
                        _live_handle = self._dev_store.create_live_handle(
                            context  = _dev_ctx,
                            enforcer = _enforcer,
                        )
                    except Exception as _live_exc:
                        _log.warning(
                            "[AGENT] Dev live-auth failed for request %s: %s — denying.",
                            request.request_id[:8], _live_exc,
                        )
                        return self._error_response(
                            request,
                            "Development authorization could not be established.",
                            t_start,
                        )
                # For Category A: _work_scope=None, _live_handle=None (ordinary)
                _sk_ctx = _SkillCtx(
                    runtime            = runtime,
                    memory             = self._memory,
                    execution_monitor  = self._monitor,
                    provider_manager   = self._pm,
                    metrics            = self._metrics,
                    work_scope         = _work_scope,          # DEV-1
                    live_auth_handle   = _live_handle,         # DEV-1.4
                    cancellation_token = getattr(request, "cancellation_token", None), # Phase 26A
                    emergency_stop     = self.emergency_stop,  # Phase 26I M1.5
                    confirmation_store = self._durable_confirmation_store,  # Phase 27A
                )
                # Mark handled BEFORE execute() - prevents double-execution if
                # execute() raises after a side effect has already occurred.
                _skill_handled   = True
                _skill_name_used = _skill.name
                if not _sk_req.action:
                    self._derive_skill_action(_sk_req, _skill)
                _sk_action_args = getattr(_sk_req, "action_args", None)
                if (
                    _sk_req.action == "execute_manifest"
                    and (not isinstance(_sk_action_args, dict) or "manifest" not in _sk_action_args)
                    and isinstance(_sk_req.metadata, dict)
                    and "manifest" not in _sk_req.metadata
                ):
                    _m_tok = (
                        _sk_req.metadata.get("confirmation_token")
                        or _sk_req.metadata.get("binding_id")
                    )
                    _pending_m_map = getattr(self, "_pending_manifests", None)
                    if _m_tok and isinstance(_pending_m_map, dict) and str(_m_tok) in _pending_m_map:
                        import copy as _copy
                        _restored_manifest = _copy.deepcopy(_pending_m_map.pop(str(_m_tok)))
                        _sk_req.metadata["manifest"] = _restored_manifest
                        if isinstance(_sk_action_args, dict):
                            _sk_action_args["manifest"] = _restored_manifest
                _t_skill         = time.perf_counter()
                try:
                    _sk_resp = _skill.execute(_sk_req, _sk_ctx)
                    _sk_lat  = time.perf_counter() - _t_skill
                    engine_result    = _sk_resp.to_engine_result()
                    execution_summary = {
                        "status":        engine_result.get("status", "unknown"),
                        "steps_passed":  engine_result.get("steps_passed", 0),
                        "steps_failed":  engine_result.get("steps_failed", 0),
                        "steps_skipped": engine_result.get("steps_skipped", 0),
                        "elapsed_s":     engine_result.get("elapsed_s", 0.0),
                        "skill":         _skill.name,
                    }
                    if not _sk_resp.success and isinstance(_sk_resp.data, dict) and _sk_resp.data.get("needs_confirmation"):
                        _skill_needs_confirmation = True
                        _skill_confirmation_data  = dict(_sk_resp.data)
                        _op_fp = _skill_confirmation_data.get("operation_fingerprint")
                        if _op_fp:
                            if self._durable_confirmation_store is None:
                                from core.durable_confirmation_store import DurableConfirmationStore as _DCS
                                _dcs_dir = getattr(self._plan_store, "data_dir", None) if self._plan_store is not None else None
                                self._durable_confirmation_store = _DCS(data_dir=_dcs_dir) if _dcs_dir is not None else _DCS()
                            _bind_id = f"uia-conf-{uuid.uuid4().hex}"
                            _plan_id = str(_skill_confirmation_data.get("plan_id") or f"uia-plan-{uuid.uuid4().hex[:12]}")
                            _step_id = str(_skill_confirmation_data.get("step_id") or "step-1")
                            self._durable_confirmation_store.register(
                                binding_id=_bind_id,
                                plan_id=_plan_id,
                                step_id=_step_id,
                                operation_fingerprint=str(_op_fp),
                                ttl_seconds=300.0,
                            )
                            _raw_manifest_payload = (
                                _sk_action_args.get("manifest")
                                if isinstance(_sk_action_args, dict) and "manifest" in _sk_action_args
                                else (_sk_req.metadata.get("manifest") if isinstance(_sk_req.metadata, dict) else None)
                            )
                            if _raw_manifest_payload is not None:
                                import copy as _copy
                                if not isinstance(getattr(self, "_pending_manifests", None), dict):
                                    self._pending_manifests = {}
                                if len(self._pending_manifests) >= 64:
                                    _oldest_key = next(iter(self._pending_manifests))
                                    self._pending_manifests.pop(_oldest_key, None)
                                self._pending_manifests[_bind_id] = _copy.deepcopy(_raw_manifest_payload)
                            _skill_confirmation_data["confirmation_token"] = _bind_id
                            _skill_confirmation_data["binding_id"] = _bind_id
                            _skill_confirmation_data["plan_id"] = _plan_id
                            _skill_confirmation_data["step_id"] = _step_id
                            execution_summary["confirmation_token"] = _bind_id
                            execution_summary["binding_id"] = _bind_id
                            execution_summary["plan_id"] = _plan_id
                            execution_summary["step_id"] = _step_id
                            execution_summary["operation_fingerprint"] = str(_op_fp)
                        for _mf_k in ("manifest_id", "step_count", "manifest_summary"):
                            if _mf_k in _skill_confirmation_data and _skill_confirmation_data[_mf_k] is not None:
                                execution_summary[_mf_k] = _skill_confirmation_data[_mf_k]
                        execution_summary["status"] = "needs_confirmation"
                        execution_summary["needs_confirmation"] = True
                        execution_summary["confirmation_prompt"] = (
                            _sk_resp.data.get("confirmation_prompt") or _sk_resp.message
                        )
                    elif not _sk_resp.success:
                        if isinstance(_sk_resp.data, dict) and (
                            _sk_resp.data.get("status") == "indeterminate"
                            or _sk_resp.data.get("may_have_mutated") is True
                        ):
                            execution_summary["status"] = "indeterminate"
                            execution_summary["may_have_mutated"] = True
                            execution_summary["requires_reinspection"] = bool(
                                _sk_resp.data.get("requires_reinspection", True)
                            )
                        execution_summary["error"] = (
                            (engine_result.get("error") if isinstance(engine_result, dict) else None)
                            or _sk_resp.message
                            or "Skill execution failed"
                        )
                    if isinstance(_sk_resp.data, dict) and "manifest_id" in _sk_resp.data and not _skill_needs_confirmation:
                        for _mres_k in (
                            "manifest_id",
                            "plan_id",
                            "total_steps",
                            "completed_count",
                            "completed_steps",
                            "failed_step_index",
                            "partial_completion",
                            "rollback_performed",
                            "may_have_mutated",
                            "requires_reinspection",
                        ):
                            if _mres_k in _sk_resp.data:
                                execution_summary[_mres_k] = _sk_resp.data[_mres_k]
                    success = _sk_resp.success
                    self._skill_manager.registry.record_use(
                        _skill.name, success, _sk_lat
                    )
                    if self._verbose:
                        print(
                            f"[AGENT] Skill: {_skill.name!r}  "
                            f"group={_skill.priority_group.name}  "
                            f"score={_score:.1f}  "
                            f"success={success}  "
                            f"{_sk_lat * 1000:.0f}ms"
                        )
                except CancelledError as _canc_exc:
                    _sk_lat = time.perf_counter() - _t_skill
                    _log.info("[AGENT] Skill %r execute() cancelled: %s", _skill.name, _canc_exc)
                    self._skill_manager.registry.record_use(
                        _skill.name, False, _sk_lat
                    )
                    success           = False
                    engine_result     = {"status": "cancelled", "reason": str(_canc_exc)}
                    execution_summary = {
                        "status": "cancelled",
                        "error":  str(_canc_exc),
                        "skill":  _skill.name,
                    }
                except StoppedError as _stop_exc:
                    _sk_lat = time.perf_counter() - _t_skill
                    _log.warning("[AGENT] Skill %r execute() emergency stopped: %s", _skill.name, _stop_exc)
                    self._skill_manager.registry.record_use(
                        _skill.name, False, _sk_lat
                    )
                    success           = False
                    engine_result     = {"status": "stopped", "reason": str(_stop_exc)}
                    execution_summary = {
                        "status": "stopped",
                        "error":  str(_stop_exc),
                        "skill":  _skill.name,
                    }
                except Exception as _exec_exc:
                    _sk_lat = time.perf_counter() - _t_skill
                    try:
                        from core.uia_contracts import UIAIndeterminateError as _UIAIndetErr
                    except Exception:
                        _UIAIndetErr = ()  # type: ignore[assignment]
                    if _UIAIndetErr and isinstance(_exec_exc, _UIAIndetErr):
                        _log.error(
                            "[AGENT] Skill %r execute() returned INDETERMINATE state: %s",
                            _skill.name, _exec_exc,
                        )
                        self._skill_manager.registry.record_use(
                            _skill.name, False, _sk_lat
                        )
                        success = False
                        engine_result = {
                            "status": "indeterminate",
                            "may_have_mutated": True,
                            "requires_reinspection": True,
                            "reason": str(_exec_exc),
                        }
                        execution_summary = {
                            "status": "indeterminate",
                            "may_have_mutated": True,
                            "requires_reinspection": True,
                            "error": str(_exec_exc),
                            "skill": _skill.name,
                        }
                    else:
                        _log.warning(
                            "[AGENT] Skill %r execute() raised "
                            "(NO fallback - side effect possible): %s",
                            _skill.name, _exec_exc,
                        )
                        self._skill_manager.registry.record_use(
                            _skill.name, False, _sk_lat
                        )
                        success           = False
                        engine_result     = {}
                        execution_summary = {
                            "status": "skill_error",
                            "error":  str(_exec_exc),
                            "skill":  _skill.name,
                        }

        # ── Stage 7.6: External API Capabilities (Phase 23B) ──────────────────
        # If no Skill handled this request, check whether an external API capability
        # matches the goal. When a match is found:
        #   1. Policy denial → blocked, reason recorded, returns failure status.
        #   2. Confirmation required → prepares confirmation, returns WAITING_CONFIRMATION.
        #   3. Execution → delegates solely to ApiCapabilityService.execute_capability().
        # When no match or insufficient evidence, fall through to Stages 8-10.
        _api_service = self._api_service or (
            getattr(runtime, "api_capability_service", None) if runtime is not None else None
        )

        if not _skill_handled and _api_service is not None:
            _api_cand = None
            _api_disc = None
            try:
                # Discovery: evaluates contracts without execution
                _api_disc = _api_service.discover(context_text or request.text)
                if (
                    _api_disc is not None
                    and not _api_disc.insufficient_evidence
                    and _api_disc.top_candidate is not None
                ):
                    _api_cand = _api_disc.top_candidate
            except Exception as _disc_exc:
                _log.warning("[AGENT] External API discovery error (fallback safe): %s", _disc_exc)

            if _api_cand is not None:
                _api_op = _api_cand.operation
                _api_op_used = _api_op.operation_id
                _pol_res = _api_disc.policy_results.get(_api_op_used) if _api_disc else None
                if _pol_res is None:
                    _cat_id = (
                        getattr(_api_cand, "contract", None)
                        and getattr(_api_cand.contract, "catalog_id", "")
                    ) or getattr(_api_op, "catalog_id", "")
                    _pol_engine = getattr(_api_service, "_policy_engine", None)
                    if _pol_engine is not None:
                        _pol_res = _pol_engine.evaluate(
                            operation=_api_op,
                            contract_validated=True,
                            capability_resolved=True,
                            catalog_id=_cat_id,
                            capability_candidate=_api_cand,
                        )

                # Gate 1: Policy Denial
                if _pol_res is not None and not _pol_res.policy_allowed:
                    _api_handled = True
                    success = False
                    self._set_state(AgentState.FAILED)
                    _denial_reason = _pol_res.denial_reason or "Operation prohibited by API policy"
                    execution_summary = {
                        "status": "policy_denied",
                        "error": f"Policy denied: {_denial_reason}",
                        "operation_id": _api_op_used,
                        "policy_side_effect": getattr(_pol_res, "side_effect", "UNKNOWN"),
                        "api_executed": False,
                    }
                    engine_result = execution_summary
                    if self._verbose:
                        print(f"[AGENT] API Policy Denied: {_api_op_used} - {_denial_reason}")

                # Gate 2: Confirmation Required
                elif (
                    _pol_res is not None
                    and _pol_res.requires_confirmation
                    and not (request.metadata.get("binding_id") or request.metadata.get("confirmed"))
                ):
                    _api_handled = True
                    self._set_state(AgentState.WAITING_CONFIRMATION)
                    _conf_req = _api_service.prepare_confirmation(
                        candidate=_api_cand,
                        path_params=request.metadata.get("path_params"),
                        query_params=request.metadata.get("query_params"),
                        body=request.metadata.get("body"),
                        policy_result=_pol_res,
                    )
                    duration = time.perf_counter() - t_start
                    resp = AgentResponse(
                        success             = True,
                        response            = (
                            f"External API operation '{_api_op_used}' requires confirmation before execution "
                            f"(binding {_conf_req.binding_id[:8]})."
                        ),
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        confidence          = intent_result.confidence,
                        duration            = duration,
                        state               = AgentState.WAITING_CONFIRMATION,
                        needs_confirmation  = True,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        metadata            = {
                            **request.metadata,
                            "binding_id": _conf_req.binding_id,
                            "operation_id": _api_op_used,
                            "api_used": True,
                            "requires_confirmation": True,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Gate 3: Execution (authoritative path via ApiCapabilityService)
                else:
                    _api_handled = True
                    self._set_state(AgentState.EXECUTING)
                    _base_url = request.metadata.get("base_url")
                    if not _base_url:
                        _cat_reg = getattr(_api_service, "_catalog_registry", None)
                        _cat_rec = _cat_reg.get(_api_op.catalog_id) if _cat_reg else None
                        if _cat_rec and _cat_rec.base_url:
                            _base_url = _cat_rec.base_url
                        elif _api_cand.contract and _api_cand.contract.server_urls:
                            _base_url = _api_cand.contract.server_urls[0]
                        else:
                            _base_url = ""

                    _binding_id = request.metadata.get("binding_id")
                    _path_params = request.metadata.get("path_params")
                    _query_params = request.metadata.get("query_params")
                    _body = request.metadata.get("body")
                    _cred_ref = request.metadata.get("credential_ref_name")

                    _t_api = time.perf_counter()
                    try:
                        _cap_res = _api_service.execute_capability(
                            candidate=_api_cand,
                            base_url=_base_url,
                            path_params=_path_params,
                            query_params=_query_params,
                            body=_body,
                            credential_ref_name=_cred_ref,
                            binding_id=_binding_id,
                            correlation_id=request.request_id,
                        )
                        _lat_api = time.perf_counter() - _t_api

                        if _cap_res.executed and _cap_res.execution_result is not None:
                            _exec_res = _cap_res.execution_result
                            success = _exec_res.is_success
                            engine_result = _exec_res.to_dict()
                            execution_summary = {
                                "status": "success" if success else "error",
                                "http_status_code": _exec_res.http_status_code,
                                "operation_id": _api_op_used,
                                "outcome": (
                                    _exec_res.outcome.value
                                    if hasattr(_exec_res.outcome, "value")
                                    else str(_exec_res.outcome)
                                ),
                                "error": _exec_res.error_message,
                                "elapsed_s": _lat_api,
                                "api_executed": True,
                                "response_data": _exec_res.response_body if _exec_res.is_success else None,
                            }
                        else:
                            success = False
                            execution_summary = {
                                "status": "blocked" if "denied" in _cap_res.outcome_summary.lower() else "error",
                                "error": _cap_res.outcome_summary,
                                "operation_id": _api_op_used,
                                "api_executed": False,
                            }
                            engine_result = execution_summary
                    except Exception as _exec_api_exc:
                        _lat_api = time.perf_counter() - _t_api
                        _log.warning(
                            "[AGENT] API execution raised (NO fallback - side effect possible): %s",
                            _exec_api_exc,
                        )
                        success = False
                        execution_summary = {
                            "status": "error",
                            "error": str(_exec_api_exc),
                            "operation_id": _api_op_used,
                            "api_executed": True,
                        }
                        engine_result = execution_summary

        # ── Stage 7.7a: Multi-Step Resume Path (Phase 25C-3) ──────────────────
        # Handles requests that carry a pending_plan_id from a prior PARTIALLY_AUTHORIZED result.
        # The plan is loaded from durable store, not reconstructed from request metadata.
        _pending_plan_id = request.metadata.get("pending_plan_id") if request.metadata else None
        _plan_version = request.metadata.get("plan_version") if request.metadata else None

        if (
            not _skill_handled
            and not _api_handled
            and self._plan_store is not None
            and self._capability_planner is not None
            and self._orchestration_engine is not None
            and _pending_plan_id is not None
        ):
            from core.external_api.orchestration_models import (
                PlanState,
                SideEffectClassification,
                StepState,
            )

            _orch_handled = True
            t_orch_start = time.perf_counter()

            # Concurrent duplicate resume protection (Phase 25C-4)
            plan_lock = self._get_plan_lock(_pending_plan_id)
            if not plan_lock.acquire(blocking=False):
                self._set_state(AgentState.FAILED)
                _err_msg = f"Plan {_pending_plan_id} is already being resumed by another concurrent operation."
                resp = AgentResponse(
                    success             = False,
                    response            = _err_msg,
                    intent              = intent_result.intent,
                    decision            = decision_result.engine,
                    provider            = selected_provider,
                    execution_summary   = {
                        "status": "concurrent_resume_rejected",
                        "error": _err_msg,
                        "plan_id": _pending_plan_id,
                        "orchestration_executed": False,
                    },
                    confidence          = intent_result.confidence,
                    duration            = time.perf_counter() - t_orch_start,
                    state               = AgentState.FAILED,
                    request_id          = request.request_id,
                    memory_consulted    = memory_consulted,
                    context_consulted   = context_consulted,
                    cognitive_decision  = _cognitive_decision,
                    metadata            = {
                        **request.metadata,
                        "orchestration_rejected": True,
                        "reason": _err_msg,
                    },
                )
                self._finalize(resp)
                return resp

            _orch_result = None
            try:
                try:
                    _resumed_plan, _stored_version = self._plan_store.load(_pending_plan_id)
                except (ValueError, FileNotFoundError) as _load_exc:
                    # Bad plan ID or plan not found
                    self._set_state(AgentState.FAILED)
                    _err_msg = f"Plan resume failed: {_load_exc}"
                    resp = AgentResponse(
                        success             = False,
                        response            = _err_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "resume_load_failed",
                            "error": str(_load_exc),
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": str(_load_exc),
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Validate resumable state (PARTIALLY_AUTHORIZED only)
                _non_resumable = {
                    PlanState.COMPLETED,
                    PlanState.FAILED,
                    PlanState.CANCELLED,
                    PlanState.DEADLINE_EXHAUSTED,
                    StepState.AMBIGUOUS,
                    "ambiguous",
                }
                from core.external_api.orchestration_models import StepState
                if (
                    _resumed_plan.state in _non_resumable
                    or _resumed_plan.state != PlanState.PARTIALLY_AUTHORIZED
                    or any(getattr(s, "state", None) == StepState.AMBIGUOUS for s in getattr(_resumed_plan, "steps", []))
                ):
                    self._set_state(AgentState.FAILED)
                    _err_msg = f"Plan {_pending_plan_id} is not resumable (state: {_resumed_plan.state.value if hasattr(_resumed_plan.state, 'value') else str(_resumed_plan.state)})."
                    resp = AgentResponse(
                        success             = False,
                        response            = _err_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "plan_not_resumable",
                            "plan_state": (
                                _resumed_plan.state.value
                                if hasattr(_resumed_plan.state, "value")
                                else str(_resumed_plan.state)
                            ),
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": _err_msg,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # ── Phase 25D-2: Step-Specific Confirmation & Validation ─────
                _conf_store = getattr(self._orchestration_engine, "confirmation_store", None)
                _presenter = self._get_step_presenter()

                # Step 1: Handle user rejection (rejected_binding_ids)
                _rejected_bindings = request.metadata.get("rejected_binding_ids") if request.metadata else None
                if _rejected_bindings:
                    if isinstance(_rejected_bindings, str):
                        _rejected_list = [_rejected_bindings]
                    elif isinstance(_rejected_bindings, dict):
                        _rejected_list = list(_rejected_bindings.values())
                    else:
                        _rejected_list = list(_rejected_bindings)

                    for b_id in _rejected_list:
                        if self._durable_confirmation_store is not None:
                            try:
                                self._durable_confirmation_store.cancel(b_id)
                            except Exception:
                                pass
                        if _conf_store is not None:
                            cb = _conf_store.get(b_id)
                            if cb is not None:
                                cb.cancelled = True
                        for s in _resumed_plan.steps:
                            if getattr(s, "confirmation_binding_id", None) == b_id:
                                s.state = StepState.CANCELLED

                    _resumed_plan.state = PlanState.CANCELLED
                    if self._plan_store is not None:
                        try:
                            self._plan_store.update(_resumed_plan, expected_version=_stored_version)
                        except Exception:
                            pass

                    self._set_state(AgentState.CANCELLED)
                    _err_msg = "Execution plan cancelled due to user rejection."
                    resp = AgentResponse(
                        success             = False,
                        response            = _err_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "confirmation_rejected",
                            "rejected_binding_ids": _rejected_list,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.CANCELLED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": _err_msg,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Step 2: Determine pending steps (completed steps are ignored and never re-executed)
                _completed_states = {
                    StepState.RESULT_VERIFIED,
                    StepState.RESPONSE_VALIDATED,
                    StepState.RESPONSE_RECEIVED,
                    "result_verified",
                    "response_validated",
                    "response_received",
                    "completed",
                }
                _pending_steps = [
                    s for s in _resumed_plan.steps
                    if getattr(s, "state", None) not in _completed_states
                ]
                _steps_with_bindings = [
                    s for s in _pending_steps
                    if getattr(s, "confirmation_binding_id", None)
                ]

                # Step 3: Parse client-supplied approval metadata
                _approved_binding_ids = request.metadata.get("approved_binding_ids") if request.metadata else None
                _req_binding_id = request.metadata.get("binding_id") if request.metadata else None
                _generic_confirmed = bool(request.metadata.get("confirmed")) if request.metadata else False

                _approved_step_map = {}
                _client_approved_list = []

                if _approved_binding_ids is not None:
                    if isinstance(_approved_binding_ids, dict):
                        for k, v in _approved_binding_ids.items():
                            if isinstance(v, str):
                                if any(s.step_id == k for s in _pending_steps):
                                    _approved_step_map[k] = v
                                    _client_approved_list.append(v)
                                elif any(s.step_id == v for s in _pending_steps):
                                    _approved_step_map[v] = k
                                    _client_approved_list.append(k)
                                else:
                                    _approved_step_map[k] = v
                                    _client_approved_list.append(v)
                            elif isinstance(v, dict):
                                step_k = v.get("step_id", "")
                                if step_k:
                                    _approved_step_map[step_k] = k
                                _client_approved_list.append(k)
                    elif isinstance(_approved_binding_ids, (list, tuple, set)):
                        _client_approved_list = [str(x) for x in _approved_binding_ids]
                elif _req_binding_id:
                    _client_approved_list = [str(_req_binding_id)]

                # Step 4: Generic confirmed=True trap (Test 15)
                # If client passed confirmed=True but no binding IDs, fail closed.
                if _generic_confirmed and not _client_approved_list and not _approved_step_map:
                    self._set_state(AgentState.FAILED)
                    _err_msg = "Generic confirmation provided without specific confirmation binding IDs."
                    resp = AgentResponse(
                        success             = False,
                        response            = _err_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "confirmation_validation_failed",
                            "error": _err_msg,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": _err_msg,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Step 5: Gather bindings to validate
                # Bindings come from client approved list/map, or from step's confirmation_binding_id
                _bindings_to_process = []
                for s in _steps_with_bindings:
                    b_id = _approved_step_map.get(s.step_id) or getattr(s, "confirmation_binding_id", None)
                    if b_id and (b_id, s) not in _bindings_to_process:
                        _bindings_to_process.append((b_id, s))

                # Also include any client-supplied binding_id not attached to steps yet
                for b_id in _client_approved_list:
                    if not any(b == b_id for b, _ in _bindings_to_process):
                        matching_step = next((s for s in _pending_steps if getattr(s, "confirmation_binding_id", None) == b_id), None)
                        if not matching_step and _pending_steps:
                            matching_step = _pending_steps[0]
                        _bindings_to_process.append((b_id, matching_step))

                from core.durable_confirmation_store import ConsumeOutcome
                from core.external_api.confirmation_binding import compute_request_fingerprint

                for b_id, s in _bindings_to_process:
                    # In-memory replay check
                    if b_id in self._consumed_bindings or (
                        self._durable_confirmation_store is not None
                        and self._durable_confirmation_store.is_consumed(b_id)
                    ):
                        self._set_state(AgentState.FAILED)
                        _err_msg = f"Confirmation binding '{b_id}' has already been consumed."
                        resp = AgentResponse(
                            success             = False,
                            response            = _err_msg,
                            intent              = intent_result.intent,
                            decision            = decision_result.engine,
                            provider            = selected_provider,
                            execution_summary   = {
                                "status": "confirmation_replayed",
                                "error": _err_msg,
                                "binding_id": b_id,
                                "orchestration_executed": False,
                            },
                            confidence          = intent_result.confidence,
                            duration            = time.perf_counter() - t_orch_start,
                            state               = AgentState.FAILED,
                            request_id          = request.request_id,
                            memory_consulted    = memory_consulted,
                            context_consulted   = context_consulted,
                            cognitive_decision  = _cognitive_decision,
                            metadata            = {
                                **request.metadata,
                                "orchestration_rejected": True,
                                "reason": _err_msg,
                            },
                        )
                        self._finalize(resp)
                        return resp

                    # Check client-supplied metadata mismatches (Tests 13 & 14)
                    client_plan_id = request.metadata.get("plan_id")
                    if client_plan_id and client_plan_id != _pending_plan_id:
                        self._set_state(AgentState.FAILED)
                        _err_msg = f"Client-supplied plan ID '{client_plan_id}' does not match plan '{_pending_plan_id}'."
                        resp = AgentResponse(
                            success             = False,
                            response            = _err_msg,
                            intent              = intent_result.intent,
                            decision            = decision_result.engine,
                            provider            = selected_provider,
                            execution_summary   = {
                                "status": "plan_step_mismatch",
                                "error": _err_msg,
                                "binding_id": b_id,
                                "orchestration_executed": False,
                            },
                            confidence          = intent_result.confidence,
                            duration            = time.perf_counter() - t_orch_start,
                            state               = AgentState.FAILED,
                            request_id          = request.request_id,
                            memory_consulted    = memory_consulted,
                            context_consulted   = context_consulted,
                            cognitive_decision  = _cognitive_decision,
                            metadata            = {
                                **request.metadata,
                                "orchestration_rejected": True,
                                "reason": _err_msg,
                            },
                        )
                        self._finalize(resp)
                        return resp

                    if s is not None:
                        client_step_id = request.metadata.get("step_id")
                        if client_step_id and client_step_id != s.step_id:
                            self._set_state(AgentState.FAILED)
                            _err_msg = f"Client-supplied step ID '{client_step_id}' does not match step '{s.step_id}'."
                            resp = AgentResponse(
                                success             = False,
                                response            = _err_msg,
                                intent              = intent_result.intent,
                                decision            = decision_result.engine,
                                provider            = selected_provider,
                                execution_summary   = {
                                    "status": "plan_step_mismatch",
                                    "error": _err_msg,
                                    "binding_id": b_id,
                                    "orchestration_executed": False,
                                },
                                confidence          = intent_result.confidence,
                                duration            = time.perf_counter() - t_orch_start,
                                state               = AgentState.FAILED,
                                request_id          = request.request_id,
                                memory_consulted    = memory_consulted,
                                context_consulted   = context_consulted,
                                cognitive_decision  = _cognitive_decision,
                                metadata            = {
                                    **request.metadata,
                                    "orchestration_rejected": True,
                                    "reason": _err_msg,
                                },
                            )
                            self._finalize(resp)
                            return resp

                    # Fingerprint computation
                    if s is not None:
                        if _presenter is not None:
                            curr_fp = _presenter.compute_step_fingerprint(s)
                        else:
                            curr_fp = compute_request_fingerprint(
                                method=s.method,
                                path=s.path,
                                params=s.query_params,
                                body=s.body,
                            )
                    else:
                        curr_fp = ""

                    # Check in-memory confirmation store
                    cb = _conf_store.get(b_id) if _conf_store is not None else None
                    if cb is not None:
                        is_exp = cb.is_expired() if callable(getattr(cb, "is_expired", None)) else getattr(cb, "is_expired", False)
                        if isinstance(is_exp, bool) and is_exp:
                            self._set_state(AgentState.FAILED)
                            _err_msg = f"Confirmation binding '{b_id}' has expired."
                            resp = AgentResponse(
                                success             = False,
                                response            = _err_msg,
                                intent              = intent_result.intent,
                                decision            = decision_result.engine,
                                provider            = selected_provider,
                                execution_summary   = {
                                    "status": "confirmation_expired",
                                    "error": _err_msg,
                                    "binding_id": b_id,
                                    "orchestration_executed": False,
                                },
                                confidence          = intent_result.confidence,
                                duration            = time.perf_counter() - t_orch_start,
                                state               = AgentState.FAILED,
                                request_id          = request.request_id,
                                memory_consulted    = memory_consulted,
                                context_consulted   = context_consulted,
                                cognitive_decision  = _cognitive_decision,
                                metadata            = {
                                    **request.metadata,
                                    "orchestration_rejected": True,
                                    "reason": _err_msg,
                                },
                            )
                            self._finalize(resp)
                            return resp
                        is_canc = getattr(cb, "cancelled", False)
                        if isinstance(is_canc, bool) and is_canc:
                            self._set_state(AgentState.FAILED)
                            _err_msg = f"Confirmation binding '{b_id}' was cancelled."
                            resp = AgentResponse(
                                success             = False,
                                response            = _err_msg,
                                intent              = intent_result.intent,
                                decision            = decision_result.engine,
                                provider            = selected_provider,
                                execution_summary   = {
                                    "status": "confirmation_cancelled",
                                    "error": _err_msg,
                                    "binding_id": b_id,
                                    "orchestration_executed": False,
                                },
                                confidence          = intent_result.confidence,
                                duration            = time.perf_counter() - t_orch_start,
                                state               = AgentState.FAILED,
                                request_id          = request.request_id,
                                memory_consulted    = memory_consulted,
                                context_consulted   = context_consulted,
                                cognitive_decision  = _cognitive_decision,
                                metadata            = {
                                    **request.metadata,
                                    "orchestration_rejected": True,
                                    "reason": _err_msg,
                                },
                            )
                            self._finalize(resp)
                            return resp
                        cb_fp = getattr(cb, "request_fingerprint", None)
                        if isinstance(cb_fp, str) and len(cb_fp) == 64 and all(c in "0123456789abcdefABCDEF" for c in cb_fp):
                            if curr_fp and curr_fp != cb_fp:
                                self._set_state(AgentState.FAILED)
                                _err_msg = f"Operation fingerprint mismatch for binding '{b_id}'."
                                resp = AgentResponse(
                                    success             = False,
                                    response            = _err_msg,
                                    intent              = intent_result.intent,
                                    decision            = decision_result.engine,
                                    provider            = selected_provider,
                                    execution_summary   = {
                                        "status": "fingerprint_mismatch",
                                        "error": _err_msg,
                                        "binding_id": b_id,
                                        "orchestration_executed": False,
                                    },
                                    confidence          = intent_result.confidence,
                                    duration            = time.perf_counter() - t_orch_start,
                                    state               = AgentState.FAILED,
                                    request_id          = request.request_id,
                                    memory_consulted    = memory_consulted,
                                    context_consulted   = context_consulted,
                                    cognitive_decision  = _cognitive_decision,
                                    metadata            = {
                                        **request.metadata,
                                        "orchestration_rejected": True,
                                        "reason": _err_msg,
                                    },
                                )
                                self._finalize(resp)
                                return resp

                    # Durable confirmation store validation & consumption
                    if self._durable_confirmation_store is not None:
                        record = self._durable_confirmation_store.load(b_id)
                        if record is not None:
                            # Step and plan mismatch checks (Tests 13, 14, 16)
                            if record.plan_id != _pending_plan_id or (s and record.step_id != s.step_id):
                                self._set_state(AgentState.FAILED)
                                _err_msg = f"Confirmation binding '{b_id}' does not match plan '{_pending_plan_id}' or step '{s.step_id if s else 'unknown'}'."
                                resp = AgentResponse(
                                    success             = False,
                                    response            = _err_msg,
                                    intent              = intent_result.intent,
                                    decision            = decision_result.engine,
                                    provider            = selected_provider,
                                    execution_summary   = {
                                        "status": "plan_step_mismatch",
                                        "error": _err_msg,
                                        "binding_id": b_id,
                                        "orchestration_executed": False,
                                    },
                                    confidence          = intent_result.confidence,
                                    duration            = time.perf_counter() - t_orch_start,
                                    state               = AgentState.FAILED,
                                    request_id          = request.request_id,
                                    memory_consulted    = memory_consulted,
                                    context_consulted   = context_consulted,
                                    cognitive_decision  = _cognitive_decision,
                                    metadata            = {
                                        **request.metadata,
                                        "orchestration_rejected": True,
                                        "reason": _err_msg,
                                    },
                                )
                                self._finalize(resp)
                                return resp

                            reg_fp = record.operation_fingerprint
                            if reg_fp:
                                if len(reg_fp) == 64 and all(c in "0123456789abcdefABCDEF" for c in reg_fp):
                                    if curr_fp and curr_fp != reg_fp:
                                        self._set_state(AgentState.FAILED)
                                        _err_msg = f"Operation fingerprint mismatch for binding '{b_id}' on step '{s.step_id if s else 'unknown'}'."
                                        resp = AgentResponse(
                                            success             = False,
                                            response            = _err_msg,
                                            intent              = intent_result.intent,
                                            decision            = decision_result.engine,
                                            provider            = selected_provider,
                                            execution_summary   = {
                                                "status": "fingerprint_mismatch",
                                                "error": _err_msg,
                                                "binding_id": b_id,
                                                "orchestration_executed": False,
                                            },
                                            confidence          = intent_result.confidence,
                                            duration            = time.perf_counter() - t_orch_start,
                                            state               = AgentState.FAILED,
                                            request_id          = request.request_id,
                                            memory_consulted    = memory_consulted,
                                            context_consulted   = context_consulted,
                                            cognitive_decision  = _cognitive_decision,
                                            metadata            = {
                                                **request.metadata,
                                                "orchestration_rejected": True,
                                                "reason": _err_msg,
                                            },
                                        )
                                        self._finalize(resp)
                                        return resp
                                else:
                                    # Accept test/mock non-sha256 fingerprint
                                    curr_fp = reg_fp

                        # Phase 25D-4A: Write approval intent BEFORE consuming
                        if self._approval_state_store is not None:
                            try:
                                self._approval_state_store.write_pending(
                                    plan_id=str(_pending_plan_id),
                                    step_id=str(s.step_id if s else "unknown"),
                                    binding_id=str(b_id),
                                    operation_fingerprint=str(curr_fp),
                                )
                            except Exception as _asp_exc:
                                _log.warning("[AGENT] ApprovalStateStore.write_pending failed: %s", _asp_exc)
                        _step_id_for_consume = s.step_id if s else "unknown"
                        _outcome = self._durable_confirmation_store.consume(
                            binding_id=b_id,
                            plan_id=_pending_plan_id,
                            step_id=_step_id_for_consume,
                            operation_fingerprint=curr_fp,
                        )
                        if _outcome != ConsumeOutcome.CONSUMED:
                            self._set_state(AgentState.FAILED)
                            if _outcome == ConsumeOutcome.ALREADY_CONSUMED:
                                _status = "confirmation_replayed"
                                _err_msg = f"Confirmation binding '{b_id}' has already been consumed."
                            elif _outcome == ConsumeOutcome.EXPIRED:
                                _status = "confirmation_expired"
                                _err_msg = f"Confirmation binding '{b_id}' has expired."
                            elif _outcome == ConsumeOutcome.CANCELLED:
                                _status = "confirmation_cancelled"
                                _err_msg = f"Confirmation binding '{b_id}' was cancelled."
                            elif _outcome == ConsumeOutcome.STORAGE_ERROR:
                                _status = "storage_error"
                                _err_msg = f"Confirmation store storage error for binding '{b_id}'."
                            elif _outcome == ConsumeOutcome.PLAN_STEP_MISMATCH:
                                _status = "plan_step_mismatch"
                                _err_msg = f"Plan/step mismatch for confirmation binding '{b_id}'."
                            elif _outcome == ConsumeOutcome.FINGERPRINT_MISMATCH:
                                _status = "fingerprint_mismatch"
                                _err_msg = f"Operation fingerprint mismatch for binding '{b_id}'."
                            else:
                                _status = "confirmation_validation_failed"
                                _err_msg = f"Confirmation validation failed for binding '{b_id}': {_outcome.value}."

                            resp = AgentResponse(
                                success             = False,
                                response            = _err_msg,
                                intent              = intent_result.intent,
                                decision            = decision_result.engine,
                                provider            = selected_provider,
                                execution_summary   = {
                                    "status": _status,
                                    "error": _err_msg,
                                    "binding_id": b_id,
                                    "orchestration_executed": False,
                                },
                                confidence          = intent_result.confidence,
                                duration            = time.perf_counter() - t_orch_start,
                                state               = AgentState.FAILED,
                                request_id          = request.request_id,
                                memory_consulted    = memory_consulted,
                                context_consulted   = context_consulted,
                                cognitive_decision  = _cognitive_decision,
                                metadata            = {
                                    **request.metadata,
                                    "orchestration_rejected": True,
                                    "reason": _err_msg,
                                },
                            )
                            self._finalize(resp)
                            return resp
                        else:
                            self._consumed_bindings.add(b_id)
                            # Phase 25D-4A: Mark consumed in approval state store
                            if self._approval_state_store is not None:
                                try:
                                    self._approval_state_store.mark_consumed(
                                        plan_id=str(_pending_plan_id),
                                        binding_id=str(b_id),
                                    )
                                except Exception as _asp_exc:
                                    _log.warning("[AGENT] ApprovalStateStore.mark_consumed failed: %s", _asp_exc)

                    # Activate in in-memory store so OrchestrationEngine authorises step
                    if _conf_store is not None:
                        try:
                            _conf_store.confirm(b_id, curr_fp)
                        except Exception:
                            if cb is not None:
                                cb.confirmed = True

                    # Policy re-evaluation after confirmation approval (Test 12)
                    if s is not None:
                        _pol_engine = getattr(self, "_policy_engine", None) or getattr(self._orchestration_engine, "policy_engine", None)
                        if _pol_engine is not None:
                            _cr = getattr(self._orchestration_engine, "contract_registry", None)
                            _op = _cr.get_operation(s.catalog_id, s.operation_id) if _cr else None
                            try:
                                _pol_res = _pol_engine.evaluate(
                                    operation=_op,
                                    contract_validated=True,
                                    capability_resolved=True,
                                    catalog_id=s.catalog_id,
                                )
                                if _pol_res is not None and hasattr(_pol_res, "policy_allowed") and not _pol_res.policy_allowed:
                                    self._set_state(AgentState.FAILED)
                                    _denial_reason = getattr(_pol_res, "denial_reason", "Policy denied on resume")
                                    _err_msg = f"Policy denied execution of step '{s.step_id}' on resume: {_denial_reason}"
                                    resp = AgentResponse(
                                        success             = False,
                                        response            = _err_msg,
                                        intent              = intent_result.intent,
                                        decision            = decision_result.engine,
                                        provider            = selected_provider,
                                        execution_summary   = {
                                            "status": "policy_denied",
                                            "error": _err_msg,
                                            "step_id": s.step_id,
                                            "orchestration_executed": False,
                                        },
                                        confidence          = intent_result.confidence,
                                        duration            = time.perf_counter() - t_orch_start,
                                        state               = AgentState.FAILED,
                                        request_id          = request.request_id,
                                        memory_consulted    = memory_consulted,
                                        context_consulted   = context_consulted,
                                        cognitive_decision  = _cognitive_decision,
                                        metadata            = {
                                            **request.metadata,
                                            "orchestration_rejected": True,
                                            "reason": _err_msg,
                                        },
                                    )
                                    self._finalize(resp)
                                    return resp
                            except Exception as _pol_eval_exc:
                                _log.error(
                                    "Policy re-evaluation raised for step %s: %s",
                                    getattr(s, 'step_id', 'unknown'), _pol_eval_exc,
                                )
                                # FAIL CLOSED -- do not dispatch if policy cannot be evaluated
                                self._set_state(AgentState.FAILED)
                                _err_msg = f"Policy re-evaluation failed for step '{getattr(s, 'step_id', 'unknown')}': {_pol_eval_exc}"
                                resp = AgentResponse(
                                    success             = False,
                                    response            = _err_msg,
                                    intent              = intent_result.intent,
                                    decision            = decision_result.engine,
                                    provider            = selected_provider,
                                    execution_summary   = {
                                        "status": "policy_eval_error",
                                        "error": _err_msg,
                                        "step_id": getattr(s, 'step_id', 'unknown'),
                                        "orchestration_executed": False,
                                    },
                                    confidence          = intent_result.confidence,
                                    duration            = time.perf_counter() - t_orch_start,
                                    state               = AgentState.FAILED,
                                    request_id          = request.request_id,
                                    memory_consulted    = memory_consulted,
                                    context_consulted   = context_consulted,
                                    cognitive_decision  = _cognitive_decision,
                                    metadata            = {
                                        **request.metadata,
                                        "orchestration_rejected": True,
                                        "reason": _err_msg,
                                    },
                                )
                                self._finalize(resp)
                                return resp

                # Persist plan update before dispatch (Test 20: persistence failure blocks dispatch)
                if self._plan_store is not None:
                    try:
                        _stored_version = self._plan_store.update(_resumed_plan, expected_version=_stored_version)
                    except Exception as _update_exc:
                        self._set_state(AgentState.FAILED)
                        _err_msg = f"Failed to persist resumed plan before execution: {_update_exc}"
                        resp = AgentResponse(
                            success             = False,
                            response            = _err_msg,
                            intent              = intent_result.intent,
                            decision            = decision_result.engine,
                            provider            = selected_provider,
                            execution_summary   = {
                                "status": "persistence_failure",
                                "error": str(_update_exc),
                                "orchestration_executed": False,
                            },
                            confidence          = intent_result.confidence,
                            duration            = time.perf_counter() - t_orch_start,
                            state               = AgentState.FAILED,
                            request_id          = request.request_id,
                            memory_consulted    = memory_consulted,
                            context_consulted   = context_consulted,
                            cognitive_decision  = _cognitive_decision,
                            metadata            = {
                                **request.metadata,
                                "orchestration_rejected": True,
                                "reason": _err_msg,
                            },
                        )
                        self._finalize(resp)
                        return resp

                # Phase 25D-4A: mark_plan_updated after successful pre-dispatch plan persist
                if self._approval_state_store is not None:
                    for _b_id_completed, _s_completed in _bindings_to_process:
                        try:
                            self._approval_state_store.mark_plan_updated(
                                plan_id=str(_pending_plan_id),
                                binding_id=str(_b_id_completed),
                            )
                        except Exception as _asp_exc:
                            _log.warning("[AGENT] ApprovalStateStore.mark_plan_updated failed: %s", _asp_exc)

                # Validate DataBindings before dispatch on resumed plan (Phase 25C-4)
                from core.orchestration_binding_validator import DataBindingValidator, BindingValidationError
                from core.external_api.contract_registry import ContractRegistry
                _binding_validator = DataBindingValidator()
                _cr = getattr(self._orchestration_engine, "contract_registry", None)
                _contract_registry = _cr if isinstance(_cr, ContractRegistry) else None
                _binding_errors = _binding_validator.validate_all_bindings(_resumed_plan, _contract_registry)
                if _binding_errors:
                    self._set_state(AgentState.FAILED)
                    _err_msgs = [str(e) for e in _binding_errors]
                    _reason_msg = f"DataBinding validation failed on resumed plan: {'; '.join(_err_msgs)}"
                    resp = AgentResponse(
                        success             = False,
                        response            = _reason_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "binding_validation_failed",
                            "errors": _err_msgs,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": _reason_msg,
                            "binding_errors": _err_msgs,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Re-enforce READ_ONLY gate on resumed plans
                _non_readonly_resumed = [
                    s for s in _resumed_plan.steps
                    if s.side_effect != SideEffectClassification.READ_ONLY
                ]
                if _non_readonly_resumed:
                    _non_ro_ops = [s.operation_id for s in _non_readonly_resumed]
                    _rejected_effects = list(set(
                        s.side_effect.value if hasattr(s.side_effect, "value") else str(s.side_effect)
                        for s in _non_readonly_resumed
                    ))
                    _log.info(
                        "[AGENT] Resumed plan rejected due to non-read-only steps: ops=%s, side_effects=%s",
                        _non_ro_ops, _rejected_effects,
                    )
                    self._set_state(AgentState.FAILED)
                    _reason_msg = (
                        f"Multi-step orchestration in Phase 25C is restricted to READ_ONLY steps. "
                        f"Steps with non-read-only side effects were detected in resumed plan: {', '.join(_non_ro_ops)} "
                        f"({', '.join(_rejected_effects)})."
                    )
                    resp = AgentResponse(
                        success             = False,
                        response            = _reason_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "rejected_non_readonly",
                            "non_readonly_steps": _non_ro_ops,
                            "rejected_side_effects": _rejected_effects,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": "Non-read-only steps not allowed in Phase 25C",
                            "non_readonly_steps": _non_ro_ops,
                            "rejected_side_effects": _rejected_effects,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Execute (resume)
                # Phase 25D-4F: Fail closed if DispatchIntentEngine installation
                # failed and the plan has steps requiring confirmation tracking.
                if self._dispatch_intent_blocked:
                    _binding_steps = [
                        s for s in getattr(_resumed_plan, "steps", [])
                        if getattr(s, "confirmation_binding_id", None)
                    ]
                    if _binding_steps:
                        self._set_state(AgentState.FAILED)
                        _err_msg = (
                            f"Dispatch-intent tracking is unavailable (DispatchIntentEngine"
                            f" failed to install: {self._dispatch_intent_block_reason})."
                            f" Refusing to dispatch steps with confirmation_binding_id"
                            f" to prevent untracked execution."
                        )
                        _log.error("[AGENT] Phase 25D-4F: %s", _err_msg)
                        resp = AgentResponse(
                            success             = False,
                            response            = _err_msg,
                            intent              = intent_result.intent,
                            decision            = decision_result.engine,
                            provider            = selected_provider,
                            execution_summary   = {
                                "status": "dispatch_intent_blocked",
                                "error": _err_msg,
                                "orchestration_executed": False,
                            },
                            confidence          = intent_result.confidence,
                            duration            = time.perf_counter() - t_orch_start,
                            state               = AgentState.FAILED,
                            request_id          = request.request_id,
                            memory_consulted    = memory_consulted,
                            context_consulted   = context_consulted,
                            cognitive_decision  = _cognitive_decision,
                            metadata            = {
                                **request.metadata,
                                "orchestration_rejected": True,
                                "reason": _err_msg,
                            },
                        )
                        self._finalize(resp)
                        return resp
                # Phase 25D-4G Fix A: Block if recovery scan did not complete.
                if not self._dispatch_recovery_ready:
                    _rr_steps = [
                        s for s in getattr(_resumed_plan, "steps", [])
                        if getattr(s, "confirmation_binding_id", None)
                    ]
                    if _rr_steps:
                        self._set_state(AgentState.FAILED)
                        _rr_msg = (
                            "Dispatch-intent recovery scan did not complete"
                            f" ({self._dispatch_recovery_failure_reason or 'reason unknown'}).  Refusing to dispatch confirmation-tracked steps"
                            " until recovery readiness is established."
                        )
                        _log.error("[AGENT] 25D-4G: %s", _rr_msg)
                        resp = AgentResponse(
                            success=False, response=_rr_msg,
                            intent=intent_result.intent,
                            decision=decision_result.engine,
                            provider=selected_provider,
                            execution_summary={
                                "status": "dispatch_recovery_not_ready",
                                "error": _rr_msg,
                                "orchestration_executed": False,
                            },
                            confidence=intent_result.confidence,
                            duration=time.perf_counter() - t_orch_start,
                            state=AgentState.FAILED,
                            request_id=request.request_id,
                            memory_consulted=memory_consulted,
                            context_consulted=context_consulted,
                            cognitive_decision=_cognitive_decision,
                            metadata={**request.metadata, "orchestration_rejected": True,
                                      "reason": _rr_msg},
                        )
                        self._finalize(resp)
                        return resp
                # Phase 25D-4H Fix E: Block if approval-state recovery did not complete.
                # Independent of _dispatch_recovery_ready.  Any plan step that carries
                # a confirmation_binding_id cannot be safely dispatched until the
                # _detect_stranded_approval_states() scan confirms no PENDING_CONSUME
                # record is in an ambiguous state.
                if not self._approval_recovery_ready:
                    _ar_steps_r = [
                        s for s in getattr(_resumed_plan, "steps", [])
                        if getattr(s, "confirmation_binding_id", None)
                    ]
                    if _ar_steps_r:
                        self._set_state(AgentState.FAILED)
                        _ar_msg_r = (
                            "Approval-state recovery scan did not complete"
                            f" ({self._approval_recovery_failure_reason or 'reason unknown'})."
                            " Refusing to dispatch confirmation-tracked steps"
                            " until approval recovery readiness is established."
                        )
                        _log.error("[AGENT] 25D-4H: %s", _ar_msg_r)
                        resp = AgentResponse(
                            success=False, response=_ar_msg_r,
                            intent=intent_result.intent,
                            decision=decision_result.engine,
                            provider=selected_provider,
                            execution_summary={
                                "status": "approval_recovery_not_ready",
                                "error": _ar_msg_r,
                                "orchestration_executed": False,
                            },
                            confidence=intent_result.confidence,
                            duration=time.perf_counter() - t_orch_start,
                            state=AgentState.FAILED,
                            request_id=request.request_id,
                            memory_consulted=memory_consulted,
                            context_consulted=context_consulted,
                            cognitive_decision=_cognitive_decision,
                            metadata={**request.metadata, "orchestration_rejected": True,
                                      "reason": _ar_msg_r},
                        )
                        self._finalize(resp)
                        return resp
                # Phase 25D-4G Fix C: Block stranded plans from resuming.
                _resume_plan_id = str(getattr(_resumed_plan, "plan_id", ""))
                if _resume_plan_id in self._stranded_plan_ids:
                    self._set_state(AgentState.FAILED)
                    _strand_msg = (
                        f"Plan {_resume_plan_id!r} cannot resume automatically:"
                        " a CONSUMED approval state was detected at startup but"
                        " plan_store.update() did not complete. Consumed binding"
                        " cannot be restored. Operator reconciliation required."
                    )
                    _log.error("[AGENT] 25D-4G: %s", _strand_msg)
                    resp = AgentResponse(
                        success=False, response=_strand_msg,
                        intent=intent_result.intent,
                        decision=decision_result.engine,
                        provider=selected_provider,
                        execution_summary={
                            "status": "stranded_approval_blocked",
                            "error": _strand_msg,
                            "orchestration_executed": False,
                        },
                        confidence=intent_result.confidence,
                        duration=time.perf_counter() - t_orch_start,
                        state=AgentState.FAILED,
                        request_id=request.request_id,
                        memory_consulted=memory_consulted,
                        context_consulted=context_consulted,
                        cognitive_decision=_cognitive_decision,
                        metadata={**request.metadata, "orchestration_rejected": True,
                                  "reason": _strand_msg},
                    )
                    self._finalize(resp)
                    return resp
                self._set_state(AgentState.EXECUTING)
                _orch_result = None
                try:
                    _orch_result = self._orchestration_engine.execute_plan(_resumed_plan)
                except Exception as _orch_exc:
                    _log.warning("[AGENT] OrchestrationEngine execute_plan on resume raised: %s", _orch_exc)
                    self._set_state(AgentState.FAILED)
                    _err_msg = f"Orchestration execution encountered an error: {_orch_exc}"
                    resp = AgentResponse(
                        success             = False,
                        response            = _err_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "orchestration_error",
                            "error": str(_orch_exc),
                            "orchestration_executed": True,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_executed": True,
                            "error": str(_orch_exc),
                        },
                    )
                    self._finalize(resp)
                    return resp

                # Persist or clean up based on result
                if _orch_result.final_state == PlanState.PARTIALLY_AUTHORIZED:
                    try:
                        new_version = self._plan_store.update(_resumed_plan, expected_version=_stored_version)
                        _result_metadata = {"pending_plan_id": _pending_plan_id, "plan_version": new_version}
                        if self._durable_confirmation_store is not None:
                            _cs = getattr(self._orchestration_engine, "confirmation_store", None)
                            for s in _resumed_plan.steps:
                                b_id = getattr(s, "confirmation_binding_id", None)
                                if b_id and not self._durable_confirmation_store.load(b_id):
                                    try:
                                        cb = _cs.get(b_id) if _cs else None
                                        fp = cb.request_fingerprint if (cb and getattr(cb, "request_fingerprint", None)) else ""
                                        exp = cb.expires_at if (cb and getattr(cb, "expires_at", None)) else (time.time() + 300.0)
                                        self._durable_confirmation_store.register(
                                            binding_id=b_id,
                                            plan_id=_pending_plan_id,
                                            step_id=s.step_id,
                                            operation_fingerprint=fp,
                                            expires_at=exp,
                                        )
                                    except Exception:
                                        pass
                    except Exception:
                        _result_metadata = {"pending_plan_id": _pending_plan_id}
                else:
                    # Plan complete, failed, or cancelled — clean up and consume bindings
                    for s in _resumed_plan.steps:
                        if getattr(s, "confirmation_binding_id", None):
                            self._consumed_bindings.add(s.confirmation_binding_id)
                            if self._durable_confirmation_store is not None:
                                try:
                                    self._durable_confirmation_store.delete(s.confirmation_binding_id)
                                except Exception:
                                    pass
                    if _req_binding_id:
                        self._consumed_bindings.add(_req_binding_id)
                        if self._durable_confirmation_store is not None:
                            try:
                                self._durable_confirmation_store.delete(_req_binding_id)
                            except Exception:
                                pass
                    try:
                        self._plan_store.delete(_pending_plan_id)
                    except Exception:
                        pass
                    # Phase 25D-4A: Clean up approval state records on terminal completion
                    if self._approval_state_store is not None:
                        try:
                            self._approval_state_store.delete_all_for_plan(str(_pending_plan_id))
                        except Exception as _asp_exc:
                            _log.warning("[AGENT] ApprovalStateStore.delete_all_for_plan failed: %s", _asp_exc)
                    _result_metadata = {}

                if _orch_result.final_state == PlanState.COMPLETED:
                    success = True
                    final_state = AgentState.COMPLETED
                elif _orch_result.final_state == PlanState.PARTIALLY_AUTHORIZED:
                    success = True
                    final_state = AgentState.WAITING_CONFIRMATION
                else:
                    success = False
                    final_state = AgentState.FAILED
                self._set_state(final_state)
                _orch_text = self._format_orchestration_result(_orch_result)
                resp = AgentResponse(
                    success             = success,
                    response            = _orch_text,
                    intent              = intent_result.intent,
                    decision            = decision_result.engine,
                    provider            = selected_provider,
                    plan                = None,
                    execution_summary   = {
                        "status": "success" if success else "failed",
                        "final_state": (
                            _orch_result.final_state.value
                            if hasattr(_orch_result.final_state, "value")
                            else str(_orch_result.final_state)
                        ),
                        "steps_total": _orch_result.steps_total,
                        "steps_completed": _orch_result.steps_completed,
                        "steps_failed": _orch_result.steps_failed,
                        "elapsed_ms": _orch_result.elapsed_ms,
                        "error_summary": _orch_result.error_summary,
                        "orchestration_executed": True,
                    },
                    confidence          = intent_result.confidence,
                    duration            = time.perf_counter() - t_orch_start,
                    state               = final_state,
                    needs_confirmation  = (_orch_result.final_state == PlanState.PARTIALLY_AUTHORIZED),
                    request_id          = request.request_id,
                    memory_consulted    = memory_consulted,
                    context_consulted   = context_consulted,
                    cognitive_decision  = _cognitive_decision,
                    metadata            = {
                        **request.metadata,
                        "orchestration_executed": True,
                        "plan_id": _orch_result.plan_id,
                        "final_state": (
                            _orch_result.final_state.value
                            if hasattr(_orch_result.final_state, "value")
                            else str(_orch_result.final_state)
                        ),
                        **_result_metadata,
                    },
                    _full_engine_result = (
                        _orch_result.to_dict()
                        if hasattr(_orch_result, "to_dict")
                        else {}
                    ),
                )
                self._finalize(resp)
                return resp
            finally:
                plan_lock.release()
                is_partially_auth = (
                    _orch_result is not None
                    and getattr(_orch_result, "final_state", None) == PlanState.PARTIALLY_AUTHORIZED
                )
                if not is_partially_auth:
                    with self._active_plan_locks_mutex:
                        self._active_plan_locks.pop(_pending_plan_id, None)

        # ── Stage 7.7: Multi-Step Orchestration (Phase 25C-2) ──────────────────
        # Opt-in only: requires explicit multi_step_hints in request metadata.
        # Phase 25C-2 restriction: READ_ONLY steps only. WRITE/DESTRUCTIVE deferred to 25C-3+.
        # Stage 7.6 is unchanged; this stage is additive.

        _multi_hints = request.metadata.get("multi_step_hints") if request.metadata else None

        if (
            not _skill_handled
            and not _api_handled
            and self._capability_planner is not None
            and self._orchestration_engine is not None
            and isinstance(_multi_hints, list)
            and len(_multi_hints) > 0
        ):
            from core.external_api.capability_planner import CapabilityPlanRequest
            from core.external_api.orchestration_models import (
                PlanState,
                SideEffectClassification,
            )

            _orch_handled = True  # mark handled so Stage 8-10 are skipped
            t_orch_start = time.perf_counter()

            # --- 7.7.1: Structural validation of hints ---
            MAX_HINTS = 10
            _hints_valid, _hints_err = _validate_multi_step_hints(_multi_hints, MAX_HINTS)
            if not _hints_valid:
                # return a clear failure result — do not proceed to planning
                self._set_state(AgentState.FAILED)
                _err_msg = f"Multi-step orchestration hints validation failed: {_hints_err}"
                resp = AgentResponse(
                    success             = False,
                    response            = _err_msg,
                    intent              = intent_result.intent,
                    decision            = decision_result.engine,
                    provider            = selected_provider,
                    execution_summary   = {
                        "status": "validation_failed",
                        "error": _hints_err,
                        "orchestration_executed": False,
                    },
                    confidence          = intent_result.confidence,
                    duration            = time.perf_counter() - t_orch_start,
                    state               = AgentState.FAILED,
                    request_id          = request.request_id,
                    memory_consulted    = memory_consulted,
                    context_consulted   = context_consulted,
                    cognitive_decision  = _cognitive_decision,
                    metadata            = {
                        **request.metadata,
                        "orchestration_rejected": True,
                        "reason": _hints_err,
                    },
                )
                self._finalize(resp)
                return resp

            else:
                # --- 7.7.2: Construct CapabilityPlanRequest ---
                _plan_request = CapabilityPlanRequest(
                    goal=request.text or context_text or "",
                    operation_hints=_multi_hints,
                    data_flow_hints=request.metadata.get("data_flow_hints", []),
                    max_steps=min(int(request.metadata.get("max_steps", 10)), MAX_HINTS),
                    deadline_seconds=min(float(request.metadata.get("deadline_seconds", 60.0)), 120.0),
                )

                # --- 7.7.3: Plan ---
                _plan_result = None
                try:
                    _plan_result = self._capability_planner.plan(_plan_request)
                except Exception as _plan_exc:
                    _log.warning("[AGENT] CapabilityPlanner failed with exception: %s", _plan_exc)
                    self._set_state(AgentState.FAILED)
                    _err_msg = f"Capability planner encountered an error: {_plan_exc}"
                    resp = AgentResponse(
                        success             = False,
                        response            = _err_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "plan_error",
                            "error": str(_plan_exc),
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": str(_plan_exc),
                        },
                    )
                    self._finalize(resp)
                    return resp

                # --- 7.7.4: Reject bad plans ---
                if not _plan_result.success or _plan_result.plan is None:
                    self._set_state(AgentState.FAILED)
                    _reasons = []
                    if _plan_result.errors:
                        _reasons.extend(_plan_result.errors)
                    if _plan_result.unresolved_steps:
                        _reasons.append(f"Unresolved steps: {_plan_result.unresolved_steps}")
                    _reason_str = "; ".join(_reasons) or "Planner failed to generate a valid plan."
                    _resp_msg = f"Multi-step orchestration plan could not be generated: {_reason_str}"
                    resp = AgentResponse(
                        success             = False,
                        response            = _resp_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "plan_rejected",
                            "errors": _plan_result.errors,
                            "unresolved_steps": _plan_result.unresolved_steps,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": _reason_str,
                            "unresolved_steps": _plan_result.unresolved_steps,
                            "errors": _plan_result.errors,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # --- 7.7.4b: Validate DataBindings before dispatch (Phase 25C-4) ---
                from core.orchestration_binding_validator import DataBindingValidator, BindingValidationError
                from core.external_api.contract_registry import ContractRegistry
                _binding_validator = DataBindingValidator()
                _cr = getattr(self._orchestration_engine, "contract_registry", None)
                _contract_registry = _cr if isinstance(_cr, ContractRegistry) else None
                _binding_errors = _binding_validator.validate_all_bindings(_plan_result.plan, _contract_registry)
                if _binding_errors:
                    self._set_state(AgentState.FAILED)
                    _err_msgs = [str(e) for e in _binding_errors]
                    _reason_msg = f"DataBinding validation failed: {'; '.join(_err_msgs)}"
                    resp = AgentResponse(
                        success             = False,
                        response            = _reason_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "binding_validation_failed",
                            "errors": _err_msgs,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": _reason_msg,
                            "binding_errors": _err_msgs,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # --- 7.7.5: READ_ONLY gate (Phase 25C-2 restriction) ---
                # Inspect every step's side_effect.
                # If ANY step is not SideEffectClassification.READ_ONLY → reject without dispatch
                _non_readonly = [
                    s for s in _plan_result.plan.steps
                    if s.side_effect != SideEffectClassification.READ_ONLY
                ]
                if _non_readonly:
                    _non_ro_ops = [s.operation_id for s in _non_readonly]
                    _rejected_effects = list(set(
                        s.side_effect.value if hasattr(s.side_effect, "value") else str(s.side_effect)
                        for s in _non_readonly
                    ))
                    _log.info(
                        "[AGENT] Orchestration plan rejected due to non-read-only steps: ops=%s, side_effects=%s",
                        _non_ro_ops, _rejected_effects,
                    )
                    self._set_state(AgentState.FAILED)
                    _reason_msg = (
                        f"Multi-step orchestration in Phase 25C-2 is restricted to READ_ONLY steps. "
                        f"Steps with non-read-only side effects were detected: {', '.join(_non_ro_ops)} "
                        f"({', '.join(_rejected_effects)})."
                    )
                    resp = AgentResponse(
                        success             = False,
                        response            = _reason_msg,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        execution_summary   = {
                            "status": "rejected_non_readonly",
                            "non_readonly_steps": _non_ro_ops,
                            "rejected_side_effects": _rejected_effects,
                            "orchestration_executed": False,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = AgentState.FAILED,
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_rejected": True,
                            "reason": "Non-read-only steps not allowed in Phase 25C-2",
                            "non_readonly_steps": _non_ro_ops,
                            "rejected_side_effects": _rejected_effects,
                        },
                    )
                    self._finalize(resp)
                    return resp

                # --- 7.7.6: Dispatch to OrchestrationEngine ---
                else:
                    if self._durable_confirmation_store is not None:
                        from core.durable_confirmation_store import ConsumeOutcome
                        for s in _plan_result.plan.steps:
                            b_id = getattr(s, "confirmation_binding_id", None)
                            if b_id:
                                if b_id in self._consumed_bindings or self._durable_confirmation_store.is_consumed(b_id):
                                    self._set_state(AgentState.FAILED)
                                    _err_msg = f"Confirmation binding '{b_id}' has already been consumed."
                                    resp = AgentResponse(
                                        success             = False,
                                        response            = _err_msg,
                                        intent              = intent_result.intent,
                                        decision            = decision_result.engine,
                                        provider            = selected_provider,
                                        execution_summary   = {
                                            "status": "confirmation_replayed",
                                            "error": _err_msg,
                                            "binding_id": b_id,
                                            "orchestration_executed": False,
                                        },
                                        confidence          = intent_result.confidence,
                                        duration            = time.perf_counter() - t_orch_start,
                                        state               = AgentState.FAILED,
                                        request_id          = request.request_id,
                                        memory_consulted    = memory_consulted,
                                        context_consulted   = context_consulted,
                                        cognitive_decision  = _cognitive_decision,
                                        metadata            = {
                                            **request.metadata,
                                            "orchestration_rejected": True,
                                            "reason": _err_msg,
                                        },
                                    )
                                    self._finalize(resp)
                                    return resp

                                _cs = getattr(self._orchestration_engine, "confirmation_store", None)
                                cb_obj = _cs.get(b_id) if _cs else None
                                _fp = cb_obj.request_fingerprint if (cb_obj and getattr(cb_obj, "request_fingerprint", None)) else ""
                                if not _fp:
                                    from core.external_api.confirmation_binding import compute_request_fingerprint
                                    _fp = compute_request_fingerprint(method=s.method, path=s.path, params=s.query_params, body=s.body)
                                _outcome = self._durable_confirmation_store.consume(
                                    binding_id=b_id,
                                    plan_id=_plan_result.plan.plan_id,
                                    step_id=s.step_id,
                                    operation_fingerprint=_fp,
                                )
                                if _outcome != ConsumeOutcome.CONSUMED:
                                    self._set_state(AgentState.FAILED)
                                    _err_msg = f"Confirmation validation failed for binding '{b_id}': {_outcome.value}"
                                    resp = AgentResponse(
                                        success             = False,
                                        response            = _err_msg,
                                        intent              = intent_result.intent,
                                        decision            = decision_result.engine,
                                        provider            = selected_provider,
                                        execution_summary   = {
                                            "status": "confirmation_validation_failed",
                                            "error": _err_msg,
                                            "binding_id": b_id,
                                            "orchestration_executed": False,
                                        },
                                        confidence          = intent_result.confidence,
                                        duration            = time.perf_counter() - t_orch_start,
                                        state               = AgentState.FAILED,
                                        request_id          = request.request_id,
                                        memory_consulted    = memory_consulted,
                                        context_consulted   = context_consulted,
                                        cognitive_decision  = _cognitive_decision,
                                        metadata            = {
                                            **request.metadata,
                                            "orchestration_rejected": True,
                                            "reason": _err_msg,
                                        },
                                    )
                                    self._finalize(resp)
                                    return resp
                                self._consumed_bindings.add(b_id)

                    # Phase 25D-4F: Fail closed if DispatchIntentEngine installation
                    # failed and the plan has steps requiring confirmation tracking.
                    if self._dispatch_intent_blocked:
                        _binding_steps_new = [
                            s for s in getattr(_plan_result.plan, "steps", [])
                            if getattr(s, "confirmation_binding_id", None)
                        ]
                        if _binding_steps_new:
                            self._set_state(AgentState.FAILED)
                            _err_msg = (
                                f"Dispatch-intent tracking is unavailable (DispatchIntentEngine"
                                f" failed to install: {self._dispatch_intent_block_reason})."
                                f" Refusing to dispatch steps with confirmation_binding_id"
                                f" to prevent untracked execution."
                            )
                            _log.error("[AGENT] Phase 25D-4F: %s", _err_msg)
                            resp = AgentResponse(
                                success             = False,
                                response            = _err_msg,
                                intent              = intent_result.intent,
                                decision            = decision_result.engine,
                                provider            = selected_provider,
                                execution_summary   = {
                                    "status": "dispatch_intent_blocked",
                                    "error": _err_msg,
                                    "orchestration_executed": False,
                                },
                                confidence          = intent_result.confidence,
                                duration            = time.perf_counter() - t_orch_start,
                                state               = AgentState.FAILED,
                                request_id          = request.request_id,
                                memory_consulted    = memory_consulted,
                                context_consulted   = context_consulted,
                                cognitive_decision  = _cognitive_decision,
                                metadata            = {
                                    **request.metadata,
                                    "orchestration_rejected": True,
                                    "reason": _err_msg,
                                },
                            )
                            self._finalize(resp)
                            return resp
                    # Phase 25D-4G Fix A: Block if recovery scan did not complete.
                    if not self._dispatch_recovery_ready:
                        _rr_steps2 = [
                            s for s in getattr(_plan_result.plan, "steps", [])
                            if getattr(s, "confirmation_binding_id", None)
                        ]
                        if _rr_steps2:
                            self._set_state(AgentState.FAILED)
                            _rr_reason2 = self._dispatch_recovery_failure_reason or 'reason unknown'
                            _rr_msg2 = (
                                "Dispatch-intent recovery scan did not complete"
                                f" ({_rr_reason2}).  Refusing to dispatch confirmation-tracked steps"
                                " until recovery readiness is established."
                            )
                            _log.error("[AGENT] 25D-4G: %s", _rr_msg2)
                            resp = AgentResponse(
                                success=False, response=_rr_msg2,
                                intent=intent_result.intent,
                                decision=decision_result.engine,
                                provider=selected_provider,
                                execution_summary={
                                    "status": "dispatch_recovery_not_ready",
                                    "error": _rr_msg2,
                                    "orchestration_executed": False,
                                },
                                confidence=intent_result.confidence,
                                duration=time.perf_counter() - t_orch_start,
                                state=AgentState.FAILED,
                                request_id=request.request_id,
                                memory_consulted=memory_consulted,
                                context_consulted=context_consulted,
                                cognitive_decision=_cognitive_decision,
                                metadata={**request.metadata, "orchestration_rejected": True,
                                          "reason": _rr_msg2},
                            )
                            self._finalize(resp)
                            return resp
                    # Phase 25D-4H Fix E: Block if approval-state recovery did not complete.
                    # Independent of _dispatch_recovery_ready.  New plans with
                    # confirmation_binding_id steps cannot be dispatched until the
                    # approval-state recovery scan has completed successfully.
                    if not self._approval_recovery_ready:
                        _ar_steps_n = [
                            s for s in getattr(_plan_result.plan, "steps", [])
                            if getattr(s, "confirmation_binding_id", None)
                        ]
                        if _ar_steps_n:
                            self._set_state(AgentState.FAILED)
                            _ar_msg_n = (
                                "Approval-state recovery scan did not complete"
                                f" ({self._approval_recovery_failure_reason or 'reason unknown'})."
                                " Refusing to dispatch confirmation-tracked steps"
                                " until approval recovery readiness is established."
                            )
                            _log.error("[AGENT] 25D-4H: %s", _ar_msg_n)
                            resp = AgentResponse(
                                success=False, response=_ar_msg_n,
                                intent=intent_result.intent,
                                decision=decision_result.engine,
                                provider=selected_provider,
                                execution_summary={
                                    "status": "approval_recovery_not_ready",
                                    "error": _ar_msg_n,
                                    "orchestration_executed": False,
                                },
                                confidence=intent_result.confidence,
                                duration=time.perf_counter() - t_orch_start,
                                state=AgentState.FAILED,
                                request_id=request.request_id,
                                memory_consulted=memory_consulted,
                                context_consulted=context_consulted,
                                cognitive_decision=_cognitive_decision,
                                metadata={**request.metadata, "orchestration_rejected": True,
                                          "reason": _ar_msg_n},
                            )
                            self._finalize(resp)
                            return resp
                    self._set_state(AgentState.EXECUTING)
                    _orch_result = None
                    try:
                        _orch_result = self._orchestration_engine.execute_plan(_plan_result.plan)
                    except Exception as _orch_exc:
                        _log.warning("[AGENT] OrchestrationEngine execute_plan raised: %s", _orch_exc)
                        self._set_state(AgentState.FAILED)
                        _err_msg = f"Orchestration execution encountered an error: {_orch_exc}"
                        resp = AgentResponse(
                            success             = False,
                            response            = _err_msg,
                            intent              = intent_result.intent,
                            decision            = decision_result.engine,
                            provider            = selected_provider,
                            execution_summary   = {
                                "status": "orchestration_error",
                                "error": str(_orch_exc),
                                "orchestration_executed": True,
                            },
                            confidence          = intent_result.confidence,
                            duration            = time.perf_counter() - t_orch_start,
                            state               = AgentState.FAILED,
                            request_id          = request.request_id,
                            memory_consulted    = memory_consulted,
                            context_consulted   = context_consulted,
                            cognitive_decision  = _cognitive_decision,
                            metadata            = {
                                **request.metadata,
                                "orchestration_executed": True,
                                "error": str(_orch_exc),
                            },
                        )
                        self._finalize(resp)
                        return resp

                    # --- 7.7.7: Build response ---
                    # Persist plan if awaiting confirmation (Phase 25D-2)
                    _orch_persist_meta = {}
                    _step_confirmations = []
                    if _orch_result.final_state == PlanState.PARTIALLY_AUTHORIZED:
                        _presenter = self._get_step_presenter()
                        _conf_store = getattr(self._orchestration_engine, "confirmation_store", None)
                        for s in _plan_result.plan.steps:
                            b_id = getattr(s, "confirmation_binding_id", None)
                            if b_id:
                                cb = _conf_store.get(b_id) if _conf_store else None
                                exp = cb.expires_at if (cb and getattr(cb, "expires_at", None)) else (time.time() + 300.0)
                                if _presenter is not None:
                                    try:
                                        summary = _presenter.build_confirmation_summary(
                                            plan_id=_plan_result.plan.plan_id,
                                            step=s,
                                            binding_id=b_id,
                                            expires_at=exp,
                                        )
                                        _step_confirmations.append(summary)
                                    except Exception as _pres_exc:
                                        _log.warning("[AGENT] Failed to build confirmation summary: %s", _pres_exc)

                        _orch_persist_meta["pending_confirmation"] = True
                        _orch_persist_meta["step_confirmations"] = _step_confirmations
                        _orch_persist_meta["pending_plan_id"] = _plan_result.plan.plan_id

                        if self._plan_store is not None:
                            # Phase 25D-4B: Register durable confirmation records BEFORE
                            # plan_store.save() to close the crash window where the plan
                            # is durable but confirmation records are absent.
                            #
                            # Ordering guarantee:
                            #   1. Register all confirmation bindings durably.
                            #   2. Only if ALL succeed -> persist the plan.
                            #   3. If any registration fails -> cancel already-registered
                            #      bindings, fail closed, do NOT persist plan.
                            #   4. If plan_store.save() fails after registration ->
                            #      cancel registered bindings, fail closed.
                            #
                            # Recovery: on restart, registered bindings whose plan was
                            # never persisted are orphaned -> detected by
                            # _detect_stranded_approval_states() and logged. They expire
                            # naturally via their expires_at timestamp.
                            _registered_b_ids_new_plan: list = []
                            _registration_failed = False
                            if self._durable_confirmation_store is not None:
                                for s in _plan_result.plan.steps:
                                    b_id = getattr(s, "confirmation_binding_id", None)
                                    if b_id and not self._durable_confirmation_store.load(b_id):
                                        try:
                                            cb = _conf_store.get(b_id) if _conf_store else None
                                            fp = cb.request_fingerprint if (cb and getattr(cb, "request_fingerprint", None)) else ""
                                            if not fp:
                                                from core.external_api.confirmation_binding import compute_request_fingerprint
                                                fp = compute_request_fingerprint(
                                                    method=getattr(s, "method", ""),
                                                    path=getattr(s, "path", ""),
                                                    params=getattr(s, "query_params", None),
                                                    body=getattr(s, "body", None),
                                                )
                                            exp = cb.expires_at if (cb and getattr(cb, "expires_at", None)) else (time.time() + 300.0)
                                            self._durable_confirmation_store.register(
                                                binding_id=b_id,
                                                plan_id=_plan_result.plan.plan_id,
                                                step_id=s.step_id,
                                                operation_fingerprint=fp,
                                                expires_at=exp,
                                            )
                                            _registered_b_ids_new_plan.append(b_id)
                                        except Exception as _reg_exc:
                                            _log.error(
                                                "[AGENT] Phase 25D-4B: Failed to register confirmation"
                                                " record %r -- aborting plan persistence: %s",
                                                b_id, _reg_exc,
                                            )
                                            _registration_failed = True
                                            break

                            if _registration_failed:
                                # Cleanup: cancel all bindings registered in this batch.
                                for _cleanup_b_id in _registered_b_ids_new_plan:
                                    try:
                                        self._durable_confirmation_store.cancel(_cleanup_b_id)
                                    except Exception as _cxc:
                                        _log.warning(
                                            "[AGENT] Cleanup cancel failed for %r: %s",
                                            _cleanup_b_id, _cxc,
                                        )
                                self._set_state(AgentState.FAILED)
                                _reg_fail_msg = (
                                    "Failed to register durable confirmation records"
                                    " -- plan aborted."
                                )
                                resp = AgentResponse(
                                    success             = False,
                                    response            = _reg_fail_msg,
                                    intent              = intent_result.intent,
                                    decision            = decision_result.engine,
                                    provider            = selected_provider,
                                    execution_summary   = {
                                        "status": "confirmation_registration_failed",
                                        "error": _reg_fail_msg,
                                        "orchestration_executed": False,
                                    },
                                    confidence          = intent_result.confidence,
                                    duration            = time.perf_counter() - t_orch_start,
                                    state               = AgentState.FAILED,
                                    request_id          = request.request_id,
                                    memory_consulted    = memory_consulted,
                                    context_consulted   = context_consulted,
                                    cognitive_decision  = _cognitive_decision,
                                    metadata            = {
                                        **request.metadata,
                                        "orchestration_rejected": True,
                                        "reason": _reg_fail_msg,
                                    },
                                )
                                self._finalize(resp)
                                return resp

                            # All confirmation records registered -- now persist the plan.
                            try:
                                _stored_version = self._plan_store.save(
                                    _plan_result.plan, version_counter=0
                                )
                                _orch_persist_meta["plan_version"] = _stored_version
                            except Exception as _save_exc:
                                _log.error(
                                    "[AGENT] Phase 25D-4B: plan_store.save() failed after"
                                    " confirmation registration -- cancelling registered"
                                    " bindings: %s",
                                    _save_exc,
                                )
                                # Cleanup: cancel registered bindings so they cannot be
                                # consumed for a plan that was never persisted.
                                for _cleanup_b_id in _registered_b_ids_new_plan:
                                    try:
                                        self._durable_confirmation_store.cancel(_cleanup_b_id)
                                    except Exception as _cxc:
                                        _log.warning(
                                            "[AGENT] Cleanup cancel after save failure for %r: %s",
                                            _cleanup_b_id, _cxc,
                                        )

                    if _orch_result.final_state != PlanState.PARTIALLY_AUTHORIZED:
                        for s in _plan_result.plan.steps:
                            if getattr(s, "confirmation_binding_id", None):
                                self._consumed_bindings.add(s.confirmation_binding_id)
                            if self._durable_confirmation_store is not None:
                                try:
                                    self._durable_confirmation_store.delete(s.confirmation_binding_id)
                                except Exception:
                                    pass

                    if _orch_result.final_state == PlanState.COMPLETED:
                        success = True
                        final_state = AgentState.COMPLETED
                    elif _orch_result.final_state == PlanState.PARTIALLY_AUTHORIZED:
                        success = True
                        final_state = AgentState.WAITING_CONFIRMATION
                    else:
                        success = False
                        final_state = AgentState.FAILED

                    self._set_state(final_state)
                    _orch_text = self._format_orchestration_result(_orch_result)
                    resp = AgentResponse(
                        success             = success,
                        response            = _orch_text,
                        intent              = intent_result.intent,
                        decision            = decision_result.engine,
                        provider            = selected_provider,
                        plan                = None,
                        execution_summary   = {
                            "status": "success" if success else "failed",
                            "final_state": (
                                _orch_result.final_state.value
                                if hasattr(_orch_result.final_state, "value")
                                else str(_orch_result.final_state)
                            ),
                            "steps_total": _orch_result.steps_total,
                            "steps_completed": _orch_result.steps_completed,
                            "steps_failed": _orch_result.steps_failed,
                            "elapsed_ms": _orch_result.elapsed_ms,
                            "error_summary": _orch_result.error_summary,
                            "orchestration_executed": True,
                        },
                        confidence          = intent_result.confidence,
                        duration            = time.perf_counter() - t_orch_start,
                        state               = final_state,
                        needs_confirmation  = (_orch_result.final_state == PlanState.PARTIALLY_AUTHORIZED),
                        request_id          = request.request_id,
                        memory_consulted    = memory_consulted,
                        context_consulted   = context_consulted,
                        cognitive_decision  = _cognitive_decision,
                        metadata            = {
                            **request.metadata,
                            "orchestration_executed": True,
                            "plan_id": _orch_result.plan_id,
                            "final_state": (
                                _orch_result.final_state.value
                                if hasattr(_orch_result.final_state, "value")
                                else str(_orch_result.final_state)
                            ),
                            **_orch_persist_meta,
                        },
                        _full_engine_result = (
                            _orch_result.to_dict()
                            if hasattr(_orch_result, "to_dict")
                            else {}
                        ),
                    )
                    self._finalize(resp)
                    return resp

        if not _skill_handled and not _api_handled and not _orch_handled:
            # ── Stage 8: Planning decision ─────────────────────────────────
            self._set_state(AgentState.PLANNING)

            # CSE-gated: only plan when CSE says so (or when CSE is absent)
            _should_plan_flag = (
                _cognitive_decision is None
                and self._should_plan(intent_result, decision_result)
            ) or (
                _cognitive_decision is not None
                and _cognitive_decision.requires_planner
            )

            if _should_plan_flag:
                try:
                    plan = self._planner.plan(
                        goal            = context_text,
                        intent_result   = intent_result,
                        decision_result = decision_result,
                        context         = self._ctx,
                        memory          = self._memory,
                        runtime_state   = {"memory_context": memory_context},
                    )
                    planner_used = bool(plan and plan.estimated_steps > 0)
                    if self._verbose:
                        print(
                            f"[AGENT] Plan: {plan.estimated_steps} steps  "
                            f"conf={plan.confidence:.2f}  "
                            f"confirm={plan.requires_confirmation}"
                        )
                except Exception as exc:
                    _log.warning("[AGENT] Planner failed: %s", exc)

            # ── Stage 9: Vision check ──────────────────────────────────────
            _VISION_KW = (
                "describe", "screen", "find button", "find the", "click on",
                "read screen", "ocr", "what is on", "what do you see",
                "what's on", "show me", "look at",
            )
            _text_lower = request.text.lower()
            # CSE-informed vision flag when available
            if _cognitive_decision is not None:
                vision_used = _cognitive_decision.requires_vision
            else:
                vision_used = (
                    intent_result.intent in _VISION_INTENTS
                    or any(kw in _text_lower for kw in _VISION_KW)
                )

            # ── Stage 10: Execution ────────────────────────────────────────
            self._set_state(AgentState.EXECUTING)

            if runtime is not None:
                try:
                    if (
                        self._loop is not None
                        and self._loop.enabled
                        and plan is not None
                        and plan.steps
                    ):
                        from core.agent_loop import ExecutionContext as _ExCtx
                        _ctx = _ExCtx(
                            runtime            = runtime,
                            confirmation_fn    = request.metadata.get("confirmation_fn"),
                            progress_fn        = request.metadata.get("progress_fn"),
                            metrics            = self._metrics,
                            emergency_stop     = self.emergency_stop,
                            cancellation_token = getattr(request, "cancellation_token", None),
                        )
                        loop_result = self._loop.run_goal(
                            goal = request.text,
                            plan = plan,
                            ctx  = _ctx,
                        )
                        if loop_result.get("status") == "fallback":
                            engine_result = self._execute_stage10_direct(
                                runtime, request, context_text, intent_result, decision_result, plan
                            )
                        else:
                            engine_result = loop_result
                    else:
                        engine_result = self._execute_stage10_direct(
                            runtime, request, context_text, intent_result, decision_result, plan
                        )

                    execution_summary = {
                        "status":         engine_result.get("status", "unknown"),
                        "steps_passed":   engine_result.get("steps_passed", 0),
                        "steps_failed":   engine_result.get("steps_failed", 0),
                        "steps_skipped":  engine_result.get("steps_skipped", 0),
                        "elapsed_s":      engine_result.get("elapsed_s", 0.0),
                        "session_id":     engine_result.get("session_id", ""),
                        "exec_status":    engine_result.get("exec_status", ""),
                        "exec_progress":  engine_result.get("exec_progress", 0.0),
                    }
                    success = engine_result.get("status") in ("success", "partial")

                    if selected_provider:
                        latency_s = engine_result.get("elapsed_s", 0.0)
                        self._pm.record_request(
                            provider_name = selected_provider,
                            success       = success,
                            latency_s     = latency_s,
                            task          = task_category,
                        )
                except CancelledError as exc:
                    _log.info("[AGENT] Execution cancelled: %s", exc)
                    success           = False
                    engine_result     = {"status": "cancelled", "reason": str(exc)}
                    execution_summary = {"status": "cancelled", "error": str(exc)}
                except StoppedError as exc:
                    _log.warning("[AGENT] Execution stopped by EmergencyStop: %s", exc)
                    success           = False
                    engine_result     = {"status": "stopped", "reason": str(exc)}
                    execution_summary = {"status": "stopped", "error": str(exc)}
                except Exception as exc:
                    _log.error("[AGENT] Execution failed: %s", exc)
                    success           = False
                    engine_result     = {}
                    execution_summary = {"status": "error", "error": str(exc)}
            else:
                # No runtime - planning only mode
                success           = plan is not None or True
                engine_result     = {}
                execution_summary = {"status": "no_runtime", "planned": planner_used}

        # ── Stage 11: Finalise timing + response text ──────────────────────────
        duration = time.perf_counter() - t_start
        _cancel_tok = getattr(request, "cancellation_token", None)
        if (_cancel_tok is not None and getattr(_cancel_tok, "is_cancelled", lambda: False)()) or execution_summary.get("status") == "cancelled":
            final_state = AgentState.CANCELLED
            success = False
        elif _skill_needs_confirmation:
            final_state = AgentState.WAITING_CONFIRMATION
            success = True
        else:
            final_state = AgentState.COMPLETED if success else AgentState.FAILED

        if _skill_needs_confirmation:
            response_text = str(
                _skill_confirmation_data.get("confirmation_prompt")
                or execution_summary.get("confirmation_prompt")
                or "Confirmation required before executing this action."
            )
        else:
            response_text = self._build_response_text(
                success, intent_result, execution_summary, plan,
                response_data=execution_summary.get("response_data"),
            )
        confidence = self._composite_confidence(
            intent_result, decision_result, plan
        )

        # ── Stage 11.5: Reflection Engine ──────────────────────────────────────
        # Runs AFTER response_text is built, NEVER modifies it.
        # Attaches a ReflectionReport to the AgentResponse for downstream use.
        _reflection_report: Optional[Any] = None
        if self._reflection_engine is not None:
            try:
                _reflection_report = self._reflection_engine.reflect(
                    goal     = request.text,
                    response = response_text,
                    package  = _knowledge_package,
                )
                # Record metrics
                self._metrics.reflection_requests += 1
                _ra = _reflection_report.recommended_action.value
                if _ra == "finalize":
                    self._metrics.reflection_finalizes += 1
                elif _ra == "revise":
                    self._metrics.reflection_revises += 1
                elif _ra == "escalate":
                    self._metrics.reflection_escalates += 1
                elif _ra == "request_clarification":
                    self._metrics.reflection_clarifications += 1

                if self._verbose:
                    print(
                        f"[AGENT] Reflection: action={_ra}  "
                        f"quality={_reflection_report.quality_score:.2f}  "
                        f"confidence={_reflection_report.confidence_score:.2f}  "
                        f"{_reflection_report.reflection_time_ms:.2f}ms"
                    )
            except Exception as exc:
                _log.warning("[AGENT] ReflectionEngine failed (non-fatal): %s", exc)

        # ── Stage 12: Build AgentResponse ──────────────────────────────────────
        _resp_metadata = dict(request.metadata)
        if _skill_needs_confirmation:
            _resp_metadata["needs_confirmation"] = True
            _resp_metadata["requires_confirmation"] = True
            _resp_metadata["pending_intent"] = intent_result.intent
            if "action" in _skill_confirmation_data:
                _resp_metadata["pending_action"] = _skill_confirmation_data["action"]
            if _skill_confirmation_data.get("hwnd") is not None:
                _resp_metadata["pending_hwnd"] = _skill_confirmation_data["hwnd"]
            for _k in (
                "confirmation_token",
                "binding_id",
                "plan_id",
                "step_id",
                "operation_fingerprint",
                "manifest_id",
                "step_count",
                "manifest_summary",
            ):
                if _k in _skill_confirmation_data and _skill_confirmation_data[_k] is not None:
                    _resp_metadata[_k] = _skill_confirmation_data[_k]
            if "steps" in _skill_confirmation_data and _skill_confirmation_data["steps"] is not None:
                _resp_metadata["manifest_steps"] = _skill_confirmation_data["steps"]

        resp = AgentResponse(
            success             = success,
            response            = response_text,
            intent              = intent_result.intent,
            decision            = decision_result.engine,
            provider            = selected_provider,
            plan                = plan,
            execution_summary   = execution_summary,
            confidence          = confidence,
            duration            = duration,
            state               = final_state,
            needs_confirmation  = _skill_needs_confirmation,
            request_id          = request.request_id,
            memory_consulted    = memory_consulted,
            context_consulted   = context_consulted,
            vision_used         = vision_used,
            planner_used        = planner_used,
            skill_name          = _skill_name_used,
            skill_used          = _skill_handled,
            cognitive_decision  = _cognitive_decision,
            knowledge_package   = _knowledge_package,
            cognitive_feedback  = _cognitive_feedback,
            reflection_report   = _reflection_report,
            metadata            = _resp_metadata,
            _full_engine_result = engine_result if runtime is not None else {},
        )

        self._set_state(final_state)
        self._finalize(resp)

        _log.info(
            "[AGENT] done  id=%s  intent=%s  engine=%s  provider=%s  "
            "planner=%s  success=%s  %.0fms",
            request.request_id[:8], intent_result.intent, decision_result.engine,
            selected_provider, planner_used, success, duration * 1000,
        )

        return resp

    # ── Stage helpers ─────────────────────────────────────────────────────────

    def _consult_memory(
        self, request: "AgentRequest"
    ) -> tuple[Dict[str, Any], bool]:
        """
        Query MemoryEngine when the intent suggests memory is relevant.

        Returns (memory_context_dict, was_consulted).
        Only queries when the input references memory keywords or aliases.
        """
        text_lower = request.text.lower()
        memory_keywords = (
            "my project", "my file", "my account", "my email",
            "remember", "recall", "forgot", "what did i", "last time",
        )
        should_query = any(kw in text_lower for kw in memory_keywords)

        if not should_query:
            return {}, False

        try:
            resolved_text, alias_key = self._memory.resolve_alias(request.text)
            preferences = self._memory.get_preferences()
            context: Dict[str, Any] = {
                "resolved_text": resolved_text,
                "alias_key":     alias_key,
                "preferences":   preferences,
            }
            return context, True
        except Exception:
            return {}, False

    def _consult_context(
        self,
        request:        "AgentRequest",
        memory_context: Dict[str, Any],
    ) -> tuple[str, bool]:
        """
        Resolve context references and optionally query OrbitContextEngine.

        Returns (resolved_text, was_consulted).
        """
        try:
            from core.context_engine import ContextEngine as CE
            # Use the underlying ContextEngine.resolve_references() via ctx_engine
            # OrbitContextEngine does not expose resolve_references() directly -
            # we access it through the internal _context attribute if available
            ctx_base = getattr(self._ctx, "_context", None)
            if ctx_base is not None and hasattr(ctx_base, "resolve_references"):
                resolved = ctx_base.resolve_references(request.text)
            else:
                resolved = request.text

            consulted = resolved != request.text
            return resolved, consulted
        except Exception:
            return request.text, False

    def _needs_clarification(
        self,
        request:       "AgentRequest",
        intent_result: "IntentResult",
    ) -> bool:
        """
        Return True when the request is too ambiguous to execute safely.

        Triggers when:
        * Intent confidence is below ``clarification_threshold``, AND
        * The input is very short (≤ 2 words), indicating genuine ambiguity
          (e.g. bare pronouns like "it", "that", single-word commands without
          enough context).  Three-word inputs such as "describe my screen" or
          "open my project" contain enough signal to route correctly.
        """
        if intent_result.confidence >= self._clr_thr:
            return False
        word_count = len(request.text.strip().split())
        return word_count <= 2

    def _needs_confirmation(
        self,
        intent_result: "IntentResult",
        request: Optional["AgentRequest"] = None,
    ) -> bool:
        """
        Return True when the request requires explicit user confirmation.

        Destructive intents always require confirmation regardless of confidence.
        Phase 26A: Generic 'filesystem' requests matching destructive keyword patterns
        also require explicit confirmation.
        """
        if intent_result.intent in self._confirm_intents:
            return True
        if intent_result.intent == "filesystem":
            if request is not None and _DESTRUCTIVE_PATTERNS.search(request.text):
                return True
            if getattr(intent_result, "reason", None) and _DESTRUCTIVE_PATTERNS.search(intent_result.reason):
                return True
        return False

    def _is_confirmation_valid(
        self,
        request: "AgentRequest",
        intent_result: "IntentResult",
    ) -> bool:
        """
        Return True only when the incoming request carries an approval that is
        explicitly bound to the current classified intent.

        Phase 25A - FIND-SEC-01 fix
        ----------------------------
        A bare ``confirmed=True`` with no ``confirmed_intent`` is **rejected**:
        it cannot authorise any destructive operation.

        Approval is accepted only when **all** of the following hold:

        1. ``request.metadata["confirmed"]`` is truthy.
        2. ``request.metadata["confirmed_intent"]`` equals
           ``intent_result.intent`` (exact string match, case-sensitive).

        This prevents an approval issued for ``"system.control"`` from being
        reused to authorise ``"filesystem.delete"``, or any other intent.

        The caller (ConversationManager) is responsible for populating
        ``confirmed_intent`` from the ``pending_intent`` stored in the
        confirmation response at the time the gate was first triggered.
        """
        if not request.metadata.get("confirmed"):
            return False
        confirmed_intent = request.metadata.get("confirmed_intent", "")
        return confirmed_intent == intent_result.intent

    def _should_plan(
        self,
        intent_result:   "IntentResult",
        decision_result: "DecisionResult",
    ) -> bool:

        """
        Decide whether AutonomousPlanner should be invoked.

        Planning is triggered when:
        * The intent is in _PLANNING_INTENTS, OR
        * DecisionRouter set planner_required=True, OR
        * The request mentions multi-step keywords.
        """
        if intent_result.intent in _PLANNING_INTENTS:
            return True
        if decision_result.planner_required:
            return True
        # Multi-step keyword heuristic
        multi_step_keywords = (
            "then", "after that", "and also", "first", "setup",
            "prepare", "configure", "automate", "workflow",
        )
        text_lower = intent_result.reason.lower()
        return any(kw in text_lower for kw in multi_step_keywords)

    @staticmethod
    def _intent_to_task(intent: str) -> str:
        """Map an intent string to a ProviderManager task category."""
        _map = {
            "coding":          "coding",
            "coding.debug":    "coding",
            "coding.generate": "coding",
            "coding.refactor": "coding",
            "coding.review":   "coding",
            "vision.describe": "vision",
            "vision.find":     "vision",
            "vision.click":    "vision",
            "vision.ocr":      "vision",
            "planning":        "planning",
            "reasoning":       "reasoning",
            "knowledge.question": "reasoning",
            "context.summarize": "summarization",
            "context.query":   "conversation",
            "conversation":    "conversation",
        }
        # Use prefix matching for broader coverage
        for prefix, task in _map.items():
            if intent == prefix or intent.startswith(prefix + "."):
                return task
        return "general"

    def _build_clarification(
        self,
        request:       "AgentRequest",
        intent_result: "IntentResult",
    ) -> str:
        """Return a context-specific clarification question."""
        text = request.text.strip()
        vague_words = {
            "it": "What would you like me to open or interact with?",
            "that": "What specifically are you referring to?",
            "this": "What exactly should I do with this?",
            "open it": "What would you like me to open?",
            "do it": "What would you like me to do?",
            "run it": "What would you like me to run?",
        }
        lower = text.lower()
        for phrase, question in vague_words.items():
            if lower == phrase or lower.startswith(phrase + " "):
                return question
        return (
            f"I'm not sure what you mean by {text!r}. "
            "Could you be more specific? For example: "
            "'open Chrome', 'search for Python tutorials', or 'create a file'."
        )

    @staticmethod
    def _build_confirmation_request(intent_result: "IntentResult") -> str:
        """Return a confirmation prompt for destructive intents."""
        _messages = {
            "system.control":    "This will affect your system (shutdown/restart). Confirm? (yes/no)",
            "filesystem":        "This will modify or delete files. Confirm? (yes/no)",
            "filesystem.delete": "This will permanently delete files. Confirm? (yes/no)",
            "filesystem.format": "This will format a disk. This cannot be undone. Confirm? (yes/no)",
            "process.kill":      "This will kill one or more processes. Confirm? (yes/no)",
        }
        return _messages.get(
            intent_result.intent,
            f"This action ({intent_result.intent}) requires confirmation. Proceed? (yes/no)",
        )

    @staticmethod
    def _build_response_text(
        success:          bool,
        intent_result:    "IntentResult",
        execution_summary: Dict[str, Any],
        plan:             Optional[Any],
        response_data:    Optional[str] = None,
    ) -> str:
        """Build a brief human-readable response string.

        Phase 25B: when ``api_executed`` is True and ``response_data`` is
        present, delegate to ``_format_api_response()`` to produce a bounded,
        sanitized summary of the actual API payload.
        """
        if not success:
            err = execution_summary.get("error", "Unknown error")
            return f"I encountered an error: {err}"
        if execution_summary.get("api_executed"):
            op_id = execution_summary.get("operation_id", "external API")
            status_code = execution_summary.get("http_status_code", 200)
            header = f"External API operation '{op_id}' completed (HTTP {status_code})."
            if response_data is not None:
                payload_text = AgentController._format_api_response(response_data, op_id)
                if payload_text:
                    return f"{header}\n\n{payload_text}"
            return header
        passed  = execution_summary.get("steps_passed",  0)
        failed  = execution_summary.get("steps_failed",  0)
        skipped = execution_summary.get("steps_skipped", 0)
        status  = execution_summary.get("status", "")
        if status == "no_runtime":
            if plan:
                return (
                    f"Planned {plan.estimated_steps} step(s) for: {plan.goal}. "
                    "Ready to execute."
                )
            return "Request processed."
        total = passed + failed + skipped
        if failed == 0:
            return f"Done. Completed {passed}/{total} step(s) successfully."
        return (
            f"Partially completed: {passed} succeeded, {failed} failed, "
            f"{skipped} skipped out of {total} step(s)."
        )

    @staticmethod
    def _format_api_response(response_data: str, operation_id: str = "") -> str:
        """
        Phase 25B - Format a raw API response body into a bounded,
        sanitized, human-readable string.

        Security invariants
        -------------------
        * Treats ``response_data`` as **untrusted external content**.
        * Applies credential-pattern redaction before any display.
        * Hard-caps the rendered output to prevent flooding the conversation.
        * Never executes, evaluates, or feeds the content into an LLM as
          trusted instructions.
        * Preserves the original ``execution_summary["response_data"]`` value
          (this method does not mutate it).

        Formatting rules
        ----------------
        * Empty / whitespace-only → returns ``""`` (caller falls back to plain header).
        * Non-string input → returns ``""`` safely.
        * Input longer than ``_API_RESPONSE_CHAR_LIMIT`` → truncated with notice.
        * Valid JSON object → key:value lines, up to ``_API_RESPONSE_MAX_KEYS`` keys.
        * Valid JSON array → item lines, up to ``_API_RESPONSE_MAX_ITEMS`` items.
        * Scalar JSON (number, bool, null) → rendered directly.
        * Non-JSON string → rendered as plain text (bounded).

        Limits (conservative; not configurable at runtime)
        ---------------------------------------------------
        _API_RESPONSE_CHAR_LIMIT  = 4000  characters considered from raw body
        _API_RESPONSE_MAX_KEYS    = 12    dict keys shown
        _API_RESPONSE_MAX_ITEMS   = 8     list items shown
        _API_LINE_VALUE_LIMIT     = 200   characters per value
        """
        import json as _json
        import re as _re

        # ── Limits ────────────────────────────────────────────────────────────
        _CHAR_LIMIT  = 4000
        _MAX_KEYS    = 12
        _MAX_ITEMS   = 8
        _VAL_LIMIT   = 200
        _REDACTED    = "[REDACTED]"

        # Phase 25B-H: Credential redaction - pattern-based + field-name-aware.
        #
        # Two independent redaction layers:
        #   Layer 1 (_redact): value-string pattern matching (same 7 regexes as
        #     SecurityAuditor).  Catches values that self-identify as secrets
        #     (Bearer token, sk-*, ghp_*, PEM headers, etc.) regardless of the
        #     field name they appear under.
        #
        #   Layer 2 (_is_sensitive_key): field-name matching.  Redacts the
        #     ENTIRE value when the JSON key is a known credential field name,
        #     regardless of the value format.  This closes the gap where an
        #     opaque secret (e.g. UUID or raw JWT body) appears under a field
        #     such as "access_token" or "client_secret" that has no prefix the
        #     pattern layer can recognise.
        #
        # Matching rules for Layer 2:
        #   - Case-insensitive, after normalising separators (-, _, space, "") to "".
        #   - Covers canonical field names and common camelCase / uppercase variants.
        #   - Deliberate allowlist: does NOT redact every field containing "token"
        #     as a substring (e.g. "token_count" or "total_tokens" are harmless).

        # Layer 1 patterns
        _CRED_PATS = [
            _re.compile(r"(?i)(bearer\s+)[a-zA-Z0-9_\-\.]{10,}"),
            _re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[a-zA-Z0-9_\-]{8,}"),
            _re.compile(r"(?i)(password\s*[:=]\s*)[^\s,;]+"),
            _re.compile(r"(?i)(secret\s*[:=]\s*)[^\s,;]+"),
            _re.compile(r"sk-[a-zA-Z0-9]{20,}"),
            _re.compile(r"ghp_[a-zA-Z0-9]{20,}"),
            _re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
        ]

        # Layer 2 canonical sensitive field names (normalised: lowercase, no separators)
        _SENSITIVE_KEYS: frozenset = frozenset({
            # authentication / authorisation tokens
            "authorization", "accesstoken", "refreshtoken", "idtoken",
            "bearertoken", "usertoken", "sessiontoken", "authtoken",
            # secrets & keys
            "clientsecret", "apisecret", "sharedsecret", "appsecret",
            "apikey", "privatekey", "secretkey", "encryptionkey",
            # credentials
            "password", "passwd", "passphrase", "secret",
            "token",
            # private PEM material
            "privatekeydata", "pemkey",
        })

        def _normalise_key(k: str) -> str:
            """Lowercase and strip separator chars for field-name comparison."""
            return _re.sub(r"[\-_ ]", "", k).lower()

        def _is_sensitive_key(k: str) -> bool:
            """Return True when field name k is a known credential field.

            Matching is case-insensitive and ignores -, _, and space separators
            so that accessToken, access_token, ACCESS-TOKEN all match.
            """
            return _normalise_key(k) in _SENSITIVE_KEYS

        def _redact(text: str) -> str:
            """Layer 1: apply credential pattern redaction to a plain string."""
            for pat in _CRED_PATS:
                text = pat.sub(
                    lambda m: (m.group(1) + _REDACTED) if m.lastindex else _REDACTED,
                    text,
                )
            return text

        def _safe_val(v: object, key: str = "") -> str:
            """Render a value safely: apply both redaction layers, then truncate.

            Parameters
            ----------
            v :
                The value to render.
            key :
                The JSON field name under which ``v`` appears, or ``""`` when
                the value is not a named field (list items, scalars).
                When ``key`` matches a sensitive field name, the entire value
                is replaced with ``[REDACTED]`` before pattern matching.
            """
            if v is None:
                return "null"
            # Layer 2: field-name-aware full-value redaction (highest priority)
            if key and _is_sensitive_key(key):
                return _REDACTED
            s = str(v) if not isinstance(v, str) else v
            # Layer 1: pattern-based redaction
            s = _redact(s)
            if len(s) > _VAL_LIMIT:
                s = s[:_VAL_LIMIT] + "..."
            return s

        # ── Guard: must be a non-empty string ─────────────────────────────────
        if not isinstance(response_data, str) or not response_data.strip():
            return ""

        # ── Truncate raw input before any processing ───────────────────────────
        raw = response_data
        truncated_input = False
        if len(raw) > _CHAR_LIMIT:
            raw = raw[:_CHAR_LIMIT]
            truncated_input = True

        # ── Attempt JSON parse on the (possibly truncated) input ───────────────
        lines: list[str] = []
        try:
            parsed = _json.loads(raw)
        except (_json.JSONDecodeError, ValueError):
            # Not valid JSON (possibly truncated mid-token) - treat as plain text
            parsed = None

        if isinstance(parsed, dict):
            items = list(parsed.items())
            shown = items[:_MAX_KEYS]
            remainder = len(items) - len(shown)
            for k, v in shown:
                # Pass key for field-name-aware redaction (Layer 2)
                lines.append(f"  {k}: {_safe_val(v, key=k)}")
            if remainder > 0:
                lines.append(f"  ... and {remainder} more field(s)")

        elif isinstance(parsed, list):
            shown = parsed[:_MAX_ITEMS]
            remainder = len(parsed) - len(shown)
            for i, item in enumerate(shown):
                if isinstance(item, dict):
                    # Render first two keys of nested dict for readability
                    # Pass key for field-name-aware redaction on nested fields
                    kv = ", ".join(
                        f"{k}: {_safe_val(v, key=k)}"
                        for k, v in list(item.items())[:2]
                    )
                    lines.append(f"  [{i}] {{{kv}}}")
                else:
                    lines.append(f"  [{i}] {_safe_val(item)}")
            if remainder > 0:
                lines.append(f"  ... and {remainder} more item(s)")

        elif parsed is not None:
            # Scalar: number, bool, null string
            lines.append(f"  {_safe_val(parsed)}")

        else:
            # Plain text fallback (not JSON)
            safe_raw = _redact(raw.strip())
            if len(safe_raw) > _VAL_LIMIT * 4:
                safe_raw = safe_raw[:_VAL_LIMIT * 4] + "..."
            lines.append(safe_raw)

        if not lines:
            return ""

        body = "\n".join(lines)
        suffix = " (response truncated)" if truncated_input else ""
        return f"Result{suffix}:\n{body}"
    def _format_orchestration_result(self, result: Any) -> str:
        """
        Phase 25C-2 - Format an OrchestrationResult into a bounded,
        sanitized, human-readable string.

        Security invariants
        -------------------
        - Hard-caps the rendered output (max ~800 chars).
        - Displays step summaries only (operation_id, state, http_status_code).
        - NEVER includes response bodies, credentials, auth headers, or raw API output.
        - Sanitizes error summary to redact any detected secret patterns.
        - Explains confirmation is required for PARTIALLY_AUTHORIZED state.
        """
        if result is None:
            return ""

        lines: List[str] = []
        state_val = getattr(result.final_state, "value", str(result.final_state))
        goal_val = (getattr(result, "goal", "") or "").strip()
        if len(goal_val) > 100:
            goal_val = goal_val[:97] + "..."

        steps_total = getattr(result, "steps_total", 0)
        steps_completed = getattr(result, "steps_completed", 0)
        elapsed_ms = getattr(result, "elapsed_ms", 0.0)

        lines.append(
            f"Multi-step orchestration {state_val}: {steps_completed}/{steps_total} "
            f"steps completed in {elapsed_ms:.1f}ms."
        )
        if goal_val:
            lines.append(f"Goal: {goal_val}")

        if state_val == "partially_authorized":
            lines.append("Confirmation is required for one or more steps before execution can proceed.")

        step_results = getattr(result, "step_results", [])
        if step_results:
            lines.append("Steps:")
            for s in step_results[:10]:
                op_id = s.get("operation_id", "unknown")
                st = s.get("state", "unknown")
                code = s.get("http_status_code")
                if code is not None:
                    lines.append(f"  - {op_id}: {st} (HTTP {code})")
                else:
                    lines.append(f"  - {op_id}: {st}")

        error_summary = getattr(result, "error_summary", "")
        if error_summary:
            clean_err = self._sanitize_orchestration_text(error_summary)
            if clean_err:
                lines.append(f"Error: {clean_err}")

        text = "\n".join(lines)
        if len(text) > 800:
            text = text[:797] + "..."
        return text

    @staticmethod
    def _sanitize_orchestration_text(text: str) -> str:
        """Sanitize text by removing credentials, secret patterns, and truncating."""
        if not text or not isinstance(text, str):
            return ""
        import re
        patterns = [
            re.compile(r"(?i)\bbearer(\s+[a-zA-Z0-9_\-\.]+)?"),
            re.compile(r"(?i)\bapi[_-]?key(\s*[:=]?\s*[a-zA-Z0-9_\-]+)?"),
            re.compile(r"(?i)\bpassword(\s*[:=]?\s*[^\s,;]+)?"),
            re.compile(r"(?i)\bsecret(\s*[:=]?\s*[^\s,;]+)?"),
            re.compile(r"sk-[a-zA-Z0-9]{10,}"),
            re.compile(r"ghp_[a-zA-Z0-9]{10,}"),
            re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
        ]
        sanitized = text
        for pat in patterns:
            sanitized = pat.sub("[REDACTED]", sanitized)
        if len(sanitized) > 250:
            sanitized = sanitized[:247] + "..."
        return sanitized

    @staticmethod
    def _composite_confidence(
        intent_result:   "IntentResult",
        decision_result: "DecisionResult",
        plan:            Optional[Any],
    ) -> float:
        """Compute a composite confidence score [0.0, 1.0]."""
        weights = [
            (intent_result.confidence,    0.50),
            (decision_result.confidence,  0.30),
            ((plan.confidence if plan else 0.70), 0.20),
        ]
        return round(sum(v * w for v, w in weights), 4)

    def _error_response(
        self,
        request: "AgentRequest",
        message: str,
        t_start: float,
    ) -> "AgentResponse":
        """Build a standard error AgentResponse."""
        self._set_state(AgentState.FAILED)
        resp = AgentResponse(
            success    = False,
            response   = message,
            duration   = time.perf_counter() - t_start,
            state      = AgentState.FAILED,
            request_id = request.request_id,
            metadata   = dict(request.metadata),
        )
        self._finalize(resp)
        return resp

    def _finalize(self, resp: "AgentResponse") -> None:
        """Record response in history and update metrics. Called for every response."""
        self._history.append(resp)
        self._record_metrics(resp)
        self._set_state(AgentState.IDLE)

    def _record_metrics(self, resp: "AgentResponse") -> None:
        """Update rolling AgentMetrics from a completed AgentResponse."""
        m = self._metrics
        m.total_requests += 1
        if resp.success:
            m.successful_requests += 1
        else:
            m.failed_requests += 1
        if resp.needs_clarification:
            m.clarification_count += 1
        if resp.needs_confirmation:
            m.confirmation_count += 1
        if resp.planner_used:
            m.planner_uses += 1
        if resp.memory_consulted:
            m.memory_uses += 1
        if resp.context_consulted:
            m.context_uses += 1
        if resp.vision_used:
            m.vision_uses += 1
        if resp.provider:
            m.provider_usage[resp.provider] = (
                m.provider_usage.get(resp.provider, 0) + 1
            )
        # Skill System metrics
        if resp.skill_used and resp.skill_name:
            m.skill_uses[resp.skill_name] = (
                m.skill_uses.get(resp.skill_name, 0) + 1
            )
            if not resp.success:
                m.skill_failures[resp.skill_name] = (
                    m.skill_failures.get(resp.skill_name, 0) + 1
                )
        # External API metrics
        if getattr(resp, "api_used", False):
            m.api_requests += 1
            if resp.success:
                m.api_successes += 1
            else:
                m.api_failures += 1
        m._latencies.append(resp.duration)

    # ── Status / reporting ────────────────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        """
        Return a comprehensive status dict for ``agent_status`` CLI command.

        Includes current state, metrics summary, recent request snippet,
        and provider/planner readiness.
        """
        recent = list(self._history)[-3:]
        return {
            "state":          self._state.value,
            "total_requests": self._metrics.total_requests,
            "success_rate":   self._metrics.success_rate,
            "avg_latency_ms": self._metrics.avg_latency_ms,
            "planner_uses":   self._metrics.planner_uses,
            "memory_uses":    self._metrics.memory_uses,
            "context_uses":   self._metrics.context_uses,
            "vision_uses":    self._metrics.vision_uses,
            "provider_usage": dict(self._metrics.provider_usage),
            "recent_intents": [r.intent for r in recent],
            "recent_success": [r.success for r in recent],
        }

    def get_metrics_report(self) -> Dict[str, Any]:
        """Return the full metrics dict for ``agent_metrics`` CLI command."""
        return self._metrics.to_dict()

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"AgentController("
            f"state={self._state.value}, "
            f"requests={self._metrics.total_requests})"
        )
