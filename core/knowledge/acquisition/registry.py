"""
core/knowledge/acquisition/registry.py
=========================================
AdapterRegistry — provider-independent registry of all BaseAdapter instances.

Design rules
------------
* No hardcoded adapter logic — adapters self-register.
* Thread-safe reads and writes (read-mostly, write-once at startup).
* Returns empty list / None gracefully when no adapters match.
* to_dict() safe for CLI display — no secrets.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional

from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults          import KnowledgeSource

__all__ = ["AdapterRegistry", "global_registry"]

_log = logging.getLogger("orbit.knowledge.acquisition.registry")


class AdapterRegistry:
    """
    Registry of BaseAdapter instances keyed by source_name.

    Usage
    -----
    >>> registry = AdapterRegistry()
    >>> registry.register(MemoryAdapter())
    >>> adapter = registry.get("memory")
    >>> adapters = registry.list_enabled()
    """

    def __init__(self) -> None:
        self._adapters: Dict[str, BaseAdapter] = {}
        self._lock:     threading.RLock        = threading.RLock()

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, adapter: BaseAdapter) -> None:
        """
        Register an adapter.

        If an adapter with the same source_name is already registered,
        it is silently replaced. Logs a warning on replacement.
        """
        if not isinstance(adapter, BaseAdapter):
            raise TypeError(
                f"adapter must be a BaseAdapter subclass, got {type(adapter).__name__}"
            )
        with self._lock:
            name = adapter.source_name
            if not name:
                raise ValueError("Adapter.source_name must be a non-empty string.")
            if name in self._adapters:
                _log.warning(
                    "[REGISTRY] Replacing existing adapter for source '%s'", name
                )
            self._adapters[name] = adapter
            _log.debug("[REGISTRY] Registered adapter: %s (priority=%d)", name, adapter.priority)

    def unregister(self, source_name: str) -> bool:
        """Remove an adapter. Returns True if it existed."""
        with self._lock:
            existed = source_name in self._adapters
            self._adapters.pop(source_name, None)
            return existed

    # ── Lookup ────────────────────────────────────────────────────────────────

    def get(self, source_name: str) -> Optional[BaseAdapter]:
        """Return the adapter for source_name, or None."""
        with self._lock:
            return self._adapters.get(source_name)

    def get_by_source(self, source: KnowledgeSource) -> Optional[BaseAdapter]:
        """Return the adapter for a KnowledgeSource enum value, or None."""
        return self.get(source.value)

    # ── Listing ───────────────────────────────────────────────────────────────

    def list_all(self) -> List[BaseAdapter]:
        """Return all registered adapters sorted by priority."""
        with self._lock:
            return sorted(self._adapters.values(), key=lambda a: a.priority)

    def list_enabled(self) -> List[BaseAdapter]:
        """Return all enabled adapters sorted by priority."""
        with self._lock:
            return sorted(
                (a for a in self._adapters.values() if a.enabled),
                key=lambda a: a.priority,
            )

    def list_for_sources(self, sources: tuple) -> List[BaseAdapter]:
        """
        Return enabled adapters matching the given source names/enums.

        Parameters
        ----------
        sources : tuple of str or KnowledgeSource
        """
        names = {
            s.value if isinstance(s, KnowledgeSource) else str(s)
            for s in sources
        }
        with self._lock:
            return sorted(
                (
                    a for a in self._adapters.values()
                    if a.enabled and a.source_name in names
                ),
                key=lambda a: a.priority,
            )

    def source_names(self) -> List[str]:
        """Return all registered source_name values."""
        with self._lock:
            return list(self._adapters.keys())

    def __len__(self) -> int:
        with self._lock:
            return len(self._adapters)

    def __contains__(self, source_name: str) -> bool:
        with self._lock:
            return source_name in self._adapters

    # ── Capabilities ──────────────────────────────────────────────────────────

    def capabilities(self, source_name: str) -> Optional[Dict[str, Any]]:
        """Return the metadata dict for an adapter, or None."""
        adapter = self.get(source_name)
        return adapter.metadata() if adapter else None

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable registry snapshot for CLI display."""
        with self._lock:
            return {
                "registered": len(self._adapters),
                "enabled":    sum(1 for a in self._adapters.values() if a.enabled),
                "adapters":   {
                    name: adapter.metadata()
                    for name, adapter in sorted(
                        self._adapters.items(),
                        key=lambda kv: kv[1].priority,
                    )
                },
            }


# ── Module-level default registry (shared singleton) ─────────────────────────

global_registry = AdapterRegistry()
