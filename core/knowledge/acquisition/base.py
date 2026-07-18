"""
core/knowledge/acquisition/base.py
====================================
BaseAdapter — abstract contract all Knowledge acquisition adapters must implement.

Design rules
------------
* All adapters inherit BaseAdapter.
* acquire() never raises — returns [] on any error.
* health_check() is lightweight and safe for frequent polling.
* metadata() returns a JSON-serialisable dict with no secrets.
* No LLM, no network (unless the adapter specifically handles it), no planning.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from core.knowledge.defaults import KnowledgeSource
from core.knowledge.package  import EvidenceItem
from core.knowledge.request  import KnowledgeRequest

__all__ = ["BaseAdapter"]

_log = logging.getLogger("orbit.knowledge.acquisition.base")


class BaseAdapter(ABC):
    """
    Abstract base class for all Knowledge Engine acquisition adapters.

    Every adapter registered in the AdapterRegistry must inherit this class
    and implement ``acquire()``.

    Class Attributes
    ----------------
    source_name : str
        The KnowledgeSource value this adapter serves (e.g. ``"memory"``).
    priority : int
        Execution priority — 1 is highest, 100 is lowest.
        Lower-priority adapters run after higher-priority ones in sequential mode.
    supports_parallel : bool
        True if the adapter is safe to run concurrently with others.
    supports_recency : bool
        True if the adapter can produce recency-scored evidence.
    supports_citations : bool
        True if the adapter produces citable references.
    version : str
        Adapter version string — stamped on every EvidenceItem in metadata.
    """

    source_name:        str = ""
    priority:           int = 50
    supports_parallel:  bool = True
    supports_recency:   bool = False
    supports_citations: bool = False
    version:            str = "1.0"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._config: Dict[str, Any] = config or {}
        self._enabled: bool = bool(self._config.get("enabled", True))

    # ── Public API ────────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        """Return True if this adapter is enabled via config."""
        return self._enabled

    @abstractmethod
    def acquire(
        self,
        goal:    str,
        runtime: Any,
        request: Optional[KnowledgeRequest] = None,
    ) -> List[EvidenceItem]:
        """
        Acquire EvidenceItems relevant to ``goal``.

        Parameters
        ----------
        goal : str
            Original user goal text.
        runtime : ORBITRuntime
            Access point for MemoryEngine, ContextEngine, filesystem, etc.
        request : KnowledgeRequest, optional
            Full request context — sub-questions, required sources, flags.

        Returns
        -------
        List[EvidenceItem] with state=RAW.
        Must return [] (not raise) on any error.
        """
        ...  # pragma: no cover

    def health_check(self) -> bool:
        """
        Return True if the adapter is ready to acquire.

        Lightweight — must not perform I/O.  Override for adapters that need
        to verify a runtime dependency (e.g. a search path exists).
        """
        return self._enabled

    def metadata(self) -> Dict[str, Any]:
        """
        Return a JSON-serialisable capability summary for diagnostics.

        Called by ``knowledge_sources`` CLI command.
        Must not include secrets or credentials.
        """
        return {
            "source_name":        self.source_name,
            "priority":           self.priority,
            "enabled":            self._enabled,
            "supports_parallel":  self.supports_parallel,
            "supports_recency":   self.supports_recency,
            "supports_citations": self.supports_citations,
            "version":            self.version,
            "health":             self.health_check(),
        }

    # ── Helpers available to subclasses ──────────────────────────────────────

    def _log_acquire_start(self, goal: str) -> None:
        _log.debug("[%s] acquire() start  goal='%s'", self.__class__.__name__, goal[:60])

    def _log_acquire_done(self, n: int, elapsed_ms: float) -> None:
        _log.debug(
            "[%s] acquire() done  items=%d  %.1fms",
            self.__class__.__name__, n, elapsed_ms,
        )

    def _log_error(self, method: str, exc: Exception) -> None:
        _log.warning("[%s] %s failed: %s", self.__class__.__name__, method, exc)
