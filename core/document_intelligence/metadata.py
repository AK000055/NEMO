"""
core/document_intelligence/metadata.py
========================================
MetadataExtractor — extracts language, encoding, author, dates,
file hash, and other document metadata without any LLM calls.

Design rules
------------
* Stdlib only (no langdetect, no chardet).
* Never raises — returns safe defaults on any error.
* No secrets, no provider references.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.document_intelligence.defaults import DocumentFormat, DIE_PARSER_VERSION

__all__ = ["MetadataExtractor", "DocumentMetadataResult"]

_log = logging.getLogger("orbit.document_intelligence.metadata")


# ─────────────────────────────────────────────────────────────────────────────
# Result type
# ─────────────────────────────────────────────────────────────────────────────

class DocumentMetadataResult:
    """Mutable collector for metadata fields during extraction."""

    __slots__ = (
        "title", "author", "subject",
        "creation_date", "modified_date",
        "language", "encoding",
        "file_size_bytes", "content_hash",
        "mime_type", "parser_version",
        "extra",
    )

    def __init__(self) -> None:
        self.title:         str  = ""
        self.author:        str  = ""
        self.subject:       str  = ""
        self.creation_date: str  = ""
        self.modified_date: str  = ""
        self.language:      str  = "unknown"
        self.encoding:      str  = "utf-8"
        self.file_size_bytes: int = 0
        self.content_hash:  str  = ""
        self.mime_type:     str  = "application/octet-stream"
        self.parser_version: str = DIE_PARSER_VERSION
        self.extra:         Dict[str, Any] = {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title":           self.title,
            "author":          self.author,
            "subject":         self.subject,
            "creation_date":   self.creation_date,
            "modified_date":   self.modified_date,
            "language":        self.language,
            "encoding":        self.encoding,
            "file_size_bytes": self.file_size_bytes,
            "content_hash":    self.content_hash,
            "mime_type":       self.mime_type,
            "parser_version":  self.parser_version,
            **self.extra,
        }


# ─────────────────────────────────────────────────────────────────────────────
# MetadataExtractor
# ─────────────────────────────────────────────────────────────────────────────

class MetadataExtractor:
    """
    Extracts document metadata from a file path + raw content.

    Usage
    -----
    >>> extractor = MetadataExtractor()
    >>> result = extractor.extract(path, raw_bytes, fmt)
    """

    def extract(
        self,
        path:      Path,
        raw_bytes: bytes,
        fmt:       DocumentFormat,
        text:      Optional[str] = None,
    ) -> DocumentMetadataResult:
        """
        Extract metadata for a document.

        Parameters
        ----------
        path      : file path
        raw_bytes : raw file bytes (first 8KB is sufficient)
        fmt       : detected format
        text      : decoded text content (may be None)

        Returns
        -------
        DocumentMetadataResult with all available fields populated.
        """
        result = DocumentMetadataResult()

        try:
            stat = path.stat()
            result.file_size_bytes = stat.st_size
            result.modified_date   = _ts_to_iso(stat.st_mtime)
        except OSError:
            pass

        # Default title = filename stem
        result.title = path.stem.replace("_", " ").replace("-", " ").strip()

        # Content hash (first 8KB)
        sample = raw_bytes[:8192]
        result.content_hash = hashlib.sha256(sample).hexdigest()[:16]

        # Encoding detection (heuristic)
        result.encoding = _detect_encoding(raw_bytes)

        # Format-specific metadata
        try:
            if fmt == DocumentFormat.PDF:
                self._extract_pdf_metadata(raw_bytes, result)
            elif fmt == DocumentFormat.MARKDOWN:
                self._extract_markdown_metadata(text or "", result)
            elif fmt == DocumentFormat.HTML:
                self._extract_html_metadata(text or "", result)
            elif fmt == DocumentFormat.XML:
                self._extract_xml_metadata(text or "", result)
            elif fmt == DocumentFormat.JSON:
                self._extract_json_metadata(text or "", result)
        except Exception as exc:
            _log.debug("[META] format-specific extraction failed: %s", exc)

        # Language detection (simple heuristic)
        if text and result.language == "unknown":
            result.language = _detect_language_heuristic(text[:2000])

        return result

    # ── Format-specific extractors ────────────────────────────────────────────

    def _extract_pdf_metadata(self, raw: bytes, result: DocumentMetadataResult) -> None:
        """Scan PDF info dictionary for metadata fields."""
        # Decode first 16KB as latin-1 (safe for binary PDF)
        chunk = raw[:16384].decode("latin-1", errors="replace")

        # /Title
        result.title = _pdf_field(chunk, "Title") or result.title

        # /Author
        result.author = _pdf_field(chunk, "Author") or ""

        # /Subject
        result.subject = _pdf_field(chunk, "Subject") or ""

        # /CreationDate  (format: D:YYYYMMDDHHmmSS)
        raw_cd = _pdf_field(chunk, "CreationDate") or ""
        result.creation_date = _parse_pdf_date(raw_cd)

        # /ModDate
        raw_md = _pdf_field(chunk, "ModDate") or ""
        result.modified_date = result.modified_date or _parse_pdf_date(raw_md)

        # Page count — scan for /Count N in /Pages dictionary
        count_match = re.search(r"/Count\s+(\d+)", chunk)
        if count_match:
            try:
                result.extra["pdf_page_count"] = int(count_match.group(1))
            except ValueError:
                pass

        # Creator tool
        creator = _pdf_field(chunk, "Creator") or ""
        if creator:
            result.extra["pdf_creator"] = creator[:100]

    def _extract_markdown_metadata(self, text: str, result: DocumentMetadataResult) -> None:
        """Extract YAML front matter if present."""
        if not text.startswith("---"):
            # Try to get title from first H1
            for line in text.splitlines()[:10]:
                if line.startswith("# "):
                    result.title = line[2:].strip()[:200]
                    break
            return

        # Parse YAML front matter between --- delimiters
        end = text.find("\n---", 3)
        if end == -1:
            end = text.find("\n...", 3)
        if end == -1:
            return

        fm_text = text[3:end].strip()
        for line in fm_text.splitlines():
            kv = line.split(":", 1)
            if len(kv) != 2:
                continue
            key, val = kv[0].strip().lower(), kv[1].strip().strip('"\'')
            if key == "title":
                result.title = val[:200]
            elif key in ("author", "authors"):
                result.author = val[:200]
            elif key in ("date", "created", "creation_date"):
                result.creation_date = val[:30]
            elif key == "description":
                result.subject = val[:300]

    def _extract_html_metadata(self, text: str, result: DocumentMetadataResult) -> None:
        """Extract meta tags from HTML."""
        # title tag
        m = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        if m:
            result.title = re.sub(r"<[^>]+>", "", m.group(1)).strip()[:200]

        # meta name="author"
        for pat in (
            r'<meta\s+name=["\']author["\']\s+content=["\'](.*?)["\']',
            r'<meta\s+content=["\'](.*?)["\']\s+name=["\']author["\']',
        ):
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                result.author = m.group(1).strip()[:200]
                break

        # meta name="description"
        for pat in (
            r'<meta\s+name=["\']description["\']\s+content=["\'](.*?)["\']',
            r'<meta\s+content=["\'](.*?)["\']\s+name=["\']description["\']',
        ):
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                result.subject = m.group(1).strip()[:300]
                break

    def _extract_xml_metadata(self, text: str, result: DocumentMetadataResult) -> None:
        """Extract title from common XML patterns."""
        for tag in ("title", "Title", "dc:title", "name"):
            m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", text, re.DOTALL)
            if m:
                result.title = re.sub(r"<[^>]+>", "", m.group(1)).strip()[:200]
                break

    def _extract_json_metadata(self, text: str, result: DocumentMetadataResult) -> None:
        """Extract title from common JSON keys if present."""
        for key in ('"title"', '"name"', '"Title"', '"Name"'):
            idx = text.find(key)
            if idx != -1:
                m = re.search(rf'{key}\s*:\s*"([^"]*)"', text)
                if m:
                    result.title = m.group(1).strip()[:200]
                    break


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _pdf_field(chunk: str, field_name: str) -> Optional[str]:
    """Extract a PDF info-dict field value from a latin-1 decoded chunk."""
    for tag in (f"/{field_name} (", f"/{field_name}("):
        idx = chunk.find(tag)
        if idx != -1:
            start = idx + len(tag)
            end   = chunk.find(")", start)
            if 0 < end - start <= 500:
                return chunk[start:end].strip()
    # Also try UTF-16 BOM variant
    for tag in (f"/{field_name} <FEFF", f"/{field_name} <"):
        idx = chunk.find(tag)
        if idx != -1:
            start = idx + len(tag)
            end   = chunk.find(">", start)
            if 0 < end - start <= 1000:
                return _decode_pdf_hex(chunk[start:end])
    return None


def _decode_pdf_hex(hex_str: str) -> str:
    """Decode a PDF hex string to text."""
    try:
        b = bytes.fromhex(hex_str.replace(" ", "").strip())
        # Try UTF-16 BE (common in PDF)
        if b[:2] == b"\xfe\xff":
            return b[2:].decode("utf-16-be", errors="replace").strip()
        return b.decode("latin-1", errors="replace").strip()
    except Exception:
        return ""


def _parse_pdf_date(raw: str) -> str:
    """Convert PDF date string D:YYYYMMDDHHmmSS to ISO-8601."""
    raw = raw.strip().lstrip("D:").split("+")[0].split("-")[0].split("Z")[0]
    if len(raw) >= 8:
        try:
            return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
        except Exception:
            pass
    return ""


def _detect_encoding(raw: bytes) -> str:
    """Heuristic encoding detection without chardet."""
    if raw[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    # Test for valid UTF-8
    try:
        raw[:4096].decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "latin-1"


# Very basic language heuristics — English vs. other common chars
_EN_STOPWORDS = frozenset(
    "the a an is are was were be been have has had do does did will would "
    "could should may might shall can of in on at to for with by from".split()
)


def _detect_language_heuristic(text: str) -> str:
    """Return a coarse language guess based on stopword frequency."""
    words = re.findall(r"\b[a-z]+\b", text.lower())
    if not words:
        return "unknown"
    en_hits = sum(1 for w in words if w in _EN_STOPWORDS)
    ratio   = en_hits / max(len(words), 1)
    return "en" if ratio > 0.08 else "unknown"


def _ts_to_iso(ts: float) -> str:
    """Convert a Unix timestamp to an ISO-8601 date string (date part only)."""
    import datetime
    try:
        return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d")
    except Exception:
        return ""
