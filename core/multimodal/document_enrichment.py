"""
core/multimodal/document_enrichment.py
========================================
DocumentEnrichmentBridge — connects multimodal pipelines to
deterministic DocumentIntelligenceEngine.

Architecture
------------
    Deterministic extraction (existing DocumentIntelligenceEngine)
           ↓
    StructuredDocument (existing)
           ↓
    DocumentEnrichmentBridge.enrich()
        ↓ (optional — never replaces deterministic output)
    OCRPipeline / DocumentLayoutPipeline / TablePipeline
           ↓
    EnrichedDocumentResult
           ↓
    DocumentToEvidenceAdapter (existing)
           ↓
    KnowledgeEngine (existing)

Design rules
------------
* Enrichment is ALWAYS additive — deterministic output is the baseline.
* If ALL multimodal models are unavailable, the deterministic document
  still passes through unmodified.
* Each enrichment stage independently falls back.
* Never imports or modifies DocumentIntelligenceEngine internals.
* No new persistence system — uses existing DocumentToEvidenceAdapter.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from core.multimodal.request   import MultimodalRequest
from core.multimodal.result    import MultimodalResult
from core.multimodal.media     import MediaObject, MediaType
from core.multimodal.pipeline  import (
    OCRPipeline,
    DocumentLayoutPipeline,
    TablePipeline,
    MultimodalRouter,
)
from core.models.capabilities   import ModelCapability

if TYPE_CHECKING:
    from core.document_intelligence import Document, DocumentTable
    from core.provider_manager import ProviderManager

_log = logging.getLogger("orbit.multimodal.document_enrichment")


@dataclass
class EnrichedDocumentResult:
    """
    Wraps a deterministic Document with optional AI-enriched annotations.

    All AI-enriched fields are additive — the base document is unchanged.
    """
    # Original deterministic document
    document:           Any     # Document from DocumentIntelligenceEngine

    # AI-enriched additions (all optional)
    ai_ocr_text:        Optional[str]       = None
    ai_layout_elements: Optional[List[Dict[str, Any]]] = field(default_factory=list)
    ai_table_data:      Optional[List[Dict[str, Any]]] = field(default_factory=list)
    enrichment_models:  Dict[str, str]      = field(default_factory=dict)
    enrichment_errors:  List[str]           = field(default_factory=list)
    enrichment_applied: bool                = False

    def to_evidence_metadata(self) -> Dict[str, Any]:
        """Produce metadata dict for KnowledgeEngine EvidenceItem."""
        meta: Dict[str, Any] = {
            "enrichment_applied": self.enrichment_applied,
            "enrichment_models":  dict(self.enrichment_models),
        }
        if self.ai_ocr_text:
            meta["ai_ocr_text"] = self.ai_ocr_text[:2000]  # cap for metadata
        if self.ai_layout_elements:
            meta["ai_layout_count"] = len(self.ai_layout_elements)
        if self.ai_table_data:
            meta["ai_table_count"] = len(self.ai_table_data)
        return meta


class DocumentEnrichmentBridge:
    """
    Connects multimodal AI pipelines to deterministic DocumentIntelligence.

    Enrichment adds AI-generated annotations on top of the existing
    deterministic extraction. If all models fail, the base document
    passes through unmodified.
    """

    def __init__(
        self,
        mm_router:        MultimodalRouter,
        provider_manager: Optional["ProviderManager"] = None,
        enable_ocr:       bool = True,
        enable_layout:    bool = True,
        enable_tables:    bool = True,
    ) -> None:
        self._mm_router       = mm_router
        self._provider_manager = provider_manager
        self._enable_ocr      = enable_ocr
        self._enable_layout   = enable_layout
        self._enable_tables   = enable_tables

        self._ocr_pipeline    = OCRPipeline(mm_router, provider_manager)
        self._layout_pipeline = DocumentLayoutPipeline(mm_router, provider_manager)
        self._table_pipeline  = TablePipeline(mm_router, provider_manager)

    def enrich(
        self,
        document:   Any,             # Document from DocumentIntelligenceEngine
        media:      Optional[MediaObject] = None,
    ) -> EnrichedDocumentResult:
        """
        Apply AI enrichment to a deterministic Document.

        Always returns an EnrichedDocumentResult.
        If no AI models are available, enrichment_applied=False and the
        base document is returned unchanged.

        Parameters
        ----------
        document : Document
            Deterministic document from DocumentIntelligenceEngine.
        media : MediaObject, optional
            The source media (image/PDF/etc.) to pass to AI pipelines.
            If None, enrichment requiring visual input is skipped.
        """
        result = EnrichedDocumentResult(document=document)

        if media is None:
            _log.debug("[ENRICH] No media provided — skipping AI enrichment.")
            return result

        # ── OCR enrichment ────────────────────────────────────────────────────
        if self._enable_ocr:
            try:
                ocr_result = self._run_ocr(media)
                if ocr_result.success and ocr_result.output_text:
                    result.ai_ocr_text = ocr_result.output_text
                    result.enrichment_models["ocr"] = (
                        f"{ocr_result.provider_used}/{ocr_result.model_used}"
                    )
                    result.enrichment_applied = True
                    _log.debug("[ENRICH] OCR enrichment applied.")
                elif not ocr_result.success:
                    result.enrichment_errors.append(f"OCR: {ocr_result.error}")
            except Exception as exc:
                result.enrichment_errors.append(f"OCR exception: {exc}")
                _log.debug("[ENRICH] OCR exception (ignored): %s", exc)

        # ── Layout enrichment ─────────────────────────────────────────────────
        if self._enable_layout:
            try:
                layout_result = self._run_layout(media)
                if layout_result.success:
                    elements = layout_result.structured_data.get("elements")
                    if isinstance(elements, list):
                        result.ai_layout_elements = elements
                    else:
                        result.ai_layout_elements = [{"raw": layout_result.output_text}]
                    result.enrichment_models["layout"] = (
                        f"{layout_result.provider_used}/{layout_result.model_used}"
                    )
                    result.enrichment_applied = True
                    _log.debug("[ENRICH] Layout enrichment applied.")
                elif not layout_result.success:
                    result.enrichment_errors.append(f"Layout: {layout_result.error}")
            except Exception as exc:
                result.enrichment_errors.append(f"Layout exception: {exc}")
                _log.debug("[ENRICH] Layout exception (ignored): %s", exc)

        # ── Table enrichment ──────────────────────────────────────────────────
        if self._enable_tables:
            try:
                table_result = self._run_table(media)
                if table_result.success:
                    td: Dict[str, Any] = table_result.structured_data
                    result.ai_table_data = [td] if td else []
                    result.enrichment_models["table"] = (
                        f"{table_result.provider_used}/{table_result.model_used}"
                    )
                    result.enrichment_applied = True
                    _log.debug("[ENRICH] Table enrichment applied.")
                elif not table_result.success:
                    result.enrichment_errors.append(f"Table: {table_result.error}")
            except Exception as exc:
                result.enrichment_errors.append(f"Table exception: {exc}")
                _log.debug("[ENRICH] Table exception (ignored): %s", exc)

        return result

    def _run_ocr(self, media: MediaObject) -> MultimodalResult:
        req = MultimodalRequest.build(
            media                 = (media,),
            required_capabilities = frozenset({ModelCapability.OCR}),
            output_format         = "json",
        )
        return self._ocr_pipeline.process(req)

    def _run_layout(self, media: MediaObject) -> MultimodalResult:
        req = MultimodalRequest.build(
            media                 = (media,),
            required_capabilities = frozenset({ModelCapability.LAYOUT_ANALYSIS}),
            output_format         = "json",
        )
        return self._layout_pipeline.process(req)

    def _run_table(self, media: MediaObject) -> MultimodalResult:
        req = MultimodalRequest.build(
            media                 = (media,),
            required_capabilities = frozenset({ModelCapability.TABLE_STRUCTURE}),
            output_format         = "json",
        )
        return self._table_pipeline.process(req)
