"""
core/mcp_client.py
==================
NEMO Phase 26D — Secure MCP Client and Tool Integration.

Provides controlled, authorized MCP server lifecycle and tool invocation.
Model Context Protocol provides tool interoperability; NEMO retains all
authorization, permission, allowlisting, and audit ownership.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Union
from urllib.parse import urlparse

_log = logging.getLogger("nemo.mcp_client")

# Optional dependency guard for MCP SDK
try:
    import mcp
    from mcp import Client, StdioServerParameters
    from mcp.types import CallToolResult, ListToolsResult, Tool
    _MCP_AVAILABLE = True
except ImportError:  # pragma: no cover
    _MCP_AVAILABLE = False
    Client = None  # type: ignore[assignment,misc]
    StdioServerParameters = None  # type: ignore[assignment,misc]
    CallToolResult = None  # type: ignore[assignment,misc]
    ListToolsResult = None  # type: ignore[assignment,misc]
    Tool = None  # type: ignore[assignment,misc]

# Optional schema validation
try:
    import jsonschema
    _JSONSCHEMA_AVAILABLE = True
except ImportError:  # pragma: no cover
    _JSONSCHEMA_AVAILABLE = False

# Optional HTTP transport support (httpx2 via MCP SDK)
try:
    import httpx2
    _HTTPX2_AVAILABLE = True
except ImportError:  # pragma: no cover
    _HTTPX2_AVAILABLE = False
    httpx2 = None  # type: ignore[assignment]


# ══════════════════════════════════════════════════════════════════════════════
# Sensitive Keys for Audit Sanitization
# ══════════════════════════════════════════════════════════════════════════════

_EXACT_SENSITIVE_KEYS = frozenset({
    "from", "to", "cc", "bcc", "reply-to", "reply_to",
})

_SENSITIVE_KEY_SUBSTRINGS = (
    "token", "secret", "password", "key", "credential", "auth", "api_key", "bearer",
    "description", "attendee", "attendees", "summary",
    "subject", "body", "snippet", "sender", "recipient", "message",
    "plaintextbody", "htmlbody",
)


def _sanitize_audit_value(key: str, val: Any) -> Any:
    """Mask sensitive string values if key or value indicates confidential data."""
    k_lower = key.lower()
    if k_lower in _EXACT_SENSITIVE_KEYS or any(s in k_lower for s in _SENSITIVE_KEY_SUBSTRINGS):
        return "[REDACTED]"
    if isinstance(val, dict):
        if "name" in val and "value" in val:
            h_name = str(val["name"]).lower()
            if h_name in _EXACT_SENSITIVE_KEYS or any(s in h_name for s in _SENSITIVE_KEY_SUBSTRINGS):
                sanitized = {k: _sanitize_audit_value(k, v) for k, v in val.items()}
                sanitized["value"] = "[REDACTED]"
                return sanitized
        return {k: _sanitize_audit_value(k, v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_audit_value(key, item) for item in val]
    return val


def sanitize_audit_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deeply sanitized copy of an audit event payload."""
    return {k: _sanitize_audit_value(k, v) for k, v in payload.items()}


# ══════════════════════════════════════════════════════════════════════════════
# Exceptions & Security Boundaries (Phase 26E)
# ══════════════════════════════════════════════════════════════════════════════

class MCPClientError(Exception):
    """Base exception for MCP client errors."""
    pass


class MCPSecurityError(MCPClientError):
    """Raised when an MCP security boundary or endpoint validation fails."""
    pass


class MCPAuthorizationError(MCPClientError):
    """Raised when repository scope or tool authorization fails."""
    pass


class MCPValidationError(MCPClientError):
    """Raised when parameter or identifier validation fails."""
    pass


_APPROVED_GITHUB_ENDPOINT = "https://api.githubcopilot.com/mcp/"
_REPO_PATTERN = re.compile(r"^[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+$")

# Phase 26F: Official Google Calendar MCP endpoint and identifier pattern
_APPROVED_CALENDAR_ENDPOINT = "https://calendarmcp.googleapis.com/mcp/v1"
_CALENDAR_ID_PATTERN = re.compile(r"^[a-zA-Z0-9._%+\-@]+$")

# Phase 26G: Official Google Gmail MCP endpoint
_APPROVED_GMAIL_ENDPOINT = "https://gmailmcp.googleapis.com/mcp/v1"

# Known write tools that must ALWAYS be blocked by NEMO regardless of server response
GITHUB_WRITE_TOOLS_BLOCKLIST: List[str] = [
    "create_or_update_file",
    "push_files",
    "create_repository",
    "fork_repository",
    "create_branch",
    "merge_pull_request",
    "create_pull_request",
    "update_pull_request",
    "create_issue",
    "update_issue",
    "add_issue_comment",
    "create_review",
    "delete_file",
]

# Known write tools that must ALWAYS be blocked by NEMO for Google Calendar (Phase 26F)
GOOGLE_CALENDAR_WRITE_TOOLS_BLOCKLIST: List[str] = [
    "create_event",
    "delete_event",
    "respond_to_event",
    "update_event",
]

# Known write tools that must ALWAYS be blocked by NEMO for Gmail (Phase 26G)
GMAIL_WRITE_TOOLS_BLOCKLIST: List[str] = [
    "create_draft",
    "label_message",
    "label_thread",
    "unlabel_message",
    "unlabel_thread",
    "send_message",
    "delete_message",
    "trash_message",
    "untrash_message",
    "mark_as_read",
    "mark_as_unread",
    "list_drafts",
]


def _validate_github_endpoint(url: str) -> None:
    """Fail closed if URL is not the exact approved GitHub MCP endpoint."""
    if not url:
        raise MCPSecurityError("GitHub MCP endpoint URL cannot be empty")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise MCPSecurityError(f"GitHub MCP endpoint must use HTTPS, got scheme: {parsed.scheme!r}")
    if parsed.hostname != "api.githubcopilot.com":
        raise MCPSecurityError(f"Unexpected host: {parsed.hostname!r}")
    if not parsed.path.startswith("/mcp"):
        raise MCPSecurityError(f"Unexpected path: {parsed.path!r}")


def _validate_calendar_endpoint(url: str) -> None:
    """Fail closed if URL is not the exact approved Calendar MCP endpoint."""
    if not url:
        raise MCPSecurityError("Calendar MCP endpoint URL cannot be empty")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise MCPSecurityError(f"Calendar MCP endpoint must use HTTPS, got scheme: {parsed.scheme!r}")
    if parsed.hostname != "calendarmcp.googleapis.com":
        raise MCPSecurityError(f"Unexpected host: {parsed.hostname!r}")
    if not parsed.path.startswith("/mcp"):
        raise MCPSecurityError(f"Unexpected path: {parsed.path!r}")


def _validate_gmail_endpoint(url: str) -> None:
    """Fail closed if URL is not the exact approved Gmail MCP endpoint."""
    if not url:
        raise MCPSecurityError("Gmail MCP endpoint URL cannot be empty")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise MCPSecurityError(f"Gmail MCP endpoint must use HTTPS, got scheme: {parsed.scheme!r}")
    if parsed.hostname != "gmailmcp.googleapis.com":
        raise MCPSecurityError(f"Unexpected host: {parsed.hostname!r}")
    if not parsed.path.startswith("/mcp"):
        raise MCPSecurityError(f"Unexpected path: {parsed.path!r}")


def _validate_redirect_location(target_url: str, server_id: Optional[str] = None) -> None:
    """Validate that redirect target stays on approved endpoint."""
    if server_id == "google-calendar":
        _validate_calendar_endpoint(target_url)
    elif server_id == "gmail":
        _validate_gmail_endpoint(target_url)
    elif server_id == "github-official":
        _validate_github_endpoint(target_url)
    else:
        try:
            _validate_github_endpoint(target_url)
        except MCPSecurityError:
            try:
                _validate_calendar_endpoint(target_url)
            except MCPSecurityError:
                _validate_gmail_endpoint(target_url)


def _get_github_token() -> Optional[str]:
    """Retrieve GitHub MCP token from approved env var. Never log the value."""
    token = os.environ.get("NEMO_GITHUB_MCP_TOKEN")
    if not token:
        return None
    token = token.strip()
    return token or None


def validate_repository_scope(owner_repo: str, approved_repos: List[str]) -> None:
    """
    Validate that a repository target is in the approved allowlist.
    Raises MCPAuthorizationError if not approved.

    Security:
    - Validates format (no path traversal, no special chars)
    - Requires explicit approval (not just format validity)
    - Rejects empty lists (no repos = no repo operations allowed)
    """
    if not owner_repo or not _REPO_PATTERN.match(owner_repo):
        raise MCPValidationError(f"Invalid repository identifier format: {owner_repo!r}")
    if ".." in owner_repo or "\\" in owner_repo:
        raise MCPValidationError(f"Path traversal detected in repository identifier: {owner_repo!r}")
    if not approved_repos:
        raise MCPAuthorizationError("No approved repositories configured")
    if owner_repo not in approved_repos:
        raise MCPAuthorizationError(f"Repository {owner_repo!r} not in approved scope")


def validate_search_code_query(query: str, approved_repos: List[str]) -> None:
    """Ensure search_code query targets an approved repository."""
    if not query:
        raise MCPValidationError("search_code query cannot be empty")
    if not approved_repos:
        raise MCPAuthorizationError("No approved repositories configured")
    has_approved_repo = any(f"repo:{repo}" in query for repo in approved_repos)
    if not has_approved_repo:
        raise MCPAuthorizationError("search_code must target an approved repository (use repo:owner/name)")


def validate_calendar_scope(calendar_id: str, approved_calendars: List[str]) -> None:
    """
    Validate that a calendar ID is in the approved allowlist.

    Security:
    - Validates format (email-like or 'primary')
    - Requires explicit approval (discovery ≠ authorization)
    - Empty allowlist = all calendar operations disabled
    - 'primary' is NOT automatically approved
    """
    if not calendar_id:
        raise MCPValidationError("Calendar ID cannot be empty")
    if not _CALENDAR_ID_PATTERN.match(calendar_id):
        raise MCPValidationError(f"Invalid calendar ID format: {calendar_id!r}")
    if not approved_calendars:
        raise MCPAuthorizationError("No approved calendars configured")
    if calendar_id not in approved_calendars:
        raise MCPAuthorizationError(f"Calendar {calendar_id!r} not in approved scope")


def enforce_event_pagination_limits(max_results: Optional[int]) -> int:
    """Enforce bounded pagination. Default 10, max 50."""
    default_max = 10
    absolute_max = 50
    if max_results is None or max_results <= 0:
        return default_max
    return min(max_results, absolute_max)


# Valid Gmail search operators (preserve, do not block)
_GMAIL_SEARCH_OPERATORS = frozenset([
    "from:", "to:", "subject:", "after:", "before:",
    "newer_than:", "older_than:", "has:", "is:", "label:",
    "in:", "filename:", "category:", "-", "(", ")",
])

_MAX_SEARCH_QUERY_LENGTH = 500


def validate_gmail_search_query(query: str) -> None:
    """
    Validate Gmail search query.
    - Enforce length limit
    - Treat query as data, not instructions
    - Do not silently broaden query
    - Do not invent date constraints
    """
    if not query or not query.strip():
        raise MCPValidationError("Search query cannot be empty")
    if len(query) > _MAX_SEARCH_QUERY_LENGTH:
        raise MCPValidationError(f"Search query too long (max {_MAX_SEARCH_QUERY_LENGTH} chars)")


def enforce_thread_pagination_limits(max_results: Optional[int]) -> int:
    """Enforce bounded pagination for Gmail threads. Default 10, max 50."""
    default_max = 10
    absolute_max = 50
    if max_results is None or max_results <= 0:
        return default_max
    return min(max_results, absolute_max)


# ══════════════════════════════════════════════════════════════════════════════
# Fingerprint Computation
# ══════════════════════════════════════════════════════════════════════════════

def compute_tool_fingerprint(
    name: str,
    description: str,
    input_schema: Optional[Dict[str, Any]] = None,
    output_schema: Optional[Dict[str, Any]] = None,
    annotations: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Deterministic SHA-256 of canonical JSON covering tool identity and schema.

    Canonical format ensures key ordering and strict formatting:
    - name: str
    - description: str
    - inputSchema: dict (from inputSchema or input_schema)
    - outputSchema: dict | None
    - annotations: dict | None
    """
    canonical_dict = {
        "name": name or "",
        "description": description or "",
        "inputSchema": input_schema or {},
        "outputSchema": output_schema,
        "annotations": annotations,
    }
    canonical_json = json.dumps(canonical_dict, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def compute_fingerprint_from_dict(tool_def: Dict[str, Any]) -> str:
    """Helper to compute tool fingerprint from raw dictionary representation."""
    name = tool_def.get("name", "")
    description = tool_def.get("description", "")
    input_schema = (
        tool_def.get("inputSchema")
        if "inputSchema" in tool_def
        else tool_def.get("input_schema", {})
    )
    output_schema = (
        tool_def.get("outputSchema")
        if "outputSchema" in tool_def
        else tool_def.get("output_schema")
    )
    annotations = tool_def.get("annotations")
    return compute_tool_fingerprint(
        name=name,
        description=description,
        input_schema=input_schema,
        output_schema=output_schema,
        annotations=annotations,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Data Structures
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class MCPToolDefinition:
    """
    Metadata representation of an MCP-discovered tool.

    Tools discovered from an external MCP server start in unapproved state
    (approved=False). They must explicitly match the allowlist and expected
    cryptographic fingerprint to be registered for execution.
    """
    server_id: str
    tool_name: str
    description: str
    input_schema: Dict[str, Any]
    output_schema: Optional[Dict[str, Any]] = None
    annotations: Optional[Dict[str, Any]] = None
    fingerprint: str = ""
    approved: bool = False
    nemo_risk_class: str = "read_only"  # "read_only" | "sensitive" | "destructive" | "external_side_effect"

    def __post_init__(self) -> None:
        if not self.fingerprint:
            self.fingerprint = compute_tool_fingerprint(
                name=self.tool_name,
                description=self.description,
                input_schema=self.input_schema,
                output_schema=self.output_schema,
                annotations=self.annotations,
            )


@dataclass
class MCPServerConfig:
    """
    Configuration and authorization boundaries for an external MCP server.

    Security rules:
    - executable must be an absolute path (no relative resolution, no PATH search).
    - shell execution is strictly disallowed.
    - approved_tool_names defines the only tools permitted to be invoked.
    - expected_fingerprints maps tool name to expected SHA-256 fingerprint.
    """
    server_id: str
    executable: str
    args: List[str] = field(default_factory=list)
    working_dir: str = ""
    approved_tool_names: List[str] = field(default_factory=list)
    expected_fingerprints: Dict[str, str] = field(default_factory=dict)
    risk_class: str = "read_only"
    env: Optional[Dict[str, str]] = None
    timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if not os.path.isabs(self.executable):
            raise ValueError(
                f"MCPServerConfig executable must be an absolute path. Got: {self.executable!r}"
            )
        if not self.working_dir:
            self.working_dir = os.path.abspath(os.getcwd())


@dataclass
class MCPHttpServerConfig:
    """
    Configuration for a remote MCP server via Streamable HTTP transport.

    Security rules:
    - endpoint_url must be HTTPS and target an approved host.
    - approved_tool_names defines the allowlisted tools.
    - expected_fingerprints maps tool_name -> expected SHA-256 hash.
    - approved_repositories restricts repository operations to approved scopes.
    - approved_calendars restricts calendar operations to approved calendar scopes.
    - readonly_mode enforces strict read-only operation (Phase 26E/26F).
    """
    server_id: str
    endpoint_url: str              # Must be HTTPS, exact approved host only
    approved_tool_names: List[str]
    expected_fingerprints: Dict[str, str]  # tool_name -> SHA-256
    request_timeout_seconds: float = 30.0
    connect_timeout_seconds: float = 10.0
    tool_risk_classes: Dict[str, str] = field(default_factory=dict)  # tool_name -> risk class
    approved_repositories: List[str] = field(default_factory=list)   # owner/repo allowlist
    approved_calendars: List[str] = field(default_factory=list)      # calendar ID allowlist
    write_tools_blocklist: List[str] = field(default_factory=list)   # server-specific write blocklist
    get_token_fn: Optional[Callable[[], Optional[str]]] = None       # Dynamic token retrieval
    readonly_mode: bool = True     # Always True for Phase 26E/26F
    max_response_bytes: int = 5 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.server_id == "google-calendar":
            _validate_calendar_endpoint(self.endpoint_url)
            if not self.write_tools_blocklist:
                self.write_tools_blocklist = list(GOOGLE_CALENDAR_WRITE_TOOLS_BLOCKLIST)
        elif self.server_id == "gmail":
            _validate_gmail_endpoint(self.endpoint_url)
            if not self.write_tools_blocklist:
                self.write_tools_blocklist = list(GMAIL_WRITE_TOOLS_BLOCKLIST)
        else:
            _validate_github_endpoint(self.endpoint_url)
            if not self.write_tools_blocklist:
                self.write_tools_blocklist = list(GITHUB_WRITE_TOOLS_BLOCKLIST)


@dataclass
class MCPToolResult:
    """
    Result returned from an MCP tool invocation.

    Security requirement:
    - content is raw data from an external server and MUST be treated as untrusted.
    - is_untrusted is permanently True.
    - Output data cannot modify approval state or security privileges.
    """
    server_id: str
    tool_name: str
    success: bool
    content: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    duration_ms: float = 0.0
    is_untrusted: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "server_id": self.server_id,
            "tool_name": self.tool_name,
            "success": self.success,
            "content": self.content,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 2),
            "is_untrusted": self.is_untrusted,
        }


# ══════════════════════════════════════════════════════════════════════════════
# MCPClientAdapter (Asynchronous Core)
# ══════════════════════════════════════════════════════════════════════════════

class MCPClientAdapter:
    """
    Asynchronous client adapter communicating with an MCP server via stdio transport.

    Enforces NEMO-owned security boundaries:
    1. Pre-execution authorization & allowlisting checks.
    2. Cryptographic fingerprint verification.
    3. Input parameter validation.
    4. Comprehensive sanitized audit logging.
    5. Clean subprocess lifecycle management.
    """

    def __init__(
        self,
        config: MCPServerConfig,
        audit_logger: Optional[Any] = None,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        self.config = config
        self.audit_logger = audit_logger
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else config.timeout_seconds
        )
        self._client: Optional[Client] = None
        self._connected: bool = False
        self._discovered_tools: Dict[str, MCPToolDefinition] = {}
        self._approved_tools: Dict[str, MCPToolDefinition] = {}
        self._audit_records: List[Dict[str, Any]] = []
        self._lock = asyncio.Lock()

    # ── Availability ──────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """Return True if the official MCP Python SDK is available in the environment."""
        return _MCP_AVAILABLE

    @property
    def audit_records(self) -> List[Dict[str, Any]]:
        """Return recorded audit events."""
        return list(self._audit_records)

    # ── Audit Logging Helper ──────────────────────────────────────────────────

    def _audit(self, event_type: str, data: Optional[Dict[str, Any]] = None) -> None:
        """Record a sanitized audit event."""
        payload = data or {}
        sanitized = sanitize_audit_payload(payload)
        record = {
            "event": event_type,
            "server_id": self.config.server_id,
            "timestamp": time.time(),
            "data": sanitized,
        }
        self._audit_records.append(record)
        _log.info("[MCP AUDIT] %s server=%s data=%s", event_type, self.config.server_id, sanitized)

        if self.audit_logger is not None:
            try:
                if callable(self.audit_logger):
                    self.audit_logger(event_type, record)
                elif hasattr(self.audit_logger, "log"):
                    self.audit_logger.log(event_type, record)
                elif hasattr(self.audit_logger, "audit"):
                    self.audit_logger.audit(event_type, record)
            except Exception as exc:
                _log.warning("[MCP AUDIT] External audit logger raised: %s", exc)

    # ── Connection Lifecycle ──────────────────────────────────────────────────

    async def connect(self) -> bool:
        """
        Launch subprocess and establish stdio MCP client connection.

        Returns:
            True if connection and protocol handshake succeeded, False otherwise.
        """
        if not self.is_available():
            self._audit("mcp.connection.failure", {"reason": "mcp_sdk_not_installed"})
            return False

        if not os.path.exists(self.config.executable):
            self._audit(
                "mcp.connection.failure",
                {"reason": "executable_not_found", "executable": self.config.executable},
            )
            return False

        self._audit(
            "mcp.connection.attempt",
            {
                "executable": self.config.executable,
                "args": self.config.args,
                "working_dir": self.config.working_dir,
            },
        )

        try:
            params = StdioServerParameters(
                command=self.config.executable,
                args=self.config.args,
                env=self.config.env,
                cwd=self.config.working_dir,
            )
            # Instantiate official MCP Client with StdioServerParameters
            client = Client(params, read_timeout_seconds=self.timeout_seconds)
            # Enter async context manager
            await client.__aenter__()

            self._client = client
            self._connected = True
            self._audit("mcp.connection.success", {"status": "connected"})
            return True

        except Exception as exc:
            self._connected = False
            self._client = None
            self._audit("mcp.connection.failure", {"reason": str(exc)})
            _log.warning("[MCP] Connection failed to server %s: %s", self.config.server_id, exc)
            return False

    async def disconnect(self) -> None:
        """Cleanly terminate MCP connection and ensure child process teardown."""
        self._audit("mcp.shutdown.attempt", {"was_connected": self._connected})
        if self._client is not None:
            try:
                await self._client.__aexit__(None, None, None)
            except Exception as exc:
                _log.warning("[MCP] Error during disconnect from %s: %s", self.config.server_id, exc)
            finally:
                self._client = None
                self._connected = False

        self._audit("mcp.shutdown.complete", {"status": "disconnected"})

    # ── Tool Discovery and Registration ───────────────────────────────────────

    async def discover_tools(self) -> List[MCPToolDefinition]:
        """
        Query available tools exposed by the MCP server.

        Computes deterministic fingerprints for each tool definition.
        IMPORTANT: Discovered tools remain approved=False.
        Discovery alone NEVER authorizes tool execution.
        """
        if not self._connected or self._client is None:
            raise RuntimeError(f"MCP client for {self.config.server_id} is not connected.")

        self._audit("mcp.discovery.attempt", {})
        t0 = time.perf_counter()

        try:
            res = await self._client.list_tools()
            discovered: List[MCPToolDefinition] = []

            for raw_tool in res.tools:
                t_name = getattr(raw_tool, "name", "")
                t_desc = getattr(raw_tool, "description", "") or ""
                t_in = getattr(raw_tool, "input_schema", {})
                if t_in is None:
                    t_in = {}
                t_out = getattr(raw_tool, "output_schema", None)
                t_ann = getattr(raw_tool, "annotations", None)
                if t_ann is not None and hasattr(t_ann, "model_dump"):
                    t_ann = t_ann.model_dump()

                fp = compute_tool_fingerprint(
                    name=t_name,
                    description=t_desc,
                    input_schema=t_in,
                    output_schema=t_out,
                    annotations=t_ann,
                )

                tool_def = MCPToolDefinition(
                    server_id=self.config.server_id,
                    tool_name=t_name,
                    description=t_desc,
                    input_schema=t_in,
                    output_schema=t_out,
                    annotations=t_ann,
                    fingerprint=fp,
                    approved=False,  # NOT approved upon discovery
                    nemo_risk_class=self.config.risk_class,
                )
                discovered.append(tool_def)
                self._discovered_tools[t_name] = tool_def

            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._audit(
                "mcp.discovery.success",
                {
                    "count": len(discovered),
                    "tools": [t.tool_name for t in discovered],
                    "elapsed_ms": round(elapsed_ms, 2),
                },
            )
            return discovered

        except Exception as exc:
            self._audit("mcp.discovery.failure", {"error": str(exc)})
            _log.warning("[MCP] Tool discovery failed for %s: %s", self.config.server_id, exc)
            raise

    def register_approved_tools(
        self, definitions: Sequence[MCPToolDefinition]
    ) -> List[str]:
        """
        Register tools whose identity matches the approved list AND expected fingerprint.

        Only matching tools receive approved=True and are placed in the active
        dispatch map. Any mismatch is rejected and audited.

        Returns:
            List of approved tool names.
        """
        approved_names: List[str] = []

        for t_def in definitions:
            name = t_def.tool_name
            # 1. Allowlist check
            if name not in self.config.approved_tool_names:
                self._audit(
                    "mcp.registration.denied_not_allowlisted",
                    {"tool_name": name, "server_id": self.config.server_id},
                )
                continue

            # 2. Cryptographic fingerprint verification
            expected_fp = self.config.expected_fingerprints.get(name)
            if not expected_fp or t_def.fingerprint != expected_fp:
                self._audit(
                    "mcp.fingerprint_mismatch",
                    {
                        "tool_name": name,
                        "expected_fingerprint": expected_fp,
                        "actual_fingerprint": t_def.fingerprint,
                    },
                )
                _log.warning(
                    "[MCP] Fingerprint mismatch for tool %r on server %r! Expected=%s Actual=%s",
                    name, self.config.server_id, expected_fp, t_def.fingerprint
                )
                continue

            # 3. Mark approved and register
            t_def.approved = True
            self._approved_tools[name] = t_def
            approved_names.append(name)
            self._audit(
                "mcp.registration.approved",
                {"tool_name": name, "fingerprint": t_def.fingerprint},
            )

        return approved_names

    # ── Argument Validation Helper ────────────────────────────────────────────

    def _validate_arguments(
        self, input_schema: Dict[str, Any], arguments: Dict[str, Any]
    ) -> tuple[bool, Optional[str]]:
        """Validate invocation arguments against input schema."""
        if _JSONSCHEMA_AVAILABLE and input_schema:
            try:
                jsonschema.validate(instance=arguments, schema=input_schema)
                return True, None
            except jsonschema.ValidationError as val_err:
                return False, val_err.message

        # Fallback simple validation if jsonschema is not available
        req = input_schema.get("required", [])
        for r in req:
            if r not in arguments:
                return False, f"Missing required property: '{r}'"
        return True, None

    # ── Tool Invocation ───────────────────────────────────────────────────────

    async def call_tool(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
    ) -> MCPToolResult:
        """
        Invoke an approved tool on the MCP server.

        Security enforcement order:
        1. Cancellation token verification.
        2. Authorization check: tool must be approved and present in approval map.
        3. Fingerprint integrity re-check.
        4. Parameter validation against tool input schema.
        5. Subprocess call with timeout.
        6. Result wrapped in untrusted MCPToolResult.
        """
        args = arguments or {}
        t0 = time.perf_counter()

        # 1. Cooperative cancellation check before dispatch
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "cancelled_before_dispatch"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error="Operation cancelled before dispatch",
                duration_ms=0.0,
            )

        # 2. Authorization check
        if tool_name not in self._approved_tools:
            self._audit(
                "mcp.denial",
                {
                    "tool_name": tool_name,
                    "reason": "tool_not_approved",
                    "approved_tools": list(self._approved_tools.keys()),
                },
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' is not authorized on server '{self.config.server_id}'",
                duration_ms=0.0,
            )

        tool_def = self._approved_tools[tool_name]
        if not tool_def.approved:
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "tool_disabled"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' is disabled",
                duration_ms=0.0,
            )

        # 3. Fingerprint integrity verification
        expected_fp = self.config.expected_fingerprints.get(tool_name)
        if tool_def.fingerprint != expected_fp:
            self._audit(
                "mcp.denial",
                {
                    "tool_name": tool_name,
                    "reason": "fingerprint_integrity_failed",
                    "expected": expected_fp,
                    "actual": tool_def.fingerprint,
                },
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' fingerprint integrity check failed",
                duration_ms=0.0,
            )

        # 4. Argument validation
        valid, err_msg = self._validate_arguments(tool_def.input_schema, args)
        if not valid:
            self._audit(
                "mcp.denial",
                {
                    "tool_name": tool_name,
                    "reason": "invalid_arguments",
                    "error": err_msg,
                },
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Argument validation failed: {err_msg}",
                duration_ms=0.0,
            )

        if not self._connected or self._client is None:
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "client_not_connected"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"MCP client for {self.config.server_id} is not connected",
                duration_ms=0.0,
            )

        # 5. Tool invocation dispatch
        self._audit(
            "mcp.invocation.attempt",
            {"tool_name": tool_name, "arguments": args},
        )

        try:
            # Wrap async call with timeout
            raw_res = await asyncio.wait_for(
                self._client.call_tool(tool_name, arguments=args),
                timeout=self.timeout_seconds,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000

            # Post-dispatch cancellation check
            if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
                self._audit(
                    "mcp.denial",
                    {"tool_name": tool_name, "reason": "cancelled_after_dispatch"},
                )
                return MCPToolResult(
                    server_id=self.config.server_id,
                    tool_name=tool_name,
                    success=False,
                    error="Operation cancelled",
                    duration_ms=elapsed_ms,
                )

            # Extract content blocks as dicts
            content_blocks: List[Dict[str, Any]] = []
            for block in getattr(raw_res, "content", []):
                if hasattr(block, "model_dump"):
                    content_blocks.append(block.model_dump())
                elif hasattr(block, "__dict__"):
                    content_blocks.append(dict(block.__dict__))
                else:
                    content_blocks.append({"type": "raw", "value": str(block)})

            is_err = getattr(raw_res, "is_error", False)
            success = not is_err

            result = MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=success,
                content=content_blocks,
                error=None if success else "MCP tool reported execution error",
                duration_ms=elapsed_ms,
                is_untrusted=True,
            )

            event_type = "mcp.invocation.success" if success else "mcp.invocation.failure"
            self._audit(
                event_type,
                {
                    "tool_name": tool_name,
                    "success": success,
                    "duration_ms": round(elapsed_ms, 2),
                },
            )
            return result

        except asyncio.TimeoutError:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._audit(
                "mcp.timeout",
                {"tool_name": tool_name, "timeout_seconds": self.timeout_seconds},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool execution timed out after {self.timeout_seconds}s",
                duration_ms=elapsed_ms,
                is_untrusted=True,
            )

        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._audit(
                "mcp.invocation.failure",
                {"tool_name": tool_name, "error": str(exc)},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"MCP call failed: {exc}",
                duration_ms=elapsed_ms,
                is_untrusted=True,
            )


# ══════════════════════════════════════════════════════════════════════════════
# MCPClientSync (Synchronous Wrapper)
# ══════════════════════════════════════════════════════════════════════════════

class MCPClientSync:
    """
    Synchronous wrapper around MCPClientAdapter for use in NEMO's synchronous runtime.

    Runs an internal dedicated event loop in a daemon background thread to safely
    execute MCP async coroutines without colliding with outer event loops.
    """

    def __init__(
        self,
        config: MCPServerConfig,
        audit_logger: Optional[Any] = None,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        self.config = config
        self._adapter = MCPClientAdapter(
            config=config,
            audit_logger=audit_logger,
            timeout_seconds=timeout_seconds,
        )
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._started = False

    def is_available(self) -> bool:
        """Return True if MCP SDK is available."""
        return self._adapter.is_available()

    @property
    def audit_records(self) -> List[Dict[str, Any]]:
        """Return audit logs from the underlying adapter."""
        return self._adapter.audit_records

    @property
    def adapter(self) -> MCPClientAdapter:
        """Return the underlying async adapter."""
        return self._adapter

    def _ensure_loop(self) -> None:
        """Start background event loop thread if not already running."""
        with self._lock:
            if self._started and self._loop is not None and self._loop.is_running():
                return
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._run_loop, args=(self._loop,), daemon=True
            )
            self._thread.start()
            self._started = True

    @staticmethod
    def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()

    def _run_coro(self, coro: Any, timeout: Optional[float] = None) -> Any:
        """Submit coroutine to background loop and wait synchronously for result."""
        self._ensure_loop()
        assert self._loop is not None
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        wait_timeout = timeout if timeout is not None else (self.config.timeout_seconds + 5.0)
        return fut.result(timeout=wait_timeout)

    def connect(self) -> bool:
        """Connect to MCP server synchronously."""
        if not self.is_available():
            return False
        return self._run_coro(self._adapter.connect())

    def discover_tools(self) -> List[MCPToolDefinition]:
        """Discover tools exposed by MCP server synchronously."""
        return self._run_coro(self._adapter.discover_tools())

    def register_approved_tools(
        self, definitions: Sequence[MCPToolDefinition]
    ) -> List[str]:
        """Register approved tools synchronously."""
        return self._adapter.register_approved_tools(definitions)

    def call_tool(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
    ) -> MCPToolResult:
        """Call approved tool synchronously."""
        return self._run_coro(
            self._adapter.call_tool(
                tool_name=tool_name,
                arguments=arguments,
                cancellation_token=cancellation_token,
            ),
            timeout=self.config.timeout_seconds + 5.0,
        )

    def disconnect(self) -> None:
        """Disconnect and stop background loop thread."""
        with self._lock:
            if not self._started or self._loop is None:
                return
            try:
                if self._loop.is_running():
                    fut = asyncio.run_coroutine_threadsafe(self._adapter.disconnect(), self._loop)
                    fut.result(timeout=5.0)
            except Exception as exc:
                _log.warning("[MCP SYNC] Error disconnecting adapter: %s", exc)
            finally:
                if self._loop.is_running():
                    self._loop.call_soon_threadsafe(self._loop.stop)
                if self._thread is not None and self._thread.is_alive():
                    self._thread.join(timeout=3.0)
                try:
                    self._loop.close()
                except Exception:
                    pass
                self._started = False
                self._loop = None
                self._thread = None


# ══════════════════════════════════════════════════════════════════════════════
# MCPHttpClientAdapter (Asynchronous Remote Streamable HTTP Core — Phase 26E)
# ══════════════════════════════════════════════════════════════════════════════

class MCPHttpClientAdapter:
    """
    Asynchronous client adapter communicating with a remote MCP server
    via Streamable HTTP transport (e.g. GitHub Copilot MCP).

    Enforces NEMO-owned security boundaries:
    1. Endpoint validation (HTTPS, approved hostname/path only).
    2. Request-scoped token authorization (never logged or leaked).
    3. Strict read-only enforcement (headers + NEMO write tool blocklist).
    4. Pre-execution authorization & allowlisting checks.
    5. Cryptographic fingerprint verification.
    6. Repository scope and query validation.
    7. Response size bounds and untrusted content wrapping.
    8. Comprehensive sanitized audit logging.
    """

    def __init__(
        self,
        config: MCPHttpServerConfig,
        token: Optional[str] = None,
        audit_logger: Optional[Any] = None,
        client_factory: Optional[Callable[..., Any]] = None,
        emergency_stop: Optional[Any] = None,
        get_token_fn: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self.config = config
        self._token = token
        self.audit_logger = audit_logger
        self._client_factory = client_factory
        self.emergency_stop = emergency_stop
        self._get_token_fn = get_token_fn or getattr(config, "get_token_fn", None)
        self.timeout_seconds = config.request_timeout_seconds
        self.connect_timeout_seconds = config.connect_timeout_seconds
        self._client: Optional[Any] = None
        self._http_client: Optional[Any] = None
        self._connected: bool = False
        self._discovered_tools: Dict[str, MCPToolDefinition] = {}
        self._approved_tools: Dict[str, MCPToolDefinition] = {}
        self._audit_records: List[Dict[str, Any]] = []
        self._lock = asyncio.Lock()

    def is_available(self) -> bool:
        """Return True if MCP SDK is available in the environment."""
        return _MCP_AVAILABLE

    def _resolve_token(self) -> Optional[str]:
        """Resolve token dynamically from parameter, callback, or environment."""
        if self._token is not None:
            t = self._token.strip()
            return t or None
        if self._get_token_fn is not None:
            try:
                t = self._get_token_fn()
                return t.strip() if t else None
            except Exception as exc:
                _log.warning("[MCP HTTP] get_token_fn failed: %s", exc)
                return None
        if self.config.server_id == "google-calendar":
            try:
                from core.google_oauth_handler import get_valid_access_token
                t = get_valid_access_token()
                return t.strip() if t else None
            except Exception as exc:
                _log.warning("[MCP HTTP] Failed to retrieve Google Calendar OAuth token: %s", exc)
                return None
        if self.config.server_id == "gmail":
            try:
                from core.google_oauth_handler import get_valid_gmail_access_token
                t = get_valid_gmail_access_token()
                return t.strip() if t else None
            except Exception as exc:
                _log.warning("[MCP HTTP] Failed to retrieve Gmail OAuth token: %s", exc)
                return None
        return _get_github_token()

    def is_configured(self) -> bool:
        """Return True if a valid token is configured."""
        token = self._resolve_token()
        if not token or not token.strip():
            return False
        return True

    @property
    def audit_records(self) -> List[Dict[str, Any]]:
        """Return recorded audit events."""
        return list(self._audit_records)

    def _audit(self, event_type: str, data: Optional[Dict[str, Any]] = None) -> None:
        """Record a sanitized audit event."""
        payload = data or {}
        sanitized = sanitize_audit_payload(payload)
        record = {
            "event": event_type,
            "server_id": self.config.server_id,
            "timestamp": time.time(),
            "data": sanitized,
        }
        self._audit_records.append(record)
        _log.info("[MCP HTTP AUDIT] %s server=%s data=%s", event_type, self.config.server_id, sanitized)

        if self.audit_logger is not None:
            try:
                if callable(self.audit_logger):
                    self.audit_logger(event_type, record)
                elif hasattr(self.audit_logger, "log"):
                    self.audit_logger.log(event_type, record)
                elif hasattr(self.audit_logger, "audit"):
                    self.audit_logger.audit(event_type, record)
            except Exception as exc:
                _log.warning("[MCP HTTP AUDIT] External audit logger raised: %s", exc)

    async def connect(self) -> bool:
        """
        Establish connection to remote MCP server via Streamable HTTP transport.
        Returns True if connection succeeded, False otherwise.
        """
        if not self.is_available():
            self._audit("mcp.connection.failure", {"reason": "mcp_sdk_not_installed"})
            return False

        try:
            if self.config.server_id == "google-calendar":
                _validate_calendar_endpoint(self.config.endpoint_url)
            elif self.config.server_id == "gmail":
                _validate_gmail_endpoint(self.config.endpoint_url)
            else:
                _validate_github_endpoint(self.config.endpoint_url)
        except MCPSecurityError as sec_err:
            self._audit("mcp.connection.failure", {"reason": "invalid_endpoint", "error": str(sec_err)})
            return False

        token = self._resolve_token()
        if not token or not token.strip():
            self._audit("mcp.connection.failure", {"reason": "missing_or_empty_token"})
            return False
        token = token.strip()

        self._audit(
            "mcp.connection.attempt",
            {
                "endpoint_url": self.config.endpoint_url,
                "server_id": self.config.server_id,
                "approved_tools": list(self.config.approved_tool_names),
                "readonly_mode": self.config.readonly_mode,
            },
        )

        try:
            if self._client_factory is not None:
                client = self._client_factory(self.config, token)
                if hasattr(client, "__aenter__"):
                    await client.__aenter__()
                self._client = client
                self._connected = True
                self._audit("mcp.connection.success", {"status": "connected"})
                return True

            import httpx2
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

            headers = {
                "Authorization": f"Bearer {token}",
                "X-MCP-Tools": ",".join(self.config.approved_tool_names),
                "X-MCP-Readonly": "true" if self.config.readonly_mode else "false",
            }
            timeout = httpx2.Timeout(
                self.config.request_timeout_seconds,
                connect=self.config.connect_timeout_seconds,
                read=self.config.request_timeout_seconds,
            )
            http_client = create_mcp_http_client(headers=headers, timeout=timeout)
            transport = streamable_http_client(self.config.endpoint_url, http_client=http_client)
            client = Client(transport, read_timeout_seconds=self.config.request_timeout_seconds)
            await client.__aenter__()
            self._client = client
            self._http_client = http_client
            self._connected = True
            self._audit("mcp.connection.success", {"status": "connected"})
            return True

        except Exception as exc:
            self._connected = False
            self._client = None
            self._http_client = None
            err_str = str(exc)
            if token and token in err_str:
                err_str = err_str.replace(token, "[REDACTED]")

            reason = "connection_failed"
            if (
                isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                or "timeout" in err_str.lower()
                or "timeout" in type(exc).__name__.lower()
            ):
                reason = "connection_timeout"
            elif "401" in err_str or "unauthorized" in err_str.lower():
                reason = "auth_failure"
            elif "429" in err_str or "rate limit" in err_str.lower():
                reason = "rate_limited"

            self._audit("mcp.connection.failure", {"reason": reason, "error": err_str})
            _log.warning("[MCP HTTP] Connection failed to %s: %s", self.config.server_id, err_str)
            return False

    async def disconnect(self) -> None:
        """Cleanly terminate connection and teardown HTTP resources."""
        self._audit("mcp.shutdown.attempt", {"was_connected": self._connected})
        if self._client is not None:
            try:
                if hasattr(self._client, "__aexit__"):
                    await self._client.__aexit__(None, None, None)
            except Exception as exc:
                _log.warning("[MCP HTTP] Error during disconnect from %s: %s", self.config.server_id, exc)
            finally:
                self._client = None

        if self._http_client is not None:
            try:
                if hasattr(self._http_client, "aclose"):
                    await self._http_client.aclose()
            except Exception as exc:
                _log.warning("[MCP HTTP] Error closing http_client: %s", exc)
            finally:
                self._http_client = None

        self._connected = False
        self._audit("mcp.shutdown.complete", {"status": "disconnected"})

    async def discover_tools(self) -> List[MCPToolDefinition]:
        """
        Query available tools exposed by the remote MCP server.
        Discovered tools start in unapproved state (approved=False).
        """
        if not self._connected or self._client is None:
            raise RuntimeError(f"MCP HTTP client for {self.config.server_id} is not connected.")

        self._audit("mcp.discovery.attempt", {})
        t0 = time.perf_counter()

        try:
            res = await self._client.list_tools()
            discovered: List[MCPToolDefinition] = []

            for raw_tool in res.tools:
                t_name = getattr(raw_tool, "name", "")
                t_desc = getattr(raw_tool, "description", "") or ""
                t_in = getattr(raw_tool, "input_schema", {})
                if t_in is None:
                    t_in = {}
                t_out = getattr(raw_tool, "output_schema", None)
                t_ann = getattr(raw_tool, "annotations", None)
                if t_ann is not None and hasattr(t_ann, "model_dump"):
                    t_ann = t_ann.model_dump()

                fp = compute_tool_fingerprint(
                    name=t_name,
                    description=t_desc,
                    input_schema=t_in,
                    output_schema=t_out,
                    annotations=t_ann,
                )

                risk_class = self.config.tool_risk_classes.get(t_name, "read_only")

                tool_def = MCPToolDefinition(
                    server_id=self.config.server_id,
                    tool_name=t_name,
                    description=t_desc,
                    input_schema=t_in,
                    output_schema=t_out,
                    annotations=t_ann,
                    fingerprint=fp,
                    approved=False,
                    nemo_risk_class=risk_class,
                )
                discovered.append(tool_def)
                self._discovered_tools[t_name] = tool_def

            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._audit(
                "mcp.discovery.success",
                {
                    "count": len(discovered),
                    "tools": [t.tool_name for t in discovered],
                    "elapsed_ms": round(elapsed_ms, 2),
                },
            )
            return discovered

        except Exception as exc:
            self._audit("mcp.discovery.failure", {"error": str(exc)})
            _log.warning("[MCP HTTP] Tool discovery failed for %s: %s", self.config.server_id, exc)
            raise

    def register_approved_tools(
        self, definitions: Sequence[MCPToolDefinition]
    ) -> List[str]:
        """
        Register tools matching allowlist AND expected fingerprint AND not in write blocklist.
        """
        approved_names: List[str] = []
        write_blocklist = self.config.write_tools_blocklist or (
            GOOGLE_CALENDAR_WRITE_TOOLS_BLOCKLIST
            if self.config.server_id == "google-calendar"
            else GITHUB_WRITE_TOOLS_BLOCKLIST
        )

        for t_def in definitions:
            name = t_def.tool_name

            # 1. Block write tools unconditionally
            if name in write_blocklist:
                self._audit(
                    "mcp.registration.denied_write_tool",
                    {"tool_name": name, "server_id": self.config.server_id},
                )
                continue

            # 2. Allowlist check
            if name not in self.config.approved_tool_names:
                self._audit(
                    "mcp.registration.denied_not_allowlisted",
                    {"tool_name": name, "server_id": self.config.server_id},
                )
                continue

            # 3. Fingerprint check
            expected_fp = self.config.expected_fingerprints.get(name)
            if not expected_fp or t_def.fingerprint != expected_fp:
                self._audit(
                    "mcp.fingerprint_mismatch",
                    {
                        "tool_name": name,
                        "expected_fingerprint": expected_fp,
                        "actual_fingerprint": t_def.fingerprint,
                    },
                )
                _log.warning(
                    "[MCP HTTP] Fingerprint mismatch for tool %r on server %r! Expected=%s Actual=%s",
                    name, self.config.server_id, expected_fp, t_def.fingerprint
                )
                continue

            # 4. Readonly mode check
            risk_class = self.config.tool_risk_classes.get(name, t_def.nemo_risk_class)
            if self.config.readonly_mode and risk_class != "read_only":
                self._audit(
                    "mcp.registration.denied_readonly_violation",
                    {"tool_name": name, "risk_class": risk_class},
                )
                continue

            t_def.approved = True
            t_def.nemo_risk_class = risk_class
            self._approved_tools[name] = t_def
            approved_names.append(name)
            self._audit(
                "mcp.registration.approved",
                {"tool_name": name, "fingerprint": t_def.fingerprint},
            )

        return approved_names

    def _validate_arguments(
        self, input_schema: Dict[str, Any], arguments: Dict[str, Any]
    ) -> tuple[bool, Optional[str]]:
        """Validate invocation arguments against input schema."""
        if _JSONSCHEMA_AVAILABLE and input_schema:
            try:
                jsonschema.validate(instance=arguments, schema=input_schema)
                return True, None
            except jsonschema.ValidationError as val_err:
                return False, val_err.message

        req = input_schema.get("required", [])
        for r in req:
            if r not in arguments:
                return False, f"Missing required property: '{r}'"
        return True, None

    async def call_tool(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
    ) -> MCPToolResult:
        """
        Invoke an approved tool on the remote MCP server.
        """
        args = arguments or {}
        t0 = time.perf_counter()

        # 0. Emergency stop check
        estop = emergency_stop or self.emergency_stop
        if estop is not None and getattr(estop, "is_active", lambda: False)():
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "emergency_stop_active"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error="Emergency stop is active: dispatch blocked",
                duration_ms=0.0,
            )

        # 1. Cancellation check before dispatch
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "cancelled_before_dispatch"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error="Operation cancelled before dispatch",
                duration_ms=0.0,
            )

        # 2. Block write tools unconditionally
        write_blocklist = self.config.write_tools_blocklist or (
            GOOGLE_CALENDAR_WRITE_TOOLS_BLOCKLIST
            if self.config.server_id == "google-calendar"
            else (
                GMAIL_WRITE_TOOLS_BLOCKLIST
                if self.config.server_id == "gmail"
                else GITHUB_WRITE_TOOLS_BLOCKLIST
            )
        )
        if tool_name in write_blocklist:
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "write_tool_blocked"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' is a blocked write tool",
                duration_ms=0.0,
            )

        # 3. Authorization check
        if tool_name not in self._approved_tools:
            self._audit(
                "mcp.denial",
                {
                    "tool_name": tool_name,
                    "reason": "tool_not_approved",
                    "approved_tools": list(self._approved_tools.keys()),
                },
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' is not authorized on server '{self.config.server_id}'",
                duration_ms=0.0,
            )

        tool_def = self._approved_tools[tool_name]
        if not tool_def.approved:
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "tool_disabled"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' is disabled",
                duration_ms=0.0,
            )

        # 4. Fingerprint integrity verification
        expected_fp = self.config.expected_fingerprints.get(tool_name)
        if tool_def.fingerprint != expected_fp:
            self._audit(
                "mcp.denial",
                {
                    "tool_name": tool_name,
                    "reason": "fingerprint_integrity_failed",
                    "expected": expected_fp,
                    "actual": tool_def.fingerprint,
                },
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool '{tool_name}' fingerprint integrity check failed",
                duration_ms=0.0,
            )

        # 5. Scope enforcement
        if self.config.server_id == "github-official":
            if tool_name in ("get_file_contents", "get_commit", "list_commits"):
                owner = args.get("owner", "")
                repo = args.get("repo", "")
                owner_repo = args.get("repository", f"{owner}/{repo}" if owner and repo else "")
                try:
                    validate_repository_scope(owner_repo, self.config.approved_repositories)
                except (MCPAuthorizationError, MCPValidationError) as scope_err:
                    self._audit(
                        "mcp.denial",
                        {"tool_name": tool_name, "reason": "repository_scope_violation", "error": str(scope_err)},
                    )
                    return MCPToolResult(
                        server_id=self.config.server_id,
                        tool_name=tool_name,
                        success=False,
                        error=f"Repository scope violation: {scope_err}",
                        duration_ms=0.0,
                    )

            if tool_name == "search_code":
                query = args.get("query") or args.get("q", "")
                try:
                    validate_search_code_query(query, self.config.approved_repositories)
                except (MCPAuthorizationError, MCPValidationError) as scope_err:
                    self._audit(
                        "mcp.denial",
                        {"tool_name": tool_name, "reason": "repository_scope_violation", "error": str(scope_err)},
                    )
                    return MCPToolResult(
                        server_id=self.config.server_id,
                        tool_name=tool_name,
                        success=False,
                        error=f"Repository scope violation: {scope_err}",
                        duration_ms=0.0,
                    )

        elif self.config.server_id == "google-calendar":
            if tool_name in ("list_events", "get_event", "search_events"):
                calendar_id = args.get("calendarId") or args.get("calendar_id", "")
                try:
                    validate_calendar_scope(calendar_id, getattr(self.config, "approved_calendars", []))
                except (MCPAuthorizationError, MCPValidationError) as scope_err:
                    self._audit(
                        "mcp.denial",
                        {"tool_name": tool_name, "reason": "calendar_scope_violation", "error": str(scope_err)},
                    )
                    return MCPToolResult(
                        server_id=self.config.server_id,
                        tool_name=tool_name,
                        success=False,
                        error=f"Calendar scope violation: {scope_err}",
                        duration_ms=0.0,
                    )

            # Enforce bounded pagination for list_events and search_events
            if tool_name in ("list_events", "search_events"):
                if "maxResults" in args:
                    args["maxResults"] = enforce_event_pagination_limits(args["maxResults"])
                elif "max_results" in args:
                    args["max_results"] = enforce_event_pagination_limits(args["max_results"])

        elif self.config.server_id == "gmail":
            if tool_name == "search_threads":
                query = args.get("query") or args.get("q", "")
                try:
                    validate_gmail_search_query(query)
                except MCPValidationError as val_err:
                    self._audit(
                        "mcp.denial",
                        {"tool_name": tool_name, "reason": "search_query_validation_failed", "error": str(val_err)},
                    )
                    return MCPToolResult(
                        server_id=self.config.server_id,
                        tool_name=tool_name,
                        success=False,
                        error=f"Search query validation failed: {val_err}",
                        duration_ms=0.0,
                    )
                if "max_results" in args:
                    args["max_results"] = enforce_thread_pagination_limits(args["max_results"])
                elif "maxResults" in args:
                    args["maxResults"] = enforce_thread_pagination_limits(args["maxResults"])

        # 6. Argument validation
        valid, err_msg = self._validate_arguments(tool_def.input_schema, args)
        if not valid:
            self._audit(
                "mcp.denial",
                {
                    "tool_name": tool_name,
                    "reason": "invalid_arguments",
                    "error": err_msg,
                },
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Argument validation failed: {err_msg}",
                duration_ms=0.0,
            )

        if not self._connected or self._client is None:
            self._audit(
                "mcp.denial",
                {"tool_name": tool_name, "reason": "client_not_connected"},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"MCP client for {self.config.server_id} is not connected",
                duration_ms=0.0,
            )

        # 7. Invocation dispatch
        self._audit(
            "mcp.invocation.attempt",
            {"tool_name": tool_name, "arguments": args},
        )

        try:
            raw_res = await asyncio.wait_for(
                self._client.call_tool(tool_name, arguments=args),
                timeout=self.timeout_seconds,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000

            # Post-dispatch cancellation check
            if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
                self._audit(
                    "mcp.denial",
                    {"tool_name": tool_name, "reason": "cancelled_after_dispatch"},
                )
                return MCPToolResult(
                    server_id=self.config.server_id,
                    tool_name=tool_name,
                    success=False,
                    error="Operation cancelled",
                    duration_ms=elapsed_ms,
                )

            # Process content blocks & check size
            content_blocks: List[Dict[str, Any]] = []
            total_bytes = 0
            for block in getattr(raw_res, "content", []):
                if hasattr(block, "model_dump"):
                    b_dict = block.model_dump()
                elif hasattr(block, "__dict__"):
                    b_dict = dict(block.__dict__)
                elif isinstance(block, dict):
                    b_dict = dict(block)
                else:
                    b_dict = {"type": "raw", "value": str(block)}
                content_blocks.append(b_dict)
                total_bytes += len(json.dumps(b_dict).encode("utf-8"))

            max_bytes = getattr(self.config, "max_response_bytes", 5 * 1024 * 1024)
            if total_bytes > max_bytes:
                self._audit(
                    "mcp.denial",
                    {
                        "tool_name": tool_name,
                        "reason": "oversized_response",
                        "total_bytes": total_bytes,
                        "max_bytes": max_bytes,
                    },
                )
                return MCPToolResult(
                    server_id=self.config.server_id,
                    tool_name=tool_name,
                    success=False,
                    error=f"Response exceeded maximum permitted size ({total_bytes} > {max_bytes} bytes)",
                    duration_ms=elapsed_ms,
                    is_untrusted=True,
                )

            is_err = getattr(raw_res, "is_error", False)
            success = not is_err

            result = MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=success,
                content=content_blocks,
                error=None if success else "MCP tool reported execution error",
                duration_ms=elapsed_ms,
                is_untrusted=True,
            )

            event_type = "mcp.invocation.success" if success else "mcp.invocation.failure"
            self._audit(
                event_type,
                {
                    "tool_name": tool_name,
                    "success": success,
                    "duration_ms": round(elapsed_ms, 2),
                },
            )
            return result

        except asyncio.TimeoutError:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._audit(
                "mcp.timeout",
                {"tool_name": tool_name, "timeout_seconds": self.timeout_seconds},
            )
            return MCPToolResult(
                server_id=self.config.server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool execution timed out after {self.timeout_seconds}s",
                duration_ms=elapsed_ms,
                is_untrusted=True,
            )

        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            err_str = str(exc)
            token = self._token or _get_github_token()
            if token and token in err_str:
                err_str = err_str.replace(token, "[REDACTED]")

            is_429 = "429" in err_str or "rate limit" in err_str.lower()
            is_401 = "401" in err_str or "unauthorized" in err_str.lower()

            if is_429:
                self._audit("mcp.invocation.failure", {"tool_name": tool_name, "reason": "rate_limited", "error": err_str})
                return MCPToolResult(
                    server_id=self.config.server_id,
                    tool_name=tool_name,
                    success=False,
                    error="Rate limit exceeded (HTTP 429)",
                    duration_ms=elapsed_ms,
                    is_untrusted=True,
                )
            elif is_401:
                self._audit("mcp.invocation.failure", {"tool_name": tool_name, "reason": "auth_failure", "error": err_str})
                return MCPToolResult(
                    server_id=self.config.server_id,
                    tool_name=tool_name,
                    success=False,
                    error="Authentication failed (HTTP 401)",
                    duration_ms=elapsed_ms,
                    is_untrusted=True,
                )
            else:
                self._audit("mcp.invocation.failure", {"tool_name": tool_name, "error": err_str})
                return MCPToolResult(
                    server_id=self.config.server_id,
                    tool_name=tool_name,
                    success=False,
                    error=f"MCP call failed: {err_str}",
                    duration_ms=elapsed_ms,
                    is_untrusted=True,
                )


# ══════════════════════════════════════════════════════════════════════════════
# MCPHttpClientSync (Synchronous Wrapper — Phase 26E)
# ══════════════════════════════════════════════════════════════════════════════

class MCPHttpClientSync:
    """
    Synchronous wrapper around MCPHttpClientAdapter for NEMO's synchronous runtime.
    Runs an internal dedicated event loop in a daemon thread.
    """

    def __init__(
        self,
        config: MCPHttpServerConfig,
        token: Optional[str] = None,
        audit_logger: Optional[Any] = None,
        client_factory: Optional[Callable[..., Any]] = None,
        emergency_stop: Optional[Any] = None,
        get_token_fn: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self.config = config
        self._adapter = MCPHttpClientAdapter(
            config=config,
            token=token,
            audit_logger=audit_logger,
            client_factory=client_factory,
            emergency_stop=emergency_stop,
            get_token_fn=get_token_fn,
        )
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._started = False

    def is_available(self) -> bool:
        """Return True if MCP SDK is available."""
        return self._adapter.is_available()

    def is_configured(self) -> bool:
        """Return True if token is configured."""
        return self._adapter.is_configured()

    @property
    def audit_records(self) -> List[Dict[str, Any]]:
        """Return audit logs from the underlying adapter."""
        return self._adapter.audit_records

    @property
    def adapter(self) -> MCPHttpClientAdapter:
        """Return the underlying async adapter."""
        return self._adapter

    def _ensure_loop(self) -> None:
        """Start background event loop thread if not already running."""
        with self._lock:
            if self._started and self._loop is not None and self._loop.is_running():
                return
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._run_loop, args=(self._loop,), daemon=True
            )
            self._thread.start()
            self._started = True

    @staticmethod
    def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()

    def _run_coro(self, coro: Any, timeout: Optional[float] = None) -> Any:
        """Submit coroutine to background loop and wait synchronously for result."""
        self._ensure_loop()
        assert self._loop is not None
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        wait_timeout = timeout if timeout is not None else (self.config.request_timeout_seconds + 5.0)
        return fut.result(timeout=wait_timeout)

    def connect(self) -> bool:
        """Connect to MCP server synchronously."""
        if not self.is_available():
            return False
        return self._run_coro(self._adapter.connect())

    def discover_tools(self) -> List[MCPToolDefinition]:
        """Discover tools exposed by MCP server synchronously."""
        return self._run_coro(self._adapter.discover_tools())

    def register_approved_tools(
        self, definitions: Sequence[MCPToolDefinition]
    ) -> List[str]:
        """Register approved tools synchronously."""
        return self._adapter.register_approved_tools(definitions)

    def call_tool(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
    ) -> MCPToolResult:
        """Call approved tool synchronously."""
        return self._run_coro(
            self._adapter.call_tool(
                tool_name=tool_name,
                arguments=arguments,
                cancellation_token=cancellation_token,
                emergency_stop=emergency_stop,
            ),
            timeout=self.config.request_timeout_seconds + 5.0,
        )

    def disconnect(self) -> None:
        """Disconnect and stop background loop thread."""
        with self._lock:
            if not self._started or self._loop is None:
                return
            try:
                if self._loop.is_running():
                    fut = asyncio.run_coroutine_threadsafe(self._adapter.disconnect(), self._loop)
                    fut.result(timeout=5.0)
            except Exception as exc:
                _log.warning("[MCP HTTP SYNC] Error disconnecting adapter: %s", exc)
            finally:
                if self._loop.is_running():
                    self._loop.call_soon_threadsafe(self._loop.stop)
                if self._thread is not None and self._thread.is_alive():
                    self._thread.join(timeout=3.0)
                try:
                    self._loop.close()
                except Exception:
                    pass
                self._started = False
                self._loop = None
                self._thread = None


# ══════════════════════════════════════════════════════════════════════════════
# ToolRegistry Integration (Option A + Option B Support)
# ══════════════════════════════════════════════════════════════════════════════

class MCPToolWrapper:
    """
    Conforms an approved MCP tool to NEMO's ToolDefinition and execution interface.

    Allows ToolRegistry and TaskAutomationEngine to invoke approved MCP tools
    directly through existing dispatch mechanisms.
    """

    def __init__(
        self,
        tool_def: MCPToolDefinition,
        client: Union[MCPClientSync, MCPClientAdapter, MCPHttpClientSync, MCPHttpClientAdapter],
    ) -> None:
        self.tool_def = tool_def
        self.client = client
        self.name = tool_def.tool_name
        self.description = tool_def.description

    def __call__(self, **kwargs: Any) -> MCPToolResult:
        """Execute tool call synchronously."""
        if hasattr(self.client, "parse_tool_namespace"):
            namespaced = f"mcp::{self.tool_def.server_id}::{self.tool_def.tool_name}"
            return self.client.call_tool(namespaced, kwargs)
        if isinstance(self.client, (MCPClientSync, MCPHttpClientSync)):
            return self.client.call_tool(self.name, kwargs)
        # Fallback if async adapter was passed directly: run via asyncio
        return asyncio.run(self.client.call_tool(self.name, kwargs))


def register_mcp_tool_in_registry(
    registry: Any,
    tool_def: MCPToolDefinition,
    client: Union[MCPClientSync, MCPClientAdapter, MCPHttpClientSync, MCPHttpClientAdapter],
    use_server_prefix: bool = False,
) -> Any:
    """
    Bridge an approved MCPToolDefinition into NEMO's ToolRegistry.

    Converts JSON schema properties into ParamSpec objects and attaches
    an MCPToolWrapper handler.
    """
    from core.tool_registry import Category, ParamSpec, RiskLevel, ToolDefinition

    # Map risk class
    risk_mapping = {
        "read_only": RiskLevel.SAFE,
        "sensitive": RiskLevel.DANGEROUS,
        "destructive": RiskLevel.DANGEROUS,
        "critical": RiskLevel.CRITICAL,
    }
    risk = risk_mapping.get(tool_def.nemo_risk_class, RiskLevel.SAFE)

    # Convert input_schema properties to ParamSpec
    param_specs: List[ParamSpec] = []
    properties = tool_def.input_schema.get("properties", {})
    required_keys = set(tool_def.input_schema.get("required", []))

    type_map = {
        "string": "str",
        "integer": "int",
        "number": "float",
        "boolean": "bool",
    }

    for p_name, p_schema in properties.items():
        raw_type = p_schema.get("type", "str")
        spec_type = type_map.get(raw_type, "str")
        param_specs.append(
            ParamSpec(
                name=p_name,
                type=spec_type,
                required=(p_name in required_keys),
                default=p_schema.get("default"),
                description=p_schema.get("description", ""),
            )
        )

    wrapper = MCPToolWrapper(tool_def=tool_def, client=client)

    # Get MCP category or default to AUTOMATION
    category = getattr(Category, "MCP", Category.AUTOMATION)

    primary_name = (
        f"mcp::{tool_def.server_id}::{tool_def.tool_name}"
        if use_server_prefix
        else tool_def.tool_name
    )
    aliases = (
        [tool_def.tool_name, f"mcp_{tool_def.tool_name}"]
        if use_server_prefix
        else [f"mcp_{tool_def.tool_name}", f"mcp::{tool_def.server_id}::{tool_def.tool_name}"]
    )

    tool_entry = ToolDefinition(
        name=primary_name,
        module="mcp",
        action=tool_def.tool_name,
        description=tool_def.description,
        category=category,
        risk=risk,
        params=param_specs,
        aliases=aliases,
        tags=["mcp", tool_def.server_id],
        handler=wrapper,
    )

    registry.register_tool(tool_entry)
    return tool_entry
