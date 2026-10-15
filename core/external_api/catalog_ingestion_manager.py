"""
core/external_api/catalog_ingestion_manager.py
================================================
NEMO Phase 22G -- Additional Catalog Sources: Multi-Source Ingestion Manager

Orchestrates catalog discovery across multiple sources (public-apis, local files,
manual registry, etc.) with deterministic deduplication and provenance tracking.

Deduplication Invariants:
  - Same catalog_id = same API
  - Conflict resolution: higher lifecycle_state wins
  - Tie-breaking: first seen (existing) wins
  - Provenance merging: aggregates SourceProvenanceRecords from all sources
  - Content change tracking: content_changed=True if content hashes differ
  - Thread-safe operations via threading.Lock()
  - Atomic, corrupt-safe JSON persistence for provenance history
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.external_api.models import ApiCatalogRecord, CatalogLifecycleState
from core.external_api.registry import ApiCatalogRegistry
from core.external_api.source_base import (
    BaseCatalogSource,
    CatalogIngestionResult,
    SourceProvenanceRecord,
)

log = logging.getLogger("orbit.external_api.catalog_ingestion_manager")

_PROVENANCE_VERSION = "22g"
_DEFAULT_PROVENANCE_FILENAME = "catalog_provenance.json"

_LIFECYCLE_RANK: Dict[str, int] = {
    "unknown": 0,
    "discovered": 1,
    "parsed": 2,
    "contract_validated": 3,
    "capability_resolved": 4,
    "eligible": 5,
    "authorized": 6,
    "executed": 7,
    "verified": 8,
    "reliable": 9,
}


@dataclass
class ProvenanceMergeRecord:
    """
    Tracks provenance aggregation and source conflict resolution for an API.
    """

    catalog_id: str
    source_provenance: List[SourceProvenanceRecord]
    selected_source_id: str
    selection_reason: str
    content_changed: bool
    merged_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "catalog_id": self.catalog_id,
            "source_provenance": [p.to_dict() for p in self.source_provenance],
            "selected_source_id": self.selected_source_id,
            "selection_reason": self.selection_reason,
            "content_changed": self.content_changed,
            "merged_at": self.merged_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ProvenanceMergeRecord:
        prov = [
            SourceProvenanceRecord.from_dict(p)
            for p in d.get("source_provenance", [])
        ]
        return cls(
            catalog_id=str(d.get("catalog_id", "")),
            source_provenance=prov,
            selected_source_id=str(d.get("selected_source_id", "")),
            selection_reason=str(d.get("selection_reason", "")),
            content_changed=bool(d.get("content_changed", False)),
            merged_at=float(d.get("merged_at", 0.0)),
        )


@dataclass
class MultiSourceIngestionResult:
    """
    Combined result of multi-source catalog ingestion.
    """

    started_at: float
    completed_at: float
    source_results: List[CatalogIngestionResult]
    total_discovered: int
    total_accepted: int
    total_deduplicated: int
    total_registered: int
    provenance_merges: List[ProvenanceMergeRecord]
    errors: List[str] = field(default_factory=list)

    @property
    def elapsed_ms(self) -> float:
        return max(0.0, (self.completed_at - self.started_at) * 1000.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "elapsed_ms": self.elapsed_ms,
            "source_results": [r.to_dict() for r in self.source_results],
            "total_discovered": self.total_discovered,
            "total_accepted": self.total_accepted,
            "total_deduplicated": self.total_deduplicated,
            "total_registered": self.total_registered,
            "provenance_merges": [m.to_dict() for m in self.provenance_merges],
            "errors": list(self.errors),
        }


class CatalogIngestionManager:
    """
    Multi-source orchestrator with deduplication and provenance tracking.
    """

    def __init__(
        self,
        catalog_registry: ApiCatalogRegistry,
        sources: Optional[List[BaseCatalogSource]] = None,
        provenance_store_path: Optional[Path] = None,
    ) -> None:
        self.catalog_registry = catalog_registry
        self._sources: List[BaseCatalogSource] = list(sources or [])

        if provenance_store_path is None:
            project_root = Path(__file__).resolve().parent.parent.parent
            data_dir = project_root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            self.provenance_store_path = data_dir / _DEFAULT_PROVENANCE_FILENAME
        else:
            self.provenance_store_path = Path(provenance_store_path)

        self._lock = threading.Lock()
        self._provenance_store: Dict[str, ProvenanceMergeRecord] = self._load_provenance()

    # -------------------------------------------------------------------------
    # Source Management
    # -------------------------------------------------------------------------

    def add_source(self, source: BaseCatalogSource) -> None:
        """Add a catalog source adapter."""
        with self._lock:
            # Avoid duplicate source IDs
            self._sources = [s for s in self._sources if s.source_id != source.source_id]
            self._sources.append(source)
        log.info("[INGESTION_MGR] Added source %r (type=%s)", source.source_id, source.source_type)

    def remove_source(self, source_id: str) -> None:
        """Remove a catalog source by source_id."""
        with self._lock:
            self._sources = [s for s in self._sources if s.source_id != source_id]
        log.info("[INGESTION_MGR] Removed source %r", source_id)

    def list_sources(self) -> List[BaseCatalogSource]:
        """Return all registered catalog source adapters."""
        with self._lock:
            return list(self._sources)

    # -------------------------------------------------------------------------
    # Ingestion Pipeline
    # -------------------------------------------------------------------------

    def run_ingestion(self) -> MultiSourceIngestionResult:
        """
        Run discovery across all configured sources, deduplicate, merge provenance,
        and register final records with ApiCatalogRegistry.
        Never raises.
        """
        started_at = time.time()
        source_results: List[CatalogIngestionResult] = []
        errors: List[str] = []

        total_discovered = 0
        total_accepted = 0
        total_deduplicated = 0

        merged_records: Dict[str, ApiCatalogRecord] = {}
        active_provenance_merges: Dict[str, ProvenanceMergeRecord] = {}

        with self._lock:
            sources_to_run = list(self._sources)

        for source in sources_to_run:
            try:
                res = source.discover()
                source_results.append(res)
                total_discovered += res.records_discovered
                errors.extend(res.errors)

                source_records = source.get_records()

                # Index source provenance by uri/hash for fast association
                prov_records_list = list(res.provenance_records)

                for idx, record in enumerate(source_records):
                    total_accepted += 1
                    cid = record.catalog_id

                    # Find corresponding provenance record
                    prov: Optional[SourceProvenanceRecord] = None
                    if idx < len(prov_records_list):
                        prov = prov_records_list[idx]
                    else:
                        prov = SourceProvenanceRecord(
                            source_id=source.source_id,
                            source_type=source.source_type,
                            discovered_at=time.time(),
                            source_uri=record.contract_url or record.base_url or "unknown",
                            content_hash=record.provenance.get("content_hash"),
                        )

                    if cid in merged_records:
                        total_deduplicated += 1
                        existing_rec = merged_records[cid]
                        existing_prov_record = active_provenance_merges[cid]

                        winner, merge_record = self._resolve_conflict(
                            existing_record=existing_rec,
                            new_record=record,
                            existing_provenance=existing_prov_record.source_provenance,
                            new_provenance=[prov],
                        )
                        merged_records[cid] = winner
                        active_provenance_merges[cid] = merge_record
                    else:
                        merged_records[cid] = record
                        # Initialize provenance on record
                        record.provenance["sources"] = [source.source_id]
                        record.provenance["source_provenance"] = [prov.to_dict()]
                        record.provenance["source_count"] = 1

                        active_provenance_merges[cid] = ProvenanceMergeRecord(
                            catalog_id=cid,
                            source_provenance=[prov],
                            selected_source_id=source.source_id,
                            selection_reason="Initial registration from source",
                            content_changed=False,
                            merged_at=time.time(),
                        )

            except Exception as exc:
                err = f"Failed running source {source.source_id}: {type(exc).__name__}: {exc}"
                log.warning("[INGESTION_MGR] %s", err)
                errors.append(err)

        # Register merged records into ApiCatalogRegistry
        for rec in merged_records.values():
            try:
                self.catalog_registry.register(rec)
            except Exception as exc:
                log.warning("[INGESTION_MGR] Failed registering %s: %s", rec.catalog_id, exc)

        total_registered = len(merged_records)

        # Update and persist provenance
        with self._lock:
            self._provenance_store.update(active_provenance_merges)
            self._save_provenance(self._provenance_store)

        completed_at = time.time()
        return MultiSourceIngestionResult(
            started_at=started_at,
            completed_at=completed_at,
            source_results=source_results,
            total_discovered=total_discovered,
            total_accepted=total_accepted,
            total_deduplicated=total_deduplicated,
            total_registered=total_registered,
            provenance_merges=list(active_provenance_merges.values()),
            errors=errors,
        )

    # -------------------------------------------------------------------------
    # Conflict Resolution & Deduplication
    # -------------------------------------------------------------------------

    def _resolve_conflict(
        self,
        existing_record: ApiCatalogRecord,
        new_record: ApiCatalogRecord,
        existing_provenance: List[SourceProvenanceRecord],
        new_provenance: List[SourceProvenanceRecord],
    ) -> Tuple[ApiCatalogRecord, ProvenanceMergeRecord]:
        """
        Resolve conflict between two records having the same catalog_id.

        Rules:
          - Higher lifecycle_state wins
          - If lifecycle_state tied, existing (first seen) record wins
          - Aggregate all provenance records
          - Detect whether content_hash changed
        """
        merged_provenance = list(existing_provenance) + list(new_provenance)

        # Determine ranks
        ex_state = getattr(existing_record.lifecycle_state, "value", str(existing_record.lifecycle_state))
        new_state = getattr(new_record.lifecycle_state, "value", str(new_record.lifecycle_state))

        ex_rank = _LIFECYCLE_RANK.get(ex_state, 0)
        new_rank = _LIFECYCLE_RANK.get(new_state, 0)

        # Content change check
        ex_hash = existing_record.provenance.get("content_hash")
        new_hash = new_record.provenance.get("content_hash")
        content_changed = False
        if ex_hash and new_hash and ex_hash != new_hash:
            content_changed = True

        if new_rank > ex_rank:
            winner = new_record
            selected_source_id = new_provenance[0].source_id if new_provenance else "unknown"
            selection_reason = f"Higher lifecycle state ({new_state} > {ex_state})"
        else:
            winner = existing_record
            selected_source_id = existing_provenance[0].source_id if existing_provenance else "unknown"
            if new_rank == ex_rank:
                selection_reason = "Tie: existing record preserved (first seen)"
            else:
                selection_reason = f"Higher lifecycle state ({ex_state} > {new_state})"

        # Update winner provenance metadata
        all_source_ids = list(dict.fromkeys(
            p.source_id for p in merged_provenance if hasattr(p, "source_id") and p.source_id
        ))
        winner.provenance["sources"] = all_source_ids
        winner.provenance["source_provenance"] = [p.to_dict() for p in merged_provenance]
        winner.provenance["source_count"] = len(all_source_ids)

        merge_record = ProvenanceMergeRecord(
            catalog_id=winner.catalog_id,
            source_provenance=merged_provenance,
            selected_source_id=selected_source_id,
            selection_reason=selection_reason,
            content_changed=content_changed,
            merged_at=time.time(),
        )

        return winner, merge_record

    # -------------------------------------------------------------------------
    # Provenance Persistence
    # -------------------------------------------------------------------------

    def get_provenance(self, catalog_id: str) -> Optional[ProvenanceMergeRecord]:
        """Return the provenance merge record for an API if it exists."""
        with self._lock:
            return self._provenance_store.get(catalog_id)

    def _load_provenance(self) -> Dict[str, ProvenanceMergeRecord]:
        """Load provenance store from JSON disk file. Discards corrupt files safely."""
        if not self.provenance_store_path.exists():
            return {}

        try:
            raw = self.provenance_store_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:
            log.warning("[INGESTION_MGR] Cannot read provenance store %s: %s", self.provenance_store_path, exc)
            return {}

        if not isinstance(data, dict):
            return {}

        if data.get("version") != _PROVENANCE_VERSION:
            log.warning(
                "[INGESTION_MGR] Provenance version mismatch (expected %s, got %s)",
                _PROVENANCE_VERSION,
                data.get("version"),
            )
            return {}

        raw_records = data.get("records", [])
        if not isinstance(raw_records, list):
            return {}

        result: Dict[str, ProvenanceMergeRecord] = {}
        for item in raw_records:
            if not isinstance(item, dict):
                continue
            try:
                rec = ProvenanceMergeRecord.from_dict(item)
                result[rec.catalog_id] = rec
            except Exception as exc:
                log.debug("[INGESTION_MGR] Skipping corrupt provenance item: %s", exc)

        return result

    def _save_provenance(self, records: Dict[str, ProvenanceMergeRecord]) -> None:
        """Save provenance store atomically via temp file rename."""
        self.provenance_store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.provenance_store_path.with_suffix(f".tmp_{uuid.uuid4().hex[:8]}")

        payload = {
            "version": _PROVENANCE_VERSION,
            "saved_at": time.time(),
            "records": [r.to_dict() for r in records.values()],
        }

        try:
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp_path.replace(self.provenance_store_path)
        except Exception as exc:
            log.warning("[INGESTION_MGR] Failed saving provenance to %s: %s", self.provenance_store_path, exc)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
