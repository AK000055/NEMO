"""
core/skills/base.py
===================
Abstract base class and data types for the ORBIT Skill System.

Architectural refinements applied (Phase 7):
  1. SkillContext  — typed context replaces Dict[str, Any]
  2. SkillCapability — semantic capability declarations
  3. SkillPriorityGroup — logical group-based selection ordering
  4. Lifecycle hooks — initialize(), shutdown(), reload()
  5. No skill-to-skill deps  (enforced by this docstring + rule below)
  6. Future-proof extensibility — new skills require only a new class

Skill isolation rule
--------------------
A Skill MUST NEVER import or call another Skill directly.
If a capability from another domain is required, route through
context.runtime or the future internal service layer.
This keeps every Skill independently testable.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from core.development.work_scope import WorkScope
    from core.development.live_auth_handle import LiveAuthHandle


# ══════════════════════════════════════════════════════════════════════════════
# SkillCapability
# ══════════════════════════════════════════════════════════════════════════════

class SkillCapability(str, Enum):
    """
    Semantic capability declarations for skills (Refinement 2).

    Future Agent Mode reasons about capabilities::

        "I need a FILESYSTEM capability" -> finds FileSystemSkill
        "I need a BROWSER capability"    -> finds BrowserSkill

    Intent matching remains the primary routing filter.
    Capabilities form the semantic layer used for capability-based queries.
    """
    FILESYSTEM    = "filesystem"
    BROWSER       = "browser"
    VISION        = "vision"
    MEMORY        = "memory"
    NETWORK       = "network"
    SYSTEM        = "system"
    CODING        = "coding"
    CALENDAR      = "calendar"
    COMMUNICATION = "communication"
    MEDIA         = "media"
    AUTOMATION    = "automation"


# ══════════════════════════════════════════════════════════════════════════════
# SkillPriorityGroup
# ══════════════════════════════════════════════════════════════════════════════

class SkillPriorityGroup(int, Enum):
    """
    Logical priority groups for skill selection (Refinement 3).

    Selection order (highest first):
      CORE (1000)        — Fundamental skills (reserved for ORBIT internals)
      SYSTEM (800)       — OS / platform-level skills
      BUILTIN (600)      — Shipped built-in skills
      PLUGIN (400)       — Third-party plugin skills
      EXPERIMENTAL (200) — Preview / experimental skills

    A PLUGIN skill can NEVER outscore a BUILTIN skill regardless of how high
    its ``priority`` integer is.  Within the same group, the standard
    priority × confidence × health_bonus formula applies.
    """
    CORE         = 1000
    SYSTEM       = 800
    BUILTIN      = 600
    PLUGIN       = 400
    EXPERIMENTAL = 200


# ══════════════════════════════════════════════════════════════════════════════
# SkillContext
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class SkillContext:
    """
    Typed context object passed to Skill.execute() (Refinement 1).

    Replaces the untyped ``Dict[str, Any]`` parameter.
    Adding new services in v2 requires only a new field here —
    existing skills that ignore the field remain unchanged.

    Parameters
    ----------
    runtime : Any
        ORBITRuntime instance.  Skills call ``context.runtime.run(text)``
        for v1 delegation.  May be None in tests.
    memory : Any, optional
        MemoryEngine instance for direct memory queries.
    execution_monitor : Any, optional
        ExecutionMonitor for step-level tracking.
    provider_manager : Any, optional
        ProviderManager for LLM provider queries.
    logger : logging.Logger, optional
        Pre-configured logger.  Skills create their own if None.
    metrics : Any, optional
        AgentMetrics instance for goal/step-level metric updates.
    configuration : dict
        Arbitrary configuration (API keys, paths, timeouts) from ORBIT.
    cancellation_token : Any, optional
        Phase 26A cooperative cancellation token.
    emergency_stop : Any, optional
        Phase 26I shared EmergencyStop latch instance.
    confirmation_store : Any, optional
        Phase 27A shared DurableConfirmationStore instance.
    audit_log : Any, optional
        Phase 27A persistent hash-chained AuditLog or UIAAuditLogger instance.
    """
    runtime:            Any
    memory:             Optional[Any]   = None
    execution_monitor:  Optional[Any]   = None
    provider_manager:   Optional[Any]   = None
    logger:             Optional[Any]   = None
    metrics:            Optional[Any]   = None
    configuration:      Dict[str, Any]  = field(default_factory=dict)
    # DEV-1: optional development task scope (None = no dev scope active)
    work_scope:         "Optional[WorkScope]" = None
    # DEV-1.4: live authorization handle (None = no dev authorization active)
    live_auth_handle:   "Optional[LiveAuthHandle]" = None
    # Phase 26A: cooperative cancellation token
    cancellation_token: Optional[Any] = None
    # Phase 26I: shared EmergencyStop latch
    emergency_stop:     Optional[Any] = None
    # Phase 27A: shared DurableConfirmationStore & persistent AuditLog
    confirmation_store: Optional[Any] = None
    audit_log:          Optional[Any] = None


# ══════════════════════════════════════════════════════════════════════════════
# SkillRequest
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class SkillRequest:
    """
    Normalised view of one user request passed to every Skill method.

    Built by AgentController from AgentRequest + IntentResult after intent
    classification and decision routing have completed.

    Attributes
    ----------
    text : str
        Resolved (context-expanded) user text.
    intent : str
        Classified intent string (e.g. ``"browser.search"``).
    confidence : float
        Intent classification confidence [0.0, 1.0].
    metadata : dict
        AgentRequest.metadata plus controller annotations (entities, engine …).
    action : str, optional
        Structured action name (e.g. ``"create_folder"``, ``"google_search"``).
    action_args : dict, optional
        Structured action arguments for native dispatch (None = legacy path).
    cancellation_token : Any, optional
        Phase 26A cooperative cancellation token.
    """
    text:               str
    intent:             str
    confidence:         float
    metadata:           Dict[str, Any]           = field(default_factory=dict)
    action:             Optional[str]            = None
    action_args:        Optional[Dict[str, Any]] = None
    cancellation_token: Optional[Any]            = None

    def __post_init__(self) -> None:
        if self.action is None and "action" in self.metadata:
            self.action = str(self.metadata["action"])
        if self.action_args is None:
            if "action_args" in self.metadata and isinstance(self.metadata["action_args"], dict):
                self.action_args = self.metadata["action_args"]
            elif "args" in self.metadata and isinstance(self.metadata["args"], dict):
                self.action_args = self.metadata["args"]
            elif "parameters" in self.metadata and isinstance(self.metadata["parameters"], dict):
                self.action_args = self.metadata["parameters"]
        if self.cancellation_token is None and "cancellation_token" in self.metadata:
            self.cancellation_token = self.metadata["cancellation_token"]

    @property
    def entities(self) -> List[str]:
        """Intent entities extracted by IntentRouter (may be empty)."""
        return self.metadata.get("entities", [])

    @property
    def engine(self) -> str:
        """Decision Router engine label (e.g. ``"browser"``).  May be ``""``."""
        return self.metadata.get("engine", "")

    def __repr__(self) -> str:
        return (
            f"SkillRequest(intent={self.intent!r}, "
            f"conf={self.confidence:.2f}, text={self.text[:50]!r})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# SkillResponse
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class SkillResponse:
    """
    Result returned by Skill.execute().

    Compatible with the engine-result dict shape expected by
    AgentController Stage 11 and ``_print_result()`` in main.py.

    Attributes
    ----------
    success : bool
    message : str
        Human-readable summary.
    data : dict
        Skill-specific payload (file list, OCR text, search results …).
    skill_name : str
        Name of the skill that produced this response.
    latency_s : float
        Wall-clock seconds spent inside execute().
    """
    success:    bool
    message:    str
    data:       Dict[str, Any] = field(default_factory=dict)
    skill_name: str            = ""
    latency_s:  float          = 0.0

    def to_engine_result(self) -> Dict[str, Any]:
        """
        Return an engine-result dict compatible with the existing pipeline.

        Keys match what TaskAutomationEngine.run() returns so that
        AgentController Stage 11 and _print_result() work unchanged.
        """
        base = {
            "status":        "success" if self.success else "error",
            "message":       self.message,
            "steps_passed":  1 if self.success else 0,
            "steps_failed":  0 if self.success else 1,
            "steps_skipped": 0,
            "elapsed_s":     round(self.latency_s, 4),
            "parse_ms":      0,
            "skill":         self.skill_name,
        }
        # Merge skill data (without overwriting reserved keys)
        for k, v in self.data.items():
            if k not in base:
                base[k] = v
        return base

    def __bool__(self) -> bool:
        return self.success

    def __repr__(self) -> str:
        return (
            f"SkillResponse(skill={self.skill_name!r}, "
            f"success={self.success}, latency={self.latency_s:.3f}s)"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Skill base class
# ══════════════════════════════════════════════════════════════════════════════

class Skill(ABC):
    """
    Abstract base class for all ORBIT skills.

    Class-level attributes (override in subclass)
    ---------------------------------------------
    name : str
        Unique identifier used for registration (e.g. ``"browser"``).
    description : str
        One-sentence description shown in ``skill_info``.
    version : str
        Semantic version (e.g. ``"1.0.0"``).
    priority : int
        Intra-group priority.  Higher wins within the same group.
        Default: 50.
    priority_group : SkillPriorityGroup
        Logical group (CORE > SYSTEM > BUILTIN > PLUGIN > EXPERIMENTAL).
        Built-in skills use BUILTIN.  Plugin authors use PLUGIN.
    supported_intents : list[str]
        Intent strings handled.  Glob suffix ``"browser.*"`` matches
        ``"browser.search"``, ``"browser.open"``, etc.
    capabilities : frozenset[SkillCapability]
        Semantic capability declarations used by future Agent Mode for
        capability-based routing (Refinement 2).

    Lifecycle hooks (Refinement 4)
    --------------------------------
    initialize() — called once after registration
    shutdown()   — called before unregistration / process exit
    reload()     — called during hot-reload

    All hooks have no-op defaults.  Override only what you need.

    Isolation rule (Refinement 5)
    --------------------------------
    A Skill MUST NEVER import or call another Skill directly.
    Route cross-domain requests through context.runtime.
    """

    # ── Class-level attributes (override in subclass) ──────────────────────
    name:              str                       = ""
    description:       str                       = ""
    version:           str                       = "1.0.0"
    priority:          int                       = 50
    priority_group:    SkillPriorityGroup        = SkillPriorityGroup.BUILTIN
    supported_intents: List[str]                 = []
    capabilities:      FrozenSet[SkillCapability] = frozenset()
    # DEV-1.4: When True, this skill REQUIRES a valid LiveAuthHandle in
    # SkillContext. AgentController will deny the request if development
    # authorization cannot be established — it will never fall back to an
    # unprotected SkillContext. Set True in DevelopmentSkill subclasses.
    requires_dev_authorization: bool             = False

    # ── Abstract interface ──────────────────────────────────────────────────

    @abstractmethod
    def can_handle(self, request: SkillRequest) -> bool:
        """
        Return True if this skill can handle *request*.
        Keep implementations fast (< 1 ms).
        """

    @abstractmethod
    def execute(
        self,
        request: SkillRequest,
        context: SkillContext,
    ) -> SkillResponse:
        """
        Execute the request and return a SkillResponse.

        Parameters
        ----------
        request : SkillRequest
            Normalised user request with intent + text + metadata.
        context : SkillContext
            Typed runtime services.  Access:
              context.runtime   — ORBITRuntime (may be None in tests)
              context.memory    — MemoryEngine
              context.metrics   — AgentMetrics
        """

    # ── Lifecycle hooks (Refinement 4) ─────────────────────────────────────

    def initialize(self) -> None:
        """
        Called once after registration by SkillManager.

        Override to acquire resources, warm caches, open connections,
        or start background workers.  Must be idempotent.
        """

    def shutdown(self) -> None:
        """
        Called before unregistration or process exit.

        Override to release resources, close connections, or flush caches.
        """

    def reload(self) -> None:
        """
        Called during hot-reload before re-registration.

        Override to refresh configuration or invalidate caches.
        """

    # ── Optional overrides ──────────────────────────────────────────────────

    def health_check(self) -> bool:
        """Return True if the skill is ready to handle requests."""
        return True

    def metadata(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dict describing this skill."""
        return {
            "name":              self.name,
            "description":       self.description,
            "version":           self.version,
            "priority":          self.priority,
            "priority_group":    self.priority_group.name,
            "supported_intents": list(self.supported_intents),
            "capabilities":      sorted(c.value for c in self.capabilities),
            "healthy":           self.health_check(),
        }

    # ── Utility helpers available to subclasses ────────────────────────────

    def _intent_matches(self, request: SkillRequest) -> bool:
        """
        True if request.intent matches any entry in supported_intents.

        Patterns:
        * Exact  — ``"browser.search"``
        * Prefix glob — ``"browser.*"`` matches ``"browser.search"``
        """
        intent = request.intent
        for pattern in self.supported_intents:
            if pattern == intent:
                return True
            if pattern.endswith(".*"):
                prefix = pattern[:-2]
                if intent == prefix or intent.startswith(prefix + "."):
                    return True
        return False

    def _has_capability(self, cap: SkillCapability) -> bool:
        """Return True if this skill declares the given capability."""
        return cap in self.capabilities

    def _execute_via_runtime(
        self,
        request: SkillRequest,
        context: SkillContext,
        t_start: float,
    ) -> SkillResponse:
        """
        Delegate execution to context.runtime.run(request.text).

        V1 delegation helper.  Wraps the engine-result dict in a SkillResponse
        so the rest of the pipeline remains unchanged.

        V2 upgrade point: replace with context.runtime.execute_step(step).
        """
        runtime = context.runtime
        if runtime is None:
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] No runtime available.",
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        # Phase 26A: check cancellation before dispatch
        token = getattr(context, "cancellation_token", None)
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                data       = {"status": "cancelled", "reason": getattr(token, "reason", "")},
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        try:
            result  = runtime.run(request.text)
            # Phase 26A: check cancellation after execution
            if token is not None and getattr(token, "is_cancelled", lambda: False)():
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                    data       = {"status": "cancelled", "reason": getattr(token, "reason", "")},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )
            success = result.get("status") in ("success", "partial")
            return SkillResponse(
                success    = success,
                message    = result.get("message", "Done." if success else "Failed."),
                data       = result,
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        except Exception as exc:
            from core.cancellation import CancelledError
            if isinstance(exc, CancelledError):
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Operation cancelled: {exc}",
                    data       = {"status": "cancelled", "reason": str(exc)},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] Runtime error: {exc}",
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"name={self.name!r}, "
            f"v={self.version}, "
            f"group={self.priority_group.name}, "
            f"priority={self.priority})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# DevelopmentSkill — base class for skills requiring development authorization
# ══════════════════════════════════════════════════════════════════════════════

class DevelopmentSkill(Skill):
    """
    Abstract base class for skills that require development authorization (DEV-1.4).

    Subclasses of DevelopmentSkill set ``requires_dev_authorization = True``
    unconditionally.  AgentController will:

    1. Require a valid development task token in the request metadata.
    2. Establish a LiveAuthHandle through DevelopmentTaskStore.
    3. Deny the request entirely if any authorization step fails.
    4. Never execute the skill with ``live_auth_handle=None``.

    Usage::

        class MyDevSkill(DevelopmentSkill):
            name = "my_dev_skill"
            supported_intents = ["dev.my_intent"]

            def can_handle(self, request): ...
            def execute(self, request, context):
                # context.live_auth_handle is guaranteed non-None here
                broker = DevIOBroker(live_handle=context.live_auth_handle)
                ...

    Security contract
    -----------------
    - ``requires_dev_authorization = True`` is enforced at the CONTROLLER level,
      not inside execute().  Skills should NOT re-check this themselves.
    - Subclasses must not override ``requires_dev_authorization = False``.
      Doing so would be a security defect.
    - Non-development requests are never routed to DevelopmentSkill instances
      through the authorized path.  A DevelopmentSkill may still be selected
      by the SkillRegistry if its ``can_handle()`` returns True; it will be
      denied at authorization before ``execute()`` is reached.
    """

    # Unconditionally require development authorization. Do not override.
    requires_dev_authorization: bool = True
