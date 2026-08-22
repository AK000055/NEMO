"""
core/application_agent/verifier.py
=====================================
NEMO Phase 18 -- Application Agent: Step Verifier

Verifies that application actions actually produced the expected result.
Each verification strategy is registered and selected by name.

Design principle:
  Do not assume success merely because an action returned without exception.
  Verify the actual artifact or state.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("orbit.application_agent.verifier")


# =============================================================================
# VerificationResult
# =============================================================================

@dataclass
class VerificationResult:
    """Result of a post-action verification."""
    passed:    bool
    message:   str
    strategy:  str    = ""
    checks:    Dict[str, Any] = field(default_factory=dict)
    latency_s: float  = 0.0

    def __bool__(self) -> bool:
        return self.passed

    @classmethod
    def ok(cls, message: str, strategy: str = "", checks: Optional[Dict] = None,
           latency_s: float = 0.0) -> "VerificationResult":
        return cls(passed=True, message=message, strategy=strategy,
                   checks=checks or {}, latency_s=latency_s)

    @classmethod
    def fail(cls, message: str, strategy: str = "", checks: Optional[Dict] = None,
             latency_s: float = 0.0) -> "VerificationResult":
        return cls(passed=False, message=message, strategy=strategy,
                   checks=checks or {}, latency_s=latency_s)

    @classmethod
    def skip(cls, reason: str = "no verification spec") -> "VerificationResult":
        return cls(passed=True, message=f"Verification skipped: {reason}",
                   strategy="skip")


# =============================================================================
# Verification strategies
# =============================================================================

def _verify_file_exists(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    path = spec.get("path") or spec.get("file_path")
    if not path:
        return VerificationResult.fail("No path specified for file_exists check")
    p = Path(path)
    passed = p.exists() and p.stat().st_size > 0
    checks = {"path": str(path), "exists": p.exists(),
               "size_bytes": p.stat().st_size if p.exists() else 0}
    elapsed = time.perf_counter() - t0
    if passed:
        return VerificationResult.ok(f"File exists: {p.name}", strategy="file_exists",
                                     checks=checks, latency_s=elapsed)
    return VerificationResult.fail(f"File not found or empty: {path}",
                                   strategy="file_exists", checks=checks, latency_s=elapsed)


def _verify_docx_content(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    path = spec.get("path") or spec.get("file_path")
    if not path or not Path(path).exists():
        return VerificationResult.fail(f"File not found: {path}", strategy="docx_content")

    checks: Dict[str, Any] = {"path": str(path)}
    try:
        import docx as _docx
        doc = _docx.Document(path)
        all_text = "\n".join(p.text for p in doc.paragraphs)
        checks["paragraph_count"] = len(doc.paragraphs)
        checks["total_chars"] = len(all_text)

        failures = []
        if "title" in spec:
            found = spec["title"].lower() in all_text.lower()
            checks["title_found"] = found
            if not found:
                failures.append(f"Title not found: {spec['title']!r}")

        if "contains" in spec:
            for term in (spec["contains"] if isinstance(spec["contains"], list) else [spec["contains"]]):
                found = term.lower() in all_text.lower()
                checks[f"contains_{term[:20]}"] = found
                if not found:
                    failures.append(f"Term not found: {term!r}")

        if "min_paragraphs" in spec:
            ok = len(doc.paragraphs) >= spec["min_paragraphs"]
            checks["min_paragraphs_met"] = ok
            if not ok:
                failures.append(f"Too few paragraphs: {len(doc.paragraphs)} < {spec['min_paragraphs']}")

        elapsed = time.perf_counter() - t0
        if not failures:
            return VerificationResult.ok("Word document content verified",
                                         strategy="docx_content", checks=checks, latency_s=elapsed)
        return VerificationResult.fail(
            f"Word content check failed: {'; '.join(failures)}",
            strategy="docx_content", checks=checks, latency_s=elapsed,
        )
    except ImportError:
        return VerificationResult.ok("python-docx unavailable -- file existence verified",
                                     strategy="file_exists",
                                     checks={"path": str(path), "exists": True},
                                     latency_s=time.perf_counter() - t0)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="docx_content",
                                       latency_s=time.perf_counter() - t0)


def _verify_pptx_content(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    path = spec.get("path") or spec.get("file_path")
    if not path or not Path(path).exists():
        return VerificationResult.fail(f"File not found: {path}", strategy="pptx_content")

    checks: Dict[str, Any] = {"path": str(path)}
    try:
        import pptx as _pptx
        prs = _pptx.Presentation(path)
        checks["slide_count"] = len(prs.slides)

        failures = []
        if "min_slides" in spec:
            ok = len(prs.slides) >= spec["min_slides"]
            checks["min_slides_met"] = ok
            if not ok:
                failures.append(f"Too few slides: {len(prs.slides)} < {spec['min_slides']}")

        elapsed = time.perf_counter() - t0
        if not failures:
            return VerificationResult.ok("PowerPoint verified", strategy="pptx_content",
                                         checks=checks, latency_s=elapsed)
        return VerificationResult.fail("; ".join(failures), strategy="pptx_content",
                                       checks=checks, latency_s=elapsed)
    except ImportError:
        return VerificationResult.ok("python-pptx unavailable -- file existence verified",
                                     strategy="file_exists",
                                     checks={"path": str(path), "exists": True},
                                     latency_s=time.perf_counter() - t0)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="pptx_content",
                                       latency_s=time.perf_counter() - t0)


def _verify_xlsx_content(spec: Dict[str, Any]) -> VerificationResult:
    t0 = time.perf_counter()
    path = spec.get("path") or spec.get("file_path")
    if not path or not Path(path).exists():
        return VerificationResult.fail(f"File not found: {path}", strategy="xlsx_content")

    checks: Dict[str, Any] = {"path": str(path)}
    try:
        import openpyxl as _xl
        wb = _xl.load_workbook(path, read_only=True, data_only=True)
        checks["sheet_count"] = len(wb.sheetnames)
        checks["sheets"] = wb.sheetnames

        if wb.active:
            ws = wb.active
            checks["row_count"] = ws.max_row
            checks["col_count"] = ws.max_column

        wb.close()
        return VerificationResult.ok("Excel workbook verified", strategy="xlsx_content",
                                     checks=checks, latency_s=time.perf_counter() - t0)
    except ImportError:
        return VerificationResult.ok("openpyxl unavailable -- file existence verified",
                                     strategy="file_exists",
                                     checks={"path": str(path), "exists": True},
                                     latency_s=time.perf_counter() - t0)
    except Exception as exc:
        return VerificationResult.fail(str(exc), strategy="xlsx_content",
                                       latency_s=time.perf_counter() - t0)


# Strategy registry
_STRATEGIES: Dict[str, Callable[[Dict[str, Any]], VerificationResult]] = {
    "file_exists":   _verify_file_exists,
    "docx_content":  _verify_docx_content,
    "pptx_content":  _verify_pptx_content,
    "xlsx_content":  _verify_xlsx_content,
}


# =============================================================================
# ApplicationVerifier
# =============================================================================

class ApplicationVerifier:
    """
    Post-action verification for the Application Agent.

    Verifies step results using the specification in TaskStep.verification.

    Verification spec format:
      {"strategy": "file_exists", "path": "/tmp/doc.docx"}
      {"strategy": "docx_content", "path": "...", "title": "...", "min_paragraphs": 5}
      {"strategy": "pptx_content", "path": "...", "min_slides": 3}
      {"strategy": "xlsx_content", "path": "..."}
    """

    def verify(
        self,
        spec: Dict[str, Any],
        step_result: Optional[Dict[str, Any]] = None,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> VerificationResult:
        """
        Run verification using the given spec.

        Parameters
        ----------
        spec : dict
            Verification spec with "strategy" key.
        step_result : dict, optional
            The result dict from the action (may contain "file_path").
        task_context : dict, optional
            Task-level shared context (may contain "file_path", "slide_count", etc.).

        Returns
        -------
        VerificationResult
        """
        if not spec:
            return VerificationResult.skip()

        # Merge context into spec (spec values take priority)
        merged = {}
        if task_context:
            merged.update(task_context)
        if step_result:
            merged.update(step_result)
        merged.update(spec)  # spec always wins

        strategy = merged.get("strategy", "file_exists")

        fn = _STRATEGIES.get(strategy)
        if fn is None:
            log.warning("[VERIFIER] Unknown strategy: %r -- falling back to file_exists", strategy)
            fn = _STRATEGIES["file_exists"]

        try:
            result = fn(merged)
            log.debug(
                "[VERIFIER] strategy=%s passed=%s -- %s",
                strategy, result.passed, result.message,
            )
            return result
        except Exception as exc:
            log.error("[VERIFIER] Strategy %r raised exception: %s", strategy, exc)
            return VerificationResult.fail(
                f"Verification error: {exc}", strategy=strategy
            )

    def infer_spec(
        self,
        action: str,
        step_result: Optional[Dict[str, Any]] = None,
        task_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Infer a verification spec from the action name and available context.

        Called when a TaskStep has no explicit verification spec.
        """
        ctx = {**(task_context or {}), **(step_result or {})}
        file_path = ctx.get("file_path")

        if not file_path:
            return {}

        if action.startswith("word.") or (file_path and file_path.endswith(".docx")):
            return {"strategy": "docx_content", "path": file_path}
        if action.startswith("powerpoint.") or (file_path and file_path.endswith(".pptx")):
            return {"strategy": "pptx_content", "path": file_path}
        if action.startswith("excel.") or (file_path and file_path.endswith(".xlsx")):
            return {"strategy": "xlsx_content", "path": file_path}
        if file_path:
            return {"strategy": "file_exists", "path": file_path}
        return {}
