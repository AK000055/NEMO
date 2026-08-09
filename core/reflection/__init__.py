"""
core/reflection/__init__.py
=============================
Public API for the ORBIT Reflection Engine package.

Usage
-----
    from core.reflection import ReflectionEngine, ReflectionReport, RecommendedAction
"""
from core.reflection.engine   import ReflectionEngine
from core.reflection.report   import ReflectionReport
from core.reflection.defaults import RecommendedAction, REFLECTION_VERSION
from core.reflection.metrics  import ReflectionMetrics

__all__ = [
    "ReflectionEngine",
    "ReflectionReport",
    "RecommendedAction",
    "ReflectionMetrics",
    "REFLECTION_VERSION",
]
