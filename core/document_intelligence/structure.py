"""
core/document_intelligence/structure.py
=========================================
StructureParser — deterministic section/heading detection for all
supported document formats.

Design rules
------------
* No LLM, no semantic inference — purely syntactic.
* Deterministic: same input always produces the same sections.
* Never raises — returns [] on any error.
"""
from __future__ import annotations

import logging
import re
from typing import List, Optional, Tuple

from core.document_intelligence.defaults import DocumentFormat
from core.document_intelligence.document import DocumentSection

__all__ = ["StructureParser"]

_log = logging.getLogger("orbit.document_intelligence.structure")


class StructureParser:
    """
    Extracts sections and heading hierarchy from document text.

    Usage
    -----
    >>> parser = StructureParser()
    >>> sections = parser.parse(text, fmt, document_id)
    """

    def parse(
        self,
        text:        str,
        fmt:         DocumentFormat,
        document_id: str,
        raw_bytes:   bytes = b"",
    ) -> List[DocumentSection]:
        """
        Parse document text into a list of DocumentSections.

        Parameters
        ----------
        text        : decoded text content
        fmt         : document format
        document_id : parent document id (for section_id generation)
        raw_bytes   : raw file bytes (used for PDF bookmark extraction)

        Returns
        -------
        Ordered list of DocumentSection objects.
        """
        if not text or not text.strip():
            return []

        try:
            if fmt == DocumentFormat.MARKDOWN:
                return self._parse_markdown(text, document_id)
            elif fmt == DocumentFormat.HTML:
                return self._parse_html(text, document_id)
            elif fmt == DocumentFormat.XML:
                return self._parse_xml(text, document_id)
            elif fmt == DocumentFormat.PDF:
                return self._parse_pdf(text, document_id, raw_bytes)
            elif fmt == DocumentFormat.CSV:
                return self._parse_csv(text, document_id)
            elif fmt in (DocumentFormat.JSON, DocumentFormat.YAML):
                return self._parse_kv(text, document_id, fmt)
            else:
                # TXT — paragraph-based sections
                return self._parse_txt(text, document_id)
        except Exception as exc:
            _log.debug("[STRUCT] parse failed for fmt=%s: %s", fmt, exc)
            # Return a single fallback section
            return [_make_section(document_id, "", 0, text[:10000], 0, len(text), -1, "")]

    # ── Format parsers ─────────────────────────────────────────────────────────

    def _parse_markdown(self, text: str, doc_id: str) -> List[DocumentSection]:
        """
        Split Markdown on ATX headings (# through ######).

        Strategy
        --------
        1. Find all heading lines and their offsets.
        2. Slice text between consecutive headings.
        3. Build parent_id chain based on heading level.
        """
        lines   = text.splitlines(keepends=True)
        heading_re = re.compile(r"^(#{1,6})\s+(.+)")

        # (level, title, start_char_offset)
        anchors: List[Tuple[int, str, int]] = []
        offset  = 0
        for line in lines:
            m = heading_re.match(line)
            if m:
                anchors.append((len(m.group(1)), m.group(2).strip(), offset))
            offset += len(line)

        if not anchors:
            # No headings — one body section
            return [_make_section(doc_id, "", 0, text, 0, len(text), -1, "")]

        sections: List[DocumentSection] = []
        # Stack of (level, section_id) for parent tracking
        parent_stack: List[Tuple[int, str]] = []

        for i, (level, title, start) in enumerate(anchors):
            end = anchors[i + 1][2] if i + 1 < len(anchors) else len(text)
            content = text[start:end].strip()

            # Find parent
            while parent_stack and parent_stack[-1][0] >= level:
                parent_stack.pop()
            parent_id = parent_stack[-1][1] if parent_stack else ""

            sid = DocumentSection.make_id(doc_id, title, start)
            sections.append(_make_section(doc_id, title, level, content, start, end, -1, parent_id, sid))
            parent_stack.append((level, sid))

        return sections

    def _parse_html(self, text: str, doc_id: str) -> List[DocumentSection]:
        """Extract sections from H1–H6 tags in HTML."""
        heading_re = re.compile(
            r"<(h[1-6])[^>]*>(.*?)</\1>",
            re.IGNORECASE | re.DOTALL,
        )
        # Strip tags from title
        tag_re = re.compile(r"<[^>]+>")

        anchors: List[Tuple[int, str, int]] = []
        for m in heading_re.finditer(text):
            level = int(m.group(1)[1])
            title = tag_re.sub("", m.group(2)).strip()[:200]
            anchors.append((level, title, m.start()))

        if not anchors:
            stripped = tag_re.sub(" ", text)
            return [_make_section(doc_id, "", 0, stripped[:10000], 0, len(stripped), -1, "")]

        # Strip all tags for content text
        plain = tag_re.sub(" ", text)

        sections: List[DocumentSection] = []
        parent_stack: List[Tuple[int, str]] = []

        for i, (level, title, start) in enumerate(anchors):
            end = anchors[i + 1][2] if i + 1 < len(anchors) else len(text)
            content = tag_re.sub(" ", text[start:end]).strip()

            while parent_stack and parent_stack[-1][0] >= level:
                parent_stack.pop()
            parent_id = parent_stack[-1][1] if parent_stack else ""

            sid = DocumentSection.make_id(doc_id, title, start)
            sections.append(_make_section(doc_id, title, level, content, start, end, -1, parent_id, sid))
            parent_stack.append((level, sid))

        return sections

    def _parse_xml(self, text: str, doc_id: str) -> List[DocumentSection]:
        """Extract top-level element names as sections."""
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return [_make_section(doc_id, "", 0, text[:5000], 0, len(text), -1, "")]

        sections: List[DocumentSection] = []
        offset   = 0
        tag_re   = re.compile(r"<[^>]+>")
        root_tag = root.tag.split("}")[-1] if "}" in root.tag else root.tag

        for i, child in enumerate(root):
            tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
            # Collect all text within this element
            parts = []
            for el in child.iter():
                t = (el.text or "").strip()
                if t:
                    inner_tag = el.tag.split("}")[-1] if "}" in el.tag else el.tag
                    parts.append(f"{inner_tag}: {t}")
                tail = (el.tail or "").strip()
                if tail:
                    parts.append(tail)
            content = "\n".join(parts)
            length  = len(content)
            sid     = DocumentSection.make_id(doc_id, tag, offset)
            sections.append(_make_section(doc_id, tag, 1, content, offset, offset + length, -1, "", sid))
            offset += length + 1

        if not sections:
            return [_make_section(doc_id, root_tag, 0, text[:5000], 0, len(text), -1, "")]

        return sections

    def _parse_txt(self, text: str, doc_id: str) -> List[DocumentSection]:
        """
        Split plain text into sections by blank-line separated paragraphs.

        Merges small paragraphs (<200 chars) into the previous one.
        Assigns level=0 (body).
        """
        # Look for ALL-CAPS or underlined lines as pseudo-headings
        heading_re = re.compile(r"^([A-Z][A-Z\s]{3,}[A-Z])\s*$")
        underline_re = re.compile(r"^[=\-]{3,}\s*$")

        lines  = text.splitlines(keepends=True)
        chunks: List[Tuple[str, str, int]] = []  # (title, content, offset)
        current_title  = ""
        current_lines: List[str] = []
        current_offset = 0
        offset         = 0

        for i, line in enumerate(lines):
            stripped = line.rstrip()
            # Check for underlined heading (line N followed by === or ---)
            is_underline = underline_re.match(stripped) if stripped else False
            if is_underline and current_lines:
                # Previous line was the heading title
                candidate = current_lines[-1].strip()
                if candidate and 3 <= len(candidate) <= 100:
                    # Flush current
                    if current_lines[:-1]:
                        chunks.append((current_title, "".join(current_lines[:-1]), current_offset))
                    current_title  = candidate
                    current_lines  = []
                    current_offset = offset
                    offset += len(line)
                    continue

            is_allcaps = heading_re.match(stripped) if stripped else False
            if is_allcaps and not current_lines:
                current_title  = stripped.strip()
                current_offset = offset
                offset += len(line)
                continue

            current_lines.append(line)
            offset += len(line)

        if current_lines:
            chunks.append((current_title, "".join(current_lines), current_offset))

        if not chunks:
            return [_make_section(doc_id, "", 0, text[:10000], 0, len(text), -1, "")]

        sections: List[DocumentSection] = []
        for title, content, start in chunks:
            if not content.strip():
                continue
            sid = DocumentSection.make_id(doc_id, title, start)
            sections.append(_make_section(doc_id, title, 0, content.strip(), start, start + len(content), -1, "", sid))

        return sections or [_make_section(doc_id, "", 0, text[:10000], 0, len(text), -1, "")]

    def _parse_csv(self, text: str, doc_id: str) -> List[DocumentSection]:
        """For CSV, create a single section containing the raw table text."""
        sid = DocumentSection.make_id(doc_id, "Table", 0)
        return [_make_section(doc_id, "Table", 0, text[:10000], 0, len(text), -1, "", sid)]

    def _parse_kv(self, text: str, doc_id: str, fmt: DocumentFormat) -> List[DocumentSection]:
        """
        For JSON/YAML, create one section per top-level key.

        Parses the pretty-printed JSON that FormatDetector returns.
        """
        import json as _json

        try:
            data = _json.loads(text)
        except Exception:
            sid = DocumentSection.make_id(doc_id, "content", 0)
            return [_make_section(doc_id, "content", 0, text[:10000], 0, len(text), -1, "", sid)]

        if not isinstance(data, dict):
            sid = DocumentSection.make_id(doc_id, "content", 0)
            return [_make_section(doc_id, "content", 0, _json.dumps(data, indent=2)[:10000], 0, len(text), -1, "", sid)]

        sections: List[DocumentSection] = []
        offset   = 0
        for key, value in data.items():
            content = f"{key}: {_json.dumps(value, ensure_ascii=False, indent=2)}"[:5000]
            length  = len(content)
            sid     = DocumentSection.make_id(doc_id, key, offset)
            sections.append(_make_section(doc_id, str(key), 1, content, offset, offset + length, -1, "", sid))
            offset += length + 1

        return sections or [_make_section(doc_id, "content", 0, text[:10000], 0, len(text), -1, "")]

    def _parse_pdf(
        self, text: str, doc_id: str, raw_bytes: bytes
    ) -> List[DocumentSection]:
        """
        Parse PDF text into sections.

        Strategy
        --------
        1. Try bookmark extraction from raw bytes (/Outlines → /First → /Title)
        2. Heuristic: lines that look like headings (short, no period at end,
           uppercase ratio > 0.5, or font-size tokens preceding them)
        3. Fall back to paragraph splitting
        """
        # Try bookmarks
        bookmarks = _extract_pdf_bookmarks(raw_bytes)
        if bookmarks:
            return self._pdf_from_bookmarks(text, doc_id, bookmarks)

        # Heuristic heading detection
        return self._pdf_heuristic(text, doc_id)

    def _pdf_from_bookmarks(
        self, text: str, doc_id: str, bookmarks: List[str]
    ) -> List[DocumentSection]:
        """Split text at bookmark titles."""
        sections: List[DocumentSection] = []
        remaining = text
        offset    = 0
        prev_title = ""
        prev_start = 0

        for bm in bookmarks:
            idx = remaining.find(bm)
            if idx == -1:
                continue
            if prev_title:
                content = remaining[:idx].strip()
                sid = DocumentSection.make_id(doc_id, prev_title, prev_start)
                sections.append(_make_section(doc_id, prev_title, 1, content, prev_start, prev_start + len(content), -1, "", sid))
            remaining   = remaining[idx:]
            prev_title  = bm
            prev_start  = offset + idx
            offset     += idx

        if prev_title and remaining:
            content = remaining.strip()
            sid = DocumentSection.make_id(doc_id, prev_title, prev_start)
            sections.append(_make_section(doc_id, prev_title, 1, content, prev_start, prev_start + len(content), -1, "", sid))

        return sections or [_make_section(doc_id, "", 0, text[:10000], 0, len(text), -1, "")]

    def _pdf_heuristic(self, text: str, doc_id: str) -> List[DocumentSection]:
        """Paragraph-based PDF section splitting with heading heuristic."""
        paragraphs = re.split(r"\n{2,}", text)
        sections:  List[DocumentSection] = []
        offset     = 0
        buf:        List[str] = []
        cur_title  = ""
        cur_offset = 0

        heading_re = re.compile(r"^[A-Z0-9][^\n]{1,80}$")

        for para in paragraphs:
            para = para.strip()
            if not para:
                offset += 2
                continue

            # Heading heuristic: single short line, mostly title case or all-caps
            is_heading = (
                len(para) < 100
                and "\n" not in para
                and heading_re.match(para)
                and para[0].isupper()
                and not para.endswith(".")
            )

            if is_heading and buf:
                content = "\n\n".join(buf)
                sid = DocumentSection.make_id(doc_id, cur_title, cur_offset)
                sections.append(_make_section(doc_id, cur_title, 1, content, cur_offset, cur_offset + len(content), -1, "", sid))
                buf       = []
                cur_title  = para
                cur_offset = offset
            elif is_heading:
                cur_title  = para
                cur_offset = offset
            else:
                buf.append(para)

            offset += len(para) + 2

        if buf:
            content = "\n\n".join(buf)
            sid = DocumentSection.make_id(doc_id, cur_title, cur_offset)
            sections.append(_make_section(doc_id, cur_title, 1, content, cur_offset, cur_offset + len(content), -1, "", sid))

        return sections or [_make_section(doc_id, "", 0, text[:10000], 0, len(text), -1, "")]


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_section(
    doc_id:   str,
    title:    str,
    level:    int,
    content:  str,
    start:    int,
    end:      int,
    page:     int,
    parent_id: str,
    sid:      Optional[str] = None,
) -> DocumentSection:
    if sid is None:
        sid = DocumentSection.make_id(doc_id, title, start)
    return DocumentSection(
        section_id   = sid,
        title        = title,
        level        = level,
        content      = content,
        start_offset = start,
        end_offset   = end,
        page         = page,
        parent_id    = parent_id,
    )


def _extract_pdf_bookmarks(raw_bytes: bytes) -> List[str]:
    """
    Scan PDF raw bytes for /Outlines bookmark titles.

    Returns a list of bookmark title strings (may be empty).
    """
    try:
        chunk = raw_bytes[:65536].decode("latin-1", errors="replace")
        titles: List[str] = []
        # Scan for /Title field near /Outlines or /First
        for m in re.finditer(r"/Title\s*\(([^)]{1,200})\)", chunk):
            t = m.group(1).strip()
            if t:
                titles.append(t)
        return titles[:50]  # cap
    except Exception:
        return []
