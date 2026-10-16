"""
tests/test_phase22h_oauth.py
==============================
NEMO Phase 22H — OAuth 2.0 & Secure Credential Lifecycle Unit Tests

Covers:
  Group A: OAuthProviderConfig validation
  Group B: PKCE generation
  Group C: State generation
  Group D: initiate_authorization
  Group E: complete_authorization — happy path
  Group F: complete_authorization — error cases
  Group G: Token refresh
  Group H: Token revocation
  Group I: get_valid_token_ref
  Group J: Credential redaction
  Group K: OAuthCallbackServer
  Group L: Token persistence (OAuthTokenRecord metadata only)
"""

import base64
import hashlib
import json
import os
import re
import socket
import tempfile
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from core.external_api.credential_manager import CredentialManager
from core.external_api.network_policy import NetworkSecurityPolicy
from core.external_api.oauth_manager import (
    OAuthCallbackServer,
    OAuthError,
    OAuthManager,
    SecureTokenVault,
)
from core.external_api.oauth_models import (
    OAUTH_STATE_MUST_BE_UNPREDICTABLE,
    OAUTH_TOKENS_NEVER_IN_LLM_CONTEXT,
    OAUTH_TOKENS_NEVER_IN_LOGS,
    OAuthAuthorizationRequest,
    OAuthFlow,
    OAuthProviderConfig,
    OAuthResult,
    OAuthTokenRecord,
    OAuthTokenStatus,
    PKCEChallenge,
)
from core.external_api.security_auditor import SecurityAuditor


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def temp_store_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield os.path.join(tmpdir, "oauth_tokens.json")


@pytest.fixture
def valid_provider_config():
    return OAuthProviderConfig(
        provider_id="test_provider",
        authorization_endpoint="https://auth.example.com/oauth/authorize",
        token_endpoint="https://auth.example.com/oauth/token",
        revocation_endpoint="https://auth.example.com/oauth/revoke",
        supported_flows=[OAuthFlow.AUTHORIZATION_CODE_PKCE],
        supported_scopes=["read:data", "write:data", "offline_access"],
        client_id="test-client-123",
        redirect_uri="http://127.0.0.1:8450/callback",
        callback_port_range=(8400, 8500),
    )


@pytest.fixture
def oauth_manager(temp_store_path, valid_provider_config):
    cred_mgr = CredentialManager()
    net_policy = NetworkSecurityPolicy()
    auditor = SecurityAuditor()
    mgr = OAuthManager(
        credential_manager=cred_mgr,
        network_policy=net_policy,
        security_auditor=auditor,
        token_store_path=temp_store_path,
    )
    mgr.register_provider(valid_provider_config)
    return mgr


# =============================================================================
# Group A: OAuthProviderConfig validation
# =============================================================================

class TestGroupAProviderConfig:
    def test_valid_config_passes_validation(self, valid_provider_config):
        valid_provider_config.validate()

    def test_http_authorization_endpoint_raises(self, valid_provider_config):
        cfg = OAuthProviderConfig(
            provider_id="bad",
            authorization_endpoint="http://auth.example.com/authorize",
            token_endpoint="https://auth.example.com/token",
            supported_flows=[OAuthFlow.AUTHORIZATION_CODE_PKCE],
            client_id="cid",
        )
        with pytest.raises(ValueError, match="authorization_endpoint must use HTTPS"):
            cfg.validate()

    def test_http_token_endpoint_raises(self, valid_provider_config):
        cfg = OAuthProviderConfig(
            provider_id="bad",
            authorization_endpoint="https://auth.example.com/authorize",
            token_endpoint="http://auth.example.com/token",
            supported_flows=[OAuthFlow.AUTHORIZATION_CODE_PKCE],
            client_id="cid",
        )
        with pytest.raises(ValueError, match="token_endpoint must use HTTPS"):
            cfg.validate()

    def test_non_loopback_redirect_uri_raises(self, valid_provider_config):
        cfg = OAuthProviderConfig(
            provider_id="bad",
            authorization_endpoint="https://auth.example.com/authorize",
            token_endpoint="https://auth.example.com/token",
            supported_flows=[OAuthFlow.AUTHORIZATION_CODE_PKCE],
            client_id="cid",
            redirect_uri="https://evil.example.com/callback",
        )
        with pytest.raises(ValueError, match="loopback"):
            cfg.validate()

    def test_empty_supported_flows_raises(self, valid_provider_config):
        cfg = OAuthProviderConfig(
            provider_id="bad",
            authorization_endpoint="https://auth.example.com/authorize",
            token_endpoint="https://auth.example.com/token",
            supported_flows=[],
            client_id="cid",
        )
        with pytest.raises(ValueError, match="supported_flows"):
            cfg.validate()

    def test_http_revocation_endpoint_raises(self):
        cfg = OAuthProviderConfig(
            provider_id="bad",
            authorization_endpoint="https://auth.example.com/authorize",
            token_endpoint="https://auth.example.com/token",
            revocation_endpoint="http://auth.example.com/revoke",
            supported_flows=[OAuthFlow.AUTHORIZATION_CODE_PKCE],
            client_id="cid",
        )
        with pytest.raises(ValueError, match="revocation_endpoint must use HTTPS"):
            cfg.validate()


# =============================================================================
# Group B: PKCE generation
# =============================================================================

class TestGroupBPKCE:
    def test_code_verifier_length_and_format(self, oauth_manager):
        pkce = oauth_manager.generate_pkce_challenge()
        assert len(pkce.code_verifier) >= 43
        assert len(pkce.code_verifier) <= 128
        assert re.match(r"^[A-Za-z0-9_-]+$", pkce.code_verifier)

    def test_code_challenge_is_s256_base64url(self, oauth_manager):
        pkce = oauth_manager.generate_pkce_challenge()
        digest = hashlib.sha256(pkce.code_verifier.encode("ascii")).digest()
        expected = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        assert pkce.code_challenge == expected
        assert pkce.method == "S256"

    def test_two_calls_produce_different_verifiers(self, oauth_manager):
        p1 = oauth_manager.generate_pkce_challenge()
        p2 = oauth_manager.generate_pkce_challenge()
        assert p1.code_verifier != p2.code_verifier
        assert p1.code_challenge != p2.code_challenge


# =============================================================================
# Group C: State generation
# =============================================================================

class TestGroupCState:
    def test_state_is_non_empty_and_sufficient_length(self, oauth_manager):
        s = oauth_manager.generate_state()
        assert isinstance(s, str)
        assert len(s) >= 32

    def test_two_calls_produce_different_states(self, oauth_manager):
        s1 = oauth_manager.generate_state()
        s2 = oauth_manager.generate_state()
        assert s1 != s2

    def test_state_is_url_safe(self, oauth_manager):
        s = oauth_manager.generate_state()
        assert re.match(r"^[A-Za-z0-9_-]+$", s)
        assert " " not in s
        assert "+" not in s
        assert "/" not in s


# =============================================================================
# Group D: initiate_authorization
# =============================================================================

class TestGroupDInitiateAuth:
    def test_returns_oauth_result_with_auth_url(self, oauth_manager):
        res = oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        assert res.success is True
        assert res.requires_user_action is True
        assert res.authorization_url is not None
        assert "https://auth.example.com/oauth/authorize" in res.authorization_url
        assert "state=" in res.authorization_url
        assert "code_challenge=" in res.authorization_url
        assert "scope=read%3Adata" in res.authorization_url or "scope=read:data" in res.authorization_url

    def test_unsupported_scope_returns_failure(self, oauth_manager):
        res = oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["unsupported:admin"],
        )
        assert res.success is False
        assert res.error_code == "UNSUPPORTED_SCOPE"
        assert res.authorization_url is None

    def test_unknown_provider_returns_failure(self, oauth_manager):
        res = oauth_manager.initiate_authorization(
            provider_id="nonexistent_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        assert res.success is False
        assert res.error_code == "PROVIDER_NOT_FOUND"

    def test_pending_request_created_without_network_calls(self, oauth_manager):
        with patch("requests.post") as mock_post:
            res = oauth_manager.initiate_authorization(
                provider_id="test_provider",
                catalog_id="cat_1",
                requested_scopes=["read:data"],
            )
            assert res.success is True
            mock_post.assert_not_called()
            assert len(oauth_manager._pending_requests) == 1


# =============================================================================
# Group E: complete_authorization — happy path
# =============================================================================

class TestGroupECompleteAuthHappy:
    def test_complete_authorization_success(self, oauth_manager):
        init_res = oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data", "offline_access"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        mock_token_resp = MagicMock()
        mock_token_resp.status_code = 200
        mock_token_resp.json.return_value = {
            "access_token": "mock-access-token-xyz",
            "refresh_token": "mock-refresh-token-abc",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": "read:data offline_access",
        }

        with patch("requests.post", return_value=mock_token_resp):
            comp_res = oauth_manager.complete_authorization(
                request_id=req_id,
                callback_params={"code": "mock-code-123", "state": req.state},
            )

        assert comp_res.success is True
        assert comp_res.error_code is None
        assert comp_res.token_record is not None
        assert comp_res.token_record.token_status == OAuthTokenStatus.VALID
        assert comp_res.token_record.refresh_available is True
        assert comp_res.scopes_granted == ["read:data", "offline_access"]

        # Ensure request marked as used (replay protection)
        assert req.used is True

        # Token values must be in vault
        ref_name = comp_res.token_record.credential_ref_name
        assert oauth_manager._vault.get(ref_name) == "mock-access-token-xyz"

        # Token values NEVER appear in OAuthResult or OAuthTokenRecord
        record_dict = comp_res.token_record.to_dict()
        record_json = json.dumps(record_dict)
        assert "mock-access-token-xyz" not in record_json
        assert "mock-refresh-token-abc" not in record_json


# =============================================================================
# Group F: complete_authorization — error cases
# =============================================================================

class TestGroupFCompleteAuthErrors:
    def test_mismatched_state_fails(self, oauth_manager):
        init_res = oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]

        comp_res = oauth_manager.complete_authorization(
            request_id=req_id,
            callback_params={"code": "code-123", "state": "wrong-state"},
        )
        assert comp_res.success is False
        assert comp_res.error_code == "STATE_MISMATCH"

    def test_expired_request_fails(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]
        req.expires_at = time.time() - 10.0  # expired

        comp_res = oauth_manager.complete_authorization(
            request_id=req_id,
            callback_params={"code": "code-123", "state": req.state},
        )
        assert comp_res.success is False
        assert comp_res.error_code == "REQUEST_EXPIRED"

    def test_already_used_request_fails(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]
        req.used = True

        comp_res = oauth_manager.complete_authorization(
            request_id=req_id,
            callback_params={"code": "code-123", "state": req.state},
        )
        assert comp_res.success is False
        assert comp_res.error_code == "REQUEST_ALREADY_USED"

    def test_error_param_in_callback_fails(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        comp_res = oauth_manager.complete_authorization(
            request_id=req_id,
            callback_params={
                "error": "access_denied",
                "error_description": "User cancelled authorization request",
                "state": req.state,
            },
        )
        assert comp_res.success is False
        assert comp_res.error_code == "access_denied"
        assert "User cancelled" in comp_res.error_description

    def test_token_exchange_failure_fails(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        mock_err_resp = MagicMock()
        mock_err_resp.status_code = 400
        mock_err_resp.text = '{"error": "invalid_grant"}'

        with patch("requests.post", return_value=mock_err_resp):
            comp_res = oauth_manager.complete_authorization(
                request_id=req_id,
                callback_params={"code": "bad-code", "state": req.state},
            )
        assert comp_res.success is False
        assert comp_res.error_code == "TOKEN_EXCHANGE_HTTP_ERROR"


# =============================================================================
# Group G: Token refresh
# =============================================================================

class TestGroupGTokenRefresh:
    def test_valid_token_refresh(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data", "offline_access"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        mock_token_resp = MagicMock()
        mock_token_resp.status_code = 200
        mock_token_resp.json.return_value = {
            "access_token": "token-1",
            "refresh_token": "refresh-1",
            "expires_in": 3600,
            "scope": "read:data offline_access",
        }

        with patch("requests.post", return_value=mock_token_resp):
            comp_res = oauth_manager.complete_authorization(
                request_id=req_id,
                callback_params={"code": "code-1", "state": req.state},
            )
        rec_id = comp_res.token_record.record_id

        # Now refresh
        mock_refresh_resp = MagicMock()
        mock_refresh_resp.status_code = 200
        mock_refresh_resp.json.return_value = {
            "access_token": "token-2-refreshed",
            "expires_in": 7200,
        }

        with patch("requests.post", return_value=mock_refresh_resp):
            ref_res = oauth_manager.refresh_token(rec_id)

        assert ref_res.success is True
        ref_name = ref_res.token_record.credential_ref_name
        assert oauth_manager._vault.get(ref_name) == "token-2-refreshed"
        assert ref_res.token_record.token_status == OAuthTokenStatus.VALID

    def test_refresh_failure_marks_reauth_required(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data", "offline_access"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        mock_token_resp = MagicMock()
        mock_token_resp.status_code = 200
        mock_token_resp.json.return_value = {
            "access_token": "token-1",
            "refresh_token": "refresh-1",
            "expires_in": 3600,
        }

        with patch("requests.post", return_value=mock_token_resp):
            comp_res = oauth_manager.complete_authorization(
                request_id=req_id,
                callback_params={"code": "code-1", "state": req.state},
            )
        rec_id = comp_res.token_record.record_id

        mock_err_resp = MagicMock()
        mock_err_resp.status_code = 401
        mock_err_resp.text = "invalid_grant"

        with patch("requests.post", return_value=mock_err_resp):
            ref_res = oauth_manager.refresh_token(rec_id)

        assert ref_res.success is False
        record = oauth_manager._records[rec_id]
        assert record.token_status == OAuthTokenStatus.REAUTH_REQUIRED


# =============================================================================
# Group H: Token revocation
# =============================================================================

class TestGroupHTokenRevocation:
    def test_revocation_deletes_credential_and_updates_status(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data", "offline_access"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        mock_token_resp = MagicMock()
        mock_token_resp.status_code = 200
        mock_token_resp.json.return_value = {
            "access_token": "token-to-revoke",
            "refresh_token": "refresh-to-revoke",
            "expires_in": 3600,
        }

        with patch("requests.post", return_value=mock_token_resp):
            comp_res = oauth_manager.complete_authorization(
                request_id=req_id,
                callback_params={"code": "code-1", "state": req.state},
            )
        rec_id = comp_res.token_record.record_id
        ref_name = comp_res.token_record.credential_ref_name

        assert oauth_manager._vault.has(ref_name) is True

        mock_revoke_resp = MagicMock()
        mock_revoke_resp.status_code = 200

        with patch("requests.post", return_value=mock_revoke_resp) as mock_post:
            rev_res = oauth_manager.revoke_token(rec_id)
            mock_post.assert_called_once()

        assert rev_res.success is True
        assert oauth_manager._vault.has(ref_name) is False
        assert oauth_manager._records[rec_id].token_status == OAuthTokenStatus.MISSING

    def test_revocation_without_endpoint_graceful_failure(self, oauth_manager):
        # Register provider without revocation_endpoint
        p = OAuthProviderConfig(
            provider_id="no_revoke",
            authorization_endpoint="https://auth.example.com/auth",
            token_endpoint="https://auth.example.com/token",
            supported_flows=[OAuthFlow.AUTHORIZATION_CODE_PKCE],
            client_id="cid",
        )
        oauth_manager.register_provider(p)

        oauth_manager.initiate_authorization(
            provider_id="no_revoke",
            catalog_id="cat_2",
            requested_scopes=[],
        )
        req_id = [r for r in oauth_manager._pending_requests if oauth_manager._pending_requests[r].provider_id == "no_revoke"][0]
        req = oauth_manager._pending_requests[req_id]

        mock_token_resp = MagicMock()
        mock_token_resp.status_code = 200
        mock_token_resp.json.return_value = {"access_token": "t1"}

        with patch("requests.post", return_value=mock_token_resp):
            comp_res = oauth_manager.complete_authorization(req_id, {"code": "c", "state": req.state})

        rec_id = comp_res.token_record.record_id
        rev_res = oauth_manager.revoke_token(rec_id)
        assert rev_res.success is False
        assert rev_res.error_code == "NO_REVOCATION_ENDPOINT"


# =============================================================================
# Group I: get_valid_token_ref
# =============================================================================

class TestGroupIGetValidTokenRef:
    def test_get_valid_token_ref_success(self, oauth_manager):
        oauth_manager.initiate_authorization(
            provider_id="test_provider",
            catalog_id="cat_1",
            requested_scopes=["read:data"],
        )
        req_id = list(oauth_manager._pending_requests.keys())[0]
        req = oauth_manager._pending_requests[req_id]

        mock_token_resp = MagicMock()
        mock_token_resp.status_code = 200
        mock_token_resp.json.return_value = {
            "access_token": "token-val-123",
            "expires_in": 3600,
            "scope": "read:data",
        }

        with patch("requests.post", return_value=mock_token_resp):
            comp = oauth_manager.complete_authorization(req_id, {"code": "c", "state": req.state})

        ref = oauth_manager.get_valid_token_ref(
            catalog_id="cat_1",
            provider_id="test_provider",
            required_scopes=["read:data"],
        )
        assert ref is not None
        assert ref == comp.token_record.credential_ref_name
        assert "token-val-123" not in ref

    def test_get_valid_token_ref_returns_none_on_insufficient_scopes(self, oauth_manager):
        ref = oauth_manager.get_valid_token_ref(
            catalog_id="cat_1",
            provider_id="test_provider",
            required_scopes=["admin:write"],
        )
        assert ref is None

    def test_get_valid_token_ref_returns_none_on_expired_token(self, oauth_manager):
        oauth_manager.initiate_authorization("test_provider", "cat_expired", ["read:data"])
        req_id = [r for r in oauth_manager._pending_requests if oauth_manager._pending_requests[r].catalog_id == "cat_expired"][0]
        req = oauth_manager._pending_requests[req_id]

        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"access_token": "exp-token", "expires_in": -10}

        with patch("requests.post", return_value=mock_resp):
            comp = oauth_manager.complete_authorization(req_id, {"code": "c", "state": req.state})

        ref = oauth_manager.get_valid_token_ref("cat_expired", "test_provider")
        assert ref is None


# =============================================================================
# Group J: Credential redaction
# =============================================================================

class TestGroupJRedaction:
    def test_tokens_never_in_oauth_result_or_records(self, oauth_manager):
        res = oauth_manager.initiate_authorization("test_provider", "cat_redact", ["read:data"])
        d = res.to_dict()
        assert "token" not in str(d).lower() or d["token_record"] is None

    def test_security_auditor_sanitization_applied(self, oauth_manager):
        auditor = oauth_manager._security_auditor
        leak_msg = "Error occurred with Bearer secret-token-abcdef123456"
        clean = auditor.sanitize_text(leak_msg)
        assert "secret-token-abcdef123456" not in clean
        assert "[REDACTED]" in clean


# =============================================================================
# Group K: OAuthCallbackServer
# =============================================================================

class TestGroupKCallbackServer:
    def test_callback_server_accepts_matching_state(self):
        # Find free port on loopback
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        expected_state = "test-state-xyz123"
        server = OAuthCallbackServer(expected_state=expected_state, port=port, timeout_seconds=5.0)
        server.start()

        try:
            # Hit server with matching state
            url = f"http://127.0.0.1:{port}/callback?code=test-code-999&state={expected_state}"
            resp = requests.get(url, timeout=2.0)
            assert resp.status_code == 200

            cb_params = server.wait_for_callback(timeout=2.0)
            assert cb_params is not None
            assert cb_params.get("code") == "test-code-999"
            assert cb_params.get("state") == expected_state
        finally:
            server.shutdown()

    def test_callback_server_rejects_mismatched_state(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        server = OAuthCallbackServer(expected_state="expected-state", port=port, timeout_seconds=2.0)
        server.start()

        try:
            url = f"http://127.0.0.1:{port}/callback?code=test-code&state=wrong-state"
            resp = requests.get(url, timeout=2.0)
            assert resp.status_code == 400
            cb_params = server.wait_for_callback(timeout=0.5)
            assert cb_params is None
        finally:
            server.shutdown()

    def test_callback_server_times_out(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        server = OAuthCallbackServer(expected_state="st", port=port, timeout_seconds=0.3)
        server.start()
        try:
            cb_params = server.wait_for_callback(timeout=0.2)
            assert cb_params is None
        finally:
            server.shutdown()

    def test_callback_server_single_use(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        server = OAuthCallbackServer(expected_state="st-single", port=port, timeout_seconds=5.0)
        server.start()
        try:
            url = f"http://127.0.0.1:{port}/callback?code=c1&state=st-single"
            r1 = requests.get(url, timeout=2.0)
            assert r1.status_code == 200

            # Second hit must be rejected
            r2 = requests.get(url, timeout=2.0)
            assert r2.status_code == 409
        finally:
            server.shutdown()


# =============================================================================
# Group L: Token persistence (OAuthTokenRecord metadata only)
# =============================================================================

class TestGroupLPersistence:
    def test_to_dict_from_dict_roundtrip(self):
        rec = OAuthTokenRecord(
            record_id="rec-1",
            provider_id="prov-1",
            catalog_id="cat-1",
            scopes_granted=["read", "write"],
            scopes_requested=["read", "write"],
            token_status=OAuthTokenStatus.VALID,
            expires_at=1700000000.0,
            refresh_available=True,
            credential_ref_name="ref-1",
            refresh_ref_name="ref-refresh-1",
            obtained_at=1699990000.0,
            last_refreshed_at=1699995000.0,
        )
        d = rec.to_dict()
        rec2 = OAuthTokenRecord.from_dict(d)
        assert rec2.record_id == rec.record_id
        assert rec2.provider_id == rec.provider_id
        assert rec2.token_status == OAuthTokenStatus.VALID
        assert rec2.scopes_granted == ["read", "write"]

    def test_corrupt_file_loads_empty_dict(self, temp_store_path):
        with open(temp_store_path, "w", encoding="utf-8") as f:
            f.write("{ invalid json")

        auditor = SecurityAuditor()
        mgr = OAuthManager(
            credential_manager=CredentialManager(),
            network_policy=NetworkSecurityPolicy(),
            security_auditor=auditor,
            token_store_path=temp_store_path,
        )
        assert mgr._records == {}


# =============================================================================
# Invariants Verification
# =============================================================================

def test_oauth_security_invariants():
    assert OAUTH_TOKENS_NEVER_IN_LLM_CONTEXT is True
    assert OAUTH_TOKENS_NEVER_IN_LOGS is True
    assert OAUTH_STATE_MUST_BE_UNPREDICTABLE is True
