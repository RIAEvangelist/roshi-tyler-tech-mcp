"""Unified Local-Only / Intranet (LAN) Hosting configuration & helpers for Roshi's Tyler Tech MCP.

Security contract:
  - Defaults strictly to ``local_only`` (``127.0.0.1``).
  - Opt-in ``intranet`` (LAN) mode enables private-network access and auto-generates a
    ``rsh_...`` Bearer token persisted at ``<state_dir>/hosting.json`` (atomic write, ``0600`` on POSIX).
  - Routine status calls NEVER return the raw ``bearer_token`` — only ``token_configured`` and
    a masked preview (``rsh_...abcd``).
  - Token reveal is strictly loopback-only.
"""

from __future__ import annotations

import datetime as dt
import hmac
import ipaddress
import json
import os
import secrets
import socket
import threading
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME
from .roshi_ecosystem import register_with_server_manager

LOCAL_HOSTNAME = CANONICAL_HOSTNAME
CANONICAL_URL = f"https://{LOCAL_HOSTNAME}/"
DEFAULT_PORT = DEFAULT_DASHBOARD_PORT
TOKEN_ENV_VAR = "TYLER_TECH_MCP_TOKEN"

_RFC1918_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)

_LOCK = threading.Lock()


def default_state_dir() -> Path:
    env_dir = os.environ.get("TYLER_TECH_MCP_CONFIG_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".roshi-tyler-tech-mcp").resolve()


def hosting_config_path(state_dir: Path | None = None) -> Path:
    base = (state_dir or default_state_dir()).expanduser().resolve()
    return base / "hosting.json"


def generate_bearer_token() -> str:
    return f"rsh_{secrets.token_urlsafe(24)}"


def mask_token(token: str) -> str:
    clean = (token or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return f"{clean[:4]}...****"
    return f"{clean[:4]}...{clean[-4:]}"


def is_rfc1918_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address((ip_str or "").strip())
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    return any(addr in net for net in _RFC1918_NETWORKS)


def detect_lan_ipv4_addresses() -> list[str]:
    """Detect private RFC 1918 LAN IPv4 addresses cleanly using Python stdlib only."""
    found: list[str] = []

    def _add(candidate: str) -> None:
        ip = (candidate or "").strip()
        if ip and is_rfc1918_ipv4(ip) and ip not in found:
            found.append(ip)

    for target in (("192.0.2.1", 80), ("8.8.8.8", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect(target)
            _add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            _add(str(info[4][0]))
    except OSError:
        pass

    try:
        _, _, ips = socket.gethostbyname_ex(socket.gethostname())
        for ip in ips:
            _add(ip)
    except OSError:
        pass

    return found


def is_loopback_address(ip: str | None) -> bool:
    raw = (ip or "").strip()
    if not raw:
        return False
    if raw.lower() == "localhost":
        return True
    if raw.startswith("::ffff:"):
        raw = raw[len("::ffff:") :]
    if "%" in raw:
        raw = raw.split("%", 1)[0]
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def is_loopback_request(client_ip: str | None, headers: Any = None) -> bool:
    """Return True only if both the TCP peer and any proxy-forwarded client IP are loopback."""
    if not is_loopback_address(client_ip):
        return False
    if headers is not None:
        xff = ""
        xri = ""
        try:
            xff = str(headers.get("X-Forwarded-For") or "").strip()
            xri = str(headers.get("X-Real-IP") or "").strip()
        except Exception:
            xff = ""
            xri = ""
        if xff:
            first_hop = xff.split(",", 1)[0].strip()
            if first_hop and not is_loopback_address(first_hop):
                return False
        if xri and not is_loopback_address(xri):
            return False
    return True


def _default_config() -> dict[str, Any]:
    return {
        "mode": "local_only",
        "require_auth": True,
        "bearer_token": "",
        "server_manager_synced": False,
        "updated_at": "",
    }


def _atomic_write_hosting(path: Path, data: dict[str, Any]) -> None:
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


def load_hosting_config(state_dir: Path | None = None) -> dict[str, Any]:
    path = hosting_config_path(state_dir)
    defaults = _default_config()
    with _LOCK:
        if not path.exists():
            return dict(defaults)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = {**defaults, **{k: v for k, v in raw.items() if k in defaults}}
                if merged["mode"] not in ("local_only", "intranet"):
                    merged["mode"] = "local_only"
                merged["require_auth"] = bool(merged["require_auth"])
                merged["bearer_token"] = str(merged.get("bearer_token") or "")
                merged["server_manager_synced"] = bool(merged.get("server_manager_synced", False))
                return merged
        except Exception:
            pass
    return dict(defaults)


def save_hosting_config(cfg: dict[str, Any], state_dir: Path | None = None) -> dict[str, Any]:
    path = hosting_config_path(state_dir)
    defaults = _default_config()
    merged = {**defaults, **{k: v for k, v in cfg.items() if k in defaults}}
    if merged["mode"] not in ("local_only", "intranet"):
        raise ValueError(f"Invalid hosting mode '{merged['mode']}'. Must be 'local_only' or 'intranet'.")
    merged["require_auth"] = bool(merged["require_auth"])
    merged["bearer_token"] = str(merged.get("bearer_token") or "")
    merged["server_manager_synced"] = bool(merged.get("server_manager_synced", False))
    merged["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    with _LOCK:
        _atomic_write_hosting(path, merged)
    return merged


def get_effective_bearer_token(state_dir: Path | None = None, explicit_token: str = "") -> str:
    if (explicit_token or "").strip():
        return explicit_token.strip()
    env_tok = os.environ.get(TOKEN_ENV_VAR, "").strip()
    if env_tok:
        return env_tok
    return str(load_hosting_config(state_dir).get("bearer_token") or "").strip()


def verify_bearer_token(auth_header: str, expected_token: str) -> bool:
    if not expected_token:
        return False
    hdr = (auth_header or "").strip()
    if not hdr.lower().startswith("bearer "):
        return False
    supplied = hdr[7:].strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied, expected_token)


def _build_connect_instructions(
    *,
    mode: str,
    canonical_url: str,
    intranet_urls: list[str],
    auth_required: bool,
) -> dict[str, Any]:
    primary_lan = next((u for u in intranet_urls if u != canonical_url), canonical_url)
    if mode == "intranet":
        auth_header = "Authorization: Bearer <YOUR_BEARER_TOKEN>" if auth_required else "(none required)"
        curl_cmd = (
            f'curl -H "Authorization: Bearer <YOUR_BEARER_TOKEN>" {primary_lan.rstrip("/")}/api/v1/summary'
            if auth_required
            else f'curl {primary_lan.rstrip("/")}/api/v1/summary'
        )
        summary = (
            f"Intranet (LAN) access is enabled. Reach the Tyler Tech Court-Clerk Dashboard from another device on your "
            f"firm's private network via {canonical_url} (via Roshi Server Manager) or {primary_lan}."
        )
    else:
        auth_header = "Not required on local loopback"
        curl_cmd = f'curl {canonical_url.rstrip("/")}/api/v1/summary'
        summary = (
            f"Local-Only mode is active. Only this machine can access {canonical_url}. "
            f"Enable Intranet (LAN) mode to view your docket from a tablet or workstation on your private LAN."
        )
    return {
        "summary": summary,
        "canonical_url": canonical_url,
        "lan_urls": intranet_urls,
        "auth_header": auth_header,
        "curl_example": curl_cmd,
        "cli_commands": {
            "status": "roshi-tyler-tech-cli hosting status",
            "enable_intranet": "roshi-tyler-tech-cli hosting enable-intranet",
            "disable_intranet": "roshi-tyler-tech-cli hosting disable-intranet",
            "rotate_token": "roshi-tyler-tech-cli hosting rotate-token",
        },
        "notes": (
            "Bearer token authentication is enforced on all non-loopback requests when Intranet mode is active. "
            "Reveal the token only from the local machine's dashboard."
        ),
    }


def get_hosting_info(
    state_dir: Path | None = None,
    *,
    port: int = DEFAULT_PORT,
    local_hostname: str = LOCAL_HOSTNAME,
    server_manager_synced: bool | None = None,
) -> dict[str, Any]:
    """Return secret-safe hosting status (NEVER includes the raw bearer_token)."""
    cfg = load_hosting_config(state_dir)
    mode = cfg["mode"]
    intranet_enabled = mode == "intranet"
    hn = (local_hostname or LOCAL_HOSTNAME).strip().rstrip("/")
    canonical_url = f"https://{hn}/"
    lan_ips = detect_lan_ipv4_addresses()
    intranet_urls = [canonical_url] + [f"http://{ip}:{int(port)}/" for ip in lan_ips] if intranet_enabled else []
    token = get_effective_bearer_token(state_dir)
    require_auth = bool(cfg.get("require_auth", True))
    auth_required = bool(require_auth) if intranet_enabled else False
    synced = bool(cfg.get("server_manager_synced", False)) if server_manager_synced is None else bool(server_manager_synced)

    return {
        "service": SERVICE_ID,
        "mode": mode,
        "intranet_enabled": intranet_enabled,
        "bind_host": "0.0.0.0" if intranet_enabled else "127.0.0.1",
        "port": int(port),
        "local_hostname": hn,
        "canonical_url": canonical_url,
        "lan_ips": lan_ips,
        "intranet_urls": intranet_urls,
        "require_auth": require_auth,
        "auth_required": auth_required,
        "token_configured": bool(token),
        "token_preview": mask_token(token),
        "connect_instructions": _build_connect_instructions(
            mode=mode,
            canonical_url=canonical_url,
            intranet_urls=intranet_urls,
            auth_required=auth_required,
        ),
        "server_manager_synced": synced,
        "updated_at": cfg.get("updated_at") or "",
    }


def set_hosting_mode(
    mode: str = "local_only",
    *,
    require_auth: bool = True,
    rotate_token: bool = False,
    state_dir: Path | None = None,
    port: int = DEFAULT_PORT,
    local_hostname: str = LOCAL_HOSTNAME,
    sync_server_manager: bool = True,
) -> dict[str, Any]:
    """Persist hosting mode (atomic, 0600) and sync exposure policy to roshi-server-manager-mcp."""
    clean_mode = (mode or "local_only").strip().lower()
    if clean_mode not in ("local_only", "intranet"):
        raise ValueError(f"Invalid hosting mode '{mode}'. Expected 'local_only' or 'intranet'.")

    cfg = load_hosting_config(state_dir)
    cfg["mode"] = clean_mode
    cfg["require_auth"] = bool(require_auth)

    if rotate_token or (clean_mode == "intranet" and not cfg.get("bearer_token")):
        cfg["bearer_token"] = generate_bearer_token()

    bind_host = "0.0.0.0" if clean_mode == "intranet" else "127.0.0.1"
    hn = (local_hostname or LOCAL_HOSTNAME).strip().rstrip("/")
    synced = False
    if sync_server_manager:
        try:
            sm_res = register_with_server_manager(
                server_id=SERVICE_ID,
                name=SERVICE_NAME,
                local_hostname=hn,
                port=int(port),
                bind_host=bind_host,
                expected_exposure=clean_mode,
                health_url=f"https://{hn}/api/v1/health",
            )
            synced = bool(isinstance(sm_res, dict) and sm_res.get("registered"))
        except Exception:
            synced = False

    cfg["server_manager_synced"] = synced
    save_hosting_config(cfg, state_dir=state_dir)
    return get_hosting_info(
        state_dir=state_dir,
        port=port,
        local_hostname=hn,
        server_manager_synced=synced,
    )


def reveal_bearer_token(
    state_dir: Path | None = None,
    *,
    client_ip: str | None = "127.0.0.1",
    headers: Any = None,
    port: int = DEFAULT_PORT,
    local_hostname: str = LOCAL_HOSTNAME,
) -> dict[str, Any]:
    """Strictly loopback-only helper returning the raw bearer token alongside hosting info."""
    if not is_loopback_request(client_ip, headers):
        raise PermissionError("reveal_token is strictly restricted to loopback (local machine) requests.")
    info = get_hosting_info(state_dir=state_dir, port=port, local_hostname=local_hostname)
    info["bearer_token"] = get_effective_bearer_token(state_dir)
    return info


def handle_hosting_action(
    action: str = "status",
    *,
    require_auth: bool = True,
    state_dir: Path | None = None,
    port: int = DEFAULT_PORT,
    local_hostname: str = LOCAL_HOSTNAME,
    sync_server_manager: bool = True,
) -> dict[str, Any]:
    """Unified dispatcher for MCP tools, CLI subcommands, and HTTP API actions."""
    act = (action or "status").strip().lower().replace("-", "_")
    if act == "status":
        return get_hosting_info(state_dir=state_dir, port=port, local_hostname=local_hostname)
    if act == "enable_intranet":
        return set_hosting_mode(
            mode="intranet",
            require_auth=require_auth,
            rotate_token=False,
            state_dir=state_dir,
            port=port,
            local_hostname=local_hostname,
            sync_server_manager=sync_server_manager,
        )
    if act == "disable_intranet":
        return set_hosting_mode(
            mode="local_only",
            require_auth=require_auth,
            rotate_token=False,
            state_dir=state_dir,
            port=port,
            local_hostname=local_hostname,
            sync_server_manager=sync_server_manager,
        )
    if act == "rotate_token":
        cur = load_hosting_config(state_dir)
        return set_hosting_mode(
            mode=cur["mode"],
            require_auth=cur.get("require_auth", True),
            rotate_token=True,
            state_dir=state_dir,
            port=port,
            local_hostname=local_hostname,
            sync_server_manager=sync_server_manager,
        )
    raise ValueError(
        f"Unknown hosting action '{action}'. Use 'status', 'enable_intranet', 'disable_intranet', or 'rotate_token'."
    )
