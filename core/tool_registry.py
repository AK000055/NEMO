"""
ORBIT — core/tool_registry.py
================================
Centralized registry of all executable ORBIT tools.

Every action that TaskAutomationEngine can dispatch is described here as a
ToolDefinition — including its module, action name, parameter schema, risk
level, category, aliases, and human-readable description.

Architecture
------------
  * ToolDefinition  — immutable dataclass describing one callable tool
  * ToolRegistry    — dict-backed registry with search, validation, listing
  * ORBIT_REGISTRY  — module-level singleton; import and use directly

Integration points
------------------
  TaskAutomationEngine
    └── registry.validate_parameters(tool_name, params)  ← before execution

  main.py CLI
    tools              — list all tools grouped by category
    tool <name>        — inspect one tool definition
    search <query>     — find tools by keyword

Future-ready for
----------------
  * LLM planners that enumerate available tools via registry.to_llm_schema()
  * Autonomous agents that select tools by capability description
  * Dynamic tool registration from plugins / external modules
  * Voice assistant intent → tool mapping
"""
from __future__ import annotations

import importlib
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

_val_log = logging.getLogger("orbit.tool_validation")


# ══════════════════════════════════════════════════════════════════════════════
# Enumerations
# ══════════════════════════════════════════════════════════════════════════════

class RiskLevel(str, Enum):
    SAFE      = "SAFE"       # read-only queries; no UI/system side-effects
    LOW       = "LOW"        # bounded navigation / viewport realization; no consequential activation
    DANGEROUS = "DANGEROUS"  # irreversible/state-mutating local actions or unmapped ops
    CRITICAL  = "CRITICAL"   # system-level (shutdown, restart)


class Category(str, Enum):
    BROWSER    = "browser"
    SYSTEM     = "system"
    FILE       = "file"
    AUTOMATION = "automation"
    AI         = "ai"
    VISION     = "vision"
    CONTEXT    = "context"
    MCP        = "mcp"


# ══════════════════════════════════════════════════════════════════════════════
# Parameter schema helpers
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ParamSpec:
    """Describes one parameter of a tool."""
    name:        str
    type:        str          # "str" | "int" | "float" | "bool"
    required:    bool = True
    default:     Any  = None
    description: str  = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name":        self.name,
            "type":        self.type,
            "required":    self.required,
            "default":     self.default,
            "description": self.description,
        }


# ══════════════════════════════════════════════════════════════════════════════
# ToolDefinition
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class ToolDefinition:
    """
    Full specification for one ORBIT executable tool.

    Fields
    ------
    name         Canonical tool name (must be unique in the registry).
    module       TaskAutomationEngine module key: "browser"|"system"|"file".
    action       Method/function name within the module.
    description  Plain-English explanation of what the tool does.
    category     Logical group (Category enum).
    risk         Risk classification (RiskLevel enum).
    params       List of ParamSpec objects defining accepted parameters.
    aliases      Alternative names / trigger phrases for search.
    examples     Example NL commands that map to this tool.
    tags         Free-form keywords for fuzzy search.
    """
    name:        str
    module:      str
    action:      str
    description: str
    category:    Category
    risk:        RiskLevel
    params:      List[ParamSpec]          = field(default_factory=list)
    aliases:     List[str]               = field(default_factory=list)
    examples:    List[str]               = field(default_factory=list)
    tags:        List[str]               = field(default_factory=list)
    handler:     Optional[Any]           = None

    # ── Convenience ───────────────────────────────────────────────────────────

    def required_params(self) -> List[ParamSpec]:
        return [p for p in self.params if p.required]

    def optional_params(self) -> List[ParamSpec]:
        return [p for p in self.params if not p.required]

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain dict (for LLM schema export, JSON output)."""
        return {
            "name":        self.name,
            "module":      self.module,
            "action":      self.action,
            "description": self.description,
            "category":    self.category.value,
            "risk":        self.risk.value,
            "params":      [p.to_dict() for p in self.params],
            "aliases":     self.aliases,
            "examples":    self.examples,
            "tags":        self.tags,
        }

    def __repr__(self) -> str:
        return (
            f"<ToolDefinition name={self.name!r} "
            f"module={self.module!r} action={self.action!r} "
            f"risk={self.risk.value}>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# ToolRegistry
# ══════════════════════════════════════════════════════════════════════════════

class ToolRegistry:
    """
    Centralized registry of ORBIT executable tools.

    Usage
    -----
        from core.tool_registry import ORBIT_REGISTRY as registry

        tool = registry.get_tool("google_search")
        results = registry.search_tools("browser search")
        registry.list_tools(category="browser")
        ok, errors = registry.validate_parameters("google_search", {"query": "AI"})
    """

    def __init__(self) -> None:
        self._tools: Dict[str, ToolDefinition] = {}
        # alias → canonical name mapping (built lazily)
        self._alias_map: Dict[str, str] = {}
        self._emergency_stop: Optional[Any] = None

    def bind_emergency_stop(self, emergency_stop: Any) -> None:
        """Bind a shared EmergencyStop instance for registry tool handlers."""
        self._emergency_stop = emergency_stop

    @property
    def emergency_stop(self) -> Optional[Any]:
        """Return the shared EmergencyStop instance, if bound."""
        return self._emergency_stop

    # ── Registration ──────────────────────────────────────────────────────────

    def register_tool(self, tool: ToolDefinition) -> None:
        """Add a ToolDefinition to the registry."""
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is already registered.")
        self._tools[tool.name] = tool
        # Register canonical name as its own alias
        self._alias_map[tool.name.lower()] = tool.name
        for alias in tool.aliases:
            key = alias.lower().strip()
            if key and key not in self._alias_map:
                self._alias_map[key] = tool.name

    # ── Retrieval ─────────────────────────────────────────────────────────────

    def get_tool(self, name: str) -> Optional[ToolDefinition]:
        """
        Return a ToolDefinition by exact name or alias.
        Returns None if not found.
        """
        key = name.lower().strip()
        canonical = self._alias_map.get(key)
        if canonical:
            return self._tools.get(canonical)
        return None

    def get_action_risk(
        self,
        action_name: str,
        module: Optional[str] = None,
    ) -> RiskLevel:
        """
        Look up the RiskLevel for *action_name* (optionally scoped by *module*).

        Security invariant (Phase 26I M1.1): unmapped or unknown actions MUST
        fail closed to RiskLevel.DANGEROUS, never RiskLevel.SAFE.
        """
        raw = (action_name or "").strip()
        if not raw:
            return RiskLevel.DANGEROUS

        candidates: List[str] = [raw]
        if module:
            mod = module.strip()
            if mod:
                candidates.insert(0, f"{mod}::{raw}")
        if "." in raw and "::" not in raw:
            candidates.append(raw.replace(".", "::", 1))

        for cand in candidates:
            tool = self.get_tool(cand)
            if tool is not None:
                return tool.risk

        norm_action = raw.lower()
        norm_module = (module or "").strip().lower()
        for tool in self._tools.values():
            if tool.action.lower() == norm_action:
                if not norm_module or tool.module.lower() == norm_module:
                    return tool.risk

        # Fail closed for unmapped actions
        return RiskLevel.DANGEROUS

    # ── Search ────────────────────────────────────────────────────────────────

    def search_tools(
        self,
        query: str,
        category: Optional[str] = None,
        risk: Optional[str] = None,
        limit: int = 10,
    ) -> List[ToolDefinition]:
        """
        Fuzzy keyword search across name, description, aliases, tags, examples.

        Args:
            query:    Free-form search string.
            category: Optional Category value to filter by.
            risk:     Optional RiskLevel value to filter by.
            limit:    Max results to return.

        Returns:
            List of matching ToolDefinitions, scored by relevance (best first).
        """
        tokens = re.findall(r"\w+", query.lower())
        if not tokens:
            return []

        scored: List[tuple[int, ToolDefinition]] = []

        for tool in self._tools.values():
            # Apply hard filters
            if category and tool.category.value != category.lower():
                continue
            if risk and tool.risk.value != risk.upper():
                continue

            score = self._score(tool, tokens)
            if score > 0:
                scored.append((score, tool))

        scored.sort(key=lambda t: t[0], reverse=True)
        return [t for _, t in scored[:limit]]

    def _score(self, tool: ToolDefinition, tokens: List[str]) -> int:
        """Return a relevance score for *tool* against the given query tokens."""
        score = 0
        searchable = " ".join([
            tool.name,
            tool.description,
            tool.module,
            tool.action,
            tool.category.value,
            " ".join(tool.aliases),
            " ".join(tool.tags),
            " ".join(tool.examples),
        ]).lower()

        for tok in tokens:
            if tok in tool.name.lower():
                score += 4       # name match is most important
            if tok in tool.action.lower():
                score += 3
            if tok in tool.category.value.lower():
                score += 2
            if any(tok in alias.lower() for alias in tool.aliases):
                score += 2
            if any(tok in tag.lower() for tag in tool.tags):
                score += 2
            if tok in tool.description.lower():
                score += 1
            if tok in searchable:
                score += 1       # catch-all
        return score

    # ── Listing ───────────────────────────────────────────────────────────────

    def list_tools(
        self,
        category: Optional[str] = None,
        risk: Optional[str] = None,
    ) -> List[ToolDefinition]:
        """
        Return all registered tools, optionally filtered.

        Args:
            category: Filter by category value string.
            risk:     Filter by risk level string.
        """
        tools = list(self._tools.values())
        if category:
            tools = [t for t in tools if t.category.value == category.lower()]
        if risk:
            tools = [t for t in tools if t.risk.value == risk.upper()]
        return sorted(tools, key=lambda t: (t.category.value, t.name))

    def list_categories(self) -> List[str]:
        """Return distinct category names present in the registry."""
        return sorted({t.category.value for t in self._tools.values()})

    # ── Validation ────────────────────────────────────────────────────────────

    def validate_parameters(
        self, tool_name: str, params: Dict[str, Any]
    ) -> tuple[bool, List[str]]:
        """
        Validate *params* against the tool's parameter schema.

        Returns
        -------
        (True, [])            — all required params present and typed correctly
        (False, [error, …])   — list of validation error messages
        """
        tool = self.get_tool(tool_name)
        if tool is None:
            return False, [f"Tool {tool_name!r} is not registered."]

        errors: List[str] = []
        _TYPE_MAP = {"str": str, "int": int, "float": float, "bool": bool}

        for spec in tool.params:
            if spec.required and spec.name not in params:
                errors.append(f"Missing required parameter: {spec.name!r}")
                continue
            if spec.name in params:
                val = params[spec.name]
                if val is None:
                    if spec.required:
                        # None is never a valid value for a required parameter
                        errors.append(
                            f"Parameter {spec.name!r}: expected {spec.type}, got None"
                        )
                else:
                    expected = _TYPE_MAP.get(spec.type)
                    if expected and not isinstance(val, expected):
                        errors.append(
                            f"Parameter {spec.name!r}: expected {spec.type}, "
                            f"got {type(val).__name__}"
                        )

        return len(errors) == 0, errors

    # ── Execution ─────────────────────────────────────────────────────────────

    def execute_tool(
        self,
        name: str,
        params: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Any:
        """
        Execute a registered tool by name with parameter validation.

        If the tool definition has an attached callable handler (such as an
        approved MCP tool wrapper), dispatches directly to the handler.
        Otherwise, resolves the module handler via standard module mapping.
        """
        tool = self.get_tool(name)
        if tool is None:
            raise ValueError(f"Tool {name!r} is not registered.")

        call_params = dict(params or {})
        call_params.update(kwargs)

        ok, errors = self.validate_parameters(tool.name, call_params)
        if not ok:
            raise ValueError(
                f"Invalid parameters for tool {tool.name!r}: {'; '.join(errors)}"
            )

        if tool.handler is not None and callable(tool.handler):
            return tool.handler(**call_params)

        # Fallback to module resolver if registered
        _MODULE_MAP = {
            "browser":  "modules.browser_automation",
            "file":     "modules.file_manager",
            "system":   "modules.system_control",
        }
        mod_path = _MODULE_MAP.get(tool.module)
        if mod_path:
            mod = importlib.import_module(mod_path)
            handler = getattr(mod, tool.action, None)
            if handler is None:
                for attr in vars(mod).values():
                    if isinstance(attr, type) and hasattr(attr, tool.action):
                        handler = getattr(attr, tool.action, None)
                        break
            if handler is not None and callable(handler):
                return handler(**call_params)

        raise RuntimeError(
            f"No executable handler registered for tool {tool.name!r} (module={tool.module})"
        )

    # ── LLM / agent export ────────────────────────────────────────────────────

    def to_llm_schema(self) -> List[Dict[str, Any]]:
        """
        Export all tools as a list of dicts suitable for LLM function-calling
        schemas (OpenAI function spec style).
        """
        return [t.to_dict() for t in self._tools.values()]

    # ── Startup validation ────────────────────────────────────────────────────

    def validate_registry(
        self,
        *,
        raise_on_error: bool = False,
        silent: bool = False,
    ) -> Dict[str, Any]:
        """
        Validate that every registered tool maps to a real, callable handler.

        For each tool, the method:
          1. Resolves the handler module (e.g. ``modules.file_manager`` for
             module=``"file"``).
          2. Checks that ``getattr(module, action)`` is callable.
          3. Logs ``[TOOL VALIDATION] Verified: <name>``  on success, or
             ``[TOOL VALIDATION][ERROR] Missing handler: <name>`` on failure.

        Args:
            raise_on_error:  If True, raise ``RuntimeError`` when any tool
                             fails validation (useful at startup).
            silent:          If True, suppress all print output (logging still
                             happens at DEBUG / WARNING level).

        Returns:
            ``{"ok": bool, "verified": [str], "errors": [str]}``
        """
        # Module key → Python module path
        # Note: "context" is validated separately (injected via attach_context_engine)
        _MODULE_MAP: Dict[str, str] = {
            "browser":  "modules.browser_automation",
            "file":     "modules.file_manager",
            "system":   "modules.system_control",
        }
        # Context tools are handled by OrbitContextEngine (injected at runtime,
        # not a module-path import) — skip callable check but track as verified.
        _CONTEXT_ACTIONS = {
            "detect_current_activity", "detect_active_project",
            "get_recent_actions",      "summarize_context",
            "suggest_next_actions",    "continue_work",
        }

        verified: List[str] = []
        errors:   List[str] = []

        for tool in self._tools.values():
            mod_path = _MODULE_MAP.get(tool.module)
            label    = f"{tool.module}.{tool.action}  ({tool.name})"

            # Tools with attached executable handler (e.g. MCP-backed tools)
            if tool.handler is not None and callable(tool.handler):
                msg = f"[TOOL VALIDATION] Verified (handler): {label}"
                _val_log.debug(msg)
                if not silent:
                    print(msg)
                verified.append(tool.name)
                continue

            # Context tools are dispatched via OrbitContextEngine (runtime-injected)
            if tool.module == "context" and tool.action in _CONTEXT_ACTIONS:
                msg = f"[TOOL VALIDATION] Verified (context): {label}"
                _val_log.debug(msg)
                if not silent:
                    print(msg)
                verified.append(tool.name)
                continue

            if mod_path is None:
                # Unknown module — skip callable check but warn
                msg = f"[TOOL VALIDATION][WARN]  Unknown module key '{tool.module}': {tool.name}"
                _val_log.warning(msg)
                if not silent:
                    print(msg)
                continue

            try:
                mod = importlib.import_module(mod_path)
            except Exception as exc:
                msg = (
                    f"[TOOL VALIDATION][ERROR] Cannot import '{mod_path}' "
                    f"for tool '{tool.name}': {exc}"
                )
                _val_log.warning(msg)
                if not silent:
                    print(msg)
                errors.append(tool.name)
                continue

            handler = getattr(mod, tool.action, None)

            # For class-based modules, also try the class instance
            if handler is None:
                # Try locating the action on a class (e.g. BrowserAutomation)
                for attr in vars(mod).values():
                    if isinstance(attr, type) and hasattr(attr, tool.action):
                        handler = getattr(attr, tool.action, None)
                        break

            if handler is not None and callable(handler):
                msg = f"[TOOL VALIDATION] Verified: {label}"
                _val_log.debug(msg)
                if not silent:
                    print(msg)
                verified.append(tool.name)
            else:
                msg = f"[TOOL VALIDATION][ERROR] Missing handler: {label}"
                _val_log.warning(msg)
                if not silent:
                    print(msg)
                errors.append(tool.name)

        ok = len(errors) == 0
        if not ok and raise_on_error:
            raise RuntimeError(
                f"ToolRegistry validation failed — {len(errors)} broken tool(s): "
                + ", ".join(errors)
            )
        return {"ok": ok, "verified": verified, "errors": errors}

    # ── Stats ─────────────────────────────────────────────────────────────────

    def stats(self) -> Dict[str, Any]:
        """Return registry statistics."""
        by_cat  = {}
        by_risk = {}
        for t in self._tools.values():
            by_cat[t.category.value]  = by_cat.get(t.category.value, 0) + 1
            by_risk[t.risk.value]     = by_risk.get(t.risk.value, 0) + 1
        return {
            "total":       len(self._tools),
            "by_category": by_cat,
            "by_risk":     by_risk,
        }

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return self.get_tool(name) is not None

    def __repr__(self) -> str:
        return f"<ToolRegistry tools={len(self._tools)}>"


# ══════════════════════════════════════════════════════════════════════════════
# Tool definitions — all ORBIT tools
# ══════════════════════════════════════════════════════════════════════════════

def _build_registry() -> ToolRegistry:
    r = ToolRegistry()

    # ── BROWSER tools ─────────────────────────────────────────────────────────

    r.register_tool(ToolDefinition(
        name        = "google_search",
        module      = "browser",
        action      = "google_search",
        description = "Search Google for a query and open the results page.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("query", "str", required=True,
                                 description="Search terms")],
        aliases     = ["search", "google", "find", "look up", "web search",
                       "search google", "search on google", "search for"],
        examples    = ["search AI news", "google python tutorial",
                       "find latest tech news"],
        tags        = ["search", "google", "web", "query", "internet"],
    ))

    r.register_tool(ToolDefinition(
        name        = "youtube_search",
        module      = "browser",
        action      = "youtube_search",
        description = "Search YouTube for a video and open the results page.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("query", "str", required=True,
                                 description="Video search terms")],
        aliases     = ["youtube", "yt search", "search youtube",
                       "watch", "find video"],
        examples    = ["search DBMS tutorial on youtube",
                       "youtube python course"],
        tags        = ["youtube", "video", "watch", "search", "tutorial"],
    ))

    r.register_tool(ToolDefinition(
        name        = "open_website",
        module      = "browser",
        action      = "open_website",
        description = "Navigate the browser to any URL or website.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("url", "str", required=True,
                                 description="Full URL or bare domain")],
        aliases     = ["open site", "go to", "navigate to", "visit",
                       "open url", "browse to", "open browser",
                       "open chrome", "open edge", "open firefox"],
        examples    = ["open github.com", "go to stackoverflow",
                       "navigate to reddit"],
        tags        = ["browser", "navigate", "url", "website", "open"],
    ))

    r.register_tool(ToolDefinition(
        name        = "open_chatgpt",
        module      = "browser",
        action      = "open_chatgpt",
        description = "Open ChatGPT (chat.openai.com) in the browser.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["chatgpt", "gpt", "chat gpt", "open gpt",
                       "launch chatgpt"],
        examples    = ["open chatgpt", "launch gpt"],
        tags        = ["chatgpt", "ai", "gpt", "openai", "chat"],
    ))

    r.register_tool(ToolDefinition(
        name        = "open_gmail",
        module      = "browser",
        action      = "open_gmail",
        description = "Open Gmail (mail.google.com) in the browser.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["gmail", "email", "open mail", "check mail",
                       "check gmail", "open email"],
        examples    = ["open gmail", "check my email"],
        tags        = ["gmail", "email", "mail", "google"],
    ))

    r.register_tool(ToolDefinition(
        name        = "new_tab",
        module      = "browser",
        action      = "new_tab",
        description = "Open a new browser tab, optionally navigating to a URL.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("url", "str", required=False,
                                 default=None,
                                 description="Optional URL for the new tab")],
        aliases     = ["new tab", "open tab", "tab"],
        examples    = ["open new tab", "new tab github.com"],
        tags        = ["tab", "browser", "new tab"],
    ))

    r.register_tool(ToolDefinition(
        name        = "close_tab",
        module      = "browser",
        action      = "close_tab",
        description = "Close the currently active browser tab.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["close tab", "shut tab"],
        examples    = ["close this tab", "close tab"],
        tags        = ["tab", "browser", "close"],
    ))

    r.register_tool(ToolDefinition(
        name        = "close_browser",
        module      = "browser",
        action      = "close_browser",
        description = "Fully close the browser and end the Playwright session.",
        category    = Category.BROWSER,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["close browser", "quit browser", "exit browser"],
        examples    = ["close browser", "quit chrome"],
        tags        = ["browser", "close", "quit"],
    ))

    # ── SYSTEM tools ──────────────────────────────────────────────────────────

    r.register_tool(ToolDefinition(
        name        = "open_application",
        module      = "system",
        action      = "open_application",
        description = "Launch a desktop application by name (e.g. notepad, calc).",
        category    = Category.SYSTEM,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("app_name", "str", required=True,
                                 description="Executable name or alias")],
        aliases     = ["open app", "launch", "start", "run app",
                       "open", "start app", "launch app"],
        examples    = ["open notepad", "launch calculator",
                       "start discord", "run vscode"],
        tags        = ["app", "launch", "open", "desktop", "application",
                       "exe", "program"],
    ))

    r.register_tool(ToolDefinition(
        name        = "shutdown",
        module      = "system",
        action      = "shutdown",
        description = "Schedule a system shutdown (60-second delay).",
        category    = Category.SYSTEM,
        risk        = RiskLevel.CRITICAL,
        params      = [],
        aliases     = ["shut down", "power off", "turn off pc",
                       "turn off computer"],
        examples    = ["shutdown the computer", "power off"],
        tags        = ["shutdown", "power", "off", "system"],
    ))

    r.register_tool(ToolDefinition(
        name        = "restart",
        module      = "system",
        action      = "restart",
        description = "Schedule a system restart (60-second delay).",
        category    = Category.SYSTEM,
        risk        = RiskLevel.CRITICAL,
        params      = [],
        aliases     = ["reboot", "restart pc", "restart computer"],
        examples    = ["restart the pc", "reboot computer"],
        tags        = ["restart", "reboot", "system", "power"],
    ))

    r.register_tool(ToolDefinition(
        name        = "sleep",
        module      = "system",
        action      = "sleep",
        description = "Put the computer into sleep / hibernate mode.",
        category    = Category.SYSTEM,
        risk        = RiskLevel.DANGEROUS,
        params      = [],
        aliases     = ["hibernate", "suspend", "sleep mode",
                       "sleep computer"],
        examples    = ["sleep", "put computer to sleep"],
        tags        = ["sleep", "hibernate", "suspend", "power"],
    ))

    # ── FILE tools ────────────────────────────────────────────────────────────

    r.register_tool(ToolDefinition(
        name        = "create_folder",
        module      = "file",
        action      = "create_folder",
        description = "Create a new folder / directory at the given path.",
        category    = Category.FILE,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("folder_path", "str", required=True,
                                 description="Path for the new folder")],
        aliases     = ["mkdir", "make folder", "new folder",
                       "create directory", "make directory"],
        examples    = ["create folder projects",
                       "make folder D:/backup/reports"],
        tags        = ["folder", "directory", "create", "mkdir", "new"],
    ))

    r.register_tool(ToolDefinition(
        name        = "delete_file",
        module      = "file",
        action      = "delete_file",
        description = "Delete a file at the given path. Irreversible.",
        category    = Category.FILE,
        risk        = RiskLevel.DANGEROUS,
        params      = [ParamSpec("file_path", "str", required=True,
                                 description="Path to the file to delete")],
        aliases     = ["remove file", "erase file", "delete"],
        examples    = ["delete temp.txt", "remove old_report.pdf"],
        tags        = ["delete", "remove", "file", "erase"],
    ))

    r.register_tool(ToolDefinition(
        name        = "move_file",
        module      = "file",
        action      = "move_file",
        description = "Move or rename a file from source to destination.",
        category    = Category.FILE,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("src", "str", required=True,
                      description="Source file path"),
            ParamSpec("dst", "str", required=True,
                      description="Destination path"),
        ],
        aliases     = ["move", "mv", "cut paste", "rename"],
        examples    = ["move report.pdf to D:/backup",
                       "rename old.txt to new.txt"],
        tags        = ["move", "rename", "file", "cut", "paste"],
    ))

    r.register_tool(ToolDefinition(
        name        = "list_directory",
        module      = "file",
        action      = "list_directory",
        description = "List files and subdirectories in a directory.",
        category    = Category.FILE,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("path", "str", required=False,
                                 default=".",
                                 description="Directory path (default: '.')")],
        aliases     = ["ls", "dir", "list files", "show files",
                       "list folder", "show directory"],
        examples    = ["list directory", "show files in D:/projects",
                       "ls"],
        tags        = ["list", "directory", "files", "ls", "dir", "show"],
    ))

    r.register_tool(ToolDefinition(
        name        = "read_file",
        module      = "file",
        action      = "read_file",
        description = "Read and return the text contents of a file.",
        category    = Category.FILE,
        risk        = RiskLevel.SAFE,
        params      = [ParamSpec("path", "str", required=True,
                                 description="Path to the file to read")],
        aliases     = ["read", "open file", "show file", "cat"],
        examples    = ["read file notes.txt", "show file D:/log.txt"],
        tags        = ["read", "file", "open", "text", "content"],
    ))

    r.register_tool(ToolDefinition(
        name        = "write_file",
        module      = "file",
        action      = "write_file",
        description = "Write text content to a file (creates file and parent dirs if needed).",
        category    = Category.FILE,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("path",    "str", required=True,
                      description="Destination file path"),
            ParamSpec("content", "str", required=True,
                      description="Text content to write"),
        ],
        aliases     = ["write", "save file", "create file"],
        examples    = ["write file notes.txt with content Hello"],
        tags        = ["write", "file", "save", "create", "text"],
    ))

    r.register_tool(ToolDefinition(
        name        = "copy_file",
        module      = "file",
        action      = "copy",
        description = "Copy a file from source to destination.",
        category    = Category.FILE,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("src", "str", required=True,
                      description="Source file path"),
            ParamSpec("dst", "str", required=True,
                      description="Destination path"),
        ],
        aliases     = ["copy", "cp", "duplicate file"],
        examples    = ["copy report.pdf to D:/backup"],
        tags        = ["copy", "duplicate", "file", "backup"],
    ))

    # ── CONTEXT ENGINE tools ──────────────────────────────────────────────────
    # These are dispatched via OrbitContextEngine.attach_context_engine().
    # Registering them here ensures the LLM planner and AgentPlanner both see
    # them as valid tools — preventing fallback to Vision for context queries.

    r.register_tool(ToolDefinition(
        name        = "context_activity",
        module      = "context",
        action      = "detect_current_activity",
        description = (
            "Detect what the user is currently doing — returns the active app, "
            "task description, content type (code_editor/browser/terminal), "
            "and a confidence score."
        ),
        category    = Category.CONTEXT,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = [
            "what am i doing", "what are you doing", "current activity",
            "what is happening", "what am i up to", "detect activity",
        ],
        examples    = ["what am i doing", "what is happening"],
        tags        = ["context", "activity", "current", "doing", "detect"],
    ))

    r.register_tool(ToolDefinition(
        name        = "context_project",
        module      = "context",
        action      = "detect_active_project",
        description = (
            "Identify the active coding project from the window title or browser URL. "
            "Returns project name, path, language, and confidence."
        ),
        category    = Category.CONTEXT,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = [
            "what project am i working on", "what project am i on",
            "active project", "current project", "what am i working on",
            "which project", "what project", "detect project",
        ],
        examples    = ["what project am i working on", "detect project"],
        tags        = ["context", "project", "working", "active", "detect"],
    ))

    r.register_tool(ToolDefinition(
        name        = "context_history",
        module      = "context",
        action      = "get_recent_actions",
        description = (
            "Return a list of the user's most recent ORBIT commands and actions, "
            "newest first. Useful for reviewing what was done recently."
        ),
        category    = Category.CONTEXT,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("n", "int", required=False, default=10,
                      description="Number of recent actions to return (default 10)"),
        ],
        aliases     = [
            "what have i been doing", "recent actions", "recent commands",
            "last actions", "what did i do", "command history",
            "what have i done", "show history", "show recent",
        ],
        examples    = ["what have i been doing", "show history"],
        tags        = ["context", "history", "recent", "actions", "commands"],
    ))

    r.register_tool(ToolDefinition(
        name        = "context_summary",
        module      = "context",
        action      = "summarize_context",
        description = (
            "Generate a full situational-awareness summary: active app, project, "
            "recent commands, memory preferences, and next-action suggestions."
        ),
        category    = Category.CONTEXT,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = [
            "summarize my current context", "summarize context",
            "context summary", "what is my context", "full context",
            "describe my context", "awareness", "situation",
        ],
        examples    = ["summarize my current context", "context summary"],
        tags        = ["context", "summary", "summarize", "awareness", "situation"],
    ))

    r.register_tool(ToolDefinition(
        name        = "context_suggest",
        module      = "context",
        action      = "suggest_next_actions",
        description = (
            "Suggest the next best actions based on current context, memory, "
            "routine patterns, and the last plan result. Returns up to 5 suggestions."
        ),
        category    = Category.CONTEXT,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = [
            "what should i do next", "what should i do", "next steps",
            "what next", "suggest next", "what to do next",
            "recommendations", "suggest actions", "what can i do",
        ],
        examples    = ["what should i do next", "suggest next steps"],
        tags        = ["context", "suggest", "next", "actions", "recommendations"],
    ))

    r.register_tool(ToolDefinition(
        name        = "context_continue",
        module      = "context",
        action      = "continue_work",
        description = (
            "Resume or continue the user's current work session. Returns an enriched "
            "planner context dict with project, recent commands, and memory preferences "
            "so the next plan can pick up seamlessly."
        ),
        category    = Category.CONTEXT,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = [
            "continue my work", "continue working", "resume my work",
            "resume work", "pick up where i left off", "resume",
            "continue", "keep working",
        ],
        examples    = ["continue my work", "resume work"],
        tags        = ["context", "continue", "resume", "work", "session"],
    ))

    # ── VISION tools ──────────────────────────────────────────────────────────

    r.register_tool(ToolDefinition(
        name        = "vision_capture",
        module      = "vision",
        action      = "capture_screen",
        description = "Capture the current desktop screenshot and save it to a temp file.",
        category    = Category.VISION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("monitor", "int", required=False, default=1,
                      description="Monitor index (1=primary, 0=all)"),
        ],
        aliases     = ["screenshot", "capture screen", "take screenshot",
                       "snap screen", "screen capture"],
        examples    = ["take a screenshot", "capture the screen"],
        tags        = ["screenshot", "capture", "screen", "image", "vision"],
    ))

    r.register_tool(ToolDefinition(
        name        = "vision_ocr",
        module      = "vision",
        action      = "extract_text",
        description = "Run OCR on the current screen and return all detected text blocks with confidence scores.",
        category    = Category.VISION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("min_confidence", "float", required=False, default=0.3,
                      description="Minimum OCR confidence to keep (0.0–1.0)"),
        ],
        aliases     = ["ocr", "read screen", "read this error", "extract text",
                       "what does it say", "read the screen", "read text"],
        examples    = ["read this error", "extract text from screen", "ocr the screen"],
        tags        = ["ocr", "text", "read", "extract", "vision", "screen"],
    ))

    r.register_tool(ToolDefinition(
        name        = "vision_windows",
        module      = "vision",
        action      = "list_windows",
        description = "List all currently visible desktop windows with titles and dimensions.",
        category    = Category.VISION,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["list windows", "list open windows", "what windows are open",
                       "show windows", "show open apps", "open windows"],
        examples    = ["list open windows", "what windows are open", "show windows"],
        tags        = ["windows", "list", "apps", "open", "desktop", "vision"],
    ))

    r.register_tool(ToolDefinition(
        name        = "vision_find",
        module      = "vision",
        action      = "find_text_on_screen",
        description = "Search the screen via OCR for a specific text string and return its location.",
        category    = Category.VISION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("query", "str", required=True,
                      description="Text string to locate on screen"),
            ParamSpec("case_sensitive", "bool", required=False, default=False,
                      description="Case-sensitive matching"),
        ],
        aliases     = ["find text", "find on screen", "locate text", "where is",
                       "find the", "locate"],
        examples    = ["find text github", "locate the search bar",
                       "where is the download button"],
        tags        = ["find", "locate", "text", "search", "screen", "vision"],
    ))

    r.register_tool(ToolDefinition(
        name        = "vision_click",
        module      = "vision",
        action      = "click_text",
        description = (
            "[DANGEROUS] Locate text on screen via OCR and move the mouse to click it. "
            "Enforces confidence threshold, ambiguity checks, and click cooldown."
        ),
        category    = Category.VISION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("query", "str", required=True,
                      description="Text to locate and click"),
            ParamSpec("force", "bool", required=False, default=False,
                      description="If True, click first match even if multiple exist"),
        ],
        aliases     = ["click", "click on", "press the", "click the",
                       "click text", "click button"],
        examples    = ["click the search bar", "click search", "press OK"],
        tags        = ["click", "press", "interact", "ui", "mouse", "vision"],
    ))

    r.register_tool(ToolDefinition(
        name        = "vision_summarize",
        module      = "vision",
        action      = "summarize_screen",
        description = "Capture and OCR the current screen, then produce a heuristic summary of visible content.",
        category    = Category.VISION,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["what is on screen", "what's on screen", "summarize screen",
                       "what do you see", "describe screen", "describe what you see",
                       "describe the screen", "what can you see"],
        examples    = ["what is on screen", "summarize this page",
                       "describe what you see"],
        tags        = ["summarize", "describe", "screen", "vision", "what"],
    ))

    # ── UIA tools (Phase 27A / Phase 27B.1 Worker Engine) ──────────────────

    def _make_uia_engine(kwargs: Dict[str, Any]):
        from core.uia_adapter import UIAAdapter
        from core.uia_engine import UIAInteractionEngine

        estop = kwargs.get("emergency_stop") if kwargs.get("emergency_stop") is not None else r.emergency_stop
        approved_apps = kwargs.get("approved_app_names")
        if "backend" in kwargs and kwargs["backend"] is not None:
            adapter = UIAAdapter(
                emergency_stop=estop,
                backend=kwargs["backend"],
                approved_app_names=approved_apps,
            )
            return UIAInteractionEngine(
                adapter=adapter,
                emergency_stop=estop,
                approved_app_names=approved_apps,
            )
        return UIAInteractionEngine(
            worker_client=kwargs.get("worker_client"),
            emergency_stop=estop,
            approved_app_names=approved_apps,
        )

    def _require_uia_confirmation(
        action: str,
        hwnd: int,
        kwargs: Dict[str, Any],
        recomputed_fp: str,
    ) -> str:
        """Fail-closed durable-only confirmation gate for consequential UIA tool handlers."""
        import hmac
        from core.uia_adapter import UIASecurityError

        token_val = kwargs.get("confirmation_token") or kwargs.get("binding_id")
        if not token_val:
            raise PermissionError(
                f"UIA tool '{action}' requires a valid durable confirmation_token / binding_id"
            )

        expected_fp = kwargs.get("operation_fingerprint")
        if expected_fp is not None and not hmac.compare_digest(str(expected_fp), recomputed_fp):
            raise UIASecurityError(
                f"UIA tool '{action}' operation fingerprint mismatch after element resolution"
            )

        plan_id = kwargs.get("plan_id")
        step_id = kwargs.get("step_id")
        if not (plan_id and step_id):
            raise PermissionError(
                f"UIA tool '{action}' requires plan_id and step_id with durable confirmation token"
            )

        from core.durable_confirmation_store import (
            ConsumeOutcome,
            DurableConfirmationStore,
        )
        store = kwargs.get("confirmation_store") or DurableConfirmationStore()
        outcome = store.consume(
            binding_id=str(token_val),
            plan_id=str(plan_id),
            step_id=str(step_id),
            operation_fingerprint=recomputed_fp,
        )
        if outcome == ConsumeOutcome.FINGERPRINT_MISMATCH:
            raise UIASecurityError(
                f"UIA tool '{action}' durable confirmation fingerprint mismatch"
            )
        if outcome != ConsumeOutcome.CONSUMED:
            raise PermissionError(
                f"UIA tool '{action}' durable confirmation rejected: {outcome.value}"
            )
        return str(token_val)

    def _run_uia_readonly(action: str, *, hwnd: Optional[int] = None, locator: Any = None, arguments: Optional[Dict[str, Any]] = None, **kwargs):
        from core.uia_contracts import UIAOperationStatus
        from core.uia_engine import ErrorMapper

        engine = _make_uia_engine(kwargs)
        token = kwargs.get("cancellation_token")
        deadline_ms = int(kwargs.get("deadline_ms", 5000))
        res = engine.execute_action(
            action,
            hwnd=hwnd,
            locator=locator,
            arguments=arguments,
            deadline_ms=deadline_ms,
            cancellation_token=token,
        )
        if res.status != UIAOperationStatus.SUCCESS:
            ErrorMapper.raise_for_result(res, action)
        return ErrorMapper.to_legacy_payload(res, action=action, hwnd=hwnd)

    def _uia_discover_windows_handler(**kwargs):
        return _run_uia_readonly("discover_windows", **kwargs)

    def _uia_inspect_window_handler(hwnd=None, max_depth=5, **kwargs):
        if hwnd is None:
            raise ValueError("hwnd required")
        return _run_uia_readonly(
            "inspect_window",
            hwnd=int(hwnd),
            arguments={"max_depth": int(max_depth)},
            **kwargs,
        )

    def _uia_inspect_element_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        from core.uia_adapter import UIALocator
        if hwnd is None:
            raise ValueError("hwnd required")
        loc = UIALocator(hwnd=int(hwnd), automation_id=automation_id, name=name, control_type=control_type, class_name=class_name, index=index)
        return _run_uia_readonly("inspect_element", hwnd=int(hwnd), locator=loc, **kwargs)

    def _uia_set_focus_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        from core.uia_adapter import UIALocator
        if hwnd is None:
            raise ValueError("hwnd required")
        loc = UIALocator(hwnd=int(hwnd), automation_id=automation_id, name=name, control_type=control_type, class_name=class_name, index=index)
        return _run_uia_readonly("set_focus", hwnd=int(hwnd), locator=loc, **kwargs)

    def _run_uia_consequential(
        action: str,
        *,
        target_hwnd: int,
        loc: Any,
        value: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        kwargs: Dict[str, Any],
    ):
        from core.uia_adapter import (
            UIAError,
            UIASecurityError,
            compute_uia_operation_fingerprint,
        )
        from core.uia_contracts import UIAOperationRequest, UIAOperationStatus
        from core.uia_engine import (
            ErrorMapper,
            MenuPatternHandler,
            SelectionPatternHandler,
            TogglePatternHandler,
            legacy_element_from_dict,
            parse_toggle_state,
        )

        engine = _make_uia_engine(kwargs)
        token = kwargs.get("cancellation_token")
        estop = kwargs.get("emergency_stop") if kwargs.get("emergency_stop") is not None else r.emergency_stop
        deadline_ms = int(kwargs.get("deadline_ms", 5000))

        # Fail closed before spawning/resolving if emergency stop, cancelled, or missing token
        if estop is not None and getattr(estop, "is_stopped", False):
            from core.uia_adapter import UIAEmergencyStopError
            raise UIAEmergencyStopError(f"Emergency stop active — UIA operation '{action}' denied")
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            from core.uia_adapter import UIACancelledError
            raise UIACancelledError(f"UIA operation '{action}' cancelled")
        if action != "set_toggle_state" and not (kwargs.get("confirmation_token") or kwargs.get("binding_id")):
            raise PermissionError(
                f"UIA tool '{action}' requires a valid durable confirmation_token / binding_id"
            )

        gate_exc: Dict[str, Optional[Exception]] = {"exc": None}

        def _confirm_at_prepared(elem_info: Dict[str, Any], req_obj: Any) -> Dict[str, Any]:
            elem_obj = legacy_element_from_dict(elem_info, fallback_hwnd=target_hwnd)
            if action == "set_value" and elem_obj.is_password:
                gate_exc["exc"] = UIASecurityError("Cannot set value on password control")
                return {
                    "authorized": False,
                    "status": UIAOperationStatus.ACCESS_DENIED.value,
                    "reason": "Cannot set value on password control",
                }
            if action in ("toggle", "set_toggle_state"):
                cur_raw = elem_info.get("toggle_state")
                if cur_raw is None:
                    gate_exc["exc"] = UIAError("Resolved element missing toggle_state")
                    return {
                        "authorized": False,
                        "status": UIAOperationStatus.FAILED.value,
                        "reason": "Resolved element missing toggle_state",
                    }
                cur_state = int(cur_raw)
                if action == "set_toggle_state":
                    raw_d = (arguments or {}).get("desired_state")
                    desired_state = parse_toggle_state(raw_d)
                else:
                    desired_state = 1 if cur_state == 0 else 0
                fp_elem = dict(elem_info)
                if not fp_elem.get("process_name"):
                    fp_elem["process_name"] = getattr(loc, "process_name", None) or ""
                recomputed_fp = TogglePatternHandler.build_confirmation_fingerprint(
                    req_obj,
                    cur_state,
                    desired_state,
                    element_info=fp_elem,
                )
            elif action in ("select_item", "add_to_selection", "remove_from_selection", "select_combobox_item"):
                fp_elem = dict(elem_info)
                if not fp_elem.get("process_name"):
                    fp_elem["process_name"] = getattr(loc, "process_name", None) or ""
                recomputed_fp = SelectionPatternHandler.build_confirmation_fingerprint(
                    req_obj,
                    element_info=fp_elem,
                    request_id=kwargs.get("request_id"),
                )
            elif action == "activate_menu_item":
                fp_elem = dict(elem_info)
                if not fp_elem.get("process_name"):
                    fp_elem["process_name"] = getattr(loc, "process_name", None) or ""
                recomputed_fp = MenuPatternHandler.build_confirmation_fingerprint(
                    req_obj,
                    element_info=fp_elem,
                    request_id=kwargs.get("request_id"),
                )
            else:
                recomputed_fp = compute_uia_operation_fingerprint(
                    action=action,
                    resolved_element=elem_obj,
                    locator=loc,
                    value=value,
                    request_id=kwargs.get("request_id"),
                )
            try:
                _require_uia_confirmation(action, target_hwnd, kwargs, recomputed_fp)
                return {"authorized": True, "fingerprint": recomputed_fp}
            except Exception as exc:
                gate_exc["exc"] = exc
                status = (
                    UIAOperationStatus.ACCESS_DENIED.value
                    if isinstance(exc, UIASecurityError)
                    else UIAOperationStatus.CONFIRMATION_REQUIRED.value
                )
                return {"authorized": False, "status": status, "reason": str(exc)}

        call_args = dict(arguments) if arguments is not None else ({"value": value} if action == "set_value" else {})
        res = engine.execute_action(
            action,
            hwnd=target_hwnd,
            locator=loc,
            arguments=call_args,
            deadline_ms=deadline_ms,
            cancellation_token=token,
            emergency_stop=estop,
            confirmation_validator=_confirm_at_prepared,
        )
        if gate_exc["exc"] is not None:
            raise gate_exc["exc"]
        if res.status != UIAOperationStatus.SUCCESS:
            ErrorMapper.raise_for_result(res, action)
        return ErrorMapper.to_legacy_payload(res, action=action, hwnd=target_hwnd)

    def _uia_invoke_element_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        from core.uia_adapter import UIALocator
        if hwnd is None:
            raise ValueError("hwnd required")
        target_hwnd = int(hwnd)
        loc = UIALocator(hwnd=target_hwnd, automation_id=automation_id, name=name, control_type=control_type, class_name=class_name, index=index)
        return _run_uia_consequential("invoke_element", target_hwnd=target_hwnd, loc=loc, kwargs=kwargs)

    def _uia_set_value_handler(hwnd=None, value=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        from core.uia_adapter import UIALocator
        if hwnd is None or value is None:
            raise ValueError("hwnd and value required")
        target_hwnd = int(hwnd)
        loc = UIALocator(hwnd=target_hwnd, automation_id=automation_id, name=name, control_type=control_type, class_name=class_name, index=index)
        return _run_uia_consequential("set_value", target_hwnd=target_hwnd, loc=loc, value=str(value), kwargs=kwargs)

    def _make_locator_from_args(hwnd, automation_id=None, name=None, control_type=None, class_name=None, index=None):
        from core.uia_adapter import UIALocator
        if hwnd is None:
            raise ValueError("hwnd required")
        target_hwnd = int(hwnd)
        return target_hwnd, UIALocator(
            hwnd=target_hwnd,
            automation_id=automation_id,
            name=name,
            control_type=control_type,
            class_name=class_name,
            index=index,
        )

    def _uia_scroll_vertical_handler(hwnd=None, amount="small_increment", steps=1, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly(
            "scroll_vertical",
            hwnd=target_hwnd,
            locator=loc,
            arguments={"amount": amount, "steps": int(steps)},
            **kwargs,
        )

    def _uia_scroll_horizontal_handler(hwnd=None, amount="small_increment", steps=1, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly(
            "scroll_horizontal",
            hwnd=target_hwnd,
            locator=loc,
            arguments={"amount": amount, "steps": int(steps)},
            **kwargs,
        )

    def _uia_set_scroll_percent_handler(hwnd=None, horizontal_percent=-1.0, vertical_percent=-1.0, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly(
            "set_scroll_percent",
            hwnd=target_hwnd,
            locator=loc,
            arguments={"horizontal_percent": horizontal_percent, "vertical_percent": vertical_percent},
            **kwargs,
        )

    def _uia_scroll_into_view_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("scroll_into_view", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_get_scroll_state_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("get_scroll_state", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_expand_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("expand", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_collapse_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("collapse", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_toggle_expand_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("toggle_expand", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_get_expand_state_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("get_expand_state", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_find_virtualized_item_handler(
        hwnd=None,
        automation_id=None,
        name=None,
        control_type=None,
        class_name=None,
        index=None,
        target_name=None,
        item_name=None,
        target_automation_id=None,
        target_control_type=None,
        container_locator=None,
        max_items=50,
        realize=True,
        **kwargs,
    ):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        v_args: Dict[str, Any] = {
            "max_items": int(max_items) if max_items is not None else 50,
            "realize": bool(realize),
        }
        if target_name is not None:
            v_args["target_name"] = target_name
        if item_name is not None:
            v_args["item_name"] = item_name
        if target_automation_id is not None:
            v_args["target_automation_id"] = target_automation_id
        if target_control_type is not None:
            v_args["target_control_type"] = target_control_type
        if container_locator is not None:
            v_args["container_locator"] = container_locator
        if index is not None:
            v_args["index"] = int(index)
        return _run_uia_readonly("find_virtualized_item", hwnd=target_hwnd, locator=loc, arguments=v_args, **kwargs)

    def _uia_realize_virtualized_item_handler(
        hwnd=None,
        automation_id=None,
        name=None,
        control_type=None,
        class_name=None,
        index=None,
        container_locator=None,
        max_items=50,
        **kwargs,
    ):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        v_args: Dict[str, Any] = {"max_items": int(max_items) if max_items is not None else 50}
        if container_locator is not None:
            v_args["container_locator"] = container_locator
        if index is not None:
            v_args["index"] = int(index)
        return _run_uia_readonly("realize_virtualized_item", hwnd=target_hwnd, locator=loc, arguments=v_args, **kwargs)

    def _uia_get_selection_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, max_items=50, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("get_selection", hwnd=target_hwnd, locator=loc, arguments={"max_items": int(max_items)}, **kwargs)

    def _uia_get_selection_capabilities_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("get_selection_capabilities", hwnd=target_hwnd, locator=loc, **kwargs)

    def _extract_sel_args(item_name=None, target_name=None, target_automation_id=None, index=None, collapse_after=None, realize_if_virtualized=None, max_items=None):
        s_args: Dict[str, Any] = {}
        if item_name is not None:
            s_args["item_name"] = item_name
        if target_name is not None:
            s_args["target_name"] = target_name
        if target_automation_id is not None:
            s_args["target_automation_id"] = target_automation_id
        if index is not None:
            s_args["index"] = int(index)
        if collapse_after is not None:
            s_args["collapse_after"] = bool(collapse_after)
        if realize_if_virtualized is not None:
            s_args["realize_if_virtualized"] = bool(realize_if_virtualized)
        if max_items is not None:
            s_args["max_items"] = int(max_items)
        return s_args

    def _uia_select_item_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, item_name=None, target_name=None, target_automation_id=None, realize_if_virtualized=True, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        s_args = _extract_sel_args(item_name=item_name, target_name=target_name, target_automation_id=target_automation_id, index=index, realize_if_virtualized=realize_if_virtualized)
        return _run_uia_consequential("select_item", target_hwnd=target_hwnd, loc=loc, arguments=s_args, kwargs=kwargs)

    def _uia_add_to_selection_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, item_name=None, target_name=None, target_automation_id=None, realize_if_virtualized=True, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        s_args = _extract_sel_args(item_name=item_name, target_name=target_name, target_automation_id=target_automation_id, index=index, realize_if_virtualized=realize_if_virtualized)
        return _run_uia_consequential("add_to_selection", target_hwnd=target_hwnd, loc=loc, arguments=s_args, kwargs=kwargs)

    def _uia_remove_from_selection_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, item_name=None, target_name=None, target_automation_id=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        s_args = _extract_sel_args(item_name=item_name, target_name=target_name, target_automation_id=target_automation_id, index=index)
        return _run_uia_consequential("remove_from_selection", target_hwnd=target_hwnd, loc=loc, arguments=s_args, kwargs=kwargs)

    def _uia_select_combobox_item_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, item_name=None, target_name=None, target_automation_id=None, collapse_after=True, realize_if_virtualized=True, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        s_args = _extract_sel_args(item_name=item_name, target_name=target_name, target_automation_id=target_automation_id, index=index, collapse_after=collapse_after, realize_if_virtualized=realize_if_virtualized)
        return _run_uia_consequential("select_combobox_item", target_hwnd=target_hwnd, loc=loc, arguments=s_args, kwargs=kwargs)

    def _uia_find_menu_items_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, menu_path=None, max_items=100, max_depth=3, collapse_after=False, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        m_args: Dict[str, Any] = {"max_items": int(max_items), "max_depth": int(max_depth), "collapse_after": bool(collapse_after)}
        if menu_path is not None:
            m_args["menu_path"] = menu_path
        return _run_uia_readonly("find_menu_items", hwnd=target_hwnd, locator=loc, arguments=m_args, **kwargs)

    def _uia_navigate_menu_path_handler(hwnd=None, menu_path=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, max_items=100, collapse_after=False, expand_last=True, **kwargs):
        if menu_path is None:
            raise ValueError("menu_path is required for navigate_menu_path")
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        m_args: Dict[str, Any] = {
            "menu_path": menu_path,
            "max_items": int(max_items),
            "collapse_after": bool(collapse_after),
            "expand_last": bool(expand_last),
        }
        if index is not None:
            m_args["index"] = int(index)
        return _run_uia_readonly("navigate_menu_path", hwnd=target_hwnd, locator=loc, arguments=m_args, **kwargs)

    def _uia_activate_menu_item_handler(hwnd=None, menu_path=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, max_items=100, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        m_args: Dict[str, Any] = {"max_items": int(max_items)}
        if menu_path is not None:
            m_args["menu_path"] = menu_path
        if index is not None:
            m_args["index"] = int(index)
        return _run_uia_consequential("activate_menu_item", target_hwnd=target_hwnd, loc=loc, arguments=m_args, kwargs=kwargs)

    def _uia_get_toggle_state_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_readonly("get_toggle_state", hwnd=target_hwnd, locator=loc, **kwargs)

    def _uia_toggle_handler(hwnd=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_consequential("toggle", target_hwnd=target_hwnd, loc=loc, arguments={}, kwargs=kwargs)

    def _uia_set_toggle_state_handler(hwnd=None, desired_state=None, state=None, automation_id=None, name=None, control_type=None, class_name=None, index=None, **kwargs):
        target_val = desired_state if desired_state is not None else state
        if target_val is None:
            raise ValueError("desired_state is required for set_toggle_state")
        target_hwnd, loc = _make_locator_from_args(hwnd, automation_id, name, control_type, class_name, index)
        return _run_uia_consequential(
            "set_toggle_state",
            target_hwnd=target_hwnd,
            loc=loc,
            arguments={"desired_state": target_val},
            kwargs=kwargs,
        )

    def _uia_execute_manifest_handler(manifest=None, **kwargs):
        from core.uia_contracts import UIAOperationStatus
        from core.uia_engine import ErrorMapper
        from core.uia_adapter import UIASecurityError

        if manifest is None:
            raise ValueError("manifest is required for execute_manifest")
        engine = _make_uia_engine(kwargs)
        tok = kwargs.get("confirmation_token") or kwargs.get("binding_id")
        mres = engine.execute_manifest(
            manifest,
            confirmation_token=str(tok) if tok else None,
            binding_id=str(tok) if tok else None,
            plan_id=kwargs.get("plan_id"),
            step_id=kwargs.get("step_id"),
            expected_fingerprint=kwargs.get("operation_fingerprint") or kwargs.get("manifest_fingerprint"),
            confirmation_store=kwargs.get("confirmation_store"),
            cancellation_token=kwargs.get("cancellation_token"),
            emergency_stop=kwargs.get("emergency_stop") if kwargs.get("emergency_stop") is not None else r.emergency_stop,
            confirmed_flag=bool(kwargs.get("confirmed") is True),
            deadline_ms=int(kwargs.get("deadline_ms", 5000)),
        )
        if mres.overall_status == UIAOperationStatus.CONFIRMATION_REQUIRED:
            raise PermissionError(mres.error_message or "UIA manifest requires durable confirmation")
        if mres.overall_status == UIAOperationStatus.ACCESS_DENIED:
            raise UIASecurityError(mres.error_message or "UIA manifest authorization denied")
        if mres.overall_status == UIAOperationStatus.INDETERMINATE:
            from core.uia_contracts import UIAIndeterminateError, UIAOperationResult

            raise UIAIndeterminateError(
                UIAOperationResult(
                    request_id=mres.manifest_id,
                    operation_id=f"manifest:{mres.manifest_id}",
                    status=UIAOperationStatus.INDETERMINATE,
                    may_have_mutated=True,
                    requires_reinspection=True,
                    error_message=mres.error_message,
                    last_known_state="MUTATION_DISPATCHED",
                )
            )
        if mres.overall_status != UIAOperationStatus.SUCCESS:
            from core.uia_contracts import UIAOperationResult

            fake = UIAOperationResult(
                request_id=mres.manifest_id,
                operation_id=f"manifest:{mres.manifest_id}",
                status=mres.overall_status,
                may_have_mutated=mres.may_have_mutated,
                requires_reinspection=mres.requires_reinspection,
                error_message=mres.error_message,
            )
            ErrorMapper.raise_for_result(fake, "execute_manifest")
        return mres.to_dict()

    r.register_tool(ToolDefinition(
        name        = "uia::discover_windows",
        module      = "uia",
        action      = "discover_windows",
        description = "Discover eligible visible top-level windows via UI Automation.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [],
        aliases     = ["discover windows", "list uia windows", "find windows"],
        tags        = ["uia", "windows", "accessibility", "discovery"],
        handler     = _uia_discover_windows_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::inspect_window",
        module      = "uia",
        action      = "inspect_window",
        description = "Inspect bounded accessibility tree of a window.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("max_depth", "int", required=False, default=5, description="Maximum tree traversal depth"),
        ],
        aliases     = ["inspect window", "dump window tree", "uia tree"],
        tags        = ["uia", "inspect", "accessibility", "tree"],
        handler     = _uia_inspect_window_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::inspect_element",
        module      = "uia",
        action      = "inspect_element",
        description = "Inspect accessibility properties of a specific UI element.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
            ParamSpec("control_type", "str", required=False, description="Expected control type"),
        ],
        aliases     = ["inspect element", "uia element info"],
        tags        = ["uia", "inspect", "element", "accessibility"],
        handler     = _uia_inspect_element_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::set_focus",
        module      = "uia",
        action      = "set_focus",
        description = "Set keyboard focus to a UI element.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["focus element", "set uia focus"],
        tags        = ["uia", "focus", "element", "control"],
        handler     = _uia_set_focus_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::invoke_element",
        module      = "uia",
        action      = "invoke_element",
        description = "Invoke (click/activate) a UI control via UIA InvokePattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["invoke control", "uia click", "uia invoke"],
        tags        = ["uia", "invoke", "click", "control"],
        handler     = _uia_invoke_element_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::set_value",
        module      = "uia",
        action      = "set_value",
        description = "Set value on an editable control via UIA ValuePattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("value", "str", required=True, description="Value to set"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["set uia value", "uia type", "uia edit"],
        tags        = ["uia", "value", "edit", "control"],
        handler     = _uia_set_value_handler,
    ))

    # ── Phase 27B.2 UIA tools (Scroll, ExpandCollapse, Toggle) ───────────────

    r.register_tool(ToolDefinition(
        name        = "uia::scroll_vertical",
        module      = "uia",
        action      = "scroll_vertical",
        description = "Scroll a scrollable container vertically by a UIA ScrollAmount.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("amount", "str", required=False, default="small_increment", description="ScrollAmount (large_decrement/small_decrement/no_amount/large_increment/small_increment)"),
            ParamSpec("steps", "int", required=False, default=1, description="Number of scroll steps (1-50)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["scroll vertical", "scroll down", "scroll up", "uia scroll vertical"],
        tags        = ["uia", "scroll", "vertical", "navigation"],
        handler     = _uia_scroll_vertical_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::scroll_horizontal",
        module      = "uia",
        action      = "scroll_horizontal",
        description = "Scroll a scrollable container horizontally by a UIA ScrollAmount.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("amount", "str", required=False, default="small_increment", description="ScrollAmount"),
            ParamSpec("steps", "int", required=False, default=1, description="Number of scroll steps (1-50)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["scroll horizontal", "scroll left", "scroll right", "uia scroll horizontal"],
        tags        = ["uia", "scroll", "horizontal", "navigation"],
        handler     = _uia_scroll_horizontal_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::set_scroll_percent",
        module      = "uia",
        action      = "set_scroll_percent",
        description = "Set absolute horizontal/vertical scroll percentage (0-100 or -1 for NoScroll).",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("horizontal_percent", "float", required=False, default=-1.0, description="Horizontal percent (0-100 or -1)"),
            ParamSpec("vertical_percent", "float", required=False, default=-1.0, description="Vertical percent (0-100 or -1)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["set scroll percent", "scroll to percent", "uia set scroll percent"],
        tags        = ["uia", "scroll", "percent", "navigation"],
        handler     = _uia_set_scroll_percent_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::scroll_into_view",
        module      = "uia",
        action      = "scroll_into_view",
        description = "Scroll an item into its container viewport via UIA ScrollItemPattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["scroll into view", "reveal element", "uia scroll into view"],
        tags        = ["uia", "scroll", "scroll_item", "viewport"],
        handler     = _uia_scroll_into_view_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::get_scroll_state",
        module      = "uia",
        action      = "get_scroll_state",
        description = "Read scroll percentages, view sizes, and axis scrollability via UIA ScrollPattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["get scroll state", "scroll state", "uia get scroll state"],
        tags        = ["uia", "scroll", "read", "state"],
        handler     = _uia_get_scroll_state_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::expand",
        module      = "uia",
        action      = "expand",
        description = "Expand a collapsible UI control via UIA ExpandCollapsePattern (idempotent).",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["expand control", "uia expand", "open node"],
        tags        = ["uia", "expand", "tree", "dropdown"],
        handler     = _uia_expand_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::collapse",
        module      = "uia",
        action      = "collapse",
        description = "Collapse an expandable UI control via UIA ExpandCollapsePattern (idempotent).",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["collapse control", "uia collapse", "close node"],
        tags        = ["uia", "collapse", "tree", "dropdown"],
        handler     = _uia_collapse_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::toggle_expand",
        module      = "uia",
        action      = "toggle_expand",
        description = "Toggle expand/collapse state on a UI control via UIA ExpandCollapsePattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["toggle expand", "uia toggle expand"],
        tags        = ["uia", "expand", "collapse", "toggle"],
        handler     = _uia_toggle_expand_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::get_expand_state",
        module      = "uia",
        action      = "get_expand_state",
        description = "Read ExpandCollapseState (Collapsed/Expanded/PartiallyExpanded/LeafNode).",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["get expand state", "expand state", "uia get expand state"],
        tags        = ["uia", "expand", "state", "read"],
        handler     = _uia_get_expand_state_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::get_toggle_state",
        module      = "uia",
        action      = "get_toggle_state",
        description = "Read ToggleState (Off/On/Indeterminate) via UIA TogglePattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["get toggle state", "checkbox state", "uia get toggle state"],
        tags        = ["uia", "toggle", "state", "read"],
        handler     = _uia_get_toggle_state_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::toggle",
        module      = "uia",
        action      = "toggle",
        description = "Toggle a UI control (e.g. checkbox) via UIA TogglePattern. Requires durable confirmation.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["toggle control", "uia toggle", "flip checkbox"],
        tags        = ["uia", "toggle", "checkbox", "control"],
        handler     = _uia_toggle_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::set_toggle_state",
        module      = "uia",
        action      = "set_toggle_state",
        description = "Transition a toggleable UI control to desired_state (0=Off, 1=On, 2=Indeterminate). Requires durable confirmation when mutating.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("desired_state", "int", required=True, description="Desired ToggleState (0=Off, 1=On, 2=Indeterminate)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["set toggle state", "set checkbox state", "uia set toggle state"],
        tags        = ["uia", "toggle", "checkbox", "state"],
        handler     = _uia_set_toggle_state_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::execute_manifest",
        module      = "uia",
        action      = "execute_manifest",
        description = "Execute an immutable multi-step UIAOperationManifest bound to a single durable confirmation.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("manifest", "dict", required=True, description="Serialized UIAOperationManifest or UIAOperationManifest instance"),
            ParamSpec("confirmation_token", "str", required=False, description="Durable confirmation token/binding_id"),
            ParamSpec("binding_id", "str", required=False, description="Durable confirmation binding_id"),
            ParamSpec("plan_id", "str", required=False, description="Confirmation plan_id"),
            ParamSpec("step_id", "str", required=False, description="Confirmation step_id"),
            ParamSpec("operation_fingerprint", "str", required=False, description="Expected manifest SHA-256 fingerprint"),
        ],
        aliases     = ["execute manifest", "uia manifest", "uia execute manifest"],
        tags        = ["uia", "manifest", "multi-step", "automation"],
        handler     = _uia_execute_manifest_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::find_virtualized_item",
        module      = "uia",
        action      = "find_virtualized_item",
        description = "Find (and optionally realize) a virtualized UI element inside an ItemContainerPattern container (bounded).",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="Container AutomationId (or item AutomationId with container_locator)"),
            ParamSpec("name", "str", required=False, description="Container accessible name"),
            ParamSpec("target_name", "str", required=False, description="Target item accessible name"),
            ParamSpec("target_automation_id", "str", required=False, description="Target item AutomationId"),
            ParamSpec("target_control_type", "str", required=False, description="Target item control type"),
            ParamSpec("max_items", "int", required=False, default=50, description="Bounded max items to scan (1..200)"),
            ParamSpec("realize", "bool", required=False, default=True, description="Call VirtualizedItemPattern::Realize and re-resolve"),
        ],
        aliases     = ["find virtualized item", "find offscreen item", "uia find virtualized item"],
        tags        = ["uia", "virtualized", "item_container", "navigation"],
        handler     = _uia_find_virtualized_item_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::realize_virtualized_item",
        module      = "uia",
        action      = "realize_virtualized_item",
        description = "Realize a virtualized UIA element via VirtualizedItemPattern::Realize() and re-resolve fresh state.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
            ParamSpec("container_locator", "dict", required=False, description="Optional parent ItemContainerPattern locator"),
            ParamSpec("max_items", "int", required=False, default=50, description="Bounded max items when resolving via container_locator"),
        ],
        aliases     = ["realize virtualized item", "materialize uia item", "uia realize virtualized item"],
        tags        = ["uia", "virtualized", "realize", "navigation"],
        handler     = _uia_realize_virtualized_item_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::get_selection",
        module      = "uia",
        action      = "get_selection",
        description = "Read currently selected items via UIA SelectionPattern / SelectionItemPattern.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
            ParamSpec("max_items", "int", required=False, default=50, description="Max selected items returned"),
        ],
        aliases     = ["get selection", "read selected items", "uia get selection"],
        tags        = ["uia", "selection", "read", "list"],
        handler     = _uia_get_selection_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::get_selection_capabilities",
        module      = "uia",
        action      = "get_selection_capabilities",
        description = "Probe CanSelectMultiple, IsSelectionRequired, and IsSelected capabilities.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of element"),
            ParamSpec("name", "str", required=False, description="Exact accessible name"),
        ],
        aliases     = ["get selection capabilities", "selection capabilities", "uia selection capabilities"],
        tags        = ["uia", "selection", "capabilities", "read"],
        handler     = _uia_get_selection_capabilities_handler,
    ))

    for _sel_name, _sel_desc, _sel_handler in (
        ("select_item", "Select an item inside a List/ListView/Tab/Container via SelectionItemPattern::Select().", _uia_select_item_handler),
        ("add_to_selection", "Add an item to a multi-select container via SelectionItemPattern::AddToSelection().", _uia_add_to_selection_handler),
        ("remove_from_selection", "Remove an item from selection via SelectionItemPattern::RemoveFromSelection().", _uia_remove_from_selection_handler),
        ("select_combobox_item", "Safely open ComboBox, select target item via SelectionItemPattern, verify, and collapse.", _uia_select_combobox_item_handler),
    ):
        r.register_tool(ToolDefinition(
            name        = f"uia::{_sel_name}",
            module      = "uia",
            action      = _sel_name,
            description = f"{_sel_desc} Requires durable confirmation.",
            category    = Category.AUTOMATION,
            risk        = RiskLevel.DANGEROUS,
            params      = [
                ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
                ParamSpec("automation_id", "str", required=False, description="AutomationId of container or item"),
                ParamSpec("name", "str", required=False, description="Accessible name of container or item"),
                ParamSpec("item_name", "str", required=False, description="Target item name inside container/ComboBox"),
                ParamSpec("target_automation_id", "str", required=False, description="Target item AutomationId inside container/ComboBox"),
            ],
            aliases     = [_sel_name.replace("_", " "), f"uia {_sel_name.replace('_', ' ')}"],
            tags        = ["uia", "selection", _sel_name],
            handler     = _sel_handler,
        ))

    r.register_tool(ToolDefinition(
        name        = "uia::find_menu_items",
        module      = "uia",
        action      = "find_menu_items",
        description = "Discover menu items in a MenuBar/Menu or submenu path without invoking any actions.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.SAFE,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("menu_path", "list", required=False, description="Optional submenu path to inspect without activating"),
            ParamSpec("max_items", "int", required=False, default=100, description="Bounded max items (1..200)"),
            ParamSpec("max_depth", "int", required=False, default=3, description="Bounded depth (1..6)"),
        ],
        aliases     = ["find menu items", "list menu items", "uia find menu items"],
        tags        = ["uia", "menu", "read", "discovery"],
        handler     = _uia_find_menu_items_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::navigate_menu_path",
        module      = "uia",
        action      = "navigate_menu_path",
        description = "Safely traverse hierarchical UIA submenus using Expand() only without activating leaf actions.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.LOW,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("menu_path", "list", required=True, description="Ordered sequence of 1..6 menu labels"),
            ParamSpec("collapse_after", "bool", required=False, default=False, description="Collapse opened submenus after traversal"),
        ],
        aliases     = ["navigate menu", "open submenu path", "uia navigate menu path"],
        tags        = ["uia", "menu", "navigate", "expand"],
        handler     = _uia_navigate_menu_path_handler,
    ))

    r.register_tool(ToolDefinition(
        name        = "uia::activate_menu_item",
        module      = "uia",
        action      = "activate_menu_item",
        description = "Activate a consequential leaf MenuItem (optionally navigating menu_path first). Requires durable confirmation.",
        category    = Category.AUTOMATION,
        risk        = RiskLevel.DANGEROUS,
        params      = [
            ParamSpec("hwnd", "int", required=True, description="Window handle (HWND)"),
            ParamSpec("menu_path", "list", required=False, description="Ordered menu path ending at leaf MenuItem"),
            ParamSpec("automation_id", "str", required=False, description="AutomationId of leaf MenuItem"),
            ParamSpec("name", "str", required=False, description="Exact name of leaf MenuItem"),
        ],
        aliases     = ["activate menu item", "click menu item", "uia activate menu item"],
        tags        = ["uia", "menu", "invoke", "action"],
        handler     = _uia_activate_menu_item_handler,
    ))

    return r


# ══════════════════════════════════════════════════════════════════════════════
# Module-level singleton — import this directly
# ══════════════════════════════════════════════════════════════════════════════
ORBIT_REGISTRY: ToolRegistry = _build_registry()


def classify_action_risk(
    action_name: str,
    module: Optional[str] = None,
    registry: Optional[ToolRegistry] = None,
) -> RiskLevel:
    """
    Classify *action_name* into a RiskLevel using *registry* (default: ORBIT_REGISTRY).
    Unmapped actions fail closed to RiskLevel.DANGEROUS, never RiskLevel.SAFE.
    """
    reg = registry if registry is not None else ORBIT_REGISTRY
    if reg is None:
        return RiskLevel.DANGEROUS
    return reg.get_action_risk(action_name, module=module)
