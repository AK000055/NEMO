"""
core/gmail_mcp_config.py
========================
NEMO Gmail MCP Connector Configuration — Phase 26G
Read-only Gmail integration via official Google Gmail MCP server.
Currently in Google Workspace Developer Preview Program.

SECURITY NOTES:
- OAuth client credentials from env vars only. Never hardcode.
- Allowlist only 3 approved read-only tools.
- All Gmail content is treated as untrusted external data.
- Email subjects, bodies, sender details are sensitive — not logged.
- Strict read-only enforcement: write tools permanently blocklisted.

PREREQUISITES:
- Google Workspace Developer Preview Program access required.
- OAuth client marked 'AI-powered agent' in Google Cloud Console.
- Configure env vars: NEMO_GOOGLE_OAUTH_CLIENT_ID, NEMO_GOOGLE_OAUTH_CLIENT_SECRET
- Run Gmail OAuth flow to authenticate.

SCOPE NOTE:
- If gmail.readonly alone is sufficient: request only that scope.
- If gmail.compose is required by server for read tools: live integration is disabled
  pending scope clarification. See implementation report for details.
- Never request write-capable scopes just to complete a milestone.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

from core.mcp_client import (
    GMAIL_WRITE_TOOLS_BLOCKLIST,
    MCPAuthorizationError,
    MCPHttpServerConfig,
    MCPSecurityError,
    MCPValidationError,
    compute_tool_fingerprint,
    enforce_thread_pagination_limits,
    validate_gmail_search_query,
)

GMAIL_MCP_SERVER_ID: str = "gmail"
GMAIL_MCP_ENDPOINT: str = "https://gmailmcp.googleapis.com/mcp/v1"

# Approved read-only OAuth scopes (MINIMUM required)
GMAIL_READONLY_SCOPES: List[str] = [
    "https://www.googleapis.com/auth/gmail.readonly",
]

# Write scopes that must NEVER be requested for Gmail Phase 26G
GMAIL_WRITE_SCOPES_BLOCKLIST: List[str] = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/gmail.send",
]

# Approved read-only tools for Phase 26G
GMAIL_APPROVED_TOOLS: List[str] = [
    "search_threads",
    "get_thread",
    "list_labels",
    # "get_message" — conditionally included if discovered in real server and verified read-only
]

# Risk classification
GMAIL_TOOL_RISK_CLASSES: Dict[str, str] = {
    "search_threads": "read_only",
    "get_thread": "read_only",
    "list_labels": "read_only",
}

# Bounded retrieval limits (data minimization)
DEFAULT_MAX_THREADS: int = 10
ABSOLUTE_MAX_THREADS: int = 50
MAX_THREAD_CONTENT_BYTES: int = 102400  # 100KB per thread

# Canonical input schemas for the approved Google Gmail tools
GMAIL_CANONICAL_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "search_threads": {
        "description": "Search email threads in the user's Gmail mailbox using standard Gmail search queries",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query string supporting standard operators"},
                "max_results": {"type": "integer", "description": "Maximum number of threads to return (default 10, max 50)"},
            },
            "required": ["query"],
        },
    },
    "get_thread": {
        "description": "Retrieve the full message contents, headers, and metadata of a specific email thread by ID",
        "input_schema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "Unique identifier of the thread to retrieve"},
            },
            "required": ["thread_id"],
        },
    },
    "list_labels": {
        "description": "List all system and user labels in the user's Gmail mailbox",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
}

# Deterministic SHA-256 fingerprints computed from canonical schemas
# PLACEHOLDER: must be verified against live server before production use
GMAIL_TOOL_FINGERPRINTS: Dict[str, str] = {
    name: compute_tool_fingerprint(
        name=name,
        description=spec["description"],
        input_schema=spec["input_schema"],
    )
    for name, spec in GMAIL_CANONICAL_SCHEMAS.items()
}


def build_gmail_mcp_config(
    expected_fingerprints: Optional[Dict[str, str]] = None,
    endpoint_url: str = GMAIL_MCP_ENDPOINT,
    request_timeout_seconds: float = 30.0,
    connect_timeout_seconds: float = 10.0,
    max_response_bytes: int = 5 * 1024 * 1024,
    get_token_fn: Optional[Callable[[], Optional[str]]] = None,
) -> MCPHttpServerConfig:
    """
    Construct and return the secure configuration for the remote Google Gmail MCP server.

    Security guarantees:
    - Endpoint must be HTTPS and target the approved host (gmailmcp.googleapis.com).
    - Allowlist strictly limited to the 3 approved read-only tools.
    - Write tools (create_draft, label_message, send_message, etc.) are permanently blocked.
    - Read-only mode permanently enforced (readonly_mode=True).
    - Response size bounded to max_response_bytes.
    """
    fps = (
        expected_fingerprints
        if expected_fingerprints is not None
        else dict(GMAIL_TOOL_FINGERPRINTS)
    )

    token_fn = get_token_fn
    if token_fn is None:
        try:
            from core.google_oauth_handler import get_valid_gmail_access_token
            token_fn = get_valid_gmail_access_token
        except ImportError:
            token_fn = None

    return MCPHttpServerConfig(
        server_id=GMAIL_MCP_SERVER_ID,
        endpoint_url=endpoint_url,
        approved_tool_names=list(GMAIL_APPROVED_TOOLS),
        expected_fingerprints=fps,
        request_timeout_seconds=request_timeout_seconds,
        connect_timeout_seconds=connect_timeout_seconds,
        tool_risk_classes=dict(GMAIL_TOOL_RISK_CLASSES),
        write_tools_blocklist=list(GMAIL_WRITE_TOOLS_BLOCKLIST),
        get_token_fn=token_fn,
        readonly_mode=True,
        max_response_bytes=max_response_bytes,
    )
