"""
core/knowledge/__init__.py
===========================
Knowledge Core — public API surface for Phase 10A + 10B.

Only the classes that external callers need are re-exported here.
Internal pipeline components (EvidenceNormalizer, KnowledgeSynthesizer, etc.)
remain importable from their own modules but are not advertised here.
"""
from core.knowledge.engine   import KnowledgeEngine
from core.knowledge.package  import (
    EvidenceItem,
    KnowledgeClaim,
    KnowledgePackage,
    KnowledgeProvenance,
    KnowledgeQuality,
    KnowledgeState,
    ConfidenceSnapshot,
    KnowledgeAcquisitionReport,
)
from core.knowledge.defaults import KnowledgeSource, SourceCapabilities, SOURCE_CAPABILITIES
from core.knowledge.graph    import KnowledgeGraph, KnowledgeNode, RelationshipType
from core.knowledge.request  import KnowledgeRequest
from core.knowledge.metrics  import KnowledgeMetrics
from core.knowledge.planner  import KnowledgePlanner
# Phase 10B
from core.knowledge.acquisition import (
    AcquisitionManager,
    AdapterRegistry,
    BaseAdapter,
    SourceSelector,
    AdapterPlan,
    AcquisitionResult,
    AcquisitionMetrics,
)
from core.knowledge.adapters import (
    MemoryAdapter,
    ContextAdapter,
    LocalDocumentAdapter,
    LocalFileAdapter,
    WebAdapter,
    WebSearchProvider,
)

__all__ = [
    # Engine
    "KnowledgeEngine",
    # Package types
    "EvidenceItem",
    "KnowledgeClaim",
    "KnowledgePackage",
    "KnowledgeProvenance",
    "KnowledgeQuality",
    "KnowledgeState",
    "ConfidenceSnapshot",
    "KnowledgeAcquisitionReport",
    # Sources
    "KnowledgeSource",
    "SourceCapabilities",
    "SOURCE_CAPABILITIES",
    # Graph
    "KnowledgeGraph",
    "KnowledgeNode",
    "RelationshipType",
    # Request
    "KnowledgeRequest",
    # Metrics
    "KnowledgeMetrics",
    # Planner
    "KnowledgePlanner",
    # Phase 10B — Acquisition
    "AcquisitionManager",
    "AdapterRegistry",
    "BaseAdapter",
    "SourceSelector",
    "AdapterPlan",
    "AcquisitionResult",
    "AcquisitionMetrics",
    # Phase 10B — Adapters
    "MemoryAdapter",
    "ContextAdapter",
    "LocalDocumentAdapter",
    "LocalFileAdapter",
    "WebAdapter",
    "WebSearchProvider",
]
