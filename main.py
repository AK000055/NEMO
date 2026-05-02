"""
ORBIT — main.py
================
Unified AI assistant runtime.

Pipeline
--------
  User input
    → NLPWorkflowParser.parse()        (core/nlp_workflow_parser.py)
    → Workflow  [list of step dicts]
    → TaskAutomationEngine.run()       (modules/task_automation.py)
    → BrowserAutomation / SystemControl / FileManager

Usage
-----
  python main.py              # interactive CLI
  python main.py --debug      # verbose / debug mode
  python main.py --demo       # run built-in demo workflow

Architecture notes
------------------
  * Parser and engine are fully decoupled — main.py is the only glue.
  * Module instances are owned by TaskAutomationEngine (lazy, shared).
  * Future LLM / voice front-ends only need to replace the input layer;
    the parse → execute pipeline stays identical.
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

# ── ORBIT core imports ────────────────────────────────────────────────────────
from core.nlp_workflow_parser  import NLPWorkflowParser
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

    VERSION = "1.0.0"

    def __init__(self, debug: bool = False) -> None:
        self.debug  = debug
        self.parser = NLPWorkflowParser(verbose=debug)
        self.engine = TaskAutomationEngine(verbose=debug)
        self._history: List[Dict[str, Any]] = []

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

        # ── Step 1: Parse ─────────────────────────────────────────────────
        t0       = time.perf_counter()
        workflow = self.parser.parse(command)
        parse_ms = round((time.perf_counter() - t0) * 1000, 1)

        if self.debug:
            self._log_parse(command, workflow, parse_ms)

        # ── Step 2: Filter unknown steps ──────────────────────────────────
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

        # ── Step 3: Execute ───────────────────────────────────────────────
        result = self.engine.run(
            executable,
            workflow_name=command[:60] + ("…" if len(command) > 60 else ""),
        )

        # Augment result
        result["command"]   = command
        result["workflow"]  = workflow
        result["parse_ms"]  = parse_ms

        # ── Step 4: Record history ────────────────────────────────────────
        self._history.append({
            "command":  command,
            "status":   result["status"],
            "steps":    len(executable),
            "elapsed":  result.get("elapsed_s", 0),
        })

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

    def _log_parse(self, command: str, workflow: Workflow, ms: float) -> None:
        print(dim(f"\n  [DEBUG] Parsed {len(workflow)} step(s) in {ms}ms"))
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
  ──────────────────────────────────────────────────
  <any English command>   Parse and execute directly

  help                    Show this help
  history                 Show this session's history
  debug                   Toggle debug/verbose mode
  demo                    Run built-in demo commands
  quit / exit / q         Shutdown ORBIT

  Example commands
  ──────────────────────────────────────────────────
  open github
  open youtube and search python tutorial
  open chrome, search AI news, then open github
  open notepad and calculator
  create folder projects then list directory
  search machine learning on google
  move report.pdf to D:/backup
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

        if lower == "debug":
            runtime.debug          = not runtime.debug
            runtime.parser.verbose = runtime.debug
            runtime.engine.verbose = runtime.debug
            state = "ON" if runtime.debug else "OFF"
            print(yellow(f"\n  [*] Debug mode {state}\n"))
            continue

        if lower == "demo":
            print(bold(f"\n  Running {len(_DEMO_COMMANDS)} demo command(s)…\n"))
            for cmd in _DEMO_COMMANDS:
                print(bold(f"  › {cmd}"))
                workflow = runtime.parser.parse(cmd)
                _print_workflow_preview(workflow)
                result   = runtime.run(cmd)
                _print_result(result)
                time.sleep(0.5)
            continue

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
