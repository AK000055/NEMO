# NEMO Phase 26D — Secure MCP Client and Tool Integration Implementation Report

## 1. Baseline and Environment

- **Repository**: `C:\Users\LENOVO\orbit`
- **Branch**: `vision-v2`
- **Baseline Commit**: `e489b17` (`phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening`)
- **Python Version**: `3.13.14`
- **Protected Subsystems Verified**:
  - `core/external_api/` untouched (0 diffs)
  - Phase 25D-4I (durable confirmation, dispatch-intent, locking, crash recovery) intact
  - DEV-1.4 (DevelopmentTaskStore, WorkScopeRegistry, LiveAuthHandle, DevIOBroker, ScopeEnforcer, HMAC audit chain) intact
  - Phase 26A (CancellationToken, EmergencyStop, RequestNormalizer) intact
  - Phase 26B (Native Skill execution contracts) intact
  - Phase 26C (LiteLLM adapter PoC) intact
  - AgentController untouched by Phase 26D
  - Untracked user artifacts and tests preserved

---

## 2. SDK Version and Dependency Decision

- **Evaluated Version**: `mcp==2.3.0`
- **Installation Decision**: Optional dependency (managed via `requirements-mcp.txt`, documented in `requirements.txt`).
- **Justification**:
  - `mcp==2.3.0` provides the official Model Context Protocol implementation including both modern v2 client (`mcp.Client`) and stdio transport parameters (`mcp.StdioServerParameters`).
  - Tested against Python 3.13.14 on Windows; resolved cleanly with Pydantic v2 and AnyIO.
  - Fail-soft graceful degradation: `MCPClientAdapter.is_available()` returns `False` when `mcp` is uninstalled, without raising `ImportError` on startup.

---

## 3. Adapter Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│                          NEMO Application Runtime                       │
│                                                                        │
│   ┌─────────────────────┐               ┌──────────────────────────┐   │
│   │    ToolRegistry     │               │   MCPServerConfig        │   │
│   │  (core/tool_registry)│               │  (core/mcp_config)       │   │
│   └──────────┬──────────┘               └────────────┬─────────────┘   │
│              │                                       │                 │
│              │ bridges via register_mcp_tool         │ configures      │
│              ▼                                       ▼                 │
│   ┌─────────────────────┐               ┌──────────────────────────┐   │
│   │   MCPToolWrapper    │──────────────>│      MCPClientSync       │   │
│   │ (conforms to NEMO   │               │ (sync thread & loop mgr) │   │
│   │  ToolDefinition)    │               └────────────┬─────────────┘   │
│   └─────────────────────┘                            │ delegates       │
│                                                      ▼                 │
│                                         ┌──────────────────────────┐   │
│                                         │    MCPClientAdapter      │   │
│                                         │ (async core + security)  │   │
│                                         └────────────┬─────────────┘   │
│                                                      │                 │
│               ┌──────────────────────────────────────┴─────────────┐   │
│               │ Pre-Execution Authorization & Integrity Pipeline   │   │
│               │  1. Cooperative CancellationToken check            │   │
│               │  2. Server Allowlisting check                      │   │
│               │  3. Tool Approval check (approved == True)         │   │
│               │  4. SHA-256 Tool Fingerprint Verification          │   │
│               │  5. JSON Schema Argument Validation                │   │
│               │  6. Sanitized Audit Logging Emission               │   │
│               └──────────────────────┬─────────────────────────────┘   │
└──────────────────────────────────────┼─────────────────────────────────┘
                                       │ stdio subprocess (JSON-RPC)
                                       ▼
                     ┌───────────────────────────────────┐
                     │ Controlled Demo MCP Server        │
                     │ (tests/fixtures/mcp_demo_server)  │
                     │  - Tool: get_demo_status          │
                     │  - Read-only, no side-effects     │
                     └───────────────────────────────────┘
```

---

## 4. Local Stdio Subprocess Lifecycle

- **Subprocess Launch**: Launched via `mcp.client.stdio.stdio_client` using `StdioServerParameters`.
- **Absolute Path Enforcement**: `MCPServerConfig.__post_init__` strictly requires `os.path.isabs(executable)`; relative paths or PATH searching are rejected to prevent binary hijacking.
- **No `shell=True`**: Executable and arguments are passed as discrete token lists directly to the OS process launcher.
- **Teardown & Cleanup**:
  - `MCPClientAdapter.disconnect()` exits the client context manager and tears down streams.
  - `MCPClientSync.disconnect()` safely terminates the background thread and closes the event loop.
  - Verified by `test_no_child_process_leaked_after_shutdown`: 0 orphaned or leaked child processes.

---

## 5. Server Configuration and Allowlisting

- **Configuration Object**: `MCPServerConfig` (`core/mcp_client.py`).
- **Server Allowlisting**: Only configured servers with explicit IDs and pinned parameters are recognized.
- **Tool Allowlist**: `approved_tool_names: list[str]` specifies the exact subset of tools permitted for invocation. Any tool outside this list is immediately rejected with an `mcp.registration.denied_not_allowlisted` audit entry.

---

## 6. Tool Discovery and Fingerprinting Design

- **Discovery Does NOT Authorize**: Tools returned by `list_tools()` are instantiated with `approved=False`. Calling an unapproved tool is blocked before dispatch.
- **Deterministic SHA-256 Fingerprint**:
  Computed over canonical JSON (`sort_keys=True, separators=(",", ":")`):
  ```json
  {
    "annotations": null,
    "description": "Returns NEMO system status for demonstration",
    "inputSchema": {
      "properties": {},
      "title": "get_demo_statusArguments",
      "type": "object"
    },
    "name": "get_demo_status",
    "outputSchema": null
  }
  ```
- **Pinned Digest**: `14923d8e86d770f91fcd6b5e8aaf38a0dcc0180ab181ea8f258df03cab4d0b8f`
- **Tamper Evidence**: Any alteration to tool name, description, schema properties, or annotations alters the SHA-256 hash, causing immediate rejection during `register_approved_tools()` and pre-call integrity checks.

---

## 7. ToolRegistry Integration Point

- **Integration Approach**: Hybrid Option A & Option B.
- **Wiring in `core/tool_registry.py`**:
  1. `Category.MCP = "mcp"` added to the `Category` enum.
  2. `ToolDefinition.handler: Optional[Callable[..., Any]] = None` field added.
  3. `ToolRegistry.execute_tool(name, params)` added to allow executing tools directly through parameter validation and attached callable handlers.
  4. `ToolRegistry.validate_registry()` updated to verify dynamically bound tools with callable handlers.
- **Bridging via `register_mcp_tool_in_registry`**:
  Maps MCP JSON schema properties to NEMO's `ParamSpec` objects, maps risk classes to `RiskLevel`, wraps execution in `MCPToolWrapper`, and registers canonical `ToolDefinition` entries.

---

## 8. Authorization and Confirmation Behavior

- **Pre-execution Authorization**:
  - `tool_name` must be in `_approved_tools`.
  - `tool_def.approved` must be `True`.
  - Stored fingerprint must match `expected_fingerprints`.
  - If any check fails, call returns `MCPToolResult(success=False, error=...)` and emits an `mcp.denial` audit event without contacting the subprocess.
- **Argument Validation**:
  - Validates call arguments against `tool_def.input_schema` using `jsonschema`.
  - Invalid arguments fail closed before dispatch.

---

## 9. Output Trust Handling

- **`MCPToolResult.is_untrusted = True`**: Tool outputs are permanently flagged as untrusted data.
- **No Authority Escalation**: Raw content returned in `MCPToolResult.content` cannot alter internal configuration, change authorization state, or grant permissions.
- **Prompt Injection Resilience**: Verified that hostile strings in tool descriptions or outputs remain passive text strings and cannot trigger nested tool calls.

---

## 10. Audit Coverage

Every lifecycle, discovery, authorization, and execution event emits a sanitized record:
- `mcp.connection.attempt`, `mcp.connection.success`, `mcp.connection.failure`
- `mcp.discovery.attempt`, `mcp.discovery.success`, `mcp.discovery.failure`
- `mcp.registration.approved`, `mcp.registration.denied_not_allowlisted`
- `mcp.fingerprint_mismatch`
- `mcp.invocation.attempt`, `mcp.invocation.success`, `mcp.invocation.failure`
- `mcp.denial`
- `mcp.timeout`
- `mcp.shutdown.attempt`, `mcp.shutdown.complete`

**Secret Sanitization**:
- Deep recursive sanitization of payloads before emitting audit records.
- Keys containing `token`, `secret`, `password`, `key`, `credential`, `auth`, `api_key`, `bearer` are redacted to `"[REDACTED]"`.

---

## 11. Timeout and Cancellation Behavior

- **Cooperative Cancellation**: Integrates with Phase 26A `CancellationToken`. Polled before dispatch and after execution; returns `success=False` with error message upon cancellation.
- **Timeout Enforcement**: Wrapped with `asyncio.wait_for(timeout=timeout_seconds)`. On timeout, an `mcp.timeout` audit event is emitted, and an explicit error result is returned (`success=False`). Never returns success on timeout.

---

## 12. Exact Files Changed

### New Files:
1. `core/mcp_client.py` — Core adapter, data classes, fingerprint computation, audit sanitization, sync thread wrapper, and ToolRegistry bridge.
2. `core/mcp_config.py` — Demo server configuration with pinned SHA-256 fingerprint.
3. `tests/fixtures/mcp_demo_server.py` — Harmless read-only demonstration MCP server.
4. `tests/test_phase26d_mcp_integration.py` — 38 comprehensive tests covering all categories.
5. `requirements-mcp.txt` — Optional pinned dependency `mcp==2.3.0`.
6. `reports/NEMO_Phase26D_Implementation_Report.md` — This report.

### Modified Files:
1. `core/tool_registry.py` — Added `Category.MCP`, `ToolDefinition.handler`, `ToolRegistry.execute_tool()`, and callable handler validation.
2. `requirements.txt` — Added comment referencing optional `requirements-mcp.txt`.

---

## 13. Exact Test Commands and Results

| Suite / Target | Exact Command | Results |
|---|---|---|
| **Full Collection** | `python -B -m pytest --collect-only --no-header -p no:cacheprovider` | **7,533 tests collected in 34.52s** |
| **Phase 26D New Tests** | `python -B -m pytest tests/test_phase26d_mcp_integration.py --no-header -p no:cacheprovider -v` | **38 passed in 15.24s** |
| **Phase 26A + 26B + 26C** | `python -B -m pytest tests/test_phase26a_cancellation.py tests/test_phase26a_request_normalizer.py tests/test_phase26b_native_skills.py tests/test_phase26c_litellm_adapter.py --no-header -p no:cacheprovider` | **70 passed in 14.47s** |
| **ToolRegistry & Skills** | `python -B -m pytest tests/ -k "tool_registry or skill" --no-header -p no:cacheprovider` | **213 passed, 7,320 deselected in 36.76s** |
| **AgentController** | `python -B -m pytest tests/test_agent_controller.py --no-header -p no:cacheprovider` | **29 passed in 11.29s** |
| **DEV-1.4 Suite** | `python -B -m pytest tests/ -k "dev1_4 or dev14" --no-header -p no:cacheprovider` | **129 passed, 7,404 deselected in 34.83s** |
| **Phase 25D & 25C** | `python -B -m pytest tests/ -k "phase25d or phase25c" --no-header -p no:cacheprovider` | **351 passed, 7,182 deselected in 54.48s** |
| **Release Candidate** | `python -B -m pytest tests/test_release_candidate.py --no-header -p no:cacheprovider` | **215 passed in 11.55s** |

---

## 14. Remaining Limitations

1. **Stdio Only in Current Scope**: Current implementation targets local stdio-based MCP servers. HTTP/SSE or remote transports are intentionally excluded from Phase 26D.
2. **Static Allowlisting**: Tool approvals and fingerprints are configured statically. Dynamic runtime approvals (e.g., interactive user confirmation for new MCP tools) require integration with Phase 25D's DurableConfirmationStore in future milestones.
3. **Single Output Content Handling**: MCP results can return multiple content blocks (text, images, embedded resources). Current adapter captures all blocks as raw untrusted dicts in `MCPToolResult.content`, but does not decode binary media.

---

## 15. Confirmation of Protected-State Preservation

- `git diff --cached`: EMPTY (0 staged files).
- `git diff HEAD -- core/external_api/`: EMPTY (0 modifications to external API subsystem).
- Phase 25D-4I, DEV-1.4, Phase 26A/B/C: Intact, 100% passing tests.
- Existing user modifications and untracked files preserved.
- Nothing committed or staged.
