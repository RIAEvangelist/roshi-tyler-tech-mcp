"""Native chromeless desktop app launcher, PWA manifest/SW, and local app installer for Roshi's Tyler Tech MCP.

Implements Roshi Ecosystem Rule 12 with zero third-party pip dependencies:
  - Prefers launching an already-installed local PWA or Roshi Local Desktop App shortcut first.
  - Otherwise launches Edge/Chrome/Brave in chromeless `--app=<url>` mode (1120x840 centered,
    briefly promoted to foreground then released with `HWND_NOTOPMOST` so it acts like a normal window).
  - Automatically delegates via loopback `POST /api/v1/app/open` when invoked from an isolated
    Windows sandbox desktop (`exebox-*`) so the persistent daemon spawns the window on the real desktop.
  - Serves a real PWA Web App Manifest (`/manifest.webmanifest`), Service Worker (`/sw.js`), and
    a sleek Roshi-themed "Install Roshi's Tyler Tech as a Local Desktop App" popup modal.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT
from .hosting import default_state_dir
from .roshi_ecosystem import ensure_canonical_hostname_viable, get_local_opener
from .setup_window import find_app_mode_browser, get_desktop_session_info

APP_NAME = "Roshi's Tyler Tech"
APP_SHORT_NAME = "Roshi Tyler Tech"
APP_DESCRIPTION = "Local Court-Clerk Docket Sanctuary, eFiling Drafts, eService & Conformed-Copy Vault."
APP_CANONICAL_HOSTNAME = CANONICAL_HOSTNAME
APP_CANONICAL_URL = f"https://{CANONICAL_HOSTNAME}/"
APP_DEFAULT_PORT = DEFAULT_DASHBOARD_PORT
_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
DEFAULT_LOGO_PATH = _ASSETS_DIR / "logo.png"

_STATE_LOCK = threading.Lock()

SERVICE_WORKER_JS = """/* Roshi's Tyler Tech MCP — Local PWA Service Worker */
self.addEventListener('install', (event) => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', (event) => {
  /* Keep all local dashboard/API traffic live via network. */
  if (event.request.method !== 'GET') return;
  event.respondWith(fetch(event.request));
});
"""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _normalize_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "", (name or "").strip())
    return cleaned or "Roshi App"


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return slug or "roshi-app"


def _resolve_state_dir(state_dir: Path | str | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    return default_state_dir()


def app_install_state_path(state_dir: Path | str | None = None) -> Path:
    return _resolve_state_dir(state_dir) / "app_install.json"


def _atomic_write_json_private(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    tmp = path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def load_app_install_state(state_dir: Path | str | None = None) -> dict[str, Any]:
    path = app_install_state_path(state_dir)
    with _STATE_LOCK:
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}


def save_app_install_state(data: dict[str, Any], state_dir: Path | str | None = None) -> dict[str, Any]:
    path = app_install_state_path(state_dir)
    payload = dict(data)
    payload["updated_at"] = _now_iso()
    with _STATE_LOCK:
        _atomic_write_json_private(path, payload)
    return payload


def dismiss_app_install_prompt(state_dir: Path | str | None = None) -> dict[str, Any]:
    cur = load_app_install_state(state_dir)
    cur["dismissed"] = True
    cur["dismissed_at"] = _now_iso()
    save_app_install_state(cur, state_dir=state_dir)
    return get_app_status(state_dir=state_dir)


def png_to_ico(png_path: Path, ico_path: Path) -> Path | None:
    """Convert a PNG logo to a Windows .ico file using stdlib only (with optional Pillow multi-size)."""
    if not png_path.exists():
        return None
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(png_path) as img:
            rgba = img.convert("RGBA")
            rgba.save(
                ico_path,
                format="ICO",
                sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
            )
        return ico_path
    except Exception:
        pass

    # Pure-stdlib PNG-in-ICO (natively supported by Windows Vista+ / 10 / 11)
    try:
        png_bytes = png_path.read_bytes()
        if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        width, height = struct.unpack(">II", png_bytes[16:24])
        w_byte = 0 if width >= 256 else max(1, int(width))
        h_byte = 0 if height >= 256 else max(1, int(height))
        icon_dir = struct.pack("<HHH", 0, 1, 1)
        entry = struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(png_bytes), 22)
        ico_path.write_bytes(icon_dir + entry + png_bytes)
        return ico_path
    except Exception:
        return None


def _windows_search_dirs(
    start_menu_dir: Path | None = None,
    desktop_dir: Path | None = None,
) -> list[tuple[Path, str]]:
    dirs: list[tuple[Path, str]] = []
    if start_menu_dir is not None:
        dirs.append((Path(start_menu_dir), "desktop_app"))
    else:
        appdata = os.environ.get("APPDATA")
        if appdata:
            programs = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            dirs.append((programs / "Chrome Apps", "pwa"))
            dirs.append((programs / "Edge Apps", "pwa"))
            dirs.append((programs / "Roshi Apps", "desktop_app"))
            dirs.append((programs, "desktop_app"))
    if desktop_dir is not None:
        dirs.append((Path(desktop_dir), "desktop_app"))
    else:
        dirs.append((Path.home() / "Desktop", "desktop_app"))
        onedrive_desk = Path.home() / "OneDrive" / "Desktop"
        if onedrive_desk.exists():
            dirs.append((onedrive_desk, "desktop_app"))
    return dirs


def _matches_app_tokens(candidate: str, tokens: list[str]) -> bool:
    norm = _normalize_name(candidate)
    if not norm:
        return False
    for tok in tokens:
        if tok and tok in norm:
            return True
    return False


def find_installed_pwa_or_app(
    app_name: str = APP_NAME,
    short_name: str = APP_SHORT_NAME,
    canonical_hostname: str = APP_CANONICAL_HOSTNAME,
    state_dir: Path | str | None = None,
    *,
    start_menu_dir: Path | None = None,
    desktop_dir: Path | None = None,
    applications_dir: Path | None = None,
) -> dict[str, Any]:
    """Detect whether this dashboard is already installed as a local PWA or OS Desktop App."""
    resolved_state = _resolve_state_dir(state_dir)
    record = load_app_install_state(resolved_state)
    canonical_url = f"https://{canonical_hostname.strip().rstrip('/')}/"
    tokens = [
        _normalize_name(app_name),
        _normalize_name(short_name),
        _normalize_name(canonical_hostname),
    ]
    tokens = [t for t in dict.fromkeys(tokens) if len(t) >= 5]

    found: list[tuple[str, str]] = []  # (path, kind)
    seen: set[str] = set()

    def _add(p: Path, kind: str) -> None:
        key = str(p).lower()
        if key not in seen and p.exists():
            seen.add(key)
            found.append((str(p), kind))

    # 1. Check persisted app_install.json first
    for field in ("shortcut_path", "start_menu_shortcut", "desktop_shortcut"):
        raw_p = str(record.get(field) or "").strip()
        if raw_p:
            p = Path(raw_p)
            if p.exists():
                _add(p, str(record.get("kind") or "desktop_app"))

    # 2. Scan OS-native PWA / app locations
    if sys.platform == "win32":
        for folder, kind in _windows_search_dirs(start_menu_dir=start_menu_dir, desktop_dir=desktop_dir):
            if not folder.exists() or not folder.is_dir():
                continue
            try:
                for item in sorted(folder.iterdir()):
                    if item.suffix.lower() != ".lnk":
                        continue
                    if _matches_app_tokens(item.stem, tokens):
                        _add(item, kind)
            except OSError:
                continue
    elif sys.platform == "darwin":
        app_dirs = (
            [Path(applications_dir)]
            if applications_dir is not None
            else [
                Path.home() / "Applications" / "Chrome Apps.localized",
                Path.home() / "Applications" / "Edge Apps.localized",
                Path.home() / "Applications",
            ]
        )
        for folder in app_dirs:
            if not folder.exists() or not folder.is_dir():
                continue
            kind = "pwa" if "Apps.localized" in folder.name else "desktop_app"
            try:
                for item in sorted(folder.iterdir()):
                    if item.suffix.lower() == ".app" and _matches_app_tokens(item.stem, tokens):
                        _add(item, kind)
            except OSError:
                continue
    else:
        app_dirs = (
            [Path(applications_dir)]
            if applications_dir is not None
            else [Path.home() / ".local" / "share" / "applications"]
        )
        for folder in app_dirs:
            if not folder.exists() or not folder.is_dir():
                continue
            try:
                for item in sorted(folder.iterdir()):
                    if item.suffix.lower() != ".desktop" or not item.is_file():
                        continue
                    if _matches_app_tokens(item.stem, tokens):
                        _add(item, "desktop_app")
                        continue
                    try:
                        txt = item.read_text(encoding="utf-8", errors="ignore")
                        if canonical_hostname.lower() in txt.lower() or _matches_app_tokens(txt, tokens[:2]):
                            kind = "pwa" if "--app-id=" in txt else "desktop_app"
                            _add(item, kind)
                    except OSError:
                        pass
            except OSError:
                continue

    # Prefer a browser-installed PWA first, then preserve recorded/Start Menu priority order
    found.sort(key=lambda pair: 0 if pair[1] == "pwa" else 1)
    primary_path = found[0][0] if found else ""
    primary_kind = found[0][1] if found else "none"
    installed = bool(primary_path)

    return {
        "installed": installed,
        "kind": primary_kind,
        "shortcut_path": primary_path,
        "all_shortcuts": [p for p, _ in found],
        "dismissed": bool(record.get("dismissed", False)),
        "installed_at": str(record.get("installed_at") or ""),
        "app_name": app_name,
        "short_name": short_name,
        "canonical_hostname": canonical_hostname,
        "canonical_url": canonical_url,
    }


def _create_windows_lnk(
    shortcut_path: Path,
    *,
    target_path: str,
    arguments: str,
    working_dir: str,
    description: str,
    icon_path: Path | None = None,
) -> bool:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    ps_esc = lambda s: str(s).replace("'", "''")
    lines = [
        "$ws = New-Object -ComObject WScript.Shell",
        f"$sc = $ws.CreateShortcut('{ps_esc(shortcut_path)}')",
        f"$sc.TargetPath = '{ps_esc(target_path)}'",
        f"$sc.Arguments = '{ps_esc(arguments)}'",
        f"$sc.WorkingDirectory = '{ps_esc(working_dir)}'",
        f"$sc.Description = '{ps_esc(description)}'",
    ]
    if icon_path and icon_path.exists():
        lines.append(f"$sc.IconLocation = '{ps_esc(icon_path)},0'")
    lines.append("$sc.Save()")
    script = "; ".join(lines)
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    return res.returncode == 0 and shortcut_path.exists()


def install_local_desktop_app(
    app_name: str = APP_NAME,
    short_name: str = APP_SHORT_NAME,
    canonical_hostname: str = APP_CANONICAL_HOSTNAME,
    port: int = APP_DEFAULT_PORT,
    logo_path: Path | str | None = DEFAULT_LOGO_PATH,
    state_dir: Path | str | None = None,
    create_desktop_shortcut: bool = True,
    *,
    start_menu_dir: Path | None = None,
    desktop_dir: Path | None = None,
    applications_dir: Path | None = None,
) -> dict[str, Any]:
    """Install OS-native Start Menu / Desktop app shortcuts and persist `app_install.json` (0600)."""
    resolved_state = _resolve_state_dir(state_dir)
    resolved_state.mkdir(parents=True, exist_ok=True)
    canonical_url = f"https://{canonical_hostname.strip().rstrip('/')}/"
    viability = ensure_canonical_hostname_viable(local_hostname=canonical_hostname, port=port, timeout_seconds=2.5)
    if not viability.get("viable"):
        return {
            "installed": False,
            "status": "hostname_not_viable",
            "canonical_url": canonical_url,
            "viability": viability,
            "error": (
                f"Cannot install desktop app because {canonical_url} is not yet resolving or responding over HTTPS. "
                "Open Roshi's Server Manager (https://roshi.servers.local/) and sync hostnames & local HTTPS."
            ),
        }
    exe, browser_name = find_app_mode_browser()
    profile_dir = resolved_state / "desktop_app_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_filename(app_name)
    slug = _slugify(short_name or app_name)

    logo = Path(logo_path) if logo_path else DEFAULT_LOGO_PATH
    icon_out: Path | None = None
    start_menu_shortcut = ""
    desktop_shortcut = ""
    primary_shortcut = ""

    if sys.platform == "win32":
        icon_out = png_to_ico(logo, resolved_state / f"{slug}.ico") if logo.exists() else None
        sm_dir = (
            Path(start_menu_dir)
            if start_menu_dir is not None
            else Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Roshi Apps"
        )
        dk_dir = Path(desktop_dir) if desktop_dir is not None else (Path.home() / "Desktop")

        target_exe = exe or sys.executable
        if exe:
            args = (
                f'--app="{canonical_url}" '
                f'--user-data-dir="{profile_dir}" '
                "--window-size=1120,840 --new-window --no-first-run --no-default-browser-check"
            )
            work_dir = str(Path(exe).parent)
        else:
            args = f'-m tyler_tech_mcp.cli hosting open-dashboard'
            work_dir = str(resolved_state)

        sm_lnk = sm_dir / f"{safe_name}.lnk"
        if _create_windows_lnk(
            sm_lnk,
            target_path=target_exe,
            arguments=args,
            working_dir=work_dir,
            description=f"{app_name} — Local Desktop Sanctuary ({canonical_url})",
            icon_path=icon_out,
        ):
            start_menu_shortcut = str(sm_lnk)
            primary_shortcut = start_menu_shortcut

        if create_desktop_shortcut:
            dk_lnk = dk_dir / f"{safe_name}.lnk"
            if _create_windows_lnk(
                dk_lnk,
                target_path=target_exe,
                arguments=args,
                working_dir=work_dir,
                description=f"{app_name} — Local Desktop Sanctuary ({canonical_url})",
                icon_path=icon_out,
            ):
                desktop_shortcut = str(dk_lnk)
                if not primary_shortcut:
                    primary_shortcut = desktop_shortcut

    elif sys.platform == "darwin":
        apps_root = Path(applications_dir) if applications_dir is not None else (Path.home() / "Applications")
        bundle = apps_root / f"{safe_name}.app"
        macos_dir = bundle / "Contents" / "MacOS"
        res_dir = bundle / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)
        if logo.exists():
            icon_out = res_dir / "icon.png"
            shutil.copy2(logo, icon_out)
        launcher = macos_dir / "launch"
        if exe:
            launch_cmd = (
                f'exec "{exe}" --app="{canonical_url}" --user-data-dir="{profile_dir}" '
                "--window-size=1120,840 --new-window --no-first-run --no-default-browser-check\n"
            )
        else:
            launch_cmd = f'exec open "{canonical_url}"\n'
        launcher.write_text("#!/bin/sh\n" + launch_cmd, encoding="utf-8")
        try:
            os.chmod(launcher, 0o755)
        except OSError:
            pass
        info_plist = bundle / "Contents" / "Info.plist"
        info_plist.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>{html.escape(app_name)}</string>
  <key>CFBundleDisplayName</key><string>{html.escape(app_name)}</string>
  <key>CFBundleIdentifier</key><string>local.roshi.{html.escape(slug)}</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1.0</string>
</dict>
</plist>
""",
            encoding="utf-8",
        )
        start_menu_shortcut = str(bundle)
        primary_shortcut = start_menu_shortcut

    else:
        apps_root = (
            Path(applications_dir)
            if applications_dir is not None
            else (Path.home() / ".local" / "share" / "applications")
        )
        apps_root.mkdir(parents=True, exist_ok=True)
        if logo.exists():
            icon_out = resolved_state / f"{slug}.png"
            shutil.copy2(logo, icon_out)
        exec_line = (
            f'"{exe}" --app={canonical_url} --user-data-dir="{profile_dir}" --window-size=1120,840 --new-window'
            if exe
            else f"xdg-open {canonical_url}"
        )
        desktop_entry = (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            f"Name={app_name}\n"
            f"Comment={app_name} Local Desktop App ({canonical_url})\n"
            f"Exec={exec_line}\n"
            f"Icon={icon_out or ''}\n"
            "Terminal=false\n"
            "Categories=Utility;Network;\n"
            f"StartupWMClass={canonical_hostname}\n"
        )
        entry_path = apps_root / f"{slug}.desktop"
        entry_path.write_text(desktop_entry, encoding="utf-8")
        try:
            os.chmod(entry_path, 0o755)
        except OSError:
            pass
        start_menu_shortcut = str(entry_path)
        primary_shortcut = start_menu_shortcut

        if create_desktop_shortcut:
            dk_dir = Path(desktop_dir) if desktop_dir is not None else (Path.home() / "Desktop")
            if dk_dir.exists() and dk_dir.is_dir():
                dk_entry = dk_dir / f"{slug}.desktop"
                dk_entry.write_text(desktop_entry, encoding="utf-8")
                try:
                    os.chmod(dk_entry, 0o755)
                except OSError:
                    pass
                desktop_shortcut = str(dk_entry)

    record = {
        "installed": bool(primary_shortcut),
        "kind": "desktop_app",
        "dismissed": False,
        "app_name": app_name,
        "short_name": short_name,
        "canonical_hostname": canonical_hostname,
        "canonical_url": canonical_url,
        "port": int(port),
        "browser_name": browser_name,
        "icon_path": str(icon_out) if icon_out else "",
        "shortcut_path": primary_shortcut,
        "start_menu_shortcut": start_menu_shortcut,
        "desktop_shortcut": desktop_shortcut,
        "installed_at": _now_iso(),
    }
    save_app_install_state(record, state_dir=resolved_state)
    return record


def _canonical_https_reachable(canonical_hostname: str, health_path: str = "/api/v1/health") -> bool:
    try:
        socket.getaddrinfo(canonical_hostname, None)
    except OSError:
        return False
    opener = get_local_opener()
    try:
        with opener.open(f"https://{canonical_hostname}{health_path}", timeout=0.5) as resp:
            return 200 <= resp.status < 500
    except Exception:
        return False


def _win32_promote_and_release_window(title_markers: list[str], width: int = 1120, height: int = 840) -> None:
    """Center the desktop app window, briefly promote it to foreground, then release HWND_NOTOPMOST."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        upper_markers = [m.upper() for m in title_markers if m]

        for _ in range(32):
            time.sleep(0.25)
            found: list[int] = []

            def _cb(hwnd: int, _lparam: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                n = user32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                up = buf.value.upper()
                if any(marker in up for marker in upper_markers):
                    found.append(hwnd)
                return True

            user32.EnumWindows(EnumWindowsProc(_cb), 0)
            if found:
                hwnd = found[0]
                sw = user32.GetSystemMetrics(0)
                sh = user32.GetSystemMetrics(1)
                w = min(int(width), max(640, sw - 40))
                h = min(int(height), max(520, sh - 60))
                x = max(20, (sw - w) // 2)
                y = max(20, (sh - h) // 2)

                fg = user32.GetForegroundWindow()
                fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
                attached = False
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
                try:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    # Briefly promote to HWND_TOPMOST (-1) to guarantee visibility on top
                    user32.SetWindowPos(hwnd, -1, x, y, w, h, 0x0040)
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    if attached:
                        user32.AttachThreadInput(fg_tid, cur_tid, False)
                time.sleep(0.35)
                # Release topmost so it behaves like a normal desktop window (HWND_NOTOPMOST = -2)
                user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
                return
    except Exception:
        pass


def _promote_dashboard_window(title_markers: list[str], proc_pid: int | None, width: int = 1120, height: int = 840) -> None:
    if sys.platform == "win32":
        _win32_promote_and_release_window(title_markers, width=width, height=height)
        return
    if sys.platform == "darwin" and proc_pid and shutil.which("osascript"):
        for _ in range(10):
            time.sleep(0.3)
            try:
                res = subprocess.run(
                    [
                        "osascript",
                        "-e",
                        f'tell application "System Events" to set frontmost of first process whose unix id is {int(proc_pid)} to true',
                    ],
                    capture_output=True,
                    timeout=2.0,
                )
                if res.returncode == 0:
                    return
            except Exception:
                return


def _launch_installed_shortcut(shortcut_path: str) -> tuple[bool, int | None]:
    p = Path(shortcut_path)
    if not p.exists():
        return (False, None)
    try:
        if sys.platform == "win32":
            os.startfile(str(p))  # type: ignore[attr-defined]
            return (True, None)
        if sys.platform == "darwin":
            proc = subprocess.Popen(
                ["open", "-a", str(p)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            return (True, proc.pid)
        gtk_launch = shutil.which("gtk-launch")
        if gtk_launch and p.suffix.lower() == ".desktop":
            proc = subprocess.Popen(
                [gtk_launch, p.stem],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            return (True, proc.pid)
        if p.suffix.lower() == ".desktop":
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("Exec="):
                    cmd_str = line[5:].strip()
                    if cmd_str:
                        proc = subprocess.Popen(
                            cmd_str,
                            shell=True,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                        return (True, proc.pid)
    except Exception:
        return (False, None)
    return (False, None)


def _delegate_open_via_loopback(port: int, prefer_installed_app: bool = True) -> dict[str, Any] | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(port)}/api/v1/app/open",
        data=json.dumps({"prefer_installed_app": bool(prefer_installed_app)}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=5.0) as resp:
            if 200 <= resp.status < 300:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, dict) else None
    except Exception:
        return None
    return None


def _default_ensure_running(port: int) -> bool:
    from .auth import ensure_dashboard_daemon_running

    return ensure_dashboard_daemon_running(port=port)


def get_app_status(
    *,
    app_name: str = APP_NAME,
    short_name: str = APP_SHORT_NAME,
    canonical_hostname: str = APP_CANONICAL_HOSTNAME,
    state_dir: Path | str | None = None,
    start_menu_dir: Path | None = None,
    desktop_dir: Path | None = None,
    applications_dir: Path | None = None,
) -> dict[str, Any]:
    info = find_installed_pwa_or_app(
        app_name=app_name,
        short_name=short_name,
        canonical_hostname=canonical_hostname,
        state_dir=state_dir,
        start_menu_dir=start_menu_dir,
        desktop_dir=desktop_dir,
        applications_dir=applications_dir,
    )
    exe, browser_name = find_app_mode_browser()
    info["browser_available"] = bool(exe)
    info["browser_name"] = browser_name
    info["desktop_session"] = get_desktop_session_info()
    return info


def open_dashboard_window(
    *,
    app_name: str = APP_NAME,
    short_name: str = APP_SHORT_NAME,
    canonical_hostname: str = APP_CANONICAL_HOSTNAME,
    port: int = APP_DEFAULT_PORT,
    state_dir: Path | str | None = None,
    ensure_running_fn: Callable[[], bool] | None = None,
    allow_daemon_delegation: bool = True,
    prefer_installed_app: bool = True,
    window_width: int = 1120,
    window_height: int = 840,
    wait_for_promote: bool = False,
) -> dict[str, Any]:
    """Ensure the dashboard daemon is running and open it as a native desktop app window.

    Prefers an already-installed local PWA / Desktop App shortcut first; otherwise launches
    Edge/Chrome/Brave in chromeless `--app=` mode (1120x840 centered, HWND_NOTOPMOST).
    Always returns the canonical `https://roshi.tyler.local/` URL (never raw loopback URLs).
    """
    resolved_state = _resolve_state_dir(state_dir)
    canonical_url = f"https://{canonical_hostname.strip().rstrip('/')}/"
    daemon_running = bool(ensure_running_fn() if ensure_running_fn is not None else _default_ensure_running(port))

    viability = ensure_canonical_hostname_viable(local_hostname=canonical_hostname, port=port, timeout_seconds=2.5)
    if not viability.get("viable"):
        return {
            "opened": False,
            "status": "hostname_not_viable",
            "url": canonical_url,
            "canonical_url": canonical_url,
            "daemon_running": daemon_running,
            "viability": viability,
            "desktop_session": get_desktop_session_info(),
            "error": (
                f"{canonical_url} is not resolving or responding over HTTPS yet. "
                "Open Roshi's Server Manager (https://roshi.servers.local/) and click Sync Hostnames & Local HTTPS "
                "(or run `roshi-tyler-tech-cli heal-host --elevate`) to add `roshi.tyler.local` to your hosts file."
            ),
        }

    desk = get_desktop_session_info()
    if not desk.get("is_interactive_default", True):
        if allow_daemon_delegation and daemon_running:
            delegated = _delegate_open_via_loopback(port=port, prefer_installed_app=prefer_installed_app)
            if delegated and delegated.get("opened"):
                return {
                    **delegated,
                    "url": canonical_url,
                    "canonical_url": canonical_url,
                    "daemon_running": True,
                    "launch_method": f"daemon_delegated:{delegated.get('launch_method', 'desktop_app')}",
                    "desktop_session": desk,
                }
        return {
            "opened": False,
            "launch_method": f"isolated_desktop:{desk.get('desktop_name', 'unknown')}",
            "url": canonical_url,
            "canonical_url": canonical_url,
            "daemon_running": daemon_running,
            "desktop_session": desk,
            "warning": desk.get("warning") or "Isolated desktop session cannot display interactive GUI windows.",
        }

    title_markers = [app_name, short_name, canonical_hostname]
    installed_info = find_installed_pwa_or_app(
        app_name=app_name,
        short_name=short_name,
        canonical_hostname=canonical_hostname,
        state_dir=resolved_state,
    )

    if prefer_installed_app and installed_info.get("installed") and installed_info.get("shortcut_path"):
        sc_path = str(installed_info["shortcut_path"])
        ok, pid = _launch_installed_shortcut(sc_path)
        if ok:
            promo = threading.Thread(
                target=_promote_dashboard_window,
                args=(title_markers, pid, window_width, window_height),
                daemon=True,
                name="roshi-tylertech-promote-app",
            )
            promo.start()
            if wait_for_promote:
                promo.join(timeout=4.0)
            return {
                "opened": True,
                "launch_method": f"installed_{installed_info.get('kind', 'desktop_app')}",
                "shortcut_path": sc_path,
                "installed_app": installed_info,
                "url": canonical_url,
                "canonical_url": canonical_url,
                "daemon_running": daemon_running,
                "desktop_session": desk,
            }

    exe, browser_name = find_app_mode_browser()
    if not exe:
        return {
            "opened": False,
            "launch_method": "no_app_browser_found",
            "installed_app": installed_info,
            "url": canonical_url,
            "canonical_url": canonical_url,
            "daemon_running": daemon_running,
            "desktop_session": desk,
            "warning": "No Chromium-based browser (Edge/Chrome/Brave) found for chromeless --app mode.",
        }

    # Internal browser navigation URL: prefer canonical HTTPS when reachable, else silent loopback fallback
    launch_url = (
        canonical_url
        if _canonical_https_reachable(canonical_hostname, "/api/v1/health")
        else f"http://127.0.0.1:{int(port)}/"
    )
    profile_dir = resolved_state / "desktop_app_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        exe,
        f"--app={launch_url}",
        f"--user-data-dir={profile_dir}",
        f"--window-size={int(window_width)},{int(window_height)}",
        "--new-window",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-proxy-server",
        "--disable-extensions",
    ]
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
    }
    kwargs: dict[str, Any] = {
        "env": env,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1
        kwargs["startupinfo"] = si
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **kwargs)
        promo = threading.Thread(
            target=_promote_dashboard_window,
            args=(title_markers, proc.pid, window_width, window_height),
            daemon=True,
            name="roshi-tylertech-promote-app",
        )
        promo.start()
        if wait_for_promote:
            promo.join(timeout=4.0)
        return {
            "opened": True,
            "launch_method": f"chromeless_browser:{browser_name}",
            "browser": browser_name,
            "installed_app": installed_info,
            "url": canonical_url,
            "canonical_url": canonical_url,
            "daemon_running": daemon_running,
            "desktop_session": desk,
        }
    except Exception as exc:
        return {
            "opened": False,
            "launch_method": "browser_launch_failed",
            "error": str(exc),
            "installed_app": installed_info,
            "url": canonical_url,
            "canonical_url": canonical_url,
            "daemon_running": daemon_running,
            "desktop_session": desk,
        }


def build_manifest_json(
    app_name: str = APP_NAME,
    short_name: str = APP_SHORT_NAME,
    description: str = APP_DESCRIPTION,
    start_url: str = "/",
) -> dict[str, Any]:
    """Build a standards-compliant Web App Manifest for local PWA installation."""
    return {
        "name": app_name,
        "short_name": short_name,
        "description": description,
        "start_url": start_url,
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#08101c",
        "theme_color": "#08101c",
        "icons": [
            {
                "src": "/assets/logo.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            }
        ],
    }


def render_app_install_widget(
    app_name: str = APP_NAME,
    canonical_url: str = APP_CANONICAL_URL,
) -> str:
    """Render the Roshi-themed 'Install <app_name> as a Local Desktop App' modal, pill, and SW registration."""
    esc_name = html.escape(app_name, quote=True)
    esc_url = html.escape(canonical_url, quote=True)
    return f"""
  <!-- Roshi Local Desktop App Install Modal & Subtle Pill -->
  <style>
    .roshi-app-backdrop {{
      position: fixed; inset: 0; z-index: 90;
      background: rgba(4, 9, 18, 0.78); backdrop-filter: blur(8px);
      display: flex; align-items: center; justify-content: center; padding: 1.25rem;
    }}
    .roshi-app-backdrop.hidden {{ display: none !important; }}
    .roshi-app-card {{
      width: 100%; max-width: 500px;
      background: linear-gradient(180deg, #101f36 0%, #0a1424 100%);
      border: 1px solid rgba(212, 168, 83, 0.55); border-radius: 18px;
      box-shadow: 0 28px 80px rgba(0, 0, 0, 0.75); padding: 1.5rem 1.65rem;
      color: #eef4fb; font-family: Inter, system-ui, -apple-system, Segoe UI, sans-serif;
    }}
    .roshi-app-head {{ display: flex; align-items: center; gap: 0.9rem; margin-bottom: 0.85rem; }}
    .roshi-app-head img {{ width: 54px; height: 54px; object-fit: contain; flex: none; }}
    .roshi-app-tag {{
      display: inline-block; font-size: 0.7rem; font-weight: 700; letter-spacing: 0.06em;
      text-transform: uppercase; color: #38bdf8; background: rgba(56, 189, 248, 0.14);
      border: 1px solid rgba(56, 189, 248, 0.4); border-radius: 999px; padding: 2px 9px; margin-bottom: 4px;
    }}
    .roshi-app-card h3 {{ margin: 0; font-size: 1.12rem; color: #f2cf83; line-height: 1.3; }}
    .roshi-app-desc {{ margin: 0.55rem 0 0.9rem; font-size: 0.88rem; color: #9fb2c9; line-height: 1.5; }}
    .roshi-app-meta {{
      background: rgba(6, 13, 24, 0.75); border: 1px solid rgba(56, 189, 248, 0.22);
      border-radius: 10px; padding: 0.65rem 0.85rem; font-size: 0.8rem; color: #cbd5e1; margin-bottom: 1rem;
    }}
    .roshi-app-meta code {{ color: #38bdf8; }}
    .roshi-app-actions {{ display: flex; gap: 0.65rem; align-items: center; flex-wrap: wrap; }}
    .roshi-app-btn-primary {{
      flex: 1; background: linear-gradient(135deg, #d4a853, #a97a24); color: #08101c;
      border: 1px solid #f2cf83; border-radius: 10px; padding: 0.65rem 1rem;
      font-weight: 700; font-size: 0.9rem; cursor: pointer;
    }}
    .roshi-app-btn-primary:hover {{ filter: brightness(1.07); }}
    .roshi-app-btn-primary:disabled {{ opacity: 0.6; cursor: wait; }}
    .roshi-app-btn-ghost {{
      background: rgba(56, 189, 248, 0.08); color: #cbd5e1; border: 1px solid rgba(56, 189, 248, 0.28);
      border-radius: 10px; padding: 0.65rem 0.95rem; font-weight: 600; font-size: 0.86rem; cursor: pointer;
    }}
    .roshi-app-status {{ margin-top: 0.75rem; font-size: 0.82rem; color: #34d399; min-height: 1.1rem; }}
    .roshi-app-pill {{
      position: fixed; bottom: 18px; left: 18px; z-index: 45;
      display: inline-flex; align-items: center; gap: 0.5rem;
      background: rgba(15, 27, 46, 0.94); color: #f2cf83;
      border: 1px solid rgba(212, 168, 83, 0.5); border-radius: 999px;
      padding: 0.45rem 0.9rem; font-size: 0.8rem; font-weight: 700; cursor: pointer;
      box-shadow: 0 10px 28px rgba(0, 0, 0, 0.45); backdrop-filter: blur(8px);
    }}
    .roshi-app-pill:hover {{ border-color: #38bdf8; color: #eef4fb; }}
    .roshi-app-pill.hidden {{ display: none !important; }}
    .roshi-app-pill img {{ width: 18px; height: 18px; object-fit: contain; }}
  </style>

  <div id="roshiAppInstallModal" class="roshi-app-backdrop hidden" role="dialog" aria-modal="true" aria-labelledby="roshiAppInstallTitle">
    <div class="roshi-app-card">
      <div class="roshi-app-head">
        <img src="/assets/logo.png" alt="{esc_name}" onerror="this.style.display='none'" />
        <div>
          <span class="roshi-app-tag">Local Desktop App</span>
          <h3 id="roshiAppInstallTitle">Install {esc_name} as a Local Desktop App</h3>
        </div>
      </div>
      <p class="roshi-app-desc">
        Pin {esc_name} to your Start Menu &amp; Desktop so it opens in its own clean, chromeless desktop window with one click or automatically when your AI assistant opens the dashboard.
      </p>
      <div class="roshi-app-meta">
        100% local on your machine &bull; Canonical URL: <code>{esc_url}</code>
      </div>
      <div class="roshi-app-actions">
        <button id="roshiAppInstallBtn" class="roshi-app-btn-primary" type="button" onclick="window.__roshiInstallDesktopApp()">Install Desktop App</button>
        <button class="roshi-app-btn-ghost" type="button" onclick="window.__roshiDismissInstallModal()">Not now</button>
      </div>
      <div id="roshiAppInstallStatus" class="roshi-app-status"></div>
    </div>
  </div>

  <button id="roshiAppInstallPill" class="roshi-app-pill hidden" type="button" onclick="window.__roshiOpenInstallModal()">
    <img src="/assets/logo.png" alt="" onerror="this.style.display='none'" />
    <span>Install App</span>
  </button>

  <script>
    (function() {{
      let deferredPrompt = null;
      const isStandalone = () =>
        (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
        window.navigator.standalone === true;

      if ('serviceWorker' in navigator) {{
        navigator.serviceWorker.register('/sw.js').catch(() => {{}});
      }}

      window.addEventListener('beforeinstallprompt', (e) => {{
        e.preventDefault();
        deferredPrompt = e;
      }});

      window.addEventListener('appinstalled', () => {{
        deferredPrompt = null;
        const m = document.getElementById('roshiAppInstallModal');
        const p = document.getElementById('roshiAppInstallPill');
        if (m) m.classList.add('hidden');
        if (p) p.classList.add('hidden');
      }});

      window.__roshiOpenInstallModal = function() {{
        const m = document.getElementById('roshiAppInstallModal');
        if (m) m.classList.remove('hidden');
      }};

      window.__roshiDismissInstallModal = async function() {{
        const m = document.getElementById('roshiAppInstallModal');
        const p = document.getElementById('roshiAppInstallPill');
        if (m) m.classList.add('hidden');
        if (p && !isStandalone()) p.classList.remove('hidden');
        try {{
          await fetch('/api/v1/app/dismiss-install', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: '{{}}'
          }});
        }} catch (_e) {{}}
      }};

      window.__roshiInstallDesktopApp = async function() {{
        const btn = document.getElementById('roshiAppInstallBtn');
        const st = document.getElementById('roshiAppInstallStatus');
        if (btn) btn.disabled = true;
        if (st) {{ st.style.color = '#38bdf8'; st.textContent = 'Creating local desktop app shortcuts...'; }}
        try {{
          if (deferredPrompt) {{
            try {{
              deferredPrompt.prompt();
              await deferredPrompt.userChoice;
            }} catch (_e) {{}}
            deferredPrompt = null;
          }}
          const resp = await fetch('/api/v1/app/install', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ create_desktop_shortcut: true }})
          }});
          const data = await resp.json().catch(() => ({{}}));
          if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
          if (st) {{
            st.style.color = '#34d399';
            st.textContent = 'Installed! Added to Start Menu & Desktop.';
          }}
          setTimeout(() => {{
            const m = document.getElementById('roshiAppInstallModal');
            const p = document.getElementById('roshiAppInstallPill');
            if (m) m.classList.add('hidden');
            if (p) p.classList.add('hidden');
          }}, 1100);
        }} catch (err) {{
          if (st) {{
            st.style.color = '#f87171';
            st.textContent = 'Install failed: ' + err.message;
          }}
          if (btn) btn.disabled = false;
        }}
      }};

      async function initInstallPrompt() {{
        if (isStandalone()) return;
        try {{
          const resp = await fetch('/api/v1/app/status');
          if (!resp.ok) return;
          const status = await resp.json();
          if (status.installed) return;
          const pill = document.getElementById('roshiAppInstallPill');
          if (pill) pill.classList.remove('hidden');
          if (!status.dismissed) {{
            // Avoid overlapping blocking Account Access Setup modal if active
            const tryOpen = () => {{
              if (document.body.classList.contains('modal-locked')) {{
                setTimeout(tryOpen, 1200);
                return;
              }}
              window.__roshiOpenInstallModal();
            }};
            setTimeout(tryOpen, 500);
          }}
        }} catch (_e) {{}}
      }}
      initInstallPrompt();
    }})();
  </script>
"""
