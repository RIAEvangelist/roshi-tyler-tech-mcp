"""Zero-dependency Roshi / TWiN ecosystem discovery & sibling MCP integration.

Behavior:
  - Automatically detects if `roshi-server-manager-mcp` (https://roshi.servers.local) is running and
    self-registers Roshi's Tyler Tech MCP under canonical URL `https://roshi.tyler.local`
    with `auto_start=False` (on-demand per Core Boot Trio policy).
  - Publishes court clerk events (file-stamped conformed copy arrivals, rejections, returned for
    correction, eService deliveries) to `roshi-agent-board-mcp` (https://roshi.board.local).
  - Speaks urgent court alerts via `roshi-speech-mcp` (https://roshi.speech.local).
  - Uses `ProxyHandler({})` and trusts `~/.roshi-server-manager-mcp/certs/roshi-local-ca.crt`.
  - Degrades cleanly with zero errors if any sibling Roshi MCP is not installed or opted out.
"""

from __future__ import annotations

import json
import os
import ssl
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME

SERVER_MANAGER_URL = os.environ.get("ROSHI_SERVER_MANAGER_URL", "https://roshi.servers.local").rstrip("/")
MODEL_MANAGER_URL = os.environ.get("ROSHI_MODEL_MANAGER_URL", "https://roshi.models.local").rstrip("/")
SPEECH_DAEMON_URL = os.environ.get("ROSHI_SPEECH_DAEMON_URL", "https://roshi.speech.local").rstrip("/")
AGENT_BOARD_URL = os.environ.get("ROSHI_AGENT_BOARD_URL", "https://roshi.board.local").rstrip("/")
EMISSARY_URL = os.environ.get("ROSHI_EMISSARY_URL", "https://roshi.emissary.local").rstrip("/")
ENVIRONMENT_URL = os.environ.get("ROSHI_ENVIRONMENT_URL", "https://roshi.env.local").rstrip("/")
TYLER_TECH_URL = os.environ.get("ROSHI_TYLER_TECH_URL", CANONICAL_URL).rstrip("/")

ROSHI_LOCAL_CA_PATH = Path.home() / ".roshi-server-manager-mcp" / "certs" / "roshi-local-ca.crt"

_INTERNAL_FALLBACK_PORTS: dict[str, int] = {
    "roshi.servers.local": 8790,
    "roshi.models.local": 8780,
    "roshi.board.local": 8785,
    "roshi.speech.local": 8765,
    "roshi.env.local": 8795,
    "roshi.onelegal.local": 8794,
    "roshi.tyler.local": 8798,
    "roshi.emissary.local": 8810,
}

_LOCAL_OPENER_CACHE: tuple[float | None, urllib.request.OpenerDirector] | None = None


def _build_local_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if ROSHI_LOCAL_CA_PATH.exists():
        try:
            ctx.load_verify_locations(cafile=str(ROSHI_LOCAL_CA_PATH))
        except Exception:
            pass
    return ctx


def get_local_opener() -> urllib.request.OpenerDirector:
    """Return a proxy-bypassing urllib opener trusting Roshi's local CA cert when present."""
    global _LOCAL_OPENER_CACHE
    try:
        mtime: float | None = ROSHI_LOCAL_CA_PATH.stat().st_mtime if ROSHI_LOCAL_CA_PATH.exists() else None
    except OSError:
        mtime = None
    if _LOCAL_OPENER_CACHE is None or _LOCAL_OPENER_CACHE[0] != mtime:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=_build_local_ssl_context()),
        )
        _LOCAL_OPENER_CACHE = (mtime, opener)
    return _LOCAL_OPENER_CACHE[1]


_LOCAL_OPENER = get_local_opener()

CANONICAL_HOSTNAMES: dict[str, str] = {
    "roshi-server-manager-mcp": "roshi.servers.local",
    "roshi-model-manager-mcp": "roshi.models.local",
    "roshi-agent-board-mcp": "roshi.board.local",
    "roshi-speech-mcp": "roshi.speech.local",
    "roshi-environment-mcp": "roshi.env.local",
    "roshi-recorder-mcp": "roshi.recorder.local",
    "roshi-signal-mcp": "roshi.signal.local",
    "roshi-google-chat-mcp": "roshi.chat.local",
    "roshi-google-messages-mcp": "roshi.messages.local",
    "roshi-transcription-mcp": "roshi.transcription.local",
    "roshi-one-legal-mcp": "roshi.onelegal.local",
    "roshi-tyler-tech-mcp": "roshi.tyler.local",
    "roshi-emissary-mcp": "roshi.emissary.local",
}


def _fallback_loopback_url(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _INTERNAL_FALLBACK_PORTS:
        return None
    port = _INTERNAL_FALLBACK_PORTS[host]
    path = parsed.path or ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"http://127.0.0.1:{port}{path}{query}"


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 0.6,
) -> dict[str, Any] | None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    opener = get_local_opener()
    urls = [url]
    fallback = _fallback_loopback_url(url)
    if fallback:
        urls.append(fallback)
    for target in urls:
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
    return None


def is_server_manager_running() -> bool:
    res = _http_json("GET", f"{SERVER_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_model_manager_running() -> bool:
    res = _http_json("GET", f"{MODEL_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_agent_board_running() -> bool:
    res = _http_json("GET", f"{AGENT_BOARD_URL}/api/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def is_speech_daemon_running() -> bool:
    res = _http_json("GET", f"{SPEECH_DAEMON_URL}/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def is_emissary_running() -> bool:
    res = _http_json("GET", f"{EMISSARY_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def register_emissary_cadence_channel(
    *,
    channel: str,
    label: str = "",
    account: str = "",
    burst_offsets: list[int] | None = None,
    baseline_seconds: int | None = None,
    min_delay_seconds: int | None = None,
    enabled: bool = True,
    probe_command: list[str] | None = None,
    probe_timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Register or update an adaptive burst channel in `roshi-emissary-mcp` (gracefully optional)."""
    if not is_emissary_running():
        return {
            "registered": False,
            "emissary_online": False,
            "opted_out_ok": True,
            "emissary_url": EMISSARY_URL,
            "local_hostname": "roshi.emissary.local",
        }
    payload: dict[str, Any] = {
        "channel": str(channel or "tylertech").strip().lower(),
        "enabled": bool(enabled),
    }
    if label:
        payload["label"] = str(label)
    if account:
        payload["account"] = str(account)
    if burst_offsets is not None:
        payload["burst_offsets"] = [int(x) for x in burst_offsets if int(x) > 0]
    if baseline_seconds is not None:
        payload["baseline_seconds"] = max(30, int(baseline_seconds))
    if min_delay_seconds is not None:
        payload["min_delay_seconds"] = max(1, int(min_delay_seconds))
    if probe_command is not None:
        payload["probe_command"] = [str(x) for x in probe_command if str(x).strip()]
    if probe_timeout_seconds is not None:
        payload["probe_timeout_seconds"] = max(15, int(probe_timeout_seconds))
    res = _http_json("POST", f"{EMISSARY_URL}/api/v1/cadence/channel", payload=payload, timeout=1.5)
    if isinstance(res, dict) and res.get("status") == "configured":
        return {
            "registered": True,
            "emissary_online": True,
            "emissary_url": EMISSARY_URL,
            "local_hostname": "roshi.emissary.local",
            "emancipated_agent": bool(res.get("emancipated_agent", False)),
            "polling_allowed": bool(res.get("polling_allowed", False)),
            "channel": res.get("channel"),
        }
    return {
        "registered": False,
        "emissary_online": True,
        "emissary_url": EMISSARY_URL,
        "local_hostname": "roshi.emissary.local",
        "response": res,
    }


def is_sibling_installed(plugin_name: str) -> bool:
    return (Path.home() / ".gemini" / "config" / "plugins" / plugin_name).exists()


def publish_agent_board_event(
    *,
    subject: str,
    body: str,
    topic: str = "tylertech.docket",
    channel_name: str = "announcements",
    priority: str = "normal",
) -> dict[str, Any]:
    """Publish a court filing / clerk alert to Roshi's Agent Board when running."""
    if not is_agent_board_running():
        return {"published": False, "agent_board_online": False, "opted_out_ok": True}
    res = _http_json(
        "POST",
        f"{AGENT_BOARD_URL}/api/messages",
        payload={
            "scope": "channel",
            "channel_name": channel_name,
            "topic": topic,
            "priority": priority,
            "subject": subject,
            "body": body,
        },
        timeout=1.2,
    )
    return {
        "published": bool(res),
        "agent_board_online": True,
        "url": AGENT_BOARD_URL,
        "local_hostname": "roshi.board.local",
    }


def notify_speech_daemon(
    message: str,
    *,
    priority: str = "normal",
    title: str = "Roshi's Tyler Tech MCP",
) -> dict[str, Any]:
    """Send a concise spoken alert to Roshi's Speech MCP daemon when running."""
    if not is_speech_daemon_running():
        return {"spoken": False, "speech_daemon_online": False, "opted_out_ok": True}
    res = _http_json(
        "POST",
        f"{SPEECH_DAEMON_URL}/notify",
        payload={"message": message, "title": title, "priority": priority},
        timeout=1.2,
    )
    return {
        "spoken": bool(res),
        "speech_daemon_online": True,
        "url": SPEECH_DAEMON_URL,
    }


def register_with_server_manager(
    *,
    server_id: str = SERVICE_ID,
    name: str = SERVICE_NAME,
    blurb: str = "Multi-state Tyler Technologies Odyssey File & Serve (OfsEfsp) court eFiling, eService, clerk rejection monitor & SHA-256 conformed-copy vault.",
    local_hostname: str = CANONICAL_HOSTNAME,
    port: int | None = DEFAULT_DASHBOARD_PORT,
    bind_host: str = "127.0.0.1",
    expected_exposure: str = "local_only",
    category: str = "legal",
    avatar_preset: str = "mcp-bridge",
    health_url: str = "",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Self-register with `roshi-server-manager-mcp` when present; no-op cleanly if absent."""
    canonical_url = f"https://{local_hostname}"
    if not is_server_manager_running():
        return {
            "registered": False,
            "server_manager_online": False,
            "opted_out_ok": True,
            "url": canonical_url,
            "local_hostname": local_hostname,
            "recommendation": (
                "Optional: install roshi-server-manager-mcp for centralized server/port management, "
                f"{canonical_url} hostname routing, traffic monitoring, and Keisaku security alerts. "
                "Continuing standalone without it."
            ),
        }

    eff_health = health_url or f"{canonical_url}/api/v1/health"
    payload: dict[str, Any] = {
        "server_id": server_id,
        "name": name,
        "blurb": blurb,
        "local_hostname": local_hostname,
        "port": port,
        "bind_host": bind_host,
        "expected_exposure": expected_exposure,
        "category": category,
        "avatar_kind": "preset",
        "avatar_value": avatar_preset,
        "health_url": eff_health,
        "tags": list(tags or ["roshi-mcp", "twin", "tyler-tech", "odyssey", "court-filing"]),
        "managed": False,
        "auto_start": False,
        "allow_port_conflict": True,
    }
    res = _http_json("POST", f"{SERVER_MANAGER_URL}/api/v1/servers", payload=payload, timeout=1.2)
    return {
        "registered": bool(res and res.get("status") == "ok"),
        "server_manager_online": True,
        "server_manager_url": SERVER_MANAGER_URL,
        "url": canonical_url,
        "local_hostname": local_hostname,
    }


def register_async(**kwargs: Any) -> None:
    """Fire-and-forget registration on startup so MCP handshake is never delayed."""
    threading.Thread(
        target=lambda: register_with_server_manager(**kwargs),
        name="roshi-tylertech-register",
        daemon=True,
    ).start()


def ecosystem_status() -> dict[str, Any]:
    """Return non-blocking status of sibling Roshi / TWiN MCP services."""
    return {
        "url": TYLER_TECH_URL,
        "canonical_hostname": CANONICAL_HOSTNAME,
        "default_port": DEFAULT_DASHBOARD_PORT,
        "server_manager": {
            "online": is_server_manager_running(),
            "installed": is_sibling_installed("roshi-server-manager-mcp"),
            "url": SERVER_MANAGER_URL,
            "hostname": CANONICAL_HOSTNAMES["roshi-server-manager-mcp"],
        },
        "agent_board": {
            "online": is_agent_board_running(),
            "installed": is_sibling_installed("roshi-agent-board-mcp"),
            "url": AGENT_BOARD_URL,
            "hostname": CANONICAL_HOSTNAMES["roshi-agent-board-mcp"],
        },
        "speech_mcp": {
            "online": is_speech_daemon_running(),
            "installed": is_sibling_installed("roshi-speech-mcp"),
            "url": SPEECH_DAEMON_URL,
            "hostname": CANONICAL_HOSTNAMES["roshi-speech-mcp"],
        },
        "model_manager": {
            "online": is_model_manager_running(),
            "installed": is_sibling_installed("roshi-model-manager-mcp"),
            "url": MODEL_MANAGER_URL,
            "hostname": CANONICAL_HOSTNAMES["roshi-model-manager-mcp"],
        },
        "siblings_installed": {
            name: is_sibling_installed(name)
            for name in CANONICAL_HOSTNAMES
            if name != SERVICE_ID
        },
    }


def check_canonical_https_viable(
    local_hostname: str = CANONICAL_HOSTNAME,
    *,
    health_path: str = "/api/v1/health",
    timeout: float = 0.9,
) -> dict[str, Any]:
    """Verify `https://roshi.tyler.local/` resolves via DNS AND returns HTTP 200 over HTTPS."""
    import socket

    hn = (local_hostname or CANONICAL_HOSTNAME).strip().rstrip("/")
    url = f"https://{hn}{health_path}"
    dns_ok = False
    resolved_ip = ""
    dns_error = ""
    try:
        info = socket.getaddrinfo(hn, 443)
        if info:
            dns_ok = True
            resolved_ip = str(info[0][4][0])
    except Exception as exc:
        dns_error = str(exc)

    https_ok = False
    status_code = 0
    https_error = ""
    if dns_ok:
        req = urllib.request.Request(url, method="GET")
        try:
            with get_local_opener().open(req, timeout=timeout) as resp:
                status_code = int(getattr(resp, "status", 200))
                https_ok = 200 <= status_code < 300
        except Exception as exc:
            https_error = str(exc)

    return {
        "viable": bool(dns_ok and https_ok),
        "hostname": hn,
        "canonical_url": f"https://{hn}/",
        "health_url": url,
        "dns_ok": dns_ok,
        "resolved_ip": resolved_ip,
        "dns_error": dns_error,
        "https_ok": https_ok,
        "status_code": status_code,
        "https_error": https_error,
    }


def ensure_canonical_hostname_viable(
    *,
    local_hostname: str = CANONICAL_HOSTNAME,
    port: int = DEFAULT_DASHBOARD_PORT,
    health_path: str = "/api/v1/health",
    timeout_seconds: float = 3.0,
    allow_elevation: bool = False,
) -> dict[str, Any]:
    """Self-heal host registration with Roshi Server Manager and verify DNS + HTTPS 200."""
    import time

    first = check_canonical_https_viable(local_hostname, health_path=health_path, timeout=0.9)
    if first["viable"]:
        return first

    reg = register_with_server_manager(local_hostname=local_hostname, port=port)
    if reg.get("server_manager_online"):
        # Trigger non-blocking hostname/proxy sync first
        _http_json("POST", f"{SERVER_MANAGER_URL}/api/v1/hostnames/sync", payload={}, timeout=2.0)
        _http_json(
            "POST",
            f"{SERVER_MANAGER_URL}/api/v1/install/setup",
            payload={
                "trust_ca": False,
                "sync_hosts": True,
                "allow_elevation": bool(allow_elevation),
                "dry_run": False,
            },
            timeout=15.0 if allow_elevation else 2.0,
        )

    deadline = time.monotonic() + max(0.4, float(timeout_seconds))
    last = first
    while time.monotonic() < deadline:
        time.sleep(0.3)
        last = check_canonical_https_viable(local_hostname, health_path=health_path, timeout=0.9)
        if last["viable"]:
            last["server_manager_registered"] = bool(reg.get("registered"))
            last["server_manager_online"] = bool(reg.get("server_manager_online"))
            return last

    last["server_manager_registered"] = bool(reg.get("registered"))
    last["server_manager_online"] = bool(reg.get("server_manager_online"))
    return last


def self_heal_registration_async(
    *,
    local_hostname: str = CANONICAL_HOSTNAME,
    port: int = DEFAULT_DASHBOARD_PORT,
) -> None:
    """Auto-check & self-heal Server Manager registration + hostname sync on every startup."""
    threading.Thread(
        target=lambda: ensure_canonical_hostname_viable(
            local_hostname=local_hostname,
            port=port,
            timeout_seconds=1.5,
            allow_elevation=False,
        ),
        name="roshi-tylertech-selfheal",
        daemon=True,
    ).start()
