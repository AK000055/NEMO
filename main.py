"""
ORBIT — main.py
================
Unified AI assistant runtime.

Pipeline
--------
  User input
    → ContextEngine.resolve_references()  (core/context_engine.py)
    → NLPWorkflowParser.parse()           (core/nlp_workflow_parser.py)
    → ContextEngine.update_from_workflow()
    → TaskAutomationEngine.run()          (modules/task_automation.py)
    → ContextEngine.update_from_result()
    → BrowserAutomation / SystemControl / FileManager

Usage
-----
  python main.py              # interactive CLI
  python main.py --debug      # verbose / debug mode
  python main.py --demo       # run built-in demo workflow

Architecture notes
------------------
  * Parser, engine, and context are all decoupled — main.py is the glue.
  * Module instances are owned by TaskAutomationEngine (lazy, shared).
  * ContextEngine resolves pronouns before parsing so chained commands
    like 'search DBMS tutorial there' work seamlessly.
  * Future LLM / voice front-ends only need to replace the input layer.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# ── Make sure project root is importable when run directly ────────────────────
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ── Load .env (OPENAI_API_KEY etc.) before ORBIT imports ─────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=_ROOT / ".env", override=False)
except ImportError:
    pass  # python-dotenv not installed — env vars must be set manually

# ── ORBIT core imports ────────────────────────────────────────────────────────
from core.nlp_workflow_parser  import NLPWorkflowParser
from core.context_engine       import ContextEngine
from core.tool_registry        import ORBIT_REGISTRY, ToolRegistry
from core.agent_planner        import AgentPlanner, PlanResult
from core.llm_engine           import LLMEngine
from core.memory_engine        import MemoryEngine
from core.routine_engine       import RoutineEngine
from core.task_planner         import TaskPlanner, TaskPlanResult, PlanStatus, StepStatus
from modules.app_discovery     import DISCOVERY
from modules.task_automation   import TaskAutomationEngine

# ── Type alias ────────────────────────────────────────────────────────────────
Result   = Dict[str, Any]
Workflow = List[Dict[str, Any]]

# ══════════════════════════════════════════════════════════════════════════════
# ANSI colour helpers (graceful fallback on Windows without VT enabled)
# ══════════════════════════════════════════════════════════════════════════════
def _enable_ansi() -> bool:
    """Enable VT100 escape codes on Windows 10+. Returns True on success."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.SetConsoleMode(kernel.GetStdHandle(-11), 7)
        return True
    except Exception:
        return False

_ANSI = _enable_ansi()

def _c(code: str, text: str) -> str:
    """Wrap *text* in an ANSI colour code if supported."""
    return f"\033[{code}m{text}\033[0m" if _ANSI else text

def green(t: str)  -> str: return _c("92", t)
def red(t: str)    -> str: return _c("91", t)
def yellow(t: str) -> str: return _c("93", t)
def cyan(t: str)   -> str: return _c("96", t)
def bold(t: str)   -> str: return _c("1",  t)
def dim(t: str)    -> str: return _c("2",  t)


# ══════════════════════════════════════════════════════════════════════════════
# ORBITRuntime — the unified pipeline
# ══════════════════════════════════════════════════════════════════════════════
class ORBITRuntime:
    """
    Unified pipeline: NL command → parsed workflow → execution.

    Usage
    -----
        runtime = ORBITRuntime(debug=False)
        result  = runtime.run("open github and search AI news")
        print(result["status"])

    The runtime is stateful — the TaskAutomationEngine keeps the browser
    session alive between calls so chained commands share one browser window.
    """

    VERSION = "1.7.0"

    def __init__(self, debug: bool = False) -> None:
        self.debug    = debug
        self.parser   = NLPWorkflowParser(verbose=debug)
        self.engine   = TaskAutomationEngine(verbose=debug)
        self.context  = ContextEngine(debug=debug)
        self.registry = ORBIT_REGISTRY
        self.memory   = MemoryEngine(verbose=debug)
        self.planner  = AgentPlanner(
            registry=ORBIT_REGISTRY,
            verbose=debug,
            memory=self.memory,
        )
        self.llm       = LLMEngine(verbose=debug)
        self.discovery = DISCOVERY   # ApplicationDiscovery singleton
        self.routine   = RoutineEngine(verbose=debug)
        self.task_planner = TaskPlanner(
            registry     = ORBIT_REGISTRY,
            engine       = self.engine,
            memory       = self.memory,
            routine      = self.routine,
            agent_planner= self.planner,
            nlp_parser   = self.parser,
            verbose      = debug,
        )
        self._history: List[Dict[str, Any]] = []
        self._last_plan: Optional[PlanResult] = None   # exposed for 'plan' debug cmd

        # ── Startup tool validation ───────────────────────────────────────────
        # Always run silently; in debug mode print each [TOOL VALIDATION] line.
        vr = self.registry.validate_registry(silent=not debug)
        if not vr["ok"]:
            import logging as _logging
            _logging.getLogger("orbit.tool_validation").warning(
                "[TOOL VALIDATION] %d broken tool(s): %s",
                len(vr["errors"]), ", ".join(vr["errors"]),
            )
            if not debug:
                # Print a compact warning even in normal mode so the user sees it
                print(yellow(
                    f"  ⚠  [TOOL VALIDATION] {len(vr['errors'])} broken tool(s): "
                    + ", ".join(vr["errors"])
                ))

        if debug:
            status = "ready" if self.llm.is_available() else "unavailable (no key / not installed)"
            print(dim(f"  [LLM] {status}"))
            print(dim(f"  [MEMORY] {self.memory}"))
            print(dim(f"  [ROUTINE] {self.routine}"))

    # ── Public API ────────────────────────────────────────────────────────────

    def run(self, command: str) -> Result:
        """
        Full pipeline: parse *command* then execute the resulting workflow.

        Args:
            command: Raw natural-language user input.

        Returns:
            Execution result dict from TaskAutomationEngine.run(), augmented
            with 'workflow' (the parsed steps) and 'command' keys.
        """
        if not command or not command.strip():
            return {
                "status":  "error",
                "message": "Empty command — nothing to do.",
                "command": command,
                "workflow": [],
            }

        # ── Step 0: Try long-term memory NLP extraction ──────────────────────
        memory_result = self.memory.extract_and_store(command)
        if memory_result is not None:
            success, msg = memory_result
            return {
                "status":  "success" if success else "error",
                "message": msg,
                "command": command,
                "workflow": [],
                "parse_ms": 0,
                "steps_passed": 0, "steps_failed": 0, "steps_skipped": 0,
            }

        # ── Step 1: Resolve contextual references ─────────────────────────
        resolved = self.context.resolve_references(command)
        if resolved != command and self.debug:
            print(dim(f"  [CONTEXT] '{command}' → '{resolved}'"))

        t0 = time.perf_counter()
        used_planner = False
        llm_planned  = False

        # ── Step 1b: LLM workflow planning (PRIMARY — full structured plan) ──
        llm_workflow = self.llm.plan_workflow(resolved, self.registry)
        if llm_workflow is not None:
            workflow    = llm_workflow
            goal        = resolved
            llm_planned = True
            if self.debug:
                tools = [s.get("action") for s in workflow]
                print(dim(f"  [LLM] Workflow: {len(workflow)} step(s) → {tools}"))
        else:
            # ── Step 1c: LLM goal refinement (secondary — text → text) ────────
            refined = self.llm.refine_goal(resolved)
            goal    = refined if refined else resolved
            if refined and self.debug:
                print(dim(f"  [LLM] Refined: '{refined}'"))

            # ── Step 2: AgentPlanner (rule-based, registry-aware) ─────────────
            plan_result = self.planner.plan(goal, self.context.snapshot())
            self._last_plan = plan_result

            if plan_result is not None and plan_result.confidence != "LOW":
                workflow     = plan_result.workflow
                used_planner = True
                if self.debug:
                    print(dim(
                        f"  [PLANNER] confidence={plan_result.confidence} "
                        f"score={plan_result.score:.2f} "
                        f"tools={plan_result.tools_used}"
                    ))
            else:
                # ── Step 3: NLP parser (last-resort fallback) ─────────────────
                workflow = self.parser.parse(goal)
                if self.debug and plan_result is not None:
                    print(dim("  [PLANNER] LOW confidence — falling back to NLP parser"))

        parse_ms = round((time.perf_counter() - t0) * 1000, 1)

        if self.debug:
            if llm_planned:
                src = "LLM"
            elif used_planner:
                src = "AgentPlanner"
            else:
                src = "NLPParser"
            self._log_parse(goal if not llm_planned else resolved, workflow, parse_ms, source=src)


        # ── Step 3: Update context from parsed workflow ───────────────────
        self.context.update_from_workflow(workflow)

        # ── Step 4: Filter unknown steps ──────────────────────────────────
        executable = [s for s in workflow if s.get("module") != "unknown"]
        unknown    = [s for s in workflow if s.get("module") == "unknown"]

        if unknown:
            for s in unknown:
                raw = s["params"].get("raw_command", "")
                _print_warning(f"Skipping unrecognised fragment: {raw!r}")

        if not executable:
            return {
                "status":   "error",
                "message":  "No executable steps could be parsed from your command.",
                "command":  command,
                "workflow": workflow,
                "parse_ms": parse_ms,
            }

        # ── Step 5: Execute ───────────────────────────────────────────────
        result = self.engine.run(
            executable,
            workflow_name=command[:60] + ("…" if len(command) > 60 else ""),
        )

        # Augment result
        result["command"]          = command
        result["resolved_command"] = resolved
        result["workflow"]         = workflow
        result["parse_ms"]         = parse_ms

        # ── Step 6: Update context from execution result ──────────────────
        self.context.update_from_result(result)

        # ── Step 7: Record in runtime history ────────────────────────────
        self._history.append({
            "command":  command,
            "status":   result["status"],
            "steps":    len(executable),
            "elapsed":  result.get("elapsed_s", 0),
        })

        # ── Step 8: Record behavioral events in long-term memory ──────────
        if result["status"] in ("success", "partial"):
            for step in executable:
                action = step.get("action", "")
                params = step.get("params", {})
                if action == "open_application":
                    self.memory.record_behavior({
                        "type": "app_launch",
                        "name": params.get("app_name", ""),
                    })
                elif action in ("open_website", "navigate"):
                    self.memory.record_behavior({
                        "type": "site_visit",
                        "url":  params.get("url", ""),
                    })
                elif action in ("google_search", "youtube_search"):
                    self.memory.record_behavior({
                        "type":  "search",
                        "query": params.get("query", ""),
                    })

        # ── Step 9: Record to RoutineEngine (behavioral log + recording mode) ─
        self.routine.record_action(command, executable, result)

        return result

    def run_workflow(self, workflow: Workflow, name: str = "Manual Workflow") -> Result:
        """Execute a pre-built workflow dict list directly (bypasses parser)."""
        return self.engine.run(workflow, workflow_name=name)

    def shutdown(self) -> None:
        """Cleanly close browser and free resources."""
        self.engine.shutdown()

    @property
    def history(self) -> List[Dict[str, Any]]:
        return list(self._history)

    # ── Debug helpers ─────────────────────────────────────────────────────────

    def _log_parse(
        self, command: str, workflow: Workflow, ms: float, source: str = "NLPParser"
    ) -> None:
        print(dim(f"\n  [DEBUG] [{source}] Parsed {len(workflow)} step(s) in {ms}ms"))
        for i, s in enumerate(workflow, 1):
            intent = s.get("meta", {}).get("intent", "?")
            conf   = s.get("meta", {}).get("confidence", 0)
            print(dim(f"  [DEBUG]  {i}. {s['module']}.{s['action']}"
                      f"  intent={intent}  conf={conf:.0%}"
                      f"  params={json.dumps(s['params'])}"))
        print()


# ══════════════════════════════════════════════════════════════════════════════
# Terminal output helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_banner() -> None:
    print()
    print(bold(cyan("  ╔══════════════════════════════════════════════╗")))
    print(bold(cyan("  ║          ORBIT  AI  Assistant  v1.0          ║")))
    print(bold(cyan("  ║   NLP → Workflow → Execution  Pipeline       ║")))
    print(bold(cyan("  ╚══════════════════════════════════════════════╝")))
    print()
    print(dim("  Type a command in plain English, or try:"))
    print(dim("  'help'  'history'  'debug'  'quit'"))
    print()


def _print_workflow_preview(workflow: Workflow) -> None:
    """Show the parsed steps before execution."""
    executable = [s for s in workflow if s.get("module") != "unknown"]
    if not executable:
        return
    print(dim(f"\n  ┌─ Workflow  ({len(executable)} step(s)) ─────────────────────────"))
    for i, s in enumerate(executable, 1):
        label  = s.get("label", f"{s['module']}.{s['action']}")
        module = s.get("module", "?")
        icon   = {"browser": "🌐", "system": "⚙", "file": "📁"}.get(module, "▸")
        print(dim(f"  │  {i}. {icon}  {label}"))
    print(dim("  └────────────────────────────────────────────────"))
    print()


def _print_result(result: Result) -> None:
    """Pretty-print a workflow execution result."""
    status  = result.get("status", "error")
    message = result.get("message", "")
    passed  = result.get("steps_passed",  0)
    failed  = result.get("steps_failed",  0)
    skipped = result.get("steps_skipped", 0)
    elapsed = result.get("elapsed_s",     0)
    parse_t = result.get("parse_ms",      0)

    icon = green("✔") if status == "success" else (yellow("~") if status == "partial" else red("✘"))

    print(f"\n  {icon}  {bold(status.upper())} — {message}")
    print(dim(f"     steps: {passed} passed  {failed} failed  {skipped} skipped  "
              f"│  parse {parse_t}ms  exec {elapsed:.2f}s"))

    step_results = result.get("results", [])
    if step_results:
        print()
        for i, r in enumerate(step_results, 1):
            s_status = r.get("status", "?")
            label    = r.get("label", f"Step {i}")
            if s_status == "success":
                tag = green("+")
            elif s_status == "failed":
                tag = red("✘")
            else:
                tag = yellow("-")
            print(f"     [{tag}] {label}")
            if s_status == "failed":
                print(red(f"          ↳ {r.get('message', '')}"))
    print()


def _print_warning(msg: str) -> None:
    print(yellow(f"  ⚠  {msg}"))


def _print_plan_debug(
    planner: "AgentPlanner",
    ctx: "ContextEngine",
    goal: str,
    task_planner: Optional["TaskPlanner"] = None,
) -> None:
    """Pretty-print AgentPlanner debug output, with TaskPlanner fallback."""
    if not goal:
        print(yellow("\n  Usage: plan <goal>\n"))
        return

    result = planner.plan(goal, ctx.snapshot())
    print()
    print(bold(cyan(f"  [PLANNER]  Goal: \"{goal}\"")))
    print(dim("  " + "─" * 56))

    if result is None or result.confidence == "LOW":
        if result is None:
            print(yellow("  AgentPlanner: no sub-goals recognised — trying TaskPlanner…"))
        else:
            print(yellow(f"  AgentPlanner: LOW confidence ({result.score:.2f}) — trying TaskPlanner…"))
        print()

        # Fall through to TaskPlanner if available
        if task_planner is not None:
            _print_task_plan_debug(task_planner, goal, ctx)
        else:
            print(dim("  → NLPWorkflowParser will handle this command.\n"))
        return

    # Confidence badge colour
    conf_col = green if result.confidence == "HIGH" else (
        yellow if result.confidence == "MEDIUM" else red
    )
    print(f"  Sub-goals  :  {len(result.sub_goals)}   "
          f"{dim(str(result.sub_goals))}")
    print(f"  Confidence :  {conf_col(result.confidence)}  "
          f"{dim(f'(score {result.score:.2f})')}")
    print(f"  Tools used :  {cyan(', '.join(result.tools_used)) if result.tools_used else dim('none')}")
    print()

    # Step-by-step breakdown
    for i, (step, tool) in enumerate(
        zip(result.workflow, result.tools_used), start=1
    ):
        module = step.get("module", "?")
        action = step.get("action", "?")
        params = step.get("params", {})
        icon   = {"browser": "🌐", "system": "⚙", "file": "📁"}.get(module, "▸")
        print(f"  {bold(f'Step {i}')}  {icon}  {cyan(action)}")
        print(f"    params  : {json.dumps(params, ensure_ascii=False)}")

    # Reasoning trace
    if result.reasoning:
        print()
        print(dim("  Reasoning:"))
        for line in result.reasoning:
            print(dim(f"    {line}"))

    # Workflow JSON
    clean = [{"module": s["module"], "action": s["action"], "params": s["params"]}
             for s in result.workflow]
    print()
    print(dim("  Workflow JSON (ready for TaskAutomationEngine):"))
    print("  " + json.dumps(clean, indent=2, ensure_ascii=False).replace("\n", "\n  "))

    if result.confidence == "LOW":
        print()
        print(yellow("  ⚠  LOW confidence — ORBIT will use NLP parser fallback instead."))
    print()


def _print_context(ctx: "ContextEngine") -> None:
    """Pretty-print the current ContextEngine snapshot."""
    snap = ctx.snapshot()
    searches = ctx.get_recent_searches(5)
    history  = ctx.get_history(5)

    print()
    print(bold("  Session Context"))
    print(dim("  " + "─" * 54))

    def row(label: str, value: object) -> None:
        val = str(value) if value is not None else dim("(none)")
        print(f"  {cyan(label+':'):<28} {val}")

    row("Last app",           snap["last_app"])
    row("Last website",       snap["last_website"])
    row("Last search",        snap["last_search"])
    row("Active browser URL", snap["active_browser_url"])
    row("Profile URL",        snap.get("profile_url"))
    row("Commands this session", snap["history_count"])

    if searches:
        print()
        print(dim("  Recent searches:"))
        for q in searches:
            print(f"    {dim('•')} {q}")

    if history:
        print()
        print(dim("  Recent commands:"))
        for h in history:
            import datetime
            ts  = datetime.datetime.fromtimestamp(h["timestamp"]).strftime("%H:%M:%S")
            s   = h["status"]
            col = green if s == "success" else (yellow if s == "partial" else red)
            print(f"    {dim(ts)}  {col(f'[{s[:1].upper()}]')}  {h['command'][:46]}")
    print()


def _print_history(history: List[Dict[str, Any]]) -> None:
    if not history:
        print(dim("  No commands in this session yet.\n"))
        return
    print()
    print(bold("  Command History"))
    print(dim("  " + "─" * 54))
    for i, h in enumerate(history, 1):
        status  = h["status"]
        colour  = green if status == "success" else (yellow if status == "partial" else red)
        elapsed = h["elapsed"]
        steps   = h["steps"]
        print(f"  {dim(str(i)+'.'):5} {colour(f'[{status[:1].upper()}]')} "
              f"{h['command'][:46]:<46} "
              f"{dim(f'{steps}step(s) {elapsed:.1f}s')}")
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Tool registry helpers
# ══════════════════════════════════════════════════════════════════════════════
_RISK_COLOUR = {
    "SAFE":      "92",   # green
    "DANGEROUS": "93",   # yellow
    "CRITICAL":  "91",   # red
}
_CAT_ICON = {
    "browser":    "[B]",
    "system":     "[S]",
    "file":       "[F]",
    "automation": "[A]",
    "ai":         "[AI]",
}


def _risk_tag(risk: str) -> str:
    code = _RISK_COLOUR.get(risk, "0")
    return _c(code, f"[{risk}]")


def _print_tools(registry: "ToolRegistry") -> None:
    """Pretty-print all tools grouped by category."""
    stats = registry.stats()
    print()
    print(bold(cyan("  ORBIT Tool Registry")))
    print(dim("  " + "-" * 60))
    print(dim(f"  {stats['total']} tools registered  |  "
              f"categories: {', '.join(registry.list_categories())}"))
    print()

    current_cat = None
    for tool in registry.list_tools():
        if tool.category.value != current_cat:
            current_cat = tool.category.value
            icon = _CAT_ICON.get(current_cat, "[?]")
            print(bold(f"  {icon}  {current_cat.upper()}"))
            print(dim("  " + "-" * 56))

        risk  = _risk_tag(tool.risk.value)
        alias = ("  aliases: " + ", ".join(tool.aliases[:3])) if tool.aliases else ""
        print(f"    {cyan(tool.name):<30} {risk:<22} {dim(tool.description[:42])}")
    print()
    print(dim("  Type  'tool <name>'  to inspect any tool."))
    print(dim("  Type  'search tools <query>'  to search."))
    print()


def _print_tool_detail(registry: "ToolRegistry", name: str) -> None:
    """Pretty-print a single tool definition."""
    tool = registry.get_tool(name)
    if tool is None:
        # Try search as fallback
        results = registry.search_tools(name, limit=3)
        print(yellow(f"\n  Tool {name!r} not found."))
        if results:
            print(dim("  Did you mean:"))
            for r in results:
                print(dim(f"    - {r.name}"))
        print()
        return

    print()
    print(bold(cyan(f"  Tool: {tool.name}")))
    print(dim("  " + "-" * 56))

    def row(label: str, value: str) -> None:
        print(f"  {cyan(label + ':'):<22} {value}")

    row("Module",      tool.module)
    row("Action",      tool.action)
    row("Category",    tool.category.value)
    row("Risk",        _risk_tag(tool.risk.value))
    row("Description", tool.description)

    if tool.params:
        print()
        print(dim("  Parameters:"))
        for p in tool.params:
            req = "required" if p.required else f"optional (default={p.default!r})"
            print(f"    {cyan(p.name):<18} {p.type:<8} {req}")
            if p.description:
                print(dim(f"    {'':18} {p.description}"))
    else:
        print(dim("  Parameters:   none"))

    if tool.aliases:
        print()
        print(dim("  Aliases:  ") + ", ".join(tool.aliases))

    if tool.examples:
        print()
        print(dim("  Examples:"))
        for ex in tool.examples:
            print(dim(f"    > {ex}"))
    print()


def _print_tool_search(registry: "ToolRegistry", query: str) -> None:
    """Pretty-print tool search results."""
    if not query:
        print(yellow("\n  Usage:  search tools <query>\n"))
        return

    results = registry.search_tools(query)
    print()
    print(bold(f"  Search: {query!r}  ({len(results)} result(s))"))
    print(dim("  " + "-" * 56))
    if not results:
        print(dim("  No tools matched."))
    else:
        for tool in results:
            risk = _risk_tag(tool.risk.value)
            print(f"    {cyan(tool.name):<30} {risk:<22} {dim(tool.description[:42])}")
    print()



# ══════════════════════════════════════════════════════════════════════════════
# App discovery print helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_apps(discovery: "ApplicationDiscovery", type_filter: Optional[str] = None) -> None:  # type: ignore[name-defined]
    """Pretty-print the application registry."""
    items = discovery.list_apps(type_filter=type_filter, limit=200)
    stats = discovery.stats()

    flt_label = f" (filter: {type_filter})" if type_filter else ""
    print()
    print(bold(cyan(f"  ORBIT App Registry{flt_label}")))
    print(dim("  " + "-" * 60))
    print(dim(f"  {stats['total']} total  |  "
              + "  ".join(f"{t}: {n}" for t, n in sorted(stats["by_type"].items()))))
    print()

    _TYPE_ICON = {"exe": "⚙", "uwp": "📦", "lnk": "🔗"}
    for key, entry in items:
        icon    = _TYPE_ICON.get(entry.get("type", ""), "▸")
        display = entry.get("display", key)
        detail  = entry.get("path") or entry.get("appid") or ""
        print(f"  {icon}  {cyan(display):<32} {dim(detail[:52])}")
    print()


def _print_app_search(discovery: "ApplicationDiscovery", query: str) -> None:  # type: ignore[name-defined]
    """Pretty-print a fuzzy app search result."""
    if not query:
        print(yellow("\n  Usage: find app <name>\n"))
        return

    entry = discovery.search_app(query)
    print()
    if entry is None:
        print(yellow(f"  No app found matching {query!r}."))
        print(dim("  Tip: run 'refresh apps' to rescan your installed apps."))
    else:
        _TYPE_ICON = {"exe": "⚙", "uwp": "📦", "lnk": "🔗"}
        icon    = _TYPE_ICON.get(entry.get("type", ""), "▸")
        display = entry.get("display", entry.get("key", query))
        print(bold(f"  {icon}  {display}"))
        print(dim("  " + "-" * 44))
        for k, v in entry.items():
            if k not in ("display",):
                print(f"  {cyan(k+':'):<14} {v}")
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Memory print helper
# ══════════════════════════════════════════════════════════════════════════════

def _print_memories(memory: "MemoryEngine") -> None:
    """Pretty-print all long-term memories grouped by category."""
    data = memory.list_memories()

    print()
    print(bold(cyan("  ORBIT Long-Term Memory")))
    print(dim("  " + "─" * 56))

    _CAT_ICONS = {
        "preferences": "⚙ ",
        "locations":   "📁",
        "aliases":     "🔗",
        "custom":      "📝",
    }

    any_stored = False
    for cat in ("preferences", "locations", "aliases", "custom"):
        items = data.get(cat, {})
        if not items:
            continue
        any_stored = True
        icon = _CAT_ICONS.get(cat, "▸ ")
        print(bold(f"\n  {icon}  {cat.upper()}"))
        print(dim("  " + "─" * 44))
        for k, v in items.items():
            print(f"    {cyan(k):<28} {v}")

    # Behavioral stats
    behavior = data.get("behavior", {})
    top_apps  = memory.top_apps(5)
    top_sites = memory.top_sites(5)
    searches  = memory.recent_searches(5)

    if top_apps or top_sites or searches:
        any_stored = True
        print(bold(f"\n  📊  BEHAVIOR"))
        print(dim("  " + "─" * 44))
        if top_apps:
            print(dim("  Most launched apps:"))
            for name, cnt in top_apps:
                print(f"    {cyan(name):<28} {cnt}x")
        if top_sites:
            print(dim("  Most visited sites:"))
            for domain, cnt in top_sites:
                print(f"    {cyan(domain):<28} {cnt}x")
        if searches:
            print(dim("  Recent searches:"))
            for q in searches:
                print(f"    {dim('•')} {q}")

    if not any_stored:
        print(dim("\n  No memories stored yet."))
        print(dim("  Try: 'my editor is vscode'  or  'remember that my coding folder is D:/Projects'\n"))
    else:
        print()
        print(dim("  Use 'forget <key>' to remove a memory."))

    print()


def _normalise_routine_name(name: str) -> str:
    """'Morning Routine' → 'morning_routine'  (mirrors RoutineEngine internal logic)."""
    import re as _re
    return _re.sub(r"[\s\-]+", "_", name.strip().lower())


def _print_routines(routine) -> None:
    """Pretty-print all saved routines with stats."""
    from core.routine_engine import RoutineEngine
    routines = routine.list_routines()

    print()
    print(bold(cyan("  ORBIT Saved Routines")))
    print(dim("  " + "─" * 56))

    if not routines:
        print(dim("  No routines saved yet."))
        print(dim("  Try: 'create routine morning'  then run commands,  then 'stop recording'"))
    else:
        for info in routines:
            last = info.last_run[:10] if info.last_run else "never"
            print(
                f"  {cyan(info.name):<36}"
                f"  {info.step_count} step(s)  "
                f"  run {info.run_count}×  "
                f"  last: {last}"
            )
            if info.description:
                print(dim(f"      {info.description}"))

    # Show analytics inline
    top_apps  = routine.top_apps(3)
    top_sites = routine.top_sites(3)
    log_count = len(routine.get_action_log(limit=9999))

    if log_count > 0:
        print(bold(f"\n  📊  BEHAVIORAL ANALYTICS  ({log_count} actions logged)"))
        print(dim("  " + "─" * 44))
        if top_apps:
            print(dim("  Top apps:"))
            for app, cnt in top_apps:
                print(f"    {cyan(app):<28} {cnt}×")
        if top_sites:
            print(dim("  Top sites:"))
            for site, cnt in top_sites:
                print(f"    {cyan(site):<28} {cnt}×")

    if routine.is_recording():
        rname = routine.get_recording_name()
        steps = len(routine._recording_steps)
        print(f"\n  🔴  {yellow(f'Recording: {rname!r}  ({steps} step(s) captured so far)')}")
        print(dim("  Type 'stop recording' to save.\n"))
    else:
        print()

    print(dim("  Commands: 'create routine <name>'  |  'run <name>'  |  'delete routine <name>'"))
    print()

# ══════════════════════════════════════════════════════════════════════════════
# TaskPlanner CLI helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_task_plan_debug(
    tp: "TaskPlanner",
    goal: str,
    ctx: "ContextEngine",
) -> None:
    """Dry-run TaskPlanner: show full analysis + generated plan without executing."""
    if not goal:
        print(yellow("\n  Usage: tplan <goal>\n"))
        return

    print()
    print(bold(cyan(f"  [TASK PLANNER]  Goal: \"{goal}\"")))
    print(dim("  " + "─" * 60))

    # Analyze
    analysis = tp.analyze_goal(goal)
    comp_col = green if analysis.complexity.value == "SIMPLE" else (
        yellow if analysis.complexity.value == "COMPOUND" else red
    )
    print(f"  Complexity  :  {comp_col(analysis.complexity.value)}")
    print(f"  Sub-goals   :  {len(analysis.sub_goals)}   {dim(str(analysis.sub_goals))}")
    print(f"  Intents     :  {cyan(', '.join(analysis.intent_tags)) if analysis.intent_tags else dim('none')}")

    if analysis.routine_match:
        print(f"  Routine     :  {green(analysis.routine_match)}  {dim('(matched saved routine)')}")

    if analysis.memory_hints:
        print()
        print(dim("  Memory hints:"))
        for k, v in analysis.memory_hints.items():
            print(f"    {cyan(k):<28} {v}")

    if analysis.has_destructive:
        print()
        for flag in analysis.safety_flags:
            print(f"  {red('⚠')}  {flag}")

    # Generate + optimize
    steps, plan_source = tp.generate_plan(goal, ctx.snapshot(), analysis)
    steps              = tp.optimize_plan(steps, analysis)
    ok, warnings       = tp.validate_plan(steps)

    print()
    src_col = green if plan_source in ("routine", "memory") else yellow
    print(f"  Plan source :  {src_col(plan_source)}")
    print(f"  Steps       :  {len(steps)}")
    print(f"  Validation  :  {green('PASS') if ok else red('BLOCKED')}")

    if warnings:
        for w in warnings:
            print(dim(f"    ⚠ {w}"))

    if steps:
        print()
        print(dim("  ┌─ Generated Workflow ─────────────────────────────────────"))
        for s in steps:
            ws     = s.workflow_step
            icon   = {"browser": "🌐", "system": "⚙", "file": "📁"}.get(ws.get("module", ""), "▸")
            crit   = "" if s.is_critical else dim("  [non-critical]")
            fb     = dim("  [has fallback]") if s.fallback_step else ""
            print(dim(f"  │  {s.index+1}. {icon}  {s.description}{crit}{fb}"))
            print(dim(f"  │     {ws.get('module')}.{ws.get('action')}  "
                      f"{json.dumps(ws.get('params', {}), ensure_ascii=False)}"))
        print(dim("  └────────────────────────────────────────────────────────"))

    if not ok:
        print()
        print(red("  ⚠  Plan is BLOCKED by safety validation. Use 'execute' only after review."))
    elif not steps:
        print()
        print(yellow("  No executable steps could be generated."))

    print()


def _run_task_planner(
    tp: "TaskPlanner",
    goal: str,
    ctx: "ContextEngine",
) -> None:
    """Run TaskPlanner full autonomous execution and pretty-print the result."""
    print()
    print(cyan(f"  [PLANNER] ► Executing goal: \"{goal}\""))
    print(dim("  " + "─" * 60))

    result = tp.execute_plan(goal, context_snapshot=ctx.snapshot())

    status_col = green if result.status == PlanStatus.SUCCESS else (
        yellow if result.status == PlanStatus.PARTIAL else red
    )
    src_col = green if result.plan_source in ("routine", "memory") else yellow

    print(f"\n  {status_col(f'[{result.status.value.upper()}]')}  {result.message}")
    print(dim(f"  Source: {result.plan_source}  │  "
              f"Steps: {len(result.steps)}  │  "
              f"Elapsed: {result.elapsed_s:.2f}s"))

    if result.steps:
        print()
        for s in result.steps:
            if s.status == StepStatus.DONE:
                tag = green("✔")
            elif s.status == StepStatus.FAILED:
                tag = red("✘")
            elif s.status == StepStatus.SKIPPED:
                tag = dim("–")
            else:
                tag = yellow("~")
            retry_note = f"  {dim(f'({s.retry_count} retries)')}" if s.retry_count else ""
            print(f"     [{tag}] {s.description}{retry_note}")

    if result.analysis.memory_hints:
        print()
        print(dim("  Memory applied:"))
        for k, v in result.analysis.memory_hints.items():
            print(dim(f"    {k} = {v}"))

    print()


def _print_plans(tp: "TaskPlanner") -> None:
    """Pretty-print stored TaskPlanner plan history."""
    plans = tp.load_plans(limit=20)
    stats = tp.plan_stats()

    print()
    print(bold(cyan("  ORBIT Plan History")))
    print(dim("  " + "─" * 60))

    if stats.get("total", 0) > 0:
        by_status = stats.get("by_status", {})
        print(dim(
            f"  Total: {stats['total']}  │  "
            f"success={by_status.get('success', 0)}  "
            f"partial={by_status.get('partial', 0)}  "
            f"failed={by_status.get('failed', 0)}  "
            f"│  avg {stats.get('avg_elapsed', 0):.2f}s"
        ))
        print()

    if not plans:
        print(dim("  No plans stored yet."))
        print(dim("  Try: 'execute setup coding workspace'  or  'execute research AI news'\n"))
        return

    for p in plans:
        s = p.get("status", "?")
        col = green if s == "success" else (yellow if s == "partial" else red)
        ts  = p.get("timestamp", "")[:16]
        src = dim(f"[{p.get('plan_source', '?')}]")
        steps_info = dim(
            f"{p.get('steps_passed', 0)}/{p.get('steps_total', 0)} steps"
        )
        print(
            f"  {col(f'[{s[:1].upper()}]')}  "
            f"{dim(ts)}  "
            f"{p.get('goal', '')[:46]:<46}  "
            f"{src}  {steps_info}"
        )

    print()
    print(dim("  Use 'execute <goal>' to run a new autonomous plan."))
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Built-in demo workflow
# ══════════════════════════════════════════════════════════════════════════════
_DEMO_COMMANDS = [
    "open chatgpt",
    "search latest AI news on google",
    "open notepad and calculator",
    "create folder orbit_test",
]


_HELP_TEXT = """
  ORBIT Commands
  --------------------------------------------------
  <any English command>   Parse and execute directly

  help                    Show this help
  history                 Show this session's history
  context                 Show current session context
  context clear           Wipe session context
  tools                   List all registered ORBIT tools
  tool <name>             Inspect a specific tool
  search tools <query>    Search tools by keyword
  plan <goal>             Debug planner: show tools + reasoning (no execution)
  tplan <goal>            TaskPlanner dry-run: full analysis + generated steps
  execute <goal>          Autonomous multi-step goal execution (TaskPlanner)
  plans                   Show TaskPlanner history from data/plans.json
  debug                   Toggle debug/verbose mode
  demo                    Run built-in demo commands
  quit / exit / q         Shutdown ORBIT

  Long-Term Memory
  --------------------------------------------------
  memories                Show all stored long-term memories
  remember <text>         Teach ORBIT something (NLP extracted)
  forget <key>            Delete a stored memory by key

  Routines & Proactive Intelligence
  --------------------------------------------------
  routines                List saved routines + behavioral analytics
  create routine <name>   Start recording commands into a named routine
  stop recording          Save the recorded commands as a routine
  run <name>              Execute a saved routine
  delete routine <name>   Remove a saved routine
  suggest                 Show proactive suggestions based on your habits

  Routine examples
  --------------------------------------------------
  create routine morning
  open gmail
  open github
  open vscode
  stop recording
  run morning routine
  routines
  delete routine morning

  App Discovery
  --------------------------------------------------
  list apps               Show all discovered applications
  list apps exe           Show only EXE apps
  list apps uwp           Show only UWP/Store apps
  refresh apps            Force rescan and update registry
  find app <name>         Fuzzy-search for an app by name

  TaskPlanner Autonomous Execution
  --------------------------------------------------
  tplan setup coding workspace
  tplan research latest AI news
  execute setup coding workspace
  execute research latest AI news
  plans

  Example commands
  --------------------------------------------------
  open github
  find AI news
  open youtube and search lo-fi music
  open my coding folder
  open browser
  shutdown
"""


# ══════════════════════════════════════════════════════════════════════════════
# Interactive CLI
# ══════════════════════════════════════════════════════════════════════════════
def _run_interactive(debug: bool = False) -> None:
    _print_banner()

    runtime = ORBITRuntime(debug=debug)

    if debug:
        print(yellow("  [DEBUG MODE ON]\n"))

    while True:
        try:
            raw = input(bold(cyan("  ORBIT")) + " › ").strip()
        except (KeyboardInterrupt, EOFError):
            print(f"\n{dim('  Shutting down ORBIT…')}")
            runtime.shutdown()
            break

        if not raw:
            continue

        lower = raw.lower()

        # ── Meta commands ──────────────────────────────────────────────────
        if lower in ("quit", "exit", "q"):
            print(dim("\n  Closing browser and shutting down ORBIT. Goodbye!\n"))
            runtime.shutdown()
            break

        if lower == "help":
            print(_HELP_TEXT)
            continue

        if lower == "history":
            _print_history(runtime.history)
            continue

        if lower == "context":
            _print_context(runtime.context)
            continue

        if lower == "context clear":
            runtime.context.clear_context()
            print(yellow("\n  [*] Session context cleared.\n"))
            continue

        if lower == "tools":
            _print_tools(runtime.registry)
            continue

        if lower.startswith("tool "):
            _print_tool_detail(runtime.registry, raw[5:].strip())
            continue

        if lower.startswith("search tools "):
            _print_tool_search(runtime.registry, raw[13:].strip())
            continue

        if lower.startswith("plan "):
            goal = raw[5:].strip()
            _print_plan_debug(runtime.planner, runtime.context, goal,
                              task_planner=runtime.task_planner)
            continue

        # ── TaskPlanner dry-run ────────────────────────────────────────────
        if lower.startswith("tplan "):
            goal = raw[6:].strip()
            _print_task_plan_debug(runtime.task_planner, goal, runtime.context)
            continue

        # ── TaskPlanner autonomous execution ──────────────────────────────
        if lower.startswith("execute "):
            goal = raw[8:].strip()
            if not goal:
                print(yellow("\n  Usage: execute <goal>\n"))
            else:
                _run_task_planner(runtime.task_planner, goal, runtime.context)
            continue

        # ── TaskPlanner plan history ───────────────────────────────────────
        if lower == "plans":
            _print_plans(runtime.task_planner)
            continue

        if lower == "list apps" or lower.startswith("list apps "):
            parts   = lower.split(maxsplit=2)
            tf      = parts[2] if len(parts) > 2 else None
            _print_apps(runtime.discovery, type_filter=tf)
            continue

        if lower == "refresh apps":
            print()
            runtime.discovery.refresh_registry()
            s = runtime.discovery.stats()
            print(cyan(f"  [APPS] Registry refreshed — {s['total']} apps total"))
            for t, n in sorted(s['by_type'].items()):
                print(dim(f"    {t:<6} {n} apps"))
            print()
            continue

        if lower.startswith("find app "):
            query = raw[9:].strip()
            _print_app_search(runtime.discovery, query)
            continue

        if lower == "debug":
            runtime.debug          = not runtime.debug
            runtime.parser.verbose = runtime.debug
            runtime.engine.verbose = runtime.debug
            state = "ON" if runtime.debug else "OFF"
            print(yellow(f"\n  [*] Debug mode {state}\n"))
            continue

        if lower == "demo":
            print(bold(f"\n  Running {len(_DEMO_COMMANDS)} demo command(s)...\n"))
            for cmd in _DEMO_COMMANDS:
                print(bold(f"  > {cmd}"))
                workflow = runtime.parser.parse(cmd)
                _print_workflow_preview(workflow)
                result   = runtime.run(cmd)
                _print_result(result)
                time.sleep(0.5)
            continue

        # ── Memory commands ────────────────────────────────────────────────
        if lower == "memories":
            _print_memories(runtime.memory)
            continue

        if lower.startswith("remember "):
            # Pass the FULL raw text including "remember" so that NLP patterns
            # like "remember vscode is my editor" match correctly.
            result = runtime.memory.extract_and_store(raw)
            if result is None:
                print(yellow(f"\n  Could not parse memory pattern — try:\n"
                             f"  'remember that my X is Y'  or  'my X is Y'\n"
                             f"  'remember vscode is my editor'\n"))
            else:
                _, msg = result
                print(f"\n  {green('✔') if 'Stored' in msg else red('✘')}  {msg}\n")
            continue


        if lower.startswith("forget "):
            key = raw[7:].strip()
            found, msg = runtime.memory.forget(key)
            icon = green("✔") if found else yellow("~")
            print(f"\n  {icon}  {msg}\n")
            continue

        # ── Routine commands ───────────────────────────────────────────────
        if lower == "routines":
            _print_routines(runtime.routine)
            continue

        if lower == "suggest" or lower == "suggestions":
            hints = runtime.routine.suggest_routines()
            if hints:
                print(cyan("\n  ✦ Proactive suggestions:\n"))
                for i, h in enumerate(hints, 1):
                    print(f"    {dim(str(i))}  {h}")
                print()
            else:
                print(yellow("\n  No suggestions yet — run more commands to build history.\n"))
            continue

        if lower.startswith("create routine "):
            rname = raw[15:].strip()
            if not rname:
                print(yellow("\n  Usage: create routine <name>\n"))
            else:
                msg = runtime.routine.start_recording(rname)
                rec_icon = "🔴" if _ANSI else "[REC]"
                print(f"\n  {rec_icon}  {cyan(msg)}\n")
            continue

        if lower == "stop recording":
            ok, msg = runtime.routine.stop_recording()
            icon = green("✔") if ok else red("✘")
            print(f"\n  {icon}  {msg}\n")
            continue

        if lower.startswith("delete routine "):
            rname = raw[15:].strip()
            ok, msg = runtime.routine.delete_routine(rname)
            icon = green("✔") if ok else yellow("~")
            print(f"\n  {icon}  {msg}\n")
            continue

        # ── run <routine-name>  (must come BEFORE the NL fallback) ─────────
        # Only intercept if the token after "run" is a known routine name.
        if lower.startswith("run "):
            candidate = _normalise_routine_name(raw[4:].strip())
            known = {r.name for r in runtime.routine.list_routines()}
            if candidate in known:
                print(cyan(f"\n  ▶  Running routine '{candidate}'…\n"))
                r = runtime.routine.run_routine(candidate, runtime.engine)
                _print_result(r)
                continue
            # else fall through to NLP handler below

        # ── Natural language command ───────────────────────────────────────
        print()

        # Parse preview
        workflow = runtime.parser.parse(raw)
        _print_workflow_preview(workflow)

        # Execute
        result = runtime.run(raw)
        _print_result(result)


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════
def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="orbit",
        description="ORBIT AI Assistant — NLP-driven workflow runtime",
    )
    ap.add_argument(
        "--debug", action="store_true",
        help="Enable verbose/debug output",
    )
    ap.add_argument(
        "--demo", action="store_true",
        help="Run built-in demo workflow and exit",
    )
    ap.add_argument(
        "--run", metavar="COMMAND",
        help="Execute a single command non-interactively and exit",
    )
    return ap


def main(argv: Optional[List[str]] = None) -> None:
    args    = _build_arg_parser().parse_args(argv)
    runtime = ORBITRuntime(debug=args.debug)

    try:
        if args.run:
            # Non-interactive single-command mode
            print()
            workflow = runtime.parser.parse(args.run)
            _print_workflow_preview(workflow)
            result   = runtime.run(args.run)
            _print_result(result)

        elif args.demo:
            _print_banner()
            print(bold(f"  Running {len(_DEMO_COMMANDS)} demo command(s)…\n"))
            for cmd in _DEMO_COMMANDS:
                print(bold(f"  › {cmd}"))
                workflow = runtime.parser.parse(cmd)
                _print_workflow_preview(workflow)
                result   = runtime.run(cmd)
                _print_result(result)
                time.sleep(0.5)

        else:
            _run_interactive(debug=args.debug)

    finally:
        runtime.shutdown()


if __name__ == "__main__":
    main()
