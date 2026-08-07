"""
core/knowledge/adapters/document.py
=====================================
LocalDocumentAdapter — reads local documents and converts them to EvidenceItems.

Phase 10B: flat text extraction (single EvidenceItem per file).
Phase 11:  DocumentIntelligenceEngine integration — N EvidenceItems per file
           (one per chunk / section).  Falls back to Phase 10B behaviour if DIE
           is disabled or fails.

Supported formats
-----------------
  .txt   — full text content
  .md    — full markdown
  .pdf   — text + metadata (Phase 11: extended extraction; no OCR)
  .json  — structured key-value pairs
  .yaml  — structured key-value pairs
  .yml   — same as .yaml
  .csv   — tabular data
  .html  — (Phase 11) DOM text + tables + images
  .htm   — same as .html
  .xml   — (Phase 11) element hierarchy

Security
--------
  * Only reads files inside configured document_search_paths.
  * Respects max_document_size_kb (default 500KB).
  * Respects max_documents_per_call (default 20).
  * No OCR. No semantic indexing. No LLM calls.
  * Sensitive metadata keys stripped via SENSITIVE_KEYS.

Design rules
------------
  * Never raises — returns [] on any error.
  * state=RAW on all produced items.
  * Stamps adapter_name, acquisition_time_ms, source_uri, content_hash, version
    in every item's metadata dict.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults          import KnowledgeSource, SENSITIVE_KEYS
from core.knowledge.package           import EvidenceItem, KnowledgeState
from core.knowledge.request           import KnowledgeRequest

__all__ = ["LocalDocumentAdapter"]

_log = logging.getLogger("orbit.knowledge.adapters.document")

# Phase 10B supported extensions (flat fallback)
_SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".json", ".yaml", ".yml", ".csv"}
# Phase 11 adds HTML and XML support via DIE
_SUPPORTED_EXTENSIONS_DIE = _SUPPORTED_EXTENSIONS | {".html", ".htm", ".xml"}

_DEFAULT_MAX_SIZE_KB  = 500
_DEFAULT_MAX_DOCS     = 20
_ADAPTER_VERSION      = "1.0"

# Lazy import of DIE to avoid circular imports and missing-package errors
_die_module_available: Optional[bool] = None


def _load_die(config: Dict[str, Any]):
    """Lazily load DocumentIntelligenceEngine. Returns None if unavailable."""
    global _die_module_available
    try:
        from core.document_intelligence.engine import DocumentIntelligenceEngine
        from core.document_intelligence.bridge import DocumentToEvidenceAdapter
        _die_module_available = True
        die_cfg = config.get("document_intelligence", {})
        engine  = DocumentIntelligenceEngine(config=die_cfg)
        bridge  = DocumentToEvidenceAdapter()
        return engine, bridge
    except Exception as exc:
        _log.debug("[DOC-ADAPTER] DIE not available: %s", exc)
        _die_module_available = False
        return None, None


class LocalDocumentAdapter(BaseAdapter):
    """
    Reads local documents from configured search paths and produces EvidenceItems.

    Config keys (from knowledge_acquisition section)
    -------------------------------------------------
    document_search_paths : list[str]   — directories to scan (empty = disabled)
    document_extensions   : list[str]   — extensions to include
    max_document_size_kb  : int         — maximum file size in kilobytes
    max_documents_per_call: int         — maximum files per acquire() call
    """

    source_name:        str  = KnowledgeSource.DOCUMENT.value
    priority:           int  = 30
    supports_parallel:  bool = True
    supports_recency:   bool = False
    supports_citations: bool = True
    version:            str  = _ADAPTER_VERSION

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        cfg = config or {}
        self._search_paths:  List[Path] = [
            Path(p) for p in cfg.get("document_search_paths", []) if p
        ]
        self._extensions:    set = set(
            cfg.get("document_extensions", list(_SUPPORTED_EXTENSIONS_DIE))
        ) & _SUPPORTED_EXTENSIONS_DIE
        self._max_size_kb:   int = int(cfg.get("max_document_size_kb", _DEFAULT_MAX_SIZE_KB))
        self._max_documents: int = int(cfg.get("max_documents_per_call", _DEFAULT_MAX_DOCS))

        # Disable if no search paths configured
        if not self._search_paths:
            self._enabled = False
            _log.debug("[DOC-ADAPTER] No document_search_paths — adapter disabled")

        # Phase 11: Document Intelligence Engine
        self._die, self._bridge = _load_die(cfg)
        self._die_enabled = (
            self._die is not None
            and self._die.enabled
            and bool(cfg.get("document_intelligence", {}).get("enabled", True))
        )
        _log.debug("[DOC-ADAPTER] DIE enabled=%s", self._die_enabled)

    # ── BaseAdapter contract ──────────────────────────────────────────────────

    def acquire(
        self,
        goal:    str,
        runtime: Any,
        request: Optional[KnowledgeRequest] = None,
    ) -> List[EvidenceItem]:
        if not self._enabled or not self._search_paths:
            return []

        self._log_acquire_start(goal)
        t0 = time.perf_counter()
        items: List[EvidenceItem] = []
        keywords = self._extract_keywords(goal, request)

        try:
            candidates = self._find_documents(keywords)
            for path in candidates[:self._max_documents]:
                try:
                    new_items = self._parse_document(path, goal, keywords)
                    items.extend(new_items)
                except Exception as exc:
                    _log.debug("[DOC-ADAPTER] parse failed for %s: %s", path, exc)
        except Exception as exc:
            self._log_error("acquire", exc)

        elapsed = (time.perf_counter() - t0) * 1000
        self._log_acquire_done(len(items), elapsed)
        return items

    def health_check(self) -> bool:
        if not self._enabled:
            return False
        return any(p.exists() and p.is_dir() for p in self._search_paths)

    def metadata(self) -> Dict[str, Any]:
        base = super().metadata()
        base.update({
            "search_paths":   [str(p) for p in self._search_paths],
            "extensions":     sorted(self._extensions),
            "max_size_kb":    self._max_size_kb,
            "max_documents":  self._max_documents,
        })
        return base

    # ── Internal: file discovery ──────────────────────────────────────────────

    def _find_documents(self, keywords: List[str]) -> List[Path]:
        """Scan search paths and return candidate files sorted by modification time."""
        candidates: List[Tuple[float, Path]] = []

        for search_path in self._search_paths:
            if not search_path.exists() or not search_path.is_dir():
                continue
            try:
                for fpath in search_path.rglob("*"):
                    if not fpath.is_file():
                        continue
                    if fpath.suffix.lower() not in self._extensions:
                        continue
                    try:
                        size_kb = fpath.stat().st_size / 1024
                        if size_kb > self._max_size_kb:
                            continue
                        mtime = fpath.stat().st_mtime
                        # Keyword match in filename (case-insensitive)
                        if keywords:
                            fname_lower = fpath.name.lower()
                            if not any(kw in fname_lower for kw in keywords):
                                continue
                        candidates.append((mtime, fpath))
                    except OSError:
                        continue
            except Exception as exc:
                _log.debug("[DOC-ADAPTER] scan failed for %s: %s", search_path, exc)

        # Sort by most recently modified first
        candidates.sort(key=lambda x: x[0], reverse=True)
        return [p for _, p in candidates]

    def _extract_keywords(
        self,
        goal:    str,
        request: Optional[KnowledgeRequest],
    ) -> List[str]:
        """Extract lowercase keywords from goal and sub-questions."""
        tokens = set()
        for word in goal.lower().split():
            clean = word.strip("?.!,;:")
            if len(clean) >= 4:
                tokens.add(clean)
        if request:
            for q in request.sub_questions:
                for word in q.lower().split():
                    clean = word.strip("?.!,;:")
                    if len(clean) >= 4:
                        tokens.add(clean)
        return list(tokens)

    # ── Internal: parsers ─────────────────────────────────────────────────────

    def _parse_document(
        self,
        path:     Path,
        goal:     str,
        keywords: List[str],
    ) -> List[EvidenceItem]:
        """
        Parse a single document file into EvidenceItems.

        Phase 11: attempt DocumentIntelligenceEngine first.
        Falls back to flat Phase 10B parsers on any error or if DIE disabled.
        """
        ext = path.suffix.lower()

        # ── Phase 11: DIE path ────────────────────────────────────────────────
        if self._die_enabled and self._die is not None and self._bridge is not None:
            try:
                doc   = self._die.process(path)
                items = self._bridge.convert(doc, path)
                if items:  # DIE succeeded
                    # Stamp the adapter identity expected by downstream tests/tools
                    for item in items:
                        item.metadata["adapter_name"] = "LocalDocumentAdapter"
                    return items
            except Exception as exc:
                _log.debug("[DOC-ADAPTER] DIE failed for %s: %s — falling back", path.name, exc)

        # ── Phase 10B: flat fallback ──────────────────────────────────────────
        now   = time.time()
        mtime = path.stat().st_mtime

        dispatch = {
            ".txt":  self._parse_text,
            ".md":   self._parse_text,
            ".pdf":  self._parse_pdf_meta,
            ".json": self._parse_json,
            ".yaml": self._parse_yaml,
            ".yml":  self._parse_yaml,
            ".csv":  self._parse_csv,
        }
        parser = dispatch.get(ext)
        if parser is None:
            return []

        content, citation = parser(path)
        if not content or not content.strip():
            return []

        content_hash = hashlib.sha256(content[:512].encode("utf-8", errors="ignore")).hexdigest()[:16]
        recency = _recency_from_mtime(mtime)

        return [EvidenceItem(
            id              = EvidenceItem.make_id(),
            source          = KnowledgeSource.DOCUMENT,
            title           = path.name,
            content         = content[:2000].strip(),
            citation        = citation or str(path),
            timestamp       = now,
            confidence      = 0.65,
            authority_score = 0.60,
            recency_score   = recency,
            state           = KnowledgeState.RAW,
            metadata        = {
                "adapter_name":       "LocalDocumentAdapter",
                "acquisition_time_ms": 0.0,
                "source_uri":         str(path),
                "content_hash":       content_hash,
                "version":            _ADAPTER_VERSION,
                "file_extension":     ext,
                "file_size_kb":       round(path.stat().st_size / 1024, 2),
            },
        )]

    def _parse_text(self, path: Path) -> Tuple[str, str]:
        text = path.read_text(encoding="utf-8", errors="replace")
        return text[:4000], f"file://{path}"

    def _parse_pdf_meta(self, path: Path) -> Tuple[str, str]:
        """Read PDF metadata without third-party libraries."""
        try:
            raw = path.read_bytes()
            # Verify PDF magic bytes
            if not raw.startswith(b"%PDF"):
                return "", ""
            # Extract title from metadata block (simple scan for /Title)
            text_portion = raw[:8192].decode("latin-1", errors="replace")
            title = path.stem
            for tag in ("/Title (", "/Title("):
                idx = text_portion.find(tag)
                if idx != -1:
                    start = idx + len(tag)
                    end   = text_portion.find(")", start)
                    if end > start:
                        title = text_portion[start:end].strip()
                        break
            size_kb = path.stat().st_size / 1024
            content = (
                f"PDF Document: {title}\n"
                f"File: {path.name}\n"
                f"Size: {size_kb:.1f} KB\n"
                f"(Phase 10B: metadata only — full text extraction in Phase 10C)"
            )
            return content, f"file://{path}"
        except Exception:
            return "", ""

    def _parse_json(self, path: Path) -> Tuple[str, str]:
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            lines = _flatten_dict(data, max_depth=2)
            return "\n".join(lines[:50]), f"file://{path}"
        except Exception:
            return "", ""

    def _parse_yaml(self, path: Path) -> Tuple[str, str]:
        try:
            import yaml  # optional dependency
            data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                lines = _flatten_dict(data, max_depth=2)
            else:
                lines = [str(data)[:200]]
            return "\n".join(lines[:50]), f"file://{path}"
        except ImportError:
            # Fall back to raw text if PyYAML not installed
            text = path.read_text(encoding="utf-8", errors="replace")
            return text[:2000], f"file://{path}"
        except Exception:
            return "", ""

    def _parse_csv(self, path: Path) -> Tuple[str, str]:
        try:
            lines = []
            with path.open(encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f)
                for i, row in enumerate(reader):
                    if i >= 10:
                        break
                    lines.append(", ".join(str(v) for v in row)[:200])
            return "\n".join(lines), f"file://{path}"
        except Exception:
            return "", ""


# ── Module helpers ────────────────────────────────────────────────────────────

def _recency_from_mtime(mtime: float) -> float:
    """Convert file modification time to a recency score [0.20, 0.70]."""
    age_days = (time.time() - mtime) / 86400
    if age_days < 1:
        return 0.70
    if age_days < 7:
        return 0.60
    if age_days < 30:
        return 0.50
    if age_days < 365:
        return 0.35
    return 0.20


def _flatten_dict(data: Any, max_depth: int = 2, prefix: str = "") -> List[str]:
    """Flatten a nested dict to key=value strings."""
    lines: List[str] = []
    if not isinstance(data, dict):
        return [str(data)[:200]]
    for key, value in data.items():
        # Skip sensitive keys
        if str(key).lower() in SENSITIVE_KEYS:
            continue
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict) and max_depth > 1:
            lines.extend(_flatten_dict(value, max_depth - 1, full_key))
        elif isinstance(value, (list, tuple)):
            lines.append(f"{full_key}: {', '.join(str(v) for v in value[:5])}"[:200])
        else:
            lines.append(f"{full_key}: {value}"[:200])
    return lines
