"""
core/external_api/catalog_fetcher.py
======================================
NEMO Phase 22G -- Additional Catalog Sources: Bounded HTTP Spec Fetcher

Safely fetches OpenAPI / Swagger specification documents from remote URLs.

Security & Safety Controls:
  - API_DISCOVERY_NEVER_EXECUTES = True
  - Mandatory pre-fetch URL validation via NetworkSecurityPolicy (SSRF, private IP, metadata protections)
  - TLS certificate verification (verify=True) is MANDATORY and NEVER disabled
  - NO credentials or authorization headers are sent
  - Enforces strict response size limits (MAX_RESPONSE_SIZE_BYTES = 2MB)
  - Enforces connection and read timeouts
  - Bounded redirects (MAX_REDIRECTS = 3) with full security validation on each hop
  - Does NOT use ApiExecutionEngine or SecureTransport (this is spec metadata retrieval only)
"""

from __future__ import annotations

import logging
import time
import urllib.parse
from dataclasses import dataclass
from typing import Optional

import requests

from core.external_api.network_policy import NetworkSecurityPolicy, NetworkValidationResult

log = logging.getLogger("orbit.external_api.catalog_fetcher")

API_DISCOVERY_NEVER_EXECUTES: bool = True
MAX_RESPONSE_SIZE_BYTES: int = 2 * 1024 * 1024  # 2 MB
CONNECT_TIMEOUT_S: float = 5.0
READ_TIMEOUT_S: float = 10.0
MAX_REDIRECTS: int = 3
CHUNK_SIZE: int = 65536


@dataclass(frozen=True)
class FetchResult:
    """
    Result of a bounded HTTP fetch operation for an API specification.
    """

    url: str
    success: bool
    content: Optional[bytes]
    content_type: Optional[str]
    status_code: Optional[int]
    error_message: Optional[str]
    elapsed_ms: float
    resolved_ip: Optional[str]
    redirect_count: int

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "success": self.success,
            "content_size": len(self.content) if self.content else 0,
            "content_type": self.content_type,
            "status_code": self.status_code,
            "error_message": self.error_message,
            "elapsed_ms": self.elapsed_ms,
            "resolved_ip": self.resolved_ip,
            "redirect_count": self.redirect_count,
        }


class CatalogHttpFetcher:
    """
    Bounded, SSRF-safe HTTP fetcher for remote OpenAPI contracts.
    """

    API_DISCOVERY_NEVER_EXECUTES: bool = True

    def __init__(
        self,
        network_policy: Optional[NetworkSecurityPolicy] = None,
        max_response_size_bytes: int = MAX_RESPONSE_SIZE_BYTES,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        read_timeout_s: float = READ_TIMEOUT_S,
        max_redirects: int = MAX_REDIRECTS,
    ) -> None:
        self.network_policy = network_policy or NetworkSecurityPolicy()
        self.max_response_size_bytes = max_response_size_bytes
        self.connect_timeout_s = connect_timeout_s
        self.read_timeout_s = read_timeout_s
        self.max_redirects = max_redirects

    def fetch(self, url: str) -> FetchResult:
        """
        Fetch an API specification from the given URL.
        Never raises exceptions; captures all network, policy, and size errors into FetchResult.
        """
        t0 = time.perf_counter()
        current_url = url
        redirect_count = 0
        last_resolved_ip: Optional[str] = None

        headers = {
            "User-Agent": "Orbit-Catalog-Fetcher/1.0",
            "Accept": "application/yaml, application/json, text/yaml, text/plain, */*",
        }

        while True:
            # 1. Validate destination URL against NetworkSecurityPolicy
            policy_res: NetworkValidationResult = self.network_policy.validate_url(current_url)
            if policy_res.resolved_ip:
                last_resolved_ip = policy_res.resolved_ip

            if not policy_res.allowed:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                denial = policy_res.denial_reason or "URL rejected by network security policy"
                log.warning("[CATALOG_FETCHER] URL rejected (%s): %s", current_url, denial)
                return FetchResult(
                    url=current_url,
                    success=False,
                    content=None,
                    content_type=None,
                    status_code=None,
                    error_message=f"Network policy denial: {denial}",
                    elapsed_ms=elapsed_ms,
                    resolved_ip=last_resolved_ip,
                    redirect_count=redirect_count,
                )

            # 2. Perform bounded HTTP GET without auto-following redirects
            try:
                resp = requests.get(
                    current_url,
                    headers=headers,
                    timeout=(self.connect_timeout_s, self.read_timeout_s),
                    stream=True,
                    verify=True,
                    allow_redirects=False,
                )
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                err_msg = f"HTTP request failed: {type(exc).__name__}: {exc}"
                log.warning("[CATALOG_FETCHER] %s", err_msg)
                return FetchResult(
                    url=current_url,
                    success=False,
                    content=None,
                    content_type=None,
                    status_code=None,
                    error_message=err_msg,
                    elapsed_ms=elapsed_ms,
                    resolved_ip=last_resolved_ip,
                    redirect_count=redirect_count,
                )

            # 3. Handle redirects manually to validate each hop
            if resp.status_code in (301, 302, 303, 307, 308):
                redirect_count += 1
                if redirect_count > self.max_redirects:
                    resp.close()
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    return FetchResult(
                        url=current_url,
                        success=False,
                        content=None,
                        content_type=resp.headers.get("Content-Type"),
                        status_code=resp.status_code,
                        error_message=f"Exceeded maximum redirect limit of {self.max_redirects}",
                        elapsed_ms=elapsed_ms,
                        resolved_ip=last_resolved_ip,
                        redirect_count=redirect_count,
                    )

                location = resp.headers.get("Location")
                resp.close()
                if not location:
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    return FetchResult(
                        url=current_url,
                        success=False,
                        content=None,
                        content_type=None,
                        status_code=resp.status_code,
                        error_message="Redirect received without Location header",
                        elapsed_ms=elapsed_ms,
                        resolved_ip=last_resolved_ip,
                        redirect_count=redirect_count,
                    )

                # Resolve relative redirect URL
                current_url = urllib.parse.urljoin(current_url, location)
                continue

            # 4. Read body in chunks with size enforcement
            content_type = resp.headers.get("Content-Type")
            status_code = resp.status_code

            if status_code >= 400:
                resp.close()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return FetchResult(
                    url=current_url,
                    success=False,
                    content=None,
                    content_type=content_type,
                    status_code=status_code,
                    error_message=f"HTTP {status_code} error from server",
                    elapsed_ms=elapsed_ms,
                    resolved_ip=last_resolved_ip,
                    redirect_count=redirect_count,
                )

            chunks = []
            total_bytes = 0
            try:
                for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > self.max_response_size_bytes:
                        resp.close()
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        return FetchResult(
                            url=current_url,
                            success=False,
                            content=None,
                            content_type=content_type,
                            status_code=status_code,
                            error_message=(
                                f"Response size ({total_bytes} bytes) exceeded maximum "
                                f"limit of {self.max_response_size_bytes} bytes"
                            ),
                            elapsed_ms=elapsed_ms,
                            resolved_ip=last_resolved_ip,
                            redirect_count=redirect_count,
                        )
                    chunks.append(chunk)
            except Exception as exc:
                resp.close()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return FetchResult(
                    url=current_url,
                    success=False,
                    content=None,
                    content_type=content_type,
                    status_code=status_code,
                    error_message=f"Error reading response body: {type(exc).__name__}: {exc}",
                    elapsed_ms=elapsed_ms,
                    resolved_ip=last_resolved_ip,
                    redirect_count=redirect_count,
                )
            finally:
                resp.close()

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return FetchResult(
                url=current_url,
                success=True,
                content=b"".join(chunks),
                content_type=content_type,
                status_code=status_code,
                error_message=None,
                elapsed_ms=elapsed_ms,
                resolved_ip=last_resolved_ip,
                redirect_count=redirect_count,
            )
