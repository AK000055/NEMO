"""
tests/test_phase25b_api_response_rendering.py
===============================================
NEMO Phase 25B + 25B-H — API Response Rendering Tests

Tests for the user-facing API response rendering capability introduced
in Phase 25B, and the field-name-aware credential redaction hardening
added in Phase 25B-H. Covers:

  ORIGINAL 12 CASES (Phase 25B):
  1.  dict response → formatted key:value output
  2.  list response → formatted item output
  3.  scalar response → value rendered
  4.  missing response_data → plain header (no crash)
  5.  empty string response_data → plain header
  6.  malformed/non-string input → plain header
  7.  large payload → truncated with notice
  8.  credential patterns → [REDACTED]
  9.  non-API response text unchanged (regression)
  10. API failure not rendered as success
  11. formatted text reaches user-facing response field
  12. execution_summary["response_data"] not mutated by formatting

  PHASE 25B-H ADDITIONS:
  13. Opaque access_token value redacted
  14. Opaque refresh_token value redacted
  15. Opaque client_secret value redacted
  16. Opaque authorization value redacted
  17. Opaque api_key value redacted
  18. Opaque password value redacted
  19. Case-insensitive key matching (ACCESS_TOKEN, Password)
  20. camelCase variant matching (accessToken, refreshToken)
  21. Hyphenated variant matching (client-secret, API-KEY)
  22. Nested sensitive fields inside top-level dict
  23. Sensitive fields inside list of objects
  24. Recognised-pattern secrets inside ordinary fields still redacted
  25. Ordinary non-sensitive fields remain readable
  26. Output-size limits still effective after hardening
  27. Source response_data not mutated by hardened formatter
  28. Real AgentController.handle() integration — API success path
  29. Real AgentController.handle() integration — API failure path
  30. Real AgentController.handle() integration — sensitive field in response

All tests use mock subsystems — no real HTTP, no real LLM calls.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest

# ── Import target ─────────────────────────────────────────────────────────────
from core.agent_controller import AgentController, AgentRequest


# ─────────────────────────────────────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────────────────────────────────────

def _build_execution_summary(
    *,
    api_executed: bool = True,
    operation_id: str = "test-op",
    http_status_code: int = 200,
    response_data: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a minimal execution_summary dict mirroring the real structure."""
    summary: Dict[str, Any] = {
        "api_executed": api_executed,
        "operation_id": operation_id,
        "http_status_code": http_status_code,
    }
    if response_data is not None:
        summary["response_data"] = response_data
    return summary


def _build_mock_intent_result(intent: str = "api_call") -> MagicMock:
    ir = MagicMock()
    ir.intent = intent
    ir.confidence = 0.95
    ir.reason = "test"
    ir.entities = {}
    ir.method = "test"
    return ir


def _make_controller(*, api_service: Any = None) -> AgentController:
    """
    Build an AgentController with all required subsystems mocked.

    When ``api_service`` is supplied it is attached via
    attach_api_capability_service() so Stage 7.6 is exercised.
    """
    # Intent router: returns a high-confidence intent that does NOT trigger
    # clarification or destructive confirmation.
    intent_result = MagicMock()
    intent_result.intent = "api_call"
    intent_result.confidence = 0.95
    intent_result.method = "mock"
    intent_result.entities = {}

    ir = MagicMock()
    ir.classify.return_value = intent_result

    # Decision router
    decision_result = MagicMock()
    decision_result.engine = "mock"
    decision_result.provider = None
    decision_result.planner_required = False

    dr = MagicMock()
    dr.decide.return_value = decision_result

    # Provider manager — select_provider may raise; handle() swallows it
    pm = MagicMock()
    pm.select_provider.return_value = (None, "no provider")

    # Planner, monitor, memory, context: minimal mocks
    planner = MagicMock()
    monitor = MagicMock()
    memory = MagicMock()
    ctx = MagicMock()

    ctrl = AgentController(
        intent_router=ir,
        decision_router=dr,
        provider_manager=pm,
        autonomous_planner=planner,
        execution_monitor=monitor,
        memory=memory,
        context_engine=ctx,
        require_confirmation_for=set(),   # disable destructive confirmation gate
    )

    if api_service is not None:
        ctrl.attach_api_capability_service(api_service)

    return ctrl


def _make_api_service(
    *,
    response_body: str,
    is_success: bool = True,
    operation_id: str = "weather-op",
    http_status: int = 200,
) -> MagicMock:
    """
    Build a mock ApiCapabilityService that returns a successful API result
    containing ``response_body``.

    The mock satisfies the Stage 7.6 protocol:
      discover() → ApiDiscoveryResult with top_candidate
      top_candidate.operation.operation_id
      execute_capability() → ApiCapabilityResult with execution_result
      execution_result.is_success / .http_status_code / .response_body
    """
    # --- operation ---
    op = MagicMock()
    op.operation_id = operation_id
    op.catalog_id = "test-catalog"
    op.method = "GET"
    op.path = "/test"

    # --- candidate ---
    candidate = MagicMock()
    candidate.operation = op
    candidate.score = 0.85
    candidate.catalog_id = "test-catalog"
    candidate.contract = MagicMock()
    candidate.contract.catalog_id = "test-catalog"
    candidate.contract.server_urls = ["https://api.example.test"]

    # --- discovery result ---
    disc = MagicMock()
    disc.insufficient_evidence = False
    disc.top_candidate = candidate
    disc.policy_results = {}        # no pre-evaluated policy → Gate 3 (execution)
    disc.is_ambiguous = False

    # --- execution result ---
    exec_res = MagicMock()
    exec_res.is_success = is_success
    exec_res.http_status_code = http_status
    exec_res.response_body = response_body if is_success else None
    exec_res.error_message = None if is_success else "HTTP error"
    exec_res.outcome = MagicMock()
    exec_res.outcome.value = "SUCCESS" if is_success else "HTTP_ERROR"
    exec_res.to_dict.return_value = {"outcome": exec_res.outcome.value}

    # --- capability result ---
    cap_res = MagicMock()
    cap_res.executed = True
    cap_res.execution_result = exec_res
    cap_res.outcome_summary = "ok" if is_success else "error"

    # --- service ---
    svc = MagicMock()
    svc.discover.return_value = disc
    svc.execute_capability.return_value = cap_res
    # Internal attr accessed by Stage 7.6 to resolve base_url
    svc._catalog_registry = MagicMock()
    cat_rec = MagicMock()
    cat_rec.base_url = "https://api.example.test"
    svc._catalog_registry.get.return_value = cat_rec
    # Policy engine: None → Stage 7.6 skips Gate 1/2 and goes straight to Gate 3
    svc._policy_engine = None

    return svc


# ═════════════════════════════════════════════════════════════════════════════
# Test Group 1 — _format_api_response: unit-level (Phase 25B originals)
# ═════════════════════════════════════════════════════════════════════════════

class TestFormatApiResponse:
    """Direct unit tests for AgentController._format_api_response()."""

    def test_dict_response_formatted_as_key_value(self):
        """Case 1: JSON dict → key:value lines."""
        payload = json.dumps({"temperature": 22, "city": "London", "unit": "C"})
        result = AgentController._format_api_response(payload, "get-weather")
        assert result.startswith("Result:")
        assert "temperature: 22" in result
        assert "city: London" in result
        assert "unit: C" in result

    def test_list_response_formatted_as_items(self):
        """Case 2: JSON list → indexed item lines."""
        payload = json.dumps([
            {"name": "repo1", "stars": 100},
            {"name": "repo2", "stars": 200},
        ])
        result = AgentController._format_api_response(payload, "list-repos")
        assert result.startswith("Result:")
        assert "[0]" in result
        assert "[1]" in result
        assert "repo1" in result
        assert "repo2" in result

    def test_scalar_integer_rendered(self):
        """Case 3a: JSON scalar integer → rendered."""
        result = AgentController._format_api_response("42", "get-count")
        assert result.startswith("Result:")
        assert "42" in result

    def test_scalar_boolean_rendered(self):
        """Case 3b: JSON scalar boolean → rendered."""
        result = AgentController._format_api_response("true", "check-flag")
        assert result.startswith("Result:")
        assert "True" in result or "true" in result

    def test_empty_string_returns_empty(self):
        """Case 5: empty string → empty string (caller uses plain header)."""
        assert AgentController._format_api_response("", "op") == ""

    def test_whitespace_only_returns_empty(self):
        """Case 5b: whitespace-only → empty string."""
        assert AgentController._format_api_response("   \n  ", "op") == ""

    def test_non_string_returns_empty(self):
        """Case 6: non-string input → empty string (no crash)."""
        assert AgentController._format_api_response(None, "op") == ""      # type: ignore[arg-type]
        assert AgentController._format_api_response(123, "op") == ""        # type: ignore[arg-type]
        assert AgentController._format_api_response([], "op") == ""         # type: ignore[arg-type]
        assert AgentController._format_api_response({}, "op") == ""         # type: ignore[arg-type]

    def test_large_payload_truncated_with_notice(self):
        """Case 7: payload > 4000 chars → truncated, notice in output."""
        big = json.dumps({"data": "x" * 5000})
        result = AgentController._format_api_response(big, "big-op")
        assert "truncated" in result.lower()

    def test_bearer_token_redacted(self):
        """Case 8a: Bearer token in value → [REDACTED]."""
        payload = json.dumps({"token": "Bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9xxxxx"})
        result = AgentController._format_api_response(payload, "auth-op")
        assert "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9xxxxx" not in result

    def test_api_key_pattern_in_ordinary_field_redacted(self):
        """Case 8b: api_key pattern value in ordinary field → [REDACTED]."""
        payload = '{"info": "sk-abcdef1234567890abcdef"}'
        result = AgentController._format_api_response(payload, "key-op")
        assert "sk-abcdef1234567890abcdef" not in result

    def test_sk_prefix_token_redacted(self):
        """Case 8c: sk- prefixed token (OpenAI-style) → [REDACTED]."""
        payload = json.dumps({"meta": "sk-" + "a" * 25})
        result = AgentController._format_api_response(payload, "key-op")
        assert "sk-" + "a" * 25 not in result

    def test_ghp_token_redacted(self):
        """Case 8d: GitHub PAT (ghp_) in value → [REDACTED]."""
        payload = json.dumps({"info": "ghp_" + "B" * 25})
        result = AgentController._format_api_response(payload, "gh-op")
        assert "ghp_" + "B" * 25 not in result

    def test_plain_text_response_rendered(self):
        """Plain text (non-JSON) response rendered as plain text."""
        result = AgentController._format_api_response("Hello, world!", "text-op")
        assert result.startswith("Result:")
        assert "Hello, world!" in result

    def test_dict_many_keys_capped(self):
        """Dicts with more than 12 keys show only the first 12 plus a summary."""
        payload = json.dumps({f"key{i}": i for i in range(20)})
        result = AgentController._format_api_response(payload, "big-dict")
        assert "more field" in result

    def test_list_many_items_capped(self):
        """Lists with more than 8 items show only the first 8 plus a summary."""
        payload = json.dumps([{"id": i} for i in range(15)])
        result = AgentController._format_api_response(payload, "big-list")
        assert "more item" in result

    def test_execution_summary_not_mutated(self):
        """Case 12: execution_summary dict not mutated by formatting call."""
        original_data = json.dumps({"temp": 15})
        summary = _build_execution_summary(response_data=original_data)
        intent = _build_mock_intent_result()
        AgentController._build_response_text(
            True, intent, summary, None,
            response_data=summary.get("response_data"),
        )
        assert summary["response_data"] == original_data
        assert summary["api_executed"] is True


# ═════════════════════════════════════════════════════════════════════════════
# Test Group 2 — _build_response_text integration (Phase 25B originals)
# ═════════════════════════════════════════════════════════════════════════════

class TestBuildResponseText:
    """Tests for _build_response_text() with the response_data parameter."""

    def test_no_response_data_gives_plain_header(self):
        """Case 4: no response_data key → plain header only."""
        summary: Dict[str, Any] = {
            "api_executed": True,
            "operation_id": "test-op",
            "http_status_code": 200,
        }
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(True, intent, summary, None)
        assert "completed" in text.lower() or "test-op" in text
        assert "Result:" not in text

    def test_empty_response_data_gives_plain_header(self):
        """Case 5: empty string response_data → plain header."""
        summary = _build_execution_summary(response_data="")
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(
            True, intent, summary, None,
            response_data=summary.get("response_data"),
        )
        assert "Result:" not in text

    def test_dict_response_data_appended_to_header(self):
        """Case 11a: dict response_data → header + formatted result in text."""
        payload = json.dumps({"temperature": 22, "humidity": 65})
        summary = _build_execution_summary(response_data=payload)
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(
            True, intent, summary, None,
            response_data=summary.get("response_data"),
        )
        assert "test-op" in text
        assert "Result:" in text
        assert "temperature: 22" in text
        assert "humidity: 65" in text

    def test_api_failure_not_rendered_as_success(self):
        """Case 10: success=False → error message, no API result rendered."""
        summary = {
            "api_executed": True,
            "operation_id": "fail-op",
            "http_status_code": 500,
            "error": "Internal server error",
            "response_data": json.dumps({"detail": "boom"}),
        }
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(
            False, intent, summary, None,
            response_data=summary.get("response_data"),
        )
        assert "error" in text.lower()
        assert "Result:" not in text

    def test_non_api_response_unchanged(self):
        """Case 9: non-API execution_summary → step-count text, unaffected."""
        summary = {
            "status": "ok",
            "steps_passed": 3,
            "steps_failed": 0,
            "steps_skipped": 0,
        }
        intent = _build_mock_intent_result(intent="open_app")
        text = AgentController._build_response_text(True, intent, summary, None)
        assert "3" in text
        assert "Result:" not in text

    def test_list_response_data_appended(self):
        """List response_data rendered and appended to header."""
        payload = json.dumps([{"id": 1, "name": "alpha"}, {"id": 2, "name": "beta"}])
        summary = _build_execution_summary(operation_id="list-op", response_data=payload)
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(
            True, intent, summary, None,
            response_data=summary.get("response_data"),
        )
        assert "list-op" in text
        assert "Result:" in text
        assert "[0]" in text

    def test_malformed_response_data_gives_plain_header(self):
        """Case 6b: non-string response_data type → plain header, no crash."""
        summary = _build_execution_summary(response_data=None)
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(
            True, intent, summary, None,
            response_data={"not": "a-string"},  # type: ignore[arg-type]
        )
        assert "Result:" not in text

    def test_credential_in_response_data_redacted(self):
        """Credential in response_data (ghp_ pattern) → [REDACTED] in output."""
        secret = "ghp_" + "X" * 25
        payload = json.dumps({"info": secret})
        summary = _build_execution_summary(response_data=payload)
        intent = _build_mock_intent_result()
        text = AgentController._build_response_text(
            True, intent, summary, None,
            response_data=summary.get("response_data"),
        )
        assert secret not in text


# ═════════════════════════════════════════════════════════════════════════════
# Test Group 3 — Phase 25B-H: field-name-aware redaction
# ═════════════════════════════════════════════════════════════════════════════

class TestFieldNameAwareRedaction:
    """
    Phase 25B-H: verify that opaque secrets under sensitive field names
    are redacted regardless of value format.
    """

    def _r(self, payload: str) -> str:
        return AgentController._format_api_response(payload, "probe")

    # ── Opaque value cases (no recognised prefix) ─────────────────────────────

    def test_opaque_access_token_redacted(self):
        """Case 13: opaque value under access_token → [REDACTED]."""
        secret = "eyJhbGciOiJSUzI1NiJ9." + "A" * 50
        result = self._r(json.dumps({"access_token": secret, "expires_in": 3600}))
        assert secret not in result
        assert "[REDACTED]" in result
        # non-sensitive field must remain
        assert "expires_in: 3600" in result

    def test_opaque_refresh_token_redacted(self):
        """Case 14: opaque value under refresh_token → [REDACTED]."""
        secret = "eyJhbGciOiJSUzI1NiJ9." + "B" * 50
        result = self._r(json.dumps({"refresh_token": secret, "scope": "read"}))
        assert secret not in result
        assert "[REDACTED]" in result
        assert "scope: read" in result

    def test_opaque_client_secret_redacted(self):
        """Case 15: opaque value under client_secret → [REDACTED]."""
        secret = str(uuid.uuid4()).replace("-", "")
        result = self._r(json.dumps({"client_secret": secret, "client_id": "app123"}))
        assert secret not in result
        assert "[REDACTED]" in result
        assert "client_id: app123" in result

    def test_opaque_authorization_redacted(self):
        """Case 16: opaque value under authorization → [REDACTED]."""
        secret = "SomeOpaqueOAuthValue" + "X" * 30
        result = self._r(json.dumps({"authorization": secret, "user": "alice"}))
        assert secret not in result
        assert "[REDACTED]" in result
        assert "user: alice" in result

    def test_opaque_api_key_redacted(self):
        """Case 17: opaque value under api_key → [REDACTED]."""
        secret = "plainapikey" + "K" * 20
        result = self._r(json.dumps({"api_key": secret, "version": "v1"}))
        assert secret not in result
        assert "[REDACTED]" in result
        assert "version: v1" in result

    def test_opaque_password_redacted(self):
        """Case 18: opaque value under password → [REDACTED]."""
        secret = "hunter2" + "p" * 20
        result = self._r(json.dumps({"password": secret, "username": "admin"}))
        assert secret not in result
        assert "[REDACTED]" in result
        assert "username: admin" in result

    # ── Case sensitivity ──────────────────────────────────────────────────────

    def test_case_insensitive_ACCESS_TOKEN(self):
        """Case 19a: ACCESS_TOKEN (uppercase) → [REDACTED]."""
        secret = "uppercaseTokenValue" + "U" * 20
        result = self._r(json.dumps({"ACCESS_TOKEN": secret}))
        assert secret not in result

    def test_case_insensitive_Password(self):
        """Case 19b: Password (mixed case) → [REDACTED]."""
        secret = "mixedCasePassword" + "P" * 10
        result = self._r(json.dumps({"Password": secret}))
        assert secret not in result

    # ── camelCase variants ────────────────────────────────────────────────────

    def test_camelCase_accessToken(self):
        """Case 20a: accessToken (camelCase) → [REDACTED]."""
        secret = "camelCaseOpaque" + "C" * 25
        result = self._r(json.dumps({"accessToken": secret, "ok": True}))
        assert secret not in result

    def test_camelCase_refreshToken(self):
        """Case 20b: refreshToken (camelCase) → [REDACTED]."""
        secret = "camelCaseOpaque" + "D" * 25
        result = self._r(json.dumps({"refreshToken": secret}))
        assert secret not in result

    # ── Hyphenated variants ───────────────────────────────────────────────────

    def test_hyphenated_client_secret(self):
        """Case 21a: client-secret (hyphenated) → [REDACTED]."""
        secret = "hyphenatedSecret" + "F" * 20
        result = self._r(json.dumps({"client-secret": secret}))
        assert secret not in result

    def test_hyphenated_API_KEY(self):
        """Case 21b: API-KEY (uppercase hyphenated) → [REDACTED]."""
        secret = "hyphenatedKey" + "G" * 20
        result = self._r(json.dumps({"API-KEY": secret}))
        assert secret not in result

    # ── Nested structures ─────────────────────────────────────────────────────

    def test_nested_sensitive_field_in_top_dict(self):
        """Case 22: nested dict value under sensitive key → [REDACTED]."""
        secret = "nestedSecret" + "N" * 20
        # The formatter renders top-level dict keys; nested dict is a value
        # that gets stringified by _safe_val. The key 'credentials' is NOT
        # sensitive, but 'access_token' IS. When v is itself a dict, str(v)
        # is the dict repr — _safe_val receives key='access_token' and
        # short-circuits to [REDACTED] for the whole value.
        result = self._r(json.dumps({"access_token": {"inner": secret}, "ok": 1}))
        assert secret not in result
        assert "[REDACTED]" in result

    def test_sensitive_fields_inside_list_items(self):
        """Case 23: sensitive field inside list of objects → [REDACTED]."""
        secret_a = "listSecretA" + "L" * 20
        secret_b = "listSecretB" + "M" * 20
        payload = json.dumps([
            {"user": "alice", "access_token": secret_a},
            {"user": "bob",   "access_token": secret_b},
        ])
        result = AgentController._format_api_response(payload, "list-op")
        assert secret_a not in result
        assert secret_b not in result
        # Non-sensitive field should be visible (list items show first 2 keys)
        assert "alice" in result or "bob" in result

    # ── Layer 1 still fires on ordinary fields ────────────────────────────────

    def test_recognised_pattern_in_ordinary_field_still_redacted(self):
        """Case 24: ghp_* value in a non-sensitive field → Layer 1 still fires."""
        secret = "ghp_" + "Z" * 25
        result = self._r(json.dumps({"description": secret, "count": 5}))
        assert secret not in result
        assert "count: 5" in result

    # ── Non-sensitive fields remain readable ──────────────────────────────────

    def test_non_sensitive_fields_not_over_redacted(self):
        """Case 25: ordinary fields (temperature, city, token_count) remain readable."""
        payload = json.dumps({
            "temperature": 22,
            "city": "London",
            "token_count": 150,
            "total_tokens": 300,
            "status": "ok",
        })
        result = self._r(payload)
        assert "temperature: 22" in result
        assert "city: London" in result
        assert "token_count: 150" in result
        assert "total_tokens: 300" in result
        assert "status: ok" in result

    # ── Output bounds unaffected ──────────────────────────────────────────────

    def test_output_size_limits_still_effective(self):
        """Case 26: large payload still bounded and truncation notice present."""
        big = json.dumps({"data": "x" * 5000, "access_token": "secret" * 100})
        result = AgentController._format_api_response(big, "big-op")
        assert len(result) < 6000
        assert "truncated" in result.lower()

    def test_source_response_data_not_mutated(self):
        """Case 27: _format_api_response must not mutate its input."""
        original = json.dumps({"access_token": "opaque" * 10, "ok": True})
        copy_before = original[:]
        AgentController._format_api_response(original, "op")
        assert original == copy_before


# ═════════════════════════════════════════════════════════════════════════════
# Test Group 4 — Real AgentController.handle() integration (Phase 25B-H)
# ═════════════════════════════════════════════════════════════════════════════

class TestHandleIntegration:
    """
    Cases 28-30: exercises the production AgentController.handle() path
    including Stage 7.6 (External API Capabilities), the
    execution_summary["response_data"] wiring, and _build_response_text().

    What is genuinely exercised:
    - AgentController.__init__ with all required subsystems
    - handle() Stages 1-7 with mocked sub-components
    - Stage 7.6 discovery → Gate 3 execution → execution_summary population
    - The call-site at _build_response_text(response_data=execution_summary.get(...))
    - AgentResponse.response content

    What is mocked:
    - IntentRouter.classify() → returns fixed IntentResult
    - DecisionRouter.decide() → returns fixed DecisionResult
    - ProviderManager.select_provider() → returns (None, "no provider")
    - ApiCapabilityService.discover() → returns discovery with top_candidate
    - ApiCapabilityService.execute_capability() → returns ApiCapabilityResult
    - Memory / context / planner / monitor
    """

    def test_handle_api_success_response_rendered(self):
        """
        Case 28: handle() with successful API execution → response contains
        formatted API data.
        """
        payload = json.dumps({"temperature": 18, "city": "Paris", "unit": "C"})
        svc = _make_api_service(response_body=payload, operation_id="get-weather")
        ctrl = _make_controller(api_service=svc)

        request = AgentRequest(text="What is the weather in Paris?")
        resp = ctrl.handle(request)

        assert resp is not None
        assert resp.success is True
        assert "get-weather" in resp.response
        assert "Result:" in resp.response
        assert "temperature: 18" in resp.response
        assert "city: Paris" in resp.response

    def test_handle_api_failure_not_rendered_as_success(self):
        """
        Case 29: handle() with failed API execution → response is an error
        message, not a formatted API result.
        """
        svc = _make_api_service(
            response_body="",
            is_success=False,
            http_status=503,
            operation_id="get-weather",
        )
        ctrl = _make_controller(api_service=svc)

        request = AgentRequest(text="What is the weather?")
        resp = ctrl.handle(request)

        assert resp is not None
        # success=False → _build_response_text returns error text
        assert resp.success is False or "error" in resp.response.lower() or "Result:" not in resp.response

    def test_handle_sensitive_field_in_api_response_redacted(self):
        """
        Case 30: handle() where the API response body contains a sensitive
        field → the final AgentResponse.response must not expose the secret.
        """
        # Build a response body with a mix of safe and sensitive fields
        secret = "opaqueRefreshToken" + "R" * 30
        payload = json.dumps({
            "temperature": 21,
            "refresh_token": secret,
            "city": "Berlin",
        })
        svc = _make_api_service(response_body=payload, operation_id="api-op")
        ctrl = _make_controller(api_service=svc)

        request = AgentRequest(text="Get current conditions")
        resp = ctrl.handle(request)

        assert resp is not None
        # Secret must NOT appear in user-facing response
        assert secret not in resp.response
        # Non-sensitive fields should be visible
        assert "temperature: 21" in resp.response or "city: Berlin" in resp.response
        # [REDACTED] should appear in place of the secret
        assert "[REDACTED]" in resp.response
