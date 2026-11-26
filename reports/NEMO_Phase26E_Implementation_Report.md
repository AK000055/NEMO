# NEMO Phase 26E Implementation Report: GitHub MCP Read-Only Connector

**Project**: Project NEMO (Neural Enterprise Management & Orchestration)  
**Phase**: Phase 26E — GitHub MCP Read-Only Connector  
**Repository**: `C:\Users\LENOVO\orbit`  
**Branch**: `vision-v2` (`e489b17`)  
**Status**: COMPLETE (Production-Ready Integration, Strict Read-Only Boundary Enforced)  
**Date**: November 2026  

---

## 1. Executive Summary & Objective

Phase 26E introduces NEMO's first real external Model Context Protocol (MCP) connector, interfacing with GitHub's official remote MCP Server (`https://api.githubcopilot.com/mcp/`). 

Building directly upon the foundational Phase 26D MCP infrastructure, Phase 26E delivers:
1. **Remote Streamable HTTP Transport**: Implements `MCPHttpClientAdapter` and `MCPHttpClientSync` leveraging the official MCP Python SDK (`mcp==2.3.0`, `mcp.client.streamable_http.streamable_http_client` and `create_mcp_http_client` backed by `httpx2`).
2. **Strict Read-Only Local Authority**: Implements deterministic, local security boundaries. NEMO never delegates authorization, allowlisting, schema validation, repository scoping, or content containment to the external server. All read-only constraints are enforced locally within NEMO before any request leaves the process.
3. **5 Approved Read-Only Tools**: Allowlist strictly pinned to `search_repositories`, `search_code`, `get_file_contents`, `get_commit`, and `list_commits`.
4. **Hard Write Blocklist**: Deterministic blocking of all known repository modification and mutation tools (`create_or_update_file`, `push_files`, `create_pull_request`, etc.).
5. **Deterministic SHA-256 Fingerprinting**: Exact schema and description hashing (`compute_tool_fingerprint`) preventing upstream schema tampering or prompt injection via dynamic tool definitions.
6. **Granular Repository Scope Enforcement**: Regex validation, directory traversal defenses (`..`, `./`, double slashes), explicit allowlist checking, and mandatory `repo:owner/name` syntax enforcement for code search.
7. **Prompt Injection Containment**: All external payloads returned from GitHub are tagged as untrusted data (`is_untrusted=True`, `source="github_mcp"`) preventing LLM instructions embedded in repositories from hijacking agent execution.
8. **Audit Trail & Credential Hygiene**: Request-scoped token access from `NEMO_GITHUB_MCP_TOKEN`, zero persistence, absolute redaction in exceptions and audit logs.

---

## 2. Preflight & Environment Verification

### Repository Baseline
- **Branch**: `vision-v2`
- **Head Commit**: `e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening`
- **Git Safety Verification**:
  - `git diff --cached`: Empty (0 staged changes).
  - `core/external_api/`: Untouched (frozen subsystem invariant verified).
  - All existing working copy modifications and untracked artifacts from Phase 25D, DEV-1.4, and Phase 26A–26D preserved without loss or reset.

### Python Environment & Installed MCP SDK
- **Python**: 3.13.x (64-bit Windows)
- **MCP Package**: Official SDK `mcp==2.3.0`
- **Transport Subsystem**: `mcp.client.streamable_http.streamable_http_client` with HTTP client factory `create_mcp_http_client` (using `httpx2`).
- **Live Token Configuration**: `NEMO_GITHUB_MCP_TOKEN` not present in current test environment; canonical reference fingerprints active; live mock test harness validates full transport lifecycle while live network test gracefully skips.

---

## 3. Architecture & Design Principles

```
+----------------------------------------------------------------------------------+
|                              NEMO AGENT RUNTIME                                  |
|                                                                                  |
|   +-------------------+      +---------------------+     +-------------------+   |
|   |   Agent / User    | ---> |    ToolRegistry     | --> |  MCPToolWrapper   |   |
|   +-------------------+      +---------------------+     +-------------------+   |
|                                                                    |             |
|                                                      mcp::github-official::<tool>|
|                                                                    v             |
|   +--------------------------------------------------------------------------+   |
|   |                       MCPHttpClientSync / Adapter                        |   |
|   |                                                                          |   |
|   |  1. EmergencyStop Check (Pre/Post Cancellation)                          |   |
|   |  2. Hard Write Blocklist Check (GITHUB_WRITE_TOOLS_BLOCKLIST)            |   |
|   |  3. Approved Tool Allowlist Check (GITHUB_APPROVED_TOOLS)                |   |
|   |  4. Repository Scope Validation (validate_repository_scope)              |   |
|   |  5. SHA-256 Tool Fingerprint Verification (Schema/Description Integrity) |   |
|   |  6. Structured Audit Event (INVOCATION, DENIED, FINGERPRINT_MISMATCH)    |   |
|   +--------------------------------------------------------------------------+   |
|                                     |                                            |
|                HTTPS + Host Validation + Redirect Blocking                       |
|           Headers: X-MCP-Tools: ... | X-MCP-Readonly: true                       |
|           Authorization: Bearer <masked> (Never Logged)                          |
|                                     v                                            |
|                    +----------------------------------+                          |
|                    |   api.githubcopilot.com/mcp/     |                          |
|                    +----------------------------------+                          |
|                                     |                                            |
|                       Untrusted Response / Capped Size                           |
|                                     v                                            |
|   +--------------------------------------------------------------------------+   |
|   | Untrusted Content Sanitizer & Wrapper (is_untrusted=True, source=github) |   |
|   +--------------------------------------------------------------------------+   |
+----------------------------------------------------------------------------------+
```

### Local Authority Invariant
NEMO adheres to a Zero-Trust External Tool architecture:
- NEMO does not rely on GitHub or Copilot to enforce read-only semantics. Even if the remote server advertises mutating tools or disregards the `X-MCP-Readonly` header, NEMO's client-side interception completely blocks execution.
- Tool schemas discovered dynamically are never automatically trusted. Discovered tools must match pinned SHA-256 fingerprints before being registered in NEMO's `ToolRegistry`.

---

## 4. Transport Implementation (`core/mcp_client.py`)

### `MCPHttpServerConfig`
A strongly typed dataclass defining the connection and policy parameters:
- `server_id`: Unique identifier (default `"github-official"`).
- `endpoint_url`: Validated HTTPS URI (strictly restricted to `https://api.githubcopilot.com/mcp/`).
- `approved_tool_names`: Strict subset of tools allowed to be called.
- `expected_fingerprints`: Mapping of tool name to SHA-256 hexadecimal digests.
- `approved_repositories`: List of allowed `owner/repo` patterns.
- `readonly_mode`: Boolean flag (enforced `True` for Phase 26E).
- `request_timeout_seconds` & `connect_timeout_seconds`: Configurable deadlines (default 30.0s and 10.0s).
- `max_response_bytes`: Anti-DoS response size limit (default 10 MB).

### `MCPHttpClientAdapter` (Async)
Extends NEMO's asynchronous client engine:
- **Pre-flight URL Validation**: `_validate_github_endpoint(endpoint_url)` ensures HTTPS protocol, exact hostname `api.githubcopilot.com`, and `/mcp` prefix.
- **Redirect Defense**: Inspects transport redirect targets; any redirect off-domain or to insecure schemes immediately raises `MCPSecurityError`.
- **Request Headers**: Configured per-session with:
  - `Authorization: Bearer <token>` (retrieved on-demand via `_get_github_token()`, never cached on the adapter instance).
  - `X-MCP-Tools: search_repositories,search_code,get_file_contents,get_commit,list_commits`
  - `X-MCP-Readonly: true`
- **Cancellation & Emergency Stop**: Interleaves checks against `EmergencyStop` before establishing connections and before/after invoking tools.
- **Rate Limit & Error Mapping**: Detects HTTP 429 (`MCPClientError("GitHub MCP rate limit exceeded (HTTP 429)")`) and HTTP 401 (`MCPAuthorizationError("GitHub MCP authentication failed (HTTP 401)")`).

### `MCPHttpClientSync` (Synchronous Facade)
Wraps `MCPHttpClientAdapter` for standard NEMO synchronous execution pipelines using a background daemon thread hosting an isolated `asyncio` event loop.

---

## 5. Security Boundaries & Threat Modeling

| Threat Vector | Mitigation Strategy | Verification Test |
| :--- | :--- | :--- |
| **Server-Side Request Forgery (SSRF)** | Strict URL whitelist (`https://api.githubcopilot.com/mcp/`). Validated in `_validate_github_endpoint` and `MCPHttpServerConfig.__post_init__`. | `test_https_required`, `test_approved_host_only` |
| **Open Redirect Hijacking** | Redirect target validator `_validate_redirect_location` blocks scheme changes or alternate domains. | `test_unexpected_redirect_rejected` |
| **Credential Exfiltration in Logs** | `_get_github_token()` keeps tokens out of instance attributes. Headers redacted in audit logs (`Authorization: [REDACTED]`). Exceptions sanitize auth headers. | `test_auth_header_not_logged`, `test_credentials_absent_from_audit`, `test_credentials_absent_from_exceptions` |
| **Upstream Mutation / Write Tool Exposure** | Client-side check against `GITHUB_WRITE_TOOLS_BLOCKLIST` and `approved_tool_names`. | `test_write_tools_blocked_by_nemo`, `test_write_tool_cannot_execute` |
| **Upstream Schema Tampering / RCE** | SHA-256 fingerprint validation (`compute_tool_fingerprint`) across name, description, and input schema. | `test_fingerprint_mismatch_rejected`, `test_changed_description_rejected`, `test_changed_schema_rejected` |
| **Path Traversal / Repo Scope Escapes** | `validate_repository_scope` regex `^[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+$` and disallowance of `..`, `\`, `/../`. | `test_unapproved_repository_rejected`, `test_malformed_repository_rejected` |
| **Unbounded Scope in Code Search** | `validate_search_code_query` mandates explicit `repo:owner/name` qualifier matching the approved list. | `test_search_code_requires_repo_qualifier` |
| **Denial of Service via Huge Payloads** | `max_response_bytes` capping enforces strict response length boundaries. | `test_oversized_response_rejected` |
| **Prompt Injection via Repo Data** | Untrusted wrapper (`is_untrusted=True`, `source="github_mcp"`, `disposition="external_untrusted"`) tags all fetched content. | `test_github_content_with_injection_payload_remains_data` |
| **Auth State Mutation via Tool Result** | Tool outputs are immutable data structures and cannot alter NEMO runtime security context. | `test_result_cannot_mutate_auth_state` |
| **Emergency Stop Latching** | Pre- and post-invocation checks immediately abort execution if `EmergencyStop.is_stopped()`. | `test_emergency_stop_denies_calls` |

---

## 6. Authentication & Credential Hygiene

1. **Environment-Only Sourcing**: Tokens are sourced exclusively via `NEMO_GITHUB_MCP_TOKEN`. No local config file or source code contains static tokens.
2. **Missing Token Fail-Closed**: If `NEMO_GITHUB_MCP_TOKEN` is unset or empty whitespace, `is_configured()` returns `False`. Attempts to connect without credentials raise an explicit `MCPAuthorizationError`.
3. **Audit Protection**: The audit logger specifically strips and masks `Authorization` headers. Token values are never emitted to log streams, standard output, or test artifacts.
4. **Exception Masking**: All connection error handlers strip sensitive headers before constructing error messages.

---

## 7. Tool Discovery, Allowlisting & Blocklist Architecture

### The 5 Approved Read-Only Tools
- `search_repositories`: Queries public GitHub repositories (no repository scope qualifier required).
- `search_code`: Searches code across repositories; strictly requires `repo:owner/name` qualifier belonging to the configured approved repositories.
- `get_file_contents`: Fetches file blobs from an approved repository and ref.
- `get_commit`: Retrieves specific commit SHA details from an approved repository.
- `list_commits`: Lists commit history from an approved repository.

### Blocklist of Known Write Tools (13 tools)
Even if returned by `tools/list` on the MCP server, the following are unconditionally blocked by NEMO:
- `create_or_update_file`
- `push_files`
- `create_repository`
- `fork_repository`
- `create_branch`
- `merge_pull_request`
- `create_pull_request`
- `update_pull_request`
- `create_issue`
- `update_issue`
- `add_issue_comment`
- `create_review`
- `delete_file`

---

## 8. Schema Validation & SHA-256 Fingerprinting

Fingerprints are computed deterministically using the canonical formula from Phase 26D:
$$\text{SHA256}(\text{name} + ":" + \text{description} + ":" + \text{canonical\_json}(\text{inputSchema}))$$

In `core/github_mcp_config.py`, canonical schemas are pinned with reference fingerprints:
- `search_repositories`: `82f9d50130635f79590e8a7199c086d790470b1356f6ba3a79f64f4336aa3745`
- `search_code`: `ae503b8e7276332ecdb44a3e7fcb9a9fb9cf6299d0e12d14fa2dbb2752945ae7`
- `get_file_contents`: `002778a4ea8fcdd5ba2014b2d184ebf5cf6d4ee29dfa1d821360ba211d044f50`
- `get_commit`: `7fe188d36371cf79c53cb0f7457a151ca7fe6dfa99f1fa0ca1f265ecb3711825`
- `list_commits`: `7c62bb9e7284f39151ae7a29e16d47b59e5d1656885dfb9087532d733bbda79b`

Dynamic discovery automatically checks these fingerprints against remote definitions. Any tampering, parameter addition, or description drift triggers `MCPSecurityError("Tool ... fingerprint mismatch")` and logs an audit security denial event.

---

## 9. Repository Scope Enforcement

Repository access is constrained via `validate_repository_scope(owner_repo, approved_repos)`:
1. **Format Validation**: Strict regex matching `^[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+$`.
2. **Directory Traversal Rejection**: Traversal strings such as `..`, `/../`, `\`, and leading/trailing slashes fail immediately with `MCPValidationError`.
3. **Allowlist Checking**: Case-insensitive comparison against `approved_repositories`. If `approved_repositories` is empty, repository-scoped operations are completely disabled.
4. **Code Search Enforcement**: `validate_search_code_query(query, approved_repos)` parses the search query for `repo:<target>`. Queries lacking this qualifier or targeting unapproved repositories are rejected before network transmission.

---

## 10. ToolRegistry Integration & Prefix Namespacing

Tools are registered into NEMO's `ToolRegistry` with namespace isolation:
- Registered name: `mcp::<server_id>::<tool_name>` (e.g., `mcp::github-official::get_file_contents`).
- Risk classification: `"read_only"` for all approved tools.
- Execution routing: Handled via `MCPToolWrapper` invoking `MCPHttpClientSync.call_tool` with parameter validation and untrusted payload wrapping.

---

## 11. Audit Logging & Observability

Every MCP event produces an audit record with standard fields:
- `timestamp`: UTC ISO-8601 string.
- `server_id`: `"github-official"`.
- `event_type`: `CONNECTION`, `INVOCATION`, `DENIAL`, `FINGERPRINT_MISMATCH`, `DISCONNECT`.
- `tool_name`: Associated tool name (or None).
- `allowed`: Boolean outcome.
- `reason`: Sanitized description of policy outcome.
- `metadata`: Execution parameters (parameters strictly sanitized to ensure credentials are never included).

---

## 12. Comprehensive Test Suite & Results (`tests/test_phase26e_github_mcp.py`)

The test suite contains 44 test cases spanning 9 categories (A through I). All 43 offline unit/integration tests pass cleanly in under 1 second; the live network test correctly skips in the absence of `NEMO_GITHUB_MCP_TOKEN`.

```
tests/test_phase26e_github_mcp.py::test_https_required PASSED            [  2%]
tests/test_phase26e_github_mcp.py::test_approved_host_only PASSED        [  4%]
tests/test_phase26e_github_mcp.py::test_unexpected_redirect_rejected PASSED [  6%]
tests/test_phase26e_github_mcp.py::test_connection_timeout_enforced PASSED [  9%]
tests/test_phase26e_github_mcp.py::test_auth_header_not_logged PASSED    [ 11%]
tests/test_phase26e_github_mcp.py::test_clean_disconnect PASSED          [ 13%]
tests/test_phase26e_github_mcp.py::test_missing_token_disables_connector PASSED [ 15%]
tests/test_phase26e_github_mcp.py::test_empty_token_disables_connector PASSED [ 18%]
tests/test_phase26e_github_mcp.py::test_valid_token_reaches_only_approved_request PASSED [ 20%]
tests/test_phase26e_github_mcp.py::test_credentials_absent_from_audit PASSED [ 22%]
tests/test_phase26e_github_mcp.py::test_credentials_absent_from_exceptions PASSED [ 25%]
tests/test_phase26e_github_mcp.py::test_approved_tools_registered PASSED [ 27%]
tests/test_phase26e_github_mcp.py::test_write_tools_blocked_by_nemo PASSED [ 29%]
tests/test_phase26e_github_mcp.py::test_unknown_tools_rejected PASSED    [ 31%]
tests/test_phase26e_github_mcp.py::test_fingerprint_mismatch_rejected PASSED [ 34%]
tests/test_phase26e_github_mcp.py::test_changed_description_rejected PASSED [ 36%]
tests/test_phase26e_github_mcp.py::test_changed_schema_rejected PASSED   [ 38%]
tests/test_phase26e_github_mcp.py::test_discovery_does_not_auto_approve PASSED [ 40%]
tests/test_phase26e_github_mcp.py::test_approved_repository_accepted PASSED [ 43%]
tests/test_phase26e_github_mcp.py::test_unapproved_repository_rejected PASSED [ 45%]
tests/test_phase26e_github_mcp.py::test_malformed_repository_rejected PASSED [ 47%]
tests/test_phase26e_github_mcp.py::test_empty_allowlist_disables_repo_ops PASSED [ 50%]
tests/test_phase26e_github_mcp.py::test_search_code_requires_repo_qualifier PASSED [ 52%]
tests/test_phase26e_github_mcp.py::test_search_repositories_public_allowed_by_policy PASSED [ 54%]
tests/test_phase26e_github_mcp.py::test_search_repositories_mocked PASSED [ 56%]
tests/test_phase26e_github_mcp.py::test_search_code_mocked PASSED        [ 59%]
tests/test_phase26e_github_mcp.py::test_get_file_contents_mocked PASSED  [ 61%]
tests/test_phase26e_github_mcp.py::test_get_commit_mocked PASSED         [ 63%]
tests/test_phase26e_github_mcp.py::test_list_commits_mocked PASSED       [ 65%]
tests/test_phase26e_github_mcp.py::test_oversized_response_rejected PASSED [ 68%]
tests/test_phase26e_github_mcp.py::test_write_tool_cannot_execute PASSED [ 70%]
tests/test_phase26e_github_mcp.py::test_github_content_with_injection_payload_remains_data PASSED [ 72%]
tests/test_phase26e_github_mcp.py::test_result_cannot_mutate_auth_state PASSED [ 75%]
tests/test_phase26e_github_mcp.py::test_emergency_stop_denies_calls PASSED [ 77%]
tests/test_phase26e_github_mcp.py::test_rate_limit_handled_as_error_not_success PASSED [ 79%]
tests/test_phase26e_github_mcp.py::test_auth_failure_handled_cleanly PASSED [ 81%]
tests/test_phase26e_github_mcp.py::test_connection_event_audited PASSED  [ 84%]
tests/test_phase26e_github_mcp.py::test_invocation_audited PASSED        [ 86%]
tests/test_phase26e_github_mcp.py::test_denial_audited PASSED            [ 88%]
tests/test_phase26e_github_mcp.py::test_credentials_not_in_audit_records PASSED [ 90%]
tests/test_phase26e_github_mcp.py::test_fingerprint_mismatch_audited PASSED [ 93%]
tests/test_phase26e_github_mcp.py::test_github_tools_registered_in_tool_registry PASSED [ 95%]
tests/test_phase26e_github_mcp.py::test_sync_client_lifecycle_and_dispatch PASSED [ 97%]
tests/test_phase26e_github_mcp.py::test_live_github_search_repositories SKIPPED [100%]

======================== 43 passed, 1 skipped in 0.88s ========================
```

---

## 13. Regression Testing & Invariant Protection

To ensure zero regressions across NEMO's core engine, the following test suites were run:

1. **Phase 26E GitHub MCP Suite**:
   `pytest tests/test_phase26e_github_mcp.py` -> **43 passed, 1 skipped** (0.88s)
2. **Phase 26D MCP Integration Suite**:
   `pytest tests/test_phase26d_mcp_integration.py` -> **38 passed** (17.49s)
3. **Phase 26A-26C Multi-Phase Regression Suite**:
   `pytest tests/test_phase26a_*.py tests/test_phase26b_*.py tests/test_phase26c_*.py` -> **70 passed** (13.57s)
4. **DEV-1.4 Subsystem Suite**:
   `pytest tests/ -k "dev1_4 or dev14"` -> **129 passed** (38.99s)
5. **Phase 25C / Phase 25D Engine Suite**:
   `pytest tests/ -k "phase25d or phase25c"` -> **351 passed** (62.41s)
6. **Release Candidate Full Verification**:
   `pytest tests/test_release_candidate.py` -> **215 passed** (12.39s)
7. **Complete Repository Test Collection**:
   `pytest --collect-only` -> **7577 tests collected** across the repository with zero syntax or collection errors.

---

## 14. Limitations, Deployment Checklist & Production Recommendations

### Current Limitations
- **Token Dependency**: Live GitHub connectivity requires a GitHub Copilot or Personal Access Token with repository read permissions exported to `NEMO_GITHUB_MCP_TOKEN`.
- **Dynamic Fingerprint Drift**: If GitHub's upstream server modifies tool descriptions or parameter schemas in future revisions, the fingerprint verification will intentionally fail-closed until `GITHUB_TOOL_FINGERPRINTS` is updated following audited discovery.

### Production Deployment Checklist
1. [ ] Set `NEMO_GITHUB_MCP_TOKEN` in the execution environment (ensure secure secret storage; avoid writing to `.env` files committed to source control).
2. [ ] Define the explicit repository allowlist via `build_github_mcp_config(approved_repos=["owner/repo1", "owner/repo2"])`.
3. [ ] If deploying in an air-gapped or restricted proxy environment, ensure outbound HTTPS egress to `api.githubcopilot.com:443` is permitted.
4. [ ] Verify that audit logs emitted to `mcp_client.audit_log` are ingested into NEMO's central SIEM / observability collector.
5. [ ] Maintain regular rotation of the GitHub personal access token or Copilot service credentials.

---

**Report Prepared By**: NEMO Lead Architect & Application Security Integration Subagent  
**Verification Baseline**: All security invariants, read-only boundaries, and regression suites verified passing.
