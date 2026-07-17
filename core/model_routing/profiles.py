"""
ORBIT — core/model_routing/profiles.py
========================================
Routing profiles — named capability presets that produce ModelRoutingRequest defaults.

Profiles are POLICY PRESETS ONLY. No model IDs hardcoded.
Callers can override any field via build_request_for_profile(**overrides).

Available profiles (10):
    GENERAL               — general chat
    CODING                — code generation/debugging
    REASONING             — complex logic and chain-of-thought
    PLANNING              — multi-step task decomposition
    LONG_CONTEXT          — documents > 64K tokens
    TOOL_USE              — tool calling workflows
    SUMMARIZATION         — text condensation
    VISION                — multimodal / image understanding
    DOCUMENT_UNDERSTANDING — OCR, layout, table extraction
    OFFLINE               — offline/privacy-sensitive (local models only)
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict

from core.models.capabilities import ModelCapability
from core.model_routing.request import ModelRoutingRequest


class RoutingProfile(str, Enum):
    """Named routing profiles for common capability patterns."""
    GENERAL                = "general"
    CODING                 = "coding"
    REASONING              = "reasoning"
    PLANNING               = "planning"
    LONG_CONTEXT           = "long_context"
    TOOL_USE               = "tool_use"
    SUMMARIZATION          = "summarization"
    VISION                 = "vision"
    DOCUMENT_UNDERSTANDING = "document_understanding"
    OFFLINE                = "offline"

    def __str__(self) -> str:
        return self.value


# Profile definitions: RoutingProfile → kwargs for ModelRoutingRequest.build()
_PROFILE_SPECS: Dict[RoutingProfile, Dict[str, Any]] = {
    RoutingProfile.GENERAL: {
        "required_capabilities":  frozenset({ModelCapability.GENERAL_CHAT}),
        "quality_preference":     0.5,
        "latency_preference":     0.5,
        "cost_preference":        0.3,
    },
    RoutingProfile.CODING: {
        "required_capabilities":  frozenset({ModelCapability.CODING}),
        "preferred_capabilities": frozenset({ModelCapability.REASONING, ModelCapability.STRUCTURED_OUTPUT}),
        "quality_preference":     0.8,
        "latency_preference":     0.3,
        "cost_preference":        0.3,
    },
    RoutingProfile.REASONING: {
        "required_capabilities":  frozenset({ModelCapability.REASONING}),
        "preferred_capabilities": frozenset({ModelCapability.PLANNING, ModelCapability.CODING}),
        "quality_preference":     0.9,
        "latency_preference":     0.2,
        "cost_preference":        0.2,
    },
    RoutingProfile.PLANNING: {
        "required_capabilities":  frozenset({ModelCapability.PLANNING}),
        "preferred_capabilities": frozenset({ModelCapability.REASONING, ModelCapability.TOOL_USE}),
        "quality_preference":     0.8,
        "latency_preference":     0.3,
        "cost_preference":        0.3,
    },
    RoutingProfile.LONG_CONTEXT: {
        "required_capabilities":  frozenset({ModelCapability.LONG_CONTEXT}),
        "minimum_context_window": 64_000,
        "quality_preference":     0.6,
        "latency_preference":     0.4,
        "cost_preference":        0.3,
    },
    RoutingProfile.TOOL_USE: {
        "required_capabilities":  frozenset({ModelCapability.TOOL_USE}),
        "requires_tools":         True,
        "preferred_capabilities": frozenset({ModelCapability.REASONING, ModelCapability.PLANNING}),
        "quality_preference":     0.7,
        "latency_preference":     0.5,
        "cost_preference":        0.3,
    },
    RoutingProfile.SUMMARIZATION: {
        "required_capabilities":  frozenset({ModelCapability.SUMMARIZATION}),
        "preferred_capabilities": frozenset({ModelCapability.LONG_CONTEXT}),
        "quality_preference":     0.6,
        "latency_preference":     0.5,
        "cost_preference":        0.4,
    },
    RoutingProfile.VISION: {
        "required_capabilities":  frozenset({ModelCapability.VISION}),
        "required_modalities":    frozenset({"image"}),
        "quality_preference":     0.7,
        "latency_preference":     0.4,
        "cost_preference":        0.3,
    },
    RoutingProfile.DOCUMENT_UNDERSTANDING: {
        "required_capabilities":  frozenset({ModelCapability.DOCUMENT_UNDERSTANDING}),
        "preferred_capabilities": frozenset({
            ModelCapability.OCR,
            ModelCapability.TABLE_EXTRACTION,
            ModelCapability.LONG_CONTEXT,
        }),
        "quality_preference":     0.8,
        "latency_preference":     0.3,
        "cost_preference":        0.3,
    },
    RoutingProfile.OFFLINE: {
        "required_capabilities":  frozenset({ModelCapability.GENERAL_CHAT}),
        "offline_required":       True,
        "privacy_sensitive":      True,
        "quality_preference":     0.5,
        "latency_preference":     0.6,
        "cost_preference":        0.8,
    },
}

# Public registry: profile name → spec dict
ROUTING_PROFILES: Dict[str, Dict[str, Any]] = {
    profile.value: spec for profile, spec in _PROFILE_SPECS.items()
}


def build_request_for_profile(
    profile: RoutingProfile,
    **overrides: Any,
) -> ModelRoutingRequest:
    """
    Build a ModelRoutingRequest from a named profile.

    Any field can be overridden via keyword arguments.

    Args:
        profile:    The routing profile to use.
        **overrides: Any ModelRoutingRequest.build() keyword arguments.

    Returns:
        A fully validated ModelRoutingRequest.
    """
    spec = dict(_PROFILE_SPECS.get(profile, _PROFILE_SPECS[RoutingProfile.GENERAL]))
    spec.update(overrides)
    return ModelRoutingRequest.build(**spec)
