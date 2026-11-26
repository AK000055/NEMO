"""
core/github_mcp_config.py
=========================
NEMO GitHub MCP Connector Configuration — Phase 26E.
Read-only GitHub integration via official MCP server.

SECURITY NOTES:
- Token from NEMO_GITHUB_MCP_TOKEN env var only. Never hardcode.
- Allowlist only the 5 approved read-only tools.
- Repository scope must be explicitly configured.
- All GitHub content is treated as untrusted external data.
- Strict read-only enforcement: server-side headers and client-side blocklist.
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional

from core.mcp_client import (
    GITHUB_WRITE_TOOLS_BLOCKLIST,
    MCPAuthorizationError,
    MCPHttpServerConfig,
    MCPSecurityError,
    MCPValidationError,
    compute_tool_fingerprint,
    validate_repository_scope,
    validate_search_code_query,
)

# Server Identity and Approved Endpoint
GITHUB_MCP_SERVER_ID: str = "github-official"
GITHUB_MCP_ENDPOINT: str = "https://api.githubcopilot.com/mcp/"

# The 5 approved read-only tools for Phase 26E
GITHUB_APPROVED_TOOLS: List[str] = [
    "search_repositories",
    "search_code",
    "get_file_contents",
    "get_commit",
    "list_commits",
]

# Risk classification for approved tools
GITHUB_TOOL_RISK_CLASSES: Dict[str, str] = {
    "search_repositories": "read_only",
    "search_code": "read_only",
    "get_file_contents": "read_only",
    "get_commit": "read_only",
    "list_commits": "read_only",
}

# Canonical input schemas for the 5 approved GitHub tools
# These serve as the reference specification for deterministic fingerprint computation.
GITHUB_CANONICAL_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "search_repositories": {
        "description": "Search for GitHub repositories",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"}
            },
            "required": ["query"],
        },
    },
    "search_code": {
        "description": "Search for code across GitHub repositories",
        "input_schema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Code search query"}
            },
            "required": ["q"],
        },
    },
    "get_file_contents": {
        "description": "Get the contents of a file or directory in a repository",
        "input_schema": {
            "type": "object",
            "properties": {
                "owner": {"type": "string", "description": "Repository owner"},
                "repo": {"type": "string", "description": "Repository name"},
                "path": {"type": "string", "description": "File or directory path"},
                "branch": {"type": "string", "description": "Branch name"},
            },
            "required": ["owner", "repo", "path"],
        },
    },
    "get_commit": {
        "description": "Get details of a specific commit in a repository",
        "input_schema": {
            "type": "object",
            "properties": {
                "owner": {"type": "string", "description": "Repository owner"},
                "repo": {"type": "string", "description": "Repository name"},
                "sha": {"type": "string", "description": "Commit SHA"},
            },
            "required": ["owner", "repo", "sha"],
        },
    },
    "list_commits": {
        "description": "List commits in a repository",
        "input_schema": {
            "type": "object",
            "properties": {
                "owner": {"type": "string", "description": "Repository owner"},
                "repo": {"type": "string", "description": "Repository name"},
                "page": {"type": "integer", "description": "Page number"},
                "per_page": {"type": "integer", "description": "Results per page"},
            },
            "required": ["owner", "repo"],
        },
    },
}

# Deterministic SHA-256 fingerprints computed from canonical schemas
# Note: In production or live deployment, these are pinned against the live server schema response.
GITHUB_TOOL_FINGERPRINTS: Dict[str, str] = {
    name: compute_tool_fingerprint(
        name=name,
        description=spec["description"],
        input_schema=spec["input_schema"],
    )
    for name, spec in GITHUB_CANONICAL_SCHEMAS.items()
}

# Repository scope allowlist — configure per deployment
# Empty list = all repository operations disabled (safe default)
GITHUB_APPROVED_REPOSITORIES: List[str] = []


def build_github_mcp_config(
    approved_repos: Optional[List[str]] = None,
    expected_fingerprints: Optional[Dict[str, str]] = None,
    endpoint_url: str = GITHUB_MCP_ENDPOINT,
    request_timeout_seconds: float = 30.0,
    connect_timeout_seconds: float = 10.0,
    max_response_bytes: int = 5 * 1024 * 1024,
) -> MCPHttpServerConfig:
    """
    Construct and return the secure configuration for the remote GitHub MCP server.

    Security guarantees:
    - Endpoint must be HTTPS and target the approved host (api.githubcopilot.com).
    - Allowlist strictly limited to the 5 approved read-only tools.
    - Repository scope restricted to approved_repos.
    - Read-only mode permanently enforced (readonly_mode=True).
    - Response size bounded to max_response_bytes.
    """
    fps = expected_fingerprints if expected_fingerprints is not None else dict(GITHUB_TOOL_FINGERPRINTS)
    repos = approved_repos if approved_repos is not None else list(GITHUB_APPROVED_REPOSITORIES)

    return MCPHttpServerConfig(
        server_id=GITHUB_MCP_SERVER_ID,
        endpoint_url=endpoint_url,
        approved_tool_names=list(GITHUB_APPROVED_TOOLS),
        expected_fingerprints=fps,
        request_timeout_seconds=request_timeout_seconds,
        connect_timeout_seconds=connect_timeout_seconds,
        tool_risk_classes=dict(GITHUB_TOOL_RISK_CLASSES),
        approved_repositories=repos,
        readonly_mode=True,
        max_response_bytes=max_response_bytes,
    )
