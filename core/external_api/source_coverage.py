"""
core/external_api/source_coverage.py
======================================
NEMO Phase 22G -- Additional Catalog Sources: Catalog Coverage Auditor

Generates comprehensive coverage audit reports across catalog records, validated
contracts, capability mapping, and API health tracking.

Invariants:
  - Read-only analysis: NEVER mutates catalog, contract, or health state.
  - Safe against missing, empty, or uninitialized registries and trackers.
  - Returns structured CatalogCoverageReport dataclass.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.external_api.contract_models import ContractValidationStatus
from core.external_api.contract_registry import ContractRegistry
from core.external_api.health_tracker import ApiHealthTracker
from core.external_api.models import ApiCatalogRecord, CatalogLifecycleState
from core.external_api.registry import ApiCatalogRegistry

log = logging.getLogger("orbit.external_api.source_coverage")


@dataclass(frozen=True)
class CatalogCoverageReport:
    """
    Comprehensive coverage and audit report for the external API ecosystem.
    """

    generated_at: float
    total_apis: int
    total_operations: int
    apis_at_each_lifecycle_state: Dict[str, int]
    apis_by_source_type: Dict[str, int]
    source_type_count: int
    apis_with_contract_validated: int
    apis_without_contract: int
    contract_validation_rate: float
    apis_with_capabilities_resolved: int
    capability_resolution_rate: float
    apis_with_health_observations: int
    apis_never_observed: int
    apis_healthy: int
    apis_degraded: int
    apis_unavailable: int
    apis_unknown_health: int
    apis_missing_contract: List[str]
    apis_missing_capabilities: List[str]
    apis_with_stale_health: List[str]
    apis_with_multiple_sources: int
    apis_single_source: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "total_apis": self.total_apis,
            "total_operations": self.total_operations,
            "apis_at_each_lifecycle_state": dict(self.apis_at_each_lifecycle_state),
            "apis_by_source_type": dict(self.apis_by_source_type),
            "source_type_count": self.source_type_count,
            "apis_with_contract_validated": self.apis_with_contract_validated,
            "apis_without_contract": self.apis_without_contract,
            "contract_validation_rate": self.contract_validation_rate,
            "apis_with_capabilities_resolved": self.apis_with_capabilities_resolved,
            "capability_resolution_rate": self.capability_resolution_rate,
            "apis_with_health_observations": self.apis_with_health_observations,
            "apis_never_observed": self.apis_never_observed,
            "apis_healthy": self.apis_healthy,
            "apis_degraded": self.apis_degraded,
            "apis_unavailable": self.apis_unavailable,
            "apis_unknown_health": self.apis_unknown_health,
            "apis_missing_contract": list(self.apis_missing_contract),
            "apis_missing_capabilities": list(self.apis_missing_capabilities),
            "apis_with_stale_health": list(self.apis_with_stale_health),
            "apis_with_multiple_sources": self.apis_with_multiple_sources,
            "apis_single_source": self.apis_single_source,
        }

    def summary_text(self) -> str:
        pct_contract = f"{self.contract_validation_rate * 100:.1f}%"
        pct_cap = f"{self.capability_resolution_rate * 100:.1f}%"
        return (
            f"Catalog Coverage Report (at {self.generated_at:.0f}):\n"
            f"  Total APIs: {self.total_apis}\n"
            f"  Total Operations: {self.total_operations}\n"
            f"  Source Types: {self.source_type_count} ({self.apis_by_source_type})\n"
            f"  Lifecycle States: {self.apis_at_each_lifecycle_state}\n"
            f"  Validated Contracts: {self.apis_with_contract_validated}/{self.total_apis} ({pct_contract})\n"
            f"  Capabilities Resolved: {self.apis_with_capabilities_resolved}/{self.total_apis} ({pct_cap})\n"
            f"  Health: healthy={self.apis_healthy}, degraded={self.apis_degraded}, unavailable={self.apis_unavailable}, unknown={self.apis_unknown_health}\n"
            f"  Sources: single={self.apis_single_source}, multi={self.apis_with_multiple_sources}\n"
            f"  Missing Contracts: {len(self.apis_missing_contract)}\n"
            f"  Missing Capabilities: {len(self.apis_missing_capabilities)}\n"
            f"  Stale Health: {len(self.apis_with_stale_health)}"
        )


class CoverageAuditor:
    """
    Audits coverage across catalog registry, contract registry, and health tracker.
    """

    def __init__(
        self,
        catalog_registry: ApiCatalogRegistry,
        contract_registry: ContractRegistry,
        health_tracker: Optional[ApiHealthTracker] = None,
    ) -> None:
        self.catalog_registry = catalog_registry
        self.contract_registry = contract_registry
        self.health_tracker = health_tracker

    def generate_report(self) -> CatalogCoverageReport:
        """Generate a complete coverage report."""
        now = time.time()
        records: List[ApiCatalogRecord] = []
        if self.catalog_registry is not None:
            records = self.catalog_registry.all()

        total_apis = len(records)
        catalog_ids = [r.catalog_id for r in records]

        # Total operations
        total_operations = 0
        if self.contract_registry is not None:
            try:
                total_operations = sum(len(c.operations) for c in self.contract_registry.all())
            except Exception:
                pass

        # Lifecycle state counts
        lifecycle_counts: Dict[str, int] = {}
        source_counts: Dict[str, int] = {}
        for r in records:
            ls = getattr(r.lifecycle_state, "value", str(r.lifecycle_state))
            lifecycle_counts[ls] = lifecycle_counts.get(ls, 0) + 1

            st = getattr(r.source_type, "value", str(r.source_type))
            source_counts[st] = source_counts.get(st, 0) + 1

        source_type_count = len(source_counts)

        # Contract validation coverage
        apis_with_contract = 0
        apis_missing_contract: List[str] = []
        for cid in catalog_ids:
            if self.contract_registry and self.contract_registry.is_contract_validated(cid):
                apis_with_contract += 1
            else:
                apis_missing_contract.append(cid)

        apis_without_contract = total_apis - apis_with_contract
        contract_validation_rate = (apis_with_contract / total_apis) if total_apis > 0 else 0.0

        # Capability resolution coverage
        apis_with_caps = 0
        apis_missing_caps: List[str] = []
        for r in records:
            cid = r.catalog_id
            has_caps = False
            # Check if lifecycle_state explicitly indicates capability resolved
            if getattr(r.lifecycle_state, "value", str(r.lifecycle_state)) == "capability_resolved":
                has_caps = True
            elif self.contract_registry:
                if hasattr(self.contract_registry, "validated_for_catalog"):
                    val_contracts = self.contract_registry.validated_for_catalog(cid)
                elif hasattr(self.contract_registry, "by_catalog_id"):
                    val_contracts = [
                        c for c in self.contract_registry.by_catalog_id(cid)
                        if getattr(c, "validation_status", None) == ContractValidationStatus.VALIDATED
                    ]
                else:
                    val_contracts = []
                has_caps = any(len(c.operations) > 0 for c in val_contracts)

            if has_caps:
                apis_with_caps += 1
            else:
                apis_missing_caps.append(cid)

        capability_resolution_rate = (apis_with_caps / total_apis) if total_apis > 0 else 0.0

        # Health tracking coverage
        if self.health_tracker is None:
            apis_with_health_observations = 0
            apis_never_observed = 0
            apis_healthy = 0
            apis_degraded = 0
            apis_unavailable = 0
            apis_unknown_health = 0
            apis_with_stale_health = []
        else:
            health_counts = self._count_health_states(catalog_ids)
            apis_healthy = health_counts.get("healthy", 0)
            apis_degraded = health_counts.get("degraded", 0)
            apis_unavailable = health_counts.get("unavailable", 0)
            apis_unknown_health = health_counts.get("unknown", 0)

            apis_with_stale_health = []
            obs_count = 0
            for cid in catalog_ids:
                h_rec = self.health_tracker.get_api_health(cid)
                if h_rec is not None and getattr(h_rec, "total_observations", 0) > 0:
                    obs_count += 1
                if h_rec is not None:
                    h_val = getattr(h_rec.health_state, "value", str(h_rec.health_state)).lower()
                    if h_val == "stale":
                        apis_with_stale_health.append(cid)

            apis_with_health_observations = obs_count
            apis_never_observed = max(0, total_apis - apis_with_health_observations)

        # Multi-source vs single source
        apis_multi = 0
        apis_single = 0
        if total_apis > 0:
            for r in records:
                prov = getattr(r, "provenance", {}) or {}
                sources = prov.get("sources", [])
                source_prov = prov.get("source_provenance", [])
                source_count = prov.get("source_count", 0)
                if (
                    (isinstance(sources, list) and len(sources) > 1)
                    or (isinstance(source_prov, list) and len(source_prov) > 1)
                    or (isinstance(source_count, int) and source_count > 1)
                ):
                    apis_multi += 1
                else:
                    apis_single += 1

        return CatalogCoverageReport(
            generated_at=now,
            total_apis=total_apis,
            total_operations=total_operations,
            apis_at_each_lifecycle_state=lifecycle_counts,
            apis_by_source_type=source_counts,
            source_type_count=source_type_count,
            apis_with_contract_validated=apis_with_contract,
            apis_without_contract=apis_without_contract,
            contract_validation_rate=contract_validation_rate,
            apis_with_capabilities_resolved=apis_with_caps,
            capability_resolution_rate=capability_resolution_rate,
            apis_with_health_observations=apis_with_health_observations,
            apis_never_observed=apis_never_observed,
            apis_healthy=apis_healthy,
            apis_degraded=apis_degraded,
            apis_unavailable=apis_unavailable,
            apis_unknown_health=apis_unknown_health,
            apis_missing_contract=apis_missing_contract,
            apis_missing_capabilities=apis_missing_caps,
            apis_with_stale_health=apis_with_stale_health,
            apis_with_multiple_sources=apis_multi,
            apis_single_source=apis_single,
        )

    def _count_health_states(self, catalog_ids: List[str]) -> Dict[str, int]:
        """Count health states for given catalog_ids using health_tracker."""
        counts: Dict[str, int] = {
            "healthy": 0,
            "degraded": 0,
            "unavailable": 0,
            "unknown": 0,
            "stale": 0,
        }
        if self.health_tracker is None:
            return counts

        for cid in catalog_ids:
            rec = self.health_tracker.get_api_health(cid)
            if rec is None:
                counts["unknown"] += 1
                continue
            st = getattr(rec.health_state, "value", str(rec.health_state)).lower()
            if st in ("rate_limited", "auth_failing", "degraded"):
                counts["degraded"] = counts.get("degraded", 0) + 1
            elif st in counts:
                counts[st] = counts.get(st, 0) + 1
            else:
                counts[st] = 1

        return counts
