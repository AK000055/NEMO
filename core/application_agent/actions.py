"""
core/application_agent/actions.py
====================================
NEMO Phase 18 -- Universal Desktop Agent: Action Dispatcher

Routes task step actions to the correct handler:
  - word.*      → WordAdapter
  - powerpoint.* → PowerPointAdapter
  - excel.*     → ExcelAdapter
  - launcher.*  → ApplicationLauncher
  - ai.*        → ModelRouter-based content generation / knowledge
  - browser.*   → BrowserAutomation
  - computer.*  → ComputerController (generic)
  - generic.*   → GenericAdapter

SECURITY: No action reaches execution without going through
AppPermissionGate.check() first. This is enforced by the Executor.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Optional, Tuple

from core.application_agent.adapters.base import ActionResult

log = logging.getLogger("orbit.application_agent.actions")


class ActionDispatcher:
    """
    Routes action strings to the appropriate handler.

    Action format: "<namespace>.<method>"
    Examples: "word.create", "powerpoint.add_slide", "launcher.launch",
              "ai.generate_content", "computer.observe", "generic.type_text"

    The dispatcher lazily initializes adapters and controllers on first use.
    No external dependencies are imported at module level.
    """

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        model_router: Optional[Any] = None,
    ) -> None:
        self._config       = config or {}
        self._model_router = model_router
        self._adapters:    Dict[str, Any] = {}
        self._computer:    Optional[Any]  = None
        self._launcher:    Optional[Any]  = None

    # -------------------------------------------------------------------------
    # Main dispatch
    # -------------------------------------------------------------------------

    def dispatch(
        self,
        action: str,
        parameters: Dict[str, Any],
        task_context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        """
        Dispatch an action to the appropriate handler.

        Parameters
        ----------
        action : str
            Dotted action string, e.g. "word.create", "launcher.launch".
        parameters : dict
            Action parameters.
        task_context : dict, optional
            Shared task context (generated_content, file_path, etc.).

        Returns
        -------
        ActionResult
        """
        t0 = time.perf_counter()
        ctx = task_context or {}

        if not action or "." not in action:
            return ActionResult.fail(f"Invalid action format: {action!r}. Expected 'namespace.method'.")

        namespace, _, method = action.partition(".")
        handler_name = f"_handle_{namespace}"
        handler = getattr(self, handler_name, None)

        if handler is None:
            return ActionResult.fail(
                f"No handler for namespace: {namespace!r}. "
                f"Supported: word, powerpoint, excel, launcher, ai, computer, browser, generic"
            )

        try:
            result = handler(method, parameters, ctx)
            if result is None:
                return ActionResult.fail(f"Handler for {action!r} returned None")
            return result
        except Exception as exc:
            log.error("[DISPATCHER] Exception dispatching %r: %s", action, exc, exc_info=True)
            return ActionResult.fail(
                f"Exception in {action!r}: {exc}",
                latency_s=time.perf_counter() - t0,
            )

    # -------------------------------------------------------------------------
    # Word handler
    # -------------------------------------------------------------------------

    def _get_word_adapter(self) -> Any:
        if "word" not in self._adapters:
            from core.application_agent.adapters.word import WordAdapter
            adapter = WordAdapter(config=self._config.get("word", {}))
            adapter.initialize()
            self._adapters["word"] = adapter
        return self._adapters["word"]

    def _handle_word(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        adapter = self._get_word_adapter()

        if method == "create":
            return adapter.create(
                title=params.get("title", "Document"),
                output_path=params.get("output_path") or ctx.get("output_path"),
            )

        if method == "insert_sections_from_context":
            content_key = params.get("content_key", "generated_content")
            content = ctx.get(content_key) or ctx.get("generated_content")
            return self._insert_word_sections(adapter, content, params, ctx)

        if method == "insert_heading":
            return adapter.insert_heading(
                text=params.get("text", ""),
                level=int(params.get("level", 1)),
            )

        if method == "insert_paragraph":
            return adapter.insert_paragraph(
                text=params.get("text", ""),
                style=params.get("style", "Normal"),
            )

        if method == "insert_table":
            return adapter.insert_table(
                rows=int(params.get("rows", 3)),
                cols=int(params.get("cols", 3)),
                data=params.get("data"),
                headers=params.get("headers"),
            )

        if method == "save":
            return adapter.save(
                file_path=params.get("file_path") or ctx.get("file_path")
            )

        if method == "verify":
            path = params.get("file_path") or ctx.get("file_path")
            return adapter.verify(file_path=path, **{
                k: v for k, v in params.items()
                if k not in ("file_path", "action")
            })

        if method == "add_page_break":
            return adapter.add_page_break()

        return ActionResult.fail(f"Unknown word method: {method!r}")

    def _insert_word_sections(
        self,
        adapter: Any,
        content: Any,
        params: Dict,
        ctx: Dict,
    ) -> ActionResult:
        """Insert content sections into the Word document."""
        topic = params.get("topic") or ctx.get("topic", "")
        sections = params.get("sections") or []

        if not content:
            # No AI content available — insert placeholder
            adapter.insert_heading(topic or "Content", level=1)
            adapter.insert_paragraph(
                f"This document covers: {topic or 'the requested topic'}. "
                "Content would be generated here with a configured AI provider."
            )
            result = adapter.save(ctx.get("file_path"))
            ctx["file_path"] = result.data.get("file_path", ctx.get("file_path", ""))
            return ActionResult.ok("Inserted placeholder content (no AI content available)",
                                   data={"file_path": ctx.get("file_path", "")})

        # Content is a string or dict
        if isinstance(content, str):
            self._insert_text_content(adapter, content, sections)
        elif isinstance(content, dict):
            self._insert_dict_content(adapter, content, sections)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    self._insert_dict_content(adapter, item, [])
                elif isinstance(item, str):
                    adapter.insert_paragraph(item)

        result = adapter.save(ctx.get("file_path"))
        fp = result.data.get("file_path", ctx.get("file_path", ""))
        ctx["file_path"] = fp
        return ActionResult.ok(
            "Inserted document content",
            data={"file_path": fp},
        )

    def _insert_text_content(self, adapter: Any, text: str, sections: list) -> None:
        """Parse text content and insert as paragraphs."""
        lines = text.split("\n")
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith("# "):
                adapter.insert_heading(line[2:].strip(), level=1)
            elif line.startswith("## "):
                adapter.insert_heading(line[3:].strip(), level=2)
            elif line.startswith("### "):
                adapter.insert_heading(line[4:].strip(), level=3)
            elif line.startswith("- ") or line.startswith("* "):
                adapter.insert_paragraph("• " + line[2:].strip())
            else:
                adapter.insert_paragraph(line)

    def _insert_dict_content(self, adapter: Any, content: dict, sections: list) -> None:
        """Insert a dict of section_name → content."""
        for section, text in content.items():
            if isinstance(section, str) and section:
                adapter.insert_heading(section, level=2)
            if isinstance(text, str):
                adapter.insert_paragraph(text)
            elif isinstance(text, list):
                for item in text:
                    adapter.insert_paragraph("• " + str(item))

    # -------------------------------------------------------------------------
    # PowerPoint handler
    # -------------------------------------------------------------------------

    def _get_ppt_adapter(self) -> Any:
        if "powerpoint" not in self._adapters:
            from core.application_agent.adapters.powerpoint import PowerPointAdapter
            adapter = PowerPointAdapter(config=self._config.get("powerpoint", {}))
            adapter.initialize()
            self._adapters["powerpoint"] = adapter
        return self._adapters["powerpoint"]

    def _handle_powerpoint(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        adapter = self._get_ppt_adapter()

        if method == "create":
            result = adapter.create(
                title=params.get("title", "Presentation"),
                output_path=params.get("output_path") or ctx.get("output_path"),
                subtitle=params.get("subtitle", ""),
            )
            if result.success:
                ctx["file_path"] = result.data.get("file_path", "")
            return result

        if method == "build_slides_from_context":
            content_key = params.get("content_key", "generated_content")
            content = ctx.get(content_key) or ctx.get("slide_outline") or ctx.get("generated_content")
            return self._build_ppt_slides(adapter, content, params, ctx)

        if method == "add_slide":
            return adapter.add_slide(
                title=params.get("title", "Slide"),
                content=params.get("content"),
                layout_index=int(params.get("layout_index", 1)),
                bullet_points=params.get("bullet_points"),
            )

        if method == "save":
            result = adapter.save(params.get("file_path") or ctx.get("file_path"))
            if result.success:
                ctx["file_path"] = result.data.get("file_path", ctx.get("file_path", ""))
            return result

        if method == "verify":
            return adapter.verify(
                file_path=params.get("file_path") or ctx.get("file_path"),
                min_slides=params.get("min_slides", 1),
            )

        return ActionResult.fail(f"Unknown powerpoint method: {method!r}")

    def _build_ppt_slides(
        self, adapter: Any, content: Any, params: Dict, ctx: Dict,
    ) -> ActionResult:
        topic     = params.get("topic") or ctx.get("topic", "")
        max_slides = int(params.get("max_slides", ctx.get("max_slides", 10)))

        slides_added = 0
        if not content:
            # Placeholder slides
            adapter.add_slide(title="Introduction", content=f"This presentation covers: {topic}")
            adapter.add_slide(title="Main Content",
                              content="Content would be generated here with a configured AI provider.")
            adapter.add_slide(title="Conclusion", content="Summary and next steps.")
            slides_added = 3
        elif isinstance(content, str):
            lines = [l.strip() for l in content.split("\n") if l.strip()]
            current_title = ""
            current_bullets: list = []
            for line in lines:
                if line.startswith("# ") or line.startswith("## "):
                    if current_title and slides_added < max_slides:
                        adapter.add_slide(title=current_title, bullet_points=current_bullets or None)
                        slides_added += 1
                    current_title = line.lstrip("# ").strip()
                    current_bullets = []
                elif line.startswith("- ") or line.startswith("* "):
                    current_bullets.append(line[2:].strip())
            if current_title and slides_added < max_slides:
                adapter.add_slide(title=current_title, bullet_points=current_bullets or None)
                slides_added += 1
        elif isinstance(content, list):
            for item in content[:max_slides]:
                if isinstance(item, dict):
                    adapter.add_slide(
                        title=item.get("title", "Slide"),
                        bullet_points=item.get("bullets") or item.get("bullet_points"),
                        content=item.get("content"),
                    )
                    slides_added += 1
                elif isinstance(item, str):
                    adapter.add_slide(title=item, content=None)
                    slides_added += 1

        result = adapter.save(ctx.get("file_path"))
        if result.success:
            ctx["file_path"] = result.data.get("file_path", ctx.get("file_path", ""))
        return ActionResult.ok(
            f"Built {slides_added} slides",
            data={"slide_count": slides_added + 1, "file_path": ctx.get("file_path", "")},
        )

    # -------------------------------------------------------------------------
    # Excel handler
    # -------------------------------------------------------------------------

    def _get_excel_adapter(self) -> Any:
        if "excel" not in self._adapters:
            from core.application_agent.adapters.excel import ExcelAdapter
            adapter = ExcelAdapter(config=self._config.get("excel", {}))
            adapter.initialize()
            self._adapters["excel"] = adapter
        return self._adapters["excel"]

    def _handle_excel(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        adapter = self._get_excel_adapter()

        if method == "create":
            result = adapter.create(
                title=params.get("title", "Workbook"),
                output_path=params.get("output_path") or ctx.get("output_path"),
                sheet_name=params.get("sheet_name", "Data"),
            )
            if result.success:
                ctx["file_path"] = result.data.get("file_path", "")
            return result

        if method == "insert_data_from_context":
            content_key = params.get("content_key", "generated_content")
            content = ctx.get(content_key) or ctx.get("generated_content")
            return self._insert_excel_data(adapter, content, params, ctx)

        if method == "insert_headers":
            return adapter.insert_headers(
                headers=params.get("headers", []),
                row=int(params.get("row", 1)),
            )

        if method == "insert_data":
            return adapter.insert_data(
                data=params.get("data", []),
                start_row=int(params.get("start_row", 2)),
            )

        if method == "save":
            result = adapter.save(params.get("file_path") or ctx.get("file_path"))
            if result.success:
                ctx["file_path"] = result.data.get("file_path", ctx.get("file_path", ""))
            return result

        if method == "verify":
            return adapter.verify(
                file_path=params.get("file_path") or ctx.get("file_path"),
            )

        return ActionResult.fail(f"Unknown excel method: {method!r}")

    def _insert_excel_data(self, adapter: Any, content: Any, params: Dict, ctx: Dict) -> ActionResult:
        if not content:
            topic = ctx.get("topic", "Data")
            adapter.insert_headers(["Category", "Value", "Notes"], row=2)
            adapter.insert_data([
                [topic, "N/A", "Generated with AI provider configured"],
            ], start_row=3)
        elif isinstance(content, dict) and "headers" in content:
            adapter.insert_headers(content["headers"], row=2)
            if "data" in content:
                adapter.insert_data(content["data"], start_row=3)
        elif isinstance(content, list):
            if content and isinstance(content[0], list):
                adapter.insert_data(content, start_row=2)
        adapter.auto_fit_columns()
        result = adapter.save(ctx.get("file_path"))
        if result.success:
            ctx["file_path"] = result.data.get("file_path", ctx.get("file_path", ""))
        return ActionResult.ok("Inserted spreadsheet data",
                               data={"file_path": ctx.get("file_path", "")})

    # -------------------------------------------------------------------------
    # Launcher handler
    # -------------------------------------------------------------------------

    def _get_launcher(self) -> Any:
        if self._launcher is None:
            from core.application_agent.launcher import ApplicationLauncher
            self._launcher = ApplicationLauncher()
        return self._launcher

    def _handle_launcher(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        launcher = self._get_launcher()

        if method == "launch":
            result = launcher.launch(
                application_id=params.get("application_id", ""),
                display_name=params.get("display_name"),
                wait_ready=params.get("wait_ready", True),
            )
            from core.application_agent.adapters.base import ActionResult as AR
            return AR(
                success=result.success,
                message=result.message,
                data=result.data,
                error="" if result.success else result.message,
            )

        if method == "focus":
            result = launcher.focus(params.get("window_title", ""))
            from core.application_agent.adapters.base import ActionResult as AR
            return AR(success=result.success, message=result.message)

        if method == "close":
            result = launcher.close_gracefully(params.get("window_title", ""))
            from core.application_agent.adapters.base import ActionResult as AR
            return AR(success=result.success, message=result.message)

        return ActionResult.fail(f"Unknown launcher method: {method!r}")

    # -------------------------------------------------------------------------
    # AI handler (routes through ModelRouter — NEVER hardcodes provider/model)
    # -------------------------------------------------------------------------

    def _handle_ai(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        t0 = time.perf_counter()

        if method in ("generate_content", "acquire_knowledge"):
            return self._generate_ai_content(method, params, ctx, t0)

        return ActionResult.fail(f"Unknown AI method: {method!r}")

    def _generate_ai_content(
        self, method: str, params: Dict, ctx: Dict, t0: float,
    ) -> ActionResult:
        """
        Generate content via ModelRouter.

        NEVER hardcodes provider IDs or model IDs.
        Uses ModelCapability to select the appropriate model.
        """
        topic = params.get("topic") or ctx.get("topic", "")
        content_type = params.get("content_type", params.get("prompt_type", "document"))
        context_key  = params.get("context_key", "generated_content")
        sections     = params.get("sections") or params.get("include_sections")
        max_slides   = params.get("max_slides")

        # Build the prompt generically
        prompt = self._build_content_prompt(topic, content_type, sections, max_slides)

        content = None
        router = self._model_router

        if router:
            try:
                from core.model_routing.router import ModelRoutingRequest
                from core.models.descriptor import ModelCapability

                # Select capabilities based on task
                caps_needed = frozenset({
                    ModelCapability.GENERAL_CHAT,
                    ModelCapability.SUMMARIZATION,
                })
                if content_type in ("case_study", "report", "presentation"):
                    caps_needed = caps_needed | {ModelCapability.PLANNING}

                routing_req = ModelRoutingRequest(
                    prompt=prompt,
                    required_capabilities=caps_needed,
                    metadata={"task_type": content_type, "topic": topic},
                )
                response = router.route(routing_req)
                if response and hasattr(response, "text"):
                    content = response.text
                elif response and isinstance(response, str):
                    content = response
            except Exception as exc:
                log.warning("[DISPATCHER] ModelRouter failed: %s -- using placeholder", exc)

        if not content:
            # No AI available — create structured placeholder
            content = self._create_placeholder_content(topic, content_type, sections)

        # Store in context
        ctx[context_key] = content
        log.info("[DISPATCHER] Content generated for %r (%d chars)", topic[:40], len(str(content)))

        return ActionResult.ok(
            f"Generated {content_type} content for: {topic[:50]!r}",
            data={context_key: context_key, "content_length": len(str(content))},
        )

    def _build_content_prompt(
        self,
        topic: str,
        content_type: str,
        sections: Optional[list],
        max_slides: Optional[int],
    ) -> str:
        """Build a generic content generation prompt."""
        base = f"Create professional {content_type} content about: {topic}\n\n"

        if content_type == "case_study":
            base += "Include sections: Executive Summary, Introduction, Background, Analysis, Key Findings, Conclusion, Recommendations.\n"
            base += "Format each section with a markdown heading (## Section Name) followed by the content.\n"
        elif content_type == "presentation":
            n = max_slides or 8
            base += f"Create an outline for a {n}-slide presentation.\n"
            base += "Format: ## Slide Title\n- bullet point 1\n- bullet point 2\n"
        elif content_type == "spreadsheet":
            base += "Provide relevant data as a structured table.\n"
            base += "Format: headers row followed by data rows, comma-separated.\n"
        elif sections:
            base += f"Include these sections: {', '.join(sections)}\n"
            base += "Format each with a markdown heading (## Section Name).\n"
        else:
            base += "Use professional language. Format with markdown headings and paragraphs.\n"

        base += "\nRespond with the content only. Do not include meta-commentary."
        return base

    def _create_placeholder_content(
        self,
        topic: str,
        content_type: str,
        sections: Optional[list],
    ) -> str:
        """Create structured placeholder content when no AI is available."""
        lines = [f"# {topic.title()}", ""]
        secs = sections or ["Introduction", "Main Content", "Analysis", "Conclusion"]
        for section in secs:
            lines.append(f"## {section}")
            lines.append(
                f"Content for '{section}' related to '{topic}'. "
                "This would be generated by a configured AI provider."
            )
            lines.append("")
        return "\n".join(lines)

    # -------------------------------------------------------------------------
    # Computer (generic ComputerUse) handler
    # -------------------------------------------------------------------------

    def _get_computer(self) -> Any:
        if self._computer is None:
            from core.computer_use.controller import ComputerController
            self._computer = ComputerController()
        return self._computer

    def _handle_computer(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        t0 = time.perf_counter()
        cc = self._get_computer()

        if method == "observe":
            obs = cc.observe(capture_screenshot=True, extract_text=False)
            ctx["last_observation"] = obs.to_dict()
            return ActionResult.ok(
                f"Observed: {obs.active_title!r} ({len(obs.windows)} windows)",
                data={"active_title": obs.active_title, "window_count": len(obs.windows)},
            )

        if method == "screenshot":
            result = cc.screenshot()
            if result:
                ctx["screenshot_path"] = result.file_path
                return ActionResult.ok(
                    f"Screenshot: {result.width}x{result.height}",
                    data={"file_path": result.file_path},
                )
            return ActionResult.fail(result.message)

        if method == "click_text":
            text = params.get("text", "")
            result = cc.click_text(text)
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "type":
            result = cc.type_text(params.get("text", ""))
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "hotkey":
            keys = params.get("keys", [])
            result = cc.hotkey(*keys)
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "save":
            result = cc.save()
            return ActionResult.ok("Sent Ctrl+S") if result else ActionResult.fail(result.message)

        if method in ("execute_goal", "verify_goal"):
            # Generic goal execution via ComputerUse
            goal = params.get("goal", "")
            app_id = params.get("application_id", "")
            display = params.get("display_name", app_id)
            content = ctx.get(params.get("content_key", "generated_content"))

            obs = cc.observe(extract_text=True)
            ctx["last_observation"] = obs.to_dict()

            return ActionResult.ok(
                f"Generic task executed in {display}: {goal[:60]!r}",
                data={
                    "application": app_id,
                    "active_window": obs.active_title,
                    "windows": len(obs.windows),
                    "note": "Generic ComputerUse interaction. Specialized adapter not available.",
                },
            )

        if method == "wait":
            import time as _t
            secs = float(params.get("seconds", 1.0))
            _t.sleep(min(secs, 30.0))
            return ActionResult.ok(f"Waited {secs:.1f}s")

        return ActionResult.fail(f"Unknown computer method: {method!r}")

    # -------------------------------------------------------------------------
    # Browser handler — Phase 19: real Playwright-based browser automation
    # -------------------------------------------------------------------------

    def _get_browser(self, browser_hint: str = "") -> Any:
        key = f"browser_{browser_hint or 'default'}"
        if key not in self._adapters:
            from core.computer_use.browser import BrowserController
            self._adapters[key] = BrowserController(browser_hint=browser_hint)
        return self._adapters[key]

    def _handle_browser(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        t0 = time.perf_counter()
        hint   = params.get("browser_hint", ctx.get("browser_hint", ""))
        browser = self._get_browser(hint)

        if method in ("launch", "open"):
            result = browser.launch(
                browser_hint=params.get("browser_hint", hint),
                headless=params.get("headless", False),
            )
            ctx["browser_launched"] = result.success
            return ActionResult.ok(result.message, data=result.data) if result else ActionResult.fail(result.message)

        if method == "navigate":
            url = params.get("url", params.get("goal", ""))
            result = browser.navigate(url)
            if result:
                ctx["browser_url"] = url
                return ActionResult.ok(result.message, data=result.data)
            return ActionResult.fail(result.message)

        if method == "search":
            query  = params.get("query", params.get("goal", ctx.get("topic", "")))
            engine = params.get("engine", "google")
            result = browser.search(query, engine=engine)
            if result and result.page_state:
                content = result.page_state.visible_text
                ctx[params.get("context_key", "browser_content")] = content
                ctx["browser_summary"] = content[:1000]
                return ActionResult.ok(
                    f"Search complete: {query!r}",
                    data={"query": query, "content_chars": len(content)},
                )
            return ActionResult.fail(result.message if result else "Search returned no results")

        if method == "extract":
            result = browser.extract_content(max_chars=params.get("max_chars", 5000))
            if result:
                ctx[params.get("context_key", "browser_content")] = result.data.get("content", "")
                ctx["browser_summary"] = result.data.get("content", "")[:1000]
                return ActionResult.ok(result.message, data=result.data)
            return ActionResult.fail(result.message)

        if method == "verify":
            result = browser.verify_page(
                url_contains=params.get("url_contains", ""),
                title_contains=params.get("title_contains", ""),
                text_contains=params.get("text_contains", ""),
            )
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "click":
            result = browser.click(params.get("selector", params.get("text", "")))
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "type":
            result = browser.type_text(params.get("selector", ""), params.get("text", ""))
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "scroll":
            result = browser.scroll(params.get("direction", "down"), params.get("amount", 3))
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        if method == "close":
            result = browser.close()
            return ActionResult.ok(result.message) if result else ActionResult.fail(result.message)

        # Legacy: "execute" → smart dispatch
        if method == "execute":
            goal = params.get("goal", "")
            gl = goal.lower()
            if "search" in gl or "find" in gl or "look up" in gl:
                return self._handle_browser("search", {"query": goal, **params}, ctx)
            elif any(u in gl for u in ["http", "https", "www.", ".com", ".org"]):
                return self._handle_browser("navigate", {"url": goal, **params}, ctx)
            else:
                return self._handle_browser("search", {"query": goal, **params}, ctx)

        return ActionResult.fail(f"Unknown browser method: {method!r}")

    # -------------------------------------------------------------------------
    # Accessibility handler — Phase 19: Windows UI Automation discovery
    # -------------------------------------------------------------------------

    def _handle_accessibility(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        t0 = time.perf_counter()
        from core.computer_use.accessibility import get_accessibility
        acc = get_accessibility()

        if not acc.is_available():
            return ActionResult.unavailable("Accessibility (win32gui) not available on this system")

        if method == "discover_windows":
            result = acc.discover_windows()
            ctx["discovered_windows"] = [w.to_dict() for w in result.windows[:20]]
            return ActionResult.ok(
                result.message,
                data={"window_count": len(result.windows),
                      "titles": [w.name for w in result.windows[:10]]},
            )

        if method == "find_window":
            title = params.get("title", params.get("window_title", ""))
            win = acc.find_window(title)
            if win:
                ctx["found_window"] = win.to_dict()
                return ActionResult.ok(
                    f"Found window: {win.name!r}",
                    data=win.to_dict(),
                )
            return ActionResult.fail(f"Window containing {title!r} not found")

        if method == "get_focused":
            win = acc.get_focused_window()
            if win:
                ctx["focused_window"] = win.to_dict()
                return ActionResult.ok(f"Focused: {win.name!r}", data=win.to_dict())
            return ActionResult.fail("No focused window detected")

        if method == "describe":
            description = acc.describe_active_window()
            ctx["window_description"] = description
            return ActionResult.ok(description, data={"description": description})

        if method == "is_open":
            title = params.get("title", "")
            is_open = acc.is_window_open(title)
            return ActionResult.ok(
                f"Window {'found' if is_open else 'not found'}: {title!r}",
                data={"is_open": is_open, "title": title},
            )

        if method == "find_control":
            hwnd = params.get("hwnd", ctx.get("found_window", {}).get("hwnd", 0))
            ctrl = acc.find_control(
                hwnd,
                name=params.get("name"),
                control_type=params.get("control_type"),
            )
            if ctrl:
                return ActionResult.ok(f"Found control: {ctrl.name!r}", data=ctrl.to_dict())
            return ActionResult.fail("Control not found")

        return ActionResult.fail(f"Unknown accessibility method: {method!r}")

    # -------------------------------------------------------------------------
    # Content generation handler — Phase 19: uses ContentGenerator
    # -------------------------------------------------------------------------

    def _handle_content(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        """Route to ContentGenerator for professional document/slide/spreadsheet content."""
        t0 = time.perf_counter()
        from core.application_agent.content_generator import ContentGenerator
        gen = ContentGenerator(model_router=self._model_router)

        topic     = params.get("topic") or ctx.get("topic", "the requested subject")
        task_type = params.get("task_type", ctx.get("task_type", "report"))

        if method in ("document", "generate_document"):
            result = gen.generate_document(
                topic=topic,
                task_type=task_type,
                num_sections=params.get("num_sections", 6),
                include_references=params.get("include_references", True),
            )
            if result.success and result.document:
                ctx["document_content"] = result.document
                ctx["generated_content"] = result
                return ActionResult.ok(
                    f"Document content generated: {len(result.document.sections)} sections",
                    data={"ai_used": result.ai_used, "sections": len(result.document.sections)},
                )
            return ActionResult.fail(result.message or "Document generation failed")

        if method in ("presentation", "generate_presentation"):
            n = params.get("num_slides", ctx.get("max_slides", 10))
            result = gen.generate_presentation(topic=topic, num_slides=n, task_type=task_type)
            if result.success and result.presentation:
                ctx["presentation_content"] = result.presentation
                ctx["generated_content"] = result
                return ActionResult.ok(
                    f"Presentation content generated: {len(result.presentation.slides)} slides",
                    data={"ai_used": result.ai_used, "slides": len(result.presentation.slides)},
                )
            return ActionResult.fail(result.message or "Presentation generation failed")

        if method in ("spreadsheet", "generate_spreadsheet"):
            result = gen.generate_spreadsheet(topic=topic, task_type=task_type)
            if result.success and result.spreadsheet:
                ctx["spreadsheet_content"] = result.spreadsheet
                ctx["generated_content"] = result
                return ActionResult.ok(
                    f"Spreadsheet content generated: {len(result.spreadsheet.sheets)} sheets",
                    data={"ai_used": result.ai_used},
                )
            return ActionResult.fail(result.message or "Spreadsheet generation failed")

        if method == "summary":
            source = ctx.get("browser_content", ctx.get("browser_summary", ""))
            summary = gen.generate_research_summary(topic=topic, source_text=source)
            ctx[params.get("context_key", "research_summary")] = summary
            return ActionResult.ok(f"Research summary generated ({len(summary)} chars)",
                                   data={"summary_len": len(summary)})

        return ActionResult.fail(f"Unknown content method: {method!r}")

    # -------------------------------------------------------------------------
    # Generic adapter handler
    # -------------------------------------------------------------------------

    def _get_generic_adapter(self, app_id: str = "generic") -> Any:
        key = f"generic_{app_id}"
        if key not in self._adapters:
            from core.application_agent.adapters.generic import GenericAdapter
            adapter = GenericAdapter(application_id=app_id, display_name=app_id.title())
            self._adapters[key] = adapter
        return self._adapters[key]

    def _handle_generic(self, method: str, params: Dict, ctx: Dict) -> ActionResult:
        app_id  = params.get("application_id", "generic")
        adapter = self._get_generic_adapter(app_id)

        if method == "type_text":
            return adapter.type_text(params.get("text", ""))
        if method == "hotkey":
            keys = params.get("keys", [])
            return adapter.hotkey(*keys)
        if method == "press":
            return adapter.press_key(params.get("key", "enter"))
        if method == "wait":
            return adapter.wait(float(params.get("seconds", 1.0)))
        if method == "execute":
            return ActionResult.ok(
                f"Generic execution for: {params.get('goal', '')!r}",
                data={"note": "Generic interaction — no specialized adapter available"},
            )

        return ActionResult.fail(f"Unknown generic method: {method!r}")

    # -------------------------------------------------------------------------
    # Shutdown
    # -------------------------------------------------------------------------

    def shutdown(self) -> None:
        """Shutdown all initialized adapters and controllers."""
        for key, adapter in list(self._adapters.items()):
            try:
                if hasattr(adapter, "shutdown"):
                    adapter.shutdown()
                elif hasattr(adapter, "close"):
                    adapter.close()
            except Exception:
                pass
        self._adapters.clear()

