"""
core/external_api/source_local_files.py
=========================================
NEMO Phase 22G -- Additional Catalog Sources: Local OpenAPI/Swagger File Discovery

Discovers OpenAPI spec files (.yaml, .yml, .json) from local directories and files.

Design & Constraints:
  - MAX_FILE_SIZE_BYTES = 2MB (matches ContractParser)
  - MAX_SCAN_DEPTH = 5
  - SUPPORTED_EXTENSIONS = {".yaml", ".yml", ".json"}
  - Each file: read bytes, compute SHA-256 content_hash, parse spec metadata
  - Extract name, base_url, auth_scheme from spec
  - Call ContractParser.parse() to validate contract structure
  - Create ApiCatalogRecord with source_type=CatalogSourceType.LOCAL_FILE
  - Catch all parsing and IO failures; never raise from discover()
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union

import yaml

from core.external_api.contract_models import ContractValidationStatus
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

log = logging.getLogger("orbit.external_api.source_local_files")

MAX_FILE_SIZE_BYTES: int = 2 * 1024 * 1024  # 2 MB
MAX_SCAN_DEPTH: int = 5
SUPPORTED_EXTENSIONS: Set[str] = {".yaml", ".yml", ".json"}


class LocalFilesCatalogSource(BaseCatalogSource):
    """
    Catalog source adapter that scans local filesystem paths for OpenAPI / Swagger specs.

    Invariants:
      - API_DISCOVERY_NEVER_EXECUTES = True
      - Never executes or makes network requests
      - Never raises from discover()
      - Lifecycle state capped at PARSED
    """

    source_type: str = "local_file"
    API_DISCOVERY_NEVER_EXECUTES: bool = True

    def __init__(
        self,
        scan_paths: Union[str, Path, List[Union[str, Path]]],
        contract_parser: Optional[ContractParser] = None,
        max_depth: int = MAX_SCAN_DEPTH,
        max_file_size_bytes: int = MAX_FILE_SIZE_BYTES,
        source_id: str = "local_files",
    ) -> None:
        if isinstance(scan_paths, (str, Path)):
            self._scan_paths = [Path(scan_paths)]
        else:
            self._scan_paths = [Path(p) for p in scan_paths]

        self.contract_parser = contract_parser or ContractParser()
        self.max_depth = max_depth
        self.max_file_size_bytes = max_file_size_bytes
        self.source_id = source_id

        self._records: List[ApiCatalogRecord] = []
        self._provenance_records: List[SourceProvenanceRecord] = []

    def discover(self) -> CatalogIngestionResult:
        """
        Scan paths, discover OpenAPI specs, parse them, and produce ApiCatalogRecords.
        Never raises.
        """
        t0 = time.time()
        self._records = []
        self._provenance_records = []
        errors: List[str] = []

        candidate_files: List[Path] = []
        for scan_path in self._scan_paths:
            try:
                candidate_files.extend(self._scan_path(scan_path, 0))
            except Exception as exc:
                err = f"Failed scanning path {scan_path}: {exc}"
                log.warning("[LOCAL_FILES] %s", err)
                errors.append(err)

        records_discovered = len(candidate_files)

        for file_path in candidate_files:
            try:
                record = self._parse_file(file_path)
                if record is not None:
                    self._records.append(record)
                    content_hash = record.provenance.get("content_hash")
                    prov = SourceProvenanceRecord(
                        source_id=self.source_id,
                        source_type=self.source_type,
                        discovered_at=time.time(),
                        source_uri=str(file_path.resolve()),
                        content_hash=content_hash,
                        metadata={
                            "file_size": record.provenance.get("file_size", 0),
                            "format": record.provenance.get("format", "unknown"),
                        },
                    )
                    self._provenance_records.append(prov)
                else:
                    errors.append(f"Could not parse valid API spec from {file_path}")
            except Exception as exc:
                err = f"Exception parsing {file_path}: {type(exc).__name__}: {exc}"
                log.warning("[LOCAL_FILES] %s", err)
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
        """Check if any of the configured scan paths exist."""
        return any(p.exists() for p in self._scan_paths)

    # -------------------------------------------------------------------------
    # Internal Scanning & Parsing
    # -------------------------------------------------------------------------

    def _scan_path(self, path: Path, current_depth: int) -> List[Path]:
        """Recursively scan filesystem for supported OpenAPI spec files up to max_depth."""
        if current_depth > self.max_depth:
            return []

        if not path.exists():
            return []

        if path.is_file():
            if path.suffix.lower() in SUPPORTED_EXTENSIONS:
                return [path]
            return []

        if path.is_dir():
            found: List[Path] = []
            try:
                for entry in sorted(path.iterdir()):
                    if entry.is_file() and entry.suffix.lower() in SUPPORTED_EXTENSIONS:
                        found.append(entry)
                    elif entry.is_dir() and not entry.name.startswith("."):
                        found.extend(self._scan_path(entry, current_depth + 1))
            except (PermissionError, OSError) as exc:
                log.warning("[LOCAL_FILES] Error reading directory %s: %s", path, exc)
            return found

        return []

    def _parse_file(self, file_path: Path) -> Optional[ApiCatalogRecord]:
        """Read and parse a spec file into an ApiCatalogRecord."""
        try:
            stat = file_path.stat()
            if stat.st_size > self.max_file_size_bytes:
                log.warning(
                    "[LOCAL_FILES] File %s exceeds max size %d bytes (%d bytes)",
                    file_path,
                    self.max_file_size_bytes,
                    stat.st_size,
                )
                return None

            raw_bytes = file_path.read_bytes()
            content_hash = hashlib.sha256(raw_bytes).hexdigest()
            text = raw_bytes.decode("utf-8", errors="replace")

            # Try parsing raw spec dict
            doc: Optional[Dict[str, Any]] = None
            if file_path.suffix.lower() == ".json":
                try:
                    doc = json.loads(text)
                except Exception:
                    pass

            if doc is None:
                try:
                    doc = yaml.safe_load(text)
                except Exception:
                    pass

            if not isinstance(doc, dict):
                log.debug("[LOCAL_FILES] Root element of %s is not a dict", file_path)
                return None

            metadata = self._extract_api_metadata(doc)
            name = metadata.get("name") or file_path.stem

            # Run ContractParser for contract validation
            contract_record = self.contract_parser.parse(
                content=text,
                catalog_id=make_catalog_id(name),
                source_path=str(file_path),
            )

            # If ContractParser marked it INVALID or UNSUPPORTED, reject
            if contract_record.validation_status in (
                ContractValidationStatus.INVALID,
                ContractValidationStatus.UNSUPPORTED,
                ContractValidationStatus.UNAVAILABLE,
            ):
                log.warning(
                    "[LOCAL_FILES] Contract validation failed for %s: %s",
                    file_path,
                    contract_record.validation_errors,
                )
                return None

            # Base URL resolution
            base_url = metadata.get("base_url")
            if not base_url and contract_record.server_urls:
                base_url = contract_record.server_urls[0]

            # Description resolution
            description = (
                metadata.get("description")
                or contract_record.api_description
                or ""
            )

            auth_scheme = metadata.get("auth_scheme", ApiAuthScheme.UNKNOWN)
            tags = metadata.get("tags", [])
            category = tags[0] if tags else "Local"

            catalog_id = make_catalog_id(name, category)

            # Determine HTTPS policy from base_url
            https_policy = HttpsPolicy.UNKNOWN
            if base_url:
                if base_url.lower().startswith("https://"):
                    https_policy = HttpsPolicy.YES
                elif base_url.lower().startswith("http://"):
                    https_policy = HttpsPolicy.NO

            return ApiCatalogRecord(
                catalog_id=catalog_id,
                name=name,
                normalized_name=normalize_api_name(name),
                description=description,
                category=category,
                normalized_category=normalize_category(category),
                source_type=CatalogSourceType.LOCAL_FILE,
                documentation_url=None,
                base_url=base_url,
                auth_scheme=auth_scheme,
                auth_raw=metadata.get("auth_raw"),
                https=https_policy,
                cors=CorsPolicy.UNKNOWN,
                has_contract=True,
                contract_url=f"file://{file_path.resolve().as_posix()}",
                lifecycle_state=CatalogLifecycleState.PARSED,
                provenance={
                    "file_path": str(file_path.resolve()),
                    "content_hash": content_hash,
                    "file_size": len(raw_bytes),
                    "source": "local_file",
                    "format": getattr(contract_record.format, "value", "unknown"),
                    "operations_count": len(contract_record.operations),
                },
                discovered_at=time.time(),
                catalog_version="22g",
                tags=tags,
            )

        except Exception as exc:
            log.warning("[LOCAL_FILES] Failed parsing %s: %s", file_path, exc)
            return None

    def _extract_api_metadata(self, parsed_spec_dict: Dict[str, Any]) -> Dict[str, Any]:
        """
        Extract name, base_url, auth_scheme, and tags from OpenAPI 3.x or Swagger 2.x dict.
        """
        meta: Dict[str, Any] = {
            "name": "",
            "description": "",
            "base_url": None,
            "auth_scheme": ApiAuthScheme.NONE,
            "auth_raw": None,
            "tags": [],
        }

        info = parsed_spec_dict.get("info", {})
        if isinstance(info, dict):
            meta["name"] = info.get("title", "").strip()
            meta["description"] = info.get("description", "").strip()

        # Extract tags
        raw_tags = parsed_spec_dict.get("tags", [])
        if isinstance(raw_tags, list):
            tags_list = []
            for t in raw_tags:
                if isinstance(t, dict) and "name" in t:
                    tags_list.append(str(t["name"]))
                elif isinstance(t, str):
                    tags_list.append(t)
            meta["tags"] = tags_list

        is_oas3 = "openapi" in parsed_spec_dict
        is_swagger2 = parsed_spec_dict.get("swagger") == "2.0" or "swagger" in parsed_spec_dict

        if is_oas3:
            # Base URL: servers[0].url
            servers = parsed_spec_dict.get("servers", [])
            if isinstance(servers, list) and servers:
                s0 = servers[0]
                if isinstance(s0, dict) and "url" in s0:
                    meta["base_url"] = str(s0["url"]).strip()

            # Security: components.securitySchemes
            components = parsed_spec_dict.get("components", {})
            if isinstance(components, dict):
                sec_schemes = components.get("securitySchemes", {})
                if isinstance(sec_schemes, dict) and sec_schemes:
                    meta["auth_scheme"], meta["auth_raw"] = self._map_auth_schemes(sec_schemes)
                else:
                    meta["auth_scheme"] = ApiAuthScheme.NONE

        elif is_swagger2:
            # Base URL: host + basePath
            host = parsed_spec_dict.get("host", "").strip()
            base_path = parsed_spec_dict.get("basePath", "").strip()
            schemes = parsed_spec_dict.get("schemes", [])
            if isinstance(schemes, list) and schemes:
                scheme = "https" if "https" in schemes else schemes[0]
            else:
                scheme = "https"

            if host:
                if not base_path.startswith("/") and base_path:
                    base_path = "/" + base_path
                meta["base_url"] = f"{scheme}://{host}{base_path}"
            elif base_path:
                meta["base_url"] = base_path

            # Security: securityDefinitions
            sec_defs = parsed_spec_dict.get("securityDefinitions", {})
            if isinstance(sec_defs, dict) and sec_defs:
                meta["auth_scheme"], meta["auth_raw"] = self._map_auth_schemes(sec_defs)
            else:
                meta["auth_scheme"] = ApiAuthScheme.NONE

        return meta

    def _map_auth_schemes(self, schemes_dict: Dict[str, Any]) -> tuple[ApiAuthScheme, Optional[str]]:
        """Map security scheme definition dict to ApiAuthScheme and raw summary string."""
        raw_types = []
        best_scheme = ApiAuthScheme.UNKNOWN

        for name, defn in schemes_dict.items():
            if not isinstance(defn, dict):
                continue
            stype = defn.get("type", "").lower()
            raw_types.append(f"{name}:{stype}")

            if stype == "apikey":
                best_scheme = ApiAuthScheme.API_KEY
            elif stype in ("oauth2", "openidconnect"):
                if best_scheme != ApiAuthScheme.API_KEY:
                    best_scheme = ApiAuthScheme.OAUTH
            elif stype == "http":
                sub_scheme = defn.get("scheme", "").lower()
                if sub_scheme in ("bearer", "basic"):
                    best_scheme = ApiAuthScheme.API_KEY
                elif best_scheme == ApiAuthScheme.UNKNOWN:
                    best_scheme = ApiAuthScheme.API_KEY
            elif stype == "basic":
                best_scheme = ApiAuthScheme.API_KEY

        raw_str = ", ".join(raw_types) if raw_types else None
        return best_scheme, raw_str
