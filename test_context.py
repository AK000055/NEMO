"""
ORBIT — test_context.py
========================
Integration tests for ContextEngine, NLPWorkflowParser, and ORBITRuntime.

Run:
    python test_context.py          # from orbit/ project root
    python -m pytest test_context.py -v   # if pytest is installed

Tests
-----
  1.  open github           → last_website = https://github.com
  2.  'there' reference     → resolves to https://github.com
  3.  search tracking       → last_search = "AI news"
  4.  app tracking          → last_app = "notepad"
  5.  'it' resolves to last_website (youtube)
  6.  'last app' reference  → resolves to last opened app
  7.  clear_context()       → all slots reset to None
  8.  update_from_result()  → active_browser_url updated from result dict
  9.  main.py syntax + import check
  10. ORBITRuntime wires ContextEngine correctly
  11. open github → 'my profile' reference → https://github.com/me
  12. open youtube search → last_website updated to youtube.com
  13. 'my channel' reference → youtube profile URL
  14. persist=True → save + reload session JSON
  15. snapshot() contains all expected keys
  16. get_recent_searches(n) respects limit
  17. update_context() manual override
"""

import sys
import os
import json
import tempfile
from pathlib import Path

# Force UTF-8 output on Windows to avoid cp1252 UnicodeEncodeError
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.context_engine import ContextEngine
from core.nlp_workflow_parser import NLPWorkflowParser

PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
_failures: list[str] = []


def _check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"{PASS} {label}")
    else:
        msg = f"{FAIL} {label}" + (f"  ← {detail}" if detail else "")
        print(msg)
        _failures.append(label)


ctx    = ContextEngine(debug=False)
parser = NLPWorkflowParser()

print()
print("=" * 64)
print("  ORBIT Context Engine — Integration Test Suite  (v1.2)")
print("=" * 64)
print()

# ─────────────────────────────────────────────────────────────────────────────
# TEST 1 — open github → last_website
# ─────────────────────────────────────────────────────────────────────────────
wf = parser.parse("open github")
ctx.update_from_workflow(wf)
_check(
    "Test 01: open github -> last_website = https://github.com",
    ctx.get_last_website() == "https://github.com",
    f"got: {ctx.get_last_website()!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 2 — 'there' reference resolution
# ─────────────────────────────────────────────────────────────────────────────
resolved = ctx.resolve_references("search DBMS tutorial there")
_check(
    "Test 02: 'there' resolved → contains https://github.com",
    "https://github.com" in resolved,
    f"got: {resolved!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 3 — search tracking
# ─────────────────────────────────────────────────────────────────────────────
wf = parser.parse("search AI news on google")
ctx.update_from_workflow(wf)
_check(
    "Test 03: search tracking → last_search = 'AI news'",
    ctx.get_recent_search() is not None and ctx.get_recent_search().lower() == "ai news",
    f"got: {ctx.get_recent_search()!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 4 — app context tracking
# ─────────────────────────────────────────────────────────────────────────────
wf = parser.parse("open notepad")
ctx.update_from_workflow(wf)
_check(
    "Test 04: open notepad → last_app = 'notepad'",
    ctx.get_last_app() == "notepad",
    f"got: {ctx.get_last_app()!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 5 — 'it' resolves to last_website (youtube)
# ─────────────────────────────────────────────────────────────────────────────
wf = parser.parse("open youtube")
ctx.update_from_workflow(wf)
resolved = ctx.resolve_references("search python tutorial on it")
_check(
    "Test 05: 'it' → resolved to youtube URL",
    "youtube" in resolved.lower(),
    f"got: {resolved!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 6 — 'last app' reference
# ─────────────────────────────────────────────────────────────────────────────
ctx.update_context(last_app="calc")
resolved = ctx.resolve_references("reopen last app")
_check(
    "Test 06: 'last app' resolved → contains 'calc'",
    "calc" in resolved,
    f"got: {resolved!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 7 — clear_context()
# ─────────────────────────────────────────────────────────────────────────────
ctx.clear_context()
_check(
    "Test 07: clear_context() → last_website is None",
    ctx.get_last_website() is None,
    f"got: {ctx.get_last_website()!r}",
)
_check(
    "Test 07b: clear_context() → last_app is None",
    ctx.get_last_app() is None,
    f"got: {ctx.get_last_app()!r}",
)
_check(
    "Test 07c: clear_context() → last_search is None",
    ctx.get_recent_search() is None,
    f"got: {ctx.get_recent_search()!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 8 — update_from_result() updates active_browser_url
# ─────────────────────────────────────────────────────────────────────────────
fake_result = {
    "command":     "open github",
    "status":      "success",
    "steps_total": 1,
    "elapsed_s":   2.1,
    "results": [
        {"status": "success", "result": {"url": "https://github.com"}}
    ],
}
ctx.update_from_result(fake_result)
_check(
    "Test 08: update_from_result() -> active_browser = https://github.com",
    ctx.get_active_browser() == "https://github.com",
    f"got: {ctx.get_active_browser()!r}",
)
_check(
    "Test 08b: update_from_result() → history has 1 entry",
    len(ctx.get_history()) == 1,
    f"got: {len(ctx.get_history())}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 9 — main.py syntax + import check
# ─────────────────────────────────────────────────────────────────────────────
import ast
import importlib.util
import pathlib

src  = pathlib.Path("main.py").read_text(encoding="utf-8")
tree = ast.parse(src)  # raises SyntaxError on failure
_check("Test 09: main.py syntax OK", True)

spec = importlib.util.spec_from_file_location("main", "main.py")
mod  = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
_check(
    f"Test 09b: main.py imports OK  (ORBITRuntime v{mod.ORBITRuntime.VERSION})",
    hasattr(mod, "ORBITRuntime"),
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 10 — ORBITRuntime wires ContextEngine
# ─────────────────────────────────────────────────────────────────────────────
rt = mod.ORBITRuntime(debug=False)
_check(
    "Test 10: ORBITRuntime.context is ContextEngine",
    isinstance(rt.context, ContextEngine),
    type(rt.context).__name__,
)
rt.engine.shutdown()

# ─────────────────────────────────────────────────────────────────────────────
# TEST 11 — open github → 'my profile' → https://github.com/me
# ─────────────────────────────────────────────────────────────────────────────
ctx2 = ContextEngine(debug=False)
wf   = parser.parse("open github")
ctx2.update_from_workflow(wf)

profile_url = ctx2.get_profile_url()
_check(
    "Test 11: open github -> profile_url set to github profile",
    profile_url is not None and "github.com" in profile_url,
    f"got: {profile_url!r}",
)

resolved = ctx2.resolve_references("open my profile")
_check(
    "Test 11b: 'my profile' resolves to github profile URL",
    "github.com" in resolved,
    f"got: {resolved!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 12 — open youtube search -> last_website = youtube.com
# ─────────────────────────────────────────────────────────────────────────────
ctx3 = ContextEngine(debug=False)
wf   = parser.parse("open youtube and search DBMS tutorial")
ctx3.update_from_workflow(wf)
_check(
    "Test 12: youtube search -> last_website contains youtube",
    ctx3.get_last_website() is not None
    and "youtube" in ctx3.get_last_website(),
    f"got: {ctx3.get_last_website()!r}",
)
_check(
    "Test 12b: youtube search -> last_search contains 'dbms tutorial'",
    ctx3.get_recent_search() is not None
    and ctx3.get_recent_search().lower() == "dbms tutorial",
    f"got: {ctx3.get_recent_search()!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 13 — 'my channel' reference on youtube
# ─────────────────────────────────────────────────────────────────────────────
resolved = ctx3.resolve_references("open my channel")
_check(
    "Test 13: 'my channel' -> resolves to youtube profile URL",
    "youtube" in resolved,
    f"got: {resolved!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 14 — persist=True → save + reload session JSON
# ─────────────────────────────────────────────────────────────────────────────
with tempfile.TemporaryDirectory() as tmpdir:
    sess_file = Path(tmpdir) / "session.json"
    ctx_p = ContextEngine(debug=False, persist=True, session_file=sess_file)
    ctx_p.update_context(
        last_website="https://stackoverflow.com",
        last_search="python decorators",
    )
    # Force save
    ctx_p._save_session()

    # Load into a fresh instance
    ctx_p2 = ContextEngine(debug=False, persist=True, session_file=sess_file)
    _check(
        "Test 14: persist → last_website restored from JSON",
        ctx_p2.get_last_website() == "https://stackoverflow.com",
        f"got: {ctx_p2.get_last_website()!r}",
    )
    _check(
        "Test 14b: persist → last_search restored from JSON",
        ctx_p2.get_recent_search() == "python decorators",
        f"got: {ctx_p2.get_recent_search()!r}",
    )

# ─────────────────────────────────────────────────────────────────────────────
# TEST 15 — snapshot() contains all expected keys
# ─────────────────────────────────────────────────────────────────────────────
snap = ContextEngine().snapshot()
required_keys = {
    "last_app", "last_website", "last_search",
    "active_browser_url", "profile_url",
    "recent_searches", "history_count",
}
missing = required_keys - set(snap.keys())
_check(
    "Test 15: snapshot() has all required keys",
    len(missing) == 0,
    f"missing: {missing}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 16 — get_recent_searches(n) respects limit
# ─────────────────────────────────────────────────────────────────────────────
ctx4 = ContextEngine(debug=False)
for q in ["alpha", "beta", "gamma", "delta", "epsilon"]:
    ctx4.update_context(last_search=q)
results = ctx4.get_recent_searches(3)
_check(
    "Test 16: get_recent_searches(3) returns ≤ 3 items",
    len(results) == 3,
    f"got: {results}",
)
_check(
    "Test 16b: get_recent_searches newest-first",
    results[0] == "epsilon",
    f"got first={results[0]!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# TEST 17 — update_context() manual override
# ─────────────────────────────────────────────────────────────────────────────
ctx5 = ContextEngine(debug=False)
ctx5.update_context(
    last_app="chrome",
    last_website="https://reddit.com",
    last_search="orbit ai",
    active_url="https://reddit.com/r/Python",
)
_check(
    "Test 17: update_context() sets last_app",
    ctx5.get_last_app() == "chrome",
    f"got: {ctx5.get_last_app()!r}",
)
_check(
    "Test 17b: update_context() sets last_website",
    ctx5.get_last_website() == "https://reddit.com",
    f"got: {ctx5.get_last_website()!r}",
)
_check(
    "Test 17c: update_context() sets active_browser",
    ctx5.get_active_browser() == "https://reddit.com/r/Python",
    f"got: {ctx5.get_active_browser()!r}",
)

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 64)
if _failures:
    print(f"\033[91m  {len(_failures)} TEST(S) FAILED:\033[0m")
    for f in _failures:
        print(f"    * {f}")
else:
    print("\033[92m  ALL TESTS PASSED\033[0m")
print("=" * 64)
print()

if _failures:
    sys.exit(1)
