"""
core/document_intelligence/extractor.py
=========================================
FormatDetector — detects document format from extension + magic bytes,
and routes raw bytes to the correct format-specific text extractor.

Design rules
------------
* Stdlib only.
* Never raises — returns ("", DocumentFormat.UNKNOWN) on any error.
* No LLM, no network, no provider references.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
from pathlib import Path
from typing import Optional, Tuple

from core.document_intelligence.defaults import (
    DocumentFormat,
    EXTENSION_TO_FORMAT,
    SUPPORTED_EXTENSIONS,
)

__all__ = ["FormatDetector"]

_log = logging.getLogger("orbit.document_intelligence.extractor")

# PDF magic bytes
_PDF_MAGIC = b"%PDF"

# XML magic patterns
_XML_MAGIC = (b"<?xml", b"<root", b"<feed", b"<rss")


class FormatDetector:
    """
    Detects document format and extracts raw text content.

    Usage
    -----
    >>> fd = FormatDetector()
    >>> text, fmt = fd.detect_and_extract(path, raw_bytes)
    """

    def detect_format(self, path: Path, raw_bytes: bytes) -> DocumentFormat:
        """
        Determine the DocumentFormat for a file.

        Uses file extension first, then falls back to magic-byte detection.
        """
        ext = path.suffix.lower()
        if ext in EXTENSION_TO_FORMAT:
            return EXTENSION_TO_FORMAT[ext]

        # Magic byte fallback
        head = raw_bytes[:16]
        if head.startswith(_PDF_MAGIC):
            return DocumentFormat.PDF
        if head.startswith(b"<") and any(raw_bytes[:64].startswith(m) for m in _XML_MAGIC):
            return DocumentFormat.XML
        if head.startswith(b"<"):
            return DocumentFormat.HTML
        if head.startswith(b"{") or head.startswith(b"["):
            return DocumentFormat.JSON

        return DocumentFormat.UNKNOWN

    def detect_and_extract(
        self, path: Path, raw_bytes: bytes
    ) -> Tuple[str, DocumentFormat]:
        """
        Detect format and extract text content.

        Returns
        -------
        (text, fmt) — text is the decoded textual content (may be partial for PDF).
        Returns ("", DocumentFormat.UNKNOWN) on unsupported or error.
        """
        fmt = self.detect_format(path, raw_bytes)

        try:
            if fmt == DocumentFormat.UNKNOWN:
                return "", DocumentFormat.UNKNOWN
            elif fmt == DocumentFormat.PDF:
                text = self._extract_pdf(raw_bytes)
            elif fmt == DocumentFormat.CSV:
                text = self._extract_csv(raw_bytes)
            elif fmt == DocumentFormat.JSON:
                text = self._extract_json(raw_bytes)
            elif fmt == DocumentFormat.YAML:
                text = self._extract_yaml(raw_bytes)
            elif fmt == DocumentFormat.HTML:
                text = self._extract_html(raw_bytes)
            elif fmt == DocumentFormat.XML:
                text = self._extract_xml(raw_bytes)
            else:
                # TXT, MARKDOWN — plain text decode
                text = raw_bytes.decode("utf-8", errors="replace")
        except Exception as exc:
            _log.debug("[EXTRACTOR] extraction failed for %s (%s): %s", path.name, fmt, exc)
            return "", fmt

        return text, fmt

    # ── Format-specific text extractors ──────────────────────────────────────

    def _extract_pdf(self, raw: bytes) -> str:
        """
        Extract text from PDF content streams (no third-party libs).

        Approach: scan for BT...ET blocks (Begin Text / End Text operators)
        and collect Tj/TJ text-showing operators.  This works on simple PDFs;
        complex ones (compressed, encrypted) yield partial output.
        """
        if not raw.startswith(_PDF_MAGIC):
            return ""

        # Decode as latin-1 to preserve all bytes
        try:
            content = raw.decode("latin-1", errors="replace")
        except Exception:
            return ""

        lines: list[str] = []

        # Strategy 1: BT...ET block extraction
        bt_pos = 0
        while True:
            bt = content.find("BT", bt_pos)
            if bt == -1:
                break
            et = content.find("ET", bt + 2)
            if et == -1:
                break
            block = content[bt + 2:et]
            # Collect Tj and TJ operators
            for m in re.finditer(r'\(([^)]*)\)\s*Tj', block):
                t = _clean_pdf_text(m.group(1))
                if t.strip():
                    lines.append(t)
            for m in re.finditer(r'\[([^\]]*)\]\s*TJ', block):
                parts = re.findall(r'\(([^)]*)\)', m.group(1))
                t = _clean_pdf_text("".join(parts))
                if t.strip():
                    lines.append(t)
            bt_pos = et + 2

        # Strategy 2: stream blocks (FlateDecode — skip; just grab printable ASCII)
        if not lines:
            # Fallback: extract printable ASCII runs ≥ 4 chars from the raw binary
            for m in re.finditer(rb'[ -~]{4,}', raw):
                token = m.group(0).decode("ascii", errors="ignore").strip()
                if len(token) > 3 and not token.startswith("/") and not token.startswith("<<"):
                    lines.append(token)

        text = "\n".join(lines)
        return text[:50000]  # cap at 50KB of extracted text

    def _extract_csv(self, raw: bytes) -> str:
        """Decode CSV and return as tab-separated text."""
        try:
            text = raw.decode("utf-8", errors="replace")
            reader = csv.reader(io.StringIO(text))
            out_rows: list[str] = []
            for i, row in enumerate(reader):
                out_rows.append("\t".join(str(v) for v in row))
                if i >= 5000:  # safety cap
                    break
            return "\n".join(out_rows)
        except Exception:
            return raw.decode("utf-8", errors="replace")

    def _extract_json(self, raw: bytes) -> str:
        """Decode JSON and return pretty-printed text."""
        try:
            text = raw.decode("utf-8", errors="replace")
            data = json.loads(text)
            return json.dumps(data, ensure_ascii=False, indent=2)[:50000]
        except Exception:
            return raw.decode("utf-8", errors="replace")[:50000]

    def _extract_yaml(self, raw: bytes) -> str:
        """Decode YAML — try PyYAML, fall back to raw text."""
        try:
            import yaml
            text = raw.decode("utf-8", errors="replace")
            data = yaml.safe_load(text)
            return json.dumps(data, ensure_ascii=False, indent=2)[:50000]
        except ImportError:
            return raw.decode("utf-8", errors="replace")[:50000]
        except Exception:
            return raw.decode("utf-8", errors="replace")[:50000]

    def _extract_html(self, raw: bytes) -> str:
        """Strip HTML tags and return text content using html.parser."""
        from html.parser import HTMLParser

        class _TextCollector(HTMLParser):
            SKIP_TAGS = frozenset(
                "script style noscript head meta link".split()
            )

            def __init__(self) -> None:
                super().__init__()
                self._buf:    list[str] = []
                self._skip:   int       = 0
                self._last_tag: str      = ""

            def handle_starttag(self, tag: str, attrs) -> None:
                self._last_tag = tag.lower()
                if tag.lower() in self.SKIP_TAGS:
                    self._skip += 1
                # Insert newline before block elements
                if tag.lower() in ("p", "br", "div", "li", "h1", "h2",
                                   "h3", "h4", "h5", "h6", "tr", "td", "th"):
                    self._buf.append("\n")

            def handle_endtag(self, tag: str) -> None:
                if tag.lower() in self.SKIP_TAGS:
                    self._skip = max(0, self._skip - 1)

            def handle_data(self, data: str) -> None:
                if self._skip == 0:
                    self._buf.append(data)

            @property
            def text(self) -> str:
                return "".join(self._buf)

        try:
            text = raw.decode("utf-8", errors="replace")
            collector = _TextCollector()
            collector.feed(text)
            return collector.text[:50000]
        except Exception:
            return raw.decode("utf-8", errors="replace")[:50000]

    def _extract_xml(self, raw: bytes) -> str:
        """Extract text nodes from XML using ElementTree."""
        import xml.etree.ElementTree as ET

        try:
            text = raw.decode("utf-8", errors="replace")
            root = ET.fromstring(text)
            parts: list[str] = []

            def _walk(el: ET.Element, depth: int = 0) -> None:
                tag = el.tag.split("}")[-1] if "}" in el.tag else el.tag
                t   = (el.text or "").strip()
                if t:
                    parts.append(f"{'  ' * depth}{tag}: {t}")
                for child in el:
                    _walk(child, depth + 1)
                tail = (el.tail or "").strip()
                if tail:
                    parts.append(f"{'  ' * depth}{tail}")

            _walk(root)
            return "\n".join(parts)[:50000]
        except ET.ParseError:
            # Fallback: strip XML tags with regex
            text = raw.decode("utf-8", errors="replace")
            return re.sub(r"<[^>]+>", " ", text)[:50000]
        except Exception:
            return raw.decode("utf-8", errors="replace")[:50000]


# ── Helpers ────────────────────────────────────────────────────────────────────

def _clean_pdf_text(raw: str) -> str:
    """
    Clean PDF text operator content.

    Handles common PDF text escape sequences.
    """
    # PDF escape sequences
    raw = raw.replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t")
    raw = raw.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
    # Octal escapes: \NNN
    raw = re.sub(
        r"\\([0-7]{1,3})",
        lambda m: chr(int(m.group(1), 8)),
        raw,
    )
    return raw
