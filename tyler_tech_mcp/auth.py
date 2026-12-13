"""Multi-account, multi-state credential vault, WS-Fed/Okta session manager, and persistent browser profiles.

SECURITY CONTRACT:
- Never log, return, or print raw passwords, session cookies, efspSession IDs, or JWTs in tool outputs.
- Credentials, cookies, and JWTs are encrypted at rest via `crypto.py` (Windows DPAPI on Windows,
  PBKDF2-HMAC-SHA256 + owner-only 0600 keyfile on POSIX) under `~/.roshi-tyler-tech-mcp/accounts/<slug>/`.
- Never bypass CAPTCHA or reCAPTCHA gates; when interactive verification is needed, present the
  visible browser window so the user can sign in directly.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT
from .config import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_PORTAL_CODE,
    ensure_private_dir,
    resolve_portal,
    tighten_file_permissions,
)
from .crypto import read_encrypted_file, write_encrypted_file
from .roshi_ecosystem import is_server_manager_running, register_with_server_manager


def slugify_account(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", (name or "").strip().lower()).strip("_.")
    return slug or "default"


def detect_system_browser_channel() -> tuple[str | None, str | None]:
    """Detect installed Chrome or Edge so Playwright doesn't require a large Chromium download."""
    candidates: list[tuple[str, list[str]]] = [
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
            "msedge",
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/usr/bin/microsoft-edge",
            ],
        ),
    ]
    for channel, paths in candidates:
        for p in paths:
            if Path(p).exists():
                return channel, p
    for cmd, channel in (("google-chrome", "chrome"), ("chrome", "chrome"), ("msedge", "msedge")):
        found = shutil.which(cmd)
        if found:
            return channel, found
    return None, None


def parse_cookie_header_string(
    cookie_header: str,
    domain: str = "california.tylertech.cloud",
) -> list[dict[str, Any]]:
    """Parse an HTTP `Cookie: a=b; c=d` header into Playwright/httpx cookie dicts."""
    out: list[dict[str, Any]] = []
    for chunk in cookie_header.split(";"):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        name, val = chunk.split("=", 1)
        name = name.strip()
        val = val.strip()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "value": val,
                "domain": domain,
                "path": "/",
                "secure": True,
                "httpOnly": False,
            }
        )
    return out


def is_tyler_portal_reachable(portal_base_url: str, timeout: float = 4.0) -> dict[str, Any]:
    """Quick connectivity check to `<portal_base_url>/api/auth/config`."""
    url = f"{portal_base_url.rstrip('/')}/api/auth/config"
    t0 = time.monotonic()
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "RoshiTylerTechMCP/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip().startswith("{") else {}
            return {
                "reachable": True,
                "status_code": resp.status,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                "use_okta": bool(data.get("useOkta", False)),
                "url": url,
            }
    except Exception as exc:
        return {
            "reachable": False,
            "error": str(exc),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "url": url,
        }


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


@dataclass
class AccountProfile:
    alias: str
    portal_code: str = DEFAULT_PORTAL_CODE
    portal_name: str = ""
    portal_origin: str = ""
    portal_base_url: str = ""
    idp_origin: str = ""
    research_url: str = ""
    email: str = ""
    user_id: str = ""
    full_name: str = ""
    firm_id: str = ""
    firm_name: str = ""
    is_individual: bool = False
    use_okta: bool = False
    has_valid_payment_accounts: bool | None = None
    has_valid_attorneys: bool | None = None
    csm_claims: list[str] = field(default_factory=list)
    has_stored_credentials: bool = False
    has_cookies: bool = False
    has_jwt: bool = False
    crypto_scheme: str = ""
    last_login_at: str = ""
    last_verified_at: str = ""
    created_at: str = field(default_factory=_now_iso)

    def ensure_portal_defaults(self) -> None:
        preset = resolve_portal(self.portal_code or DEFAULT_PORTAL_CODE, self.portal_base_url)
        self.portal_code = preset.code
        if not self.portal_name:
            self.portal_name = preset.name
        if not self.portal_origin:
            self.portal_origin = preset.origin
        if not self.portal_base_url:
            self.portal_base_url = preset.base_url
        if not self.idp_origin and preset.idp_origin:
            self.idp_origin = preset.idp_origin
        if not self.research_url and preset.research_url:
            self.research_url = preset.research_url

    @property
    def api_base(self) -> str:
        self.ensure_portal_defaults()
        return f"{self.portal_base_url.rstrip('/')}/api"

    @property
    def landing_url(self) -> str:
        self.ensure_portal_defaults()
        return f"{self.portal_base_url.rstrip('/')}/ui/landing"

    @property
    def dashboard_url(self) -> str:
        self.ensure_portal_defaults()
        return f"{self.portal_base_url.rstrip('/')}/ui/dashboard"

    @property
    def portal_host(self) -> str:
        self.ensure_portal_defaults()
        return (urllib.parse.urlparse(self.portal_origin).hostname or "california.tylertech.cloud").lower()

    def safe_dict(self) -> dict[str, Any]:
        """Return strictly secret-free account metadata safe for MCP tools, logs, and dashboards."""
        self.ensure_portal_defaults()
        return {
            "alias": self.alias,
            "portal_code": self.portal_code,
            "portal_name": self.portal_name,
            "portal_origin": self.portal_origin,
            "portal_base_url": self.portal_base_url,
            "idp_origin": self.idp_origin,
            "research_url": self.research_url,
            "email": self.email,
            "user_id": self.user_id,
            "full_name": self.full_name,
            "firm_id": self.firm_id,
            "firm_name": self.firm_name,
            "is_individual": self.is_individual,
            "use_okta": self.use_okta,
            "has_valid_payment_accounts": self.has_valid_payment_accounts,
            "has_valid_attorneys": self.has_valid_attorneys,
            "csm_claims_count": len(self.csm_claims),
            "has_stored_credentials": self.has_stored_credentials,
            "has_cookies": self.has_cookies,
            "has_jwt": self.has_jwt,
            "crypto_scheme": self.crypto_scheme,
            "last_login_at": self.last_login_at,
            "last_verified_at": self.last_verified_at,
            "created_at": self.created_at,
        }


class AccountStore:
    """Manages encrypted multi-account, multi-state Tyler Tech credentials, cookies, JWTs & browser profiles."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
        self.accounts_dir = self.config_dir / "accounts"
        self.default_file = self.config_dir / "default_account.txt"

    def account_dir(self, alias: str) -> Path:
        return self.accounts_dir / slugify_account(alias)

    def profile_path(self, alias: str) -> Path:
        return self.account_dir(alias) / "profile.json"

    def credentials_path(self, alias: str) -> Path:
        return self.account_dir(alias) / "credentials.enc"

    def cookies_path(self, alias: str) -> Path:
        return self.account_dir(alias) / "cookies.enc"

    def browser_profile_dir(self, alias: str) -> Path:
        return self.account_dir(alias) / "browser_profile"

    def get_default_alias(self) -> str:
        if self.default_file.exists():
            val = self.default_file.read_text(encoding="utf-8").strip()
            if val:
                return val
        accounts = self.list_accounts()
        return accounts[0].alias if accounts else "default"

    def set_default_alias(self, alias: str) -> str:
        slug = slugify_account(alias)
        ensure_private_dir(self.config_dir)
        self.default_file.write_text(slug + "\n", encoding="utf-8")
        tighten_file_permissions(self.default_file)
        return slug

    def list_accounts(self) -> list[AccountProfile]:
        if not self.accounts_dir.exists():
            return []
        out: list[AccountProfile] = []
        for child in sorted(self.accounts_dir.iterdir()):
            if not child.is_dir():
                continue
            prof = self._load_profile_from_dir(child)
            if prof is not None:
                out.append(prof)
        return out

    def _load_profile_from_dir(self, directory: Path) -> AccountProfile | None:
        pfile = directory / "profile.json"
        if not pfile.exists():
            return None
        try:
            raw = json.loads(pfile.read_text(encoding="utf-8"))
            prof = AccountProfile(
                alias=raw.get("alias") or directory.name,
                portal_code=raw.get("portal_code") or DEFAULT_PORTAL_CODE,
                portal_name=raw.get("portal_name") or "",
                portal_origin=raw.get("portal_origin") or "",
                portal_base_url=raw.get("portal_base_url") or "",
                idp_origin=raw.get("idp_origin") or "",
                research_url=raw.get("research_url") or "",
                email=raw.get("email") or "",
                user_id=raw.get("user_id") or "",
                full_name=raw.get("full_name") or "",
                firm_id=raw.get("firm_id") or "",
                firm_name=raw.get("firm_name") or "",
                is_individual=bool(raw.get("is_individual", False)),
                use_okta=bool(raw.get("use_okta", False)),
                has_valid_payment_accounts=raw.get("has_valid_payment_accounts"),
                has_valid_attorneys=raw.get("has_valid_attorneys"),
                csm_claims=list(raw.get("csm_claims") or []),
                has_stored_credentials=(directory / "credentials.enc").exists(),
                has_cookies=(directory / "cookies.enc").exists(),
                has_jwt=bool(raw.get("has_jwt", False)),
                crypto_scheme=raw.get("crypto_scheme") or "",
                last_login_at=raw.get("last_login_at") or "",
                last_verified_at=raw.get("last_verified_at") or "",
                created_at=raw.get("created_at") or _now_iso(),
            )
            prof.ensure_portal_defaults()
            return prof
        except Exception:
            return None

    def get_account(self, alias: str | None = None) -> AccountProfile:
        target = slugify_account(alias or self.get_default_alias())
        prof = self._load_profile_from_dir(self.account_dir(target))
        if prof is None:
            raise KeyError(
                f"Tyler Tech account {target!r} not found. Add it via `add_account`, "
                "`connect_account`, `open_account_setup`, or `roshi-tyler-tech-cli add-account`."
            )
        return prof

    def get_or_create_account(
        self,
        alias: str = "default",
        *,
        portal: str = "",
        portal_url: str = "",
    ) -> AccountProfile:
        slug = slugify_account(alias)
        existing = self._load_profile_from_dir(self.account_dir(slug))
        if existing is not None:
            if portal or portal_url:
                preset = resolve_portal(portal or existing.portal_code, portal_url)
                existing.portal_code = preset.code
                existing.portal_name = preset.name
                existing.portal_origin = preset.origin
                existing.portal_base_url = preset.base_url
                if preset.idp_origin:
                    existing.idp_origin = preset.idp_origin
                if preset.research_url:
                    existing.research_url = preset.research_url
                self.save_account(existing)
            return existing

        preset = resolve_portal(portal or DEFAULT_PORTAL_CODE, portal_url)
        prof = AccountProfile(
            alias=slug,
            portal_code=preset.code,
            portal_name=preset.name,
            portal_origin=preset.origin,
            portal_base_url=preset.base_url,
            idp_origin=preset.idp_origin,
            research_url=preset.research_url,
        )
        self.save_account(prof)
        if not self.default_file.exists():
            self.set_default_alias(slug)
        return prof

    def save_account(self, prof: AccountProfile) -> AccountProfile:
        prof.ensure_portal_defaults()
        adir = ensure_private_dir(self.account_dir(prof.alias))
        prof.has_stored_credentials = (adir / "credentials.enc").exists()
        prof.has_cookies = (adir / "cookies.enc").exists()
        payload = prof.safe_dict()
        payload["csm_claims"] = list(prof.csm_claims)
        pfile = adir / "profile.json"
        pfile.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tighten_file_permissions(pfile)
        return prof

    def remove_account(self, alias: str) -> bool:
        slug = slugify_account(alias)
        adir = self.account_dir(slug)
        if not adir.exists():
            return False
        shutil.rmtree(adir, ignore_errors=True)
        if self.default_file.exists() and self.default_file.read_text(encoding="utf-8").strip() == slug:
            remaining = self.list_accounts()
            if remaining:
                self.set_default_alias(remaining[0].alias)
            else:
                self.default_file.unlink(missing_ok=True)
        return True

    def save_credentials(
        self,
        alias: str,
        email: str,
        password: str,
        *,
        portal: str = "",
        portal_url: str = "",
    ) -> AccountProfile:
        prof = self.get_or_create_account(alias, portal=portal, portal_url=portal_url)
        prof.email = email.strip()
        scheme = write_encrypted_file(
            self.credentials_path(prof.alias),
            {"email": prof.email, "password": password, "updated_at": _now_iso()},
            config_dir=self.config_dir,
        )
        prof.has_stored_credentials = True
        prof.crypto_scheme = scheme
        return self.save_account(prof)

    def load_credentials(self, alias: str) -> tuple[str, str] | None:
        data = read_encrypted_file(self.credentials_path(alias), config_dir=self.config_dir)
        if not data:
            return None
        email = str(data.get("email") or "").strip()
        password = str(data.get("password") or "")
        if not email or not password:
            return None
        return email, password

    def save_session_bundle(
        self,
        alias: str,
        *,
        cookies: list[dict[str, Any]] | None = None,
        jwt: str | None = None,
        efsp_session: str | None = None,
    ) -> AccountProfile:
        prof = self.get_or_create_account(alias)
        existing = read_encrypted_file(self.cookies_path(prof.alias), config_dir=self.config_dir) or {}
        if cookies is not None:
            existing["cookies"] = cookies
        if jwt is not None:
            existing["jwt"] = jwt
        if efsp_session is not None:
            existing["efsp_session"] = efsp_session
        existing["updated_at"] = _now_iso()
        scheme = write_encrypted_file(
            self.cookies_path(prof.alias),
            existing,
            config_dir=self.config_dir,
        )
        prof.has_cookies = bool(existing.get("cookies"))
        prof.has_jwt = bool(existing.get("jwt"))
        prof.crypto_scheme = scheme
        prof.last_login_at = _now_iso()
        return self.save_account(prof)

    def save_cookies(self, alias: str, cookies: list[dict[str, Any]]) -> AccountProfile:
        return self.save_session_bundle(alias, cookies=cookies)

    def load_session_bundle(self, alias: str) -> dict[str, Any]:
        data = read_encrypted_file(self.cookies_path(alias), config_dir=self.config_dir)
        if not isinstance(data, dict):
            return {"cookies": [], "jwt": "", "efsp_session": ""}
        return {
            "cookies": list(data.get("cookies") or []),
            "jwt": str(data.get("jwt") or ""),
            "efsp_session": str(data.get("efsp_session") or ""),
            "updated_at": str(data.get("updated_at") or ""),
        }

    def load_cookies(self, alias: str) -> list[dict[str, Any]]:
        return list(self.load_session_bundle(alias).get("cookies") or [])

    def load_jwt(self, alias: str) -> str:
        return str(self.load_session_bundle(alias).get("jwt") or "")

    def import_cookie_header(
        self,
        alias: str,
        cookie_header: str,
        *,
        portal: str = "",
        portal_url: str = "",
        jwt: str = "",
    ) -> AccountProfile:
        prof = self.get_or_create_account(alias, portal=portal, portal_url=portal_url)
        cookies = parse_cookie_header_string(cookie_header, domain=prof.portal_host)
        if not cookies:
            raise ValueError("No valid cookies found in cookie header string.")
        return self.save_session_bundle(prof.alias, cookies=cookies, jwt=jwt or None)

    def login_via_browser(
        self,
        alias: str = "default",
        *,
        portal: str = "",
        portal_url: str = "",
        browser_id: str = "",
        mode: str = "live",
        headless: bool = False,
        use_stored_credentials: bool = False,
        timeout_seconds: int = 240,
    ) -> dict[str, Any]:
        """Connect to Tyler Tech OfsEfsp using the user's REAL signed-in Chrome profile (default).

        - `mode="live"` (default): Attaches via Roshi's Persistent Single-Approval CDP Bridge to the
          user's real Chrome (or preferred Chromium browser). If NO Chrome window is open, automatically
          spawns the user's real Chrome onto the Tyler Tech portal rather than failing.
        - `mode="dedicated"`: Opt-in isolated Playwright profile (`ignore_default_args=["--enable-automation",
          "--no-sandbox"]`, zero unsupported flags).
        - STRICT AUTH CONTRACT: NEVER saves or creates an account unless BOTH `/api/auth/claims` returns
          a non-empty `jwt` AND `/api/user/current` returns HTTP 200 with a real `userID` or `email`!
          An anonymous `efspSession` or HTTP 401 Unauthorized NEVER succeeds.
        """
        from .live_browser import (
            apply_agent_tab_indicator,
            clear_agent_tab_indicator,
            get_tyler_cdp_bridge,
            load_preferred_browser,
        )

        slug = slugify_account(alias)
        existing = self._load_profile_from_dir(self.account_dir(slug))
        preset = resolve_portal(portal or (existing.portal_code if existing else DEFAULT_PORTAL_CODE), portal_url or (existing.portal_base_url if existing else ""))
        target_dashboard = preset.dashboard_url
        target_landing = preset.landing_url
        target_api = preset.api_base
        target_host = (urllib.parse.urlparse(preset.origin).hostname or "california.tylertech.cloud").lower()
        eff_browser = (browser_id or load_preferred_browser(self.config_dir) or "chrome").strip().lower()
        creds = self.load_credentials(slug) if use_stored_credentials else None

        def _fetch_verified_session(page: Any) -> dict[str, Any] | None:
            """Return verified user + claims + firm ONLY when truly authenticated (HTTP 200 + real userID/email).

            IMPORTANT: Tyler OfsEfsp BFF endpoints authenticate via OWIN session cookies (`credentials: 'include'`).
            Sending an unrequested `Authorization: Bearer <jwt>` header can trigger HTTP 401 on WS-Fed OWIN portals,
            so we ALWAYS probe `/user/current` with cookies first and only fall back to Bearer JWT if needed.
            """
            if hasattr(page, "scripting_action"):
                try:
                    res = page.scripting_action("tyler_probe_session", {"api_base": target_api})
                    if isinstance(res, dict) and res.get("_authenticated") is True and res.get("user"):
                        return res
                    return None
                except Exception:
                    pass
            try:
                res = page.evaluate(
                    """async (apiBase) => {
                        const getJson = async (p, jwt) => {
                            try {
                                const hdrs = { 'Accept': 'application/json' };
                                if (jwt) hdrs['Authorization'] = 'Bearer ' + jwt;
                                const r = await fetch(apiBase + p, { credentials: 'include', headers: hdrs });
                                if (!r.ok) return { _status: r.status, _ok: false };
                                const body = await r.json();
                                return { _status: r.status, _ok: true, body };
                            } catch (e) { return { _status: 0, _ok: false }; }
                        };
                        const hasUserIdentity = (uRes) => {
                            if (!uRes || !uRes._ok || !uRes.body) return false;
                            const d = (uRes.body && typeof uRes.body.data === 'object' && uRes.body.data) ? uRes.body.data : uRes.body;
                            if (!d || typeof d !== 'object') return false;
                            return Boolean(d.userID || d.userId || d.email || d.Email || d.userName);
                        };

                        const claimsRes = await getJson('/auth/claims', '');
                        const jwt = (claimsRes._ok && claimsRes.body && claimsRes.body.jwt) ? String(claimsRes.body.jwt).trim() : '';

                        // 1. Try OWIN cookie-first auth (exact mechanism used by Tyler OfsEfsp Angular SPA)
                        let activeJwt = '';
                        let userRes = await getJson('/user/current', '');
                        if (!hasUserIdentity(userRes) && jwt) {
                            // 2. Fallback to Bearer JWT for Okta/token-gated portals
                            const bearerUser = await getJson('/user/current', jwt);
                            if (hasUserIdentity(bearerUser)) {
                                userRes = bearerUser;
                                activeJwt = jwt;
                            }
                        }
                        if (!hasUserIdentity(userRes)) {
                            return { _authenticated: false, _userStatus: userRes._status || 0, _claimsStatus: claimsRes._status || 0, _hasJwt: Boolean(jwt) };
                        }

                        const [firmRes, readyRes, researchRes, authCfgRes] = await Promise.all([
                            getJson('/firmdetails/get', activeJwt),
                            getJson('/dashboard/readiness', activeJwt),
                            getJson('/siteconfig/researchsite/', activeJwt),
                            getJson('/auth/config', activeJwt),
                        ]);
                        return {
                            _authenticated: true,
                            _authMode: activeJwt ? 'bearer_jwt' : 'owin_cookie',
                            claims: claimsRes._ok ? claimsRes.body : {},
                            user: userRes.body,
                            firm: firmRes._ok ? firmRes.body : null,
                            readiness: readyRes._ok ? readyRes.body : null,
                            research: researchRes._ok ? researchRes.body : null,
                            authConfig: authCfgRes._ok ? authCfgRes.body : null,
                        };
                    }""",
                    target_api,
                )
                if isinstance(res, dict) and res.get("_authenticated") is True and res.get("user"):
                    return res
                return None
            except Exception:
                return None

        def _persist_verified(context: Any, verified: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
            prof = self.get_or_create_account(slug, portal=preset.code, portal_url=portal_url)
            claims = verified["claims"]
            jwt_tok = str(claims.get("jwt") or "").strip()
            efsp_sess = str(claims.get("efspSession") or "").strip()
            csm = claims.get("csmClaims")
            if isinstance(csm, dict):
                prof.csm_claims = sorted(k for k, v in csm.items() if v)

            u = (verified.get("user") or {}).get("data") or {}
            if u.get("email"):
                prof.email = str(u["email"])
            if u.get("userID"):
                prof.user_id = str(u["userID"])
            full = " ".join(x for x in (u.get("firstName"), u.get("middleName"), u.get("lastName")) if x).strip()
            if full:
                prof.full_name = full

            f = (verified.get("firm") or {}).get("data") or {}
            if f.get("firmID"):
                prof.firm_id = str(f["firmID"])
            if f.get("firmName"):
                prof.firm_name = str(f["firmName"])
            if "isIndividual" in f:
                prof.is_individual = bool(f["isIndividual"])

            rd = verified.get("readiness") or {}
            if "hasValidPaymentAccounts" in rd:
                prof.has_valid_payment_accounts = bool(rd["hasValidPaymentAccounts"])
            if "hasValidAttorneys" in rd:
                prof.has_valid_attorneys = bool(rd["hasValidAttorneys"])

            rs = verified.get("research") or {}
            if rs.get("baseUrl"):
                prof.research_url = str(rs["baseUrl"]).rstrip("/")

            ac = verified.get("authConfig") or {}
            if "useOkta" in ac:
                prof.use_okta = bool(ac["useOkta"])

            # Capture domain-scoped cookies only
            all_cookies = context.cookies()
            scoped_cookies = [
                c
                for c in all_cookies
                if any(
                    dom in str(c.get("domain") or "").lower()
                    for dom in (target_host, "tylertech.cloud", "tylerhost.net")
                )
            ]
            prof.last_verified_at = _now_iso()
            self.save_account(prof)
            self.save_session_bundle(
                prof.alias,
                cookies=scoped_cookies or all_cookies,
                jwt=jwt_tok,
                efsp_session=efsp_sess,
            )
            return {
                "authenticated": True,
                "alias": prof.alias,
                "portal": prof.portal_code,
                "cookie_count": len(scoped_cookies or all_cookies),
                "jwt_captured": bool(jwt_tok),
                "account": self.get_account(prof.alias).safe_dict(),
                **extra,
            }

        def _wait_and_capture(page: Any, context: Any, extra: dict[str, Any]) -> dict[str, Any]:
            def _scan_all_portal_pages() -> tuple[Any, dict[str, Any] | None]:
                # Check primary page first, then any other open tab on target_host (handles login finishing in a new tab!)
                candidates = [page] + [pg for pg in getattr(context, "pages", []) if pg is not page]
                for pg in candidates:
                    try:
                        if target_host in (pg.url or "").lower():
                            v = _fetch_verified_session(pg)
                            if v:
                                return pg, v
                    except Exception:
                        continue
                return page, None

            apply_agent_tab_indicator(page, f"Checking {preset.name} session…", mode="active")
            active_page, verified = _scan_all_portal_pages()
            if not verified:
                apply_agent_tab_indicator(page, "Waiting for Tyler Tech sign-in…", mode="active")
                if target_host not in (page.url or "").lower():
                    try:
                        page.goto(target_dashboard, wait_until="domcontentloaded", timeout=45000)
                        time.sleep(1.5)
                        apply_agent_tab_indicator(page, "Waiting for Tyler Tech sign-in…", mode="active")
                    except Exception:
                        pass
                active_page, verified = _scan_all_portal_pages()

            if not verified:
                if creds:
                    email_val, pass_val = creds
                    try:
                        has_captcha = page.locator("iframe[src*='recaptcha'], .g-recaptcha").count() > 0
                        email_inp = page.locator("input[type='email'], input[name*='email' i], input[name*='user' i], #UserName, #username")
                        pass_inp = page.locator("input[type='password'], #Password, #password")
                        if email_inp.count() > 0 and pass_inp.count() > 0:
                            email_inp.first.fill(email_val)
                            pass_inp.first.fill(pass_val)
                            if not has_captcha:
                                submit_btn = page.locator("button[type='submit'], input[type='submit']")
                                if submit_btn.count() > 0:
                                    submit_btn.first.click()
                    except Exception:
                        pass

                deadline = time.monotonic() + max(15, int(timeout_seconds))
                while time.monotonic() < deadline:
                    active_page, verified = _scan_all_portal_pages()
                    if verified:
                        break
                    # Keep indicator alive across login redirects back to Tyler Tech
                    try:
                        if target_host in (page.url or "").lower():
                            apply_agent_tab_indicator(page, "Waiting for Tyler Tech sign-in…", mode="active")
                    except Exception:
                        pass
                    time.sleep(1.0)

            if not verified:
                clear_agent_tab_indicator(page)
                return {
                    "authenticated": False,
                    "alias": slug,
                    "portal": preset.code,
                    "error": (
                        "Tyler Tech returned Unauthorized or sign-in did not complete before timeout. "
                        "No account was added. Sign in inside your browser and retry."
                    ),
                    **extra,
                }

            apply_agent_tab_indicator(active_page, "Verified! Saving encrypted session…", mode="active")
            res = _persist_verified(context, verified, extra)
            clear_agent_tab_indicator(page)
            if active_page is not page:
                clear_agent_tab_indicator(active_page)
            return res

        # --- Primary Path: TWiN's Bridge MV3 Extension (silent cookie hydration first, then live tab), then CDP ---
        if (mode or "live").strip().lower() != "dedicated":
            try:
                from .twin_bridge_client import (
                    TwinBridgeClient,
                    TwinBridgeInstalledButUnavailableError,
                    TwinBridgeUnavailableError,
                    build_httpx_cookies,
                    ensure_twin_bridge_session,
                )

                tb_hint = (existing.email if existing and existing.email else "") or slug
                tb_sess = ensure_twin_bridge_session(
                    target_dashboard,
                    browser_id=eff_browser,
                    account_hint=tb_hint,
                    mcp_id="roshi-tyler-tech-mcp",
                    wake_if_closed=True,
                    raise_if_installed=True,
                )
                if tb_sess is not None:
                    tb_client = TwinBridgeClient(
                        mcp_id="roshi-tyler-tech-mcp",
                        session_id=str(tb_sess.get("session_id") or ""),
                        browser_id=str(tb_sess.get("browser") or tb_sess.get("browser_id") or eff_browser),
                        profile_directory=str(tb_sess.get("profile_directory") or ""),
                        account_hint=tb_hint,
                    )
                    try:
                        tb_cookies = tb_client.get_cookies(
                            domains=[target_host, "tylertech.cloud", "tylerhost.net", "odysseyfileandserve.com"],
                        )
                    except TwinBridgeUnavailableError:
                        tb_cookies = []
                    if tb_cookies:
                        try:
                            import httpx

                            def _has_user_identity(u_body: Any) -> bool:
                                if not isinstance(u_body, dict):
                                    return False
                                d = u_body.get("data") if isinstance(u_body.get("data"), dict) else u_body
                                if not isinstance(d, dict):
                                    return False
                                return bool(d.get("userID") or d.get("userId") or d.get("email") or d.get("Email") or d.get("userName"))

                            jar = build_httpx_cookies(tb_cookies)
                            with httpx.Client(
                                cookies=jar,
                                timeout=12.0,
                                follow_redirects=True,
                                headers={
                                    "Accept": "application/json",
                                    "User-Agent": (
                                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                        "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
                                    ),
                                },
                            ) as hc:
                                def _get_json(p: str, jwt_tok: str = "") -> dict[str, Any] | None:
                                    hdrs = {"Accept": "application/json"}
                                    if jwt_tok:
                                        hdrs["Authorization"] = f"Bearer {jwt_tok}"
                                    r = hc.get(f"{target_api}/{p.lstrip('/')}", headers=hdrs)
                                    if r.status_code != 200:
                                        return None
                                    try:
                                        body = r.json()
                                        return body if isinstance(body, dict) else None
                                    except Exception:
                                        return None

                                claims_body = _get_json("/auth/claims") or {}
                                jwt_tok = str(claims_body.get("jwt") or "").strip()
                                active_jwt = ""
                                user_body = _get_json("/user/current")
                                if not _has_user_identity(user_body) and jwt_tok:
                                    bearer_user = _get_json("/user/current", jwt_tok)
                                    if _has_user_identity(bearer_user):
                                        user_body = bearer_user
                                        active_jwt = jwt_tok
                                if _has_user_identity(user_body):
                                    verified_silent = {
                                        "claims": claims_body,
                                        "user": user_body,
                                        "firm": _get_json("/firmdetails/get", active_jwt),
                                        "readiness": _get_json("/dashboard/readiness", active_jwt),
                                        "research": _get_json("/siteconfig/researchsite/", active_jwt),
                                        "authConfig": _get_json("/auth/config", active_jwt),
                                    }

                                    class _SilentCookieCtx:
                                        @staticmethod
                                        def cookies() -> list[dict[str, Any]]:
                                            return list(tb_cookies)

                                    return _persist_verified(
                                        _SilentCookieCtx(),
                                        verified_silent,
                                        {
                                            "browser_mode": "twin_bridge_silent",
                                            "browser_id": str(tb_sess.get("browser_id") or eff_browser),
                                            "profile_directory": str(tb_sess.get("profile_directory") or ""),
                                        },
                                    )
                        except Exception:
                            pass

                    if not headless:
                        tb_ctx, tb_page, opened_new_tab = tb_client.open_context_and_page(
                            target_dashboard,
                            match_prefixes=[preset.origin],
                            activate=True,
                            service_name="Roshi Tyler Tech",
                            status_text=f"Checking {preset.name} session…",
                        )
                        try:
                            res = _wait_and_capture(
                                tb_page,
                                tb_ctx,
                                {
                                    "browser_mode": "twin_bridge",
                                    "browser_id": str(tb_sess.get("browser_id") or eff_browser),
                                    "profile_directory": str(tb_sess.get("profile_directory") or ""),
                                },
                            )
                            return res
                        finally:
                            try:
                                clear_agent_tab_indicator(tb_page)
                            except Exception:
                                pass
                            if opened_new_tab:
                                try:
                                    tb_page.close()
                                except Exception:
                                    pass
            except TwinBridgeInstalledButUnavailableError:
                raise
            except Exception:
                pass

            bridge = get_tyler_cdp_bridge()

            def _job(b: Any) -> dict[str, Any]:
                cdp_browser, meta = b._get_cdp_browser(browser_id=eff_browser, target_url=target_dashboard)
                contexts = cdp_browser.contexts
                if not contexts:
                    raise RuntimeError("Connected to Chrome via CDP but no loaded browser context was found.")
                ctx = contexts[0]
                # Reuse an already-open Tyler Tech tab in the user's real Chrome if present
                page = None
                opened_new_tab = False
                for pg in ctx.pages:
                    if target_host in (pg.url or "").lower():
                        page = pg
                        break
                if page is None:
                    page = ctx.new_page()
                    opened_new_tab = True
                    page.goto(target_dashboard, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(1.5)
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                res = _wait_and_capture(page, ctx, {"browser_mode": "live_chrome_cdp", "browser_id": eff_browser, **meta})
                # Never leave an extra about:blank or redundant tab behind; never close user's real Chrome!
                if opened_new_tab and res.get("authenticated"):
                    try:
                        if page.url == "about:blank":
                            page.close()
                    except Exception:
                        pass
                return res

            try:
                return bridge.execute(_job, timeout=float(timeout_seconds) + 30.0)
            except ConnectionError as exc:
                try:
                    payload = json.loads(str(exc))
                    return {"authenticated": False, "alias": slug, "portal": preset.code, **payload}
                except Exception:
                    return {"authenticated": False, "alias": slug, "portal": preset.code, "error": str(exc)}

        # --- Secondary Opt-In Path: Dedicated Zero-Flag Persistent Playwright Profile ---
        from playwright.sync_api import sync_playwright

        user_data_dir = ensure_private_dir(self.browser_profile_dir(slug))
        channel, _ = detect_system_browser_channel()
        with sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "user_data_dir": str(user_data_dir),
                "headless": headless,
                "viewport": {"width": 1280, "height": 880},
                "ignore_default_args": ["--enable-automation", "--no-sandbox"],
            }
            if channel:
                launch_kwargs["channel"] = channel
            context = p.chromium.launch_persistent_context(**launch_kwargs)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(target_landing, wait_until="domcontentloaded", timeout=45000)
                time.sleep(1.5)
                return _wait_and_capture(page, context, {"browser_mode": "dedicated_profile"})
            finally:
                try:
                    context.close()
                except Exception:
                    pass


def _is_local_dashboard_up(port: int = DEFAULT_DASHBOARD_PORT) -> bool:
    url = f"http://127.0.0.1:{int(port)}/api/v1/health"
    try:
        req = urllib.request.Request(url, method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=0.4) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_dashboard_daemon_running(port: int = DEFAULT_DASHBOARD_PORT) -> bool:
    """Start the local Tyler Tech Court-Clerk Dashboard daemon detached if not already running."""
    if _is_local_dashboard_up(port):
        return True
    try:
        register_with_server_manager(port=port)
    except Exception:
        pass
    pkg_root = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = pkg_root + (os.pathsep + existing_pp if existing_pp else "")
    cmd = [sys.executable, "-m", "tyler_tech_mcp.cli", "dashboard", "--host", "127.0.0.1", "--port", str(port)]
    popen_kwargs: dict[str, Any] = {
        "env": env,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        popen_kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **popen_kwargs)
    except Exception:
        return False
    for _ in range(30):
        if _is_local_dashboard_up(port):
            return True
        time.sleep(0.15)
    return _is_local_dashboard_up(port)
