"""
ORBIT — core/models/descriptor.py
====================================
ModelDescriptor — immutable strongly-typed model metadata.

Design
------
* Frozen dataclass — immutable after creation.
* Unknown facts (context window, etc.) are None, never guessed.
* No API clients, no provider instances, no API keys.
* metadata dict is stored as a shallow copy to prevent external mutation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Optional

from core.models.capabilities import ModelCapability


@dataclass(frozen=True)
class ModelDescriptor:
    """
    Immutable descriptor for a registered AI model.

    Attributes
    ----------
    model_id : str
        Provider-specific model identifier used in API calls.
        Example: "meta/llama-3.1-70b-instruct"
    display_name : str
        Human-readable name for CLI and diagnostic output.
    provider : str
        Lowercase provider name, e.g. "nvidia", "gemini", "ollama".
    capabilities : FrozenSet[ModelCapability]
        Set of verified capabilities. Unknown capabilities are not listed.
    modalities_in : FrozenSet[str]
        Input modalities: "text", "image", "audio", "video".
    modalities_out : FrozenSet[str]
        Output modalities: "text", "image", "audio", "video".
    context_window : Optional[int]
        Maximum context window in tokens. None if unknown.
    supports_streaming : bool
        Whether the model supports streaming responses.
    supports_tools : bool
        Whether the model supports native tool/function calling.
    supports_structured_output : bool
        Whether the model reliably produces schema-constrained JSON.
    priority : int
        Selection priority within provider (lower = higher priority, 1 = best).
    enabled : bool
        Whether this model is available for selection.
    experimental : bool
        Whether this model descriptor is unverified or beta.
    metadata : Dict[str, Any]
        Additional provider-specific metadata (read-only copy).
        MUST NOT contain API keys or secrets.
    """
    model_id:                   str
    display_name:               str
    provider:                   str
    capabilities:               FrozenSet[ModelCapability] = field(default_factory=frozenset)
    modalities_in:              FrozenSet[str]             = field(default_factory=lambda: frozenset({"text"}))
    modalities_out:             FrozenSet[str]             = field(default_factory=lambda: frozenset({"text"}))
    context_window:             Optional[int]              = None
    supports_streaming:         bool                       = False
    supports_tools:             bool                       = False
    supports_structured_output: bool                       = False
    priority:                   int                        = 5
    enabled:                    bool                       = True
    experimental:               bool                       = False
    metadata:                   Dict[str, Any]             = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.model_id or not self.model_id.strip():
            raise ValueError("ModelDescriptor.model_id must be a non-empty string")
        if not self.provider or not self.provider.strip():
            raise ValueError("ModelDescriptor.provider must be a non-empty string")
        object.__setattr__(self, "metadata", dict(self.metadata))

    def has_capability(self, cap: ModelCapability) -> bool:
        """Return True if this model has the specified capability."""
        return cap in self.capabilities

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain dict for diagnostics and CLI output."""
        return {
            "model_id":                   self.model_id,
            "display_name":               self.display_name,
            "provider":                   self.provider,
            "capabilities":               sorted(c.name for c in self.capabilities),
            "modalities_in":              sorted(self.modalities_in),
            "modalities_out":             sorted(self.modalities_out),
            "context_window":             self.context_window,
            "supports_streaming":         self.supports_streaming,
            "supports_tools":             self.supports_tools,
            "supports_structured_output": self.supports_structured_output,
            "priority":                   self.priority,
            "enabled":                    self.enabled,
            "experimental":               self.experimental,
            "metadata":                   dict(self.metadata),
        }

    def __repr__(self) -> str:
        caps = ", ".join(c.name for c in sorted(self.capabilities, key=lambda x: x.name))
        return (
            f"<ModelDescriptor provider={self.provider!r} "
            f"model_id={self.model_id!r} "
            f"enabled={self.enabled} "
            f"caps=[{caps}]>"
        )
