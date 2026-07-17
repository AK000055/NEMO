"""
ORBIT — core/model_routing/__init__.py
========================================
Capability-Oriented Model Router — Phase 8B.

This package provides:
    ModelRoutingRequest   — immutable typed routing specification
    ModelRoutingResult    — immutable typed routing decision
    SelectionPolicy       — deterministic hard filters + scoring + ranking
    ModelPerformanceStore — EWMA reliability tracking per (provider, model_id)
    ModelRouter           — main orchestrator with bounded fallback
    RoutingMode           — MANUAL or AUTO enum
    RoutingProfile        — 10 named capability presets
    TASK_CAPABILITY_MAP   — centralized task → profile mapping
    ProviderEligibilityAdapter — provider health normalization (no branching)
    get_model_router()    — lazy singleton factory

Design principles
-----------------
* MANUAL mode is the default — existing LLMEngine behavior is untouched.
* No provider-specific branching in routing logic.
* All hard constraints cannot be bypassed by scoring.
* Routing decisions are deterministic and explainable.
* No LLM used to choose another LLM.
* No API keys or secrets in routing metadata.
* Thread-safe throughout.
"""
from __future__ import annotations

from core.model_routing.modes import RoutingMode
from core.model_routing.request import ModelRoutingRequest, RoutingRequestError
from core.model_routing.result import (
    ModelRoutingResult,
    FallbackCandidate,
    RejectedCandidate,
)
from core.model_routing.profiles import (
    RoutingProfile,
    ROUTING_PROFILES,
    build_request_for_profile,
)
from core.model_routing.capability_map import TASK_CAPABILITY_MAP, task_to_profile
from core.model_routing.reliability import ModelPerformanceStore
from core.model_routing.eligibility import ProviderEligibilityAdapter, EligibilityStatus
from core.model_routing.policy import SelectionPolicy, DEFAULT_WEIGHTS
from core.model_routing.router import ModelRouter
from core.model_routing.defaults import (
    get_model_router,
    get_routing_config,
    MODEL_ROUTER,
    ROUTING_CONFIG,
)

__all__ = [
    # Core types
    "RoutingMode",
    "ModelRoutingRequest",
    "ModelRoutingResult",
    "FallbackCandidate",
    "RejectedCandidate",
    "RoutingRequestError",
    # Profiles
    "RoutingProfile",
    "ROUTING_PROFILES",
    "build_request_for_profile",
    # Task mapping
    "TASK_CAPABILITY_MAP",
    "task_to_profile",
    # Infrastructure
    "ModelPerformanceStore",
    "ProviderEligibilityAdapter",
    "EligibilityStatus",
    "SelectionPolicy",
    "DEFAULT_WEIGHTS",
    "ModelRouter",
    # Singletons
    "get_model_router",
    "get_routing_config",
    "MODEL_ROUTER",
    "ROUTING_CONFIG",
]
