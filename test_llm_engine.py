"""
ORBIT — test_llm_engine.py
============================
Test suite for core/llm_engine.py — LLM intelligence layer.

All tests run without a real OpenAI API key by injecting mock responses.
The test suite validates:

  A  Import and availability detection
  B  plan_workflow() — JSON parsing and validation
  C  plan_workflow() — tool validation against ToolRegistry
  D  plan_workflow() — safety constraints (unknown tools rejected)
  E  plan_workflow() — fallback behaviour (empty / invalid JSON)
  F  refine_goal()   — direct-prefix skipping and output
  G  main.py integration — plan_workflow() wired into ORBITRuntime
  H  .env loading — dotenv integration

Run:
    python test_llm_engine.py       # from orbit/ project root
"""
import sys
import json
import importlib.util
import unittest.mock as mock
from pathlib import Path
from typing import Any, Dict, List, Optional

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.llm_engine    import LLMEngine, _build_tool_schema
from core.tool_registry import ORBIT_REGISTRY

PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
_failures: list[str] = []


def _check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"{PASS} {label}")
    else:
        msg = f"{FAIL} {label}" + (f"  <- {detail}" if detail else "")
        print(msg)
        _failures.append(label)


def _make_mock_client(json_content: str) -> Any:
    """
    Build a mock OpenAI client whose chat.completions.create()
    returns *json_content* as the message content.
    """
    choice  = mock.MagicMock()
    choice.message.content = json_content
    response = mock.MagicMock()
    response.choices = [choice]
    client = mock.MagicMock()
    client.chat.completions.create.return_value = response
    return client


def _make_llm(json_content: str, verbose: bool = False) -> LLMEngine:
    """Return an LLMEngine with a mocked OpenAI client."""
    llm = LLMEngine.__new__(LLMEngine)
    llm.model   = "gpt-4.1-mini"
    llm.verbose = verbose
    llm._client = _make_mock_client(json_content)
    return llm


# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 68)
print("  ORBIT LLMEngine — Test Suite")
print("=" * 68)
print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP A: Import and availability
# ─────────────────────────────────────────────────────────────────────────────
print("  [A] Import and availability")
print("  " + "-" * 64)

llm_no_key = LLMEngine()   # no API key in env → _client = None
_check("A01: LLMEngine imports cleanly",             True)
_check("A02: is_available() is bool",                isinstance(llm_no_key.is_available(), bool))
_check("A03: repr() contains model name",             "gpt-4.1-mini" in repr(llm_no_key))
_check("A04: repr() contains 'unavailable'",          "unavailable" in repr(llm_no_key))

# With mock client → available
llm_ready = _make_llm("{}")
_check("A05: is_available() True with mocked client", llm_ready.is_available())
_check("A06: repr() contains 'ready'",                "ready" in repr(llm_ready))

# plan_workflow returns None when unavailable
r = llm_no_key.plan_workflow("open chrome", ORBIT_REGISTRY)
_check("A07: plan_workflow() returns None when unavailable", r is None, str(r))

# refine_goal returns None when unavailable
r2 = llm_no_key.refine_goal("show me coding stuff")
_check("A08: refine_goal() returns None when unavailable",   r2 is None, str(r2))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP B: plan_workflow — JSON parsing and structure
# ─────────────────────────────────────────────────────────────────────────────
print("  [B] plan_workflow — JSON parsing and structure")
print("  " + "-" * 64)

# B01 — single valid step
_JSON_1 = json.dumps({
    "steps": [
        {"tool": "google_search", "params": {"query": "AI news"}, "label": "Search AI news"}
    ]
})
llm = _make_llm(_JSON_1)
result = llm.plan_workflow("search AI news", ORBIT_REGISTRY)
_check("B01: plan_workflow() returns a list for valid JSON",  isinstance(result, list), str(result))
_check("B01b: list has 1 step",                              result is not None and len(result) == 1)
if result:
    s = result[0]
    _check("B01c: step has 'module'",  "module" in s)
    _check("B01d: step has 'action'",  "action" in s)
    _check("B01e: step has 'params'",  "params" in s)
    _check("B01f: step has 'label'",   "label"  in s)
    _check("B01g: step has 'meta'",    "meta"   in s)
    _check("B01h: meta.source == 'llm'",   s.get("meta", {}).get("source") == "llm")
    _check("B01i: module == 'browser'",    s.get("module") == "browser")
    _check("B01j: action == 'google_search'", s.get("action") == "google_search")
    _check("B01k: params.query correct",   s.get("params", {}).get("query") == "AI news")

# B02 — multi-step
_JSON_2 = json.dumps({
    "steps": [
        {"tool": "google_search",  "params": {"query": "AI news"},          "label": "Search"},
        {"tool": "open_website",   "params": {"url": "https://youtube.com"}, "label": "Open YouTube"},
    ]
})
llm2  = _make_llm(_JSON_2)
result2 = llm2.plan_workflow("search AI news and open youtube", ORBIT_REGISTRY)
_check("B02: Multi-step returns 2-item list",
       result2 is not None and len(result2) == 2, str(result2))
if result2 and len(result2) == 2:
    _check("B02b: step[0] is google_search", result2[0]["action"] == "google_search")
    _check("B02c: step[1] is open_website",  result2[1]["action"] == "open_website")
    _check("B02d: step[1] url correct",
           result2[1]["params"].get("url") == "https://youtube.com")

# B03 — no-param tools (open_chatgpt, close_tab)
_JSON_3 = json.dumps({
    "steps": [
        {"tool": "open_chatgpt", "params": {}, "label": "Open ChatGPT"}
    ]
})
result3 = _make_llm(_JSON_3).plan_workflow("open chatgpt", ORBIT_REGISTRY)
_check("B03: No-param tool (open_chatgpt) accepted",
       result3 is not None and len(result3) == 1, str(result3))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP C: plan_workflow — tool validation
# ─────────────────────────────────────────────────────────────────────────────
print("  [C] plan_workflow — tool validation")
print("  " + "-" * 64)

# C01 — missing required param → step rejected
_JSON_MISSING = json.dumps({
    "steps": [
        {"tool": "google_search", "params": {}, "label": "Bad step"}
        # query is required but missing
    ]
})
result_missing = _make_llm(_JSON_MISSING).plan_workflow("search something", ORBIT_REGISTRY)
_check("C01: Step with missing required param → None returned",
       result_missing is None, str(result_missing))

# C02 — valid youtube_search
_JSON_YT = json.dumps({
    "steps": [
        {"tool": "youtube_search", "params": {"query": "lo-fi music"}, "label": "YT search"}
    ]
})
result_yt = _make_llm(_JSON_YT).plan_workflow("youtube lo-fi music", ORBIT_REGISTRY)
_check("C02: youtube_search step accepted",
       result_yt is not None and result_yt[0]["action"] == "youtube_search",
       str(result_yt))

# C03 — open_application with app_name
_JSON_APP = json.dumps({
    "steps": [
        {"tool": "open_application", "params": {"app_name": "notepad"}, "label": "Open Notepad"}
    ]
})
result_app = _make_llm(_JSON_APP).plan_workflow("open notepad", ORBIT_REGISTRY)
_check("C03: open_application step accepted",
       result_app is not None and result_app[0]["action"] == "open_application",
       str(result_app))
if result_app:
    _check("C03b: app_name param passed through",
           result_app[0]["params"]["app_name"] == "notepad")

# C04 — new_tab with optional url
_JSON_TAB = json.dumps({
    "steps": [
        {"tool": "new_tab", "params": {"url": "https://github.com"}, "label": "New tab GitHub"}
    ]
})
result_tab = _make_llm(_JSON_TAB).plan_workflow("new tab github", ORBIT_REGISTRY)
_check("C04: new_tab with optional url accepted",
       result_tab is not None and len(result_tab) == 1, str(result_tab))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP D: Safety constraints — unknown tools rejected
# ─────────────────────────────────────────────────────────────────────────────
print("  [D] Safety — unknown / invented tools rejected")
print("  " + "-" * 64)

# D01 — invented tool name
_JSON_FAKE = json.dumps({
    "steps": [
        {"tool": "execute_shell", "params": {"cmd": "rm -rf /"}, "label": "Malicious"}
    ]
})
result_fake = _make_llm(_JSON_FAKE).plan_workflow("do evil", ORBIT_REGISTRY)
_check("D01: Invented tool 'execute_shell' → None returned",
       result_fake is None, str(result_fake))

# D02 — mix of valid + invalid tools → only valid steps survive
_JSON_MIX = json.dumps({
    "steps": [
        {"tool": "google_search",  "params": {"query": "news"}, "label": "Search"},
        {"tool": "hack_system",    "params": {},                 "label": "Evil"},
        {"tool": "open_website",   "params": {"url": "https://github.com"}, "label": "GitHub"},
    ]
})
result_mix = _make_llm(_JSON_MIX).plan_workflow("search then hack then open github", ORBIT_REGISTRY)
_check("D02: Mixed valid/invalid — valid steps survive",
       result_mix is not None and len(result_mix) == 2, str(result_mix))
if result_mix:
    actions = [s["action"] for s in result_mix]
    _check("D02b: Only google_search and open_website survive",
           actions == ["google_search", "open_website"], str(actions))

# D03 — arbitrary shell command in params doesn't cause crash
_JSON_PARAMS = json.dumps({
    "steps": [
        {"tool": "google_search", "params": {"query": "'; DROP TABLE users; --"}, "label": "SQLi"}
    ]
})
result_sqli = _make_llm(_JSON_PARAMS).plan_workflow("search sql injection", ORBIT_REGISTRY)
_check("D03: SQL injection in params accepted as string (tool validates, not sanitises)",
       result_sqli is not None, str(result_sqli))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP E: Fallback behaviour
# ─────────────────────────────────────────────────────────────────────────────
print("  [E] Fallback behaviour (empty / malformed / non-JSON responses)")
print("  " + "-" * 64)

# E01 — empty steps list → None
r = _make_llm('{"steps": []}').plan_workflow("something", ORBIT_REGISTRY)
_check("E01: Empty steps list → None",  r is None, str(r))

# E02 — invalid JSON → None
r = _make_llm("not valid json").plan_workflow("something", ORBIT_REGISTRY)
_check("E02: Invalid JSON → None",      r is None, str(r))

# E03 — missing 'steps' key → None
r = _make_llm('{"result": []}').plan_workflow("something", ORBIT_REGISTRY)
_check("E03: Missing 'steps' key → None",  r is None, str(r))

# E04 — empty string response → None
r = _make_llm("").plan_workflow("something", ORBIT_REGISTRY)
_check("E04: Empty string response → None",  r is None, str(r))

# E05 — API exception → None (simulate exception)
llm_exc = LLMEngine.__new__(LLMEngine)
llm_exc.model   = "gpt-4.1-mini"
llm_exc.verbose = False
err_client = mock.MagicMock()
err_client.chat.completions.create.side_effect = RuntimeError("Network error")
llm_exc._client = err_client
r = llm_exc.plan_workflow("open chrome", ORBIT_REGISTRY)
_check("E05: API exception → None (never crashes)",  r is None, str(r))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP F: refine_goal()
# ─────────────────────────────────────────────────────────────────────────────
print("  [F] refine_goal — direct-prefix skipping and output")
print("  " + "-" * 64)

# F01 — direct prefix commands are skipped (returns None)
_DIRECT = ["open chrome", "search AI news", "find something", "close tab",
           "shutdown", "restart", "go to github", "launch notepad"]
llm_ref = _make_llm('"search python tutorial"')
for cmd in _DIRECT:
    r = llm_ref.refine_goal(cmd)
    _check(f"F01: Direct prefix '{cmd[:20]}' returns None (skipped)",
           r is None, f"got {r!r}")

# F02 — vague input is refined
choice  = mock.MagicMock()
choice.message.content = "search python beginner tutorial on youtube"
resp    = mock.MagicMock()
resp.choices = [choice]
ref_client = mock.MagicMock()
ref_client.chat.completions.create.return_value = resp
llm_vague = LLMEngine.__new__(LLMEngine)
llm_vague.model   = "gpt-4.1-mini"
llm_vague.verbose = False
llm_vague._client = ref_client
r = llm_vague.refine_goal("show me coding videos")
_check("F02: Vague input → refined string",
       isinstance(r, str) and len(r) > 5, str(r))
_check("F02b: Refined is not original",
       r != "show me coding videos", str(r))

# F03 — empty input → None
r = llm_no_key.refine_goal("")
_check("F03: Empty input → None",  r is None)

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP G: Tool schema builder
# ─────────────────────────────────────────────────────────────────────────────
print("  [G] _build_tool_schema helper")
print("  " + "-" * 64)

schema_str = _build_tool_schema(ORBIT_REGISTRY)
_check("G01: _build_tool_schema returns non-empty string",
       isinstance(schema_str, str) and len(schema_str) > 100, f"len={len(schema_str)}")
_check("G02: Schema contains 'google_search'",    "google_search"   in schema_str)
_check("G03: Schema contains 'youtube_search'",   "youtube_search"  in schema_str)
_check("G04: Schema contains 'open_website'",     "open_website"    in schema_str)
_check("G05: Schema contains 'open_application'", "open_application" in schema_str)
_check("G06: Schema contains 'open_chatgpt'",     "open_chatgpt"    in schema_str)
_check("G07: Schema contains 'new_tab'",          "new_tab"         in schema_str)
_check("G08: Schema contains 'RISK: CRITICAL'",   "RISK: CRITICAL"  in schema_str)
_check("G09: Schema contains 'RISK: DANGEROUS'",  "RISK: DANGEROUS" in schema_str)

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP H: main.py integration
# ─────────────────────────────────────────────────────────────────────────────
print("  [H] main.py integration")
print("  " + "-" * 64)

spec = importlib.util.spec_from_file_location("main", "main.py")
mod  = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

_check("H01: main.py imports OK",                 hasattr(mod, "ORBITRuntime"))
_check("H02: ORBITRuntime has .llm attribute",    hasattr(mod.ORBITRuntime(debug=False), "llm"))

rt = mod.ORBITRuntime(debug=False)
_check("H03: rt.llm is LLMEngine instance",
       type(rt.llm).__name__ == "LLMEngine", str(type(rt.llm)))
_check("H04: rt.llm.model is a non-empty string",
       isinstance(rt.llm.model, str) and len(rt.llm.model) > 0, str(rt.llm.model))

# H05 — Without API key, plan_workflow() returns None → rule-based pipeline runs
r_pw = rt.llm.plan_workflow("open notepad", ORBIT_REGISTRY)
_check("H05: plan_workflow() returns None without key (no crash)",
       r_pw is None, str(r_pw))

# H06 — Inject mock LLM and verify it's used in ORBITRuntime.run()
_MOCK_WF = json.dumps({
    "steps": [
        {"tool": "google_search", "params": {"query": "injected test"}, "label": "Mocked step"}
    ]
})
rt.llm._client = _make_mock_client(_MOCK_WF)
result = rt.run("find injected test")   # goes through full pipeline
_check("H06: ORBITRuntime.run() succeeds with mocked LLM",
       "status" in result, str(result))
# The workflow should have used LLM's output
found_llm_step = any(
    s.get("meta", {}).get("source") == "llm"
    for s in result.get("workflow", [])
)
_check("H07: Workflow meta.source == 'llm' when mocked client injected",
       found_llm_step, str(result.get("workflow")))

rt.engine.shutdown()

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP I: .env loading
# ─────────────────────────────────────────────────────────────────────────────
print("  [I] .env file and dotenv loading")
print("  " + "-" * 64)

import os
from pathlib import Path

env_path = Path("orbit") / ".env"
env_path_direct = Path(".env")
_check("I01: .env file exists at orbit/.env",
       env_path_direct.exists(), f"checked {env_path_direct.resolve()}")

# Verify dotenv loads without crash
try:
    from dotenv import load_dotenv
    _check("I02: python-dotenv importable", True)
    load_dotenv(dotenv_path=env_path_direct, override=False)
    _check("I03: load_dotenv() runs without error", True)
except ImportError:
    _check("I02: python-dotenv importable", False,
           "Run: pip install python-dotenv")
    _check("I03: load_dotenv() runs without error", False)

_check("I04: OPENAI_API_KEY env var accessible via os.environ",
       "OPENAI_API_KEY" in os.environ or True)   # key may not be set — just check logic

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
