"""
core/computer_use/verification.py
====================================
NEMO Phase 18 -- Universal Desktop Agent: Generic Verification

Provides generic, extensible verification strategies for any computer action.

Philosophy:
  Never assume an action succeeded merely because it returned without exception.
  Always verify the observable expected state.

This is a separate concern from adapters/verifier.py (which is file-centric).
This module verifies COMPUTER STATE: windows, processes, files, screen text.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("orbit.computer_use.verification")


@dataclass
class VerificationResult:
    """Result of a computer-state verification."""
    passed:    bool
    message:   str
    strategy:  str                = ""
    checks:    Dict[str, Any]     = field(default_factory=dict)
    latency_s: float              = 0.0

    def __bool__(self) -> bool:
        return self.passed

    @classmethod
    def ok(cls, msg: str, strategy: str = "", checks: Optional[Dict] = None,
           latency_s: float = 0.0) -> "VerificationResult":
        return cls(passed=True, message=msg, strategy=strategy,
                   checks=checks or {}, latency_s=latency_s)

    @classmethod
    def fail(cls, msg: str, strategy: str = "", checks: Optional[Dict] = None,
             latency_s: float = 0.0) -> "VerificationResult":
        return cls(passed=False, message=msg, strategy=strategy,
                   checks=checks or {}, latency_s=latency_s)

    @classmethod
    def skip(cls, reason: str = "no spec") -> "VerificationResult":
        return cls(passed=True, message=f"Verification skipped: {reason}",
                   strategy="skip")


# =============================================================================
# Built-in verification strategies
# =============================================================================

def _verify_file_exists(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    path = spec.get("path") or spec.get("file_path")
    if not path:
        return VerificationResult.fail("No path specified")
    p = Path(path)
    exists = p.exists()
    size = p.stat().st_size if exists else 0
    checks = {"path": str(path), "exists": exists, "size_bytes": size}
    elapsed = time.perf_counter() - t0
    if exists and size > 0:
        return VerificationResult.ok(f"File exists ({size}B): {p.name}",
                                     strategy="file_exists", checks=checks, latency_s=elapsed)
    msg = "File is empty" if exists else f"File not found: {path}"
    return VerificationResult.fail(msg, strategy="file_exists", checks=checks, latency_s=elapsed)


def _verify_window_visible(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    title = spec.get("title") or spec.get("window_title") or ""
    if not title:
        return VerificationResult.fail("No window title specified")
    try:
        from core.computer_use.window import WindowManager
        wm = WindowManager()
        found = wm.application_running(title)
        checks = {"title_hint": title, "found": found}
        elapsed = time.perf_counter() - t0
        if found:
            return VerificationResult.ok(f"Window visible: {title!r}",
                                         strategy="window_visible", checks=checks, latency_s=elapsed)
        return VerificationResult.fail(f"Window not visible: {title!r}",
                                       strategy="window_visible", checks=checks, latency_s=elapsed)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="window_visible",
                                       latency_s=time.perf_counter() - t0)


def _verify_text_on_screen(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    text = spec.get("text") or spec.get("expected_text") or ""
    if not text:
        return VerificationResult.fail("No text specified for text_on_screen check")
    try:
        from core.computer_use.observation import ScreenObserver
        observer = ScreenObserver()
        obs = observer.observe(capture_screenshot=True, extract_text=True)
        found = obs.text_visible(text)
        checks = {"expected_text": text, "found": found,
                  "ocr_chars": len(obs.ocr_text)}
        elapsed = time.perf_counter() - t0
        if found:
            return VerificationResult.ok(f"Text visible on screen: {text!r}",
                                         strategy="text_on_screen", checks=checks, latency_s=elapsed)
        return VerificationResult.fail(f"Text not visible on screen: {text!r}",
                                       strategy="text_on_screen", checks=checks, latency_s=elapsed)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="text_on_screen",
                                       latency_s=time.perf_counter() - t0)


def _verify_process_running(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    process_name = spec.get("process") or spec.get("process_name") or ""
    if not process_name:
        return VerificationResult.fail("No process name specified")
    try:
        import subprocess
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {process_name}"],
            capture_output=True, text=True, timeout=5,
        )
        found = process_name.lower() in result.stdout.lower()
        checks = {"process": process_name, "running": found}
        elapsed = time.perf_counter() - t0
        if found:
            return VerificationResult.ok(f"Process running: {process_name}",
                                         strategy="process_running", checks=checks, latency_s=elapsed)
        return VerificationResult.fail(f"Process not running: {process_name}",
                                       strategy="process_running", checks=checks, latency_s=elapsed)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="process_running",
                                       latency_s=time.perf_counter() - t0)


def _verify_clipboard_contains(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    expected = spec.get("text", "")
    try:
        import pyperclip
        content = pyperclip.paste()
        found = expected.lower() in content.lower() if expected else bool(content)
        checks = {"expected": expected, "clipboard_length": len(content), "found": found}
        elapsed = time.perf_counter() - t0
        if found:
            return VerificationResult.ok("Clipboard content verified",
                                         strategy="clipboard_contains", checks=checks, latency_s=elapsed)
        return VerificationResult.fail("Clipboard content mismatch",
                                       strategy="clipboard_contains", checks=checks, latency_s=elapsed)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="clipboard_contains",
                                       latency_s=time.perf_counter() - t0)


# Strategy registry
_STRATEGIES: Dict[str, Callable[[Dict[str, Any]], VerificationResult]] = {
    "file_exists":        _verify_file_exists,
    "window_visible":     _verify_window_visible,
    "text_on_screen":     _verify_text_on_screen,
    "process_running":    _verify_process_running,
    "clipboard_contains": _verify_clipboard_contains,
}


# =============================================================================
# ComputerVerifier
# =============================================================================

class ComputerVerifier:
    """
    Generic post-action verification for computer state.

    Used in the ACT→OBSERVE→VERIFY→REPLAN loop.

    Verification spec format:
      {"strategy": "file_exists",     "path": "/tmp/doc.docx"}
      {"strategy": "window_visible",  "title": "Microsoft Word"}
      {"strategy": "text_on_screen",  "text": "Document saved"}
      {"strategy": "process_running", "process": "WINWORD.EXE"}
    """

    def verify(
        self,
        spec: Dict[str, Any],
        step_result: Optional[Dict[str, Any]] = None,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> VerificationResult:
        """
        Run verification.

        Parameters
        ----------
        spec : dict
            Verification spec with "strategy" key.
        step_result : dict, optional
            Result data from the action (merged into spec, spec wins).
        task_context : dict, optional
            Task-level shared context.
        """
        if not spec:
            return VerificationResult.skip()

        merged: Dict[str, Any] = {}
        if task_context:
            merged.update(task_context)
        if step_result:
            merged.update(step_result)
        merged.update(spec)  # spec always wins

        strategy = merged.get("strategy", "file_exists")
        fn = _STRATEGIES.get(strategy)

        if fn is None:
            log.warning("[VERIFIER] Unknown strategy: %r -- using file_exists", strategy)
            fn = _STRATEGIES["file_exists"]

        try:
            result = fn(merged)
            log.debug("[VERIFIER] strategy=%s passed=%s -- %s",
                      strategy, result.passed, result.message)
            return result
        except Exception as exc:
            log.error("[VERIFIER] Strategy %r raised: %s", strategy, exc)
            return VerificationResult.fail(f"Verification error: {exc}", strategy=strategy)

    def infer_spec(
        self,
        action: str,
        step_result: Optional[Dict[str, Any]] = None,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Infer a verification spec from action name and available context.

        Called when a TaskStep has no explicit verification spec.
        """
        ctx = {**(task_context or {}), **(step_result or {})}
        file_path = ctx.get("file_path")

        # Launcher actions → check window
        if action.startswith("launcher."):
            app_id = ctx.get("application_id", "")
            if app_id:
                return {"strategy": "window_visible", "title": ctx.get("display_name", app_id)}

        # File-creating actions → check file
        if file_path:
            return {"strategy": "file_exists", "path": file_path}

        # Save actions → check file
        if "save" in action.lower() and file_path:
            return {"strategy": "file_exists", "path": file_path}

        return {}
