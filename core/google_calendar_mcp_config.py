"""
core/google_calendar_mcp_config.py
==================================
NEMO Google Calendar MCP Connector Configuration — Phase 26F.
Read-only Calendar integration via official Google Calendar MCP server.
Currently in Google Workspace Developer Preview Program.

SECURITY NOTES:
- OAuth client credentials from env vars only. Never hardcode.
- Allowlist only 4 approved read-only tools.
- Calendar scope must be explicitly configured.
- All Calendar content is treated as untrusted external data.
- Event titles, descriptions, attendee details are sensitive — not logged.
- Strict read-only enforcement: write tools permanently blocklisted.

PREREQUISITES:
- Google Workspace Developer Preview Program access required.
- Create OAuth 2.0 client marked "AI-powered agent" in Google Cloud Console.
- Configure env vars: NEMO_GOOGLE_OAUTH_CLIENT_ID, NEMO_GOOGLE_OAUTH_CLIENT_SECRET
- Run: python -m core.google_oauth_handler (or equivalent) to authenticate.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

from core.mcp_client import (
    GOOGLE_CALENDAR_WRITE_TOOLS_BLOCKLIST,
    MCPAuthorizationError,
    MCPHttpServerConfig,
    MCPSecurityError,
    MCPValidationError,
    compute_tool_fingerprint,
    enforce_event_pagination_limits,
    validate_calendar_scope,
)

GOOGLE_CALENDAR_MCP_SERVER_ID: str = "google-calendar"
GOOGLE_CALENDAR_MCP_ENDPOINT: str = "https://calendarmcp.googleapis.com/mcp/v1"

# Approved read-only OAuth scopes (MINIMUM required)
GOOGLE_CALENDAR_OAUTH_SCOPES: List[str] = [
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.readonly",
]

# Write scopes that must NEVER be requested
GOOGLE_CALENDAR_WRITE_SCOPES_BLOCKLIST: List[str] = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",  # broader than needed
]

# Approved read-only tools for Phase 26F
GOOGLE_CALENDAR_APPROVED_TOOLS: List[str] = [
    "list_calendars",
    "list_events",
    "get_event",
    "search_events",
    # "suggest_time" — excluded pending verification of read-only nature
]

# Risk classification
GOOGLE_CALENDAR_TOOL_RISK_CLASSES: Dict[str, str] = {
    "list_calendars": "read_only",
    "list_events": "read_only",
    "get_event": "read_only",
    "search_events": "read_only",
}

# Default bounded query limits (data minimization)
DEFAULT_MAX_EVENTS: int = 10
ABSOLUTE_MAX_EVENTS: int = 50

# Canonical input schemas for the 4 approved Google Calendar tools
GOOGLE_CALENDAR_CANONICAL_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "list_calendars": {
        "description": "List accessible calendars for the authenticated user",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
    "list_events": {
        "description": "List events on a specified calendar with optional time filtering",
        "input_schema": {
            "type": "object",
            "properties": {
                "calendarId": {"type": "string", "description": "Calendar identifier"},
                "timeMin": {"type": "string", "description": "Lower bound for event end time (RFC3339)"},
                "timeMax": {"type": "string", "description": "Upper bound for event start time (RFC3339)"},
                "maxResults": {"type": "integer", "description": "Maximum number of events returned"},
            },
            "required": ["calendarId"],
        },
    },
    "get_event": {
        "description": "Get a specific event from a calendar",
        "input_schema": {
            "type": "object",
            "properties": {
                "calendarId": {"type": "string", "description": "Calendar identifier"},
                "eventId": {"type": "string", "description": "Event identifier"},
            },
            "required": ["calendarId", "eventId"],
        },
    },
    "search_events": {
        "description": "Search for events across calendar entries by query string",
        "input_schema": {
            "type": "object",
            "properties": {
                "calendarId": {"type": "string", "description": "Calendar identifier"},
                "query": {"type": "string", "description": "Search text query"},
                "maxResults": {"type": "integer", "description": "Maximum number of events returned"},
            },
            "required": ["calendarId", "query"],
        },
    },
}

# Deterministic SHA-256 fingerprints computed from canonical schemas
# PLACEHOLDER: must be verified against live server before production use
GOOGLE_CALENDAR_TOOL_FINGERPRINTS: Dict[str, str] = {
    name: compute_tool_fingerprint(
        name=name,
        description=spec["description"],
        input_schema=spec["input_schema"],
    )
    for name, spec in GOOGLE_CALENDAR_CANONICAL_SCHEMAS.items()
}

# Calendar allowlist — must be explicitly configured per deployment
# Empty list = all calendar-specific operations disabled
GOOGLE_CALENDAR_APPROVED_CALENDARS: List[str] = []


def build_google_calendar_mcp_config(
    approved_calendars: Optional[List[str]] = None,
    expected_fingerprints: Optional[Dict[str, str]] = None,
    endpoint_url: str = GOOGLE_CALENDAR_MCP_ENDPOINT,
    request_timeout_seconds: float = 30.0,
    connect_timeout_seconds: float = 10.0,
    max_response_bytes: int = 5 * 1024 * 1024,
    get_token_fn: Optional[Callable[[], Optional[str]]] = None,
) -> MCPHttpServerConfig:
    """
    Construct and return the secure configuration for the remote Google Calendar MCP server.

    Security guarantees:
    - Endpoint must be HTTPS and target the approved host (calendarmcp.googleapis.com).
    - Allowlist strictly limited to the 4 approved read-only tools.
    - Write tools (create, update, delete, respond) are blocked permanently.
    - Calendar scope restricted to approved_calendars.
    - Read-only mode permanently enforced (readonly_mode=True).
    - Response size bounded to max_response_bytes.
    """
    fps = (
        expected_fingerprints
        if expected_fingerprints is not None
        else dict(GOOGLE_CALENDAR_TOOL_FINGERPRINTS)
    )
    calendars = (
        approved_calendars
        if approved_calendars is not None
        else list(GOOGLE_CALENDAR_APPROVED_CALENDARS)
    )

    return MCPHttpServerConfig(
        server_id=GOOGLE_CALENDAR_MCP_SERVER_ID,
        endpoint_url=endpoint_url,
        approved_tool_names=list(GOOGLE_CALENDAR_APPROVED_TOOLS),
        expected_fingerprints=fps,
        request_timeout_seconds=request_timeout_seconds,
        connect_timeout_seconds=connect_timeout_seconds,
        tool_risk_classes=dict(GOOGLE_CALENDAR_TOOL_RISK_CLASSES),
        approved_calendars=calendars,
        write_tools_blocklist=list(GOOGLE_CALENDAR_WRITE_TOOLS_BLOCKLIST),
        get_token_fn=get_token_fn,
        readonly_mode=True,
        max_response_bytes=max_response_bytes,
    )
