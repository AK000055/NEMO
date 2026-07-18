"""
core/knowledge/acquisition/__init__.py
=========================================
Public API surface for the Phase 10B Acquisition Layer.
"""
from core.knowledge.acquisition.base     import BaseAdapter
from core.knowledge.acquisition.registry import AdapterRegistry, global_registry
from core.knowledge.acquisition.selector import SourceSelector, AdapterPlan
from core.knowledge.acquisition.manager  import AcquisitionManager
from core.knowledge.acquisition.result   import AcquisitionResult
from core.knowledge.acquisition.metrics  import AcquisitionMetrics

__all__ = [
    "BaseAdapter",
    "AdapterRegistry",
    "global_registry",
    "SourceSelector",
    "AdapterPlan",
    "AcquisitionManager",
    "AcquisitionResult",
    "AcquisitionMetrics",
]
