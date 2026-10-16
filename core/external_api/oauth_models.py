"""
core/external_api/oauth_models.py
==================================
NEMO Phase 22H — OAuth 2.0 Credential Lifecycle Domain Models

Data models for OAuth 2.0 provider configuration, PKCE challenges,
authorization requests, token records (metadata only), and operation results.

SECURITY INVARIANTS:
  OAUTH_TOKENS_NEVER_IN_LLM_CONTEXT = True
  OAUTH_TOKENS_NEVER_IN_LOGS = True
  OAUTH_STATE_MUST_BE_UNPREDICTABLE = True
"""

from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


# =============================================================================
# Security Invariants
# =============================================================================

OAUTH_TOKENS_NEVER_IN_LLM_CONTEXT: bool = True
OAUTH_TOKENS_NEVER_IN_LOGS: bool = True
OAUTH_STATE_MUST_BE_UNPREDICTABLE: bool = True


# =============================================================================
# Enumerations
# =============================================================================

class OAuthFlow(str, Enum):
    """Supported OAuth 2.0 grant flows."""

    AUTHORIZATION_CODE_PKCE = "authorization_code_pkce"
    CLIENT_CREDENTIALS = "client_credentials"
    DEVICE_AUTHORIZATION = "device_authorization"


class OAuthTokenStatus(str, Enum):
    """Lifecycle status of an OAuth token record."""

    UNKNOWN = "unknown"
    VALID = "valid"
    EXPIRED = "expired"
    REVOKED = "revoked"
    REFRESH_REQUIRED = "refresh_required"
    REAUTH_REQUIRED = "reauth_required"
    MISSING = "missing"


# =============================================================================
# Data Models
# =============================================================================

@dataclass(frozen=True)
class OAuthProviderConfig:
    """
    Configuration for an OAuth provider. No secrets stored here.

    Invariants enforced on validate():
      - Both authorization_endpoint and token_endpoint must use https://.
      - revocation_endpoint must use https:// if specified.
      - redirect_uri must be loopback (127.0.0.1 or localhost).
      - supported_flows must be non-empty.
    """

    provider_id: str
    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: Optional[str] = None
    supported_flows: List[OAuthFlow] = field(default_factory=list)
    supported_scopes: List[str] = field(default_factory=list)
    client_id: str = ""
    redirect_uri: str = "http://127.0.0.1:8400/callback"
    callback_port_range: Tuple[int, int] = (8400, 8500)
    token_endpoint_requires_client_secret: bool = False

    def validate(self) -> None:
        """Validate configuration according to security rules. Raise ValueError on failure."""
        if not self.provider_id or not self.provider_id.strip():
            raise ValueError("provider_id must be a non-empty string.")

        if not self.client_id or not self.client_id.strip():
            raise ValueError("client_id must be a non-empty string.")

        if not self.authorization_endpoint or not self.authorization_endpoint.lower().startswith("https://"):
            raise ValueError(f"authorization_endpoint must use HTTPS: {self.authorization_endpoint!r}")

        if not self.token_endpoint or not self.token_endpoint.lower().startswith("https://"):
            raise ValueError(f"token_endpoint must use HTTPS: {self.token_endpoint!r}")

        if self.revocation_endpoint is not None:
            if not self.revocation_endpoint.lower().startswith("https://"):
                raise ValueError(f"revocation_endpoint must use HTTPS: {self.revocation_endpoint!r}")

        if not self.supported_flows:
            raise ValueError("supported_flows must be a non-empty list of OAuthFlow values.")

        parsed_redirect = urllib.parse.urlsplit(self.redirect_uri)
        if parsed_redirect.scheme not in ("http", "https"):
            raise ValueError(f"redirect_uri scheme must be http or https: {self.redirect_uri!r}")

        hostname = (parsed_redirect.hostname or "").lower()
        if hostname not in ("127.0.0.1", "localhost"):
            raise ValueError(f"redirect_uri must be on loopback (127.0.0.1 or localhost): {self.redirect_uri!r}")

        if (
            not isinstance(self.callback_port_range, (tuple, list))
            or len(self.callback_port_range) != 2
            or self.callback_port_range[0] > self.callback_port_range[1]
            or self.callback_port_range[0] <= 0
            or self.callback_port_range[1] > 65535
        ):
            raise ValueError(f"callback_port_range must be a valid port range (min, max): {self.callback_port_range!r}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "authorization_endpoint": self.authorization_endpoint,
            "token_endpoint": self.token_endpoint,
            "revocation_endpoint": self.revocation_endpoint,
            "supported_flows": [f.value if isinstance(f, OAuthFlow) else str(f) for f in self.supported_flows],
            "supported_scopes": list(self.supported_scopes),
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "callback_port_range": list(self.callback_port_range),
            "token_endpoint_requires_client_secret": self.token_endpoint_requires_client_secret,
        }


@dataclass(frozen=True)
class PKCEChallenge:
    """PKCE code verifier and challenge pair (RFC 7636)."""

    code_verifier: str
    code_challenge: str
    method: str = "S256"

    def __repr__(self) -> str:
        # Explicitly safe representation: never log the code_verifier
        return f"<PKCEChallenge method={self.method} challenge={self.code_challenge[:8]}...>"


@dataclass
class OAuthAuthorizationRequest:
    """An in-progress authorization request. Single-use and bounded TTL."""

    request_id: str
    provider_id: str
    state: str
    pkce_challenge: Optional[PKCEChallenge]
    requested_scopes: List[str]
    redirect_uri: str
    created_at: float
    expires_at: float
    catalog_id: str = ""
    used: bool = False

    def is_expired(self, current_time: Optional[float] = None) -> bool:
        now = current_time if current_time is not None else time.time()
        return now > self.expires_at

    def __repr__(self) -> str:
        # Never log state or code_verifier
        return (
            f"<OAuthAuthorizationRequest id={self.request_id[:8]}.. "
            f"provider={self.provider_id!r} used={self.used}>"
        )


@dataclass
class OAuthTokenRecord:
    """
    Metadata about a stored OAuth token.
    CRITICAL: NO raw token values are stored in this record or in its serialized form.
    """

    record_id: str
    provider_id: str
    catalog_id: str
    scopes_granted: List[str]
    scopes_requested: List[str]
    token_status: OAuthTokenStatus
    expires_at: Optional[float]
    refresh_available: bool
    credential_ref_name: str
    refresh_ref_name: Optional[str]
    obtained_at: float
    last_refreshed_at: Optional[float] = None

    def is_expired(self, current_time: Optional[float] = None) -> bool:
        if self.expires_at is None:
            return False
        now = current_time if current_time is not None else time.time()
        return now >= self.expires_at

    def needs_refresh(self, buffer_seconds: int = 60, current_time: Optional[float] = None) -> bool:
        if not self.refresh_available:
            return False
        if self.expires_at is None:
            return False
        now = current_time if current_time is not None else time.time()
        return now >= (self.expires_at - buffer_seconds)

    def to_dict(self) -> Dict[str, Any]:
        """Safe serialization containing NO raw token secrets."""
        return {
            "record_id": self.record_id,
            "provider_id": self.provider_id,
            "catalog_id": self.catalog_id,
            "scopes_granted": list(self.scopes_granted),
            "scopes_requested": list(self.scopes_requested),
            "token_status": self.token_status.value if isinstance(self.token_status, OAuthTokenStatus) else str(self.token_status),
            "expires_at": self.expires_at,
            "refresh_available": self.refresh_available,
            "credential_ref_name": self.credential_ref_name,
            "refresh_ref_name": self.refresh_ref_name,
            "obtained_at": self.obtained_at,
            "last_refreshed_at": self.last_refreshed_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "OAuthTokenRecord":
        status_val = d.get("token_status", OAuthTokenStatus.UNKNOWN.value)
        try:
            status = OAuthTokenStatus(status_val)
        except ValueError:
            status = OAuthTokenStatus.UNKNOWN

        return cls(
            record_id=str(d.get("record_id", "")),
            provider_id=str(d.get("provider_id", "")),
            catalog_id=str(d.get("catalog_id", "")),
            scopes_granted=list(d.get("scopes_granted", [])),
            scopes_requested=list(d.get("scopes_requested", [])),
            token_status=status,
            expires_at=float(d["expires_at"]) if d.get("expires_at") is not None else None,
            refresh_available=bool(d.get("refresh_available", False)),
            credential_ref_name=str(d.get("credential_ref_name", "")),
            refresh_ref_name=str(d["refresh_ref_name"]) if d.get("refresh_ref_name") is not None else None,
            obtained_at=float(d.get("obtained_at", 0.0)),
            last_refreshed_at=float(d["last_refreshed_at"]) if d.get("last_refreshed_at") is not None else None,
        )


@dataclass(frozen=True)
class OAuthResult:
    """Result of an OAuth lifecycle operation. Never contains secret token values."""

    success: bool
    provider_id: str
    scopes_granted: List[str] = field(default_factory=list)
    token_record: Optional[OAuthTokenRecord] = None
    error_code: Optional[str] = None
    error_description: Optional[str] = None
    requires_user_action: bool = False
    authorization_url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "provider_id": self.provider_id,
            "scopes_granted": list(self.scopes_granted),
            "token_record": self.token_record.to_dict() if self.token_record else None,
            "error_code": self.error_code,
            "error_description": self.error_description,
            "requires_user_action": self.requires_user_action,
            "authorization_url": self.authorization_url,
        }
