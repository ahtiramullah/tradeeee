"""Desktop popup — one delivery primitive (CLAUDE.md Phase B3).

Fires a native macOS notification via ``osascript`` (no extra dependency);
other platforms fall back to a terminal bell + printed banner. Used as
``common/alerts/sinks.py::macos_popup_sink`` — the router owns cooldown,
persistence, and channel selection; this module only knows how to pop up
one message.
"""
from __future__ import annotations

import shutil
import subprocess
import sys


def _osascript(title: str, subtitle: str, message: str) -> bool:
    osa = shutil.which("osascript")
    if not osa:
        return False
    # Escape double quotes for the AppleScript string literals.
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')
    script = (
        f'display notification "{esc(message)}" '
        f'with title "{esc(title)}" subtitle "{esc(subtitle)}"'
    )
    try:
        subprocess.run([osa, "-e", script], check=True, capture_output=True, timeout=10)
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def popup(title: str, subtitle: str, message: str) -> bool:
    """Fire a desktop popup. Returns True if a native popup was shown."""
    if sys.platform == "darwin" and _osascript(title, subtitle, message):
        return True
    # Fallback: terminal bell + banner so the alert is never silently lost.
    print(f"\a🔔 {title} — {subtitle}\n   {message}", flush=True)
    return False
