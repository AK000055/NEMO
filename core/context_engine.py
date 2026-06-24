"""
ORBIT — core/context_engine.py
================================
Two engines in one file:

1.  ContextEngine  (original — unchanged)
    ─────────────────────────────────────
    Short-term session memory for the ORBIT AI assistant.

    Responsibilities
    ----------------
      * Track the last opened app, website, active browser URL.
      * Maintain rolling history of searches, workflows, and results.
      * Resolve natural-language references ("there", "it", "that site",
        "my profile", "last app", …) so chained commands work seamlessly.
      * Optionally persist the session to a JSON snapshot file.

    Architecture notes
    ------------------
      * Pure in-memory state — no external database required.
      * JSON persistence is optional and off by default.
      * Designed to be swapped for a vector-DB or LLM memory layer later
        by changing only this file.
      * Thread-safe for single-threaded CLI use; add a threading.Lock if
        a concurrent front-end is added later.

    Integration points
    ------------------
      ORBITRuntime (main.py)
        ├── context.resolve_references(raw_command)   ← before parsing
        ├── context.update_from_workflow(workflow)     ← after parse
        └── context.update_from_result(result)        ← after execution

      NLPWorkflowParser
        └── parse(command, context=ctx)               ← optional hint

    CLI commands (handled in main.py)
      history       — full session history
      context       — current context snapshot
      context clear — wipe session state

    Reference resolution examples
    ------------------------------
      "open youtube"
      "search DBMS tutorial there"        → 'there' = https://youtube.com

      "open github"
      "open my profile"                   → resolves to https://github.com/<user>
                                            or navigates to profile on last site

      "open chrome"
      "search AI agents"                  → normal search (no reference needed)

      "open github"
      "search orbit"                      → google_search or site-scoped search

2.  OrbitContextEngine  (new)
    ──────────────────────────
    High-level situational awareness engine ("ORBIT Context Engine").

    Goal: provide a unified, synthesised picture of what the user is doing
    by combining every available signal:
      • Active window / foreground process name (via VisionSystem or OS API)
      • Vision screen summary (content_type, window_title)
      • Session memory (ContextEngine: last_app, last_website, searches)
      • Long-term memory (MemoryEngine: preferences, aliases, locations)
      • Routine history (RoutineEngine: action log, patterns, suggestions)
      • Recent command history (ORBITRuntime._history)
      • Planner state (last plan confidence, tools, sub-goals)

    Public API
    ----------
      detect_current_activity()  → ActivitySnapshot
      detect_active_project()    → Optional[ProjectSnapshot]
      summarize_context()        → ContextReport
      get_recent_actions(n)      → List[ActionEntry]
      suggest_next_actions()     → List[str]

      register_planner_state(plan_result) → None   ← call after every plan
      build_planner_context()    → Dict            ← enriched dict for TaskPlanner
      snapshot()                 → Dict            ← plain dict for logging

    Example queries answered
    ------------------------
      "what am i doing"
        → "You are editing context_engine.py in the 'orbit' project
           in Visual Studio Code (browser open on github.com)."

      "continue my work"
        → Planner receives enriched context with project, file, recent
           commands, memory preferences, and planner hints.

    Safety contract
    ---------------
      * All VisionSystem calls are observe-only — no screen interaction.
      * All exceptions from VisionSystem are caught; engine degrades
        gracefully without any screen-read capability.
      * Never modifies execution-engine behaviour.
      * No side-effects on ContextEngine, MemoryEngine, or RoutineEngine.
"""
from __future__ import annotations

import json
import logging
import platform
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from core.memory_engine   import MemoryEngine
    from core.routine_engine  import RoutineEngine
    from modules.vision       import VisionSystem

# ── Loggers ───────────────────────────────────────────────────────────────────
log         = logging.getLogger("orbit.context")
log_engine  = logging.getLogger("orbit.context_engine")

# ── Constants — ContextEngine ─────────────────────────────────────────────────
_MAX_RECENT     = 20      # max items in rolling history lists
_MAX_HISTORY    = 100     # max full session history entries
_SESSION_FILE   = Path(__file__).resolve().parent.parent / "data" / "session.json"

# ── Profile URL patterns — maps site domain → profile page pattern ─────────
_PROFILE_MAP: Dict[str, str] = {
    "github.com":        "https://github.com/{user}",
    "linkedin.com":      "https://linkedin.com/in/{user}",
    "twitter.com":       "https://twitter.com/{user}",
    "instagram.com":     "https://instagram.com/{user}",
    "reddit.com":        "https://reddit.com/user/{user}",
    "stackoverflow.com": "https://stackoverflow.com/users",
    "youtube.com":       "https://youtube.com/channel/me",
}

# ── Reference tokens ─────────────────────────────────────────────────────────
_REF_PATTERNS: List[tuple[str, str]] = [
    (r"\b(my\s+profile|my\s+account|my\s+page|my\s+channel)\b",  "profile"),
    (r"\b(there|that\s+site|that\s+website|that\s+page|the\s+same\s+site)\b", "last_website"),
    (r"\b(that\s+url|the\s+url|the\s+link)\b",                                "last_website"),
    (r"\b(that\s+app|the\s+app|last\s+app|the\s+same\s+app)\b",              "last_app"),
    (r"\b(that\s+search|the\s+search|same\s+search)\b",                       "last_search"),
    (r"\bit\b",                                                                "last_any"),
]


# ══════════════════════════════════════════════════════════════════════════════
# ContextEngine  (ORIGINAL — session memory, unchanged API)
# ══════════════════════════════════════════════════════════════════════════════

class ContextEngine:
    """
    Short-term session memory for ORBIT.

    Usage
    -----
        ctx = ContextEngine(debug=True)

        # Before parsing — resolve pronouns / references
        resolved = ctx.resolve_references("search DBMS tutorial there")

        # After parsing — extract context from the workflow
        ctx.update_from_workflow(workflow)

        # After execution — record result and update browser state
        ctx.update_from_result(result)

        # Inspect
        print(ctx.get_last_website())
        print(ctx.get_last_app())
        print(ctx.get_recent_searches())
    """

    def __init__(
        self,
        debug: bool = False,
        persist: bool = False,
        session_file: Optional[Path] = None,
    ) -> None:
        """
        Args:
            debug:        Emit debug-level log lines for every update.
            persist:      Load/save session state to a JSON file.
            session_file: Override default session file path.
        """
        self.debug        = debug
        self.persist      = persist
        self._session_file = session_file or _SESSION_FILE

        if debug:
            logging.basicConfig(
                level=logging.DEBUG,
                format="[CONTEXT] %(levelname)s  %(message)s",
            )

        # ── Core context slots ────────────────────────────────────────────
        self._last_app:     Optional[str] = None   # e.g. "notepad"
        self._last_website: Optional[str] = None   # e.g. "https://github.com"
        self._last_search:  Optional[str] = None   # e.g. "AI news"
        self._active_browser_url: Optional[str] = None

        # ── Profile hint — set when user visits a profile-aware site ──────
        self._profile_url: Optional[str] = None

        # ── Rolling history queues ────────────────────────────────────────
        self._recent_searches:  Deque[str]            = deque(maxlen=_MAX_RECENT)
        self._recent_workflows: Deque[List[Dict]]     = deque(maxlen=_MAX_RECENT)
        self._recent_results:   Deque[Dict[str, Any]] = deque(maxlen=_MAX_RECENT)

        # ── Full session history ──────────────────────────────────────────
        self._history: Deque[Dict[str, Any]] = deque(maxlen=_MAX_HISTORY)

        if persist:
            self._load_session()

    # ══════════════════════════════════════════════════════════════════════════
    # Update methods
    # ══════════════════════════════════════════════════════════════════════════

    def update_from_workflow(self, workflow: List[Dict[str, Any]]) -> None:
        """
        Scan a parsed workflow and extract context hints.
        Call this AFTER NLPWorkflowParser.parse() and BEFORE execution.

        Args:
            workflow: List of step dicts from NLPWorkflowParser.
        """
        for step in workflow:
            module = step.get("module", "")
            action = step.get("action", "")
            params = step.get("params", {})

            if module == "browser":
                if action in ("open_website", "navigate"):
                    url = params.get("url", "")
                    if url:
                        self._last_website = url
                        self._active_browser_url = url
                        self._update_profile_url(url)
                        log.debug("last_website ← %s", url)

                elif action == "google_search":
                    q = params.get("query", "")
                    if q:
                        self._last_search = q
                        self._recent_searches.appendleft(q)
                        log.debug("last_search ← %r", q)

                elif action == "youtube_search":
                    q = params.get("query", "")
                    if q:
                        self._last_search = q
                        self._recent_searches.appendleft(q)
                        self._last_website = "https://youtube.com"
                        self._active_browser_url = self._last_website
                        self._update_profile_url(self._last_website)
                        log.debug("last_search (youtube) ← %r", q)

                elif action == "open_chatgpt":
                    self._last_website = "https://chat.openai.com"
                    self._active_browser_url = self._last_website
                    self._update_profile_url(self._last_website)

                elif action == "open_gmail":
                    self._last_website = "https://mail.google.com"
                    self._active_browser_url = self._last_website
                    self._update_profile_url(self._last_website)

            elif module == "system":
                if action == "open_application":
                    app = params.get("app_name", "")
                    if app:
                        self._last_app = app
                        log.debug("last_app ← %r", app)

        self._recent_workflows.appendleft(workflow)
        log.debug("workflow recorded (%d steps)", len(workflow))

    def update_from_result(self, result: Dict[str, Any]) -> None:
        """
        Record an execution result and update the active browser URL if
        the engine reported a successful navigation.

        Args:
            result: TaskAutomationEngine.run() return value.
        """
        self._recent_results.appendleft(result)

        for step_result in result.get("results", []):
            if step_result.get("status") == "success":
                inner = step_result.get("result", {})
                if isinstance(inner, dict):
                    url = inner.get("url")
                    if url:
                        self._active_browser_url = url
                        self._update_profile_url(url)
                        log.debug("active_browser_url ← %s (from result)", url)

        entry: Dict[str, Any] = {
            "timestamp": time.time(),
            "command":   result.get("command", ""),
            "status":    result.get("status",  "unknown"),
            "steps":     result.get("steps_total",  0),
            "elapsed":   result.get("elapsed_s", 0.0),
        }
        self._history.appendleft(entry)
        log.debug("history entry recorded: %s", entry["command"][:50])

        if self.persist:
            self._save_session()

    def update_context(
        self,
        *,
        last_app:     Optional[str] = None,
        last_website: Optional[str] = None,
        last_search:  Optional[str] = None,
        active_url:   Optional[str] = None,
        profile_url:  Optional[str] = None,
    ) -> None:
        """
        Manually set individual context slots.

        All keyword arguments are optional — only provided values are updated.
        """
        if last_app is not None:
            self._last_app = last_app
            log.debug("manual update: last_app ← %r", last_app)
        if last_website is not None:
            self._last_website = last_website
            self._update_profile_url(last_website)
            log.debug("manual update: last_website ← %r", last_website)
        if last_search is not None:
            self._last_search = last_search
            self._recent_searches.appendleft(last_search)
            log.debug("manual update: last_search ← %r", last_search)
        if active_url is not None:
            self._active_browser_url = active_url
            self._update_profile_url(active_url)
            log.debug("manual update: active_browser_url ← %r", active_url)
        if profile_url is not None:
            self._profile_url = profile_url
            log.debug("manual update: profile_url ← %r", profile_url)

    # ══════════════════════════════════════════════════════════════════════════
    # Getters
    # ══════════════════════════════════════════════════════════════════════════

    def get_last_app(self) -> Optional[str]:
        """Return the most recently launched application name."""
        return self._last_app

    def get_last_website(self) -> Optional[str]:
        """Return the most recently opened website URL."""
        return self._last_website

    def get_recent_search(self) -> Optional[str]:
        """Return the most recent search query."""
        return self._last_search

    def get_recent_searches(self, n: int = 5) -> List[str]:
        """Return the *n* most recent search queries (newest first)."""
        return list(self._recent_searches)[:n]

    def get_active_browser(self) -> Optional[str]:
        """Return the URL currently active in the browser session."""
        return self._active_browser_url

    def get_profile_url(self) -> Optional[str]:
        """Return the best-guess profile URL for the currently active site."""
        return self._profile_url

    def get_recent_workflows(self, n: int = 5) -> List[List[Dict]]:
        """Return the *n* most recent parsed workflows (newest first)."""
        return list(self._recent_workflows)[:n]

    def get_recent_results(self, n: int = 5) -> List[Dict[str, Any]]:
        """Return the *n* most recent execution results (newest first)."""
        return list(self._recent_results)[:n]

    def get_history(self, n: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Return session history entries (newest first).

        Args:
            n: Max entries to return. None → all entries.
        """
        hist = list(self._history)
        return hist[:n] if n is not None else hist

    def snapshot(self) -> Dict[str, Any]:
        """Return a plain-dict snapshot of the current context state."""
        return {
            "last_app":           self._last_app,
            "last_website":       self._last_website,
            "last_search":        self._last_search,
            "active_browser_url": self._active_browser_url,
            "profile_url":        self._profile_url,
            "recent_searches":    list(self._recent_searches),
            "history_count":      len(self._history),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # Reference resolution
    # ══════════════════════════════════════════════════════════════════════════

    def resolve_references(self, text: str) -> str:
        """
        Replace natural-language references with concrete values from context.

        Supported references
        --------------------
        "there" / "that site" / "that website" / "that page"
            → replaced with the last opened website URL

        "that app" / "the app" / "last app"
            → replaced with the last opened application name

        "that search" / "the search"
            → replaced with the last search query

        "my profile" / "my account" / "my page" / "my channel"
            → replaced with the profile URL for the active site,
              e.g. https://github.com/me  (placeholder when username unknown)

        "it"
            → replaced with last_website if set, else last_app

        Args:
            text: Raw user input string.

        Returns:
            Text with references substituted.  If no context is available
            for a reference the original token is kept unchanged.
        """
        resolved = text
        changed  = False

        for pattern, slot in _REF_PATTERNS:
            if not re.search(pattern, resolved, flags=re.IGNORECASE):
                continue

            replacement = self._resolve_slot(slot)
            if replacement is None:
                log.debug("reference %r → no context available for slot %r", pattern, slot)
                continue

            new_text = re.sub(pattern, replacement, resolved, flags=re.IGNORECASE)
            if new_text != resolved:
                log.debug("resolved %r → %r (slot=%s)", resolved, new_text, slot)
                resolved = new_text
                changed  = True

        if changed:
            log.debug("final resolved text: %r", resolved)

        return resolved

    def _resolve_slot(self, slot: str) -> Optional[str]:
        """Return the context value for the given slot name."""
        if slot == "last_website":
            return self._last_website
        if slot == "last_app":
            return self._last_app
        if slot == "last_search":
            return self._last_search
        if slot == "last_any":
            return self._last_website or self._last_app
        if slot == "profile":
            return self._profile_url or self._build_profile_fallback()
        return None

    def _update_profile_url(self, url: str) -> None:
        """
        Given a newly-visited URL, compute the best-guess profile URL
        for that site and store it in self._profile_url.
        """
        if not url:
            return
        for domain, pattern in _PROFILE_MAP.items():
            if domain in url:
                self._profile_url = pattern.format(user="me")
                log.debug("profile_url ← %s", self._profile_url)
                return
        self._profile_url = None

    def _build_profile_fallback(self) -> Optional[str]:
        """
        Build a rough profile URL from last_website when no explicit
        profile URL is known.  Returns None if no website is set.
        """
        if not self._last_website:
            return None
        return self._last_website.rstrip("/") + "/me"

    # ══════════════════════════════════════════════════════════════════════════
    # Session management
    # ══════════════════════════════════════════════════════════════════════════

    def clear_context(self) -> None:
        """Reset all context slots and history (keeps the session file)."""
        self._last_app            = None
        self._last_website        = None
        self._last_search         = None
        self._active_browser_url  = None
        self._profile_url         = None
        self._recent_searches.clear()
        self._recent_workflows.clear()
        self._recent_results.clear()
        self._history.clear()
        log.debug("context cleared")

    def _save_session(self) -> None:
        """Persist core context slots to the session JSON file."""
        try:
            self._session_file.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "last_app":           self._last_app,
                "last_website":       self._last_website,
                "last_search":        self._last_search,
                "active_browser_url": self._active_browser_url,
                "profile_url":        self._profile_url,
                "recent_searches":    list(self._recent_searches),
            }
            self._session_file.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            log.debug("session saved → %s", self._session_file)
        except Exception as exc:
            log.warning("Could not save session: %s", exc)

    def _load_session(self) -> None:
        """Restore context slots from a previous session JSON file."""
        if not self._session_file.exists():
            return
        try:
            data = json.loads(self._session_file.read_text(encoding="utf-8"))
            self._last_app            = data.get("last_app")
            self._last_website        = data.get("last_website")
            self._last_search         = data.get("last_search")
            self._active_browser_url  = data.get("active_browser_url")
            self._profile_url         = data.get("profile_url")
            for q in reversed(data.get("recent_searches", [])):
                self._recent_searches.appendleft(q)
            log.debug("session restored from %s", self._session_file)
        except Exception as exc:
            log.warning("Could not load session: %s", exc)

    # ── Dunder ────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        return (
            f"<ContextEngine "
            f"app={self._last_app!r} "
            f"site={self._last_website!r} "
            f"search={self._last_search!r} "
            f"history={len(self._history)}>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# OrbitContextEngine — high-level situational awareness
# ══════════════════════════════════════════════════════════════════════════════

# ── Internal lookup tables ────────────────────────────────────────────────────

_APP_TITLE_MAP: List[tuple[str, str]] = [
    ("visual studio code", "Visual Studio Code"),
    ("vscode",             "Visual Studio Code"),
    ("pycharm",            "PyCharm"),
    ("intellij",           "IntelliJ IDEA"),
    ("sublime text",       "Sublime Text"),
    ("notepad++",          "Notepad++"),
    ("notepad",            "Notepad"),
    ("vim",                "Vim"),
    ("emacs",              "Emacs"),
    ("atom",               "Atom"),
    ("webstorm",           "WebStorm"),
    ("clion",              "CLion"),
    ("eclipse",            "Eclipse"),
    ("android studio",     "Android Studio"),
    ("google chrome",      "Google Chrome"),
    ("chrome",             "Google Chrome"),
    ("firefox",            "Firefox"),
    ("microsoft edge",     "Microsoft Edge"),
    ("msedge",             "Microsoft Edge"),
    ("opera",              "Opera"),
    ("brave",              "Brave"),
    ("windows terminal",   "Windows Terminal"),
    ("powershell",         "PowerShell"),
    ("cmd",                "Command Prompt"),
    ("command prompt",     "Command Prompt"),
    ("git bash",           "Git Bash"),
    ("mintty",             "Git Bash"),
    ("wsl",                "WSL Terminal"),
    ("microsoft word",     "Microsoft Word"),
    ("winword",            "Microsoft Word"),
    ("microsoft excel",    "Microsoft Excel"),
    ("excel",              "Microsoft Excel"),
    ("microsoft powerpoint", "PowerPoint"),
    ("powerpnt",           "PowerPoint"),
    ("microsoft outlook",  "Outlook"),
    ("onenote",            "OneNote"),
    ("notion",             "Notion"),
    ("obsidian",           "Obsidian"),
    ("microsoft teams",    "Microsoft Teams"),
    ("slack",              "Slack"),
    ("discord",            "Discord"),
    ("zoom",               "Zoom"),
    ("skype",              "Skype"),
    ("spotify",            "Spotify"),
    ("vlc",                "VLC"),
    ("windows media player", "Windows Media Player"),
    ("file explorer",      "File Explorer"),
    ("windows explorer",   "File Explorer"),
    ("explorer",           "File Explorer"),
    ("figma",              "Figma"),
    ("photoshop",          "Photoshop"),
    ("gimp",               "GIMP"),
    ("blender",            "Blender"),
]

_TASK_MAP: Dict[str, str] = {
    "code_editor":  "writing code",
    "browser":      "browsing the web",
    "terminal":     "running commands in the terminal",
    "error_dialog": "looking at an error",
    "file_manager": "managing files",
    "document":     "reading or editing a document",
    "media":        "watching or listening to media",
    "settings":     "changing settings",
    "unknown":      "working on the desktop",
}

_LANG_MAP: Dict[str, str] = {
    ".py":   "Python",  ".js":  "JavaScript", ".ts":  "TypeScript",
    ".tsx":  "TypeScript",".jsx": "JavaScript",".vue": "JavaScript",
    ".java": "Java",    ".cpp": "C++",         ".c":   "C",
    ".cs":   "C#",      ".go":  "Go",          ".rs":  "Rust",
    ".rb":   "Ruby",    ".php": "PHP",         ".html":"HTML",
    ".css":  "CSS",     ".sh":  "Shell",       ".ps1": "PowerShell",
    ".sql":  "SQL",     ".md":  "Markdown",    ".json":"JSON",
    ".yaml": "YAML",    ".yml": "YAML",        ".toml":"TOML",
    ".tf":   "Terraform",
}

_FILE_TITLE_RE = re.compile(
    # Longer extensions must appear BEFORE shorter ones that are substrings
    # (e.g. tsx before ts, jsx before js, yaml before yml)
    r"(?P<file>[\w\-\.]+\.(?:tsx|jsx|yaml|toml|json|html|lock"
    r"|py|ts|js|java|cpp|cs|go|rs|rb|php|css"
    r"|sh|ps1|sql|md|yml|tf|txt|cfg|ini|env|xml|vue|c))",
    re.IGNORECASE,
)

_PROJECT_DIR_RE = re.compile(
    r"\[(?P<path>[a-zA-Z]:[/\\][^\]]+?)\]"
    r"|(?P<bare>[a-zA-Z]:[/\\][^\s\]—–|]+)",
    re.IGNORECASE,
)

_CODING_SITES = frozenset({
    "github", "gitlab", "bitbucket", "stackoverflow", "codepen",
    "replit", "codesandbox", "jsfiddle", "leetcode", "hackerrank",
    "docs.python", "developer.mozilla", "readthedocs",
})


# ── Dataclasses ───────────────────────────────────────────────────────────────

@dataclass
class ActivitySnapshot:
    """
    What the user is currently doing.

    Attributes
    ----------
    app            : Human-readable application name.
    task           : Plain-English task description.
    content_type   : Classifier token (e.g. "code_editor", "browser").
    window_title   : Raw foreground window title.
    browser_url    : Active browser URL (if applicable).
    active_process : OS-level process name (if detectable).
    confidence     : 0.0 – 1.0.
    """
    app:            str
    task:           str
    content_type:   str
    window_title:   str
    browser_url:    Optional[str] = None
    active_process: Optional[str] = None
    confidence:     float = 0.5

    def to_dict(self) -> Dict[str, Any]:
        return {
            "app":            self.app,
            "task":           self.task,
            "content_type":   self.content_type,
            "window_title":   self.window_title,
            "browser_url":    self.browser_url,
            "active_process": self.active_process,
            "confidence":     round(self.confidence, 3),
        }


@dataclass
class ProjectSnapshot:
    """
    The project / file the user is currently focused on.

    Attributes
    ----------
    name       : Short project or folder name (e.g. "orbit").
    path       : Absolute path if extractable.
    file       : Current file name (e.g. "vision.py").
    language   : Programming language, if determinable.
    confidence : 0.0 – 1.0.
    """
    name:       str
    path:       Optional[str] = None
    file:       Optional[str] = None
    language:   Optional[str] = None
    confidence: float = 0.5

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name":       self.name,
            "path":       self.path,
            "file":       self.file,
            "language":   self.language,
            "confidence": round(self.confidence, 3),
        }


@dataclass
class ActionEntry:
    """One entry from the recent command history."""
    command:   str
    status:    str    # "success" | "partial" | "error"
    elapsed:   float
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "command":   self.command,
            "status":    self.status,
            "elapsed":   self.elapsed,
            "timestamp": self.timestamp,
        }


@dataclass
class PlannerState:
    """
    Snapshot of the most recent AgentPlanner / TaskPlanner result.

    Attributes
    ----------
    goal        : The goal that was planned.
    confidence  : "HIGH" | "MEDIUM" | "LOW" | "NONE".
    score       : Numeric 0.0 – 1.0.
    tools_used  : Tool names used in the plan.
    sub_goals   : Decomposed sub-goal strings.
    source      : "AgentPlanner" | "TaskPlanner" | "NLPParser" | "LLM".
    timestamp   : Unix epoch when the plan was created.
    """
    goal:       str
    confidence: str
    score:      float
    tools_used: List[str] = field(default_factory=list)
    sub_goals:  List[str] = field(default_factory=list)
    source:     str = "unknown"
    timestamp:  float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal":       self.goal,
            "confidence": self.confidence,
            "score":      self.score,
            "tools_used": self.tools_used,
            "sub_goals":  self.sub_goals,
            "source":     self.source,
            "timestamp":  self.timestamp,
        }


@dataclass
class ContextReport:
    """
    Full situational-awareness report.

    Returned by :meth:`OrbitContextEngine.summarize_context`.

    Attributes
    ----------
    headline        : One-sentence human-readable summary.
    activity        : Detected current activity.
    project         : Detected active project (or None).
    recent_actions  : List of recent command entries.
    suggestions     : Proactive next-step hints.
    memory_snapshot : Key preferences from MemoryEngine.
    planner_state   : Most recent planner state (or None).
    planner_hints   : Enriched context dict for TaskPlanner.
    timestamp       : Unix epoch when this report was built.
    """
    headline:        str
    activity:        ActivitySnapshot
    project:         Optional[ProjectSnapshot]
    recent_actions:  List[ActionEntry]
    suggestions:     List[str]
    memory_snapshot: Dict[str, Any]
    planner_hints:   Dict[str, Any]
    planner_state:   Optional[PlannerState] = None
    timestamp:       float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "headline":        self.headline,
            "activity":        self.activity.to_dict(),
            "project":         self.project.to_dict() if self.project else None,
            "recent_actions":  [a.to_dict() for a in self.recent_actions],
            "suggestions":     self.suggestions,
            "memory_snapshot": self.memory_snapshot,
            "planner_state":   self.planner_state.to_dict() if self.planner_state else None,
            "planner_hints":   self.planner_hints,
            "timestamp":       self.timestamp,
        }


# ── OS-level window detection ─────────────────────────────────────────────────

def _get_active_window_title_os() -> str:
    """
    Attempt to read the active foreground window title using OS APIs.

    Returns an empty string on failure or unsupported platforms.
    This is a best-effort probe — never raises.
    """
    try:
        if platform.system() == "Windows":
            import ctypes
            hwnd  = ctypes.windll.user32.GetForegroundWindow()
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
                return buf.value.strip()
        # macOS / Linux — not attempted (add AppleScript / xdotool as needed)
    except Exception:
        pass
    return ""


# ══════════════════════════════════════════════════════════════════════════════
# OrbitContextEngine
# ══════════════════════════════════════════════════════════════════════════════

class OrbitContextEngine:
    """
    ORBIT Context Engine — high-level situational awareness.

    Combines data from:
      • ContextEngine      (session memory: last_app, last_website, history)
      • MemoryEngine       (long-term: preferences, aliases, behaviour)
      • RoutineEngine      (action log, patterns, proactive suggestions)
      • VisionSystem       (optional: active window, content type, OCR)
      • OS window API      (fallback when VisionSystem is unavailable)
      • runtime_history    (live session command list from ORBITRuntime)
      • Planner state      (most recent AgentPlanner / TaskPlanner result)

    All methods are **read-only** with respect to their dependencies.
    VisionSystem is called at most once per ``summarize_context()`` call;
    the result is cached for ``cache_ttl_s`` seconds (default 10 s).

    Usage
    -----
        from core.context_engine import OrbitContextEngine

        engine = OrbitContextEngine(
            context        = self.context,
            memory         = self.memory,
            routine        = self.routine,
            vision         = None,            # attach when ready
            runtime_history= self._history,
        )

        activity = engine.detect_current_activity()
        project  = engine.detect_active_project()
        report   = engine.summarize_context()
        print(report.headline)

        actions  = engine.get_recent_actions(5)
        hints    = engine.suggest_next_actions()

        # After every plan:
        engine.register_planner_state(plan_result)

        # For "continue my work":
        ctx = engine.build_planner_context()
    """

    _HIGH_THRESHOLD   = 0.75
    _MEDIUM_THRESHOLD = 0.40
    _MAX_PLANNER_HISTORY = 10

    def __init__(
        self,
        context:         "ContextEngine",
        memory:          "MemoryEngine",
        routine:         "RoutineEngine",
        vision:          Optional["VisionSystem"] = None,
        runtime_history: Optional[List[Dict[str, Any]]] = None,
        cache_ttl_s:     float = 10.0,
        verbose:         bool  = False,
    ) -> None:
        """
        Args:
            context:         Running ContextEngine instance.
            memory:          Running MemoryEngine instance.
            routine:         Running RoutineEngine instance.
            vision:          Optional VisionSystem for screen-level awareness.
                             Pass None to operate without screen reading.
            runtime_history: Reference to ORBITRuntime._history list.
            cache_ttl_s:     Seconds to cache the VisionSystem screen summary.
            verbose:         Emit [CONTEXT ENGINE] debug lines.
        """
        self._ctx      = context
        self._mem      = memory
        self._routine  = routine
        self._vision   = vision
        self._history  = runtime_history if runtime_history is not None else []
        self._ttl      = cache_ttl_s
        self.verbose   = verbose

        # Vision cache
        self._screen_cache:    Optional[Dict[str, Any]] = None
        self._screen_cache_ts: float = 0.0

        # Planner state ring buffer
        self._planner_history: List[PlannerState] = []

    # ══════════════════════════════════════════════════════════════════════════
    # Public API — the 5 core capabilities
    # ══════════════════════════════════════════════════════════════════════════

    def detect_current_activity(self) -> ActivitySnapshot:
        """
        Return what the user is currently doing.

        Data sources (priority order)
        ------------------------------
        1. VisionSystem.summarize_screen() — active window title + content type
        2. OS foreground window API         — window title fallback
        3. ContextEngine session state      — last_app / last_website
        4. MemoryEngine preferences         — favorite_editor / favorite_browser

        Returns
        -------
        ActivitySnapshot with app, task, content_type, window_title,
        browser_url, active_process, and confidence.
        """
        self._log("detect_current_activity()")
        screen = self._get_screen_summary()

        # ── Window title resolution ───────────────────────────────────────
        window_title = ""
        content_type = ""
        active_process: Optional[str] = None

        if screen:
            window_title  = screen.get("active_window", "") or ""
            content_type  = screen.get("content_type",  "") or ""
            active_process = screen.get("process_name")

        # Fallback 1: OS window API
        if not window_title:
            window_title = _get_active_window_title_os()
            self._log(f"  [OS] window_title={window_title!r}")

        # ── Derive app name ───────────────────────────────────────────────
        app = self._infer_app_from_window(window_title)

        if not app or app == "Unknown":
            last_app = self._ctx.get_last_app()
            if last_app:
                app = _capitalise(last_app)

        if not app or app == "Unknown":
            app = (
                self._mem.recall("favorite_editor")
                or self._mem.recall("favorite_browser")
                or "the desktop"
            )
            app = _capitalise(app)

        # ── Derive content type ───────────────────────────────────────────
        browser_url = self._ctx.get_active_browser()
        if not content_type:
            if browser_url:
                content_type = "browser"
            elif any(kw in app.lower() for kw in (
                "code", "studio", "pycharm", "notepad", "sublime", "atom", "vim",
                "emacs", "webstorm", "clion", "eclipse"
            )):
                content_type = "code_editor"
            elif any(kw in app.lower() for kw in (
                "terminal", "powershell", "cmd", "bash", "wsl"
            )):
                content_type = "terminal"
            else:
                content_type = "unknown"

        task       = _TASK_MAP.get(content_type, "working on the desktop")
        confidence = 0.90 if screen else (0.65 if window_title else 0.40)

        self._log(
            f"  app={app!r}  task={task!r}  "
            f"content_type={content_type!r}  conf={confidence:.2f}"
        )
        return ActivitySnapshot(
            app            = app,
            task           = task,
            content_type   = content_type,
            window_title   = window_title,
            browser_url    = browser_url,
            active_process = active_process,
            confidence     = confidence,
        )

    def detect_active_project(self) -> Optional[ProjectSnapshot]:
        """
        Infer the active project from the foreground window title or browser URL.

        Strategies
        ----------
        * Code editors embed the file path in their title bar:
            "vision.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code"
        * Browsers on coding sites are treated as project context:
            "orbit/modules/vision.py at main · user/orbit — GitHub"
        * MemoryEngine ``coding_folder`` / ``work_folder`` as fallback.

        Returns
        -------
        ProjectSnapshot or None if no project can be identified.
        """
        self._log("detect_active_project()")
        screen       = self._get_screen_summary()
        window_title = (screen.get("active_window", "") or "") if screen else ""

        # Fallback: OS window title
        if not window_title:
            window_title = _get_active_window_title_os()

        browser_url = self._ctx.get_last_website() or ""
        project = _infer_project_from_window(window_title)

        if project is None and browser_url:
            project = _infer_project_from_browser(browser_url)

        if project is None:
            cf = self._mem.recall("coding_folder") or self._mem.recall("work_folder")
            if cf:
                name = cf.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                project = ProjectSnapshot(name=name, path=cf, confidence=0.40)

        if project:
            self._log(f"  project={project.name!r}  file={project.file!r}")
        else:
            self._log("  no project detected")

        return project

    def summarize_context(self) -> ContextReport:
        """
        Build a full situational-awareness report.

        Combines detect_current_activity(), detect_active_project(),
        get_recent_actions(), suggest_next_actions(), memory state, and
        planner state into a single ContextReport.

        The ``headline`` is a one-sentence answer to "what am I doing?"

        Returns
        -------
        ContextReport dataclass.
        """
        self._log("summarize_context()")

        activity = self.detect_current_activity()
        project  = self.detect_active_project()
        actions  = self.get_recent_actions(5)
        hints    = self.suggest_next_actions()
        mem_snap = self._memory_snapshot()
        planner  = self._current_planner_state()
        hints_d  = self._build_planner_hints(activity, project)
        headline = self._build_headline(activity, project, planner)

        self._log(f"  headline={headline!r}")
        return ContextReport(
            headline        = headline,
            activity        = activity,
            project         = project,
            recent_actions  = actions,
            suggestions     = hints,
            memory_snapshot = mem_snap,
            planner_state   = planner,
            planner_hints   = hints_d,
        )

    def get_recent_actions(self, n: int = 5) -> List[ActionEntry]:
        """
        Return the *n* most recent executed commands (newest first).

        Sources
        -------
        1. ORBITRuntime._history (current-session commands)
        2. RoutineEngine.get_action_log() (persistent cross-session log)

        Returns
        -------
        List of ActionEntry (up to *n* items, deduplicated by command string).
        """
        self._log(f"get_recent_actions(n={n})")
        records: List[ActionEntry] = []
        seen_cmds: set = set()

        # ── Runtime history (freshest) ────────────────────────────────────
        for h in reversed(self._history[-max(n, 20):]):
            cmd     = h.get("command", "")
            status  = h.get("status",  "unknown")
            elapsed = float(h.get("elapsed", 0.0))
            ts      = float(h.get("timestamp", time.time()))
            if cmd and cmd not in seen_cmds:
                records.append(ActionEntry(cmd, status, elapsed, ts))
                seen_cmds.add(cmd)
                if len(records) >= n:
                    break

        # ── Routine log fallback ──────────────────────────────────────────
        if len(records) < n:
            for entry in self._routine.get_action_log(limit=n * 2):
                cmd = entry.get("command", "")
                if cmd and cmd not in seen_cmds:
                    records.append(ActionEntry(cmd, "success", 0.0))
                    seen_cmds.add(cmd)
                    if len(records) >= n:
                        break

        return records[:n]

    def suggest_next_actions(self) -> List[str]:
        """
        Return up to 5 proactive next-step suggestions.

        Sources (merged, deduplicated)
        --------------------------------
        1. RoutineEngine.suggest_routines() — time-aware pattern suggestions
        2. Activity-based hints (e.g. "run terminal" when editing code)
        3. Browser hints (e.g. "clone repository" on GitHub)
        4. Memory-based quick-opens
        5. Planner continuation hints (if last plan was LOW confidence)

        Returns
        -------
        List of plain-English suggestion strings (up to 5).
        """
        self._log("suggest_next_actions()")
        suggestions: List[str] = []

        # 1. RoutineEngine time-aware suggestions
        try:
            suggestions.extend(self._routine.suggest_routines())
        except Exception as exc:
            self._log(f"  RoutineEngine.suggest_routines() failed: {exc}", warn=True)

        # 2. Activity-based hints
        activity = self.detect_current_activity()
        ct = activity.content_type
        if ct == "code_editor":
            project = self.detect_active_project()
            if project and project.file:
                suggestions.append(f"Run {project.file} in the terminal")
            else:
                suggestions.append("Run your code in the terminal")
            suggestions.append("Open the project on GitHub")
        elif ct == "browser":
            url = activity.browser_url or ""
            if any(site in url for site in _CODING_SITES):
                suggestions.append("Clone this repository locally")
            suggestions.append("Search for related documentation")
        elif ct == "terminal":
            suggestions.append("Commit your changes with git")
            suggestions.append("Run the test suite")
        elif ct == "error_dialog":
            suggestions.append("Search for this error on Stack Overflow")

        # 3. Memory quick-opens
        ed = self._mem.recall("favorite_editor")
        # Only suppress the editor open-hint when the user is actually detected
        # in an editor through a real window / vision source (confidence > 0.65).
        # When content_type="code_editor" came from the memory-fallback path
        # (no real window detected), we still want to show the hint.
        in_real_editor = ct in ("code_editor", "terminal") and activity.confidence > 0.65
        if ed and not in_real_editor:
            suggestions.append(f"Open {_capitalise(ed)}")
        br = self._mem.recall("favorite_browser")
        in_real_browser = ct == "browser" and activity.confidence > 0.65
        if br and not in_real_browser:
            suggestions.append(f"Open {_capitalise(br)}")

        # 4. Planner continuation hint
        ps = self._current_planner_state()
        if ps and ps.confidence == "LOW" and ps.goal:
            suggestions.append(f"Retry: {ps.goal!r} (previous plan had low confidence)")

        # Deduplicate preserving order
        seen: set = set()
        unique: List[str] = []
        for s in suggestions:
            key = s.lower().strip()
            if key not in seen:
                seen.add(key)
                unique.append(s)

        return unique[:5]

    # ══════════════════════════════════════════════════════════════════════════
    # Planner state management
    # ══════════════════════════════════════════════════════════════════════════

    def register_planner_state(
        self,
        plan_result: Any,
        *,
        source: str = "unknown",
    ) -> None:
        """
        Record the result of an AgentPlanner or TaskPlanner run.

        Call this after every planning step in ORBITRuntime.run() so the
        Context Engine can factor planner confidence into its suggestions
        and headline.

        Args:
            plan_result: AgentPlanner.PlanResult, TaskPlanner.TaskPlanResult,
                         or any object with ``.confidence`` and ``.score``
                         attributes.  Also accepts a plain dict with the
                         same keys.
            source:      Human label: "AgentPlanner", "TaskPlanner",
                         "NLPParser", "LLM".
        """
        if plan_result is None:
            return

        # Accept both dataclass objects and dicts
        if isinstance(plan_result, dict):
            goal       = plan_result.get("goal", "")
            confidence = str(plan_result.get("confidence", "NONE"))
            score      = float(plan_result.get("score", 0.0))
            tools      = list(plan_result.get("tools_used", []))
            sub_goals  = list(plan_result.get("sub_goals",  []))
        else:
            goal       = getattr(plan_result, "goal",       "")
            confidence = str(getattr(plan_result, "confidence", "NONE"))
            score      = float(getattr(plan_result, "score", 0.0))
            tools      = list(getattr(plan_result, "tools_used", []))
            sub_goals  = list(getattr(plan_result, "sub_goals",  []))

        state = PlannerState(
            goal       = goal,
            confidence = confidence,
            score      = score,
            tools_used = tools,
            sub_goals  = sub_goals,
            source     = source,
        )
        self._planner_history.append(state)
        if len(self._planner_history) > self._MAX_PLANNER_HISTORY:
            self._planner_history.pop(0)

        self._log(
            f"  [PLANNER STATE] goal={goal!r}  conf={confidence}  "
            f"score={score:.2f}  source={source}"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # Planner integration
    # ══════════════════════════════════════════════════════════════════════════

    def build_planner_context(self) -> Dict[str, Any]:
        """
        Build an enriched context dict that TaskPlanner / AgentPlanner
        can consume directly for "continue my work" or any context-aware goal.

        Merges ContextEngine.snapshot() with awareness data, MemoryEngine
        preferences, recent commands, and active project details.

        Returns
        -------
        Dict with all ContextEngine snapshot keys plus:
          ``active_app``, ``active_project``, ``active_file``,
          ``content_type``, ``project_path``, ``project_language``,
          ``recent_commands``, ``planner_confidence``, ``planner_tools``
          and all MemoryEngine preference/location keys.
        """
        self._log("build_planner_context()")
        ctx = self._ctx.snapshot()

        # Inject long-term memory preferences
        self._mem.inject_into_context(ctx)

        # Inject awareness
        activity = self.detect_current_activity()
        project  = self.detect_active_project()

        ctx["active_app"]      = activity.app
        ctx["content_type"]    = activity.content_type
        ctx["window_title"]    = activity.window_title
        if activity.active_process:
            ctx["active_process"] = activity.active_process

        if project:
            ctx["active_project"]  = project.name
            if project.path:
                ctx["project_path"] = project.path
            if project.file:
                ctx["active_file"]  = project.file
            if project.language:
                ctx["project_language"] = project.language

        ctx["recent_commands"] = [a.command for a in self.get_recent_actions(5)]

        # Inject planner state
        ps = self._current_planner_state()
        if ps:
            ctx["planner_confidence"] = ps.confidence
            ctx["planner_score"]      = ps.score
            ctx["planner_tools"]      = ps.tools_used
            ctx["planner_source"]     = ps.source

        return ctx

    def snapshot(self) -> Dict[str, Any]:
        """Return a plain-dict snapshot suitable for JSON serialisation."""
        return self.summarize_context().to_dict()

    # ══════════════════════════════════════════════════════════════════════════
    # VisionSystem cache helpers
    # ══════════════════════════════════════════════════════════════════════════

    def attach_vision(self, vision: "VisionSystem") -> None:
        """Attach or replace the VisionSystem instance and clear the cache."""
        self._vision = vision
        self.invalidate_cache()
        self._log("  [VISION] attached")

    def invalidate_cache(self) -> None:
        """Force the next screen-summary call to re-run OCR."""
        self._screen_cache    = None
        self._screen_cache_ts = 0.0

    def _get_screen_summary(self) -> Optional[Dict[str, Any]]:
        """
        Return the VisionSystem screen summary, using an in-memory cache
        to avoid redundant OCR within the same TTL window.
        Returns None when VisionSystem is unavailable or raises.
        """
        if self._vision is None:
            return None

        now = time.monotonic()
        if (
            self._screen_cache is not None
            and (now - self._screen_cache_ts) < self._ttl
        ):
            self._log("  [cache] using cached screen summary")
            return self._screen_cache

        try:
            result = self._vision.summarize_screen()
            if result.get("status") == "success":
                self._screen_cache    = result
                self._screen_cache_ts = now
                self._log(
                    f"  [vision] content_type={result.get('content_type')!r}"
                    f"  window={result.get('active_window')!r}"
                )
                return result
        except Exception as exc:
            self._log(f"  [vision] summarize_screen() failed: {exc}", warn=True)

        return None

    # ══════════════════════════════════════════════════════════════════════════
    # Private helpers
    # ══════════════════════════════════════════════════════════════════════════

    def _current_planner_state(self) -> Optional[PlannerState]:
        """Return the most recent registered planner state, or None."""
        return self._planner_history[-1] if self._planner_history else None

    def _memory_snapshot(self) -> Dict[str, Any]:
        """Return key MemoryEngine values as a plain dict."""
        keys = (
            "favorite_editor", "favorite_browser", "coding_folder",
            "preferred_music_app", "favorite_terminal", "work_folder",
        )
        out: Dict[str, Any] = {}
        for k in keys:
            v = self._mem.recall(k)
            if v is not None:
                out[k] = v
        return out

    def _build_planner_hints(
        self,
        activity: ActivitySnapshot,
        project:  Optional[ProjectSnapshot],
    ) -> Dict[str, Any]:
        """Build the enriched planner context dict (used inside ContextReport)."""
        hints: Dict[str, Any] = self._ctx.snapshot()
        self._mem.inject_into_context(hints)
        hints["active_app"]   = activity.app
        hints["content_type"] = activity.content_type
        if project:
            hints["active_project"] = project.name
            if project.path:
                hints["project_path"] = project.path
            if project.file:
                hints["active_file"] = project.file
        hints["recent_commands"] = [a.command for a in self.get_recent_actions(5)]
        ps = self._current_planner_state()
        if ps:
            hints["planner_confidence"] = ps.confidence
        return hints

    def _build_headline(
        self,
        activity: ActivitySnapshot,
        project:  Optional[ProjectSnapshot],
        planner:  Optional[PlannerState],
    ) -> str:
        """
        Compose a one-sentence human answer to "what am I doing?"

        Examples
        --------
        "You are editing orbit/context_engine.py in Visual Studio Code
         (browser open on github.com)."
        "You are browsing the web in Google Chrome."
        "You are running commands in PowerShell."
        "You are writing code in PyCharm on the 'orbit' project."
        """
        task = activity.task
        app  = activity.app

        # Core sentence
        if project and project.file:
            proj_part = f" {project.file}"
            if project.name and project.name.lower() not in project.file.lower():
                proj_part += f" in the '{project.name}' project"
            headline = f"You are {task}{proj_part}"
        elif project and project.name:
            headline = f"You are {task} on the '{project.name}' project"
        else:
            headline = f"You are {task}"

        # Append app name
        if app and app not in ("Unknown", "the desktop"):
            headline += f" in {app}"

        # Mention browser context if not in browser mode
        url = self._ctx.get_last_website() or activity.browser_url or ""
        if url and activity.content_type != "browser":
            domain = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
            headline += f" (browser open on {domain})"

        # Planner hint
        if (planner and planner.confidence == "LOW"
                and planner.goal and planner.goal != "continue my work"):
            headline += f". Last plan for '{planner.goal}' had low confidence"

        return headline.rstrip(".") + "."

    def _infer_app_from_window(self, title: str) -> str:
        """Map a raw window title to a human-readable app name."""
        if not title:
            return "Unknown"
        t_lower = title.lower()
        for keyword, human_name in sorted(_APP_TITLE_MAP, key=lambda x: -len(x[0])):
            if keyword in t_lower:
                return human_name
        for sep in (" — ", " - ", " | ", " · "):
            if sep in title:
                return title.rsplit(sep, 1)[-1].strip()
        return title[:40].strip() if title else "Unknown"

    def _log(self, msg: str, warn: bool = False) -> None:
        """Emit a [CONTEXT ENGINE] log line when verbose=True."""
        full = f"[CONTEXT ENGINE] {msg}"
        if warn:
            log_engine.warning(full)
        else:
            log_engine.debug(full)
        if self.verbose:
            print(full)

    def __repr__(self) -> str:
        vision_status = "with vision" if self._vision else "no vision"
        planner_info  = (
            f"planner={self._planner_history[-1].confidence}"
            if self._planner_history else "no planner"
        )
        return (
            f"<OrbitContextEngine "
            f"ctx={self._ctx!r} "
            f"{vision_status} "
            f"{planner_info}>"
        )


# ── Module-level helpers (shared by both classes) ─────────────────────────────

def _capitalise(s: str) -> str:
    """'visual studio code' → 'Visual Studio Code'"""
    return " ".join(w.capitalize() for w in s.split()) if s else s


def _infer_project_from_window(title: str) -> Optional[ProjectSnapshot]:
    """
    Extract project name, path, and file from a window title.

    Handles patterns from VS Code, PyCharm, Sublime, etc.:
      "vision.py — orbit [c:/Users/LENOVO/orbit] — Visual Studio Code"
      "main.py - PyCharm"
    """
    if not title:
        return None

    file_match = _FILE_TITLE_RE.search(title)
    file_name  = file_match.group("file") if file_match else None

    language: Optional[str] = None
    if file_name and "." in file_name:
        ext      = file_name.rsplit(".", 1)[-1].lower()
        language = _LANG_MAP.get(f".{ext}")

    path: Optional[str] = None
    name: Optional[str] = None
    dir_match = _PROJECT_DIR_RE.search(title)
    if dir_match:
        raw_path = (dir_match.group("path") or dir_match.group("bare") or "").strip()
        if raw_path:
            path = raw_path.replace("\\", "/").rstrip("/")
            name = path.rsplit("/", 1)[-1] if "/" in path else path

    if not name:
        # Collect candidate tokens by splitting on all separators.
        # Strategy: try each primary separator (em-dash variants) first;
        # each resulting segment is further sub-split on " - " to handle
        # titles like:
        #   "index.js—myapp - Sublime Text"    (em-dash without spaces)
        #   "index.js — myapp - Sublime Text"  (em-dash with spaces)
        #   "vision.py — orbit — Visual Studio Code"
        _KNOWN_APPS_LOWER = frozenset({
            "visual studio code", "vscode", "pycharm", "sublime text",
            "notepad++", "notepad", "atom", "webstorm", "intellij idea",
            "android studio", "google chrome", "chrome", "firefox",
            "microsoft edge", "opera", "brave", "safari",
        })
        file_stem = (file_name.rsplit(".", 1)[0] if file_name else "").lower()
        candidates: List[str] = []

        # Split on primary em-dash variants first
        split_done = False
        for primary_sep in (" — ", "—", "–"):
            primary_parts = [p.strip() for p in title.split(primary_sep) if p.strip()]
            if len(primary_parts) >= 2:
                # Sub-split every segment on " - " and collect flat list
                for part in primary_parts:
                    for sub in [s.strip() for s in part.split(" - ") if s.strip()]:
                        if sub and sub not in candidates:
                            candidates.append(sub)
                split_done = True
                break

        if not split_done:
            # Fallback: just split on " - "
            for sub in [p.strip() for p in title.split(" - ") if p.strip()]:
                if sub not in candidates:
                    candidates.append(sub)

        for candidate in candidates:
            if (
                "." not in candidate
                and len(candidate) > 1
                and candidate.lower() != file_stem
                and candidate.lower() not in _KNOWN_APPS_LOWER
            ):
                name = candidate
                break

    if not (name or file_name):
        return None

    # If we have no file extension and no directory path, the title is likely
    # a plain window name (e.g. "Untitled Document") — don't fabricate a project.
    if not file_name and not path:
        return None

    return ProjectSnapshot(
        name       = name or (file_name or "").rsplit(".", 1)[0],
        path       = path,
        file       = file_name,
        language   = language,
        confidence = 0.80 if path else (0.60 if file_name else 0.35),
    )


def _infer_project_from_browser(url: str) -> Optional[ProjectSnapshot]:
    """
    Infer a project from a browser URL on known coding sites.

    Example: "https://github.com/user/orbit/blob/main/vision.py"
      → ProjectSnapshot(name="orbit", file="vision.py")
    """
    if not url:
        return None

    gh_match = re.search(
        # bitbucket.org — note .org not .com
        r"(?:github\.com|gitlab\.com|bitbucket\.org)/[^/]+/(?P<repo>[^/?#\s]+)",
        url, re.IGNORECASE,
    )
    if gh_match:
        repo = gh_match.group("repo")
        if repo.endswith(".git"):
            repo = repo[:-4]
        url_path   = url[gh_match.end():] if gh_match.end() < len(url) else ""
        file_match = _FILE_TITLE_RE.search(url_path)
        file_name  = file_match.group("file") if file_match else None
        language: Optional[str] = None
        if file_name and "." in file_name:
            ext      = file_name.rsplit(".", 1)[-1].lower()
            language = _LANG_MAP.get(f".{ext}")
        return ProjectSnapshot(name=repo, file=file_name, language=language, confidence=0.65)

    if any(site in url for site in _CODING_SITES):
        return ProjectSnapshot(name="web project", confidence=0.30)

    return None
