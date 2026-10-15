"""
core/external_api/source_manual_registry.py
=============================================
NEMO Phase 22G -- Additional Catalog Sources: Manual API Registration Source

Enables manual API registration with atomic JSON manifest persistence.

Design & Constraints:
  - Manifest file: versioned JSON envelope {"version": "22g", "saved_at": float, "registrations": [...]}
  - Atomic write pattern (tmp file + replace)
  - Corrupt or invalid manifest safely discards or skips corrupt entries without raising
  - NO credentials accepted or stored anywhere
  - Thread-safe via threading.Lock()
  - CatalogSourceType: UNKNOWN (since MANUAL is not in frozen models.py enum)
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from core.external_api.catalog_fetcher import CatalogHttpFetcher
from core.external_api.contract_parser import ContractParser
from core.external_api.models import (
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    CorsPolicy,
    HttpsPolicy,
)
from core.external_api.normalizer import (
    make_catalog_id,
    normalize_api_name,
    normalize_category,
)
from core.external_api.source_base import (
    API_DISCOVERY_NEVER_EXECUTES,
    BaseCatalogSource,
    CatalogIngestionResult,
    SourceProvenanceRecord,
)

log = logging.getLogger("orbit.external_api.source_manual_registry")

_DEFAULT_MANIFEST_NAME = "manual_catalog.json"
_MANIFEST_VERSION = "22g"


@dataclass
class ManualRegistration:
    """
    Metadata for a manually registered API catalog entry.

    Invariants:
      - NO credentials or secret keys are stored.
    """

    registration_id: str
    name: str
    base_url: str
    auth_scheme: str = "none"
    description: Optional[str] = None
    contract_file_path: Optional[str] = None
    contract_url: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    registered_at: float = field(default_factory=time.time)
    registered_by: str = "user"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "registration_id": self.registration_id,
            "name": self.name,
            "base_url": self.base_url,
            "auth_scheme": self.auth_scheme,
            "description": self.description,
            "contract_file_path": self.contract_file_path,
            "contract_url": self.contract_url,
            "tags": list(self.tags),
            "registered_at": self.registered_at,
            "registered_by": self.registered_by,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ManualRegistration:
        return cls(
            registration_id=str(d.get("registration_id", "")),
            name=str(d.get("name", "")),
            base_url=str(d.get("base_url", "")),
            auth_scheme=str(d.get("auth_scheme", "none")),
            description=d.get("description"),
            contract_file_path=d.get("contract_file_path"),
            contract_url=d.get("contract_url"),
            tags=list(d.get("tags", [])),
            registered_at=float(d.get("registered_at", 0.0)),
            registered_by=str(d.get("registered_by", "user")),
        )


class ManualCatalogSource(BaseCatalogSource):
    """
    Catalog source for manually registered external APIs backed by a JSON manifest.
    """

    source_type: str = "manual"
    API_DISCOVERY_NEVER_EXECUTES: bool = True

    def __init__(
        self,
        manifest_path: Optional[Path] = None,
        contract_parser: Optional[ContractParser] = None,
        catalog_fetcher: Optional[CatalogHttpFetcher] = None,
        source_id: str = "manual_registry",
    ) -> None:
        if manifest_path is None:
            project_root = Path(__file__).resolve().parent.parent.parent
            data_dir = project_root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = data_dir / _DEFAULT_MANIFEST_NAME
        else:
            manifest_path = Path(manifest_path)

        self.manifest_path = manifest_path
        self.contract_parser = contract_parser or ContractParser()
        self.catalog_fetcher = catalog_fetcher or CatalogHttpFetcher()
        self.source_id = source_id

        self._lock = threading.Lock()
        self._registrations: Dict[str, ManualRegistration] = {}
        self._records: List[ApiCatalogRecord] = []
        self._provenance_records: List[SourceProvenanceRecord] = []

        # Load initial manifest if present
        for reg in self._load_manifest():
            self._registrations[reg.registration_id] = reg

    # -------------------------------------------------------------------------
    # Registration Management
    # -------------------------------------------------------------------------

    def register(
        self,
        name: str,
        base_url: str,
        auth_scheme: str = "none",
        description: Optional[str] = None,
        contract_file_path: Optional[str] = None,
        contract_url: Optional[str] = None,
        tags: Optional[List[str]] = None,
        registered_by: str = "user",
    ) -> ManualRegistration:
        """Register a new API entry and persist to manifest atomically."""
        reg_id = f"reg_{uuid.uuid4().hex[:12]}"
        reg = ManualRegistration(
            registration_id=reg_id,
            name=name,
            base_url=base_url,
            auth_scheme=auth_scheme,
            description=description,
            contract_file_path=contract_file_path,
            contract_url=contract_url,
            tags=list(tags or []),
            registered_at=time.time(),
            registered_by=registered_by,
        )

        with self._lock:
            self._registrations[reg_id] = reg
            self._save_manifest()

        log.info("[MANUAL_SOURCE] Registered API %r (id=%s)", name, reg_id)
        return reg

    def unregister(self, registration_id: str) -> bool:
        """Remove a registration by ID and update manifest atomically."""
        with self._lock:
            if registration_id in self._registrations:
                del self._registrations[registration_id]
                self._save_manifest()
                log.info("[MANUAL_SOURCE] Unregistered %s", registration_id)
                return True
        return False

    def list_registrations(self) -> List[ManualRegistration]:
        """Return all current registrations."""
        with self._lock:
            return list(self._registrations.values())

    # -------------------------------------------------------------------------
    # BaseCatalogSource Interface
    # -------------------------------------------------------------------------

    def discover(self) -> CatalogIngestionResult:
        """
        Produce ApiCatalogRecords from all manual registrations.
        Validates contract documents if attached (via local file or remote fetch).
        Never raises.
        """
        t0 = time.time()
        self._records = []
        self._provenance_records = []
        errors: List[str] = []

        registrations = self.list_registrations()
        records_discovered = len(registrations)

        for reg in registrations:
            try:
                record = self._registration_to_record(reg)
                if record is not None:
                    self._records.append(record)
                    content_hash = record.provenance.get("content_hash")
                    prov = SourceProvenanceRecord(
                        source_id=self.source_id,
                        source_type=self.source_type,
                        discovered_at=time.time(),
                        source_uri=(
                            reg.contract_url
                            or reg.contract_file_path
                            or reg.base_url
                        ),
                        content_hash=content_hash,
                        metadata={
                            "registration_id": reg.registration_id,
                            "registered_by": reg.registered_by,
                        },
                    )
                    self._provenance_records.append(prov)
                else:
                    errors.append(f"Could not convert registration {reg.registration_id} to record")
            except Exception as exc:
                err = f"Failed processing registration {reg.registration_id}: {type(exc).__name__}: {exc}"
                log.warning("[MANUAL_SOURCE] %s", err)
                errors.append(err)

        records_accepted = len(self._records)
        records_rejected = max(0, records_discovered - records_accepted)
        t1 = time.time()

        return CatalogIngestionResult(
            source_id=self.source_id,
            source_type=self.source_type,
            started_at=t0,
            completed_at=t1,
            records_discovered=records_discovered,
            records_accepted=records_accepted,
            records_rejected=records_rejected,
            errors=errors,
            provenance_records=list(self._provenance_records),
        )

    def get_records(self) -> List[ApiCatalogRecord]:
        """Return the records discovered during the last discover() pass."""
        return list(self._records)

    def health_check(self) -> bool:
        """Return True if manifest path is valid and accessible."""
        try:
            return self.manifest_path.parent.exists()
        except Exception:
            return False

    # -------------------------------------------------------------------------
    # Manifest Persistence (Atomic & Safe)
    # -------------------------------------------------------------------------

    def _load_manifest(self) -> List[ManualRegistration]:
        """Load registrations from manifest JSON. Discards corrupt files safely."""
        if not self.manifest_path.exists():
            return []

        try:
            raw = self.manifest_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:
            log.warning("[MANUAL_SOURCE] Manifest %s unreadable or corrupt: %s", self.manifest_path, exc)
            return []

        if not isinstance(data, dict):
            return []

        if data.get("version") != _MANIFEST_VERSION:
            log.warning(
                "[MANUAL_SOURCE] Manifest version mismatch (expected %s, got %s)",
                _MANIFEST_VERSION,
                data.get("version"),
            )
            return []

        raw_regs = data.get("registrations", [])
        if not isinstance(raw_regs, list):
            return []

        registrations: List[ManualRegistration] = []
        for item in raw_regs:
            if not isinstance(item, dict):
                continue
            try:
                registrations.append(ManualRegistration.from_dict(item))
            except Exception as exc:
                log.debug("[MANUAL_SOURCE] Skipping corrupt registration item: %s", exc)

        return registrations

    def _save_manifest(self) -> None:
        """Save registrations atomically via temp file replace."""
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.manifest_path.with_suffix(f".tmp_{uuid.uuid4().hex[:8]}")

        payload = {
            "version": _MANIFEST_VERSION,
            "saved_at": time.time(),
            "registrations": [r.to_dict() for r in self._registrations.values()],
        }

        try:
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp_path.replace(self.manifest_path)
        except Exception as exc:
            log.warning("[MANUAL_SOURCE] Failed saving manifest %s: %s", self.manifest_path, exc)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass

    # -------------------------------------------------------------------------
    # Record Conversion
    # -------------------------------------------------------------------------

    def _registration_to_record(self, reg: ManualRegistration) -> Optional[ApiCatalogRecord]:
        """Convert a ManualRegistration into an ApiCatalogRecord."""
        name = reg.name.strip()
        if not name:
            return None

        category = reg.tags[0] if reg.tags else "Manual"
        catalog_id = make_catalog_id(name, category)

        # Map declared auth scheme
        auth_map = {
            "none": ApiAuthScheme.NONE,
            "apikey": ApiAuthScheme.API_KEY,
            "api_key": ApiAuthScheme.API_KEY,
            "oauth": ApiAuthScheme.OAUTH,
            "oauth2": ApiAuthScheme.OAUTH,
            "user-agent": ApiAuthScheme.USER_AGENT,
            "x-mashape-key": ApiAuthScheme.X_MASHAPE,
        }
        auth_scheme = auth_map.get(reg.auth_scheme.strip().lower(), ApiAuthScheme.UNKNOWN)

        # HTTPS policy
        https_policy = HttpsPolicy.UNKNOWN
        if reg.base_url:
            if reg.base_url.lower().startswith("https://"):
                https_policy = HttpsPolicy.YES
            elif reg.base_url.lower().startswith("http://"):
                https_policy = HttpsPolicy.NO

        content_hash: Optional[str] = None
        has_contract = bool(reg.contract_file_path or reg.contract_url)
        contract_url: Optional[str] = None

        # Inspect contract if available locally or via URL
        if reg.contract_file_path:
            p = Path(reg.contract_file_path)
            if p.exists():
                try:
                    raw_bytes = p.read_bytes()
                    content_hash = hashlib.sha256(raw_bytes).hexdigest()
                    contract_url = f"file://{p.resolve().as_posix()}"
                except Exception:
                    pass
        elif reg.contract_url:
            contract_url = reg.contract_url
            if self.catalog_fetcher:
                fetch_res = self.catalog_fetcher.fetch(reg.contract_url)
                if fetch_res.success and fetch_res.content:
                    content_hash = hashlib.sha256(fetch_res.content).hexdigest()

        return ApiCatalogRecord(
            catalog_id=catalog_id,
            name=name,
            normalized_name=normalize_api_name(name),
            description=reg.description or "",
            category=category,
            normalized_category=normalize_category(category),
            source_type=CatalogSourceType.UNKNOWN,  # models.py does not define MANUAL enum
            documentation_url=None,
            base_url=reg.base_url,
            auth_scheme=auth_scheme,
            auth_raw=reg.auth_scheme,
            https=https_policy,
            cors=CorsPolicy.UNKNOWN,
            has_contract=has_contract,
            contract_url=contract_url,
            lifecycle_state=CatalogLifecycleState.PARSED,
            provenance={
                "registration_id": reg.registration_id,
                "registered_by": reg.registered_by,
                "registered_at": reg.registered_at,
                "source": "manual",
                "content_hash": content_hash,
            },
            discovered_at=reg.registered_at,
            catalog_version="22g",
            tags=list(reg.tags),
        )
