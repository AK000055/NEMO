"""
core/cognitive/defaults.py
============================
Default constants, keyword tables, and weight configurations
for the Cognitive Strategy Engine.

No LLM, no network, no I/O.
All values are module-level constants — zero startup cost.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Set, Tuple


# ── Confidence thresholds ─────────────────────────────────────────────────────

#: Intent confidence at/above which ORBIT is very sure of intent
HIGH_INTENT_CONFIDENCE: float = 0.85

#: Intent confidence below which ambiguity is suspected
LOW_INTENT_CONFIDENCE:  float = 0.55

#: Default threshold below which clarification is requested
DEFAULT_CLARIFICATION_THRESHOLD: float = 0.35

#: Maximum entries in a decision_trace tuple
MAX_TRACE_ENTRIES: int = 10

#: Maximum stages in a HYBRID decision
MAX_HYBRID_STAGES: int = 5


# ── Default confidence weights ────────────────────────────────────────────────

DEFAULT_CONFIDENCE_WEIGHTS: Dict[str, float] = {
    "intent_confidence": 0.50,   # dominant — mirrors intent router's output
    "text_length":       0.15,   # short text → more ambiguous
    "ambiguity":         0.20,   # pronoun / vague reference penalty
    "profile_match":     0.15,   # bonus when profile strongly matches intent
}


# ── Keyword sets — RESEARCH detection ────────────────────────────────────────

RESEARCH_KEYWORDS: FrozenSet[str] = frozenset({
    "compare", "comparison", "versus", "vs", "vs.", "difference",
    "differences", "better", "best", "pros and cons", "pros", "cons",
    "benchmark", "benchmarks", "evaluate", "evaluation", "which is",
    "which one", "review", "reviews", "alternatives", "alternative to",
    "analyze", "analyse", "analysis", "overview", "overview of",
    "summarize", "summarise", "investigate", "research", "find out",
    "look up", "look into",
})


# ── Keyword sets — PLANNING detection ────────────────────────────────────────

PLANNING_KEYWORDS: FrozenSet[str] = frozenset({
    "step by step", "step-by-step", "how to", "set up", "setup",
    "install", "configure", "build", "create", "make", "develop",
    "implement", "automate", "workflow", "pipeline", "sequence",
    "plan", "planning", "schedule", "organize", "organise",
    "multi-step", "multiple steps", "first then", "then after",
    "and then", "after that", "finally",
})


# ── Keyword sets — CREATIVE detection ────────────────────────────────────────

CREATIVE_KEYWORDS: FrozenSet[str] = frozenset({
    "write a", "write me", "create a poem", "poem", "story", "essay",
    "song", "lyrics", "creative", "imagine", "design a", "draft",
    "compose", "generate a", "come up with", "brainstorm", "ideas for",
})


# ── Keyword sets — CODING detection ──────────────────────────────────────────

CODING_KEYWORDS: FrozenSet[str] = frozenset({
    "code", "function", "class", "script", "program", "debug",
    "bug", "error", "exception", "syntax", "python", "javascript",
    "typescript", "java", "c++", "c#", "rust", "golang", "sql",
    "api", "endpoint", "regex", "algorithm", "refactor", "unittest",
    "test case", "optimize", "import", "library", "package", "module",
    "variable", "loop", "recursion", "stack", "queue", "hash",
})


# ── Keyword sets — EXTREME complexity detection ───────────────────────────────

EXTREME_SCOPE_KEYWORDS: FrozenSet[str] = frozenset({
    "from scratch", "entire", "autonomous", "full system", "complete",
    "end to end", "end-to-end", "everything", "whole", "all of",
    "redesign", "overhaul", "rearchitect", "rewrite everything",
    "multi-agent", "multi agent", "distributed", "orchestrate multiple",
})


# ── Keyword sets — COMPLEX task detection ─────────────────────────────────────

COMPLEX_SCOPE_KEYWORDS: FrozenSet[str] = frozenset({
    "full", "comprehensive", "production", "scalable", "enterprise",
    "advanced", "sophisticated", "in-depth", "detailed implementation",
    "working", "fully functional", "integrate", "integration",
})


# ── Pronoun / ambiguity tokens ────────────────────────────────────────────────

AMBIGUITY_TOKENS: FrozenSet[str] = frozenset({
    "it", "that", "this", "him", "her", "them", "they", "those",
    "these", "thing", "things", "one", "ones", "here", "there",
    "something", "anything", "everything",
})

#: Minimum non-stopword token count below which a query is "too short"
MIN_MEANINGFUL_TOKENS: int = 2


# ── Intent → (ThinkingProfile, StrategyType) default mapping ─────────────────
# Maps every INTENT_REGISTRY key to a (profile_value, strategy_value) pair.
# Used as the first-pass lookup in StrategyAnalyzer.

from core.cognitive.thinking_profiles import ThinkingProfile
from core.cognitive.strategy import StrategyType, ExecutionMode

INTENT_STRATEGY_MAP: Dict[str, Tuple[str, str, str]] = {
    # intent                  profile        strategy    mode
    "browser.search":       ("fast",       "system",   "system_action"),
    "browser.open":         ("fast",       "system",   "system_action"),
    "desktop.open":         ("fast",       "system",   "system_action"),
    "desktop.close":        ("fast",       "system",   "system_action"),
    "desktop.settings":     ("fast",       "system",   "system_action"),
    "filesystem":           ("fast",       "system",   "system_action"),
    "vision.describe":      ("fast",       "vision",   "vision_analysis"),
    "vision.find":          ("fast",       "vision",   "vision_analysis"),
    "vision.click":         ("fast",       "vision",   "vision_analysis"),
    "vision.ocr":           ("fast",       "vision",   "vision_analysis"),
    "vision.read":          ("fast",       "vision",   "vision_analysis"),
    "memory.query":         ("balanced",   "memory",   "memory_lookup"),
    "memory.recall":        ("balanced",   "memory",   "memory_lookup"),
    "memory.remember":      ("balanced",   "memory",   "memory_lookup"),
    "context.query":        ("balanced",   "memory",   "memory_lookup"),
    "context.suggest":      ("balanced",   "memory",   "memory_lookup"),
    "context.status":       ("balanced",   "memory",   "memory_lookup"),
    "context.history":      ("balanced",   "memory",   "memory_lookup"),
    "context.summarize":    ("analytical", "direct",   "direct_response"),
    "automation.workflow":  ("balanced",   "planning", "planning"),
    "calendar":             ("fast",       "system",   "system_action"),
    "communication":        ("balanced",   "system",   "system_action"),
    "media":                ("fast",       "system",   "system_action"),
    "system.control":       ("fast",       "system",   "system_action"),
    "coding":               ("coding",     "direct",   "direct_response"),
    "coding.debug":         ("coding",     "direct",   "direct_response"),
    "coding.generate":      ("coding",     "direct",   "direct_response"),
    "coding.refactor":      ("coding",     "direct",   "direct_response"),
    "coding.review":        ("coding",     "direct",   "direct_response"),
    "knowledge.question":   ("analytical", "direct",   "direct_response"),
    "general.chat":         ("fast",       "direct",   "direct_response"),
    "general.greeting":     ("fast",       "direct",   "direct_response"),
    "planning":             ("balanced",   "planning", "planning"),
    "filesystem.delete":    ("fast",       "system",   "system_action"),
    "filesystem.format":    ("fast",       "system",   "system_action"),
    "process.kill":         ("fast",       "system",   "system_action"),
    "unknown":              ("balanced",   "direct",   "direct_response"),
    "ambiguous":            ("balanced",   "direct",   "direct_response"),
}


# ── StrategyType → StrategyHints defaults ─────────────────────────────────────
# Base hint values for each StrategyType.
# StrategyAnalyzer may adjust per-request.

STRATEGY_HINTS_DEFAULTS: Dict[str, Dict[str, object]] = {
    "direct": {
        "estimated_complexity":      0.15,
        "requires_multiple_sources": False,
        "requires_long_context":     False,
        "requires_reasoning_depth":  2,
        "requires_sequential_steps": False,
        "expected_latency":          "fast",
        "offline_preferred":         False,
        "cloud_allowed":             True,
    },
    "system": {
        "estimated_complexity":      0.05,
        "requires_multiple_sources": False,
        "requires_long_context":     False,
        "requires_reasoning_depth":  1,
        "requires_sequential_steps": False,
        "expected_latency":          "fast",
        "offline_preferred":         True,
        "cloud_allowed":             False,
    },
    "memory": {
        "estimated_complexity":      0.10,
        "requires_multiple_sources": False,
        "requires_long_context":     False,
        "requires_reasoning_depth":  1,
        "requires_sequential_steps": False,
        "expected_latency":          "fast",
        "offline_preferred":         True,
        "cloud_allowed":             True,
    },
    "research": {
        "estimated_complexity":      0.65,
        "requires_multiple_sources": True,
        "requires_long_context":     True,
        "requires_reasoning_depth":  3,
        "requires_sequential_steps": False,
        "expected_latency":          "slow",
        "offline_preferred":         False,
        "cloud_allowed":             True,
    },
    "planning": {
        "estimated_complexity":      0.55,
        "requires_multiple_sources": False,
        "requires_long_context":     True,
        "requires_reasoning_depth":  3,
        "requires_sequential_steps": True,
        "expected_latency":          "moderate",
        "offline_preferred":         False,
        "cloud_allowed":             True,
    },
    "vision": {
        "estimated_complexity":      0.35,
        "requires_multiple_sources": False,
        "requires_long_context":     False,
        "requires_reasoning_depth":  2,
        "requires_sequential_steps": False,
        "expected_latency":          "moderate",
        "offline_preferred":         True,
        "cloud_allowed":             True,
    },
    "hybrid": {
        "estimated_complexity":      0.70,
        "requires_multiple_sources": True,
        "requires_long_context":     True,
        "requires_reasoning_depth":  4,
        "requires_sequential_steps": True,
        "expected_latency":          "slow",
        "offline_preferred":         False,
        "cloud_allowed":             True,
    },
}


# ── TaskComplexityLevel → baseline TaskComplexity fields ─────────────────────

COMPLEXITY_BASELINES: Dict[str, Dict[str, object]] = {
    "trivial": {
        "estimated_steps":               1,
        "estimated_reasoning_depth":     1,
        "estimated_information_sources": 1,
        "estimated_context_requirement": "small",
        "estimated_execution_time":      "instant",
    },
    "simple": {
        "estimated_steps":               2,
        "estimated_reasoning_depth":     2,
        "estimated_information_sources": 1,
        "estimated_context_requirement": "small",
        "estimated_execution_time":      "fast",
    },
    "moderate": {
        "estimated_steps":               4,
        "estimated_reasoning_depth":     3,
        "estimated_information_sources": 2,
        "estimated_context_requirement": "medium",
        "estimated_execution_time":      "moderate",
    },
    "complex": {
        "estimated_steps":               8,
        "estimated_reasoning_depth":     4,
        "estimated_information_sources": 3,
        "estimated_context_requirement": "large",
        "estimated_execution_time":      "slow",
    },
    "extreme": {
        "estimated_steps":               15,
        "estimated_reasoning_depth":     5,
        "estimated_information_sources": 5,
        "estimated_context_requirement": "very_large",
        "estimated_execution_time":      "very_slow",
    },
}
