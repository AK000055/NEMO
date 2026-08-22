"""
core/application_agent/application.py
========================================
NEMO Phase 18 -- Universal Desktop Agent: Capability Types

Defines the capability model for NEMO's Universal Desktop Agent.

Architecture
------------
The PRIMARY abstraction is GOALS, not applications.

Applications are PROVIDERS of capabilities.

ComputerCapability  — what the system can do (broad, generic)
AppCapability       — specializations within an application context
AutomationMethod    — how to accomplish an action
ApplicationInfo     — metadata about a capability provider

When NEMO receives a goal, it:
1. Determines which capabilities are needed.
2. Discovers which providers (apps, APIs, built-in tools) offer them.
3. Selects the best available provider.
4. Plans steps using that provider.
5. Falls back to ComputerUse (generic GUI) if no specialized adapter exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, FrozenSet, List, Optional


# =============================================================================
# ComputerCapability — the BROAD generic capability vocabulary
# =============================================================================

class ComputerCapability(str, Enum):
    """
    Generic computer capabilities that NEMO can express.

    These are NOT tied to any specific application.
    Applications register which capabilities they provide.
    The planner reasons about capabilities, not applications.

    This list is additive — new capabilities can be added without
    modifying existing providers.
    """

    # ── Computer interaction ──────────────────────────────────────────────────
    SCREENSHOT          = "screenshot"
    INSPECT_SCREEN      = "inspect_screen"
    INSPECT_WINDOW      = "inspect_window"
    INSPECT_UI_TREE     = "inspect_ui_tree"
    CLICK               = "click"
    DOUBLE_CLICK        = "double_click"
    RIGHT_CLICK         = "right_click"
    TYPE_TEXT           = "type_text"
    KEY_PRESS           = "key_press"
    HOTKEY              = "hotkey"
    SCROLL              = "scroll"
    DRAG                = "drag"
    SELECT_TEXT         = "select_text"
    COPY_PASTE          = "copy_paste"
    WAIT                = "wait"

    # ── Application management ────────────────────────────────────────────────
    LAUNCH_APPLICATION  = "launch_application"
    FOCUS_APPLICATION   = "focus_application"
    CLOSE_APPLICATION   = "close_application"
    SWITCH_WINDOW       = "switch_window"

    # ── File operations ───────────────────────────────────────────────────────
    OPEN_FILE           = "open_file"
    CREATE_FILE         = "create_file"
    READ_FILE           = "read_file"
    WRITE_FILE          = "write_file"
    MODIFY_FILE         = "modify_file"
    DELETE_FILE         = "delete_file"         # DANGEROUS — requires confirmation
    MOVE_FILE           = "move_file"
    COPY_FILE           = "copy_file"
    LIST_FILES          = "list_files"
    SEARCH_FILES        = "search_files"

    # ── Document / content ────────────────────────────────────────────────────
    CREATE_DOCUMENT     = "create_document"
    EDIT_DOCUMENT       = "edit_document"
    FORMAT_DOCUMENT     = "format_document"
    SAVE_DOCUMENT       = "save_document"
    EXPORT_DOCUMENT     = "export_document"
    PRINT_DOCUMENT      = "print_document"

    # ── Presentation ──────────────────────────────────────────────────────────
    CREATE_PRESENTATION = "create_presentation"
    EDIT_PRESENTATION   = "edit_presentation"
    ADD_SLIDE           = "add_slide"
    FORMAT_PRESENTATION = "format_presentation"
    SAVE_PRESENTATION   = "save_presentation"

    # ── Spreadsheet / data ────────────────────────────────────────────────────
    CREATE_SPREADSHEET  = "create_spreadsheet"
    EDIT_SPREADSHEET    = "edit_spreadsheet"
    ANALYZE_DATA        = "analyze_data"
    CREATE_CHART        = "create_chart"
    SAVE_SPREADSHEET    = "save_spreadsheet"

    # ── Web / browser ─────────────────────────────────────────────────────────
    NAVIGATE_URL        = "navigate_url"
    WEB_SEARCH          = "web_search"
    READ_WEBPAGE        = "read_webpage"
    FILL_FORM           = "fill_form"
    DOWNLOAD_FILE       = "download_file"
    INTERACT_WEBPAGE    = "interact_webpage"

    # ── Code ──────────────────────────────────────────────────────────────────
    CREATE_CODE         = "create_code"
    EDIT_CODE           = "edit_code"
    RUN_CODE            = "run_code"
    DEBUG_CODE          = "debug_code"
    RUN_TESTS           = "run_tests"

    # ── AI content generation ─────────────────────────────────────────────────
    GENERATE_TEXT       = "generate_text"
    GENERATE_CODE       = "generate_code"
    ANALYZE_IMAGE       = "analyze_image"
    SUMMARIZE           = "summarize"
    TRANSLATE           = "translate"
    ANSWER_QUESTION     = "answer_question"

    # ── Vision / visual ───────────────────────────────────────────────────────
    CAPTURE_SCREEN      = "capture_screen"
    LOCATE_UI_ELEMENT   = "locate_ui_element"
    READ_SCREEN_TEXT    = "read_screen_text"
    DESCRIBE_SCREEN     = "describe_screen"

    # ── Communication ─────────────────────────────────────────────────────────
    SEND_MESSAGE        = "send_message"
    SEND_EMAIL          = "send_email"
    READ_MESSAGES       = "read_messages"

    # ── Media / audio ─────────────────────────────────────────────────────────
    PLAY_AUDIO          = "play_audio"
    CONTROL_VOLUME      = "control_volume"
    CONTROL_PLAYBACK    = "control_playback"
    RECORD_AUDIO        = "record_audio"

    # ── System / OS ───────────────────────────────────────────────────────────
    CONTROL_SYSTEM      = "control_system"     # DANGEROUS
    LIST_PROCESSES      = "list_processes"
    KILL_PROCESS        = "kill_process"       # DANGEROUS
    SYSTEM_INFO         = "system_info"


# =============================================================================
# AppCapability — backward-compatible alias (subset of ComputerCapability)
# =============================================================================

# Keep AppCapability as a convenient grouping for specialized application
# adapters.  These map directly to ComputerCapability values.
AppCapability = ComputerCapability


# =============================================================================
# AutomationMethod
# =============================================================================

class AutomationMethod(str, Enum):
    """
    Available automation mechanisms, ordered by reliability (highest first).

    The adapter / computer_use layer selects the highest available method
    and falls back automatically if unavailable on the current system.

    This is used at selection time — callers should not hardcode methods.
    """
    PYTHON_LIBRARY = "python_library"   # python-docx / pptx / openpyxl (no app required)
    COM            = "com"              # win32com (requires Office installed)
    NATIVE_API     = "native_api"       # Application's own Python/CLI API
    UIAUTOMATION   = "uiautomation"     # Windows Accessibility / pywinauto
    CLI            = "cli"              # Subprocess / command line
    GUI            = "gui"              # pyautogui keyboard+mouse
    VISION         = "vision"           # OCR/visual reasoning guided
    NONE           = "none"             # No method available


# =============================================================================
# AppStatus
# =============================================================================

class AppStatus(str, Enum):
    """Lifecycle status of an application instance."""
    NOT_LAUNCHED  = "not_launched"
    LAUNCHING     = "launching"
    READY         = "ready"
    BUSY          = "busy"
    ERROR         = "error"
    CLOSED        = "closed"
    UNAVAILABLE   = "unavailable"


# =============================================================================
# ApplicationInfo
# =============================================================================

@dataclass
class ApplicationInfo:
    """
    Metadata for a capability provider.

    An ApplicationInfo describes any application (installed, UWP, CLI tool)
    that can provide computer capabilities to NEMO's planning layer.

    This is NOT restricted to Office applications.

    Any installed application can be represented here:
      - Microsoft Word / PowerPoint / Excel
      - Google Chrome / Firefox
      - VS Code / IntelliJ / PyCharm
      - Spotify / VLC
      - WhatsApp / Telegram Desktop
      - Any unknown app found by ApplicationDiscovery

    Attributes
    ----------
    application_id : str
        Stable identifier (e.g. "word", "chrome", "vscode", "unknown_app_xyz").
    display_name : str
        Human-readable name.
    aliases : list[str]
        Alternative names the user might say.
    capabilities : frozenset[ComputerCapability]
        Declared capabilities this application provides.
    automation_methods : list[AutomationMethod]
        Preferred automation methods in priority order.
    adapter_class_path : str
        Dotted import path to a specialized adapter, or "" for generic.
    executable_hints : list[str]
        EXE names / app IDs for discovery.
    trust_level : str
        "system" | "user" | "restricted"
    is_generic : bool
        True if this was auto-discovered without a specialized adapter.
        Generic apps use ComputerUse layer for interaction.
    metadata : dict
        Extra info (file extensions, COM progid, etc.). No secrets.
    """
    application_id:       str
    display_name:         str
    aliases:              List[str]                      = field(default_factory=list)
    capabilities:         FrozenSet[ComputerCapability]  = field(default_factory=frozenset)
    automation_methods:   List[AutomationMethod]         = field(default_factory=list)
    adapter_class_path:   str                            = ""
    executable_hints:     List[str]                      = field(default_factory=list)
    trust_level:          str                            = "user"
    is_generic:           bool                           = False
    metadata:             Dict[str, Any]                 = field(default_factory=dict)

    def supports(self, capability: ComputerCapability) -> bool:
        """Return True if this provider declares the given capability."""
        return capability in self.capabilities

    def preferred_method(self) -> AutomationMethod:
        return self.automation_methods[0] if self.automation_methods else AutomationMethod.NONE

    def to_dict(self) -> Dict[str, Any]:
        """JSON-serialisable summary. No secrets."""
        return {
            "application_id":     self.application_id,
            "display_name":       self.display_name,
            "aliases":            self.aliases,
            "capabilities":       sorted(c.value for c in self.capabilities),
            "automation_methods": [m.value for m in self.automation_methods],
            "trust_level":        self.trust_level,
            "is_generic":         self.is_generic,
        }

    def __repr__(self) -> str:
        return (
            f"ApplicationInfo(id={self.application_id!r}, "
            f"display={self.display_name!r}, "
            f"caps={len(self.capabilities)}, "
            f"generic={self.is_generic}, "
            f"method={self.preferred_method().value})"
        )
