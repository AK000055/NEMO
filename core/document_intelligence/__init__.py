"""
core/document_intelligence/__init__.py
========================================
Public API for the Document Intelligence Engine (Phase 11).

Usage
-----
    from core.document_intelligence import (
        DocumentIntelligenceEngine,
        Document,
        DocumentSection,
        DocumentTable,
        DocumentImage,
        DocumentCitation,
        DocumentChunk,
        DocumentFormat,
        DocumentMetrics,
        DocumentToEvidenceAdapter,
    )
"""
from core.document_intelligence.engine    import DocumentIntelligenceEngine
from core.document_intelligence.document  import (
    Document,
    DocumentSection,
    DocumentTable,
    DocumentImage,
    DocumentCitation,
    DocumentChunk,
)
from core.document_intelligence.defaults  import (
    DocumentFormat,
    FORMAT_CAPABILITIES,
    SUPPORTED_EXTENSIONS,
    EXTENSION_TO_FORMAT,
    DIE_PARSER_VERSION,
)
from core.document_intelligence.metrics   import DocumentMetrics
from core.document_intelligence.bridge    import DocumentToEvidenceAdapter
from core.document_intelligence.extractor import FormatDetector
from core.document_intelligence.structure import StructureParser
from core.document_intelligence.tables    import TableExtractor
from core.document_intelligence.images    import ImageExtractor
from core.document_intelligence.citations import CitationExtractor
from core.document_intelligence.chunking  import DocumentChunker
from core.document_intelligence.metadata  import MetadataExtractor

__all__ = [
    # Main engine
    "DocumentIntelligenceEngine",
    # Document model
    "Document",
    "DocumentSection",
    "DocumentTable",
    "DocumentImage",
    "DocumentCitation",
    "DocumentChunk",
    # Defaults / registry
    "DocumentFormat",
    "FORMAT_CAPABILITIES",
    "SUPPORTED_EXTENSIONS",
    "EXTENSION_TO_FORMAT",
    "DIE_PARSER_VERSION",
    # Metrics
    "DocumentMetrics",
    # Bridge
    "DocumentToEvidenceAdapter",
    # Pipeline stages (for testing / extension)
    "FormatDetector",
    "StructureParser",
    "TableExtractor",
    "ImageExtractor",
    "CitationExtractor",
    "DocumentChunker",
    "MetadataExtractor",
]
