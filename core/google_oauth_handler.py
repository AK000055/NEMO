"""
core/google_oauth_handler.py
============================
NEMO Phase 26F — Google Calendar OAuth 2.0 Handler.

Provides secure OAuth 2.0 Authorization Code flow with PKCE for Windows desktop,
requesting strictly read-only Google Calendar scopes. Credential storage uses
Windows Data Protection API (DPAPI) via ctypes to protect stored tokens at rest.

SECURITY BOUNDARIES:
- Client credentials from NEMO_GOOGLE_OAUTH_CLIENT_ID and NEMO_GOOGLE_OAUTH_CLIENT_SECRET only.
- Minimal read-only scopes only (calendarlist.readonly, events.readonly).
- Write scopes are strictly blocklisted and rejected.
- Redirect URI must be a loopback address (http://localhost or http://127.0.0.1).
- Tokens and secrets are NEVER logged, exposed to LLM context, or persisted in plaintext.
- Stored tokens encrypted at rest via DPAPI (per-user encryption key).
- Expired or revoked tokens degrade gracefully to None.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import logging
import os
import sys
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_log = logging.getLogger("nemo.google_oauth")

# Environment variable keys
ENV_GOOGLE_OAUTH_CLIENT_ID = "NEMO_GOOGLE_OAUTH_CLIENT_ID"
ENV_GOOGLE_OAUTH_CLIENT_SECRET = "NEMO_GOOGLE_OAUTH_CLIENT_SECRET"
ENV_CALENDAR_TOKEN_PATH = "NEMO_CALENDAR_TOKEN_PATH"
ENV_GMAIL_TOKEN_PATH = "NEMO_GMAIL_TOKEN_PATH"

# Gmail-specific token storage key (separate from Calendar)
_GMAIL_TOKEN_KEYRING_SERVICE = "NEMO_GMAIL_MCP_TOKEN"
_GMAIL_TOKEN_DPAPI_PATH = None

# Google OAuth endpoints
GOOGLE_OAUTH_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"

# Approved read-only OAuth scopes (minimal privilege)
GOOGLE_CALENDAR_OAUTH_SCOPES: List[str] = [
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.readonly",
]

# Write scopes that must NEVER be requested or accepted
GOOGLE_CALENDAR_WRITE_SCOPES_BLOCKLIST: List[str] = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",  # broader than needed
]

# Approved read-only Gmail OAuth scopes (minimal privilege — Phase 26G)
GMAIL_READONLY_SCOPES: List[str] = [
    "https://www.googleapis.com/auth/gmail.readonly",
]

# Scopes that must NEVER be requested or accepted for Gmail Phase 26G
GMAIL_WRITE_SCOPES_BLOCKLIST: List[str] = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/gmail.send",
]

# Audit event storage for OAuth operations
_OAUTH_AUDIT_LOG: List[Dict[str, Any]] = []

# Sensitive keys for redaction
_EXACT_SENSITIVE_KEYS = frozenset({
    "from", "to", "cc", "bcc", "reply-to", "reply_to",
})

_SENSITIVE_KEYS = (
    "token", "secret", "code", "password", "key", "credential", "verifier",
    "authorization", "bearer", "refresh", "access", "subject", "body", "snippet", "sender",
    "plaintextbody", "htmlbody",
)


def _sanitize_audit_val(k: str, v: Any) -> Any:
    """Mask sensitive string values if key implies confidential data."""
    k_lower = k.lower()
    if k_lower in _EXACT_SENSITIVE_KEYS or any(s in k_lower for s in _SENSITIVE_KEYS):
        return "[REDACTED]"
    if isinstance(v, dict):
        if "name" in v and "value" in v:
            h_name = str(v["name"]).lower()
            if h_name in _EXACT_SENSITIVE_KEYS or any(s in h_name for s in _SENSITIVE_KEYS):
                sanitized = {sub_k: _sanitize_audit_val(sub_k, sub_v) for sub_k, sub_v in v.items()}
                sanitized["value"] = "[REDACTED]"
                return sanitized
        return {sub_k: _sanitize_audit_val(sub_k, sub_v) for sub_k, sub_v in v.items()}
    if isinstance(v, list):
        return [_sanitize_audit_val(k, item) for item in v]
    return v


def _sanitize_audit_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """Return a sanitized copy of an audit event payload."""
    return {k: _sanitize_audit_val(k, v) for k, v in data.items()}


def _audit(event_type: str, data: Optional[Dict[str, Any]] = None) -> None:
    """Record an in-memory sanitized audit event."""
    payload = data or {}
    sanitized = _sanitize_audit_dict(payload)
    record = {
        "event": event_type,
        "timestamp": time.time(),
        "data": sanitized,
    }
    _OAUTH_AUDIT_LOG.append(record)
    _log.info("[GOOGLE OAUTH AUDIT] %s %s", event_type, sanitized)


def get_oauth_audit_records() -> List[Dict[str, Any]]:
    """Return recorded OAuth audit events."""
    return list(_OAUTH_AUDIT_LOG)


def clear_oauth_audit_records() -> None:
    """Clear recorded OAuth audit events."""
    _OAUTH_AUDIT_LOG.clear()


# ══════════════════════════════════════════════════════════════════════════════
# Windows DPAPI Encryption via ctypes
# ══════════════════════════════════════════════════════════════════════════════

if sys.platform == "win32":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]

    def _dpapi_encrypt(data: bytes, description: str = "nemo_google_calendar_token") -> bytes:
        """Encrypt bytes using Windows DPAPI (CryptProtectData)."""
        CryptProtectData = ctypes.windll.crypt32.CryptProtectData
        in_blob = _DATA_BLOB(
            len(data),
            ctypes.cast(ctypes.create_string_buffer(data), ctypes.POINTER(ctypes.c_byte)),
        )
        out_blob = _DATA_BLOB()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if not CryptProtectData(
            ctypes.byref(in_blob),
            description,
            None,
            None,
            None,
            0x1,
            ctypes.byref(out_blob),
        ):
            raise ctypes.WinError()
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)

    def _dpapi_decrypt(encrypted: bytes) -> bytes:
        """Decrypt bytes using Windows DPAPI (CryptUnprotectData)."""
        CryptUnprotectData = ctypes.windll.crypt32.CryptUnprotectData
        in_blob = _DATA_BLOB(
            len(encrypted),
            ctypes.cast(ctypes.create_string_buffer(encrypted), ctypes.POINTER(ctypes.c_byte)),
        )
        out_blob = _DATA_BLOB()
        if not CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x1,
            ctypes.byref(out_blob),
        ):
            raise ctypes.WinError()
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)

else:  # pragma: no cover
    # Non-Windows test/fallback mode
    def _dpapi_encrypt(data: bytes, description: str = "nemo_google_calendar_token") -> bytes:
        # Obfuscated reversible fallback for non-Windows test environments
        return b"ENC:" + base64.b64encode(data)

    def _dpapi_decrypt(encrypted: bytes) -> bytes:
        if encrypted.startswith(b"ENC:"):
            return base64.b64decode(encrypted[4:])
        raise ValueError("Invalid encrypted data format")


def _get_default_token_path() -> str:
    """Return default path to encrypted OAuth token file for Calendar."""
    override = os.environ.get(ENV_CALENDAR_TOKEN_PATH)
    if override and override.strip():
        return os.path.abspath(override.strip())
    base_dir = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base_dir, "NEMO", "credentials", "google_calendar_token.bin")


def _get_default_gmail_token_path() -> str:
    """Return default path to encrypted OAuth token file for Gmail."""
    override = os.environ.get(ENV_GMAIL_TOKEN_PATH)
    if override and override.strip():
        return os.path.abspath(override.strip())
    base_dir = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base_dir, "NEMO", "credentials", "gmail_token.bin")


# ══════════════════════════════════════════════════════════════════════════════
# PKCE & Scope Validation
# ══════════════════════════════════════════════════════════════════════════════

def generate_pkce_pair() -> Tuple[str, str]:
    """
    Generate RFC 7636 PKCE code_verifier and code_challenge (S256).

    Returns:
        (code_verifier, code_challenge)
    """
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def validate_scopes(scopes: Sequence[str]) -> None:
    """
    Validate that scopes contain strictly read-only Calendar permissions.
    Fails closed if write scopes or overly broad scopes are requested.
    """
    if not scopes:
        raise ValueError("Scope list cannot be empty")
    for s in scopes:
        if s in GOOGLE_CALENDAR_WRITE_SCOPES_BLOCKLIST:
            raise ValueError(f"Scope '{s}' is a forbidden write or overly broad scope")
        if "calendar.events" in s and not s.endswith(".readonly"):
            raise ValueError(f"Scope '{s}' contains write permissions")
        if s == "https://www.googleapis.com/auth/calendar":
            raise ValueError(f"Scope '{s}' grants full read/write permissions")
        if "gmail" in s:
            raise ValueError(f"Scope '{s}' belongs to Gmail, not Calendar")


def validate_gmail_scopes(scopes: Sequence[str]) -> None:
    """
    Validate that scopes contain strictly read-only Gmail permissions.
    Fails closed if write scopes or unapproved scopes are requested.
    """
    if not scopes:
        raise ValueError("Scope list cannot be empty")
    for s in scopes:
        if s in GMAIL_WRITE_SCOPES_BLOCKLIST:
            raise ValueError(f"Scope '{s}' is a forbidden write scope for Gmail")
        if any(w in s for w in ("compose", "modify", "send", "insert")):
            raise ValueError(f"Scope '{s}' contains write permissions")
        if s == "https://mail.google.com/":
            raise ValueError(f"Scope '{s}' grants full Gmail permissions")
        if "calendar" in s:
            raise ValueError(f"Scope '{s}' belongs to Calendar, not Gmail")
        if s not in GMAIL_READONLY_SCOPES:
            raise ValueError(f"Scope '{s}' is not an approved read-only Gmail scope")


def validate_redirect_uri(redirect_uri: str) -> None:
    """
    Enforce loopback redirect URI only (http://localhost or http://127.0.0.1).
    """
    if not redirect_uri:
        raise ValueError("Redirect URI cannot be empty")
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.scheme != "http":
        raise ValueError(f"Loopback redirect URI must use http scheme, got: {parsed.scheme!r}")
    if parsed.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError(f"Redirect URI must use localhost or 127.0.0.1, got: {parsed.hostname!r}")


# ══════════════════════════════════════════════════════════════════════════════
# OAuth Client Configuration
# ══════════════════════════════════════════════════════════════════════════════

def get_calendar_oauth_config() -> Optional[Dict[str, str]]:
    """
    Return OAuth client config from approved env vars. Never hardcode.
    Uses:
      NEMO_GOOGLE_OAUTH_CLIENT_ID
      NEMO_GOOGLE_OAUTH_CLIENT_SECRET
    Returns None if not configured.
    """
    client_id = (os.environ.get(ENV_GOOGLE_OAUTH_CLIENT_ID) or "").strip()
    client_secret = (os.environ.get(ENV_GOOGLE_OAUTH_CLIENT_SECRET) or "").strip()
    if not client_id or not client_secret:
        return None
    return {
        "client_id": client_id,
        "client_secret": client_secret,
    }


def is_calendar_oauth_configured() -> bool:
    """Check if OAuth client credentials are configured (not whether user is authenticated)."""
    return get_calendar_oauth_config() is not None


# ══════════════════════════════════════════════════════════════════════════════
# Authorization URL Construction
# ══════════════════════════════════════════════════════════════════════════════

def build_authorization_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_verifier: str,
    scopes: Optional[Sequence[str]] = None,
) -> str:
    """
    Build OAuth authorization URL with PKCE.
    Verifies scopes do not include write permissions.
    """
    if not client_id or not client_id.strip():
        raise ValueError("client_id cannot be empty")
    validate_redirect_uri(redirect_uri)
    if not code_verifier or len(code_verifier) < 43 or len(code_verifier) > 128:
        raise ValueError("code_verifier must be between 43 and 128 characters")

    active_scopes = list(scopes) if scopes is not None else list(GOOGLE_CALENDAR_OAUTH_SCOPES)
    validate_scopes(active_scopes)

    # Compute S256 code challenge
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    params = {
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(active_scopes),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
    }
    query_str = urllib.parse.urlencode(params)
    url = f"{GOOGLE_OAUTH_AUTH_ENDPOINT}?{query_str}"
    _audit("oauth.auth_url.built", {"redirect_uri": redirect_uri, "scope_count": len(active_scopes)})
    return url


# ══════════════════════════════════════════════════════════════════════════════
# Token Exchange & Refresh
# ══════════════════════════════════════════════════════════════════════════════

def _http_post(
    url: str,
    data: Dict[str, str],
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Execute a POST request with form-encoded payload and return parsed JSON."""
    encoded_data = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded_data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "NEMO-MCP-Client/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body)


def exchange_code_for_token(
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code_verifier: str,
    http_client_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Exchange authorization code for access + refresh tokens. Never log code or tokens."""
    if not code or not code.strip():
        raise ValueError("Authorization code cannot be empty")
    validate_redirect_uri(redirect_uri)

    post_data = {
        "code": code.strip(),
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier.strip(),
        "grant_type": "authorization_code",
    }

    _audit("oauth.exchange.attempt", {"redirect_uri": redirect_uri})
    try:
        runner = http_client_fn or _http_post
        resp = runner(GOOGLE_OAUTH_TOKEN_ENDPOINT, post_data)

        # Scope safety verification
        granted_scope = resp.get("scope", "")
        if granted_scope:
            scopes = granted_scope.split()
            validate_scopes(scopes)

        now = time.time()
        expires_in = int(resp.get("expires_in", 3600))
        token_record = {
            "access_token": resp.get("access_token", ""),
            "refresh_token": resp.get("refresh_token", ""),
            "token_type": resp.get("token_type", "Bearer"),
            "expires_at": now + expires_in,
            "scope": granted_scope,
        }
        _audit("oauth.exchange.success", {"token_type": token_record["token_type"]})
        return token_record

    except Exception as exc:
        err_msg = str(exc)
        # Redact any confidential data
        for sec in (code, client_secret, code_verifier):
            if sec:
                err_msg = err_msg.replace(sec, "[REDACTED]")
        _audit("oauth.exchange.failure", {"error": err_msg})
        raise RuntimeError(f"OAuth code exchange failed: {err_msg}") from None


def refresh_access_token(
    refresh_token: str,
    client_id: str,
    client_secret: str,
    http_client_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Refresh access token. Never log tokens."""
    if not refresh_token or not refresh_token.strip():
        raise ValueError("Refresh token cannot be empty")

    post_data = {
        "refresh_token": refresh_token.strip(),
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "grant_type": "refresh_token",
    }

    _audit("oauth.refresh.attempt", {})
    try:
        runner = http_client_fn or _http_post
        resp = runner(GOOGLE_OAUTH_TOKEN_ENDPOINT, post_data)

        granted_scope = resp.get("scope", "")
        if granted_scope:
            validate_scopes(granted_scope.split())

        now = time.time()
        expires_in = int(resp.get("expires_in", 3600))
        # Keep existing refresh_token if new one not issued
        new_refresh = resp.get("refresh_token") or refresh_token.strip()
        token_record = {
            "access_token": resp.get("access_token", ""),
            "refresh_token": new_refresh,
            "token_type": resp.get("token_type", "Bearer"),
            "expires_at": now + expires_in,
            "scope": granted_scope,
        }
        _audit("oauth.refresh.success", {})
        return token_record

    except Exception as exc:
        err_msg = str(exc)
        for sec in (refresh_token, client_secret):
            if sec:
                err_msg = err_msg.replace(sec, "[REDACTED]")
        _audit("oauth.refresh.failure", {"error": err_msg})
        raise RuntimeError(f"OAuth token refresh failed: {err_msg}") from None


# ══════════════════════════════════════════════════════════════════════════════
# Token Storage & Lifecycle
# ══════════════════════════════════════════════════════════════════════════════

def store_token(
    token_data: Dict[str, Any],
    token_path: Optional[str] = None,
) -> None:
    """
    Securely store OAuth token. Redacts all values from any log output.
    Uses DPAPI encryption on Windows.
    """
    if not isinstance(token_data, dict):
        raise ValueError("token_data must be a dictionary")

    target_path = token_path or _get_default_token_path()
    os.makedirs(os.path.dirname(target_path), exist_ok=True)

    json_bytes = json.dumps(token_data).encode("utf-8")
    encrypted_bytes = _dpapi_encrypt(json_bytes)

    with open(target_path, "wb") as f:
        f.write(encrypted_bytes)

    _audit(
        "oauth.token.stored",
        {"path": target_path, "has_refresh_token": bool(token_data.get("refresh_token"))},
    )


def clear_stored_token(token_path: Optional[str] = None) -> None:
    """Remove stored OAuth token file from disk."""
    target_path = token_path or _get_default_token_path()
    if os.path.exists(target_path):
        try:
            os.remove(target_path)
            _audit("oauth.token.cleared", {"path": target_path})
        except OSError as exc:
            _log.warning("[GOOGLE OAUTH] Error clearing token at %s: %s", target_path, exc)


def get_stored_token(token_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Retrieve stored OAuth token from secure storage.
    Returns None if not found or expired without refresh capability.
    Never logs token values.
    """
    target_path = token_path or _get_default_token_path()
    if not os.path.exists(target_path):
        return None

    try:
        with open(target_path, "rb") as f:
            encrypted_bytes = f.read()
        decrypted_bytes = _dpapi_decrypt(encrypted_bytes)
        token_data = json.loads(decrypted_bytes.decode("utf-8"))
    except Exception as exc:
        _log.warning("[GOOGLE OAUTH] Failed to decrypt stored token: %s", exc)
        _audit("oauth.token.read_error", {"reason": "decrypt_failed"})
        return None

    now = time.time()
    expires_at = float(token_data.get("expires_at", 0))

    # If valid and not within 60s of expiration, return directly
    if now < expires_at - 60:
        _audit("oauth.token.retrieved", {"valid": True})
        return token_data

    # Token is expired or expiring soon; attempt refresh if refresh_token available
    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        _log.info("[GOOGLE OAUTH] Stored token expired and no refresh token present")
        clear_stored_token(target_path)
        return None

    cfg = get_calendar_oauth_config()
    if not cfg:
        _log.info("[GOOGLE OAUTH] Stored token expired and OAuth client credentials not set")
        return None

    try:
        refreshed = refresh_access_token(
            refresh_token=refresh_token,
            client_id=cfg["client_id"],
            client_secret=cfg["client_secret"],
        )
        store_token(refreshed, token_path=target_path)
        return refreshed
    except Exception as exc:
        _log.warning("[GOOGLE OAUTH] Refresh of expired token failed: %s", exc)
        clear_stored_token(target_path)
        return None


def get_valid_access_token(token_path: Optional[str] = None) -> Optional[str]:
    """
    Return a valid access token for Calendar MCP requests.
    Attempts refresh if expired.
    Returns None if unavailable (graceful degradation).
    Never logs token values.
    """
    token_record = get_stored_token(token_path=token_path)
    if token_record and token_record.get("access_token"):
        return str(token_record["access_token"])
    return None


# ══════════════════════════════════════════════════════════════════════════════
# Gmail OAuth 2.0 Handler Functions (Phase 26G)
# ══════════════════════════════════════════════════════════════════════════════

def get_gmail_oauth_config() -> Optional[Dict[str, str]]:
    """
    Return Gmail OAuth client config from approved env vars only.
    Uses: NEMO_GOOGLE_OAUTH_CLIENT_ID, NEMO_GOOGLE_OAUTH_CLIENT_SECRET
    (Same OAuth client as Calendar — per Google's AI-powered agent requirement)
    Returns None if not configured.
    """
    client_id = (os.environ.get(ENV_GOOGLE_OAUTH_CLIENT_ID) or "").strip()
    client_secret = (os.environ.get(ENV_GOOGLE_OAUTH_CLIENT_SECRET) or "").strip()
    if not client_id or not client_secret:
        return None
    return {
        "client_id": client_id,
        "client_secret": client_secret,
    }


def is_gmail_oauth_configured() -> bool:
    """Check if OAuth client credentials are configured for Gmail."""
    return get_gmail_oauth_config() is not None


def build_gmail_authorization_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_verifier: str,
    scopes: Optional[Sequence[str]] = None,
) -> str:
    """
    Build Gmail OAuth authorization URL with PKCE.
    Uses ONLY gmail.readonly scope (not gmail.compose).
    Verifies no write scopes are present.
    """
    if not client_id or not client_id.strip():
        raise ValueError("client_id cannot be empty")
    validate_redirect_uri(redirect_uri)
    if not code_verifier or len(code_verifier) < 43 or len(code_verifier) > 128:
        raise ValueError("code_verifier must be between 43 and 128 characters")

    active_scopes = list(scopes) if scopes is not None else list(GMAIL_READONLY_SCOPES)
    validate_gmail_scopes(active_scopes)

    # Compute S256 code challenge
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    params = {
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(active_scopes),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
    }
    query_str = urllib.parse.urlencode(params)
    url = f"{GOOGLE_OAUTH_AUTH_ENDPOINT}?{query_str}"
    _audit("oauth.gmail.auth_url.built", {"redirect_uri": redirect_uri, "scope_count": len(active_scopes)})
    return url


def exchange_gmail_code_for_token(
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code_verifier: str,
    http_client_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Exchange authorization code for Gmail tokens. Never log code or tokens."""
    if not code or not code.strip():
        raise ValueError("Authorization code cannot be empty")
    validate_redirect_uri(redirect_uri)

    post_data = {
        "code": code.strip(),
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier.strip(),
        "grant_type": "authorization_code",
    }

    _audit("oauth.gmail.exchange.attempt", {"redirect_uri": redirect_uri})
    try:
        runner = http_client_fn or _http_post
        resp = runner(GOOGLE_OAUTH_TOKEN_ENDPOINT, post_data)

        # Scope safety verification
        granted_scope = resp.get("scope", "")
        if granted_scope:
            scopes = granted_scope.split()
            validate_gmail_scopes(scopes)

        now = time.time()
        expires_in = int(resp.get("expires_in", 3600))
        token_record = {
            "access_token": resp.get("access_token", ""),
            "refresh_token": resp.get("refresh_token", ""),
            "token_type": resp.get("token_type", "Bearer"),
            "expires_at": now + expires_in,
            "scope": granted_scope,
        }
        _audit("oauth.gmail.exchange.success", {"token_type": token_record["token_type"]})
        return token_record

    except Exception as exc:
        err_msg = str(exc)
        for sec in (code, client_secret, code_verifier):
            if sec:
                err_msg = err_msg.replace(sec, "[REDACTED]")
        _audit("oauth.gmail.exchange.failure", {"error": err_msg})
        raise RuntimeError(f"Gmail OAuth code exchange failed: {err_msg}") from None


def refresh_gmail_access_token(
    refresh_token: str,
    client_id: str,
    client_secret: str,
    http_client_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Refresh Gmail access token. Never log tokens."""
    if not refresh_token or not refresh_token.strip():
        raise ValueError("Refresh token cannot be empty")

    post_data = {
        "refresh_token": refresh_token.strip(),
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "grant_type": "refresh_token",
    }

    _audit("oauth.gmail.refresh.attempt", {})
    try:
        runner = http_client_fn or _http_post
        resp = runner(GOOGLE_OAUTH_TOKEN_ENDPOINT, post_data)

        granted_scope = resp.get("scope", "")
        if granted_scope:
            validate_gmail_scopes(granted_scope.split())

        now = time.time()
        expires_in = int(resp.get("expires_in", 3600))
        new_refresh = resp.get("refresh_token") or refresh_token.strip()
        token_record = {
            "access_token": resp.get("access_token", ""),
            "refresh_token": new_refresh,
            "token_type": resp.get("token_type", "Bearer"),
            "expires_at": now + expires_in,
            "scope": granted_scope,
        }
        _audit("oauth.gmail.refresh.success", {})
        return token_record

    except Exception as exc:
        err_msg = str(exc)
        for sec in (refresh_token, client_secret):
            if sec:
                err_msg = err_msg.replace(sec, "[REDACTED]")
        _audit("oauth.gmail.refresh.failure", {"error": err_msg})
        raise RuntimeError(f"Gmail OAuth token refresh failed: {err_msg}") from None


def store_gmail_token(
    token_data: Dict[str, Any],
    token_path: Optional[str] = None,
) -> None:
    """Store Gmail OAuth token in DPAPI-protected storage. Separate from Calendar."""
    if not isinstance(token_data, dict):
        raise ValueError("token_data must be a dictionary")

    target_path = token_path or _get_default_gmail_token_path()
    os.makedirs(os.path.dirname(target_path), exist_ok=True)

    json_bytes = json.dumps(token_data).encode("utf-8")
    encrypted_bytes = _dpapi_encrypt(json_bytes, description="nemo_gmail_mcp_token")

    with open(target_path, "wb") as f:
        f.write(encrypted_bytes)

    _audit(
        "oauth.gmail.token.stored",
        {"path": target_path, "has_refresh_token": bool(token_data.get("refresh_token"))},
    )


def clear_stored_gmail_token(token_path: Optional[str] = None) -> None:
    """Remove stored Gmail OAuth token file from disk."""
    target_path = token_path or _get_default_gmail_token_path()
    if os.path.exists(target_path):
        try:
            os.remove(target_path)
            _audit("oauth.gmail.token.cleared", {"path": target_path})
        except OSError as exc:
            _log.warning("[GMAIL OAUTH] Error clearing token at %s: %s", target_path, exc)


def get_stored_gmail_token(token_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Retrieve stored Gmail OAuth token from secure DPAPI-protected storage.
    Separate storage from Calendar token.
    Never logs token values.
    """
    target_path = token_path or _get_default_gmail_token_path()
    if not os.path.exists(target_path):
        return None

    try:
        with open(target_path, "rb") as f:
            encrypted_bytes = f.read()
        decrypted_bytes = _dpapi_decrypt(encrypted_bytes)
        token_data = json.loads(decrypted_bytes.decode("utf-8"))
    except Exception as exc:
        _log.warning("[GMAIL OAUTH] Failed to decrypt stored token: %s", exc)
        _audit("oauth.gmail.token.read_error", {"reason": "decrypt_failed"})
        return None

    now = time.time()
    expires_at = float(token_data.get("expires_at", 0))

    # If valid and not within 60s of expiration, return directly
    if now < expires_at - 60:
        _audit("oauth.gmail.token.retrieved", {"valid": True})
        return token_data

    # Token is expired or expiring soon; attempt refresh if refresh_token available
    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        _log.info("[GMAIL OAUTH] Stored token expired and no refresh token present")
        clear_stored_gmail_token(target_path)
        return None

    cfg = get_gmail_oauth_config()
    if not cfg:
        _log.info("[GMAIL OAUTH] Stored token expired and OAuth client credentials not set")
        return None

    try:
        refreshed = refresh_gmail_access_token(
            refresh_token=refresh_token,
            client_id=cfg["client_id"],
            client_secret=cfg["client_secret"],
        )
        store_gmail_token(refreshed, token_path=target_path)
        return refreshed
    except Exception as exc:
        _log.warning("[GMAIL OAUTH] Refresh of expired Gmail token failed: %s", exc)
        clear_stored_gmail_token(target_path)
        return None


def get_valid_gmail_access_token(token_path: Optional[str] = None) -> Optional[str]:
    """
    Return valid access token for Gmail MCP requests.
    Attempts refresh if expired.
    Returns None if unavailable.
    Never logs token values.
    Token cannot be used for Calendar (separate credential identity).
    """
    token_record = get_stored_gmail_token(token_path=token_path)
    if token_record and token_record.get("access_token"):
        return str(token_record["access_token"])
    return None
