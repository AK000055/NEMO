"""
core/application_discovery/registry.py
=========================================
NEMO Phase 19B -- Application Discovery: Dynamic Application Registry

The DynamicAppRegistry is the authoritative store for all automatically
discovered applications on this Windows machine.

It answers:
  - What apps are currently installed?
  - Is a specific app available (launch mechanism verified)?
  - Has an app been uninstalled since last scan?
  - What is the best launch target for "Spotify"?

API:
  register(record)            — Add or update a record
  update(id, **fields)        — Partial update
  unregister(id)              — Remove a record
  get(id)                     — Exact lookup by id
  find_by_name(name)          — Fuzzy name search → best record or None
  find_by_alias(alias)        — Alias lookup
  find_by_executable(exe)     — Lookup by executable name or path
  find_by_app_id(uwp_id)      — Lookup by AppUserModelId
  all()                       — All registered records
  available()                 — Only AVAILABLE records
  refresh(sources)            — Full re-scan + dedup + health check
  mark_unavailable(id)        — Mark stale
  verify(id)                  — Spot-check a single record's availability
  search(query)               — Unified fuzzy search

Design:
  - In-memory store + JSON persistence (via DiscoveryCache).
  - All mutations are immediately persisted.
  - Thread-safe reads; writes protected by threading.Lock.
  - Never executes applications — DATA only.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from core.application_discovery.cache import DiscoveryCache
from core.application_discovery.health import HealthChecker
from core.application_discovery.models import (
    ApplicationRecord,
    AvailabilityState,
    DiscoverySource,
)
from core.application_discovery.normalizer import (
    identity_key,
    make_app_id,
    merge_records,
    normalize_name,
    normalize_path,
    records_are_duplicate,
)

log = logging.getLogger("orbit.application_discovery.registry")


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


# Source priority for deduplication (higher = preferred)
_SOURCE_PRIORITY: Dict[str, int] = {
    "win_registry":  90,
    "path_exe":      80,
    "fixed_system":  85,
    "uwp_store":     70,
    "start_menu":    50,
    "nemo_builtin":  60,
    "manual":       100,
    "unknown":        0,
}


class DynamicAppRegistry:
    """
    Registry of all dynamically discovered applications on this Windows machine.

    Key invariants:
      - Each application has exactly ONE record (deduplicated).
      - Records have availability states (AVAILABLE/UNAVAILABLE/UNKNOWN).
      - Thread-safe for concurrent reads; writes are serialized.
      - Never executes anything — only stores and looks up data.
    """

    def __init__(
        self,
        cache: Optional[DiscoveryCache] = None,
        health_checker: Optional[HealthChecker] = None,
    ) -> None:
        self._records: Dict[str, ApplicationRecord] = {}   # id → record
        self._alias_index: Dict[str, str] = {}             # alias → record.id
        self._lock = threading.Lock()
        self._cache = cache or DiscoveryCache()
        self._health = health_checker or HealthChecker()

    # -------------------------------------------------------------------------
    # Initialization
    # -------------------------------------------------------------------------

    def load_from_cache(self) -> int:
        """
        Load records from the disk cache without running any scan.
        Returns number of records loaded.
        """
        records = self._cache.load()
        with self._lock:
            for rec in records:
                self._add_record(rec)
        log.info("[DYNREG] Loaded %d records from cache", len(records))
        return len(records)

    # -------------------------------------------------------------------------
    # Write API
    # -------------------------------------------------------------------------

    def register(self, record: ApplicationRecord) -> str:
        """
        Add or update a record.

        If a duplicate exists (same identity_key), merges using source priority.
        Returns the canonical record.id that was stored.
        """
        with self._lock:
            existing_id = self._find_duplicate_id(record)
            if existing_id:
                existing = self._records[existing_id]
                merged = self._merge_by_priority(existing, record)
                self._add_record(merged)
                log.debug("[DYNREG] Merged %s into %s", record.id, existing_id)
                return merged.id
            else:
                self._add_record(record)
                log.debug("[DYNREG] Registered: %s (%s)", record.id, record.name)
                return record.id

    def update(self, record_id: str, **fields) -> bool:
        """Partial update of a record's fields. Returns True if found."""
        import dataclasses
        with self._lock:
            if record_id not in self._records:
                return False
            rec = self._records[record_id]
            updated = dataclasses.replace(rec, **fields)
            self._add_record(updated)
            return True

    def unregister(self, record_id: str) -> bool:
        """Remove a record entirely. Returns True if it existed."""
        with self._lock:
            if record_id not in self._records:
                return False
            rec = self._records.pop(record_id)
            # Remove from alias index
            for alias, aid in list(self._alias_index.items()):
                if aid == record_id:
                    del self._alias_index[alias]
            log.info("[DYNREG] Unregistered: %s (%s)", record_id, rec.name)
        self._persist()
        return True

    def mark_unavailable(self, record_id: str, reason: str = "") -> bool:
        """Mark a record as UNAVAILABLE without removing it."""
        import dataclasses
        with self._lock:
            if record_id not in self._records:
                return False
            rec = self._records[record_id]
            updated = dataclasses.replace(
                rec,
                availability=AvailabilityState.UNAVAILABLE,
                last_verified=time.time(),
                metadata={**rec.metadata, "unavailable_reason": reason},
            )
            self._add_record(updated)
            log.info("[DYNREG] Marked unavailable: %s (%s)", record_id, reason)
        self._persist()
        return True

    def mark_available(self, record_id: str) -> bool:
        """Mark a record as AVAILABLE."""
        import dataclasses
        with self._lock:
            if record_id not in self._records:
                return False
            rec = self._records[record_id]
            updated = dataclasses.replace(
                rec,
                availability=AvailabilityState.AVAILABLE,
                last_verified=time.time(),
            )
            self._add_record(updated)
        self._persist()
        return True

    # -------------------------------------------------------------------------
    # Read API
    # -------------------------------------------------------------------------

    def get(self, record_id: str) -> Optional[ApplicationRecord]:
        """Exact lookup by record.id."""
        return self._records.get(record_id)

    def find_by_name(
        self,
        name: str,
        threshold: float = 0.55,
        available_only: bool = False,
    ) -> Optional[ApplicationRecord]:
        """
        Fuzzy name search. Returns best matching record or None.

        Search order:
          1. Exact id match
          2. Alias exact match
          3. Normalized name exact match
          4. Substring containment
          5. SequenceMatcher fuzzy (>= threshold)
        """
        if not name:
            return None
        query = normalize_name(name)
        records = self._records

        # Filter by availability if requested
        candidates = {
            rid: rec for rid, rec in records.items()
            if not available_only or rec.is_available()
        }

        # 1. Exact id match
        if query in candidates:
            return candidates[query]

        # 2. Alias exact match
        alias_id = self._alias_index.get(query)
        if alias_id and alias_id in candidates:
            return candidates[alias_id]

        # 3. Normalized name exact match
        for rec in candidates.values():
            if rec.normalized_name == query:
                return rec

        # 4. Substring containment — only if query is a meaningful fraction of the name
        #    Prevents "steam" matching "vpn unlimited steam" or "anydesk" matching "node.js"
        for rec in candidates.values():
            all_names = [rec.normalized_name] + [normalize_name(a) for a in rec.aliases]
            for n in all_names:
                if not n:
                    continue
                # Query contained in name: only accept if query >= 40% of name length
                if query in n and len(query) >= max(3, len(n) * 0.4):
                    return rec
                # Name contained in query: only if name >= 40% of query length
                if n in query and len(n) >= max(3, len(query) * 0.4):
                    return rec

        # 5. Fuzzy
        best_rec: Optional[ApplicationRecord] = None
        best_score = 0.0
        for rec in candidates.values():
            all_names = [rec.normalized_name] + [normalize_name(a) for a in rec.aliases]
            score = max(_similarity(query, n) for n in all_names if n)
            if score > best_score:
                best_score = score
                best_rec = rec

        if best_rec and best_score >= threshold:
            return best_rec
        return None


    def find_by_alias(self, alias: str) -> Optional[ApplicationRecord]:
        """Return record for an exact alias match."""
        norm = normalize_name(alias)
        record_id = self._alias_index.get(norm)
        if record_id:
            return self._records.get(record_id)
        return None

    def find_by_executable(self, exe: str) -> Optional[ApplicationRecord]:
        """Find record by executable name or full path."""
        if not exe:
            return None
        exe_lower = exe.lower().strip()
        exe_norm = normalize_path(exe_lower)
        for rec in self._records.values():
            if rec.executable.lower() == exe_lower:
                return rec
            if normalize_path(rec.executable_path) == exe_norm:
                return rec
        return None

    def find_by_app_id(self, uwp_id: str) -> Optional[ApplicationRecord]:
        """Find record by AppUserModelId (UWP)."""
        if not uwp_id:
            return None
        uwp_lower = uwp_id.lower()
        for rec in self._records.values():
            if rec.app_user_model_id.lower() == uwp_lower:
                return rec
        return None

    def search(
        self,
        query: str,
        threshold: float = 0.5,
        limit: int = 10,
    ) -> List[ApplicationRecord]:
        """
        Unified fuzzy search over all records.
        Returns up to `limit` results sorted by score descending.
        """
        if not query:
            return []
        q = normalize_name(query)
        scored: list = []
        for rec in self._records.values():
            all_names = [rec.normalized_name, rec.id] + [normalize_name(a) for a in rec.aliases]
            score = max((_similarity(q, n) for n in all_names if n), default=0.0)
            if score >= threshold:
                scored.append((score, rec))
        scored.sort(key=lambda x: -x[0])
        return [rec for _, rec in scored[:limit]]

    def all(self) -> List[ApplicationRecord]:
        """Return all records sorted by normalized_name."""
        return sorted(self._records.values(), key=lambda r: r.normalized_name)

    def available(self) -> List[ApplicationRecord]:
        """Return only AVAILABLE records."""
        return [r for r in self.all() if r.is_available()]

    def unavailable(self) -> List[ApplicationRecord]:
        """Return only UNAVAILABLE records."""
        return [r for r in self.all()
                if r.availability == AvailabilityState.UNAVAILABLE]

    def unknown(self) -> List[ApplicationRecord]:
        """Return records not yet verified."""
        return [r for r in self.all()
                if r.availability == AvailabilityState.UNKNOWN]

    # -------------------------------------------------------------------------
    # Sync from scan results
    # -------------------------------------------------------------------------

    def merge_scan_results(self, records: List[ApplicationRecord]) -> dict:
        """
        Merge a list of freshly discovered records into the registry.

        Returns:
          - added: int — records that are genuinely new
          - updated: int — records that enriched existing entries
          - unchanged: int — records with no change
        """
        added = updated = unchanged = 0
        for rec in records:
            existing_id = self._find_duplicate_id(rec)
            if existing_id:
                old = self._records[existing_id]
                merged = self._merge_by_priority(old, rec)
                if merged != old:
                    self._add_record(merged)
                    updated += 1
                else:
                    unchanged += 1
            else:
                self._add_record(rec)
                added += 1

        log.info("[DYNREG] Merge: +%d new, ~%d updated, =%d unchanged", added, updated, unchanged)
        return {"added": added, "updated": updated, "unchanged": unchanged}

    def detect_removals(self, fresh_records: List[ApplicationRecord]) -> List[str]:
        """
        Compare current registry against a fresh scan to find removed apps.

        Returns list of record IDs that appear to have been uninstalled.
        Only marks UNAVAILABLE — does not remove from registry.
        """
        # Build set of identity_keys from fresh scan
        fresh_keys = {identity_key(r) for r in fresh_records}

        removed_ids: List[str] = []
        for rec in self.all():
            if rec.source in (
                DiscoverySource.NEMO_BUILTIN, DiscoverySource.MANUAL
            ):
                continue  # never auto-remove manually-added records
            ikey = identity_key(rec)
            if ikey not in fresh_keys:
                self.mark_unavailable(rec.id, reason="not found in latest scan")
                removed_ids.append(rec.id)

        if removed_ids:
            log.info("[DYNREG] Marked %d records unavailable after scan", len(removed_ids))
        return removed_ids

    # -------------------------------------------------------------------------
    # Health verification
    # -------------------------------------------------------------------------

    def verify(self, record_id: str) -> Optional[AvailabilityState]:
        """Spot-verify a single record. Returns new state or None if not found."""
        rec = self._records.get(record_id)
        if rec is None:
            return None
        updated = self._health.verify_and_update(rec)
        with self._lock:
            self._add_record(updated)
        self._persist()
        return updated.availability

    def verify_all_stale(self) -> Dict[str, AvailabilityState]:
        """Verify all records with stale/unknown availability. Persists results."""
        import dataclasses
        results = self._health.verify_all(list(self._records.values()), only_stale=True)
        with self._lock:
            for record_id, state in results.items():
                if record_id in self._records:
                    rec = self._records[record_id]
                    self._add_record(dataclasses.replace(
                        rec,
                        availability=state,
                        last_verified=time.time(),
                    ))
        self._persist()
        return results

    # -------------------------------------------------------------------------
    # Persistence
    # -------------------------------------------------------------------------

    def save(self) -> bool:
        """Persist current records to disk."""
        return self._persist()

    # -------------------------------------------------------------------------
    # Introspection
    # -------------------------------------------------------------------------

    def stats(self) -> dict:
        counts = {s.value: 0 for s in AvailabilityState}
        for rec in self._records.values():
            counts[rec.availability.value] += 1
        return {
            "total": len(self._records),
            "available": counts["available"],
            "unavailable": counts["unavailable"],
            "unknown": counts["unknown"],
            "aliases": len(self._alias_index),
        }

    def __len__(self) -> int:
        return len(self._records)

    def __contains__(self, record_id: str) -> bool:
        return record_id in self._records

    def __iter__(self) -> Iterator[ApplicationRecord]:
        return iter(self._records.values())

    def __repr__(self) -> str:
        return (
            f"<DynamicAppRegistry records={len(self._records)} "
            f"available={sum(1 for r in self._records.values() if r.is_available())}>"
        )

    # -------------------------------------------------------------------------
    # Internal helpers
    # -------------------------------------------------------------------------

    def _add_record(self, record: ApplicationRecord) -> None:
        """Store record and update alias index. Assumes lock held."""
        self._records[record.id] = record
        # Always index the normalized_name
        self._alias_index[record.normalized_name] = record.id
        # Index all aliases
        for alias in record.aliases:
            norm_alias = normalize_name(alias)
            if norm_alias:
                self._alias_index[norm_alias] = record.id
        # Also index the raw id
        self._alias_index[record.id] = record.id

    def _find_duplicate_id(self, record: ApplicationRecord) -> Optional[str]:
        """Return the id of an existing record that is a duplicate of `record`, or None."""
        ikey = identity_key(record)
        # Check identity key against all existing
        for rid, existing in self._records.items():
            if records_are_duplicate(existing, record):
                return rid
        # Check alias overlap
        norm = record.normalized_name
        if norm in self._alias_index:
            existing_id = self._alias_index[norm]
            if existing_id in self._records:
                return existing_id
        return None

    def _merge_by_priority(
        self,
        existing: ApplicationRecord,
        incoming: ApplicationRecord,
    ) -> ApplicationRecord:
        """
        Merge incoming into existing, respecting source priority.
        Higher-priority source data wins.
        """
        existing_priority = _SOURCE_PRIORITY.get(existing.source.value, 0)
        incoming_priority = _SOURCE_PRIORITY.get(incoming.source.value, 0)

        if incoming_priority > existing_priority:
            # Incoming wins — merge existing's missing fields into incoming
            return merge_records(incoming, existing)
        else:
            # Existing wins — merge incoming's missing fields into existing
            return merge_records(existing, incoming)

    def _persist(self) -> bool:
        """Write current in-memory records to disk cache."""
        try:
            return self._cache.save(list(self._records.values()))
        except Exception as exc:
            log.warning("[DYNREG] Persist failed: %s", exc)
            return False
