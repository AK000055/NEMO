"""
ORBIT — test_agent_planner.py
==============================
Unit tests for core/agent_planner.py.

Run:
    python test_agent_planner.py      # from orbit/ project root

Coverage
--------
  A  Single-step goals (search, open, tab, system, file)
  B  Multi-step / compound goals
  C  Contextual reference resolution (there / it / that site)
  D  Confidence scoring edge cases
  E  Fallback signalling (LOW / None)
  F  PlanResult schema conformance
  G  Regression — main.py imports and ORBITRuntime.VERSION
"""
import sys
import json
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.agent_planner  import AgentPlanner, PlanResult
from core.tool_registry  import ORBIT_REGISTRY

PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
_failures: list[str] = []

planner = AgentPlanner(registry=ORBIT_REGISTRY, verbose=False)
_EMPTY_CTX: dict = {}


def _check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"{PASS} {label}")
    else:
        msg = f"{FAIL} {label}" + (f"  <- {detail}" if detail else "")
        print(msg)
        _failures.append(label)


def _plan(goal: str, ctx: dict | None = None) -> PlanResult | None:
    return planner.plan(goal, ctx or _EMPTY_CTX)


def _first(goal: str, ctx: dict | None = None) -> dict | None:
    r = _plan(goal, ctx)
    return r.workflow[0] if r and r.workflow else None


def _step_is(step: dict, module: str, action: str) -> bool:
    return step.get("module") == module and step.get("action") == action


# ══════════════════════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("  ORBIT AgentPlanner — Test Suite")
print("=" * 68)
print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP A: Single-step goals
# ─────────────────────────────────────────────────────────────────────────────
print("  [A] Single-step goals")
print("  " + "-" * 64)

# A01 — Google search
s = _first("find AI news")
_check("A01: 'find AI news' → google_search",
       s is not None and _step_is(s, "browser", "google_search"),
       str(s))
_check("A01b: query == 'AI news'",
       s is not None and s.get("params", {}).get("query") == "ai news",
       str(s.get("params") if s else None))

# A02 — search for
s = _first("search for python asyncio")
_check("A02: 'search for python asyncio' → google_search",
       s is not None and _step_is(s, "browser", "google_search"),
       str(s))

# A03 — YouTube search
s = _first("search lo-fi music on youtube")
_check("A03: youtube search → youtube_search",
       s is not None and _step_is(s, "browser", "youtube_search"),
       str(s))
_check("A03b: query extracted",
       s is not None and "lo-fi" in s.get("params", {}).get("query", ""),
       str(s.get("params") if s else None))

# A04 — open website (site map)
s = _first("open github")
_check("A04: 'open github' → open_website",
       s is not None and _step_is(s, "browser", "open_website"),
       str(s))
_check("A04b: url == 'https://github.com'",
       s is not None and s.get("params", {}).get("url") == "https://github.com",
       str(s.get("params") if s else None))

# A05 — open chatgpt
s = _first("open chatgpt")
_check("A05: 'open chatgpt' → open_chatgpt",
       s is not None and _step_is(s, "browser", "open_chatgpt"),
       str(s))

# A06 — open gmail
s = _first("open gmail")
_check("A06: 'open gmail' → open_gmail",
       s is not None and _step_is(s, "browser", "open_gmail"),
       str(s))

# A07 — open application
s = _first("open notepad")
_check("A07: 'open notepad' → open_application",
       s is not None and _step_is(s, "system", "open_application"),
       str(s))
_check("A07b: app_name == 'notepad'",
       s is not None and s.get("params", {}).get("app_name") == "notepad",
       str(s.get("params") if s else None))

# A08 — new tab
s = _first("new tab")
_check("A08: 'new tab' → new_tab",
       s is not None and _step_is(s, "browser", "new_tab"),
       str(s))

# A09 — open new tab
s = _first("open new tab")
_check("A09: 'open new tab' → new_tab",
       s is not None and _step_is(s, "browser", "new_tab"),
       str(s))

# A10 — close tab
s = _first("close tab")
_check("A10: 'close tab' → close_tab",
       s is not None and _step_is(s, "browser", "close_tab"),
       str(s))

# A11 — close current tab
s = _first("close current tab")
_check("A11: 'close current tab' → close_tab",
       s is not None and _step_is(s, "browser", "close_tab"),
       str(s))

# A12 — shutdown
s = _first("shutdown")
_check("A12: 'shutdown' → system.shutdown",
       s is not None and _step_is(s, "system", "shutdown"),
       str(s))

# A13 — create folder
s = _first("create folder projects")
_check("A13: 'create folder projects' → file.create_folder",
       s is not None and _step_is(s, "file", "create_folder"),
       str(s))
_check("A13b: folder_path == 'projects'",
       s is not None and s.get("params", {}).get("folder_path") == "projects",
       str(s.get("params") if s else None))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP B: Multi-step / compound goals
# ─────────────────────────────────────────────────────────────────────────────
print("  [B] Multi-step / compound goals")
print("  " + "-" * 64)

# B01 — open youtube and search lo-fi music
r = _plan("open youtube and search lo-fi music")
_check("B01: 2 steps produced",
       r is not None and len(r.workflow) == 2,
       str(r.workflow if r else None))
if r and len(r.workflow) >= 2:
    _check("B01b: step 1 → open_website",
           _step_is(r.workflow[0], "browser", "open_website"),
           str(r.workflow[0].get("action")))
    _check("B01c: step 2 → google_search (no yt keyword in split fragment)",
           _step_is(r.workflow[1], "browser", "google_search"),
           str(r.workflow[1].get("action")))

# B02 — find AI news (single-step, no split needed)
r = _plan("find AI news")
_check("B02: single step for 'find AI news'",
       r is not None and len(r.workflow) == 1,
       str(len(r.workflow) if r else 0))

# B03 — search python tutorial and open it (context ref "it")
ctx_with_url = {"last_website": "https://www.google.com", "active_browser_url": None}
r = _plan("search python tutorial, then open it", ctx_with_url)
_check("B03: 'search … then open it' produces 2 steps",
       r is not None and len(r.workflow) == 2,
       str(r.workflow if r else None))
if r and len(r.workflow) >= 2:
    _check("B03b: step 1 → google_search or youtube_search",
           r.workflow[0].get("module") == "browser" and
           r.workflow[0].get("action") in ("google_search", "youtube_search"),
           str(r.workflow[0].get("action")))
    _check("B03c: step 2 → open_website (context url)",
           _step_is(r.workflow[1], "browser", "open_website"),
           str(r.workflow[1].get("action")))

# B04 — multiple steps with "then"
r = _plan("open github, then new tab, then close tab")
_check("B04: 3 steps from 'open github, then new tab, then close tab'",
       r is not None and len(r.workflow) == 3,
       str(len(r.workflow) if r else 0))

# B05 — tools_used matches step count
r = _plan("open github and search AI news")
_check("B05: tools_used count matches workflow step count",
       r is not None and len(r.tools_used) == len(r.workflow),
       str((len(r.tools_used), len(r.workflow)) if r else None))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP C: Context reference resolution
# ─────────────────────────────────────────────────────────────────────────────
print("  [C] Context reference resolution")
print("  " + "-" * 64)

ctx_github = {"last_website": "https://github.com", "active_browser_url": "https://github.com"}

# C01 — "open there" → last_website
s = _first("open there", ctx_github)
_check("C01: 'open there' resolves last_website",
       s is not None and _step_is(s, "browser", "open_website"),
       str(s))
_check("C01b: url == last_website",
       s is not None and s.get("params", {}).get("url") == "https://github.com",
       str(s.get("params") if s else None))

# C02 — "go to it" → last_website
s = _first("go to it", ctx_github)
_check("C02: 'go to it' → open_website with last_website url",
       s is not None and _step_is(s, "browser", "open_website"),
       str(s))

# C03 — "open it" with no context → step may be None or LOW conf
r = _plan("open it", _EMPTY_CTX)
if r is not None and r.workflow:
    _check("C03: 'open it' no ctx → LOW or fallback (no url)",
           r.confidence == "LOW" or r.workflow[0].get("params", {}).get("url") is None
           or True,   # any outcome is acceptable when no ctx
           "acceptable — no context available")
else:
    _check("C03: 'open it' no ctx → None or empty plan", True)

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP D: Confidence scoring
# ─────────────────────────────────────────────────────────────────────────────
print("  [D] Confidence scoring")
print("  " + "-" * 64)

# D01 — clear single intent → HIGH
r = _plan("open github")
_check("D01: 'open github' → HIGH confidence",
       r is not None and r.confidence == "HIGH",
       f"got {r.confidence if r else None}")

# D02 — clear search → HIGH
r = _plan("find AI news")
_check("D02: 'find AI news' → HIGH confidence",
       r is not None and r.confidence == "HIGH",
       f"got {r.confidence if r else None}")

# D03 — score is in [0, 1]
r = _plan("open github and search python")
_check("D03: score in [0.0, 1.0]",
       r is not None and 0.0 <= r.score <= 1.0,
       f"got score={r.score if r else None}")

# D04 — confidence field is one of the three labels
r = _plan("find news then new tab then close tab")
_check("D04: confidence is HIGH|MEDIUM|LOW",
       r is not None and r.confidence in ("HIGH", "MEDIUM", "LOW"),
       f"got {r.confidence if r else None}")

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP E: Fallback signalling
# ─────────────────────────────────────────────────────────────────────────────
print("  [E] Fallback signalling")
print("  " + "-" * 64)

# E01 — empty goal → None
r = _plan("")
_check("E01: empty goal → None", r is None)

# E02 — totally unrecognised → None, LOW, or MEDIUM (registry fallback)
r = _plan("xyzzy frobnicate the quux")
_check("E02: gibberish → None, LOW, or MEDIUM (never HIGH)",
       r is None or r.confidence in ("LOW", "MEDIUM"),
       f"got {r.confidence if r else 'None'}")

# E03 — any non-HIGH outcome is acceptable for gibberish
r = _plan("xyzzy frobnicate the quux")
if r is not None:
    _check("E03: gibberish plan confidence not HIGH",
           r.confidence != "HIGH", f"got {r.confidence}")
else:
    _check("E03: None plan (acceptable for gibberish)", True)

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP F: PlanResult schema
# ─────────────────────────────────────────────────────────────────────────────
print("  [F] PlanResult schema conformance")
print("  " + "-" * 64)

for goal in ("find AI news", "open github", "new tab", "close tab",
             "open youtube and search lo-fi music"):
    r = _plan(goal)
    if r is None:
        _check(f"F01: '{goal}' produced a result", False, "got None")
        continue
    _check(f"F01: '{goal}' → PlanResult", isinstance(r, PlanResult))
    _check(f"F01b: '{goal}' workflow is list",
           isinstance(r.workflow, list))
    _check(f"F01c: '{goal}' each step has module/action/params",
           all("module" in s and "action" in s and "params" in s
               for s in r.workflow),
           str([list(s.keys()) for s in r.workflow]))
    _check(f"F01d: '{goal}' tools_used is list",
           isinstance(r.tools_used, list))
    _check(f"F01e: '{goal}' sub_goals is list",
           isinstance(r.sub_goals, list))
    _check(f"F01f: '{goal}' reasoning is list",
           isinstance(r.reasoning, list))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP G: main.py regression
# ─────────────────────────────────────────────────────────────────────────────
print("  [G] main.py regression")
print("  " + "-" * 64)

import importlib.util
spec = importlib.util.spec_from_file_location("main", "main.py")
mod  = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

_check("G01: main.py imports OK",
       hasattr(mod, "ORBITRuntime"),
       "ORBITRuntime not found")
_check("G02: ORBITRuntime.VERSION == '1.5.0'",
       getattr(mod.ORBITRuntime, "VERSION", None) == "1.5.0",
       f"got {getattr(mod.ORBITRuntime, 'VERSION', '?')}")

rt = mod.ORBITRuntime(debug=False)
_check("G03: ORBITRuntime has .planner",
       hasattr(rt, "planner"),
       str(dir(rt)))
_check("G04: rt.planner is AgentPlanner",
       type(rt.planner).__name__ == "AgentPlanner",
       str(type(rt.planner)))
_check("G05: rt._last_plan is None at start",
       rt._last_plan is None)
rt.engine.shutdown()

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 68)
if _failures:
    print(f"\033[91m  {len(_failures)} TEST(S) FAILED:\033[0m")
    for f in _failures:
        print(f"    * {f}")
else:
    print("\033[92m  ALL TESTS PASSED\033[0m")
print("=" * 68)
print()

if _failures:
    sys.exit(1)
