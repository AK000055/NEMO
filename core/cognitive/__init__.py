"""
core/cognitive/__init__.py
============================
Public surface of the core.cognitive package.

Imports kept minimal to avoid circular dependencies.
"""
from core.cognitive.thinking_profiles import ThinkingProfile
from core.cognitive.strategy import (
    CognitiveDecision,
    CognitiveStage,
    ExecutionMode,
    ExecutionStrategy,   # backward-compat alias
    StrategyHints,
    StrategyType,
    TaskComplexity,
    TaskComplexityLevel,
)
from core.cognitive.engine import CognitiveStrategyEngine, CognitiveMetrics

__all__ = [
    # Enums
    "ThinkingProfile",
    "StrategyType",
    "ExecutionMode",
    "TaskComplexityLevel",
    # Dataclasses
    "CognitiveDecision",
    "CognitiveStage",
    "StrategyHints",
    "TaskComplexity",
    # Engine + metrics
    "CognitiveStrategyEngine",
    "CognitiveMetrics",
    # Compat alias
    "ExecutionStrategy",
]
