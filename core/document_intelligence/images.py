"""
core/document_intelligence/images.py
======================================
ImageExtractor — extracts image references from Markdown, HTML, and PDF.

Phase 11 extracts references ONLY — no image understanding, no decoding.
Image understanding arrives in a later phase.

Design rules
------------
* Stdlib only.
* Never raises — returns [] on any error.
* No image decoding, no pixel processing.
"""
from __future__ import annotations

import logging
import re
from typing import List

from core.document_intelligence.defaults import DocumentFormat
from core.document_intelligence.document import DocumentImage

__all__ = ["ImageExtractor"]

_log = logging.getLogger("orbit.document_intelligence.images")


class ImageExtractor:
    """
    Extracts image references from document text.

    Usage
    -----
    >>> extractor = ImageExtractor()
    >>> images = extractor.extract(text, fmt, document_id, section_id)
    """

    def extract(
        self,
        text:        str,
        fmt:         DocumentFormat,
        document_id: str,
        section_id:  str = "",
    ) -> List[DocumentImage]:
        """Extract all image references from the document text."""
        if not text:
            return []
        try:
            if fmt == DocumentFormat.MARKDOWN:
                return self._extract_markdown(text, document_id, section_id)
            elif fmt == DocumentFormat.HTML:
                return self._extract_html(text, document_id, section_id)
            elif fmt == DocumentFormat.PDF:
                return self._extract_pdf(text, document_id, section_id)
            else:
                return []
        except Exception as exc:
            _log.debug("[IMG] extraction failed for %s: %s", fmt, exc)
            return []

    # ── Markdown ──────────────────────────────────────────────────────────────

    def _extract_markdown(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentImage]:
        """
        Extract Markdown image syntax: ![alt](src) and ![alt](src "title").
        """
        images: List[DocumentImage] = []
        # Match: ![alt text](url "optional title") or ![alt text](url)
        img_re = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"([^\"]*)\")?\)")

        for idx, m in enumerate(img_re.finditer(text)):
            alt_text = m.group(1).strip()
            src      = m.group(2).strip()
            caption  = m.group(3).strip() if m.group(3) else ""
            images.append(DocumentImage(
                image_id  = DocumentImage.make_id(doc_id, -1, idx),
                caption   = caption or alt_text,
                alt_text  = alt_text,
                page      = -1,
                position  = "inline",
                width     = -1,
                height    = -1,
                reference = src[:500],
                section_id = sec_id,
            ))

        return images

    # ── HTML ──────────────────────────────────────────────────────────────────

    def _extract_html(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentImage]:
        """Extract <img> tags from HTML."""
        images: List[DocumentImage] = []
        img_re = re.compile(r"<img\s([^>]+)>", re.IGNORECASE)
        attr_re = re.compile(r'(\w+)=["\']([^"\']*)["\']')

        for idx, m in enumerate(img_re.finditer(text)):
            attrs = dict(attr_re.findall(m.group(1)))
            src     = attrs.get("src", attrs.get("data-src", ""))[:500]
            alt     = attrs.get("alt", "")[:200]
            w_str   = attrs.get("width", "-1")
            h_str   = attrs.get("height", "-1")

            try:
                width = int(w_str)
            except (ValueError, TypeError):
                width = -1
            try:
                height = int(h_str)
            except (ValueError, TypeError):
                height = -1

            # Look for nearby figcaption
            fig_m = re.search(
                r"<figcaption[^>]*>(.*?)</figcaption>",
                text[max(0, m.start() - 20): m.end() + 300],
                re.IGNORECASE | re.DOTALL,
            )
            caption = ""
            if fig_m:
                caption = re.sub(r"<[^>]+>", "", fig_m.group(1)).strip()[:200]

            if not src:
                continue

            images.append(DocumentImage(
                image_id  = DocumentImage.make_id(doc_id, -1, idx),
                caption   = caption or alt,
                alt_text  = alt,
                page      = -1,
                position  = "block",
                width     = width,
                height    = height,
                reference = src,
                section_id = sec_id,
            ))

        return images

    # ── PDF ───────────────────────────────────────────────────────────────────

    def _extract_pdf(
        self, text: str, doc_id: str, sec_id: str
    ) -> List[DocumentImage]:
        """
        Detect image references in PDF extracted text.

        PDF image objects appear as /XObject /Image tokens in streams.
        We scan the extracted text for figure-like patterns.
        """
        images: List[DocumentImage] = []
        # Pattern: "Figure N: caption" or "Fig. N" common in papers
        fig_re = re.compile(r"(?:Figure|Fig\.?)\s+(\d+)[:\.]?\s*([^\n]{0,200})", re.IGNORECASE)

        for idx, m in enumerate(fig_re.finditer(text)):
            caption = m.group(2).strip()[:200]
            images.append(DocumentImage(
                image_id  = DocumentImage.make_id(doc_id, -1, idx),
                caption   = caption,
                alt_text  = "",
                page      = -1,
                position  = "block",
                width     = -1,
                height    = -1,
                reference = f"pdf-figure-{m.group(1)}",
                section_id = sec_id,
            ))

        return images[:50]  # cap
