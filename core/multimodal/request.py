"""
core/multimodal/request.py
===========================
MultimodalRequest — immutable, provider-independent multimodal request.

Design rules
------------
* Frozen dataclass — immutable after construction.
* No API keys, no provider-specific fields, no model IDs.
* required_capabilities maps to ModelCapability values — routing uses these.
* media is a tuple of MediaObject (already validated).
* Factory method build() validates and normalises all fields.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Optional, Tuple

from core.models.capabilities import ModelCapability
from core.multimodal.media     import MediaObject
from core.multimodal.defaults  import (
    SUPPORTED_OUTPUT_FORMATS,
    OUTPUT_FORMAT_TEXT,
)

_SECRET_PATTERNS = (
    "api_key", "apikey", "secret", "password", "token",
    "bearer", "credential", "authorization", "auth",
)


def _check_no_secrets(d: Dict[str, Any], field_name: str) -> None:
    for k in d:
        if any(p in str(k).lower() for p in _SECRET_PATTERNS):
            raise ValueError(
                f"MultimodalRequest.{field_name} contains a key that "
                f"looks like a secret: {k!r}. "
                "No authentication data may be stored in requests."
            )


@dataclass(frozen=True)
class MultimodalRequest:
    """
    Immutable, provider-independent multimodal request.

    Attributes
    ----------
    request_id          : Unique identifier (UUID).
    text                : Optional text prompt / question.
    media               : Tuple of validated MediaObject instances.
    required_capabilities : ModelCapability values the selected model must have.
    preferred_modalities  : Preferred output modalities ('text', 'image', etc.).
    output_format       : Desired output format (see defaults.SUPPORTED_OUTPUT_FORMATS).
    context             : Optional text context (e.g. conversation history).
    metadata            : Arbitrary request metadata. MUST NOT contain secrets.
    constraints         : Optional routing constraints dict (e.g. max_latency_ms).
    """
    request_id:            str
    text:                  Optional[str]
    media:                 Tuple[MediaObject, ...]
    required_capabilities: FrozenSet[ModelCapability]
    preferred_modalities:  FrozenSet[str]
    output_format:         str
    context:               Optional[str]
    metadata:              Dict[str, Any]
    constraints:           Dict[str, Any]

    def __post_init__(self) -> None:
        # Shallow-copy mutable fields for safety
        object.__setattr__(self, "metadata",    dict(self.metadata))
        object.__setattr__(self, "constraints", dict(self.constraints))

    @classmethod
    def build(
        cls,
        text:                  Optional[str]                   = None,
        media:                 Optional[Tuple[MediaObject, ...]] = None,
        required_capabilities: Optional[FrozenSet[ModelCapability]] = None,
        preferred_modalities:  Optional[FrozenSet[str]]        = None,
        output_format:         str                             = OUTPUT_FORMAT_TEXT,
        context:               Optional[str]                   = None,
        metadata:              Optional[Dict[str, Any]]        = None,
        constraints:           Optional[Dict[str, Any]]        = None,
        request_id:            Optional[str]                   = None,
    ) -> "MultimodalRequest":
        """
        Validate and construct a MultimodalRequest.

        Raises
        ------
        ValueError
            If output_format is not supported, or metadata/constraints contain secrets.
        """
        # Output format
        if output_format not in SUPPORTED_OUTPUT_FORMATS:
            raise ValueError(
                f"Unsupported output_format {output_format!r}. "
                f"Allowed: {sorted(SUPPORTED_OUTPUT_FORMATS)}"
            )

        # Secret checks
        if metadata:
            _check_no_secrets(metadata, "metadata")
        if constraints:
            _check_no_secrets(constraints, "constraints")

        # Validate capabilities
        caps = frozenset(required_capabilities) if required_capabilities else frozenset()
        for c in caps:
            if not isinstance(c, ModelCapability):
                raise ValueError(
                    f"required_capabilities contains {c!r} which is not a "
                    "ModelCapability."
                )

        return cls(
            request_id            = request_id or str(uuid.uuid4()),
            text                  = text,
            media                 = tuple(media) if media else (),
            required_capabilities = caps,
            preferred_modalities  = frozenset(preferred_modalities) if preferred_modalities else frozenset(),
            output_format         = output_format,
            context               = context,
            metadata              = dict(metadata) if metadata else {},
            constraints           = dict(constraints) if constraints else {},
        )

    @property
    def has_media(self) -> bool:
        return len(self.media) > 0

    @property
    def has_text(self) -> bool:
        return bool(self.text and self.text.strip())

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain dict. Never includes secrets."""
        return {
            "request_id":            self.request_id,
            "text":                  self.text,
            "media":                 [m.to_dict() for m in self.media],
            "required_capabilities": sorted(c.name for c in self.required_capabilities),
            "preferred_modalities":  sorted(self.preferred_modalities),
            "output_format":         self.output_format,
            "context":               self.context,
            "metadata":              dict(self.metadata),
            "constraints":           dict(self.constraints),
        }

    def __repr__(self) -> str:
        caps = ", ".join(sorted(c.name for c in self.required_capabilities))
        return (
            f"<MultimodalRequest id={self.request_id[:8]}... "
            f"caps=[{caps}] "
            f"media={len(self.media)} "
            f"format={self.output_format!r}>"
        )
