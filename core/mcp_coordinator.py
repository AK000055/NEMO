"""
core/mcp_coordinator.py
=======================
NEMO Phase 26H — Multi-MCP Session Coordinator and Tool Namespace Routing.

Manages multiple independent MCP server sessions (stdio, GitHub, Calendar, Gmail).
Each server retains its own authentication, endpoint, allowlist, and fingerprint boundaries.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from core.mcp_client import MCPToolResult

_log = logging.getLogger("nemo.mcp_coordinator")


@dataclass
class MCPServerRegistration:
    """Registration entry for one MCP server."""
    server_id: str
    config: Any  # MCPHttpServerConfig or MCPServerConfig (stdio)
    client_factory: Callable  # returns MCPHttpClientSync or MCPClientSync
    _client: Any = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _status: str = field(default="uninitialized", init=False)  # uninitialized, connected, unavailable, shutdown

    def __post_init__(self) -> None:
        if not self.server_id or not isinstance(self.server_id, str):
            raise ValueError(f"Invalid server_id: {self.server_id!r}")


class MCPSessionCoordinator:
    """
    Central registry for MCP server sessions.

    Security properties preserved:
    - Each server retains separate auth, endpoint validation, allowlist, fingerprint
    - Session isolation: failure in one server does not affect others
    - Emergency stop applied before dispatch to any server
    - Tool namespace enforced: mcp::<server_id>::<tool_name>
    """

    def __init__(self, emergency_stop: Optional[Any] = None) -> None:
        self._servers: Dict[str, MCPServerRegistration] = {}
        self._lock = threading.Lock()
        self._emergency_stop = emergency_stop

    @property
    def emergency_stop(self) -> Optional[Any]:
        return self._emergency_stop

    @emergency_stop.setter
    def emergency_stop(self, value: Optional[Any]) -> None:
        self._emergency_stop = value

    def __contains__(self, server_id: str) -> bool:
        with self._lock:
            return server_id in self._servers

    def __len__(self) -> int:
        with self._lock:
            return len(self._servers)

    def register_server(self, registration: MCPServerRegistration) -> None:
        """Register a server. Raises ValueError on duplicate server_id."""
        with self._lock:
            if registration.server_id in self._servers:
                raise ValueError(f"Duplicate MCP server ID: {registration.server_id!r}")
            self._servers[registration.server_id] = registration
            _log.info("mcp.coordinator.registered server_id=%s", registration.server_id)

    def get_server(self, server_id: str) -> MCPServerRegistration:
        """Resolve a server by ID. Raises KeyError if not found."""
        with self._lock:
            if server_id not in self._servers:
                raise KeyError(f"Unknown MCP server: {server_id!r}")
            return self._servers[server_id]

    def parse_tool_namespace(self, namespaced_name: str) -> Tuple[str, str]:
        """
        Parse 'mcp::<server_id>::<tool_name>' into (server_id, tool_name).
        Raises ValueError for malformed or ambiguous namespaces.
        """
        if not isinstance(namespaced_name, str):
            raise ValueError(f"Tool namespace must be a string, got {type(namespaced_name).__name__}")
        parts = namespaced_name.split("::")
        if len(parts) != 3 or parts[0] != "mcp":
            raise ValueError(
                f"Malformed MCP tool namespace: {namespaced_name!r}. "
                "Expected 'mcp::<server_id>::<tool_name>'"
            )
        _, server_id, tool_name = parts
        server_id = server_id.strip()
        tool_name = tool_name.strip()
        if not server_id or not tool_name:
            raise ValueError(
                f"Empty server_id or tool_name in namespace: {namespaced_name!r}"
            )
        return server_id, tool_name

    def resolve_tool(self, namespaced_name: str) -> Tuple[MCPServerRegistration, str]:
        """
        Resolve 'mcp::<server_id>::<tool_name>' to (server_registration, tool_name).
        Fails closed for unknown servers, unknown tools, malformed namespaces.
        No fallback to different server on failure.
        """
        server_id, tool_name = self.parse_tool_namespace(namespaced_name)
        registration = self.get_server(server_id)

        # Check tool allowlist if configured on server config
        if hasattr(registration.config, "approved_tool_names") and registration.config.approved_tool_names is not None:
            if tool_name not in registration.config.approved_tool_names:
                raise KeyError(
                    f"Tool {tool_name!r} is not authorized for server {server_id!r}"
                )

        return registration, tool_name

    def call_tool(
        self,
        namespaced_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
    ) -> MCPToolResult:
        """
        Route a namespaced tool call to the correct connector.
        Checks EmergencyStop before dispatch.
        Checks cancellation before and after dispatch.
        Returns MCPToolResult.
        """
        args = arguments if arguments is not None else {}

        # 1. Check emergency stop (coordinator-level or call-level)
        estop = emergency_stop or self._emergency_stop
        if estop is not None and getattr(estop, "is_active", lambda: False)():
            return MCPToolResult(
                server_id="coordinator",
                tool_name=namespaced_name,
                success=False,
                content=[],
                error="Emergency stop is active — MCP dispatch denied",
                duration_ms=0.0,
            )

        # 2. Check cancellation before dispatch
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            return MCPToolResult(
                server_id="coordinator",
                tool_name=namespaced_name,
                success=False,
                content=[],
                error="Request cancelled before dispatch",
                duration_ms=0.0,
            )

        # 3. Resolve server and tool
        try:
            registration, tool_name = self.resolve_tool(namespaced_name)
        except (KeyError, ValueError) as exc:
            return MCPToolResult(
                server_id="coordinator",
                tool_name=namespaced_name,
                success=False,
                content=[],
                error=f"Tool resolution failed: {exc}",
                duration_ms=0.0,
            )

        # 4. Lazy initialization of server client
        with registration._lock:
            if registration._status == "shutdown":
                return MCPToolResult(
                    server_id=registration.server_id,
                    tool_name=tool_name,
                    success=False,
                    content=[],
                    error=f"Server {registration.server_id!r} is shut down",
                    duration_ms=0.0,
                )
            if registration._client is None:
                try:
                    client = registration.client_factory()
                    if hasattr(client, "connect") and hasattr(client, "is_available"):
                        adapter = getattr(client, "adapter", None)
                        if adapter is not None and not getattr(adapter, "_connected", False):
                            connected = client.connect()
                            if not connected:
                                registration._status = "unavailable"
                                return MCPToolResult(
                                    server_id=registration.server_id,
                                    tool_name=tool_name,
                                    success=False,
                                    content=[],
                                    error="Failed to connect to MCP server",
                                    duration_ms=0.0,
                                )
                    registration._client = client
                    registration._status = "connected"
                except Exception as exc:
                    registration._status = "unavailable"
                    _log.error(
                        "mcp.coordinator.init_failed server_id=%s error=%s",
                        registration.server_id,
                        type(exc).__name__,
                    )
                    return MCPToolResult(
                        server_id=registration.server_id,
                        tool_name=tool_name,
                        success=False,
                        content=[],
                        error=f"Server unavailable: {type(exc).__name__}",
                        duration_ms=0.0,
                    )

        # 5. Delegate to the connector's call_tool
        try:
            result = registration._client.call_tool(
                tool_name,
                args,
                cancellation_token=cancellation_token,
            )
        except Exception as exc:
            _log.error(
                "mcp.coordinator.call_failed server_id=%s tool=%s error=%s",
                registration.server_id,
                tool_name,
                type(exc).__name__,
            )
            return MCPToolResult(
                server_id=registration.server_id,
                tool_name=tool_name,
                success=False,
                content=[],
                error=f"MCP call failed: {exc}",
                duration_ms=0.0,
            )

        # 6. Check cancellation after dispatch
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            return MCPToolResult(
                server_id=registration.server_id,
                tool_name=tool_name,
                success=False,
                content=[],
                error="Operation cancelled",
                duration_ms=getattr(result, "duration_ms", 0.0),
            )

        return result

    def shutdown_server(self, server_id: str) -> None:
        """Shut down a specific server session. Does not affect other sessions."""
        with self._lock:
            registration = self._servers.get(server_id)
        if registration is None:
            return
        with registration._lock:
            if registration._client is not None:
                try:
                    if hasattr(registration._client, "disconnect"):
                        registration._client.disconnect()
                except Exception as exc:
                    _log.warning(
                        "mcp.coordinator.shutdown_error server_id=%s error=%s",
                        server_id,
                        type(exc).__name__,
                    )
                finally:
                    registration._client = None
                    registration._status = "shutdown"
                    _log.info("mcp.coordinator.shutdown server_id=%s", server_id)
            else:
                registration._status = "shutdown"

    def shutdown_all(self) -> None:
        """Shut down all server sessions cleanly. Errors in one do not stop others."""
        with self._lock:
            server_ids = list(self._servers.keys())
        for server_id in server_ids:
            self.shutdown_server(server_id)

    def server_status(self) -> Dict[str, str]:
        """Return status of all registered servers."""
        with self._lock:
            return {sid: reg._status for sid, reg in self._servers.items()}

    def registered_servers(self) -> List[str]:
        """Return list of registered server IDs."""
        with self._lock:
            return list(self._servers.keys())

    def register_in_tool_registry(self, registry: Any) -> List[str]:
        """
        Register all approved tools from all registered servers into a ToolRegistry.
        Tools are registered with namespaced names ('mcp::<server_id>::<tool_name>').
        """
        from core.mcp_client import MCPToolDefinition, register_mcp_tool_in_registry

        registered: List[str] = []
        with self._lock:
            servers = list(self._servers.values())

        for reg in servers:
            approved = getattr(reg.config, "approved_tool_names", [])
            for t_name in approved:
                fp = getattr(reg.config, "expected_fingerprints", {}).get(t_name, "")
                risk_classes = getattr(reg.config, "tool_risk_classes", {})
                risk_class = risk_classes.get(t_name, getattr(reg.config, "risk_class", "read_only"))
                input_schema = getattr(reg.config, "canonical_schemas", {}).get(t_name, {}).get("input_schema", {})
                tool_def = MCPToolDefinition(
                    server_id=reg.server_id,
                    tool_name=t_name,
                    description=f"MCP tool {t_name} on server {reg.server_id}",
                    input_schema=input_schema,
                    fingerprint=fp,
                    approved=True,
                    nemo_risk_class=risk_class,
                )
                register_mcp_tool_in_registry(
                    registry=registry,
                    tool_def=tool_def,
                    client=self,
                    use_server_prefix=True,
                )
                registered.append(f"mcp::{reg.server_id}::{t_name}")

        return registered
