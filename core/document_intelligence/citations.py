"""
core/document_intelligence/citations.py
=========================================
CitationExtractor — generates precise DocumentCitation objects for every section.

Every extracted section and chunk gets a citation with:
  - source_path (file URI)
  - page number
  - character offset
  - character length
  - section_id

This enables precise future citations without any LLM involvement.

Design rules
------------
* Stdlib only.
* Never raises — returns [] on any error.
* Citations are derived from section metadata — no semantic analysis.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from core.document_intelligence.document import DocumentCitation, DocumentSection

__all__ = ["CitationExtractor"]

_log = logging.getLogger("orbit.document_intelligence.citations")


class CitationExtractor:
    """
    Generates DocumentCitation objects from DocumentSections and a file path.

    Usage
    -----
    >>> extractor = CitationExtractor()
    >>> citations = extractor.extract(sections, path, document_id)
    """

    def extract(
        self,
        sections:    List[DocumentSection],
        path:        Path,
        document_id: str,
    ) -> List[DocumentCitation]:
        """
        Generate one DocumentCitation per section.

        Parameters
        ----------
        sections    : list of DocumentSection (from StructureParser)
        path        : absolute file path to the source document
        document_id : parent document id

        Returns
        -------
        List of DocumentCitation, one per section.
        """
        if not sections:
            return []

        citations: List[DocumentCitation] = []
        source_path = str(path)

        try:
            for section in sections:
                ref = _make_reference(source_path, section.page, section.start_offset)
                cid = DocumentCitation.make_id(document_id, section.section_id)
                citations.append(DocumentCitation(
                    citation_id = cid,
                    source_path = source_path,
                    page        = section.page,
                    offset      = section.start_offset,
                    length      = max(0, section.end_offset - section.start_offset),
                    section_id  = section.section_id,
                    reference   = ref,
                ))
        except Exception as exc:
            _log.debug("[CITE] citation extraction failed: %s", exc)

        return citations

    def citation_for_section(
        self,
        section:     DocumentSection,
        path:        Path,
        document_id: str,
    ) -> DocumentCitation:
        """
        Generate a single DocumentCitation for one section.
        """
        source_path = str(path)
        ref = _make_reference(source_path, section.page, section.start_offset)
        cid = DocumentCitation.make_id(document_id, section.section_id)
        return DocumentCitation(
            citation_id = cid,
            source_path = source_path,
            page        = section.page,
            offset      = section.start_offset,
            length      = max(0, section.end_offset - section.start_offset),
            section_id  = section.section_id,
            reference   = ref,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_reference(source_path: str, page: int, offset: int) -> str:
    """
    Build a URI-style reference string.

    Format: file:///path/to/doc#page=N&offset=M
    page=-1 is omitted.
    """
    base = f"file:///{source_path.lstrip('/').lstrip('\\')}"
    parts = []
    if page != -1:
        parts.append(f"page={page}")
    if offset > 0:
        parts.append(f"offset={offset}")
    if parts:
        return f"{base}#{'&'.join(parts)}"
    return base
