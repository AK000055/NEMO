"""
core/knowledge/adapters/context.py
====================================
ContextAdapter — acquires EvidenceItems from ORBIT's OrbitContextEngine.

Maps session context into the canonical EvidenceItem format.

Data sources used:
    runtime.context_engine.build_planner_context()   — enriched context dict
    runtime.context_engine.get_recent_actions(n=5)   — recent action entries
    runtime.context.get_last_website()               — last visited site
    runtime.context.get_last_app()                   — last opened app
    runtime.context.get_recent_searches()            — recent session searches

Design rules
------------
* Never raises — errors are logged and empty list returned.
* Items produced with state=RAW.
* recency_score is high (0.80+) — context is inherently current.
* No secrets, no provider refs, no LLM calls.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults          import KnowledgeSource
from core.knowledge.package           import EvidenceItem, KnowledgeState
from core.knowledge.request           import KnowledgeRequest

__all__ = ["ContextAdapter"]

_log = logging.getLogger("orbit.knowledge.adapters.context")

_ADAPTER_VERSION = "1.0"


class ContextAdapter(BaseAdapter):
    """
    Acquires EvidenceItems from ORBIT's context engines.

    Tries three context sources in order:
    1. OrbitContextEngine.build_planner_context()  (rich structured dict)
    2. OrbitContextEngine.get_recent_actions()      (action history)
    3. ContextEngine session helpers                (last site/app/searches)
    """

    source_name:        str  = KnowledgeSource.CONTEXT.value
    priority:           int  = 20   # second after memory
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
        Extract evidence from context engines.

        Parameters
        ----------
        goal : str
            Original user goal.
        runtime : ORBITRuntime
            Must have ``context_engine`` and/or ``context`` attributes.

        Returns
        -------
        List[EvidenceItem] with state=RAW.
        Empty list on any error.
        """
        items: List[EvidenceItem] = []
        now = time.time()

        # 1. OrbitContextEngine.build_planner_context()
        ctx_engine = getattr(runtime, "context_engine", None)
        if ctx_engine is not None:
            items.extend(self._from_planner_context(ctx_engine, now))
            items.extend(self._from_recent_actions(ctx_engine, now))

        # 2. Legacy ContextEngine session helpers
        ctx = getattr(runtime, "context", None)
        if ctx is not None:
            items.extend(self._from_session_context(ctx, now))

        _log.debug("[CTX-ADAPTER] Produced %d evidence items", len(items))
        return items

    # ── Internal ─────────────────────────────────────────────────────────────

    def _from_planner_context(
        self,
        ctx_engine: Any,
        now:        float,
    ) -> List[EvidenceItem]:
        """Extract items from build_planner_context() dict."""
        items: List[EvidenceItem] = []
        try:
            ctx_dict: Dict[str, Any] = ctx_engine.build_planner_context()
            if not ctx_dict:
                return items

            for key, value in ctx_dict.items():
                if not value:
                    continue
                content = _flatten_value(key, value)
                if not content:
                    continue
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.CONTEXT,
                    title           = f"Context: {key}",
                    content         = content,
                    citation        = f"OrbitContextEngine/planner_context/{key}",
                    timestamp       = now,
                    confidence      = 0.70,
                    authority_score = 0.65,
                    recency_score   = 0.80,  # context is current
                    state           = KnowledgeState.RAW,
                    metadata        = {"context_key": key},
                ))
        except Exception as exc:
            _log.warning("[CTX-ADAPTER] build_planner_context() failed: %s", exc)
        return items

    def _from_recent_actions(
        self,
        ctx_engine: Any,
        now:        float,
    ) -> List[EvidenceItem]:
        """Extract items from get_recent_actions()."""
        items: List[EvidenceItem] = []
        try:
            recent = ctx_engine.get_recent_actions(5)
            if not recent:
                return items
            for i, action in enumerate(recent):
                if not action:
                    continue
                content = _action_to_string(action)
                if not content:
                    continue
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.CONTEXT,
                    title           = f"Recent action #{i + 1}",
                    content         = content,
                    citation        = "OrbitContextEngine/recent_actions",
                    timestamp       = now,
                    confidence      = 0.65,
                    authority_score = 0.60,
                    recency_score   = max(0.60, 0.90 - i * 0.08),  # most recent = 0.90
                    state           = KnowledgeState.RAW,
                    metadata        = {"action_index": i},
                ))
        except Exception as exc:
            _log.warning("[CTX-ADAPTER] get_recent_actions() failed: %s", exc)
        return items

    def _from_session_context(
        self,
        ctx: Any,
        now: float,
    ) -> List[EvidenceItem]:
        """Extract items from legacy ContextEngine session helpers."""
        items: List[EvidenceItem] = []

        # Last visited website
        try:
            site = ctx.get_last_website()
            if site:
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.CONTEXT,
                    title           = "Last visited website",
                    content         = f"Last website visited in this session: {site}",
                    citation        = "ContextEngine/session/last_website",
                    timestamp       = now,
                    confidence      = 0.75,
                    authority_score = 0.60,
                    recency_score   = 0.85,
                    state           = KnowledgeState.RAW,
                    metadata        = {"session_key": "last_website"},
                ))
        except Exception:
            pass

        # Last opened app
        try:
            app = ctx.get_last_app()
            if app:
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.CONTEXT,
                    title           = "Last opened app",
                    content         = f"Last app opened in this session: {app}",
                    citation        = "ContextEngine/session/last_app",
                    timestamp       = now,
                    confidence      = 0.75,
                    authority_score = 0.60,
                    recency_score   = 0.85,
                    state           = KnowledgeState.RAW,
                    metadata        = {"session_key": "last_app"},
                ))
        except Exception:
            pass

        # Recent session searches
        try:
            searches = ctx.get_recent_searches()
            for i, q in enumerate(searches[:3]):
                if not q:
                    continue
                items.append(EvidenceItem(
                    id              = EvidenceItem.make_id(),
                    source          = KnowledgeSource.CONTEXT,
                    title           = f"Session search: {q[:40]}",
                    content         = f"Recent session search query: {q}",
                    citation        = "ContextEngine/session/recent_searches",
                    timestamp       = now,
                    confidence      = 0.60,
                    authority_score = 0.55,
                    recency_score   = max(0.60, 0.85 - i * 0.10),
                    state           = KnowledgeState.RAW,
                    metadata        = {"session_key": "search", "index": i},
                ))
        except Exception:
            pass

        return items


# ── Helpers ──────────────────────────────────────────────────────────────────

def _flatten_value(key: str, value: Any) -> str:
    """Convert a context dict value to a readable string."""
    if isinstance(value, str):
        return f"{key}: {value}".strip()
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value if v][:5]
        if items:
            return f"{key}: {', '.join(items)}"
        return ""
    if isinstance(value, dict):
        parts = [f"{k}={v}" for k, v in list(value.items())[:5] if v]
        if parts:
            return f"{key}: {'; '.join(parts)}"
        return ""
    if isinstance(value, (int, float, bool)):
        return f"{key}: {value}"
    return ""


def _action_to_string(action: Any) -> str:
    """Convert a recent action object to a readable string."""
    if isinstance(action, str):
        return action
    if isinstance(action, dict):
        parts = []
        for k in ("action", "intent", "text", "summary", "result"):
            v = action.get(k)
            if v:
                parts.append(f"{k}={str(v)[:60]}")
        return "; ".join(parts) if parts else str(action)[:120]
    return str(action)[:120]
