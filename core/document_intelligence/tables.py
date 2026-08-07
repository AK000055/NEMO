"""
core/document_intelligence/tables.py
======================================
TableExtractor — extracts structured tables from document text.

Supports
--------
* CSV   — full structured extraction with type inference
* Markdown — GFM pipe-table detection
* HTML  — <table> element extraction
* PDF   — column-alignment heuristic on extracted text lines

Design rules
------------
* Stdlib only.
* Never raises — returns [] on any error.
* No visual inference. No OCR. No LLM.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from typing import List, Optional, Tuple

from core.document_intelligence.defaults import DocumentFormat
from core.document_intelligence.document import DocumentTable

__all__ = ["TableExtractor"]

_log = logging.getLogger("orbit.document_intelligence.tables")

# Maximum rows we'll store per table (cap for safety)
_MAX_ROWS = 2000


class TableExtractor:
    """
    Extracts DocumentTable objects from document text.

    Usage
    -----
    >>> extractor = TableExtractor()
    >>> tables = extractor.extract(text, fmt, document_id, section_id)
    """

    def extract(
        self,
        text:       str,
        fmt:        DocumentFormat,
        document_id: str,
        section_id:  str = "",
    ) -> List[DocumentTable]:
        """Extract all tables from document text."""
        if not text:
            return []
        try:
            if fmt == DocumentFormat.CSV:
                return self._extract_csv(text, document_id, section_id)
            elif fmt == DocumentFormat.MARKDOWN:
                return self._extract_markdown(text, document_id, section_id)
            elif fmt == DocumentFormat.HTML:
                return self._extract_html(text, document_id, section_id)
            elif fmt == DocumentFormat.PDF:
                return self._extract_pdf_heuristic(text, document_id, section_id)
            else:
                return []
        except Exception as exc:
            _log.debug("[TABLE] extraction failed for %s: %s", fmt, exc)
            return []

    # ── CSV ───────────────────────────────────────────────────────────────────

    def _extract_csv(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentTable]:
        """Full CSV table extraction with type inference."""
        try:
            reader = csv.reader(io.StringIO(text))
            all_rows: List[List[str]] = []
            for i, row in enumerate(reader):
                if i >= _MAX_ROWS:
                    break
                all_rows.append([str(v).strip() for v in row])
        except Exception:
            return []

        if not all_rows:
            return []

        # First row = headers (if it contains non-numeric values)
        headers, data_rows = _split_header(all_rows)
        col_count = max(len(r) for r in all_rows) if all_rows else 0
        if col_count == 0:
            return []

        # Pad short rows
        data_rows = [r + [""] * (col_count - len(r)) for r in data_rows]
        row_tuples = tuple(tuple(r) for r in data_rows[:_MAX_ROWS])

        col_types = _infer_col_types(data_rows, col_count)

        return [DocumentTable(
            table_id   = DocumentTable.make_id(doc_id, -1, 0),
            caption    = "",
            headers    = tuple(headers[:col_count]),
            rows       = row_tuples,
            row_count  = len(data_rows),
            col_count  = col_count,
            page       = -1,
            section_id = sec_id,
            col_types  = col_types,
        )]

    # ── Markdown GFM pipe tables ──────────────────────────────────────────────

    def _extract_markdown(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentTable]:
        """Extract GFM pipe tables from Markdown text."""
        tables: List[DocumentTable] = []
        # A markdown table: lines with | delimiters, with separator line
        table_re = re.compile(
            r"((?:\|[^\n]+\|\n)+)",
            re.MULTILINE,
        )

        for idx, m in enumerate(table_re.finditer(text)):
            block = m.group(1).strip()
            raw_lines = [l for l in block.splitlines() if l.strip()]

            if len(raw_lines) < 2:
                continue

            # Parse rows
            parsed: List[List[str]] = []
            for line in raw_lines:
                cells = [c.strip() for c in line.strip("|").split("|")]
                # Skip separator lines (e.g. |---|---|)
                if all(re.match(r"^[-:]+$", c.strip()) for c in cells if c.strip()):
                    continue
                parsed.append(cells)

            if not parsed:
                continue

            headers, data_rows = _split_header(parsed)
            col_count = max(len(r) for r in parsed) if parsed else 0
            if col_count == 0:
                continue

            data_rows = [r + [""] * (col_count - len(r)) for r in data_rows]
            row_tuples = tuple(tuple(r) for r in data_rows[:_MAX_ROWS])
            col_types  = _infer_col_types(data_rows, col_count)

            tables.append(DocumentTable(
                table_id   = DocumentTable.make_id(doc_id, -1, idx),
                caption    = "",
                headers    = tuple(headers[:col_count]),
                rows       = row_tuples,
                row_count  = len(data_rows),
                col_count  = col_count,
                page       = -1,
                section_id = sec_id,
                col_types  = col_types,
            ))

        return tables

    # ── HTML tables ───────────────────────────────────────────────────────────

    def _extract_html(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentTable]:
        """Extract <table> elements from HTML."""
        tables:   List[DocumentTable] = []
        tag_re    = re.compile(r"<[^>]+>")
        table_re  = re.compile(r"<table[^>]*>(.*?)</table>", re.IGNORECASE | re.DOTALL)
        row_re    = re.compile(r"<tr[^>]*>(.*?)</tr>",   re.IGNORECASE | re.DOTALL)
        cell_re   = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
        cap_re    = re.compile(r"<caption[^>]*>(.*?)</caption>", re.IGNORECASE | re.DOTALL)
        th_re     = re.compile(r"<th[^>]*>",              re.IGNORECASE)

        for idx, tm in enumerate(table_re.finditer(text)):
            table_html = tm.group(1)

            # Caption
            cap_m = cap_re.search(table_html)
            caption = tag_re.sub("", cap_m.group(1)).strip()[:200] if cap_m else ""

            parsed: List[List[str]] = []
            has_th_row = False
            for i, rm in enumerate(row_re.finditer(table_html)):
                row_html = rm.group(1)
                cells = [tag_re.sub("", cm.group(1)).strip() for cm in cell_re.finditer(row_html)]
                if not cells:
                    continue
                if i == 0 and th_re.search(row_html):
                    has_th_row = True
                parsed.append(cells)

            if not parsed:
                continue

            if has_th_row:
                headers   = parsed[0]
                data_rows = parsed[1:]
            else:
                headers, data_rows = _split_header(parsed)

            col_count = max(len(r) for r in parsed) if parsed else 0
            if col_count == 0:
                continue

            data_rows  = [r + [""] * (col_count - len(r)) for r in data_rows]
            row_tuples = tuple(tuple(r) for r in data_rows[:_MAX_ROWS])
            col_types  = _infer_col_types(data_rows, col_count)

            tables.append(DocumentTable(
                table_id   = DocumentTable.make_id(doc_id, -1, idx),
                caption    = caption,
                headers    = tuple(headers[:col_count]),
                rows       = row_tuples,
                row_count  = len(data_rows),
                col_count  = col_count,
                page       = -1,
                section_id = sec_id,
                col_types  = col_types,
            ))

        return tables

    # ── PDF heuristic ─────────────────────────────────────────────────────────

    def _extract_pdf_heuristic(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentTable]:
        """
        Very basic PDF table detection: look for lines with consistent
        tab/space column alignment.

        Returns at most a few tables — PDF visual tables without column
        markers are very hard to parse without pdfplumber.
        """
        tables:  List[DocumentTable] = []
        lines    = text.splitlines()
        # Look for blocks of 3+ consecutive lines each with 2+ tab-separated tokens
        block:    List[List[str]] = []
        tab_re    = re.compile(r"\t{1,}|\s{3,}")

        def _flush_block(b: List[List[str]], idx: int) -> None:
            if len(b) < 3:
                return
            col_count = max(len(r) for r in b)
            if col_count < 2:
                return
            b = [r + [""] * (col_count - len(r)) for r in b]
            headers, data_rows = _split_header(b)
            row_tuples = tuple(tuple(r) for r in data_rows[:_MAX_ROWS])
            col_types  = _infer_col_types(data_rows, col_count)
            tables.append(DocumentTable(
                table_id   = DocumentTable.make_id(doc_id, -1, idx),
                caption    = "",
                headers    = tuple(headers[:col_count]),
                rows       = row_tuples,
                row_count  = len(data_rows),
                col_count  = col_count,
                page       = -1,
                section_id = sec_id,
                col_types  = col_types,
            ))

        for line in lines:
            cols = [c.strip() for c in tab_re.split(line) if c.strip()]
            if len(cols) >= 2:
                block.append(cols)
            else:
                if block:
                    _flush_block(block, len(tables))
                    block = []

        if block:
            _flush_block(block, len(tables))

        return tables[:10]  # cap at 10 heuristic tables


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _split_header(
    rows: List[List[str]],
) -> Tuple[List[str], List[List[str]]]:
    """
    Heuristically split first row as header if it differs from data rows.

    Returns (headers, data_rows).
    """
    if not rows:
        return [], []
    if len(rows) == 1:
        return rows[0], []

    first = rows[0]
    # Check if first row looks like a header (all strings, no numbers)
    is_header = all(
        not re.match(r"^-?\d+(\.\d+)?$", c) for c in first if c
    )
    if is_header:
        return first, rows[1:]
    return [], rows


_INT_RE   = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")
_BOOL_RE  = re.compile(r"^(true|false|yes|no|0|1)$", re.IGNORECASE)
_DATE_RE  = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _infer_col_types(rows: List[List[str]], col_count: int) -> Tuple[str, ...]:
    """
    Infer the dominant type for each column.

    Returns a tuple of type strings: "int", "float", "bool", "date", "str".
    """
    types = []
    for col in range(col_count):
        values = [r[col] for r in rows if col < len(r) and r[col]]
        if not values:
            types.append("str")
            continue

        if all(_INT_RE.match(v) for v in values):
            types.append("int")
        elif all(_FLOAT_RE.match(v) or _INT_RE.match(v) for v in values):
            types.append("float")
        elif all(_BOOL_RE.match(v) for v in values):
            types.append("bool")
        elif all(_DATE_RE.match(v) for v in values):
            types.append("date")
        else:
            types.append("str")

    return tuple(types)
