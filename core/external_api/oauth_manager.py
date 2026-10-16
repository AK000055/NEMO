"""
core/external_api/oauth_manager.py
====================================
NEMO Phase 22H — OAuth Credential Lifecycle Manager

Extends NEMO's CredentialManager with OAuth 2.0 support.
Implements Authorization Code with PKCE as the primary flow.

SECURITY INVARIANTS:
  OAUTH_TOKENS_NEVER_IN_LLM_CONTEXT = True
  OAUTH_TOKENS_NEVER_IN_LOGS = True
  OAUTH_STATE_MUST_BE_UNPREDICTABLE = True
  TLS_VERIFICATION_ALWAYS_ENABLED = True
  CALLBACK_ONLY_ON_LOOPBACK = True
  STATE_IS_SINGLE_USE = True
  AUTHORIZATION_CODE_IS_SINGLE_USE = True
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.external_api.credential_manager import (
    CredentialManager,
    CredentialReference,
)
from core.external_api.network_policy import NetworkSecurityPolicy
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
from core.external_api.security_auditor import (
    SecurityAuditEvent,
    SecurityAuditor,
    SecurityEventType,
)

log = logging.getLogger("orbit.external_api.oauth_manager")

# Invariants
TLS_VERIFICATION_ALWAYS_ENABLED: bool = True
CALLBACK_ONLY_ON_LOOPBACK: bool = True
STATE_IS_SINGLE_USE: bool = True
AUTHORIZATION_CODE_IS_SINGLE_USE: bool = True


# =============================================================================
# Custom Safe Exception
# =============================================================================

class OAuthError(Exception):
    """Exception for OAuth failures containing only sanitized messages (no secrets)."""

    def __init__(self, error_code: str, safe_description: str) -> None:
        self.error_code = error_code
        self.safe_description = safe_description
        super().__init__(f"OAuth error: {error_code}: {safe_description}")


# =============================================================================
# Secure Token Vault (In-Memory Only)
# =============================================================================

class SecureTokenVault:
    """
    Thread-safe in-memory token value store.
    Never persisted to disk. Never logged.
    """

    def __init__(self) -> None:
        self._store: Dict[str, str] = {}
        self._lock = threading.Lock()

    def put(self, ref_name: str, value: str) -> None:
        if not ref_name or not value:
            return
        with self._lock:
            self._store[ref_name] = value

    def get(self, ref_name: str) -> Optional[str]:
        with self._lock:
            return self._store.get(ref_name)

    def delete(self, ref_name: str) -> None:
        with self._lock:
            self._store.pop(ref_name, None)

    def has(self, ref_name: str) -> bool:
        with self._lock:
            return ref_name in self._store

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)

    def __repr__(self) -> str:
        with self._lock:
            return f"<SecureTokenVault count={len(self._store)}>"


# =============================================================================
# Local Loopback Callback Server
# =============================================================================

class _CallbackHTTPHandler(http.server.BaseHTTPRequestHandler):
    """HTTP handler for bounded local OAuth callback."""

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress default server access logging to prevent accidental code leaks
        pass

    def do_GET(self) -> None:
        server: OAuthCallbackServer = self.server  # type: ignore
        parsed_url = urllib.parse.urlsplit(self.path)
        query_params = urllib.parse.parse_qs(parsed_url.query)

        # Flatten query params
        params: Dict[str, str] = {k: v[0] for k, v in query_params.items() if v}

        # Check if server already processed a callback (single-use semantics)
        with server._lock:
            if server._callback_received:
                self.send_response(409)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Authorization callback already received or expired.\n")
                return

            state = params.get("state")
            if not state or state != server.expected_state:
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Invalid state parameter.\n")
                return

            server._callback_received = True
            server._received_params = params
            server._done_event.set()

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h3>Authorization Successful</h3>"
                b"<p>You may close this browser window and return to the application.</p>"
                b"</body></html>"
            )


class OAuthCallbackServer(http.server.HTTPServer):
    """
    Secure, bounded local HTTP callback server for OAuth 2.0.

    Binds ONLY to 127.0.0.1 (loopback). Never to 0.0.0.0.
    Handles exactly ONE callback per authorization request.
    Validates state parameter before accepting any callback.
    Has bounded TTL — shuts down after timeout even if no callback.
    """

    def __init__(
        self,
        expected_state: str,
        port: int,
        timeout_seconds: float = 120.0,
    ) -> None:
        self.expected_state = expected_state
        self.port = port
        self.timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._callback_received: bool = False
        self._received_params: Optional[Dict[str, str]] = None
        self._done_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        # Bind exclusively to 127.0.0.1 (loopback)
        super().__init__(("127.0.0.1", port), _CallbackHTTPHandler)

    def start(self) -> None:
        """Start server in background thread. Binds to 127.0.0.1:port only."""
        self._thread = threading.Thread(
            target=self.serve_forever,
            name=f"OAuthCallbackServer-{self.port}",
            daemon=True,
        )
        self._thread.start()

    def wait_for_callback(self, timeout: Optional[float] = None) -> Optional[Dict[str, str]]:
        """
        Block until callback received or timeout.
        Returns parsed callback params if state matches, else None.
        NEVER logs authorization_code value.
        """
        wait_timeout = timeout if timeout is not None else self.timeout_seconds
        signaled = self._done_event.wait(wait_timeout)
        if not signaled:
            return None
        with self._lock:
            return dict(self._received_params) if self._received_params else None

    def shutdown(self) -> None:
        """Shutdown server and join thread."""
        try:
            super().shutdown()
            self.server_close()
        except Exception as e:
            log.debug("[OAUTH_CALLBACK] Exception during server shutdown: %s", e)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)


# =============================================================================
# OAuthManager
# =============================================================================

class OAuthManager:
    """
    OAuth lifecycle manager that extends CredentialManager with OAuth 2.0 support.
    Implements Authorization Code with PKCE as primary flow.

    Responsibilities:
    - Provider config management
    - PKCE generation
    - State generation and validation
    - Authorization URL construction
    - Callback validation (state, single-use)
    - Token exchange (via requests, TLS always)
    - Token refresh
    - Token revocation
    - Token status tracking via OAuthTokenRecord
    - Delegates credential storage to CredentialManager + SecureTokenVault
    """

    def __init__(
        self,
        credential_manager: CredentialManager,
        network_policy: NetworkSecurityPolicy,
        security_auditor: SecurityAuditor,
        token_store_path: Optional[str] = None,
    ) -> None:
        self._credential_manager = credential_manager
        self._network_policy = network_policy
        self._security_auditor = security_auditor
        self._token_store_path = token_store_path or os.path.join("data", "oauth_tokens.json")

        self._providers: Dict[str, OAuthProviderConfig] = {}
        self._pending_requests: Dict[str, OAuthAuthorizationRequest] = {}
        self._vault = SecureTokenVault()
        self._lock = threading.Lock()

        # Load existing token metadata (no secret values stored in file)
        self._records: Dict[str, OAuthTokenRecord] = self._load_token_records()

    # -------------------------------------------------------------------------
    # Provider Management
    # -------------------------------------------------------------------------

    def register_provider(self, config: OAuthProviderConfig) -> None:
        """Register an OAuth provider configuration after validation."""
        if not isinstance(config, OAuthProviderConfig):
            raise TypeError("config must be an instance of OAuthProviderConfig")
        config.validate()
        with self._lock:
            self._providers[config.provider_id] = config

    def get_provider(self, provider_id: str) -> Optional[OAuthProviderConfig]:
        with self._lock:
            return self._providers.get(provider_id)

    # -------------------------------------------------------------------------
    # Cryptographic Generation (PKCE & State)
    # -------------------------------------------------------------------------

    def generate_pkce_challenge(self) -> PKCEChallenge:
        """
        Generate PKCE code_verifier (43-128 random chars) and S256 challenge.
        Uses secrets.token_urlsafe() for verifier.
        """
        # secrets.token_urlsafe(64) produces 86 URL-safe characters
        verifier = secrets.token_urlsafe(64)
        if len(verifier) < 43:
            verifier = verifier + secrets.token_urlsafe(32)
        if len(verifier) > 128:
            verifier = verifier[:128]

        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return PKCEChallenge(code_verifier=verifier, code_challenge=challenge, method="S256")

    def generate_state(self) -> str:
        """Generate unpredictable state value using secrets.token_urlsafe(32)."""
        return secrets.token_urlsafe(32)

    # -------------------------------------------------------------------------
    # Authorization Code Flow
    # -------------------------------------------------------------------------

    def initiate_authorization(
        self,
        provider_id: str,
        catalog_id: str,
        requested_scopes: List[str],
    ) -> OAuthResult:
        """
        Begin Authorization Code with PKCE flow.
        Returns OAuthResult with authorization_url for user.
        Does NOT make network calls. Never logs state or verifier.
        """
        provider = self.get_provider(provider_id)
        if not provider:
            return OAuthResult(
                success=False,
                provider_id=provider_id,
                error_code="PROVIDER_NOT_FOUND",
                error_description=f"OAuth provider '{provider_id}' is not registered.",
            )

        # Validate requested_scopes against provider.supported_scopes
        unsupported = [s for s in requested_scopes if s not in provider.supported_scopes]
        if unsupported:
            return OAuthResult(
                success=False,
                provider_id=provider_id,
                error_code="UNSUPPORTED_SCOPE",
                error_description=f"Requested scopes {unsupported} not supported by provider '{provider_id}'.",
            )

        state = self.generate_state()
        pkce = self.generate_pkce_challenge()
        redirect_uri = provider.redirect_uri

        query_params = {
            "response_type": "code",
            "client_id": provider.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(requested_scopes),
            "state": state,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": pkce.method,
        }
        auth_url = f"{provider.authorization_endpoint}?{urllib.parse.urlencode(query_params)}"

        now = time.time()
        request_id = str(uuid.uuid4())
        req = OAuthAuthorizationRequest(
            request_id=request_id,
            provider_id=provider_id,
            catalog_id=catalog_id,
            state=state,
            pkce_challenge=pkce,
            requested_scopes=list(requested_scopes),
            redirect_uri=redirect_uri,
            created_at=now,
            expires_at=now + 600.0,  # 10 minute TTL
            used=False,
        )

        with self._lock:
            self._pending_requests[request_id] = req

        return OAuthResult(
            success=True,
            provider_id=provider_id,
            scopes_granted=[],
            token_record=None,
            error_code=None,
            error_description=None,
            requires_user_action=True,
            authorization_url=auth_url,
        )

    def complete_authorization(
        self,
        request_id: str,
        callback_params: Dict[str, str],
    ) -> OAuthResult:
        """
        Complete Authorization Code flow after callback received.
        Exchanges code via token_endpoint (TLS verify=True), stores token securely,
        and records metadata.
        """
        with self._lock:
            req = self._pending_requests.get(request_id)

        if not req:
            return OAuthResult(
                success=False,
                provider_id="",
                error_code="REQUEST_NOT_FOUND",
                error_description=f"Authorization request '{request_id}' not found.",
            )

        provider = self.get_provider(req.provider_id)
        if not provider:
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code="PROVIDER_NOT_FOUND",
                error_description=f"Provider '{req.provider_id}' is not registered.",
            )

        if req.is_expired():
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code="REQUEST_EXPIRED",
                error_description="Authorization request has expired.",
            )

        if req.used:
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code="REQUEST_ALREADY_USED",
                error_description="Authorization request has already been used.",
            )

        # Validate state matches exactly
        callback_state = callback_params.get("state")
        if not callback_state or callback_state != req.state:
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code="STATE_MISMATCH",
                error_description="State parameter in callback does not match request state.",
            )

        # Check for error in callback params
        if "error" in callback_params:
            err_code = callback_params.get("error", "oauth_callback_error")
            err_desc = self._security_auditor.sanitize_text(
                callback_params.get("error_description", "Provider returned an error.")
            )
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code=err_code,
                error_description=err_desc,
            )

        code = callback_params.get("code")
        if not code:
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code="MISSING_CODE",
                error_description="Authorization code missing from callback parameters.",
            )

        # Mark request as used immediately to prevent replay
        req.used = True

        # Exchange code for tokens
        code_verifier = req.pkce_challenge.code_verifier if req.pkce_challenge else ""
        try:
            token_response = self._exchange_code(
                provider_config=provider,
                code=code,
                code_verifier=code_verifier,
                redirect_uri=req.redirect_uri,
            )
        except OAuthError as oe:
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code=oe.error_code,
                error_description=oe.safe_description,
            )
        except Exception as e:
            safe_err = self._security_auditor.sanitize_text(str(e))
            return OAuthResult(
                success=False,
                provider_id=req.provider_id,
                error_code="TOKEN_EXCHANGE_ERROR",
                error_description=f"Token exchange failed: {safe_err}",
            )

        # Store token securely and build metadata record
        token_record = self._store_token(
            token_response=token_response,
            provider_id=req.provider_id,
            catalog_id=req.catalog_id,
            scopes_requested=req.requested_scopes,
        )

        # Emit security audit event
        self._security_auditor.emit(
            SecurityAuditEvent(
                event_type=SecurityEventType.CREDENTIAL_RESOLVED,
                catalog_id=req.catalog_id,
                details={
                    "provider_id": req.provider_id,
                    "ref_name": token_record.credential_ref_name,
                    "scopes": token_record.scopes_granted,
                },
            )
        )

        return OAuthResult(
            success=True,
            provider_id=req.provider_id,
            scopes_granted=token_record.scopes_granted,
            token_record=token_record,
            error_code=None,
            error_description=None,
            requires_user_action=False,
            authorization_url=None,
        )

    # -------------------------------------------------------------------------
    # Token Refresh & Revocation
    # -------------------------------------------------------------------------

    def refresh_token(self, record_id: str) -> OAuthResult:
        """
        Refresh an access token using stored refresh token.
        On failure, marks token status as REAUTH_REQUIRED.
        """
        with self._lock:
            record = self._records.get(record_id)

        if not record:
            return OAuthResult(
                success=False,
                provider_id="",
                error_code="RECORD_NOT_FOUND",
                error_description=f"Token record '{record_id}' not found.",
            )

        if not record.refresh_available or not record.refresh_ref_name:
            return OAuthResult(
                success=False,
                provider_id=record.provider_id,
                error_code="NO_REFRESH_TOKEN",
                error_description="No refresh token is available for this credential.",
            )

        refresh_token_val = self._vault.get(record.refresh_ref_name)
        if not refresh_token_val:
            refresh_token_val = os.environ.get(f"_ORBIT_OAUTH_{record.refresh_ref_name}")

        if not refresh_token_val:
            record.token_status = OAuthTokenStatus.REAUTH_REQUIRED
            self._save_token_records()
            return OAuthResult(
                success=False,
                provider_id=record.provider_id,
                error_code="REFRESH_TOKEN_UNAVAILABLE",
                error_description="Refresh token could not be retrieved from secure storage.",
            )

        provider = self.get_provider(record.provider_id)
        if not provider:
            return OAuthResult(
                success=False,
                provider_id=record.provider_id,
                error_code="PROVIDER_NOT_FOUND",
                error_description=f"Provider '{record.provider_id}' is not registered.",
            )

        payload = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token_val,
            "client_id": provider.client_id,
        }

        try:
            resp = requests.post(
                provider.token_endpoint,
                data=payload,
                verify=True,
                timeout=(10.0, 30.0),
            )
            if resp.status_code != 200:
                record.token_status = OAuthTokenStatus.REAUTH_REQUIRED
                self._save_token_records()
                safe_msg = self._security_auditor.sanitize_text(resp.text)
                return OAuthResult(
                    success=False,
                    provider_id=record.provider_id,
                    error_code="REFRESH_FAILED",
                    error_description=f"Token endpoint returned HTTP {resp.status_code}: {safe_msg}",
                )
            token_resp = resp.json()
        except Exception as e:
            record.token_status = OAuthTokenStatus.REAUTH_REQUIRED
            self._save_token_records()
            safe_msg = self._security_auditor.sanitize_text(str(e))
            return OAuthResult(
                success=False,
                provider_id=record.provider_id,
                error_code="REFRESH_REQUEST_ERROR",
                error_description=f"Refresh HTTP request error: {safe_msg}",
            )

        new_access_token = token_resp.get("access_token")
        if not new_access_token:
            record.token_status = OAuthTokenStatus.REAUTH_REQUIRED
            self._save_token_records()
            return OAuthResult(
                success=False,
                provider_id=record.provider_id,
                error_code="INVALID_REFRESH_RESPONSE",
                error_description="Token response missing access_token.",
            )

        # Update access token in vault & env
        self._vault.put(record.credential_ref_name, new_access_token)
        os.environ[f"_ORBIT_OAUTH_{record.credential_ref_name}"] = new_access_token

        # Update refresh token if rotated
        new_refresh = token_resp.get("refresh_token")
        if new_refresh and record.refresh_ref_name:
            self._vault.put(record.refresh_ref_name, new_refresh)
            os.environ[f"_ORBIT_OAUTH_{record.refresh_ref_name}"] = new_refresh

        expires_in = token_resp.get("expires_in")
        record.expires_at = time.time() + float(expires_in) if expires_in else None
        record.last_refreshed_at = time.time()
        record.token_status = OAuthTokenStatus.VALID

        self._save_token_records()

        return OAuthResult(
            success=True,
            provider_id=record.provider_id,
            scopes_granted=record.scopes_granted,
            token_record=record,
        )

    def revoke_token(self, record_id: str) -> OAuthResult:
        """
        Revoke token via provider's revocation_endpoint.
        Deletes stored credentials from vault and CredentialManager.
        """
        with self._lock:
            record = self._records.get(record_id)

        if not record:
            return OAuthResult(
                success=False,
                provider_id="",
                error_code="RECORD_NOT_FOUND",
                error_description=f"Token record '{record_id}' not found.",
            )

        provider = self.get_provider(record.provider_id)
        if not provider or not provider.revocation_endpoint:
            return OAuthResult(
                success=False,
                provider_id=record.provider_id,
                error_code="NO_REVOCATION_ENDPOINT",
                error_description=f"Provider '{record.provider_id}' has no revocation_endpoint configured.",
            )

        token_val = self._vault.get(record.credential_ref_name)
        if not token_val:
            token_val = os.environ.get(f"_ORBIT_OAUTH_{record.credential_ref_name}")

        if token_val:
            try:
                requests.post(
                    provider.revocation_endpoint,
                    data={"token": token_val, "token_type_hint": "access_token", "client_id": provider.client_id},
                    verify=True,
                    timeout=(10.0, 30.0),
                )
            except Exception as e:
                log.warning("[OAUTH_REVOKE] Revocation request warning: %s", self._security_auditor.sanitize_text(str(e)))

        # Delete stored credentials from vault, CredentialManager, and environment
        self._vault.delete(record.credential_ref_name)
        self._credential_manager.unregister_reference(record.credential_ref_name)
        os.environ.pop(f"_ORBIT_OAUTH_{record.credential_ref_name}", None)

        if record.refresh_ref_name:
            self._vault.delete(record.refresh_ref_name)
            self._credential_manager.unregister_reference(record.refresh_ref_name)
            os.environ.pop(f"_ORBIT_OAUTH_{record.refresh_ref_name}", None)

        record.token_status = OAuthTokenStatus.MISSING
        self._save_token_records()

        return OAuthResult(
            success=True,
            provider_id=record.provider_id,
            scopes_granted=record.scopes_granted,
            token_record=record,
        )

    # -------------------------------------------------------------------------
    # Status & Reference Resolution
    # -------------------------------------------------------------------------

    def get_token_status(self, catalog_id: str, provider_id: str) -> OAuthTokenStatus:
        """Check current token status without exposing token value."""
        with self._lock:
            match = None
            for r in self._records.values():
                if r.catalog_id == catalog_id and r.provider_id == provider_id:
                    match = r
                    break

        if not match:
            return OAuthTokenStatus.MISSING

        if match.token_status == OAuthTokenStatus.VALID:
            if match.is_expired():
                return OAuthTokenStatus.EXPIRED
            if match.needs_refresh():
                return OAuthTokenStatus.REFRESH_REQUIRED

        return match.token_status

    def get_valid_token_ref(
        self,
        catalog_id: str,
        provider_id: str,
        required_scopes: Optional[List[str]] = None,
    ) -> Optional[str]:
        """
        Return credential_ref_name if valid token exists with required scopes.
        Returns None if missing, expired, or insufficient scopes.
        NEVER returns the token value itself.
        """
        with self._lock:
            match = None
            for r in self._records.values():
                if r.catalog_id == catalog_id and r.provider_id == provider_id:
                    match = r
                    break

        if not match:
            return None

        if match.token_status != OAuthTokenStatus.VALID or match.is_expired():
            return None

        if required_scopes:
            granted_set = set(match.scopes_granted)
            if not all(s in granted_set for s in required_scopes):
                return None

        # Verify token value is present in vault or environment
        if not self._vault.has(match.credential_ref_name):
            if not os.environ.get(f"_ORBIT_OAUTH_{match.credential_ref_name}"):
                return None

        return match.credential_ref_name

    def get_credential_value(self, ref_name: str) -> Optional[str]:
        """Retrieve raw credential value for internal execution use only. Never logged."""
        val = self._vault.get(ref_name)
        if val is not None:
            return val
        return os.environ.get(f"_ORBIT_OAUTH_{ref_name}")

    # -------------------------------------------------------------------------
    # Internal Helpers
    # -------------------------------------------------------------------------

    def _exchange_code(
        self,
        provider_config: OAuthProviderConfig,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> Dict[str, Any]:
        """POST authorization code to token_endpoint with TLS verify=True."""
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": provider_config.client_id,
            "code_verifier": code_verifier,
        }

        try:
            resp = requests.post(
                provider_config.token_endpoint,
                data=payload,
                verify=True,
                timeout=(10.0, 30.0),
            )
        except Exception as e:
            safe_err = self._security_auditor.sanitize_text(str(e))
            raise OAuthError("TOKEN_EXCHANGE_NETWORK_ERROR", safe_err) from None

        if resp.status_code != 200:
            safe_body = self._security_auditor.sanitize_text(resp.text)
            raise OAuthError("TOKEN_EXCHANGE_HTTP_ERROR", f"HTTP {resp.status_code}: {safe_body}")

        try:
            data = resp.json()
        except Exception as e:
            raise OAuthError("TOKEN_EXCHANGE_JSON_ERROR", "Response body could not be parsed as JSON.") from None

        if not isinstance(data, dict) or "access_token" not in data:
            raise OAuthError("TOKEN_EXCHANGE_INVALID_RESPONSE", "Response missing access_token.")

        return data

    def _store_token(
        self,
        token_response: Dict[str, Any],
        provider_id: str,
        catalog_id: str,
        scopes_requested: List[str],
    ) -> OAuthTokenRecord:
        """Store access_token and refresh_token in vault and CredentialManager."""
        access_token = token_response["access_token"]
        refresh_token = token_response.get("refresh_token")
        expires_in = token_response.get("expires_in")
        scope_str = token_response.get("scope", "")

        scopes_granted = [s.strip() for s in scope_str.split()] if scope_str else list(scopes_requested)

        ref_suffix = f"{provider_id}_{catalog_id}".replace("-", "_").replace(".", "_")
        ref_name = f"oauth_{ref_suffix}"
        refresh_ref_name = f"oauth_refresh_{ref_suffix}" if refresh_token else None

        # Store in SecureTokenVault
        self._vault.put(ref_name, access_token)
        if refresh_token and refresh_ref_name:
            self._vault.put(refresh_ref_name, refresh_token)

        # Bind to environment variable for CredentialManager compatibility
        env_var = f"_ORBIT_OAUTH_{ref_name}"
        os.environ[env_var] = access_token
        self._credential_manager.register_reference(
            CredentialReference(
                ref_name=ref_name,
                scheme="bearer",
                env_var_name=env_var,
            )
        )

        if refresh_token and refresh_ref_name:
            refresh_env_var = f"_ORBIT_OAUTH_{refresh_ref_name}"
            os.environ[refresh_env_var] = refresh_token
            self._credential_manager.register_reference(
                CredentialReference(
                    ref_name=refresh_ref_name,
                    scheme="bearer",
                    env_var_name=refresh_env_var,
                )
            )

        now = time.time()
        record_id = str(uuid.uuid4())
        record = OAuthTokenRecord(
            record_id=record_id,
            provider_id=provider_id,
            catalog_id=catalog_id,
            scopes_granted=scopes_granted,
            scopes_requested=list(scopes_requested),
            token_status=OAuthTokenStatus.VALID,
            expires_at=now + float(expires_in) if expires_in is not None else None,
            refresh_available=bool(refresh_token),
            credential_ref_name=ref_name,
            refresh_ref_name=refresh_ref_name,
            obtained_at=now,
            last_refreshed_at=None,
        )

        with self._lock:
            self._records[record_id] = record

        self._save_token_records()
        return record

    def _load_token_records(self) -> Dict[str, OAuthTokenRecord]:
        """Load from JSON metadata store. Returns {} on missing/corrupt. Never raises."""
        if not os.path.exists(self._token_store_path):
            return {}
        try:
            with open(self._token_store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or data.get("version") != "22h":
                return {}
            tokens = data.get("tokens", {})
            records = {}
            for k, v in tokens.items():
                if isinstance(v, dict):
                    records[k] = OAuthTokenRecord.from_dict(v)
            return records
        except Exception as e:
            log.warning("[OAUTH_MGR] Failed to load token store (%s): returning empty dict.", e)
            return {}

    def _save_token_records(self) -> None:
        """Atomic save. JSON version '22h'. Never raises."""
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self._token_store_path)), exist_ok=True)
            with self._lock:
                tokens_dict = {k: v.to_dict() for k, v in self._records.items()}

            content = {
                "version": "22h",
                "tokens": tokens_dict,
            }
            dir_name = os.path.dirname(os.path.abspath(self._token_store_path))
            with tempfile.NamedTemporaryFile("w", dir=dir_name, delete=False, encoding="utf-8") as tf:
                json.dump(content, tf, indent=2)
                temp_path = tf.name

            os.replace(temp_path, self._token_store_path)
        except Exception as e:
            log.warning("[OAUTH_MGR] Failed to save token records: %s", e)
