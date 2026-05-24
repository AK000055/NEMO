"""
ORBIT Session-Context Diagnostics
Tests the exact runtime flow that happens in the interactive CLI.
Investigates:
  1. speak command with running VoiceEngine (queue → consumer lag)
  2. NLP command "open github" → full runtime.run() → browser
  3. Thread liveness under real interactive conditions
  4. _speak_direct with running engine — does the main thread wait?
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
print("  ORBIT Session-Context Diagnostics")
print("="*60)

# ── DIAG A: _speak_direct with running VoiceEngine ───────────────
print(f"\n{INFO} DIAG A: _speak_direct() with running VoiceEngine")
print(f"  Problem: speak() is non-blocking — main thread returns immediately")
print(f"  The CLI prints 'Done.' before TTS worker even starts speaking")
print(f"  Proposed fix: wait for queue to drain when called from CLI")

try:
    from core.voice_engine import VoiceEngine
    from main import _speak_direct

    ve = VoiceEngine(runtime=None)
    ve.start()
    time.sleep(1.5)  # let 'Ready.' finish

    print(f"\n  Calling _speak_direct('hello from orbit', ve) with running engine...")
    t0 = time.time()
    _speak_direct("hello from orbit", ve)
    elapsed = time.time() - t0
    print(f"  _speak_direct returned in {elapsed:.3f}s")
    print(f"  TTS queue size after _speak_direct: {ve._tts_queue.qsize()}")
    print(f"  Is speaking: {ve._is_speaking.is_set()}")

    # Wait for queue to drain
    deadline = time.time() + 15
    while ve._tts_queue.qsize() > 0 and time.time() < deadline:
        time.sleep(0.1)

    speaking_detected = False
    for _ in range(50):  # 5 seconds
        if ve._is_speaking.is_set():
            speaking_detected = True
            break
        time.sleep(0.1)

    print(f"  Speaking detected: {speaking_detected}")
    time.sleep(4)  # let TTS finish
    ve.stop()

    if elapsed < 0.1:
        print(f"  {WARN} _speak_direct returned instantly — speech runs in background")
        print(f"       This is WHY user sees '[VOICE] Speaking requested text' but hears")
        print(f"       silence: the CLI is ready for next input before TTS plays.")
        print(f"       Root cause: speak() only queues — it's non-blocking by design.")
        print(f"       For 'speak' command: should block until speech completes.")

except Exception as exc:
    print(f"  {FAIL} DIAG A failed:")
    traceback.print_exc()

# ── DIAG B: ORBITRuntime.run() → browser execution ────────────────
print(f"\n{INFO} DIAG B: ORBITRuntime.run('open github') — full NLP pipeline")
try:
    from main import ORBITRuntime

    print(f"  Creating ORBITRuntime...")
    runtime = ORBITRuntime(debug=True)
    print(f"  Running 'open github'...")
    t0 = time.time()
    result = runtime.run("open github")
    elapsed = time.time() - t0
    print(f"  Result status: {result['status']}")
    print(f"  Message: {result.get('message', '')}")
    print(f"  Elapsed: {elapsed:.2f}s")
    print(f"  Steps passed: {result.get('steps_passed', 0)}")
    print(f"  Steps failed: {result.get('steps_failed', 0)}")
    for r in result.get("results", []):
        st = r.get("status")
        print(f"    [{'+' if st=='success' else 'x'}] {r.get('label')} — {r.get('result', r.get('message', ''))}")

    if result["status"] in ("success", "partial"):
        print(f"  {PASS} 'open github' executed — browser should be open")
    else:
        print(f"  {FAIL} 'open github' failed: {result.get('message')}")

    runtime.shutdown()

except Exception as exc:
    print(f"  {FAIL} DIAG B failed:")
    traceback.print_exc()

# ── DIAG C: VoiceEngine + ORBITRuntime combined ────────────────────
print(f"\n{INFO} DIAG C: VoiceEngine dispatch → ORBITRuntime.run() via _dispatch_worker")
try:
    from main import ORBITRuntime
    from core.voice_engine import VoiceEngine

    runtime2 = ORBITRuntime(debug=False)
    ve2 = VoiceEngine(runtime=runtime2)
    ve2.start()
    time.sleep(1.5)  # let 'Ready.' finish

    print(f"  Injecting 'open github' directly into command_queue...")
    ve2._command_queue.put_nowait("open github")
    print(f"  Command queued. Waiting for dispatch (up to 30s)...")

    # Wait for the command to be processed
    deadline = time.time() + 30
    while ve2._command_queue.qsize() > 0 and time.time() < deadline:
        time.sleep(0.2)
    processing_done = ve2._command_queue.qsize() == 0
    print(f"  Command queue empty: {processing_done}")

    # Wait extra for any browser action and TTS
    time.sleep(5)

    # Check thread liveness
    for name, t in [("TTS", ve2._tts_thread), ("Dispatch", ve2._dispatch_thread), ("Listener", ve2._listener_thread)]:
        alive = t.is_alive() if t else False
        status = PASS if alive else FAIL
        print(f"  {status} {name} thread alive: {alive}")

    ve2.stop()
    runtime2.shutdown()
    print(f"  {PASS} Combined VoiceEngine + Runtime test complete")

except Exception as exc:
    print(f"  {FAIL} DIAG C failed:")
    traceback.print_exc()

print("\n" + "="*60)
print("  Session diagnostics complete.")
print("="*60 + "\n")
