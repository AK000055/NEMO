"""
core/cognitive/strategy.py
============================
Core immutable data structures for the Cognitive Strategy Engine.

Exports
-------
TaskComplexityLevel  — 5-level complexity assessment enum
TaskComplexity       — frozen dataclass: difficulty assessment
StrategyType         — 7-value WHAT-of-work enum
ExecutionMode        — HOW-work-occurs enum
CognitiveStage       — single stage in a HYBRID decision
StrategyHints        — advisory hints for downstream systems
CognitiveDecision    — main output of CognitiveStrategyEngine
ExecutionStrategy    — backward-compatibility alias (remove in Phase 10)

Design contracts
----------------
* Every public class is immutable (frozen dataclass or str Enum).
* to_dict() on every dataclass produces a JSON-serialisable dict.
* No secrets, API keys, provider credentials, or model names stored here.
* No network calls, no I/O, no side effects.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Tuple

from core.cognitive.thinking_profiles import ThinkingProfile

__all__ = [
    "TaskComplexityLevel",
    "TaskComplexity",
    "StrategyType",
    "ExecutionMode",
    "CognitiveStage",
    "StrategyHints",
    "CognitiveDecision",
    "ExecutionStrategy",        # compat alias
]


# ══════════════════════════════════════════════════════════════════════════════
# TaskComplexityLevel
# ══════════════════════════════════════════════════════════════════════════════

class TaskComplexityLevel(str, Enum):
    """
    Difficulty assessment for a user request.

    Values
    ------
    TRIVIAL
        Single deterministic action, no reasoning required, completes instantly.
        Examples: open Chrome, mute volume.
    SIMPLE
        One LLM call or one tool invocation, shallow reasoning.
        Examples: explain recursion, describe my screen.
    MODERATE
        Multi-step or multi-source, moderate reasoning depth.
        Examples: compare two APIs, write a Python function.
    COMPLEX
        Many steps, deep reasoning, or high context requirement.
        Examples: build a REST API, set up a dev environment from scratch.
    EXTREME
        Open-ended, recursive, cross-domain, or multi-agent scope.
        Examples: design an autonomous AI OS, coordinate multi-phase research.
    """
    TRIVIAL  = "trivial"
    SIMPLE   = "simple"
    MODERATE = "moderate"
    COMPLEX  = "complex"
    EXTREME  = "extreme"

    def label(self) -> str:
        return self.value.capitalize()

    @property
    def numeric(self) -> int:
        """Ordinal value for comparison (TRIVIAL=1 … EXTREME=5)."""
        return {
            "trivial": 1, "simple": 2, "moderate": 3,
            "complex": 4, "extreme": 5,
        }[self.value]


# ══════════════════════════════════════════════════════════════════════════════
# TaskComplexity
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class TaskComplexity:
    """
    Immutable complexity assessment for one user request.

    Produced deterministically by StrategyAnalyzer — no LLM, no network.
    Carried on every CognitiveDecision so downstream systems share a single
    difficulty estimate without re-computing it independently.

    Attributes
    ----------
    level : TaskComplexityLevel
        Coarse 5-level difficulty category.
    estimated_steps : int
        Expected number of plan steps (1 = trivial, 10+ = extreme).
    estimated_reasoning_depth : int
        Reasoning depth on a 1–5 scale:
        1 = lookup/rule, 5 = deep chain-of-thought.
    estimated_information_sources : int
        Number of distinct information sources needed
        (1 = single, 2+ = multi-source research).
    estimated_context_requirement : str
        Expected context window size:
        ``"small"`` | ``"medium"`` | ``"large"`` | ``"very_large"``.
    estimated_execution_time : str
        Rough wall-clock duration:
        ``"instant"`` | ``"fast"`` | ``"moderate"`` | ``"slow"`` | ``"very_slow"``.
    reason : str
        Human-readable explanation for this assessment.
    """
    level:                          TaskComplexityLevel
    estimated_steps:                int
    estimated_reasoning_depth:      int
    estimated_information_sources:  int
    estimated_context_requirement:  str
    estimated_execution_time:       str
    reason:                         str

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dict.  No secrets."""
        return {
            "level":                         self.level.value,
            "estimated_steps":               self.estimated_steps,
            "estimated_reasoning_depth":     self.estimated_reasoning_depth,
            "estimated_information_sources": self.estimated_information_sources,
            "estimated_context_requirement": self.estimated_context_requirement,
            "estimated_execution_time":      self.estimated_execution_time,
            "reason":                        self.reason,
        }

    def __repr__(self) -> str:
        return (
            f"TaskComplexity(level={self.level.value!r}, "
            f"steps={self.estimated_steps}, "
            f"depth={self.estimated_reasoning_depth}, "
            f"time={self.estimated_execution_time!r})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# StrategyType  (WHAT type of work)
# ══════════════════════════════════════════════════════════════════════════════

class StrategyType(str, Enum):
    """
    Category of work to be performed.

    Separated from ThinkingProfile (HOW) per architectural improvement 2.

    Values
    ------
    DIRECT
        Single-step, immediate answer via LLM or rule.
    SYSTEM
        OS/desktop/browser execution — no deep reasoning needed.
    MEMORY
        Memory or context retrieval only — no execution.
    RESEARCH
        Multi-source information gathering followed by synthesis.
    PLANNING
        Multi-step goal decomposition and sequential execution.
    VISION
        Screen capture, OCR, or visual interaction.
    HYBRID
        Combination of multiple StrategyTypes in ordered stages.
    """
    DIRECT   = "direct"
    SYSTEM   = "system"
    MEMORY   = "memory"
    RESEARCH = "research"
    PLANNING = "planning"
    VISION   = "vision"
    HYBRID   = "hybrid"

    def label(self) -> str:
        return self.value.capitalize()


# ══════════════════════════════════════════════════════════════════════════════
# ExecutionMode  (HOW work occurs physically)
# ══════════════════════════════════════════════════════════════════════════════

class ExecutionMode(str, Enum):
    """
    Physical execution mode for a CognitiveDecision.

    DIRECT_RESPONSE  — LLM generates the answer immediately.
    SYSTEM_ACTION    — OS, desktop, or browser automation.
    MEMORY_LOOKUP    — retrieve from MemoryEngine/ContextEngine only.
    VISION_ANALYSIS  — activate VisionSystem / OCR.
    RESEARCH         — multi-source web research + synthesis.
    PLANNING         — multi-step plan generation + execution.
    HYBRID           — two or more modes in ordered stages.
    """
    DIRECT_RESPONSE = "direct_response"
    SYSTEM_ACTION   = "system_action"
    MEMORY_LOOKUP   = "memory_lookup"
    VISION_ANALYSIS = "vision_analysis"
    RESEARCH        = "research"
    PLANNING        = "planning"
    HYBRID          = "hybrid"

    def label(self) -> str:
        return self.value.replace("_", " ").title()


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveStage  (one phase inside a HYBRID decision)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class CognitiveStage:
    """
    A single phase within a HYBRID CognitiveDecision.

    Attributes
    ----------
    thinking_profile : ThinkingProfile
        Cognitive style for this phase.
    strategy_type : StrategyType
        Work category for this phase.
    execution_mode : ExecutionMode
        Physical mode for this phase.
    reason : str
        Why this stage is included.
    """
    thinking_profile: ThinkingProfile
    strategy_type:    StrategyType
    execution_mode:   ExecutionMode
    reason:           str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "thinking_profile": self.thinking_profile.value,
            "strategy_type":    self.strategy_type.value,
            "execution_mode":   self.execution_mode.value,
            "reason":           self.reason,
        }


# ══════════════════════════════════════════════════════════════════════════════
# StrategyHints  (advisory signals for downstream systems)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class StrategyHints:
    """
    Advisory hints produced by CognitiveStrategyEngine.

    No component is required to act on these hints in Phase 9.
    They exist so that Model Router, Planner, and Research Mode can
    consume structured input without redesign in future phases.

    Attributes
    ----------
    estimated_complexity : float
        Normalised complexity score in [0.0, 1.0].
        0.0 = trivial (open Chrome), 1.0 = extreme (autonomous AI OS).
    requires_multiple_sources : bool
        True when research needs >1 information source.
    requires_long_context : bool
        True when the context window is expected to exceed ~8 K tokens.
    requires_reasoning_depth : int
        1 (shallow lookup) to 5 (deep chain-of-thought).
    requires_sequential_steps : bool
        True when plan steps must be executed in strict order.
    expected_latency : str
        ``"fast"`` | ``"moderate"`` | ``"slow"``.
    offline_preferred : bool
        Prefer a local/offline model when True.
    cloud_allowed : bool
        Cloud inference is permitted when True.
    """
    estimated_complexity:       float
    requires_multiple_sources:  bool
    requires_long_context:      bool
    requires_reasoning_depth:   int
    requires_sequential_steps:  bool
    expected_latency:           str
    offline_preferred:          bool
    cloud_allowed:              bool

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dict.  No secrets."""
        return {
            "estimated_complexity":      self.estimated_complexity,
            "requires_multiple_sources": self.requires_multiple_sources,
            "requires_long_context":     self.requires_long_context,
            "requires_reasoning_depth":  self.requires_reasoning_depth,
            "requires_sequential_steps": self.requires_sequential_steps,
            "expected_latency":          self.expected_latency,
            "offline_preferred":         self.offline_preferred,
            "cloud_allowed":             self.cloud_allowed,
        }


# ══════════════════════════════════════════════════════════════════════════════
# CognitiveDecision  (main output of CognitiveStrategyEngine)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class CognitiveDecision:
    """
    Output of :meth:`CognitiveStrategyEngine.analyze`.

    Immutable.  Fully serialisable.  No secrets.

    This is a *decision*, not an execution.  It describes HOW ORBIT should
    approach a task; it never performs any action itself.

    Attributes
    ----------
    decision_id : str
        Unique identifier (first 12 chars of a UUID).
    analysis_time_ms : float
        Wall-clock time to produce this decision.
    thinking_profile : ThinkingProfile
        HOW ORBIT thinks (cognitive style).
    strategy_type : StrategyType
        WHAT type of work is needed.
    execution_mode : ExecutionMode
        HOW the work occurs physically.
    confidence : float
        Decision confidence in [0.0, 1.0].
    reason : str
        Primary human-readable explanation.
    requires_reasoning : bool
        LLM reasoning is needed.
    requires_planner : bool
        AutonomousPlanner should be invoked.
    requires_model : bool
        An LLM model call is needed.
    requires_memory : bool
        MemoryEngine should be consulted.
    requires_tools : bool
        SkillRegistry / tool execution is needed.
    requires_execution : bool
        Execution engine (runtime.run) is needed.
    requires_vision : bool
        VisionSystem should be activated.
    requires_clarification : bool
        User must be asked for more information.
    requires_confirmation : bool
        User must confirm before execution.
    stages : tuple[CognitiveStage, ...]
        Ordered phases for HYBRID decisions (empty for non-HYBRID).
    hints : StrategyHints
        Advisory hints for downstream systems.
    complexity : TaskComplexity
        Deterministic difficulty assessment.
    should_escalate : bool
        True when complexity is COMPLEX or EXTREME.
        Advisory only — does not trigger any action automatically.
    decision_trace : tuple[str, ...]
        Ordered reasoning steps (max 10).  Deterministic.
    alternatives_rejected : tuple[str, ...]
        Profiles / modes considered but not selected, with reasons.
    reflection_enabled : bool
        Reserved for future Reflection phases.  Always False in Phase 9.
    metadata : dict
        Caller-supplied pass-through data.  No secrets.
    """

    # Identity
    decision_id:            str
    analysis_time_ms:       float

    # Core decision
    thinking_profile:       ThinkingProfile
    strategy_type:          StrategyType
    execution_mode:         ExecutionMode

    # Confidence
    confidence:             float
    reason:                 str

    # Gate flags for AgentController
    requires_reasoning:     bool
    requires_planner:       bool
    requires_model:         bool
    requires_memory:        bool
    requires_tools:         bool
    requires_execution:     bool
    requires_vision:        bool
    requires_clarification: bool
    requires_confirmation:  bool

    # HYBRID composition
    stages:                 Tuple[CognitiveStage, ...]

    # Advisory hints
    hints:                  StrategyHints

    # Complexity assessment (Improvement 6)
    complexity:             TaskComplexity
    should_escalate:        bool

    # Explainability (Improvements 4 & trace)
    decision_trace:         Tuple[str, ...]
    alternatives_rejected:  Tuple[str, ...]

    # Extension point (Improvement 5)
    reflection_enabled:     bool = False

    # Metadata
    metadata:               Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Coerce mutable defaults to immutable for true frozen behaviour
        object.__setattr__(self, "stages",              tuple(self.stages))
        object.__setattr__(self, "decision_trace",      tuple(self.decision_trace))
        object.__setattr__(self, "alternatives_rejected", tuple(self.alternatives_rejected))
        object.__setattr__(self, "metadata",            dict(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary.  No secrets."""
        return {
            "decision_id":            self.decision_id,
            "analysis_time_ms":       round(self.analysis_time_ms, 3),
            "thinking_profile":       self.thinking_profile.value,
            "strategy_type":          self.strategy_type.value,
            "execution_mode":         self.execution_mode.value,
            "confidence":             round(self.confidence, 4),
            "reason":                 self.reason,
            "requires_reasoning":     self.requires_reasoning,
            "requires_planner":       self.requires_planner,
            "requires_model":         self.requires_model,
            "requires_memory":        self.requires_memory,
            "requires_tools":         self.requires_tools,
            "requires_execution":     self.requires_execution,
            "requires_vision":        self.requires_vision,
            "requires_clarification": self.requires_clarification,
            "requires_confirmation":  self.requires_confirmation,
            "stages":                 [s.to_dict() for s in self.stages],
            "hints":                  self.hints.to_dict(),
            "complexity":             self.complexity.to_dict(),
            "should_escalate":        self.should_escalate,
            "decision_trace":         list(self.decision_trace),
            "alternatives_rejected":  list(self.alternatives_rejected),
            "reflection_enabled":     self.reflection_enabled,
        }

    def __repr__(self) -> str:
        return (
            f"CognitiveDecision("
            f"id={self.decision_id!r}, "
            f"profile={self.thinking_profile.value!r}, "
            f"type={self.strategy_type.value!r}, "
            f"mode={self.execution_mode.value!r}, "
            f"conf={self.confidence:.2f}, "
            f"complexity={self.complexity.level.value!r}, "
            f"escalate={self.should_escalate})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Backward-compatibility alias  (remove in Phase 10)
# ══════════════════════════════════════════════════════════════════════════════

#: Alias kept for any code that referenced the v1 name.
#: Remove in Phase 10 once all call sites are migrated.
ExecutionStrategy = CognitiveDecision
