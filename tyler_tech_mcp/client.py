"""Direct fast JSON HTTP client for Tyler Technologies Odyssey File & Serve (OfsEfsp).

Uses verified live REST/BFF endpoints under `https://<portal>.tylertech.cloud/OfsEfsp/api/*`,
authenticating with DPAPI-encrypted session cookies plus automatic JWT hydration from
`GET /OfsEfsp/api/auth/claims`.

Concurrency safety:
- Provides per-account `account_wizard_lock(alias)` to serialize stateful Playwright wizard
  operations and browser re-authentication per account.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import threading
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx

from .auth import AccountProfile, AccountStore, slugify_account
from .parsers import (
    parse_bookmarks,
    parse_case_search_response,
    parse_config_items,
    parse_envelope_details,
    parse_filing_codes,
    parse_history_response,
    parse_location_extended_config,
    parse_payment_accounts,
    parse_service_contacts,
    parse_templates,
)

_ACCOUNT_LOCKS_GUARD = threading.Lock()
_ACCOUNT_LOCKS: dict[str, threading.RLock] = {}


@contextmanager
def account_wizard_lock(alias: str) -> Iterator[None]:
    """Serialize stateful browser/wizard operations for a single Tyler Tech account."""
    slug = slugify_account(alias)
    with _ACCOUNT_LOCKS_GUARD:
        lock = _ACCOUNT_LOCKS.get(slug)
        if lock is None:
            lock = threading.RLock()
            _ACCOUNT_LOCKS[slug] = lock
    with lock:
        yield


class TylerAuthError(PermissionError):
    """Raised when the Tyler Tech session is missing or expired."""


class TylerApiError(RuntimeError):
    """Raised when a Tyler Tech OfsEfsp API endpoint returns an unexpected error."""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _extract_filename_from_cd(content_disposition: str, fallback: str) -> str:
    if content_disposition:
        m = re.search(r"filename\*=UTF-8''([^;]+)", content_disposition, flags=re.I)
        if m:
            return urllib.parse.unquote(m.group(1)).strip().strip('"')
        m2 = re.search(r'filename="?([^";]+)"?', content_disposition, flags=re.I)
        if m2:
            cand = m2.group(1).strip()
            if cand and cand.lower() != "downloadresource.ashx":
                return cand
    return fallback


class TylerTechClient:
    """Fast httpx JSON client for any Tyler Technologies OfsEfsp state portal."""

    def __init__(
        self,
        *,
        store: AccountStore | None = None,
        alias: str | None = None,
        auto_refresh: bool = True,
        timeout: float = 30.0,
    ) -> None:
        self.store = store or AccountStore()
        self.alias = slugify_account(alias or self.store.get_default_alias())
        self.profile: AccountProfile = self.store.get_account(self.alias)
        self.auto_refresh = auto_refresh
        self.timeout = timeout
        self._jwt: str = ""
        self._client = self._build_client()

    def _build_client(self) -> httpx.Client:
        bundle = self.store.load_session_bundle(self.alias)
        self._jwt = bundle.get("jwt") or ""
        jar = httpx.Cookies()
        for c in bundle.get("cookies") or []:
            name = c.get("name")
            val = c.get("value")
            if not name or val is None:
                continue
            domain = c.get("domain") or self.profile.portal_host
            path = c.get("path") or "/"
            try:
                jar.set(name, str(val), domain=domain, path=path)
            except Exception:
                jar.set(name, str(val))
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Referer": self.profile.dashboard_url,
            "Origin": self.profile.portal_origin,
        }
        # OfsEfsp WS-Fed OWIN portals authenticate via session cookies (`credentials: 'include'`);
        # only attach Bearer JWT upfront on Okta-based portals (otherwise retry with Bearer on 401).
        if self._jwt and self.profile.use_okta:
            headers["Authorization"] = f"Bearer {self._jwt}"
        return httpx.Client(
            cookies=jar,
            headers=headers,
            follow_redirects=False,
            timeout=self.timeout,
        )

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def __enter__(self) -> "TylerTechClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _persist_response_cookies(self) -> None:
        """Persist sliding OWIN/session Set-Cookie updates back into the encrypted vault."""
        try:
            existing = self.store.load_session_bundle(self.alias)
            by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
            for c in existing.get("cookies") or []:
                key = (str(c.get("domain") or self.profile.portal_host), str(c.get("path") or "/"), str(c.get("name") or ""))
                by_key[key] = dict(c)
            changed = False
            for c in self._client.cookies.jar:
                dom = c.domain or self.profile.portal_host
                path = c.path or "/"
                key = (dom, path, c.name)
                prev = by_key.get(key)
                if not prev or prev.get("value") != c.value:
                    by_key[key] = {
                        "name": c.name,
                        "value": c.value,
                        "domain": dom,
                        "path": path,
                        "secure": bool(c.secure),
                        "expires": c.expires,
                    }
                    changed = True
            if changed:
                self.store.save_session_bundle(
                    self.alias,
                    cookies=list(by_key.values()),
                    jwt=self._jwt or None,
                )
        except Exception:
            pass

    def _is_auth_redirect(self, resp: httpx.Response) -> bool:
        if resp.status_code in (401, 403):
            return True
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = (resp.headers.get("location") or "").lower()
            if any(k in loc for k in ("wsfed", "idp", "login", "signin", "okta", "/ui/landing")):
                return True
        ct = (resp.headers.get("content-type") or "").lower()
        if "text/html" in ct and any(k in (resp.text[:512] or "").lower() for k in ("wsignin1.0", "sign in", "ws-federation")):
            return True
        return False

    def _refresh_jwt_from_claims(self) -> bool:
        try:
            resp = self._client.get(f"{self.profile.api_base}/auth/claims")
            if resp.status_code == 200 and resp.headers.get("content-type", "").lower().startswith("application/json"):
                data = resp.json()
                jwt_tok = str(data.get("jwt") or "")
                efsp_sess = str(data.get("efspSession") or "")
                if jwt_tok:
                    self._jwt = jwt_tok
                    self._client.headers["Authorization"] = f"Bearer {jwt_tok}"
                    self.store.save_session_bundle(
                        self.alias,
                        jwt=jwt_tok,
                        efsp_session=efsp_sess or None,
                    )
                    return True
        except Exception:
            pass
        return False

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        allow_retry: bool = True,
    ) -> Any:
        url = path if path.startswith("http") else f"{self.profile.api_base}/{path.lstrip('/')}"
        resp = self._client.request(method, url, params=params, json=json_body)
        if self._is_auth_redirect(resp):
            if allow_retry and self._refresh_jwt_from_claims():
                return self._request_json(method, path, params=params, json_body=json_body, allow_retry=False)
            has_creds = bool(self.store.load_credentials(self.alias))
            can_tb = False
            if allow_retry and self.auto_refresh and not has_creds:
                try:
                    from .twin_bridge_client import ensure_twin_bridge_session

                    can_tb = (
                        ensure_twin_bridge_session(
                            self.profile.dashboard_url,
                            account_hint=self.profile.email or self.alias,
                            mcp_id="roshi-tyler-tech-mcp",
                            wake_if_closed=False,
                        )
                        is not None
                    )
                except Exception:
                    can_tb = False
            if allow_retry and self.auto_refresh and (has_creds or can_tb):
                with account_wizard_lock(self.alias):
                    login_res = self.store.login_via_browser(
                        self.alias,
                        headless=True,
                        use_stored_credentials=has_creds,
                        timeout_seconds=45,
                    )
                if login_res.get("authenticated"):
                    self.close()
                    self._client = self._build_client()
                    return self._request_json(method, path, params=params, json_body=json_body, allow_retry=False)
            raise TylerAuthError(
                f"Tyler Tech session for '{self.alias}' ({self.profile.portal_code}) expired or is unauthenticated. "
                "Re-authenticate with `connect_account(account=..., mode='browser')` or `open_account_setup`."
            )
        if resp.status_code >= 400:
            raise TylerApiError(f"Tyler Tech API {method} {path} failed with HTTP {resp.status_code}: {resp.text[:300]}")
        self._persist_response_cookies()
        if not resp.content:
            return {}
        try:
            return resp.json()
        except Exception:
            return {"raw_text": resp.text}

    # --- Auth, Session & Feature Config ---

    def ping_session(self) -> dict[str, Any]:
        """Lightweight keep-alive ping that refreshes sliding OWIN cookies & JWT."""
        claims = self._request_json("GET", "/auth/claims", allow_retry=False)
        jwt_tok = str(claims.get("jwt") or "") if isinstance(claims, dict) else ""
        if jwt_tok:
            self._jwt = jwt_tok
            self._client.headers["Authorization"] = f"Bearer {jwt_tok}"
            self.store.save_session_bundle(
                self.alias,
                jwt=jwt_tok,
                efsp_session=str(claims.get("efspSession") or "") or None,
            )
        notif = False
        try:
            notif = bool(self._request_json("GET", "/notifications", allow_retry=False))
        except Exception:
            pass
        self._persist_response_cookies()
        return {
            "alive": bool(jwt_tok or (isinstance(claims, dict) and claims.get("efspSession"))),
            "has_notifications": notif,
            "portal": self.profile.portal_code,
            "checked_at": _now_iso(),
        }

    def verify_session(self) -> dict[str, Any]:
        """Verify live session and refresh account profile metadata (user, firm, readiness, re:Search)."""
        try:
            claims = self._request_json("GET", "/auth/claims")
            if not isinstance(claims, dict):
                claims = {}
            user_resp = self._request_json("GET", "/user/current")
            u = (user_resp.get("data") if isinstance(user_resp, dict) else None) or {}
            if not (u.get("userID") or u.get("userId") or u.get("email")):
                return {"authenticated": False, "alias": self.alias, "portal": self.profile.portal_code}

            jwt_tok = str(claims.get("jwt") or "")
            if jwt_tok:
                self._jwt = jwt_tok
                self.store.save_session_bundle(
                    self.alias,
                    jwt=jwt_tok,
                    efsp_session=str(claims.get("efspSession") or "") or None,
                )

            csm = claims.get("csmClaims")
            if isinstance(csm, dict):
                self.profile.csm_claims = sorted(k for k, v in csm.items() if v)

            firm_resp = self._request_json("GET", "/firmdetails/get")
            readiness = self._request_json("GET", "/dashboard/readiness")
            try:
                research = self._request_json("GET", "/siteconfig/researchsite/")
            except Exception:
                research = {}
            if u.get("email"):
                self.profile.email = str(u["email"])
            if u.get("userID"):
                self.profile.user_id = str(u["userID"])
            full = " ".join(x for x in (u.get("firstName"), u.get("middleName"), u.get("lastName")) if x).strip()
            if full:
                self.profile.full_name = full

            f = (firm_resp.get("data") if isinstance(firm_resp, dict) else None) or {}
            if f.get("firmID"):
                self.profile.firm_id = str(f["firmID"])
            if f.get("firmName"):
                self.profile.firm_name = str(f["firmName"])
            if "isIndividual" in f:
                self.profile.is_individual = bool(f["isIndividual"])

            if isinstance(readiness, dict):
                if "hasValidPaymentAccounts" in readiness:
                    self.profile.has_valid_payment_accounts = bool(readiness["hasValidPaymentAccounts"])
                if "hasValidAttorneys" in readiness:
                    self.profile.has_valid_attorneys = bool(readiness["hasValidAttorneys"])

            if isinstance(research, dict) and research.get("baseUrl"):
                self.profile.research_url = str(research["baseUrl"]).rstrip("/")

            self.profile.last_verified_at = _now_iso()
            self.store.save_account(self.profile)
            return {
                "authenticated": True,
                "alias": self.alias,
                "portal": self.profile.portal_code,
                "account": self.profile.safe_dict(),
                "readiness": {
                    "has_valid_payment_accounts": self.profile.has_valid_payment_accounts,
                    "has_valid_attorneys": self.profile.has_valid_attorneys,
                    "is_attorney_required": bool(readiness.get("isAttorneyRequired", False)) if isinstance(readiness, dict) else False,
                },
            }
        except TylerAuthError as exc:
            return {"authenticated": False, "alias": self.alias, "portal": self.profile.portal_code, "error": str(exc)}
        except Exception as exc:
            return {"authenticated": False, "alias": self.alias, "portal": self.profile.portal_code, "error": str(exc)}

    def get_site_features(self) -> dict[str, Any]:
        """Fetch live Tyler portal feature flags, bulk limits, omnibar apps, and cancellation window."""
        features = self._request_json("GET", "/siteconfig/enablefeature")
        omnibar = {}
        bulk = {}
        cancel = {}
        try:
            omnibar = self._request_json("GET", "/omnibar/config")
        except Exception:
            pass
        try:
            bulk = self._request_json("GET", "/siteconfig/bulkfiling")
        except Exception:
            pass
        try:
            cancel = self._request_json("GET", "/siteconfig/requestcancellation")
        except Exception:
            pass
        return {
            "portal": self.profile.portal_code,
            "features": features if isinstance(features, dict) else {},
            "omnibar": omnibar if isinstance(omnibar, dict) else {},
            "bulk_filing": bulk if isinstance(bulk, dict) else {},
            "cancellation": cancel if isinstance(cancel, dict) else {},
        }

    # --- Filing History, Drafts & Envelope Details ---

    def get_filing_history(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        location: str = "",
        status: str = "",
        case_number: str = "",
        envelope_id: str = "",
        date_from: str = "",
        date_to: str = "",
        sort: str = "NewestToOldest",
    ) -> dict[str, Any]:
        """Query `POST /api/filinghistory/filing/history` with native Tyler filters."""
        body: dict[str, Any] = {
            "pageNumber": max(1, int(page)),
            "pageSize": max(1, min(200, int(page_size))),
            "sortBy": sort or "NewestToOldest",
        }
        if location:
            body["location"] = location
        if status:
            body["status"] = status
        if case_number:
            body["caseNumber"] = case_number
        if envelope_id:
            body["envelopeId"] = envelope_id
        if date_from:
            body["fromDate"] = date_from
        if date_to:
            body["toDate"] = date_to
        raw = self._request_json("POST", "/filinghistory/filing/history", json_body=body)
        return parse_history_response(raw, portal_code=self.profile.portal_code)

    def get_widget_envelopes(self) -> dict[str, Any]:
        raw = self._request_json("GET", "/filinghistory/filing/widget/envelopes")
        return parse_history_response(raw, portal_code=self.profile.portal_code)

    def get_drafts(self, *, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        """Query `POST /api/filinghistory/filing/drafts`."""
        body = {
            "pageNumber": max(1, int(page)),
            "pageSize": max(1, min(200, int(page_size))),
            "sortBy": "NewestToOldest",
        }
        raw = self._request_json("POST", "/filinghistory/filing/drafts", json_body=body)
        return parse_history_response(raw, portal_code=self.profile.portal_code, default_status="Draft")

    def get_envelope_details(
        self,
        envelope_id: str,
        *,
        envelope_key: str = "",
        include_parties: bool = True,
    ) -> dict[str, Any]:
        """Fetch full envelope details via live Tyler `GET /api/envelope/details/{key}/{efmId}`."""
        zero_guid = "00000000-0000-0000-0000-000000000000"
        ek = (envelope_key or "").strip() or zero_guid
        eid = str(envelope_id or "").strip()
        if eid:
            raw = self._request_json("GET", f"/envelope/details/{ek}/{eid}")
        elif ek and ek != zero_guid:
            raw = self._request_json("GET", f"/envelope/details/{ek}")
        else:
            raise ValueError("envelope_id or envelope_key is required for get_envelope_details.")
        parties_raw = None
        eff_key = (
            envelope_key
            or (raw.get("envelope", {}).get("envelopeKey") if isinstance(raw, dict) and isinstance(raw.get("envelope"), dict) else "")
        )
        if include_parties and eff_key and eff_key != zero_guid:
            try:
                parties_raw = self._request_json("GET", f"/parties/all/get/{eff_key}")
            except Exception:
                parties_raw = None
        return parse_envelope_details(raw, parties_payload=parties_raw, portal_code=self.profile.portal_code)

    def download_document(
        self,
        doc_payload: dict[str, Any] | str,
        dest_dir: Path,
        *,
        fallback_filename: str = "document.pdf",
        suggested_name: str = "",
    ) -> dict[str, Any]:
        """Download an Original or File-Stamped document via `POST /api/document/download` with SHA-256."""
        url = f"{self.profile.api_base}/document/download"
        # Live Tyler OfsEfsp expects JSON.stringify(hashString) with Accept: application/octet-stream
        payload: Any = doc_payload
        if isinstance(doc_payload, dict):
            h = doc_payload.get("transmittedHash") or doc_payload.get("originalHash") or doc_payload.get("hash")
            if h:
                payload = str(h)
        resp = self._client.post(url, json=payload, headers={"Accept": "application/octet-stream"})
        if self._is_auth_redirect(resp):
            if self._refresh_jwt_from_claims():
                resp = self._client.post(url, json=payload)
            else:
                raise TylerAuthError("Tyler Tech session expired during document download.")
        if resp.status_code >= 400:
            raise TylerApiError(f"Document download failed with HTTP {resp.status_code}")

        content = resp.content
        cd = resp.headers.get("content-disposition") or ""
        ct = resp.headers.get("content-type") or "application/pdf"
        eff_fallback = suggested_name or fallback_filename
        fname = _extract_filename_from_cd(cd, eff_fallback)
        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", fname).strip("._") or eff_fallback
        if not safe_name.lower().endswith(".pdf") and content[:4] == b"%PDF":
            safe_name += ".pdf"

        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / safe_name
        dest_path.write_bytes(content)
        sha256 = hashlib.sha256(content).hexdigest()
        return {
            "filename": safe_name,
            "path": str(dest_path),
            "local_path": str(dest_path),
            "sha256": sha256,
            "size_bytes": len(content),
            "content_type": ct,
            "is_pdf": content[:4] == b"%PDF",
            "downloaded_at": _now_iso(),
        }

    # --- Court Rules, Case Search, Service Contacts, Templates, Bookmarks, Payment Accounts ---

    def get_locations(self, *, initial_only: bool = False) -> list[dict[str, Any]]:
        path = "/config/location/simple/initial/" if initial_only else "/config/location/simple"
        raw = self._request_json("GET", path)
        if isinstance(raw, list):
            return raw
        if isinstance(raw, dict):
            return list(raw.get("data") or raw.get("locations") or [])
        return []

    def _first_config_ok(self, paths: list[str], *, params: dict[str, Any] | None = None) -> Any:
        for path in paths:
            try:
                res = self._request_json("GET", path, params=params)
                if res:
                    return res
            except Exception:
                continue
        return []

    def get_filing_codes(
        self,
        location_code: str,
        *,
        case_category: str = "",
        case_type_id: str = "",
        is_initial: bool = False,
        search: str = "",
        no_fee_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Query live court Filing Codes (`/api/config/filingcode/...`), highlighting Fee vs No-Fee codes."""
        loc = urllib.parse.quote(location_code, safe=":")
        flag = "true" if is_initial else "false"
        candidates: list[str] = []
        if case_category and case_type_id:
            cat = urllib.parse.quote(str(case_category))
            ct = urllib.parse.quote(str(case_type_id))
            candidates.extend(
                [
                    f"/config/filingcode/{loc}/{cat}/{ct}/{flag}",
                    f"/config/filingcode/{loc}/{ct}/{flag}",
                ]
            )
        elif case_type_id:
            ct = urllib.parse.quote(str(case_type_id))
            candidates.append(f"/config/filingcode/{loc}/{ct}/{flag}")
        candidates.extend([f"/config/filingcode/{loc}/{flag}", f"/config/filingcode/{loc}"])
        raw = self._first_config_ok(candidates)
        return parse_filing_codes(raw, search=search, no_fee_only=no_fee_only)

    def get_document_types(
        self,
        location_code: str,
        *,
        filing_code: str = "",
        search: str = "",
    ) -> list[dict[str, Any]]:
        """Query valid Lead Document / Attachment document types & security labels (`/api/config/documenttype/...`)."""
        loc = urllib.parse.quote(location_code, safe=":")
        candidates = []
        if filing_code:
            fc = urllib.parse.quote(str(filing_code))
            candidates.append(f"/config/documenttype/{loc}/{fc}")
        candidates.append(f"/config/documenttype/{loc}")
        raw = self._first_config_ok(candidates)
        return parse_config_items(raw, search=search)

    def get_optional_services(
        self,
        location_code: str,
        *,
        filing_code: str = "",
        search: str = "",
    ) -> list[dict[str, Any]]:
        """Query court Optional Services & fees (`/api/config/optionalservice/...`)."""
        loc = urllib.parse.quote(location_code, safe=":")
        candidates = []
        if filing_code:
            fc = urllib.parse.quote(str(filing_code))
            candidates.append(f"/config/optionalservice/{loc}/{fc}")
        candidates.append(f"/config/optionalservice/{loc}")
        raw = self._first_config_ok(candidates)
        return parse_config_items(raw, search=search)

    def get_party_types(
        self,
        location_code: str,
        *,
        case_type_id: str = "",
        is_initial: bool = False,
        search: str = "",
    ) -> list[dict[str, Any]]:
        """Query valid Party Types/Roles for a court & case type (`/api/config/partytype/...`)."""
        loc = urllib.parse.quote(location_code, safe=":")
        flag = "true" if is_initial else "false"
        candidates = []
        if case_type_id:
            ct = urllib.parse.quote(str(case_type_id))
            candidates.extend([f"/config/partytype/{loc}/{ct}/{flag}", f"/config/partytype/{loc}/{ct}"])
        candidates.append(f"/config/partytype/{loc}")
        raw = self._first_config_ok(candidates)
        return parse_config_items(raw, search=search)

    def get_location_rules(
        self,
        location_code: str,
        *,
        case_category: str = "",
        case_type_id: str = "",
        filing_code: str = "",
        is_initial: bool = False,
        service_codes: str = "",
        search: str = "",
        no_fee_only: bool = False,
        include_catalog: bool = True,
    ) -> dict[str, Any]:
        """Query live court rules, attachment limits, case types, categories, filing codes (Fee vs No-Fee), document types, optional services & party types."""
        loc = urllib.parse.quote(location_code, safe=":")
        ext_cfg = self._request_json("GET", f"/config/location/extendedconfig/{loc}")
        policy_raw = {}
        try:
            policy_raw = self._request_json("GET", f"/envelope/getLocationPolicy/{loc}")
        except Exception:
            pass
        case_types = []
        try:
            ct_raw = self._request_json("GET", f"/config/casetype/{loc}")
            case_types = ct_raw if isinstance(ct_raw, list) else list((ct_raw or {}).get("data") or [])
        except Exception:
            pass
        categories = []
        if case_type_id:
            try:
                cat_raw = self._request_json(
                    "GET",
                    f"/config/casecategory/{loc}/{urllib.parse.quote(str(case_type_id))}/{'true' if is_initial else 'false'}",
                )
                categories = cat_raw if isinstance(cat_raw, list) else list((cat_raw or {}).get("data") or [])
            except Exception:
                pass
        service_types = []
        if service_codes:
            try:
                st_raw = self._request_json("GET", f"/config/servicetype/{loc}", params={"codes": service_codes})
                service_types = st_raw if isinstance(st_raw, list) else list((st_raw or {}).get("data") or [])
            except Exception:
                pass
        case_number_format = ""
        try:
            fmt_raw = self._request_json("GET", f"/content/court/Efile.CaseSearch/CaseNumberFormat/{loc}")
            items = fmt_raw.get("response") if isinstance(fmt_raw, dict) else []
            if isinstance(items, list) and items:
                case_number_format = str(items[0].get("content") or "")
        except Exception:
            pass

        filing_codes: list[dict[str, Any]] = []
        document_types: list[dict[str, Any]] = []
        optional_services: list[dict[str, Any]] = []
        party_types: list[dict[str, Any]] = []
        if include_catalog:
            filing_codes = self.get_filing_codes(
                location_code,
                case_category=case_category,
                case_type_id=case_type_id,
                is_initial=is_initial,
                search=search,
                no_fee_only=no_fee_only,
            )
            document_types = self.get_document_types(location_code, filing_code=filing_code, search=search)
            optional_services = self.get_optional_services(location_code, filing_code=filing_code, search=search)
            party_types = self.get_party_types(location_code, case_type_id=case_type_id, is_initial=is_initial)

        return {
            "portal": self.profile.portal_code,
            "location_code": location_code,
            "rules": parse_location_extended_config(ext_cfg, policy_raw),
            "case_types_count": len(case_types),
            "case_types": case_types[:150],
            "case_categories": categories[:150],
            "filing_codes_count": len(filing_codes),
            "no_fee_filing_codes_count": sum(1 for fc in filing_codes if fc.get("is_no_fee")),
            "filing_codes": filing_codes[:200],
            "document_types": document_types[:100],
            "optional_services": optional_services[:100],
            "party_types": party_types[:100],
            "service_types": service_types[:100],
            "case_number_format_hint": case_number_format,
        }

    def search_cases(
        self,
        *,
        location: str,
        case_number: str = "",
        first_name: str = "",
        last_name: str = "",
        business_name: str = "",
        is_entity: bool = False,
    ) -> dict[str, Any]:
        """Search live court cases via `POST /api/case/search`."""
        body: dict[str, Any] = {"location": location}
        if case_number:
            body["caseNumber"] = case_number.strip()
        elif is_entity or business_name:
            body["businessName"] = (business_name or last_name).strip()
            body["isEntity"] = True
        else:
            body["firstName"] = first_name.strip()
            body["lastName"] = last_name.strip()
            body["isEntity"] = False
        raw = self._request_json("POST", "/case/search", json_body=body)
        return parse_case_search_response(raw if isinstance(raw, dict) else {})

    def get_service_contacts(
        self,
        *,
        first_name: str = "",
        last_name: str = "",
        email: str = "",
    ) -> list[dict[str, Any]]:
        body: dict[str, Any] = {}
        if first_name:
            body["firstName"] = first_name
        if last_name:
            body["lastName"] = last_name
        if email:
            body["email"] = email
        raw = self._request_json("POST", "/serviceContact/firm-public/get/", json_body=body)
        return parse_service_contacts(raw)

    def get_payment_accounts(self) -> dict[str, Any]:
        raw = self._request_json("GET", "/paymentaccount/all")
        supports_drawdown = False
        try:
            supports_drawdown = bool(self._request_json("GET", "/paymentaccount/supportsdrawdown"))
        except Exception:
            pass
        accounts = parse_payment_accounts(raw)
        return {
            "count": len(accounts),
            "supports_drawdown": supports_drawdown,
            "waiver_count": sum(1 for a in accounts if a.get("is_waiver")),
            "accounts": accounts,
        }

    def get_templates(self, *, name: str = "", favorites_only: bool = False) -> list[dict[str, Any]]:
        body: dict[str, Any] = {}
        if name:
            body["name"] = name
        if favorites_only:
            body["isFavorite"] = True
        raw = self._request_json("POST", "/template/filter/get/", json_body=body)
        return parse_templates(raw)

    def get_bookmarks(self) -> list[dict[str, Any]]:
        raw = self._request_json("POST", "/bookmark/filter/get/", json_body={})
        return parse_bookmarks(raw)
