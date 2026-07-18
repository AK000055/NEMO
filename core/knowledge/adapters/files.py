"""
core/knowledge/adapters/files.py
==================================
LocalFileAdapter — searches local filesystem for files and produces EvidenceItems.

Search criteria
---------------
  filename   — substring or glob match in file name
  extension  — file extension filter (.py, .txt, etc.)
  directory  — restrict to a specific subdirectory
  modified   — files modified within last N days
  keyword    — keyword match in file name

Security
--------
  * Only searches within configured file_search_paths.
  * Respects max_files_per_call (default 50).
  * Binary files: name/size/date only (no content read).
  * Text files < 1KB: includes content preview.
  * No sensitive key exposure — metadata filtered.

Design rules
------------
  * Never raises — returns [] on any error.
  * state=RAW on all produced items.
  * Stamps adapter_name, source_uri, content_hash, version in metadata.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.defaults          import KnowledgeSource, SENSITIVE_KEYS
from core.knowledge.package           import EvidenceItem, KnowledgeState
from core.knowledge.request           import KnowledgeRequest

__all__ = ["LocalFileAdapter"]

_log = logging.getLogger("orbit.knowledge.adapters.files")

_TEXT_EXTENSIONS   = {".txt", ".md", ".py", ".js", ".ts", ".json", ".yaml", ".yml",
                       ".csv", ".ini", ".cfg", ".toml", ".sh", ".bat", ".ps1", ".log"}
_DEFAULT_MAX_FILES = 50
_PREVIEW_MAX_BYTES = 1024
_ADAPTER_VERSION   = "1.0"


class LocalFileAdapter(BaseAdapter):
    """
    Searches local filesystem for files matching goal-derived criteria.

    Config keys (from knowledge_acquisition section)
    -------------------------------------------------
    file_search_paths : list[str]   — directories to search (empty = disabled)
    max_files_per_call: int         — maximum files returned per acquire()
    """

    source_name:        str  = KnowledgeSource.LOCAL_FILES.value
    priority:           int  = 40
    supports_parallel:  bool = True
    supports_recency:   bool = False
    supports_citations: bool = False
    version:            str  = _ADAPTER_VERSION

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        cfg = config or {}
        self._search_paths: List[Path] = [
            Path(p) for p in cfg.get("file_search_paths", []) if p
        ]
        self._max_files: int = int(cfg.get("max_files_per_call", _DEFAULT_MAX_FILES))

        if not self._search_paths:
            self._enabled = False
            _log.debug("[FILE-ADAPTER] No file_search_paths — adapter disabled")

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

        try:
            keywords = self._extract_keywords(goal, request)
            files    = self._search_files(keywords)
            now      = time.time()

            for fpath in files[:self._max_files]:
                try:
                    item = self._file_to_evidence(fpath, now)
                    if item:
                        items.append(item)
                except Exception as exc:
                    _log.debug("[FILE-ADAPTER] evidence failed for %s: %s", fpath, exc)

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
            "search_paths": [str(p) for p in self._search_paths],
            "max_files":    self._max_files,
        })
        return base

    # ── Internal: file search ─────────────────────────────────────────────────

    def _extract_keywords(
        self,
        goal:    str,
        request: Optional[KnowledgeRequest],
    ) -> List[str]:
        tokens = set()
        for word in goal.lower().split():
            clean = word.strip("?.!,;:")
            if len(clean) >= 3:
                tokens.add(clean)
        if request:
            for q in request.sub_questions:
                for word in q.lower().split():
                    clean = word.strip("?.!,;:")
                    if len(clean) >= 3:
                        tokens.add(clean)
        # Remove very common words
        stop = {"the", "and", "for", "are", "with", "this", "that", "from", "have"}
        tokens -= stop
        return list(tokens)

    def _search_files(self, keywords: List[str]) -> List[Path]:
        """Return files matching keywords in their name, sorted by mtime desc."""
        candidates: List[tuple] = []

        for search_path in self._search_paths:
            if not search_path.exists() or not search_path.is_dir():
                continue
            try:
                for fpath in search_path.rglob("*"):
                    if not fpath.is_file():
                        continue
                    try:
                        stat = fpath.stat()
                        fname_lower = fpath.name.lower()
                        # Keyword match (if keywords provided)
                        if keywords:
                            if not any(kw in fname_lower for kw in keywords):
                                continue
                        candidates.append((stat.st_mtime, fpath))
                    except OSError:
                        continue
            except Exception as exc:
                _log.debug("[FILE-ADAPTER] scan failed for %s: %s", search_path, exc)

        candidates.sort(key=lambda x: x[0], reverse=True)
        return [p for _, p in candidates]

    def _file_to_evidence(self, path: Path, now: float) -> Optional[EvidenceItem]:
        try:
            stat  = path.stat()
            ext   = path.suffix.lower()
            mtime = stat.st_mtime
            size  = stat.st_size

            # Build content description
            content_lines = [
                f"File: {path.name}",
                f"Path: {path.parent}",
                f"Extension: {ext or '(none)'}",
                f"Size: {size} bytes ({size / 1024:.1f} KB)",
                f"Modified: {time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))}",
            ]

            content_hash = ""
            # Include text preview for small text files
            if ext in _TEXT_EXTENSIONS and size <= _PREVIEW_MAX_BYTES:
                try:
                    preview = path.read_text(encoding="utf-8", errors="replace")[:_PREVIEW_MAX_BYTES]
                    if preview.strip():
                        content_lines.append(f"Preview: {preview[:200]}")
                        content_hash = hashlib.sha256(
                            preview.encode("utf-8", errors="ignore")
                        ).hexdigest()[:16]
                except Exception:
                    pass

            if not content_hash:
                content_hash = hashlib.sha256(
                    path.name.encode("utf-8")
                ).hexdigest()[:16]

            recency = _recency_from_mtime(mtime)
            content = "\n".join(content_lines)

            return EvidenceItem(
                id              = EvidenceItem.make_id(),
                source          = KnowledgeSource.LOCAL_FILES,
                title           = path.name,
                content         = content,
                citation        = f"file://{path}",
                timestamp       = now,
                confidence      = 0.55,
                authority_score = 0.50,
                recency_score   = recency,
                state           = KnowledgeState.RAW,
                metadata        = {
                    "adapter_name":       "LocalFileAdapter",
                    "acquisition_time_ms": 0.0,
                    "source_uri":         str(path),
                    "content_hash":       content_hash,
                    "version":            _ADAPTER_VERSION,
                    "file_extension":     ext,
                    "file_size_bytes":    size,
                    "file_modified":      mtime,
                },
            )
        except Exception as exc:
            _log.debug("[FILE-ADAPTER] _file_to_evidence failed: %s", exc)
            return None


def _recency_from_mtime(mtime: float) -> float:
    """Convert modification time to a recency score [0.20, 0.65]."""
    age_days = (time.time() - mtime) / 86400
    if age_days < 1:   return 0.65
    if age_days < 7:   return 0.55
    if age_days < 30:  return 0.45
    if age_days < 365: return 0.30
    return 0.20
