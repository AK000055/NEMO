"""
core/application_discovery/cache.py
======================================
NEMO Phase 19B -- Application Discovery: JSON Persistence Cache

Persists ApplicationRecord list to disk as JSON.
Supports TTL-based freshness checking.

Design:
  - Cache is write-through: always persists on change.
  - TTL check is passive — never auto-triggers a scan.
  - Corrupt cache files are silently discarded and treated as empty.
  - Never blocks the main thread on I/O errors.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

from core.application_discovery.models import ApplicationRecord

log = logging.getLogger("orbit.application_discovery.cache")

_DEFAULT_CACHE_FILE = "app_discovery_cache.json"
_DEFAULT_TTL_S = 300  # 5 minutes


class DiscoveryCache:
    """
    JSON-backed persistence for ApplicationRecord list.

    Parameters
    ----------
    cache_path : Path
        Full path to the JSON cache file.
    ttl_seconds : int
        How many seconds before the cache is considered stale.
    """

    def __init__(
        self,
        cache_path: Optional[Path] = None,
        ttl_seconds: int = _DEFAULT_TTL_S,
    ) -> None:
        if cache_path is None:
            data_dir = Path(__file__).resolve().parent.parent.parent / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cache_path = data_dir / _DEFAULT_CACHE_FILE

        self._path = cache_path
        self._ttl = ttl_seconds
        self._last_written: float = 0.0

    # -------------------------------------------------------------------------
    # Read
    # -------------------------------------------------------------------------

    def load(self) -> List[ApplicationRecord]:
        """
        Load all records from disk.

        Returns an empty list if the file doesn't exist or is corrupt.
        Never raises.
        """
        if not self._path.exists():
            return []
        try:
            with open(self._path, encoding="utf-8") as fh:
                raw = json.load(fh)
            records = [ApplicationRecord.from_dict(d) for d in raw]
            self._last_written = self._path.stat().st_mtime
            log.debug("[CACHE] Loaded %d records from %s", len(records), self._path)
            return records
        except Exception as exc:
            log.warning("[CACHE] Failed to load cache (%s) — treating as empty", exc)
            return []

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
        """Return how many seconds old the cache file is. 0 if missing."""
        if not self._path.exists():
            return float("inf")
        try:
            return time.time() - self._path.stat().st_mtime
        except OSError:
            return float("inf")

    # -------------------------------------------------------------------------
    # Write
    # -------------------------------------------------------------------------

    def save(self, records: List[ApplicationRecord]) -> bool:
        """
        Persist records to disk.

        Returns True on success. Never raises.
        """
        try:
            data = [r.to_dict() for r in records]
            tmp = self._path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            tmp.replace(self._path)  # atomic rename
            self._last_written = time.time()
            log.debug("[CACHE] Saved %d records to %s", len(records), self._path)
            return True
        except Exception as exc:
            log.warning("[CACHE] Failed to save cache: %s", exc)
            return False

    def invalidate(self) -> None:
        """Delete the cache file to force a fresh scan on next load."""
        try:
            if self._path.exists():
                self._path.unlink()
                log.debug("[CACHE] Invalidated cache at %s", self._path)
        except OSError as exc:
            log.debug("[CACHE] Could not delete cache: %s", exc)

    # -------------------------------------------------------------------------
    # Introspection
    # -------------------------------------------------------------------------

    def stats(self) -> Dict[str, object]:
        return {
            "path": str(self._path),
            "exists": self._path.exists(),
            "age_seconds": self.age_seconds(),
            "ttl_seconds": self._ttl,
            "is_fresh": self.is_fresh(),
        }

    def __repr__(self) -> str:
        return (
            f"<DiscoveryCache path={self._path} "
            f"fresh={self.is_fresh()} ttl={self._ttl}s>"
        )
