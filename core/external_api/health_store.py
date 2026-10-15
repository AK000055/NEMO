"""
core/external_api/health_store.py
=====================================
NEMO Phase 22F — API Health Record Persistence Store

Persists ApiHealthRecord and OperationHealthRecord objects to disk as versioned JSON.

Design mirrors ApiCatalogCache (Phase 22A) and ContractStore (Phase 22B):
  - Atomic tmp → rename write
  - Versioned envelope: {"version": "22f", "saved_at": float, "api_records": [...], "operation_records": [...]}
  - Corrupt/version-mismatch → silently return empty, never raise
  - Per-record corruption → skip bad record, load the rest
  - Bounded: MAX_API_RECORDS = 500, MAX_OPERATION_RECORDS = 2000
  - Retention: prune records with no observations in > 30 days
  - No credentials, no response bodies, no request bodies
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.external_api.health_models import ApiHealthRecord, OperationHealthRecord

log = logging.getLogger("orbit.external_api.health_store")

_STORE_VERSION = "22f"
_DEFAULT_FILENAME = "external_api_health.json"
_DEFAULT_MAX_API_RECORDS = 500
_DEFAULT_MAX_OPERATION_RECORDS = 2000
_DEFAULT_RETENTION_DAYS = 30


class HealthStore:
    """
    JSON-backed persistence for API and Operation health records.
    """

    def __init__(
        self,
        store_path: Optional[Path] = None,
        max_api_records: int = _DEFAULT_MAX_API_RECORDS,
        max_operation_records: int = _DEFAULT_MAX_OPERATION_RECORDS,
        retention_days: int = _DEFAULT_RETENTION_DAYS,
    ) -> None:
        if store_path is None:
            data_dir = Path(__file__).resolve().parent.parent.parent / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            store_path = data_dir / _DEFAULT_FILENAME

        self._path = store_path
        self._max_api_records = max_api_records
        self._max_operation_records = max_operation_records
        self._retention_days = retention_days

    # -------------------------------------------------------------------------
    # Save
    # -------------------------------------------------------------------------

    def save(
        self,
        api_records: Dict[str, ApiHealthRecord],
        operation_records: Dict[str, OperationHealthRecord],
    ) -> bool:
        """Atomic save. Returns True on success. Never raises."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)

            # Cap api_records to max_api_records
            api_list = list(api_records.values())
            if len(api_list) > self._max_api_records:
                api_list.sort(key=lambda r: r.updated_at, reverse=True)
                api_list = api_list[: self._max_api_records]

            # Cap operation_records to max_operation_records
            op_list = list(operation_records.values())
            if len(op_list) > self._max_operation_records:
                op_list.sort(key=lambda r: r.updated_at, reverse=True)
                op_list = op_list[: self._max_operation_records]

            envelope = {
                "version": _STORE_VERSION,
                "saved_at": time.time(),
                "api_records": [r.to_dict() for r in api_list],
                "operation_records": [r.to_dict() for r in op_list],
            }

            tmp_path = self._path.with_suffix(".tmp")
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(envelope, fh, indent=2, ensure_ascii=False)

            tmp_path.replace(self._path)
            log.debug("[HEALTH_STORE] Saved %d API and %d operation records to %s", len(api_list), len(op_list), self._path)
            return True

        except Exception as exc:
            log.warning("[HEALTH_STORE] Failed to save health records to %s: %s", self._path, exc)
            return False

    # -------------------------------------------------------------------------
    # Load
    # -------------------------------------------------------------------------

    def load(
        self,
    ) -> Tuple[Dict[str, ApiHealthRecord], Dict[str, OperationHealthRecord]]:
        """
        Load health records from disk.
        Returns (api_records, operation_records) — both empty dicts on any error.
        Never raises.
        """
        if not self._path.exists():
            log.debug("[HEALTH_STORE] No store file at %s", self._path)
            return {}, {}

        try:
            raw_text = self._path.read_text(encoding="utf-8")
            envelope = json.loads(raw_text)
        except Exception as exc:
            log.warning(
                "[HEALTH_STORE] Cannot read store %s — discarding (%s: %s)",
                self._path,
                type(exc).__name__,
                exc,
            )
            return {}, {}

        if not isinstance(envelope, dict):
            log.warning("[HEALTH_STORE] Unexpected structure in %s — discarding", self._path)
            return {}, {}

        cached_version = envelope.get("version", "")
        if cached_version != _STORE_VERSION:
            log.warning(
                "[HEALTH_STORE] Version mismatch (expected=%r, found=%r) in %s — discarding",
                _STORE_VERSION,
                cached_version,
                self._path,
            )
            return {}, {}

        # Parse API records
        api_dict: Dict[str, ApiHealthRecord] = {}
        raw_api_records = envelope.get("api_records", [])
        if isinstance(raw_api_records, list):
            for i, raw_rec in enumerate(raw_api_records):
                try:
                    if isinstance(raw_rec, dict) and "catalog_id" in raw_rec:
                        rec = ApiHealthRecord.from_dict(raw_rec)
                        api_dict[rec.catalog_id] = rec
                except Exception as exc:
                    log.debug("[HEALTH_STORE] Skipping corrupt API record at index %d: %s", i, exc)

        # Parse operation records
        op_dict: Dict[str, OperationHealthRecord] = {}
        raw_op_records = envelope.get("operation_records", [])
        if isinstance(raw_op_records, list):
            for i, raw_rec in enumerate(raw_op_records):
                try:
                    if isinstance(raw_rec, dict) and "catalog_id" in raw_rec and "operation_id" in raw_rec:
                        rec = OperationHealthRecord.from_dict(raw_rec)
                        op_dict[f"{rec.catalog_id}::{rec.operation_id}"] = rec
                except Exception as exc:
                    log.debug("[HEALTH_STORE] Skipping corrupt operation record at index %d: %s", i, exc)

        log.debug(
            "[HEALTH_STORE] Loaded %d API and %d operation records from %s",
            len(api_dict),
            len(op_dict),
            self._path,
        )
        return api_dict, op_dict

    # -------------------------------------------------------------------------
    # Retention & Pruning
    # -------------------------------------------------------------------------

    def prune_stale(
        self,
        api_records: Dict[str, ApiHealthRecord],
        operation_records: Dict[str, OperationHealthRecord],
        current_time: Optional[float] = None,
    ) -> Tuple[int, int]:
        """Remove records not updated within retention_days. Returns (api_removed, op_removed)."""
        now = current_time if current_time is not None else time.time()
        cutoff = now - (self._retention_days * 86400.0)

        api_to_remove = [
            cid for cid, rec in api_records.items()
            if (rec.last_observed_at is not None and rec.last_observed_at < cutoff)
            or (rec.last_observed_at is None and rec.updated_at < cutoff)
        ]
        for cid in api_to_remove:
            del api_records[cid]

        op_to_remove = [
            op_key for op_key, rec in operation_records.items()
            if (rec.last_observed_at is not None and rec.last_observed_at < cutoff)
            or (rec.last_observed_at is None and rec.updated_at < cutoff)
        ]
        for op_key in op_to_remove:
            del operation_records[op_key]

        return len(api_to_remove), len(op_to_remove)

    # -------------------------------------------------------------------------
    # Diagnostics
    # -------------------------------------------------------------------------

    def stats(self) -> Dict[str, Any]:
        """Return store metadata and status."""
        exists = self._path.exists()
        size_bytes = 0
        age_seconds = float("inf")

        if exists:
            try:
                stat = self._path.stat()
                size_bytes = stat.st_size
                age_seconds = time.time() - stat.st_mtime
            except OSError:
                pass

        return {
            "path": str(self._path),
            "exists": exists,
            "size_bytes": size_bytes,
            "age_seconds": age_seconds,
            "version": _STORE_VERSION,
        }
