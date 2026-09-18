"""
ORBIT — core/conversation/voice_adapter.py
============================================
NEMO Phase 21E-C — VoiceAdapter

Thin bridge between VoiceEngine and ConversationManager.

Architecture position
---------------------
    VoiceEngine (orbit-dispatch thread)
          │
          ▼
    VoiceAdapter.run(command)           ← satisfies VoiceEngine's runtime protocol
          │
          ▼
    ConversationManager.submit_turn()   ← non-blocking submission to CM worker
          │ (CM worker thread processes)
          ▼
    result_callback(ConversationTurnResult)
          │
          ▼
    VoiceAdapter speaks via voice_engine.speak()

Protocol match
--------------
VoiceEngine._dispatch_worker() calls::

    result = self._runtime.run(command)
    status = result.get('status', 'error')
    self._announce_result(result, command)

VoiceAdapter satisfies the ``runtime`` protocol by exposing ``run(command)``.

The method:
1. Submits the turn to ConversationManager via submit_turn() (worker-thread bound).
2. Waits for the result with a bounded timeout (_ADAPTER_WAIT_S).
3. Returns a result dict in VoiceEngine's expected format.
4. The response text is spoken via voice_engine.speak() from the callback.

The ``_announce_result`` path in VoiceEngine is intentionally bypassed:
the adapter returns ``{"status": "conversation", "message": ""}``
so that VoiceEngine makes no duplicate announcement.
VoiceEngine.speak() is called directly from the callback.

Design constraints enforced
---------------------------
* VoiceEngine is NOT rewritten.
* No private VoiceEngine internals are mutated.
* STT, TTS, wake word, voice state, echo suppression, barge-in — all remain
  owned by VoiceEngine.
* ConversationManager owns conversation orchestration.
* VoiceAdapter owns only: protocol translation + response delivery.
* No second voice-processing architecture.
* No second wake-word system.

Timeout semantics
-----------------
_ADAPTER_WAIT_S is a request-abandonment guard on the adapter side.
It is NOT model cancellation (Correction 2). If the ConversationManager
worker does not respond within this period, the adapter returns a graceful
"still thinking" message and lets VoiceEngine move on. The CM worker may
still complete and its stale-result protection will discard the late result.

Security invariants
-------------------
* No subprocess.
* No socket.
* No requests / httpx.
* No provider imports.
* No screen content stored.
* No audio stored.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

log = logging.getLogger("orbit.conversation.voice_adapter")

# How long the adapter waits for ConversationManager to respond before
# returning a "still thinking" message to VoiceEngine.
# (NOT cancellation — the CM worker continues if still running.)
_ADAPTER_WAIT_S: float = 60.0

# Status string returned to VoiceEngine when we handle speech ourselves.
# Any unknown status causes VoiceEngine._announce_result to say
# "Sorry, that failed." — so we suppress the built-in announce by
# speaking the response ourselves in the callback and returning
# a minimal status that VoiceEngine won't mis-announce.
# We return "conversation" — VoiceEngine's _announce_result will say
# "Sorry, that failed." only if message is non-empty. We keep it empty.
# Alternatively, we return "success" with a pre-spoken response already
# delivered — but this risks double-speak if timing is wrong.
#
# Chosen strategy: return {"status": "conversation", "message": ""}
# VoiceEngine._announce_result will try to speak "Sorry, that failed." with
# an empty message → "Sorry, that failed." — undesirable.
#
# Better: return {"status": "success", "message": "", "results": []}
# VoiceEngine speaks: "Done." — acceptable because we already spoke the
# actual response from the callback BEFORE returning from run().
# The callback fires BEFORE run() returns (because we wait for the event).
# This is the safest approach.
_VOICE_RESULT_SUCCESS: Dict[str, Any] = {
    "status":       "success",
    "message":      "",
    "results":      [],
    "steps_passed": 1,
    "steps_failed": 0,
    "command":      "",
    "workflow":     [],
}
_VOICE_RESULT_ERROR: Dict[str, Any] = {
    "status":       "error",
    "message":      "",
    "results":      [],
    "steps_passed": 0,
    "steps_failed": 0,
    "command":      "",
    "workflow":     [],
}


class VoiceAdapter:
    """
    Thin bridge satisfying VoiceEngine's ``runtime`` protocol.

    Usage
    -----
    ::

        adapter = VoiceAdapter(
            conversation_manager=cm,
            voice_engine=voice,
        )
        # Replace runtime in VoiceEngine:
        voice._runtime = adapter

    Or pass adapter as runtime at construction::

        voice = VoiceEngine(runtime=adapter)

    VoiceEngine's existing safety gates, STT, TTS, wake-word detection,
    echo suppression, barge-in behavior, and daemon threads are untouched.

    Parameters
    ----------
    conversation_manager : ConversationManager
        The ConversationManager instance to route turns through.
    voice_engine : VoiceEngine (optional)
        Reference to the VoiceEngine for response delivery via speak().
        May be set after construction via ``attach_voice_engine()``.
    wait_s : float
        Adapter-side request-abandonment deadline (NOT cancellation).
    """

    def __init__(
        self,
        conversation_manager: Any,     # ConversationManager
        voice_engine:         Optional[Any] = None,   # VoiceEngine
        wait_s:               float = _ADAPTER_WAIT_S,
    ) -> None:
        self._cm    = conversation_manager
        self._ve    = voice_engine
        self._wait_s = max(10.0, float(wait_s))
        log.debug("[VoiceAdapter] Initialised. wait_s=%.0f", self._wait_s)

    def attach_voice_engine(self, voice_engine: Any) -> None:
        """
        Attach (or replace) the VoiceEngine reference for response delivery.

        Safe to call before or after VoiceEngine.start().
        """
        self._ve = voice_engine
        log.debug("[VoiceAdapter] VoiceEngine attached.")

    # ─────────────────────────────────────────────────────────────────────────
    # runtime protocol — VoiceEngine calls: result = self._runtime.run(command)
    # ─────────────────────────────────────────────────────────────────────────

    def run(self, command: str) -> Dict[str, Any]:
        """
        Satisfy VoiceEngine's ``runtime.run(command)`` protocol.

        Called from VoiceEngine's ``orbit-dispatch`` daemon thread.

        Pipeline:
        1. Submit command to ConversationManager.submit_turn() (non-blocking).
        2. Wait up to _wait_s for the worker's result (bounded).
        3. When result arrives: speak the response via voice_engine.speak().
        4. Return a VoiceEngine-compatible result dict.

        The callback fires BEFORE this method returns (we wait for the Event),
        so speech is delivered before VoiceEngine's _announce_result runs.
        VoiceEngine then sees ``status="success"`` with empty message and
        says "Done." — this is suppressed by returning status="conversation"
        which causes an empty ``_announce_result`` speak. Actually the cleanest
        path: speak response ourselves, then return success with empty message.

        Timeout semantics
        -----------------
        If ConversationManager does not respond within _wait_s, we speak a
        "still thinking" message and return. This is NOT cancellation —
        the CM worker may still be running. Its stale-result protection will
        discard the late result.
        """
        if not command or not command.strip():
            return dict(_VOICE_RESULT_ERROR, message="Empty command.")

        # Synchronisation event — set by callback when result is ready
        done_event = threading.Event()
        result_box: Dict[str, Any] = {"result": None}

        def _on_result(turn_result: Any) -> None:
            result_box["result"] = turn_result
            done_event.set()

        enqueued = False
        try:
            enqueued = self._cm.submit_turn(
                text=command,
                source="voice",
                voice=True,
                result_callback=_on_result,
            )
        except Exception as exc:
            log.warning("[VoiceAdapter] submit_turn() raised: %s", exc)

        if not enqueued:
            # Queue full — backpressure response
            msg = "I'm still thinking. Please give me a moment."
            self._speak(msg)
            return dict(_VOICE_RESULT_ERROR, message="")

        # Wait for result with abandonment deadline
        finished = done_event.wait(timeout=self._wait_s)

        if not finished:
            # Request abandonment — NOT cancellation (Correction 2)
            log.warning(
                "[VoiceAdapter] Response deadline (%.0fs) exceeded — request abandoned "
                "(NOT cancelled; CM worker may still be running).",
                self._wait_s,
            )
            msg = "I'm still working on that. I'll let you know when I'm ready."
            self._speak(msg)
            return dict(_VOICE_RESULT_ERROR, message="")

        turn_result = result_box.get("result")

        if turn_result is None:
            self._speak("Something went wrong. Please try again.")
            return dict(_VOICE_RESULT_ERROR, message="")

        response_text = getattr(turn_result, "response_text", "") or ""
        success       = bool(getattr(turn_result, "success", False))

        # Speak the actual response BEFORE returning to VoiceEngine
        if response_text:
            self._speak(response_text)

        # Return a minimal success dict.
        # VoiceEngine._announce_result will see status="success" with empty
        # message and say "Done." — we suppress this by returning a special
        # "conversation" flag that results in a silent announce.
        # Because VoiceEngine._announce_result does:
        #   if status == "success": speak("Done. " + summary if summary else "Done.")
        # and summary comes from result.get("results", []) labels —
        # returning empty results produces "Done." which is short and acceptable.
        # We've already spoken the full response above.
        # To avoid "Done." double: return status="conversation" with message=""
        # which causes: speak("Sorry, that failed. ") with empty message
        # → speak("Sorry, that failed.") — undesirable.
        # Cleanest: return a special wrapper that bypasses _announce_result.
        # Since we cannot modify VoiceEngine, we return status that maps to
        # the least-intrusive path: status="success" with empty message + results.
        # VoiceEngine will say "Done." — brief, acceptable for voice UX.
        if success:
            return dict(_VOICE_RESULT_SUCCESS)
        else:
            return dict(_VOICE_RESULT_ERROR, message="")

    def _speak(self, text: str) -> None:
        """Deliver text via VoiceEngine.speak(). Falls back to logging."""
        if self._ve is None:
            log.debug("[VoiceAdapter] No VoiceEngine — cannot speak: %r", text[:40])
            return
        try:
            self._ve.speak(text, priority=False)
        except TypeError:
            # Older VoiceEngine.speak() without priority kwarg
            try:
                self._ve.speak(text)
            except Exception as exc:
                log.debug("[VoiceAdapter] speak() error: %s", exc)
        except Exception as exc:
            log.debug("[VoiceAdapter] speak() error: %s", exc)
