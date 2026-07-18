"""
core/knowledge/acquisition/selector.py
=========================================
SourceSelector — deterministic adapter selection from KnowledgeRequest.

Design rules
------------
* No LLM, no randomness.  Same KnowledgeRequest → same AdapterPlan always.
* Selection order: required_sources first, then optional_sources if capacity allows.
* Respects max_sources from request.
* Filters by registry availability and adapter.enabled state.
* Returns an AdapterPlan with an ordered list of adapters to run.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.knowledge.acquisition.base     import BaseAdapter
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.defaults             import KnowledgeSource
from core.knowledge.request              import KnowledgeRequest

__all__ = ["SourceSelector", "AdapterPlan"]

_log = logging.getLogger("orbit.knowledge.acquisition.selector")


# ── AdapterPlan ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class AdapterPlan:
    """
    Immutable acquisition plan produced by SourceSelector.

    Attributes
    ----------
    adapters : tuple[BaseAdapter, ...]
        Adapters to run, sorted by priority (lowest number = first).
    required : tuple[str, ...]
        source_names that were required by the request.
    optional : tuple[str, ...]
        source_names that were included as optional.
    skipped : tuple[str, ...]
        source_names that were requested but unavailable/disabled.
    can_parallelise : bool
        True if all selected adapters support parallel execution.
    """
    adapters:        Tuple[BaseAdapter, ...]
    required:        Tuple[str, ...]
    optional:        Tuple[str, ...]
    skipped:         Tuple[str, ...]
    can_parallelise: bool

    def adapter_names(self) -> List[str]:
        return [a.source_name for a in self.adapters]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "adapters":        self.adapter_names(),
            "required":        list(self.required),
            "optional":        list(self.optional),
            "skipped":         list(self.skipped),
            "can_parallelise": self.can_parallelise,
        }


# ── SourceSelector ────────────────────────────────────────────────────────────

class SourceSelector:
    """
    Deterministic source selection for KnowledgeRequest acquisition.

    Usage
    -----
    >>> selector = SourceSelector(registry)
    >>> plan = selector.select(request)
    >>> plan.adapters   # ordered list of BaseAdapter instances to run
    """

    def __init__(self, registry: AdapterRegistry) -> None:
        self._registry = registry

    def select(
        self,
        request:    KnowledgeRequest,
        overrides:  Optional[Tuple[str, ...]] = None,
    ) -> AdapterPlan:
        """
        Build an AdapterPlan from a KnowledgeRequest.

        Selection algorithm (deterministic)
        ------------------------------------
        1. Convert required_sources and optional_sources to name strings.
        2. If overrides provided, use those as the source list instead.
        3. For each required source: look up in registry, check enabled.
        4. Fill remaining capacity with optional sources (by priority).
        5. Sort final list by adapter.priority (ascending).
        6. Determine can_parallelise.

        Parameters
        ----------
        request : KnowledgeRequest
            The request to plan for.
        overrides : tuple of str, optional
            If given, use exactly these source names (bypass required/optional).
        """
        max_sources = max(1, request.max_sources)
        selected:  List[BaseAdapter] = []
        required_names: List[str] = []
        optional_names: List[str] = []
        skipped_names:  List[str] = []

        if overrides is not None:
            source_names = list(overrides)
        else:
            source_names = [
                (s.value if isinstance(s, KnowledgeSource) else str(s))
                for s in request.required_sources
            ]

        # Step 1 — Required sources
        for name in source_names:
            if len(selected) >= max_sources:
                skipped_names.append(name)
                continue
            adapter = self._registry.get(name)
            if adapter is None:
                _log.debug("[SELECTOR] No adapter registered for '%s' — skip", name)
                skipped_names.append(name)
            elif not adapter.enabled:
                _log.debug("[SELECTOR] Adapter '%s' disabled — skip", name)
                skipped_names.append(name)
            else:
                selected.append(adapter)
                required_names.append(name)

        # Step 2 — Optional sources (fill remaining capacity)
        if overrides is None:
            for src in request.optional_sources:
                if len(selected) >= max_sources:
                    break
                name = src.value if isinstance(src, KnowledgeSource) else str(src)
                if any(a.source_name == name for a in selected):
                    continue  # already included
                adapter = self._registry.get(name)
                if adapter is not None and adapter.enabled:
                    selected.append(adapter)
                    optional_names.append(name)

        # Step 3 — Sort by priority
        selected.sort(key=lambda a: a.priority)

        # Step 4 — Determine parallelisability
        can_parallel = len(selected) > 1 and all(
            a.supports_parallel for a in selected
        )

        plan = AdapterPlan(
            adapters        = tuple(selected),
            required        = tuple(required_names),
            optional        = tuple(optional_names),
            skipped         = tuple(skipped_names),
            can_parallelise = can_parallel,
        )

        _log.debug(
            "[SELECTOR] plan: adapters=%s  skipped=%s  parallel=%s",
            plan.adapter_names(), list(skipped_names), can_parallel,
        )
        return plan
