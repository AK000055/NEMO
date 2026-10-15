"""
tests/test_phase22g_sources.py
================================
NEMO Phase 22G -- Additional Catalog Sources Test Suite

Test Groups:
  Group A: BaseCatalogSource and SourceProvenanceRecord models
  Group B: LocalFilesCatalogSource directory scanning and limits
  Group C: LocalFilesCatalogSource spec parsing (OAS 3.x, Swagger 2.x)
  Group D: CatalogHttpFetcher URL validation, security, and timeouts
  Group E: CatalogHttpFetcher redirect security and boundaries
  Group F: ManualCatalogSource registration and manifest persistence
  Group G: ManualCatalogSource discovery and record conversion
  Group H: CoverageAuditor contract and capability metrics
  Group I: CoverageAuditor health metrics and multi-source reporting
  Group J: CatalogIngestionManager multi-source orchestration
  Group K: CatalogIngestionManager deduplication, conflict resolution, and provenance

All tests use mocks for external network calls and temporary directories for filesystem I/O.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from core.external_api.catalog_fetcher import (
    API_DISCOVERY_NEVER_EXECUTES as FETCHER_DISCOVERY_NEVER_EXECUTES,
    CONNECT_TIMEOUT_S,
    MAX_REDIRECTS,
    MAX_RESPONSE_SIZE_BYTES,
    READ_TIMEOUT_S,
    CatalogHttpFetcher,
    FetchResult,
)
from core.external_api.catalog_ingestion_manager import (
    CatalogIngestionManager,
    MultiSourceIngestionResult,
    ProvenanceMergeRecord,
)
from core.external_api.contract_models import (
    ApiContractRecord,
    ApiOperation,
    ContractFormat,
    ContractValidationStatus,
)
from core.external_api.contract_parser import ContractParser
from core.external_api.contract_registry import ContractRegistry
from core.external_api.health_models import (
    ApiHealthRecord,
    CircuitState,
    HealthState,
    LearningState,
)
from core.external_api.health_tracker import ApiHealthTracker
from core.external_api.models import (
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    HttpsPolicy,
)
from core.external_api.network_policy import NetworkSecurityPolicy, NetworkValidationResult
from core.external_api.registry import ApiCatalogRegistry
from core.external_api.source_base import (
    API_DISCOVERY_NEVER_EXECUTES,
    BaseCatalogSource,
    CatalogIngestionResult,
    SourceProvenanceRecord,
)
from core.external_api.source_coverage import CatalogCoverageReport, CoverageAuditor
from core.external_api.source_local_files import (
    MAX_FILE_SIZE_BYTES,
    MAX_SCAN_DEPTH,
    LocalFilesCatalogSource,
)
from core.external_api.source_manual_registry import (
    ManualCatalogSource,
    ManualRegistration,
)

# =============================================================================
# Fixtures & Sample Contract Strings
# =============================================================================

SAMPLE_OAS3_YAML = """
openapi: '3.0.0'
info:
  title: Test Animals API
  version: '1.0.0'
  description: An API for testing animal observations
servers:
  - url: https://api.animals.test/v1
paths:
  /animals:
    get:
      summary: List animals
      operationId: listAnimals
      responses:
        '200':
          description: OK
components:
  securitySchemes:
    ApiKeyAuth:
      type: apiKey
      name: X-API-Key
      in: header
"""

SAMPLE_OAS3_JSON = json.dumps({
    "openapi": "3.0.1",
    "info": {
        "title": "Weather Service",
        "version": "2.0.0",
        "description": "Real-time weather data",
    },
    "servers": [{"url": "https://api.weather.test/v2"}],
    "paths": {
        "/current": {
            "get": {
                "summary": "Current conditions",
                "operationId": "getCurrentWeather",
                "responses": {"200": {"description": "OK"}},
            }
        }
    },
    "components": {
        "securitySchemes": {
            "OAuthFlow": {
                "type": "oauth2",
                "flows": {"clientCredentials": {"tokenUrl": "https://auth.weather.test/token"}},
            }
        }
    },
})

SAMPLE_SWAGGER2_YAML = """
swagger: '2.0'
info:
  title: Legacy Orders API
  version: '1.0.0'
  description: Order management system
host: orders.legacy.test
basePath: /api/v1
schemes:
  - https
paths:
  /orders:
    get:
      summary: List orders
      operationId: listOrders
      responses:
        200:
          description: OK
securityDefinitions:
  basicAuth:
    type: basic
"""

SAMPLE_SWAGGER2_JSON = json.dumps({
    "swagger": "2.0",
    "info": {
        "title": "Inventory System",
        "version": "0.9.0",
        "description": "Stock lookup",
    },
    "host": "inventory.test",
    "basePath": "/v1",
    "schemes": ["http"],
    "paths": {
        "/stock": {
            "get": {
                "summary": "Stock count",
                "operationId": "getStock",
                "responses": {"200": {"description": "OK"}},
            }
        }
    },
})


# =============================================================================
# Group A: BaseCatalogSource and SourceProvenanceRecord Models
# =============================================================================

class DummyCatalogSource(BaseCatalogSource):
    source_type = "dummy"
    source_id = "dummy_1"

    def discover(self) -> CatalogIngestionResult:
        return CatalogIngestionResult(
            source_id=self.source_id,
            source_type=self.source_type,
            started_at=100.0,
            completed_at=100.05,
            records_discovered=1,
            records_accepted=1,
            records_rejected=0,
            provenance_records=[],
        )

    def get_records(self) -> list:
        return []


def test_api_discovery_never_executes_constant():
    assert API_DISCOVERY_NEVER_EXECUTES is True
    assert FETCHER_DISCOVERY_NEVER_EXECUTES is True
    assert BaseCatalogSource.API_DISCOVERY_NEVER_EXECUTES is True


def test_source_provenance_record_creation_and_to_dict():
    now = time.time()
    prov = SourceProvenanceRecord(
        source_id="src_1",
        source_type="local_file",
        discovered_at=now,
        source_uri="file:///path/to/spec.yaml",
        content_hash="abc123hash",
        metadata={"file_size": 1024},
    )
    assert prov.source_id == "src_1"
    d = prov.to_dict()
    assert d["source_id"] == "src_1"
    assert d["source_type"] == "local_file"
    assert d["content_hash"] == "abc123hash"
    assert d["metadata"]["file_size"] == 1024


def test_source_provenance_record_from_dict():
    d = {
        "source_id": "src_2",
        "source_type": "manual",
        "discovered_at": 1700000000.0,
        "source_uri": "https://api.test/spec",
        "content_hash": "hash456",
        "metadata": {"tag": "v1"},
    }
    rec = SourceProvenanceRecord.from_dict(d)
    assert rec.source_id == "src_2"
    assert rec.discovered_at == 1700000000.0
    assert rec.metadata == {"tag": "v1"}


def test_source_provenance_record_strips_credentials():
    prov = SourceProvenanceRecord(
        source_id="src_sec",
        source_type="test",
        discovered_at=time.time(),
        source_uri="https://api.test",
        metadata={
            "safe_tag": "ok",
            "api_key": "secret123",
            "token": "bearerABC",
            "password": "pass",
            "authorization": "Bearer XYZ",
        },
    )
    assert "safe_tag" in prov.metadata
    assert "api_key" not in prov.metadata
    assert "token" not in prov.metadata
    assert "password" not in prov.metadata
    assert "authorization" not in prov.metadata


def test_catalog_ingestion_result_creation_and_elapsed_ms():
    res = CatalogIngestionResult(
        source_id="src_test",
        source_type="test_type",
        started_at=10.0,
        completed_at=10.25,
        records_discovered=10,
        records_accepted=8,
        records_rejected=2,
        errors=["File 9 invalid", "File 10 missing"],
    )
    assert res.records_discovered == 10
    assert res.records_accepted == 8
    assert res.records_rejected == 2
    assert abs(res.elapsed_ms - 250.0) < 1e-3


def test_catalog_ingestion_result_serialization():
    prov = SourceProvenanceRecord(
        source_id="src_test",
        source_type="test",
        discovered_at=10.0,
        source_uri="uri_1",
    )
    res = CatalogIngestionResult(
        source_id="src_test",
        source_type="test",
        started_at=10.0,
        completed_at=11.0,
        records_discovered=1,
        records_accepted=1,
        records_rejected=0,
        errors=[],
        provenance_records=[prov],
    )
    d = res.to_dict()
    assert d["source_id"] == "src_test"
    assert len(d["provenance_records"]) == 1

    restored = CatalogIngestionResult.from_dict(d)
    assert restored.source_id == "src_test"
    assert restored.records_accepted == 1
    assert len(restored.provenance_records) == 1
    assert restored.provenance_records[0].source_uri == "uri_1"


def test_base_catalog_source_subclass_defaults():
    dummy = DummyCatalogSource()
    assert dummy.health_check() is True
    meta = dummy.metadata()
    assert meta["source_id"] == "dummy_1"
    assert meta["source_type"] == "dummy"
    assert meta["discovery_never_executes"] is True


def test_base_catalog_source_abstract_methods():
    class IncompleteSource(BaseCatalogSource):
        pass

    with pytest.raises(TypeError):
        IncompleteSource()


# =============================================================================
# Group B: LocalFilesCatalogSource Directory Scanning & Limits
# =============================================================================

def test_local_files_discover_empty_directory():
    with tempfile.TemporaryDirectory() as tmpdir:
        src = LocalFilesCatalogSource(scan_paths=tmpdir)
        res = src.discover()
        assert res.records_discovered == 0
        assert res.records_accepted == 0
        assert res.records_rejected == 0
        assert len(src.get_records()) == 0


def test_local_files_discover_supported_extensions():
    with tempfile.TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        (d / "spec1.yaml").write_text(SAMPLE_OAS3_YAML, encoding="utf-8")
        (d / "spec2.json").write_text(SAMPLE_OAS3_JSON, encoding="utf-8")
        (d / "spec3.yml").write_text(SAMPLE_SWAGGER2_YAML, encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=d)
        res = src.discover()
        assert res.records_discovered == 3
        assert res.records_accepted == 3
        assert res.records_rejected == 0
        assert len(src.get_records()) == 3


def test_local_files_ignores_unsupported_extensions():
    with tempfile.TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        (d / "spec.yaml").write_text(SAMPLE_OAS3_YAML, encoding="utf-8")
        (d / "readme.txt").write_text("Hello", encoding="utf-8")
        (d / "spec.xml").write_text("<xml/>", encoding="utf-8")
        (d / "notes.md").write_text("# Notes", encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=d)
        res = src.discover()
        assert res.records_discovered == 1
        assert res.records_accepted == 1


def test_local_files_respects_max_scan_depth():
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        curr = base
        # Create 7 levels of nesting
        for i in range(7):
            curr = curr / f"level_{i}"
            curr.mkdir()
        (curr / "deep_spec.yaml").write_text(SAMPLE_OAS3_YAML, encoding="utf-8")

        # max_depth = 3 should NOT reach level 7
        src = LocalFilesCatalogSource(scan_paths=base, max_depth=3)
        res = src.discover()
        assert res.records_discovered == 0

        # max_depth = 8 SHOULD reach it
        src2 = LocalFilesCatalogSource(scan_paths=base, max_depth=8)
        res2 = src2.discover()
        assert res2.records_discovered == 1


def test_local_files_respects_max_file_size():
    with tempfile.TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        big_file = d / "oversized.yaml"
        # Write 2.5MB
        big_file.write_bytes(b"openapi: 3.0.0\n" + b" " * (int(2.5 * 1024 * 1024)))

        src = LocalFilesCatalogSource(scan_paths=d, max_file_size_bytes=MAX_FILE_SIZE_BYTES)
        res = src.discover()
        assert res.records_discovered == 1
        assert res.records_accepted == 0
        assert res.records_rejected == 1


def test_local_files_handles_corrupt_files_gracefully():
    with tempfile.TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        (d / "corrupt.json").write_text("{this is not valid json:", encoding="utf-8")
        (d / "corrupt.yaml").write_text(":\n  - invalid:: yaml::", encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=d)
        res = src.discover()
        assert res.records_discovered == 2
        assert res.records_accepted == 0
        assert res.records_rejected == 2
        assert len(res.errors) >= 1


def test_local_files_health_check():
    with tempfile.TemporaryDirectory() as tmpdir:
        src = LocalFilesCatalogSource(scan_paths=tmpdir)
        assert src.health_check() is True

        non_existent = Path(tmpdir) / "does_not_exist"
        src2 = LocalFilesCatalogSource(scan_paths=non_existent)
        assert src2.health_check() is False


def test_local_files_never_raises_on_nonexistent_paths():
    src = LocalFilesCatalogSource(scan_paths="/invalid/path/that/does/not/exist")
    res = src.discover()
    assert res.records_discovered == 0
    assert res.records_accepted == 0
    assert res.records_rejected == 0


# =============================================================================
# Group C: LocalFilesCatalogSource Spec Parsing (OAS 3.x, Swagger 2.x)
# =============================================================================

def test_parse_oas3_yaml_spec():
    with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "spec.yaml"
        p.write_text(SAMPLE_OAS3_YAML, encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=p)
        res = src.discover()
        assert res.records_accepted == 1
        record = src.get_records()[0]
        assert record.name == "Test Animals API"
        assert record.base_url == "https://api.animals.test/v1"
        assert record.auth_scheme == ApiAuthScheme.API_KEY
        assert record.https == HttpsPolicy.YES
        assert record.has_contract is True
        assert record.source_type == CatalogSourceType.LOCAL_FILE
        assert record.lifecycle_state == CatalogLifecycleState.PARSED


def test_parse_oas3_json_spec():
    with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "weather.json"
        p.write_text(SAMPLE_OAS3_JSON, encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=p)
        res = src.discover()
        assert res.records_accepted == 1
        record = src.get_records()[0]
        assert record.name == "Weather Service"
        assert record.base_url == "https://api.weather.test/v2"
        assert record.auth_scheme == ApiAuthScheme.OAUTH
        assert record.description == "Real-time weather data"


def test_parse_swagger2_yaml_spec():
    with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "orders.yaml"
        p.write_text(SAMPLE_SWAGGER2_YAML, encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=p)
        res = src.discover()
        assert res.records_accepted == 1
        record = src.get_records()[0]
        assert record.name == "Legacy Orders API"
        assert record.base_url == "https://orders.legacy.test/api/v1"
        assert record.auth_scheme == ApiAuthScheme.API_KEY


def test_parse_swagger2_json_spec():
    with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "inventory.json"
        p.write_text(SAMPLE_SWAGGER2_JSON, encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=p)
        res = src.discover()
        assert res.records_accepted == 1
        record = src.get_records()[0]
        assert record.name == "Inventory System"
        assert record.base_url == "http://inventory.test/v1"
        assert record.https == HttpsPolicy.NO
        assert record.auth_scheme == ApiAuthScheme.NONE


def test_extract_auth_schemes_oas3_apikey():
    src = LocalFilesCatalogSource(scan_paths=[])
    spec = {
        "openapi": "3.0.0",
        "components": {
            "securitySchemes": {
                "KeyHeader": {"type": "apiKey", "in": "header"}
            }
        }
    }
    meta = src._extract_api_metadata(spec)
    assert meta["auth_scheme"] == ApiAuthScheme.API_KEY


def test_extract_auth_schemes_oas3_oauth2():
    src = LocalFilesCatalogSource(scan_paths=[])
    spec = {
        "openapi": "3.0.0",
        "components": {
            "securitySchemes": {
                "OAuth2": {"type": "oauth2"}
            }
        }
    }
    meta = src._extract_api_metadata(spec)
    assert meta["auth_scheme"] == ApiAuthScheme.OAUTH


def test_extract_auth_schemes_swagger2():
    src = LocalFilesCatalogSource(scan_paths=[])
    spec = {
        "swagger": "2.0",
        "securityDefinitions": {
            "apiKeyAuth": {"type": "apiKey"}
        }
    }
    meta = src._extract_api_metadata(spec)
    assert meta["auth_scheme"] == ApiAuthScheme.API_KEY


def test_catalog_record_properties_and_lifecycle_state():
    with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "test.yaml"
        p.write_text(SAMPLE_OAS3_YAML, encoding="utf-8")

        src = LocalFilesCatalogSource(scan_paths=p)
        src.discover()
        rec = src.get_records()[0]
        assert rec.lifecycle_state == CatalogLifecycleState.PARSED
        assert rec.supports_https() is True
        assert rec.requires_auth() is True
        assert "content_hash" in rec.provenance


# =============================================================================
# Group D: CatalogHttpFetcher URL Validation, Security & Timeouts
# =============================================================================

def test_fetcher_validates_url_with_policy():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://api.example.com/spec.yaml", resolved_ip="93.184.216.34"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/yaml"}
        mock_resp.iter_content.return_value = [b"openapi: 3.0.0"]
        mock_get.return_value = mock_resp

        result = fetcher.fetch("https://api.example.com/spec.yaml")
        assert result.success is True
        assert result.content == b"openapi: 3.0.0"
        mock_policy.validate_url.assert_called_once_with("https://api.example.com/spec.yaml")


def test_fetcher_rejects_ssrf_and_disallowed_urls():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=False,
        url="http://169.254.169.254/latest/meta-data",
        denial_reason="Forbidden link-local / cloud metadata address",
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        result = fetcher.fetch("http://169.254.169.254/latest/meta-data")
        assert result.success is False
        assert "Network policy denial" in result.error_message
        mock_get.assert_not_called()


def test_fetcher_no_credentials_sent():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://api.example.com/spec", resolved_ip="1.2.3.4"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.iter_content.return_value = [b"{}"]
        mock_get.return_value = mock_resp

        fetcher.fetch("https://api.example.com/spec")
        kwargs = mock_get.call_args[1]
        sent_headers = kwargs.get("headers", {})
        assert "Authorization" not in sent_headers
        assert "api-key" not in sent_headers
        assert kwargs.get("verify") is True


def test_fetcher_successful_fetch():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/openapi.yaml", resolved_ip="1.2.3.4"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/yaml"}
        mock_resp.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_get.return_value = mock_resp

        res = fetcher.fetch("https://example.com/openapi.yaml")
        assert res.success is True
        assert res.content == b"chunk1chunk2"
        assert res.status_code == 200
        assert res.error_message is None


def test_fetcher_http_error_response():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/notfound.yaml", resolved_ip="1.2.3.4"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.headers = {"Content-Type": "text/html"}
        mock_get.return_value = mock_resp

        res = fetcher.fetch("https://example.com/notfound.yaml")
        assert res.success is False
        assert res.status_code == 404
        assert "HTTP 404" in res.error_message


def test_fetcher_network_exception_handling():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/timeout", resolved_ip="1.2.3.4"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get", side_effect=requests.exceptions.ConnectTimeout("Timed out")):
        res = fetcher.fetch("https://example.com/timeout")
        assert res.success is False
        assert "ConnectTimeout" in res.error_message


def test_fetcher_enforces_max_response_size():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/huge.json", resolved_ip="1.2.3.4"
    )
    # Limit to 100 bytes
    fetcher = CatalogHttpFetcher(network_policy=mock_policy, max_response_size_bytes=100)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        # 3 chunks of 50 bytes = 150 bytes > 100
        mock_resp.iter_content.return_value = [b"a" * 50, b"b" * 50, b"c" * 50]
        mock_get.return_value = mock_resp

        res = fetcher.fetch("https://example.com/huge.json")
        assert res.success is False
        assert "exceeded maximum limit" in res.error_message


def test_fetcher_elapsed_ms_and_resolved_ip():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/spec", resolved_ip="192.0.2.1"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.iter_content.return_value = [b"{}"]
        mock_get.return_value = mock_resp

        res = fetcher.fetch("https://example.com/spec")
        assert res.elapsed_ms >= 0.0
        assert res.resolved_ip == "192.0.2.1"


# =============================================================================
# Group E: CatalogHttpFetcher Redirect Security & Boundaries
# =============================================================================

def test_fetcher_follows_allowed_redirect():
    mock_policy = MagicMock()
    mock_policy.validate_url.side_effect = [
        NetworkValidationResult(allowed=True, url="https://example.com/redirect", resolved_ip="1.1.1.1"),
        NetworkValidationResult(allowed=True, url="https://example.com/final.yaml", resolved_ip="1.1.1.2"),
    ]
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    resp_redirect = MagicMock()
    resp_redirect.status_code = 302
    resp_redirect.headers = {"Location": "https://example.com/final.yaml"}

    resp_final = MagicMock()
    resp_final.status_code = 200
    resp_final.headers = {"Content-Type": "application/yaml"}
    resp_final.iter_content.return_value = [b"openapi: 3.0.0"]

    with patch("requests.get", side_effect=[resp_redirect, resp_final]):
        res = fetcher.fetch("https://example.com/redirect")
        assert res.success is True
        assert res.content == b"openapi: 3.0.0"
        assert res.redirect_count == 1


def test_fetcher_rejects_redirect_to_disallowed_target():
    mock_policy = MagicMock()
    mock_policy.validate_url.side_effect = [
        NetworkValidationResult(allowed=True, url="https://example.com/redirect", resolved_ip="1.1.1.1"),
        NetworkValidationResult(
            allowed=False,
            url="http://127.0.0.1/admin",
            denial_reason="Loopback address denied",
        ),
    ]
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    resp_redirect = MagicMock()
    resp_redirect.status_code = 301
    resp_redirect.headers = {"Location": "http://127.0.0.1/admin"}

    with patch("requests.get", return_value=resp_redirect):
        res = fetcher.fetch("https://example.com/redirect")
        assert res.success is False
        assert "Network policy denial" in res.error_message
        assert res.redirect_count == 1


def test_fetcher_enforces_max_redirects():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/loop", resolved_ip="1.1.1.1"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy, max_redirects=2)

    resp_redirect = MagicMock()
    resp_redirect.status_code = 302
    resp_redirect.headers = {"Location": "https://example.com/loop"}

    with patch("requests.get", return_value=resp_redirect):
        res = fetcher.fetch("https://example.com/loop")
        assert res.success is False
        assert "Exceeded maximum redirect limit" in res.error_message
        assert res.redirect_count == 3


def test_fetcher_redirect_missing_location():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/bad_redirect", resolved_ip="1.1.1.1"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    resp_redirect = MagicMock()
    resp_redirect.status_code = 301
    resp_redirect.headers = {}  # missing Location

    with patch("requests.get", return_value=resp_redirect):
        res = fetcher.fetch("https://example.com/bad_redirect")
        assert res.success is False
        assert "Redirect received without Location" in res.error_message


def test_fetcher_relative_redirect_resolution():
    mock_policy = MagicMock()
    mock_policy.validate_url.side_effect = [
        NetworkValidationResult(allowed=True, url="https://example.com/docs/spec", resolved_ip="1.1.1.1"),
        NetworkValidationResult(allowed=True, url="https://example.com/docs/v1/spec.yaml", resolved_ip="1.1.1.1"),
    ]
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    resp_redirect = MagicMock()
    resp_redirect.status_code = 302
    resp_redirect.headers = {"Location": "v1/spec.yaml"}

    resp_final = MagicMock()
    resp_final.status_code = 200
    resp_final.headers = {"Content-Type": "application/yaml"}
    resp_final.iter_content.return_value = [b"openapi: 3.0.0"]

    with patch("requests.get", side_effect=[resp_redirect, resp_final]):
        res = fetcher.fetch("https://example.com/docs/spec")
        assert res.success is True
        assert res.url == "https://example.com/docs/v1/spec.yaml"


def test_fetcher_redirect_count_tracked():
    mock_policy = MagicMock()
    mock_policy.validate_url.return_value = NetworkValidationResult(
        allowed=True, url="https://example.com/spec", resolved_ip="1.1.1.1"
    )
    fetcher = CatalogHttpFetcher(network_policy=mock_policy)

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.iter_content.return_value = [b"{}"]
        mock_get.return_value = mock_resp

        res = fetcher.fetch("https://example.com/spec")
        assert res.redirect_count == 0


# =============================================================================
# Group F: ManualCatalogSource Registration & Manifest Persistence
# =============================================================================

def test_manual_register_api():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        reg = source.register(
            name="Custom Service",
            base_url="https://custom.api.test",
            auth_scheme="apiKey",
            description="A custom internal API",
            tags=["Internal", "V1"],
        )
        assert reg.name == "Custom Service"
        assert reg.registration_id.startswith("reg_")
        assert len(source.list_registrations()) == 1
        assert mpath.exists()


def test_manual_register_disallows_credentials():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        reg = source.register(
            name="Secured API",
            base_url="https://secure.api.test",
            auth_scheme="OAuth",
        )
        d = reg.to_dict()
        assert "token" not in d
        assert "password" not in d
        assert "api_key" not in d


def test_manual_unregister_api():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        reg = source.register(name="Temp API", base_url="https://temp.test")
        assert len(source.list_registrations()) == 1

        ok = source.unregister(reg.registration_id)
        assert ok is True
        assert len(source.list_registrations()) == 0

        # Unregistering nonexistent ID returns False
        assert source.unregister("nonexistent_id") is False


def test_manual_list_registrations():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="API 1", base_url="https://api1.test")
        source.register(name="API 2", base_url="https://api2.test")
        regs = source.list_registrations()
        assert len(regs) == 2
        names = {r.name for r in regs}
        assert names == {"API 1", "API 2"}


def test_manual_atomic_manifest_persistence():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source1 = ManualCatalogSource(manifest_path=mpath)
        source1.register(name="Persistent API", base_url="https://persist.test", tags=["core"])

        # Reload in a new instance
        source2 = ManualCatalogSource(manifest_path=mpath)
        regs = source2.list_registrations()
        assert len(regs) == 1
        assert regs[0].name == "Persistent API"
        assert regs[0].tags == ["core"]


def test_manual_manifest_version_check():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        # Write wrong version
        mpath.write_text(json.dumps({"version": "99z", "registrations": [{"name": "Old"}]}))

        source = ManualCatalogSource(manifest_path=mpath)
        assert len(source.list_registrations()) == 0


def test_manual_corrupt_manifest_graceful_handling():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        mpath.write_text("invalid json content {{{")

        source = ManualCatalogSource(manifest_path=mpath)
        assert len(source.list_registrations()) == 0


def test_manual_health_check():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        assert source.health_check() is True


# =============================================================================
# Group G: ManualCatalogSource Discovery & Record Conversion
# =============================================================================

def test_manual_discover_creates_records():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="Test Service", base_url="https://test.service/v1")

        res = source.discover()
        assert res.records_discovered == 1
        assert res.records_accepted == 1
        records = source.get_records()
        assert len(records) == 1
        assert records[0].name == "Test Service"


def test_manual_record_source_type_unknown():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="Alpha", base_url="https://alpha.test")
        source.discover()
        rec = source.get_records()[0]
        # Frozen models.py has no MANUAL enum, so UNKNOWN is expected
        assert rec.source_type == CatalogSourceType.UNKNOWN


def test_manual_record_lifecycle_state_parsed():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="Beta", base_url="https://beta.test")
        source.discover()
        rec = source.get_records()[0]
        assert rec.lifecycle_state == CatalogLifecycleState.PARSED


def test_manual_record_auth_scheme_mapping():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="OAuth API", base_url="https://oauth.test", auth_scheme="oauth2")
        source.register(name="Key API", base_url="https://key.test", auth_scheme="apiKey")
        source.discover()
        recs = {r.name: r for r in source.get_records()}
        assert recs["OAuth API"].auth_scheme == ApiAuthScheme.OAUTH
        assert recs["Key API"].auth_scheme == ApiAuthScheme.API_KEY


def test_manual_record_https_policy():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="HTTPS API", base_url="https://secure.test")
        source.register(name="HTTP API", base_url="http://insecure.test")
        source.discover()
        recs = {r.name: r for r in source.get_records()}
        assert recs["HTTPS API"].https == HttpsPolicy.YES
        assert recs["HTTP API"].https == HttpsPolicy.NO


def test_manual_with_local_contract_file():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        cfile = Path(tmpdir) / "spec.yaml"
        cfile.write_text(SAMPLE_OAS3_YAML, encoding="utf-8")

        source = ManualCatalogSource(manifest_path=mpath)
        source.register(
            name="Contracted API",
            base_url="https://api.animals.test/v1",
            contract_file_path=str(cfile),
        )
        source.discover()
        rec = source.get_records()[0]
        assert rec.has_contract is True
        assert "spec.yaml" in rec.contract_url
        assert rec.provenance.get("content_hash") is not None


def test_manual_with_contract_url_fetch():
    mock_fetcher = MagicMock()
    mock_fetcher.fetch.return_value = FetchResult(
        url="https://api.test/openapi.json",
        success=True,
        content=SAMPLE_OAS3_JSON.encode("utf-8"),
        content_type="application/json",
        status_code=200,
        error_message=None,
        elapsed_ms=10.0,
        resolved_ip="1.2.3.4",
        redirect_count=0,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath, catalog_fetcher=mock_fetcher)
        source.register(
            name="Remote Contract API",
            base_url="https://api.weather.test/v2",
            contract_url="https://api.test/openapi.json",
        )
        source.discover()
        rec = source.get_records()[0]
        assert rec.has_contract is True
        assert rec.provenance.get("content_hash") is not None
        mock_fetcher.fetch.assert_called_once_with("https://api.test/openapi.json")


def test_manual_discover_provenance_records():
    with tempfile.TemporaryDirectory() as tmpdir:
        mpath = Path(tmpdir) / "manifest.json"
        source = ManualCatalogSource(manifest_path=mpath)
        source.register(name="Prov Test", base_url="https://prov.test")
        res = source.discover()
        assert len(res.provenance_records) == 1
        prov = res.provenance_records[0]
        assert prov.source_id == "manual_registry"
        assert prov.source_type == "manual"
        assert prov.source_uri == "https://prov.test"


# =============================================================================
# Group H: CoverageAuditor Contract & Capability Metrics
# =============================================================================

def _make_dummy_catalog_record(catalog_id: str, name: str, source_type=CatalogSourceType.LOCAL_FILE) -> ApiCatalogRecord:
    return ApiCatalogRecord(
        catalog_id=catalog_id,
        name=name,
        normalized_name=name.lower(),
        category="Test",
        source_type=source_type,
        lifecycle_state=CatalogLifecycleState.PARSED,
    )


def _make_dummy_contract(catalog_id: str, ops_count: int = 1, validated: bool = True) -> ApiContractRecord:
    ops = [
        ApiOperation(
            operation_id=f"op_{i}",
            catalog_id=catalog_id,
            contract_id=f"contract_{catalog_id}",
            method="get",
            path=f"/test_{i}",
        )
        for i in range(ops_count)
    ]
    status = ContractValidationStatus.VALIDATED if validated else ContractValidationStatus.INVALID
    return ApiContractRecord(
        contract_id=f"contract_{catalog_id}",
        catalog_id=catalog_id,
        source_path="inline",
        validation_status=status,
        operations=ops,
    )


def test_coverage_empty_registries():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    auditor = CoverageAuditor(cat_reg, con_reg, health_tracker=None)

    report = auditor.generate_report()
    assert report.total_apis == 0
    assert report.total_operations == 0
    assert report.contract_validation_rate == 0.0
    assert report.capability_resolution_rate == 0.0
    assert report.apis_with_multiple_sources == 0
    assert report.apis_single_source == 0


def test_coverage_total_apis_and_operations():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))

    con_reg.register(_make_dummy_contract("api_1", ops_count=3, validated=True))
    con_reg.register(_make_dummy_contract("api_2", ops_count=2, validated=True))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.total_apis == 2
    assert report.total_operations == 5


def test_coverage_apis_at_lifecycle_states():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    r1 = _make_dummy_catalog_record("api_1", "API 1")
    r2 = _make_dummy_catalog_record("api_2", "API 2")
    r2.lifecycle_state = CatalogLifecycleState.DISCOVERED

    cat_reg.register(r1)
    cat_reg.register(r2)

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.apis_at_each_lifecycle_state.get("parsed") == 1
    assert report.apis_at_each_lifecycle_state.get("discovered") == 1


def test_coverage_apis_by_source_type():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1", source_type=CatalogSourceType.LOCAL_FILE))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2", source_type=CatalogSourceType.PUBLIC_APIS))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.source_type_count == 2
    assert report.apis_by_source_type.get("local_file") == 1
    assert report.apis_by_source_type.get("public-apis") == 1


def test_coverage_contract_validated_counts_and_rate():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))
    cat_reg.register(_make_dummy_catalog_record("api_3", "API 3"))

    con_reg.register(_make_dummy_contract("api_1", validated=True))
    con_reg.register(_make_dummy_contract("api_2", validated=False))  # Not validated

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.apis_with_contract_validated == 1
    assert report.apis_without_contract == 2
    assert abs(report.contract_validation_rate - (1.0 / 3.0)) < 1e-4


def test_coverage_apis_missing_contract():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))
    con_reg.register(_make_dummy_contract("api_1", validated=True))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert "api_2" in report.apis_missing_contract
    assert "api_1" not in report.apis_missing_contract


def test_coverage_capabilities_resolved_counts_and_rate():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))

    # api_1 has validated contract with 2 operations -> capabilities resolved
    con_reg.register(_make_dummy_contract("api_1", ops_count=2, validated=True))
    # api_2 has validated contract but 0 operations -> capabilities NOT resolved
    con_reg.register(_make_dummy_contract("api_2", ops_count=0, validated=True))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.apis_with_capabilities_resolved == 1
    assert report.capability_resolution_rate == 0.5


def test_coverage_apis_missing_capabilities():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))
    con_reg.register(_make_dummy_contract("api_1", ops_count=1, validated=True))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert "api_2" in report.apis_missing_capabilities
    assert "api_1" not in report.apis_missing_capabilities


# =============================================================================
# Group I: CoverageAuditor Health Metrics & Multi-Source Reporting
# =============================================================================

def test_coverage_health_stats_none_when_tracker_none():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))

    auditor = CoverageAuditor(cat_reg, con_reg, health_tracker=None)
    report = auditor.generate_report()
    assert report.apis_with_health_observations == 0
    assert report.apis_never_observed == 0
    assert report.apis_healthy == 0
    assert report.apis_degraded == 0
    assert report.apis_unavailable == 0
    assert report.apis_unknown_health == 0
    assert report.apis_with_stale_health == []


def test_coverage_health_stats_with_tracker():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))
    cat_reg.register(_make_dummy_catalog_record("api_3", "API 3"))

    tracker = MagicMock(spec=ApiHealthTracker)
    rec_healthy = ApiHealthRecord(catalog_id="api_1", health_state=HealthState.HEALTHY, total_observations=5)
    rec_degraded = ApiHealthRecord(catalog_id="api_2", health_state=HealthState.DEGRADED, total_observations=2)

    def mock_get_health(cid):
        if cid == "api_1":
            return rec_healthy
        if cid == "api_2":
            return rec_degraded
        return None

    tracker.get_api_health.side_effect = mock_get_health

    auditor = CoverageAuditor(cat_reg, con_reg, health_tracker=tracker)
    report = auditor.generate_report()
    assert report.apis_healthy == 1
    assert report.apis_degraded == 1
    assert report.apis_unknown_health == 1
    assert report.apis_with_health_observations == 2
    assert report.apis_never_observed == 1


def test_coverage_health_stale_apis_list():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    cat_reg.register(_make_dummy_catalog_record("api_stale", "API Stale"))

    tracker = MagicMock(spec=ApiHealthTracker)
    rec_stale = ApiHealthRecord(catalog_id="api_stale", health_state=HealthState.STALE, total_observations=1)
    tracker.get_api_health.return_value = rec_stale

    auditor = CoverageAuditor(cat_reg, con_reg, health_tracker=tracker)
    report = auditor.generate_report()
    assert "api_stale" in report.apis_with_stale_health


def test_coverage_health_never_observed_count():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))
    cat_reg.register(_make_dummy_catalog_record("api_2", "API 2"))

    tracker = MagicMock(spec=ApiHealthTracker)
    tracker.get_api_health.return_value = None  # None observed

    auditor = CoverageAuditor(cat_reg, con_reg, health_tracker=tracker)
    report = auditor.generate_report()
    assert report.apis_never_observed == 2
    assert report.apis_with_health_observations == 0


def test_coverage_single_source_apis():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    rec = _make_dummy_catalog_record("api_single", "API Single")
    rec.provenance = {"sources": ["local_files"], "source_count": 1}
    cat_reg.register(rec)

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.apis_single_source == 1
    assert report.apis_with_multiple_sources == 0


def test_coverage_multiple_source_apis():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()

    rec = _make_dummy_catalog_record("api_multi", "API Multi")
    rec.provenance = {"sources": ["local_files", "manual_registry"], "source_count": 2}
    cat_reg.register(rec)

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    assert report.apis_with_multiple_sources == 1
    assert report.apis_single_source == 0


def test_coverage_report_to_dict():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    d = report.to_dict()
    assert d["total_apis"] == 1
    assert "contract_validation_rate" in d
    assert "capability_resolution_rate" in d
    assert isinstance(d["apis_missing_contract"], list)


def test_coverage_report_summary_text():
    cat_reg = ApiCatalogRegistry()
    con_reg = ContractRegistry()
    cat_reg.register(_make_dummy_catalog_record("api_1", "API 1"))

    auditor = CoverageAuditor(cat_reg, con_reg)
    report = auditor.generate_report()
    text = report.summary_text()
    assert "Catalog Coverage Report" in text
    assert "Total APIs: 1" in text
    assert "Validated Contracts:" in text


# =============================================================================
# Group J: CatalogIngestionManager Multi-Source Ingestion
# =============================================================================

def test_manager_add_and_remove_sources():
    cat_reg = ApiCatalogRegistry()
    mgr = CatalogIngestionManager(catalog_registry=cat_reg)

    src1 = DummyCatalogSource()
    src1.source_id = "s1"
    src2 = DummyCatalogSource()
    src2.source_id = "s2"

    mgr.add_source(src1)
    mgr.add_source(src2)
    assert len(mgr.list_sources()) == 2

    mgr.remove_source("s1")
    assert len(mgr.list_sources()) == 1
    assert mgr.list_sources()[0].source_id == "s2"


def test_manager_list_sources():
    cat_reg = ApiCatalogRegistry()
    src = DummyCatalogSource()
    mgr = CatalogIngestionManager(catalog_registry=cat_reg, sources=[src])
    assert len(mgr.list_sources()) == 1
    assert mgr.list_sources()[0] == src


def test_manager_run_ingestion_single_source():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov.json"
        cat_reg = ApiCatalogRegistry()

        mock_source = MagicMock(spec=BaseCatalogSource)
        mock_source.source_id = "mock_src"
        mock_source.source_type = "test"
        rec = _make_dummy_catalog_record("cat_1", "Cat API")
        mock_source.get_records.return_value = [rec]
        mock_source.discover.return_value = CatalogIngestionResult(
            source_id="mock_src",
            source_type="test",
            started_at=10.0,
            completed_at=10.1,
            records_discovered=1,
            records_accepted=1,
            records_rejected=0,
            provenance_records=[
                SourceProvenanceRecord(
                    source_id="mock_src",
                    source_type="test",
                    discovered_at=10.0,
                    source_uri="uri_1",
                    content_hash="h1",
                )
            ],
        )

        mgr = CatalogIngestionManager(
            catalog_registry=cat_reg,
            sources=[mock_source],
            provenance_store_path=prov_path,
        )
        res = mgr.run_ingestion()

        assert res.total_discovered == 1
        assert res.total_accepted == 1
        assert res.total_registered == 1
        assert res.total_deduplicated == 0
        assert cat_reg.get("cat_1") is not None


def test_manager_run_ingestion_multi_source():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov.json"
        cat_reg = ApiCatalogRegistry()

        src1 = MagicMock(spec=BaseCatalogSource)
        src1.source_id = "s1"
        src1.source_type = "local_file"
        r1 = _make_dummy_catalog_record("api_a", "API A")
        src1.get_records.return_value = [r1]
        src1.discover.return_value = CatalogIngestionResult(
            source_id="s1", source_type="local_file",
            started_at=1.0, completed_at=1.1,
            records_discovered=1, records_accepted=1, records_rejected=0,
            provenance_records=[SourceProvenanceRecord("s1", "local_file", 1.0, "uri_a")]
        )

        src2 = MagicMock(spec=BaseCatalogSource)
        src2.source_id = "s2"
        src2.source_type = "manual"
        r2 = _make_dummy_catalog_record("api_b", "API B")
        src2.get_records.return_value = [r2]
        src2.discover.return_value = CatalogIngestionResult(
            source_id="s2", source_type="manual",
            started_at=1.0, completed_at=1.1,
            records_discovered=1, records_accepted=1, records_rejected=0,
            provenance_records=[SourceProvenanceRecord("s2", "manual", 1.0, "uri_b")]
        )

        mgr = CatalogIngestionManager(
            catalog_registry=cat_reg,
            sources=[src1, src2],
            provenance_store_path=prov_path,
        )
        res = mgr.run_ingestion()

        assert res.total_discovered == 2
        assert res.total_registered == 2
        assert cat_reg.get("api_a") is not None
        assert cat_reg.get("api_b") is not None


def test_manager_registers_into_catalog_registry():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov.json"
        cat_reg = ApiCatalogRegistry()

        src = MagicMock(spec=BaseCatalogSource)
        src.source_id = "s"
        src.source_type = "t"
        r = _make_dummy_catalog_record("registered_id", "Registered API")
        src.get_records.return_value = [r]
        src.discover.return_value = CatalogIngestionResult(
            source_id="s", source_type="t", started_at=0.0, completed_at=0.1,
            records_discovered=1, records_accepted=1, records_rejected=0,
        )

        mgr = CatalogIngestionManager(cat_reg, [src], provenance_store_path=prov_path)
        mgr.run_ingestion()
        assert cat_reg.get("registered_id") is not None


def test_manager_handles_source_errors_gracefully():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov.json"
        cat_reg = ApiCatalogRegistry()

        failing_src = MagicMock(spec=BaseCatalogSource)
        failing_src.source_id = "fail_src"
        failing_src.source_type = "bad"
        failing_src.discover.side_effect = RuntimeError("Source crashed")

        mgr = CatalogIngestionManager(cat_reg, [failing_src], provenance_store_path=prov_path)
        res = mgr.run_ingestion()
        assert len(res.errors) >= 1
        assert "Source crashed" in res.errors[0]


def test_manager_elapsed_ms_property():
    res = MultiSourceIngestionResult(
        started_at=10.0,
        completed_at=10.5,
        source_results=[],
        total_discovered=0,
        total_accepted=0,
        total_deduplicated=0,
        total_registered=0,
        provenance_merges=[],
    )
    assert abs(res.elapsed_ms - 500.0) < 1e-3


def test_manager_multi_source_result_to_dict():
    res = MultiSourceIngestionResult(
        started_at=1.0,
        completed_at=2.0,
        source_results=[],
        total_discovered=5,
        total_accepted=5,
        total_deduplicated=2,
        total_registered=3,
        provenance_merges=[],
        errors=["Minor warning"],
    )
    d = res.to_dict()
    assert d["total_discovered"] == 5
    assert d["total_registered"] == 3
    assert d["total_deduplicated"] == 2
    assert d["errors"] == ["Minor warning"]


# =============================================================================
# Group K: CatalogIngestionManager Deduplication & Conflict Resolution
# =============================================================================

def test_deduplication_same_catalog_id():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov.json"
        cat_reg = ApiCatalogRegistry()

        src1 = MagicMock(spec=BaseCatalogSource)
        src1.source_id = "src1"
        src1.source_type = "local_file"
        r1 = _make_dummy_catalog_record("same_api", "Same API")
        src1.get_records.return_value = [r1]
        src1.discover.return_value = CatalogIngestionResult(
            source_id="src1", source_type="local_file",
            started_at=1.0, completed_at=1.1,
            records_discovered=1, records_accepted=1, records_rejected=0,
            provenance_records=[SourceProvenanceRecord("src1", "local_file", 1.0, "uri1")],
        )

        src2 = MagicMock(spec=BaseCatalogSource)
        src2.source_id = "src2"
        src2.source_type = "manual"
        r2 = _make_dummy_catalog_record("same_api", "Same API")
        src2.get_records.return_value = [r2]
        src2.discover.return_value = CatalogIngestionResult(
            source_id="src2", source_type="manual",
            started_at=1.0, completed_at=1.1,
            records_discovered=1, records_accepted=1, records_rejected=0,
            provenance_records=[SourceProvenanceRecord("src2", "manual", 1.0, "uri2")],
        )

        mgr = CatalogIngestionManager(cat_reg, [src1, src2], provenance_store_path=prov_path)
        res = mgr.run_ingestion()

        assert res.total_discovered == 2
        assert res.total_accepted == 2
        assert res.total_deduplicated == 1
        assert res.total_registered == 1


def test_conflict_higher_lifecycle_state_wins():
    cat_reg = ApiCatalogRegistry()
    mgr = CatalogIngestionManager(cat_reg)

    r_discovered = _make_dummy_catalog_record("api_x", "API X")
    r_discovered.lifecycle_state = CatalogLifecycleState.DISCOVERED

    r_parsed = _make_dummy_catalog_record("api_x", "API X")
    r_parsed.lifecycle_state = CatalogLifecycleState.PARSED

    p_disc = [SourceProvenanceRecord("s_disc", "type1", 1.0, "uri_disc")]
    p_pars = [SourceProvenanceRecord("s_pars", "type2", 2.0, "uri_pars")]

    winner, merge = mgr._resolve_conflict(
        existing_record=r_discovered,
        new_record=r_parsed,
        existing_provenance=p_disc,
        new_provenance=p_pars,
    )
    assert winner.lifecycle_state == CatalogLifecycleState.PARSED
    assert "Higher lifecycle state" in merge.selection_reason


def test_conflict_tie_breaks_to_existing():
    cat_reg = ApiCatalogRegistry()
    mgr = CatalogIngestionManager(cat_reg)

    r1 = _make_dummy_catalog_record("api_tie", "API First")
    r2 = _make_dummy_catalog_record("api_tie", "API Second")

    p1 = [SourceProvenanceRecord("s1", "t", 1.0, "u1")]
    p2 = [SourceProvenanceRecord("s2", "t", 2.0, "u2")]

    winner, merge = mgr._resolve_conflict(
        existing_record=r1,
        new_record=r2,
        existing_provenance=p1,
        new_provenance=p2,
    )
    assert winner.name == "API First"
    assert "Tie: existing record preserved" in merge.selection_reason


def test_provenance_merging_aggregates_sources():
    cat_reg = ApiCatalogRegistry()
    mgr = CatalogIngestionManager(cat_reg)

    r1 = _make_dummy_catalog_record("api_merge", "API Merge")
    r2 = _make_dummy_catalog_record("api_merge", "API Merge")

    p1 = [SourceProvenanceRecord("s1", "type1", 1.0, "u1")]
    p2 = [SourceProvenanceRecord("s2", "type2", 2.0, "u2")]

    winner, merge = mgr._resolve_conflict(r1, r2, p1, p2)
    assert len(merge.source_provenance) == 2
    sources = winner.provenance.get("sources", [])
    assert "s1" in sources
    assert "s2" in sources
    assert winner.provenance.get("source_count") == 2


def test_content_changed_flag_when_hashes_differ():
    cat_reg = ApiCatalogRegistry()
    mgr = CatalogIngestionManager(cat_reg)

    r1 = _make_dummy_catalog_record("api_hash", "API Hash")
    r1.provenance["content_hash"] = "hash_v1"
    r2 = _make_dummy_catalog_record("api_hash", "API Hash")
    r2.provenance["content_hash"] = "hash_v2"

    p1 = [SourceProvenanceRecord("s1", "t", 1.0, "u1", content_hash="hash_v1")]
    p2 = [SourceProvenanceRecord("s2", "t", 2.0, "u2", content_hash="hash_v2")]

    _, merge = mgr._resolve_conflict(r1, r2, p1, p2)
    assert merge.content_changed is True


def test_content_changed_flag_when_hashes_match():
    cat_reg = ApiCatalogRegistry()
    mgr = CatalogIngestionManager(cat_reg)

    r1 = _make_dummy_catalog_record("api_same_hash", "API")
    r1.provenance["content_hash"] = "same_hash"
    r2 = _make_dummy_catalog_record("api_same_hash", "API")
    r2.provenance["content_hash"] = "same_hash"

    p1 = [SourceProvenanceRecord("s1", "t", 1.0, "u1", content_hash="same_hash")]
    p2 = [SourceProvenanceRecord("s2", "t", 2.0, "u2", content_hash="same_hash")]

    _, merge = mgr._resolve_conflict(r1, r2, p1, p2)
    assert merge.content_changed is False


def test_provenance_persistence_and_loading():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov_store.json"
        cat_reg = ApiCatalogRegistry()

        src1 = MagicMock(spec=BaseCatalogSource)
        src1.source_id = "s1"
        src1.source_type = "t1"
        r1 = _make_dummy_catalog_record("persisted_api", "Persisted API")
        src1.get_records.return_value = [r1]
        src1.discover.return_value = CatalogIngestionResult(
            source_id="s1", source_type="t1", started_at=1.0, completed_at=1.1,
            records_discovered=1, records_accepted=1, records_rejected=0,
            provenance_records=[SourceProvenanceRecord("s1", "t1", 1.0, "uri1")],
        )

        mgr1 = CatalogIngestionManager(cat_reg, [src1], provenance_store_path=prov_path)
        mgr1.run_ingestion()

        # Load in new manager
        mgr2 = CatalogIngestionManager(cat_reg, provenance_store_path=prov_path)
        prov = mgr2.get_provenance("persisted_api")
        assert prov is not None
        assert prov.catalog_id == "persisted_api"
        assert len(prov.source_provenance) == 1


def test_corrupt_provenance_file_handling():
    with tempfile.TemporaryDirectory() as tmpdir:
        prov_path = Path(tmpdir) / "prov_store.json"
        prov_path.write_text("corrupt json data {", encoding="utf-8")

        cat_reg = ApiCatalogRegistry()
        mgr = CatalogIngestionManager(cat_reg, provenance_store_path=prov_path)
        assert mgr.get_provenance("nonexistent") is None
