"""
Patches core/providers/nvidia.py:
  - is_available() uses getattr(self, '_client', None) and getattr(self, '_health', None)
  - unavailable_reason uses getattr(self, '_health', None) and getattr(self, '_reason', '')

This fixes the 2 failures in tests/test_provider_manager.py (F08, F10) caused by
test code that uses NVIDIAProvider.__new__() to bypass __init__ and omits _health.
"""
import pathlib

target = pathlib.Path(r'c:\Users\LENOVO\orbit\core\providers\nvidia.py')
src = target.read_text(encoding='utf-8')

# ── Patch 1: is_available() ───────────────────────────────────────────────────
old1 = (
    "        if self._client is None:\n"
    "            return False\n"
    "        state = self._health.state\n"
    "        return state in (\n"
    "            ProviderHealthState.READY,\n"
    "            ProviderHealthState.DEGRADED,\n"
    "            ProviderHealthState.CONFIGURED,\n"
    "        )"
)
new1 = (
    "        if getattr(self, '_client', None) is None:\n"
    "            return False\n"
    "        health = getattr(self, '_health', None)\n"
    "        if health is None:\n"
    "            return False\n"
    "        state = health.state\n"
    "        return state in (\n"
    "            ProviderHealthState.READY,\n"
    "            ProviderHealthState.DEGRADED,\n"
    "            ProviderHealthState.CONFIGURED,\n"
    "        )"
)

# ── Patch 2: unavailable_reason ───────────────────────────────────────────────
# Build the em-dash string dynamically to avoid source encoding issues
em = '\u2014'
old2 = (
    "        if self.is_available():\n"
    "            return \"\"\n"
    "        state = self._health.state\n"
    "        if state == ProviderHealthState.RATE_LIMITED:\n"
    f"            remaining = max(0.0, self._health.rate_limit_until - time.monotonic())\n"
    f"            return f\"Rate limited {em} retry in {{remaining:.0f}}s\"\n"
    "        if state == ProviderHealthState.QUOTA_EXHAUSTED:\n"
    f"            return \"API quota exhausted {em} check your NVIDIA account\"\n"
    "        return self._reason or \"NVIDIA NIM provider is unavailable\""
)
new2 = (
    "        if self.is_available():\n"
    "            return \"\"\n"
    "        health = getattr(self, '_health', None)\n"
    "        if health is not None:\n"
    "            state = health.state\n"
    "            if state == ProviderHealthState.RATE_LIMITED:\n"
    f"                remaining = max(0.0, health.rate_limit_until - time.monotonic())\n"
    f"                return f\"Rate limited {em} retry in {{remaining:.0f}}s\"\n"
    "            if state == ProviderHealthState.QUOTA_EXHAUSTED:\n"
    f"                return \"API quota exhausted {em} check your NVIDIA account\"\n"
    "        return getattr(self, '_reason', '') or \"NVIDIA NIM provider is unavailable\""
)

if old1 not in src:
    raise RuntimeError("Patch 1 target not found — check source text")
if old2 not in src:
    raise RuntimeError("Patch 2 target not found — check source text")

patched = src.replace(old1, new1, 1).replace(old2, new2, 1)
target.write_text(patched, encoding='utf-8')
print("nvidia.py patched successfully")

# Verify
v = target.read_text(encoding='utf-8')
assert "getattr(self, '_client', None)" in v, "Patch 1 not applied"
assert "getattr(self, '_health', None)" in v, "Patch 2 not applied"
print("Verification OK")
