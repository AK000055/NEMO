"""
core/application_agent/registry.py
=====================================
NEMO Phase 18 -- Universal Desktop Agent: Capability Registry

The CapabilityRegistry is the authoritative source for:
  - Which capabilities are available on this system
  - Which providers (apps, tools, adapters) offer each capability
  - Which provider is best for a given capability
  - Auto-discovered applications with generic capabilities

Design philosophy
-----------------
Applications are PROVIDERS of capabilities.
The planner reasons about CAPABILITIES, not applications.

"I need CREATE_DOCUMENT + SAVE_DOCUMENT"
  → registry finds providers
  → WordAdapter (score 100, specialized)
  → GenericAdapter + Notepad (score 30, generic)
  → select WordAdapter if available

For apps discovered dynamically (no specialized adapter):
  - Automatically registered with LAUNCH_APPLICATION + GUI-level generic caps
  - ComputerUse layer provides the actual interaction

No secrets. No machine-specific paths.
Dynamic registration is supported at runtime.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Dict, FrozenSet, List, Optional, Tuple

from core.application_agent.application import (
    ApplicationInfo,
    AutomationMethod,
    ComputerCapability,
)

log = logging.getLogger("orbit.application_agent.registry")

# Minimum capabilities all known launachable applications have
_GENERIC_APP_CAPABILITIES: FrozenSet[ComputerCapability] = frozenset({
    ComputerCapability.LAUNCH_APPLICATION,
    ComputerCapability.FOCUS_APPLICATION,
    ComputerCapability.CLOSE_APPLICATION,
    ComputerCapability.SCREENSHOT,
    ComputerCapability.CLICK,
    ComputerCapability.TYPE_TEXT,
    ComputerCapability.HOTKEY,
})


# =============================================================================
# Provider score — used to rank multiple providers for the same capability
# =============================================================================

@dataclass
class ProviderScore:
    """A capability provider with a suitability score."""
    info:          ApplicationInfo
    score:         int    # higher = better
    is_available:  bool   = True
    reason:        str    = ""

    def __lt__(self, other: "ProviderScore") -> bool:
        return self.score < other.score


# =============================================================================
# Builtin application definitions
# =============================================================================

def _make_word() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="word",
        display_name="Microsoft Word",
        aliases=["word", "ms word", "microsoft word", "winword", "msword"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.CREATE_DOCUMENT,
            ComputerCapability.EDIT_DOCUMENT,
            ComputerCapability.FORMAT_DOCUMENT,
            ComputerCapability.SAVE_DOCUMENT,
            ComputerCapability.EXPORT_DOCUMENT,
            ComputerCapability.OPEN_FILE,
            ComputerCapability.CREATE_FILE,
            ComputerCapability.GUI_AUTOMATION if hasattr(ComputerCapability, "GUI_AUTOMATION")
                else ComputerCapability.CLICK,
        }),
        automation_methods=[
            AutomationMethod.PYTHON_LIBRARY,
            AutomationMethod.COM,
            AutomationMethod.GUI,
        ],
        adapter_class_path="core.application_agent.adapters.word.WordAdapter",
        executable_hints=["winword", "WINWORD", "word"],
        trust_level="user",
        is_generic=False,
        metadata={"file_extension": ".docx", "com_progid": "Word.Application"},
    )


def _make_powerpoint() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="powerpoint",
        display_name="Microsoft PowerPoint",
        aliases=[
            "powerpoint", "ppt", "ms powerpoint", "microsoft powerpoint",
            "powerpnt", "presentation",
        ],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.CREATE_PRESENTATION,
            ComputerCapability.EDIT_PRESENTATION,
            ComputerCapability.ADD_SLIDE,
            ComputerCapability.FORMAT_PRESENTATION,
            ComputerCapability.SAVE_PRESENTATION,
            ComputerCapability.SAVE_DOCUMENT,
            ComputerCapability.EXPORT_DOCUMENT,
            ComputerCapability.CREATE_CHART,
            ComputerCapability.CLICK,
        }),
        automation_methods=[
            AutomationMethod.PYTHON_LIBRARY,
            AutomationMethod.COM,
            AutomationMethod.GUI,
        ],
        adapter_class_path="core.application_agent.adapters.powerpoint.PowerPointAdapter",
        executable_hints=["powerpnt", "POWERPNT", "powerpoint"],
        trust_level="user",
        is_generic=False,
        metadata={"file_extension": ".pptx", "com_progid": "PowerPoint.Application"},
    )


def _make_excel() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="excel",
        display_name="Microsoft Excel",
        aliases=[
            "excel", "ms excel", "microsoft excel", "spreadsheet",
            "xls", "xlsx", "workbook",
        ],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.CREATE_SPREADSHEET,
            ComputerCapability.EDIT_SPREADSHEET,
            ComputerCapability.ANALYZE_DATA,
            ComputerCapability.CREATE_CHART,
            ComputerCapability.SAVE_SPREADSHEET,
            ComputerCapability.SAVE_DOCUMENT,
            ComputerCapability.EXPORT_DOCUMENT,
            ComputerCapability.CLICK,
        }),
        automation_methods=[
            AutomationMethod.PYTHON_LIBRARY,
            AutomationMethod.COM,
            AutomationMethod.GUI,
        ],
        adapter_class_path="core.application_agent.adapters.excel.ExcelAdapter",
        executable_hints=["excel", "EXCEL"],
        trust_level="user",
        is_generic=False,
        metadata={"file_extension": ".xlsx", "com_progid": "Excel.Application"},
    )


def _make_chrome() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="chrome",
        display_name="Google Chrome",
        aliases=["chrome", "google chrome", "browser", "web browser"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.NAVIGATE_URL,
            ComputerCapability.WEB_SEARCH,
            ComputerCapability.READ_WEBPAGE,
            ComputerCapability.FILL_FORM,
            ComputerCapability.DOWNLOAD_FILE,
            ComputerCapability.INTERACT_WEBPAGE,
            ComputerCapability.CLICK,
            ComputerCapability.TYPE_TEXT,
        }),
        automation_methods=[AutomationMethod.CLI, AutomationMethod.GUI, AutomationMethod.VISION],
        adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
        executable_hints=["chrome", "google-chrome"],
        trust_level="user",
        is_generic=True,
        metadata={"url_scheme": "https://"},
    )


def _make_firefox() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="firefox",
        display_name="Mozilla Firefox",
        aliases=["firefox", "mozilla", "mozilla firefox"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.NAVIGATE_URL,
            ComputerCapability.WEB_SEARCH,
            ComputerCapability.READ_WEBPAGE,
            ComputerCapability.DOWNLOAD_FILE,
            ComputerCapability.CLICK,
            ComputerCapability.TYPE_TEXT,
        }),
        automation_methods=[AutomationMethod.CLI, AutomationMethod.GUI],
        adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
        executable_hints=["firefox"],
        trust_level="user",
        is_generic=True,
    )


def _make_vscode() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="vscode",
        display_name="Visual Studio Code",
        aliases=["vscode", "vs code", "code", "visual studio code"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.OPEN_FILE,
            ComputerCapability.CREATE_CODE,
            ComputerCapability.EDIT_CODE,
            ComputerCapability.RUN_CODE,
            ComputerCapability.DEBUG_CODE,
            ComputerCapability.RUN_TESTS,
            ComputerCapability.CLICK,
            ComputerCapability.TYPE_TEXT,
        }),
        automation_methods=[AutomationMethod.CLI, AutomationMethod.GUI],
        adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
        executable_hints=["code", "Code"],
        trust_level="user",
        is_generic=True,
    )


def _make_notepad() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="notepad",
        display_name="Notepad",
        aliases=["notepad", "text editor"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.CREATE_DOCUMENT,
            ComputerCapability.EDIT_DOCUMENT,
            ComputerCapability.SAVE_DOCUMENT,
            ComputerCapability.OPEN_FILE,
            ComputerCapability.CLICK,
            ComputerCapability.TYPE_TEXT,
        }),
        automation_methods=[AutomationMethod.GUI],
        adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
        executable_hints=["notepad"],
        trust_level="system",
        is_generic=True,
    )


def _make_spotify() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="spotify",
        display_name="Spotify",
        aliases=["spotify", "music", "spotify music"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.PLAY_AUDIO,
            ComputerCapability.CONTROL_PLAYBACK,
            ComputerCapability.CONTROL_VOLUME,
            ComputerCapability.CLICK,
            ComputerCapability.TYPE_TEXT,
        }),
        automation_methods=[AutomationMethod.GUI, AutomationMethod.VISION],
        adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
        executable_hints=["spotify"],
        trust_level="user",
        is_generic=True,
    )


def _make_explorer() -> ApplicationInfo:
    return ApplicationInfo(
        application_id="explorer",
        display_name="File Explorer",
        aliases=["explorer", "file explorer", "files", "windows explorer"],
        capabilities=frozenset({
            ComputerCapability.LAUNCH_APPLICATION,
            ComputerCapability.LIST_FILES,
            ComputerCapability.OPEN_FILE,
            ComputerCapability.MOVE_FILE,
            ComputerCapability.COPY_FILE,
            ComputerCapability.DELETE_FILE,
            ComputerCapability.SEARCH_FILES,
            ComputerCapability.CLICK,
        }),
        automation_methods=[AutomationMethod.CLI, AutomationMethod.GUI],
        adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
        executable_hints=["explorer"],
        trust_level="system",
        is_generic=True,
    )


_BUILTIN_FACTORIES = [
    _make_word, _make_powerpoint, _make_excel,
    _make_chrome, _make_firefox, _make_vscode,
    _make_notepad, _make_spotify, _make_explorer,
]


# =============================================================================
# CapabilityRegistry
# =============================================================================

def _normalise(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


class CapabilityRegistry:
    """
    Registry of available capabilities and their providers.

    The registry answers these questions:
      1. Which providers support a given capability?
         → find_providers_for(ComputerCapability.CREATE_DOCUMENT)
      2. What is the best available provider for a goal?
         → best_provider_for(capabilities)
      3. Is a specific application registered?
         → find("word"), find("chrome"), find("unknown_app")
      4. Can I register a newly discovered app with generic capabilities?
         → register_discovered_app(app_id, display_name, exec_path)

    Dynamic registration allows NEMO to work with applications it has
    never seen before by using the generic ComputerUse layer.
    """

    def __init__(self) -> None:
        self._apps: Dict[str, ApplicationInfo] = {}
        # Capability → sorted list of (score, app_id) for quick lookup
        self._cap_index: Dict[ComputerCapability, List[Tuple[int, str]]] = {}
        self._load_builtins()

    # -------------------------------------------------------------------------
    # Registration
    # -------------------------------------------------------------------------

    def register(self, info: ApplicationInfo, capability_score: int = 50) -> None:
        """
        Register or update an application.

        Parameters
        ----------
        info : ApplicationInfo
        capability_score : int
            Default score for all capabilities this app provides.
            Specialized adapters should score 80-100.
            Generic / discovered apps score 20-40.
        """
        self._apps[info.application_id] = info
        # Update capability index
        for cap in info.capabilities:
            if cap not in self._cap_index:
                self._cap_index[cap] = []
            # Remove old entry if re-registering
            self._cap_index[cap] = [
                (s, aid) for s, aid in self._cap_index[cap]
                if aid != info.application_id
            ]
            self._cap_index[cap].append((capability_score, info.application_id))
            self._cap_index[cap].sort(reverse=True)

        log.debug("[REGISTRY] Registered: %s (score=%d, caps=%d)",
                  info.application_id, capability_score, len(info.capabilities))

    def register_discovered_app(
        self,
        application_id: str,
        display_name: str,
        aliases: Optional[List[str]] = None,
        executable_path: Optional[str] = None,
        extra_capabilities: Optional[FrozenSet[ComputerCapability]] = None,
    ) -> ApplicationInfo:
        """
        Register a dynamically discovered application with generic capabilities.

        This allows NEMO to work with applications it has never seen before
        by using the generic ComputerUse layer for interaction.

        Parameters
        ----------
        application_id : str
        display_name : str
        aliases : list[str], optional
        executable_path : str, optional
        extra_capabilities : frozenset, optional
            Any additional capabilities inferred from the app name.

        Returns
        -------
        ApplicationInfo
        """
        caps = _GENERIC_APP_CAPABILITIES | (extra_capabilities or frozenset())
        info = ApplicationInfo(
            application_id=application_id,
            display_name=display_name,
            aliases=aliases or [application_id.lower(), display_name.lower()],
            capabilities=caps,
            automation_methods=[AutomationMethod.GUI, AutomationMethod.VISION],
            adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
            executable_hints=[application_id],
            trust_level="user",
            is_generic=True,
            metadata={"executable_path": executable_path or ""},
        )
        self.register(info, capability_score=25)
        log.info("[REGISTRY] Auto-registered discovered app: %s", display_name)
        return info

    def unregister(self, application_id: str) -> bool:
        if application_id not in self._apps:
            return False
        info = self._apps.pop(application_id)
        for cap in info.capabilities:
            if cap in self._cap_index:
                self._cap_index[cap] = [
                    (s, aid) for s, aid in self._cap_index[cap]
                    if aid != application_id
                ]
        return True

    # -------------------------------------------------------------------------
    # Capability-based lookup (primary interface for the planner)
    # -------------------------------------------------------------------------

    def find_providers_for(
        self,
        capability: ComputerCapability,
    ) -> List[ProviderScore]:
        """
        Return all providers that declare the given capability, sorted best-first.

        Parameters
        ----------
        capability : ComputerCapability

        Returns
        -------
        list[ProviderScore]
            Sorted by score descending (best match first).
        """
        entries = self._cap_index.get(capability, [])
        result = []
        for score, app_id in entries:
            info = self._apps.get(app_id)
            if info:
                result.append(ProviderScore(info=info, score=score, is_available=True))
        return result

    def best_provider_for(
        self,
        capabilities: FrozenSet[ComputerCapability],
    ) -> Optional[ApplicationInfo]:
        """
        Return the best single provider that covers the most requested capabilities.

        Scoring: for each provider, count how many requested capabilities it
        supports, weighted by the provider's per-capability score.

        Returns None if no providers are registered.
        """
        if not capabilities:
            return None

        scores: Dict[str, float] = {}
        for cap in capabilities:
            for ps in self.find_providers_for(cap):
                app_id = ps.info.application_id
                scores[app_id] = scores.get(app_id, 0.0) + ps.score

        if not scores:
            return None

        best_id = max(scores, key=scores.__getitem__)
        return self._apps.get(best_id)

    def find_providers_for_capabilities(
        self,
        capabilities: FrozenSet[ComputerCapability],
    ) -> List[ProviderScore]:
        """
        Return ranked providers for a SET of capabilities.

        Providers that cover more of the requested capabilities rank higher.
        """
        scores: Dict[str, float] = {}
        for cap in capabilities:
            for ps in self.find_providers_for(cap):
                app_id = ps.info.application_id
                scores[app_id] = scores.get(app_id, 0.0) + ps.score

        result = []
        for app_id, total_score in sorted(scores.items(), key=lambda x: -x[1]):
            info = self._apps.get(app_id)
            if info:
                covered = len(capabilities & info.capabilities)
                result.append(ProviderScore(
                    info=info,
                    score=int(total_score),
                    is_available=True,
                    reason=f"Covers {covered}/{len(capabilities)} requested capabilities",
                ))
        return result

    # -------------------------------------------------------------------------
    # Name-based lookup
    # -------------------------------------------------------------------------

    def get(self, application_id: str) -> Optional[ApplicationInfo]:
        """Exact lookup by application_id."""
        return self._apps.get(application_id)

    def find(
        self,
        name: str,
        threshold: float = 0.55,
        auto_register_unknown: bool = True,
    ) -> Optional[ApplicationInfo]:
        """
        Find the best-matching provider for a user-supplied name.

        Search order:
          1. Exact application_id match
          2. Alias exact match
          3. Substring containment
          4. Fuzzy (SequenceMatcher) >= threshold
          5. Auto-register via ApplicationDiscovery if auto_register_unknown=True

        Parameters
        ----------
        auto_register_unknown : bool
            If True and no match found in registry, attempt to find in
            ApplicationDiscovery and auto-register as generic app.
        """
        if not name or not name.strip():
            return None

        query = _normalise(name)

        # 1. Exact app ID
        if query in self._apps:
            return self._apps[query]

        # 2+3. Aliases and substrings
        for info in self._apps.values():
            all_names = [info.application_id] + info.aliases
            for n in all_names:
                n_norm = _normalise(n)
                if not n_norm:          # skip empty aliases
                    continue
                if n_norm == query:
                    return info
                # Substring containment: require matching token is a meaningful
                # fraction of the query to prevent "app9" matching
                # "xyzfakeapp9999_notreallyinstalled".
                min_len = max(4, len(query) * 0.4)
                if query in n_norm:                          # query is substr of alias
                    return info
                if n_norm in query and len(n_norm) >= min_len:  # alias is substr of query
                    return info


        # 4. Fuzzy
        best_info: Optional[ApplicationInfo] = None
        best_ratio: float = 0.0
        for info in self._apps.values():
            for n in [info.application_id] + info.aliases:
                n_norm = _normalise(n)
                if not n_norm:          # skip empty aliases
                    continue
                ratio = SequenceMatcher(None, query, n_norm).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_info = info

        if best_info and best_ratio >= threshold:
            return best_info

        # 5. Auto-discover from OS
        if auto_register_unknown:
            return self._try_discover_and_register(name)

        return None

    def _try_discover_and_register(self, name: str) -> Optional[ApplicationInfo]:
        """
        Attempt to find an unknown app via discovery and auto-register it.

        Priority:
          1. DynamicAppRegistry (Phase 19B — OS-level, accurate)
          2. Legacy DISCOVERY.search_app() (fallback, higher threshold)

        Returns None if no confident match found.
        """
        # 1. DynamicAppRegistry — accurate, no wrong fuzzy matches
        try:
            from core.application_discovery import APP_REGISTRY, APP_DISCOVERY
            # Ensure cache is loaded
            if len(APP_REGISTRY) == 0:
                APP_REGISTRY.load_from_cache()

            # Use a high threshold (0.70) for auto-registration to avoid wrong matches
            record = APP_REGISTRY.find_by_name(name, threshold=0.70, available_only=False)
            if record and record.availability.value != "unavailable":
                # Verify the record normalised name is close to query
                from core.application_discovery.normalizer import normalize_name
                from difflib import SequenceMatcher
                query_norm = normalize_name(name)
                rec_norm = record.normalized_name
                score = SequenceMatcher(None, query_norm, rec_norm).ratio()
                if score >= 0.65:
                    app_id = record.id
                    display = record.name
                    path = record.best_launch_target()
                    info = self.register_discovered_app(
                        application_id=app_id,
                        display_name=display,
                        aliases=[record.normalized_name] + record.aliases[:3],
                        executable_path=path,
                        extra_capabilities={
                            "resolved_path": path,
                            "source": record.source.value,
                            "app_user_model_id": record.app_user_model_id,
                        },
                    )
                    log.info("[REGISTRY] Auto-registered via DynamicAppRegistry: %s (score=%.2f)",
                             display, score)
                    return info
        except Exception as exc:
            log.debug("[REGISTRY] DynamicAppRegistry lookup failed for %r: %s", name, exc)

        # 2. Legacy DISCOVERY — use higher threshold (0.75) to avoid wrong matches
        try:
            from modules.app_discovery import DISCOVERY
            entry = DISCOVERY.search_app(name, threshold=0.75)
            if entry:
                # Verify the display name actually matches the query
                from difflib import SequenceMatcher
                from core.application_discovery.normalizer import normalize_name
                display = entry.get("display", name.title())
                query_norm = normalize_name(name)
                disp_norm = normalize_name(display)
                score = SequenceMatcher(None, query_norm, disp_norm).ratio()
                if score >= 0.60:
                    app_id = _normalise(name).replace(" ", "_")
                    path = entry.get("path") or entry.get("appid", "")
                    info = self.register_discovered_app(
                        application_id=app_id,
                        display_name=display,
                        aliases=[_normalise(name)],
                        executable_path=path,
                    )
                    log.info("[REGISTRY] Auto-discovered (legacy): %s (score=%.2f)", display, score)
                    return info
                else:
                    log.debug("[REGISTRY] Legacy match rejected (score=%.2f): %r -> %r",
                              score, name, display)
        except Exception as exc:
            log.debug("[REGISTRY] Legacy auto-discovery failed for %r: %s", name, exc)

        # 3. Trigger targeted refresh for genuinely unknown apps
        try:
            from core.application_discovery import APP_DISCOVERY
            record = APP_DISCOVERY.find_or_refresh(name)
            if record and record.availability.value != "unavailable":
                from core.application_discovery.normalizer import normalize_name
                from difflib import SequenceMatcher
                query_norm = normalize_name(name)
                score = SequenceMatcher(None, query_norm, record.normalized_name).ratio()
                if score >= 0.65:
                    app_id = record.id
                    display = record.name
                    path = record.best_launch_target()
                    info = self.register_discovered_app(
                        application_id=app_id,
                        display_name=display,
                        aliases=[record.normalized_name] + record.aliases[:3],
                        executable_path=path,
                    )
                    log.info("[REGISTRY] Auto-registered via targeted refresh: %s (score=%.2f)",
                             display, score)
                    return info
        except Exception as exc:
            log.debug("[REGISTRY] Targeted refresh failed for %r: %s", name, exc)

        return None


    # -------------------------------------------------------------------------
    # Listing / inspection
    # -------------------------------------------------------------------------

    def list_all(self) -> List[ApplicationInfo]:
        return sorted(self._apps.values(), key=lambda i: i.application_id)

    def list_capabilities(self) -> List[ComputerCapability]:
        """Return all capabilities that have at least one provider."""
        return sorted(self._cap_index.keys(), key=lambda c: c.value)

    def application_ids(self) -> List[str]:
        return sorted(self._apps.keys())

    def __len__(self) -> int:
        return len(self._apps)

    def __contains__(self, application_id: str) -> bool:
        return application_id in self._apps

    # -------------------------------------------------------------------------
    # Builtins
    # -------------------------------------------------------------------------

    def _load_builtins(self) -> None:
        """Register all built-in application definitions."""
        for factory in _BUILTIN_FACTORIES:
            info = factory()
            # Specialized adapters score higher than generic
            score = 90 if not info.is_generic else 30
            self.register(info, capability_score=score)
        log.debug("[REGISTRY] Loaded %d builtin applications", len(self._apps))

    def __repr__(self) -> str:
        return f"<CapabilityRegistry apps={len(self._apps)} capabilities={len(self._cap_index)}>"


# Backward-compatible alias
ApplicationRegistry = CapabilityRegistry

# =============================================================================
# Module-level singleton
# =============================================================================
APPLICATION_REGISTRY = CapabilityRegistry()
CAPABILITY_REGISTRY  = APPLICATION_REGISTRY  # preferred alias
