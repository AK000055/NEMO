"""
core/external_api/secure_transport.py
======================================
NEMO Phase 22D -- DNS-Bound Secure HTTP Transport

Features & Guarantees:
  1. DNS-binding at socket level: connects to pre-resolved safe IP, eliminating
     time-of-check to time-of-use (TOCTOU) DNS rebinding vulnerabilities.
  2. TLS SNI & Host header preservation: keeps original hostname for virtual hosting
     and certificate validation.
  3. TLS verification ALWAYS enforced (verify=True). Disabling TLS verification is prohibited.
  4. Redirection policy enforcement: validates every redirect hop via NetworkSecurityPolicy;
     prevents HTTPS->HTTP downgrades and SSRF loops; MAX_REDIRECTS = 5.
  5. Cross-origin credential stripping on redirects.
  6. Streaming response size enforcement (max_response_bytes).
  7. Connect and read timeout enforcement.
  8. Safe credential injection: credentials injected into outgoing request only, NEVER
     leaked into result objects, error messages, or logs.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
import urllib3
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from core.external_api.credential_manager import CredentialManager
from core.external_api.network_policy import NetworkSecurityPolicy

log = logging.getLogger("orbit.external_api.secure_transport")

# Sensitive header names to strip across origins
SENSITIVE_HEADERS: Set[str] = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "proxy-authorization",
}


# =============================================================================
# Transport Result
# =============================================================================

@dataclass
class TransportResult:
    """Result of transport-level HTTP request execution."""

    success: bool
    http_status_code: Optional[int] = None
    response_headers: Dict[str, str] = field(default_factory=dict)
    response_body: Optional[str] = None
    response_size_bytes: int = 0
    error_message: Optional[str] = None
    redirect_count: int = 0
    elapsed_ms: float = 0.0
    timed_out: bool = False
    size_exceeded: bool = False
    redirect_policy_denied: bool = False
    redirect_limit_exceeded: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "http_status_code": self.http_status_code,
            "response_headers": dict(self.response_headers),
            "response_body": self.response_body,
            "response_size_bytes": self.response_size_bytes,
            "error_message": self.error_message,
            "redirect_count": self.redirect_count,
            "elapsed_ms": self.elapsed_ms,
            "timed_out": self.timed_out,
            "size_exceeded": self.size_exceeded,
            "redirect_policy_denied": self.redirect_policy_denied,
            "redirect_limit_exceeded": self.redirect_limit_exceeded,
        }


# =============================================================================
# DNS-Bound urllib3 Connection & Adapter
# =============================================================================

class BoundHTTPConnection(HTTPConnection):
    """HTTPConnection that connects directly to pre-resolved IP."""

    def __init__(self, *args, **kwargs):
        self._resolved_ip = kwargs.pop("resolved_ip", None)
        super().__init__(*args, **kwargs)

    def _new_conn(self):
        if self._resolved_ip:
            self._dns_host = self._resolved_ip
        return super()._new_conn()


class BoundHTTPSConnection(HTTPSConnection):
    """HTTPSConnection that connects to pre-resolved IP with original SNI."""

    def __init__(self, *args, **kwargs):
        self._resolved_ip = kwargs.pop("resolved_ip", None)
        super().__init__(*args, **kwargs)

    def _new_conn(self):
        if self._resolved_ip:
            self._dns_host = self._resolved_ip
        return super()._new_conn()


class BoundHTTPAdapter(requests.adapters.HTTPAdapter):
    """
    Custom HTTPAdapter binding network socket directly to pre-resolved IP.
    Host header and TLS SNI continue to use the original hostname.
    """

    def __init__(self, resolved_ip: str, *args, **kwargs):
        self._resolved_ip = resolved_ip
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        resolved_ip = self._resolved_ip

        class _BoundHTTPPool(HTTPConnectionPool):
            ConnectionCls = BoundHTTPConnection

            def _new_conn(pool_self):
                return pool_self.ConnectionCls(
                    host=pool_self.host,
                    port=pool_self.port,
                    timeout=pool_self.timeout.connect_timeout,
                    resolved_ip=resolved_ip,
                    **pool_self.conn_kw,
                )

        class _BoundHTTPSPool(HTTPSConnectionPool):
            ConnectionCls = BoundHTTPSConnection

            def _new_conn(pool_self):
                return pool_self.ConnectionCls(
                    host=pool_self.host,
                    port=pool_self.port,
                    timeout=pool_self.timeout.connect_timeout,
                    resolved_ip=resolved_ip,
                    **pool_self.conn_kw,
                )

        self.poolmanager = urllib3.PoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **pool_kwargs,
        )
        self.poolmanager.pool_classes_by_scheme = {
            "http": _BoundHTTPPool,
            "https": _BoundHTTPSPool,
        }


# =============================================================================
# SecureTransport
# =============================================================================

class SecureTransport:
    """
    DNS-bound secure HTTP transport for Phase 22D.
    """

    def __init__(
        self,
        network_policy: NetworkSecurityPolicy,
        credential_manager: CredentialManager,
    ) -> None:
        self._network_policy = network_policy
        self._credential_manager = credential_manager

    def execute(
        self,
        base_url: str,
        method: str,
        path: str,
        path_params: Dict[str, str],
        query_params: Dict[str, Any],
        headers: Dict[str, str],
        body: Optional[Any],
        credential_ref_name: Optional[str],
        resolved_ip: str,
        connect_timeout: float,
        read_timeout: float,
        max_response_bytes: int,
        correlation_id: str,
    ) -> TransportResult:
        """
        Execute an HTTP request with DNS-binding, TLS verification, redirect policy,
        and streaming size enforcement.
        """
        start_time = time.monotonic()

        # Build initial URL
        full_url = self._build_url(base_url, path, path_params)

        # Prepare request headers
        req_headers = dict(headers)

        # Inject credential if referenced
        if credential_ref_name:
            self._inject_credential(req_headers, credential_ref_name)

        # Content-Type / body serialization
        req_body, is_json = self._serialize_body(body, req_headers)

        current_url = full_url
        current_method = method.upper()
        current_resolved_ip = resolved_ip
        current_body = req_body
        redirect_count = 0
        max_redirects = self._network_policy.max_redirects

        while True:
            # Create session for this hop with DNS-bound adapter
            session = requests.Session()
            adapter = BoundHTTPAdapter(current_resolved_ip)
            session.mount("http://", adapter)
            session.mount("https://", adapter)

            try:
                # Always verify TLS certificates
                resp = session.request(
                    method=current_method,
                    url=current_url,
                    params=query_params if redirect_count == 0 else None,
                    data=current_body if not is_json else None,
                    json=body if (is_json and redirect_count == 0) else None,
                    headers=req_headers,
                    timeout=(connect_timeout, read_timeout),
                    allow_redirects=False,
                    verify=True,
                    stream=True,
                )
            except requests.exceptions.ConnectTimeout as e:
                elapsed = (time.monotonic() - start_time) * 1000.0
                return TransportResult(
                    success=False,
                    timed_out=True,
                    error_message=f"Connection timed out ({connect_timeout}s)",
                    redirect_count=redirect_count,
                    elapsed_ms=elapsed,
                )
            except requests.exceptions.ReadTimeout as e:
                elapsed = (time.monotonic() - start_time) * 1000.0
                return TransportResult(
                    success=False,
                    timed_out=True,
                    error_message=f"Read timed out ({read_timeout}s)",
                    redirect_count=redirect_count,
                    elapsed_ms=elapsed,
                )
            except requests.exceptions.SSLError as e:
                elapsed = (time.monotonic() - start_time) * 1000.0
                return TransportResult(
                    success=False,
                    error_message=f"TLS/SSL verification error: {e}",
                    redirect_count=redirect_count,
                    elapsed_ms=elapsed,
                )
            except (requests.exceptions.ConnectionError, requests.exceptions.RequestException) as e:
                elapsed = (time.monotonic() - start_time) * 1000.0
                return TransportResult(
                    success=False,
                    error_message=f"Transport connection error: {e}",
                    redirect_count=redirect_count,
                    elapsed_ms=elapsed,
                )
            except Exception as e:
                elapsed = (time.monotonic() - start_time) * 1000.0
                return TransportResult(
                    success=False,
                    error_message=f"Unexpected transport error: {e}",
                    redirect_count=redirect_count,
                    elapsed_ms=elapsed,
                )

            # Check if this response is a redirect
            if resp.status_code in (301, 302, 303, 307, 308) and "Location" in resp.headers:
                location = resp.headers["Location"]
                if redirect_count >= max_redirects:
                    resp.close()
                    elapsed = (time.monotonic() - start_time) * 1000.0
                    return TransportResult(
                        success=False,
                        http_status_code=resp.status_code,
                        redirect_limit_exceeded=True,
                        error_message=f"Redirect limit of {max_redirects} exceeded.",
                        redirect_count=redirect_count,
                        elapsed_ms=elapsed,
                    )

                # Validate redirect URL via NetworkSecurityPolicy
                val_res = self._network_policy.validate_redirect(current_url, location)
                if not val_res.allowed:
                    resp.close()
                    elapsed = (time.monotonic() - start_time) * 1000.0
                    return TransportResult(
                        success=False,
                        http_status_code=resp.status_code,
                        redirect_policy_denied=True,
                        error_message=f"Redirect policy denied: {val_res.denial_reason}",
                        redirect_count=redirect_count,
                        elapsed_ms=elapsed,
                    )

                target_url = urllib.parse.urljoin(current_url, location)

                # Cross-origin credential stripping
                if self._is_cross_origin(current_url, target_url):
                    req_headers = {
                        k: v for k, v in req_headers.items()
                        if k.lower() not in SENSITIVE_HEADERS
                    }

                # Method transformation on redirects (RFC 7231 / RFC 9110)
                if resp.status_code in (301, 302):
                    if current_method == "POST":
                        current_method = "GET"
                        current_body = None
                        is_json = False
                elif resp.status_code == 303:
                    current_method = "GET"
                    current_body = None
                    is_json = False

                resp.close()
                current_url = target_url
                current_resolved_ip = val_res.resolved_ip or current_resolved_ip
                redirect_count += 1
                continue

            # Non-redirect response: read content with size cap
            try:
                body_bytes = bytearray()
                total_bytes = 0
                size_exceeded = False

                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        body_bytes.extend(chunk)
                        total_bytes += len(chunk)
                        if total_bytes > max_response_bytes:
                            size_exceeded = True
                            resp.close()
                            break

                elapsed = (time.monotonic() - start_time) * 1000.0
                safe_headers = self._sanitize_response_headers(resp.headers)

                if size_exceeded:
                    return TransportResult(
                        success=False,
                        http_status_code=resp.status_code,
                        response_headers=safe_headers,
                        response_size_bytes=total_bytes,
                        size_exceeded=True,
                        error_message=(
                            f"Response size ({total_bytes} bytes) exceeded maximum "
                            f"allowed limit ({max_response_bytes} bytes)."
                        ),
                        redirect_count=redirect_count,
                        elapsed_ms=elapsed,
                    )

                # Decode response text
                encoding = resp.encoding or "utf-8"
                try:
                    resp_text = body_bytes.decode(encoding, errors="replace")
                except Exception:
                    resp_text = body_bytes.decode("utf-8", errors="replace")

                is_http_success = (resp.status_code < 400)
                return TransportResult(
                    success=is_http_success,
                    http_status_code=resp.status_code,
                    response_headers=safe_headers,
                    response_body=resp_text,
                    response_size_bytes=len(body_bytes),
                    error_message=None if is_http_success else f"HTTP Error {resp.status_code}",
                    redirect_count=redirect_count,
                    elapsed_ms=elapsed,
                )

            finally:
                resp.close()

    # -------------------------------------------------------------------------
    # Helper utilities
    # -------------------------------------------------------------------------

    def _build_url(self, base_url: str, path: str, path_params: Dict[str, str]) -> str:
        """Combine base_url and path with template parameter replacement."""
        clean_base = base_url.rstrip("/")
        formatted_path = path

        # Substitute {param} tokens with URL-encoded values
        for key, val in path_params.items():
            encoded = urllib.parse.quote(str(val), safe="")
            formatted_path = formatted_path.replace(f"{{{key}}}", encoded)

        if not formatted_path.startswith("/"):
            formatted_path = "/" + formatted_path

        return clean_base + formatted_path

    def _inject_credential(
        self, headers: Dict[str, str], credential_ref_name: str
    ) -> None:
        """
        Inject credential value into request headers.
        CRITICAL: Never log or expose raw secret values.
        """
        raw_val = self._credential_manager.get_value(credential_ref_name)
        if not raw_val:
            return

        res = self._credential_manager.resolve(credential_ref_name)
        scheme = (res.scheme or "api_key").lower()

        if scheme == "bearer":
            headers["Authorization"] = f"Bearer {raw_val}"
        elif scheme == "basic":
            encoded = base64.b64encode(raw_val.encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        else:
            # Default api_key scheme
            headers["X-API-Key"] = raw_val

    def _serialize_body(
        self, body: Optional[Any], headers: Dict[str, str]
    ) -> Tuple[Optional[Any], bool]:
        """Serialize body and determine if json format."""
        if body is None:
            return None, False

        # If already string or bytes
        if isinstance(body, (bytes, bytearray)):
            return body, False

        if isinstance(body, str):
            return body, False

        # Dict or list: serialize to JSON
        if isinstance(body, (dict, list)):
            has_ct = any(k.lower() == "content-type" for k in headers)
            if not has_ct:
                headers["Content-Type"] = "application/json"
            return json.dumps(body), True

        return str(body), False

    def _is_cross_origin(self, url_a: str, url_b: str) -> bool:
        """Return True if url_a and url_b have different origins."""
        pa = urllib.parse.urlsplit(url_a)
        pb = urllib.parse.urlsplit(url_b)

        port_a = pa.port or (443 if pa.scheme.lower() == "https" else 80)
        port_b = pb.port or (443 if pb.scheme.lower() == "https" else 80)

        return (
            pa.scheme.lower() != pb.scheme.lower()
            or (pa.hostname or "").lower() != (pb.hostname or "").lower()
            or port_a != port_b
        )

    def _sanitize_response_headers(
        self, headers: requests.structures.CaseInsensitiveDict | Dict[str, str]
    ) -> Dict[str, str]:
        """Return a sanitized copy of response headers without sensitive cookies."""
        safe = {}
        for k, v in headers.items():
            if k.lower() == "set-cookie":
                # Omit Set-Cookie to prevent credential leakage in results
                continue
            safe[k] = v
        return safe
