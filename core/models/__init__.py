"""
ORBIT — core/models/__init__.py
=================================
Provider-independent Model Registry package.

This package provides:
    ModelCapability  — centralized capability taxonomy (enum)
    ModelDescriptor  — immutable strongly-typed model metadata
    ModelRegistry    — thread-safe metadata store for all providers
    register_builtin_models — populate registry with curated initial set

Design principles
-----------------
* ModelRegistry is metadata infrastructure only — no API clients, no keys.
* Skill capabilities and Model capabilities are separate concepts.
* The registry supports Gemini, Ollama, NVIDIA, and future providers.
* Unknown facts are represented as None/unknown, never guessed.
"""
from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor
from core.models.registry     import ModelRegistry

# Global singleton registry — used by CLI diagnostics and model info commands.
# Populated lazily by builtin_models.register_builtin_models().
MODEL_REGISTRY: ModelRegistry = ModelRegistry()

__all__ = [
    "ModelCapability",
    "ModelDescriptor",
    "ModelRegistry",
    "MODEL_REGISTRY",
]
