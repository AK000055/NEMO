"""
core/external_api/contract_registry.py
==========================================
NEMO Phase 22B -- Contract Registry

Associates validated ApiContractRecord objects with Phase 22A catalog entries.
Acts as the authoritative in-memory store for all loaded contracts.

Design:
  - Indexed by contract_id (primary) and catalog_id (secondary).
  - Thread-safe writes via threading.Lock.
  - DOES NOT modify ApiCatalogRecord lifecycle state.
    Phase 22A catalog records remain at DISCOVERED/PARSED always.
    ContractRegistry IS the authoritative source for whether a catalog entry
    has a validated contract — callers query this registry, not the catalog
    lifecycle state, to determine contract-validation status.
  - Does NOT maintain a competing API registry — supplements Phase 22A
    catalog through catalog_id references only.
  - Duplicate contract import: newer content_hash wins if different.
  - Invalid contract does NOT affect the associated catalog record.

Invariants:
  CATALOG_ENTRY_DOES_NOT_IMPLY_VALID_CONTRACT = True
  PARSED_CONTRACT_DOES_NOT_IMPLY_VALIDATED_CONTRACT = True
  VALIDATED_CONTRACT_DOES_NOT_IMPLY_AUTHORIZATION = True
  PHASE_22B_DOES_NOT_CREATE_A_COMPETING_API_REGISTRY = True
  PHASE_22B_DOES_NOT_MODIFY_PHASE_22A_CATALOG_RECORDS = True
  PHASE_22B_DOES_NOT_BYPASS_PHASE_22A_LIFECYCLE_GUARD = True

Lifecycle contract-validation state lives here, not in ApiCatalogRegistry:

  catalog_id has a validated contract?
      → ContractRegistry.is_contract_validated(catalog_id)
      → ContractRegistry.validated_for_catalog(catalog_id)

  Not in ApiCatalogRecord.lifecycle_state — that field is owned by Phase 22A.
"""

from __future__ import annotations

import logging
import threading
from typing import Dict, Iterator, List, Optional

from core.external_api.contract_models import (
    ApiContractRecord,
    ContractValidationStatus,
)

log = logging.getLogger("orbit.external_api.contract_registry")


class ContractRegistry:
    """
    In-memory registry of ApiContractRecord objects.

    Associates contracts with Phase 22A catalog entries by catalog_id.
    Thread-safe for concurrent reads; writes are serialized.

    PHASE_22B_DOES_NOT_CREATE_A_COMPETING_API_REGISTRY = True.
    This registry stores CONTRACT records, not catalog records.
    The ApiCatalogRegistry remains the authoritative catalog store.

    PHASE_22B_DOES_NOT_MODIFY_PHASE_22A_CATALOG_RECORDS = True.
    Contract-validation state is represented here by the presence of
    a VALIDATED ApiContractRecord keyed to a catalog_id.  Phase 22A
    ApiCatalogRecord objects are never mutated or replaced by Phase 22B.

    To determine whether a catalog entry has a validated contract:
        contract_registry.is_contract_validated(catalog_id)
    Do NOT read ApiCatalogRecord.lifecycle_state for this purpose.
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
        catalog_registry=None,          # accepted but ignored — Phase 22A registry
    ) -> str:
        """
        Register a contract record.

        Parameters
        ----------
        contract : ApiContractRecord
        catalog_registry : ignored
            Accepted for call-site compatibility but NOT used.
            Phase 22B does not modify Phase 22A catalog records.
            Contract-validation state is tracked within this registry.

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
        catalog_registry=None,          # accepted but ignored
    ) -> int:
        """
        Bulk-load contracts, replacing current in-memory state.
        Returns count of loaded contracts.
        """
        with self._lock:
            self._contracts.clear()
            self._catalog_index.clear()

        for contract in contracts:
            self.register(contract)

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

    def is_contract_validated(self, catalog_id: str) -> bool:
        """
        Return True if at least one VALIDATED contract exists for this
        catalog_id.

        This is the authoritative Phase 22B query for contract-validation
        status.  Do NOT read ApiCatalogRecord.lifecycle_state for this
        purpose — Phase 22B does not modify Phase 22A catalog records.

        PHASE_22B_DOES_NOT_MODIFY_PHASE_22A_CATALOG_RECORDS = True.
        """
        return len(self.validated_for_catalog(catalog_id)) > 0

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
