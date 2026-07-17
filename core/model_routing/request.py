"""
ORBIT — core/model_routing/request.py
=======================================
ModelRoutingRequest — immutable typed routing specification.

Design rules
------------
* Frozen dataclass — immutable after construction.
* No raw API keys, secrets, or authentication data in metadata.
* All collections are immutable (frozenset, tuple) — no mutable defaults.
* All string identifiers are normalized to lowercase-stripped on validation.
* Unknown ModelCapability values fail fast with RoutingRequestError.
* Factory helpers (build, for_profile) normalize and validate all inputs.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Optional, Tuple

from core.models.capabilities import ModelCapability


class RoutingRequestError(ValueError):
    """Raised when a ModelRoutingRequest has invalid or conflicting fields."""


_SECRET_PATTERNS = (
    "api_key", "apikey", "secret", "password", "token", "bearer", "credential",
    "authorization", "auth",
)


def _validate_no_secrets(metadata: Dict[str, Any]) -> None:
    """Reject metadata that looks like it contains secrets."""
    for key in metadata:
        key_lower = key.lower()
        if any(p in key_lower for p in _SECRET_PATTERNS):
            raise RoutingRequestError(
                f"metadata key {key!r} looks like a secret field. "
                "No authentication data may be passed in routing metadata."
            )


def _freeze_capabilities(caps: Any, field_name: str) -> FrozenSet[ModelCapability]:
    """Validate and freeze a collection of ModelCapability values."""
    if caps is None:
        return frozenset()
    if isinstance(caps, frozenset):
        result = caps
    elif isinstance(caps, (set, list, tuple)):
        result = frozenset(caps)
    else:
        raise RoutingRequestError(
            f"{field_name} must be a set, list, tuple, or frozenset of ModelCapability."
        )
    for cap in result:
        if not isinstance(cap, ModelCapability):
            raise RoutingRequestError(
                f"{field_name} contains {cap!r} which is not a ModelCapability. "
                f"Valid values: {[c.name for c in ModelCapability]}"
            )
    return result


def _freeze_strings(items: Any, field_name: str) -> FrozenSet[str]:
    """Validate and freeze a collection of strings, normalizing to lowercase."""
    if items is None:
        return frozenset()
    if isinstance(items, str):
        raise RoutingRequestError(
            f"{field_name} must be a collection, not a plain string."
        )
    try:
        normalized = frozenset(s.strip().lower() for s in items if isinstance(s, str))
    except Exception as exc:
        raise RoutingRequestError(f"{field_name} is not iterable: {exc}") from exc
    return normalized


def _freeze_tuple(items: Any, field_name: str) -> Tuple[str, ...]:
    """Validate and freeze an ordered collection of strings for preference lists."""
    if items is None:
        return ()
    if isinstance(items, str):
        raise RoutingRequestError(
            f"{field_name} must be a list/tuple of strings, not a plain string."
        )
    try:
        return tuple(s.strip().lower() for s in items if isinstance(s, str))
    except Exception as exc:
        raise RoutingRequestError(f"{field_name} is not iterable: {exc}") from exc


@dataclass(frozen=True)
class ModelRoutingRequest:
    """
    Immutable specification for a model routing request.

    Hard constraints (filtering — cannot be bypassed by scoring):
        required_capabilities   — all must be present in the model
        required_modalities     — all must be present in modalities_in
        requires_tools          — model must support tool calling
        requires_structured_output — model must support structured output
        minimum_context_window  — model context window must be >= this
        offline_required        — ONLY local/offline providers allowed
        allow_experimental      — if False, experimental models excluded
        excluded_providers      — never select these providers
        excluded_models         — never select these model_ids
        excluded_capabilities   — models with ANY of these excluded

    Soft preferences (scoring bonuses):
        preferred_capabilities  — bonus score for these capabilities
        preferred_providers     — ranking bonus for these providers (ordered)
        preferred_models        — ranking bonus for these model_ids (ordered)
        latency_preference      — [0=fastest, 1=quality]
        quality_preference      — [0=lowest, 1=highest]
        cost_preference         — [0=cheapest, 1=best]
        privacy_sensitive       — prefer offline providers (NOT a hard exclusion)
    """

    # ── Identity ──────────────────────────────────────────────────────────────
    request_id: str = field(default_factory=lambda: str(uuid.uuid4())[:12])

    # ── Hard constraints ──────────────────────────────────────────────────────
    required_capabilities:         FrozenSet[ModelCapability] = frozenset()
    preferred_capabilities:        FrozenSet[ModelCapability] = frozenset()
    excluded_capabilities:         FrozenSet[ModelCapability] = frozenset()
    required_modalities:           FrozenSet[str]             = frozenset()
    preferred_providers:           Tuple[str, ...]            = ()
    excluded_providers:            FrozenSet[str]             = frozenset()
    preferred_models:              Tuple[str, ...]            = ()
    excluded_models:               FrozenSet[str]             = frozenset()
    requires_tools:                bool                       = False
    requires_structured_output:    bool                       = False
    minimum_context_window:        Optional[int]              = None
    offline_required:              bool                       = False
    allow_experimental:            bool                       = False
    max_fallback_attempts:         int                        = 2

    # ── Soft preferences ──────────────────────────────────────────────────────
    privacy_sensitive:             bool                       = False
    latency_preference:            float                      = 0.5
    quality_preference:            float                      = 0.5
    cost_preference:               float                      = 0.5

    # ── Metadata (no secrets allowed) ─────────────────────────────────────────
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Validate all fields after construction."""
        for attr in ("latency_preference", "quality_preference", "cost_preference"):
            val = getattr(self, attr)
            if not (0.0 <= val <= 1.0):
                raise RoutingRequestError(
                    f"{attr}={val!r} must be in [0.0, 1.0]."
                )
        if not (0 <= self.max_fallback_attempts <= 10):
            raise RoutingRequestError(
                f"max_fallback_attempts={self.max_fallback_attempts!r} must be in [0, 10]."
            )
        if self.minimum_context_window is not None and self.minimum_context_window < 0:
            raise RoutingRequestError(
                f"minimum_context_window={self.minimum_context_window!r} must be non-negative."
            )
        if self.metadata:
            _validate_no_secrets(self.metadata)
        overlap = self.required_capabilities & self.excluded_capabilities
        if overlap:
            raise RoutingRequestError(
                f"required_capabilities and excluded_capabilities overlap: "
                f"{[c.name for c in overlap]}. This would exclude all candidates."
            )

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary (no secrets)."""
        return {
            "request_id":               self.request_id,
            "required_capabilities":    [c.name for c in self.required_capabilities],
            "preferred_capabilities":   [c.name for c in self.preferred_capabilities],
            "excluded_capabilities":    [c.name for c in self.excluded_capabilities],
            "required_modalities":      sorted(self.required_modalities),
            "preferred_providers":      list(self.preferred_providers),
            "excluded_providers":       sorted(self.excluded_providers),
            "preferred_models":         list(self.preferred_models),
            "excluded_models":          sorted(self.excluded_models),
            "requires_tools":           self.requires_tools,
            "requires_structured_output": self.requires_structured_output,
            "minimum_context_window":   self.minimum_context_window,
            "offline_required":         self.offline_required,
            "allow_experimental":       self.allow_experimental,
            "max_fallback_attempts":    self.max_fallback_attempts,
            "privacy_sensitive":        self.privacy_sensitive,
            "latency_preference":       self.latency_preference,
            "quality_preference":       self.quality_preference,
            "cost_preference":          self.cost_preference,
        }

    @classmethod
    def build(
        cls,
        *,
        required_capabilities:      Any = None,
        preferred_capabilities:     Any = None,
        excluded_capabilities:      Any = None,
        required_modalities:        Any = None,
        preferred_providers:        Any = None,
        excluded_providers:         Any = None,
        preferred_models:           Any = None,
        excluded_models:            Any = None,
        requires_tools:             bool = False,
        requires_structured_output: bool = False,
        minimum_context_window:     Optional[int] = None,
        offline_required:           bool = False,
        allow_experimental:         bool = False,
        max_fallback_attempts:      int = 2,
        privacy_sensitive:          bool = False,
        latency_preference:         float = 0.5,
        quality_preference:         float = 0.5,
        cost_preference:            float = 0.5,
        metadata:                   Optional[Dict[str, Any]] = None,
        request_id:                 Optional[str] = None,
    ) -> "ModelRoutingRequest":
        """
        Flexible factory that validates and normalizes all inputs.
        Accepts sets, lists, tuples, or frozensets for collection fields.
        All string identifiers are normalized to lowercase.
        """
        return cls(
            request_id                = request_id or str(uuid.uuid4())[:12],
            required_capabilities     = _freeze_capabilities(required_capabilities, "required_capabilities"),
            preferred_capabilities    = _freeze_capabilities(preferred_capabilities, "preferred_capabilities"),
            excluded_capabilities     = _freeze_capabilities(excluded_capabilities, "excluded_capabilities"),
            required_modalities       = _freeze_strings(required_modalities, "required_modalities"),
            preferred_providers       = _freeze_tuple(preferred_providers, "preferred_providers"),
            excluded_providers        = _freeze_strings(excluded_providers, "excluded_providers"),
            preferred_models          = _freeze_tuple(preferred_models, "preferred_models"),
            excluded_models           = _freeze_strings(excluded_models, "excluded_models"),
            requires_tools            = bool(requires_tools),
            requires_structured_output = bool(requires_structured_output),
            minimum_context_window    = minimum_context_window,
            offline_required          = bool(offline_required),
            allow_experimental        = bool(allow_experimental),
            max_fallback_attempts     = int(max_fallback_attempts),
            privacy_sensitive         = bool(privacy_sensitive),
            latency_preference        = float(latency_preference),
            quality_preference        = float(quality_preference),
            cost_preference           = float(cost_preference),
            metadata                  = dict(metadata) if metadata else {},
        )

    def __repr__(self) -> str:
        caps = [c.name for c in self.required_capabilities]
        return (
            f"<ModelRoutingRequest id={self.request_id!r} "
            f"required={caps} "
            f"offline={self.offline_required} "
            f"max_fallback={self.max_fallback_attempts}>"
        )
