"""
ORBIT — core/conversation/manager.py
======================================
NEMO Phase 21E-C — ConversationManager / Orchestration

ConversationManager: the thin orchestration layer that drives each user turn
through the existing NEMO intelligence stack.

Architecture position
---------------------
                    TEXT
                      │
                      ▼
             ConversationManager
                      ▲
                      │
                 VoiceAdapter
                      ▲
                      │
                  VoiceEngine

ConversationManager
        │
        ├── ConversationSessionManager   (session lifecycle)
        │
        ├── ContextEngine                (resolve_references)
        │
        ├── PresenceEngine               (state, context, activity)
        │
        ├── ConversationContextBuilder   (privacy-gated prompt)
        │
        ├── IntentRouter                 (classify intent)
        │
        ├── CognitiveStrategyEngine      (how to think — conv only)
        │
        ├── ModelRouter / LLMEngine      (conv response generation)
        │
        └── AgentController              (executable routing)
                  │
                  ▼
        UniversalDesktopAgent

Ownership model
---------------
ORCHESTRATE — ConversationManager
CLASSIFY    — IntentRouter
DECIDE HOW  — CognitiveStrategyEngine
ROUTE MODEL — ModelRouter
LLM CALL    — LLMEngine.ask_for_capability() → ModelRouter (AUTO) / provider (MANUAL)
EXECUTE     — AgentController → UniversalDesktopAgent
OBSERVE     — PresenceEngine
STORE STATE — ConversationSession
BUILD CTX   — ConversationContextBuilder
VOICE I/O   — VoiceEngine
BRIDGE      — VoiceAdapter

Architectural corrections enforced
-----------------------------------
1. BLOCKED privacy does NOT force offline routing.
   BLOCKED means: no presence/desktop context in prompt.
   User text remains answerable via any available model.

2. Response deadline ≠ cancellation.
   ModelRouter is synchronous with no cancel API.
   A timeout guard results in «request abandonment»; the worker may still
   be running. Stale-result protection determines whether the late result
   is recorded.

3. process_turn() is synchronous with deterministic semantics.
   submit_turn() is the non-blocking submission path for voice/background.

4. AgentController is the authoritative execution gateway.
   ConversationManager.WAITING_CONFIRMATION drives UX state only.
   The resumed request STILL goes through AgentController.handle().

5. VoiceAdapter is a thin bridge — VoiceEngine is not rewritten.

Concurrency model
-----------------
* One bounded request queue (maxsize=4).
* One daemon worker thread (single model call at a time).
* Every queued request carries session_id + request_id for stale detection.
* Stale results (session reset / expired) are silently discarded.

Startup safety
--------------
* __init__() does NOT create sessions.
* __init__() does NOT call ModelRouter.
* __init__() does NOT call TTS or execute any application.
* start() launches the worker thread (call once).
* Sessions are created on first actual user input.

Shutdown safety
---------------
* shutdown() unsubscribes from PresenceEngine, signals the worker to stop,
  and waits up to _SHUTDOWN_TIMEOUT_S for the worker to exit.
* Daemon flag alone is insufficient — explicit shutdown is provided.

Security invariants
-------------------
* NO subprocess import.
* NO socket import.
* NO requests / httpx import.
* NO direct provider imports.
* NO hardcoded model IDs.
* NO raw screen content stored.
* NO raw audio stored.
* NO confirmation bypass.
* BLOCKED context → presence_summary == {} in every prompt.
* User text remains answerable under BLOCKED privacy.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
import dataclasses
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from core.conversation.models import ConversationState, ConversationTurn
from core.conversation.session import ConversationSession, ConversationSessionManager
from core.conversation.context import ConversationContextBuilder
from core.conversation.turn_result import ConversationTurnResult

log = logging.getLogger("orbit.conversation.manager")

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

_REQUEST_QUEUE_MAXSIZE: int   = 4
_WORKER_QUEUE_GET_TIMEOUT: float = 1.0   # seconds — how long worker blocks per poll
_SHUTDOWN_TIMEOUT_S: float    = 6.0      # maximum wait for worker thread to exit

# Request abandonment deadline (see Correction 2 — this is NOT model cancellation)
_RESPONSE_DEADLINE_S: float   = 90.0    # seconds — after this, result is abandoned

_SUGGESTION_QUEUE_MAXSIZE: int = 4       # bounded suggestion event buffer

# ─────────────────────────────────────────────────────────────────────────────
# Phase 21E-D Slice 1 — Suggestion eligibility result (internal only)
# ─────────────────────────────────────────────────────────────────────────────
# This is an INTERNAL advisory result only.
# It does NOT trigger delivery, TTS, confirmation, or execution.
# SUGGESTION_READY does NOT mean permission to speak or interrupt.
# Delivery decisions are deferred to future slices.

@dataclass(frozen=True)
class _SuggestionEligibilityResult:
    """
    Internal advisory result of a single suggestion eligibility evaluation.

    Phase 21E-D Slice 1 produces this only — no delivery occurs.

    Fields
    ------
    eligible         : True iff the suggestion passed all eligibility gates.
    suggestion       : The candidate Suggestion object (may be SUGGESTION_NONE).
    rejection_reason : Human-readable reason when eligible=False.
    interruptibility : Interruptibility level from InterruptionPolicy
                       (Interruptibility.NEVER when not eligible).
    """
    eligible         : bool = False
    suggestion       : Any  = None   # Suggestion | SUGGESTION_NONE
    rejection_reason : str  = ""
    interruptibility : Any  = None   # Interruptibility enum value


# ─────────────────────────────────────────────────────────────────────────────
# Phase 21E-D Slice 2B — Suggestion delivery state infrastructure
# ─────────────────────────────────────────────────────────────────────────────
# These types live in ConversationManager, NOT in frozen presence/* components.
# No delivery, TTS, LLM, AgentController, or execution occurs in Slice 2B.
# This is infrastructure only — the state machine and data structures required
# for later slices to implement actual suggestion delivery.

import enum as _enum  # local alias to avoid polluting module namespace


class _SuggestionDeliveryState(_enum.Enum):
    """
    Delivery lifecycle for a proactive suggestion tracked by ConversationManager.

    Lifecycle::

        INFERRED → ELIGIBLE → AUTHORIZED → PRESENTATION_PENDING → PRESENTED
                                                                        │
                                                   ┌──────────┬────────┤
                                                   ▼          ▼        ▼
                                               ACCEPTED   DISMISSED  ABANDONED
                                                              ▲
                                                              │
                                                           EXPIRED

    Terminal states: ACCEPTED, DISMISSED, ABANDONED, EXPIRED.
    Once a suggestion reaches a terminal state it MUST NOT be resurrected.
    """
    INFERRED             = "inferred"
    ELIGIBLE             = "eligible"
    AUTHORIZED           = "authorized"
    PRESENTATION_PENDING = "presentation_pending"
    PRESENTED            = "presented"
    ACCEPTED             = "accepted"
    DISMISSED            = "dismissed"
    ABANDONED            = "abandoned"
    EXPIRED              = "expired"


# Terminal states — once entered, no further transitions are allowed.
_TERMINAL_DELIVERY_STATES: frozenset = frozenset({
    _SuggestionDeliveryState.ACCEPTED,
    _SuggestionDeliveryState.DISMISSED,
    _SuggestionDeliveryState.ABANDONED,
    _SuggestionDeliveryState.EXPIRED,
})

# Valid forward transitions. Any transition NOT listed here is invalid.
_VALID_DELIVERY_TRANSITIONS: Dict[_SuggestionDeliveryState, frozenset] = {
    _SuggestionDeliveryState.INFERRED: frozenset({
        _SuggestionDeliveryState.ELIGIBLE,
        _SuggestionDeliveryState.EXPIRED,
        _SuggestionDeliveryState.ABANDONED,
    }),
    _SuggestionDeliveryState.ELIGIBLE: frozenset({
        _SuggestionDeliveryState.AUTHORIZED,
        _SuggestionDeliveryState.EXPIRED,
        _SuggestionDeliveryState.ABANDONED,
    }),
    _SuggestionDeliveryState.AUTHORIZED: frozenset({
        _SuggestionDeliveryState.PRESENTATION_PENDING,
        _SuggestionDeliveryState.EXPIRED,
        _SuggestionDeliveryState.ABANDONED,
    }),
    _SuggestionDeliveryState.PRESENTATION_PENDING: frozenset({
        _SuggestionDeliveryState.PRESENTED,
        _SuggestionDeliveryState.EXPIRED,
        _SuggestionDeliveryState.ABANDONED,
    }),
    _SuggestionDeliveryState.PRESENTED: frozenset({
        _SuggestionDeliveryState.ACCEPTED,
        _SuggestionDeliveryState.DISMISSED,
        _SuggestionDeliveryState.ABANDONED,
        _SuggestionDeliveryState.EXPIRED,
    }),
    # Terminal states — no outgoing transitions.
    _SuggestionDeliveryState.ACCEPTED:  frozenset(),
    _SuggestionDeliveryState.DISMISSED: frozenset(),
    _SuggestionDeliveryState.ABANDONED: frozenset(),
    _SuggestionDeliveryState.EXPIRED:   frozenset(),
}


@dataclass
class _SuggestionDeliveryContext:
    """
    Bounded context for a pending suggestion delivery tracked by ConversationManager.

    At most ONE instance exists at a time (stored as CM._pending_suggestion_ctx).
    Protected by CM._pending_suggestion_lock.

    Fields
    ------
    suggestion_id   : Unique identity for duplicate detection (cooldown_key + timestamp).
    cooldown_key    : Authoritative cooldown_key from the Suggestion.
    state           : Current delivery lifecycle state.
    created_at      : Timestamp when context was created (monotonic for ordering).
    delivered_at    : Timestamp when presentation occurred (0.0 if not yet presented).
    delivery_mode   : "text" or "voice" — how the suggestion should be delivered.
    expires_at      : Absolute expiry time — after which the suggestion is stale.
    session_id      : Session that owns this context — stale if session rotates.
    """
    suggestion_id : str
    cooldown_key  : str
    state         : _SuggestionDeliveryState = _SuggestionDeliveryState.INFERRED
    created_at    : float = field(default_factory=time.time)
    delivered_at  : float = 0.0
    delivery_mode : str   = "text"    # "text" | "voice"
    expires_at    : float = 0.0       # 0.0 = no expiry
    session_id    : str   = ""


def _is_valid_delivery_transition(
    current: _SuggestionDeliveryState,
    target:  _SuggestionDeliveryState,
) -> bool:
    """
    Return True iff transitioning from *current* to *target* is valid.

    Rules:
    1. Terminal states have no outgoing transitions (cannot be resurrected).
    2. Only transitions listed in _VALID_DELIVERY_TRANSITIONS are allowed.
    3. Self-transitions (current == target) are NOT allowed (no-op should be
       handled by the caller before reaching this function).
    """
    if current == target:
        return False
    if current in _TERMINAL_DELIVERY_STATES:
        return False
    return target in _VALID_DELIVERY_TRANSITIONS.get(current, frozenset())


# Suggestion expiry default — 120 seconds from creation.
_SUGGESTION_EXPIRY_DEFAULT_S: float = 120.0


# Conversational intents: LLMEngine path (ask_for_capability → ModelRouter in AUTO mode).
# All other intents: AgentController executable path.
#
# Routing rule (authoritative):
#   intent IN _CONVERSATIONAL_INTENTS  → _conversational_path() → LLMEngine → ModelRouter
#   intent NOT IN _CONVERSATIONAL_INTENTS → _executable_path() → AgentController
#
# IMPORTANT: If IntentRouter adds a new CONVERSATIONAL intent (one that should be
# answered by the LLM rather than executed), it MUST be explicitly added here.
# If IntentRouter adds a new EXECUTABLE intent, it routes to AgentController
# automatically — no change needed here.
_CONVERSATIONAL_INTENTS: frozenset = frozenset({
    "general.chat",
    "knowledge.question",
    "ambiguous",
    "unknown",
})

# Confirmation affirmatives and negatives (only active in WAITING_CONFIRMATION)
_AFFIRMATIVES: frozenset = frozenset({
    "yes", "yeah", "yep", "yup", "confirm", "confirmed",
    "ok", "okay", "sure", "do it", "proceed", "continue",
    "go ahead", "absolutely", "definitely",
})
_NEGATIVES: frozenset = frozenset({
    "no", "nope", "nah", "cancel", "cancelled", "stop",
    "don't", "dont", "abort", "never mind", "nevermind",
    "forget it", "skip",
})

# ─────────────────────────────────────────────────────────────────────────────
# Phase 21E-D Slice 2F — Suggestion feedback phrase sets
#
# These are DISTINCT from _AFFIRMATIVES/_NEGATIVES (which are for
# WAITING_CONFIRMATION only).  Matching is deterministic: normalize the
# user's text (strip + lowercase + collapse internal whitespace), then compare
# against the frozenset using exact equality.  No LLM, no fuzzy matching.
#
# Voice and text input use the same rules.
# ─────────────────────────────────────────────────────────────────────────────

_SUGGESTION_AFFIRMATIVES: frozenset = frozenset({
    "yes", "yeah", "yep", "sure", "okay", "ok", "please", "do it", "go ahead",
})

_SUGGESTION_NEGATIVES: frozenset = frozenset({
    "no", "nope", "don't", "dont", "do not", "not now", "no thanks",
    "dismiss", "skip", "ignore", "cancel",
})


import re as _re  # noqa: E402  — module-level import used by _normalize_suggestion_feedback


def _normalize_suggestion_feedback(text: str) -> str:
    """
    Normalize user input for deterministic suggestion feedback comparison.

    Steps:
      1. Strip leading/trailing whitespace.
      2. Lowercase (case-fold).
      3. Collapse repeated internal whitespace to a single space.

    Returns the normalized string.  Never raises.
    """
    try:
        return _re.sub(r"\s+", " ", text.strip().lower())
    except Exception:
        return text.strip().lower()


# Minimum confidence to abandon stale clarification when a new intent arrives
_ABANDON_CLARIFICATION_CONFIDENCE: float = 0.75


def _cse_to_capability(decision: Any) -> Optional[Any]:
    """
    Map a CognitiveDecision to a ModelCapability for ask_for_capability().

    This is the ONLY place CognitiveDecision.thinking_profile is translated
    to the model routing layer. The mapping uses only existing ModelCapability
    enum values — no new capabilities are invented here.

    Returns
    -------
    ModelCapability | None
        The capability hint to pass to LLMEngine.ask_for_capability().
        None means "no specific capability constraint" — ask_for_capability()
        handles this correctly: required_capabilities becomes an empty set,
        which allows ModelRouter to choose freely among available models.

    Mapping (from ThinkingProfile, core/cognitive/thinking_profiles.py):
        ANALYTICAL → ModelCapability.REASONING        (deep structured reasoning)
        CODING     → ModelCapability.CODING            (code generation / debugging)
        CREATIVE   → ModelCapability.GENERAL_CHAT      (no CREATIVE_WRITING in enum)
        BALANCED   → ModelCapability.GENERAL_CHAT      (general-purpose)
        FAST       → ModelCapability.SUMMARIZATION     (quick, low-latency)
        unknown    → None                              (no constraint)

    Security: no provider imports; no model IDs; no subprocess.
    """
    if decision is None:
        return None
    try:
        from core.models.capabilities import ModelCapability
        from core.cognitive.thinking_profiles import ThinkingProfile
        profile = getattr(decision, "thinking_profile", None)
        if profile is None:
            return None
        return {
            ThinkingProfile.ANALYTICAL: ModelCapability.REASONING,
            ThinkingProfile.CODING:     ModelCapability.CODING,
            ThinkingProfile.CREATIVE:   ModelCapability.GENERAL_CHAT,
            ThinkingProfile.BALANCED:   ModelCapability.GENERAL_CHAT,
            ThinkingProfile.FAST:       ModelCapability.SUMMARIZATION,
        }.get(profile, None)
    except Exception:
        # Import error or unexpected enum value — return None (no constraint)
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Internal request envelope
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class _TurnRequest:
    """Internal envelope queued to the worker thread."""
    text:          str
    source:        str           # "text" | "voice" | "system"
    voice:         bool
    session_id:    str           # snapshot — for stale detection
    request_id:    str           # unique per enqueue
    generation_id: int           # monotonically increasing per session reset
    enqueued_at:   float = field(default_factory=time.time)
    result_callback: Optional[Callable[[ConversationTurnResult], None]] = None


# ─────────────────────────────────────────────────────────────────────────────
# Pending confirmation context  (stored in ConversationManager instance, not session)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class _PendingConfirmation:
    """Bounded context for a pending WAITING_CONFIRMATION turn."""
    session_id:  str     # owner session — discard if session changes
    request_text: str   # original user command (bounded, no secrets)
    source:       str
    voice:        bool
    # Phase 25A (FIND-SEC-01): the intent that triggered the gate.
    # Echoed back as confirmed_intent on the resume turn so AgentController
    # can verify the approval is bound to the correct operation.
    pending_intent: str  = ""
    stored_at:    float = field(default_factory=time.time)
    binding_metadata: Dict[str, Any] = field(default_factory=dict)



# ─────────────────────────────────────────────────────────────────────────────
# Pending clarification context
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class _PendingClarification:
    """Minimum bounded context for a pending WAITING_CLARIFICATION turn."""
    session_id:  str
    original_text: str   # original command that triggered clarification
    partial_intent: str  # intent that was underdetermined
    source:      str
    voice:       bool
    stored_at:   float = field(default_factory=time.time)


# ─────────────────────────────────────────────────────────────────────────────
# ConversationManager
# ─────────────────────────────────────────────────────────────────────────────

class ConversationManager:
    """
    Thin orchestration layer for NEMO conversation turns.

    Responsibilities
    ----------------
    * Session lifecycle coordination.
    * ConversationContextBuilder invocation (privacy-gated).
    * IntentRouter call for every user turn.
    * CognitiveStrategyEngine call for conversational intents only.
    * ModelRouter / LLMEngine invocation for conversational responses.
    * AgentController.handle() invocation for executable intents.
    * Confirmation and clarification state orchestration.
    * Stale-result protection.
    * Bounded async submission for voice/background callers.
    * Proactive suggestion boundary (non-blocking subscription only).
    * Shutdown lifecycle.

    NOT Responsible For
    -------------------
    * Intent classification rules (IntentRouter).
    * Model selection (ModelRouter).
    * Provider access (ProviderManager / LLMEngine).
    * Desktop execution (AgentController / UniversalDesktopAgent).
    * Memory persistence (MemoryEngine).
    * Presence observation (PresenceEngine).
    * Privacy classification (PrivacyPolicy / ConversationContextBuilder).
    * TTS / STT (VoiceEngine).
    * Autonomous action approval.
    * Second confirmation gate (AgentController owns that).

    Constructor Parameters
    ----------------------
    session_manager   : ConversationSessionManager — session lifecycle.
    context_builder   : ConversationContextBuilder — privacy-gated context.
    intent_router     : IntentRouter               — intent classification.
    agent_controller  : AgentController            — executable routing.
    llm               : LLMEngine (optional)       — conversational generation.
    cognitive_engine  : CognitiveStrategyEngine (optional).
    presence_engine   : PresenceEngine (optional).
    context_engine    : ContextEngine / OrbitContextEngine (optional).
    verbose           : bool — debug logging.
    response_deadline_s : float — request abandonment guard (NOT cancellation).
    """

    def __init__(
        self,
        session_manager:  ConversationSessionManager,
        context_builder:  ConversationContextBuilder,
        intent_router:    Any,             # IntentRouter (avoid circular import)
        agent_controller: Any,             # AgentController
        llm:              Optional[Any] = None,   # LLMEngine
        cognitive_engine: Optional[Any] = None,  # CognitiveStrategyEngine
        presence_engine:  Optional[Any] = None,  # PresenceEngine
        context_engine:   Optional[Any] = None,  # ContextEngine / OrbitContextEngine
        verbose:          bool = False,
        response_deadline_s: float = _RESPONSE_DEADLINE_S,
        voice_engine:     Optional[Any] = None,  # VoiceEngine — Phase 21E-D Slice 2E
        runtime:          Optional[Any] = None,  # ORBITRuntime — Phase 23A Unification
    ) -> None:
        self._session_mgr    = session_manager
        self._ctx_builder    = context_builder
        self._intent_router  = intent_router
        self._agent_ctrl     = agent_controller
        self._llm            = llm
        self._cse            = cognitive_engine
        self._presence       = presence_engine
        self._ctx_engine     = context_engine
        self._verbose        = verbose
        self._deadline_s     = max(10.0, float(response_deadline_s))

        # Phase 21E-D Slice 2E: VoiceEngine reference for proactive voice delivery.
        # Optional — CM works without it (voice suggestions are silently skipped).
        # Set at construction or via attach_voice_engine().
        # MUST NOT be started by CM. MUST NOT access private VoiceEngine fields.
        # Public API used: VoiceEngine.is_running, VoiceEngine.state, VoiceEngine.speak().
        self._voice_engine:  Optional[Any] = voice_engine

        # Phase 23A: ORBITRuntime reference for unified AgentController execution
        self._runtime:       Optional[Any] = runtime

        # Confirmation / clarification pending state (per active session)
        self._pending_confirm:  Optional[_PendingConfirmation]  = None
        self._pending_clarify:  Optional[_PendingClarification] = None
        self._pending_lock      = threading.Lock()

        # Monotonic generation counter — incremented on session reset/expiry
        self._generation: int = 0
        self._gen_lock    = threading.Lock()
        # Last seen session ID — used to detect session rotation
        self._last_session_id: Optional[str] = None
        self._session_id_lock = threading.Lock()

        # Asynchronous worker for non-blocking submission
        self._request_queue: "queue.Queue[Optional[_TurnRequest]]" = queue.Queue(
            maxsize=_REQUEST_QUEUE_MAXSIZE
        )
        self._worker_thread: Optional[threading.Thread] = None
        self._shutdown_flag = threading.Event()
        self._started = False

        # Proactive suggestion boundary
        self._suggestion_queue: "queue.Queue[Any]" = queue.Queue(
            maxsize=_SUGGESTION_QUEUE_MAXSIZE
        )
        self._subscribed_to_presence = False

        # Phase 21E-D Slice 1: CM-local SuggestionHistory for InterruptionPolicy.
        #
        # Design note: SuggestionHistory is owned by SuggestionEngine._history
        # (frozen, private). PresenceEngine exposes no public accessor for it.
        # Modifying frozen components to expose history is prohibited.
        #
        # Therefore CM maintains its own SuggestionHistory used ONLY for
        # compute_interruptibility(). It starts fresh — it does not reflect
        # dismissals that occurred before this CM was constructed or via
        # PresenceEngine directly. This is conservative: zero prior dismissals
        # means fewer NEVER suppressions from the dismissal-count rule,
        # which is acceptable (errs toward allowing evaluation, not silencing).
        # CM will record eligible suggestions into this history via
        # _evaluate_suggestion_eligibility() so future evaluations in this
        # session benefit from the accumulated record.
        self._suggestion_history: Any = None  # Lazy-loaded (SuggestionHistory)

        # Phase 21E-D Slice 2B: Suggestion delivery state infrastructure.
        #
        # At most ONE pending suggestion at a time. Protected by
        # _pending_suggestion_lock (threading.Lock), following the same
        # pattern as _pending_lock for confirmation/clarification.
        #
        # _pending_suggestion_ctx:
        #     _SuggestionDeliveryContext or None.
        #     Tracks the delivery lifecycle of a single suggestion.
        #     Mutually exclusive with _pending_confirm in later slices
        #     (G2 gate prevents delivery during confirmation).
        #
        # _pending_suggestion_text:
        #     The human-readable suggestion text to present.
        #     Set when a suggestion reaches PRESENTATION_PENDING.
        #     Cleared with _pending_suggestion_ctx.
        #
        # _last_presented_suggestion_id:
        #     The suggestion_id of the last suggestion that reached
        #     PRESENTED state. Used for duplicate detection: if a new
        #     suggestion has the same suggestion_id, it is silently
        #     skipped (NOT treated as a dismissal).
        #
        # No new thread, no new daemon, no new queue beyond Slice 1.
        # No LLM, no TTS, no AgentController, no delivery.
        self._pending_suggestion_ctx:  Optional[_SuggestionDeliveryContext] = None
        self._pending_suggestion_text: Optional[str] = None
        self._pending_suggestion_lock = threading.Lock()
        self._last_presented_suggestion_id: Optional[str] = None

        log.debug("[CM] ConversationManager initialised.")

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 2E — Voice engine wiring
    # ─────────────────────────────────────────────────────────────────────────

    def attach_voice_engine(self, voice_engine: Optional[Any]) -> None:
        """
        Attach (or replace) the VoiceEngine reference used for proactive
        voice suggestion delivery.

        Safe to call before or after VoiceEngine.start().
        Does NOT start VoiceEngine.
        Thread-safe (atomic assignment — reference is read only from
        _present_pending_suggestion_voice() which checks availability
        before use).

        Parameters
        ----------
        voice_engine : VoiceEngine or None
            Pass None to detach.
        """
        self._voice_engine = voice_engine
        log.debug(
            "[CM-2E] VoiceEngine %s.",
            "attached" if voice_engine is not None else "detached",
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Lifecycle
    # ─────────────────────────────────────────────────────────────────────────

    def start(self) -> None:
        """
        Start the background worker thread.

        Safe to call multiple times — subsequent calls are no-ops.
        Does NOT create a session, call any model, or execute any action.
        """
        if self._started:
            return
        self._shutdown_flag.clear()
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            name="nemo-conversation-worker",
            daemon=True,
        )
        self._worker_thread.start()
        self._started = True
        log.debug("[CM] Worker thread started.")

    def shutdown(self, timeout_s: float = _SHUTDOWN_TIMEOUT_S) -> None:
        """
        Graceful shutdown.

        * Unsubscribes from PresenceEngine (stops SUGGESTION_READY callbacks).
        * Signals the worker thread to stop accepting new work.
        * Waits up to timeout_s for the worker to exit.
        * Clears pending confirmation/clarification state.
        """
        log.debug("[CM] Shutdown requested.")

        # Unsubscribe from presence events
        if self._subscribed_to_presence and self._presence is not None:
            try:
                self._presence.unsubscribe(self._on_suggestion_ready)
                self._subscribed_to_presence = False
                log.debug("[CM] Unsubscribed from PresenceEngine.")
            except Exception as exc:
                log.debug("[CM] Presence unsubscribe error (ignored): %s", exc)

        # Signal worker to exit
        self._shutdown_flag.set()
        # Unblock worker queue
        try:
            self._request_queue.put_nowait(None)  # sentinel
        except queue.Full:
            pass

        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=timeout_s)
            if self._worker_thread.is_alive():
                log.warning("[CM] Worker thread did not exit within %.1fs.", timeout_s)

        # Clear pending state
        with self._pending_lock:
            self._pending_confirm = None
            self._pending_clarify = None

        # Clear pending suggestion delivery state (Slice 2B)
        with self._pending_suggestion_lock:
            self._pending_suggestion_ctx  = None
            self._pending_suggestion_text = None
            self._last_presented_suggestion_id = None

        self._started = False
        log.debug("[CM] Shutdown complete.")

    def attach_runtime(self, runtime: Any) -> None:
        """Attach (or update) the ORBITRuntime reference for AgentController dispatch."""
        self._runtime = runtime
        log.debug("[CM] ORBITRuntime attached.")

    def reset_session(self) -> None:
        """
        Reset the active conversation session and clear pending states.

        Increments the generation counter so queued/in-flight items for previous
        session are treated as stale. Clears pending confirmation and clarification.
        Resets the underlying session manager.
        """
        self._increment_generation()
        with self._pending_lock:
            self._pending_confirm = None
            self._pending_clarify = None
        with self._pending_suggestion_lock:
            self._pending_suggestion_ctx  = None
            self._pending_suggestion_text = None
            self._last_presented_suggestion_id = None
        with self._session_id_lock:
            self._last_session_id = None
        if hasattr(self._session_mgr, "reset"):
            try:
                self._session_mgr.reset()
                log.debug("[CM] ConversationSessionManager reset.")
            except Exception as exc:
                log.debug("[CM] Session manager reset error: %s", exc)

    def subscribe_to_presence(self) -> None:
        """
        Subscribe to PresenceEngine SUGGESTION_READY events.

        Non-blocking — the callback enqueues to a bounded queue only.
        Call once after start(). Safe to call multiple times.
        """
        if self._presence is None or self._subscribed_to_presence:
            return
        try:
            self._presence.subscribe(self._on_suggestion_ready)
            self._subscribed_to_presence = True
            log.debug("[CM] Subscribed to PresenceEngine SUGGESTION_READY.")
        except Exception as exc:
            log.debug("[CM] Presence subscribe error (ignored): %s", exc)

    def _on_suggestion_ready(self, event: Any) -> None:
        """
        PresenceEngine SUGGESTION_READY callback.

        MUST be non-blocking — called from the nemo-presence daemon thread.

        Phase 21E-C: Only enqueues for future reference. Does NOT:
        - call ModelRouter
        - call AgentController
        - call TTS
        - interrupt the user
        - execute anything
        Future delivery MUST consult InterruptionPolicy.
        Idle alone is NEVER permission to speak.
        """
        try:
            self._suggestion_queue.put_nowait(event)
        except queue.Full:
            pass  # bounded — drop if full; no logging from this callback

    # ─────────────────────────────────────────────────────────────────────────
    # Public synchronous API — Correction 3
    # ─────────────────────────────────────────────────────────────────────────

    def process_turn(
        self,
        text:   str,
        source: str = "text",
        voice:  bool = False,
    ) -> ConversationTurnResult:
        """
        Process one user turn synchronously.

        Deterministic: one input → one ConversationTurnResult.
        Callers on the main/REPL thread should use this method.
        VoiceEngine dispatch thread should use submit_turn() instead.

        Parameters
        ----------
        text   : Raw user input text.
        source : ``"text"`` | ``"voice"`` | ``"system"``.
        voice  : True when delivered via VoiceEngine (affects AgentRequest.voice).

        Returns
        -------
        ConversationTurnResult — always returned, never raises.
        """
        if source not in {"text", "voice", "system"}:
            source = "text"

        try:
            return self._process_turn_impl(text=text, source=source, voice=voice)
        except Exception as exc:
            log.error("[CM] Unexpected error in process_turn: %s", exc, exc_info=True)
            return self._error_result(source=source, text="An unexpected error occurred.")

    # ─────────────────────────────────────────────────────────────────────────
    # Public asynchronous submission — Correction 3
    # ─────────────────────────────────────────────────────────────────────────

    def submit_turn(
        self,
        text:            str,
        source:          str = "voice",
        voice:           bool = True,
        result_callback: Optional[Callable[[ConversationTurnResult], None]] = None,
    ) -> bool:
        """
        Submit a turn for asynchronous processing (non-blocking).

        Semantics are explicitly different from process_turn():
        - Returns immediately (does NOT wait for model generation).
        - The worker thread processes the request and calls result_callback
          when done (if provided).
        - Used by VoiceAdapter so orbit-dispatch thread is never blocked.
        - If the queue is full, the submission is rejected (returns False).

        Parameters
        ----------
        text            : User input text.
        source          : ``"text"`` | ``"voice"`` | ``"system"``.
        voice           : True for voice input.
        result_callback : Optional callable called with ConversationTurnResult
                          when processing completes.

        Returns
        -------
        bool — True if enqueued, False if queue was full (backpressure).
        """
        if source not in {"text", "voice", "system"}:
            source = "voice"

        # Get or create session to capture current IDs for stale detection
        session = self._get_or_create_session(source)
        gen = self._current_generation()

        req = _TurnRequest(
            text=text,
            source=source,
            voice=voice,
            session_id=session.session_id,
            request_id=uuid.uuid4().hex,
            generation_id=gen,
            result_callback=result_callback,
        )

        try:
            self._request_queue.put_nowait(req)
            log.debug("[CM] submit_turn enqueued request_id=%s", req.request_id[:8])
            return True
        except queue.Full:
            log.debug("[CM] submit_turn rejected — queue full.")
            # Deliver a backpressure signal if callback provided
            if result_callback is not None:
                try:
                    result_callback(self._error_result(
                        source=source,
                        text="I'm still processing your previous request. Please wait a moment.",
                    ))
                except Exception:
                    pass
            return False

    # ─────────────────────────────────────────────────────────────────────────
    # Background worker
    # ─────────────────────────────────────────────────────────────────────────

    def _worker_loop(self) -> None:
        """Background worker: drains _request_queue, processes each turn."""
        log.debug("[CM] Worker loop started.")
        while not self._shutdown_flag.is_set():
            try:
                req = self._request_queue.get(timeout=_WORKER_QUEUE_GET_TIMEOUT)
            except queue.Empty:
                # No user turn pending. Opportunistically evaluate one queued
                # suggestion using CURRENT state. This is the only consumption
                # point — no new thread, no new queue, no new engine.
                self._drain_suggestion_queue_once()
                continue

            if req is None:  # sentinel → shutdown
                break

            if self._shutdown_flag.is_set():
                break

            # Stale detection — part 1: check generation before processing
            current_gen = self._current_generation()
            if req.generation_id != current_gen:
                log.debug("[CM] Worker: stale request (gen mismatch) — discarded.")
                try:
                    self._request_queue.task_done()
                except ValueError:
                    pass
                continue

            # Process with request-abandonment deadline (NOT cancellation).
            # See Correction 2: the worker runs synchronously; there is no
            # mechanism to cancel the underlying model call. If the deadline
            # elapses and the result arrives later, stale-result protection
            # determines whether to record it.
            result: Optional[ConversationTurnResult] = None
            deadline_exceeded = False
            deadline_event = threading.Event()

            def _do_process() -> None:
                nonlocal result
                try:
                    result = self._process_turn_impl(
                        text=req.text,
                        source=req.source,
                        voice=req.voice,
                        expected_session_id=req.session_id,
                        expected_gen=req.generation_id,
                    )
                except Exception as exc:
                    log.error("[CM] Worker: error processing turn: %s", exc, exc_info=True)
                    result = self._error_result(source=req.source)
                finally:
                    deadline_event.set()

            proc_thread = threading.Thread(
                target=_do_process,
                name="nemo-cm-proc",
                daemon=True,
            )
            proc_thread.start()
            finished = deadline_event.wait(timeout=self._deadline_s)

            if not finished:
                # Request abandonment — not cancellation. The proc_thread
                # may still be running. Do NOT spawn a replacement.
                log.warning(
                    "[CM] Worker: response deadline (%.0fs) exceeded for request_id=%s "
                    "(request abandoned — NOT cancelled; worker may still be running).",
                    self._deadline_s, req.request_id[:8],
                )
                deadline_exceeded = True
                result = self._error_result(
                    source=req.source,
                    text="I took too long to respond. Please try again.",
                )

            if result is not None and req.result_callback is not None:
                try:
                    req.result_callback(result)
                except Exception as exc:
                    log.debug("[CM] Worker: callback error (ignored): %s", exc)

            try:
                self._request_queue.task_done()
            except ValueError:
                pass

        log.debug("[CM] Worker loop exited.")

    # ─────────────────────────────────────────────────────────────────────────
    # Core turn implementation
    # ─────────────────────────────────────────────────────────────────────────

    def _process_turn_impl(
        self,
        text:                str,
        source:              str,
        voice:               bool,
        expected_session_id: Optional[str] = None,
        expected_gen:        Optional[int]  = None,
    ) -> ConversationTurnResult:
        """
        Synchronous turn implementation.

        Pipeline:
        1. Obtain / create session.
        2. Stale detection (if called from worker with expectations).
        3. Inspect session state — handle WAITING_CONFIRMATION / WAITING_CLARIFICATION.
        4. Resolve contextual references (ContextEngine).
        5. Gather presence information (PresenceEngine — privacy-gated).
        6. Build conversation context (ConversationContextBuilder).
        7. Classify intent (IntentRouter).
        8. Route: conversational → ModelRouter, executable → AgentController.
        9. Record assistant turn.
        10. Return ConversationTurnResult.
        """
        # ── Step 1: Session ───────────────────────────────────────────────────
        session = self._get_or_create_session(source)

        # ── Step 2: Stale detection ────────────────────────────────────────────
        if expected_session_id is not None and session.session_id != expected_session_id:
            log.debug("[CM] Stale: session_id mismatch — discarding turn.")
            return self._stale_result(source=source)

        if expected_gen is not None and self._current_generation() != expected_gen:
            log.debug("[CM] Stale: generation mismatch — discarding turn.")
            return self._stale_result(source=source)

        request_id = uuid.uuid4().hex

        # Record user turn (before routing)
        try:
            session.add_turn(
                ConversationTurn(
                    role="user",
                    text=text[:8000],  # match models.py _MAX_TEXT_LEN
                    source=source,
                )
            )
        except Exception as exc:
            log.debug("[CM] Failed to record user turn: %s", exc)

        # ── Step 3: State-specific handling ──────────────────────────────────
        current_state = session.snapshot().state

        if current_state == ConversationState.WAITING_CONFIRMATION:
            return self._handle_confirmation_input(
                text=text, source=source, voice=voice,
                session=session, request_id=request_id,
            )

        if current_state == ConversationState.WAITING_CLARIFICATION:
            return self._handle_clarification_input(
                text=text, source=source, voice=voice,
                session=session, request_id=request_id,
            )

        # ── Step 3.5: Suggestion feedback (Slice 2F) ─────────────────────────
        # Evaluate ONLY when an active PRESENTED suggestion exists.
        # Priority: WAITING_CONFIRMATION / WAITING_CLARIFICATION (Step 3) are
        # already handled above and short-circuit — this code is never reached
        # while those states are active.
        #
        # Returns (handled=True, result)  → ACCEPTED or DISMISSED: return result.
        # Returns (handled=False, None)   → ABANDONED or no active PRESENTED ctx:
        #   continue to Step 4 with the original text.  The user's actual
        #   request is NOT consumed.
        fb_handled, fb_result = self._handle_presented_suggestion_feedback(
            text=text, source=source, voice=voice,
            session=session, request_id=request_id,
        )
        if fb_handled:
            return fb_result  # type: ignore[return-value]
        # ABANDONED or no PRESENTED ctx — fall through to normal pipeline.

        # ── Step 4: Reference resolution ──────────────────────────────────────
        resolved_text = self._resolve_references(text)


        # ── Step 5: Presence context (privacy-gated) ─────────────────────────
        presence_state, presence_context, task_context, activity = (
            self._gather_presence_context()
        )

        # ── Step 6: Build conversation context ──────────────────────────────
        snapshot = session.snapshot()
        conv_ctx = self._build_context(
            snapshot=snapshot,
            presence_state=presence_state,
            presence_context=presence_context,
            task_context=task_context,
            activity=activity,
        )

        privacy_level_str = _privacy_str(conv_ctx.privacy_level if conv_ctx else None)

        # ── Step 7: Intent classification ─────────────────────────────────────
        intent_result = self._classify(resolved_text)

        # ── Step 8: Route ─────────────────────────────────────────────────────
        if intent_result.intent in _CONVERSATIONAL_INTENTS:
            result = self._conversational_path(
                text=resolved_text,
                source=source,
                voice=voice,
                session=session,
                conv_ctx=conv_ctx,
                intent_result=intent_result,
                request_id=request_id,
                privacy_level_str=privacy_level_str,
            )
        else:
            result = self._executable_path(
                text=resolved_text,
                source=source,
                voice=voice,
                session=session,
                intent_result=intent_result,
                request_id=request_id,
                privacy_level_str=privacy_level_str,
            )

        # ── Step 9: Suggestion presentation (Slice 2D) ────────────────────────
        # Attempt to present a pending AUTHORIZED suggestion as text.
        # Answer-first: the suggestion is appended after the normal response.
        # At most one suggestion per response.  No-op if nothing is pending.
        presented_text = self._present_pending_suggestion(result.response_text)
        if presented_text is not result.response_text:
            result = dataclasses.replace(result, response_text=presented_text)

        # ── Step 10: Suggestion voice delivery (Slice 2E) ─────────────────────
        # Attempt voice delivery of a pending AUTHORIZED VOICE suggestion.
        # No-op if delivery_mode is not "voice", or VoiceEngine is unavailable.
        # Runs after Step 9 (2D text already handled TEXT mode suggestions).
        # Voice delivery is fire-and-forget: the TTS queue is non-blocking.
        self._present_pending_suggestion_voice()

        return result

    # ─────────────────────────────────────────────────────────────────────────
    # Confirmation flow
    # ─────────────────────────────────────────────────────────────────────────

    def _handle_confirmation_input(
        self,
        text: str,
        source: str,
        voice: bool,
        session: ConversationSession,
        request_id: str,
    ) -> ConversationTurnResult:
        """
        Handle user input when session is WAITING_CONFIRMATION.

        Only AFFIRMATIVES and NEGATIVES are interpreted as confirmation/cancellation.
        Any other input is treated as a new request that abandons the pending one.

        Confirmation UX semantics only — AgentController remains the
        authoritative execution gateway. The resumed request still goes through
        AgentController.handle().
        """
        normalized = text.strip().lower()

        stale_pending = False
        with self._pending_lock:
            pc = self._pending_confirm
            if pc is None or pc.session_id != session.session_id:
                # Stale pending — discard
                self._pending_confirm = None
                stale_pending = True

        if stale_pending:
            try:
                session.clear_pending_confirmation()
            except Exception:
                pass
            return self._process_turn_impl(
                text=text, source=source, voice=voice,
                expected_session_id=session.session_id,
            )

        # Check for cancellation
        for neg in _NEGATIVES:
            if normalized == neg or normalized.startswith(neg + " "):
                self._clear_pending(session)
                response = "Okay, I've cancelled that action."
                self._record_assistant_turn(session, response, source)
                return ConversationTurnResult(
                    response_text=response,
                    session_state=session.snapshot().state.value,
                    intent="general.chat",
                    confidence=1.0,
                    source=source,
                    needs_confirmation=False,
                    needs_clarification=False,
                    success=True,
                    privacy_level=_privacy_str(None),
                    session_id=session.session_id,
                    request_id=request_id,
                )

        # Check for affirmation
        for aff in _AFFIRMATIVES:
            if normalized == aff or normalized.startswith(aff + " "):
                return self._execute_confirmed_request(
                    session=session, source=source, voice=voice, request_id=request_id,
                )

        # Neither — treat as new request, abandon confirmation
        log.debug("[CM] WAITING_CONFIRMATION: unrecognised response, treating as new request.")
        self._clear_pending(session)
        try:
            session.clear_pending_confirmation()
        except Exception:
            pass
        # Re-enter normal pipeline for the new input
        return self._process_turn_impl(
            text=text, source=source, voice=voice,
            expected_session_id=session.session_id,
        )

    def _execute_confirmed_request(
        self,
        session:    ConversationSession,
        source:     str,
        voice:      bool,
        request_id: str,
    ) -> ConversationTurnResult:
        """
        Resume the pending request through AgentController.handle().

        AgentController's own safety gates remain authoritative.
        ConversationManager does NOT auto-authorize — the confirmed text
        goes back through AgentController's full 12-stage pipeline.
        """
        with self._pending_lock:
            pc = self._pending_confirm
            self._pending_confirm = None

        if pc is None or pc.session_id != session.session_id:
            try:
                session.clear_pending_confirmation()
            except Exception:
                pass
            return self._error_result(source=source, text="The pending action has expired.")

        try:
            session.clear_pending_confirmation()
        except Exception:
            pass
        log.debug("[CM] Executing confirmed request: %r", pc.request_text[:40])

        call_kwargs: Dict[str, Any] = dict(
            text=pc.request_text,
            source=source,
            voice=voice,
            session=session,
            request_id=request_id,
            privacy_level_str=_privacy_str(None),
            intent_str="",
            confidence=0.0,
            confirmed=True,
            confirmed_intent=pc.pending_intent,
        )
        if getattr(pc, "binding_metadata", None):
            call_kwargs["extra_metadata"] = dict(pc.binding_metadata)
        return self._call_agent_controller(**call_kwargs)

    # ─────────────────────────────────────────────────────────────────────────
    # Clarification flow
    # ─────────────────────────────────────────────────────────────────────────

    def _handle_clarification_input(
        self,
        text: str,
        source: str,
        voice: bool,
        session: ConversationSession,
        request_id: str,
    ) -> ConversationTurnResult:
        """
        Handle user input when session is WAITING_CLARIFICATION.

        If a new high-confidence unrelated intent arrives, the stale
        clarification is abandoned and the new request is processed normally.
        Otherwise the clarifying answer is combined with the original context.
        """
        stale_pending = False
        with self._pending_lock:
            pcl = self._pending_clarify
            if pcl is None or pcl.session_id != session.session_id:
                self._pending_clarify = None
                stale_pending = True

        if stale_pending:
            try:
                session.clear_pending_clarification()
            except Exception:
                pass
            return self._process_turn_impl(
                text=text, source=source, voice=voice,
                expected_session_id=session.session_id,
            )

        # Quick-classify the new input to decide whether to abandon
        new_intent = self._classify(text)
        if (
            new_intent.intent not in {pcl.partial_intent, "ambiguous", "unknown"}
            and new_intent.confidence >= _ABANDON_CLARIFICATION_CONFIDENCE
        ):
            log.debug(
                "[CM] WAITING_CLARIFICATION: new high-confidence intent %r — abandoning.",
                new_intent.intent,
            )
            self._clear_pending(session)
            try:
                session.clear_pending_clarification()
            except Exception:
                pass
            return self._process_turn_impl(
                text=text, source=source, voice=voice,
                expected_session_id=session.session_id,
            )

        # Treat the user's answer as clarification — combine with original
        combined = f"{pcl.original_text} {text}".strip()
        with self._pending_lock:
            self._pending_clarify = None
        try:
            session.clear_pending_clarification()
        except Exception:
            pass

        log.debug("[CM] Clarification resolved: %r", combined[:40])

        # Re-classify and route the combined command
        resolved = self._resolve_references(combined)
        intent_result = self._classify(resolved)

        if intent_result.intent in _CONVERSATIONAL_INTENTS:
            presence_state, presence_context, task_context, activity = (
                self._gather_presence_context()
            )
            snapshot = session.snapshot()
            conv_ctx = self._build_context(
                snapshot=snapshot,
                presence_state=presence_state,
                presence_context=presence_context,
                task_context=task_context,
                activity=activity,
            )
            return self._conversational_path(
                text=resolved,
                source=source,
                voice=voice,
                session=session,
                conv_ctx=conv_ctx,
                intent_result=intent_result,
                request_id=request_id,
                privacy_level_str=_privacy_str(conv_ctx.privacy_level if conv_ctx else None),
            )
        else:
            return self._executable_path(
                text=resolved,
                source=source,
                voice=voice,
                session=session,
                intent_result=intent_result,
                request_id=request_id,
                privacy_level_str=_privacy_str(None),
            )

    # ─────────────────────────────────────────────────────────────────────────
    # Conversational path
    # ─────────────────────────────────────────────────────────────────────────

    def _conversational_path(
        self,
        text:              str,
        source:            str,
        voice:             bool,
        session:           ConversationSession,
        conv_ctx:          Optional[Any],
        intent_result:     Any,
        request_id:        str,
        privacy_level_str: str,
    ) -> ConversationTurnResult:
        """
        Handle a conversational intent.

        Pipeline:
        1. CognitiveStrategyEngine.analyze() — derives capability hint.
        2. Map CognitiveDecision.thinking_profile → ModelCapability via _cse_to_capability().
        3. Build prompt from ConversationContext.
        4. Generate response via LLMEngine.ask_for_capability(capability, prompt).
           In AUTO routing mode this routes through ModelRouter (authoritative).
           In MANUAL mode LLMEngine falls back to its existing ask() path.
        5. Return result.

        ModelRouter integration:
        ConversationManager calls LLMEngine.ask_for_capability(capability, prompt).
        In AUTO mode: LLMEngine → ModelRouter.execute_routed() → ModelRouter.route()
        → provider inference. ModelRouter is the authoritative model-selection layer.
        In MANUAL mode: LLMEngine.ask_for_capability() delegates to LLMEngine.ask()
        internally — the existing provider-direct path, unchanged.

        Capability=None semantics:
        When _cse_to_capability() returns None (ThinkingProfile.FAST, no CSE, unknown),
        ask_for_capability(None, prompt) is called. LLMEngine line 873 handles this
        explicitly: isinstance(None, ModelCapability) == False → required_capabilities=set()
        → ModelRouter selects freely. This is NOT a bypass; it is the documented API.

        Privacy enforcement:
        The ConversationContext.prompt is already privacy-gated by
        ConversationContextBuilder. Presence context is excluded when
        BLOCKED/PRIVATE/SENSITIVE as appropriate. The user's text remains
        answerable under all privacy levels (Correction 1).
        """
        # CognitiveStrategy analysis (for conversational only).
        # Do NOT call for executable intents (AgentController does it internally).
        # The returned CognitiveDecision's thinking_profile is translated to a
        # ModelCapability hint by _cse_to_capability() and passed to ask_for_capability().
        _cognitive_decision = None
        if self._cse is not None:
            try:
                _cognitive_decision = self._cse.analyze(text, intent_result)
                log.debug(
                    "[CM] CognitiveStrategy: strategy=%s exec_mode=%s profile=%s",
                    getattr(_cognitive_decision, "strategy_type", "?"),
                    getattr(_cognitive_decision, "execution_mode", "?"),
                    getattr(getattr(_cognitive_decision, "thinking_profile", None), "value", "?"),
                )
            except Exception as exc:
                log.debug("[CM] CognitiveStrategy error (ignored): %s", exc)

        # Derive ModelCapability from CognitiveDecision — the architectural link
        # between CognitiveStrategyEngine and ModelRouter.
        _capability = _cse_to_capability(_cognitive_decision)
        log.debug("[CM] Capability hint: %s", _capability)

        # Build the prompt
        prompt = ""
        if conv_ctx is not None:
            prompt = conv_ctx.prompt
        if not prompt:
            # Fallback minimal prompt — should not normally occur
            prompt = text

        # Generate response via LLMEngine.ask_for_capability().
        # In AUTO mode: ConversationManager → LLMEngine.ask_for_capability()
        #               → ModelRouter.execute_routed() → ModelRouter.route()
        #               → provider inference.
        # In MANUAL mode: LLMEngine.ask_for_capability() delegates to LLMEngine.ask()
        #                 internally (existing behavior, unchanged).
        # NO direct-provider fallback is added here. Routing failures propagate
        # to the existing exception handler below, which returns a graceful error
        # result — not a bypass of ModelRouter.
        response_text = ""
        success = False

        if self._llm is not None:
            try:
                raw = self._llm.ask_for_capability(_capability, prompt)
                if raw and not str(raw).startswith("[LLM ERROR]"):
                    response_text = str(raw)
                    success = True
                elif raw and str(raw).startswith("[LLM ERROR]"):
                    log.debug("[CM] LLM returned error: %s", str(raw)[:80])
                    response_text = (
                        "I'm having trouble thinking right now. "
                        "Please try again in a moment."
                    )
                    success = False
                else:
                    response_text = (
                        "I'm not sure how to answer that right now."
                    )
                    success = False
            except Exception as exc:
                log.debug("[CM] LLM ask_for_capability() exception: %s", exc)
                response_text = (
                    "I encountered an error generating a response. "
                    "Please try again."
                )
                success = False
        else:
            response_text = (
                "I don't have a language model configured. "
                "Please set up an AI provider to enable conversational responses."
            )
            success = False

        # Handle ambiguous/unknown specially — offer clarification
        if intent_result.intent in {"ambiguous", "unknown"} and not response_text:
            response_text = "I'm not sure I understood that. Could you rephrase?"

        # Determine if clarification is needed
        needs_clarification = False
        if intent_result.intent == "ambiguous" and intent_result.confidence == 0.0:
            needs_clarification = True
            clarify_prompt = response_text or "I'm not sure I understood that. Could you rephrase?"
            try:
                session.set_pending_clarification(clarify_prompt)
            except Exception as _se:
                log.debug("[CM] set_pending_clarification error: %s", _se)
            with self._pending_lock:
                self._pending_clarify = _PendingClarification(
                    session_id=session.session_id,
                    original_text=text,
                    partial_intent=intent_result.intent,
                    source=source,
                    voice=voice,
                )
        else:
            # No state transition needed — add_turn already drove IDLE→ACTIVE.
            # If we were in WAITING_CLARIFICATION and resolved it, clear that state.
            try:
                if session.snapshot().state == ConversationState.WAITING_CLARIFICATION:
                    session.clear_pending_clarification()
            except Exception:
                pass

        self._record_assistant_turn(session, response_text, source)

        return ConversationTurnResult(
            response_text=response_text,
            session_state=session.snapshot().state.value,
            intent=intent_result.intent,
            confidence=intent_result.confidence,
            source=source,
            needs_confirmation=False,
            needs_clarification=needs_clarification,
            success=success,
            privacy_level=privacy_level_str,
            session_id=session.session_id,
            request_id=request_id,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Executable path
    # ─────────────────────────────────────────────────────────────────────────

    def _executable_path(
        self,
        text:              str,
        source:            str,
        voice:             bool,
        session:           ConversationSession,
        intent_result:     Any,
        request_id:        str,
        privacy_level_str: str,
    ) -> ConversationTurnResult:
        """
        Handle an executable intent.

        Routes through AgentController.handle() — the authoritative execution
        gateway. ConversationManager NEVER calls shell commands, pyautogui,
        or any provider directly.

        Does NOT call CognitiveStrategyEngine — AgentController does this
        internally (Correction: prevent double-analysis).
        """
        return self._call_agent_controller(
            text=text,
            source=source,
            voice=voice,
            session=session,
            request_id=request_id,
            privacy_level_str=privacy_level_str,
            intent_str=intent_result.intent,
            confidence=intent_result.confidence,
        )

    def _call_agent_controller(
        self,
        text:              str,
        source:            str,
        voice:             bool,
        session:           ConversationSession,
        request_id:        str,
        privacy_level_str: str,
        intent_str:        str,
        confidence:        float,
        confirmed:         bool = False,
        confirmed_intent:  str  = "",
        extra_metadata:    Optional[Dict[str, Any]] = None,
    ) -> ConversationTurnResult:
        """
        Build an AgentRequest and call AgentController.handle().

        This is the ONLY place ConversationManager touches AgentController.
        """
        try:
            from core.agent_controller import AgentRequest
        except ImportError:
            log.error("[CM] Cannot import AgentRequest — AgentController unavailable.")
            return self._error_result(source=source, text="Execution subsystem unavailable.")

        req_meta: Dict[str, Any] = {}
        if isinstance(extra_metadata, dict):
            req_meta.update(extra_metadata)
        req_meta.update({
            "session_id":  session.session_id,
            "request_id":  request_id,
            "conv_intent": intent_str[:64],
            "from_conversation_manager": True,
            "confirmed": confirmed,
            # Phase 25A (FIND-SEC-01): bind approval to the specific
            # pending intent captured at Stage 6.  Empty string means
            # no intent binding, which AgentController will reject.
            "confirmed_intent": confirmed_intent,
        })

        agent_req = AgentRequest(
            text=text,
            voice=voice,
            source=source,
            metadata=req_meta,
        )


        try:
            if self._runtime is not None:
                try:
                    agent_resp = self._agent_ctrl.handle(agent_req, runtime=self._runtime)
                except TypeError:
                    agent_resp = self._agent_ctrl.handle(agent_req)
            else:
                agent_resp = self._agent_ctrl.handle(agent_req)
        except Exception as exc:
            log.error("[CM] AgentController.handle() raised: %s", exc, exc_info=True)
            return self._error_result(
                source=source,
                text="The execution subsystem encountered an error.",
                intent=intent_str,
                confidence=confidence,
                session_id=session.session_id,
                request_id=request_id,
                privacy_level_str=privacy_level_str,
            )

        # Interpret AgentResponse
        response_text = getattr(agent_resp, "response", "") or ""
        needs_confirmation = bool(getattr(agent_resp, "needs_confirmation", False))
        needs_clarification = bool(getattr(agent_resp, "needs_clarification", False))
        success = bool(getattr(agent_resp, "success", False))

        # Update session state based on AgentController result
        if needs_confirmation:
            confirm_prompt = response_text or "Please confirm this action."
            try:
                session.set_pending_confirmation(confirm_prompt)
            except Exception as _se:
                log.debug("[CM] set_pending_confirmation error: %s", _se)
            # Store the pending request context (not secrets).
            # Phase 25A (FIND-SEC-01): also capture the pending_intent so it
            # can be echoed back as confirmed_intent on the resume turn.
            _resp_meta = getattr(agent_resp, "metadata", {}) or {}
            _pending_intent = _resp_meta.get("pending_intent", "")
            _binding_meta: Dict[str, Any] = {}
            for _bk in (
                "confirmation_token",
                "binding_id",
                "plan_id",
                "step_id",
                "operation_fingerprint",
                "manifest_id",
                "manifest_fingerprint",
                "manifest",
            ):
                if _bk in _resp_meta and _resp_meta[_bk] is not None:
                    _binding_meta[_bk] = _resp_meta[_bk]
            with self._pending_lock:
                self._pending_confirm = _PendingConfirmation(
                    session_id=session.session_id,
                    request_text=text,
                    source=source,
                    voice=voice,
                    pending_intent=_pending_intent,
                    binding_metadata=_binding_meta,
                )
        elif needs_clarification:
            clarify_prompt = response_text or "Please clarify your request."
            try:
                session.set_pending_clarification(clarify_prompt)
            except Exception as _se:
                log.debug("[CM] set_pending_clarification error: %s", _se)
            with self._pending_lock:
                self._pending_clarify = _PendingClarification(
                    session_id=session.session_id,
                    original_text=text,
                    partial_intent=intent_str,
                    source=source,
                    voice=voice,
                )
        else:
            # No explicit state transition needed — add_turn handles IDLE→ACTIVE.
            # Clear any stale pending states.
            try:
                curr_state = session.snapshot().state
                if curr_state == ConversationState.WAITING_CONFIRMATION:
                    session.clear_pending_confirmation()
                elif curr_state == ConversationState.WAITING_CLARIFICATION:
                    session.clear_pending_clarification()
            except Exception:
                pass

        self._record_assistant_turn(session, response_text, source)

        return ConversationTurnResult(
            response_text=response_text,
            session_state=session.snapshot().state.value,
            intent=intent_str,
            confidence=confidence,
            source=source,
            needs_confirmation=needs_confirmation,
            needs_clarification=needs_clarification,
            success=success,
            privacy_level=privacy_level_str,
            session_id=session.session_id,
            request_id=request_id,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Helper methods
    # ─────────────────────────────────────────────────────────────────────────

    def _get_or_create_session(self, source: str) -> ConversationSession:
        """Get the active session or create a new one. Handles expiry gracefully."""
        try:
            session = self._session_mgr.get_or_create_session(source=source)

            # Detect session rotation (expiry/reset) by comparing against last known ID
            rotated = False
            with self._session_id_lock:
                last_id = self._last_session_id
                new_id  = session.session_id
                if last_id is not None and new_id != last_id:
                    rotated = True
                self._last_session_id = new_id

            if rotated:
                # Session was rotated — bump generation and clear pending state
                self._increment_generation()
                with self._pending_lock:
                    self._pending_confirm = None
                    self._pending_clarify = None
                # Clear pending suggestion delivery state (Slice 2B)
                with self._pending_suggestion_lock:
                    self._pending_suggestion_ctx  = None
                    self._pending_suggestion_text = None
                    self._last_presented_suggestion_id = None
                log.debug("[CM] Session rotated (%s → %s) — generation bumped.", last_id[:8], new_id[:8])

            return session
        except Exception as exc:
            log.error("[CM] Session creation error: %s", exc)
            # Emergency fallback — bare ConversationSession
            from core.conversation.session import ConversationSession
            return ConversationSession(session_id=uuid.uuid4().hex, source=source)

    def _resolve_references(self, text: str) -> str:
        """Resolve contextual references (pronouns, 'it', etc.) via ContextEngine."""
        if self._ctx_engine is None:
            return text
        try:
            resolved = self._ctx_engine.resolve_references(text)
            if resolved != text:
                log.debug("[CM] resolve_references: %r → %r", text[:30], resolved[:30])
            return resolved
        except Exception as exc:
            log.debug("[CM] resolve_references error (returning original): %s", exc)
            return text

    def _gather_presence_context(self) -> tuple:
        """
        Gather current Presence state/context from PresenceEngine.

        Returns (presence_state, presence_context, task_context, activity).
        All items may be None if PresenceEngine is unavailable.
        ConversationContextBuilder handles None inputs gracefully.
        """
        if self._presence is None:
            return None, None, None, None
        try:
            presence_state   = self._presence.get_state()
            presence_context = self._presence.get_context()
            task_context     = self._presence.get_task_context()
            activity         = self._presence.get_activity()
            return presence_state, presence_context, task_context, activity
        except Exception as exc:
            log.debug("[CM] PresenceEngine gather error (ignored): %s", exc)
            return None, None, None, None

    def _build_context(
        self,
        snapshot,
        presence_state,
        presence_context,
        task_context,
        activity,
    ) -> Optional[Any]:
        """Build ConversationContext via ConversationContextBuilder."""
        try:
            return self._ctx_builder.build(
                snapshot=snapshot,
                presence_state=presence_state,
                presence_context=presence_context,
                task_context=task_context,
                activity=activity,
            )
        except Exception as exc:
            log.debug("[CM] ConversationContextBuilder error (ignored): %s", exc)
            return None

    def _classify(self, text: str) -> Any:
        """Classify intent. Never raises (IntentRouter guarantees this)."""
        try:
            return self._intent_router.classify(text)
        except Exception as exc:
            log.debug("[CM] IntentRouter error (using fallback): %s", exc)
            # Emergency fallback IntentResult-compatible object
            return _FallbackIntentResult(text)

    def _record_assistant_turn(
        self,
        session: ConversationSession,
        text:    str,
        source:  str,
    ) -> None:
        """Record the assistant's response as a turn in the session."""
        try:
            session.add_turn(
                ConversationTurn(
                    role="assistant",
                    text=text[:8000],
                    source=source,
                )
            )
        except Exception as exc:
            log.debug("[CM] Failed to record assistant turn: %s", exc)

    def _clear_pending(self, session: ConversationSession) -> None:
        """Clear all pending confirmation/clarification state (CM dicts + session state)."""
        with self._pending_lock:
            if self._pending_confirm and self._pending_confirm.session_id == session.session_id:
                self._pending_confirm = None
            if self._pending_clarify and self._pending_clarify.session_id == session.session_id:
                self._pending_clarify = None
        # Also transition session state
        try:
            curr = session.snapshot().state
            if curr == ConversationState.WAITING_CONFIRMATION:
                session.clear_pending_confirmation()
            elif curr == ConversationState.WAITING_CLARIFICATION:
                session.clear_pending_clarification()
        except Exception:
            pass

    def _current_generation(self) -> int:
        with self._gen_lock:
            return self._generation

    def _increment_generation(self) -> None:
        with self._gen_lock:
            self._generation += 1

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 2B — Suggestion delivery state management
    #
    # Infrastructure only — no delivery, TTS, LLM, or AgentController calls.
    # These methods manage the bounded _pending_suggestion_ctx lifecycle.
    # ─────────────────────────────────────────────────────────────────────────

    def _try_transition_suggestion(
        self,
        target: _SuggestionDeliveryState,
    ) -> bool:
        """
        Attempt to transition the pending suggestion to *target* state.

        Returns True if the transition succeeded. Returns False (safe failure)
        if:
        - There is no pending suggestion context.
        - The transition is invalid (per _is_valid_delivery_transition).
        - The suggestion has expired (lazy expiry evaluation).

        Thread-safe: acquires _pending_suggestion_lock internally.
        Does NOT call any external subsystem (no lock-during-call violations).
        """
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                return False

            # Lazy expiry check before attempting transition
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                if ctx.state not in _TERMINAL_DELIVERY_STATES:
                    old_state = ctx.state.value
                    ctx.state = _SuggestionDeliveryState.EXPIRED
                    log.debug(
                        "[CM-2B] Suggestion %s expired (was %s).",
                        ctx.suggestion_id[:16], old_state,
                    )
                return False

            if not _is_valid_delivery_transition(ctx.state, target):
                log.debug(
                    "[CM-2B] Invalid transition %s -> %s for %s.",
                    ctx.state.value, target.value, ctx.suggestion_id[:16],
                )
                return False

            ctx.state = target
            if target == _SuggestionDeliveryState.PRESENTED:
                ctx.delivered_at = time.time()
                self._last_presented_suggestion_id = ctx.suggestion_id
            return True

    def _create_suggestion_delivery_ctx(
        self,
        cooldown_key: str,
        delivery_mode: str,
        expires_at: float,
        session_id: str,
    ) -> bool:
        """
        Create a new _SuggestionDeliveryContext in ELIGIBLE state.

        Returns True if the context was created. Returns False (safe failure) if:
        - A non-terminal suggestion is already pending (at most 1 active).
        - The cooldown_key matches the last presented suggestion (duplicate).

        The context starts in ELIGIBLE, NOT INFERRED, because the Slice 1
        eligibility pipeline has already determined eligibility. The INFERRED
        state represents the moment SuggestionEngine created the suggestion
        (before CM ever sees it) — CM only acts on suggestions that have
        already passed the eligibility gates.

        Thread-safe: acquires _pending_suggestion_lock internally.
        """
        suggestion_id = f"{cooldown_key}:{time.time():.6f}"

        with self._pending_suggestion_lock:
            # Duplicate detection: same cooldown_key as last presented
            if (self._last_presented_suggestion_id is not None
                    and self._last_presented_suggestion_id.startswith(
                        f"{cooldown_key}:")):
                log.debug(
                    "[CM-2B] Duplicate suggestion skipped: %s "
                    "(last presented: %s).",
                    cooldown_key,
                    self._last_presented_suggestion_id[:24],
                )
                return False

            # Bounds check: at most 1 active (non-terminal) suggestion
            existing = self._pending_suggestion_ctx
            if existing is not None:
                # Lazy expiry on existing context
                if (existing.expires_at > 0.0
                        and time.time() > existing.expires_at):
                    if existing.state not in _TERMINAL_DELIVERY_STATES:
                        existing.state = _SuggestionDeliveryState.EXPIRED
                elif existing.state not in _TERMINAL_DELIVERY_STATES:
                    log.debug(
                        "[CM-2B] Cannot create: active suggestion %s "
                        "in state %s.",
                        existing.suggestion_id[:16],
                        existing.state.value,
                    )
                    return False

            self._pending_suggestion_ctx = _SuggestionDeliveryContext(
                suggestion_id=suggestion_id,
                cooldown_key=cooldown_key,
                state=_SuggestionDeliveryState.ELIGIBLE,
                delivery_mode=delivery_mode,
                expires_at=expires_at,
                session_id=session_id,
            )
            self._pending_suggestion_text = None
            log.debug(
                "[CM-2B] Created delivery context: %s "
                "(mode=%s, expires_at=%.1f).",
                suggestion_id[:24], delivery_mode, expires_at,
            )
            return True

    def _check_suggestion_expired(self) -> bool:
        """
        Lazily evaluate whether the pending suggestion has expired.

        Returns True if the suggestion was expired (or was already in a
        terminal state). Returns False if the suggestion is still live
        or there is no pending suggestion.

        Thread-safe: acquires _pending_suggestion_lock internally.
        """
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                return False
            if ctx.state in _TERMINAL_DELIVERY_STATES:
                return True
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug(
                    "[CM-2B] Suggestion %s lazily expired.",
                    ctx.suggestion_id[:16],
                )
                return True
            return False

    def _clear_pending_suggestion(self) -> None:
        """
        Unconditionally clear pending suggestion state.

        Used during shutdown and session rotation. Does NOT record a
        dismissal — abandonment is silent cleanup, not user feedback.

        Thread-safe: acquires _pending_suggestion_lock internally.
        """
        with self._pending_suggestion_lock:
            self._pending_suggestion_ctx  = None
            self._pending_suggestion_text = None

    def _get_pending_suggestion_ctx(
        self,
    ) -> Optional[_SuggestionDeliveryContext]:
        """
        Return the current pending suggestion context (or None).

        Performs lazy expiry evaluation before returning.
        Thread-safe: acquires _pending_suggestion_lock internally.
        """
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                return None
            # Lazy expiry
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                if ctx.state not in _TERMINAL_DELIVERY_STATES:
                    ctx.state = _SuggestionDeliveryState.EXPIRED
            return ctx

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 2C — Suggestion delivery authorization
    #
    # This method decides whether an ELIGIBLE suggestion may advance to
    # AUTHORIZED.  It does NOT deliver the suggestion.  Authorization and
    # presentation are separate concerns.
    #
    # Safety invariants:
    # - No LLM, ModelRouter, AgentController, CSE calls.
    # - No TTS, VoiceEngine, VoiceAdapter calls.
    # - No PresenceEngine.dismiss() or PresenceEngine.accept() calls.
    # - No UI output, no text appended to responses.
    # - No new thread, no new queue.
    # - Uses existing _pending_suggestion_lock for synchronisation.
    # - No lock held while calling external InterruptionPolicy.
    # ─────────────────────────────────────────────────────────────────────────

    def _authorize_pending_suggestion(self) -> bool:
        """
        Attempt to authorize the pending suggestion: ELIGIBLE → AUTHORIZED.

        Returns True if the suggestion was successfully authorized.
        Returns False (safe failure) if any authorization condition fails.

        Authorization conditions (all must pass):
            A1. Context exists.
            A2. Context is in ELIGIBLE state (non-terminal, correct phase).
            A3. Context has not expired (re-check at authorization time).
            A4. Context belongs to the current session.
            A5. ConversationManager is not WAITING_CONFIRMATION.
            A6. ConversationManager is not WAITING_CLARIFICATION.
            A7. Delivery mode is not SILENT.
            A8. Suggestion identity is still valid (not duplicate-suppressed).
            A9. InterruptionPolicy does not return NEVER.
                (external call — lock released during evaluation)
            A10. Post-policy revalidation: context still exists, still
                 ELIGIBLE, not expired, same session — prevents stale
                 authorization after concurrent mutation.

        Locking strategy:
            1. Acquire _pending_suggestion_lock → snapshot state.
            2. Release _pending_suggestion_lock.
            3. Snapshot _pending_lock state (confirm/clarify).
            4. Call external InterruptionPolicy (no CM lock held).
            5. Reacquire _pending_suggestion_lock → revalidate ALL conditions.
            6. Transition ELIGIBLE → AUTHORIZED only if still valid.

        Thread-safe. Never delivers. Never calls forbidden subsystems.
        """
        # ── Phase 1: Snapshot under lock ──────────────────────────────────────
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                log.debug("[CM-2C] Authorization: no pending context.")
                return False

            # A2: Must be ELIGIBLE
            if ctx.state != _SuggestionDeliveryState.ELIGIBLE:
                log.debug(
                    "[CM-2C] Authorization: wrong state %s (need ELIGIBLE).",
                    ctx.state.value,
                )
                return False

            # A3: Expiry re-check
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug(
                    "[CM-2C] Authorization: suggestion %s expired.",
                    ctx.suggestion_id[:16],
                )
                return False

            # A4: Session validity
            with self._session_id_lock:
                current_session = self._last_session_id

            if not ctx.session_id or ctx.session_id != current_session:
                log.debug(
                    "[CM-2C] Authorization: stale session %s (current=%s).",
                    ctx.session_id[:8] if ctx.session_id else "''",
                    current_session[:8] if current_session else "''",
                )
                return False

            # A7: SILENT cannot be authorized for user-facing delivery
            if ctx.delivery_mode == "silent":
                log.debug("[CM-2C] Authorization: SILENT delivery mode rejected.")
                return False

            # A8: Duplicate/presented suppression
            if (self._last_presented_suggestion_id is not None
                    and self._last_presented_suggestion_id.startswith(
                        f"{ctx.cooldown_key}:")):
                log.debug(
                    "[CM-2C] Authorization: duplicate suppression "
                    "(last presented: %s).",
                    self._last_presented_suggestion_id[:24],
                )
                return False

            # Snapshot values needed for external policy call
            snap_suggestion_id = ctx.suggestion_id
            snap_cooldown_key  = ctx.cooldown_key
            snap_session_id    = ctx.session_id
            snap_expires_at    = ctx.expires_at

        # ── Phase 2: Check pending confirm/clarify state (separate lock) ─────
        with self._pending_lock:
            in_confirmation  = self._pending_confirm is not None
            in_clarification = self._pending_clarify is not None

        # A5 / A6: Conversation state gate
        if in_confirmation:
            log.debug("[CM-2C] Authorization: blocked by WAITING_CONFIRMATION.")
            return False

        if in_clarification:
            log.debug("[CM-2C] Authorization: blocked by WAITING_CLARIFICATION.")
            return False

        # ── Phase 3: External policy call (NO CM LOCK HELD) ──────────────────
        # A9: InterruptionPolicy evaluation
        interruptibility = None
        try:
            if self._presence is not None:
                from core.presence import interruption_policy
                from core.presence.opportunity_models import Interruptibility

                try:
                    presence_state = self._presence.get_state()
                except Exception as exc:
                    log.debug("[CM-2C] Authorization: get_state() error: %s", exc)
                    return False

                try:
                    suggestion_obj = self._presence.get_suggestion()
                except Exception as exc:
                    log.debug("[CM-2C] Authorization: get_suggestion() error: %s", exc)
                    return False

                if suggestion_obj is None:
                    log.debug("[CM-2C] Authorization: no live suggestion for policy.")
                    return False

                hist = self._get_suggestion_history()
                if hist is None:
                    log.debug("[CM-2C] Authorization: SuggestionHistory unavailable.")
                    return False

                interruptibility = interruption_policy.compute_interruptibility(
                    suggestion=suggestion_obj,
                    state=presence_state,
                    history=hist,
                    config=None,
                )

                if interruptibility == Interruptibility.NEVER:
                    log.debug("[CM-2C] Authorization: InterruptionPolicy=NEVER.")
                    return False
            # If no presence engine, policy check is vacuously passed
            # (no policy to consult — authorization proceeds on remaining gates)
        except Exception as exc:
            log.debug("[CM-2C] Authorization: policy error: %s", exc)
            return False

        # ── Phase 4: Revalidate under lock (stale-authorization guard) ────────
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                log.debug("[CM-2C] Authorization: context cleared during policy call.")
                return False

            # Revalidate identity — must be the same suggestion we snapshotted
            if ctx.suggestion_id != snap_suggestion_id:
                log.debug(
                    "[CM-2C] Authorization: context replaced during policy call "
                    "(was %s, now %s).",
                    snap_suggestion_id[:16], ctx.suggestion_id[:16],
                )
                return False

            # Revalidate state — must still be ELIGIBLE
            if ctx.state != _SuggestionDeliveryState.ELIGIBLE:
                log.debug(
                    "[CM-2C] Authorization: state changed during policy call "
                    "(now %s).", ctx.state.value,
                )
                return False

            # Revalidate expiry
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug(
                    "[CM-2C] Authorization: expired during policy call (%s).",
                    ctx.suggestion_id[:16],
                )
                return False

            # Revalidate session
            with self._session_id_lock:
                current_session = self._last_session_id

            if ctx.session_id != current_session:
                log.debug(
                    "[CM-2C] Authorization: session rotated during policy call.")
                return False

            # ── All conditions passed — transition ELIGIBLE → AUTHORIZED ─────
            if not _is_valid_delivery_transition(
                ctx.state, _SuggestionDeliveryState.AUTHORIZED
            ):
                log.debug("[CM-2C] Authorization: invalid transition (unexpected).")
                return False

            ctx.state = _SuggestionDeliveryState.AUTHORIZED
            log.debug(
                "[CM-2C] Suggestion %s authorized (interruptibility=%s).",
                ctx.suggestion_id[:24],
                interruptibility,
            )
            return True

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 2D — Text delivery / presentation
    #
    # Consumes an AUTHORIZED suggestion and appends bounded suggestion text
    # to the current textual response.  The suggestion text is appended AFTER
    # the normal response (answer-first rule).
    #
    # Lifecycle: AUTHORIZED → PRESENTATION_PENDING → construct text →
    #            verify context → PRESENTED.
    #
    # Safety invariants:
    # - No LLM, ModelRouter, AgentController, CSE calls.
    # - No TTS, VoiceEngine, VoiceAdapter calls.
    # - No PresenceEngine.dismiss() or PresenceEngine.accept() calls.
    # - No new thread, no new queue.
    # - Uses existing _pending_suggestion_lock for synchronisation.
    # - TEXT delivery only.  SILENT: no presentation.  VOICE: not handled here.
    # - At most ONE suggestion per response.
    # - PRESENTED is set ONLY AFTER the text is actually committed.
    # ─────────────────────────────────────────────────────────────────────────

    def _present_pending_suggestion(self, response_text: str) -> str:
        """
        Attempt to present a pending AUTHORIZED suggestion as text.

        Returns *response_text* with the suggestion appended on success,
        or the original *response_text* unchanged on failure.

        Concurrency pattern (matches user specification):
            1. lock → 2. snapshot authorized context → 3. revalidate
               session/state/expiry → 4. transition to PRESENTATION_PENDING →
            5. release lock → 6. construct bounded text → 7. integrate into
               current response → 8. reacquire lock → 9. verify context is
               still the same → 10. transition to PRESENTED.

        Thread-safe.  Never calls forbidden subsystems.
        """
        # ── Step 1–4: Lock, snapshot, revalidate, transition ─────────────────
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                return response_text

            # Must be AUTHORIZED
            if ctx.state != _SuggestionDeliveryState.AUTHORIZED:
                return response_text

            # Re-check expiry
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug(
                    "[CM-2D] Presentation: suggestion %s expired.",
                    ctx.suggestion_id[:16],
                )
                return response_text

            # Session must still be current
            with self._session_id_lock:
                current_session = self._last_session_id

            if not ctx.session_id or ctx.session_id != current_session:
                log.debug(
                    "[CM-2D] Presentation: stale session %s (current=%s).",
                    ctx.session_id[:8] if ctx.session_id else "''",
                    current_session[:8] if current_session else "''",
                )
                return response_text

            # TEXT delivery only — SILENT and VOICE are not presented here
            if ctx.delivery_mode != "text":
                log.debug(
                    "[CM-2D] Presentation: delivery_mode=%s, not TEXT.",
                    ctx.delivery_mode,
                )
                return response_text

            # Check confirm/clarify state
            with self._pending_lock:
                in_confirmation = self._pending_confirm is not None
                in_clarification = self._pending_clarify is not None

            if in_confirmation:
                log.debug("[CM-2D] Presentation: blocked by WAITING_CONFIRMATION.")
                return response_text

            if in_clarification:
                log.debug("[CM-2D] Presentation: blocked by WAITING_CLARIFICATION.")
                return response_text

            # Transition AUTHORIZED → PRESENTATION_PENDING
            if not _is_valid_delivery_transition(
                ctx.state, _SuggestionDeliveryState.PRESENTATION_PENDING
            ):
                log.debug("[CM-2D] Presentation: invalid transition (unexpected).")
                return response_text

            ctx.state = _SuggestionDeliveryState.PRESENTATION_PENDING

            # Snapshot identity for post-construction verification
            snap_suggestion_id = ctx.suggestion_id
            snap_cooldown_key = ctx.cooldown_key
            snap_session_id = ctx.session_id

        # ── Steps 5–7: Release lock, construct text, integrate ───────────────
        # Build the suggestion text from the Suggestion object via PresenceEngine
        suggestion_text = None
        try:
            if self._presence is not None:
                suggestion_obj = self._presence.get_suggestion()
                if suggestion_obj is not None:
                    stype = getattr(suggestion_obj, "suggestion_type", None)
                    reason = getattr(suggestion_obj, "reason", "")
                    if stype is not None and reason:
                        suggestion_text = f"[Suggestion] {stype}: {reason}"
        except Exception as exc:
            log.debug("[CM-2D] Presentation: get_suggestion error: %s", exc)

        if suggestion_text is None:
            # Cannot construct text — roll back to AUTHORIZED
            with self._pending_suggestion_lock:
                ctx2 = self._pending_suggestion_ctx
                if (ctx2 is not None
                        and ctx2.suggestion_id == snap_suggestion_id
                        and ctx2.state == _SuggestionDeliveryState.PRESENTATION_PENDING):
                    ctx2.state = _SuggestionDeliveryState.AUTHORIZED
                    log.debug(
                        "[CM-2D] Presentation: rolled back to AUTHORIZED "
                        "(no suggestion text)."
                    )
            return response_text

        # Integrate: answer-first, suggestion appended after
        modified_response = f"{response_text}\n\n{suggestion_text}"

        # ── Steps 8–10: Reacquire lock, verify, transition to PRESENTED ──────
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                log.debug(
                    "[CM-2D] Presentation: context cleared during text construction."
                )
                return response_text

            # Verify identity — must be the same suggestion
            if ctx.suggestion_id != snap_suggestion_id:
                log.debug(
                    "[CM-2D] Presentation: context replaced during text "
                    "construction (was %s, now %s).",
                    snap_suggestion_id[:16], ctx.suggestion_id[:16],
                )
                return response_text

            # Must still be PRESENTATION_PENDING
            if ctx.state != _SuggestionDeliveryState.PRESENTATION_PENDING:
                log.debug(
                    "[CM-2D] Presentation: state changed during text "
                    "construction (now %s).", ctx.state.value,
                )
                return response_text

            # Re-check session
            with self._session_id_lock:
                current_session = self._last_session_id

            if ctx.session_id != current_session:
                log.debug(
                    "[CM-2D] Presentation: session rotated during text "
                    "construction."
                )
                return response_text

            # Re-check expiry
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug(
                    "[CM-2D] Presentation: expired during text construction."
                )
                return response_text

            # Transition PRESENTATION_PENDING → PRESENTED
            if not _is_valid_delivery_transition(
                ctx.state, _SuggestionDeliveryState.PRESENTED
            ):
                log.debug(
                    "[CM-2D] Presentation: invalid PRESENTED transition "
                    "(unexpected)."
                )
                return response_text

            ctx.state = _SuggestionDeliveryState.PRESENTED
            ctx.delivered_at = time.time()
            self._pending_suggestion_text = suggestion_text
            self._last_presented_suggestion_id = ctx.suggestion_id
            log.debug(
                "[CM-2D] Suggestion %s presented as text.",
                ctx.suggestion_id[:24],
            )

        return modified_response

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 2E — Voice delivery / presentation
    #
    # Consumes an AUTHORIZED VOICE suggestion and speaks it via VoiceEngine.
    # Runs AFTER _present_pending_suggestion() (Step 9) so TEXT mode has
    # already been handled; this method is a no-op for TEXT/SILENT modes.
    #
    # Lifecycle: AUTHORIZED → PRESENTATION_PENDING → speak() → PRESENTED
    #            AUTHORIZED → PRESENTATION_PENDING → [unavailable/busy] → ABANDONED
    #
    # Architecture decision — delivery boundary:
    #   ConversationManager calls VoiceEngine.speak() directly, NOT via
    #   VoiceAdapter._speak() (private).  VoiceEngine.speak() is the public
    #   delivery boundary for this proactive path.
    #
    #   CM holds a VoiceEngine reference via self._voice_engine, set by
    #   attach_voice_engine() or the voice_engine= constructor argument.
    #   This is the only way CM can reach VoiceEngine (it has no other path).
    #
    # Double-speak analysis:
    #   The normal voice response pipeline is:
    #       VoiceAdapter._speak()  →  VoiceEngine.speak()  (normal response TTS)
    #   The proactive suggestion pipeline is:
    #       CM._present_pending_suggestion_voice()  →  VoiceEngine.speak()
    #   These are SEPARATE utterances queued sequentially in VoiceEngine._tts_queue.
    #   The normal response TTS fires first (VoiceAdapter's callback runs before
    #   _process_turn_impl returns in synchronous path, or immediately after the
    #   worker delivers the result).  The suggestion TTS queues behind it.
    #   No double-speak: there is no duplication of the same text.
    #   The suggestion is a SEPARATE proactive voice utterance.
    #
    # Safety invariants:
    # - No LLM, ModelRouter, AgentController, CSE calls.
    # - No PresenceEngine.dismiss() or PresenceEngine.accept() calls.
    # - No new thread, no new queue.
    # - Public VoiceEngine API only: is_running, state, speak(priority=False).
    # - Do NOT access _is_speaking, _state, _tts_queue directly.
    # - Do NOT call interrupt(), start(), or use priority=True.
    # - PRESENTED means the speak() call was accepted (queued) by VoiceEngine.
    #   It does NOT mean TTS playback completed or the user heard the suggestion.
    # - Voice busy (SPEAKING state) → ABANDONED.  One attempt only.
    # - VoiceEngine not running → ABANDONED.  Do NOT call start().
    # - _pending_suggestion_lock NOT held while calling VoiceEngine.speak().
    # ─────────────────────────────────────────────────────────────────────────

    def _present_pending_suggestion_voice(self) -> None:
        """
        Attempt voice delivery of a pending AUTHORIZED VOICE suggestion.

        No-op when (suggestion remains AUTHORIZED):
        - No pending suggestion.
        - Suggestion is not AUTHORIZED.
        - Delivery mode is not "voice".
        - Session has rotated.
        - Suggestion has expired.
        - ConversationManager is WAITING_CONFIRMATION or WAITING_CLARIFICATION.
        - VoiceEngine is not attached (ve is None).
        - VoiceEngine is not running (is_running == False).
          → No delivery attempt is made.  Suggestion stays AUTHORIZED.
          → 2E MUST NOT call VoiceEngine.start().

        ABANDONED when a delivery attempt was made but could not complete:
        - VoiceEngine is busy (state == "speaking") — one attempt only.
        - VoiceEngine.speak() raised an exception.
        - No suggestion text could be constructed.

        PRESENTED semantics:
          PRESENTED means: VoiceEngine.speak() was called and returned without
          raising, according to the existing public API contract.
          NOTE: VoiceEngine.speak() does NOT guarantee audio delivery.
          Two silent-drop cases exist in the current implementation:
            (a) self._tts is None  → early return, nothing queued.
            (b) TTS queue full     → put_nowait raises queue.Full, which
                                     speak() catches and logs; no exception
                                     propagates to the caller.
          PRESENTED therefore means "public API invocation completed without
          exception" — not "audio was audibly played".

        Concurrency pattern (16-step per spec):
            Steps 1–9: Lock, snapshot, validate VE availability (is_running/busy
                       are checked here — before the state transition), transition
                       AUTHORIZED → PRESENTATION_PENDING, release lock.
            Step 10:   Build suggestion text outside the lock.
            Step 11:   Call VoiceEngine.speak(priority=False) — non-blocking.
            Steps 12–16: Reacquire lock, verify identity/session/state,
                          transition PRESENTATION_PENDING → PRESENTED on success.

        Thread-safe.  Never calls forbidden subsystems.  Never holds
        _pending_suggestion_lock while calling VoiceEngine.speak().
        """
        # ─────────────────────────────────────────────────────────────────────
        # Steps 1–10: Acquire lock, validate, check VE availability, transition,
        #             snapshot, release lock.
        #
        # IMPORTANT: VoiceEngine availability checks (ve is None, is_running)
        # are performed INSIDE the lock, BEFORE the AUTHORIZED →
        # PRESENTATION_PENDING transition.  If VE is not attached or not running
        # we return immediately without changing state — the suggestion stays
        # AUTHORIZED so a future turn can retry.
        # ─────────────────────────────────────────────────────────────────────
        with self._pending_suggestion_lock:
            # Step 1: Check there is a pending context.
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                return

            # Step 2: Must be AUTHORIZED.
            if ctx.state != _SuggestionDeliveryState.AUTHORIZED:
                return

            # Step 3: VOICE mode only.
            if ctx.delivery_mode != "voice":
                log.debug(
                    "[CM-2E] Delivery mode is %r (not 'voice') — skipping.",
                    ctx.delivery_mode,
                )
                return

            # Step 4: Verify session identity.
            with self._session_id_lock:
                current_session = self._last_session_id

            if not ctx.session_id or ctx.session_id != current_session:
                log.debug(
                    "[CM-2E] Stale session %s (current=%s) — skipping.",
                    ctx.session_id[:8] if ctx.session_id else "''",
                    current_session[:8] if current_session else "''",
                )
                return

            # Step 5: Check expiry.
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug(
                    "[CM-2E] Suggestion %s expired before voice delivery.",
                    ctx.suggestion_id[:16],
                )
                return

            # Step 6: Check confirmation/clarification state.
            with self._pending_lock:
                in_confirmation  = self._pending_confirm  is not None
                in_clarification = self._pending_clarify  is not None

            if in_confirmation:
                log.debug("[CM-2E] Blocked by WAITING_CONFIRMATION — skipping.")
                return

            if in_clarification:
                log.debug("[CM-2E] Blocked by WAITING_CLARIFICATION — skipping.")
                return

            # Step 7: Check VoiceEngine availability BEFORE transitioning state.
            #
            # "VoiceEngine not attached" or "VoiceEngine not running" means no
            # delivery attempt is made at all.  The suggestion stays AUTHORIZED
            # so a future turn may try again when the engine is ready.
            # 2E MUST NOT call VoiceEngine.start().
            ve = self._voice_engine
            if ve is None:
                # No VoiceEngine attached — no delivery attempt.  Stay AUTHORIZED.
                log.debug(
                    "[CM-2E] No VoiceEngine attached — no delivery attempt (AUTHORIZED stays)."
                )
                return

            try:
                ve_running = ve.is_running
            except Exception as exc:
                # Cannot inspect VE — no delivery attempt.  Stay AUTHORIZED.
                log.debug(
                    "[CM-2E] is_running check raised: %s — no delivery attempt (AUTHORIZED stays).",
                    exc,
                )
                return

            if not ve_running:
                # VoiceEngine is not started.  No delivery attempt.  Stay AUTHORIZED.
                log.debug(
                    "[CM-2E] VoiceEngine not running — no delivery attempt (AUTHORIZED stays)."
                )
                return

            # Step 8: Validate transition AUTHORIZED → PRESENTATION_PENDING.
            if not _is_valid_delivery_transition(
                ctx.state, _SuggestionDeliveryState.PRESENTATION_PENDING
            ):
                log.debug("[CM-2E] Invalid transition AUTHORIZED→PENDING (unexpected).")
                return

            # Step 9: Transition AUTHORIZED → PRESENTATION_PENDING.
            ctx.state = _SuggestionDeliveryState.PRESENTATION_PENDING

            # Step 10: Snapshot suggestion identity.
            snap_suggestion_id = ctx.suggestion_id
            snap_cooldown_key  = ctx.cooldown_key
            snap_session_id    = ctx.session_id

        # ─────────────────────────────────────────────────────────────────────
        # Lock released. Build suggestion text while NOT holding lock.
        # ─────────────────────────────────────────────────────────────────────
        voice_text: Optional[str] = None
        try:
            if self._presence is not None:
                suggestion_obj = self._presence.get_suggestion()
                if suggestion_obj is not None:
                    stype  = getattr(suggestion_obj, "suggestion_type", None)
                    reason = getattr(suggestion_obj, "reason", "")
                    if stype is not None and reason:
                        voice_text = f"[Suggestion] {stype}: {reason}"
        except Exception as exc:
            log.debug("[CM-2E] get_suggestion() error: %s", exc)

        if voice_text is None:
            # Cannot build text — roll back PRESENTATION_PENDING → AUTHORIZED.
            with self._pending_suggestion_lock:
                ctx2 = self._pending_suggestion_ctx
                if (ctx2 is not None
                        and ctx2.suggestion_id == snap_suggestion_id
                        and ctx2.state == _SuggestionDeliveryState.PRESENTATION_PENDING):
                    ctx2.state = _SuggestionDeliveryState.AUTHORIZED
                    log.debug(
                        "[CM-2E] Rolled back to AUTHORIZED (no voice text)."
                    )
            return

        # ─────────────────────────────────────────────────────────────────────
        # Step 11: Check voice-busy state via public VoiceEngine.state property.
        #
        # At this point: VE is attached and is_running == True (confirmed inside
        # the lock at Steps 7–8 above).  We now check whether VE is actively
        # playing TTS audio.
        #
        # Voice busy (state.value == "speaking"):
        #   A delivery attempt has begun (PRESENTATION_PENDING).
        #   Per spec: one attempt only → PRESENTATION_PENDING → ABANDONED.
        #
        # Any other state (idle, listening, processing, executing):
        #   Proceed to Step 12 — call speak().
        #
        # Public API only: ve.state property, compare .value string to avoid
        # importing VoiceState enum.  Do NOT access _is_speaking or _tts_queue.
        # ─────────────────────────────────────────────────────────────────────
        try:
            ve_state     = ve.state
            ve_state_val = getattr(ve_state, "value", str(ve_state))
        except Exception as exc:
            log.debug("[CM-2E] ve.state check raised: %s — ABANDONED.", exc)
            self._abandon_voice_delivery(snap_suggestion_id)
            return

        if ve_state_val == "speaking":
            # VoiceEngine is actively speaking.  One attempt only → ABANDONED.
            log.debug("[CM-2E] VoiceEngine SPEAKING (busy) — ABANDONED.")
            self._abandon_voice_delivery(snap_suggestion_id)
            return

        # ─────────────────────────────────────────────────────────────────────
        # Step 12: Call public VoiceEngine.speak(priority=False).
        # Non-blocking — queues text for TTS processing.
        # Does NOT hold _pending_suggestion_lock during this call.
        # ─────────────────────────────────────────────────────────────────────
        speak_accepted = False
        try:
            ve.speak(voice_text, priority=False)
            speak_accepted = True
            log.debug(
                "[CM-2E] VoiceEngine.speak() accepted for suggestion %s.",
                snap_suggestion_id[:24],
            )
        except TypeError:
            # Older VoiceEngine without priority kwarg — try positional only.
            try:
                ve.speak(voice_text)
                speak_accepted = True
                log.debug(
                    "[CM-2E] VoiceEngine.speak() accepted (no priority kwarg) "
                    "for suggestion %s.",
                    snap_suggestion_id[:24],
                )
            except Exception as exc:
                log.debug("[CM-2E] VoiceEngine.speak() (positional) raised: %s", exc)
        except Exception as exc:
            log.debug("[CM-2E] VoiceEngine.speak() raised: %s", exc)

        if not speak_accepted:
            # speak() raised an exception — delivery failed.
            # PRESENTATION_PENDING → ABANDONED.
            log.debug("[CM-2E] speak() raised — ABANDONED.")
            self._abandon_voice_delivery(snap_suggestion_id)
            return

        # ─────────────────────────────────────────────────────────────────────
        # Steps 12–16: Reacquire lock, verify identity/session/state,
        #              transition PRESENTATION_PENDING → PRESENTED.
        #
        # PRESENTED means: VoiceEngine.speak() was called and returned without
        # raising an exception, according to the existing public API contract.
        #
        # LIMITATION (documented — not a bug to fix here):
        # VoiceEngine.speak() does NOT guarantee audio delivery.  Two silent-drop
        # cases exist in the current implementation:
        #   (a) _tts is None (TTS backend not initialised) → early return.
        #   (b) TTS queue full (maxsize=32)               → put_nowait caught,
        #                                                    no exception raised.
        # In both cases speak() returns None normally and CM marks PRESENTED.
        # PRESENTED therefore means "public API invocation accepted per existing
        # contract" — NOT "audio was audibly played or confirmed by hardware".
        # See T-2E-31 for a regression test documenting this limitation.
        # ─────────────────────────────────────────────────────────────────────
        with self._pending_suggestion_lock:
            # Step 13: Verify context still exists.
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                log.debug("[CM-2E] Context cleared during speak() — not PRESENTED.")
                return

            # Step 14a: Verify suggestion identity.
            if ctx.suggestion_id != snap_suggestion_id:
                log.debug(
                    "[CM-2E] Suggestion replaced during speak() "
                    "(was %s, now %s) — not PRESENTED.",
                    snap_suggestion_id[:16], ctx.suggestion_id[:16],
                )
                return

            # Step 14b: Must still be PRESENTATION_PENDING.
            if ctx.state != _SuggestionDeliveryState.PRESENTATION_PENDING:
                log.debug(
                    "[CM-2E] State changed to %s during speak() — not PRESENTED.",
                    ctx.state.value,
                )
                return

            # Step 14c: Re-check session.
            with self._session_id_lock:
                current_session = self._last_session_id

            if ctx.session_id != current_session:
                log.debug("[CM-2E] Session rotated during speak() — not PRESENTED.")
                return

            # Step 14d: Re-check expiry.
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                ctx.state = _SuggestionDeliveryState.EXPIRED
                log.debug("[CM-2E] Expired during speak() — not PRESENTED.")
                return

            # Step 15: Transition PRESENTATION_PENDING → PRESENTED.
            if not _is_valid_delivery_transition(
                ctx.state, _SuggestionDeliveryState.PRESENTED
            ):
                log.debug("[CM-2E] Invalid transition PENDING→PRESENTED (unexpected).")
                return

            ctx.state    = _SuggestionDeliveryState.PRESENTED
            ctx.delivered_at = time.time()
            self._pending_suggestion_text        = voice_text
            self._last_presented_suggestion_id   = ctx.suggestion_id
            log.debug(
                "[CM-2E] Suggestion %s PRESENTED via voice (speak queued).",
                ctx.suggestion_id[:24],
            )
            # Step 16: Delivery complete.

    def _abandon_voice_delivery(self, snap_suggestion_id: str) -> None:
        """
        Transition PRESENTATION_PENDING → ABANDONED for the specified suggestion.

        Called when voice delivery cannot proceed (not running, busy, no engine,
        speak() failed, or no voice text).

        Safe to call without holding _pending_suggestion_lock — acquires it internally.
        Does NOT call PresenceEngine.dismiss(), accept(), or any forbidden system.
        Voice-busy ABANDONED is NOT a user dismissal.
        """
        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx
            if ctx is None:
                return
            if ctx.suggestion_id != snap_suggestion_id:
                # Different suggestion now — leave it alone.
                return
            if ctx.state != _SuggestionDeliveryState.PRESENTATION_PENDING:
                # Already transitioned elsewhere — leave it.
                return
            if not _is_valid_delivery_transition(
                ctx.state, _SuggestionDeliveryState.ABANDONED
            ):
                log.debug("[CM-2E] Cannot transition to ABANDONED (invalid).")
                return
            ctx.state = _SuggestionDeliveryState.ABANDONED
            log.debug(
                "[CM-2E] Suggestion %s ABANDONED (voice delivery did not proceed).",
                snap_suggestion_id[:24],
            )

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 2F — Suggestion feedback: ACCEPT / DISMISS / ABANDON
    #
    # Invoked from _process_turn_impl() Step 3.5, AFTER confirmation and
    # clarification checks (Step 3) and BEFORE reference resolution (Step 4).
    #
    # Safety invariants:
    # - No LLM, ModelRouter, AgentController, CSE, or AgentController calls.
    # - No TTS, VoiceEngine, VoiceAdapter calls.
    # - No execution of the suggestion whatsoever.  ACCEPTED ≠ EXECUTED.
    # - No modification of frozen components.
    # - PresenceEngine bridge (accept/dismiss) called OUTSIDE _pending_suggestion_lock.
    # - ABANDONED does NOT call PresenceEngine.dismiss().
    # - Deterministic phrase matching only (frozenset exact match after normalize).
    # - Voice and text use identical logic.
    # ─────────────────────────────────────────────────────────────────────────

    def _handle_presented_suggestion_feedback(
        self,
        text:       str,
        source:     str,
        voice:      bool,
        session:    "ConversationSession",
        request_id: str,
    ) -> tuple:
        """
        Evaluate user input as possible feedback for a PRESENTED suggestion.

        Returns
        -------
        (handled: bool, result: Optional[ConversationTurnResult])

        handled=True  → feedback was affirmative (ACCEPTED) or negative (DISMISSED).
                         result is a ConversationTurnResult to return immediately.
                         The caller MUST NOT continue to the normal pipeline.

        handled=False → no active PRESENTED suggestion, or feedback was unrelated
                         (ABANDONED).  result is None.
                         The caller MUST continue to Step 4 with the original text.
                         The user's actual request is NOT consumed.

        Concurrency pattern:
          1. Acquire _pending_suggestion_lock.
          2. Check ctx exists, state == PRESENTED, session matches, not expired.
          3. Snapshot cooldown_key and suggestion_id.
          4. Classify normalized text: affirmative / negative / unrelated.
          5. Transition state accordingly.
          6. Release _pending_suggestion_lock.
          7. Call PresenceEngine bridge (accept/dismiss) OUTSIDE the lock.
          8. Return (handled, result).

        ACCEPTED ≠ EXECUTED.  The accepted suggestion is recorded as accepted only.
        No AgentController, ActionDispatcher, or equivalent execution call is made.
        """
        normalized = _normalize_suggestion_feedback(text)

        # ── Phase 1: Acquire lock, inspect ctx, classify, transition ─────────
        snap_cooldown_key  = None
        snap_suggestion_id = None
        outcome            = None   # "affirmative" | "negative" | "unrelated" | None

        with self._pending_suggestion_lock:
            ctx = self._pending_suggestion_ctx

            # Guard 1: No active context → not our business.
            if ctx is None:
                return False, None

            # Guard 2: Must be PRESENTED.
            if ctx.state != _SuggestionDeliveryState.PRESENTED:
                return False, None

            # Guard 3: Session must match.
            if ctx.session_id != session.session_id:
                log.debug(
                    "[CM-2F] Stale context: session %s != %s — treating as ABANDONED.",
                    ctx.session_id[:8] if ctx.session_id else "''",
                    session.session_id[:8] if session.session_id else "''",
                )
                # Stale session → ABANDONED (silently, no PE call).
                if _is_valid_delivery_transition(
                    ctx.state, _SuggestionDeliveryState.ABANDONED
                ):
                    ctx.state = _SuggestionDeliveryState.ABANDONED
                return False, None

            # Guard 4: Expiry check.
            if ctx.expires_at > 0.0 and time.time() > ctx.expires_at:
                if _is_valid_delivery_transition(
                    ctx.state, _SuggestionDeliveryState.EXPIRED
                ):
                    ctx.state = _SuggestionDeliveryState.EXPIRED
                    log.debug(
                        "[CM-2F] Suggestion %s expired during feedback evaluation.",
                        ctx.suggestion_id[:16],
                    )
                return False, None

            # Classify (deterministic, no LLM).
            if normalized in _SUGGESTION_AFFIRMATIVES:
                outcome = "affirmative"
            elif normalized in _SUGGESTION_NEGATIVES:
                outcome = "negative"
            else:
                outcome = "unrelated"

            # Snapshot identity for PresenceEngine call (outside lock).
            snap_cooldown_key  = ctx.cooldown_key
            snap_suggestion_id = ctx.suggestion_id

            # Transition.
            if outcome == "affirmative":
                if _is_valid_delivery_transition(
                    ctx.state, _SuggestionDeliveryState.ACCEPTED
                ):
                    ctx.state = _SuggestionDeliveryState.ACCEPTED
                    log.debug(
                        "[CM-2F] Suggestion %s ACCEPTED (input=%r).",
                        snap_suggestion_id[:24], text[:40],
                    )
            elif outcome == "negative":
                if _is_valid_delivery_transition(
                    ctx.state, _SuggestionDeliveryState.DISMISSED
                ):
                    ctx.state = _SuggestionDeliveryState.DISMISSED
                    log.debug(
                        "[CM-2F] Suggestion %s DISMISSED (input=%r).",
                        snap_suggestion_id[:24], text[:40],
                    )
            else:
                # Unrelated — ABANDONED.
                if _is_valid_delivery_transition(
                    ctx.state, _SuggestionDeliveryState.ABANDONED
                ):
                    ctx.state = _SuggestionDeliveryState.ABANDONED
                    log.debug(
                        "[CM-2F] Suggestion %s ABANDONED (topic change, input=%r).",
                        snap_suggestion_id[:24], text[:40],
                    )
                # Fall through to normal pipeline — do NOT consume the user's request.
                return False, None

        # ── Phase 2: PresenceEngine bridge (outside lock) ────────────────────
        # ACCEPTED → PresenceEngine.accept(cooldown_key)
        # DISMISSED → PresenceEngine.dismiss(cooldown_key)
        # ABANDONED → no PE call (abandonment ≠ dismissal)
        if outcome == "affirmative":
            try:
                if self._presence is not None and snap_cooldown_key:
                    self._presence.accept(snap_cooldown_key)
                    log.debug(
                        "[CM-2F] PresenceEngine.accept(%r) called for %s.",
                        snap_cooldown_key, snap_suggestion_id[:24] if snap_suggestion_id else "",
                    )
            except Exception as exc:
                # Bridge failure is non-fatal — state already transitioned to ACCEPTED.
                log.debug("[CM-2F] PresenceEngine.accept() error (non-fatal): %s", exc)

            # Build ACCEPTED result.
            # ACCEPTED ≠ EXECUTED.  No AgentController or execution call.
            response = "Got it — I've noted your acceptance of the suggestion."
            self._record_assistant_turn(session, response, source)
            return True, ConversationTurnResult(
                response_text=response,
                session_state=session.snapshot().state.value,
                intent="suggestion.accepted",
                confidence=1.0,
                source=source,
                needs_confirmation=False,
                needs_clarification=False,
                success=True,
                privacy_level=_privacy_str(None),
                session_id=session.session_id,
                request_id=request_id,
            )

        elif outcome == "negative":
            try:
                if self._presence is not None and snap_cooldown_key:
                    self._presence.dismiss(snap_cooldown_key)
                    log.debug(
                        "[CM-2F] PresenceEngine.dismiss(%r) called for %s.",
                        snap_cooldown_key, snap_suggestion_id[:24] if snap_suggestion_id else "",
                    )
            except Exception as exc:
                # Bridge failure is non-fatal — state already transitioned to DISMISSED.
                log.debug("[CM-2F] PresenceEngine.dismiss() error (non-fatal): %s", exc)

            # Build DISMISSED result.
            response = "Okay, I've dismissed that suggestion."
            self._record_assistant_turn(session, response, source)
            return True, ConversationTurnResult(
                response_text=response,
                session_state=session.snapshot().state.value,
                intent="suggestion.dismissed",
                confidence=1.0,
                source=source,
                needs_confirmation=False,
                needs_clarification=False,
                success=True,
                privacy_level=_privacy_str(None),
                session_id=session.session_id,
                request_id=request_id,
            )

        # Should not reach here — all outcomes handled above.
        return False, None

    def _stale_result(self, source: str = "text") -> ConversationTurnResult:
        """Return an empty result for a discarded stale turn (session/generation mismatch)."""
        return ConversationTurnResult(
            response_text="",          # explicitly empty — stale discard
            session_state="active",
            intent="",
            confidence=0.0,
            source=source if source in {"text", "voice", "system"} else "text",
            needs_confirmation=False,
            needs_clarification=False,
            success=False,
            privacy_level="SAFE",
            session_id="",
            request_id=uuid.uuid4().hex,
        )

    def _error_result(
        self,
        source:            str = "text",
        text:              str = "An error occurred. Please try again.",
        intent:            str = "",
        confidence:        float = 0.0,
        session_id:        str = "",
        request_id:        str = "",
        privacy_level_str: str = "SAFE",
    ) -> ConversationTurnResult:
        """Build a safe error ConversationTurnResult."""
        return ConversationTurnResult(
            response_text=text or "An error occurred.",
            session_state="active",
            intent=intent,
            confidence=confidence,
            source=source if source in {"text", "voice", "system"} else "text",
            needs_confirmation=False,
            needs_clarification=False,
            success=False,
            privacy_level=privacy_level_str,
            session_id=session_id,
            request_id=request_id or uuid.uuid4().hex,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Phase 21E-D Slice 1 — Proactive Suggestion Eligibility Pipeline
    #
    # Safety invariants (ALL must hold at every code path):
    # 1. PresenceEngine remains advisory only. SUGGESTION_READY is not permission
    #    to speak, interrupt, execute, or confirm.
    # 2. No LLM, ModelRouter, CSE, or AgentController is called.
    # 3. No VoiceAdapter, VoiceEngine, or TTS is called.
    # 4. No new thread, daemon, or secondary queue is created.
    # 5. WAITING_CONFIRMATION and WAITING_CLARIFICATION states are never mutated.
    # 6. No lock held while calling external/frozen subsystems.
    # 7. All eligibility is determined using CURRENT state at evaluation time.
    # ─────────────────────────────────────────────────────────────────────────

    def _get_suggestion_history(self) -> Any:
        """
        Lazy-load CM-local SuggestionHistory for compute_interruptibility().

        This instance is owned by ConversationManager and is separate from
        the SuggestionHistory inside SuggestionEngine (frozen, inaccessible).
        It is used ONLY to satisfy InterruptionPolicy.compute_interruptibility()
        and to record suggestions that CM considers eligible in this session.

        Why a separate instance?
        SuggestionHistory lives in SuggestionEngine._history (private attribute).
        PresenceEngine exposes no public accessor for SuggestionEngine or its
        history. Modifying frozen components to add such an accessor is prohibited.

        Permissiveness classification — PERMISSIVE / STATE-DIVERGENT
        ------------------------------------------------------------
        The CM-local instance starts with zero dismissal history.

        This is PERMISSIVE, not conservative.

        SuggestionEngine._history is private and inaccessible through the
        existing frozen public APIs. CM therefore cannot observe dismissal counts
        recorded by the real SuggestionEngine history.

        In particular, InterruptionPolicy's repeated-dismissal rule:

            dismissal_count(cooldown_key) >= 2 -> Interruptibility.NEVER

        cannot trigger from the CM-local history unless CM itself records
        dismissals. Phase 21E-D Slice 1 has no delivery/dismissal feedback loop,
        so record_dismissed() is intentionally not called by CM.

        Consequence: a suggestion whose cooldown_key has been dismissed 2+ times
        in the real SuggestionEngine._history will NOT be suppressed by the
        CM-local InterruptionPolicy call — it may pass G7 and be marked eligible
        when the real engine would have returned NEVER.

        This is a known architectural limitation. Do NOT claim this is
        conservative or that it "errs toward safety." It errs toward allowing
        evaluation (permissive).
        """
        if self._suggestion_history is None:
            try:
                from core.presence.suggestion_history import SuggestionHistory
                self._suggestion_history = SuggestionHistory()
            except Exception as exc:
                log.debug("[CM] Could not load SuggestionHistory: %s", exc)
        return self._suggestion_history

    def _drain_suggestion_queue_once(self) -> None:
        """
        Retrieve all currently queued suggestion events, select at most ONE
        candidate by highest priority, evaluate its eligibility using CURRENT
        state, and re-queue the rest.

        Called by _worker_loop on each idle poll (queue.Empty on _request_queue).
        MUST NOT block — uses get_nowait() throughout.

        Priority selection
        ------------------
        SuggestionPriority is declared in ascending order:
            NONE < LOW < MEDIUM < HIGH < CRITICAL  (by enum declaration index)
        String comparison does not reflect this order, so we use the list index.
        This is the "existing contract" established by SuggestionPriority.from_confidence().
        If SuggestionPriority is unavailable, queue order (FIFO) is preserved.

        Safety
        ------
        - Does NOT deliver, speak, or execute anything.
        - WAITING_CONFIRMATION / WAITING_CLARIFICATION prevents processing;
          non-expired events are re-queued rather than lost.
        - No lock held while calling InterruptionPolicy or PresenceEngine.
        - At most one suggestion is evaluated per call cycle.
        """
        # Drain all currently queued events (non-blocking)
        pending: List[Any] = []
        while True:
            try:
                pending.append(self._suggestion_queue.get_nowait())
            except queue.Empty:
                break

        if not pending:
            return

        # Priority ordering: use enum declaration index (ascending = better)
        _priority_order: List[str] = ["NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL"]

        def _priority_rank(evt: Any) -> int:
            """Higher rank = higher priority."""
            try:
                from core.presence.suggestion_models import SuggestionPriority
                # Try to read priority from the event metadata first
                meta = getattr(evt, "metadata", {}) or {}
                pstr = meta.get("priority", "")
                if not pstr:
                    # Fall back to live suggestion
                    if self._presence is not None:
                        sug = self._presence.get_suggestion()
                        pstr = str(getattr(sug, "priority", "NONE"))
                try:
                    return _priority_order.index(pstr)
                except ValueError:
                    return 0
            except Exception:
                return 0

        # Select the event with the highest priority rank.
        # Stable sort preserves FIFO order within equal priority.
        if len(pending) > 1:
            pending.sort(key=_priority_rank, reverse=True)

        selected = pending[0]
        remainder = pending[1:]

        # Re-queue remaining events (bounded; silently drop if full)
        for evt in remainder:
            try:
                self._suggestion_queue.put_nowait(evt)
            except queue.Full:
                log.debug("[CM-D1] Re-queue overflow — dropping lower-priority event.")

        # Evaluate the selected candidate
        try:
            result = self._evaluate_suggestion_eligibility(selected)
            if result.eligible:
                log.debug(
                    "[CM-D1] Eligible suggestion: type=%s, priority=%s, "
                    "mode=%s, interruptibility=%s",
                    getattr(result.suggestion, "suggestion_type", "?"),
                    getattr(result.suggestion, "priority", "?"),
                    getattr(result.suggestion, "delivery_mode", "?"),
                    result.interruptibility,
                )
                # Record eligible in CM-local history for future interruptibility
                hist = self._get_suggestion_history()
                if hist is not None and result.suggestion is not None:
                    try:
                        hist.record_eligible(result.suggestion)
                    except Exception as exc:
                        log.debug("[CM-D1] history.record_eligible error: %s", exc)
            else:
                log.debug("[CM-D1] Suggestion rejected: %s", result.rejection_reason)
        except Exception as exc:
            log.debug("[CM-D1] _drain_suggestion_queue_once error: %s", exc)

    def _evaluate_suggestion_eligibility(self, event: Any) -> "_SuggestionEligibilityResult":
        """
        Evaluate whether a queued suggestion event passes all eligibility gates.

        Contract
        --------
        - event : A PresenceEvent (event_type == SUGGESTION_READY) received from
                  PresenceEngine.subscribe() via EventMonitor.
                  The PresenceEvent does NOT embed the Suggestion object directly;
                  the live Suggestion is retrieved via presence.get_suggestion().
        - Returns _SuggestionEligibilityResult (eligible=False on any failure).
        - Does NOT deliver, speak, confirm, or execute.
        - No LLM, ModelRouter, CSE, AgentController calls.
        - No TTS, VoiceAdapter, VoiceEngine calls.
        - No lock held while calling external subsystems.

        Gates (in order)
        ----------------
        G1. Event type check: only SUGGESTION_READY events are evaluated.
        G2. Session state gate: WAITING_CONFIRMATION / WAITING_CLARIFICATION
            prevents eligibility. Expired suggestions are dropped; live ones
            are re-queued rather than lost.
        G3. Presence check: self._presence must be set.
        G4. Suggestion retrieval: self._presence.get_suggestion() must return
            a non-None, non-NONE suggestion.
        G5. Expiry check: suggestion.is_expired() → reject.
        G6. Delivery mode: SILENT → reject from user-facing eligibility.
        G7. InterruptionPolicy: NEVER → reject.
        G8. Eligible. Record advisory result (no delivery).
        """
        from core.presence.models import PresenceEventType

        # ── G1: Only process SUGGESTION_READY events ──────────────────────────
        event_type = getattr(event, "event_type", None)
        if event_type != PresenceEventType.SUGGESTION_READY:
            return _SuggestionEligibilityResult(
                eligible=False,
                rejection_reason=f"unexpected event_type={event_type!r}",
            )

        # ── G2: Session state gate ─────────────────────────────────────────────
        # Do NOT hold _pending_lock or any CM lock while calling external systems.
        # Read pending state under lock, release lock before doing anything else.
        with self._pending_lock:
            in_confirmation   = self._pending_confirm is not None
            in_clarification  = self._pending_clarify is not None

        if in_confirmation or in_clarification:
            # Do not silently drop: attempt to re-queue if not expired.
            # We must first get the suggestion to check expiry.
            live_suggestion = None
            if self._presence is not None:
                try:
                    live_suggestion = self._presence.get_suggestion()
                except Exception:
                    pass

            # Check expiry only if we have a real suggestion
            is_expired = False
            if live_suggestion is not None and not getattr(live_suggestion, "is_none", lambda: True)():
                try:
                    is_expired = live_suggestion.is_expired()
                except Exception:
                    is_expired = False

            if not is_expired:
                # Retain in queue — do NOT alter user's confirmation/clarification state
                try:
                    self._suggestion_queue.put_nowait(event)
                except queue.Full:
                    pass  # queue still full — drop; bounded by design

            state_label = "WAITING_CONFIRMATION" if in_confirmation else "WAITING_CLARIFICATION"
            return _SuggestionEligibilityResult(
                eligible=False,
                rejection_reason=f"session in {state_label}",
            )

        # ── G3: Presence engine must be available ──────────────────────────────
        if self._presence is None:
            return _SuggestionEligibilityResult(
                eligible=False,
                rejection_reason="no presence engine",
            )

        # ── G4: Retrieve live Suggestion — NOT from event.metadata ────────────
        # PresenceEvent embeds only metadata strings, not the Suggestion object.
        # The authoritative live Suggestion is held by SuggestionEngine and
        # exposed via PresenceEngine.get_suggestion().
        try:
            suggestion = self._presence.get_suggestion()
        except Exception as exc:
            return _SuggestionEligibilityResult(
                eligible=False,
                rejection_reason=f"get_suggestion() error: {exc}",
            )

        if suggestion is None:
            return _SuggestionEligibilityResult(
                eligible=False,
                rejection_reason="get_suggestion() returned None",
            )

        # Reject SUGGESTION_NONE sentinel
        try:
            if suggestion.is_none():
                return _SuggestionEligibilityResult(
                    eligible=False,
                    suggestion=suggestion,
                    rejection_reason="suggestion is NONE sentinel",
                )
        except Exception:
            pass  # is_none() unavailable — continue; we check expiry next

        # ── G5: Expiry check ───────────────────────────────────────────────────
        try:
            if suggestion.is_expired():
                return _SuggestionEligibilityResult(
                    eligible=False,
                    suggestion=suggestion,
                    rejection_reason="suggestion expired",
                )
        except Exception as exc:
            # expires_at unavailable — conservative reject
            return _SuggestionEligibilityResult(
                eligible=False,
                suggestion=suggestion,
                rejection_reason=f"expiry check error: {exc}",
            )

        # ── G6: Delivery mode gate ─────────────────────────────────────────────
        # SILENT suggestions are not user-delivery eligible.
        # No delivery, TTS, or text output occurs here regardless.
        try:
            from core.presence.suggestion_models import DeliveryMode
            delivery_mode = getattr(suggestion, "delivery_mode", None)
            if delivery_mode == DeliveryMode.SILENT:
                return _SuggestionEligibilityResult(
                    eligible=False,
                    suggestion=suggestion,
                    rejection_reason="delivery_mode=SILENT",
                )
        except Exception as exc:
            log.debug("[CM-D1] delivery_mode check error: %s", exc)
            return _SuggestionEligibilityResult(
                eligible=False,
                suggestion=suggestion,
                rejection_reason=f"delivery_mode check error: {exc}",
            )

        # ── G7: InterruptionPolicy gate ────────────────────────────────────────
        # Use CURRENT presence state — do NOT hold any CM lock during this call.
        try:
            from core.presence import interruption_policy
            from core.presence.opportunity_models import Interruptibility

            try:
                presence_state = self._presence.get_state()
            except Exception as exc:
                return _SuggestionEligibilityResult(
                    eligible=False,
                    suggestion=suggestion,
                    rejection_reason=f"get_state() error: {exc}",
                )

            hist = self._get_suggestion_history()
            if hist is None:
                return _SuggestionEligibilityResult(
                    eligible=False,
                    suggestion=suggestion,
                    rejection_reason="SuggestionHistory unavailable",
                )

            interruptibility = interruption_policy.compute_interruptibility(
                suggestion=suggestion,
                state=presence_state,
                history=hist,
                config=None,
            )

            if interruptibility == Interruptibility.NEVER:
                return _SuggestionEligibilityResult(
                    eligible=False,
                    suggestion=suggestion,
                    rejection_reason="InterruptionPolicy=NEVER",
                    interruptibility=interruptibility,
                )

        except Exception as exc:
            return _SuggestionEligibilityResult(
                eligible=False,
                suggestion=suggestion,
                rejection_reason=f"InterruptionPolicy error: {exc}",
            )

        # ── G8: Eligible ───────────────────────────────────────────────────────
        # Advisory result only. No delivery, TTS, confirmation, or execution.
        return _SuggestionEligibilityResult(
            eligible=True,
            suggestion=suggestion,
            rejection_reason="",
            interruptibility=interruptibility,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _privacy_str(privacy_level: Optional[Any]) -> str:
    """Convert a PrivacyLevel-like object to a plain string safely."""
    if privacy_level is None:
        return "SAFE"
    try:
        return str(privacy_level.name) if hasattr(privacy_level, "name") else str(privacy_level)
    except Exception:
        return "SAFE"


class _FallbackIntentResult:
    """Emergency fallback when IntentRouter raises unexpectedly."""
    def __init__(self, text: str) -> None:
        self.intent     = "general.chat"
        self.confidence = 0.0
        self.reason     = "fallback"
        self.method     = "fallback"
        self.source     = "fallback"
        self.entities:  list = []
        self.metadata:  dict = {}
        self.classification_time_ms = 0.0
