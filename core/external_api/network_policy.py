"""
core/external_api/network_policy.py
====================================
NEMO Phase 22C -- Network Security Boundary Policy

Validates target URLs and endpoints against strict SSRF, private-network,
and metadata-endpoint protections BEFORE any network connection can be
considered.

Guarantees & Constraints:
  - API_DISCOVERY_NEVER_EXECUTES = True
  - Phase 22C DOES NOT connect to any network endpoint or execute HTTP requests.
  - DNS resolution is used exclusively to check destination IP safety.
  - Rejects: loopback, private ranges, link-local, cloud metadata, IPv4-mapped IPv6,
    userinfo, and non-HTTP(S) schemes.
  - Enforces MAX_REDIRECTS = 5 and connection_binding_required = True for Phase 22D.

DNS Rebinding Note:
  Validation time DNS resolution verifies that the domain currently resolves to a safe
  public IP. However, due to time-of-check to time-of-use (TOCTOU) DNS rebinding risks,
  Phase 22D transport MUST bind the connection socket directly to the IP resolved
  during validation (connection_binding_required = True).
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

log = logging.getLogger("orbit.external_api.network_policy")


# =============================================================================
# Invariant & Policy Constants
# =============================================================================

API_DISCOVERY_NEVER_EXECUTES: bool = True
CONNECTION_BINDING_REQUIRED: bool = True
MAX_REDIRECTS: int = 5

ALLOWED_SCHEMES: Set[str] = {"http", "https"}
STANDARD_PORTS: Set[int] = {80, 443}

# Known cloud metadata hostnames
_METADATA_HOSTNAMES: Set[str] = {
    "metadata.google.internal",
    "metadata.google",
    "metadata",
    "instance-data",
    "169.254.169.254",
}

# Special forbidden IP networks
_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
_CLOUD_METADATA_IP = ipaddress.IPv4Address("169.254.169.254")


# =============================================================================
# NetworkValidationResult
# =============================================================================

@dataclass
class NetworkValidationResult:
    """
    Result of validating a target URL against network security boundary rules.

    Fields
    ------
    allowed : bool
        True if the URL passes all security boundary validations.
    url : str
        The URL that was evaluated.
    denial_reason : Optional[str]
        Explanation if validation failed.
    validated_scheme : Optional[str]
        The verified scheme (http or https).
    warnings : List[str]
        Non-fatal warnings (e.g. HTTP instead of HTTPS, non-standard port).
    resolved_ip : Optional[str]
        First verified safe IP resolved for connection binding in Phase 22D.
    """

    allowed: bool
    url: str
    denial_reason: Optional[str] = None
    validated_scheme: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    resolved_ip: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "url": self.url,
            "denial_reason": self.denial_reason,
            "validated_scheme": self.validated_scheme,
            "warnings": list(self.warnings),
            "resolved_ip": self.resolved_ip,
        }

    def __repr__(self) -> str:
        return (
            f"<NetworkValidationResult allowed={self.allowed} "
            f"scheme={self.validated_scheme!r} "
            f"warnings={len(self.warnings)} denial={self.denial_reason!r}>"
        )


# =============================================================================
# NetworkSecurityPolicy
# =============================================================================

class NetworkSecurityPolicy:
    """
    Network security boundary policy checker.

    Validates:
      1. URL structure and allowed schemes (HTTP/HTTPS only).
      2. Absence of URL userinfo credentials (user:pass@).
      3. Valid port range and warnings for non-standard ports.
      4. Disallowance of localhost and metadata domains.
      5. IP address safety (public only; no loopback, private, link-local,
         cloud metadata, or IPv4-mapped IPv6).
      6. Redirect safety and downgrade prevention.
    """

    connection_binding_required: bool = True
    max_redirects: int = MAX_REDIRECTS

    def validate_url(
        self,
        url: str,
        resolve_dns: bool = True,
        dns_timeout: float = 3.0,
    ) -> NetworkValidationResult:
        """
        Validate a destination URL against network boundary policy.

        Parameters
        ----------
        url : str
            Target URL string to validate.
        resolve_dns : bool
            Whether to perform DNS resolution to verify destination IP safety.
        dns_timeout : float
            Timeout in seconds for DNS queries.

        Returns
        -------
        NetworkValidationResult
        """
        if not url or not isinstance(url, str):
            return NetworkValidationResult(
                allowed=False,
                url=str(url),
                denial_reason="Empty or invalid URL string.",
            )

        stripped_url = url.strip()

        # Parse URL
        try:
            parsed = urllib.parse.urlsplit(stripped_url)
        except Exception as e:
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason=f"Failed to parse URL: {e}",
            )

        warnings: List[str] = []

        # 1. Scheme validation
        scheme = (parsed.scheme or "").lower()
        if not scheme:
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason="Missing URL scheme.",
            )

        if scheme not in ALLOWED_SCHEMES:
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason=f"Disallowed scheme '{scheme}'. Only HTTP and HTTPS are permitted.",
            )

        if scheme == "http":
            warnings.append("Insecure HTTP scheme in use; HTTPS is strongly recommended.")

        # 2. Userinfo validation (user:pass@host)
        if parsed.username or parsed.password or ("@" in (parsed.netloc or "")):
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason="URL userinfo (user:pass@) is prohibited for security.",
            )

        # 3. Host validation
        host = parsed.hostname
        if not host:
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason="URL is missing a valid hostname.",
            )

        host_lower = host.lower()

        # Check prohibited hostnames
        if host_lower == "169.254.169.254" or host_lower in _METADATA_HOSTNAMES:
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason=f"Cloud metadata endpoint '{host}' is prohibited.",
            )

        if (
            host_lower == "localhost"
            or host_lower.endswith(".localhost")
            or host_lower.endswith(".local")
            or host_lower.endswith(".internal")
        ):
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason=f"Hostname '{host}' is prohibited (internal or localhost domain).",
            )

        # 4. Port validation
        try:
            port = parsed.port
        except ValueError:
            return NetworkValidationResult(
                allowed=False,
                url=stripped_url,
                denial_reason="Invalid port number (out of range 0-65535).",
            )

        if port is not None:
            if port <= 0 or port > 65535:
                return NetworkValidationResult(
                    allowed=False,
                    url=stripped_url,
                    denial_reason=f"Invalid port number: {port}",
                )
            if port not in STANDARD_PORTS:
                warnings.append(f"Non-standard port {port} specified.")

        effective_port = port or (443 if scheme == "https" else 80)

        # 5. IP / Host safety validation
        # Check if host is a raw IP literal
        clean_host = host.strip("[]")  # Handle IPv6 bracket format [::1]
        try:
            ip_obj = ipaddress.ip_address(clean_host)
            ip_err = self._check_ip_safety(ip_obj)
            if ip_err:
                return NetworkValidationResult(
                    allowed=False,
                    url=stripped_url,
                    denial_reason=ip_err,
                )
            return NetworkValidationResult(
                allowed=True,
                url=stripped_url,
                validated_scheme=scheme,
                warnings=warnings,
                resolved_ip=str(ip_obj),
            )
        except ValueError:
            # Not an IP literal; host is a domain name
            pass

        # 6. DNS resolution (for domain names)
        resolved_ip: Optional[str] = None
        if resolve_dns:
            try:
                # Save and set default socket timeout for the lookup
                orig_timeout = socket.getdefaulttimeout()
                try:
                    socket.setdefaulttimeout(dns_timeout)
                    addr_info = socket.getaddrinfo(
                        host,
                        effective_port,
                        family=socket.AF_UNSPEC,
                        type=socket.SOCK_STREAM,
                    )
                finally:
                    socket.setdefaulttimeout(orig_timeout)

                if not addr_info:
                    return NetworkValidationResult(
                        allowed=False,
                        url=stripped_url,
                        denial_reason=f"DNS resolution returned no addresses for '{host}'.",
                    )

                # Validate every resolved address
                resolved_ips: List[str] = []
                for entry in addr_info:
                    sockaddr = entry[4]
                    ip_str = sockaddr[0]
                    resolved_ips.append(ip_str)
                    ip_obj = ipaddress.ip_address(ip_str)
                    ip_err = self._check_ip_safety(ip_obj)
                    if ip_err:
                        return NetworkValidationResult(
                            allowed=False,
                            url=stripped_url,
                            denial_reason=f"DNS resolved '{host}' to unsafe address {ip_str}: {ip_err}",
                        )

                if resolved_ips:
                    resolved_ip = resolved_ips[0]

            except (socket.gaierror, socket.timeout, OSError) as e:
                log.warning("[NETWORK_POLICY] DNS resolution failed for %r: %s", host, e)
                return NetworkValidationResult(
                    allowed=False,
                    url=stripped_url,
                    denial_reason=f"DNS resolution failed for '{host}': {e}",
                )

        return NetworkValidationResult(
            allowed=True,
            url=stripped_url,
            validated_scheme=scheme,
            warnings=warnings,
            resolved_ip=resolved_ip,
        )

    def validate_redirect(
        self,
        original_url: str,
        redirect_url: str,
        resolve_dns: bool = True,
    ) -> NetworkValidationResult:
        """
        Validate an HTTP redirect from original_url to redirect_url.

        Prohibits:
          - HTTPS to HTTP downgrade.
          - Redirect to private, loopback, or metadata addresses.
          - Disallowed schemes.

        Returns
        -------
        NetworkValidationResult
        """
        if not redirect_url or not isinstance(redirect_url, str):
            return NetworkValidationResult(
                allowed=False,
                url=str(redirect_url),
                denial_reason="Empty or invalid redirect URL.",
            )

        # Resolve relative redirect against original URL
        target_url = urllib.parse.urljoin(original_url, redirect_url.strip())

        orig_parsed = urllib.parse.urlsplit(original_url)
        orig_scheme = (orig_parsed.scheme or "").lower()

        target_parsed = urllib.parse.urlsplit(target_url)
        target_scheme = (target_parsed.scheme or "").lower()

        # Reject HTTPS -> HTTP downgrade
        if orig_scheme == "https" and target_scheme == "http":
            return NetworkValidationResult(
                allowed=False,
                url=target_url,
                denial_reason="HTTPS to HTTP redirect downgrade is prohibited.",
            )

        # Full validation on target URL
        return self.validate_url(target_url, resolve_dns=resolve_dns)

    # -------------------------------------------------------------------------
    # IP Address Safety Evaluation
    # -------------------------------------------------------------------------

    def _check_ip_safety(
        self,
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    ) -> Optional[str]:
        """
        Check whether an IP address is safe for external communication.

        Returns None if safe, or a descriptive error string if prohibited.
        """
        # Check IPv4-mapped IPv6 (e.g. ::ffff:10.0.0.1)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            mapped_err = self._check_ip_safety(ip.ipv4_mapped)
            if mapped_err:
                return f"IPv4-mapped IPv6 address violates policy: {mapped_err}"

        # Cloud metadata IP (169.254.169.254)
        if ip == _CLOUD_METADATA_IP:
            return "Cloud metadata endpoint 169.254.169.254 is prohibited."

        # Loopback check (127.0.0.0/8, ::1)
        if ip.is_loopback:
            return f"Loopback address {ip} is prohibited."

        # Link-local check (169.254.0.0/16, fe80::/10) - must precede is_private
        if ip.is_link_local:
            return f"Link-local address {ip} is prohibited."

        # Private network check (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, fc00::/7)
        if ip.is_private:
            return f"Private network address {ip} is prohibited."

        # Unspecified / reserved / multicast (0.0.0.0, 224.0.0.0/4, etc.)
        if ip.is_unspecified:
            return f"Unspecified address {ip} is prohibited."
        if ip.is_reserved:
            return f"Reserved address {ip} is prohibited."
        if ip.is_multicast:
            return f"Multicast address {ip} is prohibited."

        # CGNAT check (100.64.0.0/10)
        if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
            return f"Carrier-Grade NAT address {ip} is prohibited."

        return None
