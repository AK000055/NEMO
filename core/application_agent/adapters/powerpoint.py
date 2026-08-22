"""
core/application_agent/adapters/powerpoint.py
===============================================
NEMO Phase 18 -- Application Agent: Microsoft PowerPoint Adapter

Automation hierarchy:
  1. python-pptx  (pure Python, no Office required)
  2. COM/win32com  (requires Microsoft Office)
  3. GUI/pyautogui (last resort)

All methods return ActionResult -- never raise.
No hardcoded model IDs. No secrets.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.application_agent.adapters.base import ActionResult, ApplicationAdapter
from core.application_agent.application import AutomationMethod

log = logging.getLogger("orbit.application_agent.adapters.powerpoint")


# =============================================================================
# Dependency detection
# =============================================================================

def _has_pptx() -> bool:
    try:
        import pptx  # noqa: F401
        return True
    except ImportError:
        return False


def _has_com() -> bool:
    try:
        import win32com.client  # noqa: F401
        return True
    except ImportError:
        return False


# =============================================================================
# PowerPointAdapter
# =============================================================================

class PowerPointAdapter(ApplicationAdapter):
    """
    Microsoft PowerPoint adapter.

    Primary method: python-pptx.
    Fallback:       COM.
    """

    application_name = "Microsoft PowerPoint"
    automation_methods = [
        AutomationMethod.PYTHON_LIBRARY,
        AutomationMethod.COM,
        AutomationMethod.GUI,
    ]

    # Standard slide layout indices (python-pptx)
    LAYOUT_TITLE       = 0   # Title Slide
    LAYOUT_TITLE_BODY  = 1   # Title and Content
    LAYOUT_TWO_CONTENT = 3   # Two Content
    LAYOUT_BLANK       = 6   # Blank

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._prs: Optional[Any] = None       # pptx.Presentation object
        self._file_path: Optional[str] = None

    # -------------------------------------------------------------------------
    # Availability
    # -------------------------------------------------------------------------

    def is_available(self) -> bool:
        return _has_pptx() or _has_com()

    def available_method(self) -> AutomationMethod:
        if _has_pptx():
            return AutomationMethod.PYTHON_LIBRARY
        if _has_com():
            return AutomationMethod.COM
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
        """Create a new PowerPoint presentation with a title slide."""
        t0 = time.perf_counter()

        if _has_pptx():
            return self._create_pptx(title, output_path, t0, **kwargs)
        if _has_com():
            return self._create_com(title, output_path, t0)
        return ActionResult.unavailable(
            "python-pptx and win32com are both unavailable. "
            "Install: pip install python-pptx"
        )

    def save(self, file_path: Optional[str] = None) -> ActionResult:
        """Save the presentation."""
        t0 = time.perf_counter()
        if self._prs is None:
            return ActionResult.fail("No presentation in memory -- call create() first.")
        if not _has_pptx():
            return ActionResult.fail("python-pptx not available.")
        target = file_path or self._file_path
        return self._save_pptx(target, t0)

    def verify(self, file_path: Optional[str] = None, **checks: Any) -> ActionResult:
        """Verify presentation file and content."""
        t0 = time.perf_counter()
        target = file_path or self._file_path
        if not target or not Path(target).exists():
            return ActionResult.fail(f"Presentation not found at {target!r}")

        results: Dict[str, Any] = {"file_exists": True, "file_path": str(target)}
        failures = []

        if _has_pptx():
            try:
                import pptx as _pptx
                prs = _pptx.Presentation(target)
                results["slide_count"] = len(prs.slides)

                if "min_slides" in checks:
                    met = len(prs.slides) >= checks["min_slides"]
                    results["min_slides_met"] = met
                    if not met:
                        failures.append(
                            f"Too few slides: {len(prs.slides)} < {checks['min_slides']}"
                        )

                if "titles" in checks:
                    slide_titles = []
                    for slide in prs.slides:
                        for shape in slide.shapes:
                            if shape.has_text_frame and shape.shape_type == 13:
                                slide_titles.append(shape.text_frame.text)
                                break
                    results["slide_titles"] = slide_titles

            except Exception as exc:
                results["verify_error"] = str(exc)
                failures.append(str(exc))

        if failures:
            return ActionResult.fail(
                f"Presentation verification failed: {'; '.join(failures)}",
                method=self.available_method(),
                latency_s=time.perf_counter() - t0,
            )

        return ActionResult.ok(
            f"Presentation verified: {Path(target).name}",
            data=results,
            method=self.available_method(),
            latency_s=time.perf_counter() - t0,
        )


    # -------------------------------------------------------------------------
    # PowerPoint-specific actions
    # -------------------------------------------------------------------------

    def add_slide(
        self,
        title: str,
        content: Optional[str] = None,
        layout_index: int = 1,
        bullet_points: Optional[List[str]] = None,
    ) -> ActionResult:
        """
        Add a new slide.

        Parameters
        ----------
        title : str
            Slide title.
        content : str, optional
            Main body text.
        layout_index : int
            Slide layout index (default 1 = Title and Content).
        bullet_points : list[str], optional
            Bullet point strings to add to the content placeholder.
        """
        t0 = time.perf_counter()
        if self._prs is None:
            return ActionResult.fail("No presentation -- call create() first.")
        if not _has_pptx():
            return ActionResult.unavailable("python-pptx not available")

        try:
            import pptx.util as _util

            # Clamp layout_index to available layouts
            layouts = self._prs.slide_layouts
            idx = min(layout_index, len(layouts) - 1)
            layout = layouts[idx]
            slide = self._prs.slides.add_slide(layout)

            # Set title
            if slide.shapes.title:
                slide.shapes.title.text = title

            # Set content / bullet points
            body_placeholder = None
            for ph in slide.placeholders:
                if ph.placeholder_format.idx == 1:  # idx 1 = body
                    body_placeholder = ph
                    break

            if body_placeholder is not None:
                tf = body_placeholder.text_frame
                tf.clear()
                if bullet_points:
                    for i, point in enumerate(bullet_points):
                        if i == 0:
                            tf.text = point
                        else:
                            p = tf.add_paragraph()
                            p.text = point
                            p.level = 0
                elif content:
                    tf.text = content

            slide_num = len(self._prs.slides)
            return ActionResult.ok(
                f"Added slide {slide_num}: {title!r}",
                data={"slide_number": slide_num, "title": title, "layout": idx},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def add_title_slide(
        self,
        title: str,
        subtitle: str = "",
    ) -> ActionResult:
        """Add or update the title slide (layout 0)."""
        t0 = time.perf_counter()
        if self._prs is None:
            return ActionResult.fail("No presentation -- call create() first.")
        if not _has_pptx():
            return ActionResult.unavailable("python-pptx not available")

        try:
            layout = self._prs.slide_layouts[0]  # Title Slide
            slide = self._prs.slides.add_slide(layout)
            slide.shapes.title.text = title
            # Subtitle placeholder (idx 1 in title layout)
            for ph in slide.placeholders:
                if ph.placeholder_format.idx == 1:
                    ph.text = subtitle
                    break
            return ActionResult.ok(
                f"Added title slide: {title!r}",
                data={"title": title, "subtitle": subtitle},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def add_table_slide(
        self,
        title: str,
        rows: int,
        cols: int,
        data: Optional[List[List[str]]] = None,
        headers: Optional[List[str]] = None,
    ) -> ActionResult:
        """Add a slide with a table."""
        t0 = time.perf_counter()
        if self._prs is None:
            return ActionResult.fail("No presentation -- call create() first.")
        if not _has_pptx():
            return ActionResult.unavailable("python-pptx not available")

        try:
            import pptx.util as _util

            layout = self._prs.slide_layouts[5]  # Blank layout
            slide = self._prs.slides.add_slide(layout)

            # Title text box
            txBox = slide.shapes.add_textbox(
                _util.Inches(0.5), _util.Inches(0.1),
                _util.Inches(9), _util.Inches(0.8),
            )
            txBox.text_frame.text = title

            total_rows = rows + (1 if headers else 0)
            left = _util.Inches(0.5)
            top = _util.Inches(1.0)
            width = _util.Inches(9)
            height = _util.Inches(0.4 * total_rows)

            table = slide.shapes.add_table(
                total_rows, cols, left, top, width, height,
            ).table

            row_offset = 0
            if headers:
                for c, h in enumerate(headers[:cols]):
                    table.cell(0, c).text = str(h)
                row_offset = 1

            if data:
                for r, row_data in enumerate(data[:rows]):
                    for c, cell_val in enumerate(row_data[:cols]):
                        table.cell(r + row_offset, c).text = str(cell_val)

            return ActionResult.ok(
                f"Added table slide: {title!r} ({total_rows}x{cols})",
                data={"slide_title": title, "rows": total_rows, "cols": cols},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def get_slide_count(self) -> int:
        """Return current slide count."""
        if self._prs is None:
            return 0
        return len(self._prs.slides)

    # -------------------------------------------------------------------------
    # Private helpers
    # -------------------------------------------------------------------------

    def _create_pptx(
        self,
        title: str,
        output_path: Optional[str],
        t0: float,
        subtitle: str = "",
        **kwargs: Any,
    ) -> ActionResult:
        try:
            import pptx as _pptx
            self._prs = _pptx.Presentation()

            # Title slide
            title_slide_layout = self._prs.slide_layouts[0]
            slide = self._prs.slides.add_slide(title_slide_layout)
            slide.shapes.title.text = title
            for ph in slide.placeholders:
                if ph.placeholder_format.idx == 1:
                    ph.text = subtitle or f"Created by NEMO"
                    break

            # Resolve path
            if output_path:
                self._file_path = str(Path(output_path).with_suffix(".pptx"))
            else:
                import tempfile
                fd, path = tempfile.mkstemp(suffix=".pptx", prefix="nemo_ppt_")
                os.close(fd)
                self._file_path = path

            self._prs.save(self._file_path)
            return ActionResult.ok(
                f"Created PowerPoint: {Path(self._file_path).name}",
                data={"file_path": self._file_path, "title": title, "slide_count": 1},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def _create_com(self, title: str, output_path: Optional[str], t0: float) -> ActionResult:
        try:
            import win32com.client as _win32
            ppt = _win32.Dispatch("PowerPoint.Application")
            ppt.Visible = False
            prs = ppt.Presentations.Add()
            slide = prs.Slides.Add(1, 1)
            slide.Shapes.Title.TextFrame.TextRange.Text = title
            if output_path:
                path = str(Path(output_path).with_suffix(".pptx"))
            else:
                import tempfile
                path = str(Path(tempfile.mkdtemp()) / f"nemo_{int(time.time())}.pptx")
            prs.SaveAs(path, 24)  # 24 = pptx format
            prs.Close()
            ppt.Quit()
            self._file_path = path
            return ActionResult.ok(
                f"Created PowerPoint (COM): {Path(path).name}",
                data={"file_path": path, "title": title},
                method=AutomationMethod.COM,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.COM,
                                     latency_s=time.perf_counter() - t0)

    def _save_pptx(self, target: Optional[str], t0: float) -> ActionResult:
        try:
            path = target or self._file_path
            if not path:
                import tempfile
                fd, path = tempfile.mkstemp(suffix=".pptx", prefix="nemo_ppt_")
                os.close(fd)
            self._file_path = path
            self._prs.save(path)
            return ActionResult.ok(
                f"Saved: {Path(path).name}",
                data={"file_path": path, "slide_count": len(self._prs.slides)},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)
