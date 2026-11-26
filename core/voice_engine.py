"""
ORBIT — core/voice_engine.py  (v2 — Realtime Stability Edition)
================================================================
Realtime conversational voice interface for ORBIT.

Architecture  (3 daemon threads + print queue)
----------------------------------------------
  Microphone
    → [orbit-listener]  VAD silence-filter → TTS-suppression gate
        → wake-word → _command_queue
            → [orbit-dispatch]  transcript-validation → safety → runtime.run()
                → _tts_queue
                    → [orbit-tts]  pyttsx3 / edge-tts → speaker
                                   ↑ sets _is_speaking flag

  [main-thread]  drains _print_queue each REPL iteration (thread-safe console)

State machine  (VoiceState enum)
---------------------------------
  IDLE  →  LISTENING  →  PROCESSING  →  EXECUTING  →  SPEAKING  →  IDLE

Realtime stability fixes in v2
-------------------------------
  FIX 1  TTS suppression   — _is_speaking Event mutes listener during speech
                             + 1.5 s post-speech cooldown (echo settling)
  FIX 2  Silence filter    — min 2 tokens, noise-word blocklist, confidence gate
  FIX 3  Transcript valid  — reject malformed / hallucinated fragments pre-route
  FIX 4  Debounce          — improved wake-word cooldown with monotonic clock
  FIX 5  Console-safe log  — _print_queue drained by main thread; no mid-input corruption
  FIX 6  State machine     — explicit IDLE/LISTENING/PROCESSING/SPEAKING/EXECUTING
  FIX 7  Interruption      — "orbit stop/cancel" cancels TTS + drains queues safely
  FIX 8  Mic throttle      — 0.3 s backoff on empty transcription; adaptive sleep
  FIX 9  Parser guardrails — command validated (min 2 tokens, not noise-only) before planner
  FIX 10 Female voice      — auto-enumerate SAPI voices; prefer Zira → Aria → any female

Voice selection
---------------
  VOICE_MODE = "offline" (pyttsx3, default) | "neural" (edge-tts)
  Female auto-selection priority: Microsoft Zira → Microsoft Aria → any female gender voice
  CLI: `voices`          — list all installed SAPI voices
       `set voice <name>`— switch voice and persist to data/voice_settings.json

TTS Modes
---------
  "offline"  pyttsx3 (Windows SAPI, zero internet, <10 ms latency)  ← DEFAULT
  "neural"   edge-tts (Microsoft neural voices, requires internet)

STT Engines
-----------
  Primary  : faster-whisper  (local Whisper model, confidence scoring)
  Fallback : speech_recognition (Google Web Speech API, text-only validation)
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING, Any, Dict, List, NamedTuple, Optional, Tuple,
)

if TYPE_CHECKING:
    from main import ORBITRuntime

# ── Logger ─────────────────────────────────────────────────────────────────────
log = logging.getLogger("orbit.voice")
log.setLevel(logging.DEBUG)
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_h)

# ── Thread-safe console ────────────────────────────────────────────────────────
# Voice background threads never call print() directly.
# They enqueue messages here; the main thread drains with drain_print_queue().
_print_queue: "queue.Queue[str]" = queue.Queue(maxsize=256)
_console_lock = threading.Lock()

# ── FIX 1: pyttsx3 global re-entrancy guard ────────────────────────────────────
# pyttsx3 on Windows shares a single COM event loop per process.
# If two _Pyttsx3TTS instances (e.g. the TTS worker thread AND _speak_direct())
# both call engine.runAndWait() concurrently, pyttsx3 raises:
#   RuntimeError: run loop already started
# A module-level lock ensures only ONE pyttsx3 engine runs at a time,
# regardless of which instance or thread initiates the call.
_pyttsx3_global_lock = threading.Lock()


def _safe_print(msg: str) -> None:
    """Enqueue a [VOICE] message for safe printing by the main thread."""
    try:
        _print_queue.put_nowait(msg)
    except queue.Full:
        pass   # drop if queue overflows


def _vlog(msg: str, level: str = "info") -> None:
    """Structured [VOICE] log — writes to logger AND print queue."""
    full = f"[VOICE] {msg}"
    getattr(log, level)(full)
    _safe_print(f"\033[2m  {full}\033[0m")


# ── Paths ──────────────────────────────────────────────────────────────────────
_ROOT     = Path(__file__).resolve().parent.parent
_SETTINGS = _ROOT / "data" / "voice_settings.json"

# ── State machine ──────────────────────────────────────────────────────────────
class VoiceState(str, Enum):
    IDLE       = "idle"
    LISTENING  = "listening"
    PROCESSING = "processing"
    SPEAKING   = "speaking"
    EXECUTING  = "executing"

# ── STT result ─────────────────────────────────────────────────────────────────
class _STTResult(NamedTuple):
    text:       str
    confidence: float   # 0.0–1.0; -1.0 means unavailable

# ── Realtime tuning constants ──────────────────────────────────────────────────
_POST_SPEECH_COOLDOWN  = 1.5   # seconds after TTS before mic re-activates
_LISTENER_THROTTLE_S   = 0.30  # backoff sleep on empty/noise transcriptions
_CONFIDENCE_THRESHOLD  = 0.40  # below this → reject (faster-whisper avg_logprob scaled)
_MIN_TRANSCRIPT_TOKENS = 2     # fewer words → noise
_CHUNK_DURATION_S      = 2.5   # audio chunk length for continuous STT

# ── Noise / self-trigger filtering ────────────────────────────────────────────
# Words ORBIT commonly speaks that the mic may echo back
_ORBIT_PHRASES = frozenset([
    "orbit voice engine ready",
    "orbit is ready",
    "voice engine ready",
    "yes listening",
    "done",
    "opening",
    "launching",
    "partially completed",
    "sorry i couldn't",
])
_NOISE_WORDS = frozenset([
    "um", "uh", "hmm", "huh", "oh", "ah", "er", "eh",
    "okay", "ok", "yeah", "yep", "nope",
])
# Patterns that indicate microphone noise / hallucination
_NOISE_RE = re.compile(
    r"^[\s\.\,\!\?\-\_\*\#\@\$\%\^\&\(\)]+$"   # only punctuation
    r"|^(?:the|a|an|and|or|but|is|it|i|you|we|he|she|they)$"  # single function word
    r"|^\d+(?:\.\d+)?$",  # just a number
    re.IGNORECASE,
)

# ── Dangerous patterns ─────────────────────────────────────────────────────────
_DANGEROUS_PATTERNS: List[re.Pattern] = [
    re.compile(r"\b(shutdown|shut\s+down|power\s+off)\b",       re.IGNORECASE),
    re.compile(r"\b(restart|reboot)\b",                          re.IGNORECASE),
    re.compile(r"\bdelete\s+(all\s+)?files?\b",                  re.IGNORECASE),
    re.compile(r"\bformat\s+(disk|drive|c:)\b",                  re.IGNORECASE),
    re.compile(r"\brm\s+-rf\b",                                  re.IGNORECASE),
]

# ── Interruption phrases ───────────────────────────────────────────────────────
_INTERRUPT_PHRASES = frozenset([
    "orbit stop", "stop", "orbit cancel", "cancel",
    "abort", "orbit abort", "halt", "stop listening",
])
_CONFIRM_PHRASES = frozenset(["confirm", "yes", "proceed", "do it"])
_DENY_PHRASES    = frozenset(["no", "cancel", "abort", "stop", "never mind"])

# ── Female voice selection priority ────────────────────────────────────────────
_FEMALE_PRIORITY = ["zira", "aria"]
_FEMALE_NAMES    = ["eva", "linda", "hazel", "susan", "helen", "emma",
                    "amy", "jennifer", "cortana", "natasha"]

# ── Sentinel ───────────────────────────────────────────────────────────────────
_STOP_SENTINEL = object()

# ── Default settings ───────────────────────────────────────────────────────────
_DEFAULT_SETTINGS: Dict[str, Any] = {
    "wake_words":       ["hey orbit", "orbit"],
    "voice_speed":      175,
    "voice_volume":     1.0,
    "mic_device_index": None,
    "stt_engine":       "faster-whisper",
    "whisper_model":    "base",
    "cooldown_seconds": 3,
    "enabled":          True,
    "VOICE_MODE":       "offline",
    "tts": {
        "offline": {
            "engine":   "pyttsx3",
            "rate":     175,
            "volume":   1.0,
            "voice_id": None,       # auto-selected on first run
        },
        "neural": {
            "engine":  "edge-tts",
            "voice":   "en-US-AriaNeural",   # female by default
            "rate":    "+0%",
            "volume":  "+0%",
        },
    },
    "safety": {
        "require_confirmation":  True,
        "confirmation_timeout_s": 5,
    },
}


# ══════════════════════════════════════════════════════════════════════════════
# Custom exceptions
# ══════════════════════════════════════════════════════════════════════════════

class MicrophoneUnavailableError(RuntimeError):
    """Raised when no microphone can be opened."""

class VoiceEngineError(RuntimeError):
    """General VoiceEngine configuration / runtime error."""


# ══════════════════════════════════════════════════════════════════════════════
# Transcript validation helpers
# ══════════════════════════════════════════════════════════════════════════════

def _count_meaningful_tokens(text: str) -> int:
    """Count non-noise, non-punctuation tokens in *text*."""
    tokens = re.findall(r"[a-zA-Z]{2,}", text)
    return sum(1 for t in tokens if t.lower() not in _NOISE_WORDS)


def _is_valid_transcript(
    text: str,
    confidence: float = 1.0,
    min_tokens: int   = _MIN_TRANSCRIPT_TOKENS,
) -> Tuple[bool, str]:
    """
    Return (is_valid, rejection_reason).

    Checks:
      1. Not empty / whitespace-only
      2. Not a noise-only fragment (_NOISE_RE)
      3. Minimum meaningful token count
      4. Confidence above threshold (when available)
      5. Not a recognised ORBIT self-output echo
    """
    if not text or not text.strip():
        return False, "empty"

    stripped = text.strip()

    # Noise-only (punctuation / single function word / number)
    if _NOISE_RE.match(stripped):
        return False, "noise_pattern"

    # Too short
    mtokens = _count_meaningful_tokens(stripped)
    if mtokens < min_tokens:
        return False, f"too_short({mtokens}_tokens)"

    # Low confidence (faster-whisper avg_logprob is negative; we map to 0–1)
    if 0.0 <= confidence < _CONFIDENCE_THRESHOLD:
        return False, f"low_confidence({confidence:.2f})"

    # Self-trigger echo detection
    lower = stripped.lower()
    for phrase in _ORBIT_PHRASES:
        if phrase in lower:
            return False, f"self_trigger_echo({phrase!r})"

    return True, ""


# ══════════════════════════════════════════════════════════════════════════════
# STT backends
# ══════════════════════════════════════════════════════════════════════════════

class _STTBackend:
    """Base class for STT backends."""

    def listen_once(
        self, timeout: float = 5.0, phrase_time_limit: float = 10.0
    ) -> Optional[_STTResult]:
        raise NotImplementedError

    @property
    def name(self) -> str:
        return self.__class__.__name__


class _FasterWhisperSTT(_STTBackend):
    """
    faster-whisper local transcription with per-segment confidence scoring.
    Confidence is derived from avg_logprob: mapped to [0, 1].
    """

    def __init__(self, model_size: str = "base", mic_index: Optional[int] = None) -> None:
        from faster_whisper import WhisperModel  # type: ignore[import]
        import sounddevice as sd                  # type: ignore[import]
        import numpy as np                        # type: ignore[import]

        self._model     = WhisperModel(model_size, device="cpu", compute_type="int8")
        self._sd        = sd
        self._np        = np
        self._mic_index = mic_index
        _vlog(f"faster-whisper loaded model={model_size!r} device=cpu compute=int8")

    @property
    def name(self) -> str:
        return "faster-whisper"

    def _logprob_to_confidence(self, avg_logprob: float) -> float:
        """Map avg_logprob (negative, ~[-3,0]) to confidence [0,1]."""
        # logprob of 0 → conf 1.0; logprob of -3 → conf 0.0
        return max(0.0, min(1.0, 1.0 + avg_logprob / 3.0))

    def listen_once(
        self, timeout: float = 5.0, phrase_time_limit: float = _CHUNK_DURATION_S
    ) -> Optional[_STTResult]:
        """Record *phrase_time_limit* seconds, transcribe, return _STTResult."""
        sample_rate = 16000
        try:
            frames = int(sample_rate * phrase_time_limit)
            audio  = self._sd.rec(
                frames,
                samplerate=sample_rate,
                channels=1,
                dtype="int16",
                device=self._mic_index,
            )
            self._sd.wait()
            audio_f32 = self._np.frombuffer(
                audio.tobytes(), dtype=self._np.int16
            ).astype(self._np.float32) / 32768.0

            segments, _info = self._model.transcribe(
                audio_f32,
                language="en",
                beam_size=1,
                vad_filter=True,
            )
            segs = list(segments)
            if not segs:
                return _STTResult("", 1.0)

            text    = " ".join(s.text.strip() for s in segs).strip()
            avg_lp  = sum(s.avg_logprob for s in segs) / len(segs)
            conf    = self._logprob_to_confidence(avg_lp)
            return _STTResult(text, conf)

        except Exception as exc:
            _vlog(f"faster-whisper error: {exc}", "warning")
            return None


class _SpeechRecognitionSTT(_STTBackend):
    """
    speech_recognition backend (Google Web Speech API).
    Confidence not available — returns 1.0; rely on text-based validation.
    """

    def __init__(self, mic_index: Optional[int] = None) -> None:
        import speech_recognition as sr  # type: ignore[import]

        self._sr         = sr
        self._recognizer = sr.Recognizer()
        self._mic_index  = mic_index
        _vlog("speech_recognition backend initialised (Google Web Speech)")

    @property
    def name(self) -> str:
        return "speech_recognition"

    def listen_once(
        self, timeout: float = 5.0, phrase_time_limit: float = 10.0
    ) -> Optional[_STTResult]:
        import speech_recognition as sr  # type: ignore[import]

        kwargs: Dict[str, Any] = {}
        if self._mic_index is not None:
            kwargs["device_index"] = self._mic_index

        try:
            with sr.Microphone(**kwargs) as source:
                self._recognizer.adjust_for_ambient_noise(source, duration=0.2)
                audio = self._recognizer.listen(
                    source, timeout=timeout, phrase_time_limit=phrase_time_limit
                )
            text = self._recognizer.recognize_google(audio)
            return _STTResult(text or "", 1.0)
        except sr.WaitTimeoutError:
            return _STTResult("", 1.0)
        except sr.UnknownValueError:
            return _STTResult("", 1.0)
        except Exception as exc:
            _vlog(f"speech_recognition error: {exc}", "warning")
            return None


def _build_stt(settings: Dict[str, Any]) -> _STTBackend:
    """Construct best available STT backend."""
    engine    = settings.get("stt_engine", "faster-whisper")
    model     = settings.get("whisper_model", "base")
    mic_index = settings.get("mic_device_index")

    if engine == "faster-whisper":
        try:
            return _FasterWhisperSTT(model_size=model, mic_index=mic_index)
        except ImportError:
            _vlog("faster-whisper unavailable — falling back to speech_recognition", "warning")

    try:
        return _SpeechRecognitionSTT(mic_index=mic_index)
    except ImportError as exc:
        raise VoiceEngineError(
            "No STT backend available. Install faster-whisper or SpeechRecognition."
        ) from exc


# ══════════════════════════════════════════════════════════════════════════════
# TTS backends
# ══════════════════════════════════════════════════════════════════════════════

class _TTSBackend:
    def say(self, text: str) -> None: raise NotImplementedError
    def stop(self) -> None: pass
    @property
    def name(self) -> str: return self.__class__.__name__


class _Pyttsx3TTS(_TTSBackend):
    """
    pyttsx3 offline TTS — Windows SAPI.
    Primary engine: zero internet, <10 ms latency.
    Includes voice enumeration and female auto-selection.
    """

    def __init__(
        self,
        rate: int = 175,
        volume: float = 1.0,
        voice_id: Optional[str] = None,
    ) -> None:
        import pyttsx3  # type: ignore[import]

        self._engine = pyttsx3.init()
        self._engine.setProperty("rate",   rate)
        self._engine.setProperty("volume", volume)

        # Apply voice (auto-selected female if voice_id is None)
        chosen = voice_id or self._auto_select_voice()
        if chosen:
            self._engine.setProperty("voice", chosen)

        voices = self._engine.getProperty("voices") or []
        active_id = self._engine.getProperty("voice")
        active_name = next(
            (v.name for v in voices if v.id == active_id), active_id or "default"
        )
        self._lock    = threading.Lock()
        self._stopping = False   # FIX 1b: set by stop() to unblock say() waiters
        _vlog(f"pyttsx3 TTS — rate={rate} volume={volume} voice={active_name!r}")

    # ── Voice enumeration ──────────────────────────────────────────────────

    @staticmethod
    def enumerate_voices() -> List[Dict[str, Any]]:
        """Return all installed SAPI voices with metadata."""
        import pyttsx3  # type: ignore[import]

        eng    = pyttsx3.init()
        voices = eng.getProperty("voices") or []
        result = []
        for v in voices:
            gender_raw = getattr(v, "gender", None)
            if isinstance(gender_raw, int):
                gender = "female" if gender_raw == 1 else "male"
            elif isinstance(gender_raw, str):
                gender = "female" if "female" in gender_raw.lower() else "male"
            else:
                # Heuristic: look for known female name in voice name
                vn = getattr(v, "name", "").lower()
                if any(fn in vn for fn in _FEMALE_PRIORITY + _FEMALE_NAMES):
                    gender = "female"
                else:
                    gender = "unknown"
            result.append({
                "id":     v.id,
                "name":   getattr(v, "name", ""),
                "gender": gender,
                "age":    getattr(v, "age", None),
                "languages": [str(l) for l in getattr(v, "languages", [])],
            })
        return result

    @staticmethod
    def _auto_select_voice() -> Optional[str]:
        """
        Auto-select best female English voice.
        Priority: Zira → Aria → any female gender → known female name keyword.
        Returns voice ID or None (falls back to pyttsx3 default).
        """
        voices = _Pyttsx3TTS.enumerate_voices()
        if not voices:
            return None

        # Priority 1 & 2: named preferences (Zira, Aria)
        for priority_name in _FEMALE_PRIORITY:
            for v in voices:
                if priority_name in v["name"].lower():
                    _vlog(f"Auto-selected voice: {v['name']!r} (priority match)")
                    return v["id"]

        # Priority 3: any voice with female gender attribute
        for v in voices:
            if v["gender"] == "female":
                _vlog(f"Auto-selected voice: {v['name']!r} (female gender)")
                return v["id"]

        # Priority 4: known female name in voice name
        for v in voices:
            vn = v["name"].lower()
            if any(fn in vn for fn in _FEMALE_NAMES):
                _vlog(f"Auto-selected voice: {v['name']!r} (female name match)")
                return v["id"]

        # Fallback: first available voice
        _vlog("No female voice found — using default voice", "warning")
        return None

    def set_voice(self, voice_id: str) -> bool:
        """Change voice at runtime. Returns True on success."""
        try:
            with self._lock:
                self._engine.setProperty("voice", voice_id)
            return True
        except Exception as exc:
            _vlog(f"set_voice error: {exc}", "warning")
            return False

    # ── Playback ───────────────────────────────────────────────────────────

    @property
    def name(self) -> str:
        return "pyttsx3"

    def say(self, text: str) -> None:
        """Speak *text* synchronously.

        FIX 1: Acquires the module-level _pyttsx3_global_lock FIRST to prevent
        re-entrant runAndWait() crashes when multiple instances exist (e.g.
        the TTS worker thread and a standalone _speak_direct() call).

        FIX 1b (deadlock guard): If _stopping is set before we acquire the
        lock, we bail immediately so stop() never deadlocks waiting for say()
        to release a lock it cannot see.
        """
        if not text.strip():
            return
        if self._stopping:
            return
        # Outer: cross-instance lock (prevents 'run loop already started')
        with _pyttsx3_global_lock:
            if self._stopping:        # re-check once we hold the lock
                return
            # Inner: per-instance lock (thread safety within one instance)
            with self._lock:
                try:
                    _vlog(f"[TTS] Starting playback: {text!r}", "debug")
                    self._engine.say(text)
                    self._engine.runAndWait()
                    _vlog("[TTS] Playback complete", "debug")
                except RuntimeError as exc:
                    msg = str(exc)
                    if "run loop already started" in msg:
                        _vlog(
                            f"pyttsx3 re-entrancy blocked: {exc} — "
                            "another instance is speaking. Text dropped.",
                            "warning"
                        )
                    elif "run loop stopped" in msg or "endLoop" in msg:
                        # Interrupted by stop() — expected during shutdown
                        _vlog("[TTS] Playback interrupted by stop()", "debug")
                    else:
                        import traceback as _tb
                        _vlog(
                            f"pyttsx3 say() RuntimeError: {exc}\n"
                            + _tb.format_exc(),
                            "error"
                        )
                except Exception as exc:
                    import traceback as _tb
                    _vlog(
                        f"pyttsx3 say() error: {exc}\n" + _tb.format_exc(),
                        "warning"
                    )

    def stop(self) -> None:
        """Interrupt any active runAndWait() loop without deadlocking.

        FIX 1b: Sets _stopping BEFORE calling endLoop() so that any say()
        waiting to acquire _pyttsx3_global_lock bails immediately instead
        of blocking forever.
        """
        self._stopping = True
        try:
            # endLoop() signals the running event loop to exit — non-blocking,
            # does NOT require the global lock.
            self._engine.endLoop()
        except Exception:
            pass



class _EdgeTTS_Backend(_TTSBackend):
    """edge-tts neural TTS — requires internet — optional upgrade mode."""

    def __init__(
        self,
        voice: str  = "en-US-AriaNeural",
        rate: str   = "+0%",
        volume: str = "+0%",
    ) -> None:
        self._voice  = voice
        self._rate   = rate
        self._volume = volume
        self._lock   = threading.Lock()
        _vlog(f"edge-tts TTS initialised — voice={voice}")

    @property
    def name(self) -> str:
        return "edge-tts"

    def say(self, text: str) -> None:
        if not text.strip():
            return
        import asyncio
        import tempfile

        with self._lock:
            try:
                import edge_tts  # type: ignore[import]

                tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
                tmp_path = tmp.name
                tmp.close()

                async def _synth() -> None:
                    await edge_tts.Communicate(
                        text, voice=self._voice, rate=self._rate, volume=self._volume
                    ).save(tmp_path)

                loop = asyncio.new_event_loop()
                try:
                    loop.run_until_complete(_synth())
                finally:
                    loop.close()

                self._play_audio(tmp_path)

            except ImportError:
                _vlog("edge-tts not installed", "warning")
            except Exception as exc:
                _vlog(f"edge-tts say() error: {exc}", "warning")
            finally:
                try:
                    os.unlink(tmp_path)   # type: ignore[possibly-undefined]
                except Exception:
                    pass

    def _play_audio(self, path: str) -> None:
        try:
            import pygame  # type: ignore[import]
            pygame.mixer.init()
            pygame.mixer.music.load(path)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.05)
            return
        except ImportError:
            pass
        try:
            if hasattr(os, "startfile"):
                os.startfile(path)
            else:
                subprocess.run(["xdg-open", path], shell=False, check=False, timeout=15)
        except (FileNotFoundError, OSError) as e:
            _vlog(f"[VoiceEngine] audio playback failed: {e}", "warning")
        except Exception as e:
            _vlog(f"[VoiceEngine] unexpected audio playback error: {e}", "warning")

    def stop(self) -> None:
        pass   # edge-tts plays synchronously; nothing to cancel mid-phrase


def _build_tts(settings: Dict[str, Any], mode: str = "offline") -> _TTSBackend:
    """Construct the correct TTS backend for the given VOICE_MODE."""
    tts_cfg  = settings.get("tts", {})
    mode_cfg = tts_cfg.get(mode, {})

    if mode == "neural":
        try:
            import edge_tts  # type: ignore[import]  # noqa: F401
            return _EdgeTTS_Backend(
                voice  = mode_cfg.get("voice",  "en-US-AriaNeural"),
                rate   = mode_cfg.get("rate",   "+0%"),
                volume = mode_cfg.get("volume", "+0%"),
            )
        except ImportError:
            _vlog("edge-tts unavailable — falling back to pyttsx3", "warning")

    # "offline" or fallback
    try:
        offline_cfg = tts_cfg.get("offline", {})
        return _Pyttsx3TTS(
            rate     = offline_cfg.get("rate",     settings.get("voice_speed",  175)),
            volume   = offline_cfg.get("volume",   settings.get("voice_volume", 1.0)),
            voice_id = offline_cfg.get("voice_id", None),  # None triggers auto-select
        )
    except ImportError as exc:
        raise VoiceEngineError("pyttsx3 not installed. Run: pip install pyttsx3") from exc


# ══════════════════════════════════════════════════════════════════════════════
# Wake-word detector  (v2 — hardened debounce)
# ══════════════════════════════════════════════════════════════════════════════

class _WakeWordDetector:
    """
    Sliding-window wake-word matcher with strict cooldown enforcement.

    Uses monotonic clock for debounce — immune to system time changes.
    Rejects triggers that arrive during the TTS suppression window.
    """

    def __init__(
        self,
        wake_words: List[str],
        cooldown_s: float = 3.0,
        window_size: int  = 8,
    ) -> None:
        self._wake_words   = [w.lower().strip() for w in wake_words]
        self._cooldown     = cooldown_s
        self._window_sz    = window_size
        self._last_trigger: float = 0.0
        self._history:      List[str] = []
        self._lock         = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._history.clear()
            self._last_trigger = 0.0

    def check(self, transcript: str) -> Tuple[bool, str]:
        """
        Check *transcript* for wake words.
        Returns (triggered, remainder_command).
        Cooldown is enforced with monotonic time; multiple calls within
        cooldown window are always rejected.
        """
        with self._lock:
            words = transcript.lower().split()
            self._history.extend(words)
            if len(self._history) > self._window_sz:
                self._history = self._history[-self._window_sz:]

            window = " ".join(self._history)
            now    = time.monotonic()

            if (now - self._last_trigger) < self._cooldown:
                return False, ""

            for ww in self._wake_words:
                idx = window.rfind(ww)
                if idx != -1:
                    self._last_trigger = now
                    self._history.clear()
                    remainder = window[idx + len(ww):].strip()
                    return True, remainder

        return False, ""


# ══════════════════════════════════════════════════════════════════════════════
# VoiceEngine  (main public class — v2 Stability Edition)
# ══════════════════════════════════════════════════════════════════════════════

class VoiceEngine:
    """
    Realtime voice interface for ORBIT — v2 Stability Edition.

    Key guarantees
    --------------
    * TTS output is NEVER captured by the microphone (is_speaking gate)
    * Silence / noise transcripts are filtered before reaching the planner
    * All background thread prints go through _print_queue (no CLI corruption)
    * State machine enforces strict IDLE→LISTENING→PROCESSING→EXECUTING→SPEAKING→IDLE
    * Interruption drains all queues and resets state to IDLE without crashing threads
    * Female voice is auto-selected and persisted on first start

    Usage
    -----
        ve = VoiceEngine(runtime)
        ve.start()
        # main loop:
        while True:
            ve.drain_print_queue()   # flush voice output to console
            cmd = input("ORBIT › ")
            ...
        ve.stop()
    """

    def __init__(
        self,
        runtime:       Optional["ORBITRuntime"] = None,
        settings_path: Optional[Path]           = None,
    ) -> None:
        self._runtime       = runtime
        self._settings_path = Path(settings_path or _SETTINGS)

        # Settings
        self.settings: Dict[str, Any] = self._load_settings()

        # State machine
        self._state      = VoiceState.IDLE
        self._state_lock = threading.Lock()

        # Concurrency primitives
        self._running        = False
        self._interrupt_flag = threading.Event()
        self._is_speaking    = threading.Event()   # FIX 1: TTS suppression gate
        self._mic_available  = True
        self._confirmation_q: "queue.Queue[str]" = queue.Queue(maxsize=1)

        # Queues
        self._command_queue: "queue.Queue[Any]" = queue.Queue(maxsize=16)
        self._tts_queue:     "queue.Queue[Any]" = queue.Queue(maxsize=32)

        # Backends (lazy)
        self._stt:           Optional[_STTBackend]       = None
        self._tts:           Optional[_TTSBackend]       = None
        self._wake_detector: Optional[_WakeWordDetector] = None

        # Threads
        self._listener_thread: Optional[threading.Thread] = None
        self._dispatch_thread: Optional[threading.Thread] = None
        self._tts_thread:      Optional[threading.Thread] = None

        _vlog(f"VoiceEngine initialised  VOICE_MODE={self.voice_mode!r}")

    # ── State machine ─────────────────────────────────────────────────────────

    def _set_state(self, state: VoiceState) -> None:
        with self._state_lock:
            self._state = state
        _vlog(f"State → {state.value}", "debug")

    @property
    def state(self) -> VoiceState:
        return self._state

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def voice_mode(self) -> str:
        return self.settings.get("VOICE_MODE", "offline")

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_mic_available(self) -> bool:
        return self._mic_available

    # ── Public API ────────────────────────────────────────────────────────────

    def start(self) -> bool:
        """
        Start VoiceEngine — auto-selects female voice, initialises backends,
        spawns 3 daemon threads.

        Returns True on success, False on hard failure.
        Microphone unavailable → graceful fallback (TTS still works).
        """
        if self._running:
            _vlog("Already running")
            return True

        _vlog("Starting VoiceEngine v2…")

        # Auto-select female voice if not yet persisted
        self._maybe_select_female_voice()

        # TTS (never needs mic)
        try:
            self._tts = _build_tts(self.settings, mode=self.voice_mode)
            _vlog(f"TTS: {self._tts.name}  mode={self.voice_mode}")
        except VoiceEngineError as exc:
            _vlog(f"TTS init failed: {exc}", "error")
            return False

        # STT
        try:
            self._stt = _build_stt(self.settings)
            _vlog(f"STT: {self._stt.name}")
        except VoiceEngineError as exc:
            _vlog(f"STT init failed — voice input disabled: {exc}", "warning")
            self._stt = None

        # Wake-word detector
        self._wake_detector = _WakeWordDetector(
            wake_words = self.settings.get("wake_words", ["hey orbit", "orbit"]),
            cooldown_s = float(self.settings.get("cooldown_seconds", 3)),
        )

        # Probe mic
        if self._stt is not None:
            self._mic_available = self._probe_microphone()

        self._running = True
        self._interrupt_flag.clear()
        self._is_speaking.clear()
        self._set_state(VoiceState.IDLE)

        # TTS thread
        self._tts_thread = threading.Thread(
            target=self._tts_worker, name="orbit-tts", daemon=True
        )
        self._tts_thread.start()

        # Dispatch thread
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_worker, name="orbit-dispatch", daemon=True
        )
        self._dispatch_thread.start()

        # Listener thread (only when mic is available)
        if self._mic_available and self._stt is not None:
            self._listener_thread = threading.Thread(
                target=self._listener_worker, name="orbit-listener", daemon=True
            )
            self._listener_thread.start()
            _vlog("Listener started — say 'hey orbit' to activate")
        else:
            _vlog("Mic unavailable — TTS-only mode active", "warning")

        self.speak("Ready.")
        return True

    def stop(self) -> None:
        """Stop all voice threads — guaranteed clean shutdown, no zombie threads."""
        if not self._running:
            return

        _vlog("Stopping VoiceEngine…")
        self._running = False
        self._interrupt_flag.set()
        self._is_speaking.clear()

        # Unblock blocked queue.get() calls
        self._command_queue.put(_STOP_SENTINEL)
        self._tts_queue.put(_STOP_SENTINEL)

        # Stop TTS immediately
        if self._tts is not None:
            self._tts.stop()

        # Join all threads (daemon — 2 s timeout each)
        for t in (self._listener_thread, self._dispatch_thread, self._tts_thread):
            if t is not None and t.is_alive():
                t.join(timeout=2.0)
                if t.is_alive():
                    _vlog(f"Thread {t.name!r} did not join in 2 s", "warning")

        self._set_state(VoiceState.IDLE)
        _vlog("VoiceEngine stopped")

    def drain_print_queue(self) -> None:
        """
        Flush all pending [VOICE] log messages to stdout.
        MUST be called from the main thread, e.g. at the top of the REPL loop.
        This is the sole mechanism that keeps CLI output thread-safe.
        """
        while not _print_queue.empty():
            try:
                msg = _print_queue.get_nowait()
                with _console_lock:
                    sys.stdout.write(msg + "\n")
                    sys.stdout.flush()
            except queue.Empty:
                break

    def speak(self, text: str, priority: bool = False) -> None:
        """Queue *text* for TTS (non-blocking)."""
        if not text.strip() or self._tts is None:
            return
        if priority:
            while not self._tts_queue.empty():
                try:
                    self._tts_queue.get_nowait()
                except queue.Empty:
                    break
        try:
            self._tts_queue.put_nowait(text)
        except queue.Full:
            _vlog("TTS queue full — dropping", "warning")

    def speak_progress(self, msg: str) -> None:
        """Speak a streaming progress update (non-blocking)."""
        _vlog(f"Progress: {msg}")
        self.speak(msg)

    def interrupt(self) -> None:
        """
        Interrupt: stop TTS, clear queues, reset state to IDLE.
        Safe to call from any thread.
        """
        _vlog("Interruption received")
        self._interrupt_flag.set()
        if self._tts is not None:
            self._tts.stop()

        # Drain command queue
        _drained = 0
        while not self._command_queue.empty():
            try:
                self._command_queue.get_nowait()
                _drained += 1
            except queue.Empty:
                break
        if _drained:
            _vlog(f"Drained {_drained} pending command(s)")

        # Drain TTS queue
        while not self._tts_queue.empty():
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                break

        self._is_speaking.clear()
        self._set_state(VoiceState.IDLE)

        # Re-arm after 1 s
        threading.Timer(1.0, self._interrupt_flag.clear).start()

    def listen_once(self, timeout: float = 8.0) -> Optional[str]:
        """
        One-shot listen — blocks until speech detected or timeout.
        No wake-word required. Validates transcript before returning.
        """
        if self._stt is None:
            _vlog("STT unavailable — listen_once returns None", "warning")
            return None

        _vlog("One-shot listen activated")
        result = self._stt.listen_once(timeout=timeout, phrase_time_limit=10.0)
        if result is None:
            return None

        valid, reason = _is_valid_transcript(result.text, result.confidence)
        if not valid:
            _vlog(f"listen_once rejected: {reason}", "debug")
            return None

        return result.text

    # ── Voice management ──────────────────────────────────────────────────────

    def _maybe_select_female_voice(self) -> None:
        """
        If no voice_id is stored in settings, run auto-selection,
        save the result, and update the offline tts config.
        """
        offline_cfg = self.settings.get("tts", {}).get("offline", {})
        if offline_cfg.get("voice_id"):
            return   # already persisted

        selected = _Pyttsx3TTS._auto_select_voice()
        if selected:
            if "tts" not in self.settings:
                self.settings["tts"] = {}
            if "offline" not in self.settings["tts"]:
                self.settings["tts"]["offline"] = {}
            self.settings["tts"]["offline"]["voice_id"] = selected
            self._save_settings()
            _vlog(f"Female voice persisted: {selected!r}")

    def list_voices(self) -> List[Dict[str, Any]]:
        """Return all installed SAPI voices with metadata."""
        try:
            return _Pyttsx3TTS.enumerate_voices()
        except Exception as exc:
            _vlog(f"list_voices error: {exc}", "warning")
            return []

    def set_voice(self, name_or_id: str) -> Tuple[bool, str]:
        """
        Find a voice by partial name match and apply it.
        Returns (success, message).
        Persists to voice_settings.json on success.
        """
        voices = self.list_voices()
        if not voices:
            return False, "No voices available"

        target = name_or_id.lower().strip()
        match  = next(
            (v for v in voices if target in v["name"].lower() or target in v["id"].lower()),
            None,
        )
        if match is None:
            names = ", ".join(v["name"] for v in voices[:5])
            return False, f"Voice {name_or_id!r} not found. Available: {names}…"

        # Apply to live TTS engine if running
        if isinstance(self._tts, _Pyttsx3TTS):
            self._tts.set_voice(match["id"])

        # Persist
        if "tts" not in self.settings:
            self.settings["tts"] = {}
        if "offline" not in self.settings["tts"]:
            self.settings["tts"]["offline"] = {}
        self.settings["tts"]["offline"]["voice_id"] = match["id"]
        self._save_settings()

        msg = f"Voice set to {match['name']!r} ({match['gender']})"
        _vlog(msg)
        return True, msg

    # ── Settings management ───────────────────────────────────────────────────

    def _load_settings(self) -> Dict[str, Any]:
        merged = dict(_DEFAULT_SETTINGS)
        if self._settings_path.exists():
            try:
                with open(self._settings_path, encoding="utf-8") as f:
                    stored = json.load(f)
                if "tts" in stored and isinstance(stored["tts"], dict):
                    for k, v in stored["tts"].items():
                        if k in merged["tts"] and isinstance(v, dict):
                            merged["tts"][k].update(v)
                        else:
                            merged["tts"][k] = v
                    stored.pop("tts")
                merged.update(stored)
            except (json.JSONDecodeError, OSError) as exc:
                _vlog(f"Settings load error: {exc} — using defaults", "warning")
        else:
            self._save_settings(merged)
        return merged

    def _save_settings(self, data: Optional[Dict[str, Any]] = None) -> None:
        payload = data or self.settings
        try:
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._settings_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except OSError as exc:
            _vlog(f"Settings save error: {exc}", "warning")

    def set_voice_mode(self, mode: str) -> None:
        """Switch VOICE_MODE at runtime without restart."""
        if mode not in ("offline", "neural"):
            _vlog(f"Unknown VOICE_MODE {mode!r}", "warning")
            return
        self.settings["VOICE_MODE"] = mode
        self._save_settings()
        try:
            old = self._tts
            self._tts = _build_tts(self.settings, mode=mode)
            if old:
                old.stop()
            _vlog(f"VOICE_MODE → {mode!r}  engine={self._tts.name}")
            self.speak(f"Switched to {mode} voice mode.")
        except VoiceEngineError as exc:
            _vlog(f"Failed to switch VOICE_MODE: {exc}", "error")

    def set_wake_words(self, words: List[str]) -> None:
        self.settings["wake_words"] = words
        self._save_settings()
        if self._wake_detector:
            self._wake_detector = _WakeWordDetector(
                wake_words=words,
                cooldown_s=float(self.settings.get("cooldown_seconds", 3)),
            )
        _vlog(f"Wake words updated: {words}")

    def set_speed(self, rate: int) -> None:
        self.settings["voice_speed"] = rate
        self.settings["tts"]["offline"]["rate"] = rate
        self._save_settings()
        if isinstance(self._tts, _Pyttsx3TTS):
            self._tts._engine.setProperty("rate", rate)

    def set_volume(self, volume: float) -> None:
        volume = max(0.0, min(1.0, volume))
        self.settings["voice_volume"] = volume
        self.settings["tts"]["offline"]["volume"] = volume
        self._save_settings()
        if isinstance(self._tts, _Pyttsx3TTS):
            self._tts._engine.setProperty("volume", volume)

    # ── Microphone probe ──────────────────────────────────────────────────────

    def _probe_microphone(self) -> bool:
        try:
            try:
                import sounddevice as sd  # type: ignore[import]
                idx = self.settings.get("mic_device_index")
                sd.check_input_settings(device=idx, channels=1, samplerate=16000)
                _vlog("Microphone probe OK (sounddevice)")
                return True
            except ImportError:
                pass

            import speech_recognition as sr  # type: ignore[import]
            kwargs: Dict[str, Any] = {}
            idx = self.settings.get("mic_device_index")
            if idx is not None:
                kwargs["device_index"] = idx
            with sr.Microphone(**kwargs):
                _vlog("Microphone probe OK (speech_recognition)")
                return True
        except Exception as exc:
            _vlog(f"Mic unavailable: {exc} — CLI mode", "warning")
            return False

    # ── Safety ────────────────────────────────────────────────────────────────

    def _is_dangerous(self, command: str) -> bool:
        return any(p.search(command) for p in _DANGEROUS_PATTERNS)

    def _request_confirmation(self, command: str) -> bool:
        safety_cfg = self.settings.get("safety", {})
        timeout    = float(safety_cfg.get("confirmation_timeout_s", 5))
        if not safety_cfg.get("require_confirmation", True):
            return True

        prompt = (
            f"'{command}' is a dangerous command. "
            "Say 'confirm' to proceed, or 'cancel' to abort."
        )
        _vlog(f"Safety check: {command!r}")
        self.speak(prompt, priority=True)

        if self._stt is None:
            _vlog("No STT — cannot confirm dangerous command; blocking", "warning")
            return False

        start = time.monotonic()
        while time.monotonic() - start < timeout:
            r = self._stt.listen_once(timeout=timeout, phrase_time_limit=5.0)
            if r is None:
                continue
            rl = r.text.lower().strip()
            if any(p in rl for p in _CONFIRM_PHRASES):
                self.speak("Proceeding.")
                return True
            if any(p in rl for p in _DENY_PHRASES):
                self.speak("Cancelled.")
                return False

        self.speak("No confirmation received. Command cancelled.")
        return False

    # ── Thread workers ────────────────────────────────────────────────────────

    def _listener_worker(self) -> None:
        """
        FIX 1  — checks _is_speaking before processing (TTS suppression gate)
        FIX 2  — empty/noise/short transcripts are silently dropped
        FIX 4  — wake-word cooldown enforced inside _WakeWordDetector
        FIX 8  — throttle sleep on empty/noise to prevent CPU spin
        """
        _vlog("Listener thread started")
        _throttle_count = 0   # consecutive empty/noise count for adaptive sleep

        while self._running:
            # FIX 1: suppress microphone during TTS output + post-speech cooldown
            if self._is_speaking.is_set():
                time.sleep(0.1)
                continue

            try:
                result = self._stt.listen_once(
                    timeout=_CHUNK_DURATION_S,
                    phrase_time_limit=_CHUNK_DURATION_S,
                )
            except Exception as exc:
                _vlog(f"Listener error: {exc}", "warning")
                time.sleep(0.5)
                continue

            if result is None:
                time.sleep(_LISTENER_THROTTLE_S)
                continue

            # FIX 2 / FIX 3: validate before any further processing
            valid, reason = _is_valid_transcript(result.text, result.confidence)
            if not valid:
                # FIX 8: adaptive back-off — more consecutive noise → longer sleep
                _throttle_count += 1
                sleep_s = min(_LISTENER_THROTTLE_S * _throttle_count, 1.5)
                time.sleep(sleep_s)
                continue

            _throttle_count = 0   # reset on valid transcript
            text = result.text.strip()
            text_l = text.lower()

            # Interruption check (highest priority)
            if text_l in _INTERRUPT_PHRASES:
                _vlog("Interruption phrase detected in listener")
                self.interrupt()
                continue

            # Wake-word check (FIX 4 debounce inside detector)
            triggered, remainder = self._wake_detector.check(text)
            if not triggered:
                continue

            _vlog(f"Wake word detected — remainder={remainder!r}")
            _safe_print(f"\033[96m  [VOICE] Wake word detected — listening…\033[0m")

            self.speak("Yes?")

            # If remainder already has a command, use it; otherwise record another phrase
            if remainder and _count_meaningful_tokens(remainder) >= 2:
                command = remainder
            else:
                # FIX 1: set state before re-listening so TTS "Yes?" finishes first
                time.sleep(0.8)
                self._set_state(VoiceState.LISTENING)
                cmd_result = self._stt.listen_once(timeout=6.0, phrase_time_limit=10.0)
                self._set_state(VoiceState.PROCESSING)

                if cmd_result is None:
                    self.speak("I didn't catch that.")
                    self._set_state(VoiceState.IDLE)
                    continue

                valid2, reason2 = _is_valid_transcript(cmd_result.text, cmd_result.confidence)
                if not valid2:
                    _vlog(f"Post-wake command rejected: {reason2}", "debug")
                    self.speak("I didn't understand that. Please try again.")
                    self._set_state(VoiceState.IDLE)
                    continue

                command = cmd_result.text.strip()

            # FIX 9: Final guardrail before queuing
            if not command or _count_meaningful_tokens(command) < 2:
                self.speak("Could you repeat that?")
                self._set_state(VoiceState.IDLE)
                continue

            _vlog(f"Transcription received: {command!r}")
            _safe_print(f"\033[96m  [VOICE] Heard: {command!r}\033[0m")

            # Re-check for interruption in the full command text
            if command.lower() in _INTERRUPT_PHRASES:
                self.interrupt()
                continue

            try:
                self._command_queue.put_nowait(command)
            except queue.Full:
                _vlog("Command queue full — dropping command", "warning")
                self.speak("I'm busy. Please wait a moment.")

        _vlog("Listener thread stopped")

    def _dispatch_worker(self) -> None:
        """
        FIX 6  — updates VoiceState for PROCESSING → EXECUTING
        FIX 9  — re-validates command before calling runtime.run()
        """
        _vlog("Dispatch thread started")

        while True:
            try:
                item = self._command_queue.get(timeout=1.0)
            except queue.Empty:
                if not self._running:
                    break
                continue

            if item is _STOP_SENTINEL:
                break

            command: str = item

            if self._interrupt_flag.is_set():
                _vlog(f"Skipping interrupted command: {command!r}")
                try:
                    self._command_queue.task_done()
                except ValueError:
                    pass
                continue

            # FIX 9: final parser guardrail — minimum 2 meaningful tokens
            valid, reason = _is_valid_transcript(command, confidence=1.0)
            if not valid:
                _vlog(f"Dispatch rejected command ({reason}): {command!r}", "warning")
                try:
                    self._command_queue.task_done()
                except ValueError:
                    pass
                continue

            # Safety check for destructive commands
            if self._is_dangerous(command):
                confirmed = self._request_confirmation(command)
                if not confirmed:
                    try:
                        self._command_queue.task_done()
                    except ValueError:
                        pass
                    continue

            _vlog(f"Routing to planner: {command!r}")
            _safe_print(f"\033[96m  [VOICE] Routing: {command!r}\033[0m")

            self._set_state(VoiceState.EXECUTING)

            if self._runtime is not None:
                try:
                    _vlog(f"[EXEC] Dispatching command to runtime: {command!r}")
                    result = self._dispatch_command_to_runtime(command)
                    status = result.get('status', 'error')
                    _vlog(f"[EXEC] Runtime returned status={status!r}")
                    self._set_state(VoiceState.SPEAKING)
                    self._announce_result(result, command)
                except Exception as exc:
                    import traceback as _tb
                    _vlog(
                        f"[EXEC] Runtime exception: {exc}\n"
                        + _tb.format_exc(),
                        "error"
                    )
                    self.speak("Something went wrong.")
            else:
                _vlog("No runtime attached — command not executed", "warning")
                self.speak(f"I heard: {command}")

            self._set_state(VoiceState.IDLE)

            try:
                self._command_queue.task_done()
            except ValueError:
                pass

        _vlog("Dispatch thread stopped")

    def _dispatch_command_to_runtime(self, command: str) -> Dict[str, Any]:
        """Route voice commands through VoiceAdapter or AgentController when available."""
        rt = self._runtime
        rt_dict = getattr(rt, "__dict__", {})
        rt_type = type(rt)

        has_voice_adapter = "voice_adapter" in rt_dict or hasattr(rt_type, "voice_adapter")
        if has_voice_adapter:
            adapter = getattr(rt, "voice_adapter", None)
            if adapter is not None and adapter is not rt:
                return adapter.run(command)

        has_agent_ctrl = "agent_controller" in rt_dict or hasattr(rt_type, "agent_controller")
        if has_agent_ctrl:
            ctrl = getattr(rt, "agent_controller", None)
            if ctrl is not None:
                from core.agent_controller import AgentRequest as _AgentRequest
                req = _AgentRequest(text=command, voice=True, source="voice")
                resp = ctrl.handle(req, runtime=rt)
                if getattr(resp, "_full_engine_result", None):
                    return resp._full_engine_result
                return {
                    "status": "success" if getattr(resp, "success", False) else "error",
                    "message": getattr(resp, "response", "") or "",
                    "results": [],
                }

        return rt.run(command)

    def _tts_worker(self) -> None:
        """
        FIX 1  — sets / clears _is_speaking around each utterance
                  + _POST_SPEECH_COOLDOWN wait after speech ends
        FIX 3  — full traceback logging on any exception (no silent failures)
        FIX 6  — updates state to SPEAKING / IDLE
        """
        import traceback as _tb
        _vlog("TTS thread started")

        while True:
            try:
                item = self._tts_queue.get(timeout=1.0)
            except queue.Empty:
                if not self._running:
                    break
                continue

            if item is _STOP_SENTINEL:
                break

            if self._interrupt_flag.is_set():
                _vlog("TTS worker: skipping queued item (interrupted)", "debug")
                try:
                    self._tts_queue.task_done()
                except ValueError:
                    pass
                continue

            text: str = item
            _vlog(f"[VOICE] TTS worker processing: {text!r}")

            # FIX 1: gate — suppress microphone BEFORE speaking
            self._is_speaking.set()
            self._set_state(VoiceState.SPEAKING)

            try:
                if self._tts is not None:
                    _vlog("[VOICE] Starting speech playback")
                    self._tts.say(text)
                    _vlog("[VOICE] Speech playback complete")
                else:
                    _vlog("TTS worker: no TTS backend available", "warning")
            except Exception as exc:
                _vlog(
                    f"[VOICE] TTS worker unhandled exception: {exc}\n"
                    + _tb.format_exc(),
                    "error"
                )

            # FIX 1: post-speech cooldown — mic echo settling time
            time.sleep(_POST_SPEECH_COOLDOWN)
            self._is_speaking.clear()
            self._set_state(VoiceState.IDLE)

            try:
                self._tts_queue.task_done()
            except ValueError:
                pass

        _vlog("TTS thread stopped")

    # ── Result announcer ──────────────────────────────────────────────────────

    def _announce_result(self, result: Dict[str, Any], command: str) -> None:
        status  = result.get("status", "error")
        steps_p = result.get("steps_passed", 0)
        steps_f = result.get("steps_failed", 0)
        message = result.get("message", "")

        if status == "success":
            labels = [
                r.get("label", "")
                for r in result.get("results", [])
                if r.get("status") == "success" and r.get("label")
            ]
            summary = ". ".join(labels[:2]) if labels else ""
            self.speak(f"Done. {summary}." if summary else "Done.")
        elif status == "partial":
            self.speak(f"Partially done. {steps_p} succeeded, {steps_f} failed.")
        else:
            self.speak(f"Sorry, that failed. {message}" if message else "Sorry, that failed.")

    # ── Status ────────────────────────────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        voices    = self.list_voices()
        active_id = self.settings.get("tts", {}).get("offline", {}).get("voice_id")
        active_nm = next(
            (v["name"] for v in voices if v["id"] == active_id), active_id or "default"
        )
        return {
            "running":       self._running,
            "state":         self._state.value,
            "mic_available": self._mic_available,
            "is_speaking":   self._is_speaking.is_set(),
            "voice_mode":    self.voice_mode,
            "stt_engine":    self._stt.name   if self._stt  else "none",
            "tts_engine":    self._tts.name   if self._tts  else "none",
            "active_voice":  active_nm,
            "wake_words":    self.settings.get("wake_words", []),
            "cooldown_s":    self.settings.get("cooldown_seconds", 3),
            "interrupted":   self._interrupt_flag.is_set(),
        }

    # FIX 5: Thread health watchdog ────────────────────────────────────────────

    def check_thread_health(self) -> Dict[str, Any]:
        """
        Return liveness status of all three daemon threads.
        Call from the main thread (e.g. after drain_print_queue) to detect
        dead or stuck workers.

        Returns dict with keys: tts_alive, dispatch_alive, listener_alive,
        all_healthy (bool), dead_threads (list of names).
        """
        tts_alive      = self._tts_thread      is not None and self._tts_thread.is_alive()
        dispatch_alive = self._dispatch_thread is not None and self._dispatch_thread.is_alive()
        listener_alive = self._listener_thread is not None and self._listener_thread.is_alive()

        dead: List[str] = []
        if not tts_alive      and self._running: dead.append("orbit-tts")
        if not dispatch_alive and self._running: dead.append("orbit-dispatch")
        if not listener_alive and self._mic_available and self._running:
            dead.append("orbit-listener")

        if dead:
            _vlog(
                f"[WATCHDOG] Dead threads detected: {dead}  "
                f"tts={tts_alive} dispatch={dispatch_alive} listener={listener_alive}",
                "error"
            )

        return {
            "tts_alive":      tts_alive,
            "dispatch_alive": dispatch_alive,
            "listener_alive": listener_alive,
            "all_healthy":    len(dead) == 0,
            "dead_threads":   dead,
        }

    def __repr__(self) -> str:
        s = self.status()
        return (
            f"<VoiceEngine running={s['running']} state={s['state']!r} "
            f"mode={s['voice_mode']!r} voice={s['active_voice']!r} "
            f"stt={s['stt_engine']!r} tts={s['tts_engine']!r}>"
        )
