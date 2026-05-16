"""
ORBIT — core/routine_engine.py
================================
Proactive intelligence and routine engine.

Responsibilities
----------------
1. **Action logging**   — records every executed command + workflow steps.
2. **Pattern detection** — frequent apps, repeated workflows, time-based patterns.
3. **Proactive suggestions** — text-only hints. NEVER auto-executes anything.
4. **Routine management** — create, run, list, delete named workflow sequences.
5. **Recording mode** — capture live commands into a named routine.

Persistence: ``data/routines.json``

Safety contract
---------------
* ``suggest_routines()`` returns ONLY strings — no execution side-effects.
* ``run_routine()`` refuses any step whose action is in ``_FORBIDDEN_ACTIONS``.
* Recording mode collects steps passively — never triggers execution.

Data schema (routines.json)::

    {
      "version": 1,
      "routines": {
        "<name>": {
          "name":        str,
          "description": str,
          "created_at":  ISO str,
          "steps":       [workflow step dicts],
          "run_count":   int,
          "last_run":    ISO str | null
        }
      },
      "action_log": [
        {
          "ts":      ISO str,
          "hour":    int,   # 0-23
          "dow":     int,   # 0=Mon … 6=Sun
          "command": str,
          "steps":   [step dicts]
        }
      ]
    }
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

log = logging.getLogger("orbit.routine")

# ── Paths ─────────────────────────────────────────────────────────────────────
_ROUTINES_FILE  = Path(__file__).resolve().parent.parent / "data" / "routines.json"
_SCHEMA_VERSION = 1
_MAX_LOG        = 1000   # cap action_log to avoid unbounded file growth

# ── Safety — forbidden in any auto-run routine ────────────────────────────────
_FORBIDDEN_ACTIONS = frozenset({
    "shutdown", "restart", "sleep", "hibernate",
    "delete_file", "delete_folder", "remove", "format",
    "kill_process", "end_task",
})


# ── Named tuples ──────────────────────────────────────────────────────────────

class PatternInfo(NamedTuple):
    """A detected behavioral pattern."""
    type:        str   # "frequent_app" | "frequent_site" | "time_pattern" | "workflow_pattern"
    description: str   # human-readable
    data:        dict  # structured backing data


class RoutineInfo(NamedTuple):
    """Lightweight metadata about a saved routine."""
    name:        str
    description: str
    step_count:  int
    run_count:   int
    created_at:  str
    last_run:    Optional[str]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _normalise_name(name: str) -> str:
    """'Morning Routine' → 'morning_routine'"""
    return re.sub(r"[\s\-]+", "_", name.strip().lower())


def _hour_to_period(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


def _strip_domain(url: str) -> str:
    """'https://www.github.com/trending' → 'github.com'"""
    return re.sub(r"^https?://(www\.)?", "", url).split("/")[0].split("?")[0]


def _empty_store() -> Dict[str, Any]:
    return {"version": _SCHEMA_VERSION, "routines": {}, "action_log": []}


# ══════════════════════════════════════════════════════════════════════════════
# RoutineEngine
# ══════════════════════════════════════════════════════════════════════════════

class RoutineEngine:
    """
    Proactive intelligence and reusable routine engine for ORBIT.

    Typical integration::

        # In ORBITRuntime.__init__
        self.routine = RoutineEngine(verbose=debug)

        # In ORBITRuntime.run() — after every successful execution
        self.routine.record_action(command, executable_steps, result)

        # CLI: create routine morning
        self.routine.start_recording("morning")
        # ... user runs several commands ...
        self.routine.stop_recording()

        # CLI: run morning routine
        self.routine.run_routine("morning_routine", self.engine)

        # Proactive hint (text only)
        hints = self.routine.suggest_routines()
    """

    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self._data   = _empty_store()
        self._load()

        # Recording mode (in-memory only — reset on restart)
        self._recording_name:  Optional[str]        = None
        self._recording_steps: List[Dict[str, Any]] = []

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not _ROUTINES_FILE.exists():
            self._log("[ROUTINE] No data file — starting fresh.")
            return
        try:
            raw  = _ROUTINES_FILE.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                self._data = data
                r = len(data.get("routines", {}))
                l = len(data.get("action_log", []))
                self._log(f"[ROUTINE] Loaded {r} routine(s), {l} log entries.")
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("routines.json could not be loaded: %s", exc)
            self._data = _empty_store()

    def _save(self) -> None:
        try:
            _ROUTINES_FILE.parent.mkdir(parents=True, exist_ok=True)
            _ROUTINES_FILE.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as exc:
            log.error("Could not save routines.json: %s", exc)

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    # ── Behavioral Logging ────────────────────────────────────────────────────

    def record_action(
        self,
        command:  str,
        workflow: List[Dict[str, Any]],
        result:   Dict[str, Any],
    ) -> None:
        """
        Record a completed command + its workflow steps to the action log.

        Called by ORBITRuntime after every successful execution.  Also feeds
        the active recording buffer when recording mode is on.

        Args:
            command:  The raw user command string.
            workflow: Executed workflow step dicts (from TaskAutomationEngine).
            result:   The result dict from TaskAutomationEngine.run().
        """
        if result.get("status") not in ("success", "partial"):
            return
        if not command or not workflow:
            return

        now = datetime.now()

        # Keep only schema-relevant fields (drop runtime noise)
        clean_steps = [
            {
                "module": s.get("module", ""),
                "action": s.get("action", ""),
                "params": dict(s.get("params") or {}),
                "label":  s.get("label", ""),
            }
            for s in workflow
            if s.get("module") and s.get("action")
        ]
        if not clean_steps:
            return

        entry: Dict[str, Any] = {
            "ts":      now.isoformat(timespec="seconds"),
            "hour":    now.hour,
            "dow":     now.weekday(),   # 0 = Monday … 6 = Sunday
            "command": command.strip(),
            "steps":   clean_steps,
        }

        log_list = self._data.setdefault("action_log", [])
        log_list.append(entry)
        if len(log_list) > _MAX_LOG:
            self._data["action_log"] = log_list[-_MAX_LOG:]

        # Feed recording buffer
        if self._recording_name is not None:
            self._recording_steps.extend(clean_steps)
            self._log(
                f"[ROUTINE] Recording '{self._recording_name}': "
                f"+{len(clean_steps)} step(s) from '{command}'"
            )

        self._save()
        self._log(f"[ROUTINE] Logged: '{command}' ({len(clean_steps)} step(s))")

    def get_action_log(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Return the most recent *limit* action log entries (newest first)."""
        log_list = self._data.get("action_log", [])
        return list(reversed(log_list[-limit:]))

    # ── Pattern Detection ─────────────────────────────────────────────────────

    def detect_patterns(self) -> List[PatternInfo]:
        """
        Analyze the action log and return detected behavioral patterns.

        Pattern types:
          - ``frequent_app``     — desktop app opened ≥ 3 times.
          - ``frequent_site``    — website visited ≥ 3 times.
          - ``time_pattern``     — app/site used consistently at a certain time-of-day.
          - ``workflow_pattern`` — command sequence repeated ≥ 2 times.

        Returns:
            List of :class:`PatternInfo` namedtuples (may be empty).
        """
        log_list = self._data.get("action_log", [])
        if not log_list:
            return []

        patterns: List[PatternInfo] = []

        # ── 1. Frequent apps ──────────────────────────────────────────────────
        app_counts: Counter = Counter()
        for entry in log_list:
            for step in entry.get("steps", []):
                if step.get("action") == "open_application":
                    app = step.get("params", {}).get("app_name", "").strip()
                    if app:
                        app_counts[app] += 1

        for app, count in app_counts.most_common(10):
            if count >= 3:
                patterns.append(PatternInfo(
                    type="frequent_app",
                    description=f"'{app}' opened {count} time(s)",
                    data={"app": app, "count": count},
                ))

        # ── 2. Frequent websites ──────────────────────────────────────────────
        site_counts: Counter = Counter()
        for entry in log_list:
            for step in entry.get("steps", []):
                if step.get("action") in ("open_website", "navigate"):
                    url = step.get("params", {}).get("url", "").strip()
                    if url:
                        site_counts[_strip_domain(url)] += 1

        for site, count in site_counts.most_common(10):
            if count >= 3:
                patterns.append(PatternInfo(
                    type="frequent_site",
                    description=f"'{site}' visited {count} time(s)",
                    data={"site": site, "count": count},
                ))

        # ── 3. Time-based patterns ────────────────────────────────────────────
        time_counts: Dict[Tuple, int] = defaultdict(int)
        for entry in log_list:
            period  = _hour_to_period(entry.get("hour", -1))
            daytype = "weekday" if entry.get("dow", 0) < 5 else "weekend"
            for step in entry.get("steps", []):
                action = step.get("action", "")
                if action == "open_application":
                    subject = step.get("params", {}).get("app_name", "").strip()
                elif action in ("open_website", "navigate"):
                    subject = _strip_domain(step.get("params", {}).get("url", ""))
                else:
                    continue
                if subject:
                    time_counts[(subject, period, daytype)] += 1

        for (subject, period, daytype), count in sorted(
            time_counts.items(), key=lambda x: -x[1]
        ):
            if count >= 3:
                patterns.append(PatternInfo(
                    type="time_pattern",
                    description=f"'{subject}' used {count}× during {period} on {daytype}s",
                    data={"subject": subject, "period": period, "daytype": daytype, "count": count},
                ))

        # ── 4. Repeated command sequences ─────────────────────────────────────
        commands = [e.get("command", "") for e in log_list if e.get("command")]
        seen_seqs: set = set()
        for window in (2, 3, 4):
            seq_counts: Counter = Counter()
            for i in range(len(commands) - window + 1):
                seq = tuple(commands[i : i + window])
                seq_counts[seq] += 1
            for seq, count in seq_counts.most_common(3):
                if count >= 2 and seq not in seen_seqs:
                    seen_seqs.add(seq)
                    patterns.append(PatternInfo(
                        type="workflow_pattern",
                        description=f"Repeated: {' → '.join(seq[:3])} ({count}×)",
                        data={"commands": list(seq), "count": count},
                    ))

        return patterns

    # ── Proactive Suggestions ─────────────────────────────────────────────────

    def suggest_routines(self) -> List[str]:
        """
        Return a list of human-readable suggestion strings based on detected
        behavioral patterns and the current time.

        **Safety**: This method ONLY returns strings.  It never calls any
        execution method and never triggers any side-effects.

        Returns:
            List of up to 5 suggestion strings (may be empty).
        """
        suggestions: List[str] = []
        now     = datetime.now()
        period  = _hour_to_period(now.hour)
        daytype = "weekday" if now.weekday() < 5 else "weekend"

        # ── Time-based suggestions from patterns ──────────────────────────────
        for p in self.detect_patterns():
            if p.type == "time_pattern":
                d = p.data
                if d.get("period") == period and d.get("daytype") == daytype:
                    suggestions.append(
                        f"You usually open '{d['subject']}' during {period}s. Open it?"
                    )

        # ── Resume last browsing session ──────────────────────────────────────
        log_list = self._data.get("action_log", [])
        last_sites: List[str] = []
        for entry in reversed(log_list[-20:]):
            for step in entry.get("steps", []):
                if step.get("action") in ("open_website", "navigate"):
                    url = step.get("params", {}).get("url", "")
                    domain = _strip_domain(url)
                    if domain and domain not in last_sites:
                        last_sites.append(domain)
            if len(last_sites) >= 3:
                break
        if len(last_sites) >= 2:
            preview = ", ".join(last_sites[:2])
            suggestions.append(f"Resume previous browsing session? ({preview}…)")

        # ── Suggest saving repeated command sequences as a routine ────────────
        for p in self.detect_patterns():
            if p.type == "workflow_pattern" and p.data.get("count", 0) >= 3:
                cmds = p.data.get("commands", [])
                if cmds:
                    preview = " → ".join(cmds[:3])
                    suggestions.append(
                        f"You often run: {preview}. Save as a routine?"
                    )

        # ── Suggest running an existing routine at its usual time ─────────────
        for info in self.list_routines():
            # If it has been run before, remind at the same time of day
            if info.run_count >= 2 and info.last_run:
                try:
                    last_dt = datetime.fromisoformat(info.last_run)
                    if _hour_to_period(last_dt.hour) == period:
                        suggestions.append(
                            f"Run your '{info.name}' routine? "
                            f"(used {info.run_count}× — last: {last_dt.strftime('%b %d')})"
                        )
                except ValueError:
                    pass

        return suggestions[:5]   # cap at 5 suggestions

    # ── Routine Management ────────────────────────────────────────────────────

    def create_routine(
        self,
        name:        str,
        steps:       List[Dict[str, Any]],
        description: str = "",
    ) -> Tuple[bool, str]:
        """
        Save a named routine from an explicit list of workflow step dicts.

        Args:
            name:        Human-friendly routine name (will be normalised).
            steps:       List of workflow step dicts (module/action/params).
            description: Optional description shown in ``list_routines()``.

        Returns:
            ``(success, message)``
        """
        key = _normalise_name(name)
        if not key:
            return False, "Routine name cannot be empty."
        if not steps:
            return False, "Routine must contain at least one step."

        # Safety: reject forbidden actions
        bad = [s.get("action") for s in steps if s.get("action") in _FORBIDDEN_ACTIONS]
        if bad:
            return False, f"Routine contains forbidden action(s): {bad}. Refused."

        now = datetime.now().isoformat(timespec="seconds")
        self._data["routines"][key] = {
            "name":        key,
            "description": description or f"Created on {now[:10]}",
            "created_at":  now,
            "steps":       steps,
            "run_count":   0,
            "last_run":    None,
        }
        self._save()
        msg = f"[ROUTINE] Saved '{key}' ({len(steps)} step(s))."
        self._log(msg)
        return True, msg

    def run_routine(
        self,
        name:        str,
        task_engine: Any,   # TaskAutomationEngine (typed as Any to avoid circular import)
    ) -> Dict[str, Any]:
        """
        Execute a saved routine via TaskAutomationEngine.

        Args:
            name:        Routine name (normalised automatically).
            task_engine: A ``TaskAutomationEngine`` instance.

        Returns:
            The result dict from ``TaskAutomationEngine.run()``, or an error dict.
        """
        key = _normalise_name(name)
        routine = self._data.get("routines", {}).get(key)
        if routine is None:
            return {
                "status":  "error",
                "message": f"No routine named '{key}' found. Type 'routines' to list them.",
            }

        steps = routine.get("steps", [])
        if not steps:
            return {"status": "error", "message": f"Routine '{key}' has no steps."}

        # Safety check at run time
        bad = [s.get("action") for s in steps if s.get("action") in _FORBIDDEN_ACTIONS]
        if bad:
            return {
                "status":  "error",
                "message": f"[SAFETY] Routine '{key}' contains forbidden action(s): {bad}. Aborted.",
            }

        self._log(f"[ROUTINE] Running '{key}' ({len(steps)} step(s))…")
        result = task_engine.run(steps, workflow_name=f"Routine: {key}")

        # Update metadata
        routine["run_count"]  = routine.get("run_count", 0) + 1
        routine["last_run"]   = datetime.now().isoformat(timespec="seconds")
        self._save()

        return result

    def list_routines(self) -> List[RoutineInfo]:
        """
        Return a list of :class:`RoutineInfo` for every saved routine,
        sorted alphabetically by name.
        """
        out = []
        for rec in self._data.get("routines", {}).values():
            out.append(RoutineInfo(
                name        = rec.get("name", ""),
                description = rec.get("description", ""),
                step_count  = len(rec.get("steps", [])),
                run_count   = rec.get("run_count", 0),
                created_at  = rec.get("created_at", ""),
                last_run    = rec.get("last_run"),
            ))
        return sorted(out, key=lambda r: r.name)

    def delete_routine(self, name: str) -> Tuple[bool, str]:
        """
        Remove a saved routine by name.

        Returns:
            ``(found, message)``
        """
        key = _normalise_name(name)
        if key not in self._data.get("routines", {}):
            return False, f"No routine named '{key}' found."
        del self._data["routines"][key]
        self._save()
        msg = f"[ROUTINE] Deleted '{key}'."
        self._log(msg)
        return True, msg

    # ── Recording Mode ────────────────────────────────────────────────────────

    def start_recording(self, name: str) -> str:
        """
        Begin capturing subsequent command executions into a named routine.

        While recording is active, every call to :meth:`record_action` that
        succeeds will append its steps to the internal buffer.

        Args:
            name: The routine name to save when ``stop_recording()`` is called.

        Returns:
            A status message string.
        """
        key = _normalise_name(name)
        if not key:
            return "Recording name cannot be empty."
        self._recording_name  = key
        self._recording_steps = []
        msg = (
            f"[ROUTINE] Recording started for '{key}'. "
            f"Run your commands, then type 'stop recording' to save."
        )
        self._log(msg)
        return msg

    def stop_recording(self) -> Tuple[bool, str]:
        """
        End recording mode and save the captured steps as a named routine.

        Returns:
            ``(success, message)``
        """
        if self._recording_name is None:
            return False, "No recording in progress. Use 'create routine <name>' first."

        name  = self._recording_name
        steps = list(self._recording_steps)
        self._recording_name  = None
        self._recording_steps = []

        if not steps:
            return False, (
                f"Recording for '{name}' captured 0 steps — nothing was saved. "
                "Run some commands while recording is active."
            )

        return self.create_routine(name, steps, description=f"Recorded on {datetime.now():%Y-%m-%d}")

    def is_recording(self) -> bool:
        """Return True if recording mode is currently active."""
        return self._recording_name is not None

    def get_recording_name(self) -> Optional[str]:
        """Return the active recording name, or None."""
        return self._recording_name

    # ── Analytics helpers ─────────────────────────────────────────────────────

    def top_apps(self, n: int = 5) -> List[Tuple[str, int]]:
        """Return the top-*n* most frequently launched apps as ``[(name, count)]``."""
        app_counts: Counter = Counter()
        for entry in self._data.get("action_log", []):
            for step in entry.get("steps", []):
                if step.get("action") == "open_application":
                    app = step.get("params", {}).get("app_name", "").strip()
                    if app:
                        app_counts[app] += 1
        return app_counts.most_common(n)

    def top_sites(self, n: int = 5) -> List[Tuple[str, int]]:
        """Return the top-*n* most-visited website domains as ``[(domain, count)]``."""
        site_counts: Counter = Counter()
        for entry in self._data.get("action_log", []):
            for step in entry.get("steps", []):
                if step.get("action") in ("open_website", "navigate"):
                    url = step.get("params", {}).get("url", "").strip()
                    if url:
                        site_counts[_strip_domain(url)] += 1
        return site_counts.most_common(n)

    def stats(self) -> Dict[str, Any]:
        """Return a summary statistics dict."""
        log_list = self._data.get("action_log", [])
        return {
            "total_actions":  len(log_list),
            "total_routines": len(self._data.get("routines", {})),
            "top_apps":       self.top_apps(3),
            "top_sites":      self.top_sites(3),
            "is_recording":   self.is_recording(),
            "recording_name": self.get_recording_name(),
        }

    def __repr__(self) -> str:
        r = len(self._data.get("routines", {}))
        l = len(self._data.get("action_log", []))
        rec = f" [RECORDING: {self._recording_name}]" if self.is_recording() else ""
        return f"<RoutineEngine routines={r} log_entries={l}{rec}>"
