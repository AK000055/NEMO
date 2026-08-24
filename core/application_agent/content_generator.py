"""
core/application_agent/content_generator.py
=============================================
NEMO Phase 19 -- Professional Content Generator

Generates high-quality document/presentation/spreadsheet content
by routing through ModelRouter (capability-based, no hardcoded IDs).

When no AI model is configured or available, falls back to structured
placeholder content that still produces a valid, readable output.

Content types supported:
  - case_study       → titled report with executive summary, sections, conclusion
  - report           → professional report with sections
  - presentation     → slide-by-slide outline with bullets
  - letter           → formal letter structure
  - email            → email structure
  - spreadsheet      → column headers + sample data rows
  - summary          → condensed overview
  - essay            → structured essay
  - code             → documented code snippet

SECURITY: No provider/model IDs hardcoded.
ModelRouter is the sole model-selection authority.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.application_agent.content_generator")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class DocumentContent:
    """Structured content for a Word document."""
    title: str
    sections: List[Dict[str, Any]] = field(default_factory=list)
    executive_summary: str = ""
    conclusion: str = ""
    references: List[str] = field(default_factory=list)
    task_type: str = "report"
    topic: str = ""

    # Each section: {"heading": str, "level": int, "body": str, "bullets": List[str]}


@dataclass
class PresentationContent:
    """Structured content for a PowerPoint presentation."""
    title: str
    subtitle: str = ""
    slides: List[Dict[str, Any]] = field(default_factory=list)
    topic: str = ""
    # Each slide: {"title": str, "bullets": List[str], "notes": str, "layout": str}


@dataclass
class SpreadsheetContent:
    """Structured content for an Excel workbook."""
    title: str
    sheets: List[Dict[str, Any]] = field(default_factory=list)
    topic: str = ""
    # Each sheet: {"name": str, "headers": List[str], "rows": List[List], "chart_type": str}


@dataclass
class GeneratedContent:
    """Union result of content generation."""
    success: bool
    content_type: str = ""
    document: Optional[DocumentContent] = None
    presentation: Optional[PresentationContent] = None
    spreadsheet: Optional[SpreadsheetContent] = None
    raw_text: str = ""
    ai_used: bool = False
    latency_s: float = 0.0
    message: str = ""

    @classmethod
    def ok(cls, content_type: str, **kwargs) -> "GeneratedContent":
        return cls(success=True, content_type=content_type, **kwargs)

    @classmethod
    def fail(cls, message: str) -> "GeneratedContent":
        return cls(success=False, message=message)


# ---------------------------------------------------------------------------
# Content templates (fallback when no AI)
# ---------------------------------------------------------------------------

_DOC_SECTION_TEMPLATES: Dict[str, List[str]] = {
    "case_study": [
        "Executive Summary",
        "Background and Context",
        "Problem Statement",
        "Methodology",
        "Key Findings",
        "Analysis",
        "Recommendations",
        "Conclusion",
        "References",
    ],
    "report": [
        "Executive Summary",
        "Introduction",
        "Current State",
        "Analysis",
        "Findings",
        "Recommendations",
        "Conclusion",
    ],
    "letter": ["Opening", "Body", "Closing"],
    "essay": ["Introduction", "Main Argument", "Supporting Evidence", "Counter-Arguments", "Conclusion"],
    "research": ["Abstract", "Introduction", "Literature Review", "Methodology", "Results", "Discussion", "Conclusion"],
}

_SLIDE_TEMPLATES: Dict[str, List[str]] = {
    "presentation": [
        "Introduction",
        "Background",
        "Key Concepts",
        "Current Landscape",
        "Challenges",
        "Opportunities",
        "Case Studies",
        "Best Practices",
        "Future Outlook",
        "Conclusion & Next Steps",
    ],
}

_SPREADSHEET_TEMPLATES: Dict[str, Dict[str, List]] = {
    "sales": {
        "headers": ["Product", "Region", "Q1", "Q2", "Q3", "Q4", "Total", "Growth %"],
        "sample_rows": [
            ["Product A", "North", 12000, 13500, 14200, 15800, "=SUM(C2:F2)", "=(F2-C2)/C2*100"],
            ["Product B", "South", 8500,  9200,  9800,  11000, "=SUM(C3:F3)", "=(F3-C3)/C3*100"],
            ["Product C", "East",  15000, 16200, 17100, 18500, "=SUM(C4:F4)", "=(F4-C4)/C4*100"],
        ],
    },
    "default": {
        "headers": ["Item", "Category", "Value", "Date", "Notes"],
        "sample_rows": [
            ["Item 1", "Category A", 100, "2024-01-01", ""],
            ["Item 2", "Category B", 200, "2024-01-02", ""],
        ],
    },
}


# ---------------------------------------------------------------------------
# ContentGenerator
# ---------------------------------------------------------------------------

class ContentGenerator:
    """
    Generates document/presentation/spreadsheet content.

    Routes to ModelRouter when available; gracefully falls back
    to structured placeholder content.
    """

    def __init__(self, model_router: Optional[Any] = None) -> None:
        self._router = model_router

    def set_router(self, router: Any) -> None:
        self._router = router

    # ------------------------------------------------------------------
    # Main generation methods
    # ------------------------------------------------------------------

    def generate_document(
        self,
        topic: str,
        task_type: str = "report",
        num_sections: int = 6,
        include_references: bool = True,
    ) -> GeneratedContent:
        """Generate structured document content for Word."""
        t0 = time.perf_counter()
        sections_template = _DOC_SECTION_TEMPLATES.get(
            task_type, _DOC_SECTION_TEMPLATES["report"]
        )[:num_sections]

        if self._router:
            try:
                return self._ai_generate_document(
                    topic, task_type, sections_template, include_references, t0
                )
            except Exception as exc:
                log.warning("AI content generation failed, using placeholder: %s", exc)

        # Fallback: structured placeholder
        return self._placeholder_document(topic, task_type, sections_template, t0)

    def generate_presentation(
        self,
        topic: str,
        num_slides: int = 10,
        task_type: str = "presentation",
    ) -> GeneratedContent:
        """Generate slide content for PowerPoint."""
        t0 = time.perf_counter()
        slide_titles = _SLIDE_TEMPLATES.get("presentation", [])[:num_slides]
        # Fill to desired count
        while len(slide_titles) < num_slides:
            slide_titles.append(f"Point {len(slide_titles) + 1}")

        if self._router:
            try:
                return self._ai_generate_presentation(topic, num_slides, slide_titles, t0)
            except Exception as exc:
                log.warning("AI presentation generation failed: %s", exc)

        return self._placeholder_presentation(topic, num_slides, slide_titles, t0)

    def generate_spreadsheet(
        self,
        topic: str,
        task_type: str = "default",
    ) -> GeneratedContent:
        """Generate spreadsheet structure for Excel."""
        t0 = time.perf_counter()
        template_key = "sales" if any(k in topic.lower() for k in ["sale", "revenue", "financial", "budget"]) else "default"
        template = _SPREADSHEET_TEMPLATES[template_key]

        if self._router:
            try:
                return self._ai_generate_spreadsheet(topic, template, t0)
            except Exception as exc:
                log.warning("AI spreadsheet generation failed: %s", exc)

        return self._placeholder_spreadsheet(topic, template, t0)

    def generate_research_summary(self, topic: str, source_text: str = "") -> str:
        """Generate a research summary given a topic and optional source text."""
        if self._router and source_text:
            try:
                from core.model_routing.router import ModelRoutingRequest
                from core.models.descriptor import ModelCapability
                prompt = (
                    f"Summarize the following information about '{topic}' in 3-5 clear paragraphs "
                    f"suitable for a professional document:\n\n{source_text[:3000]}"
                )
                req = ModelRoutingRequest(
                    prompt=prompt,
                    required_capabilities=frozenset({ModelCapability.SUMMARIZATION}),
                    metadata={"task_type": "summary", "topic": topic},
                )
                resp = self._router.route(req)
                return str(resp) or _placeholder_summary(topic)
            except Exception:
                pass
        return _placeholder_summary(topic)

    # ------------------------------------------------------------------
    # AI generation helpers
    # ------------------------------------------------------------------

    def _ai_generate_document(
        self, topic: str, task_type: str,
        sections: List[str], refs: bool, t0: float,
    ) -> GeneratedContent:
        from core.model_routing.router import ModelRoutingRequest
        from core.models.descriptor import ModelCapability

        # Generate each section individually (better quality than one giant prompt)
        doc_sections = []
        for section_title in sections:
            if section_title.lower() in ("references", "bibliography"):
                continue
            prompt = (
                f"Write a professional '{section_title}' section for a {task_type} about '{topic}'. "
                f"Write 2-4 concise paragraphs. Be specific, informative, and professional. "
                f"Do not include the section title in your response."
            )
            req = ModelRoutingRequest(
                prompt=prompt,
                required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
                metadata={"task_type": task_type, "topic": topic, "section": section_title},
            )
            resp = self._router.route(req)
            body = str(resp).strip() if resp else _placeholder_section(section_title, topic)
            doc_sections.append({
                "heading": section_title,
                "level": 1,
                "body": body,
                "bullets": [],
            })

        doc = DocumentContent(
            title=f"{_title_case(task_type)}: {topic.title()}",
            sections=doc_sections,
            executive_summary=doc_sections[0]["body"] if doc_sections else "",
            conclusion=doc_sections[-1]["body"] if doc_sections else "",
            references=["AI-generated content", f"Research on {topic}"] if refs else [],
            task_type=task_type,
            topic=topic,
        )
        return GeneratedContent.ok(
            "document", document=doc,
            ai_used=True, latency_s=time.perf_counter() - t0,
        )

    def _ai_generate_presentation(
        self, topic: str, num_slides: int,
        slide_titles: List[str], t0: float,
    ) -> GeneratedContent:
        from core.model_routing.router import ModelRoutingRequest
        from core.models.descriptor import ModelCapability

        slides = []
        # Title slide
        slides.append({
            "title": topic.title(),
            "subtitle": "Presented by NEMO",
            "layout": "title",
            "bullets": [],
            "notes": "",
        })

        for title in slide_titles[: num_slides - 1]:
            prompt = (
                f"Create 4-5 concise bullet points for a slide titled '{title}' "
                f"in a presentation about '{topic}'. Each bullet should be one clear sentence. "
                f"Return only the bullet points, one per line, starting with '•'."
            )
            req = ModelRoutingRequest(
                prompt=prompt,
                required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
                metadata={"task_type": "presentation", "topic": topic, "slide": title},
            )
            resp = self._router.route(req)
            raw = str(resp).strip() if resp else ""
            bullets = _parse_bullets(raw) or _default_bullets(title, topic)
            slides.append({
                "title": title,
                "bullets": bullets,
                "layout": "content",
                "notes": "",
            })

        pres = PresentationContent(
            title=topic.title(),
            subtitle="An Analysis",
            slides=slides,
            topic=topic,
        )
        return GeneratedContent.ok(
            "presentation", presentation=pres,
            ai_used=True, latency_s=time.perf_counter() - t0,
        )

    def _ai_generate_spreadsheet(
        self, topic: str, template: Dict, t0: float,
    ) -> GeneratedContent:
        from core.model_routing.router import ModelRoutingRequest
        from core.models.descriptor import ModelCapability

        prompt = (
            f"Create a useful spreadsheet structure for '{topic}'. "
            f"Return a JSON list of column headers. Example: [\"Name\", \"Value\", \"Date\"]"
        )
        req = ModelRoutingRequest(
            prompt=prompt,
            required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
            metadata={"task_type": "spreadsheet", "topic": topic},
        )
        try:
            resp = self._router.route(req)
            raw = str(resp).strip()
            headers = _parse_json_list(raw) or template["headers"]
        except Exception:
            headers = template["headers"]

        sheet = SpreadsheetContent(
            title=f"{topic.title()} Data",
            sheets=[{
                "name": "Data",
                "headers": headers,
                "rows": template["sample_rows"],
                "chart_type": "bar",
            }, {
                "name": "Summary",
                "headers": ["Metric", "Value"],
                "rows": [["Total Items", len(template["sample_rows"])], ["Generated by", "NEMO AI"]],
                "chart_type": "",
            }],
            topic=topic,
        )
        return GeneratedContent.ok(
            "spreadsheet", spreadsheet=sheet,
            ai_used=True, latency_s=time.perf_counter() - t0,
        )

    # ------------------------------------------------------------------
    # Placeholder fallbacks
    # ------------------------------------------------------------------

    def _placeholder_document(
        self, topic: str, task_type: str,
        sections: List[str], t0: float,
    ) -> GeneratedContent:
        doc_sections = [
            {
                "heading": s,
                "level": 1,
                "body": _placeholder_section(s, topic),
                "bullets": [],
            }
            for s in sections
        ]
        doc = DocumentContent(
            title=f"{_title_case(task_type)}: {topic.title()}",
            sections=doc_sections,
            executive_summary=doc_sections[0]["body"] if doc_sections else "",
            conclusion=doc_sections[-1]["body"] if doc_sections else "",
            references=[f"Source material on {topic}"],
            task_type=task_type,
            topic=topic,
        )
        return GeneratedContent.ok(
            "document", document=doc,
            ai_used=False, latency_s=time.perf_counter() - t0,
        )

    def _placeholder_presentation(
        self, topic: str, num_slides: int,
        slide_titles: List[str], t0: float,
    ) -> GeneratedContent:
        slides = [{
            "title": topic.title(),
            "subtitle": "Prepared by NEMO",
            "layout": "title",
            "bullets": [],
            "notes": "",
        }]
        for t in slide_titles[:num_slides - 1]:
            slides.append({
                "title": t,
                "bullets": _default_bullets(t, topic),
                "layout": "content",
                "notes": f"Speaker notes for: {t}",
            })
        pres = PresentationContent(
            title=topic.title(), subtitle="An Overview",
            slides=slides, topic=topic,
        )
        return GeneratedContent.ok(
            "presentation", presentation=pres,
            ai_used=False, latency_s=time.perf_counter() - t0,
        )

    def _placeholder_spreadsheet(
        self, topic: str, template: Dict, t0: float,
    ) -> GeneratedContent:
        sheet = SpreadsheetContent(
            title=f"{topic.title()} Data",
            sheets=[{
                "name": "Data",
                "headers": template["headers"],
                "rows": template["sample_rows"],
                "chart_type": "bar",
            }],
            topic=topic,
        )
        return GeneratedContent.ok(
            "spreadsheet", spreadsheet=sheet,
            ai_used=False, latency_s=time.perf_counter() - t0,
        )


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

def _placeholder_section(section: str, topic: str) -> str:
    return (
        f"This section covers {section.lower()} related to {topic}. "
        f"[Content will be generated with AI when a model is configured. "
        f"Configure a provider in NEMO settings to generate professional content.]"
    )


def _placeholder_summary(topic: str) -> str:
    return (
        f"{topic.title()} is an important subject in today's rapidly evolving landscape. "
        f"This summary provides an overview of key aspects, including current trends, "
        f"challenges, and opportunities. Configure an AI provider in NEMO settings "
        f"for AI-generated summaries."
    )


def _default_bullets(slide_title: str, topic: str) -> List[str]:
    return [
        f"Key aspect of {topic.lower()} related to {slide_title.lower()}",
        f"Important consideration for {slide_title.lower()}",
        f"Current trends in {slide_title.lower()}",
        f"Strategic implications for {topic.lower()}",
    ]


def _title_case(s: str) -> str:
    return s.replace("_", " ").title()


def _parse_bullets(text: str) -> List[str]:
    """Extract bullet points from AI-generated text."""
    lines = [
        re.sub(r"^[•\-\*\d\.]\s*", "", line).strip()
        for line in text.split("\n")
        if line.strip() and not line.strip().startswith("#")
    ]
    return [l for l in lines if l][:6]


def _parse_json_list(text: str) -> Optional[List[str]]:
    """Parse a JSON list from AI response."""
    import json
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if m:
        try:
            result = json.loads(m.group(0))
            if isinstance(result, list):
                return [str(x) for x in result]
        except Exception:
            pass
    return None
