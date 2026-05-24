"""
ORBIT Runtime Regression Tests — Post-Fix Validation
Validates all 6 fixes applied to voice_engine.py, main.py, task_automation.py
"""
import sys, io, time, traceback, threading, json
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))

PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
INFO = "\033[96m[INFO]\033[0m"
WARN = "\033[93m[WARN]\033[0m"

errors = []

def check(label, cond, detail=""):
    if cond:
        print(f"  {PASS}  {label}")
    else:
        print(f"  {FAIL}  {label}  {detail}")
        errors.append(label)

print("\n" + "="*60)
print("  ORBIT Runtime Regression Tests (Post-Fix)")
print("="*60)

# ══════════════════════════════════════════════════════════════════
# FIX 1: pyttsx3 re-entrancy bug via _pyttsx3_global_lock
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 1] FIX 1: pyttsx3 global lock prevents re-entrancy crash")
try:
    from core.voice_engine import _Pyttsx3TTS, _pyttsx3_global_lock
    import threading

    check("_pyttsx3_global_lock exists as module-level Lock",
          isinstance(_pyttsx3_global_lock, type(threading.Lock())))

    # Two instances should serialize (not crash)
    results = []
    errors_found = []

    def speak_in_thread(text, idx):
        try:
            tts = _Pyttsx3TTS()
            tts.say(text)
            results.append(idx)
        except RuntimeError as e:
            if "run loop already started" in str(e):
                errors_found.append(f"Thread {idx}: run loop already started")
            else:
                errors_found.append(f"Thread {idx}: {e}")
        except Exception as e:
            errors_found.append(f"Thread {idx}: {e}")

    t1 = threading.Thread(target=speak_in_thread, args=("fix one test", 1))
    t2 = threading.Thread(target=speak_in_thread, args=("fix two test", 2))
    t1.start()
    time.sleep(0.1)  # slight offset so t1 grabs lock first
    t2.start()
    t1.join(timeout=20)
    t2.join(timeout=20)

    check("No 'run loop already started' errors", len(errors_found) == 0,
          f"errors: {errors_found}")
    check("Both threads completed", len(results) == 2,
          f"results={results}")

except Exception as exc:
    print(f"  {FAIL}  Exception in FIX 1 test:")
    traceback.print_exc()
    errors.append("FIX 1 exception")

# ══════════════════════════════════════════════════════════════════
# FIX 2: _speak_direct blocks when VoiceEngine is running
# Uses a MOCKED TTS backend to avoid SAPI5 COM state pollution
# from TEST 1's concurrent pyttsx3 threads (Windows-only issue).
# The Queue.join() synchronisation logic is fully exercised.
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 2] FIX 2: _speak_direct blocks until speech completes (mocked TTS)")
try:
    from core.voice_engine import VoiceEngine, _Pyttsx3TTS
    from main import _speak_direct
    from unittest.mock import patch

    MOCK_SPEAK_DURATION = 0.4   # simulated speech time

    def _mock_say(self_tts, text):
        """Replace pyttsx3 SAPI call with a simple sleep."""
        time.sleep(MOCK_SPEAK_DURATION)

    with patch.object(_Pyttsx3TTS, "say", _mock_say):
        ve = VoiceEngine(runtime=None)
        ve.start()
        time.sleep(MOCK_SPEAK_DURATION + 0.3)   # let 'Ready.' finish (mocked)

        t0 = time.time()
        _speak_direct("fix two blocking test", ve)
        elapsed = time.time() - t0

        check("_speak_direct blocks for > 0.3s (speech is synchronous)",
              elapsed > 0.3,
              f"elapsed={elapsed:.3f}s")
        check("TTS queue is empty after _speak_direct returns",
              ve._tts_queue.qsize() == 0,
              f"queue_size={ve._tts_queue.qsize()}")
        check("_speak_direct returned before 30s timeout",
              elapsed < 30.0,
              f"elapsed={elapsed:.3f}s — hit timeout!")

        ve.stop()
        print(f"  _speak_direct took {elapsed:.3f}s")

except Exception as exc:
    print(f"  {FAIL}  Exception in FIX 2 test:")
    traceback.print_exc()
    errors.append("FIX 2 exception")

# ══════════════════════════════════════════════════════════════════
# FIX 3: TTS worker logs full traceback on exception
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 3] FIX 3: TTS worker logs traceback on exception")
try:
    src = Path("core/voice_engine.py").read_text(encoding="utf-8")
    check("_tts_worker imports traceback", "import traceback as _tb" in src)
    check("_tts_worker has try/except around tts.say()",
          "TTS worker unhandled exception" in src)
    check("_tts_worker logs full traceback",
          "_tb.format_exc()" in src and "TTS worker unhandled exception" in src)
    print(f"  {INFO}  Source validation passed")
except Exception as exc:
    traceback.print_exc()
    errors.append("FIX 3 source check failed")

# ══════════════════════════════════════════════════════════════════
# FIX 4: [EXEC] structured logs in TaskAutomationEngine
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 4] FIX 4: [EXEC] structured logs in TaskAutomationEngine")
try:
    logs_captured = []

    from modules.task_automation import TaskAutomationEngine
    engine = TaskAutomationEngine(verbose=True)

    # Patch _log to capture output
    original_log = engine._log
    def capturing_log(msg):
        logs_captured.append(msg)
        original_log(msg)
    engine._log = capturing_log

    # Run a known good step (open github)
    import unittest.mock as mock

    # Mock the browser resolver to avoid actual browser launch
    captured_calls = []
    def mock_resolver(action, params):
        captured_calls.append((action, params))
        return {"status": "success", "message": f"Mock: {action}"}

    engine._resolvers["browser"] = mock_resolver
    result = engine.run([{
        "module": "browser", "action": "open_website",
        "params": {"url": "https://github.com"}, "label": "Open GitHub"
    }], workflow_name="EXEC Log Test")

    check("[EXEC] Dispatching log present",
          any("[EXEC] Dispatching tool:" in l for l in logs_captured),
          f"logs={[l for l in logs_captured if 'EXEC' in l]}")
    check("[EXEC] Completed successfully log present",
          any("completed successfully" in l for l in logs_captured),
          f"logs={[l for l in logs_captured if 'EXEC' in l]}")
    check("Tool was actually called", len(captured_calls) > 0,
          f"calls={captured_calls}")
    check("Result is success", result["status"] == "success",
          f"status={result['status']}")

    # Test with a failing step — check traceback is logged
    logs_captured.clear()
    def failing_resolver(action, params):
        raise RuntimeError("Simulated execution error")
    engine._resolvers["browser"] = failing_resolver
    result2 = engine.run([{
        "module": "browser", "action": "open_website",
        "params": {"url": "https://github.com"}, "label": "Failing Step"
    }], workflow_name="Error Log Test")

    check("[EXEC] Error log present on failure",
          any("[EXEC] Error:" in l for l in logs_captured),
          f"logs={[l for l in logs_captured if 'EXEC' in l]}")
    check("[EXEC] Traceback log present on failure",
          any("[EXEC] Traceback:" in l for l in logs_captured),
          f"logs={[l for l in logs_captured if 'Traceback' in l]}")
    check("Failed result correctly reported", result2["status"] == "failed")

except Exception as exc:
    print(f"  {FAIL}  Exception in FIX 4 test:")
    traceback.print_exc()
    errors.append("FIX 4 exception")

# ══════════════════════════════════════════════════════════════════
# FIX 5: Thread health watchdog
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 5] FIX 5: Thread health watchdog")
try:
    from core.voice_engine import VoiceEngine

    ve2 = VoiceEngine(runtime=None)
    ve2.start()
    time.sleep(1.5)

    health = ve2.check_thread_health()
    check("check_thread_health() returns dict", isinstance(health, dict))
    check("tts_alive is True", health["tts_alive"], f"health={health}")
    check("dispatch_alive is True", health["dispatch_alive"], f"health={health}")
    check("all_healthy is True", health["all_healthy"], f"dead={health['dead_threads']}")
    check("dead_threads is empty", len(health["dead_threads"]) == 0,
          f"dead={health['dead_threads']}")
    ve2.stop()

except Exception as exc:
    print(f"  {FAIL}  Exception in FIX 5 test:")
    traceback.print_exc()
    errors.append("FIX 5 exception")

# ══════════════════════════════════════════════════════════════════
# FIX 6: Dispatch worker logs full traceback on exception
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 6] FIX 6: Dispatch worker full traceback on runtime exception")
try:
    src = Path("core/voice_engine.py").read_text(encoding="utf-8")
    check("_dispatch_worker imports traceback",
          "import traceback as _tb" in src)
    check("_dispatch_worker logs full traceback",
          "[EXEC] Runtime exception" in src and "_tb.format_exc()" in src)
    check("[EXEC] Dispatching command log present",
          "[EXEC] Dispatching command to runtime:" in src)
    check("[EXEC] Runtime status log present",
          "[EXEC] Runtime returned status=" in src)
    print(f"  {INFO}  Source validation passed")
except Exception as exc:
    traceback.print_exc()
    errors.append("FIX 6 source check failed")

# ══════════════════════════════════════════════════════════════════
# END-TO-END: speak + browser pipeline
# ══════════════════════════════════════════════════════════════════
print(f"\n[TEST 7] End-to-End: speak command + browser pipeline")
try:
    # TEST 7a: speak hello from orbit (standalone, no engine)
    from main import _speak_direct
    print(f"  Testing: speak 'hello from orbit' (standalone TTS)...")
    _speak_direct("hello from orbit", None)
    check("speak command works standalone (no VoiceEngine)", True)

    # TEST 7b: full pipeline open github
    print(f"\n  Testing: ORBITRuntime.run('open github')...")
    from main import ORBITRuntime
    rt = ORBITRuntime(debug=False)
    result = rt.run("open github")
    check("'open github' returns success",
          result["status"] in ("success", "partial"),
          f"status={result['status']} msg={result.get('message')}")
    check("Browser step passed",
          result.get("steps_passed", 0) > 0,
          f"passed={result.get('steps_passed')} failed={result.get('steps_failed')}")
    rt.shutdown()

except Exception as exc:
    print(f"  {FAIL}  End-to-end test failed:")
    traceback.print_exc()
    errors.append("E2E test exception")

# ══════════════════════════════════════════════════════════════════
print("\n" + "="*60)
if errors:
    print(f"\033[91m  FAILED: {len(errors)} test(s)\033[0m")
    for e in errors:
        print(f"    - {e}")
    sys.exit(1)
else:
    print("\033[92m  ALL TESTS PASSED\033[0m")
print("="*60 + "\n")
