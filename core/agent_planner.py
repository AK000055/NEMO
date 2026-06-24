"""
ORBIT — core/agent_planner.py
==============================
Registry-aware goal planner for the ORBIT AI assistant.

Sits BEFORE NLPWorkflowParser in the pipeline:

    User goal
      → AgentPlanner.plan(goal, context_snapshot)
          HIGH / MEDIUM confidence → return PlanResult.workflow
          LOW / None              → signal fallback to NLPWorkflowParser

Pipeline (all rule-based, no LLM)
----------------------------------
  1. Normalise
  2. Decompose into sub-goals (conjunction splitting)
  3. Tag each sub-goal with a GoalIntent
  4. Select best tool via ToolRegistry.search_tools()
  5. Extract entities (query / URL / app-name)
  6. Validate params (registry.validate_parameters)
  7. Assemble workflow steps
  8. Score overall confidence

Confidence levels
-----------------
  HIGH   (≥ 0.75) — clear match, concrete params
  MEDIUM (0.40–0.75) — some ambiguity, still execute
  LOW    (< 0.40)  — uncertain → fallback to NLP parser
  None             — zero tools matched → always fall back

Integration (main.py)
----------------------
    plan = planner.plan(resolved_goal, context.snapshot())
    if plan and plan.confidence != "LOW":
        workflow = plan.workflow
    else:
        workflow = nlp_parser.parse(resolved_goal)
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from core.memory_engine import MemoryEngine

# ── Type aliases ──────────────────────────────────────────────────────────────
Step     = Dict[str, Any]
Workflow = List[Step]


# ══════════════════════════════════════════════════════════════════════════════
# Internal goal intent enum
# ══════════════════════════════════════════════════════════════════════════════

class _GoalIntent(str, Enum):
    CONTEXT = "CONTEXT"
    SEARCH  = "SEARCH"
    OPEN    = "OPEN"
    TAB     = "TAB"
    SYSTEM  = "SYSTEM"
    FILE    = "FILE"
    UNKNOWN = "UNKNOWN"


# ══════════════════════════════════════════════════════════════════════════════
# PlanResult dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class PlanResult:
    """
    Output of AgentPlanner.plan().

    Attributes
    ----------
    workflow    : Ready for TaskAutomationEngine.run().
    confidence  : "HIGH" | "MEDIUM" | "LOW"
    score       : Numeric 0.0–1.0.
    reasoning   : Human-readable explanation lines.
    tools_used  : Canonical tool names (in step order).
    sub_goals   : Decomposed sub-goal strings.
    """
    workflow:   Workflow
    confidence: str
    score:      float
    reasoning:  List[str] = field(default_factory=list)
    tools_used: List[str] = field(default_factory=list)
    sub_goals:  List[str] = field(default_factory=list)


# ══════════════════════════════════════════════════════════════════════════════
# Lookup tables
# ══════════════════════════════════════════════════════════════════════════════

_SITE_MAP: List[Tuple[str, str]] = [
    ("stackoverflow", "https://stackoverflow.com"),
    ("wikipedia",     "https://wikipedia.org"),
    ("instagram",     "https://instagram.com"),
    ("facebook",      "https://facebook.com"),
    ("linkedin",      "https://linkedin.com"),
    ("netflix",       "https://netflix.com"),
    ("twitter",       "https://twitter.com"),
    ("youtube",       "https://youtube.com"),
    ("github",        "https://github.com"),
    ("google",        "https://google.com"),
    ("reddit",        "https://reddit.com"),
    ("amazon",        "https://amazon.com"),
    ("chatgpt",       "https://chat.openai.com"),
    ("openai",        "https://chat.openai.com"),
    ("gmail",         "https://mail.google.com"),
]

_APP_ALIASES: Dict[str, str] = {
    # Multi-word aliases (must come before single-word entries for longest-match)
    "visual studio code": "code",
    "github desktop":     "github",
    "command prompt":     "cmd",
    "file explorer":      "explorer",
    "task manager":       "taskmgr",
    "google chrome":      "chrome",
    "microsoft edge":     "msedge",
    "windows terminal":   "wt",
    "windows media player": "wmplayer",
    "vlc media player":   "vlc",
    "apple music":        "Apple Music",
    "groove music":       "Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic",
    "amazon music":       "Amazon Music",
    "youtube music":      "YouTube Music",
    "microsoft teams":    "teams",
    "github copilot":     "github",
    "epic games":         "epicgames",
    "davinci resolve":    "resolve",
    "after effects":      "afterfx",
    "intellij idea":      "idea",
    # Single-word aliases
    "vs code":            "code",
    "calculator":         "calc",
    "powershell":         "powershell",
    "notepad":            "notepad",
    "firefox":            "firefox",
    "pycharm":            "pycharm",
    "explorer":           "explorer",
    "discord":            "discord",
    "spotify":            "spotify",
    "terminal":           "cmd",
    "chrome":             "chrome",
    "edge":               "msedge",
    "word":               "winword",
    "excel":              "excel",
    "powerpoint":         "powerpnt",
    "paint":              "mspaint",
    "vscode":             "code",
    "teams":              "teams",
    "slack":              "slack",
    "zoom":               "zoom",
    "vlc":                "vlc",
    "calc":               "calc",
    "cmd":                "cmd",
    "git":                "git",
    "steam":              "steam",
    "itunes":             "itunes",
    "outlook":            "outlook",
    "skype":              "skype",
    "gimp":               "gimp",
    "blender":            "blender",
    "postman":            "postman",
    "figma":              "figma",
    "obsidian":           "obsidian",
    "notion":             "notion",
    "docker":             "docker",
    "winrar":             "winrar",
    "photoshop":          "photoshop",
}

_TAB_OPEN_PHRASES = (
    "open new tab", "open another tab", "create new tab",
    "new tab", "create tab", "another tab", "add tab", "open tab",
)
_TAB_CLOSE_PHRASES = (
    "close current tab", "close this tab",
    "close tab", "remove tab", "shut tab",
)

_SEARCH_VERBS_RE = re.compile(
    r"^(youtube\s+search|search\s+on\s+youtube|search\s+youtube|"
    r"youtube|yt\s+search|yt|google\s+search|search\s+on\s+google|"
    r"search\s+for|search|find|look\s+up|look\s+for|google|watch)\s+",
    re.IGNORECASE,
)
_SEARCH_SUFFIX_RE = re.compile(
    r"\s+on\s+(google|youtube|yt|the\s+internet|web|the\s+web)$",
    re.IGNORECASE,
)
_OPEN_VERB_RE = re.compile(
    r"^(open|go\s+to|visit|navigate\s+to|navigate|browse\s+to|launch|start)\s+",
    re.IGNORECASE,
)
_CTX_REF_RE = re.compile(
    r"^(it|there|that\s+site|that\s+website|that\s+page|the\s+url|the\s+link)$",
    re.IGNORECASE,
)

_ACTION_VERBS = (
    r"open|search|find|look|create|delete|move|list|show"
    r"|shutdown|restart|sleep|close|new|go|navigate|visit|launch|start|run"
)
_SPLIT_RE = re.compile(
    r"\s*(?:"
    r",\s*"
    r"|\bthen\b"
    r"|\bafter\s+that\b"
    r"|\bnext\b"
    r"|(?:\band\b\s+(?:then\s+)?)(?=(?:" + _ACTION_VERBS + r")\b)"
    r")\s*",
    re.IGNORECASE,
)


# ── Filesystem path detector ──────────────────────────────────────────────────
_FS_PATH_RE = re.compile(
    r"(?:"
    r"[a-zA-Z]:[/\\]"   # Windows drive   D:/ or D:\
    r"|^[/\\]{2}"        # UNC path        //server or \\\\server
    r"|^~[/\\]"          # Tilde home      ~/projects
    r")",
    re.IGNORECASE,
)


def _is_fs_path(text: str) -> bool:
    """
    Return True if *text* looks like a filesystem path rather than a URL or
    app name. Checks:
      1. Windows drive letter  (D:/ or D:\\)
      2. UNC path              (//server or \\\\server)
      3. Tilde home path       (~/...)
      4. os.path.exists()      (catches relative paths that happen to exist)
    """
    if not text:
        return False
    text = text.strip()

    # Must not look like a URL
    if re.match(r"https?://", text, re.IGNORECASE):
        return False

    if _FS_PATH_RE.search(text):
        return True

    # Last resort: does the path actually exist on disk?
    try:
        return os.path.exists(text)
    except (ValueError, OSError):
        return False


# ══════════════════════════════════════════════════════════════════════════════
# AgentPlanner
# ══════════════════════════════════════════════════════════════════════════════

class AgentPlanner:
    """
    Registry-aware, rule-based goal planner for ORBIT.

    Usage
    -----
        from core.agent_planner import AgentPlanner
        from core.tool_registry import ORBIT_REGISTRY

        planner = AgentPlanner(registry=ORBIT_REGISTRY)
        result  = planner.plan("find AI news", ctx.snapshot())
        if result and result.confidence != "LOW":
            engine.run(result.workflow)
        else:
            engine.run(nlp_parser.parse(goal))
    """

    _HIGH_THRESHOLD   = 0.75
    _MEDIUM_THRESHOLD = 0.40

    def __init__(
        self,
        registry: Any,
        verbose: bool = False,
        memory: Optional["MemoryEngine"] = None,
    ) -> None:
        self.registry = registry
        self.verbose  = verbose
        self.memory   = memory   # optional MemoryEngine for preference injection

    # ── Public API ────────────────────────────────────────────────────────────

    def plan(self, goal: str, context: Dict[str, Any]) -> Optional[PlanResult]:
        """
        Convert a natural-language goal into an executable workflow.

        Args:
            goal:    User goal (already reference-resolved by ContextEngine).
            context: ContextEngine.snapshot() dict.

        Returns:
            PlanResult on success, None if no tools matched at all.
        """
        if not goal or not goal.strip():
            return None

        norm       = goal.strip().lower()
        reasoning: List[str] = []
        steps:     Workflow  = []
        scores:    List[float] = []
        tools_used: List[str] = []

        # ── Inject long-term preferences into context snapshot ─────────────
        if self.memory is not None:
            self.memory.inject_into_context(context)
            reasoning.append("[MEMORY] Preferences injected into context.")

        sub_goals = self._decompose(norm)
        reasoning.append(
            f"Decomposed into {len(sub_goals)} sub-goal(s): {sub_goals}"
        )

        for sg in sub_goals:
            # ── Resolve aliases from long-term memory ─────────────────────────
            memory_type: Optional[str] = None
            if self.memory is not None:
                resolved_sg, memory_type = self.memory.resolve_alias(sg)
                if resolved_sg != sg:
                    reasoning.append(
                        f"  [MEMORY] Resolved alias: {sg!r} → {resolved_sg!r}  "
                        f"(type: {memory_type})"
                    )
                    sg = resolved_sg

            step, score, tool_name, notes = self._plan_sub_goal(
                sg, context, memory_type=memory_type
            )
            reasoning.extend(notes)
            if step is not None:
                steps.append(step)
                scores.append(score)
                tools_used.append(tool_name)
            else:
                scores.append(0.0)
                reasoning.append(f"  ✗ '{sg}' — no tool matched")

        if not steps:
            return None

        overall = sum(scores) / len(scores)
        label   = self._confidence_label(overall)
        reasoning.append(f"Overall score: {overall:.2f} → {label}")

        if self.verbose:
            print(f"[PLANNER] '{goal}' → {len(steps)} step(s), conf={label}")

        return PlanResult(
            workflow   = steps,
            confidence = label,
            score      = round(overall, 3),
            reasoning  = reasoning,
            tools_used = tools_used,
            sub_goals  = sub_goals,
        )

    # ── Decomposition ─────────────────────────────────────────────────────────

    def _decompose(self, norm: str) -> List[str]:
        """Split a normalised goal string into ordered sub-goals."""
        parts = [p.strip() for p in _SPLIT_RE.split(norm) if p.strip()]
        return parts or [norm]

    # ── Intent tagging ────────────────────────────────────────────────────────

    def _tag_intent(self, sg: str) -> _GoalIntent:
        """Classify a single sub-goal string into a GoalIntent."""

        # Context Engine queries (HIGHEST priority — must run before all others)
        _CONTEXT_ACTIVITY_PHRASES = (
            "what am i doing", "what are you doing", "current activity",
            "what is happening", "what's happening", "what am i up to",
        )
        _CONTEXT_PROJECT_PHRASES = (
            "what project am i working on", "what project am i on",
            "active project", "current project", "what am i working on",
            "which project", "what project", "detect project",
        )
        _CONTEXT_HISTORY_PHRASES = (
            "what have i been doing", "recent actions", "recent commands",
            "last actions", "what did i do", "command history",
            "what have i done", "show history", "show recent",
        )
        _CONTEXT_SUMMARY_PHRASES = (
            "summarize my current context", "summarize context",
            "context summary", "what is my context", "full context",
            "describe my context", "awareness", "situation",
        )
        _CONTEXT_SUGGEST_PHRASES = (
            "what should i do next", "what should i do", "next steps",
            "what next", "suggest next", "what to do next",
            "recommendations", "suggest actions", "what can i do",
        )
        _CONTEXT_CONTINUE_PHRASES = (
            "continue my work", "continue working", "resume my work",
            "resume work", "pick up where i left off", "resume",
            "keep working",
        )
        _ALL_CONTEXT = (
            _CONTEXT_ACTIVITY_PHRASES + _CONTEXT_PROJECT_PHRASES +
            _CONTEXT_HISTORY_PHRASES   + _CONTEXT_SUMMARY_PHRASES +
            _CONTEXT_SUGGEST_PHRASES   + _CONTEXT_CONTINUE_PHRASES
        )
        if any(sg == p or sg.startswith(p) for p in _ALL_CONTEXT):
            return _GoalIntent.CONTEXT

        # Tab (highest priority before generic OPEN)
        if any(sg == p or sg.startswith(p) for p in _TAB_CLOSE_PHRASES):
            return _GoalIntent.TAB
        if any(sg == p or sg.startswith(p) for p in _TAB_OPEN_PHRASES):
            return _GoalIntent.TAB

        # System power actions
        if any(kw in sg for kw in ("shutdown", "shut down", "power off",
                                    "restart", "reboot", "sleep", "hibernate")):
            return _GoalIntent.SYSTEM

        # File operations
        if any(sg.startswith(ph) for ph in (
            "create folder", "make folder", "new folder", "mkdir",
            "delete file", "remove file", "move file", "move ",
            "list directory", "list files", "show files", "list folder",
        )):
            return _GoalIntent.FILE

        # Search
        if _SEARCH_VERBS_RE.match(sg):
            return _GoalIntent.SEARCH

        # Open (website or app)
        if _OPEN_VERB_RE.match(sg) or sg.startswith("go to "):
            return _GoalIntent.OPEN

        return _GoalIntent.UNKNOWN

    # ── Sub-goal router ───────────────────────────────────────────────────────

    def _plan_sub_goal(
        self, sg: str, context: Dict[str, Any],
        memory_type: Optional[str] = None,
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        notes: List[str] = []

        # ── Semantic memory short-circuit (HIGHEST priority) ─────────────────
        # When memory resolution supplies a semantic type, we skip the full
        # intent-classification tree and route directly to the correct tool.
        if memory_type is not None and memory_type != "string":
            return self._plan_via_memory_type(sg, memory_type, notes)

        # Tab close (checked before tab open because "close" is unambiguous)
        if any(sg == p or sg.startswith(p) for p in _TAB_CLOSE_PHRASES):
            step = self._make_step("browser", "close_tab", {}, "Close current tab")
            notes.append(f"  ✓ '{sg}' → TAB/CLOSE → browser.close_tab (1.0)")
            return step, 1.0, "close_tab", notes

        # Tab open
        if any(sg == p or sg.startswith(p) for p in _TAB_OPEN_PHRASES):
            params, label = self._extract_tab_url(sg)
            step = self._make_step("browser", "new_tab", params, label)
            notes.append(f"  ✓ '{sg}' → TAB/OPEN → browser.new_tab (1.0)")
            return step, 1.0, "new_tab", notes

        intent = self._tag_intent(sg)
        notes.append(f"  Intent: {intent.value}  sub-goal: '{sg}'")

        if intent == _GoalIntent.CONTEXT:
            return self._plan_context(sg, notes)
        if intent == _GoalIntent.SEARCH:
            return self._plan_search(sg, notes)
        if intent == _GoalIntent.OPEN:
            return self._plan_open(sg, context, notes)
        if intent == _GoalIntent.SYSTEM:
            return self._plan_system(sg, notes)
        if intent == _GoalIntent.FILE:
            return self._plan_file(sg, notes)

        # UNKNOWN — last-resort registry lookup
        return self._plan_via_registry(sg, notes)

    # ── Semantic memory short-circuit router ───────────────────────────────

    def _plan_via_memory_type(
        self, sg: str, memory_type: str, notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        """
        Route a sub-goal whose target was resolved from long-term memory,
        bypassing the normal intent-classification tree.

        The ``sg`` string at this point already has the alias substituted, e.g.
        "open apple music" (not "open my music app").
        """
        # Strip the open-verb prefix so we get the raw target value
        target = _OPEN_VERB_RE.sub("", sg).strip()
        if not target:
            target = sg   # keep original if stripping removed everything

        notes.append(
            f"  [MEMORY] Resolved {target!r} / Type: {memory_type}"
        )

        # ── application / editor / browser → open_application ───────────────
        if memory_type in ("application", "editor"):
            # Try _APP_ALIASES for a canonical executable name first
            app_cmd = self._resolve_app_name(target)
            notes.append(
                f"  [PLANNER] Routing to open_application({app_cmd!r}) "
                f"[memory type={memory_type}]"
            )
            step = self._make_step(
                "system", "open_application",
                {"app_name": app_cmd},
                f"Open {target.title()} (from memory)",
            )
            return step, 0.97, "open_application", notes

        if memory_type == "browser":
            app_cmd = self._resolve_app_name(target)
            notes.append(
                f"  [PLANNER] Routing to open_application({app_cmd!r}) "
                f"[memory type=browser]"
            )
            step = self._make_step(
                "system", "open_application",
                {"app_name": app_cmd},
                f"Open {target.title()} browser (from memory)",
            )
            return step, 0.97, "open_application", notes

        # ── filesystem_path / folder → open_folder ─────────────────────────
        if memory_type in ("filesystem_path", "folder"):
            notes.append(
                f"  [PLANNER] Routing to open_folder({target!r}) "
                f"[memory type={memory_type}]"
            )
            step = self._make_step(
                "system", "open_folder",
                {"path": target},
                f"Open folder: {target} (from memory)",
            )
            return step, 0.97, "open_folder", notes

        # ── website / search_engine → open_website ────────────────────────
        if memory_type in ("website", "search_engine"):
            url = target if re.match(r"https?://", target) else f"https://{target}"
            notes.append(
                f"  [PLANNER] Routing to open_website({url!r}) "
                f"[memory type={memory_type}]"
            )
            step = self._make_step(
                "browser", "open_website",
                {"url": url},
                f"Open {target} (from memory)",
            )
            return step, 0.97, "open_website", notes

        # ── Unknown semantic type → fall through to normal planning ─────────
        notes.append(
            f"  [MEMORY] Unknown type {memory_type!r} — delegating to normal planner"
        )
        return self._plan_sub_goal(sg, {}, memory_type=None)

    def _resolve_app_name(self, target: str) -> str:
        """
        Resolve an app name to its canonical launch command.

        Tries _APP_ALIASES (longest match first) then falls back to the
        raw target string (works for many apps that are on PATH or in the
        Windows App registry).
        """
        t_lower = target.strip().lower()
        for alias in sorted(_APP_ALIASES, key=len, reverse=True):
            if alias in t_lower:
                return _APP_ALIASES[alias]
        return target   # pass raw name — system module does fuzzy launch

    # ── Context intent planner ────────────────────────────────────────────────

    _CONTEXT_ACTION_MAP: Dict[str, str] = {
        # (fragment-keyword) → context action name
        "what am i doing":                "detect_current_activity",
        "what are you doing":             "detect_current_activity",
        "current activity":               "detect_current_activity",
        "what is happening":              "detect_current_activity",
        "what am i up to":                "detect_current_activity",
        "what project am i working on":   "detect_active_project",
        "what project am i on":           "detect_active_project",
        "active project":                 "detect_active_project",
        "current project":                "detect_active_project",
        "what am i working on":           "detect_active_project",
        "which project":                  "detect_active_project",
        "what project":                   "detect_active_project",
        "detect project":                 "detect_active_project",
        "what have i been doing":         "get_recent_actions",
        "recent actions":                 "get_recent_actions",
        "recent commands":                "get_recent_actions",
        "last actions":                   "get_recent_actions",
        "what did i do":                  "get_recent_actions",
        "command history":                "get_recent_actions",
        "what have i done":               "get_recent_actions",
        "show history":                   "get_recent_actions",
        "show recent":                    "get_recent_actions",
        "summarize my current context":   "summarize_context",
        "summarize context":              "summarize_context",
        "context summary":                "summarize_context",
        "what is my context":             "summarize_context",
        "full context":                   "summarize_context",
        "describe my context":            "summarize_context",
        "awareness":                      "summarize_context",
        "situation":                      "summarize_context",
        "what should i do next":          "suggest_next_actions",
        "what should i do":               "suggest_next_actions",
        "next steps":                     "suggest_next_actions",
        "what next":                      "suggest_next_actions",
        "suggest next":                   "suggest_next_actions",
        "what to do next":                "suggest_next_actions",
        "recommendations":                "suggest_next_actions",
        "suggest actions":                "suggest_next_actions",
        "what can i do":                  "suggest_next_actions",
        "continue my work":               "continue_work",
        "continue working":               "continue_work",
        "resume my work":                 "continue_work",
        "resume work":                    "continue_work",
        "pick up where i left off":       "continue_work",
        "resume":                         "continue_work",
        "keep working":                   "continue_work",
    }

    def _plan_context(
        self, sg: str, notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        """
        Route a context-intent sub-goal to the appropriate OrbitContextEngine action.
        """
        # Longest-match lookup
        action = None
        matched_phrase = ""
        for phrase, act in sorted(
            self._CONTEXT_ACTION_MAP.items(), key=lambda kv: len(kv[0]), reverse=True
        ):
            if phrase in sg:
                action = act
                matched_phrase = phrase
                break

        if action is None:
            notes.append(f"  ✗ CONTEXT: no matching phrase in '{sg}'")
            return None, 0.0, "", notes

        step = self._make_step(
            "context", action, {},
            f"Context Engine: {action.replace('_', ' ').title()}",
        )
        notes.append(
            f"  ✓ CONTEXT → context.{action} (matched: {matched_phrase!r})"
        )
        return step, 0.98, action, notes

    # ── Intent planners ───────────────────────────────────────────────────────

    def _plan_search(
        self, sg: str, notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        is_yt = bool(re.search(r"\b(youtube|yt|watch)\b", sg, re.IGNORECASE))

        query = _SEARCH_VERBS_RE.sub("", sg).strip()
        query = _SEARCH_SUFFIX_RE.sub("", query).strip()

        if not query:
            notes.append(f"  ✗ SEARCH: no query extracted from '{sg}'")
            return None, 0.0, "", notes

        if is_yt:
            step = self._make_step(
                "browser", "youtube_search",
                {"query": query}, f"YouTube search: '{query}'"
            )
            notes.append(f"  ✓ SEARCH/YouTube → youtube_search(query={query!r})")
            return step, 0.9, "youtube_search", notes

        step = self._make_step(
            "browser", "google_search",
            {"query": query}, f"Google search: '{query}'"
        )
        notes.append(f"  ✓ SEARCH/Google → google_search(query={query!r})")
        return step, 0.9, "google_search", notes

    def _plan_open(
        self, sg: str, context: Dict[str, Any], notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        target = _OPEN_VERB_RE.sub("", sg).strip()

        # ── Memory: "open browser" → use stored favorite_browser ──────────
        if target in ("browser", "web browser", "my browser", "the browser"):
            fav = context.get("favorite_browser") or context.get("browser")
            if fav:
                target = fav.strip().lower()
                notes.append(
                    f"  [MEMORY] favorite_browser → routing to {target!r}"
                )

        # ── Memory: "open editor" → use stored favorite_editor ───────────────
        if target in ("editor", "my editor", "the editor", "text editor",
                      "code editor", "my code editor", "ide", "my ide"):
            fav = (context.get("favorite_editor")
                   or context.get("editor")
                   or "notepad")
            target = fav.strip().lower()
            notes.append(f"  [MEMORY] favorite_editor → routing to {target!r}")

        # ── Semantic: "open coding folder" → open_folder ────────────────────
        if target in ("my coding folder", "coding folder", "work folder",
                      "my work folder", "projects folder", "my projects",
                      "project folder", "dev folder", "my dev folder"):
            path = (context.get("coding_folder")
                    or context.get("work_folder")
                    or ".")
            step = self._make_step(
                "system", "open_folder", {"path": path},
                f"Open coding folder: {path}"
            )
            notes.append(f"  [MEMORY] coding folder → open_folder(path={path!r})")
            return step, 0.92, "open_folder", notes

        # ChatGPT / Gmail shortcuts
        if "chatgpt" in target or target in ("gpt", "chat gpt"):
            step = self._make_step("browser", "open_chatgpt", {}, "Open ChatGPT")
            notes.append("  ✓ OPEN/ChatGPT → open_chatgpt")
            return step, 1.0, "open_chatgpt", notes

        if "gmail" in target or target in ("mail", "email"):
            step = self._make_step("browser", "open_gmail", {}, "Open Gmail")
            notes.append("  ✓ OPEN/Gmail → open_gmail")
            return step, 1.0, "open_gmail", notes

        # Context reference
        if _CTX_REF_RE.match(target):
            url = context.get("last_website") or context.get("active_browser_url")
            if url:
                step = self._make_step("browser", "open_website", {"url": url},
                                       f"Open {url}")
                notes.append(f"  ✓ OPEN/ctx-ref → open_website(url={url!r})")
                return step, 0.85, "open_website", notes
            notes.append("  ✗ OPEN: ctx ref found but no last_website in context")
            return None, 0.0, "", notes

        # Named site map
        for site, url in _SITE_MAP:
            if site in target:
                step = self._make_step("browser", "open_website", {"url": url},
                                       f"Open {site.capitalize()}")
                notes.append(f"  ✓ OPEN/site → open_website(url={url!r})")
                return step, 1.0, "open_website", notes

        # Explicit URL with scheme
        if re.match(r"https?://", target):
            step = self._make_step("browser", "open_website", {"url": target},
                                   f"Open {target}")
            notes.append(f"  ✓ OPEN/URL → open_website(url={target!r})")
            return step, 1.0, "open_website", notes

        # Domain-like (no spaces, has dot)
        if "." in target and " " not in target:
            url = f"https://{target}"
            step = self._make_step("browser", "open_website", {"url": url},
                                   f"Open {target}")
            notes.append(f"  ✓ OPEN/domain → open_website(url={url!r})")
            return step, 0.9, "open_website", notes

        # Known app alias (longest match first)
        for alias in sorted(_APP_ALIASES, key=len, reverse=True):
            if alias in target:
                app_cmd = _APP_ALIASES[alias]
                step = self._make_step("system", "open_application",
                                       {"app_name": app_cmd},
                                       f"Open {alias.title()}")
                notes.append(
                    f"  ✓ OPEN/app → open_application(app_name={app_cmd!r})"
                )
                return step, 0.95, "open_application", notes

        # Reverse lookup: target IS a known app command value (e.g. "code", "calc")
        app_cmd_values = set(_APP_ALIASES.values())
        if target in app_cmd_values or target.lower() in app_cmd_values:
            step = self._make_step("system", "open_application",
                                   {"app_name": target},
                                   f"Open {target.title()}")
            notes.append(
                f"  ✓ OPEN/app-cmd → open_application(app_name={target!r})"
            )
            return step, 0.93, "open_application", notes

        # ── Filesystem path check (must run BEFORE website guess) ─────────
        if _is_fs_path(target):
            step = self._make_step(
                "system", "open_folder",
                {"path": target},
                f"Open folder: {target}",
            )
            notes.append(
                f"  [MEMORY] Detected filesystem path: {target!r}\n"
                f"  [PLANNER] Routing to filesystem opener"
            )
            notes.append(f"  ✓ OPEN/folder → open_folder(path={target!r})")
            return step, 0.97, "open_folder", notes

        # Guess as website
        if target:
            url = f"https://{target}"
            step = self._make_step("browser", "open_website", {"url": url},
                                   f"Open {target}")
            notes.append(f"  ~ OPEN/guess → open_website(url={url!r}) [uncertain]")
            return step, 0.55, "open_website", notes

        notes.append(f"  ✗ OPEN: no target extracted from '{sg}'")
        return None, 0.0, "", notes


    def _plan_system(
        self, sg: str, notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        if any(kw in sg for kw in ("shutdown", "shut down", "power off", "turn off")):
            step = self._make_step("system", "shutdown", {}, "Shutdown computer")
            notes.append("  ✓ SYSTEM → shutdown")
            return step, 1.0, "shutdown", notes

        if any(kw in sg for kw in ("restart", "reboot")):
            step = self._make_step("system", "restart", {}, "Restart computer")
            notes.append("  ✓ SYSTEM → restart")
            return step, 1.0, "restart", notes

        if any(kw in sg for kw in ("sleep", "hibernate", "suspend")):
            step = self._make_step("system", "sleep", {}, "Sleep / hibernate")
            notes.append("  ✓ SYSTEM → sleep")
            return step, 1.0, "sleep", notes

        notes.append(f"  ✗ SYSTEM: unrecognised action in '{sg}'")
        return None, 0.0, "", notes

    def _plan_file(
        self, sg: str, notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        # Create folder
        m = re.match(
            r"^(create\s+folder|make\s+folder|new\s+folder|mkdir"
            r"|create\s+directory|make\s+directory)\s*(.*)",
            sg, re.IGNORECASE,
        )
        if m:
            path = m.group(2).strip() or "."
            step = self._make_step("file", "create_folder", {"folder_path": path},
                                   f"Create folder '{path}'")
            notes.append(f"  ✓ FILE → create_folder(folder_path={path!r})")
            return step, 0.9, "create_folder", notes

        # Delete file
        m = re.match(r"^(delete\s+file|remove\s+file|delete)\s*(.*)", sg, re.IGNORECASE)
        if m:
            path = m.group(2).strip() or "."
            step = self._make_step("file", "delete_file", {"file_path": path},
                                   f"Delete '{path}'")
            notes.append(f"  ✓ FILE → delete_file(file_path={path!r})")
            return step, 0.9, "delete_file", notes

        # Move file
        m = re.match(r"^(move\s+file|move)\s+(.*)", sg, re.IGNORECASE)
        if m:
            rest = m.group(2).strip()
            to_m = re.search(r"\bto\b", rest, re.IGNORECASE)
            if to_m:
                src = rest[:to_m.start()].strip()
                dst = rest[to_m.end():].strip()
            else:
                parts = rest.split()
                src   = parts[0] if parts else "source"
                dst   = parts[1] if len(parts) > 1 else "destination"
            step = self._make_step("file", "move_file", {"src": src, "dst": dst},
                                   f"Move '{src}' → '{dst}'")
            notes.append(f"  ✓ FILE → move_file(src={src!r}, dst={dst!r})")
            return step, 0.85, "move_file", notes

        # List directory
        m = re.match(
            r"^(list\s+directory|list\s+folder|list\s+files|show\s+files"
            r"|show\s+directory|ls|dir)\s*(.*)",
            sg, re.IGNORECASE,
        )
        if m:
            path = m.group(2).strip() or "."
            step = self._make_step("file", "list_directory", {"path": path},
                                   f"List directory '{path}'")
            notes.append(f"  ✓ FILE → list_directory(path={path!r})")
            return step, 0.9, "list_directory", notes

        notes.append(f"  ✗ FILE: unrecognised operation in '{sg}'")
        return None, 0.0, "", notes

    def _plan_via_registry(
        self, sg: str, notes: List[str]
    ) -> Tuple[Optional[Step], float, str, List[str]]:
        """Last-resort: use ToolRegistry.search_tools() to guess a tool."""
        results = self.registry.search_tools(sg, limit=3)
        if not results:
            notes.append(f"  ✗ UNKNOWN: registry search returned nothing for '{sg}'")
            return None, 0.0, "", notes

        best = results[0]
        # Build params from required fields with empty/placeholder values
        params: Dict[str, Any] = {}
        for p in best.required_params():
            params[p.name] = ""   # placeholder — will likely fail validation

        # Validate softly
        ok, errs = self.registry.validate_parameters(best.name, params)
        # Registry guess is always capped at MEDIUM-ish so gibberish never
        # produces HIGH confidence and triggers an accidental execution.
        score = 0.42 if ok else 0.35
        step  = self._make_step(best.module, best.action, params,
                                 f"{best.module}.{best.action}")
        notes.append(
            f"  ~ UNKNOWN/registry → {best.name} (score {score:.2f})"
            + (f" [param warnings: {errs}]" if errs else "")
        )
        return step, score, best.name, notes

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _extract_tab_url(self, sg: str) -> Tuple[Dict[str, Any], str]:
        """Strip tab-opening phrase; if remainder looks like a URL, include it."""
        cleaned = re.sub(
            r"^(open\s+new\s+tab|open\s+another\s+tab|open\s+tab"
            r"|create\s+new\s+tab|create\s+tab"
            r"|new\s+tab|another\s+tab|add\s+tab)\s*",
            "", sg, flags=re.IGNORECASE,
        ).strip()
        if cleaned and "." in cleaned and " " not in cleaned:
            url = cleaned if re.match(r"https?://", cleaned) else f"https://{cleaned}"
            return {"url": url}, f"New tab — {url}"
        return {}, "Open new tab"

    @staticmethod
    def _make_step(
        module: str, action: str, params: Dict[str, Any], label: str
    ) -> Step:
        """Build a TaskAutomationEngine-compatible step dict."""
        return {
            "module": module,
            "action": action,
            "params": params,
            "label":  label,
            "meta": {
                "intent":     action,
                "confidence": 0.0,   # filled by caller score
                "source":     "agent_planner",
            },
        }

    def _confidence_label(self, score: float) -> str:
        if score >= self._HIGH_THRESHOLD:
            return "HIGH"
        if score >= self._MEDIUM_THRESHOLD:
            return "MEDIUM"
        return "LOW"

    def __repr__(self) -> str:
        return f"<AgentPlanner registry={self.registry!r} verbose={self.verbose}>"
