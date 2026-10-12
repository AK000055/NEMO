"""
core/external_api/cache.py
============================
NEMO Phase 22A -- External API Catalog: JSON Persistence Cache

Persists ApiCatalogRecord list to disk as versioned JSON.

Design:
  - Atomic write via tmp-file + rename (same pattern as DiscoveryCache).
  - Versioned envelope: {"version": "22a", "records": [...]}
  - Corrupt or version-incompatible cache is silently discarded and
    treated as empty — never crashes the catalog subsystem.
  - TTL-based freshness check is passive — never triggers automatic
    network refresh or re-ingestion.
  - No database dependency: plain JSON is sufficient for Phase 22A.

Security:
  - Cache contains catalog metadata only (no credentials, no secrets).
  - Deserialization uses ApiCatalogRecord.from_dict(), which enforces
    the lifecycle-state cap and enum safety.
  - Corrupt data is isolated — bad records do not corrupt the whole file.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

from core.external_api.models import ApiCatalogRecord

log = logging.getLogger("orbit.external_api.cache")

_CACHE_VERSION    = "22a"
_DEFAULT_FILENAME = "external_api_catalog_cache.json"
_DEFAULT_TTL_S    = 3600  # 1 hour — catalog data changes infrequently


class ApiCatalogCache:
    """
    JSON-backed persistence for ApiCatalogRecord list.

    Parameters
    ----------
    cache_path : Path | None
        Full path to the JSON cache file.  Defaults to
        <project_root>/data/external_api_catalog_cache.json.
    ttl_seconds : int
        How many seconds before the cache is considered stale.
        Default: 3600 (1 hour).
    """

    def __init__(
        self,
        cache_path: Optional[Path] = None,
        ttl_seconds: int = _DEFAULT_TTL_S,
    ) -> None:
        if cache_path is None:
            data_dir = Path(__file__).resolve().parent.parent.parent / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cache_path = data_dir / _DEFAULT_FILENAME

        self._path  = cache_path
        self._ttl   = ttl_seconds

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def load(self) -> List[ApiCatalogRecord]:
        """
        Load all records from disk.

        Returns an empty list if the file doesn't exist, is corrupt,
        or has an incompatible schema version.  Never raises.
        """
        if not self._path.exists():
            log.debug("[API_CACHE] No cache file at %s", self._path)
            return []

        try:
            raw_text = self._path.read_text(encoding="utf-8")
            envelope = json.loads(raw_text)
        except Exception as exc:
            log.warning(
                "[API_CACHE] Cannot read cache %s — discarding (%s: %s)",
                self._path,
                type(exc).__name__,
                exc,
            )
            return []

        # Version check
        if not isinstance(envelope, dict):
            log.warning(
                "[API_CACHE] Cache %s has unexpected structure — discarding",
                self._path,
            )
            return []

        cached_version = envelope.get("version", "")
        if cached_version != _CACHE_VERSION:
            log.warning(
                "[API_CACHE] Cache version mismatch (expected=%r found=%r) "
                "at %s — discarding stale/incompatible cache",
                _CACHE_VERSION,
                cached_version,
                self._path,
            )
            return []

        raw_records = envelope.get("records", [])
        if not isinstance(raw_records, list):
            log.warning(
                "[API_CACHE] 'records' field is not a list in %s — discarding",
                self._path,
            )
            return []

        records: List[ApiCatalogRecord] = []
        for i, raw in enumerate(raw_records):
            try:
                rec = ApiCatalogRecord.from_dict(raw)
                records.append(rec)
            except Exception as exc:
                log.debug(
                    "[API_CACHE] Skipping corrupt record at index %d: %s",
                    i,
                    exc,
                )

        log.info(
            "[API_CACHE] Loaded %d/%d records from %s",
            len(records),
            len(raw_records),
            self._path,
        )
        return records

    def is_fresh(self) -> bool:
        """Return True if the cache file exists and is within TTL."""
        if not self._path.exists():
            return False
        try:
            age = time.time() - self._path.stat().st_mtime
            return age < self._ttl
        except OSError:
            return False

    def age_seconds(self) -> float:
        """Return how many seconds old the cache file is. inf if missing."""
        if not self._path.exists():
            return float("inf")
        try:
            return time.time() - self._path.stat().st_mtime
        except OSError:
            return float("inf")

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def save(self, records: List[ApiCatalogRecord]) -> bool:
        """
        Persist records to disk using an atomic tmp→rename write.

        Returns True on success.  Never raises.
        """
        try:
            envelope = {
                "version":    _CACHE_VERSION,
                "saved_at":   time.time(),
                "record_count": len(records),
                "records":    [r.to_dict() for r in records],
            }
            tmp_path = self._path.with_suffix(".tmp")
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(envelope, fh, indent=2, ensure_ascii=False)
            tmp_path.replace(self._path)   # atomic rename
            log.info(
                "[API_CACHE] Saved %d records to %s",
                len(records),
                self._path,
            )
            return True
        except Exception as exc:
            log.warning("[API_CACHE] Failed to save cache: %s", exc)
            return False

    def invalidate(self) -> None:
        """Delete the cache file. Silent if file doesn't exist."""
        try:
            if self._path.exists():
                self._path.unlink()
                log.debug("[API_CACHE] Invalidated cache at %s", self._path)
        except OSError as exc:
            log.debug("[API_CACHE] Could not delete cache: %s", exc)

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def stats(self) -> Dict[str, object]:
        return {
            "path":        str(self._path),
            "version":     _CACHE_VERSION,
            "exists":      self._path.exists(),
            "age_seconds": self.age_seconds(),
            "ttl_seconds": self._ttl,
            "is_fresh":    self.is_fresh(),
        }

    def __repr__(self) -> str:
        return (
            f"<ApiCatalogCache path={self._path} "
            f"fresh={self.is_fresh()} ttl={self._ttl}s>"
        )
