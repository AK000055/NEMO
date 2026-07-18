"""
core/knowledge/adapters/web.py
================================
WebSearchProvider (abstract interface) and WebAdapter (thin BaseAdapter wrapper).

Phase 10B policy
----------------
* WebSearchProvider is a PURE ABSTRACT interface — no implementation.
* WebAdapter wraps a registered provider but returns [] if none is registered.
* internet_enabled defaults to False — no automatic internet access.
* Concrete providers (DuckDuckGo, SerpAPI, etc.) arrive in Phase 10C.

Design rules
------------
* Never raises — returns [] on any error.
* No hardcoded provider logic in this file.
* No API keys, no credentials, no network requests by default.
* state=RAW on all produced items.
"""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults          import KnowledgeSource
from core.knowledge.package           import EvidenceItem, KnowledgeState
from core.knowledge.request           import KnowledgeRequest

__all__ = ["WebSearchProvider", "WebAdapter"]

_log = logging.getLogger("orbit.knowledge.adapters.web")

_ADAPTER_VERSION = "1.0"


# ══════════════════════════════════════════════════════════════════════════════
# Abstract WebSearchProvider interface
# ══════════════════════════════════════════════════════════════════════════════

class WebSearchProvider(ABC):
    """
    Abstract interface for web search providers (Phase 10C implementations).

    Every concrete provider must implement all three methods.
    No implementation details or network calls belong in this file.

    Expected behaviour
    ------------------
    * search()  — returns a list of result dicts, each with at minimum:
                  ``{"title": str, "url": str, "snippet": str}``
    * fetch()   — returns the plain-text content of a URL (no HTML tags).
    * metadata()— returns a JSON-serialisable info dict (no credentials).
    """

    @abstractmethod
    def search(self, query: str, n: int = 5) -> List[Dict[str, str]]:
        """
        Execute a web search and return up to ``n`` results.

        Returns
        -------
        list of dict, each containing at minimum:
            ``{"title": str, "url": str, "snippet": str}``
        Returns [] on any error.
        """
        ...  # pragma: no cover

    @abstractmethod
    def fetch(self, url: str) -> str:
        """
        Fetch the plain-text content of a URL.

        Returns
        -------
        str — page content as plain text (no HTML).
        Returns "" on any error.
        """
        ...  # pragma: no cover

    @abstractmethod
    def metadata(self) -> Dict[str, Any]:
        """
        Return a JSON-serialisable provider info dict.

        Must NOT include API keys, credentials, or secrets.
        """
        ...  # pragma: no cover


# ══════════════════════════════════════════════════════════════════════════════
# WebAdapter — BaseAdapter wrapping a WebSearchProvider
# ══════════════════════════════════════════════════════════════════════════════

class WebAdapter(BaseAdapter):
    """
    Knowledge adapter that wraps a WebSearchProvider.

    Returns [] if:
    - internet_enabled is False (default)
    - No provider has been registered
    - The provider raises any exception

    Config keys
    -----------
    internet_enabled : bool   — must be True to allow web access (default False)
    max_web_results  : int    — max search results per query (default 5)
    """

    source_name:        str  = KnowledgeSource.WEB.value
    priority:           int  = 50
    supports_parallel:  bool = False   # web is I/O-heavy; don't over-parallelise
    supports_recency:   bool = True
    supports_citations: bool = True
    version:            str  = _ADAPTER_VERSION

    def __init__(
        self,
        config:   Optional[Dict[str, Any]]  = None,
        provider: Optional[WebSearchProvider] = None,
    ) -> None:
        super().__init__(config)
        cfg = config or {}
        self._internet_enabled: bool = bool(cfg.get("internet_enabled", False))
        self._max_results:      int  = int(cfg.get("max_web_results", 5))
        self._provider:         Optional[WebSearchProvider] = provider

        # Disable unless internet explicitly enabled AND a provider supplied
        if not self._internet_enabled or self._provider is None:
            self._enabled = False
            _log.debug(
                "[WEB-ADAPTER] Disabled  internet_enabled=%s  provider=%s",
                self._internet_enabled,
                "none" if self._provider is None else type(self._provider).__name__,
            )

    # ── BaseAdapter contract ──────────────────────────────────────────────────

    def acquire(
        self,
        goal:    str,
        runtime: Any,
        request: Optional[KnowledgeRequest] = None,
    ) -> List[EvidenceItem]:
        """
        Acquire EvidenceItems from web search.

        Returns [] when:
        - internet_enabled is False
        - No provider is registered
        - Provider raises any exception
        """
        if not self._enabled or self._provider is None:
            return []

        self._log_acquire_start(goal)
        t0 = time.perf_counter()
        items: List[EvidenceItem] = []

        try:
            results = self._provider.search(goal, n=self._max_results)
            now = time.time()
            for result in results[:self._max_results]:
                try:
                    item = self._result_to_evidence(result, now)
                    if item:
                        items.append(item)
                except Exception as exc:
                    _log.debug("[WEB-ADAPTER] result conversion failed: %s", exc)
        except Exception as exc:
            self._log_error("provider.search", exc)

        elapsed = (time.perf_counter() - t0) * 1000
        self._log_acquire_done(len(items), elapsed)
        return items

    def health_check(self) -> bool:
        if not self._enabled or self._provider is None:
            return False
        # Lightweight check — just verify provider is registered
        return isinstance(self._provider, WebSearchProvider)

    def metadata(self) -> Dict[str, Any]:
        base = super().metadata()
        base.update({
            "internet_enabled": self._internet_enabled,
            "max_results":      self._max_results,
            "provider":         (
                type(self._provider).__name__
                if self._provider else "none"
            ),
        })
        return base

    def register_provider(self, provider: WebSearchProvider) -> None:
        """
        Register a WebSearchProvider at runtime.

        Called by Phase 10C when a concrete provider is configured.
        """
        if not isinstance(provider, WebSearchProvider):
            raise TypeError(
                f"provider must be a WebSearchProvider, got {type(provider).__name__}"
            )
        self._provider = provider
        if self._internet_enabled:
            self._enabled = True
        _log.info("[WEB-ADAPTER] Provider registered: %s", type(provider).__name__)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _result_to_evidence(
        self,
        result: Dict[str, str],
        now:    float,
    ) -> Optional[EvidenceItem]:
        title   = str(result.get("title",   "Untitled"))[:200]
        url     = str(result.get("url",     ""))[:500]
        snippet = str(result.get("snippet", ""))[:1000]

        if not snippet.strip():
            return None

        content = f"{title}\n{snippet}"
        return EvidenceItem(
            id              = EvidenceItem.make_id(),
            source          = KnowledgeSource.WEB,
            title           = title,
            content         = content,
            citation        = url,
            timestamp       = now,
            confidence      = 0.55,
            authority_score = 0.50,
            recency_score   = 0.75,  # web results are typically recent
            state           = KnowledgeState.RAW,
            metadata        = {
                "adapter_name":        "WebAdapter",
                "acquisition_time_ms": 0.0,
                "source_uri":          url,
                "content_hash":        "",
                "version":             _ADAPTER_VERSION,
            },
        )
