"""
ORBIT — core/nlp_workflow_parser.py
=====================================
Lightweight natural-language workflow parser.

Converts human command strings into structured workflow steps that are
directly executable by TaskAutomationEngine (modules/task_automation.py).

Supported intent domains
------------------------
  CONTEXT : detect_current_activity, detect_active_project,
            get_recent_actions, summarize_context,
            suggest_next_actions, continue_work
  BROWSER : google_search, youtube_search, open_website,
            open_chatgpt, open_gmail,
            new_tab, close_tab
  SYSTEM   : open_application, shutdown, restart, sleep
  FILE     : create_folder, move_file, delete_file, list_directory
  KEYBOARD : type_text

Parser strategy
---------------
  * Pure keyword / rule-based — zero external dependencies, no AI APIs.
  * Text is lower-cased and normalised before matching.
  * Commands are split on conjunction tokens ("and", "then", ",", etc.).
  * Each sub-command is matched against an ordered intent table.
  * Entities (queries, app names, paths) are extracted per intent.
  * Unrecognised sub-commands produce a FALLBACK step.

Output step schema (matches TaskAutomationEngine)
-------------------------------------------------
  {
      "module":  "context" | "browser" | "system" | "file" | "unknown",
      "action":  str,
      "params":  dict,
      "label":   str,
      "meta": {
          "raw":        str,
          "intent":     str,
          "confidence": float   # 0.0 – 1.0
      }
  }

CLI demo
--------
  python core/nlp_workflow_parser.py
  > open youtube and search python tutorial
  > open chrome, search AI news, then open github
  > open notepad and calculator
  > quit
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── Type aliases ──────────────────────────────────────────────────────────────
Step     = Dict[str, Any]
Workflow = List[Step]

# ══════════════════════════════════════════════════════════════════════════════
# Intent catalogue
# Each entry: (intent_key, module, action, trigger_patterns)
# More-specific patterns must appear BEFORE generic ones.
# ══════════════════════════════════════════════════════════════════════════════
_INTENT_TABLE: List[Tuple[str, str, str, List[str]]] = [

    # ── CONTEXT ENGINE (MUST come before all other entries) ───────────────────
    # These patterns are highly specific; placing them first avoids any
    # collision with search/vision/system patterns below.
    ("context_activity",  "context", "detect_current_activity",
     ["what am i doing", "what are you doing", "current activity",
      "what is happening", "what's happening", "what am i up to"]),

    ("context_project",   "context", "detect_active_project",
     ["what project am i working on", "what project am i on",
      "active project", "current project", "what am i working on",
      "which project", "what project", "detect project"]),

    ("context_history",  "context", "get_recent_actions",
     ["what have i been doing", "recent actions", "recent commands",
      "last actions", "what did i do", "command history",
      "what have i done", "show history", "show recent"]),

    ("context_summary",  "context", "summarize_context",
     ["summarize my current context", "summarize context",
      "context summary", "what is my context", "full context",
      "describe my context", "awareness", "situation"]),

    ("context_suggest",  "context", "suggest_next_actions",
     ["what should i do next", "what should i do", "next steps",
      "what next", "suggest next", "what to do next",
      "recommendations", "suggest actions", "what can i do"]),

    ("context_continue", "context", "continue_work",
     ["continue my work", "continue working", "resume my work",
      "resume work", "pick up where i left off", "resume",
      "continue", "keep working"]),

    # ── BROWSER ───────────────────────────────────────────────────────────────
    ("youtube_search",   "browser", "youtube_search",
     ["youtube", "yt search", "search youtube", "watch on youtube"]),

    ("open_chatgpt",     "browser", "open_chatgpt",
     ["chatgpt", "chat gpt", "open chatgpt", "open gpt", "gpt"]),

    ("open_gmail",       "browser", "open_gmail",
     ["gmail", "open gmail", "open mail", "check gmail", "check mail"]),

    ("google_search",    "browser", "google_search",
     ["google search", "search on google", "search for", "search", "find",
      "look up", "look for", "google"]),

    # ── TAB management — placed BEFORE open_website / open_application ────────
    # Must come before generic "open" patterns to avoid being swallowed by
    # open_application (which matches any fragment that starts with "open").
    ("new_tab",          "browser", "new_tab",
     ["open new tab", "new tab", "create tab", "create new tab",
      "open another tab", "another tab", "add tab", "open tab"]),

    ("close_tab",        "browser", "close_tab",
     ["close current tab", "close tab", "remove tab", "shut tab",
      "close this tab"]),

    ("open_website",     "browser", "open_website",
     ["open chrome", "open browser", "open edge", "open firefox",
      "open website", "navigate to", "go to", "visit",
      "chrome", "browser"]),

    # ── SYSTEM ────────────────────────────────────────────────────────────────
    ("shutdown",         "system",  "shutdown",
     ["shutdown", "shut down", "power off", "turn off computer", "turn off pc"]),

    ("restart",          "system",  "restart",
     ["restart", "reboot", "restart computer", "restart pc"]),

    ("sleep",            "system",  "sleep",
     ["sleep", "hibernate", "suspend", "sleep mode"]),

    ("open_application", "system",  "open_application",
     ["open", "launch", "start", "run"]),

    # ── VISION — placed BEFORE open_application so 'find'/'click' aren't swallowed ──
    ("vision_summarize", "vision", "summarize_screen",
     ["what is on screen", "what's on screen", "summarize screen",
      "describe screen", "describe what you see", "what do you see",
      "describe the screen", "what can you see"]),

    ("vision_ocr",       "vision", "extract_text",
     ["read this error", "read the screen", "read the text",
      "extract text", "what does it say", "ocr the screen", "read text"]),

    ("vision_windows",   "vision", "list_windows",
     ["list open windows", "list windows", "what windows are open",
      "show open apps", "show windows"]),

    ("vision_find",      "vision", "find_text_on_screen",
     ["find text", "find on screen", "locate text", "where is the",
      "locate the", "find the button"]),

    ("vision_click",     "vision", "click_text",
     ["click the", "click on", "press the", "click text", "click button"]),

    ("vision_capture",   "vision", "capture_screen",
     ["take screenshot", "screenshot", "capture screen", "snap screen"]),

    ("vision_debug",     "vision", "debug_screen",
     ["vision debug", "debug screen", "debug vision", "annotate screen",
      "show ocr boxes", "show ocr regions", "annotate ocr"]),

    # ── FILE ──────────────────────────────────────────────────────────────────
    ("create_folder",    "file",    "create_folder",
     ["create folder", "make folder", "new folder", "mkdir",
      "create directory", "make directory"]),

    ("delete_file",      "file",    "delete_file",
     ["delete file", "remove file", "delete", "remove"]),

    ("move_file",        "file",    "move_file",
     ["move file", "move", "cut and paste"]),

    ("list_directory",   "file",    "list_directory",
     ["list directory", "list folder", "list files", "show files",
      "show directory", "ls", "dir"]),

    # ── KEYBOARD ──────────────────────────────────────────────────────────────
    ("type_text",        "keyboard", "type_text",
     ["type ", "type", "keyboard type", "enter text"]),
]

# ── App aliases — ordered longest-key first to avoid partial collisions ───────
_APP_ALIASES: Dict[str, str] = {
    "google chrome":      "chrome",
    "visual studio code": "code",
    "github desktop":     "github",
    "command prompt":     "cmd",
    "file explorer":      "explorer",
    "task manager":       "taskmgr",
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
    "browser":            "chrome",
    "edge":               "msedge",
    "calc":               "calc",
    "word":               "winword",
    "excel":              "excel",
    "powerpoint":         "powerpnt",
    "paint":              "mspaint",
    "vscode":             "code",
    "teams":              "teams",
    "slack":              "slack",
    "zoom":               "zoom",
    "vlc":                "vlc",
    "git":                "git",
}

# ── Site map — checked before app aliases in open_website ─────────────────────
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
]

# ── Split only on "and" when the next word is an action verb ──────────────────
_ACTION_VERBS = (
    "open|launch|start|run|search|find|create|delete|move"
    "|list|shutdown|restart|sleep|go|navigate|visit|check|show|close|type"
)
_SPLIT_PATTERN = re.compile(
    r"\s*(?:"
    r",\s*(?:then\s+|after\s+that\s+|next\s+|also\s+|finally\s+)?(?=(?:" + _ACTION_VERBS + r")\b)"
    r"|,\s*(?:then\b|after\s+that\b|next\b|also\b|finally\b)\s*"
    r"|\bthen\b"
    r"|\bafter\s+that\b"
    r"|\bnext\b"
    r"|\balso\b"
    r"|\bfinally\b"
    r"|(?:\band\b\s+(?:then\s+)?)(?=(?:" + _ACTION_VERBS + r")\b)"
    r")\s*",
    re.IGNORECASE,
)

# ── Noise words stripped from entity tokens ───────────────────────────────────
_NOISE_WORDS = frozenset({
    "please", "can", "you", "could", "would", "kindly", "just",
    "me", "i", "want", "need", "to", "the", "a", "an", "some",
    "now", "quickly", "fast",
})


# ══════════════════════════════════════════════════════════════════════════════
class NLPWorkflowParser:
    """
    Parse a natural-language command string into an executable workflow.

    Usage
    -----
        parser   = NLPWorkflowParser()
        workflow = parser.parse("open youtube and search python tutorial")
        # → list of step dicts ready for TaskAutomationEngine.run()
    """

    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose

    # ── Public API ────────────────────────────────────────────────────────────

    def parse(self, command: str) -> Workflow:
        """
        Convert a natural-language command into a workflow step list.

        Args:
            command: Raw user input.

        Returns:
            List of step dicts compatible with TaskAutomationEngine.run().
        """
        if not command or not command.strip():
            return [self._fallback_step("", reason="Empty command.")]

        norm      = self.normalize_text(command)
        frags     = self.split_commands(norm)
        raw_frags = self.split_commands(command.strip())
        workflow: Workflow = []

        for i, frag in enumerate(frags):
            if frag.strip():
                raw = raw_frags[i] if i < len(raw_frags) else frag
                workflow.append(self.build_step(frag, raw=raw))

        if not workflow:
            workflow = [self._fallback_step(command, reason="No actionable steps found.")]

        if self.verbose:
            print(f"[NLP] '{command}' → {len(workflow)} step(s)")

        return workflow

    def normalize_text(self, text: str) -> str:
        """Lower-case, collapse whitespace, strip stray punctuation.
        Dots, slashes, and colons are kept so file paths survive normalisation.
        """
        text = text.strip()
        text = re.sub(r"\s+", " ", text)
        # Keep word chars, spaces, commas, hyphens, dots, slashes, colons
        text = re.sub(r"[^\w\s,\-./:]", "", text)
        return text.lower()

    def split_commands(self, normalised: str) -> List[str]:
        """Split normalised text into individual sub-command fragments.

        Handles two patterns:
          1. Conjunction tokens: 'then', ',', 'and <action-verb>', etc.
          2. App-list pattern: 'open X and Y' where Y is a known app/site name.
        """
        parts = _SPLIT_PATTERN.split(normalised)
        result: List[str] = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            # Secondary split: 'open X and Y' where neither X nor Y is a verb
            expanded = self._split_app_list(part)
            result.extend(expanded)
        return result

    # Known app / site tokens for secondary app-list splitting
    _APP_OR_SITE_TOKENS = (
        list(_APP_ALIASES.keys()) +
        [site for site, _ in _SITE_MAP]
    )

    def _split_app_list(self, fragment: str) -> List[str]:
        """Split 'open notepad and calculator' → ['open notepad', 'open calculator']."""
        # Only apply when fragment starts with open/launch/start
        m = re.match(r"^(open|launch|start|run)\s+", fragment, re.IGNORECASE)
        if not m:
            return [fragment]

        verb = m.group(1)
        rest = fragment[m.end():]

        # Split on ' and ' inside the remainder
        and_parts = re.split(r"\s+and\s+", rest, flags=re.IGNORECASE)
        if len(and_parts) < 2:
            return [fragment]

        # Each part must NOT be an action verb (would mean it's a chained command)
        action_verb_re = re.compile(
            r"^(" + _ACTION_VERBS + r")\b", re.IGNORECASE
        )
        rebuilt: List[str] = []
        for part in and_parts:
            part = part.strip()
            if action_verb_re.match(part):
                # It's a chained command — don't prefix verb again
                rebuilt.append(part)
            else:
                rebuilt.append(f"{verb} {part}")
        return rebuilt

    def build_step(self, fragment: str, raw: Optional[str] = None) -> Step:
        """Classify one sub-command fragment and return a workflow step dict."""
        raw_text = raw if raw is not None else fragment
        norm_fragment = self.normalize_text(fragment)
        best_entry, best_score = self._score_intents(norm_fragment)

        if best_score == 0.0 or best_entry is None:
            return self._fallback_step(raw_text)

        intent_key, module, action, _ = best_entry
        params, label = self._extract_entities(
            norm_fragment, intent_key, module, action, raw=raw_text
        )

        # ── Redirect: open_application that resolved to a URL → browser/open_website
        if intent_key == "open_application" and "url" in params:
            module = "browser"
            action = "open_website"
            intent_key = "open_website"

        if self.verbose:
            print(f"  [NLP] '{raw_text}' → {intent_key} ({best_score:.0%})")

        return {
            "module": module,
            "action": action,
            "params": params,
            "label":  label,
            "meta": {
                "raw":        raw_text,
                "intent":     intent_key,
                "confidence": round(best_score, 2),
            },
        }

    # ── Intent scoring ────────────────────────────────────────────────────────

    def _score_intents(self, fragment: str) -> Tuple[Optional[tuple], float]:
        best_entry: Optional[tuple] = None
        best_score = 0.0

        for entry in _INTENT_TABLE:
            intent_key, module, action, patterns = entry

            # youtube keyword → suppress google_search
            if intent_key == "google_search" and "youtube" in fragment:
                continue

            # specific browser intents → suppress open_website
            if intent_key == "open_website" and any(
                kw in fragment
                for kw in ("youtube", "chatgpt", "gmail", "search", "find", "google",
                           "tab")          # "tab" means it's a tab command, not a site
            ):
                continue

            # "tab" in fragment → suppress open_application and delete_file
            # so that "new tab" / "close tab" aren't grabbed by generic open/remove
            if intent_key in ("open_application", "delete_file") and "tab" in fragment:
                continue

            score = 0.0
            for pat in patterns:
                if pat in fragment:
                    s = 1.0 + (0.5 if fragment.startswith(pat) else 0.0)
                    s += len(pat) / 200.0   # specificity bonus
                    score = max(score, s)

            if score > best_score:
                best_score = score
                best_entry = entry

        return best_entry, min(best_score, 1.0)  # cap at 1.0

    # ── Entity extraction dispatcher ──────────────────────────────────────────

    def _extract_entities(
        self, fragment: str, intent_key: str, module: str, action: str, raw: Optional[str] = None
    ) -> Tuple[dict, str]:
        dispatch = {
            # Context Engine intents — no entity extraction needed
            "context_activity": lambda f, i: ({}, "Detect current activity"),
            "context_project":  lambda f, i: ({}, "Detect active project"),
            "context_history":  lambda f, i: ({}, "Get recent actions"),
            "context_summary":  lambda f, i: ({}, "Summarize context"),
            "context_suggest":  lambda f, i: ({}, "Suggest next actions"),
            "context_continue": lambda f, i: ({}, "Continue work"),
            # Browser intents
            "youtube_search":    self._extract_search_query,
            "google_search":     self._extract_search_query,
            "open_website":      self._extract_website,
            "open_chatgpt":      lambda f, i: ({},                    "Open ChatGPT"),
            "open_gmail":        lambda f, i: ({},                    "Open Gmail"),
            "new_tab":           self._extract_new_tab,
            "close_tab":         lambda f, i: ({},                    "Close current tab"),
            "open_application":  self._extract_app_name,
            "shutdown":          lambda f, i: ({},                    "Shutdown computer"),
            "restart":           lambda f, i: ({},                    "Restart computer"),
            "sleep":             lambda f, i: ({},                    "Sleep / hibernate"),
            "create_folder":     self._extract_path,
            "delete_file":       self._extract_path,
            "move_file":         self._extract_move_paths,
            "list_directory":    self._extract_path,
            # Vision intents
            "vision_summarize":  lambda f, i: ({},                    "Summarize screen"),
            "vision_ocr":        lambda f, i: ({},                    "Read screen text (OCR)"),
            "vision_windows":    lambda f, i: ({},                    "List open windows"),
            "vision_capture":    lambda f, i: ({},                    "Capture screenshot"),
            "vision_debug":      self._extract_vision_query,
            "vision_find":       self._extract_vision_query,
            "vision_click":      self._extract_vision_query,
            # Keyboard intents
            "type_text":         lambda f, i: self._extract_type_text(f, i, raw=raw),
        }
        handler = dispatch.get(intent_key)
        if handler:
            return handler(fragment, intent_key)
        return {}, f"{module}.{action}"

    # ── Type text ─────────────────────────────────────────────────────────────

    def _extract_type_text(
        self, fragment: str, intent_key: str, raw: Optional[str] = None
    ) -> Tuple[dict, str]:
        """Extract literal text to type, preserving casing and punctuation."""
        source = raw if (raw is not None and raw.strip()) else fragment
        m = re.match(
            r"^\s*(?:keyboard\s+type|enter\s+text|type)\s*(.*)$",
            source,
            re.IGNORECASE,
        )
        text = m.group(1).strip() if m else ""
        if (text.startswith('"') and text.endswith('"') and len(text) >= 2) or \
           (text.startswith("'") and text.endswith("'") and len(text) >= 2):
            text = text[1:-1]
        label = f"Type: '{text}'" if text else "Type text"
        return {"text": text}, label

    # ── Search query ──────────────────────────────────────────────────────────

    def _extract_search_query(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        query = fragment
        for pat in [
            r"^(youtube\s+search|search\s+on\s+youtube|search\s+youtube)\s*",
            r"^(google\s+search|search\s+on\s+google)\s*",
            r"^(search\s+for|search|find|look\s+up|look\s+for)\s+",
            r"^(youtube|yt|google)\s+",
        ]:
            cleaned = re.sub(pat, "", query, flags=re.IGNORECASE).strip()
            if cleaned != query:
                query = cleaned
                break

        # Strip trailing "on google / on youtube / on the web"
        query = re.sub(
            r"\s+on\s+(google|youtube|yt|the\s+internet|web)$", "",
            query, flags=re.IGNORECASE
        ).strip()

        query = query or ("python tutorial" if intent_key == "youtube_search" else "AI news")

        if intent_key == "youtube_search":
            return {"query": query}, f"YouTube search: '{query}'"
        return {"query": query}, f"Google search: '{query}'"

    # ── Website / URL ─────────────────────────────────────────────────────────

    def _extract_website(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        # Named site map first (longest keys checked via ordered list)
        for site, url in _SITE_MAP:
            if site in fragment:
                return {"url": url}, f"Open {site.capitalize()}"

        # Explicit URL token
        m = re.search(r"(https?://\S+|[\w-]+\.\w{2,}(?:/\S*)?)", fragment)
        if m:
            url = m.group(1)
            return {"url": url}, f"Open {url}"

        # Strip leading verb and use remainder as domain guess
        named = re.sub(
            r"^(open|launch|go\s+to|navigate\s+to|visit)\s+",
            "", fragment, flags=re.IGNORECASE
        ).strip()

        if named:
            url = f"https://{named}"
            return {"url": url}, f"Open {named}"

        return {"url": "https://www.google.com"}, "Open browser"

    # ── Application name ──────────────────────────────────────────────────────

    def _extract_app_name(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        cleaned = re.sub(
            r"^(open|launch|start|run)\s+", "", fragment, flags=re.IGNORECASE
        ).strip()
        cleaned = self._remove_noise(cleaned)

        # If the token is a known website, redirect to open_website
        for site, url in _SITE_MAP:
            if site == cleaned or site in cleaned:
                return {"url": url}, f"Open {site.capitalize()}"

        for alias, app_cmd in _APP_ALIASES.items():
            if alias in cleaned:
                return {"app_name": app_cmd}, f"Open {alias.title()}"

        app_name = cleaned or "notepad"
        return {"app_name": app_name}, f"Open {app_name.title()}"

    # ── New tab (optional URL) ────────────────────────────────────────────────

    def _extract_new_tab(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        """Extract an optional URL from 'new tab [url]' style commands."""
        # Strip leading tab-opening phrases
        cleaned = re.sub(
            r"^(open\s+new\s+tab|open\s+another\s+tab|open\s+tab"
            r"|create\s+new\s+tab|create\s+tab"
            r"|new\s+tab|another\s+tab|add\s+tab)\s*",
            "", fragment, flags=re.IGNORECASE
        ).strip()

        # If remainder looks like a URL, pass it through
        if cleaned and "." in cleaned:
            from urllib.parse import urlparse
            parsed = urlparse(cleaned)
            url = cleaned if parsed.scheme else f"https://{cleaned}"
            return {"url": url}, f"New tab — {url}"

        return {}, "Open new tab"

    # ── File path ─────────────────────────────────────────────────────────────

    def _extract_path(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        cleaned = re.sub(
            r"^(create\s+folder|make\s+folder|new\s+folder|mkdir"
            r"|create\s+directory|make\s+directory"
            r"|delete\s+file|remove\s+file|delete|remove"
            r"|list\s+directory|list\s+folder|list\s+files"
            r"|show\s+files|show\s+directory|ls|dir)\s*",
            "", fragment, flags=re.IGNORECASE
        ).strip()

        path = cleaned or "."

        if intent_key == "create_folder":
            return {"folder_path": path}, f"Create folder '{path}'"
        if intent_key == "delete_file":
            return {"file_path": path},   f"Delete '{path}'"
        return {"path": path},            f"List directory '{path}'"

    # ── Move paths ────────────────────────────────────────────────────────────

    def _extract_move_paths(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        cleaned = re.sub(r"^(move\s+file|move)\s+", "", fragment, flags=re.IGNORECASE).strip()
        m = re.search(r"\bto\b", cleaned, re.IGNORECASE)
        if m:
            src = cleaned[:m.start()].strip()
            dst = cleaned[m.end():].strip()
        else:
            parts = cleaned.split()
            src   = parts[0] if parts else "source"
            dst   = parts[1] if len(parts) > 1 else "destination"
        return {"src": src, "dst": dst}, f"Move '{src}' → '{dst}'"

    # ── Vision query (find / click target) ───────────────────────────────────

    def _extract_vision_query(self, fragment: str, intent_key: str) -> Tuple[dict, str]:
        """Extract the search query from 'find text <query>' / 'click the <label>'."""
        # Strip leading vision verb phrases
        cleaned = re.sub(
            r"^(find\s+text|find\s+on\s+screen|find\s+the|locate\s+text"
            r"|locate\s+the|where\s+is\s+the|where\s+is"
            r"|click\s+the|click\s+on|click\s+text|press\s+the|click)\s*",
            "", fragment, flags=re.IGNORECASE
        ).strip()

        query = self._remove_noise(cleaned) or fragment

        if intent_key == "vision_find":
            return {"query": query}, f"Find text: '{query}'"
        elif intent_key == "vision_click":
            return {"query": query}, f"Click: '{query}'"
        return {"query": query}, f"Vision: '{query}'"

    # ── Fallback ──────────────────────────────────────────────────────────────

    def _fallback_step(self, fragment: str, reason: str = "Intent not recognised.") -> Step:
        return {
            "module": "unknown",
            "action": "unrecognised",
            "params": {"raw_command": fragment},
            "label":  f"[UNKNOWN] '{fragment}'",
            "meta": {
                "raw":        fragment,
                "intent":     "unknown",
                "confidence": 0.0,
                "reason":     reason,
            },
        }

    # ── Utility ───────────────────────────────────────────────────────────────

    @staticmethod
    def _remove_noise(text: str) -> str:
        words = text.split()
        return " ".join(w for w in words if w.lower() not in _NOISE_WORDS).strip()

    def __repr__(self) -> str:
        return f"<NLPWorkflowParser verbose={self.verbose}>"


# ══════════════════════════════════════════════════════════════════════════════
# Sample commands (for documentation / unit tests)
# ══════════════════════════════════════════════════════════════════════════════
SAMPLE_COMMANDS: List[Dict[str, Any]] = [
    {"command": "open youtube and search DBMS tutorial"},
    {"command": "open chrome, search AI news, then open github"},
    {"command": "open notepad and calculator"},
    {"command": "search python asyncio tutorial"},
    {"command": "create folder projects then list directory"},
    {"command": "open chatgpt"},
    {"command": "shutdown"},
    {"command": "move report.pdf to D:/backup"},
    {"command": "new tab"},                      # → browser.new_tab
    {"command": "open new tab"},                  # → browser.new_tab
    {"command": "open another tab"},              # → browser.new_tab
    {"command": "close tab"},                     # → browser.close_tab
    {"command": "close current tab"},             # → browser.close_tab
    {"command": "what is the weather today"},     # → unknown / fallback
]


# ══════════════════════════════════════════════════════════════════════════════
# Interactive CLI
# ══════════════════════════════════════════════════════════════════════════════
_HELP = """
ORBIT NLP Workflow Parser — CLI Commands
-----------------------------------------
  <command>   Parse any natural-language command
  samples     Run all built-in sample commands
  verbose     Toggle verbose/debug output
  help        Show this help
  quit        Exit

Example commands
----------------
  open youtube and search python tutorial
  open chrome, search AI news, then open github
  open notepad and calculator
  create folder projects then list directory
  search machine learning on google
  move report.pdf to D:/backup
  shutdown
"""


def _print_workflow(workflow: Workflow, command: str = "") -> None:
    if command:
        print(f'\n  Command : "{command}"')
    print(f"  Steps   : {len(workflow)}\n")

    for i, step in enumerate(workflow, 1):
        module = step.get("module", "?")
        action = step.get("action", "?")
        params = step.get("params", {})
        label  = step.get("label", "")
        meta   = step.get("meta", {})
        conf   = meta.get("confidence", 0.0)
        intent = meta.get("intent", "?")
        icon   = "[+]" if module != "unknown" else "[?]"

        print(f"  {icon} Step {i} — {label}")
        print(f"       module  : {module}")
        print(f"       action  : {action}")
        print(f"       params  : {json.dumps(params, ensure_ascii=False)}")
        print(f"       intent  : {intent}  (confidence {conf:.0%})")
        print()

    clean = [
        {"module": s["module"], "action": s["action"], "params": s["params"]}
        for s in workflow
    ]
    print("  Workflow JSON (paste into TaskAutomationEngine):")
    print("  " + json.dumps(clean, indent=2, ensure_ascii=False).replace("\n", "\n  "))
    print()


def _run_cli() -> None:
    parser  = NLPWorkflowParser(verbose=False)

    print()
    print("+------------------------------------------------------+")
    print("|   ORBIT NLP Workflow Parser — Interactive CLI         |")
    print("+------------------------------------------------------+")
    print("  Type 'help' for commands.  'quit' to exit.\n")

    while True:
        try:
            raw = input("> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n[CLI] Exiting…")
            break

        if not raw:
            continue

        lower = raw.lower()

        if lower in ("quit", "exit", "q"):
            print("[CLI] Goodbye.")
            break

        if lower == "help":
            print(_HELP)
            continue

        if lower == "verbose":
            parser.verbose = not parser.verbose
            print(f"  [*] Verbose mode {'ON' if parser.verbose else 'OFF'}\n")
            continue

        if lower == "samples":
            print("\n  Running built-in sample commands…\n")
            for sample in SAMPLE_COMMANDS:
                cmd      = sample["command"]
                workflow = parser.parse(cmd)
                _print_workflow(workflow, command=cmd)
                print("  " + "-" * 54)
            continue

        _print_workflow(parser.parse(raw), command=raw)


# ══════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    _root = str(Path(__file__).resolve().parent.parent)
    if _root not in sys.path:
        sys.path.insert(0, _root)
    _run_cli()
