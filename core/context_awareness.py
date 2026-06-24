"""
ORBIT — core/context_awareness.py
===================================
High-level situational awareness engine for the ORBIT AI assistant.

Responsibilities
----------------
  * Synthesise data from multiple ORBIT subsystems into a coherent
    picture of what the user is currently doing.
  * Answer questions like "what am I doing?", "what am I working on?",
    and "continue my work".
  * Never modify execution-engine behaviour — read-only access to all
    dependencies (VisionSystem is called in observe-only mode).

Architecture
------------
  ContextAwarenessEngine
    ├── ContextEngine      (session memory: last_app, last_website, history)
    ├── MemoryEngine       (long-term: preferences, aliases, behaviour)
    ├── RoutineEngine      (action log, patterns, proactive suggestions)
    ├── VisionSystem       (optional: active window, screen summary)
    └── runtime_history    (optional: list of {command, status, …})

Public API
----------
  detect_current_activity()  → ActivityContext
  detect_active_project()    → Optional[ProjectContext]
  summarize_context()        → ContextSummary
  get_recent_actions(n)      → List[ActionRecord]
  suggest_next_actions()     → List[str]

  build_planner_context()    → Dict  (enriched snapshot for TaskPlanner)
  snapshot()                 → Dict  (plain dict for logging / serialisation)

Integration (main.py)
---------------------
  # Instantiate once in ORBITRuntime.__init__()
  from core.context_awareness import ContextAwarenessEngine
  self.awareness = ContextAwarenessEngine(
      context        = self.context,
      memory         = self.memory,
      routine        = self.routine,
      vision         = None,          # set later when VisionSystem is ready
      runtime_history= self._history,
  )

  # In CLI REPL
  "what am i doing"   → print(awareness.summarize_context().headline)
  "continue my work"  → planner enriched with awareness.build_planner_context()

Safety
------
  * VisionSystem is never called with click_text() or any mutating method.
  * All exceptions from VisionSystem are caught — the engine degrades
    gracefully when the screen cannot be read.
  * No side-effects on any other subsystem.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from core.context_engine  import ContextEngine
    from core.memory_engine   import MemoryEngine
    from core.routine_engine  import RoutineEngine
    from modules.vision       import VisionSystem

log = logging.getLogger("orbit.awareness")

# ─────────────────────────────────────────────────────────────────────────────
# Window-title → human app name mapping
# ─────────────────────────────────────────────────────────────────────────────
_APP_TITLE_MAP: List[tuple[str, str]] = [
    # Editors / IDEs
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
    # Browsers
    ("google chrome",      "Google Chrome"),
    ("chrome",             "Google Chrome"),
    ("firefox",            "Firefox"),
    ("microsoft edge",     "Microsoft Edge"),
    ("msedge",             "Microsoft Edge"),
    ("opera",              "Opera"),
    ("brave",              "Brave"),
    # Terminals
    ("windows terminal",   "Windows Terminal"),
    ("powershell",         "PowerShell"),
    ("cmd",                "Command Prompt"),
    ("command prompt",     "Command Prompt"),
    ("git bash",           "Git Bash"),
    ("mintty",             "Git Bash"),
    ("wsl",                "WSL Terminal"),
    # Office / productivity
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
    # Communication
    ("microsoft teams",    "Microsoft Teams"),
    ("slack",              "Slack"),
    ("discord",            "Discord"),
    ("zoom",               "Zoom"),
    ("skype",              "Skype"),
    # Media
    ("spotify",            "Spotify"),
    ("vlc",                "VLC"),
    ("windows media player", "Windows Media Player"),
    # File management
    ("file explorer",      "File Explorer"),
    ("windows explorer",   "File Explorer"),
    ("explorer",           "File Explorer"),
    # Design
    ("figma",              "Figma"),
    ("photoshop",          "Photoshop"),
    ("gimp",               "GIMP"),
    ("blender",            "Blender"),
]

# content_type → human task description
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

# Common code-file extensions and their language names
_LANG_MAP: Dict[str, str] = {
    ".py":   "Python",  ".js":  "JavaScript", ".ts":  "TypeScript",
    ".java": "Java",    ".cpp": "C++",         ".c":   "C",
    ".cs":   "C#",      ".go":  "Go",          ".rs":  "Rust",
    ".rb":   "Ruby",    ".php": "PHP",         ".html":"HTML",
    ".css":  "CSS",     ".sh":  "Shell",       ".ps1": "PowerShell",
    ".sql":  "SQL",     ".md":  "Markdown",    ".json":"JSON",
    ".yaml": "YAML",    ".yml": "YAML",        ".toml":"TOML",
    ".tf":   "Terraform",
}

# Patterns for extracting "file.ext" from window titles like:
#   "vision.py — orbit [c:/Users/…/orbit] — Visual Studio Code"
#   "main.py - PyCharm"
_FILE_TITLE_RE = re.compile(
    r"(?P<file>[\w\-\.]+\.(?:py|js|ts|java|cpp|c|cs|go|rs|rb|php|html|css"
    r"|sh|ps1|sql|md|json|yaml|yml|toml|tf|txt|cfg|ini|env|lock|xml|vue|jsx|tsx))",
    re.IGNORECASE,
)

# Patterns for extracting project folder from titles like:
#   "vision.py — orbit [c:/Users/LENOVO/orbit]"
_PROJECT_DIR_RE = re.compile(
    r"\[(?P<path>[a-zA-Z]:[/\\][^\]]+?)\]"   # [C:/path/to/project]
    r"|(?P<bare>[a-zA-Z]:[/\\][^\s\]—–|]+)",  # bare drive path
    re.IGNORECASE,
)

# Keywords that indicate the user is on a coding site in the browser
_CODING_SITES = frozenset({
    "github", "gitlab", "bitbucket", "stackoverflow", "codepen",
    "replit", "codesandbox", "jsfiddle", "leetcode", "hackerrank",
    "docs.python", "developer.mozilla", "readthedocs",
})

# ─────────────────────────────────────────────────────────────────────────────
# Dataclasses
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ActivityContext:
    """
    What the user is doing right now.

    Attributes
    ----------
    app          : Human-readable application name (e.g. "Visual Studio Code").
    task         : Plain-English task description (e.g. "writing code").
    content_type : VisionSystem content classifier (e.g. "code_editor").
    window_title : Raw foreground window title string.
    browser_url  : Active browser URL from ContextEngine (if relevant).
    confidence   : 0.0–1.0 — how certain we are about the detected activity.
    """
    app:          str
    task:         str
    content_type: str
    window_title: str
    browser_url:  Optional[str] = None
    confidence:   float = 0.5

    def to_dict(self) -> Dict[str, Any]:
        return {
            "app":          self.app,
            "task":         self.task,
            "content_type": self.content_type,
            "window_title": self.window_title,
            "browser_url":  self.browser_url,
            "confidence":   round(self.confidence, 3),
        }


@dataclass
class ProjectContext:
    """
    The project / file the user is currently focused on.

    Attributes
    ----------
    name       : Short project or folder name (e.g. "orbit").
    path       : Absolute path if extractable (e.g. "c:/Users/LENOVO/orbit").
    file       : Current file name (e.g. "vision.py").
    language   : Programming language, if determinable (e.g. "Python").
    confidence : 0.0–1.0.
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
class ActionRecord:
    """One entry from the recent command history."""
    command: str
    status:  str   # "success" | "partial" | "error"
    elapsed: float

    def to_dict(self) -> Dict[str, Any]:
        return {"command": self.command, "status": self.status, "elapsed": self.elapsed}


@dataclass
class ContextSummary:
    """
    Full situational-awareness snapshot.

    Returned by :meth:`ContextAwarenessEngine.summarize_context`.

    Attributes
    ----------
    headline        : One-sentence human-readable summary.
    activity        : Detected current activity.
    project         : Detected active project (or None).
    recent_actions  : List of recent command strings.
    suggestions     : Proactive next-step hints.
    memory_snapshot : Key preferences from MemoryEngine.
    planner_hints   : Enriched context dict for TaskPlanner.
    timestamp       : Unix epoch when snapshot was taken.
    """
    headline:        str
    activity:        ActivityContext
    project:         Optional[ProjectContext]
    recent_actions:  List[ActionRecord]
    suggestions:     List[str]
    memory_snapshot: Dict[str, Any]
    planner_hints:   Dict[str, Any]
    timestamp:       float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "headline":        self.headline,
            "activity":        self.activity.to_dict(),
            "project":         self.project.to_dict() if self.project else None,
            "recent_actions":  [a.to_dict() for a in self.recent_actions],
            "suggestions":     self.suggestions,
            "memory_snapshot": self.memory_snapshot,
            "planner_hints":   self.planner_hints,
            "timestamp":       self.timestamp,
        }


# ─────────────────────────────────────────────────────────────────────────────
# ContextAwarenessEngine
# ─────────────────────────────────────────────────────────────────────────────

class ContextAwarenessEngine:
    """
    High-level situational awareness for ORBIT.

    Combines data from ContextEngine, MemoryEngine, RoutineEngine, and
    VisionSystem into structured answers about what the user is doing.

    All methods are **read-only** with respect to their dependencies.
    VisionSystem.summarize_screen() is called at most once per
    :meth:`summarize_context` call; the result is cached for
    ``cache_ttl_s`` seconds (default 10) to avoid redundant OCR passes.

    Usage
    -----
        from core.context_awareness import ContextAwarenessEngine

        awareness = ContextAwarenessEngine(
            context        = self.context,
            memory         = self.memory,
            routine        = self.routine,
        )

        activity = awareness.detect_current_activity()
        project  = awareness.detect_active_project()
        summary  = awareness.summarize_context()
        print(summary.headline)

        actions  = awareness.get_recent_actions(5)
        hints    = awareness.suggest_next_actions()
    """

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
            context:         The running ContextEngine instance.
            memory:          The running MemoryEngine instance.
            routine:         The running RoutineEngine instance.
            vision:          Optional VisionSystem for screen-level awareness.
                             Pass None to operate without screen reading.
            runtime_history: Reference to ORBITRuntime._history list.
                             Used by get_recent_actions() to include commands
                             that happened before RoutineEngine was updated.
            cache_ttl_s:     Seconds to cache the VisionSystem screen summary.
            verbose:         Emit [AWARENESS] debug lines.
        """
        self._ctx      = context
        self._mem      = memory
        self._routine  = routine
        self._vision   = vision
        self._history  = runtime_history or []
        self._ttl      = cache_ttl_s
        self.verbose   = verbose

        # Screen-summary cache to avoid repeated OCR
        self._screen_cache: Optional[Dict[str, Any]] = None
        self._screen_cache_ts: float = 0.0

    # ══════════════════════════════════════════════════════════════════════════
    # Public API
    # ══════════════════════════════════════════════════════════════════════════

    def detect_current_activity(self) -> ActivityContext:
        """
        Return what the user is currently doing.

        Data sources (in priority order)
        ---------------------------------
        1. VisionSystem.summarize_screen() — active window + content type
        2. ContextEngine.get_last_app() / get_last_website()
        3. MemoryEngine preferences (favorite_editor, favorite_browser)

        Returns
        -------
        ActivityContext with app, task, content_type, window_title, browser_url.
        """
        self._log("detect_current_activity()")
        screen = self._get_screen_summary()

        window_title  = screen.get("active_window", "")   if screen else ""
        content_type  = screen.get("content_type", "")    if screen else ""
        browser_url   = self._ctx.get_active_browser()

        # Derive human app name from window title
        app = self._infer_app_from_window(window_title)

        # If window detection failed, fall back to ContextEngine session state
        if not app or app == "Unknown":
            last_app = self._ctx.get_last_app()
            if last_app:
                app = self._capitalise(last_app)

        # If still unknown, check memory for favorite editor/browser
        if not app or app == "Unknown":
            app = self._mem.recall("favorite_editor") or \
                  self._mem.recall("favorite_browser") or \
                  "the desktop"
            app = self._capitalise(app)

        # Default content_type when VisionSystem is unavailable
        if not content_type:
            if browser_url:
                content_type = "browser"
            elif any(kw in app.lower() for kw in ("code", "studio", "pycharm",
                                                    "notepad", "sublime", "atom")):
                content_type = "code_editor"
            else:
                content_type = "unknown"

        task       = _TASK_MAP.get(content_type, "working on the desktop")
        confidence = 0.85 if screen else 0.50

        self._log(
            f"  app={app!r}  task={task!r}  "
            f"content_type={content_type!r}  conf={confidence:.2f}"
        )
        return ActivityContext(
            app          = app,
            task         = task,
            content_type = content_type,
            window_title = window_title,
            browser_url  = browser_url,
            confidence   = confidence,
        )

    def detect_active_project(self) -> Optional[ProjectContext]:
        """
        Infer the active project from the foreground window title.

        Strategies
        ----------
        * Code editors embed the file path in their title bar:
            "vision.py — orbit [C:/Users/LENOVO/orbit] — Visual Studio Code"
        * Browsers on coding sites are treated as project context:
            "orbit/modules/vision.py at main · some-user/orbit"
        * MemoryEngine ``coding_folder`` provides the fallback project path.

        Returns
        -------
        ProjectContext or None if no project can be identified.
        """
        self._log("detect_active_project()")
        screen       = self._get_screen_summary()
        window_title = screen.get("active_window", "") if screen else ""
        browser_url  = self._ctx.get_last_website() or ""

        project = self._infer_project_from_window(window_title)

        # Try browser URL for coding sites
        if project is None and browser_url:
            project = self._infer_project_from_browser(browser_url)

        # Fall back to MemoryEngine coding_folder
        if project is None:
            cf = self._mem.recall("coding_folder") or \
                 self._mem.recall("work_folder")
            if cf:
                name = cf.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                project = ProjectContext(
                    name       = name,
                    path       = cf,
                    confidence = 0.45,
                )

        if project:
            self._log(f"  project={project.name!r}  file={project.file!r}")
        else:
            self._log("  no project detected")

        return project

    def summarize_context(self) -> ContextSummary:
        """
        Build a full situational-awareness snapshot.

        Combines detect_current_activity(), detect_active_project(),
        get_recent_actions(), suggest_next_actions(), and memory state
        into a single ContextSummary object.

        The ``headline`` attribute is a one-sentence human answer to
        "what am I doing?".

        Returns
        -------
        ContextSummary dataclass.
        """
        self._log("summarize_context()")

        activity = self.detect_current_activity()
        project  = self.detect_active_project()
        actions  = self.get_recent_actions(5)
        hints    = self.suggest_next_actions()
        mem_snap = self._memory_snapshot()

        headline = self._build_headline(activity, project)
        planner  = self._build_planner_hints(activity, project)

        self._log(f"  headline={headline!r}")
        return ContextSummary(
            headline        = headline,
            activity        = activity,
            project         = project,
            recent_actions  = actions,
            suggestions     = hints,
            memory_snapshot = mem_snap,
            planner_hints   = planner,
        )

    def get_recent_actions(self, n: int = 5) -> List[ActionRecord]:
        """
        Return the *n* most recent executed commands (newest first).

        Sources
        -------
        1. ORBITRuntime._history (session-level, includes all commands)
        2. RoutineEngine.get_action_log() (persistent cross-session log)

        Returns
        -------
        List of ActionRecord (up to *n* items).
        """
        self._log(f"get_recent_actions(n={n})")
        records: List[ActionRecord] = []

        # Runtime history (freshest — current session only)
        for h in reversed(self._history[-max(n, 20):]):
            cmd     = h.get("command", "")
            status  = h.get("status",  "unknown")
            elapsed = float(h.get("elapsed", 0.0))
            if cmd:
                records.append(ActionRecord(cmd, status, elapsed))
                if len(records) >= n:
                    break

        # If we need more, pull from RoutineEngine persistent log
        if len(records) < n:
            for entry in self._routine.get_action_log(limit=n * 2):
                cmd    = entry.get("command", "")
                status = "success"   # routine log only records successes
                if cmd and not any(r.command == cmd for r in records):
                    records.append(ActionRecord(cmd, status, 0.0))
                    if len(records) >= n:
                        break

        return records[:n]

    def suggest_next_actions(self) -> List[str]:
        """
        Return up to 5 suggested next actions for the user.

        Sources (merged, deduplicated)
        -----
        1. RoutineEngine.suggest_routines() — time-aware pattern suggestions
        2. Activity-based hints (e.g. "open terminal" if editing code)
        3. Browser hints (e.g. "search docs" if on a coding site)
        4. Memory-based quick-open hints (favorite editor/browser)

        Returns
        -------
        List of plain-English suggestion strings.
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
            suggestions.append("Run your code in the terminal")
            suggestions.append("Open the project on GitHub")
        elif ct == "browser":
            url = activity.browser_url or ""
            if any(site in url for site in _CODING_SITES):
                suggestions.append("Clone this repository locally")
            suggestions.append("Search for related documentation")
        elif ct == "terminal":
            suggestions.append("Commit your changes with git")
        elif ct == "error_dialog":
            suggestions.append("Search for this error on Stack Overflow")

        # 3. Memory quick-opens
        ed = self._mem.recall("favorite_editor")
        # Only suppress the editor hint when the user is confirmed in a real
        # editor via a window title or VisionSystem (confidence > 0.65).
        # A memory-fallback detection (confidence 0.50) should not hide the hint.
        in_real_editor = (
            activity.content_type in ("code_editor", "terminal")
            and activity.confidence > 0.65
        )
        if ed and not in_real_editor:
            suggestions.append(f"Open {self._capitalise(ed)}")
        br = self._mem.recall("favorite_browser")
        if br and activity.content_type not in ("browser",):
            suggestions.append(f"Open {self._capitalise(br)}")

        # Deduplicate preserving order
        seen: set = set()
        unique: List[str] = []
        for s in suggestions:
            key = s.lower()
            if key not in seen:
                seen.add(key)
                unique.append(s)

        return unique[:5]

    # ══════════════════════════════════════════════════════════════════════════
    # Planner integration
    # ══════════════════════════════════════════════════════════════════════════

    def build_planner_context(self) -> Dict[str, Any]:
        """
        Build an enriched context dict that TaskPlanner / AgentPlanner can
        consume directly to execute "continue my work" or other
        context-aware goals.

        Merges ContextEngine.snapshot() with awareness data and
        MemoryEngine preferences.

        Returns
        -------
        Dict with all ContextEngine snapshot keys plus:
          ``active_app``, ``active_project``, ``active_file``,
          ``content_type``, ``project_path``, ``recent_commands``
          and all MemoryEngine preference / location keys.
        """
        self._log("build_planner_context()")
        ctx = self._ctx.snapshot()

        # Inject long-term memory
        self._mem.inject_into_context(ctx)

        # Inject awareness
        activity = self.detect_current_activity()
        project  = self.detect_active_project()

        ctx["active_app"]     = activity.app
        ctx["content_type"]   = activity.content_type
        ctx["window_title"]   = activity.window_title

        if project:
            ctx["active_project"] = project.name
            if project.path:
                ctx["project_path"] = project.path
            if project.file:
                ctx["active_file"] = project.file
            if project.language:
                ctx["active_language"] = project.language

        ctx["recent_commands"] = [
            a.command for a in self.get_recent_actions(5)
        ]

        return ctx

    def snapshot(self) -> Dict[str, Any]:
        """Return a plain-dict snapshot suitable for JSON serialisation."""
        summary = self.summarize_context()
        return summary.to_dict()

    # ══════════════════════════════════════════════════════════════════════════
    # Private helpers — screen summary
    # ══════════════════════════════════════════════════════════════════════════

    def _get_screen_summary(self) -> Optional[Dict[str, Any]]:
        """
        Return the VisionSystem screen summary, using an in-memory cache
        to avoid redundant OCR within the same cache window.

        Returns None when VisionSystem is unavailable or raises.
        """
        if self._vision is None:
            return None

        now = time.monotonic()
        if (self._screen_cache is not None
                and (now - self._screen_cache_ts) < self._ttl):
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

    def invalidate_cache(self) -> None:
        """Force the next screen-summary call to re-run OCR."""
        self._screen_cache    = None
        self._screen_cache_ts = 0.0

    # ══════════════════════════════════════════════════════════════════════════
    # Private helpers — inference
    # ══════════════════════════════════════════════════════════════════════════

    def _infer_app_from_window(self, title: str) -> str:
        """
        Map a raw window title to a human-readable app name.

        Tries longest-match against _APP_TITLE_MAP, falls back to
        the last word-group before common separators (" — ", " - ", " | ").
        """
        if not title:
            return "Unknown"
        t_lower = title.lower()
        # Longest match first (sort by key length descending)
        for keyword, human_name in sorted(_APP_TITLE_MAP, key=lambda x: -len(x[0])):
            if keyword in t_lower:
                return human_name

        # Fallback: extract app name after last separator
        for sep in (" — ", " - ", " | ", " · "):
            if sep in title:
                return title.rsplit(sep, 1)[-1].strip()

        # Return the full title, truncated
        return title[:40].strip() if title else "Unknown"

    def _infer_task_from_content(self, content_type: str, app: str) -> str:
        """Map content_type + app to a task description."""
        task = _TASK_MAP.get(content_type, "")
        if not task:
            # Fallback from app name
            a_lower = app.lower()
            if any(k in a_lower for k in ("code", "pycharm", "studio", "notepad")):
                task = "writing code"
            elif any(k in a_lower for k in ("chrome", "firefox", "edge", "brave")):
                task = "browsing the web"
            elif any(k in a_lower for k in ("terminal", "powershell", "cmd", "bash")):
                task = "running commands"
            else:
                task = "working"
        return task

    def _infer_project_from_window(self, title: str) -> Optional[ProjectContext]:
        """
        Extract project name, path, and file from a window title.

        Handles the patterns emitted by VS Code, PyCharm, and similar editors:
          "vision.py — orbit [c:/Users/LENOVO/orbit] — Visual Studio Code"
          "main.py - PyCharm"
          "orbit — Sublime Text"
        """
        if not title:
            return None

        # Try to extract file name
        file_match = _FILE_TITLE_RE.search(title)
        file_name  = file_match.group("file") if file_match else None

        # Language from extension
        language: Optional[str] = None
        if file_name and "." in file_name:
            ext = file_name.rsplit(".", 1)[-1].lower()
            language = _LANG_MAP.get(f".{ext}")

        # Try to extract directory path from title (e.g. [C:/path])
        path: Optional[str]  = None
        name: Optional[str]  = None
        dir_match = _PROJECT_DIR_RE.search(title)
        if dir_match:
            raw_path = (dir_match.group("path") or dir_match.group("bare") or "").strip()
            if raw_path:
                path = raw_path.replace("\\", "/").rstrip("/")
                name = path.rsplit("/", 1)[-1] if "/" in path else path

        # Fallback project name from title separators (before app name)
        if not name:
            _KNOWN_APPS_LOWER = frozenset({
                "visual studio code", "vscode", "pycharm", "sublime text",
                "notepad++", "notepad", "atom", "webstorm", "intellij idea",
                "android studio", "google chrome", "chrome", "firefox",
                "microsoft edge", "opera", "brave", "safari",
            })
            file_stem = (file_name.rsplit(".", 1)[0] if file_name else "").lower()
            candidates: List[str] = []
            split_done = False
            for primary_sep in (" \u2014 ", "\u2014", "\u2013"):
                primary_parts = [p.strip() for p in title.split(primary_sep) if p.strip()]
                if len(primary_parts) >= 2:
                    for part in primary_parts:
                        for sub in [s.strip() for s in part.split(" - ") if s.strip()]:
                            if sub and sub not in candidates:
                                candidates.append(sub)
                    split_done = True
                    break
            if not split_done:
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

        # Avoid fabricating a project from a plain window name with no file/path
        if not file_name and not path:
            return None

        return ProjectContext(
            name       = name or (file_name or "").rsplit(".", 1)[0],
            path       = path,
            file       = file_name,
            language   = language,
            confidence = 0.75 if path else (0.55 if file_name else 0.35),
        )

    def _infer_project_from_browser(self, url: str) -> Optional[ProjectContext]:
        """
        Infer a project from a browser URL on known coding sites.

        Example: "https://github.com/some-user/orbit/blob/main/vision.py"
          → ProjectContext(name="orbit", file="vision.py")
        """
        if not url:
            return None

        # GitHub / GitLab style: /user/repo/...
        gh_match = re.search(
            r"(?:github|gitlab|bitbucket)\.com/[^/]+/(?P<repo>[^/?\s]+)",
            url, re.IGNORECASE,
        )
        if gh_match:
            repo = gh_match.group("repo")
            # Strip .git suffix (exact, not character-strip)
            if repo.endswith(".git"):
                repo = repo[:-4]
            # Only search for file names in the URL PATH (after the repo name),
            # not in the domain portion — avoids matching "github.c" from "github.com"
            url_path = url[gh_match.end():] if gh_match.end() < len(url) else ""
            file_match = _FILE_TITLE_RE.search(url_path)
            file_name  = file_match.group("file") if file_match else None
            language: Optional[str] = None
            if file_name and "." in file_name:
                ext      = file_name.rsplit(".", 1)[-1].lower()
                language = _LANG_MAP.get(f".{ext}")
            return ProjectContext(
                name       = repo,
                file       = file_name,
                language   = language,
                confidence = 0.65,
            )

        # Generic coding site — just tag it as "web project"
        if any(site in url for site in _CODING_SITES):
            return ProjectContext(
                name       = "web project",
                confidence = 0.30,
            )

        return None

    # ══════════════════════════════════════════════════════════════════════════
    # Private helpers — summary building
    # ══════════════════════════════════════════════════════════════════════════

    def _build_headline(
        self,
        activity: ActivityContext,
        project: Optional[ProjectContext],
    ) -> str:
        """
        Compose a one-sentence human answer to "what am I doing?".

        Examples
        --------
        "You are editing orbit/vision.py in Visual Studio Code while Chrome
         is open on GitHub."
        "You are browsing the web in Google Chrome."
        "You are running commands in PowerShell."
        """
        parts: List[str] = []

        # Core: task + app
        task = activity.task
        app  = activity.app
        if project and project.file:
            parts.append(f"You are {task} {project.file}")
            if project.name and project.name.lower() not in project.file.lower():
                parts[0] += f" in the {project.name!r} project"
        elif project and project.name:
            parts.append(f"You are {task} on the {project.name!r} project")
        else:
            parts.append(f"You are {task}")

        # Append app
        if app and app not in ("Unknown", "the desktop"):
            parts[0] += f" in {app}"

        headline = parts[0] if parts else f"You are {task} in {app}"

        # Mention other visible context
        url = self._ctx.get_last_website() or activity.browser_url or ""
        if url and activity.content_type != "browser":
            domain = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
            headline += f" (browser open on {domain})"

        return headline + "."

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
        activity: ActivityContext,
        project: Optional[ProjectContext],
    ) -> Dict[str, Any]:
        """Build the enriched planner context dict."""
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
        return hints

    # ══════════════════════════════════════════════════════════════════════════
    # Private helpers — misc
    # ══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _capitalise(s: str) -> str:
        """'visual studio code' → 'Visual Studio Code'"""
        return " ".join(w.capitalize() for w in s.split()) if s else s

    def _log(self, msg: str, warn: bool = False) -> None:
        """Emit a [AWARENESS] log line when verbose=True."""
        full = f"[AWARENESS] {msg}"
        if warn:
            log.warning(full)
        else:
            log.debug(full)
        if self.verbose:
            print(full)

    def __repr__(self) -> str:
        vision_status = "with vision" if self._vision else "no vision"
        return (
            f"<ContextAwarenessEngine "
            f"ctx={self._ctx!r} "
            f"{vision_status}>"
        )
