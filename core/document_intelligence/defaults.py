"""
core/document_intelligence/defaults.py
========================================
Constants, format registry, and configuration defaults for
the Document Intelligence Engine.

Design rules
------------
* No I/O, no network, no secrets.
* All constants are module-level singletons.
* Missing config never breaks startup.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, FrozenSet, Set, Tuple

__all__ = [
    "DocumentFormat",
    "FormatCapabilities",
    "FORMAT_CAPABILITIES",
    "SUPPORTED_EXTENSIONS",
    "EXTENSION_TO_FORMAT",
    # Config defaults
    "DEFAULT_MAX_FILE_SIZE_MB",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_CHUNK_SIZE",
    "DEFAULT_CHUNK_OVERLAP",
    "DIE_PARSER_VERSION",
    # Security
    "MAX_SAFE_FILE_SIZE_MB",
]


# ─────────────────────────────────────────────────────────────────────────────
# DocumentFormat
# ─────────────────────────────────────────────────────────────────────────────

class DocumentFormat(str, Enum):
    """Supported document formats."""
    TXT      = "txt"
    MARKDOWN = "markdown"
    PDF      = "pdf"
    JSON     = "json"
    YAML     = "yaml"
    CSV      = "csv"
    HTML     = "html"
    XML      = "xml"
    UNKNOWN  = "unknown"

    def label(self) -> str:
        return self.value.upper()

    def is_text_based(self) -> bool:
        return self in (
            DocumentFormat.TXT,
            DocumentFormat.MARKDOWN,
            DocumentFormat.JSON,
            DocumentFormat.YAML,
            DocumentFormat.CSV,
            DocumentFormat.HTML,
            DocumentFormat.XML,
        )

    def has_pages(self) -> bool:
        return self == DocumentFormat.PDF

    def supports_tables(self) -> bool:
        return self in (
            DocumentFormat.CSV,
            DocumentFormat.MARKDOWN,
            DocumentFormat.HTML,
            DocumentFormat.PDF,
        )

    def supports_images(self) -> bool:
        return self in (
            DocumentFormat.MARKDOWN,
            DocumentFormat.HTML,
            DocumentFormat.PDF,
        )

    def supports_headings(self) -> bool:
        return self in (
            DocumentFormat.MARKDOWN,
            DocumentFormat.HTML,
            DocumentFormat.XML,
            DocumentFormat.PDF,
            DocumentFormat.TXT,
        )


# ─────────────────────────────────────────────────────────────────────────────
# FormatCapabilities
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class FormatCapabilities:
    """Static capability metadata for a document format."""
    has_headings:       bool
    has_tables:         bool
    has_images:         bool
    has_page_count:     bool
    has_metadata:       bool
    has_links:          bool
    extraction_quality: str   # "full" | "partial" | "minimal"

    def to_dict(self) -> Dict[str, object]:
        return {
            "has_headings":       self.has_headings,
            "has_tables":         self.has_tables,
            "has_images":         self.has_images,
            "has_page_count":     self.has_page_count,
            "has_metadata":       self.has_metadata,
            "has_links":          self.has_links,
            "extraction_quality": self.extraction_quality,
        }


FORMAT_CAPABILITIES: Dict[DocumentFormat, FormatCapabilities] = {
    DocumentFormat.TXT: FormatCapabilities(
        has_headings=True, has_tables=False, has_images=False,
        has_page_count=False, has_metadata=False, has_links=False,
        extraction_quality="full",
    ),
    DocumentFormat.MARKDOWN: FormatCapabilities(
        has_headings=True, has_tables=True, has_images=True,
        has_page_count=False, has_metadata=True, has_links=True,
        extraction_quality="full",
    ),
    DocumentFormat.PDF: FormatCapabilities(
        has_headings=True, has_tables=True, has_images=True,
        has_page_count=True, has_metadata=True, has_links=True,
        extraction_quality="partial",   # no OCR
    ),
    DocumentFormat.JSON: FormatCapabilities(
        has_headings=False, has_tables=False, has_images=False,
        has_page_count=False, has_metadata=False, has_links=False,
        extraction_quality="full",
    ),
    DocumentFormat.YAML: FormatCapabilities(
        has_headings=False, has_tables=False, has_images=False,
        has_page_count=False, has_metadata=False, has_links=False,
        extraction_quality="full",
    ),
    DocumentFormat.CSV: FormatCapabilities(
        has_headings=False, has_tables=True, has_images=False,
        has_page_count=False, has_metadata=False, has_links=False,
        extraction_quality="full",
    ),
    DocumentFormat.HTML: FormatCapabilities(
        has_headings=True, has_tables=True, has_images=True,
        has_page_count=False, has_metadata=True, has_links=True,
        extraction_quality="full",
    ),
    DocumentFormat.XML: FormatCapabilities(
        has_headings=True, has_tables=False, has_images=False,
        has_page_count=False, has_metadata=True, has_links=False,
        extraction_quality="full",
    ),
    DocumentFormat.UNKNOWN: FormatCapabilities(
        has_headings=False, has_tables=False, has_images=False,
        has_page_count=False, has_metadata=False, has_links=False,
        extraction_quality="minimal",
    ),
}

# Extension → DocumentFormat mapping
EXTENSION_TO_FORMAT: Dict[str, DocumentFormat] = {
    ".txt":  DocumentFormat.TXT,
    ".md":   DocumentFormat.MARKDOWN,
    ".markdown": DocumentFormat.MARKDOWN,
    ".pdf":  DocumentFormat.PDF,
    ".json": DocumentFormat.JSON,
    ".yaml": DocumentFormat.YAML,
    ".yml":  DocumentFormat.YAML,
    ".csv":  DocumentFormat.CSV,
    ".html": DocumentFormat.HTML,
    ".htm":  DocumentFormat.HTML,
    ".xml":  DocumentFormat.XML,
}

SUPPORTED_EXTENSIONS: FrozenSet[str] = frozenset(EXTENSION_TO_FORMAT.keys())

# ─────────────────────────────────────────────────────────────────────────────
# Configuration defaults
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_MAX_FILE_SIZE_MB: int   = 50
DEFAULT_MAX_PAGES:        int   = 500
DEFAULT_CHUNK_SIZE:       int   = 1000    # characters
DEFAULT_CHUNK_OVERLAP:    int   = 100     # characters
DIE_PARSER_VERSION:       str   = "1.0"

# Hard security ceiling — never parse files larger than this
MAX_SAFE_FILE_SIZE_MB:    int   = 200

# MIME type guesses (stdlib only — no magic library)
_MIME_GUESSES: Dict[str, str] = {
    ".txt":      "text/plain",
    ".md":       "text/markdown",
    ".markdown": "text/markdown",
    ".pdf":      "application/pdf",
    ".json":     "application/json",
    ".yaml":     "text/yaml",
    ".yml":      "text/yaml",
    ".csv":      "text/csv",
    ".html":     "text/html",
    ".htm":      "text/html",
    ".xml":      "application/xml",
}


def mime_for_extension(ext: str) -> str:
    """Return a MIME type string for a file extension (lowercase with dot)."""
    return _MIME_GUESSES.get(ext.lower(), "application/octet-stream")
