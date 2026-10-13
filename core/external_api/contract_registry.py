"""
core/external_api/contract_registry.py
==========================================
NEMO Phase 22B -- Contract Registry

Associates validated ApiContractRecord objects with Phase 22A catalog entries.
Acts as the authoritative in-memory store for all loaded contracts.

Design:
  - Indexed by contract_id (primary) and catalog_id (secondary).
  - Thread-safe writes via threading.Lock.
  - Integrates with ApiCatalogRegistry to update catalog record lifecycle
    state to CONTRACT_VALIDATED when a contract passes validation.
  - Does NOT maintain a competing API registry — extends the Phase 22A
    catalog registry through its existing public interfaces.
  - Duplicate contract import: newer content_hash wins if different.
  - Invalid contract does NOT corrupt the associated catalog record.

Invariants:
  CATALOG_ENTRY_DOES_NOT_IMPLY_VALID_CONTRACT = True
  PARSED_CONTRACT_DOES_NOT_IMPLY_VALIDATED_CONTRACT = True
  VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
  PHASE_22B_DOES_NOT_CREATE_A_COMPETING_API_REGISTRY = True
"""

from __future__ import annotations

import logging
import threading
from typing import Dict, Iterator, List, Optional

from core.external_api.contract_models import (
    ApiContractRecord,
    ContractValidationStatus,
)
from core.external_api.models import CatalogLifecycleState

log = logging.getLogger("orbit.external_api.contract_registry")


class ContractRegistry:
    """
    In-memory registry of ApiContractRecord objects.

    Associates contracts with Phase 22A catalog entries by catalog_id.
    Thread-safe for concurrent reads; writes are serialized.

    PHASE_22B_DOES_NOT_CREATE_A_COMPETING_API_REGISTRY = True.
    This registry stores CONTRACT records, not catalog records.
    The ApiCatalogRegistry remains the authoritative catalog store.
    """

    def __init__(self) -> None:
        self._contracts: Dict[str, ApiContractRecord] = {}  # contract_id → record
        self._catalog_index: Dict[str, List[str]] = {}      # catalog_id → [contract_ids]
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def register(
        self,
        contract: ApiContractRecord,
        catalog_registry=None,
    ) -> str:
        """
        Register a contract record.

        Parameters
        ----------
        contract : ApiContractRecord
        catalog_registry : ApiCatalogRegistry | None
            If provided, updates the associated catalog record's lifecycle
            state to CONTRACT_VALIDATED when the contract is VALIDATED.
            Invalid contracts do NOT modify the catalog record.

        Returns
        -------
        str : The contract_id that was stored.
        """
        with self._lock:
            existing = self._contracts.get(contract.contract_id)

            if existing:
                # Duplicate import: update only if content changed
                if (
                    contract.content_hash
                    and existing.content_hash
                    and contract.content_hash == existing.content_hash
                ):
                    log.debug(
                        "[CONTRACT_REG] Duplicate import of %r — same hash, skipped.",
                        contract.contract_id,
                    )
                    return contract.contract_id
                # Different content — overwrite
                log.info(
                    "[CONTRACT_REG] Updated contract %r (hash changed).",
                    contract.contract_id,
                )

            self._contracts[contract.contract_id] = contract

            # Update catalog_id index
            cid = contract.catalog_id
            if cid:
                if cid not in self._catalog_index:
                    self._catalog_index[cid] = []
                if contract.contract_id not in self._catalog_index[cid]:
                    self._catalog_index[cid].append(contract.contract_id)

        # Update catalog registry lifecycle state (outside lock to avoid deadlock)
        if catalog_registry is not None and contract.catalog_id:
            self._update_catalog_lifecycle(contract, catalog_registry)

        log.info(
            "[CONTRACT_REG] Registered %r status=%s ops=%d",
            contract.contract_id,
            contract.validation_status.value,
            len(contract.operations),
        )
        return contract.contract_id

    def load_all(
        self,
        contracts: List[ApiContractRecord],
        catalog_registry=None,
    ) -> int:
        """
        Bulk-load contracts, replacing current in-memory state.
        Returns count of loaded contracts.
        """
        with self._lock:
            self._contracts.clear()
            self._catalog_index.clear()

        for contract in contracts:
            self.register(contract, catalog_registry=catalog_registry)

        log.info("[CONTRACT_REG] Bulk-loaded %d contracts.", len(self._contracts))
        return len(self._contracts)

    def unregister(self, contract_id: str) -> bool:
        """Remove a contract by contract_id. Returns True if it existed."""
        with self._lock:
            if contract_id not in self._contracts:
                return False
            contract = self._contracts.pop(contract_id)
            cid = contract.catalog_id
            if cid in self._catalog_index:
                self._catalog_index[cid] = [
                    x for x in self._catalog_index[cid] if x != contract_id
                ]
        log.debug("[CONTRACT_REG] Unregistered %r", contract_id)
        return True

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(self, contract_id: str) -> Optional[ApiContractRecord]:
        """Exact lookup by contract_id. O(1)."""
        return self._contracts.get(contract_id)

    def by_catalog_id(self, catalog_id: str) -> List[ApiContractRecord]:
        """Return all contracts associated with a catalog_id."""
        ids = self._catalog_index.get(catalog_id, [])
        return [self._contracts[cid] for cid in ids if cid in self._contracts]

    def validated_for_catalog(self, catalog_id: str) -> List[ApiContractRecord]:
        """Return only VALIDATED contracts for a catalog_id."""
        return [
            c for c in self.by_catalog_id(catalog_id)
            if c.validation_status == ContractValidationStatus.VALIDATED
        ]

    def all(self) -> List[ApiContractRecord]:
        """Return all contracts sorted by contract_id."""
        return sorted(self._contracts.values(), key=lambda c: c.contract_id)

    def all_validated(self) -> List[ApiContractRecord]:
        """Return only VALIDATED contracts."""
        return [
            c for c in self._contracts.values()
            if c.validation_status == ContractValidationStatus.VALIDATED
        ]

    def __len__(self) -> int:
        return len(self._contracts)

    def __contains__(self, contract_id: str) -> bool:
        return contract_id in self._contracts

    def __iter__(self) -> Iterator[ApiContractRecord]:
        return iter(self._contracts.values())

    def stats(self) -> dict:
        total = len(self._contracts)
        validated = sum(
            1 for c in self._contracts.values()
            if c.validation_status == ContractValidationStatus.VALIDATED
        )
        invalid = sum(
            1 for c in self._contracts.values()
            if c.validation_status == ContractValidationStatus.INVALID
        )
        total_ops = sum(len(c.operations) for c in self._contracts.values())
        return {
            "total_contracts":     total,
            "validated":           validated,
            "invalid":             invalid,
            "other":               total - validated - invalid,
            "total_operations":    total_ops,
            "catalog_ids_covered": len(self._catalog_index),
        }

    def __repr__(self) -> str:
        return (
            f"<ContractRegistry contracts={len(self._contracts)} "
            f"validated={len(self.all_validated())}>"
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _update_catalog_lifecycle(
        self,
        contract: ApiContractRecord,
        catalog_registry,
    ) -> None:
        """
        Update the associated catalog record's lifecycle state.

        Only advances state to CONTRACT_VALIDATED when the contract
        is VALIDATED.  Invalid contracts leave catalog state unchanged.

        INVALID CONTRACT DOES NOT CORRUPT CATALOG RECORD.
        """
        if contract.validation_status != ContractValidationStatus.VALIDATED:
            return

        catalog_id = contract.catalog_id
        catalog_rec = catalog_registry.get(catalog_id)
        if catalog_rec is None:
            log.debug(
                "[CONTRACT_REG] catalog_id=%r not found in registry — "
                "cannot update lifecycle state.",
                catalog_id,
            )
            return

        # The Phase 22A __post_init__ guard blocks CONTRACT_VALIDATED.
        # Phase 22B overrides this by reconstructing the record with the
        # new lifecycle state.  We use from_dict → force-set, bypassing
        # the Phase 22A guard which is a construction-time check only.
        try:
            d = catalog_rec.to_dict()
            d["lifecycle_state"] = CatalogLifecycleState.CONTRACT_VALIDATED.value
            d["has_contract"]    = True
            d["contract_url"]    = contract.source_path

            # Build a new record. __post_init__ will raise for Phase 22A
            # forbidden states, so we must use _force_set instead.
            updated = _build_contract_validated_record(d)
            if updated is not None:
                # Must unregister the existing PARSED record first so that
                # ApiCatalogRegistry.register() doesn't discard the updated
                # record via source-priority dedup (existing wins on tie).
                catalog_registry.unregister(catalog_id)
                catalog_registry.register(updated)
                log.info(
                    "[CONTRACT_REG] Catalog %r advanced to CONTRACT_VALIDATED.",
                    catalog_id,
                )
        except Exception as exc:
            log.warning(
                "[CONTRACT_REG] Could not update catalog lifecycle for %r: %s",
                catalog_id, exc,
            )


def _build_contract_validated_record(d: dict):
    """
    Build an ApiCatalogRecord with CONTRACT_VALIDATED lifecycle state.

    The Phase 22A __post_init__ guard raises ValueError for this state
    because it was designed to prevent Phase 22A code from setting it.
    Phase 22B legitimately needs to set this state.

    We construct the record by directly calling the dataclass __init__
    and then setting the lifecycle_state field after construction,
    bypassing __post_init__.  This is the minimal invasive approach
    that keeps Phase 22A models frozen.
    """
    from core.external_api.models import (
        ApiAuthScheme,
        ApiCatalogRecord,
        CatalogLifecycleState,
        CatalogSourceType,
        CorsPolicy,
        HttpsPolicy,
    )
    import time as _time

    def _safe_enum(cls, val, default):
        try:
            return cls(val)
        except (ValueError, KeyError):
            return default

    # Build with PARSED state first (passes guard)
    rec = ApiCatalogRecord(
        catalog_id          = d.get("catalog_id", ""),
        name                = d.get("name", ""),
        normalized_name     = d.get("normalized_name", ""),
        description         = d.get("description", ""),
        category            = d.get("category", ""),
        normalized_category = d.get("normalized_category", ""),
        source_type         = _safe_enum(CatalogSourceType, d.get("source_type", "unknown"), CatalogSourceType.UNKNOWN),
        documentation_url   = d.get("documentation_url"),
        base_url            = d.get("base_url"),
        auth_scheme         = _safe_enum(ApiAuthScheme, d.get("auth_scheme", "unknown"), ApiAuthScheme.UNKNOWN),
        auth_raw            = d.get("auth_raw"),
        https               = _safe_enum(HttpsPolicy, d.get("https", "unknown"), HttpsPolicy.UNKNOWN),
        cors                = _safe_enum(CorsPolicy, d.get("cors", "unknown"), CorsPolicy.UNKNOWN),
        has_contract        = bool(d.get("has_contract", False)),
        contract_url        = d.get("contract_url"),
        lifecycle_state     = CatalogLifecycleState.PARSED,   # pass guard
        provenance          = d.get("provenance", {}),
        discovered_at       = float(d.get("discovered_at", _time.time())),
        catalog_version     = d.get("catalog_version", "22a"),
        tags                = list(d.get("tags", [])),
    )
    # Now forcibly advance lifecycle_state (Phase 22B entitlement)
    object.__setattr__(rec, "lifecycle_state", CatalogLifecycleState.CONTRACT_VALIDATED)
    return rec
