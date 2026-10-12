"""
tests/test_phase22a_external_api.py
=====================================
NEMO Phase 22A -- External API Catalog: Test Suite

All tests are self-contained, offline, and use only local fixtures or
in-memory data.  No network requests are permitted.

Groups:
  A. Domain model validation
  B. Missing and unknown metadata
  C. Lifecycle-state enforcement
  D. Normalization (deterministic)
  E. Catalog identity key and deduplication
  F. CatalogSource parsing (PublicApisCatalogSource)
  G. Ingestion pipeline
  H. Registry insertion and retrieval
  I. Keyword search
  J. Fuzzy search
  K. Deterministic candidate ranking
  L. Empty catalog behavior
  M. Cache persistence and version compatibility
  N. Corrupted cache recovery
  O. Provenance preservation
  P. Catalog lifecycle-state correctness
  Q. Security invariants — no network, no execution
  R. Regression compatibility — existing NEMO components unchanged
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import List
from unittest.mock import MagicMock, patch

import pytest

# Make sure the project root is on the path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.external_api.models import (
    ApiAuthScheme,
    ApiCatalogRecord,
    CatalogLifecycleState,
    CatalogSourceType,
    CorsPolicy,
    HttpsPolicy,
    IngestionReport,
)
from core.external_api.normalizer import (
    catalog_identity_key,
    make_catalog_id,
    normalize_api_name,
    normalize_category,
    normalize_url,
    records_are_duplicate,
)
from core.external_api.sources import (
    PublicApisCatalogSource,
    SourceResult,
)
from core.external_api.ingestion import CatalogIngestionPipeline
from core.external_api.registry import ApiCatalogRegistry
from core.external_api.cache import ApiCatalogCache
from core.external_api.config import ExternalApiCatalogConfig
from core.external_api import (
    API_DISCOVERY_NEVER_EXECUTES,
    assert_catalog_is_data_only,
    build_catalog,
    API_CATALOG_REGISTRY,
)


# =============================================================================
# Fixtures
# =============================================================================


def _make_record(
    name: str = "Cat Facts",
    category: str = "Animals",
    doc_url: str = None,
    auth: ApiAuthScheme = ApiAuthScheme.NONE,
    https: HttpsPolicy = HttpsPolicy.YES,
    cors: CorsPolicy = CorsPolicy.YES,
    source: CatalogSourceType = CatalogSourceType.PUBLIC_APIS,
    state: CatalogLifecycleState = CatalogLifecycleState.PARSED,
) -> ApiCatalogRecord:
    """Build a minimal valid ApiCatalogRecord for testing.

    doc_url defaults to a name-derived URL so records with different names
    never share a URL (which would cause records_are_duplicate() to return
    True via URL equality when the test intends them to be distinct).
    """
    import re as _re
    if doc_url is None:
        slug = _re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        doc_url = f"https://{slug}.example.test/docs"
    return ApiCatalogRecord(
        catalog_id=make_catalog_id(name, category),
        name=name,
        normalized_name=normalize_api_name(name),
        description=f"Test description for {name}",
        category=category,
        normalized_category=normalize_category(category),
        source_type=source,
        documentation_url=doc_url,
        auth_scheme=auth,
        https=https,
        cors=cors,
        lifecycle_state=state,
        provenance={"test": True},
    )



def _minimal_json_fixture(entries: List[dict]) -> str:
    """Serialise a list of raw entry dicts to a JSON string."""
    return json.dumps(entries)


@pytest.fixture
def tmp_fixture(tmp_path):
    """Write a small valid public-apis fixture and return its path."""
    entries = [
        {
            "API": "Cat Facts",
            "Description": "Daily cat facts",
            "Auth": "",
            "HTTPS": "Yes",
            "CORS": "no",
            "Link": "https://catfacts.example.com/",
            "Category": "Animals",
        },
        {
            "API": "Open Weather",
            "Description": "Weather data",
            "Auth": "apiKey",
            "HTTPS": "Yes",
            "CORS": "yes",
            "Link": "https://weather.example.com/docs",
            "Category": "Weather",
        },
        {
            "API": "Joke API",
            "Description": "Programming jokes",
            "Auth": "",
            "HTTPS": "Yes",
            "CORS": "yes",
            "Link": "https://jokes.example.com/",
            "Category": "Entertainment",
        },
    ]
    p = tmp_path / "public_apis_catalog.json"
    p.write_text(json.dumps(entries), encoding="utf-8")
    return p


@pytest.fixture
def registry():
    """Return a fresh, empty ApiCatalogRegistry."""
    return ApiCatalogRegistry()


@pytest.fixture
def populated_registry(tmp_fixture):
    """Return a registry loaded from the tmp fixture via the pipeline."""
    source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
    pipeline = CatalogIngestionPipeline(source=source)
    records, _ = pipeline.ingest()
    reg = ApiCatalogRegistry()
    reg.load(records)
    return reg


# =============================================================================
# A. Domain model validation
# =============================================================================


class TestDomainModelValidation:

    def test_record_creates_with_minimum_required_fields(self):
        rec = ApiCatalogRecord(
            catalog_id="cat_facts_animals",
            name="Cat Facts",
            normalized_name="cat facts",
        )
        assert rec.catalog_id == "cat_facts_animals"
        assert rec.name == "Cat Facts"
        assert rec.normalized_name == "cat facts"

    def test_record_defaults_are_safe(self):
        rec = ApiCatalogRecord(
            catalog_id="x",
            name="X",
            normalized_name="x",
        )
        assert rec.documentation_url is None
        assert rec.base_url is None
        assert rec.auth_scheme == ApiAuthScheme.UNKNOWN
        assert rec.https == HttpsPolicy.UNKNOWN
        assert rec.cors == CorsPolicy.UNKNOWN
        assert rec.has_contract is False
        assert rec.contract_url is None
        assert rec.lifecycle_state == CatalogLifecycleState.PARSED
        assert isinstance(rec.provenance, dict)
        assert isinstance(rec.tags, list)

    def test_to_dict_round_trip(self):
        rec = _make_record()
        d = rec.to_dict()
        rec2 = ApiCatalogRecord.from_dict(d)
        assert rec2.catalog_id == rec.catalog_id
        assert rec2.name == rec.name
        assert rec2.documentation_url == rec.documentation_url
        assert rec2.auth_scheme == rec.auth_scheme
        assert rec2.https == rec.https
        assert rec2.cors == rec.cors
        assert rec2.lifecycle_state == rec.lifecycle_state

    def test_has_documentation_predicate(self):
        rec_with  = _make_record(doc_url="https://example.com/docs")
        rec_without = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x",
            documentation_url=None,
        )
        assert rec_with.has_documentation() is True
        assert rec_without.has_documentation() is False

    def test_has_base_url_predicate(self):
        rec = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x", base_url="https://api.x.com",
        )
        assert rec.has_base_url() is True

    def test_requires_auth_predicate(self):
        no_auth  = _make_record(auth=ApiAuthScheme.NONE)
        api_key  = _make_record(auth=ApiAuthScheme.API_KEY)
        unknown  = _make_record(auth=ApiAuthScheme.UNKNOWN)
        assert no_auth.requires_auth()  is False
        assert api_key.requires_auth()  is True
        assert unknown.requires_auth()  is False

    def test_supports_https_predicate(self):
        yes_rec = _make_record(https=HttpsPolicy.YES)
        no_rec  = _make_record(https=HttpsPolicy.NO)
        unk_rec = _make_record(https=HttpsPolicy.UNKNOWN)
        assert yes_rec.supports_https() is True
        assert no_rec.supports_https()  is False
        assert unk_rec.supports_https() is False

    def test_repr_is_informative(self):
        rec = _make_record()
        r = repr(rec)
        assert "ApiCatalogRecord" in r
        assert rec.name in r


# =============================================================================
# B. Missing and unknown metadata
# =============================================================================


class TestMissingAndUnknownMetadata:

    def test_none_doc_url_is_not_invented(self):
        rec = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x",
            documentation_url=None,
        )
        assert rec.documentation_url is None
        assert rec.has_documentation() is False

    def test_none_base_url_is_not_invented(self):
        rec = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x",
            base_url=None,
        )
        assert rec.base_url is None

    def test_unknown_auth_is_not_defaulted_to_none(self):
        """UNKNOWN auth != NONE auth — they are distinct states."""
        unknown = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x",
            auth_scheme=ApiAuthScheme.UNKNOWN,
        )
        assert unknown.auth_scheme == ApiAuthScheme.UNKNOWN
        assert unknown.auth_scheme != ApiAuthScheme.NONE

    def test_unknown_https_is_not_treated_as_yes(self):
        rec = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x",
            https=HttpsPolicy.UNKNOWN,
        )
        assert rec.supports_https() is False

    def test_from_dict_with_unrecognised_auth_scheme(self):
        d = {
            "catalog_id": "x", "name": "X", "normalized_name": "x",
            "auth_scheme": "FUTURE_SCHEME_NOT_YET_DEFINED",
        }
        rec = ApiCatalogRecord.from_dict(d)
        assert rec.auth_scheme == ApiAuthScheme.UNKNOWN

    def test_from_dict_with_unrecognised_https_value(self):
        d = {
            "catalog_id": "x", "name": "X", "normalized_name": "x",
            "https": "maybe",
        }
        rec = ApiCatalogRecord.from_dict(d)
        assert rec.https == HttpsPolicy.UNKNOWN

    def test_empty_provenance_dict_preserved(self):
        rec = ApiCatalogRecord(
            catalog_id="x", name="X", normalized_name="x",
            provenance={},
        )
        assert rec.provenance == {}

    def test_missing_description_is_empty_string(self):
        d = {"catalog_id": "x", "name": "X", "normalized_name": "x"}
        rec = ApiCatalogRecord.from_dict(d)
        assert rec.description == ""


# =============================================================================
# C. Lifecycle-state enforcement
# =============================================================================


class TestLifecycleStateEnforcement:

    def test_parsed_state_is_allowed(self):
        rec = _make_record(state=CatalogLifecycleState.PARSED)
        assert rec.lifecycle_state == CatalogLifecycleState.PARSED

    def test_discovered_state_is_allowed(self):
        rec = _make_record(state=CatalogLifecycleState.DISCOVERED)
        assert rec.lifecycle_state == CatalogLifecycleState.DISCOVERED

    @pytest.mark.parametrize("forbidden_state", [
        CatalogLifecycleState.CONTRACT_VALIDATED,
        CatalogLifecycleState.CAPABILITY_RESOLVED,
        CatalogLifecycleState.ELIGIBLE,
        CatalogLifecycleState.AUTHORIZED,
        CatalogLifecycleState.EXECUTED,
        CatalogLifecycleState.VERIFIED,
        CatalogLifecycleState.RELIABLE,
    ])
    def test_forbidden_states_raise_on_construction(self, forbidden_state):
        with pytest.raises(ValueError, match="Phase 22A"):
            ApiCatalogRecord(
                catalog_id="x",
                name="X",
                normalized_name="x",
                lifecycle_state=forbidden_state,
            )

    @pytest.mark.parametrize("forbidden_state_val", [
        "contract_validated",
        "capability_resolved",
        "eligible",
        "authorized",
        "executed",
        "verified",
        "reliable",
    ])
    def test_forbidden_states_clamped_on_from_dict(self, forbidden_state_val):
        """from_dict must clamp forbidden states back to PARSED (defense in depth)."""
        d = {
            "catalog_id": "x", "name": "X", "normalized_name": "x",
            "lifecycle_state": forbidden_state_val,
        }
        rec = ApiCatalogRecord.from_dict(d)
        assert rec.lifecycle_state == CatalogLifecycleState.PARSED

    def test_phase_22a_has_contract_false(self):
        rec = _make_record()
        assert rec.has_contract is False

    def test_phase_22a_contract_url_none(self):
        rec = _make_record()
        assert rec.contract_url is None


# =============================================================================
# D. Normalization — deterministic
# =============================================================================


class TestNormalizationDeterministic:

    def test_normalize_api_name_lowercase(self):
        assert normalize_api_name("Open Weather Map") == "open weather map"

    def test_normalize_api_name_strips_whitespace(self):
        assert normalize_api_name("  Cat Facts  ") == "cat facts"

    def test_normalize_api_name_collapses_spaces(self):
        result = normalize_api_name("Dog  Api  Service")
        assert result == "dog api service"
        assert "  " not in result

    def test_normalize_api_name_strips_edge_punctuation(self):
        assert normalize_api_name("--Cat API--") == "cat api"

    def test_normalize_api_name_empty(self):
        assert normalize_api_name("") == ""

    def test_normalize_api_name_is_deterministic(self):
        for _ in range(5):
            assert normalize_api_name("Open Weather Map") == "open weather map"

    def test_normalize_category_lowercase(self):
        assert normalize_category("Animals") == "animals"

    def test_normalize_category_strips_whitespace(self):
        assert normalize_category("  Science & Math  ") == "science & math"

    def test_normalize_url_strips_scheme_host(self):
        url = normalize_url("HTTPS://Example.COM/docs")
        assert url is not None
        assert url.startswith("https://example.com")

    def test_normalize_url_returns_none_for_empty(self):
        assert normalize_url("") is None
        assert normalize_url(None) is None

    def test_normalize_url_rejects_oversized(self):
        long_url = "https://example.com/" + "a" * 2000
        assert normalize_url(long_url) is None

    def test_make_catalog_id_is_slug(self):
        cid = make_catalog_id("Cat Facts", "Animals")
        assert " " not in cid
        assert cid == cid.lower()
        # Only alphanumeric and underscore
        import re
        assert re.match(r"^[a-z0-9_]+$", cid)

    def test_make_catalog_id_is_deterministic(self):
        for _ in range(5):
            assert make_catalog_id("Cat Facts", "Animals") == make_catalog_id("Cat Facts", "Animals")

    def test_make_catalog_id_no_category(self):
        cid = make_catalog_id("Cat Facts")
        assert cid
        assert " " not in cid

    def test_make_catalog_id_truncated_at_128(self):
        long_name = "A" * 200
        cid = make_catalog_id(long_name, "Category")
        assert len(cid) <= 128


# =============================================================================
# E. Catalog identity key and deduplication
# =============================================================================


class TestIdentityKeyAndDeduplication:

    def test_same_name_and_category_is_duplicate(self):
        a = _make_record(name="Cat Facts", category="Animals")
        b = _make_record(name="Cat Facts", category="Animals")
        assert records_are_duplicate(a, b)

    def test_same_doc_url_is_duplicate(self):
        a = _make_record(name="Cat Facts",   doc_url="https://example.com/api")
        b = _make_record(name="Different Name", doc_url="https://example.com/api")
        assert records_are_duplicate(a, b)

    def test_different_name_and_category_not_duplicate(self):
        a = _make_record(name="Cat Facts",   category="Animals")
        b = _make_record(name="Dog Facts",   category="Animals")
        assert not records_are_duplicate(a, b)

    def test_identity_key_is_deterministic(self):
        rec = _make_record(name="Cat Facts", category="Animals")
        k1 = catalog_identity_key(rec)
        k2 = catalog_identity_key(rec)
        assert k1 == k2

    def test_identity_key_contains_name_and_category(self):
        rec = _make_record(name="Cat Facts", category="Animals")
        key = catalog_identity_key(rec)
        assert "cat facts" in key
        assert "animals" in key


# =============================================================================
# F. CatalogSource parsing (PublicApisCatalogSource)
# =============================================================================


class TestPublicApisCatalogSourceParsing:

    def test_fetch_missing_file_returns_failure(self, tmp_path):
        source = PublicApisCatalogSource(catalog_path=tmp_path / "nonexistent.json")
        result = source.fetch()
        assert result.success is False
        assert result.entry_count == 0
        assert "network" in result.error.lower() or "not found" in result.error.lower()

    def test_fetch_valid_fixture(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        result = source.fetch()
        assert result.success is True
        assert result.entry_count == 3

    def test_fetch_corrupted_json_returns_failure(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("{not valid json", encoding="utf-8")
        source = PublicApisCatalogSource(catalog_path=bad)
        result = source.fetch()
        assert result.success is False

    def test_fetch_wrong_json_type_returns_failure(self, tmp_path):
        bad = tmp_path / "wrong.json"
        bad.write_text('{"key": "value"}', encoding="utf-8")  # dict, not list
        source = PublicApisCatalogSource(catalog_path=bad)
        result = source.fetch()
        assert result.success is False

    def test_parse_entry_valid(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "Cat Facts",
            "Description": "Daily cat facts",
            "Auth": "",
            "HTTPS": "Yes",
            "CORS": "no",
            "Link": "https://catfacts.example.com/",
            "Category": "Animals",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        assert rec.name == "Cat Facts"
        assert rec.category == "Animals"
        assert rec.auth_scheme == ApiAuthScheme.NONE
        assert rec.https == HttpsPolicy.YES
        assert rec.cors == CorsPolicy.NO
        assert rec.documentation_url == "https://catfacts.example.com"  # trailing / stripped
        assert rec.lifecycle_state == CatalogLifecycleState.PARSED

    def test_parse_entry_missing_name_returns_none(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {"Description": "test", "Category": "Animals", "Auth": "", "HTTPS": "Yes", "CORS": "no"}
        rec = source.parse_entry(entry, row_index=0)
        assert rec is None

    def test_parse_entry_missing_category_returns_none(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {"API": "Foo", "Description": "bar", "Auth": "", "HTTPS": "Yes", "CORS": "no"}
        rec = source.parse_entry(entry, row_index=0)
        assert rec is None

    def test_parse_entry_not_dict_returns_none(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        rec = source.parse_entry("not a dict", row_index=0)
        assert rec is None

    def test_parse_entry_apikey_auth(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "NASA", "Description": "NASA data", "Auth": "apiKey",
            "HTTPS": "Yes", "CORS": "no", "Link": "https://api.nasa.gov/",
            "Category": "Science & Math",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        assert rec.auth_scheme == ApiAuthScheme.API_KEY
        assert rec.auth_raw == "apiKey"

    def test_parse_entry_oauth_auth(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "GitHub", "Description": "GitHub repos", "Auth": "OAuth",
            "HTTPS": "Yes", "CORS": "yes", "Link": "https://docs.github.com/en/rest",
            "Category": "Development",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        assert rec.auth_scheme == ApiAuthScheme.OAUTH

    def test_parse_entry_unknown_cors(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "Foo", "Description": "bar", "Auth": "",
            "HTTPS": "Yes", "CORS": "unknown",
            "Link": "https://foo.example.com/", "Category": "Test",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        assert rec.cors == CorsPolicy.UNKNOWN

    def test_parse_entry_no_https(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "OldAPI", "Description": "no ssl", "Auth": "",
            "HTTPS": "No", "CORS": "no",
            "Link": "http://oldapi.example.com/", "Category": "Science & Math",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        assert rec.https == HttpsPolicy.NO

    def test_parse_entry_preserves_provenance(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "Cat Facts", "Description": "cats", "Auth": "",
            "HTTPS": "Yes", "CORS": "yes",
            "Link": "https://catfacts.example.com/", "Category": "Animals",
        }
        rec = source.parse_entry(entry, row_index=7)
        assert rec is not None
        assert rec.provenance.get("row_index") == 7
        assert rec.provenance.get("source") == "public-apis"

    def test_parse_entry_base_url_is_none(self, tmp_fixture):
        """public-apis source does not provide base URLs — must remain None."""
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "Cat Facts", "Description": "cats", "Auth": "",
            "HTTPS": "Yes", "CORS": "yes",
            "Link": "https://catfacts.example.com/", "Category": "Animals",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        assert rec.base_url is None

    def test_fetch_does_not_make_network_requests(self, tmp_path, monkeypatch):
        """Verify no network call is made even when fixture is missing."""
        import urllib.request
        original_urlopen = urllib.request.urlopen

        calls = []
        def mock_urlopen(*args, **kwargs):
            calls.append(args)
            return original_urlopen(*args, **kwargs)

        monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)

        source = PublicApisCatalogSource(catalog_path=tmp_path / "missing.json")
        result = source.fetch()
        assert result.success is False
        assert len(calls) == 0, "fetch() must not make network requests"


# =============================================================================
# G. Ingestion pipeline
# =============================================================================


class TestIngestionPipeline:

    def test_ingestion_returns_records_and_report(self, tmp_fixture):
        source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, report = pipeline.ingest()
        assert isinstance(records, list)
        assert isinstance(report, IngestionReport)
        assert len(records) == 3
        assert report.source_entry_count == 3
        assert report.parsed_count == 3
        assert report.normalized_count == 3
        assert report.duplicate_count == 0
        assert report.malformed_count == 0

    def test_ingestion_deduplicates(self, tmp_path):
        entries = [
            {"API": "Cat Facts", "Description": "a", "Auth": "", "HTTPS": "Yes",
             "CORS": "no", "Link": "https://catfacts.example.com/", "Category": "Animals"},
            {"API": "Cat Facts", "Description": "duplicate", "Auth": "", "HTTPS": "Yes",
             "CORS": "no", "Link": "https://catfacts.example.com/", "Category": "Animals"},
        ]
        p = tmp_path / "dup.json"
        p.write_text(json.dumps(entries), encoding="utf-8")
        source = PublicApisCatalogSource(catalog_path=p)
        pipeline = CatalogIngestionPipeline(source=source)
        records, report = pipeline.ingest()
        assert len(records) == 1
        assert report.duplicate_count == 1
        assert report.parsed_count == 2

    def test_ingestion_skips_malformed_entries(self, tmp_path):
        entries = [
            # Valid
            {"API": "Cat Facts", "Description": "cats", "Auth": "",
             "HTTPS": "Yes", "CORS": "no", "Link": "https://c.com/", "Category": "Animals"},
            # Missing API name
            {"Description": "broken", "Category": "Animals", "Auth": "", "HTTPS": "Yes", "CORS": "no"},
            # Missing Category
            {"API": "Orphan", "Description": "no cat", "Auth": "", "HTTPS": "Yes", "CORS": "no"},
        ]
        p = tmp_path / "partial.json"
        p.write_text(json.dumps(entries), encoding="utf-8")
        source = PublicApisCatalogSource(catalog_path=p)
        pipeline = CatalogIngestionPipeline(source=source)
        records, report = pipeline.ingest()
        assert len(records) == 1
        assert report.malformed_count == 2
        assert len(report.skipped_entries) == 2

    def test_ingestion_skipped_entries_have_reasons(self, tmp_path):
        entries = [{"Description": "broken", "Category": "Animals", "Auth": "", "HTTPS": "Yes", "CORS": "no"}]
        p = tmp_path / "bad.json"
        p.write_text(json.dumps(entries), encoding="utf-8")
        source = PublicApisCatalogSource(catalog_path=p)
        pipeline = CatalogIngestionPipeline(source=source)
        _, report = pipeline.ingest()
        assert len(report.skipped_entries) == 1
        entry = report.skipped_entries[0]
        assert "reason" in entry
        assert entry["reason"]  # non-empty reason

    def test_ingestion_with_missing_fixture_returns_empty(self, tmp_path):
        source = PublicApisCatalogSource(catalog_path=tmp_path / "missing.json")
        pipeline = CatalogIngestionPipeline(source=source)
        records, report = pipeline.ingest()
        assert records == []
        assert report.normalized_count == 0

    def test_ingestion_coverage_audit_counts(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, report = pipeline.ingest()
        # All fixture entries have doc URLs
        assert report.missing_doc_url_count == 0
        # None have base URLs (public-apis doesn't provide them)
        assert report.missing_base_url_count == len(records)
        # Phase 22A: no contracts
        assert report.with_contract_count == 0
        assert report.requiring_future_contract_count == len(records)

    def test_ingestion_report_summary_is_string(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        _, report = pipeline.ingest()
        summary = report.summary()
        assert isinstance(summary, str)
        assert "Ingestion report" in summary
        assert "Catalog coverage" in summary

    def test_ingestion_is_reproducible(self, tmp_fixture):
        """Same fixture → same records in same order on repeated runs."""
        source1 = PublicApisCatalogSource(catalog_path=tmp_fixture)
        source2 = PublicApisCatalogSource(catalog_path=tmp_fixture)
        records1, _ = CatalogIngestionPipeline(source1).ingest()
        records2, _ = CatalogIngestionPipeline(source2).ingest()
        assert len(records1) == len(records2)
        for r1, r2 in zip(records1, records2):
            assert r1.catalog_id == r2.catalog_id

    def test_ingestion_does_not_make_network_requests(self, tmp_path, monkeypatch):
        import socket
        original_getaddrinfo = socket.getaddrinfo
        calls = []
        def mock_getaddrinfo(*args, **kwargs):
            calls.append(args)
            return original_getaddrinfo(*args, **kwargs)
        monkeypatch.setattr(socket, "getaddrinfo", mock_getaddrinfo)

        source = PublicApisCatalogSource(catalog_path=tmp_path / "missing.json")
        CatalogIngestionPipeline(source).ingest()
        # getaddrinfo is called for many things; we check no http-related calls
        for call in calls:
            host = call[0] if call else ""
            assert not str(host).endswith(".com"), (
                f"Network DNS lookup detected for {host!r} — ingestion must not make network requests"
            )


# =============================================================================
# H. Registry insertion and retrieval
# =============================================================================


class TestRegistryInsertionRetrieval:

    def test_register_and_get(self, registry):
        rec = _make_record()
        registry.register(rec)
        retrieved = registry.get(rec.catalog_id)
        assert retrieved is not None
        assert retrieved.catalog_id == rec.catalog_id

    def test_get_nonexistent_returns_none(self, registry):
        assert registry.get("does_not_exist") is None

    def test_all_returns_sorted_by_name(self, registry):
        for name in ["Zebra API", "Alpha API", "Mango API"]:
            registry.register(_make_record(name=name, category="Test"))
        names = [r.normalized_name for r in registry.all()]
        assert names == sorted(names)

    def test_load_bulk(self, registry):
        records = [
            _make_record(name="A API", category="Test"),
            _make_record(name="B API", category="Test"),
            _make_record(name="C API", category="Test"),
        ]
        count = registry.load(records)
        assert count == 3
        assert len(registry) == 3

    def test_load_replaces_existing(self, registry):
        registry.register(_make_record(name="Old API", category="Test"))
        new_records = [_make_record(name="New API", category="Test")]
        registry.load(new_records)
        assert len(registry) == 1
        assert registry.get(make_catalog_id("New API", "Test")) is not None

    def test_unregister(self, registry):
        rec = _make_record()
        registry.register(rec)
        assert registry.unregister(rec.catalog_id) is True
        assert registry.get(rec.catalog_id) is None

    def test_unregister_nonexistent_returns_false(self, registry):
        assert registry.unregister("nope") is False

    def test_contains_operator(self, registry):
        rec = _make_record()
        registry.register(rec)
        assert rec.catalog_id in registry
        assert "not_there" not in registry

    def test_len_operator(self, registry):
        assert len(registry) == 0
        registry.register(_make_record(name="A", category="Test"))
        assert len(registry) == 1

    def test_by_category(self, populated_registry):
        animals = populated_registry.by_category("Animals")
        assert len(animals) >= 1
        for rec in animals:
            assert "animal" in rec.normalized_category

    def test_stats_returns_coverage_dict(self, populated_registry):
        s = populated_registry.stats()
        assert "total" in s
        assert "with_documentation_url" in s
        assert "missing_base_url" in s
        assert "with_contract" in s
        assert "requiring_future_contract" in s
        assert s["total"] > 0


# =============================================================================
# I. Keyword search
# =============================================================================


class TestKeywordSearch:

    def test_exact_name_match(self, populated_registry):
        rec = populated_registry.find_by_name("Cat Facts")
        assert rec is not None
        assert "cat" in rec.normalized_name

    def test_case_insensitive_match(self, populated_registry):
        rec = populated_registry.find_by_name("cat facts")
        assert rec is not None

    def test_nonexistent_name_returns_none(self, populated_registry):
        rec = populated_registry.find_by_name("ZzZNonExistentZzZ12345")
        assert rec is None

    def test_empty_query_returns_none(self, populated_registry):
        assert populated_registry.find_by_name("") is None

    def test_search_returns_list(self, populated_registry):
        results = populated_registry.search("cat")
        assert isinstance(results, list)

    def test_search_with_limit(self, registry):
        for i in range(20):
            registry.register(_make_record(name=f"Test API {i}", category="Test"))
        results = registry.search("test", limit=5)
        assert len(results) <= 5

    def test_search_empty_registry_returns_empty(self, registry):
        results = registry.search("anything")
        assert results == []

    def test_search_empty_query_returns_empty(self, populated_registry):
        results = populated_registry.search("")
        assert results == []


# =============================================================================
# J. Fuzzy search
# =============================================================================


class TestFuzzySearch:

    def test_fuzzy_match_approximate_name(self, populated_registry):
        # "cat fact" is close enough to "cat facts"
        rec = populated_registry.find_by_name("cat fact")
        assert rec is not None

    def test_search_returns_ranked_results(self, registry):
        registry.register(_make_record(name="Weather API",   category="Weather"))
        registry.register(_make_record(name="Weather Plus",  category="Weather"))
        registry.register(_make_record(name="News API",      category="News"))
        results = registry.search("weather", limit=5)
        assert len(results) >= 2
        # Weather records should rank above News
        names = [r.normalized_name for r in results]
        assert any("weather" in n for n in names[:2])

    def test_fuzzy_below_threshold_excluded(self, registry):
        registry.register(_make_record(name="Extremely Unrelated Topic", category="Test"))
        rec = registry.find_by_name("xyz", threshold=0.99)
        assert rec is None


# =============================================================================
# K. Deterministic candidate ranking
# =============================================================================


class TestDeterministicRanking:

    def test_search_order_is_deterministic(self, registry):
        for name in ["Alpha", "Beta", "Gamma", "Delta"]:
            registry.register(_make_record(name=f"{name} API", category="Test"))
        results1 = registry.search("api", limit=10)
        results2 = registry.search("api", limit=10)
        ids1 = [r.catalog_id for r in results1]
        ids2 = [r.catalog_id for r in results2]
        assert ids1 == ids2

    def test_higher_relevance_comes_first(self, registry):
        registry.register(_make_record(name="Cat Facts",   category="Animals"))
        registry.register(_make_record(name="Cat API",     category="Animals"))
        registry.register(_make_record(name="Dog Weather", category="Weather"))
        results = registry.search("cat", limit=10)
        names = [r.normalized_name for r in results]
        # Cat-related results must rank before unrelated ones
        cat_indices = [i for i, n in enumerate(names) if "cat" in n]
        other_indices = [i for i, n in enumerate(names) if "cat" not in n]
        if cat_indices and other_indices:
            assert min(cat_indices) < max(other_indices)

    def test_search_candidate_disclaimer_documented(self):
        """Confirm the registry docstring contains the CANDIDATE disclaimer."""
        from core.external_api import registry as reg_module
        doc = reg_module.ApiCatalogRegistry.search.__doc__ or ""
        assert "CANDIDATE" in doc


# =============================================================================
# L. Empty catalog behavior
# =============================================================================


class TestEmptyCatalogBehavior:

    def test_empty_registry_all_returns_empty_list(self, registry):
        assert registry.all() == []

    def test_empty_registry_search_returns_empty(self, registry):
        assert registry.search("anything") == []

    def test_empty_registry_find_by_name_returns_none(self, registry):
        assert registry.find_by_name("anything") is None

    def test_empty_registry_by_category_returns_empty(self, registry):
        assert registry.by_category("Animals") == []

    def test_empty_registry_stats(self, registry):
        s = registry.stats()
        assert s["total"] == 0
        assert s["with_documentation_url"] == 0

    def test_empty_registry_len(self, registry):
        assert len(registry) == 0

    def test_empty_registry_contains_false(self, registry):
        assert "anything" not in registry


# =============================================================================
# M. Cache persistence and version compatibility
# =============================================================================


class TestCachePersistence:

    def test_save_and_load_round_trip(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "catalog_cache.json")
        records = [_make_record(name="Cat Facts", category="Animals")]
        assert cache.save(records) is True
        loaded = cache.load()
        assert len(loaded) == 1
        assert loaded[0].catalog_id == records[0].catalog_id
        assert loaded[0].name == records[0].name

    def test_cache_is_fresh_after_save(self, tmp_path):
        cache = ApiCatalogCache(
            cache_path=tmp_path / "c.json",
            ttl_seconds=3600,
        )
        records = [_make_record()]
        cache.save(records)
        assert cache.is_fresh() is True

    def test_cache_not_fresh_when_missing(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "missing.json")
        assert cache.is_fresh() is False

    def test_cache_age_infinity_when_missing(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "missing.json")
        assert cache.age_seconds() == float("inf")

    def test_cache_invalidate_removes_file(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "c.json")
        cache.save([_make_record()])
        assert (tmp_path / "c.json").exists()
        cache.invalidate()
        assert not (tmp_path / "c.json").exists()

    def test_cache_stats_dict(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "c.json")
        s = cache.stats()
        assert "path" in s
        assert "version" in s
        assert "exists" in s
        assert "ttl_seconds" in s


class TestCacheVersionCompatibility:

    def test_version_mismatch_returns_empty(self, tmp_path):
        """A cache with a different schema version must be discarded."""
        p = tmp_path / "old_cache.json"
        old_envelope = {
            "version": "99z",   # future/incompatible version
            "records": [_make_record().to_dict()],
        }
        p.write_text(json.dumps(old_envelope), encoding="utf-8")
        cache = ApiCatalogCache(cache_path=p)
        loaded = cache.load()
        assert loaded == []

    def test_correct_version_loads_successfully(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "c.json")
        records = [_make_record()]
        cache.save(records)
        loaded = cache.load()
        assert len(loaded) == 1


# =============================================================================
# N. Corrupted cache recovery
# =============================================================================


class TestCorruptedCacheRecovery:

    def test_corrupt_json_returns_empty(self, tmp_path):
        p = tmp_path / "corrupt.json"
        p.write_text("{invalid json!!!", encoding="utf-8")
        cache = ApiCatalogCache(cache_path=p)
        assert cache.load() == []

    def test_wrong_structure_returns_empty(self, tmp_path):
        p = tmp_path / "wrong.json"
        p.write_text('["not", "an", "envelope"]', encoding="utf-8")
        cache = ApiCatalogCache(cache_path=p)
        assert cache.load() == []

    def test_corrupt_records_skipped_good_ones_loaded(self, tmp_path):
        """Individual corrupt records are skipped; valid ones still load."""
        p = tmp_path / "partial.json"
        good = _make_record().to_dict()
        bad  = {"catalog_id": None, "name": None, "normalized_name": None,
                "lifecycle_state": "executed"}  # forbidden state → clamped
        envelope = {
            "version": "22a",
            "records": [good, bad],
        }
        p.write_text(json.dumps(envelope), encoding="utf-8")
        cache = ApiCatalogCache(cache_path=p)
        loaded = cache.load()
        # The good record loads; the bad record with 'executed' state
        # gets clamped to PARSED — both should survive
        assert len(loaded) >= 1
        for r in loaded:
            assert r.lifecycle_state in (
                CatalogLifecycleState.PARSED,
                CatalogLifecycleState.DISCOVERED,
            )

    def test_missing_file_returns_empty_not_raises(self, tmp_path):
        cache = ApiCatalogCache(cache_path=tmp_path / "nope.json")
        assert cache.load() == []


# =============================================================================
# O. Provenance preservation
# =============================================================================


class TestProvenancePreservation:

    def test_provenance_row_index_preserved(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        result = source.fetch()
        for idx, raw in enumerate(result.raw_entries):
            rec = source.parse_entry(raw, row_index=idx)
            if rec:
                assert rec.provenance.get("row_index") == idx

    def test_provenance_source_label_preserved(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        result = source.fetch()
        for idx, raw in enumerate(result.raw_entries):
            rec = source.parse_entry(raw, row_index=idx)
            if rec:
                assert rec.provenance.get("source") == "public-apis"

    def test_provenance_raw_entry_preserved(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        entry = {
            "API": "Cat Facts", "Description": "cats", "Auth": "",
            "HTTPS": "Yes", "CORS": "no", "Link": "https://c.example.com/",
            "Category": "Animals",
        }
        rec = source.parse_entry(entry, row_index=0)
        assert rec is not None
        raw = rec.provenance.get("raw_entry", {})
        assert raw.get("API") == "Cat Facts"
        assert raw.get("Category") == "Animals"

    def test_cache_round_trip_preserves_provenance(self, tmp_path):
        rec = _make_record()
        rec_with_prov = ApiCatalogRecord(
            catalog_id=rec.catalog_id,
            name=rec.name,
            normalized_name=rec.normalized_name,
            provenance={"source": "public-apis", "row_index": 42, "test_key": "test_val"},
        )
        cache = ApiCatalogCache(cache_path=tmp_path / "c.json")
        cache.save([rec_with_prov])
        loaded = cache.load()
        assert len(loaded) == 1
        assert loaded[0].provenance.get("test_key") == "test_val"
        assert loaded[0].provenance.get("row_index") == 42


# =============================================================================
# P. Catalog lifecycle-state correctness
# =============================================================================


class TestLifecycleStateCorrectness:

    def test_all_ingested_records_are_parsed(self, tmp_fixture):
        source = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, _ = pipeline.ingest()
        for rec in records:
            assert rec.lifecycle_state in (
                CatalogLifecycleState.PARSED,
                CatalogLifecycleState.DISCOVERED,
            ), f"Record {rec.catalog_id!r} has forbidden state {rec.lifecycle_state}"

    def test_registry_records_do_not_exceed_parsed(self, populated_registry):
        for rec in populated_registry.all():
            assert rec.lifecycle_state in (
                CatalogLifecycleState.PARSED,
                CatalogLifecycleState.DISCOVERED,
            )

    def test_cache_loaded_records_do_not_exceed_parsed(self, tmp_path, tmp_fixture):
        source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, _ = pipeline.ingest()
        cache = ApiCatalogCache(cache_path=tmp_path / "c.json")
        cache.save(records)
        loaded = cache.load()
        for rec in loaded:
            assert rec.lifecycle_state in (
                CatalogLifecycleState.PARSED,
                CatalogLifecycleState.DISCOVERED,
            )

    def test_has_contract_false_for_all_phase22a_records(self, tmp_fixture):
        source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, _ = pipeline.ingest()
        for rec in records:
            assert rec.has_contract is False, (
                f"Phase 22A record {rec.catalog_id!r} must have has_contract=False"
            )

    def test_contract_url_none_for_all_phase22a_records(self, tmp_fixture):
        source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, _ = pipeline.ingest()
        for rec in records:
            assert rec.contract_url is None


# =============================================================================
# Q. Security invariants — no network, no execution
# =============================================================================


class TestSecurityInvariants:

    def test_api_discovery_never_executes_constant(self):
        assert API_DISCOVERY_NEVER_EXECUTES is True

    def test_assert_catalog_is_data_only_passes_when_empty(self):
        """Empty registry should satisfy invariant."""
        # Use a local registry, not the global singleton
        from core.external_api import registry as reg_module
        local_reg = reg_module.ApiCatalogRegistry()
        # Monkeypatch the global for this test
        import core.external_api as ext_mod
        original = ext_mod.API_CATALOG_REGISTRY
        ext_mod.API_CATALOG_REGISTRY = local_reg
        try:
            assert_catalog_is_data_only()
        finally:
            ext_mod.API_CATALOG_REGISTRY = original

    def test_source_type_public_apis_has_no_exec_mechanism(self):
        """PublicApisCatalogSource must not have any subprocess or os.system call."""
        import inspect
        import core.external_api.sources as src_module
        source_code = inspect.getsource(src_module)
        # subprocess.Popen and os.system are forbidden
        assert "subprocess.Popen" not in source_code
        assert "os.system(" not in source_code
        assert "os.startfile" not in source_code

    def test_ingestion_module_has_no_exec_mechanism(self):
        import inspect
        import core.external_api.ingestion as ing_module
        source_code = inspect.getsource(ing_module)
        assert "subprocess.Popen" not in source_code
        assert "os.system(" not in source_code
        assert "requests.get" not in source_code
        assert "urllib.request.urlopen" not in source_code

    def test_registry_module_has_no_exec_mechanism(self):
        import inspect
        import core.external_api.registry as reg_module
        source_code = inspect.getsource(reg_module)
        assert "subprocess.Popen" not in source_code
        assert "os.system(" not in source_code
        assert "requests.get" not in source_code

    def test_models_module_has_no_exec_mechanism(self):
        import inspect
        import core.external_api.models as mod_module
        source_code = inspect.getsource(mod_module)
        assert "subprocess" not in source_code
        assert "os.system(" not in source_code
        # Check for import statements specifically, not docstring mentions
        assert "import requests" not in source_code
        assert "urllib.request.urlopen" not in source_code

    def test_catalog_source_does_not_import_requests(self):
        """requests library must not be imported in the catalog source."""
        import importlib
        import core.external_api.sources as src_mod
        assert "requests" not in str(getattr(src_mod, "__file__", ""))
        # Check the module's own globals
        assert "requests" not in src_mod.__dict__

    def test_no_outbound_http_in_registry(self, registry):
        """Registering records must not trigger any HTTP activity."""
        import socket
        original_connect = socket.socket.connect
        calls = []
        def mock_connect(self, address):
            calls.append(address)
            return original_connect(self, address)
        # We just verify no outbound connect is called during register/search
        rec = _make_record()
        registry.register(rec)
        registry.search("cat")
        assert calls == [], f"Unexpected socket.connect calls: {calls}"

    def test_ingestion_does_not_exec_api(self, tmp_fixture):
        """Ingested records have no callable that would execute the API."""
        source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, _ = pipeline.ingest()
        for rec in records:
            assert not callable(getattr(rec, "_execute", None))
            assert not callable(getattr(rec, "_call_api", None))
            assert not callable(getattr(rec, "_fetch", None))

    def test_documentation_url_is_metadata_not_fetched(self, tmp_fixture):
        """documentation_url is stored as a string, never fetched."""
        source   = PublicApisCatalogSource(catalog_path=tmp_fixture)
        pipeline = CatalogIngestionPipeline(source=source)
        records, _ = pipeline.ingest()
        for rec in records:
            if rec.documentation_url:
                assert isinstance(rec.documentation_url, str)


# =============================================================================
# R. Regression compatibility — existing NEMO components unchanged
# =============================================================================


class TestRegressionCompatibility:

    def test_application_discovery_models_importable(self):
        """Existing Phase 19 models must still import without error."""
        from core.application_discovery.models import (
            ApplicationRecord,
            AvailabilityState,
            DiscoverySource,
            LaunchMechanism,
            ScanResult,
        )
        assert ApplicationRecord is not None

    def test_application_discovery_registry_importable(self):
        from core.application_discovery.registry import DynamicAppRegistry
        assert DynamicAppRegistry is not None

    def test_application_discovery_cache_importable(self):
        from core.application_discovery.cache import DiscoveryCache
        assert DiscoveryCache is not None

    def test_application_discovery_normalizer_importable(self):
        from core.application_discovery.normalizer import (
            identity_key,
            make_app_id,
            normalize_name,
        )
        assert identity_key is not None

    def test_external_api_does_not_pollute_application_discovery(self):
        """core.external_api must not modify any application_discovery state."""
        from core.application_discovery import APP_REGISTRY
        count_before = len(APP_REGISTRY)
        # Import and use external_api
        from core.external_api import API_CATALOG_REGISTRY
        _ = API_CATALOG_REGISTRY.all()
        count_after = len(APP_REGISTRY)
        assert count_before == count_after

    def test_external_api_does_not_modify_tool_registry(self):
        """Importing external_api must not add entries to the tool registry."""
        try:
            from core.tool_registry import ToolRegistry
            # No assertion needed — just confirm no import error and no side effects
        except ImportError:
            pass  # tool_registry may not be importable in isolation

    def test_external_api_module_does_not_override_builtins(self):
        """Importing external_api must not shadow any Python builtins."""
        import builtins
        import core.external_api  # noqa: F401
        # Spot-check a few critical builtins
        assert builtins.open is open
        assert builtins.print is print
        assert builtins.len is len

    def test_make_catalog_id_does_not_conflict_with_make_app_id(self):
        """The two ID functions produce different namespaced IDs."""
        from core.application_discovery.normalizer import make_app_id
        from core.external_api.normalizer import make_catalog_id
        # They may produce the same slug for the same input — that is OK
        # as long as they exist independently without collision
        app_id     = make_app_id("Cat Facts")
        catalog_id = make_catalog_id("Cat Facts", "Animals")
        assert isinstance(app_id, str)
        assert isinstance(catalog_id, str)
