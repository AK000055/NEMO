"""
core/application_agent/adapters/word.py
=========================================
NEMO Phase 18 -- Application Agent: Microsoft Word Adapter

Automation hierarchy (tries in order, stops at first success):
  1. python-docx  (pure Python, no Office required)
  2. COM/win32com  (requires Microsoft Office)
  3. GUI/pyautogui (last resort -- fragile)

If none available: returns ActionResult.unavailable(reason).

All methods return ActionResult -- never raise.
No hardcoded model IDs.
No secrets.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.application_agent.adapters.base import ActionResult, ApplicationAdapter
from core.application_agent.application import AutomationMethod

log = logging.getLogger("orbit.application_agent.adapters.word")


# =============================================================================
# Dependency detection
# =============================================================================

def _has_docx() -> bool:
    try:
        import docx  # noqa: F401
        return True
    except ImportError:
        return False


def _has_com() -> bool:
    try:
        import win32com.client  # noqa: F401
        return True
    except ImportError:
        return False


def _has_pyautogui() -> bool:
    try:
        import pyautogui  # noqa: F401
        return True
    except ImportError:
        return False


# =============================================================================
# WordAdapter
# =============================================================================

class WordAdapter(ApplicationAdapter):
    """
    Microsoft Word adapter.

    Primary method: python-docx (creates .docx files without Office).
    Fallback:       COM automation (requires Office).
    Last resort:    GUI automation via pyautogui.

    The adapter maintains an in-memory Document object between calls within
    a single task so that content can be built incrementally before saving.
    """

    application_name = "Microsoft Word"
    automation_methods = [
        AutomationMethod.PYTHON_LIBRARY,
        AutomationMethod.COM,
        AutomationMethod.GUI,
    ]

    # Standard heading styles in python-docx
    _HEADING_STYLES = {
        1: "Heading 1",
        2: "Heading 2",
        3: "Heading 3",
        4: "Heading 4",
    }

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._doc: Optional[Any] = None        # docx.Document object
        self._file_path: Optional[str] = None  # current save path

    # -------------------------------------------------------------------------
    # Availability
    # -------------------------------------------------------------------------

    def is_available(self) -> bool:
        return _has_docx() or _has_com() or _has_pyautogui()

    def available_method(self) -> AutomationMethod:
        if _has_docx():
            return AutomationMethod.PYTHON_LIBRARY
        if _has_com():
            return AutomationMethod.COM
        if _has_pyautogui():
            return AutomationMethod.GUI
        return AutomationMethod.NONE

    # -------------------------------------------------------------------------
    # Core interface
    # -------------------------------------------------------------------------

    def create(
        self,
        title: str,
        output_path: Optional[str] = None,
        **kwargs: Any,
    ) -> ActionResult:
        """
        Create a new Word document.

        Parameters
        ----------
        title : str
            Document title (inserted as Heading 1).
        output_path : str, optional
            Target .docx path.  If None, a temp path is chosen.

        Returns
        -------
        ActionResult with data["file_path"].
        """
        t0 = time.perf_counter()

        if _has_docx():
            return self._create_docx(title, output_path, t0)
        if _has_com():
            return self._create_com(title, output_path, t0)
        return ActionResult.unavailable(
            "python-docx and win32com are both unavailable. "
            "Install python-docx: pip install python-docx"
        )

    def save(self, file_path: Optional[str] = None) -> ActionResult:
        """Save the current document."""
        t0 = time.perf_counter()
        target = file_path or self._file_path

        if self._doc is None:
            return ActionResult.fail("No document in memory -- call create() first.")

        if _has_docx():
            return self._save_docx(target, t0)
        return ActionResult.fail("No save method available.")

    def verify(self, file_path: Optional[str] = None, **checks: Any) -> ActionResult:
        """Verify document existence and content."""
        t0 = time.perf_counter()
        target = file_path or self._file_path

        if not target or not Path(target).exists():
            return ActionResult.fail(
                f"Document not found at {target!r}",
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )

        results = {"file_exists": True, "file_path": str(target)}

        if _has_docx():
            try:
                import docx as _docx
                doc = _docx.Document(target)
                # Check expected title
                if "title" in checks:
                    found_title = False
                    for para in doc.paragraphs:
                        if checks["title"].lower() in para.text.lower():
                            found_title = True
                            break
                    results["title_found"] = found_title

                # Check expected text strings
                if "contains" in checks:
                    full_text = "\n".join(p.text for p in doc.paragraphs)
                    results["contains"] = {
                        term: (term.lower() in full_text.lower())
                        for term in (checks["contains"] if isinstance(checks["contains"], list) else [checks["contains"]])
                    }

                # Paragraph count
                results["paragraph_count"] = len(doc.paragraphs)

            except Exception as exc:
                results["verify_error"] = str(exc)

        return ActionResult.ok(
            f"Document verified: {Path(target).name}",
            data=results,
            method=self.available_method(),
            latency_s=time.perf_counter() - t0,
        )

    # -------------------------------------------------------------------------
    # Word-specific actions
    # -------------------------------------------------------------------------

    def insert_heading(
        self,
        text: str,
        level: int = 1,
    ) -> ActionResult:
        """
        Insert a heading paragraph.

        Parameters
        ----------
        text : str
            Heading text.
        level : int
            Heading level 1-4 (default 1).
        """
        t0 = time.perf_counter()
        if self._doc is None:
            return ActionResult.fail("No document in memory -- call create() first.")
        if not _has_docx():
            return ActionResult.unavailable("python-docx not available")

        try:
            style = self._HEADING_STYLES.get(level, "Heading 1")
            self._doc.add_heading(text, level=level)
            return ActionResult.ok(
                f"Added H{level}: {text!r}",
                data={"heading": text, "level": level},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def insert_paragraph(
        self,
        text: str,
        style: str = "Normal",
    ) -> ActionResult:
        """Insert a body paragraph."""
        t0 = time.perf_counter()
        if self._doc is None:
            return ActionResult.fail("No document in memory -- call create() first.")
        if not _has_docx():
            return ActionResult.unavailable("python-docx not available")

        try:
            para = self._doc.add_paragraph(text, style=style)
            return ActionResult.ok(
                f"Added paragraph ({len(text)} chars)",
                data={"length": len(text)},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            # Try without style if style not found
            try:
                self._doc.add_paragraph(text)
                return ActionResult.ok(
                    f"Added paragraph ({len(text)} chars, default style)",
                    method=AutomationMethod.PYTHON_LIBRARY,
                    latency_s=time.perf_counter() - t0,
                )
            except Exception as exc2:
                return ActionResult.fail(str(exc2), method=AutomationMethod.PYTHON_LIBRARY,
                                         latency_s=time.perf_counter() - t0)

    def insert_table(
        self,
        rows: int,
        cols: int,
        data: Optional[List[List[str]]] = None,
        headers: Optional[List[str]] = None,
    ) -> ActionResult:
        """
        Insert a table.

        Parameters
        ----------
        rows : int
            Number of data rows (not counting header).
        cols : int
            Number of columns.
        data : list[list[str]], optional
            Row data.  Each inner list is one row.
        headers : list[str], optional
            Column headers for the first row.
        """
        t0 = time.perf_counter()
        if self._doc is None:
            return ActionResult.fail("No document in memory -- call create() first.")
        if not _has_docx():
            return ActionResult.unavailable("python-docx not available")

        try:
            total_rows = rows + (1 if headers else 0)
            table = self._doc.add_table(rows=total_rows, cols=cols)
            try:
                table.style = "Table Grid"
            except Exception:
                pass  # Style may not exist -- continue

            row_offset = 0
            if headers:
                hdr_cells = table.rows[0].cells
                for i, h in enumerate(headers[:cols]):
                    hdr_cells[i].text = str(h)
                    # Bold header
                    try:
                        hdr_cells[i].paragraphs[0].runs[0].bold = True
                    except Exception:
                        pass
                row_offset = 1

            if data:
                for r_idx, row_data in enumerate(data[:rows]):
                    row = table.rows[r_idx + row_offset]
                    for c_idx, cell_text in enumerate(row_data[:cols]):
                        row.cells[c_idx].text = str(cell_text)

            self._doc.add_paragraph("")  # spacing after table

            return ActionResult.ok(
                f"Added {total_rows}x{cols} table",
                data={"rows": total_rows, "cols": cols},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def add_page_break(self) -> ActionResult:
        """Add a page break."""
        t0 = time.perf_counter()
        if self._doc is None:
            return ActionResult.fail("No document in memory.")
        if not _has_docx():
            return ActionResult.unavailable("python-docx not available")
        try:
            import docx as _docx
            self._doc.add_page_break()
            return ActionResult.ok("Added page break", method=AutomationMethod.PYTHON_LIBRARY,
                                   latency_s=time.perf_counter() - t0)
        except Exception as exc:
            return ActionResult.fail(str(exc))

    def set_document_title(self, title: str) -> ActionResult:
        """Set the document's core properties title."""
        t0 = time.perf_counter()
        if self._doc is None:
            return ActionResult.fail("No document in memory.")
        if not _has_docx():
            return ActionResult.unavailable("python-docx not available")
        try:
            self._doc.core_properties.title = title
            return ActionResult.ok(
                f"Set document title: {title!r}",
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))

    # -------------------------------------------------------------------------
    # Private helpers
    # -------------------------------------------------------------------------

    def _create_docx(
        self,
        title: str,
        output_path: Optional[str],
        t0: float,
    ) -> ActionResult:
        try:
            import docx as _docx
            self._doc = _docx.Document()

            # Set document title metadata
            try:
                self._doc.core_properties.title = title
            except Exception:
                pass

            # Insert title as Heading 1
            self._doc.add_heading(title, level=0)

            # Resolve save path
            if output_path:
                self._file_path = str(Path(output_path).with_suffix(".docx"))
            else:
                import tempfile
                fd, path = tempfile.mkstemp(suffix=".docx", prefix="nemo_word_")
                os.close(fd)
                self._file_path = path

            # Save immediately so the file exists
            self._doc.save(self._file_path)

            return ActionResult.ok(
                f"Created Word document: {Path(self._file_path).name}",
                data={"file_path": self._file_path, "title": title},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def _create_com(
        self,
        title: str,
        output_path: Optional[str],
        t0: float,
    ) -> ActionResult:
        """COM automation fallback (requires Office)."""
        try:
            import win32com.client as _win32
            word = _win32.Dispatch("Word.Application")
            word.Visible = False
            doc = word.Documents.Add()
            doc.Content.Text = title
            if output_path:
                path = str(Path(output_path).with_suffix(".docx"))
            else:
                import tempfile
                path = str(Path(tempfile.mkdtemp()) / f"nemo_{int(time.time())}.docx")
            doc.SaveAs(path, FileFormat=16)  # 16 = docx
            doc.Close()
            word.Quit()
            self._file_path = path

            return ActionResult.ok(
                f"Created Word document (COM): {Path(path).name}",
                data={"file_path": path, "title": title},
                method=AutomationMethod.COM,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.COM,
                                     latency_s=time.perf_counter() - t0)

    def _save_docx(self, target: Optional[str], t0: float) -> ActionResult:
        try:
            path = target or self._file_path
            if not path:
                import tempfile
                fd, path = tempfile.mkstemp(suffix=".docx", prefix="nemo_word_")
                os.close(fd)
            self._file_path = path
            self._doc.save(path)
            return ActionResult.ok(
                f"Saved: {Path(path).name}",
                data={"file_path": path},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)
