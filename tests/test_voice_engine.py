"""
ORBIT — tests/test_voice_engine.py  (v2 — Stability Edition)
=============================================================
Unit tests for core/voice_engine.py v2.

All tests use unittest.mock — no microphone, speaker, or internet required.
Safe to run in CI environments without any audio hardware.

Run:
    python -m pytest tests/test_voice_engine.py -v
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch, PropertyMock, call

# ── Make project root importable ─────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ══════════════════════════════════════════════════════════════════════════════
# Helpers — stub heavy optional deps before importing voice_engine
# ══════════════════════════════════════════════════════════════════════════════

def _stub_module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules[name] = mod
    return mod


_stub_module("faster_whisper",  WhisperModel=MagicMock())
_stub_module("sounddevice",     rec=MagicMock(), wait=MagicMock(),
             check_input_settings=MagicMock())
_stub_module("numpy",           frombuffer=MagicMock(return_value=MagicMock()),
             int16=MagicMock(), float32=MagicMock())
_stub_module("pyttsx3",         init=MagicMock())
_stub_module("edge_tts",        Communicate=MagicMock())
_stub_module("speech_recognition")

import speech_recognition as _sr_mod  # noqa: E402
_sr_mod.Recognizer        = MagicMock
_sr_mod.Microphone        = MagicMock
_sr_mod.AudioData         = MagicMock
_sr_mod.UnknownValueError = Exception
_sr_mod.RequestError      = Exception
_sr_mod.WaitTimeoutError  = Exception

# Import v2 API
from core.voice_engine import (   # noqa: E402
    VoiceEngine,
    VoiceState,
    _WakeWordDetector,
    _Pyttsx3TTS,
    _EdgeTTS_Backend,
    _SpeechRecognitionSTT,
    _FasterWhisperSTT,
    _STTResult,
    _build_tts,
    _build_stt,
    _STOP_SENTINEL,
    MicrophoneUnavailableError,
    VoiceEngineError,
    _DANGEROUS_PATTERNS,
    _INTERRUPT_PHRASES,
    _is_valid_transcript,
    _count_meaningful_tokens,
    _print_queue,
)


# ══════════════════════════════════════════════════════════════════════════════
# Fixtures
# ══════════════════════════════════════════════════════════════════════════════

def _make_runtime() -> MagicMock:
    rt = MagicMock()
    rt.run.return_value = {
        "status":       "success",
        "message":      "Done.",
        "steps_passed": 1,
        "steps_failed": 0,
        "results":      [{"status": "success", "label": "Open GitHub"}],
    }
    return rt


def _make_ve(name: str, runtime=None) -> VoiceEngine:
    path = Path(_ROOT / "data" / f"_test_{name}.json")
    ve = VoiceEngine(runtime=runtime or _make_runtime(), settings_path=path)
    ve._tts = MagicMock()
    ve._tts.say  = MagicMock()
    ve._tts.stop = MagicMock()
    ve._tts.name = "pyttsx3"
    return ve


def _make_stt_result(text: str, confidence: float = 1.0) -> _STTResult:
    return _STTResult(text=text, confidence=confidence)


# ══════════════════════════════════════════════════════════════════════════════
# 1. Wake-word detection
# ══════════════════════════════════════════════════════════════════════════════

class TestWakeWordDetector(unittest.TestCase):
    def setUp(self):
        self.det = _WakeWordDetector(["hey orbit", "orbit"], cooldown_s=0.0)

    def test_exact_wake_word_triggers(self):
        triggered, _ = self.det.check("hey orbit")
        self.assertTrue(triggered)

    def test_wake_word_in_sentence_triggers(self):
        triggered, remainder = self.det.check("hey orbit open github")
        self.assertTrue(triggered)
        self.assertEqual(remainder, "open github")

    def test_irrelevant_speech_does_not_trigger(self):
        triggered, _ = self.det.check("the weather is nice today")
        self.assertFalse(triggered)

    def test_short_wake_word_triggers(self):
        triggered, _ = self.det.check("orbit")
        self.assertTrue(triggered)

    def test_cooldown_prevents_immediate_re_trigger(self):
        det = _WakeWordDetector(["orbit"], cooldown_s=60.0)
        t1, _ = det.check("orbit")
        t2, _ = det.check("orbit open chrome")
        self.assertTrue(t1)
        self.assertFalse(t2, "Should be blocked by cooldown")

    def test_remainder_extraction(self):
        _, remainder = self.det.check("hey orbit please open youtube")
        self.assertIn("open youtube", remainder)

    def test_case_insensitive_detection(self):
        triggered, _ = self.det.check("HEY ORBIT")
        self.assertTrue(triggered)

    def test_reset_clears_history(self):
        self.det.check("hey")
        self.det.reset()
        triggered, _ = self.det.check("orbit")
        self.assertTrue(triggered)


# ══════════════════════════════════════════════════════════════════════════════
# 2. Transcript validation  (v2 — FIX 2 / FIX 3)
# ══════════════════════════════════════════════════════════════════════════════

class TestTranscriptValidation(unittest.TestCase):

    def test_empty_string_rejected(self):
        valid, reason = _is_valid_transcript("")
        self.assertFalse(valid)
        self.assertEqual(reason, "empty")

    def test_whitespace_only_rejected(self):
        valid, reason = _is_valid_transcript("   ")
        self.assertFalse(valid)
        self.assertEqual(reason, "empty")

    def test_single_noise_word_rejected(self):
        for word in ["um", "uh", "hmm"]:
            valid, reason = _is_valid_transcript(word)
            self.assertFalse(valid, f"{word!r} should be rejected")

    def test_punctuation_only_rejected(self):
        valid, reason = _is_valid_transcript("...")
        self.assertFalse(valid)

    def test_single_number_rejected(self):
        valid, reason = _is_valid_transcript("42")
        self.assertFalse(valid)

    def test_valid_command_accepted(self):
        valid, _ = _is_valid_transcript("open github")
        self.assertTrue(valid)

    def test_valid_longer_command_accepted(self):
        valid, _ = _is_valid_transcript("search for AI news on the web")
        self.assertTrue(valid)

    def test_low_confidence_rejected(self):
        valid, reason = _is_valid_transcript("open github", confidence=0.1)
        self.assertFalse(valid)
        self.assertIn("low_confidence", reason)

    def test_high_confidence_accepted(self):
        valid, _ = _is_valid_transcript("open github", confidence=0.9)
        self.assertTrue(valid)

    def test_self_trigger_echo_rejected(self):
        # Common ORBIT TTS output that gets echo-transcribed
        valid, reason = _is_valid_transcript("orbit voice engine ready")
        self.assertFalse(valid)
        self.assertIn("self_trigger_echo", reason)

    def test_min_tokens_enforced(self):
        # Single meaningful word — should be rejected
        valid, reason = _is_valid_transcript("github", min_tokens=2)
        self.assertFalse(valid)

    def test_meaningful_token_count(self):
        self.assertEqual(_count_meaningful_tokens("open github"), 2)
        self.assertEqual(_count_meaningful_tokens("um uh hmm"), 0)
        # 'the' has 3 chars so it passes the regex but is a noise function word
        # open(ok) the(ok, >2 chars but not in noise set) browser(ok) please(ok) = 4
        self.assertEqual(_count_meaningful_tokens("open the browser please"), 4)


# ══════════════════════════════════════════════════════════════════════════════
# 3. STT backends  (updated for _STTResult API)
# ══════════════════════════════════════════════════════════════════════════════

class TestSpeechRecognitionSTT(unittest.TestCase):
    def test_listen_once_returns_stt_result(self):
        stt = MagicMock(spec=_SpeechRecognitionSTT)
        stt.listen_once.return_value = _STTResult("open github", 1.0)
        result = stt.listen_once(timeout=5.0)
        self.assertIsInstance(result, _STTResult)
        self.assertEqual(result.text, "open github")

    def test_listen_once_returns_none_on_silence(self):
        stt = MagicMock(spec=_SpeechRecognitionSTT)
        stt.listen_once.return_value = None
        result = stt.listen_once(timeout=5.0)
        self.assertIsNone(result)

    def test_stt_name_property(self):
        stt = MagicMock(spec=_SpeechRecognitionSTT)
        type(stt).name = PropertyMock(return_value="speech_recognition")
        self.assertEqual(stt.name, "speech_recognition")

    def test_empty_text_stt_result(self):
        r = _STTResult("", 1.0)
        valid, _ = _is_valid_transcript(r.text, r.confidence)
        self.assertFalse(valid)


# ══════════════════════════════════════════════════════════════════════════════
# 4. TTS backends
# ══════════════════════════════════════════════════════════════════════════════

class TestPyttsx3TTS(unittest.TestCase):
    def _make_tts(self) -> _Pyttsx3TTS:
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        mock_eng.getProperty.return_value = [MagicMock(id="voice1", name="Voice1")]
        _p3.init = MagicMock(return_value=mock_eng)
        tts = _Pyttsx3TTS(rate=175, volume=1.0)
        tts._engine = mock_eng
        return tts

    def test_say_calls_engine(self):
        tts = self._make_tts()
        tts.say("Hello!")
        tts._engine.say.assert_called_once_with("Hello!")
        tts._engine.runAndWait.assert_called_once()

    def test_say_ignores_empty(self):
        tts = self._make_tts()
        tts.say("")
        tts._engine.say.assert_not_called()

    def test_say_ignores_whitespace(self):
        tts = self._make_tts()
        tts.say("   ")
        tts._engine.say.assert_not_called()

    def test_stop_calls_engine_stop(self):
        # _Pyttsx3TTS.stop() calls engine.endLoop() — NOT engine.stop().
        # endLoop() is the correct pyttsx3 API to interrupt an active
        # runAndWait() loop without acquiring the global lock (documented in
        # the production docstring).  engine.stop() would deadlock if the
        # runAndWait() event loop is running.
        tts = self._make_tts()
        tts.stop()
        tts._engine.endLoop.assert_called_once()
        self.assertTrue(tts._stopping, "_stopping flag must be True after stop()")


    def test_name_property(self):
        tts = self._make_tts()
        self.assertEqual(tts.name, "pyttsx3")

    def test_say_handles_exception_gracefully(self):
        tts = self._make_tts()
        tts._engine.say.side_effect = RuntimeError("engine crash")
        try:
            tts.say("test")
        except RuntimeError:
            self.fail("say() must not propagate engine exceptions")

    def test_enumerate_voices_returns_list(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        mock_voice = MagicMock()
        mock_voice.id   = "HKEY_LOCAL_MACHINE\\VOICE1"
        mock_voice.name = "Microsoft Zira Desktop"
        mock_voice.gender = "VoiceGenderFemale"
        mock_voice.languages = []
        mock_voice.age = None
        mock_eng.getProperty.return_value = [mock_voice]
        _p3.init = MagicMock(return_value=mock_eng)

        voices = _Pyttsx3TTS.enumerate_voices()
        self.assertIsInstance(voices, list)
        self.assertGreater(len(voices), 0)
        self.assertIn("name", voices[0])
        self.assertIn("gender", voices[0])
        self.assertIn("id", voices[0])

    def test_enumerate_voices_detects_female_gender_string(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        mock_voice = MagicMock()
        mock_voice.id      = "voice_zira"
        mock_voice.name    = "Microsoft Zira"
        mock_voice.gender  = "VoiceGenderFemale"
        mock_voice.languages = []
        mock_voice.age     = None
        mock_eng.getProperty.return_value = [mock_voice]
        _p3.init = MagicMock(return_value=mock_eng)

        voices = _Pyttsx3TTS.enumerate_voices()
        self.assertEqual(voices[0]["gender"], "female")

    def test_auto_select_voice_prefers_zira(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        zira = MagicMock(id="v_zira", name="Microsoft Zira Desktop",
                         gender="VoiceGenderFemale", languages=[], age=None)
        david = MagicMock(id="v_david", name="Microsoft David Desktop",
                          gender="VoiceGenderMale", languages=[], age=None)
        mock_eng.getProperty.return_value = [david, zira]
        _p3.init = MagicMock(return_value=mock_eng)

        selected = _Pyttsx3TTS._auto_select_voice()
        self.assertEqual(selected, "v_zira")

    def test_auto_select_voice_falls_back_to_female_gender(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        female = MagicMock(id="v_female", name="SomeFemaleVoice",
                           gender="VoiceGenderFemale", languages=[], age=None)
        male = MagicMock(id="v_male", name="SomeMaleVoice",
                         gender="VoiceGenderMale", languages=[], age=None)
        mock_eng.getProperty.return_value = [male, female]
        _p3.init = MagicMock(return_value=mock_eng)

        selected = _Pyttsx3TTS._auto_select_voice()
        self.assertEqual(selected, "v_female")

    def test_set_voice_applies_to_engine(self):
        tts = self._make_tts()
        result = tts.set_voice("voice1")
        self.assertTrue(result)
        tts._engine.setProperty.assert_called_with("voice", "voice1")


class TestEdgeTTSBackend(unittest.TestCase):
    def test_name_property(self):
        tts = _EdgeTTS_Backend.__new__(_EdgeTTS_Backend)
        tts._voice  = "en-US-AriaNeural"
        tts._rate   = "+0%"
        tts._volume = "+0%"
        tts._lock   = threading.Lock()
        self.assertEqual(tts.name, "edge-tts")

    def test_say_empty_is_noop(self):
        tts = _EdgeTTS_Backend.__new__(_EdgeTTS_Backend)
        tts._voice  = "en-US-AriaNeural"
        tts._rate   = "+0%"
        tts._volume = "+0%"
        tts._lock   = threading.Lock()
        try:
            tts.say("")
        except Exception as exc:
            self.fail(f"say('') raised {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# 5. Planner integration
# ══════════════════════════════════════════════════════════════════════════════

class TestPlannerIntegration(unittest.TestCase):
    def test_command_routed_to_runtime(self):
        ve = _make_ve("planner1")
        ve._announce_result(
            {"status": "success", "message": "Done.", "steps_passed": 1,
             "steps_failed": 0, "results": [{"status": "success", "label": "Open GitHub"}]},
            "open github",
        )
        self.assertFalse(ve._tts_queue.empty())

    def test_runtime_run_called_with_correct_command(self):
        rt = _make_runtime()
        ve = _make_ve("planner2", runtime=rt)
        ve._running = True
        ve._interrupt_flag.clear()

        ve._command_queue.put("open github")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_called_once_with("open github")

    def test_runtime_not_called_for_noise_command(self):
        """FIX 9: parser guardrail — noise commands must not reach runtime."""
        rt = _make_runtime()
        ve = _make_ve("planner3", runtime=rt)
        ve._running = True
        ve._interrupt_flag.clear()

        # Single noise token — should be rejected by dispatch guardrail
        ve._command_queue.put("um")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_not_called()

    def test_runtime_not_called_for_empty_command(self):
        """FIX 9: empty string must not reach runtime."""
        rt = _make_runtime()
        ve = _make_ve("planner4", runtime=rt)
        ve._running = True
        ve._interrupt_flag.clear()

        ve._command_queue.put("   ")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# 6. Interruption handling  (FIX 7)
# ══════════════════════════════════════════════════════════════════════════════

class TestInterruption(unittest.TestCase):
    def test_interrupt_sets_flag(self):
        ve = _make_ve("int1")
        ve.interrupt()
        self.assertTrue(ve._interrupt_flag.is_set())

    def test_interrupt_stops_tts(self):
        ve = _make_ve("int2")
        ve.interrupt()
        ve._tts.stop.assert_called()

    def test_interrupt_drains_command_queue(self):
        ve = _make_ve("int3")
        ve._command_queue.put("open github")
        ve._command_queue.put("open youtube")
        ve.interrupt()
        time.sleep(0.05)
        self.assertTrue(ve._command_queue.empty())

    def test_interrupt_drains_tts_queue(self):
        ve = _make_ve("int3b")
        ve._tts_queue.put("speaking message one")
        ve._tts_queue.put("speaking message two")
        ve.interrupt()
        time.sleep(0.05)
        self.assertTrue(ve._tts_queue.empty())

    def test_dispatch_skips_when_interrupted(self):
        rt = _make_runtime()
        ve = _make_ve("int4", runtime=rt)
        ve._running = True
        ve._interrupt_flag.set()

        ve._command_queue.put("open github")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_not_called()

    def test_interrupt_flag_clears_after_delay(self):
        ve = _make_ve("int5")
        ve.interrupt()
        self.assertTrue(ve._interrupt_flag.is_set())
        time.sleep(1.2)
        self.assertFalse(ve._interrupt_flag.is_set())

    def test_interrupt_resets_state_to_idle(self):
        """FIX 7: interrupt must reset state machine to IDLE."""
        ve = _make_ve("int6")
        ve._set_state(VoiceState.EXECUTING)
        ve.interrupt()
        self.assertEqual(ve.state, VoiceState.IDLE)

    def test_interrupt_clears_is_speaking_flag(self):
        """FIX 1: interrupt must release TTS suppression gate."""
        ve = _make_ve("int7")
        ve._is_speaking.set()
        ve.interrupt()
        self.assertFalse(ve._is_speaking.is_set())


# ══════════════════════════════════════════════════════════════════════════════
# 7. Async stability  (FIX 1, FIX 6)
# ══════════════════════════════════════════════════════════════════════════════

class TestAsyncStability(unittest.TestCase):
    def test_tts_worker_processes_queue(self):
        ve = _make_ve("async1")
        mock_tts = MagicMock()
        ve._tts     = mock_tts
        ve._running = True
        ve._interrupt_flag.clear()
        ve._is_speaking.clear()

        ve._tts_queue.put("Opening browser.")
        ve._tts_queue.put("Done.")
        ve._tts_queue.put(_STOP_SENTINEL)

        # Patch sleep so post-speech cooldown doesn't slow test
        with patch("core.voice_engine.time.sleep"):
            ve._tts_worker()

        self.assertEqual(mock_tts.say.call_count, 2)

    def test_tts_worker_sets_is_speaking_flag(self):
        """FIX 1: TTS worker must set _is_speaking during speech."""
        ve = _make_ve("async2")
        speaking_states = []

        original_say = ve._tts.say
        def recording_say(text):
            speaking_states.append(ve._is_speaking.is_set())
        ve._tts.say = recording_say

        ve._running = True
        ve._interrupt_flag.clear()
        ve._is_speaking.clear()

        ve._tts_queue.put("Hello world.")
        ve._tts_queue.put(_STOP_SENTINEL)

        with patch("core.voice_engine.time.sleep"):
            ve._tts_worker()

        # Flag should have been set during speech
        self.assertTrue(any(speaking_states), "_is_speaking was never set during TTS")

    def test_multiple_commands_processed_in_order(self):
        rt = _make_runtime()
        ve = _make_ve("async3", runtime=rt)
        ve._running = True
        ve._interrupt_flag.clear()

        commands = ["open github", "search AI news", "open youtube"]
        for cmd in commands:
            ve._command_queue.put(cmd)
        ve._command_queue.put(_STOP_SENTINEL)

        ve._dispatch_worker()

        self.assertEqual(rt.run.call_args_list, [call(c) for c in commands])

    def test_threads_do_not_block_each_other(self):
        """TTS and dispatch threads must start and stop without deadlock."""
        rt = _make_runtime()
        ve = _make_ve("async4", runtime=rt)

        with patch.object(ve, "_probe_microphone", return_value=False), \
             patch("core.voice_engine._build_stt",  return_value=MagicMock()), \
             patch("core.voice_engine._build_tts",  return_value=ve._tts), \
             patch.object(ve, "_maybe_select_female_voice"):
            ve.start()

        ve.stop()
        self.assertFalse(ve.is_running)


# ══════════════════════════════════════════════════════════════════════════════
# 8. Fallback behavior (microphone unavailable)
# ══════════════════════════════════════════════════════════════════════════════

class TestFallbackBehavior(unittest.TestCase):
    def test_no_crash_when_mic_unavailable(self):
        rt = _make_runtime()
        ve = _make_ve("fall1", runtime=rt)

        with patch.object(ve, "_probe_microphone", return_value=False), \
             patch("core.voice_engine._build_stt",  return_value=MagicMock()), \
             patch("core.voice_engine._build_tts",  return_value=ve._tts), \
             patch.object(ve, "_maybe_select_female_voice"):
            ve.start()

        ve.stop()
        self.assertFalse(ve._mic_available)

    def test_tts_still_works_without_mic(self):
        ve = _make_ve("fall2")
        ve.speak("This should still work")
        self.assertFalse(ve._tts_queue.empty())

    def test_listen_once_returns_none_when_stt_none(self):
        ve = _make_ve("fall3")
        ve._stt = None
        result = ve.listen_once()
        self.assertIsNone(result)

    def test_listen_once_filters_empty_result(self):
        """FIX 2: listen_once must discard empty STT results."""
        ve = _make_ve("fall4")
        mock_stt = MagicMock()
        mock_stt.listen_once.return_value = _STTResult("", 1.0)
        ve._stt = mock_stt

        result = ve.listen_once()
        self.assertIsNone(result)

    def test_listen_once_filters_low_confidence(self):
        """FIX 2: listen_once must reject low-confidence transcripts."""
        ve = _make_ve("fall5")
        mock_stt = MagicMock()
        mock_stt.listen_once.return_value = _STTResult("open github", 0.1)
        ve._stt = mock_stt

        result = ve.listen_once()
        self.assertIsNone(result)


# ══════════════════════════════════════════════════════════════════════════════
# 9. Settings persistence
# ══════════════════════════════════════════════════════════════════════════════

class TestSettingsPersistence(unittest.TestCase):
    def test_settings_saved_to_json(self):
        path = Path(_ROOT / "data" / "_test_settings.json")
        ve = _make_ve("settings1")
        ve._settings_path = path
        ve.settings["VOICE_MODE"] = "neural"
        ve._save_settings()
        with open(path) as f:
            data = json.load(f)
        self.assertEqual(data["VOICE_MODE"], "neural")
        path.unlink(missing_ok=True)

    def test_settings_loaded_from_json(self):
        path = Path(_ROOT / "data" / "_test_settings2.json")
        with open(path, "w") as f:
            json.dump({"VOICE_MODE": "neural", "cooldown_seconds": 5}, f)
        ve = VoiceEngine(runtime=_make_runtime(), settings_path=path)
        self.assertEqual(ve.settings["VOICE_MODE"], "neural")
        self.assertEqual(ve.settings["cooldown_seconds"], 5)
        path.unlink(missing_ok=True)

    def test_default_settings_written_when_no_file(self):
        path = Path(_ROOT / "data" / "_test_settings3.json")
        path.unlink(missing_ok=True)
        VoiceEngine(runtime=_make_runtime(), settings_path=path)
        self.assertTrue(path.exists())
        with open(path) as f:
            data = json.load(f)
        self.assertIn("wake_words", data)
        self.assertIn("VOICE_MODE", data)
        path.unlink(missing_ok=True)

    def test_set_voice_mode_persists(self):
        path = Path(_ROOT / "data" / "_test_vm.json")
        path.unlink(missing_ok=True)
        ve = _make_ve("vm1")
        ve._settings_path = path
        with patch("core.voice_engine._build_tts", return_value=ve._tts):
            ve.set_voice_mode("neural")
        with open(path) as f:
            data = json.load(f)
        self.assertEqual(data["VOICE_MODE"], "neural")
        path.unlink(missing_ok=True)

    def test_set_voice_persists_voice_id(self):
        """FIX 10: set_voice must save voice_id to settings file."""
        import pyttsx3 as _p3
        path = Path(_ROOT / "data" / "_test_voice_id.json")
        path.unlink(missing_ok=True)
        mock_eng = MagicMock()
        zira = MagicMock(id="v_zira", name="Microsoft Zira Desktop",
                         gender="VoiceGenderFemale", languages=[], age=None)
        mock_eng.getProperty.return_value = [zira]
        _p3.init = MagicMock(return_value=mock_eng)

        ve = VoiceEngine(runtime=_make_runtime(), settings_path=path)
        ve._tts = MagicMock(spec=_Pyttsx3TTS)
        ve._tts.set_voice = MagicMock(return_value=True)
        ve._settings_path = path

        ok, msg = ve.set_voice("zira")
        self.assertTrue(ok)
        with open(path) as f:
            data = json.load(f)
        self.assertIn("voice_id", data.get("tts", {}).get("offline", {}))
        path.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════════════════════
# 10. Safety guard
# ══════════════════════════════════════════════════════════════════════════════

class TestSafetyGuard(unittest.TestCase):
    def test_dangerous_commands_flagged(self):
        for cmd in ["shutdown", "restart the computer", "delete all files"]:
            matched = any(p.search(cmd) for p in _DANGEROUS_PATTERNS)
            self.assertTrue(matched, f"{cmd!r} should be dangerous")

    def test_safe_commands_not_flagged(self):
        for cmd in ["open github", "search AI news", "create folder projects"]:
            matched = any(p.search(cmd) for p in _DANGEROUS_PATTERNS)
            self.assertFalse(matched, f"{cmd!r} should NOT be dangerous")

    def test_dangerous_not_executed_without_confirmation(self):
        rt = _make_runtime()
        ve = _make_ve("safety1", runtime=rt)
        ve._stt = MagicMock()
        ve._stt.listen_once.return_value = _STTResult("cancel", 1.0)
        ve._running = True
        ve._interrupt_flag.clear()

        ve._command_queue.put("shutdown")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_not_called()

    def test_dangerous_executed_with_confirmation(self):
        rt = _make_runtime()
        ve = _make_ve("safety2", runtime=rt)
        ve._stt = MagicMock()
        ve._stt.listen_once.return_value = _STTResult("confirm", 1.0)
        ve._running = True
        ve._interrupt_flag.clear()

        # Use a multi-word dangerous command so it passes the guardrail (min 2 tokens)
        ve._command_queue.put("restart the computer")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_called_once_with("restart the computer")


# ══════════════════════════════════════════════════════════════════════════════
# 11. Streaming feedback
# ══════════════════════════════════════════════════════════════════════════════

class TestStreamingFeedback(unittest.TestCase):
    def test_speak_progress_enqueues_tts(self):
        ve = _make_ve("sf1")
        ve.speak_progress("Opening VSCode...")
        self.assertFalse(ve._tts_queue.empty())
        text = ve._tts_queue.get_nowait()
        self.assertEqual(text, "Opening VSCode...")

    def test_speak_enqueues_multiple(self):
        ve = _make_ve("sf2")
        msgs = ["Opening VSCode...", "Launching browser...", "Loading GitHub..."]
        for m in msgs:
            ve.speak(m)
        collected = []
        while not ve._tts_queue.empty():
            collected.append(ve._tts_queue.get_nowait())
        self.assertEqual(collected, msgs)

    def test_speak_priority_clears_queue_first(self):
        ve = _make_ve("sf3")
        ve.speak("message one")
        ve.speak("message two")
        ve.speak("URGENT", priority=True)
        texts = []
        while not ve._tts_queue.empty():
            texts.append(ve._tts_queue.get_nowait())
        self.assertEqual(texts, ["URGENT"])


# ══════════════════════════════════════════════════════════════════════════════
# 12. Cooldown  (FIX 4)
# ══════════════════════════════════════════════════════════════════════════════

class TestCooldown(unittest.TestCase):
    def test_second_trigger_within_cooldown_ignored(self):
        det = _WakeWordDetector(["orbit"], cooldown_s=10.0)
        t1, _ = det.check("orbit")
        t2, _ = det.check("orbit open youtube")
        self.assertTrue(t1)
        self.assertFalse(t2)

    def test_trigger_after_cooldown_succeeds(self):
        det = _WakeWordDetector(["orbit"], cooldown_s=0.1)
        det.check("orbit")
        time.sleep(0.15)
        triggered, _ = det.check("orbit open youtube")
        self.assertTrue(triggered)


# ══════════════════════════════════════════════════════════════════════════════
# 13. Voice CLI commands (integration)
# ══════════════════════════════════════════════════════════════════════════════

class TestVoiceCLI(unittest.TestCase):
    def test_start_and_stop(self):
        rt = _make_runtime()
        ve = _make_ve("cli1", runtime=rt)
        with patch.object(ve, "_probe_microphone", return_value=False), \
             patch("core.voice_engine._build_stt",  return_value=MagicMock()), \
             patch("core.voice_engine._build_tts",  return_value=ve._tts), \
             patch.object(ve, "_maybe_select_female_voice"):
            ve.start()
        ve.stop()
        self.assertFalse(ve.is_running)

    def test_status_dict_has_v2_keys(self):
        ve = _make_ve("cli2")
        s = ve.status()
        required = {
            "running", "state", "mic_available", "is_speaking",
            "voice_mode", "active_voice", "stt_engine", "tts_engine",
            "wake_words", "cooldown_s", "interrupted",
        }
        self.assertTrue(required.issubset(s.keys()))

    def test_repr_contains_state_and_mode(self):
        ve = _make_ve("cli3")
        r = repr(ve)
        self.assertIn("offline", r)
        self.assertIn("idle", r)

    def test_list_voices_returns_list(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        zira = MagicMock(id="v_zira", name="Microsoft Zira Desktop",
                         gender="VoiceGenderFemale", languages=[], age=None)
        mock_eng.getProperty.return_value = [zira]
        _p3.init = MagicMock(return_value=mock_eng)
        ve = _make_ve("cli4")
        voices = ve.list_voices()
        self.assertIsInstance(voices, list)

    def test_set_voice_partial_name_match(self):
        """set_voice must find 'zira' by partial name match."""
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        zira = MagicMock(id="v_zira", name="Microsoft Zira Desktop",
                         gender="VoiceGenderFemale", languages=[], age=None)
        mock_eng.getProperty.return_value = [zira]
        _p3.init = MagicMock(return_value=mock_eng)

        ve = _make_ve("cli5")
        ve._tts = MagicMock(spec=_Pyttsx3TTS)
        ve._tts.set_voice = MagicMock(return_value=True)

        ok, msg = ve.set_voice("zira")
        self.assertTrue(ok)
        self.assertIn("Zira", msg)

    def test_set_voice_unknown_name_returns_false(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        mock_eng.getProperty.return_value = []
        _p3.init = MagicMock(return_value=mock_eng)
        ve = _make_ve("cli6")
        ok, msg = ve.set_voice("nonexistentvoice123")
        self.assertFalse(ok)


# ══════════════════════════════════════════════════════════════════════════════
# 14. VOICE_MODE switching
# ══════════════════════════════════════════════════════════════════════════════

class TestVoiceModeSwitching(unittest.TestCase):
    def test_set_offline(self):
        ve = _make_ve("mode1")
        with patch("core.voice_engine._build_tts", return_value=MagicMock()) as mb:
            ve.set_voice_mode("offline")
            mb.assert_called_with(ve.settings, mode="offline")

    def test_set_neural(self):
        ve = _make_ve("mode2")
        with patch("core.voice_engine._build_tts", return_value=MagicMock()) as mb:
            ve.set_voice_mode("neural")
            mb.assert_called_with(ve.settings, mode="neural")

    def test_invalid_mode_ignored(self):
        ve = _make_ve("mode3")
        original = ve.voice_mode
        ve.set_voice_mode("invalid_mode")
        self.assertEqual(ve.voice_mode, original)


# ══════════════════════════════════════════════════════════════════════════════
# 15. STATE MACHINE  (FIX 6) — new v2 tests
# ══════════════════════════════════════════════════════════════════════════════

class TestStateMachine(unittest.TestCase):
    def test_initial_state_is_idle(self):
        ve = _make_ve("sm1")
        self.assertEqual(ve.state, VoiceState.IDLE)

    def test_set_state_updates_state(self):
        ve = _make_ve("sm2")
        ve._set_state(VoiceState.LISTENING)
        self.assertEqual(ve.state, VoiceState.LISTENING)

    def test_tts_worker_sets_speaking_state(self):
        """FIX 6: TTS worker must transition IDLE→SPEAKING→IDLE."""
        ve = _make_ve("sm3")
        states_seen = []

        def _recording_say(text):
            states_seen.append(ve.state)
        ve._tts.say = _recording_say

        ve._running = True
        ve._interrupt_flag.clear()
        ve._is_speaking.clear()

        ve._tts_queue.put("Hello.")
        ve._tts_queue.put(_STOP_SENTINEL)

        with patch("core.voice_engine.time.sleep"):
            ve._tts_worker()

        self.assertIn(VoiceState.SPEAKING, states_seen)

    def test_dispatch_worker_sets_executing_state(self):
        """FIX 6: dispatch must transition through EXECUTING state."""
        rt = _make_runtime()
        ve = _make_ve("sm4", runtime=rt)
        states_during_run = []

        def _recording_run(cmd):
            states_during_run.append(ve.state)
            return rt.run.return_value
        rt.run.side_effect = _recording_run

        ve._running = True
        ve._interrupt_flag.clear()

        ve._command_queue.put("open github")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        self.assertIn(VoiceState.EXECUTING, states_during_run)

    def test_state_resets_to_idle_after_execute(self):
        """After execution, state must return to IDLE."""
        rt = _make_runtime()
        ve = _make_ve("sm5", runtime=rt)
        ve._running = True
        ve._interrupt_flag.clear()

        ve._command_queue.put("open github")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        self.assertEqual(ve.state, VoiceState.IDLE)

    def test_voice_state_enum_values(self):
        self.assertEqual(VoiceState.IDLE.value,       "idle")
        self.assertEqual(VoiceState.LISTENING.value,  "listening")
        self.assertEqual(VoiceState.PROCESSING.value, "processing")
        self.assertEqual(VoiceState.SPEAKING.value,   "speaking")
        self.assertEqual(VoiceState.EXECUTING.value,  "executing")


# ══════════════════════════════════════════════════════════════════════════════
# 16. TTS SUPPRESSION GATE  (FIX 1) — new v2 tests
# ══════════════════════════════════════════════════════════════════════════════

class TestTTSSuppression(unittest.TestCase):
    def test_is_speaking_flag_starts_clear(self):
        """_is_speaking must be clear before voice engine starts."""
        ve = _make_ve("sup1")
        self.assertFalse(ve._is_speaking.is_set())

    def test_is_speaking_set_during_tts(self):
        """_is_speaking must be set while TTS is speaking."""
        ve = _make_ve("sup2")
        flag_during_speech = []

        def _spy_say(text):
            flag_during_speech.append(ve._is_speaking.is_set())
        ve._tts.say = _spy_say

        ve._running = True
        ve._interrupt_flag.clear()
        ve._is_speaking.clear()

        ve._tts_queue.put("Test message.")
        ve._tts_queue.put(_STOP_SENTINEL)

        with patch("core.voice_engine.time.sleep"):
            ve._tts_worker()

        self.assertTrue(any(flag_during_speech), "_is_speaking was never True during speech")

    def test_is_speaking_cleared_after_tts(self):
        """_is_speaking must be cleared after TTS and post-cooldown."""
        ve = _make_ve("sup3")
        ve._running = True
        ve._interrupt_flag.clear()
        ve._is_speaking.clear()

        ve._tts_queue.put("Hello world.")
        ve._tts_queue.put(_STOP_SENTINEL)

        with patch("core.voice_engine.time.sleep"):
            ve._tts_worker()

        self.assertFalse(ve._is_speaking.is_set())

    def test_orbit_output_not_self_triggered(self):
        """TEST 1: ORBIT TTS output phrases must be rejected by _is_valid_transcript."""
        orbit_phrases = [
            "orbit voice engine ready",
            "orbit is ready",
            "voice engine ready",
        ]
        for phrase in orbit_phrases:
            valid, reason = _is_valid_transcript(phrase)
            self.assertFalse(
                valid,
                f"ORBIT phrase {phrase!r} should be filtered as self-trigger echo"
            )


# ══════════════════════════════════════════════════════════════════════════════
# 17. CONSOLE-SAFE LOGGING  (FIX 5) — new v2 tests
# ══════════════════════════════════════════════════════════════════════════════

class TestConsoleSafeLogging(unittest.TestCase):
    def test_drain_print_queue_empties_queue(self):
        """TEST 4: drain_print_queue must flush all pending messages."""
        # Seed the global print queue
        while not _print_queue.empty():
            try:
                _print_queue.get_nowait()
            except queue.Empty:
                break

        from core.voice_engine import _safe_print
        _safe_print("Test message A")
        _safe_print("Test message B")
        _safe_print("Test message C")

        self.assertFalse(_print_queue.empty())

        ve = _make_ve("log1")
        import io
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            ve.drain_print_queue()

        self.assertTrue(_print_queue.empty())

    def test_drain_is_idempotent_on_empty_queue(self):
        """drain_print_queue on empty queue must not raise."""
        while not _print_queue.empty():
            try:
                _print_queue.get_nowait()
            except queue.Empty:
                break
        ve = _make_ve("log2")
        try:
            ve.drain_print_queue()
        except Exception as exc:
            self.fail(f"drain_print_queue() raised {exc}")

    def test_background_thread_uses_print_queue(self):
        """TEST 4: voice worker messages must go to _print_queue, not direct stdout."""
        while not _print_queue.empty():
            try:
                _print_queue.get_nowait()
            except queue.Empty:
                break

        from core.voice_engine import _safe_print
        _safe_print("[VOICE] background thread message")

        self.assertFalse(
            _print_queue.empty(),
            "Voice messages should be enqueued, not printed directly"
        )


# ══════════════════════════════════════════════════════════════════════════════
# 18. SILENCE FILTERING  (FIX 2 / FIX 8) — new v2 tests
# ══════════════════════════════════════════════════════════════════════════════

class TestSilenceFiltering(unittest.TestCase):
    def test_empty_transcript_not_queued(self):
        """TEST 2: Empty transcripts must not reach the command queue."""
        rt = _make_runtime()
        ve = _make_ve("sil1", runtime=rt)

        # Simulate what dispatch_worker would do with empty string
        ve._running = True
        ve._interrupt_flag.clear()

        # Put empty command (should be rejected by guardrail)
        ve._command_queue.put("")
        ve._command_queue.put(_STOP_SENTINEL)
        ve._dispatch_worker()

        rt.run.assert_not_called()

    def test_noise_words_rejected_by_validation(self):
        """TEST 2: Common noise words must be filtered before routing."""
        for noise in ["um", "uh", "hmm", ".", "..."]:
            valid, _ = _is_valid_transcript(noise)
            self.assertFalse(valid, f"Noise {noise!r} should be rejected")

    def test_short_fragments_below_min_tokens(self):
        """Transcripts with fewer than 2 meaningful tokens are rejected."""
        for frag in ["ok", "yeah", "no"]:
            valid, _ = _is_valid_transcript(frag)
            self.assertFalse(valid, f"Fragment {frag!r} should be rejected (too short)")

    def test_real_commands_pass_through(self):
        """Valid commands must not be filtered."""
        for cmd in ["open github", "search for news", "open youtube and play music"]:
            valid, _ = _is_valid_transcript(cmd)
            self.assertTrue(valid, f"Command {cmd!r} should pass validation")


# ══════════════════════════════════════════════════════════════════════════════
# 19. CLEAN SHUTDOWN  (TEST 7) — new v2 tests
# ══════════════════════════════════════════════════════════════════════════════

class TestCleanShutdown(unittest.TestCase):
    def test_stop_joins_all_threads(self):
        """TEST 7: stop() must join all daemon threads within timeout."""
        rt = _make_runtime()
        ve = _make_ve("shut1", runtime=rt)

        with patch.object(ve, "_probe_microphone", return_value=False), \
             patch("core.voice_engine._build_stt",  return_value=MagicMock()), \
             patch("core.voice_engine._build_tts",  return_value=ve._tts), \
             patch.object(ve, "_maybe_select_female_voice"):
            ve.start()

        alive_before = [
            t for t in (ve._tts_thread, ve._dispatch_thread)
            if t is not None and t.is_alive()
        ]
        self.assertTrue(len(alive_before) > 0, "Threads should be alive before stop()")

        ve.stop()
        time.sleep(0.5)   # give threads time to join

        alive_after = [
            t for t in (ve._tts_thread, ve._dispatch_thread)
            if t is not None and t.is_alive()
        ]
        self.assertEqual(alive_after, [], "All threads must stop after stop()")

    def test_stop_sets_running_false(self):
        ve = _make_ve("shut2")
        ve._running = True
        ve._tts_thread      = MagicMock()
        ve._dispatch_thread = MagicMock()
        ve._listener_thread = None
        ve.stop()
        self.assertFalse(ve._running)

    def test_double_stop_is_safe(self):
        """Calling stop() twice must not raise."""
        ve = _make_ve("shut3")
        ve._running = False
        try:
            ve.stop()
            ve.stop()
        except Exception as exc:
            self.fail(f"Double stop() raised {exc}")

    def test_stop_sends_sentinels_to_queues(self):
        """stop() must unblock queue.get() calls by sending _STOP_SENTINEL."""
        ve = _make_ve("shut4")
        ve._running = True
        ve._tts_thread      = MagicMock()
        ve._dispatch_thread = MagicMock()
        ve._listener_thread = None

        ve.stop()

        # Sentinel should have been sent
        cmd_item = ve._command_queue.get_nowait()
        tts_item = ve._tts_queue.get_nowait()
        self.assertIs(cmd_item, _STOP_SENTINEL)
        self.assertIs(tts_item, _STOP_SENTINEL)


# ══════════════════════════════════════════════════════════════════════════════
# 20. FEMALE VOICE SELECTION  (FIX 10) — new v2 tests
# ══════════════════════════════════════════════════════════════════════════════

class TestFemaleVoiceSelection(unittest.TestCase):
    def _mock_voices(self, *voice_specs):
        """Create a list of mock voice objects from (id, name, gender) tuples."""
        mocks = []
        for vid, vname, vgender in voice_specs:
            v = MagicMock()
            v.id       = vid
            v.name     = vname
            v.gender   = vgender
            v.languages = []
            v.age      = None
            mocks.append(v)
        return mocks

    def _patch_pyttsx3(self, voice_mocks):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        mock_eng.getProperty.return_value = voice_mocks
        _p3.init = MagicMock(return_value=mock_eng)

    def test_selects_zira_first(self):
        voices = self._mock_voices(
            ("v_david", "Microsoft David Desktop", "VoiceGenderMale"),
            ("v_zira",  "Microsoft Zira Desktop",  "VoiceGenderFemale"),
            ("v_aria",  "Microsoft Aria",           "VoiceGenderFemale"),
        )
        self._patch_pyttsx3(voices)
        selected = _Pyttsx3TTS._auto_select_voice()
        self.assertEqual(selected, "v_zira")

    def test_selects_aria_when_no_zira(self):
        voices = self._mock_voices(
            ("v_david", "Microsoft David Desktop", "VoiceGenderMale"),
            ("v_aria",  "Microsoft Aria Desktop",  "VoiceGenderFemale"),
        )
        self._patch_pyttsx3(voices)
        selected = _Pyttsx3TTS._auto_select_voice()
        self.assertEqual(selected, "v_aria")

    def test_selects_female_gender_when_no_named_preference(self):
        voices = self._mock_voices(
            ("v_male",   "Generic Male Voice",   "VoiceGenderMale"),
            ("v_female", "Generic Female Voice", "VoiceGenderFemale"),
        )
        self._patch_pyttsx3(voices)
        selected = _Pyttsx3TTS._auto_select_voice()
        self.assertEqual(selected, "v_female")

    def test_returns_none_when_no_voices(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        mock_eng.getProperty.return_value = []
        _p3.init = MagicMock(return_value=mock_eng)
        selected = _Pyttsx3TTS._auto_select_voice()
        self.assertIsNone(selected)

    def test_gender_string_female_detected(self):
        voices = self._mock_voices(
            ("v1", "Voice One", "VoiceGenderFemale"),
        )
        self._patch_pyttsx3(voices)
        result = _Pyttsx3TTS.enumerate_voices()
        self.assertEqual(result[0]["gender"], "female")

    def test_gender_int_1_female(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        v = MagicMock()
        v.id = "v1"; v.name = "Voice"; v.gender = 1; v.languages = []; v.age = None
        mock_eng.getProperty.return_value = [v]
        _p3.init = MagicMock(return_value=mock_eng)
        result = _Pyttsx3TTS.enumerate_voices()
        self.assertEqual(result[0]["gender"], "female")

    def test_gender_int_0_male(self):
        import pyttsx3 as _p3
        mock_eng = MagicMock()
        v = MagicMock()
        v.id = "v1"; v.name = "Voice"; v.gender = 0; v.languages = []; v.age = None
        mock_eng.getProperty.return_value = [v]
        _p3.init = MagicMock(return_value=mock_eng)
        result = _Pyttsx3TTS.enumerate_voices()
        self.assertEqual(result[0]["gender"], "male")

    def test_maybe_select_female_voice_persists(self):
        """FIX 10: _maybe_select_female_voice must save voice_id if unset."""
        import pyttsx3 as _p3
        path = Path(_ROOT / "data" / "_test_fvs.json")
        path.unlink(missing_ok=True)

        mock_eng = MagicMock()
        zira = MagicMock(id="v_zira", name="Microsoft Zira Desktop",
                         gender="VoiceGenderFemale", languages=[], age=None)
        mock_eng.getProperty.return_value = [zira]
        _p3.init = MagicMock(return_value=mock_eng)

        ve = VoiceEngine(runtime=_make_runtime(), settings_path=path)
        ve._maybe_select_female_voice()

        # Should now be persisted
        voice_id = ve.settings.get("tts", {}).get("offline", {}).get("voice_id")
        self.assertEqual(voice_id, "v_zira")
        path.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    unittest.main(verbosity=2)
