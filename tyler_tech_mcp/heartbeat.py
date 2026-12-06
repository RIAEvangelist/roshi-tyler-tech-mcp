"""Activity-gated proactive session keep-alive heartbeat for Tyler Tech OfsEfsp accounts.

Keeps Tyler Tech OWIN session cookies and `/OfsEfsp/api/auth/claims` JWTs warm during active
litigation work (~0 MB idle RAM) and automatically pauses outbound pings after inactivity.

Modes:
  - `http_with_playwright_fallback` (default): Lightweight HTTP pings to `/api/auth/claims` and
    `/api/notifications`, persisting sliding `Set-Cookie` headers and refreshed JWTs.
  - `playwright_persistent`: Opt-in persistent headless Playwright context kept open on `/ui/dashboard`.
  - `off`: Disabled (re-authenticates lazily on demand).
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from pathlib import Path
from typing import Any

from .auth import AccountStore, is_tyler_portal_reachable
from .client import TylerTechClient
from .config import DEFAULT_CONFIG_DIR

VALID_HEARTBEAT_MODES = ("http_with_playwright_fallback", "playwright_persistent", "off")
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 720  # 12 minutes
MIN_HEARTBEAT_INTERVAL_SECONDS = 60
MAX_HEARTBEAT_INTERVAL_SECONDS = 7200
DEFAULT_IDLE_TIMEOUT_SECONDS = 1800  # 30 minutes of inactivity pauses outbound pings
MIN_IDLE_TIMEOUT_SECONDS = 120
MAX_IDLE_TIMEOUT_SECONDS = 14400


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _heartbeat_config_path(config_dir: Path | None = None) -> Path:
    base = Path(config_dir or DEFAULT_CONFIG_DIR)
    base.mkdir(parents=True, exist_ok=True)
    return base / "heartbeat.json"


def load_heartbeat_config(config_dir: Path | None = None) -> dict[str, Any]:
    path = _heartbeat_config_path(config_dir)
    default = {
        "enabled": True,
        "mode": "http_with_playwright_fallback",
        "interval_seconds": DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        "allow_auto_relogin": False,
        "only_when_active": True,
        "idle_timeout_seconds": DEFAULT_IDLE_TIMEOUT_SECONDS,
    }
    if not path.exists():
        return default
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default
        mode = str(raw.get("mode") or default["mode"])
        if mode not in VALID_HEARTBEAT_MODES:
            mode = default["mode"]
        interval = max(MIN_HEARTBEAT_INTERVAL_SECONDS, min(MAX_HEARTBEAT_INTERVAL_SECONDS, int(raw.get("interval_seconds") or default["interval_seconds"])))
        idle_timeout = max(MIN_IDLE_TIMEOUT_SECONDS, min(MAX_IDLE_TIMEOUT_SECONDS, int(raw.get("idle_timeout_seconds") or default["idle_timeout_seconds"])))
        return {
            "enabled": bool(raw.get("enabled", True)) and mode != "off",
            "mode": mode,
            "interval_seconds": interval,
            "allow_auto_relogin": bool(raw.get("allow_auto_relogin", False)),
            "only_when_active": bool(raw.get("only_when_active", True)),
            "idle_timeout_seconds": idle_timeout,
        }
    except Exception:
        return default


def save_heartbeat_config(cfg: dict[str, Any], config_dir: Path | None = None) -> dict[str, Any]:
    cur = load_heartbeat_config(config_dir)
    mode = str(cfg.get("mode", cur["mode"]))
    if mode not in VALID_HEARTBEAT_MODES:
        raise ValueError(f"Invalid heartbeat mode {mode!r}; expected one of {VALID_HEARTBEAT_MODES}")
    interval = max(MIN_HEARTBEAT_INTERVAL_SECONDS, min(MAX_HEARTBEAT_INTERVAL_SECONDS, int(cfg.get("interval_seconds", cur["interval_seconds"]))))
    idle_timeout = max(MIN_IDLE_TIMEOUT_SECONDS, min(MAX_IDLE_TIMEOUT_SECONDS, int(cfg.get("idle_timeout_seconds", cur["idle_timeout_seconds"]))))
    enabled = bool(cfg.get("enabled", cur["enabled"])) and mode != "off"
    merged = {
        "enabled": enabled,
        "mode": mode,
        "interval_seconds": interval,
        "allow_auto_relogin": bool(cfg.get("allow_auto_relogin", cur["allow_auto_relogin"])),
        "only_when_active": bool(cfg.get("only_when_active", cur["only_when_active"])),
        "idle_timeout_seconds": idle_timeout,
        "updated_at": _now_iso(),
    }
    path = _heartbeat_config_path(config_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    tmp.replace(path)
    return merged


def inspect_cookie_metadata(store: AccountStore, alias: str) -> list[dict[str, Any]]:
    """Return strictly safe cookie metadata (domain, name, flags, expiry delta — NEVER values)."""
    cookies = store.load_cookies(alias)
    now = time.time()
    out: list[dict[str, Any]] = []
    for c in cookies:
        exp = c.get("expires")
        ttl_sec = round(float(exp) - now, 1) if isinstance(exp, (int, float)) and exp > 0 else None
        out.append(
            {
                "name": str(c.get("name") or ""),
                "domain": str(c.get("domain") or ""),
                "path": str(c.get("path") or "/"),
                "secure": bool(c.get("secure", False)),
                "ttl_seconds": ttl_sec,
            }
        )
    return out


class SessionHeartbeatManager:
    """Background activity-gated session keep-alive manager."""

    def __init__(self, store: AccountStore | None = None) -> None:
        self.store = store or AccountStore()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_activity = time.monotonic()
        self._last_pulse: dict[str, dict[str, Any]] = {}

    def record_activity(self) -> None:
        self._last_activity = time.monotonic()

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def pulse_account(self, alias: str, *, allow_auto_relogin: bool | None = None) -> dict[str, Any]:
        cfg = load_heartbeat_config(self.store.config_dir)
        prof = self.store.get_account(alias)
        reach = is_tyler_portal_reachable(prof.portal_base_url)
        if not reach.get("reachable"):
            res = {"alias": prof.alias, "portal": prof.portal_code, "alive": False, "reachable": False, "error": reach.get("error", ""), "checked_at": _now_iso()}
            self._last_pulse[prof.alias] = res
            return res

        auto_relogin = cfg["allow_auto_relogin"] if allow_auto_relogin is None else bool(allow_auto_relogin)
        try:
            with TylerTechClient(store=self.store, alias=prof.alias, auto_refresh=auto_relogin) as client:
                ping = client.ping_session()
            res = {"alias": prof.alias, "reachable": True, **ping}
        except Exception as exc:
            res = {"alias": prof.alias, "portal": prof.portal_code, "alive": False, "reachable": True, "error": str(exc), "checked_at": _now_iso()}
        self._last_pulse[prof.alias] = res
        return res

    def pulse_all(self) -> dict[str, Any]:
        results = [self.pulse_account(a.alias) for a in self.store.list_accounts()]
        return {"pulsed_at": _now_iso(), "count": len(results), "results": results}

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.is_running():
                return self.status()
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="roshi-tyler-heartbeat", daemon=True)
            self._thread.start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            t = self._thread
            self._thread = None
        if t and t.is_alive():
            t.join(timeout=2.0)
        return self.status()

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = load_heartbeat_config(self.store.config_dir)
            interval = max(60, int(cfg.get("interval_seconds") or DEFAULT_HEARTBEAT_INTERVAL_SECONDS))
            if cfg.get("enabled") and cfg.get("mode") != "off":
                idle_sec = time.monotonic() - self._last_activity
                if not cfg.get("only_when_active", True) or idle_sec <= float(cfg.get("idle_timeout_seconds", DEFAULT_IDLE_TIMEOUT_SECONDS)):
                    try:
                        self.pulse_all()
                    except Exception:
                        pass
            self._stop_event.wait(timeout=interval)

    def status(self) -> dict[str, Any]:
        cfg = load_heartbeat_config(self.store.config_dir)
        idle_sec = round(time.monotonic() - self._last_activity, 1)
        return {
            "running": self.is_running(),
            "config": cfg,
            "idle_seconds": idle_sec,
            "paused_for_inactivity": bool(cfg.get("only_when_active") and idle_sec > float(cfg.get("idle_timeout_seconds", DEFAULT_IDLE_TIMEOUT_SECONDS))),
            "last_pulses": dict(self._last_pulse),
        }


_HEARTBEAT_SINGLETON: SessionHeartbeatManager | None = None


def get_heartbeat_singleton() -> SessionHeartbeatManager:
    global _HEARTBEAT_SINGLETON
    if _HEARTBEAT_SINGLETON is None:
        _HEARTBEAT_SINGLETON = SessionHeartbeatManager()
    return _HEARTBEAT_SINGLETON
