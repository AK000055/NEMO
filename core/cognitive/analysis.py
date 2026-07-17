"""
core/cognitive/analysis.py
============================
StrategyAnalyzer — deterministic rule-based strategy analysis.

Converts an IntentResult into:
  - ThinkingProfile  (HOW ORBIT thinks)
  - StrategyType     (WHAT work category)
  - ExecutionMode    (HOW work occurs)
  - CognitiveStage[] (ordered stages for HYBRID decisions)
  - StrategyHints    (advisory signals for downstream systems)
  - TaskComplexity   (difficulty assessment)
  - decision_trace   (ordered reasoning steps for explainability)
  - alternatives_rejected (profiles/modes not selected)

No LLM, no network, no randomness.  Same input → same output always.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from core.cognitive.defaults import (
    CODING_KEYWORDS,
    COMPLEX_SCOPE_KEYWORDS,
    COMPLEXITY_BASELINES,
    CREATIVE_KEYWORDS,
    EXTREME_SCOPE_KEYWORDS,
    INTENT_STRATEGY_MAP,
    MAX_HYBRID_STAGES,
    MAX_TRACE_ENTRIES,
    PLANNING_KEYWORDS,
    RESEARCH_KEYWORDS,
    STRATEGY_HINTS_DEFAULTS,
)
from core.cognitive.strategy import (
    CognitiveStage,
    ExecutionMode,
    StrategyHints,
    StrategyType,
    TaskComplexity,
    TaskComplexityLevel,
)
from core.cognitive.thinking_profiles import ThinkingProfile

__all__ = ["StrategyAnalyzer", "AnalysisResult"]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _contains_any(text_lower: str, keywords: frozenset) -> bool:
    """Return True if any keyword/phrase is found in the text."""
    return any(kw in text_lower for kw in keywords)


def _word_count(text: str) -> int:
    return len(text.split())


def _truncate(text: str, limit: int = 60) -> str:
    return text[:limit] + "…" if len(text) > limit else text


# ── AnalysisResult ────────────────────────────────────────────────────────────

class AnalysisResult:
    """Raw output from StrategyAnalyzer (before confidence/clarification)."""
    __slots__ = (
        "thinking_profile", "strategy_type", "execution_mode",
        "stages", "hints", "complexity",
        "decision_trace", "alternatives_rejected",
        "requires_reasoning", "requires_planner", "requires_model",
        "requires_memory", "requires_tools", "requires_execution",
        "requires_vision", "requires_confirmation",
    )

    def __init__(
        self,
        thinking_profile:    ThinkingProfile,
        strategy_type:       StrategyType,
        execution_mode:      ExecutionMode,
        stages:              Tuple[CognitiveStage, ...],
        hints:               StrategyHints,
        complexity:          TaskComplexity,
        decision_trace:      Tuple[str, ...],
        alternatives_rejected: Tuple[str, ...],
        requires_reasoning:  bool,
        requires_planner:    bool,
        requires_model:      bool,
        requires_memory:     bool,
        requires_tools:      bool,
        requires_execution:  bool,
        requires_vision:     bool,
        requires_confirmation: bool,
    ) -> None:
        self.thinking_profile      = thinking_profile
        self.strategy_type         = strategy_type
        self.execution_mode        = execution_mode
        self.stages                = stages
        self.hints                 = hints
        self.complexity            = complexity
        self.decision_trace        = decision_trace
        self.alternatives_rejected = alternatives_rejected
        self.requires_reasoning    = requires_reasoning
        self.requires_planner      = requires_planner
        self.requires_model        = requires_model
        self.requires_memory       = requires_memory
        self.requires_tools        = requires_tools
        self.requires_execution    = requires_execution
        self.requires_vision       = requires_vision
        self.requires_confirmation = requires_confirmation


# ── StrategyAnalyzer ──────────────────────────────────────────────────────────

class StrategyAnalyzer:
    """
    Deterministic, rule-based strategy analyzer.

    Produces an :class:`AnalysisResult` from intent + text.
    No LLM, no network.  Idempotent — same input always → same output.
    """

    # ── Public entry point ────────────────────────────────────────────────

    def analyze(
        self,
        text:              str,
        intent:            str,
        intent_confidence: float,
        entities:          List[str],
    ) -> AnalysisResult:
        """
        Analyze a user request and return an AnalysisResult.

        Parameters
        ----------
        text : str
            Raw user input.
        intent : str
            Intent key from IntentRouter.
        intent_confidence : float
            Confidence from IntentRouter [0.0, 1.0].
        entities : list[str]
            Extracted entities (app names, queries, etc.).
        """
        lower        = text.lower().strip()
        trace: List[str] = []
        rejected: List[str] = []

        # ── Step 1: base profile/type/mode from intent map ────────────────
        base = INTENT_STRATEGY_MAP.get(intent, INTENT_STRATEGY_MAP["unknown"])
        profile_val, type_val, mode_val = base
        profile = ThinkingProfile(profile_val)
        stype   = StrategyType(type_val)
        mode    = ExecutionMode(mode_val)
        trace.append(f"Intent: {intent!r} (conf={intent_confidence:.2f})")
        trace.append(f"Base rule: profile={profile.value}, type={stype.value}, mode={mode.value}")

        # ── Step 2: text-level overrides ──────────────────────────────────

        # 2a. Research keyword override (any strategy type can be upgraded)
        has_research = _contains_any(lower, RESEARCH_KEYWORDS)
        if has_research and stype not in (StrategyType.SYSTEM, StrategyType.VISION, StrategyType.MEMORY):
            old_type  = stype
            old_mode  = mode
            stype     = StrategyType.RESEARCH
            mode      = ExecutionMode.HYBRID
            profile   = ThinkingProfile.ANALYTICAL
            trace.append(f"Research keyword detected → type upgraded: {old_type.value} → research")
            rejected.append(f"{old_type.value}/{old_mode.value} (research keyword overrides)")

        # 2b. Planning keyword override
        has_planning = _contains_any(lower, PLANNING_KEYWORDS)
        if has_planning and stype == StrategyType.DIRECT and not has_research:
            old_type = stype
            stype    = StrategyType.PLANNING
            mode     = ExecutionMode.PLANNING
            trace.append(f"Planning keyword detected → type upgraded: {old_type.value} → planning")
            rejected.append(f"{old_type.value}/{mode.value} (planning keyword overrides)")

        # 2c. Creative keyword override
        has_creative = _contains_any(lower, CREATIVE_KEYWORDS)
        if has_creative and stype == StrategyType.DIRECT and not has_research and not has_planning:
            profile = ThinkingProfile.CREATIVE
            trace.append("Creative keyword detected → profile set to creative")

        # 2d. Coding keyword override (bump profile if not already coding)
        has_coding = _contains_any(lower, CODING_KEYWORDS)
        if has_coding and profile not in (ThinkingProfile.CODING,):
            if stype == StrategyType.DIRECT:
                profile = ThinkingProfile.CODING
                trace.append("Coding keyword detected → profile set to coding")

        # 2e. Multiple entities with research context → HYBRID
        if len(entities) >= 2 and stype == StrategyType.RESEARCH:
            if mode != ExecutionMode.HYBRID:
                mode = ExecutionMode.HYBRID
                trace.append(f"Multiple entities ({len(entities)}) → mode set to hybrid")

        # ── Step 3: build HYBRID stages ───────────────────────────────────
        stages: Tuple[CognitiveStage, ...] = ()
        if stype == StrategyType.RESEARCH:
            stages = self._build_research_stages(has_planning, len(entities))
            trace.append(f"HYBRID stages built: {len(stages)} stage(s)")
        elif stype == StrategyType.PLANNING and has_research:
            stages = self._build_planning_research_stages()
            stype  = StrategyType.HYBRID
            mode   = ExecutionMode.HYBRID
            trace.append("Planning + research combined → HYBRID type")

        # ── Step 4: derive requirement flags ─────────────────────────────
        requires_reasoning  = profile in (ThinkingProfile.ANALYTICAL, ThinkingProfile.CODING) \
                              or stype in (StrategyType.RESEARCH, StrategyType.PLANNING)
        requires_planner    = stype in (StrategyType.PLANNING, StrategyType.HYBRID)
        requires_model      = stype not in (StrategyType.SYSTEM, StrategyType.MEMORY)
        requires_memory     = stype == StrategyType.MEMORY or "memory" in intent or "context" in intent
        requires_tools      = stype in (StrategyType.SYSTEM, StrategyType.PLANNING, StrategyType.HYBRID)
        requires_execution  = stype != StrategyType.DIRECT or mode == ExecutionMode.SYSTEM_ACTION
        requires_vision     = stype == StrategyType.VISION or "vision" in intent
        requires_confirmation = self._needs_confirmation(intent, stype)

        # ── Step 5: StrategyHints ─────────────────────────────────────────
        hints = self._build_hints(stype, stages, has_research, has_planning, entities)

        # ── Step 6: TaskComplexity ────────────────────────────────────────
        complexity = self._assess_complexity(
            text=lower,
            stype=stype,
            profile=profile,
            stages=stages,
            has_research=has_research,
            has_planning=has_planning,
        )
        trace.append(f"Complexity: {complexity.level.value} ({complexity.reason})")

        trace_tuple = tuple(trace[:MAX_TRACE_ENTRIES])
        return AnalysisResult(
            thinking_profile      = profile,
            strategy_type         = stype,
            execution_mode        = mode,
            stages                = stages,
            hints                 = hints,
            complexity            = complexity,
            decision_trace        = trace_tuple,
            alternatives_rejected = tuple(rejected),
            requires_reasoning    = requires_reasoning,
            requires_planner      = requires_planner,
            requires_model        = requires_model,
            requires_memory       = requires_memory,
            requires_tools        = requires_tools,
            requires_execution    = requires_execution,
            requires_vision       = requires_vision,
            requires_confirmation = requires_confirmation,
        )

    # ── Stage builders ────────────────────────────────────────────────────────

    @staticmethod
    def _build_research_stages(
        has_planning: bool,
        n_entities:   int,
    ) -> Tuple[CognitiveStage, ...]:
        stages: List[CognitiveStage] = [
            CognitiveStage(
                thinking_profile = ThinkingProfile.ANALYTICAL,
                strategy_type    = StrategyType.RESEARCH,
                execution_mode   = ExecutionMode.RESEARCH,
                reason           = "Gather information from relevant sources",
            ),
            CognitiveStage(
                thinking_profile = ThinkingProfile.ANALYTICAL,
                strategy_type    = StrategyType.DIRECT,
                execution_mode   = ExecutionMode.DIRECT_RESPONSE,
                reason           = "Analyse and synthesise gathered information",
            ),
            CognitiveStage(
                thinking_profile = ThinkingProfile.BALANCED,
                strategy_type    = StrategyType.DIRECT,
                execution_mode   = ExecutionMode.DIRECT_RESPONSE,
                reason           = "Produce a concise summary for the user",
            ),
        ]
        if has_planning:
            stages.append(CognitiveStage(
                thinking_profile = ThinkingProfile.BALANCED,
                strategy_type    = StrategyType.PLANNING,
                execution_mode   = ExecutionMode.PLANNING,
                reason           = "Generate an action plan based on research findings",
            ))
        return tuple(stages[:MAX_HYBRID_STAGES])

    @staticmethod
    def _build_planning_research_stages() -> Tuple[CognitiveStage, ...]:
        return (
            CognitiveStage(
                thinking_profile = ThinkingProfile.ANALYTICAL,
                strategy_type    = StrategyType.RESEARCH,
                execution_mode   = ExecutionMode.RESEARCH,
                reason           = "Research the problem domain",
            ),
            CognitiveStage(
                thinking_profile = ThinkingProfile.BALANCED,
                strategy_type    = StrategyType.PLANNING,
                execution_mode   = ExecutionMode.PLANNING,
                reason           = "Decompose the goal into executable steps",
            ),
            CognitiveStage(
                thinking_profile = ThinkingProfile.BALANCED,
                strategy_type    = StrategyType.DIRECT,
                execution_mode   = ExecutionMode.DIRECT_RESPONSE,
                reason           = "Present the plan to the user",
            ),
        )

    # ── Hints builder ─────────────────────────────────────────────────────────

    @staticmethod
    def _build_hints(
        stype:        StrategyType,
        stages:       Tuple[CognitiveStage, ...],
        has_research: bool,
        has_planning: bool,
        entities:     List[str],
    ) -> StrategyHints:
        base = dict(STRATEGY_HINTS_DEFAULTS.get(stype.value, STRATEGY_HINTS_DEFAULTS["direct"]))
        # Adjust for multi-entity research
        if len(entities) >= 2:
            base["requires_multiple_sources"] = True
        if len(stages) >= 4:
            base["estimated_complexity"] = min(1.0, float(base["estimated_complexity"]) + 0.15)
            base["requires_long_context"] = True
        return StrategyHints(**base)  # type: ignore[arg-type]

    # ── Complexity assessment ─────────────────────────────────────────────────

    def _assess_complexity(
        self,
        text:         str,
        stype:        StrategyType,
        profile:      ThinkingProfile,
        stages:       Tuple[CognitiveStage, ...],
        has_research: bool,
        has_planning: bool,
    ) -> TaskComplexity:
        # Determine level
        level = self._determine_level(text, stype, profile, stages, has_research, has_planning)
        base  = dict(COMPLEXITY_BASELINES[level.value])

        # Adjust estimated_steps for stage count
        if stages:
            base["estimated_steps"] = max(int(base["estimated_steps"]), len(stages) * 3)

        reason = self._complexity_reason(level, stype, text)
        return TaskComplexity(
            level                         = level,
            estimated_steps               = int(base["estimated_steps"]),
            estimated_reasoning_depth     = int(base["estimated_reasoning_depth"]),
            estimated_information_sources = int(base["estimated_information_sources"]),
            estimated_context_requirement = str(base["estimated_context_requirement"]),
            estimated_execution_time      = str(base["estimated_execution_time"]),
            reason                        = reason,
        )

    @staticmethod
    def _determine_level(
        text:         str,
        stype:        StrategyType,
        profile:      ThinkingProfile,
        stages:       Tuple[CognitiveStage, ...],
        has_research: bool,
        has_planning: bool,
    ) -> TaskComplexityLevel:
        # EXTREME: scope keywords or very large hybrid
        if _contains_any(text, EXTREME_SCOPE_KEYWORDS):
            return TaskComplexityLevel.EXTREME
        if stype == StrategyType.HYBRID and len(stages) >= 4 and has_research and has_planning:
            return TaskComplexityLevel.EXTREME

        # COMPLEX: complex-scope keywords or large planning/hybrid
        if _contains_any(text, COMPLEX_SCOPE_KEYWORDS) and stype in (
            StrategyType.PLANNING, StrategyType.HYBRID, StrategyType.RESEARCH
        ):
            return TaskComplexityLevel.COMPLEX
        if stype in (StrategyType.PLANNING, StrategyType.HYBRID) and len(stages) >= 4:
            return TaskComplexityLevel.COMPLEX
        if profile == ThinkingProfile.CODING and has_planning:
            return TaskComplexityLevel.COMPLEX
        if _word_count(text) >= 25 and stype in (StrategyType.PLANNING, StrategyType.RESEARCH):
            return TaskComplexityLevel.COMPLEX

        # MODERATE: research, multi-step planning, hybrid
        if stype == StrategyType.RESEARCH:
            return TaskComplexityLevel.MODERATE
        if stype == StrategyType.PLANNING:
            return TaskComplexityLevel.MODERATE
        if stype == StrategyType.HYBRID:
            return TaskComplexityLevel.MODERATE

        # TRIVIAL: system actions and memory lookups
        if stype in (StrategyType.SYSTEM, StrategyType.MEMORY):
            return TaskComplexityLevel.TRIVIAL

        # SIMPLE: everything else (direct response, vision, coding Q&A)
        return TaskComplexityLevel.SIMPLE

    @staticmethod
    def _complexity_reason(
        level:  TaskComplexityLevel,
        stype:  StrategyType,
        text:   str,
    ) -> str:
        trunc = _truncate(text, 50)
        reasons = {
            TaskComplexityLevel.TRIVIAL:  f"Single deterministic {stype.value} action for \"{trunc}\"",
            TaskComplexityLevel.SIMPLE:   f"One-step {stype.value} task: \"{trunc}\"",
            TaskComplexityLevel.MODERATE: f"Multi-step {stype.value} task: \"{trunc}\"",
            TaskComplexityLevel.COMPLEX:  f"Complex {stype.value} task with deep reasoning: \"{trunc}\"",
            TaskComplexityLevel.EXTREME:  f"Extreme scope: autonomous / full-system task: \"{trunc}\"",
        }
        return reasons[level]

    # ── Confirmation helper ───────────────────────────────────────────────────

    @staticmethod
    def _needs_confirmation(intent: str, stype: StrategyType) -> bool:
        _DESTRUCTIVE = {
            "system.control", "filesystem.delete",
            "filesystem.format", "process.kill",
        }
        return intent in _DESTRUCTIVE
