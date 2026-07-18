# core/knowledge/adapters/__init__.py
"""
Adapters sub-package for the Knowledge Core.

Phase 10A adapters:
    MemoryAdapter        — reads from MemoryEngine
    ContextAdapter       — reads from OrbitContextEngine / ContextEngine

Phase 10B adapters:
    LocalDocumentAdapter — reads local documents (txt/md/pdf/json/yaml/csv)
    LocalFileAdapter     — searches local filesystem by criteria
    WebAdapter           — wraps a WebSearchProvider (abstract; disabled by default)
    WebSearchProvider    — abstract interface for web search providers (Phase 10C)
"""
from core.knowledge.adapters.memory   import MemoryAdapter
from core.knowledge.adapters.context  import ContextAdapter
from core.knowledge.adapters.document import LocalDocumentAdapter
from core.knowledge.adapters.files    import LocalFileAdapter
from core.knowledge.adapters.web      import WebAdapter, WebSearchProvider

__all__ = [
    "MemoryAdapter",
    "ContextAdapter",
    "LocalDocumentAdapter",
    "LocalFileAdapter",
    "WebAdapter",
    "WebSearchProvider",
]
