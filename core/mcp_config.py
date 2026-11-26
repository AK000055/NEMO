"""
core/mcp_config.py
==================
Configuration and allowlisting for approved Model Context Protocol (MCP) servers.
NEMO Phase 26D: Secure MCP Client and Tool Integration.
"""

from __future__ import annotations

import os
import sys
from typing import Dict

from core.mcp_client import MCPServerConfig

# Pinned deterministic SHA-256 fingerprint for the demo server tool
# Covers canonical JSON representation of:
# name, description, inputSchema, outputSchema, annotations.
DEMO_TOOL_EXPECTED_FINGERPRINT = (
    "14923d8e86d770f91fcd6b5e8aaf38a0dcc0180ab181ea8f258df03cab4d0b8f"
)

# Relative to this file
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_DEMO_SERVER_SCRIPT = os.path.abspath(
    os.path.join(_REPO_ROOT, "tests", "fixtures", "mcp_demo_server.py")
)


def get_demo_server_config(
    timeout_seconds: float = 30.0,
    override_fingerprint: str | None = None,
) -> MCPServerConfig:
    """
    Construct and return the approved configuration for the local demo MCP server.

    Security guarantees:
    - Executable is absolute (sys.executable).
    - Args point to the local read-only fixture script.
    - Only 'get_demo_status' is allowlisted.
    - Expected fingerprint strictly matches the pinned SHA-256.
    """
    fp = override_fingerprint or DEMO_TOOL_EXPECTED_FINGERPRINT
    return MCPServerConfig(
        server_id="nemo-demo-server",
        executable=sys.executable,
        args=[_DEMO_SERVER_SCRIPT],
        working_dir=_REPO_ROOT,
        approved_tool_names=["get_demo_status"],
        expected_fingerprints={
            "get_demo_status": fp,
        },
        risk_class="read_only",
        timeout_seconds=timeout_seconds,
    )


# ══════════════════════════════════════════════════════════════════════════════
# GitHub Official MCP Server (Phase 26E)
# ══════════════════════════════════════════════════════════════════════════════

from core.github_mcp_config import (
    GITHUB_APPROVED_REPOSITORIES,
    GITHUB_APPROVED_TOOLS,
    GITHUB_MCP_ENDPOINT,
    GITHUB_MCP_SERVER_ID,
    GITHUB_TOOL_FINGERPRINTS,
    build_github_mcp_config,
)

# ══════════════════════════════════════════════════════════════════════════════
# Google Calendar Official MCP Server (Phase 26F)
# ══════════════════════════════════════════════════════════════════════════════

from core.google_calendar_mcp_config import (
    GOOGLE_CALENDAR_APPROVED_CALENDARS,
    GOOGLE_CALENDAR_APPROVED_TOOLS,
    GOOGLE_CALENDAR_MCP_ENDPOINT,
    GOOGLE_CALENDAR_MCP_SERVER_ID,
    GOOGLE_CALENDAR_TOOL_FINGERPRINTS,
    build_google_calendar_mcp_config,
)

# ══════════════════════════════════════════════════════════════════════════════
# Google Gmail Official MCP Server (Phase 26G)
# ══════════════════════════════════════════════════════════════════════════════

from core.gmail_mcp_config import (
    ABSOLUTE_MAX_THREADS,
    DEFAULT_MAX_THREADS,
    GMAIL_APPROVED_TOOLS,
    GMAIL_CANONICAL_SCHEMAS,
    GMAIL_MCP_ENDPOINT,
    GMAIL_MCP_SERVER_ID,
    GMAIL_READONLY_SCOPES,
    GMAIL_TOOL_FINGERPRINTS,
    GMAIL_TOOL_RISK_CLASSES,
    GMAIL_WRITE_SCOPES_BLOCKLIST,
    GMAIL_WRITE_TOOLS_BLOCKLIST,
    MAX_THREAD_CONTENT_BYTES,
    build_gmail_mcp_config,
    enforce_thread_pagination_limits,
    validate_gmail_search_query,
)

# ══════════════════════════════════════════════════════════════════════════════
# MCP Session Coordinator (Phase 26H)
# ══════════════════════════════════════════════════════════════════════════════

from core.mcp_coordinator import (
    MCPServerRegistration,
    MCPSessionCoordinator,
)


def build_mcp_coordinator(emergency_stop: Any = None) -> MCPSessionCoordinator:
    """Construct and return a central MCPSessionCoordinator instance."""
    return MCPSessionCoordinator(emergency_stop=emergency_stop)

