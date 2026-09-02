# NEMO Startup Behavior

## Core Invariant

> **"NEMO startup initializes NEMO. It does not automatically launch user applications.
> Application discovery never implies application execution."**

```
DISCOVERY != EXECUTION
```

Finding an application is DATA. An application path or AppID discovered from
Windows is NOT an instruction to execute it.

---

## Startup Sequence

NEMO startup follows this sequence:

```
Windows starts
    ↓
NEMO starts  (python main.py)
    ↓
Initialize required NEMO services
  - ContextEngine (loads metadata from session.json - NOT opening apps)
  - ModelRouter
  - SkillManager
  - IntentRouter / DecisionRouter
    ↓
Initialize configured Presence mode
  - Presence mode controls observation/intelligence behaviour only
  - Presence mode does NOT auto-launch applications
    ↓
Application discovery (background, non-blocking)
  - Scans Windows registry, Start Menu, UWP store, PATH
  - Updates DynamicAppRegistry with installed app metadata
  - DATA COLLECTION ONLY - never executes discovered paths
    ↓
WAIT FOR USER ACTIVITY / USER REQUEST
```

NEMO must NOT behave like:

```
NEMO starts → Discover Word → LAUNCH Word ← FORBIDDEN
NEMO starts → Discover Spotify → LAUNCH Spotify ← FORBIDDEN
NEMO starts → Restore session → REOPEN previous apps ← FORBIDDEN
```

---

## Architectural Rules

### Rule 1: DISCOVERY != EXECUTION

Application discovery sources (WindowsRegistrySource, StartMenuSource,
UWPStoreSource, PathExeSource) collect metadata ONLY:
- executable_path stored as a string — never executed
- app_user_model_id stored as a string — never activated
- No subprocess.Popen, os.startfile, ShellExecute on discovered paths

### Rule 2: No Auto-Launch on Startup

NEMO never automatically opens any application because:
- NEMO starts
- An application is discovered
- An application is registered in DynamicAppRegistry
- Presence mode initializes
- Session/context is restored

### Rule 3: Session Restore is Metadata Only

ContextEngine._load_session() restores:
- last_app (string) — the NAME of the last used app, for context
- last_website (string) — the URL context
- last_search (string) — the search context
- recent_searches (list of strings)

It does NOT:
- Launch the last_app
- Open the last_website in a browser
- Replay previous commands

### Rule 4: Application Launching is Explicit and Gated

An application may only be launched when:
1. The user explicitly requests it ("open Word", "launch Chrome"), OR
2. An explicitly authorized user task requires it, OR
3. A future autonomous workflow has explicit user permission

All launches go through:
```
User request
    ↓
AgentController → IntentRouter → DecisionRouter
    ↓
AppPermissionGate.check()
    ↓
UniversalDesktopAgent
    ↓
ApplicationLauncher.launch()
    ↓
modules.system_control.open_application()
    ↓
subprocess.Popen([resolved_path])
```

---

## Root Cause Report: Apps Opening at Windows Startup (2026-09-02)

### Problem

Microsoft Word, PowerPoint, Excel, Chrome, and Spotify were automatically
opening on every Windows startup, significantly slowing boot time.

### Investigation

A full audit was conducted:

1. Windows startup registry (HKCU Run, HKLM Run, WOW64 Run) — checked
2. Windows startup folders — checked
3. Windows Task Scheduler — checked
4. NEMO codebase — full scan of all .py files for launch-at-startup patterns
5. session restore code — audited
6. application discovery sources — audited

### Root Cause

**Windows 11 "RestartApps" feature — NOT NEMO.**

```
Registry key:  HKCU\Software\Microsoft\Windows NT\CurrentVersion\Winlogon
Value name:    RestartApps
Value found:   1  (ENABLED — caused the problem)
Value set to:  0  (DISABLED — fix applied 2026-09-02)
```

This is the Windows 11 **"Automatically save my restartable apps and restart
them when I sign back in"** setting (Settings > Accounts > Sign-in options).

When enabled, Windows records all running applications at shutdown/restart
and automatically relaunches all of them on the next sign-in. NEMO played
no role in this behaviour.

### NEMO Audit Results

| Check | Result |
|---|---|
| NEMO in Windows startup registry | NOT PRESENT |
| NEMO in startup folders | NOT PRESENT |
| NEMO in Scheduled Tasks | NOT PRESENT |
| open_application() in any __init__ | ZERO occurrences |
| Session restore launches apps | CLEAN — metadata only |
| Discovery side effects | CLEAN — DATA ONLY |
| subprocess.Popen at startup | CLEAN — only in explicit user-request paths |

### Secondary Causes (also not NEMO)

- Spotify has its own autostart setting in its preferences
- Opera GX had an --autostart entry (installed itself, not NEMO)
- Microsoft Edge had an AutoLaunch entry (installed itself, not NEMO)

### Fix Applied

1. **Windows registry:** RestartApps set from 1 → 0 (2026-09-02)
   ```
   HKCU\Software\Microsoft\Windows NT\CurrentVersion\Winlogon\RestartApps = 0
   ```
   Equivalent UI: Settings > Accounts > Sign-in options >
   "Automatically save my restartable apps..." > OFF

2. **Spotify:** Disable its own autostart in Spotify > Preferences >
   "Open Spotify automatically after you log into the computer" > No

3. **NEMO defensive guard:** Added DISCOVERY_NEVER_EXECUTES constant and
   assert_discovery_is_data_only() to core/application_discovery/__init__.py

4. **Regression tests:** 18 tests added in tests/test_startup_no_autolaunch.py

---

## Regression Tests

Run `python -m pytest tests/test_startup_no_autolaunch.py -v` to verify:

- Test 01-05: NEMO startup does not launch Word/PowerPoint/Excel/Chrome/Spotify
- Test 06-07: DISCOVERY_NEVER_EXECUTES invariant constant and runtime guard
- Test 08-09: Discovery refresh and registry init do not launch apps
- Test 10-12: Discovery still finds, adds, and tracks removed apps (functional)
- Test 13-15: Explicit user-triggered launch still works
- Test 16-17: Session restore does not reopen Word or Spotify
- Test 18:    ApplicationRecord is a data container, not a launcher

---

## If This Problem Recurs

Check in this order:

1. `Get-ItemProperty "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Winlogon" -Name "RestartApps"`
   — Should be 0. If 1, Windows is re-enabling the setting.

2. Check if an app updated itself and re-registered in HKCU Run:
   `Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"`

3. Check the startup folder:
   `Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup"`

4. Only check NEMO last — NEMO does not register itself in startup.
   Run: `python -m pytest tests/test_startup_no_autolaunch.py -v`

