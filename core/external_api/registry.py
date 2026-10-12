"""
core/external_api/registry.py
================================
NEMO Phase 22A -- External API Catalog: Dynamic API Registry

The ApiCatalogRegistry is the authoritative in-memory store for all
normalized API catalog records.

It answers:
  - What external APIs are in the catalog?
  - Which APIs match a keyword or fuzzy query?
  - What is the lifecycle state of a given API?
  - Which APIs have HTTPS / auth metadata?

API:
  load(records)          — Bulk-load from ingestion pipeline
  register(record)       — Add or update a single record
  get(catalog_id)        — Exact lookup by catalog_id
  find_by_name(name)     — Keyword + fuzzy name search
  search(query, limit)   — Ranked multi-field search
  all()                  — All records sorted by normalized_name
  by_category(cat)       — Records matching a category
  stats()                — Coverage metrics

Design:
  - In-memory store + JSON persistence (via ApiCatalogCache).
  - Thread-safe reads; writes protected by threading.Lock.
  - Search uses difflib.SequenceMatcher (stdlib) — consistent with the
    existing DynamicAppRegistry pattern.  No LLM, no network.
  - Ranking is TRANSPARENT and DETERMINISTIC: score is the max
    SequenceMatcher ratio across name, category, description tokens.
  - A catalog match is a CANDIDATE, not proof an API is executable or
    contract-validated.

Security invariants:
  - Never executes APIs.
  - Never makes network requests.
  - Never advances lifecycle states beyond PARSED.
  - Catalog presence does NOT imply authorization or capability.
"""

from __future__ import annotations

import logging
import re
import threading
from difflib import SequenceMatcher
from typing import Dict, Iterator, List, Optional

from core.external_api.models import (
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
)
from core.external_api.normalizer import (
    catalog_identity_key,
    normalize_api_name,
    normalize_category,
    records_are_duplicate,
)

log = logging.getLogger("orbit.external_api.registry")


# ---------------------------------------------------------------------------
# Source priority for deduplication (higher = preferred)
# ---------------------------------------------------------------------------

_SOURCE_PRIORITY: Dict[str, int] = {
    "public-apis": 80,
    "local_file":  90,
    "unknown":      0,
}


def _sim(a: str, b: str) -> float:
    """Normalized SequenceMatcher similarity ratio."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


# ---------------------------------------------------------------------------
# ApiCatalogRegistry
# ---------------------------------------------------------------------------


class ApiCatalogRegistry:
    """
    Registry of all normalized API catalog records.

    Key invariants:
      - Each API has exactly ONE record (deduplicated by identity key).
      - Records are in lifecycle state DISCOVERED or PARSED (Phase 22A max).
      - Thread-safe for concurrent reads; writes are serialized.
      - Never executes anything — stores and looks up data only.
      - Catalog presence is a CANDIDATE signal, not execution authorization.
    """

    def __init__(self) -> None:
        self._records: Dict[str, ApiCatalogRecord] = {}  # catalog_id → record
        self._key_index: Dict[str, str] = {}             # identity_key → catalog_id
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Bulk load
    # ------------------------------------------------------------------

    def load(self, records: List[ApiCatalogRecord]) -> int:
        """
        Bulk-load records from the ingestion pipeline.

        Replaces the current in-memory content.
        Returns the count of records loaded.
        """
        with self._lock:
            self._records.clear()
            self._key_index.clear()
            for rec in records:
                self._add_record(rec)
        log.info("[API_REG] Loaded %d catalog records", len(self._records))
        return len(self._records)

    # ------------------------------------------------------------------
    # Write API
    # ------------------------------------------------------------------

    def register(self, record: ApiCatalogRecord) -> str:
        """
        Add or update a single record.

        If a duplicate exists (same identity key), keeps the higher-priority
        source record.  Returns the canonical catalog_id that was stored.
        """
        with self._lock:
            existing_id = self._find_duplicate_id(record)
            if existing_id:
                existing = self._records[existing_id]
                kept = self._prefer_by_priority(existing, record)
                self._add_record(kept)
                log.debug(
                    "[API_REG] Dedup: %r merged into %r (kept %r)",
                    record.catalog_id,
                    existing_id,
                    kept.catalog_id,
                )
                return kept.catalog_id
            else:
                self._add_record(record)
                log.debug("[API_REG] Registered: %r (%r)", record.catalog_id, record.name)
                return record.catalog_id

    def unregister(self, catalog_id: str) -> bool:
        """Remove a record by catalog_id. Returns True if it existed."""
        with self._lock:
            if catalog_id not in self._records:
                return False
            rec = self._records.pop(catalog_id)
            # Remove all identity-key index entries pointing to this id
            for ikey, cid in list(self._key_index.items()):
                if cid == catalog_id:
                    del self._key_index[ikey]
            log.debug("[API_REG] Unregistered: %r (%r)", catalog_id, rec.name)
        return True

    # ------------------------------------------------------------------
    # Read API — exact lookups
    # ------------------------------------------------------------------

    def get(self, catalog_id: str) -> Optional[ApiCatalogRecord]:
        """Exact lookup by catalog_id. O(1)."""
        return self._records.get(catalog_id)

    def get_by_key(self, identity_key: str) -> Optional[ApiCatalogRecord]:
        """Lookup by identity key (name#category). O(1)."""
        cid = self._key_index.get(identity_key)
        if cid:
            return self._records.get(cid)
        return None

    def all(self) -> List[ApiCatalogRecord]:
        """Return all records sorted by normalized_name."""
        return sorted(self._records.values(), key=lambda r: r.normalized_name)

    def by_category(self, category: str) -> List[ApiCatalogRecord]:
        """
        Return all records whose normalized_category matches.

        Matching: exact normalized match OR substring containment.
        """
        if not category:
            return []
        norm_q = normalize_category(category)
        result = []
        for rec in self._records.values():
            nc = rec.normalized_category
            if nc == norm_q or norm_q in nc or nc in norm_q:
                result.append(rec)
        return sorted(result, key=lambda r: r.normalized_name)

    # ------------------------------------------------------------------
    # Read API — search
    # ------------------------------------------------------------------

    def find_by_name(
        self,
        name: str,
        threshold: float = 0.50,
    ) -> Optional[ApiCatalogRecord]:
        """
        Keyword + fuzzy name search.  Returns the best matching record
        or None if no record reaches the threshold.

        Search priority:
          1. Exact catalog_id match
          2. Exact normalized_name match
          3. Substring containment (query in name, min 40% coverage)
          4. SequenceMatcher fuzzy (>= threshold)

        A match is a CANDIDATE — it does not prove the API is
        executable, authorized, or contract-validated.
        """
        if not name:
            return None
        query = normalize_api_name(name)

        # 1. Exact catalog_id
        if query in self._records:
            return self._records[query]
        # Slugified form
        slug = re.sub(r"[^a-z0-9]+", "_", query).strip("_")
        if slug in self._records:
            return self._records[slug]

        # 2. Exact normalized_name
        for rec in self._records.values():
            if rec.normalized_name == query:
                return rec

        # 3. Substring containment
        for rec in self._records.values():
            n = rec.normalized_name
            if not n:
                continue
            if query in n and len(query) >= max(3, len(n) * 0.4):
                return rec
            if n in query and len(n) >= max(3, len(query) * 0.4):
                return rec

        # 4. Fuzzy
        best_rec: Optional[ApiCatalogRecord] = None
        best_score = 0.0
        for rec in self._records.values():
            score = _sim(query, rec.normalized_name)
            if score > best_score:
                best_score = score
                best_rec = rec

        if best_rec and best_score >= threshold:
            return best_rec
        return None

    def search(
        self,
        query: str,
        limit: int = 10,
        threshold: float = 0.40,
        category_filter: Optional[str] = None,
    ) -> List[ApiCatalogRecord]:
        """
        Ranked multi-field fuzzy search across name, category, and
        description.

        Returns up to `limit` results sorted by descending relevance score.
        Score is transparent: max SequenceMatcher ratio across fields.

        Parameters
        ----------
        query : str
            Free-text search query.
        limit : int
            Maximum number of results to return.
        threshold : float
            Minimum score to include a record (0.0–1.0).
        category_filter : str | None
            Optional category to restrict results to.

        CANDIDATE DISCLAIMER:
          Results are catalog candidates. They are NOT contract-validated,
          NOT authorized, and NOT executable.
        """
        if not query:
            return []

        q = normalize_api_name(query)

        # Build keyword tokens for multi-token scoring
        tokens = [t for t in re.split(r"[\s_\-]+", q) if len(t) >= 2]

        scored: list = []
        for rec in self._records.values():
            # Optional category filter
            if category_filter:
                norm_cf = normalize_category(category_filter)
                if norm_cf and norm_cf not in rec.normalized_category:
                    continue

            # Score against name (primary), category, description tokens
            name_score = max(
                _sim(q, rec.normalized_name),
                *[_sim(tok, rec.normalized_name) for tok in tokens],
            )
            cat_score = _sim(q, rec.normalized_category) * 0.6
            # Description: score against first 50 normalized chars only
            desc_tokens = normalize_api_name(rec.description)[:50]
            desc_score  = _sim(q, desc_tokens) * 0.4

            score = max(name_score, cat_score, desc_score)
            if score >= threshold:
                scored.append((score, rec))

        # Sort by score DESC, then name ASC for deterministic tie-breaking
        scored.sort(key=lambda x: (-x[0], x[1].normalized_name))
        return [rec for _, rec in scored[:limit]]

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def stats(self) -> dict:
        """
        Return coverage metrics.

        Counts are CATALOG metrics only — not contract or execution metrics.
        """
        total = len(self._records)
        with_doc    = sum(1 for r in self._records.values() if r.documentation_url)
        with_base   = sum(1 for r in self._records.values() if r.base_url)
        with_auth   = sum(
            1 for r in self._records.values()
            if r.auth_scheme not in (
                r.auth_scheme.__class__.NONE,
                r.auth_scheme.__class__.UNKNOWN,
            )
        )
        with_https  = sum(1 for r in self._records.values() if r.https.value == "yes")
        with_cors   = sum(1 for r in self._records.values() if r.cors.value == "yes")
        with_contract = sum(1 for r in self._records.values() if r.has_contract)
        categories  = sorted({r.category for r in self._records.values() if r.category})

        return {
            "total":                   total,
            "with_documentation_url":  with_doc,
            "missing_documentation_url": total - with_doc,
            "with_base_url":           with_base,
            "missing_base_url":        total - with_base,
            "with_auth_metadata":      with_auth,
            "with_https":              with_https,
            "with_cors":               with_cors,
            "with_contract":           with_contract,
            "requiring_future_contract": total - with_contract,
            "category_count":          len(categories),
            "categories":              categories,
        }

    def __len__(self) -> int:
        return len(self._records)

    def __contains__(self, catalog_id: str) -> bool:
        return catalog_id in self._records

    def __iter__(self) -> Iterator[ApiCatalogRecord]:
        return iter(self._records.values())

    def __repr__(self) -> str:
        return f"<ApiCatalogRegistry records={len(self._records)}>"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _add_record(self, record: ApiCatalogRecord) -> None:
        """Store record and update identity-key index. Assumes lock held."""
        self._records[record.catalog_id] = record
        ikey = catalog_identity_key(record)
        self._key_index[ikey] = record.catalog_id
        # Also index by normalized_name for fast lookup
        if record.normalized_name:
            self._key_index[record.normalized_name] = record.catalog_id

    def _find_duplicate_id(self, record: ApiCatalogRecord) -> Optional[str]:
        """Return existing catalog_id that is a duplicate, or None."""
        ikey = catalog_identity_key(record)
        if ikey in self._key_index:
            existing_cid = self._key_index[ikey]
            if existing_cid in self._records:
                return existing_cid
        # Secondary: documentation URL check
        if record.documentation_url:
            for cid, existing in self._records.items():
                if records_are_duplicate(existing, record):
                    return cid
        return None

    def _prefer_by_priority(
        self,
        existing: ApiCatalogRecord,
        incoming: ApiCatalogRecord,
    ) -> ApiCatalogRecord:
        """
        Return whichever record has higher source priority.
        On tie, existing wins (stability).
        """
        ep = _SOURCE_PRIORITY.get(existing.source_type.value, 0)
        ip = _SOURCE_PRIORITY.get(incoming.source_type.value, 0)
        return incoming if ip > ep else existing
