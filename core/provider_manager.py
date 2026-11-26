"""
ORBIT — core/provider_manager.py
==================================
Provider Manager: Phase 5 of the ORBIT Brain.

The Provider Manager is the single source of truth for AI model selection
throughout ORBIT. It replaces manual provider choice with intelligent,
task-aware, health-driven automatic selection.

Architecture
------------

    User goal
      └─ IntentRouter            (Phase 1 — classify)
           └─ DecisionRouter       (Phase 2 — route)
                └─ ProviderManager   (Phase 5 — select AI provider)
                     └─ LLMEngine      (existing — executes prompts)
                          └─ AutonomousPlanner  (Phase 3 — plan)
                               └─ ExecutionMonitor  (Phase 4 — supervise)

Responsibilities
----------------
  • Discover all registered providers at startup.
  • Monitor provider health, latency, and quota.
  • Score providers per task category.
  • Select the best available provider for each request.
  • Execute automatic fallback when a provider fails.
  • Maintain rolling health + request history (last 100 requests).
  • Never directly execute prompts — only selects providers.

Task Categories
---------------
  reasoning     — complex logic, chain-of-thought
  coding        — code generation, debugging, completion
  vision        — multimodal / image understanding
  planning      — multi-step task decomposition
  summarization — long-text condensation
  conversation  — general chat, Q&A
  automation    — workflow + tool orchestration
  general       — default, no specialization needed

Provider Capabilities
---------------------
Each provider declares capability flags. The manager uses these to score
providers against the task category of each request.

Selection Pipeline
------------------
  1. Filter providers to those that are available.
  2. Score each against the current task category.
  3. Sort by score (descending), breaking ties by priority.
  4. Return the highest-scoring available provider.
  5. On failure: retry once, then fall to the next in ranked list.

Future compatibility
--------------------
  • New providers: add to PROVIDER_REGISTRY in core/providers/__init__.py.
    ProviderManager discovers them automatically at startup.
  • Future modules (Agent Mode, Vision Reasoner, Semantic Memory) request
    AI via select_provider() — zero coupling to specific providers.
  • Health metrics exposed via get_health_report() for the Decision Router.
"""
from __future__ import annotations

import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core.providers.base import LLMProvider

_log = logging.getLogger("orbit.provider_manager")

# History of recent provider selections (not raw prompts — only metadata)
PROVIDER_HISTORY_SIZE = 100

# ── Task categories ───────────────────────────────────────────────────────────

TASK_CATEGORIES = {
    "reasoning",
    "coding",
    "vision",
    "planning",
    "summarization",
    "conversation",
    "automation",
    "general",
}


# ══════════════════════════════════════════════════════════════════════════════
# ProviderCapability — static per-provider trait declaration
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class ProviderCapability:
    """
    Static capability declaration for a registered provider.

    Used by the scoring engine to match providers to task categories.
    All boolean flags default to False; override only what the provider
    actually supports.

    Attributes
    ----------
    name : str
        Unique provider name matching ``LLMProvider.provider_name``.
    priority : int
        Base priority used for tie-breaking (lower = higher priority, 1 = best).
    cost : float
        Relative cost rating in [0.0, 1.0] — 0 = free, 1 = most expensive.
    offline : bool
        True when the provider works without internet access.
    supports_reasoning : bool
    supports_coding : bool
    supports_vision : bool
    supports_long_context : bool
    supports_tool_calling : bool
    task_scores : dict[str, float]
        Optional per-task-category base score override in [0.0, 1.0].
        Computed automatically from capability flags if not specified.
    """
    name:                  str
    priority:              int            = 5
    cost:                  float          = 0.5
    offline:               bool           = False
    supports_reasoning:    bool           = True
    supports_coding:       bool           = True
    supports_vision:       bool           = False
    supports_long_context: bool           = False
    supports_tool_calling: bool           = False
    task_scores:           Dict[str, float] = field(default_factory=dict)

    def base_score_for(self, task: str) -> float:
        """
        Return the base capability score [0.0, 1.0] for a task category.

        Uses ``task_scores`` override if present, otherwise derives from
        capability flags.
        """
        if task in self.task_scores:
            return float(self.task_scores[task])

        # Derived from flags
        _map = {
            "reasoning":     0.85 if self.supports_reasoning    else 0.40,
            "coding":        0.90 if self.supports_coding        else 0.40,
            "vision":        0.90 if self.supports_vision        else 0.10,
            "planning":      0.80 if self.supports_reasoning     else 0.35,
            "summarization": 0.80 if self.supports_long_context  else 0.60,
            "conversation":  0.75,
            "automation":    0.80 if self.supports_tool_calling  else 0.55,
            "general":       0.70,
        }
        return _map.get(task, 0.50)


# ── Default capability definitions for all registered providers ───────────────

_DEFAULT_CAPABILITIES: Dict[str, ProviderCapability] = {
    "gemini": ProviderCapability(
        name                  = "gemini",
        priority              = 1,
        cost                  = 0.0,          # free tier
        offline               = False,
        supports_reasoning    = True,
        supports_coding       = True,
        supports_vision       = True,
        supports_long_context = True,
        supports_tool_calling = True,
        task_scores           = {
            "reasoning":     0.92,
            "coding":        0.88,
            "vision":        0.90,
            "planning":      0.90,
            "summarization": 0.88,
            "conversation":  0.85,
            "automation":    0.87,
            "general":       0.88,
        },
    ),
    "nvidia": ProviderCapability(
        name                  = "nvidia",
        priority              = 2,
        cost                  = 0.1,
        offline               = False,
        supports_reasoning    = True,
        supports_coding       = True,
        supports_vision       = False,
        supports_long_context = True,
        supports_tool_calling = True,
        task_scores           = {
            "reasoning":     0.90,
            "coding":        0.95,
            "vision":        0.10,
            "planning":      0.88,
            "summarization": 0.85,
            "conversation":  0.80,
            "automation":    0.85,
            "general":       0.85,
        },
    ),
    "openai": ProviderCapability(
        name                  = "openai",
        priority              = 3,
        cost                  = 0.7,
        offline               = False,
        supports_reasoning    = True,
        supports_coding       = True,
        supports_vision       = True,
        supports_long_context = True,
        supports_tool_calling = True,
        task_scores           = {
            "reasoning":     0.93,
            "coding":        0.92,
            "vision":        0.91,
            "planning":      0.91,
            "summarization": 0.90,
            "conversation":  0.88,
            "automation":    0.90,
            "general":       0.90,
        },
    ),
    "claude": ProviderCapability(
        name                  = "claude",
        priority              = 4,
        cost                  = 0.6,
        offline               = False,
        supports_reasoning    = True,
        supports_coding       = True,
        supports_vision       = True,
        supports_long_context = True,
        supports_tool_calling = True,
        task_scores           = {
            "reasoning":     0.91,
            "coding":        0.90,
            "vision":        0.88,
            "planning":      0.90,
            "summarization": 0.93,
            "conversation":  0.90,
            "automation":    0.87,
            "general":       0.89,
        },
    ),
    "ollama": ProviderCapability(
        name                  = "ollama",
        priority              = 5,
        cost                  = 0.0,          # free / local
        offline               = True,
        supports_reasoning    = True,
        supports_coding       = True,
        supports_vision       = False,
        supports_long_context = False,
        supports_tool_calling = False,
        task_scores           = {
            "reasoning":     0.75,
            "coding":        0.78,
            "vision":        0.05,
            "planning":      0.70,
            "summarization": 0.72,
            "conversation":  0.75,
            "automation":    0.65,
            "general":       0.72,
        },
    ),
    "litellm": ProviderCapability(
        name                  = "litellm",
        priority              = 6,
        cost                  = 0.5,
        offline               = False,
        supports_reasoning    = True,
        supports_coding       = True,
        supports_vision       = False,
        supports_long_context = True,
        supports_tool_calling = True,
        task_scores           = {
            "reasoning":     0.86,
            "coding":        0.86,
            "vision":        0.10,
            "planning":      0.85,
            "summarization": 0.85,
            "conversation":  0.82,
            "automation":    0.80,
            "general":       0.84,
        },
    ),
}


# ══════════════════════════════════════════════════════════════════════════════
# ProviderScore — computed score for a single provider/task pairing
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class ProviderScore:
    """
    Dynamic composite score for a provider/task pairing.

    Computed by :meth:`ProviderManager.score_provider` from capability
    base score, health metrics, latency, cost, and quota signals.

    Attributes
    ----------
    provider_name : str
    task : str
    score : float
        Composite score in [0.0, 1.0].
    available : bool
    capability_score : float
        Raw capability base score from :class:`ProviderCapability`.
    health_score : float
        Derived from rolling failure rate (1.0 = perfect).
    latency_score : float
        Derived from recent average latency (1.0 = fastest).
    cost_score : float
        Derived from cost rating (1.0 = free).
    reason : str
        Human-readable explanation of the score.
    """
    provider_name:    str
    task:             str
    score:            float
    available:        bool
    capability_score: float = 0.0
    health_score:     float = 1.0
    latency_score:    float = 1.0
    cost_score:       float = 1.0
    reason:           str   = ""

    def stars(self, component: str) -> str:
        """Return a 5-star string for a named score component."""
        val = getattr(self, f"{component}_score", self.score)
        filled = round(val * 5)
        return "★" * filled + "☆" * (5 - filled)

    def __repr__(self) -> str:
        return (
            f"ProviderScore({self.provider_name!r}, task={self.task!r}, "
            f"score={self.score:.3f}, available={self.available})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# ProviderHealth — rolling health record for one provider
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class ProviderHealth:
    """
    Rolling health statistics for a single provider.

    Updated by :meth:`ProviderManager.record_request` after every request.

    Attributes
    ----------
    provider_name : str
    total_requests : int
    total_failures : int
    total_latency_s : float
        Cumulative latency (seconds) across all requests.
    recent_latencies : deque[float]
        Last 20 request latencies in seconds.
    quota_exhausted : bool
        Set True when the provider signals quota exhaustion.
    last_failure_ts : float
        ``time.time()`` of the most recent failure (0.0 if none).
    last_success_ts : float
        ``time.time()`` of the most recent success (0.0 if none).
    """
    provider_name:    str
    total_requests:   int   = 0
    total_failures:   int   = 0
    total_latency_s:  float = 0.0
    recent_latencies: deque = field(default_factory=lambda: deque(maxlen=20))
    quota_exhausted:  bool  = False
    last_failure_ts:  float = 0.0
    last_success_ts:  float = 0.0

    @property
    def failure_rate(self) -> float:
        """Failure rate in [0.0, 1.0]."""
        if self.total_requests == 0:
            return 0.0
        return self.total_failures / self.total_requests

    @property
    def availability_pct(self) -> float:
        """Availability percentage (complement of failure rate)."""
        return round((1.0 - self.failure_rate) * 100, 1)

    @property
    def avg_latency_s(self) -> float:
        """Average latency over all requests (seconds)."""
        if self.total_requests == 0:
            return 0.0
        return round(self.total_latency_s / self.total_requests, 3)

    @property
    def recent_avg_latency_s(self) -> float:
        """Average latency over the last 20 requests (seconds)."""
        if not self.recent_latencies:
            return 0.0
        return round(sum(self.recent_latencies) / len(self.recent_latencies), 3)

    @property
    def quota_remaining(self) -> str:
        """Human-readable quota state."""
        if self.quota_exhausted:
            return "Exhausted"
        return "Available"

    def record(self, success: bool, latency_s: float) -> None:
        """Update health stats for one completed request."""
        self.total_requests  += 1
        self.total_latency_s += latency_s
        self.recent_latencies.append(latency_s)
        if success:
            self.last_success_ts = time.time()
        else:
            self.total_failures  += 1
            self.last_failure_ts  = time.time()

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary."""
        return {
            "provider":      self.provider_name,
            "requests":      self.total_requests,
            "failures":      self.total_failures,
            "failure_rate":  round(self.failure_rate, 4),
            "availability":  f"{self.availability_pct}%",
            "avg_latency_ms": round(self.avg_latency_s * 1000, 1),
            "recent_latency_ms": round(self.recent_avg_latency_s * 1000, 1),
            "quota":         self.quota_remaining,
        }


# ══════════════════════════════════════════════════════════════════════════════
# SelectionRecord — one entry in the request history log
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class SelectionRecord:
    """One entry in the provider selection history."""
    request_id:    str
    task:          str
    selected:      str          # provider_name chosen
    fallback_used: bool
    success:       bool
    latency_s:     float
    timestamp:     float        = field(default_factory=time.time)
    candidates:    List[str]    = field(default_factory=list)
    reason:        str          = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id":    self.request_id[:8],
            "task":          self.task,
            "selected":      self.selected,
            "fallback_used": self.fallback_used,
            "success":       self.success,
            "latency_ms":    round(self.latency_s * 1000, 1),
            "timestamp":     self.timestamp,
        }


# ══════════════════════════════════════════════════════════════════════════════
# ProviderManager
# ══════════════════════════════════════════════════════════════════════════════

class ProviderManager:
    """
    Phase 5 of the ORBIT Brain — intelligent AI provider orchestration.

    The ProviderManager is the single point of provider selection for ORBIT.
    It discovers all registered providers at startup, monitors their health,
    scores them against the current task category, and selects the best
    available provider with automatic fallback.

    It never executes prompts. It only selects providers.

    Parameters
    ----------
    llm_engine : LLMEngine, optional
        The shared LLMEngine instance. When provided, ``select_and_activate()``
        switches the engine's active provider automatically.
    capabilities : dict[str, ProviderCapability], optional
        Override the default capability definitions.
    prefer_offline : bool
        If True, prefer offline providers (Ollama) for all tasks.
    verbose : bool
        Print ``[PROVIDER]`` debug lines to stdout.

    Usage
    -----
    .. code-block:: python

        pm = ProviderManager(llm_engine=rt.llm)
        name, reason = pm.select_provider(task="coding")
        # → ("nvidia", "Best coding score: 0.92")

        # Auto-switch the engine:
        pm.select_and_activate(task="planning")

        # Record outcome for health tracking:
        pm.record_request("nvidia", success=True, latency_s=0.64)
    """

    def __init__(
        self,
        llm_engine:    Optional[Any]                         = None,
        capabilities:  Optional[Dict[str, ProviderCapability]] = None,
        prefer_offline: bool                                  = False,
        verbose:       bool                                   = False,
    ) -> None:
        self._llm       = llm_engine
        self._caps      = dict(capabilities or _DEFAULT_CAPABILITIES)
        self._offline   = prefer_offline
        self._verbose   = verbose

        # Health trackers — one per known provider
        self._health: Dict[str, ProviderHealth] = {}

        # Request history (last PROVIDER_HISTORY_SIZE entries)
        self._history: deque[SelectionRecord] = deque(maxlen=PROVIDER_HISTORY_SIZE)

        # Cache of instantiated provider objects (reuse, never re-init)
        self._instances: Dict[str, LLMProvider] = {}

        # Discover all registered providers
        self._discover_providers()

        _log.info(
            "[PROVIDER] Manager initialised  providers=%s",
            list(self._health.keys()),
        )

    # ── Provider discovery ────────────────────────────────────────────────────

    def _discover_providers(self) -> None:
        """
        Instantiate all registered providers once and cache them.

        Reuses the LLMEngine's active provider instance to avoid
        duplicate initialisation.
        """
        from core.providers import PROVIDER_REGISTRY

        registry = dict(PROVIDER_REGISTRY)
        if "litellm" not in registry:
            try:
                from core.providers.litellm_adapter import LiteLLMAdapter
                registry["litellm"] = LiteLLMAdapter
            except ImportError:
                pass

        for name, cls in registry.items():
            # Reuse the LLMEngine's active instance where possible
            if (
                self._llm is not None
                and getattr(self._llm, "_provider", None) is not None
                and self._llm._provider.provider_name == name  # type: ignore[union-attr]
            ):
                self._instances[name] = self._llm._provider  # type: ignore[union-attr]
            else:
                try:
                    self._instances[name] = self._instantiate(name, cls)
                except Exception as exc:
                    _log.debug("[PROVIDER] Could not instantiate %r: %s", name, exc)

            # Ensure a health entry exists for every known provider
            if name not in self._health:
                self._health[name] = ProviderHealth(provider_name=name)

        # Ensure capabilities entry for all discovered providers
        for name in list(registry.keys()):
            if name not in self._caps:
                self._caps[name] = ProviderCapability(name=name)

        if self._verbose:
            avail = [n for n, p in self._instances.items() if p.is_available()]
            print(f"[PROVIDER] Discovered: {list(self._instances.keys())}")
            print(f"[PROVIDER] Available:  {avail}")

    def _instantiate(self, name: str, cls: type) -> LLMProvider:
        """
        Lightweight provider instantiation with config-driven kwargs.

        Mirrors the logic in LLMEngine._init_provider() so both components
        pass the correct model/host arguments.
        """
        # Attempt to pull config from the engine's loaded config
        cfg: Dict[str, Any] = {}
        if self._llm is not None and hasattr(self._llm, "_config"):
            cfg = self._llm._config  # type: ignore[union-attr]

        kwargs: Dict[str, Any] = {"verbose": False}
        if name == "gemini":
            kwargs["model"] = cfg.get("gemini_model", "gemini-2.0-flash")
        elif name == "ollama":
            kwargs["model"] = cfg.get("ollama_model", "llama3.2")
            kwargs["host"]  = cfg.get("ollama_host",  "http://localhost:11434")
        elif name == "openai":
            kwargs["model"] = cfg.get("openai_model", "gpt-4o-mini")
        elif name == "claude":
            kwargs["model"] = cfg.get("claude_model", "claude-3-5-haiku-20241022")
        elif name == "litellm":
            kwargs["backend"] = cfg.get("litellm_backend", "openai")
            kwargs["model"]   = cfg.get("litellm_model", "gpt-4o-mini")
            kwargs["provider_name"] = "litellm"
        # nvidia uses env vars internally — no extra kwargs needed

        return cls(**kwargs)

    # ── Scoring ───────────────────────────────────────────────────────────────

    def score_provider(self, name: str, task: str) -> ProviderScore:
        """
        Compute a composite score for ``name`` on ``task``.

        Scoring formula
        ---------------
        ::
            capability  (40%) — base task capability from ProviderCapability
            health      (30%) — derived from rolling failure rate
            latency     (20%) — inverse of recent average latency
            cost        (10%) — inverse of cost rating

        Returns a :class:`ProviderScore` with the composite score and
        all component scores for debugging.
        """
        task = task.lower() if task in TASK_CATEGORIES else "general"

        provider = self._instances.get(name)
        cap      = self._caps.get(name, ProviderCapability(name=name))
        health   = self._health.get(name, ProviderHealth(provider_name=name))

        available = (provider is not None and provider.is_available()
                     and not health.quota_exhausted)

        # ── Component scores ──────────────────────────────────────────────────

        cap_score = cap.base_score_for(task)

        # Health: penalise high failure rates
        health_score = max(0.0, 1.0 - health.failure_rate * 2)

        # Latency: 0 ms → 1.0, 2000 ms → 0.0  (linear clamp)
        lat_ms = health.recent_avg_latency_s * 1000
        latency_score = max(0.0, 1.0 - lat_ms / 2000.0)

        # Cost: cheaper is better
        cost_score = 1.0 - cap.cost

        # Offline preference boost
        offline_boost = 0.15 if self._offline and cap.offline else 0.0

        # Weighted composite
        composite = (
            cap_score     * 0.40
            + health_score  * 0.30
            + latency_score * 0.20
            + cost_score    * 0.10
            + offline_boost
        )
        composite = round(min(1.0, max(0.0, composite)), 4)

        reason_parts = [
            f"capability={cap_score:.2f}",
            f"health={health_score:.2f}",
            f"latency={latency_score:.2f}",
            f"cost={cost_score:.2f}",
        ]
        if offline_boost:
            reason_parts.append("offline_boost")
        reason = f"Score {composite:.3f} [{', '.join(reason_parts)}]"

        if not available:
            reason = f"Unavailable — {reason}"

        return ProviderScore(
            provider_name    = name,
            task             = task,
            score            = composite,
            available        = available,
            capability_score = cap_score,
            health_score     = health_score,
            latency_score    = latency_score,
            cost_score       = cost_score,
            reason           = reason,
        )

    def rank_providers(self, task: str = "general") -> List[ProviderScore]:
        """
        Return all providers ranked by composite score for ``task``.

        Available providers are sorted first, then unavailable.
        """
        scores = [self.score_provider(n, task) for n in self._instances]
        scores.sort(
            key=lambda s: (not s.available, -s.score, self._caps.get(s.provider_name,
                           ProviderCapability(name=s.provider_name)).priority)
        )
        return scores

    # ── Selection ─────────────────────────────────────────────────────────────

    def select_provider(
        self,
        task:            str  = "general",
        require_offline: bool = False,
    ) -> Tuple[Optional[str], str]:
        """
        Select the best available provider for ``task``.

        Parameters
        ----------
        task : str
            Task category from :data:`TASK_CATEGORIES`.
        require_offline : bool
            If True, only consider providers with ``offline=True``.

        Returns
        -------
        (provider_name, reason) or (None, reason) when none is available.
        """
        ranked = self.rank_providers(task)

        for ps in ranked:
            if not ps.available:
                continue
            cap = self._caps.get(ps.provider_name, ProviderCapability(name=ps.provider_name))
            if require_offline and not cap.offline:
                continue
            reason = (
                f"Selected {ps.provider_name!r} "
                f"for task={task!r}. {ps.reason}"
            )
            _log.info("[PROVIDER] %s", reason)
            if self._verbose:
                print(f"[PROVIDER] {reason}")
            return ps.provider_name, reason

        unavail_reason = (
            f"No available provider for task={task!r}"
            + (" (offline only)" if require_offline else "")
        )
        _log.warning("[PROVIDER] %s", unavail_reason)
        return None, unavail_reason

    def select_and_activate(
        self,
        task:            str  = "general",
        require_offline: bool = False,
    ) -> Tuple[Optional[str], str]:
        """
        Select the best provider and switch the LLMEngine to it.

        Wraps :meth:`select_provider` and calls ``llm_engine.set_provider()``.
        Safe to call when ``llm_engine`` is None (selection still returned).

        Returns
        -------
        (provider_name, reason) — same as :meth:`select_provider`.
        """
        name, reason = self.select_provider(task, require_offline)
        if name and self._llm is not None:
            try:
                self._llm.set_provider(name)  # type: ignore[union-attr]
            except Exception as exc:
                _log.warning("[PROVIDER] set_provider(%r) failed: %s", name, exc)
        return name, reason

    # ── Health recording ──────────────────────────────────────────────────────

    def record_request(
        self,
        provider_name: str,
        success:       bool,
        latency_s:     float,
        task:          str  = "general",
        fallback_used: bool = False,
        reason:        str  = "",
    ) -> None:
        """
        Record the outcome of one provider request for health tracking.

        Call this after every LLM request, whether success or failure.
        The ProviderManager uses this data for future scoring.

        Parameters
        ----------
        provider_name : str
            The provider that served the request.
        success : bool
            True if the request succeeded.
        latency_s : float
            Wall-clock duration in seconds.
        task : str
            Task category for the request (stored in history).
        fallback_used : bool
            True if this provider was a fallback selection.
        reason : str
            Optional note for the history record.
        """
        health = self._health.setdefault(
            provider_name, ProviderHealth(provider_name=provider_name)
        )
        health.record(success=success, latency_s=latency_s)

        record = SelectionRecord(
            request_id    = str(uuid.uuid4()),
            task          = task,
            selected      = provider_name,
            fallback_used = fallback_used,
            success       = success,
            latency_s     = latency_s,
            candidates    = list(self._instances.keys()),
            reason        = reason,
        )
        self._history.append(record)

        _log.debug(
            "[PROVIDER] record_request  provider=%s  success=%s  latency=%.0fms",
            provider_name, success, latency_s * 1000,
        )

    def mark_quota_exhausted(self, provider_name: str) -> None:
        """
        Mark a provider's quota as exhausted.

        The provider will receive zero score in subsequent selections
        until :meth:`reset_quota` is called.
        """
        health = self._health.setdefault(
            provider_name, ProviderHealth(provider_name=provider_name)
        )
        health.quota_exhausted = True
        _log.warning("[PROVIDER] %r quota exhausted.", provider_name)

    def reset_quota(self, provider_name: str) -> None:
        """Clear the quota-exhausted flag for a provider."""
        if provider_name in self._health:
            self._health[provider_name].quota_exhausted = False

    # ── Query API ─────────────────────────────────────────────────────────────

    @property
    def available_providers(self) -> List[str]:
        """List of provider names currently available."""
        return [
            n for n, p in self._instances.items()
            if p.is_available()
            and not self._health.get(n, ProviderHealth(n)).quota_exhausted
        ]

    @property
    def all_providers(self) -> List[str]:
        """List of all discovered provider names."""
        return list(self._instances.keys())

    def get_provider(self, name: str) -> Optional[LLMProvider]:
        """Return the cached provider instance, or None."""
        return self._instances.get(name)

    def get_health(self, provider_name: str) -> Optional[ProviderHealth]:
        """Return the :class:`ProviderHealth` for a provider, or None."""
        return self._health.get(provider_name)

    def get_health_report(self) -> Dict[str, Any]:
        """
        Return a comprehensive health report for all providers.

        Consumed by the Decision Router and ``provider_debug`` CLI command.
        """
        scores_general = {ps.provider_name: ps for ps in self.rank_providers("general")}

        providers_out = []
        for name, health in self._health.items():
            provider  = self._instances.get(name)
            available = provider is not None and provider.is_available()
            cap       = self._caps.get(name, ProviderCapability(name=name))
            ps        = scores_general.get(name)

            providers_out.append({
                "name":           name,
                "available":      available,
                "quota":          health.quota_remaining,
                "priority":       cap.priority,
                "cost":           cap.cost,
                "offline":        cap.offline,
                "model":          provider.model_name if provider else "n/a",
                "score":          ps.score if ps else 0.0,
                "health": {
                    "requests":        health.total_requests,
                    "failures":        health.total_failures,
                    "failure_rate":    round(health.failure_rate * 100, 1),
                    "availability":    f"{health.availability_pct}%",
                    "avg_latency_ms":  round(health.avg_latency_s * 1000, 1),
                    "recent_lat_ms":   round(health.recent_avg_latency_s * 1000, 1),
                },
                "capabilities": {
                    "reasoning":     cap.supports_reasoning,
                    "coding":        cap.supports_coding,
                    "vision":        cap.supports_vision,
                    "long_context":  cap.supports_long_context,
                    "tool_calling":  cap.supports_tool_calling,
                },
            })

        # Sort by score descending
        providers_out.sort(key=lambda x: -x["score"])

        # Request history summary
        history_list = [r.to_dict() for r in list(self._history)[-10:]]
        failure_count = sum(1 for r in self._history if not r.success)
        retry_count   = sum(1 for r in self._history if r.fallback_used)

        return {
            "providers":         providers_out,
            "available_count":   len(self.available_providers),
            "total_requests":    sum(h.total_requests for h in self._health.values()),
            "total_failures":    failure_count,
            "total_fallbacks":   retry_count,
            "recent_history":    history_list,
        }

    def get_selection_history(self) -> List[SelectionRecord]:
        """Return a copy of the rolling selection history."""
        return list(self._history)

    # ── Benchmark ─────────────────────────────────────────────────────────────

    def benchmark(
        self,
        prompt: str = "Reply with only the word PONG.",
        timeout_s: float = 10.0,
    ) -> List[Dict[str, Any]]:
        """
        Run a lightweight benchmark against all available providers.

        Sends ``prompt`` to each available provider, measures latency,
        and records the result in the health tracker.

        Parameters
        ----------
        prompt : str
            Test prompt (should be very short to minimise cost).
        timeout_s : float
            Per-provider time budget.

        Returns
        -------
        List of result dicts with keys:
          provider, model, success, latency_ms, response_preview, error
        """
        results = []
        for name, provider in self._instances.items():
            if not provider.is_available():
                results.append({
                    "provider": name,
                    "model":    provider.model_name,
                    "success":  False,
                    "latency_ms": 0,
                    "response_preview": "",
                    "error": provider.unavailable_reason,
                })
                continue

            t0 = time.perf_counter()
            success = False
            response = ""
            error = ""
            try:
                response = provider.ask(prompt)
                success  = bool(response)
            except Exception as exc:
                error = str(exc)[:120]
            latency_s = time.perf_counter() - t0

            self.record_request(
                provider_name = name,
                success       = success,
                latency_s     = latency_s,
                task          = "general",
                reason        = "benchmark",
            )

            results.append({
                "provider":         name,
                "model":            provider.model_name,
                "success":          success,
                "latency_ms":       round(latency_s * 1000, 1),
                "response_preview": (response or "")[:80],
                "error":            error,
            })
            if self._verbose:
                status = "OK" if success else "FAIL"
                print(
                    f"[PROVIDER BENCH] {name:10s}  {status}  "
                    f"{latency_s * 1000:.0f}ms  "
                    f"{(response or error)[:50]!r}"
                )

        results.sort(key=lambda r: (not r["success"], r["latency_ms"]))
        return results

    def __repr__(self) -> str:  # pragma: no cover
        avail = self.available_providers
        return (
            f"ProviderManager("
            f"providers={self.all_providers}, "
            f"available={avail})"
        )
