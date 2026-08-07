"""
core/document_intelligence/layout.py
======================================
LayoutAnalyzer — reading order reconstruction, page break detection,
and paragraph normalization.

Design rules
------------
* Stdlib only.
* Never raises.
* No LLM, no OCR, no semantic inference.
"""
from __future__ import annotations

import re
from typing import List, Tuple

from core.document_intelligence.defaults import DocumentFormat

__all__ = ["LayoutAnalyzer", "PageBreak"]


class PageBreak:
    """Represents a detected page boundary."""
    __slots__ = ("offset", "page_number")

    def __init__(self, offset: int, page_number: int) -> None:
        self.offset      = offset
        self.page_number = page_number

    def to_dict(self):
        return {"offset": self.offset, "page_number": self.page_number}


class LayoutAnalyzer:
    """
    Analyzes document layout — page breaks, reading order, paragraph normalization.

    Usage
    -----
    >>> analyzer = LayoutAnalyzer()
    >>> text, breaks = analyzer.normalize(raw_text, fmt)
    """

    def normalize(
        self,
        text: str,
        fmt:  DocumentFormat,
        raw_bytes: bytes = b"",
    ) -> Tuple[str, List[PageBreak]]:
        """
        Normalize document text and detect page breaks.

        Returns
        -------
        (normalized_text, page_breaks)
        """
        if not text:
            return "", []

        try:
            if fmt == DocumentFormat.PDF:
                return self._normalize_pdf(text, raw_bytes)
            elif fmt in (DocumentFormat.HTML, DocumentFormat.XML):
                return self._normalize_html(text), []
            elif fmt == DocumentFormat.MARKDOWN:
                return self._normalize_markdown(text), []
            else:
                return self._normalize_plain(text), []
        except Exception:
            return text, []

    def detect_page_breaks(self, text: str) -> List[PageBreak]:
        """
        Detect form-feed characters (\f) as page breaks.
        """
        breaks: List[PageBreak] = []
        page   = 1
        for m in re.finditer(r"\f", text):
            page += 1
            breaks.append(PageBreak(m.start(), page))
        return breaks

    def page_for_offset(self, offset: int, breaks: List[PageBreak]) -> int:
        """Return the 1-based page number for a character offset."""
        page = 1
        for pb in breaks:
            if offset >= pb.offset:
                page = pb.page_number
            else:
                break
        return page

    def estimate_page_count(self, raw_bytes: bytes) -> int:
        """
        Estimate PDF page count from /Count field or form-feed count.
        """
        if raw_bytes[:4] == b"%PDF":
            chunk = raw_bytes[:65536].decode("latin-1", errors="replace")
            m = re.search(r"/Count\s+(\d+)", chunk)
            if m:
                try:
                    return int(m.group(1))
                except ValueError:
                    pass
        # Form-feed count
        ff_count = raw_bytes.count(b"\x0c")
        return max(1, ff_count + 1)

    # ── Format normalization ───────────────────────────────────────────────────

    def _normalize_pdf(self, text: str, raw_bytes: bytes) -> Tuple[str, List[PageBreak]]:
        """Normalize PDF extracted text and detect page breaks."""
        # Replace form feeds with visible marker + keep for break detection
        breaks = self.detect_page_breaks(text)
        # Remove hyphenation at line breaks (common PDF artifact)
        text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
        # Normalize multiple spaces
        text = re.sub(r"[ \t]{2,}", " ", text)
        # Remove null bytes
        text = text.replace("\x00", "")
        # Collapse triple+ newlines to double
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text, breaks

    def _normalize_html(self, text: str) -> str:
        """Normalize HTML-extracted plain text."""
        # Collapse multiple spaces/tabs
        text = re.sub(r"[ \t]{2,}", " ", text)
        # Normalize newlines
        text = re.sub(r"\r\n|\r", "\n", text)
        # Collapse triple+ newlines
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def _normalize_markdown(self, text: str) -> str:
        """Light normalization for Markdown — preserve structure."""
        # Normalize Windows newlines
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # Collapse trailing whitespace per line
        lines = [line.rstrip() for line in text.splitlines()]
        return "\n".join(lines)

    def _normalize_plain(self, text: str) -> str:
        """Normalize plain text."""
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\n{4,}", "\n\n\n", text)
        return text
