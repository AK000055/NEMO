"""
tests/fixtures/mcp_demo_server.py
=================================
Controlled read-only demonstration MCP server for NEMO Phase 26D.
Exposes EXACTLY ONE harmless, read-only status tool: get_demo_status.

Security properties:
- Does NOT read filesystem paths or environment variables
- Does NOT execute shell commands or sub-processes
- Does NOT perform network requests
- Does NOT mutate any persistent state
"""

from __future__ import annotations

import sys
from mcp.server.mcpserver import MCPServer

# Create standard MCP server instance
server = MCPServer(name="nemo-demo-mcp-server")


@server.tool(
    name="get_demo_status",
    description="Returns NEMO system status for demonstration",
)
def get_demo_status() -> dict:
    """Return static demonstration status dictionary."""
    return {
        "status": "ok",
        "version": "26D",
        "timestamp": "2026-11-22T00:00:00Z",
    }


if __name__ == "__main__":
    server.run(transport="stdio")
