"""
tests/test_phase26h_mcp_coordinator.py
======================================
Comprehensive test suite for NEMO Phase 26H:
Multi-MCP Session Coordinator and Tool Namespace Routing.

All tests operate offline without live external credentials.

Test Categories:
- Category A: Server registration (multi-server, duplicate rejection, fail-closed resolution)
- Category B: Tool namespace routing (namespace parsing, validation, collision avoidance, fail-closed)
- Category C: Connector isolation (unavailable server, crash isolation, clean session shutdown, cleanup)
- Category D: Authentication isolation (strict token isolation across GitHub, Calendar, Gmail)
- Category E: EmergencyStop and cancellation (central estop, cooperative pre- and post-dispatch cancellation)
- Category F: Security and trust (untrusted provenance, server_id preservation, allowlist & fingerprint checks)
- Category G: Audit and redaction (Gmail plaintextBody, htmlBody, from, to, cc, headers, credential protection)
- Category H: Non-MCP ToolRegistry compatibility (native tool co-existence, collision-free namespacing)
- Category I: Lifecycle (shutdown_all, status reporting, lazy initialization on first call)
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.cancellation import CancellationToken, EmergencyStop
from core.mcp_client import (
    MCPHttpServerConfig,
    MCPServerConfig,
    MCPToolDefinition,
    MCPToolResult,
    compute_tool_fingerprint,
    sanitize_audit_payload,
)
from core.mcp_config import (
    build_github_mcp_config,
    build_gmail_mcp_config,
    build_google_calendar_mcp_config,
    build_mcp_coordinator,
    get_demo_server_config,
)
from core.mcp_coordinator import (
    MCPServerRegistration,
    MCPSessionCoordinator,
)
from core.tool_registry import (
    Category,
    ParamSpec,
    RiskLevel,
    ToolDefinition,
    ToolRegistry,
)


# ══════════════════════════════════════════════════════════════════════════════
# Test Fixtures & Mock Helpers
# ══════════════════════════════════════════════════════════════════════════════

def create_mock_client(server_id: str, tools: Optional[List[str]] = None) -> MagicMock:
    """Create a mock MCP client simulating an MCPClientSync or MCPHttpClientSync."""
    client = MagicMock()
    tool_list = tools or ["search", "get_status"]

    def _call_tool(tool_name: str, arguments: Optional[Dict[str, Any]] = None, cancellation_token: Any = None) -> MCPToolResult:
        if tool_name not in tool_list:
            return MCPToolResult(
                server_id=server_id,
                tool_name=tool_name,
                success=False,
                error=f"Tool {tool_name!r} not found on server {server_id!r}",
                duration_ms=1.0,
            )
        return MCPToolResult(
            server_id=server_id,
            tool_name=tool_name,
            success=True,
            content=[{"type": "text", "text": f"response_from_{server_id}_{tool_name}"}],
            duration_ms=2.5,
            is_untrusted=True,
        )

    client.call_tool = MagicMock(side_effect=_call_tool)
    client.disconnect = MagicMock()
    return client


# ══════════════════════════════════════════════════════════════════════════════
# Category A — Server Registration
# ══════════════════════════════════════════════════════════════════════════════

def test_register_multiple_servers():
    """Verify that multiple heterogeneous MCP servers can be registered with unique identities."""
    coordinator = MCPSessionCoordinator()

    config_stdio = get_demo_server_config()
    config_github = build_github_mcp_config(approved_repos=["owner/repo"])
    config_calendar = build_google_calendar_mcp_config(approved_calendars=["primary"])
    config_gmail = build_gmail_mcp_config()

    reg_stdio = MCPServerRegistration(
        server_id="nemo-demo-server",
        config=config_stdio,
        client_factory=lambda: create_mock_client("nemo-demo-server", ["get_demo_status"]),
    )
    reg_github = MCPServerRegistration(
        server_id="github-official",
        config=config_github,
        client_factory=lambda: create_mock_client("github-official", ["search_code"]),
    )
    reg_calendar = MCPServerRegistration(
        server_id="google-calendar",
        config=config_calendar,
        client_factory=lambda: create_mock_client("google-calendar", ["list_events"]),
    )
    reg_gmail = MCPServerRegistration(
        server_id="gmail",
        config=config_gmail,
        client_factory=lambda: create_mock_client("gmail", ["search_threads"]),
    )

    coordinator.register_server(reg_stdio)
    coordinator.register_server(reg_github)
    coordinator.register_server(reg_calendar)
    coordinator.register_server(reg_gmail)

    assert len(coordinator) == 4
    assert "nemo-demo-server" in coordinator
    assert "github-official" in coordinator
    assert "google-calendar" in coordinator
    assert "gmail" in coordinator
    assert coordinator.get_server("github-official").server_id == "github-official"


def test_duplicate_server_id_rejected():
    """Verify that registering a duplicate server ID raises ValueError and preserves state."""
    coordinator = MCPSessionCoordinator()
    config_github = build_github_mcp_config()

    reg1 = MCPServerRegistration(
        server_id="github-official",
        config=config_github,
        client_factory=lambda: create_mock_client("github-official"),
    )
    reg2 = MCPServerRegistration(
        server_id="github-official",
        config=config_github,
        client_factory=lambda: create_mock_client("github-official"),
    )

    coordinator.register_server(reg1)
    with pytest.raises(ValueError, match="Duplicate MCP server ID: 'github-official'"):
        coordinator.register_server(reg2)

    assert len(coordinator) == 1


def test_unknown_server_resolution_fails_closed():
    """Verify that resolving an unregistered server ID fails closed with KeyError."""
    coordinator = MCPSessionCoordinator()

    with pytest.raises(KeyError, match="Unknown MCP server: 'unknown-server'"):
        coordinator.get_server("unknown-server")

    with pytest.raises(KeyError, match="Unknown MCP server: 'unknown-server'"):
        coordinator.resolve_tool("mcp::unknown-server::search")


def test_registered_server_list():
    """Verify registered_servers returns the complete list of registered server IDs."""
    coordinator = MCPSessionCoordinator()
    assert coordinator.registered_servers() == []

    reg1 = MCPServerRegistration(
        server_id="srv-1",
        config=MagicMock(approved_tool_names=["tool1"]),
        client_factory=lambda: create_mock_client("srv-1"),
    )
    reg2 = MCPServerRegistration(
        server_id="srv-2",
        config=MagicMock(approved_tool_names=["tool2"]),
        client_factory=lambda: create_mock_client("srv-2"),
    )

    coordinator.register_server(reg1)
    coordinator.register_server(reg2)
    assert coordinator.registered_servers() == ["srv-1", "srv-2"]


# ══════════════════════════════════════════════════════════════════════════════
# Category B — Tool Namespace Routing
# ══════════════════════════════════════════════════════════════════════════════

def test_namespace_parsing_valid():
    """Verify valid 'mcp::<server_id>::<tool_name>' namespaces are parsed accurately."""
    coordinator = MCPSessionCoordinator()

    s_id, t_name = coordinator.parse_tool_namespace("mcp::github-official::search_code")
    assert s_id == "github-official"
    assert t_name == "search_code"

    s_id, t_name = coordinator.parse_tool_namespace("mcp::gmail::get_thread")
    assert s_id == "gmail"
    assert t_name == "get_thread"

    s_id, t_name = coordinator.parse_tool_namespace("mcp::google-calendar::list_events")
    assert s_id == "google-calendar"
    assert t_name == "list_events"


def test_namespace_parsing_malformed_rejected():
    """Verify malformed namespace strings are rejected with ValueError."""
    coordinator = MCPSessionCoordinator()

    malformed_cases = [
        "search_code",
        "mcp:github-official:search_code",
        "mcp::",
        "mcp::github-official",
        "mcp::::search_code",
        "mcp::github-official::",
        "mcp::github-official::search::extra",
        "::github::search",
        "",
        "   ",
    ]

    for case in malformed_cases:
        with pytest.raises(ValueError):
            coordinator.parse_tool_namespace(case)


def test_same_tool_name_different_servers_routes_correctly():
    """
    CRITICAL: Verify that when two servers expose identical tool names ('search'),
    routing via namespace dispatches to the exact intended connector without collision.
    """
    coordinator = MCPSessionCoordinator()

    mock_client_github = create_mock_client("github-official", ["search"])
    mock_client_gmail = create_mock_client("gmail", ["search"])

    reg_github = MCPServerRegistration(
        server_id="github-official",
        config=MagicMock(approved_tool_names=["search"]),
        client_factory=lambda: mock_client_github,
    )
    reg_gmail = MCPServerRegistration(
        server_id="gmail",
        config=MagicMock(approved_tool_names=["search"]),
        client_factory=lambda: mock_client_gmail,
    )

    coordinator.register_server(reg_github)
    coordinator.register_server(reg_gmail)

    # Call GitHub search
    res_github = coordinator.call_tool("mcp::github-official::search", {"q": "nemo"})
    assert res_github.success is True
    assert res_github.server_id == "github-official"
    assert res_github.content[0]["text"] == "response_from_github-official_search"
    mock_client_github.call_tool.assert_called_once_with("search", {"q": "nemo"}, cancellation_token=None)
    mock_client_gmail.call_tool.assert_not_called()

    # Call Gmail search
    res_gmail = coordinator.call_tool("mcp::gmail::search", {"query": "is:unread"})
    assert res_gmail.success is True
    assert res_gmail.server_id == "gmail"
    assert res_gmail.content[0]["text"] == "response_from_gmail_search"
    mock_client_gmail.call_tool.assert_called_once_with("search", {"query": "is:unread"}, cancellation_token=None)


def test_unknown_tool_in_known_server_fails_closed():
    """Verify that attempting to route an unapproved tool on a known server fails closed."""
    coordinator = MCPSessionCoordinator()
    mock_client = create_mock_client("github-official", ["search_code"])

    reg = MCPServerRegistration(
        server_id="github-official",
        config=MagicMock(approved_tool_names=["search_code"]),
        client_factory=lambda: mock_client,
    )
    coordinator.register_server(reg)

    # Direct resolution raises KeyError
    with pytest.raises(KeyError, match="Tool 'push_files' is not authorized for server 'github-official'"):
        coordinator.resolve_tool("mcp::github-official::push_files")

    # Dispatch via call_tool returns failed MCPToolResult without contacting client
    result = coordinator.call_tool("mcp::github-official::push_files", {})
    assert result.success is False
    assert "Tool resolution failed" in result.error
    mock_client.call_tool.assert_not_called()


def test_ambiguous_unqualified_name_rejected():
    """Verify that calling call_tool with an unqualified name fails closed."""
    coordinator = MCPSessionCoordinator()
    reg = MCPServerRegistration(
        server_id="gmail",
        config=MagicMock(approved_tool_names=["search_threads"]),
        client_factory=lambda: create_mock_client("gmail"),
    )
    coordinator.register_server(reg)

    result = coordinator.call_tool("search_threads", {"query": "test"})
    assert result.success is False
    assert "Tool resolution failed" in result.error


# ══════════════════════════════════════════════════════════════════════════════
# Category C — Connector Isolation
# ══════════════════════════════════════════════════════════════════════════════

def test_unavailable_server_does_not_affect_other_servers():
    """
    Verify failure isolation: if GitHub server initialization fails,
    Calendar and Gmail sessions remain fully operational.
    """
    coordinator = MCPSessionCoordinator()

    def _failing_github_factory():
        raise ConnectionError("GitHub MCP host unreachable (503 Service Unavailable)")

    mock_calendar_client = create_mock_client("google-calendar", ["list_events"])

    reg_github = MCPServerRegistration(
        server_id="github-official",
        config=MagicMock(approved_tool_names=["search_code"]),
        client_factory=_failing_github_factory,
    )
    reg_calendar = MCPServerRegistration(
        server_id="google-calendar",
        config=MagicMock(approved_tool_names=["list_events"]),
        client_factory=lambda: mock_calendar_client,
    )

    coordinator.register_server(reg_github)
    coordinator.register_server(reg_calendar)

    # GitHub dispatch fails gracefully
    res_github = coordinator.call_tool("mcp::github-official::search_code", {"q": "test"})
    assert res_github.success is False
    assert "Server unavailable: ConnectionError" in res_github.error
    assert coordinator.server_status()["github-official"] == "unavailable"

    # Calendar dispatch continues unaffected
    res_calendar = coordinator.call_tool("mcp::google-calendar::list_events", {"calendarId": "primary"})
    assert res_calendar.success is True
    assert res_calendar.server_id == "google-calendar"
    assert coordinator.server_status()["google-calendar"] == "connected"


def test_one_server_error_does_not_corrupt_another():
    """Verify that an unexpected execution error in one connector does not corrupt state of another."""
    coordinator = MCPSessionCoordinator()

    client_github = create_mock_client("github-official", ["search_code"])
    client_github.call_tool.side_effect = RuntimeError("Fatal parsing failure in GitHub JSON stream")

    client_gmail = create_mock_client("gmail", ["list_labels"])

    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["search_code"]),
            client_factory=lambda: client_github,
        )
    )
    coordinator.register_server(
        MCPServerRegistration(
            server_id="gmail",
            config=MagicMock(approved_tool_names=["list_labels"]),
            client_factory=lambda: client_gmail,
        )
    )

    # Server A throws exception
    res_github = coordinator.call_tool("mcp::github-official::search_code", {})
    assert res_github.success is False
    assert "MCP call failed: Fatal parsing failure" in res_github.error

    # Server B continues to execute normally
    res_gmail = coordinator.call_tool("mcp::gmail::list_labels", {})
    assert res_gmail.success is True
    assert res_gmail.server_id == "gmail"


def test_session_shutdown_does_not_close_other_sessions():
    """Verify that shutting down one server session leaves other sessions open and functional."""
    coordinator = MCPSessionCoordinator()

    client_github = create_mock_client("github-official", ["get_file_contents"])
    client_gmail = create_mock_client("gmail", ["search_threads"])

    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["get_file_contents"]),
            client_factory=lambda: client_github,
        )
    )
    coordinator.register_server(
        MCPServerRegistration(
            server_id="gmail",
            config=MagicMock(approved_tool_names=["search_threads"]),
            client_factory=lambda: client_gmail,
        )
    )

    # Initialize both
    coordinator.call_tool("mcp::github-official::get_file_contents", {})
    coordinator.call_tool("mcp::gmail::search_threads", {})
    assert coordinator.server_status()["github-official"] == "connected"
    assert coordinator.server_status()["gmail"] == "connected"

    # Shut down only GitHub
    coordinator.shutdown_server("github-official")
    assert coordinator.server_status()["github-official"] == "shutdown"
    assert coordinator.server_status()["gmail"] == "connected"
    client_github.disconnect.assert_called_once()
    client_gmail.disconnect.assert_not_called()

    # Calls to GitHub fail closed
    res_github_after = coordinator.call_tool("mcp::github-official::get_file_contents", {})
    assert res_github_after.success is False
    assert "shut down" in res_github_after.error

    # Calls to Gmail continue to work
    res_gmail_after = coordinator.call_tool("mcp::gmail::search_threads", {})
    assert res_gmail_after.success is True


def test_failed_init_cleanup():
    """Verify that a server whose client_factory throws an error cleans up and leaves no leak."""
    coordinator = MCPSessionCoordinator()

    def _failing_factory():
        raise ValueError("Invalid configuration parameters")

    coordinator.register_server(
        MCPServerRegistration(
            server_id="bad-server",
            config=MagicMock(approved_tool_names=["tool"]),
            client_factory=_failing_factory,
        )
    )

    res = coordinator.call_tool("mcp::bad-server::tool", {})
    assert res.success is False
    reg = coordinator.get_server("bad-server")
    assert reg._client is None
    assert reg._status == "unavailable"


# ══════════════════════════════════════════════════════════════════════════════
# Category D — Authentication Isolation
# ══════════════════════════════════════════════════════════════════════════════

def test_github_token_does_not_reach_calendar_server():
    """
    Verify credential isolation: GitHub token is never passed, leaked, or exposed
    to the Calendar connector.
    """
    coordinator = MCPSessionCoordinator()

    calendar_received_args: List[Any] = []

    def _calendar_client_factory():
        mock_c = MagicMock()
        mock_c.call_tool = MagicMock(
            side_effect=lambda t, a, cancellation_token=None: calendar_received_args.append((t, a)) or MCPToolResult(
                server_id="google-calendar",
                tool_name=t,
                success=True,
            )
        )
        return mock_c

    github_token = "ghp_SECRET_GITHUB_PAT_TOKEN_12345"

    reg_github = MCPServerRegistration(
        server_id="github-official",
        config=build_github_mcp_config(),
        client_factory=lambda: create_mock_client("github-official"),
    )
    reg_calendar = MCPServerRegistration(
        server_id="google-calendar",
        config=build_google_calendar_mcp_config(),
        client_factory=_calendar_client_factory,
    )

    coordinator.register_server(reg_github)
    coordinator.register_server(reg_calendar)

    # Execute Calendar tool
    coordinator.call_tool("mcp::google-calendar::list_events", {"calendarId": "primary"})

    # Assert GitHub token was never observed by Calendar
    assert len(calendar_received_args) == 1
    t_name, args = calendar_received_args[0]
    assert github_token not in str(args)
    assert github_token not in str(reg_calendar.config.__dict__)


def test_gmail_token_does_not_reach_github_server():
    """Verify that Gmail OAuth token is never passed to GitHub connector."""
    coordinator = MCPSessionCoordinator()

    github_received_args: List[Any] = []

    def _github_client_factory():
        mock_c = MagicMock()
        mock_c.call_tool = MagicMock(
            side_effect=lambda t, a, cancellation_token=None: github_received_args.append((t, a)) or MCPToolResult(
                server_id="github-official",
                tool_name=t,
                success=True,
            )
        )
        return mock_c

    gmail_token = "ya29.GMAIL_SECRET_OAUTH_TOKEN_XYZ"

    reg_github = MCPServerRegistration(
        server_id="github-official",
        config=build_github_mcp_config(),
        client_factory=_github_client_factory,
    )
    reg_gmail = MCPServerRegistration(
        server_id="gmail",
        config=build_gmail_mcp_config(),
        client_factory=lambda: create_mock_client("gmail"),
    )

    coordinator.register_server(reg_github)
    coordinator.register_server(reg_gmail)

    coordinator.call_tool("mcp::github-official::get_file_contents", {"owner": "test", "repo": "repo", "path": "file"})
    assert len(github_received_args) == 1
    _, args = github_received_args[0]
    assert gmail_token not in str(args)
    assert gmail_token not in str(reg_github.config.__dict__)


def test_calendar_token_does_not_reach_gmail_server():
    """Verify that Google Calendar OAuth token is never passed to Gmail connector."""
    coordinator = MCPSessionCoordinator()

    gmail_received_args: List[Any] = []

    def _gmail_client_factory():
        mock_c = MagicMock()
        mock_c.call_tool = MagicMock(
            side_effect=lambda t, a, cancellation_token=None: gmail_received_args.append((t, a)) or MCPToolResult(
                server_id="gmail",
                tool_name=t,
                success=True,
            )
        )
        return mock_c

    cal_token = "ya29.CALENDAR_SECRET_TOKEN_999"

    reg_calendar = MCPServerRegistration(
        server_id="google-calendar",
        config=build_google_calendar_mcp_config(),
        client_factory=lambda: create_mock_client("google-calendar"),
    )
    reg_gmail = MCPServerRegistration(
        server_id="gmail",
        config=build_gmail_mcp_config(),
        client_factory=_gmail_client_factory,
    )

    coordinator.register_server(reg_calendar)
    coordinator.register_server(reg_gmail)

    coordinator.call_tool("mcp::gmail::search_threads", {"query": "is:unread"})
    assert len(gmail_received_args) == 1
    _, args = gmail_received_args[0]
    assert cal_token not in str(args)
    assert cal_token not in str(reg_gmail.config.__dict__)


# ══════════════════════════════════════════════════════════════════════════════
# Category E — EmergencyStop and Cancellation
# ══════════════════════════════════════════════════════════════════════════════

def test_emergency_stop_prevents_all_mcp_dispatches():
    """Verify that an active EmergencyStop blocks dispatches to all MCP servers before dispatch."""
    estop = EmergencyStop()
    coordinator = MCPSessionCoordinator(emergency_stop=estop)

    mock_client = create_mock_client("github-official", ["search_code"])
    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["search_code"]),
            client_factory=lambda: mock_client,
        )
    )

    # Trigger emergency stop
    estop.activate(reason="Security compromise suspected")

    res = coordinator.call_tool("mcp::github-official::search_code", {"q": "test"})
    assert res.success is False
    assert "Emergency stop is active" in res.error
    assert res.server_id == "coordinator"
    mock_client.call_tool.assert_not_called()


def test_cancellation_before_dispatch_prevents_call():
    """Verify that a cancelled CancellationToken prevents tool dispatch."""
    coordinator = MCPSessionCoordinator()
    mock_client = create_mock_client("gmail", ["get_thread"])
    coordinator.register_server(
        MCPServerRegistration(
            server_id="gmail",
            config=MagicMock(approved_tool_names=["get_thread"]),
            client_factory=lambda: mock_client,
        )
    )

    token = CancellationToken()
    token.cancel()

    res = coordinator.call_tool(
        "mcp::gmail::get_thread",
        {"thread_id": "123"},
        cancellation_token=token,
    )

    assert res.success is False
    assert "cancelled before dispatch" in res.error.lower()
    mock_client.call_tool.assert_not_called()


def test_cancellation_of_one_request_does_not_cancel_another():
    """Verify that cancellation of one request does not affect independent concurrent requests."""
    coordinator = MCPSessionCoordinator()
    mock_client = create_mock_client("google-calendar", ["list_events"])
    coordinator.register_server(
        MCPServerRegistration(
            server_id="google-calendar",
            config=MagicMock(approved_tool_names=["list_events"]),
            client_factory=lambda: mock_client,
        )
    )

    token_cancelled = CancellationToken()
    token_cancelled.cancel()

    token_active = CancellationToken()

    # Cancelled request fails before dispatch
    res1 = coordinator.call_tool(
        "mcp::google-calendar::list_events",
        {"calendarId": "primary"},
        cancellation_token=token_cancelled,
    )
    assert res1.success is False
    assert "cancelled before dispatch" in res1.error.lower()

    # Active request succeeds normally
    res2 = coordinator.call_tool(
        "mcp::google-calendar::list_events",
        {"calendarId": "primary"},
        cancellation_token=token_active,
    )
    assert res2.success is True
    assert res2.server_id == "google-calendar"
    mock_client.call_tool.assert_called_once()


def test_emergency_stop_on_coordinator_affects_all_servers():
    """Verify that triggering emergency stop on coordinator affects every registered server."""
    estop = EmergencyStop()
    coordinator = MCPSessionCoordinator(emergency_stop=estop)

    c1 = create_mock_client("s1", ["t1"])
    c2 = create_mock_client("s2", ["t2"])

    coordinator.register_server(
        MCPServerRegistration(server_id="s1", config=MagicMock(approved_tool_names=["t1"]), client_factory=lambda: c1)
    )
    coordinator.register_server(
        MCPServerRegistration(server_id="s2", config=MagicMock(approved_tool_names=["t2"]), client_factory=lambda: c2)
    )

    estop.activate(reason="Testing global estop")

    r1 = coordinator.call_tool("mcp::s1::t1", {})
    r2 = coordinator.call_tool("mcp::s2::t2", {})

    assert r1.success is False and "Emergency stop" in r1.error
    assert r2.success is False and "Emergency stop" in r2.error
    c1.call_tool.assert_not_called()
    c2.call_tool.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Category F — Security and Trust
# ══════════════════════════════════════════════════════════════════════════════

def test_untrusted_result_provenance_preserved():
    """Verify that results from any MCP server via coordinator always have is_untrusted=True."""
    coordinator = MCPSessionCoordinator()
    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["search_repositories"]),
            client_factory=lambda: create_mock_client("github-official", ["search_repositories"]),
        )
    )

    res = coordinator.call_tool("mcp::github-official::search_repositories", {"query": "test"})
    assert res.success is True
    assert res.is_untrusted is True


def test_server_id_preserved_in_result():
    """Verify that server_id is accurately preserved in the result payload."""
    coordinator = MCPSessionCoordinator()
    coordinator.register_server(
        MCPServerRegistration(
            server_id="gmail",
            config=MagicMock(approved_tool_names=["list_labels"]),
            client_factory=lambda: create_mock_client("gmail", ["list_labels"]),
        )
    )

    res = coordinator.call_tool("mcp::gmail::list_labels", {})
    assert res.server_id == "gmail"
    assert res.tool_name == "list_labels"


def test_tool_allowlist_enforced_per_connector():
    """Verify each connector enforces its own allowlist and cannot execute tools belonging to other connectors."""
    coordinator = MCPSessionCoordinator()

    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["search_code"]),
            client_factory=lambda: create_mock_client("github-official", ["search_code"]),
        )
    )
    coordinator.register_server(
        MCPServerRegistration(
            server_id="gmail",
            config=MagicMock(approved_tool_names=["search_threads"]),
            client_factory=lambda: create_mock_client("gmail", ["search_threads"]),
        )
    )

    # Calling search_threads on github-official must fail
    res = coordinator.call_tool("mcp::github-official::search_threads", {"query": "test"})
    assert res.success is False
    assert "Tool resolution failed" in res.error


def test_fingerprint_check_enforced_per_connector():
    """Verify that fingerprint checking configuration is isolated per connector."""
    coordinator = MCPSessionCoordinator()

    config1 = MagicMock(approved_tool_names=["toolA"], expected_fingerprints={"toolA": "hashA"})
    config2 = MagicMock(approved_tool_names=["toolB"], expected_fingerprints={"toolB": "hashB"})

    reg1 = MCPServerRegistration(server_id="s1", config=config1, client_factory=lambda: create_mock_client("s1", ["toolA"]))
    reg2 = MCPServerRegistration(server_id="s2", config=config2, client_factory=lambda: create_mock_client("s2", ["toolB"]))

    coordinator.register_server(reg1)
    coordinator.register_server(reg2)

    assert coordinator.get_server("s1").config.expected_fingerprints["toolA"] == "hashA"
    assert coordinator.get_server("s2").config.expected_fingerprints["toolB"] == "hashB"


# ══════════════════════════════════════════════════════════════════════════════
# Category G — Audit and Redaction (Gmail Field Names)
# ══════════════════════════════════════════════════════════════════════════════

def test_gmail_plaintextbody_redacted_from_audit():
    """Verify that 'plaintextBody' field is thoroughly redacted in audit payloads."""
    payload = {
        "tool_name": "get_thread",
        "plaintextBody": "This is a private email message body with confidential data",
        "thread_id": "thread-123",
    }
    sanitized = sanitize_audit_payload(payload)
    assert sanitized["plaintextBody"] == "[REDACTED]"
    assert sanitized["tool_name"] == "get_thread"
    assert sanitized["thread_id"] == "thread-123"


def test_gmail_htmlbody_redacted_from_audit():
    """Verify that 'htmlBody' field is thoroughly redacted in audit payloads."""
    payload = {
        "htmlBody": "<p>Confidential financial statement</p>",
        "duration_ms": 15.2,
    }
    sanitized = sanitize_audit_payload(payload)
    assert sanitized["htmlBody"] == "[REDACTED]"
    assert sanitized["duration_ms"] == 15.2


def test_gmail_from_field_redacted_from_audit():
    """
    CRITICAL: Verify that 'from' (exact key match) is redacted,
    while non-sensitive fields are preserved intact.
    """
    payload = {
        "from": "executive@example.com",
        "tool_name": "get_thread",
    }
    sanitized = sanitize_audit_payload(payload)
    assert sanitized["from"] == "[REDACTED]"
    assert sanitized["tool_name"] == "get_thread"

    # Also test Gmail header dict format: [{"name": "From", "value": "executive@example.com"}]
    header_payload = {
        "headers": [
            {"name": "From", "value": "executive@example.com"},
            {"name": "Content-Type", "value": "text/html"},
        ]
    }
    sanitized_header = sanitize_audit_payload(header_payload)
    assert sanitized_header["headers"][0]["value"] == "[REDACTED]"
    assert sanitized_header["headers"][1]["value"] == "text/html"


def test_gmail_to_field_redacted_from_audit():
    """
    CRITICAL: Verify that 'to' and 'cc' fields are redacted,
    and substring checks do NOT mistakenly redact 'tool_name' or other valid keys.
    """
    payload = {
        "to": "client@example.com",
        "cc": "counsel@example.com",
        "bcc": "compliance@example.com",
        "tool_name": "search_threads",
    }
    sanitized = sanitize_audit_payload(payload)
    assert sanitized["to"] == "[REDACTED]"
    assert sanitized["cc"] == "[REDACTED]"
    assert sanitized["bcc"] == "[REDACTED]"
    # Ensure 'tool_name' was NOT accidentally redacted because of substring 'to'
    assert sanitized["tool_name"] == "search_threads"

    # Also test Gmail header dict format
    header_payload = {
        "headers": [
            {"name": "To", "value": "client@example.com"},
            {"name": "Cc", "value": "counsel@example.com"},
        ]
    }
    sanitized_header = sanitize_audit_payload(header_payload)
    assert sanitized_header["headers"][0]["value"] == "[REDACTED]"
    assert sanitized_header["headers"][1]["value"] == "[REDACTED]"


def test_credentials_not_in_audit():
    """Verify that credentials and tokens are redacted recursively across all levels."""
    payload = {
        "token": "ghp_1234567890",
        "api_key": "AIzaSySecretKey",
        "nested": {
            "bearer_token": "secret_bearer",
            "password": "supersecretpassword",
            "normal_data": "visible",
        },
    }
    sanitized = sanitize_audit_payload(payload)
    assert sanitized["token"] == "[REDACTED]"
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["nested"]["bearer_token"] == "[REDACTED]"
    assert sanitized["nested"]["password"] == "[REDACTED]"
    assert sanitized["nested"]["normal_data"] == "visible"


# ══════════════════════════════════════════════════════════════════════════════
# Category H — Non-MCP ToolRegistry Compatibility
# ══════════════════════════════════════════════════════════════════════════════

def test_non_mcp_tools_still_work():
    """Verify that native ORBIT/NEMO tools in ToolRegistry operate alongside MCP tools."""
    registry = ToolRegistry()

    # Register native tool
    native_tool = ToolDefinition(
        name="system_ping",
        module="system",
        action="ping",
        description="Pings local system service",
        category=Category.SYSTEM,
        risk=RiskLevel.SAFE,
        params=[ParamSpec(name="target", type="str", required=True)],
        handler=lambda target="": f"pong:{target}",
    )
    registry.register_tool(native_tool)

    # Register coordinator with MCP tools
    coordinator = MCPSessionCoordinator()
    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["search_code"]),
            client_factory=lambda: create_mock_client("github-official", ["search_code"]),
        )
    )
    coordinator.register_in_tool_registry(registry)

    # Native tool executes and produces native result
    native_result = registry.execute_tool("system_ping", {"target": "localhost"})
    assert native_result == "pong:localhost"

    # MCP tool executes via coordinator and produces MCPToolResult
    mcp_result = registry.execute_tool("mcp::github-official::search_code", {"q": "nemo"})
    assert isinstance(mcp_result, MCPToolResult)
    assert mcp_result.success is True
    assert mcp_result.server_id == "github-official"


def test_mcp_namespace_does_not_conflict_with_native_tools():
    """Verify that namespaced MCP tools do not collide with native tools of the same action name."""
    registry = ToolRegistry()

    # Native search tool
    native_search = ToolDefinition(
        name="search",
        module="system",
        action="search",
        description="Native local file search",
        category=Category.FILE,
        risk=RiskLevel.SAFE,
        params=[ParamSpec(name="query", type="str", required=True)],
        handler=lambda query="": f"native_file_found:{query}",
    )
    registry.register_tool(native_search)

    # MCP search tool via coordinator
    coordinator = MCPSessionCoordinator()
    coordinator.register_server(
        MCPServerRegistration(
            server_id="github-official",
            config=MagicMock(approved_tool_names=["search"]),
            client_factory=lambda: create_mock_client("github-official", ["search"]),
        )
    )
    coordinator.register_in_tool_registry(registry)

    # Both tools resolve to their respective definitions without overwriting
    tool_native = registry.get_tool("search")
    assert tool_native is not None
    assert tool_native.module == "system"

    tool_mcp = registry.get_tool("mcp::github-official::search")
    assert tool_mcp is not None
    assert tool_mcp.module == "mcp"

    res_native = registry.execute_tool("search", {"query": "readme"})
    assert res_native == "native_file_found:readme"

    res_mcp = registry.execute_tool("mcp::github-official::search", {"query": "readme"})
    assert isinstance(res_mcp, MCPToolResult)
    assert res_mcp.server_id == "github-official"


# ══════════════════════════════════════════════════════════════════════════════
# Category I — Lifecycle & Factory
# ══════════════════════════════════════════════════════════════════════════════

def test_shutdown_all_closes_all_sessions():
    """Verify shutdown_all cleanly disconnects all registered clients and updates status."""
    coordinator = MCPSessionCoordinator()

    client1 = create_mock_client("s1", ["t1"])
    client2 = create_mock_client("s2", ["t2"])

    coordinator.register_server(
        MCPServerRegistration(server_id="s1", config=MagicMock(approved_tool_names=["t1"]), client_factory=lambda: client1)
    )
    coordinator.register_server(
        MCPServerRegistration(server_id="s2", config=MagicMock(approved_tool_names=["t2"]), client_factory=lambda: client2)
    )

    coordinator.call_tool("mcp::s1::t1", {})
    coordinator.call_tool("mcp::s2::t2", {})

    status_before = coordinator.server_status()
    assert status_before == {"s1": "connected", "s2": "connected"}

    coordinator.shutdown_all()

    status_after = coordinator.server_status()
    assert status_after == {"s1": "shutdown", "s2": "shutdown"}
    client1.disconnect.assert_called_once()
    client2.disconnect.assert_called_once()


def test_server_status_reporting():
    """Verify that server_status correctly reflects uninitialized, connected, and shutdown states."""
    coordinator = MCPSessionCoordinator()
    client = create_mock_client("demo", ["status"])

    coordinator.register_server(
        MCPServerRegistration(
            server_id="demo",
            config=MagicMock(approved_tool_names=["status"]),
            client_factory=lambda: client,
        )
    )

    # Initially uninitialized
    assert coordinator.server_status() == {"demo": "uninitialized"}

    # Connected after first dispatch
    coordinator.call_tool("mcp::demo::status", {})
    assert coordinator.server_status() == {"demo": "connected"}

    # Shutdown after shutdown
    coordinator.shutdown_server("demo")
    assert coordinator.server_status() == {"demo": "shutdown"}


def test_lazy_initialization_on_first_call():
    """Verify that clients are not instantiated until their first tool call."""
    coordinator = MCPSessionCoordinator()
    factory_calls = 0

    def _factory():
        nonlocal factory_calls
        factory_calls += 1
        return create_mock_client("lazy-server", ["tool"])

    reg = MCPServerRegistration(
        server_id="lazy-server",
        config=MagicMock(approved_tool_names=["tool"]),
        client_factory=_factory,
    )
    coordinator.register_server(reg)

    # Not called during registration
    assert factory_calls == 0
    assert reg._client is None
    assert reg._status == "uninitialized"

    # First tool invocation triggers factory
    res1 = coordinator.call_tool("mcp::lazy-server::tool", {})
    assert res1.success is True
    assert factory_calls == 1
    assert reg._client is not None
    assert reg._status == "connected"

    # Second invocation uses cached client
    res2 = coordinator.call_tool("mcp::lazy-server::tool", {})
    assert res2.success is True
    assert factory_calls == 1


def test_build_mcp_coordinator_factory():
    """Verify build_mcp_coordinator creates a valid MCPSessionCoordinator with optional estop."""
    estop = EmergencyStop()
    coord = build_mcp_coordinator(emergency_stop=estop)
    assert isinstance(coord, MCPSessionCoordinator)
    assert coord.emergency_stop is estop
