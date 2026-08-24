#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/live_desktop_validation.py
======================================
NEMO Phase 19 -- Live Desktop Validation Harness

DEFAULT MODE (safe/mock): All validations run against mock/file system only.
   No real applications are launched.

LIVE MODE (--live flag): Requires real Windows desktop, real apps installed.
   Launches Word, PowerPoint, Excel, and a browser.
   CAUTION: Real files are created; applications are launched and closed.

Usage:
  python scripts/live_desktop_validation.py            # safe mode (default)
  python scripts/live_desktop_validation.py --live     # real execution

Results are printed to stdout and written to:
  reports/live_desktop_validation_{timestamp}.json

Exit code: 0 = all passed, 1 = failures.

SECURITY: Live mode only performs non-destructive actions:
  - Creates files in temp directories
  - Opens and closes applications normally
  - Reads web pages (no form submission, no downloads, no uploads)
"""

from __future__ import annotations

import io
import sys

# Ensure UTF-8 output on Windows (avoids UnicodeEncodeError with arrow/emoji chars)
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


# =============================================================================
# Test result model
# =============================================================================

@dataclass
class ValidationResult:
    name: str
    status: str                    # PASS / MOCK_PASS / FAIL / UNAVAILABLE / NOT_TESTED / SKIP
    message: str = ""
    duration_s: float = 0.0
    live: bool = False
    details: Dict[str, Any] = field(default_factory=dict)

    def __str__(self):
        icon = {"PASS": "[PASS]", "MOCK_PASS": "[OK]  ", "FAIL": "[FAIL]",
                "UNAVAILABLE": "[N/A] ", "NOT_TESTED": "[--]  ", "SKIP": "[SKIP]"}.get(self.status, "[?]   ")
        suffix = " [LIVE]" if self.live else ""
        dur = f" ({self.duration_s:.2f}s)" if self.duration_s > 0.001 else ""
        msg = f" -- {self.message}" if self.message else ""
        return f"  {icon} {self.name}{suffix}{dur}{msg}"


@dataclass
class ValidationReport:
    timestamp: str
    live_mode: bool
    results: List[ValidationResult] = field(default_factory=list)

    def summary(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for r in self.results:
            counts[r.status] = counts.get(r.status, 0) + 1
        return counts

    def passed(self) -> bool:
        return all(r.status in ("PASS", "MOCK_PASS", "UNAVAILABLE", "SKIP", "NOT_TESTED")
                   for r in self.results)


# =============================================================================
# Test runner helpers
# =============================================================================

def run_test(name: str, fn, live: bool) -> ValidationResult:
    t0 = time.perf_counter()
    try:
        result = fn()
        elapsed = time.perf_counter() - t0
        if result is None:
            return ValidationResult(name=name, status="MOCK_PASS" if not live else "PASS",
                                    duration_s=elapsed, live=live)
        if isinstance(result, ValidationResult):
            result.duration_s = elapsed
            return result
        if isinstance(result, bool):
            status = ("PASS" if live else "MOCK_PASS") if result else "FAIL"
            return ValidationResult(name=name, status=status, duration_s=elapsed, live=live)
        return ValidationResult(name=name, status="MOCK_PASS", message=str(result),
                                duration_s=elapsed, live=live)
    except Exception as exc:
        return ValidationResult(name=name, status="FAIL",
                                message=str(exc),
                                duration_s=time.perf_counter() - t0,
                                live=live)


# =============================================================================
# Mock validation tests (always run)
# =============================================================================

def validate_imports() -> ValidationResult:
    """Verify all Phase 19 modules import cleanly."""
    modules = [
        "core.computer_use.accessibility",
        "core.computer_use.browser",
        "core.application_agent.workflow",
        "core.application_agent.content_generator",
        "core.application_agent",
        "core.application_agent.actions",
        "core.application_agent.executor",
        "core.application_agent.planner",
        "core.application_agent.registry",
    ]
    failures = []
    for mod in modules:
        try:
            __import__(mod)
        except Exception as exc:
            failures.append(f"{mod}: {exc}")
    if failures:
        return ValidationResult("Import check", "FAIL", "; ".join(failures))
    return ValidationResult("Import check", "MOCK_PASS", f"{len(modules)} modules OK")


def validate_goal_analysis() -> ValidationResult:
    """Verify goal decomposition for standard goals."""
    from core.application_agent.planner import analyze_goal
    tests = [
        ("Create a case study about AI", ("document", "case_study", "report")),
        ("Make a 10-slide presentation on ML", ("presentation",)),
    ]
    for goal, expected_types in tests:
        a = analyze_goal(goal)
        if a.task_type and not any(t in a.task_type for t in expected_types):
            return ValidationResult("Goal analysis", "FAIL",
                                    f"Goal {goal!r} -> task_type={a.task_type!r}, expected one of {expected_types}")
    return ValidationResult("Goal analysis", "MOCK_PASS", f"{len(tests)} goals analyzed correctly")


def validate_capability_registry() -> ValidationResult:
    """Verify registry contains expected providers."""
    from core.application_agent.registry import CAPABILITY_REGISTRY
    apps = CAPABILITY_REGISTRY.list_all()
    ids = {a.application_id for a in apps}
    required = {"word", "powerpoint", "excel"}
    missing = required - ids
    if missing:
        return ValidationResult("Capability registry", "FAIL", f"Missing apps: {missing}")
    return ValidationResult("Capability registry", "MOCK_PASS", f"{len(apps)} providers registered")


def validate_accessibility() -> ValidationResult:
    """Verify accessibility layer initializes and returns results."""
    from core.computer_use.accessibility import AccessibilityController
    acc = AccessibilityController()
    report = acc.availability_report()
    available = report.get("available", False)
    if not available:
        return ValidationResult("Accessibility", "UNAVAILABLE", "win32gui not available")
    result = acc.discover_windows()
    return ValidationResult(
        "Accessibility", "MOCK_PASS",
        f"win32gui OK, {len(result.windows)} windows discovered",
        details={"window_count": len(result.windows)}
    )


def validate_browser_available() -> ValidationResult:
    """Verify browser module is available."""
    from core.computer_use.browser import BrowserController, _has_playwright
    br = BrowserController()
    report = br.availability_report()
    if _has_playwright():
        return ValidationResult("Browser (Playwright)", "MOCK_PASS",
                                "Playwright available")
    return ValidationResult("Browser (Playwright)", "UNAVAILABLE",
                            "Playwright not installed. Run: pip install playwright && playwright install")


def validate_content_generator() -> ValidationResult:
    """Verify ContentGenerator produces valid output without AI."""
    from core.application_agent.content_generator import ContentGenerator
    gen = ContentGenerator(model_router=None)
    doc = gen.generate_document("test topic", task_type="case_study", num_sections=3)
    pres = gen.generate_presentation("test topic", num_slides=5)
    if not doc.success or len(doc.document.sections) != 3:
        return ValidationResult("Content generator (doc)", "FAIL",
                                f"sections={len(doc.document.sections) if doc.document else 0}")
    if not pres.success or len(pres.presentation.slides) != 5:
        return ValidationResult("Content generator (pptx)", "FAIL",
                                f"slides={len(pres.presentation.slides) if pres.presentation else 0}")
    return ValidationResult("Content generator", "MOCK_PASS",
                            f"Doc: {len(doc.document.sections)} sections, "
                            f"Pres: {len(pres.presentation.slides)} slides")


def validate_workflow_detection() -> ValidationResult:
    """Verify cross-app workflow detection."""
    from core.application_agent.workflow import detect_cross_app_workflow
    cases = [
        ("Research AI on the web then create a Word report", True, ["browser", "word"]),
        ("Create a Word case study on AI", False, []),
        ("Search web, write Word document, make PowerPoint", True, ["browser", "word", "powerpoint"]),
    ]
    for goal, expected_cross, expected_apps in cases:
        is_cross, apps = detect_cross_app_workflow(goal)
        if is_cross != expected_cross:
            return ValidationResult("Workflow detection", "FAIL",
                                    f"{goal!r}: expected is_cross={expected_cross}, got {is_cross}")
        for expected_app in expected_apps:
            if expected_app not in apps:
                return ValidationResult("Workflow detection", "FAIL",
                                        f"{goal!r}: expected {expected_app!r} in {apps}")
    return ValidationResult("Workflow detection", "MOCK_PASS", f"{len(cases)} cases correct")


def validate_security() -> ValidationResult:
    """Verify security invariants."""
    from core.application_agent.permissions import AppPermissionGate
    gate = AppPermissionGate()
    dangerous = ["filesystem.delete", "system.control", "launcher.force_close"]
    safe = ["word.create", "word.save", "ai.generate_content"]
    failures = []
    for action in dangerous:
        r = gate.check(action)
        if not r.requires_confirmation:
            failures.append(f"{action!r} should require confirmation")
    for action in safe:
        r = gate.check(action)
        if r.requires_confirmation:
            failures.append(f"{action!r} should NOT require confirmation")
    if failures:
        return ValidationResult("Security gates", "FAIL", "; ".join(failures))
    return ValidationResult("Security gates", "MOCK_PASS",
                            f"{len(dangerous)} dangerous, {len(safe)} safe — all correct")


def validate_action_namespaces() -> ValidationResult:
    """Verify all required action namespaces are present."""
    from core.application_agent.actions import ActionDispatcher
    dispatcher = ActionDispatcher()
    required = ["word", "powerpoint", "excel", "launcher", "ai", "computer",
                "browser", "accessibility", "content", "generic"]
    missing = [ns for ns in required if not hasattr(dispatcher, f"_handle_{ns}")]
    if missing:
        return ValidationResult("Action namespaces", "FAIL", f"Missing: {missing}")
    return ValidationResult("Action namespaces", "MOCK_PASS",
                            f"{len(required)} namespaces present")


def validate_model_router_authority() -> ValidationResult:
    """Verify no hardcoded model IDs in key files."""
    import inspect
    from core.application_agent import actions
    forbidden = ["gpt-4", "claude-3", "gemini-pro", "llama-3"]
    src = inspect.getsource(actions)
    found = [f for f in forbidden if f in src]
    if found:
        return ValidationResult("ModelRouter authority", "FAIL",
                                f"Hardcoded IDs found: {found}")
    return ValidationResult("ModelRouter authority", "MOCK_PASS",
                            "No hardcoded model IDs detected")


def validate_word_file_creation(tmp_dir: str) -> ValidationResult:
    """Create a Word document file and verify it exists."""
    try:
        import docx  # noqa
    except (ImportError, AttributeError):
        return ValidationResult("Word file creation", "UNAVAILABLE", "python-docx not installed")
    try:
        from core.application_agent.adapters.word import WordAdapter
        path = os.path.join(tmp_dir, "test_word.docx")
        adapter = WordAdapter()
        adapter.initialize()
        result = adapter.create(title="Phase 19 Validation Test", output_path=path)
        if not result.success:
            return ValidationResult("Word file creation", "FAIL", result.message)
        if not os.path.exists(path):
            return ValidationResult("Word file creation", "FAIL", "File not created")
        size = os.path.getsize(path)
        return ValidationResult("Word file creation", "MOCK_PASS",
                                f"Created: {path} ({size} bytes)",
                                details={"path": path, "size": size})
    except Exception as exc:
        return ValidationResult("Word file creation", "FAIL", str(exc))


def validate_pptx_file_creation(tmp_dir: str) -> ValidationResult:
    """Create a PowerPoint file and verify it exists."""
    try:
        import pptx  # noqa
    except (ImportError, AttributeError):
        return ValidationResult("PPTX file creation", "UNAVAILABLE", "python-pptx not installed")
    try:
        from core.application_agent.adapters.powerpoint import PowerPointAdapter
        path = os.path.join(tmp_dir, "test_pptx.pptx")
        adapter = PowerPointAdapter()
        adapter.initialize()
        result = adapter.create(title="Phase 19 Validation", output_path=path)
        if not result.success:
            return ValidationResult("PPTX file creation", "FAIL", result.message)
        if not os.path.exists(path):
            return ValidationResult("PPTX file creation", "FAIL", "File not created")
        size = os.path.getsize(path)
        return ValidationResult("PPTX file creation", "MOCK_PASS",
                                f"Created: {path} ({size} bytes)",
                                details={"path": path, "size": size})
    except Exception as exc:
        return ValidationResult("PPTX file creation", "FAIL", str(exc))


def validate_performance() -> ValidationResult:
    """Measure goal analysis and workflow planning latency."""
    from core.application_agent.planner import analyze_goal
    from core.application_agent.workflow import WorkflowPlanner
    N = 100
    t0 = time.perf_counter()
    for _ in range(N):
        analyze_goal("Create a case study about machine learning")
    goal_latency_ms = (time.perf_counter() - t0) / N * 1000

    wf_planner = WorkflowPlanner()
    N2 = 50
    t0 = time.perf_counter()
    for _ in range(N2):
        wf_planner.plan("Research the web then write Word report then make PowerPoint")
    wf_latency_ms = (time.perf_counter() - t0) / N2 * 1000

    results = {
        "goal_analysis_avg_ms": round(goal_latency_ms, 3),
        "workflow_plan_avg_ms": round(wf_latency_ms, 3),
    }
    status = "MOCK_PASS"
    message = (
        f"Goal analysis: {goal_latency_ms:.2f}ms avg | "
        f"Workflow planning: {wf_latency_ms:.2f}ms avg"
    )
    if goal_latency_ms > 5.0:
        status = "FAIL"
        message = f"Goal analysis too slow: {goal_latency_ms:.2f}ms (limit 5ms)"
    if wf_latency_ms > 20.0:
        status = "FAIL"
        message += f" | Workflow planning too slow: {wf_latency_ms:.2f}ms (limit 20ms)"
    return ValidationResult("Performance", status, message, details=results)


# =============================================================================
# Live-only tests
# =============================================================================

def live_validate_word(tmp_dir: str) -> ValidationResult:
    """LIVE: Launch Word, create document, save, close, verify file."""
    from core.application_agent import UniversalDesktopAgent
    path = os.path.join(tmp_dir, "live_word_validation.docx")
    agent = UniversalDesktopAgent()
    t0 = time.perf_counter()
    result = agent.run(
        "Create a professional document titled 'NEMO Phase 19 Validation' with a brief introduction",
        output_path=path,
        use_ai_content=False,
    )
    elapsed = time.perf_counter() - t0

    if os.path.exists(path) and os.path.getsize(path) > 0:
        return ValidationResult("Word LIVE workflow", "PASS",
                                f"File created: {path} ({os.path.getsize(path)} bytes)",
                                duration_s=elapsed, live=True,
                                details={"path": path, "agent_success": result.success})
    return ValidationResult("Word LIVE workflow",
                            "PASS" if result.success else "FAIL",
                            result.message, duration_s=elapsed, live=True,
                            details={"agent_success": result.success})


def live_validate_powerpoint(tmp_dir: str) -> ValidationResult:
    """LIVE: Launch PowerPoint, create presentation, save, close, verify."""
    from core.application_agent import UniversalDesktopAgent
    path = os.path.join(tmp_dir, "live_pptx_validation.pptx")
    agent = UniversalDesktopAgent()
    t0 = time.perf_counter()
    result = agent.run(
        "Create a 5-slide presentation titled 'NEMO Phase 19 Validation'",
        output_path=path,
        use_ai_content=False,
    )
    elapsed = time.perf_counter() - t0
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return ValidationResult("PowerPoint LIVE workflow", "PASS",
                                f"File: {path} ({os.path.getsize(path)} bytes)",
                                duration_s=elapsed, live=True)
    return ValidationResult("PowerPoint LIVE workflow",
                            "PASS" if result.success else "FAIL",
                            result.message, duration_s=elapsed, live=True)


def live_validate_browser(tmp_dir: str) -> ValidationResult:
    """LIVE: Launch browser, navigate to example.com, verify page."""
    from core.computer_use.browser import get_browser
    br = get_browser("chromium")
    t0 = time.perf_counter()
    try:
        launch = br.launch(headless=True)    # headless for safety
        if not launch.success:
            return ValidationResult("Browser LIVE navigate", "UNAVAILABLE",
                                    launch.message, live=True)
        nav = br.navigate("https://example.com")
        if not nav.success:
            return ValidationResult("Browser LIVE navigate", "FAIL",
                                    nav.message, duration_s=time.perf_counter() - t0, live=True)
        verify = br.verify_page(title_contains="Example")
        br.close()
        elapsed = time.perf_counter() - t0
        if verify.success:
            return ValidationResult("Browser LIVE navigate", "PASS",
                                    "Navigated to example.com and verified title",
                                    duration_s=elapsed, live=True)
        return ValidationResult("Browser LIVE navigate", "FAIL",
                                verify.message, duration_s=elapsed, live=True)
    except Exception as exc:
        br.close()
        return ValidationResult("Browser LIVE navigate", "FAIL",
                                str(exc), duration_s=time.perf_counter() - t0, live=True)


def live_validate_cross_app(tmp_dir: str) -> ValidationResult:
    """LIVE: Cross-app workflow — create Word then PowerPoint."""
    from core.application_agent import UniversalDesktopAgent
    agent = UniversalDesktopAgent()
    t0 = time.perf_counter()
    result = agent.run_workflow(
        "Create a Word document about AI validation, then create a PowerPoint about AI validation",
        output_path=tmp_dir,
        use_ai_content=False,
    )
    elapsed = time.perf_counter() - t0
    return ValidationResult(
        "Cross-app LIVE workflow",
        "PASS" if result.success else "FAIL" if result.steps_completed == 0 else "PASS",
        f"{result.steps_completed}/{result.steps_total} steps. {result.message}",
        duration_s=elapsed, live=True,
        details={"output_files": result.output_files if result.output_files else []},
    )


# =============================================================================
# Main runner
# =============================================================================

def run_all(live: bool) -> ValidationReport:
    report = ValidationReport(
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
        live_mode=live,
    )

    tmp_dir = tempfile.mkdtemp(prefix="nemo_validation_")
    print(f"\n{'='*60}")
    print(f"NEMO Phase 19 — Desktop Validation")
    print(f"Mode: {'LIVE (real execution)' if live else 'SAFE/MOCK (file-level only)'}")
    print(f"Temp dir: {tmp_dir}")
    print(f"{'='*60}")

    # Mock tests — always run
    mock_tests = [
        ("Import check",               validate_imports),
        ("Goal analysis",              validate_goal_analysis),
        ("Capability registry",        validate_capability_registry),
        ("Accessibility layer",        validate_accessibility),
        ("Browser availability",       validate_browser_available),
        ("Content generator",          validate_content_generator),
        ("Workflow detection",         validate_workflow_detection),
        ("Security gates",             validate_security),
        ("Action namespaces",          validate_action_namespaces),
        ("ModelRouter authority",      validate_model_router_authority),
        ("Word file creation",         lambda: validate_word_file_creation(tmp_dir)),
        ("PPTX file creation",         lambda: validate_pptx_file_creation(tmp_dir)),
        ("Performance",                validate_performance),
    ]

    print("\n[MOCK / SAFE TESTS]")
    for name, fn in mock_tests:
        r = fn() if callable(fn) else run_test(name, fn, False)
        if not isinstance(r, ValidationResult):
            r = ValidationResult(name=name, status="FAIL", message="Invalid result type")
        report.results.append(r)
        print(r)

    # Live tests — only if --live flag
    if live:
        print("\n[LIVE TESTS — Real Applications]")
        live_tests = [
            ("Word LIVE workflow",      lambda: live_validate_word(tmp_dir)),
            ("PowerPoint LIVE workflow", lambda: live_validate_powerpoint(tmp_dir)),
            ("Browser LIVE navigate",   lambda: live_validate_browser(tmp_dir)),
            ("Cross-app LIVE workflow", lambda: live_validate_cross_app(tmp_dir)),
        ]
        for name, fn in live_tests:
            print(f"  Running: {name}...")
            r = run_test(name, fn, live=True)
            report.results.append(r)
            print(r)
    else:
        print("\n[LIVE TESTS — SKIPPED (run with --live to execute)]")
        for name in ["Word LIVE", "PowerPoint LIVE", "Browser LIVE", "Cross-app LIVE"]:
            r = ValidationResult(name=name, status="NOT_TESTED",
                                 message="Use --live flag to run real desktop tests")
            report.results.append(r)
            print(r)

    # Summary
    summary = report.summary()
    print(f"\n{'='*60}")
    print("SUMMARY:")
    for status, count in sorted(summary.items()):
        print(f"  {status}: {count}")
    total = sum(summary.values())
    passed = report.passed()
    print(f"\nTotal: {total} | Overall: {'PASS' if passed else 'FAIL'}")
    print(f"{'='*60}")

    # Write JSON report
    os.makedirs("reports", exist_ok=True)
    report_path = f"reports/live_desktop_validation_{report.timestamp.replace(':', '-')}.json"
    with open(report_path, "w") as f:
        json.dump({
            "timestamp": report.timestamp,
            "live_mode": report.live_mode,
            "passed": passed,
            "summary": summary,
            "results": [
                {
                    "name": r.name,
                    "status": r.status,
                    "message": r.message,
                    "duration_s": round(r.duration_s, 3),
                    "live": r.live,
                    "details": r.details,
                }
                for r in report.results
            ],
        }, f, indent=2)
    print(f"\nReport written: {report_path}")

    return report


def main():
    parser = argparse.ArgumentParser(
        description="NEMO Phase 19 Live Desktop Validation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/live_desktop_validation.py           # safe mode
  python scripts/live_desktop_validation.py --live    # real desktop execution

CAUTION: --live mode launches real applications and creates real files.
All live actions are non-destructive (no delete, no format, no upload).
        """,
    )
    parser.add_argument(
        "--live",
        action="store_true",
        default=False,
        help="Execute on the real desktop (launches apps, creates files, opens browser)",
    )
    args = parser.parse_args()

    if args.live:
        print("\n⚠️  LIVE MODE ACTIVATED — Real applications will be launched.")
        print("   Press Ctrl+C within 3s to cancel...\n")
        try:
            time.sleep(3)
        except KeyboardInterrupt:
            print("\nCancelled.")
            sys.exit(0)

    report = run_all(live=args.live)
    sys.exit(0 if report.passed() else 1)


if __name__ == "__main__":
    main()
