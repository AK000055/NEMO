"""
ORBIT — core/models/registry.py
==================================
ModelRegistry — thread-safe provider-independent model metadata store.

Design
------
* Pure metadata infrastructure — no network calls, no API keys, no SDK imports.
* Thread-safe registration, unregistration, and queries via threading.Lock.
* Supports Gemini, Ollama, NVIDIA, and future providers without modification.
* Duplicate model_id within a provider raises ValueError.
* enable() / disable() mark models without unregistering them.
"""
from __future__ import annotations

import dataclasses
import threading
from typing import Dict, List, Optional, Tuple

from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor


class ModelRegistry:
    """
    Thread-safe metadata store for model descriptors.

    Key operations
    --------------
    register(descriptor)              — add a descriptor
    unregister(provider, model_id)    — remove a descriptor
    get(provider, model_id)           — retrieve by key
    list_models()                     — all registered descriptors
    list_by_provider(provider)        — filter by provider name
    list_by_capability(capability)    — filter by ModelCapability
    enable(provider, model_id)        — mark model as enabled
    disable(provider, model_id)       — mark model as disabled
    is_registered(provider, model_id) — existence check
    clear()                           — remove all entries

    Keys
    ----
    Each model is keyed by (provider, model_id) tuple.
    """

    def __init__(self) -> None:
        self._lock:  threading.Lock = threading.Lock()
        self._store: Dict[Tuple[str, str], ModelDescriptor] = {}

    def register(self, descriptor: ModelDescriptor) -> None:
        """
        Register a model descriptor.

        Raises
        ------
        TypeError  : If descriptor is not a ModelDescriptor.
        ValueError : If (provider, model_id) is already registered.
        """
        if not isinstance(descriptor, ModelDescriptor):
            raise TypeError(
                f"Expected ModelDescriptor, got {type(descriptor).__name__}"
            )
        key = (descriptor.provider, descriptor.model_id)
        with self._lock:
            if key in self._store:
                raise ValueError(
                    f"Model already registered: provider={descriptor.provider!r} "
                    f"model_id={descriptor.model_id!r}. "
                    f"Call unregister() first if you intend to replace it."
                )
            self._store[key] = descriptor

    def unregister(self, provider: str, model_id: str) -> bool:
        """Remove a model descriptor. Returns True if removed, False if not registered."""
        key = (provider, model_id)
        with self._lock:
            if key in self._store:
                del self._store[key]
                return True
            return False

    def enable(self, provider: str, model_id: str) -> None:
        """Mark a model as enabled. Raises KeyError if not registered."""
        self._set_enabled(provider, model_id, True)

    def disable(self, provider: str, model_id: str) -> None:
        """Mark a model as disabled (without unregistering). Raises KeyError if not registered."""
        self._set_enabled(provider, model_id, False)

    def _set_enabled(self, provider: str, model_id: str, enabled: bool) -> None:
        key = (provider, model_id)
        with self._lock:
            existing = self._store.get(key)
            if existing is None:
                raise KeyError(
                    f"Model not registered: provider={provider!r} model_id={model_id!r}"
                )
            updated = dataclasses.replace(existing, enabled=enabled)
            self._store[key] = updated

    def clear(self) -> None:
        """Remove all registered model descriptors."""
        with self._lock:
            self._store.clear()

    def get(self, provider: str, model_id: str) -> Optional[ModelDescriptor]:
        """Return descriptor for (provider, model_id), or None if not registered."""
        key = (provider, model_id)
        with self._lock:
            return self._store.get(key)

    def is_registered(self, provider: str, model_id: str) -> bool:
        """Return True if (provider, model_id) is registered."""
        return self.get(provider, model_id) is not None

    def list_models(self, enabled_only: bool = False) -> List[ModelDescriptor]:
        """Return all registered descriptors, sorted by (provider, priority, model_id)."""
        with self._lock:
            items = list(self._store.values())
        if enabled_only:
            items = [d for d in items if d.enabled]
        return sorted(items, key=lambda d: (d.provider, d.priority, d.model_id))

    def list_by_provider(
        self, provider: str, enabled_only: bool = False
    ) -> List[ModelDescriptor]:
        """Return all descriptors for a specific provider, sorted by priority."""
        with self._lock:
            items = [d for d in self._store.values() if d.provider == provider]
        if enabled_only:
            items = [d for d in items if d.enabled]
        return sorted(items, key=lambda d: (d.priority, d.model_id))

    def list_by_capability(
        self, capability: ModelCapability, enabled_only: bool = False
    ) -> List[ModelDescriptor]:
        """Return all descriptors that declare the given capability."""
        with self._lock:
            items = [d for d in self._store.values() if capability in d.capabilities]
        if enabled_only:
            items = [d for d in items if d.enabled]
        return sorted(items, key=lambda d: (d.provider, d.priority, d.model_id))

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)

    def __repr__(self) -> str:
        with self._lock:
            n = len(self._store)
        return f"<ModelRegistry models={n}>"
