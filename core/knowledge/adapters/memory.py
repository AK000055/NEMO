"""
core/knowledge/adapters/memory.py
==================================
MemoryAdapter — acquires EvidenceItems from ORBIT's MemoryEngine.

Maps MemoryEngine data into the canonical EvidenceItem format.

Data sources used:
    memory.list_memories()       — all stored facts by category
    memory.get_preferences()     — flat preferences dict
    memory.recent_searches(n=5)  — recent search terms
    memory.top_apps(n=5)         — top launched apps
    memory.top_sites(n=5)        — top visited sites

Design rules
------------
* Never raises — errors are logged and an empty list is returned.
* Items are produced with state=RAW; normalization handles the rest.
* No secrets, no provider refs, no LLM calls.
* recency_score is estimated from behavioral data (0.70 for behavior, 0.50 for facts).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults          import KnowledgeSource
from core.knowledge.package           import EvidenceItem, KnowledgeState
from core.knowledge.request           import KnowledgeRequest

__all__ = ["MemoryAdapter"]

_log = logging.getLogger("orbit.knowledge.adapters.memory")

_ADAPTER_VERSION = "1.0"


class MemoryAdapter(BaseAdapter):
    """
    Acquires EvidenceItems from ORBIT's MemoryEngine.

    Usage
    -----
    >>> adapter = MemoryAdapter()
    >>> items = adapter.acquire(goal="my preferences", runtime=runtime)
    """

    source_name:        str  = KnowledgeSource.MEMORY.value
    priority:           int  = 10   # highest priority — always runs first
    supports_parallel:  bool = True
    supports_recency:   bool = True
    supports_citations: bool = False
    version:            str  = _ADAPTER_VERSION

    def acquire(
        self,
        goal:    str,
        runtime: Any,
        request: Optional[KnowledgeRequest] = None,
    ) -> List[EvidenceItem]:
        """
        Extract evidence from the MemoryEngine.

        Parameters
        ----------
        goal : str
            Original user goal (used for relevance hinting).
        runtime : ORBITRuntime
            Must have a ``memory`` attribute (MemoryEngine instance).

        Returns
        -------
        List[EvidenceItem] with state=RAW.
        Empty list on any error.
        """
        memory = getattr(runtime, "memory", None)
        if memory is None:
            _log.debug("[MEM-ADAPTER] No memory attribute on runtime — skipping")
            return []

        items: List[EvidenceItem] = []
        now = time.time()

        # 1. All stored facts (preferences, locations, aliases, custom)
        try:
            all_memories = memory.list_memories()
            for category, facts in all_memories.items():
                if category == "behavior":
                    continue  # handled separately below
                for key, raw_value in facts.items():
                    value = _extract_value(raw_value)
                    if not value:
                        continue
                    items.append(EvidenceItem(
                        id              = EvidenceItem.make_id(),
                        source          = KnowledgeSource.MEMORY,
                        title           = f"Memory [{category}]: {key}",
                        content         = f"{key}: {value}",
                        citation        = f"MemoryEngine/{category}/{key}",
                        timestamp       = now,
                        confidence      = 0.75,
                        authority_score = 0.70,
                        recency_score   = 0.50,
                        state           = KnowledgeState.RAW,
                        metadata        = {"category": category, "key": key},
                    ))
        except Exception as exc:
            _log.warning("[MEM-ADAPTER] list_memories() failed: %s", exc)

        # 2. Preferences (fast flat lookup — may duplicate some from above)
        try:
            prefs = memory.get_preferences()
            for key, value in prefs.items():
                if not value:
                    continue
                # Skip if already covered by list_memories
                if any(
                    i.metadata.get("key") == key and "preference" in i.metadata.get("category", "")
                    for i in items
                ):
                    continue
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.MEMORY,
                    title           = f"Preference: {key}",
                    content         = f"User prefers {key}: {value}",
                    citation        = f"MemoryEngine/preferences/{key}",
                    timestamp       = now,
                    confidence      = 0.80,
                    authority_score = 0.75,
                    recency_score   = 0.55,
                    state           = KnowledgeState.RAW,
                    metadata        = {"category": "preferences", "key": key},
                ))
        except Exception as exc:
            _log.warning("[MEM-ADAPTER] get_preferences() failed: %s", exc)

        # 3. Recent searches (behavioral — high recency)
        try:
            searches = memory.recent_searches(n=5)
            for i, query in enumerate(searches):
                if not query:
                    continue
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.MEMORY,
                    title           = f"Recent search: {query[:40]}",
                    content         = f"User recently searched for: {query}",
                    citation        = f"MemoryEngine/behavior/search",
                    timestamp       = now,
                    confidence      = 0.65,
                    authority_score = 0.60,
                    recency_score   = max(0.50, 0.90 - i * 0.10),  # most recent = 0.90
                    state           = KnowledgeState.RAW,
                    metadata        = {"category": "behavior", "type": "search"},
                ))
        except Exception as exc:
            _log.warning("[MEM-ADAPTER] recent_searches() failed: %s", exc)

        # 4. Top apps (behavioral)
        try:
            top_apps = memory.top_apps(n=5)
            for app, count in top_apps:
                if not app:
                    continue
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.MEMORY,
                    title           = f"Frequently used app: {app}",
                    content         = f"User frequently uses: {app} (launched {count} times)",
                    citation        = f"MemoryEngine/behavior/app/{app}",
                    timestamp       = now,
                    confidence      = 0.70,
                    authority_score = 0.65,
                    recency_score   = 0.70,
                    state           = KnowledgeState.RAW,
                    metadata        = {"category": "behavior", "type": "app", "count": count},
                ))
        except Exception as exc:
            _log.warning("[MEM-ADAPTER] top_apps() failed: %s", exc)

        _log.debug("[MEM-ADAPTER] Produced %d evidence items", len(items))
        return items


def _extract_value(raw: Any) -> str:
    """
    Extract a plain string from a memory record.

    Memory values may be plain strings or dicts (with a 'value' key).
    """
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        return str(raw.get("value", "")).strip()
    return str(raw).strip()
