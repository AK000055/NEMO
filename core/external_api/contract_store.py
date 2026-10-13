"""
core/external_api/contract_store.py
=====================================
NEMO Phase 22B -- Contract Persistence Store

Persists ApiContractRecord objects to disk as versioned JSON.

Design mirrors ApiCatalogCache (Phase 22A) for consistency:
  - Atomic tmp → rename write.
  - Versioned envelope: {"version": "22b", "contracts": [...]}
  - Corrupt or version-incompatible store → silently treated as empty.
  - Per-record corruption → skip bad record, load the rest.
  - No auto-network-refresh: loading never triggers any network call.

Security:
  - Stored contract content is UNTRUSTED DATA.
    Loading it does not grant authority, authorization, or execution rights.
  - Content hash is stored for change detection (NOT for integrity proof
    against adversarial tampering — that belongs to Phase 22C+).
  - No credentials, API keys, or secrets are stored here.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

from core.external_api.contract_models import ApiContractRecord

log = logging.getLogger("orbit.external_api.contract_store")

_STORE_VERSION    = "22b"
_DEFAULT_FILENAME = "external_api_contracts.json"
_DEFAULT_TTL_S    = 86400  # 24 hours — contracts change less often than catalog


class ContractStore:
    """
    JSON-backed persistence for ApiContractRecord objects.

    Parameters
    ----------
    store_path : Path | None
        Full path to the JSON store file.
        Defaults to <project_root>/data/external_api_contracts.json.
    ttl_seconds : int
        Freshness TTL in seconds.  Default 86400 (24 hours).
    """

    def __init__(
        self,
        store_path: Optional[Path] = None,
        ttl_seconds: int = _DEFAULT_TTL_S,
    ) -> None:
        if store_path is None:
            data_dir = Path(__file__).resolve().parent.parent.parent / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            store_path = data_dir / _DEFAULT_FILENAME
        self._path   = store_path
        self._ttl    = ttl_seconds

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def load(self) -> List[ApiContractRecord]:
        """
        Load all contract records from disk.

        Returns empty list on missing file, corrupt data, or version mismatch.
        Never raises.
        """
        if not self._path.exists():
            log.debug("[CONTRACT_STORE] No store file at %s", self._path)
            return []

        try:
            raw_text = self._path.read_text(encoding="utf-8")
            envelope = json.loads(raw_text)
        except Exception as exc:
            log.warning(
                "[CONTRACT_STORE] Cannot read store %s — discarding (%s: %s)",
                self._path, type(exc).__name__, exc,
            )
            return []

        if not isinstance(envelope, dict):
            log.warning(
                "[CONTRACT_STORE] Unexpected structure in %s — discarding",
                self._path,
            )
            return []

        cached_version = envelope.get("version", "")
        if cached_version != _STORE_VERSION:
            log.warning(
                "[CONTRACT_STORE] Version mismatch (expected=%r found=%r) — discarding",
                _STORE_VERSION, cached_version,
            )
            return []

        raw_contracts = envelope.get("contracts", [])
        if not isinstance(raw_contracts, list):
            log.warning("[CONTRACT_STORE] 'contracts' not a list — discarding")
            return []

        records: List[ApiContractRecord] = []
        for i, raw in enumerate(raw_contracts):
            try:
                rec = ApiContractRecord.from_dict(raw)
                records.append(rec)
            except Exception as exc:
                log.debug(
                    "[CONTRACT_STORE] Skipping corrupt contract at index %d: %s",
                    i, exc,
                )

        log.info(
            "[CONTRACT_STORE] Loaded %d/%d contracts from %s",
            len(records), len(raw_contracts), self._path,
        )
        return records

    def load_by_catalog_id(self, catalog_id: str) -> List[ApiContractRecord]:
        """Return all contracts associated with the given catalog_id."""
        return [r for r in self.load() if r.catalog_id == catalog_id]

    def load_by_contract_id(self, contract_id: str) -> Optional[ApiContractRecord]:
        """Return a contract by its contract_id, or None."""
        for r in self.load():
            if r.contract_id == contract_id:
                return r
        return None

    def is_fresh(self) -> bool:
        if not self._path.exists():
            return False
        try:
            return (time.time() - self._path.stat().st_mtime) < self._ttl
        except OSError:
            return False

    def age_seconds(self) -> float:
        if not self._path.exists():
            return float("inf")
        try:
            return time.time() - self._path.stat().st_mtime
        except OSError:
            return float("inf")

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def save(self, records: List[ApiContractRecord]) -> bool:
        """
        Persist all contract records atomically.

        Returns True on success.  Never raises.
        """
        try:
            envelope = {
                "version":        _STORE_VERSION,
                "saved_at":       time.time(),
                "contract_count": len(records),
                "contracts":      [r.to_dict() for r in records],
            }
            tmp_path = self._path.with_suffix(".tmp")
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(envelope, fh, indent=2, ensure_ascii=False)
            tmp_path.replace(self._path)
            log.info(
                "[CONTRACT_STORE] Saved %d contracts to %s",
                len(records), self._path,
            )
            return True
        except Exception as exc:
            log.warning("[CONTRACT_STORE] Failed to save: %s", exc)
            return False

    def save_one(self, record: ApiContractRecord) -> bool:
        """
        Upsert a single contract record.

        Loads existing records, replaces or appends, then saves all.
        """
        existing = self.load()
        by_id: Dict[str, ApiContractRecord] = {r.contract_id: r for r in existing}
        by_id[record.contract_id] = record
        return self.save(list(by_id.values()))

    def invalidate(self) -> None:
        try:
            if self._path.exists():
                self._path.unlink()
                log.debug("[CONTRACT_STORE] Invalidated store at %s", self._path)
        except OSError as exc:
            log.debug("[CONTRACT_STORE] Could not delete store: %s", exc)

    def stats(self) -> dict:
        return {
            "path":        str(self._path),
            "version":     _STORE_VERSION,
            "exists":      self._path.exists(),
            "age_seconds": self.age_seconds(),
            "ttl_seconds": self._ttl,
            "is_fresh":    self.is_fresh(),
        }

    def __repr__(self) -> str:
        return (
            f"<ContractStore path={self._path} "
            f"fresh={self.is_fresh()} ttl={self._ttl}s>"
        )
