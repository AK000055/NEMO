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
    SAFE      = "SAFE"       # no side-effects or fully reversible
    DANGEROUS = "DANGEROUS"  # irreversible local changes (delete, move)
    CRITICAL  = "CRITICAL"   # system-level (shutdown, restart)


class Category(str, Enum):
    BROWSER    = "browser"
    SYSTEM     = "system"
    FILE       = "file"
    AUTOMATION = "automation"
    AI         = "ai"
    VISION     = "vision"
    CONTEXT    = "context"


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

    return r


# ══════════════════════════════════════════════════════════════════════════════
# Module-level singleton — import this directly
# ══════════════════════════════════════════════════════════════════════════════
ORBIT_REGISTRY: ToolRegistry = _build_registry()
