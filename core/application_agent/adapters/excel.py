"""
core/application_agent/adapters/excel.py
==========================================
NEMO Phase 18 -- Application Agent: Microsoft Excel Adapter

Automation hierarchy:
  1. openpyxl   (pure Python, no Office required)
  2. COM/win32com (requires Microsoft Office)
  3. GUI/pyautogui (last resort)

All methods return ActionResult. No hardcoded model IDs. No secrets.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.application_agent.adapters.base import ActionResult, ApplicationAdapter
from core.application_agent.application import AutomationMethod

log = logging.getLogger("orbit.application_agent.adapters.excel")


def _has_openpyxl() -> bool:
    try:
        import openpyxl  # noqa: F401
        return True
    except (ImportError, AttributeError):
        # AttributeError: numpy 2.x removed numpy.short; old openpyxl breaks on import
        return False



def _has_com() -> bool:
    try:
        import win32com.client  # noqa: F401
        return True
    except ImportError:
        return False


class ExcelAdapter(ApplicationAdapter):
    """
    Microsoft Excel adapter.

    Primary: openpyxl. Fallback: COM. Last resort: GUI.
    """

    application_name = "Microsoft Excel"
    automation_methods = [
        AutomationMethod.PYTHON_LIBRARY,
        AutomationMethod.COM,
        AutomationMethod.GUI,
    ]

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._wb: Optional[Any] = None        # openpyxl Workbook
        self._ws: Optional[Any] = None        # active worksheet
        self._file_path: Optional[str] = None

    def is_available(self) -> bool:
        return _has_openpyxl() or _has_com()

    def available_method(self) -> AutomationMethod:
        if _has_openpyxl():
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
        sheet_name: str = "Sheet1",
        **kwargs: Any,
    ) -> ActionResult:
        """Create a new Excel workbook."""
        t0 = time.perf_counter()
        if _has_openpyxl():
            return self._create_openpyxl(title, output_path, sheet_name, t0)
        if _has_com():
            return self._create_com(title, output_path, t0)
        return ActionResult.unavailable(
            "openpyxl and win32com are both unavailable. "
            "Install: pip install openpyxl"
        )

    def save(self, file_path: Optional[str] = None) -> ActionResult:
        t0 = time.perf_counter()
        if self._wb is None:
            return ActionResult.fail("No workbook in memory -- call create() first.")
        if not _has_openpyxl():
            return ActionResult.fail("openpyxl not available.")
        target = file_path or self._file_path
        return self._save_openpyxl(target, t0)

    def verify(self, file_path: Optional[str] = None, **checks: Any) -> ActionResult:
        t0 = time.perf_counter()
        target = file_path or self._file_path
        if not target or not Path(target).exists():
            return ActionResult.fail(f"Workbook not found at {target!r}")

        results: Dict[str, Any] = {"file_exists": True, "file_path": str(target)}

        if _has_openpyxl():
            try:
                import openpyxl as _xl
                wb = _xl.load_workbook(target, read_only=True, data_only=True)
                results["sheet_names"] = wb.sheetnames
                results["sheet_count"] = len(wb.sheetnames)

                if "sheet" in checks:
                    ws_name = checks["sheet"]
                    if ws_name in wb.sheetnames:
                        ws = wb[ws_name]
                        results["row_count"] = ws.max_row
                        results["col_count"] = ws.max_column
                    else:
                        results["sheet_found"] = False

                if "min_rows" in checks:
                    ws = wb.active
                    results["min_rows_met"] = (ws.max_row or 0) >= checks["min_rows"]

                wb.close()
            except Exception as exc:
                results["verify_error"] = str(exc)

        return ActionResult.ok(
            f"Workbook verified: {Path(target).name}",
            data=results,
            method=self.available_method(),
            latency_s=time.perf_counter() - t0,
        )

    # -------------------------------------------------------------------------
    # Excel-specific actions
    # -------------------------------------------------------------------------

    def insert_headers(self, headers: List[str], row: int = 1) -> ActionResult:
        """Write header row."""
        t0 = time.perf_counter()
        if self._ws is None:
            return ActionResult.fail("No worksheet -- call create() first.")
        try:
            for col, header in enumerate(headers, start=1):
                cell = self._ws.cell(row=row, column=col, value=header)
                try:
                    from openpyxl.styles import Font
                    cell.font = Font(bold=True)
                except Exception:
                    pass
            return ActionResult.ok(
                f"Inserted {len(headers)} headers at row {row}",
                data={"headers": headers, "row": row},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def insert_data(
        self,
        data: List[List[Any]],
        start_row: int = 2,
        start_col: int = 1,
    ) -> ActionResult:
        """Insert a 2D list of data starting at (start_row, start_col)."""
        t0 = time.perf_counter()
        if self._ws is None:
            return ActionResult.fail("No worksheet -- call create() first.")
        try:
            for r_offset, row_data in enumerate(data):
                for c_offset, value in enumerate(row_data):
                    self._ws.cell(
                        row=start_row + r_offset,
                        column=start_col + c_offset,
                        value=value,
                    )
            return ActionResult.ok(
                f"Inserted {len(data)} rows x {max(len(r) for r in data) if data else 0} cols",
                data={"rows": len(data), "start_row": start_row},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def write_cell(
        self,
        row: int,
        col: int,
        value: Any,
        formula: Optional[str] = None,
    ) -> ActionResult:
        """Write a single cell value or formula."""
        t0 = time.perf_counter()
        if self._ws is None:
            return ActionResult.fail("No worksheet -- call create() first.")
        try:
            self._ws.cell(row=row, column=col, value=formula if formula else value)
            return ActionResult.ok(
                f"Set cell ({row},{col}) = {value!r}",
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))

    def add_worksheet(self, name: str) -> ActionResult:
        """Add a new worksheet."""
        t0 = time.perf_counter()
        if self._wb is None:
            return ActionResult.fail("No workbook -- call create() first.")
        try:
            ws = self._wb.create_sheet(title=name)
            self._ws = ws
            return ActionResult.ok(
                f"Added worksheet: {name!r}",
                data={"sheet_name": name},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))

    def auto_fit_columns(self) -> ActionResult:
        """Auto-fit column widths based on content."""
        t0 = time.perf_counter()
        if self._ws is None:
            return ActionResult.fail("No worksheet -- call create() first.")
        try:
            for col in self._ws.columns:
                max_length = 0
                col_letter = col[0].column_letter
                for cell in col:
                    try:
                        if cell.value:
                            max_length = max(max_length, len(str(cell.value)))
                    except Exception:
                        pass
                self._ws.column_dimensions[col_letter].width = min(max_length + 2, 50)
            return ActionResult.ok(
                "Auto-fit columns applied",
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc))

    # -------------------------------------------------------------------------
    # Private helpers
    # -------------------------------------------------------------------------

    def _create_openpyxl(
        self, title: str, output_path: Optional[str], sheet_name: str, t0: float
    ) -> ActionResult:
        try:
            import openpyxl as _xl
            self._wb = _xl.Workbook()
            self._ws = self._wb.active
            self._ws.title = sheet_name
            # Write title in A1
            self._ws["A1"] = title
            try:
                from openpyxl.styles import Font
                self._ws["A1"].font = Font(bold=True, size=14)
            except Exception:
                pass

            if output_path:
                self._file_path = str(Path(output_path).with_suffix(".xlsx"))
            else:
                import tempfile
                fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="nemo_excel_")
                os.close(fd)
                self._file_path = path

            self._wb.save(self._file_path)
            return ActionResult.ok(
                f"Created Excel workbook: {Path(self._file_path).name}",
                data={"file_path": self._file_path, "title": title, "sheet": sheet_name},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)

    def _create_com(self, title: str, output_path: Optional[str], t0: float) -> ActionResult:
        try:
            import win32com.client as _win32
            xl = _win32.Dispatch("Excel.Application")
            xl.Visible = False
            wb = xl.Workbooks.Add()
            if output_path:
                path = str(Path(output_path).with_suffix(".xlsx"))
            else:
                import tempfile
                path = str(Path(tempfile.mkdtemp()) / f"nemo_{int(time.time())}.xlsx")
            wb.SaveAs(path, 51)  # 51 = xlsx
            wb.Close()
            xl.Quit()
            self._file_path = path
            return ActionResult.ok(
                f"Created Excel workbook (COM): {Path(path).name}",
                data={"file_path": path, "title": title},
                method=AutomationMethod.COM,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.COM,
                                     latency_s=time.perf_counter() - t0)

    def _save_openpyxl(self, target: Optional[str], t0: float) -> ActionResult:
        try:
            path = target or self._file_path
            if not path:
                import tempfile
                fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="nemo_excel_")
                os.close(fd)
            self._file_path = path
            self._wb.save(path)
            return ActionResult.ok(
                f"Saved: {Path(path).name}",
                data={"file_path": path},
                method=AutomationMethod.PYTHON_LIBRARY,
                latency_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return ActionResult.fail(str(exc), method=AutomationMethod.PYTHON_LIBRARY,
                                     latency_s=time.perf_counter() - t0)
