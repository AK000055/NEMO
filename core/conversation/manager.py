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
    stored_at:    float = field(default_factory=time.time)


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

        log.debug("[CM] ConversationManager initialised.")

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

        self._started = False
        log.debug("[CM] Shutdown complete.")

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

        return self._call_agent_controller(
            text=pc.request_text,
            source=source,
            voice=voice,
            session=session,
            request_id=request_id,
            privacy_level_str=_privacy_str(None),
            intent_str="",
            confidence=0.0,
        )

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

        agent_req = AgentRequest(
            text=text,
            voice=voice,
            source=source,
            metadata={
                "session_id":  session.session_id,
                "request_id":  request_id,
                "conv_intent": intent_str[:64],
            },
        )

        try:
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
            # Store the pending request context (not secrets)
            with self._pending_lock:
                self._pending_confirm = _PendingConfirmation(
                    session_id=session.session_id,
                    request_text=text,
                    source=source,
                    voice=voice,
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
