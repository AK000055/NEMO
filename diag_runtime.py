"""
ORBIT Runtime Diagnostics
Tests all execution paths to find root causes of silent failures.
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

print("\n" + "="*60)
print("  ORBIT Runtime Diagnostics")
print("="*60)

# ── DIAG 1: pyttsx3 direct ───────────────────────────────────────
print(f"\n{INFO} DIAG 1: pyttsx3 direct tts.say() call")
try:
    from core.voice_engine import _Pyttsx3TTS, _SETTINGS

    # Check persisted settings
    settings_data = json.loads(_SETTINGS.read_text()) if _SETTINGS.exists() else {}
    persisted_id = settings_data.get("tts", {}).get("offline", {}).get("voice_id")
    print(f"  Persisted voice_id: {persisted_id!r}")

    voices = _Pyttsx3TTS.enumerate_voices()
    print(f"  Installed voices ({len(voices)}):")
    for v in voices:
        print(f"    name={v['name']!r}  gender={v['gender']}  id={v['id'][:60]}")

    # Use Zira if available
    zira = next((v for v in voices if "zira" in v["name"].lower()), None)
    test_voice_id = zira["id"] if zira else (persisted_id if persisted_id else None)
    print(f"  Using voice_id: {test_voice_id!r}")

    tts = _Pyttsx3TTS(voice_id=test_voice_id)
    print(f"  {PASS} _Pyttsx3TTS initialised")
    print(f"  Calling tts.say('hello from orbit diagnostic')...")
    tts.say("hello from orbit diagnostic")
    print(f"  {PASS} tts.say() returned successfully")
except Exception as exc:
    print(f"  {FAIL} pyttsx3 direct call failed:")
    traceback.print_exc()

# ── DIAG 2: VoiceEngine.speak() via queue ────────────────────────
print(f"\n{INFO} DIAG 2: VoiceEngine.speak() → queue → TTS worker")
try:
    from core.voice_engine import VoiceEngine, _build_tts, _DEFAULT_SETTINGS
    import copy

    ve = VoiceEngine(runtime=None)
    ok = ve.start()
    print(f"  VoiceEngine.start() returned: {ok}")
    print(f"  is_running: {ve.is_running}")

    # Check threads
    for name, t in [("TTS", ve._tts_thread), ("Dispatch", ve._dispatch_thread), ("Listener", ve._listener_thread)]:
        if t is None:
            print(f"  {WARN} {name} thread: None (not started)")
        elif t.is_alive():
            print(f"  {PASS} {name} thread alive: {t.name}")
        else:
            print(f"  {FAIL} {name} thread DEAD: {t.name}")

    # Queue a speak and wait for it to process
    print(f"  Queueing speak('queue test')...")
    ve.speak("queue test")
    print(f"  TTS queue size after speak(): {ve._tts_queue.qsize()}")

    # Wait for TTS worker to consume it
    deadline = time.time() + 10.0
    while ve._tts_queue.qsize() > 0 and time.time() < deadline:
        time.sleep(0.1)

    if ve._tts_queue.qsize() == 0:
        print(f"  {PASS} TTS queue drained (item was consumed by worker)")
    else:
        print(f"  {FAIL} TTS queue NOT drained after 10s — worker may be stuck")

    time.sleep(3)  # let it finish speaking
    ve.stop()
    print(f"  {PASS} VoiceEngine.stop() completed")

except Exception as exc:
    print(f"  {FAIL} VoiceEngine test failed:")
    traceback.print_exc()

# ── DIAG 3: Browser launch ───────────────────────────────────────
print(f"\n{INFO} DIAG 3: BrowserAutomation.open_website()")
try:
    from modules.browser_automation import BrowserAutomation, _PLAYWRIGHT_AVAILABLE, _find_chrome

    print(f"  Playwright available: {_PLAYWRIGHT_AVAILABLE}")
    chrome = _find_chrome()
    print(f"  Chrome found at: {chrome!r}")

    if not _PLAYWRIGHT_AVAILABLE:
        print(f"  {FAIL} Playwright NOT installed — browser actions will silently fail")
        print(f"        Fix: .venv\\Scripts\\pip install playwright && .venv\\Scripts\\python -m playwright install chromium")
    else:
        print(f"  {INFO} Launching browser (headless=False)...")
        bot = BrowserAutomation(headless=False, timeout=15_000)
        result = bot.open_website("https://github.com")
        print(f"  open_website result: {result}")
        if result.get("status") == "success":
            print(f"  {PASS} Browser opened GitHub successfully")
        else:
            print(f"  {FAIL} Browser action returned error: {result.get('message')}")
        time.sleep(2)
        bot.close_browser()

except Exception as exc:
    print(f"  {FAIL} Browser test failed with exception:")
    traceback.print_exc()

# ── DIAG 4: TaskAutomationEngine pipeline ────────────────────────
print(f"\n{INFO} DIAG 4: Full pipeline — TaskAutomationEngine → browser.open_website")
try:
    from modules.task_automation import TaskAutomationEngine

    engine = TaskAutomationEngine(verbose=True)
    workflow = [
        {
            "module": "browser",
            "action": "open_website",
            "params": {"url": "https://github.com"},
            "label": "Open GitHub",
        }
    ]
    print(f"  Running workflow...")
    result = engine.run(workflow, workflow_name="GitHub Test")
    print(f"  Result status: {result['status']}")
    print(f"  Steps passed: {result['steps_passed']}")
    print(f"  Steps failed: {result['steps_failed']}")
    for r in result.get("results", []):
        st = r.get("status")
        print(f"    [{'+' if st=='success' else 'x'}] {r.get('label')} — {r.get('message', r.get('result', ''))}")
    if result["status"] == "success":
        print(f"  {PASS} Pipeline executed successfully")
    else:
        print(f"  {FAIL} Pipeline failed")
    engine.shutdown()

except Exception as exc:
    print(f"  {FAIL} TaskAutomationEngine test failed:")
    traceback.print_exc()

# ── DIAG 5: Exception swallowing check ───────────────────────────
print(f"\n{INFO} DIAG 5: Exception swallowing check in _execute_step")
try:
    from modules.task_automation import TaskAutomationEngine

    engine = TaskAutomationEngine(verbose=True)
    # Force a RuntimeError in a bad module call
    bad_workflow = [
        {
            "module": "browser",
            "action": "nonexistent_method",
            "params": {},
            "label": "Bad action test",
        }
    ]
    result = engine.run(bad_workflow, workflow_name="Exception Test")
    step_r = result["results"][0]
    if step_r["status"] == "failed" and step_r.get("message"):
        print(f"  {PASS} Exception surfaced correctly: {step_r['message'][:80]}")
    else:
        print(f"  {FAIL} Exception was swallowed or not reported: {step_r}")
except Exception as exc:
    print(f"  {FAIL} Exception swallow test failed:")
    traceback.print_exc()

print("\n" + "="*60)
print("  Diagnostics complete.")
print("="*60 + "\n")
