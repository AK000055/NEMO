"""
core/external_api/ingestion.py
================================
NEMO Phase 22A -- External API Catalog: Ingestion Pipeline

Orchestrates:
  1. Fetching raw entries from a CatalogSource.
  2. Parsing each raw entry into an ApiCatalogRecord.
  3. Deduplicating records using deterministic stable keys.
  4. Reporting skipped entries with reasons.
  5. Returning the normalized record list and an IngestionReport.

Architecture invariants:
  - No network requests, no subprocess calls, no API execution.
  - Malformed entries are counted and logged, not silently dropped.
  - Ingestion is REPRODUCIBLE: same input always produces same output.
  - Deduplication uses catalog_identity_key() — never fuzzy similarity.
  - Ingestion does NOT advance lifecycle states past PARSED.
  - The pipeline never invents data for missing fields.

Security:
  - Raw catalog strings are treated as untrusted data.
  - No raw strings are evaluated, executed, or passed to shells.
  - Provenance is preserved so every record can be traced to its source row.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from core.external_api.models import ApiCatalogRecord, IngestionReport
from core.external_api.normalizer import catalog_identity_key, records_are_duplicate
from core.external_api.sources import CatalogSource, PublicApisCatalogSource, SourceResult

log = logging.getLogger("orbit.external_api.ingestion")


class CatalogIngestionPipeline:
    """
    Ingests raw catalog entries from a CatalogSource into normalized
    ApiCatalogRecord objects.

    Usage
    -----
        source   = PublicApisCatalogSource(path_to_fixture)
        pipeline = CatalogIngestionPipeline(source)
        records, report = pipeline.ingest()

    The returned records list is suitable for loading directly into
    ApiCatalogRegistry.

    Design
    ------
    - Deduplication is key-based (catalog_identity_key), not fuzzy.
    - When two entries share the same identity key, the first occurrence
      wins (deterministic: depends only on row order in the source file).
    - Skipped entries are recorded with their row index, raw name, and
      a human-readable reason string.
    - The IngestionReport counts every category for the coverage audit.
    """

    def __init__(self, source: Optional[CatalogSource] = None) -> None:
        self._source = source or PublicApisCatalogSource()

    def ingest(self) -> Tuple[List[ApiCatalogRecord], IngestionReport]:
        """
        Run the full ingestion pipeline.

        Returns
        -------
        records : List[ApiCatalogRecord]
            Deduplicated, normalized catalog records.
        report : IngestionReport
            Coverage audit with measurable counts.
        """
        t0 = time.perf_counter()

        result: SourceResult = self._source.fetch()

        report = IngestionReport(
            source_path=result.source_path,
            source_entry_count=result.entry_count,
        )

        if not result.success:
            log.warning(
                "[INGESTION] Source fetch failed (%s): %s",
                result.source_type.value,
                result.error,
            )
            # Return empty catalog — no network fallback, no silent workaround
            return [], report

        records, report = self._process_entries(result, report)

        duration = time.perf_counter() - t0
        log.info(
            "[INGESTION] Completed in %.3fs — "
            "source=%d parsed=%d normalized=%d duplicates=%d malformed=%d",
            duration,
            report.source_entry_count,
            report.parsed_count,
            report.normalized_count,
            report.duplicate_count,
            report.malformed_count,
        )
        return records, report

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _process_entries(
        self,
        result: SourceResult,
        report: IngestionReport,
    ) -> Tuple[List[ApiCatalogRecord], IngestionReport]:
        """
        Parse, validate, and deduplicate all raw entries from the source.

        Modifies report in-place and returns (records, report).
        """
        seen_keys: Dict[str, int] = {}   # identity_key → row_index of first occurrence
        records: List[ApiCatalogRecord] = []

        source = self._source

        for idx, raw_entry in enumerate(result.raw_entries):
            record: Optional[ApiCatalogRecord] = None
            skip_reason: Optional[str] = None

            # ---- Parse ------------------------------------------------
            try:
                if hasattr(source, "parse_entry"):
                    record = source.parse_entry(raw_entry, idx)
                else:
                    # Generic fallback — sources without parse_entry are
                    # not expected in Phase 22A, but we handle gracefully.
                    record = None
                    skip_reason = (
                        f"Source {source.source_type.value!r} has no parse_entry method"
                    )
            except Exception as exc:
                skip_reason = f"parse_entry raised: {type(exc).__name__}: {exc}"
                log.debug("[INGESTION] Row %d: parse error — %s", idx, exc)

            if record is None and skip_reason is None:
                # parse_entry returned None without raising — inspect entry
                name = _extract_name(raw_entry)
                skip_reason = "Missing required field (name or category)"

            if record is None:
                report.malformed_count += 1
                report.skipped_entries.append({
                    "index":  idx,
                    "name":   _extract_name(raw_entry),
                    "reason": skip_reason or "unknown",
                })
                continue

            report.parsed_count += 1

            # ---- Deduplication ----------------------------------------
            ikey = catalog_identity_key(record)
            if ikey in seen_keys:
                report.duplicate_count += 1
                log.debug(
                    "[INGESTION] Row %d (%r): duplicate of row %d (key=%r) — merged",
                    idx,
                    record.name,
                    seen_keys[ikey],
                    ikey,
                )
                continue

            seen_keys[ikey] = idx
            records.append(record)

        # ---- Coverage audit counts ------------------------------------
        report.normalized_count = len(records)
        for rec in records:
            if not rec.documentation_url:
                report.missing_doc_url_count += 1
            if not rec.base_url:
                report.missing_base_url_count += 1
            if rec.auth_scheme not in (
                type(rec.auth_scheme).NONE,   # ApiAuthScheme.NONE
                type(rec.auth_scheme).UNKNOWN,
            ):
                report.with_auth_metadata_count += 1
            if rec.https.value == "yes":
                report.with_https_metadata_count += 1
            if rec.has_contract:
                report.with_contract_count += 1
            else:
                report.requiring_future_contract_count += 1

        return records, report


# ---------------------------------------------------------------------------
# Internal utility
# ---------------------------------------------------------------------------


def _extract_name(raw_entry: Any) -> str:
    """Extract a best-effort name from a raw dict for logging."""
    try:
        if isinstance(raw_entry, dict):
            return str(raw_entry.get("API", raw_entry.get("name", "<no name>")))
    except Exception:
        pass
    return "<no name>"
