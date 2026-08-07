"""
core/document_intelligence/bridge.py
======================================
DocumentToEvidenceAdapter — converts a Document object into
EvidenceItems for the Knowledge Engine pipeline.

One EvidenceItem is produced per DocumentChunk.
If there are no chunks, one fallback EvidenceItem is produced per section.

EvidenceItem metadata fields stamped:
  document_id, chunk_id, section_id, section_level, page, offset,
  parser_version, format, is_table, is_code, is_list

Design rules
------------
* Never raises — returns [] on any error.
* No LLM, no provider references, no secrets.
* state=RAW on all produced items.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.knowledge.defaults import KnowledgeSource
from core.knowledge.package  import EvidenceItem, KnowledgeState
from core.document_intelligence.document import Document

__all__ = ["DocumentToEvidenceAdapter"]

_log = logging.getLogger("orbit.document_intelligence.bridge")

_BRIDGE_VERSION = "1.0"


class DocumentToEvidenceAdapter:
    """
    Converts a Document into a list of EvidenceItems.

    Usage
    -----
    >>> adapter = DocumentToEvidenceAdapter()
    >>> items = adapter.convert(doc, path)
    """

    def convert(
        self,
        doc:  Document,
        path: Optional[Path] = None,
    ) -> List[EvidenceItem]:
        """
        Convert a Document to EvidenceItems.

        Parameters
        ----------
        doc  : Document (from DocumentIntelligenceEngine)
        path : source file path (for URI stamping)

        Returns
        -------
        List of EvidenceItem with state=RAW.
        Returns [] on any error or empty document.
        """
        if doc.is_empty:
            _log.debug("[BRIDGE] document %s is empty — no evidence items", doc.document_id)
            return []

        try:
            # Prefer chunks (each chunk → one EvidenceItem)
            if doc.chunks:
                return self._from_chunks(doc, path)
            # Fallback: one item per section
            elif doc.sections:
                return self._from_sections(doc, path)
            else:
                return []
        except Exception as exc:
            _log.warning("[BRIDGE] convert() failed for %s: %s", doc.document_id, exc)
            return []

    # ── Converters ────────────────────────────────────────────────────────────

    def _from_chunks(
        self,
        doc:  Document,
        path: Optional[Path],
    ) -> List[EvidenceItem]:
        """One EvidenceItem per DocumentChunk."""
        items: List[EvidenceItem] = []
        now   = time.time()

        for chunk in doc.chunks:
            if not chunk.content.strip():
                continue

            title = (
                f"{doc.title} § {chunk.section_title}"
                if chunk.section_title else doc.title
            )

            metadata = _build_metadata(
                doc              = doc,
                section_id       = chunk.section_id,
                section_level    = -1,
                page             = chunk.page,
                offset           = 0,
                chunk_id         = chunk.chunk_id,
                chunk_index      = chunk.chunk_index,
                is_table         = chunk.is_table,
                is_code          = chunk.is_code,
                is_list          = chunk.is_list,
                path             = path,
            )

            items.append(EvidenceItem(
                id              = EvidenceItem.make_id(),
                source          = KnowledgeSource.DOCUMENT,
                title           = title[:300],
                content         = chunk.content[:4000],
                citation        = chunk.citation,
                timestamp       = now,
                confidence      = _confidence_for_doc(doc, chunk.is_table),
                authority_score = _authority_for_doc(doc),
                recency_score   = _recency_from_modified(doc.modified_date),
                state           = KnowledgeState.RAW,
                metadata        = metadata,
            ))

        return items

    def _from_sections(
        self,
        doc:  Document,
        path: Optional[Path],
    ) -> List[EvidenceItem]:
        """One EvidenceItem per DocumentSection (fallback when no chunks)."""
        items: List[EvidenceItem] = []
        now   = time.time()

        for section in doc.sections:
            if not section.content.strip():
                continue

            title = (
                f"{doc.title} § {section.title}"
                if section.title else doc.title
            )

            # Find matching citation
            citation_ref = ""
            for cit in doc.citations:
                if cit.section_id == section.section_id:
                    citation_ref = cit.reference
                    break

            metadata = _build_metadata(
                doc           = doc,
                section_id    = section.section_id,
                section_level = section.level,
                page          = section.page,
                offset        = section.start_offset,
                chunk_id      = "",
                chunk_index   = -1,
                is_table      = False,
                is_code       = False,
                is_list       = False,
                path          = path,
            )

            items.append(EvidenceItem(
                id              = EvidenceItem.make_id(),
                source          = KnowledgeSource.DOCUMENT,
                title           = title[:300],
                content         = section.content[:4000],
                citation        = citation_ref or (str(path) if path else doc.document_id),
                timestamp       = now,
                confidence      = _confidence_for_doc(doc, False),
                authority_score = _authority_for_doc(doc),
                recency_score   = _recency_from_modified(doc.modified_date),
                state           = KnowledgeState.RAW,
                metadata        = metadata,
            ))

        return items


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _build_metadata(
    doc:           Document,
    section_id:    str,
    section_level: int,
    page:          int,
    offset:        int,
    chunk_id:      str,
    chunk_index:   int,
    is_table:      bool,
    is_code:       bool,
    is_list:       bool,
    path:          Optional[Path],
) -> Dict[str, Any]:
    return {
        "adapter_name":       "DocumentIntelligenceEngine",
        "version":            _BRIDGE_VERSION,              # backward-compat
        "acquisition_time_ms": 0.0,                         # backward-compat
        "source_uri":         str(path) if path else "",
        "content_hash":       doc.content_hash,
        "file_extension":     Path(str(path)).suffix.lower() if path else "",
        "file_size_kb":       0.0,                          # populated from metadata if available
        "document_id":        doc.document_id,
        "format":             doc.fmt,
        "section_id":         section_id,
        "section_level":      section_level,
        "page":               page,
        "offset":             offset,
        "chunk_id":           chunk_id,
        "chunk_index":        chunk_index,
        "is_table":           is_table,
        "is_code":            is_code,
        "is_list":            is_list,
        "parser_version":     _BRIDGE_VERSION,
        "language":           doc.language,
        "author":             doc.author,
    }


def _confidence_for_doc(doc: Document, is_table: bool) -> float:
    """
    Compute confidence score based on document properties.

    Tables get a slight boost (structured data is more reliable).
    Partial-extraction formats (PDF) get a slight penalty.
    """
    base = 0.70
    if is_table:
        base = 0.75
    if doc.fmt == "pdf" and doc.metadata.get("extraction_quality") == "partial":
        base -= 0.05
    return round(max(0.10, min(1.0, base)), 4)


def _authority_for_doc(doc: Document) -> float:
    """Authority score — higher if author is known."""
    return 0.65 if doc.author else 0.60


def _recency_from_modified(modified_date: str) -> float:
    """Estimate recency score from ISO-8601 date string."""
    if not modified_date:
        return 0.40
    import datetime
    try:
        d = datetime.datetime.strptime(modified_date[:10], "%Y-%m-%d")
        age_days = (datetime.datetime.utcnow() - d).days
        if age_days < 1:
            return 0.70
        if age_days < 7:
            return 0.60
        if age_days < 30:
            return 0.50
        if age_days < 365:
            return 0.40
        return 0.30
    except Exception:
        return 0.40
