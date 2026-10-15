"""
core/external_api/source_base.py
==================================
NEMO Phase 22G -- Additional Catalog Sources: Abstract Base & Provenance Models

Defines the base abstractions and provenance records for all catalog source adapters.

Security Invariants:
  - API_DISCOVERY_NEVER_EXECUTES = True
  - Catalog discovery collects DATA and METADATA only.
  - No API execution, no credential resolution, no authenticated requests.
  - Sensitive credential material is NEVER stored in provenance records.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

API_DISCOVERY_NEVER_EXECUTES: bool = True

_FORBIDDEN_METADATA_KEYS = {
    "api_key",
    "apikey",
    "token",
    "access_token",
    "secret",
    "client_secret",
    "password",
    "authorization",
    "auth_token",
    "credential",
    "credentials",
}


def _sanitize_metadata(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Strip any accidental credential fields from metadata."""
    if not meta:
        return {}
    clean: Dict[str, Any] = {}
    for k, v in meta.items():
        if k.lower() in _FORBIDDEN_METADATA_KEYS:
            continue
        clean[k] = v
    return clean


@dataclass(frozen=True)
class SourceProvenanceRecord:
    """
    Provenance tracking for a single catalog entry discovered from a source.

    Invariants:
      - NEVER store credentials or secrets.
      - Stable representation of origin, timestamp, and content digest.
    """

    source_id: str
    source_type: str
    discovered_at: float
    source_uri: str
    content_hash: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Enforce metadata sanitization
        if self.metadata:
            clean = _sanitize_metadata(self.metadata)
            if len(clean) != len(self.metadata):
                # Object is frozen, bypass using object.__setattr__
                object.__setattr__(self, "metadata", clean)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "discovered_at": self.discovered_at,
            "source_uri": self.source_uri,
            "content_hash": self.content_hash,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> SourceProvenanceRecord:
        meta = _sanitize_metadata(dict(d.get("metadata", {})))
        return cls(
            source_id=str(d.get("source_id", "")),
            source_type=str(d.get("source_type", "")),
            discovered_at=float(d.get("discovered_at", 0.0)),
            source_uri=str(d.get("source_uri", "")),
            content_hash=d.get("content_hash"),
            metadata=meta,
        )


@dataclass
class CatalogIngestionResult:
    """
    Result of a discovery/ingestion pass from a catalog source adapter.
    """

    source_id: str
    source_type: str
    started_at: float
    completed_at: float
    records_discovered: int
    records_accepted: int
    records_rejected: int
    errors: List[str] = field(default_factory=list)
    provenance_records: List[SourceProvenanceRecord] = field(default_factory=list)

    @property
    def elapsed_ms(self) -> float:
        return max(0.0, (self.completed_at - self.started_at) * 1000.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "elapsed_ms": self.elapsed_ms,
            "records_discovered": self.records_discovered,
            "records_accepted": self.records_accepted,
            "records_rejected": self.records_rejected,
            "errors": list(self.errors),
            "provenance_records": [p.to_dict() for p in self.provenance_records],
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> CatalogIngestionResult:
        prov = [
            SourceProvenanceRecord.from_dict(p)
            for p in d.get("provenance_records", [])
        ]
        return cls(
            source_id=str(d.get("source_id", "")),
            source_type=str(d.get("source_type", "")),
            started_at=float(d.get("started_at", 0.0)),
            completed_at=float(d.get("completed_at", 0.0)),
            records_discovered=int(d.get("records_discovered", 0)),
            records_accepted=int(d.get("records_accepted", 0)),
            records_rejected=int(d.get("records_rejected", 0)),
            errors=list(d.get("errors", [])),
            provenance_records=prov,
        )


class BaseCatalogSource(ABC):
    """
    Abstract base class for all catalog source adapters.

    Invariants:
      - API_DISCOVERY_NEVER_EXECUTES = True
      - discover() MUST NOT raise exceptions -- catch all errors and record in CatalogIngestionResult.
      - get_records() returns discovered records.
    """

    source_type: str = ""
    source_id: str = ""
    API_DISCOVERY_NEVER_EXECUTES: bool = True

    @abstractmethod
    def discover(self) -> CatalogIngestionResult:
        """
        Discover catalog entries from this source.
        Must never raise; captures all errors into CatalogIngestionResult.
        """

    @abstractmethod
    def get_records(self) -> List[Any]:
        """
        Return the catalog records discovered during the last discover() run.
        """

    def health_check(self) -> bool:
        """Return True if the source is accessible and healthy."""
        return True

    def metadata(self) -> Dict[str, Any]:
        """Return metadata describing this catalog source."""
        return {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "discovery_never_executes": self.API_DISCOVERY_NEVER_EXECUTES,
        }
