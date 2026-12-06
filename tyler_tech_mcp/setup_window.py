"""Native desktop Account Access Setup window & app-mode browser launcher for Roshi's Tyler Tech MCP.

Provides:
  - `find_app_mode_browser()`: locates Edge/Chrome/Brave for native chromeless `--app=` windows
  - `get_desktop_session_info()`: detects interactive desktop session on Windows/macOS/Linux
  - `open_setup_window(...)`: launches a clean, centered 1120x840 local setup dialog where the
    user selects their Tyler Tech state portal (eFileCA, eFileTX, eFileIL, etc.) and connects
    via interactive browser sign-in (supporting WS-Fed/Okta/reCAPTCHA) or local DPAPI vault
    without ever typing passwords into AI chat.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT
from .auth import AccountStore, ensure_dashboard_daemon_running


def find_app_mode_browser() -> tuple[str | None, str | None]:
    """Return `(executable_path, browser_name)` for a Chromium browser supporting `--app=`."""
    candidates: list[tuple[str, list[str]]] = [
        (
            "msedge",
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/usr/bin/microsoft-edge",
            ],
        ),
        (
            "chrome",
            [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/usr/bin/google-chrome",
                "/usr/bin/google-chrome-stable",
            ],
        ),
        (
            "brave",
            [
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                "/usr/bin/brave-browser",
            ],
        ),
    ]
    for name, paths in candidates:
        for p in paths:
            if Path(p).exists():
                return p, name
    for cmd, name in (("msedge", "msedge"), ("google-chrome", "chrome"), ("chrome", "chrome"), ("brave-browser", "brave")):
        found = shutil.which(cmd)
        if found:
            return found, name
    return None, None


def get_desktop_session_info() -> dict[str, Any]:
    """Detect whether an interactive desktop GUI session is available."""
    if sys.platform == "win32":
        return {"platform": "windows", "interactive_desktop": True}
    if sys.platform == "darwin":
        return {"platform": "macos", "interactive_desktop": True}
    has_disp = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return {"platform": "linux", "interactive_desktop": has_disp}


def open_setup_window(
    *,
    account: str = "default",
    portal: str = "california",
    port: int = DEFAULT_DASHBOARD_PORT,
    store: AccountStore | None = None,
) -> dict[str, Any]:
    """Start the local dashboard if needed and open the Tyler Tech Account Setup tab cleanly."""
    from .desktop_app import open_dashboard_window

    ensure_dashboard_daemon_running(port=port)
    res = open_dashboard_window(
        prefer_installed_app=False,
        port=port,
    )
    return {
        "status": res.get("status", "ok"),
        "account": account,
        "portal": portal,
        "canonical_url": f"{CANONICAL_URL}/",
        "launcher": res,
    }


def ensure_account_setup_if_needed(store: AccountStore | None = None) -> dict[str, Any]:
    """Open account setup once if zero accounts are configured; no-op once an account exists."""
    st = store or AccountStore()
    if st.list_accounts():
        return {"status": "already_configured", "account_count": len(st.list_accounts())}
    if os.environ.get("ROSHI_SKIP_INTERACTIVE_INSTALL", "").strip().lower() in ("1", "true", "yes"):
        return {"status": "skipped_env"}
    return open_setup_window(store=st)
