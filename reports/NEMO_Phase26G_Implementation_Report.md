# NEMO Phase 26G — Gmail Read-Only MCP Integration Report

## 1. Executive Summary

Phase 26G delivers a secure, read-only, opt-in integration for Google's official Gmail Model Context Protocol (MCP) server (`https://gmailmcp.googleapis.com/mcp/v1`), currently in Google Workspace Developer Preview. Building directly upon the Streamable HTTP transport and security architecture established in Phase 26E (GitHub MCP) and Phase 26F (Google Calendar MCP), Phase 26G introduces strict read-only tool allowlisting, write-tool rejection, data-minimization controls, cryptographic schema integrity enforcement, and DPAPI-protected OAuth credential isolation.

### Key Milestones Delivered
- **OAuth & Credential Isolation**: Independent DPAPI-encrypted token storage (`nemo_gmail_mcp_token`) and keyring service (`NEMO_GMAIL_MCP_TOKEN`), strictly partitioned from Google Calendar tokens.
- **Scope Restriction**: Restricted strictly to `https://www.googleapis.com/auth/gmail.readonly`. Write scopes (`gmail.compose`, `gmail.modify`, `gmail.send`, `mail.google.com/`) are permanently blocklisted and fail-closed if encountered.
- **Read-Only Tool Allowlist**: Exactly 3 approved inspection tools (`search_threads`, `get_thread`, `list_labels`). All 12 write, draft, label, delete, and modify tools are blocked at the client adapter level.
- **Untrusted Content & Injection Defenses**: All thread and label content returned from Gmail is permanently tagged `is_untrusted=True`. Text is treated as untrusted external data, wrapped with delimiter boundaries, and barred from modifying authorization states or triggering tool dispatch.
- **Data Minimization & Redaction**: Pagination bounded strictly between default 10 and maximum 50 threads. Message bodies, subjects, snippets, and sender identifiers are redacted from operational audit logs.
- **Comprehensive Verification**: 62 unit and integration tests passing (1 live smoke test skipped due to lack of live preview credentials). Zero regressions across all legacy suites (Phase 26F: 63 passed, Phase 26E: 43 passed, Phase 26D: 38 passed, Phase 26A-26C: 70 passed, DEV-1.4: 129 passed, Phase 25D/C: 351 passed, Release Candidate: 215 passed).

---

## 2. Scope Investigation & Architectural Decision

### 2.1 The `gmail.readonly` vs `gmail.compose` Investigation
During pre-implementation research into Google's Developer Preview Gmail MCP documentation and public developer discussions:
1. Google's documentation for the Gmail MCP server specifies both `https://www.googleapis.com/auth/gmail.readonly` and `https://www.googleapis.com/auth/gmail.compose`.
2. The `gmail.compose` scope is included in Google's samples because the server exposes a `create_draft` tool intended for "Draft, Don't Send" human-in-the-loop email drafting.
3. However, requesting `gmail.compose` grants an OAuth client the capability to create and edit drafts in the user's primary mailbox. In an autonomous agent environment, granting write/compose scopes to an external MCP connector violates the Principle of Least Privilege and NEMO's core security invariants for Phase 26G.

### 2.2 Architectural Decision: Strict Read-Only Scope
NEMO unequivocally enforces `gmail.readonly` only:
- **Scope Requested**: `https://www.googleapis.com/auth/gmail.readonly`.
- **Permanent Blocklist**:
  - `https://www.googleapis.com/auth/gmail.compose`
  - `https://www.googleapis.com/auth/gmail.modify`
  - `https://www.googleapis.com/auth/gmail.send`
  - `https://mail.google.com/`
- **Validation**: Any configuration, token request, or authorization URL generation that includes any write scope fails immediately with `OAuthScopeError`.

### 2.3 Operational Impact & Graceful Degradation
- If a live Google Gmail MCP server instance accepts `gmail.readonly` for read-only tools (`search_threads`, `get_thread`, `list_labels`), read operations function seamlessly.
- If the preview server rejects read operations without `gmail.compose`, NEMO will **not** escalate scopes. Instead, NEMO fails closed with an informative scope error, maintaining zero write privileges.

---

## 3. Endpoint Configuration & Network Security

### 3.1 Network Endpoint Invariants
- **Approved Endpoint**: `https://gmailmcp.googleapis.com/mcp/v1`
- **Transport**: MCP over Streamable HTTP (`MCPHttpClientAdapter`)
- **Protocol Enforcement**: HTTPS strictly enforced. Non-HTTPS schemes raise `MCPSecurityError`.
- **Host Validation**: Host must exactly match `gmailmcp.googleapis.com`. Any other host (including internal or spoofed domains) is rejected.
- **Path Validation**: Path must start with `/mcp`.
- **Redirect Policy**: Redirects must not change domain or protocol. If followed, redirect targets are re-validated against `_validate_gmail_endpoint`.
- **Timeouts**: Connect timeout default 5.0s, request timeout default 15.0s.

---

## 4. Tool Inventory & Risk Classification

### 4.1 Approved Read-Only Tools (Allowlist)
| Tool Name | Action | Risk Class | Canonical Description |
| :--- | :--- | :--- | :--- |
| `search_threads` | Search email threads using Gmail query syntax | `read_only` (SAFE) | Search email threads using standard Gmail search query syntax with bounded pagination. |
| `get_thread` | Retrieve full email thread by thread ID | `read_only` (SAFE) | Retrieve full email thread contents including message headers and body parts by thread ID. |
| `list_labels` | List all user and system labels | `read_only` (SAFE) | List all user and system labels configured in the user's Gmail mailbox. |

### 4.2 Canonical Schemas and Fingerprints (SHA-256)
Canonical tool schemas are pinned deterministically in `core/gmail_mcp_config.py`. Runtime schema discovery hashes the discovered definition against `GMAIL_TOOL_FINGERPRINTS`:
- `search_threads`: `07ca83cbf0f8b88d306b3bc4f86ef10b808930b91f1a4e12e11894d07d9f7823`
- `get_thread`: `143c1fbdd7dcd698b2a31784247ebdd7b9cecea379483f9710f522b6df589dd9`
- `list_labels`: `a3554743ebdf588663806e00caea2945d9fa74c52086e2cb927bb1226871a2fc`

Any tampering or alteration with the server tool's description, schema, or arguments immediately fails verification and blocks registration.

### 4.3 Blocked Write & Sensitive Tools
The following 12 tools are permanently blocked in `GMAIL_WRITE_TOOLS_BLOCKLIST`:
1. `create_draft`: Outbound content creation.
2. `send_message`: Outbound email transmission.
3. `delete_message`: Irreversible message deletion.
4. `trash_message`: Destructive message deletion.
5. `untrash_message`: State modification.
6. `mark_as_read`: Mailbox metadata modification.
7. `mark_as_unread`: Mailbox metadata modification.
8. `label_message`: Mailbox label modification.
9. `label_thread`: Mailbox label modification.
10. `unlabel_message`: Mailbox label modification.
11. `unlabel_thread`: Mailbox label modification.
12. `list_drafts`: Excluded because draft bodies contain sensitive outbound, unsent text.

---

## 5. Search & Pagination Safety

### 5.1 Search Query Validation (`validate_gmail_search_query`)
- **Length Constraint**: Search queries are limited to 500 characters. Exceeding queries raise `ValueError`.
- **Query Type**: Query must be a non-empty string.
- **Operator Preservation**: Standard Gmail search operators (`from:`, `to:`, `subject:`, `has:attachment`, `is:unread`, `label:`, `after:`, `before:`) are preserved intact and safely passed as query arguments without escaping or shell evaluation.

### 5.2 Bounded Pagination (`enforce_thread_pagination_limits`)
- **Default Limit**: 10 threads (`DEFAULT_MAX_THREADS`).
- **Maximum Ceiling**: 50 threads (`ABSOLUTE_MAX_THREADS`).
- **Bound Enforcement**: Any requested limit `< 1` or `> 50` is clamped to valid bounds. Requests specifying no limit receive default 10.
- **Data Cap**: Thread content retrieval capped at 100 KB (`MAX_THREAD_CONTENT_BYTES`).

---

## 6. Content Safety & Untrusted Data Protections

### 6.1 Untrusted External Data Boundary
- All data originating from Gmail is categorized as untrusted external content.
- `MCPToolResult.is_untrusted` is permanently set to `True`.
- Inbound email content (subjects, bodies, headers) is treated as raw data.
- NEMO prevents indirect prompt injection: email contents cannot change the execution state, cannot satisfy confirmation gates, and cannot invoke tools.

### 6.2 Attachment Safety
- Gmail MCP integration does not automatically download or open attachments.
- Tools only expose metadata (filename, MIME type, size) if present in thread payload.

### 6.3 Sensitive Field Redaction from Audit Logs
- Operational audit logging redacts sensitive keys: `token`, `secret`, `authorization`, `refresh_token`, `subject`, `body`, `snippet`, `sender`, `recipient`, `message`.
- Audit logs capture event types (`mcp.connection.attempt`, `mcp.tool.call`, `mcp.tool.success`) without leaking PII or email text.

---

## 7. OAuth & Credential Isolation

### 7.1 Separation from Google Calendar MCP
Even though Gmail and Calendar share the Google Cloud OAuth client ID / secret (per Google Workspace agent guidelines), credential identities and tokens are strictly isolated:
- **Keyring Service Name**:
  - Calendar: `NEMO_GOOGLE_CALENDAR_MCP_TOKEN`
  - Gmail: `NEMO_GMAIL_MCP_TOKEN`
- **DPAPI Credential Path**:
  - Calendar: `NEMO_CALENDAR_TOKEN_PATH` (default `.../nemo_calendar_token.bin`)
  - Gmail: `NEMO_GMAIL_TOKEN_PATH` (default `.../gmail_token.bin`)
- **DPAPI Description Entropy**:
  - Calendar: `nemo_google_calendar_token`
  - Gmail: `nemo_gmail_mcp_token`
- **Scope Segregation**:
  - Calendar rejects any scopes mentioning `gmail`.
  - Gmail rejects any scopes mentioning `calendar`.
- **Cross-Authorization Prevention**: Gmail tokens cannot authorize Calendar endpoints, and Calendar tokens cannot authorize Gmail endpoints. Each adapter uses an independent `get_token_fn` and `server_id`.

---

## 8. Test Execution & Verification

### 8.1 Test Suites Executed
```powershell
python -B -m pytest tests/test_phase26g_gmail_mcp.py --no-header -p no:cacheprovider -v
```

### 8.2 Phase 26G Test Category Breakdown
| Category | Category Description | Test Count | Result |
| :--- | :--- | :--- | :--- |
| **Category A** | OAuth Configuration & Authorization Flow | 12 | 12 Passed |
| **Category B** | Network Security & Endpoint Validation | 10 | 10 Passed |
| **Category C** | Tool Discovery & Allowlisting | 8 | 8 Passed |
| **Category D** | Search and Retrieval Safety (Mocked) | 8 | 8 Passed |
| **Category E** | Write Tool & Side-Effect Blocking | 5 | 5 Passed |
| **Category F** | Content Safety & Untrusted Data Protection | 5 | 5 Passed |
| **Category G** | Audit Logging & PII Redaction | 5 | 5 Passed |
| **Category H** | Cancellation & Concurrency Safety | 4 | 4 Passed |
| **Category I** | ToolRegistry Integration & Regression Safety | 6 | 5 Passed, 1 Skipped* |
| **TOTAL** | **Phase 26G Complete Suite** | **63** | **62 Passed, 1 Skipped** |

*\*Note: 1 test skipped is `test_live_gmail_list_labels` which safely skips when live credentials are not present.*

### 8.3 Full Regression Suite Results
| Test Suite / Scope | Command | Passed | Skipped | Failed | Execution Time |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Test Collection** | `pytest --collect-only` | 7704 | 0 | 0 | 41.01s |
| **Phase 26F (Calendar MCP)** | `pytest tests/test_phase26f_calendar_mcp.py` | 63 | 1 | 0 | 1.63s |
| **Phase 26E (GitHub MCP)** | `pytest tests/test_phase26e_github_mcp.py` | 43 | 1 | 0 | 1.44s |
| **Phase 26D (stdio MCP)** | `pytest tests/test_phase26d_mcp_integration.py` | 38 | 0 | 0 | 23.76s |
| **Phase 26A-26C (Core 26)** | `pytest tests/test_phase26a* test_phase26b* test_phase26c*` | 70 | 0 | 0 | 16.13s |
| **DEV-1.4 Subsystem** | `pytest tests/ -k "dev1_4 or dev14"` | 129 | 0 | 0 | 40.47s |
| **Phase 25D/C Subsystem** | `pytest tests/ -k "phase25d or phase25c"` | 351 | 0 | 0 | 62.94s |
| **Release Candidate** | `pytest tests/test_release_candidate.py` | 215 | 0 | 0 | 14.07s |
| **Phase 26G (Gmail MCP)** | `pytest tests/test_phase26g_gmail_mcp.py` | 62 | 1 | 0 | 1.66s |
| **TOTAL AGGREGATE** | | **971** | **3** | **0** | **~3m 23s** |

---

## 9. Security Analysis & Threat Model

### 9.1 Threat Model
1. **Threat**: Indirect prompt injection via email bodies and subject lines attempting to trigger agent execution or tool actions.
   - **Mitigation**: Gmail content is classified permanently as untrusted data (`is_untrusted=True`). It is shielded from parser execution and prompt rewriting.
2. **Threat**: Unauthorized email transmission or draft exfiltration via write tools.
   - **Mitigation**: Write tools (`send_message`, `create_draft`, etc.) are hard-blocked at the MCP adapter level and omitted from registration in `ToolRegistry`.
3. **Threat**: Token cross-contamination between Calendar and Gmail.
   - **Mitigation**: Token stores use separate cryptographic DPAPI description labels, file paths, and keyring service identifiers.
4. **Threat**: Denial of service through massive mailbox dumping.
   - **Mitigation**: Bounded pagination clamps thread queries between 10 and 50 results. Max content capped at 100 KB.
5. **Threat**: PII leakage through debug and operational logs.
   - **Mitigation**: Key redaction strips message bodies, snippets, senders, and subjects prior to audit record emission.

---

## 10. Preservation Confirmation

- **Phase 26D / 26E / 26F Connectors**: GitHub MCP and Calendar MCP verified operational with zero regressions.
- **DEV-1.4 Subsystem**: All 129 tests passed.
- **Phase 25D Concurrency Subsystem**: All 351 tests passed.
- **Frozen Subsystem**: `core/external_api/` untouched (`git diff HEAD -- core/external_api/` is empty).
- **Git Working Tree**: No resets, stashes, or branch switches occurred. All pre-existing modifications and untracked files preserved.

---

## 11. Developer Preview Notes

- Google's official Gmail MCP server (`https://gmailmcp.googleapis.com/mcp/v1`) is part of the Google Workspace Developer Preview Program.
- Requires Google Cloud Console OAuth 2.0 Client configured with application type matching "AI-powered agent".
- Users must export `NEMO_GOOGLE_OAUTH_CLIENT_ID` and `NEMO_GOOGLE_OAUTH_CLIENT_SECRET` to configure the connector.
- Tokens are acquired via loopback PKCE flow and stored encrypted via Windows DPAPI.

---

## 12. Next Milestone Recommendations

1. **Phase 26H: Multi-MCP Session Coordinator & Tool Namespace Routing (Capstone Milestone)**:
   - Harmonize concurrent MCP connectors (stdio tools, GitHub MCP, Calendar MCP, Gmail MCP) into an integrated routing broker.
   - Manage cross-server emergency stop signals and unified namespace resolution (`mcp::<server_id>::<tool_name>`).
2. **Phase 26G.1: Live Gmail MCP Testing**:
   - Optional live smoke testing once Developer Preview enrollment is provisioned for user credentials.
