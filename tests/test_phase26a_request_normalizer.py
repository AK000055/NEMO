"""
tests/test_phase26a_request_normalizer.py
=========================================
NEMO Phase 26A — Request Normalizer and Execution Boundary Tests.

Tests:
  1. Valid request text normalization (whitespace collapsed, control chars stripped)
  2. Non-dict metadata rejected fail-closed
  3. Empty and whitespace-only text rejected
  4. Malformed dev_task_token detected fail-closed
  5. Trust tier classification (TIER_A, TIER_B, TIER_C)
  6. Destructive filesystem operations gated by confirmation
  7. Legitimate confirmed filesystem operation allowed
"""

import pytest
from unittest.mock import MagicMock

from core.request_normalizer import (
    RequestNormalizer,
    NormalizedRequest,
    TrustTier,
)
from core.agent_controller import (
    AgentController,
    AgentRequest,
    AgentResponse,
    AgentState,
)


def _make_controller_with_filesystem():
    mock_router = MagicMock()
    # Classifies "delete file report.txt" as "filesystem" (as observed in production)
    def fake_classify(text):
        res = MagicMock()
        res.intent = "filesystem"
        res.confidence = 0.95
        res.method = "rule"
        res.entities = {"path": "report.txt"}
        res.reason = text
        return res
    mock_router.classify.side_effect = fake_classify

    mock_decision = MagicMock()
    mock_dec_res = MagicMock()
    mock_dec_res.engine = "direct"
    mock_dec_res.provider = "openai"
    mock_dec_res.planner_required = False
    mock_decision.decide.return_value = mock_dec_res

    mock_memory = MagicMock()
    mock_context = MagicMock()
    mock_monitor = MagicMock()
    mock_provider = MagicMock()
    mock_planner = MagicMock()
    mock_provider.select_provider.return_value = ("openai", "default")

    controller = AgentController(
        intent_router=mock_router,
        decision_router=mock_decision,
        provider_manager=mock_provider,
        autonomous_planner=mock_planner,
        execution_monitor=mock_monitor,
        memory=mock_memory,
        context_engine=mock_context,
    )
    return controller


def test_text_normalization_cleans_control_characters():
    """RequestNormalizer removes non-printable ASCII chars and collapses whitespace."""
    normalizer = RequestNormalizer()
    dirty_text = "\x00\x07  delete \x1b\x0c file  report.txt   \r\n"
    cleaned = normalizer.normalize_text(dirty_text)

    # All control characters stripped, extra spaces collapsed
    assert "\x00" not in cleaned
    assert "\x07" not in cleaned
    assert "\x1b" not in cleaned
    assert "\x0c" not in cleaned
    assert cleaned == "delete file report.txt"


def test_non_dict_metadata_rejected():
    """Non-dict metadata fails closed with clear error message."""
    normalizer = RequestNormalizer()

    req = MagicMock()
    req.text = "test query"
    req.metadata = ["not", "a", "dict"]

    valid, norm, err = normalizer.validate_and_normalize(req)
    assert valid is False
    assert norm is None
    assert "metadata must be a dictionary" in err


def test_empty_and_whitespace_text_rejected():
    """Empty or whitespace-only text is rejected."""
    normalizer = RequestNormalizer()

    req1 = MagicMock()
    req1.text = "   \t\n  "
    req1.metadata = {}
    valid1, norm1, err1 = normalizer.validate_and_normalize(req1)
    assert valid1 is False
    assert "Empty request" in err1

    req2 = MagicMock()
    req2.text = ""
    req2.metadata = {}
    valid2, norm2, err2 = normalizer.validate_and_normalize(req2)
    assert valid2 is False


def test_malformed_dev_task_token_detected():
    """Present but invalid dev_task_token (e.g. integer or empty string) is flagged malformed."""
    normalizer = RequestNormalizer()

    # Integer token
    req_int = MagicMock()
    req_int.text = "build project"
    req_int.metadata = {"dev_task_token": 12345}
    valid, norm, err = normalizer.validate_and_normalize(req_int)
    assert valid is True
    assert norm.token_is_malformed is True
    assert norm.dev_token is None
    assert "int" in norm.malformed_reason

    # Whitespace token
    req_ws = MagicMock()
    req_ws.text = "build project"
    req_ws.metadata = {"dev_task_token": "   "}
    valid, norm, err = normalizer.validate_and_normalize(req_ws)
    assert valid is True
    assert norm.token_is_malformed is True
    assert norm.dev_token is None


def test_trust_tier_classification():
    """Requests are correctly categorized into Tier A, Tier B, or Tier C."""
    normalizer = RequestNormalizer()

    # Tier A: standard user CLI/UI request
    req_a = MagicMock(text="open chrome", source="cli", metadata={})
    _, norm_a, _ = normalizer.validate_and_normalize(req_a)
    assert norm_a.trust_tier == TrustTier.TIER_A

    # Tier B: verified dev request with token
    req_b = MagicMock(text="edit main.py", source="cli", metadata={"dev_task_token": "valid-token-xyz"})
    _, norm_b, _ = normalizer.validate_and_normalize(req_b)
    assert norm_b.trust_tier == TrustTier.TIER_B
    assert norm_b.dev_token == "valid-token-xyz"

    # Tier C: untrusted external source
    req_c = MagicMock(text="run script", source="untrusted", metadata={})
    _, norm_c, _ = normalizer.validate_and_normalize(req_c)
    assert norm_c.trust_tier == TrustTier.TIER_C


def test_destructive_filesystem_operation_gated_by_confirmation():
    """
    Confirmed execution boundary gap fix:
    A request like 'delete file important_doc.txt' classifies as 'filesystem',
    but matches destructive patterns and MUST trigger WAITING_CONFIRMATION.
    """
    controller = _make_controller_with_filesystem()

    req = AgentRequest(text="delete file important_doc.txt")
    resp = controller.handle(req)

    assert resp.state == AgentState.WAITING_CONFIRMATION
    assert resp.needs_confirmation is True
    assert "Confirm?" in resp.response
    assert resp.metadata.get("pending_intent") == "filesystem"


def test_legitimate_confirmed_filesystem_operation_allowed():
    """
    When explicit matching confirmation is provided, destructive filesystem operation proceeds.
    """
    controller = _make_controller_with_filesystem()

    confirmed_req = AgentRequest(
        text="delete file important_doc.txt",
        metadata={
            "confirmed": True,
            "confirmed_intent": "filesystem",
        },
    )
    resp = controller.handle(confirmed_req)

    # Confirmation accepted: does not stall at WAITING_CONFIRMATION
    assert resp.state != AgentState.WAITING_CONFIRMATION
    assert resp.needs_confirmation is False
    assert resp.state == AgentState.COMPLETED
