"""
ORBIT — test_tool_registry.py
==============================
Tests for ToolRegistry, ToolDefinition, and main.py integration.

Run:
    python test_tool_registry.py      # from orbit/ project root
"""
import sys
from pathlib import Path

# Force UTF-8 on Windows
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.tool_registry import (
    ToolRegistry, ToolDefinition, ParamSpec,
    Category, RiskLevel, ORBIT_REGISTRY,
)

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


print()
print("=" * 64)
print("  ORBIT Tool Registry -- Test Suite")
print("=" * 64)
print()

# ── T01: singleton has tools ──────────────────────────────────────────────────
_check("T01: ORBIT_REGISTRY is not empty",
       len(ORBIT_REGISTRY) > 0,
       f"got {len(ORBIT_REGISTRY)}")

# ── T02: all required categories present ─────────────────────────────────────
cats = set(ORBIT_REGISTRY.list_categories())
for expected_cat in ("browser", "system", "file"):
    _check(f"T02: category '{expected_cat}' present", expected_cat in cats,
           f"got: {cats}")

# ── T03: get_tool by exact name ───────────────────────────────────────────────
tool = ORBIT_REGISTRY.get_tool("google_search")
_check("T03: get_tool('google_search') returns ToolDefinition",
       tool is not None and tool.name == "google_search")

# ── T04: get_tool by alias ────────────────────────────────────────────────────
tool = ORBIT_REGISTRY.get_tool("youtube")
_check("T04: alias 'youtube' resolves to youtube_search",
       tool is not None and tool.name == "youtube_search",
       f"got: {tool}")

# ── T05: get_tool unknown returns None ───────────────────────────────────────
tool = ORBIT_REGISTRY.get_tool("nonexistent_xyz")
_check("T05: unknown tool returns None", tool is None)

# ── T06: search_tools finds browser search tools ──────────────────────────────
results = ORBIT_REGISTRY.search_tools("browser search")
names = [t.name for t in results]
_check("T06: search 'browser search' finds google_search",
       "google_search" in names, f"got: {names}")
_check("T06b: search 'browser search' finds youtube_search",
       "youtube_search" in names, f"got: {names}")

# ── T07: search_tools category filter ────────────────────────────────────────
results = ORBIT_REGISTRY.search_tools("open", category="system")
_check("T07: search 'open' in system category finds open_application",
       any(t.name == "open_application" for t in results),
       f"got: {[t.name for t in results]}")
_check("T07b: search 'open' in system does not return browser tools",
       all(t.category.value == "system" for t in results),
       f"got: {[t.category.value for t in results]}")

# ── T08: list_tools returns sorted by category then name ─────────────────────
all_tools = ORBIT_REGISTRY.list_tools()
_check("T08: list_tools returns all registered tools",
       len(all_tools) == len(ORBIT_REGISTRY),
       f"{len(all_tools)} vs {len(ORBIT_REGISTRY)}")

# ── T09: list_tools with category filter ─────────────────────────────────────
file_tools = ORBIT_REGISTRY.list_tools(category="file")
_check("T09: list_tools(category='file') only file tools",
       all(t.category == Category.FILE for t in file_tools),
       f"got: {[t.category for t in file_tools]}")
_check("T09b: file category has all 7 expected tools",
       {t.name for t in file_tools} >= {"create_folder", "delete_file",
                                         "move_file", "list_directory",
                                         "read_file", "write_file", "copy_file"})

# ── T10: list_tools with risk filter ─────────────────────────────────────────
critical = ORBIT_REGISTRY.list_tools(risk="CRITICAL")
_check("T10: risk=CRITICAL tools found",
       len(critical) >= 2, f"got {len(critical)}")
_check("T10b: shutdown and restart are CRITICAL",
       {t.name for t in critical} >= {"shutdown", "restart"})

# ── T11: validate_parameters — valid params ───────────────────────────────────
ok, errors = ORBIT_REGISTRY.validate_parameters("google_search", {"query": "AI news"})
_check("T11: valid params for google_search -> ok=True",
       ok is True and errors == [], f"errors: {errors}")

# ── T12: validate_parameters — missing required param ────────────────────────
ok, errors = ORBIT_REGISTRY.validate_parameters("google_search", {})
_check("T12: missing 'query' -> ok=False",
       ok is False and len(errors) > 0, f"errors: {errors}")

# ── T13: validate_parameters — wrong type ────────────────────────────────────
ok, errors = ORBIT_REGISTRY.validate_parameters("google_search", {"query": 123})
_check("T13: wrong type for 'query' (int) -> ok=False",
       ok is False, f"errors: {errors}")

# ── T14: validate_parameters — unknown tool ───────────────────────────────────
ok, errors = ORBIT_REGISTRY.validate_parameters("fake_tool", {})
_check("T14: unknown tool -> ok=False with error message",
       ok is False and "not registered" in errors[0].lower(),
       f"errors: {errors}")

# ── T15: ToolDefinition.to_dict() has all expected keys ──────────────────────
tool = ORBIT_REGISTRY.get_tool("open_website")
d = tool.to_dict()
expected_keys = {"name", "module", "action", "description",
                 "category", "risk", "params", "aliases", "examples", "tags"}
missing = expected_keys - set(d.keys())
_check("T15: to_dict() has all expected keys", len(missing) == 0,
       f"missing: {missing}")

# ── T16: ToolDefinition required/optional params ─────────────────────────────
tool = ORBIT_REGISTRY.get_tool("new_tab")     # url is optional
req  = tool.required_params()
opt  = tool.optional_params()
_check("T16: new_tab has no required params", len(req) == 0, f"got: {req}")
_check("T16b: new_tab has 1 optional param (url)", len(opt) == 1, f"got: {opt}")

# ── T17: custom tool registration ────────────────────────────────────────────
custom_reg = ToolRegistry()
custom_reg.register_tool(ToolDefinition(
    name        = "test_tool",
    module      = "browser",
    action      = "test_action",
    description = "A test tool",
    category    = Category.BROWSER,
    risk        = RiskLevel.SAFE,
    params      = [ParamSpec("query", "str", required=True)],
    aliases     = ["test", "tst"],
))
_check("T17: custom register_tool works",
       custom_reg.get_tool("test_tool") is not None)
_check("T17b: alias 'test' resolves in custom registry",
       custom_reg.get_tool("test") is not None)

# ── T18: duplicate registration raises ValueError ────────────────────────────
raised = False
try:
    custom_reg.register_tool(ToolDefinition(
        name="test_tool", module="x", action="y",
        description="dup", category=Category.BROWSER, risk=RiskLevel.SAFE,
    ))
except ValueError:
    raised = True
_check("T18: duplicate registration raises ValueError", raised)

# ── T19: stats() returns correct totals ──────────────────────────────────────
stats = ORBIT_REGISTRY.stats()
_check("T19: stats() total == len(registry)",
       stats["total"] == len(ORBIT_REGISTRY),
       f"got {stats}")
_check("T19b: stats() has by_category and by_risk",
       "by_category" in stats and "by_risk" in stats)

# ── T20: to_llm_schema() returns list of dicts ───────────────────────────────
schema = ORBIT_REGISTRY.to_llm_schema()
_check("T20: to_llm_schema() returns list",
       isinstance(schema, list) and len(schema) > 0)
_check("T20b: each schema entry has 'name' and 'description'",
       all("name" in s and "description" in s for s in schema))

# ── T21: main.py imports registry cleanly ────────────────────────────────────
import importlib.util
spec = importlib.util.spec_from_file_location("main", "main.py")
mod  = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
_check("T21: main.py imports OK",
       hasattr(mod, "ORBITRuntime") and mod.ORBITRuntime.VERSION == "1.7.0",
       f"version={getattr(mod.ORBITRuntime, 'VERSION', '?')}")

# ── T22: ORBITRuntime has .registry ──────────────────────────────────────────
rt = mod.ORBITRuntime(debug=False)
_check("T22: ORBITRuntime.registry is ToolRegistry",
       isinstance(rt.registry, ToolRegistry))
_check("T22b: ORBITRuntime.registry has all tools",
       len(rt.registry) == len(ORBIT_REGISTRY))
rt.engine.shutdown()

# ── T23: TaskAutomationEngine carries registry ───────────────────────────────
from modules.task_automation import TaskAutomationEngine
engine = TaskAutomationEngine(verbose=False)
_check("T23: TaskAutomationEngine.registry is set",
       engine.registry is not None)
engine.shutdown()

# ── T24: search by risk ───────────────────────────────────────────────────────
dangerous = ORBIT_REGISTRY.search_tools("file", risk="DANGEROUS")
_check("T24: search 'file' with risk=DANGEROUS finds delete_file or move_file",
       any(t.name in ("delete_file", "move_file") for t in dangerous),
       f"got: {[t.name for t in dangerous]}")

# ── T25: __contains__ operator ───────────────────────────────────────────────
_check("T25: 'google_search' in registry",
       "google_search" in ORBIT_REGISTRY)
_check("T25b: 'fake_xyz' not in registry",
       "fake_xyz" not in ORBIT_REGISTRY)

# ── T26: validate_registry() ──────────────────────────────────────────────────
print()
print("T26: validate_registry() — startup handler check")
print("-" * 64)
vr = ORBIT_REGISTRY.validate_registry(silent=False)
print("-" * 64)
_check("T26: validate_registry returns dict with 'ok', 'verified', 'errors'",
       isinstance(vr, dict) and all(k in vr for k in ("ok", "verified", "errors")))
_check("T26b: validate_registry 'ok' is True (no missing handlers)",
       vr["ok"] is True,
       f"errors: {vr.get('errors', [])}")
_check("T26c: create_folder is in verified list",
       "create_folder" in vr["verified"],
       f"verified: {vr['verified']}")
_check("T26d: errors list is empty",
       vr["errors"] == [],
       f"unexpected errors: {vr['errors']}")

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
