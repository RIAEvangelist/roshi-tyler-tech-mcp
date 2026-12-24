"""Roshi's Tyler Tech MCP Server (FastMCP / MCP 2.x stdio).

Provides programmatic multi-state Tyler Technologies Odyssey File & Serve (OfsEfsp) court eFiling,
eService, Copy Envelope refiling, live Case Search, Service Contacts, Filing Templates, Bookmarks,
Masked Payment & Fee Waiver Accounts, real-time court clerk rejection monitoring, SHA-256
file-stamped conformed-copy vaulting, local GPU/CPU-capped PDF-to-Markdown OCR, calibrated local
Decisions search, and Roshi/TWiN ecosystem integration for Hermes, Antigravity, Claude Code,
Codex, and any MCP client.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - compatibility with mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .auth import AccountStore, detect_system_browser_channel
from .client import TylerTechClient
from .config import DEFAULT_EXPORTS_DIR, DEFAULT_PORTAL_CODE, TYLER_PORTALS, resolve_portal
from .converter import (
    ConversionConfig,
    convert_pdf_to_markdown,
    converter_doctor,
    download_and_convert_vault_documents,
    verify_vault_markdown,
)
from .crypto import active_crypto_backend
from .dashboard import get_dashboard_singleton
from .decisions import decisions_search_documents as _decisions_search_impl
from .decisions import discover_local_decision_models
from .desktop_app import open_dashboard_window
from .heartbeat import get_heartbeat_singleton, inspect_cookie_metadata, load_heartbeat_config, save_heartbeat_config
from .hosting import default_state_dir as hosting_state_dir, handle_hosting_action
from .policy import PolicyStore
from .roshi_ecosystem import ecosystem_status, self_heal_registration_async
from .setup_window import get_desktop_session_info, open_setup_window
from .vault import DocketVault
from .watcher import WatchRuleStore, delta_probe_envelopes, sync_and_evaluate_watches
from .wizard import TylerEnvelopeWizard

mcp = _MCPServer(
    SERVICE_ID,
    instructions=(
        "Roshi's Tyler Tech MCP manages multi-state Tyler Technologies Odyssey File & Serve (OfsEfsp) "
        "court eFiling, eService, Copy Envelope refiling, court case search, service contacts, "
        "filing templates, fee waivers, clerk rejection monitoring, local court PDF-to-Markdown OCR, "
        "calibrated local Decisions search, and a SHA-256 conformed-copy vault. Always preview envelope "
        "submissions with mode='dry_run' or mode='save_draft' unless the user explicitly confirmed live "
        "submission (mode='submit', dry_run=False, confirm_submit=True). Never expose passwords, cookies, "
        "JWTs, or raw payment numbers, and never bypass CAPTCHAs."
    ),
)


def _stores() -> tuple[AccountStore, DocketVault, PolicyStore, WatchRuleStore, TylerEnvelopeWizard]:
    store = AccountStore()
    vault = DocketVault()
    policy = PolicyStore(store.config_dir)
    rules = WatchRuleStore(store.config_dir)
    wizard = TylerEnvelopeWizard(store=store, policy_store=policy, vault_dir=vault.vault_dir)
    return store, vault, policy, rules, wizard


# --- 1. Diagnostics, Portals & Account Management ---


@mcp.tool()
def tyler_tech_doctor() -> dict[str, Any]:
    """Run full diagnostics across multi-state accounts, browser detection, DPAPI encryption, OCR engine, vault, policy, heartbeat, dashboard & Roshi ecosystem."""
    store, vault, policy_store, rule_store, _ = _stores()
    channel, browser_exe = detect_system_browser_channel()
    playwright_ok = True
    try:
        import playwright  # noqa: F401
    except ImportError:
        playwright_ok = False
    dash = get_dashboard_singleton()
    return {
        "service": SERVICE_ID,
        "name": SERVICE_NAME,
        "version": __version__,
        "canonical_hostname": CANONICAL_HOSTNAME,
        "dashboard_url": f"{CANONICAL_URL}/",
        "default_port": DEFAULT_DASHBOARD_PORT,
        "supported_portal_count": len(TYLER_PORTALS),
        "default_portal": DEFAULT_PORTAL_CODE,
        "config_dir": str(store.config_dir),
        "vault_dir": str(vault.vault_dir),
        "exports_dir": str(DEFAULT_EXPORTS_DIR),
        "crypto_backend": active_crypto_backend(),
        "desktop_session": get_desktop_session_info(),
        "playwright_installed": playwright_ok,
        "system_browser": {"channel": channel, "executable": browser_exe or ""},
        "converter": converter_doctor(),
        "decision_models": discover_local_decision_models(),
        "accounts": [a.safe_dict() for a in store.list_accounts()],
        "default_account": store.get_default_alias(),
        "vault_stats": vault.stats(),
        "watch_rule_count": len(rule_store.list_rules()),
        "policy": policy_store.load().to_dict(),
        "heartbeat": get_heartbeat_singleton().status(),
        "dashboard": dash.status(),
        "ecosystem": ecosystem_status(),
    }


@mcp.tool()
def list_portals() -> dict[str, Any]:
    """List all built-in Tyler Technologies Odyssey File & Serve (OfsEfsp) state portal presets (plus custom URL support)."""
    return {
        "default_portal": DEFAULT_PORTAL_CODE,
        "count": len(TYLER_PORTALS),
        "portals": [p.to_dict() for p in TYLER_PORTALS.values()],
        "custom_url_note": "You can also pass any custom Tyler portal URL like 'https://<state>.tylertech.cloud/OfsEfsp' as `portal_url`.",
    }


@mcp.tool()
def list_accounts() -> dict[str, Any]:
    """List all configured Tyler Tech accounts (safe metadata only — zero passwords, cookies, or JWTs)."""
    store, _, _, _, _ = _stores()
    return {
        "default_account": store.get_default_alias(),
        "accounts": [a.safe_dict() for a in store.list_accounts()],
    }


@mcp.tool()
def add_account(
    account: str = "default",
    portal: str = DEFAULT_PORTAL_CODE,
    portal_url: str = "",
    email: str = "",
    password: str = "",
    mode: str = "browser",
    verify_login: bool = True,
    headless: bool = False,
    set_as_default: bool = True,
) -> dict[str, Any]:
    """Add a Tyler Tech account for any state portal (`california`, `texas`, `illinois`, etc., or custom URL).

    - Default `mode='browser'` launches Chrome/Edge on `<portal>/OfsEfsp/ui/landing` with an isolated
      persistent profile (recommended for WS-Federation / Okta / reCAPTCHA / MFA without putting
      passwords into chat).
    - `mode='credentials'` encrypts email/password at rest via Windows DPAPI or 0600 keyfile.
    """
    store, _, _, _, _ = _stores()
    preset = resolve_portal(portal, portal_url)
    mode_l = (mode or "browser").strip().lower()
    if mode_l == "auto":
        mode_l = "credentials" if (email and password) else "browser"

    result: dict[str, Any] = {"mode": mode_l, "portal": preset.to_dict()}
    if mode_l == "credentials":
        if not email or not password:
            raise ValueError("Both email and password are required for mode='credentials'.")
        prof = store.save_credentials(account, email, password, portal=preset.code, portal_url=portal_url)
        result["credentials_stored"] = True
        result["crypto_scheme"] = prof.crypto_scheme
        if set_as_default:
            store.set_default_alias(prof.alias)
        if verify_login:
            result["login"] = store.login_via_browser(prof.alias, headless=headless, use_stored_credentials=True)
            if result["login"].get("authenticated"):
                with TylerTechClient(store=store, alias=prof.alias, auto_refresh=False) as client:
                    result["verified"] = client.verify_session()
        result["account"] = store.get_account(prof.alias).safe_dict()
        return result

    prof = store.get_or_create_account(account, portal=preset.code, portal_url=portal_url)
    if email:
        prof.email = email.strip()
        store.save_account(prof)
    if set_as_default:
        store.set_default_alias(prof.alias)
    if verify_login:
        result["login"] = store.login_via_browser(prof.alias, headless=headless, use_stored_credentials=False)
    result["account"] = store.get_account(prof.alias).safe_dict()
    return result


@mcp.tool()
def remove_account(account: str, confirm_delete: bool = False) -> dict[str, Any]:
    """Remove a configured Tyler Tech account's local credentials/profile (never deletes vaulted court PDFs)."""
    if not confirm_delete:
        return {"removed": False, "confirm_required": True, "message": "Pass confirm_delete=True to remove local account credentials."}
    store, _, _, _, _ = _stores()
    return {"removed": store.remove_account(account), "account": account}


@mcp.tool()
def set_default_account(account: str) -> dict[str, Any]:
    """Set the default Tyler Tech account alias."""
    store, _, _, _, _ = _stores()
    prof = store.get_account(account)
    store.set_default_alias(prof.alias)
    return {"default_account": prof.alias, "account": prof.safe_dict()}


@mcp.tool()
def store_credentials(
    account: str = "default",
    email: str = "",
    password: str = "",
    portal: str = DEFAULT_PORTAL_CODE,
    portal_url: str = "",
    verify_login: bool = False,
) -> dict[str, Any]:
    """Store encrypted Tyler Tech credentials locally (DPAPI / 0600 vault; never returned in logs)."""
    return add_account(
        account=account,
        portal=portal,
        portal_url=portal_url,
        email=email,
        password=password,
        mode="credentials",
        verify_login=verify_login,
    )


@mcp.tool()
def connect_account(
    account: str = "default",
    portal: str = "",
    portal_url: str = "",
    mode: str = "live",
    browser_id: str = "",
    cookie_header: str = "",
    jwt: str = "",
    timeout_seconds: int = 240,
) -> dict[str, Any]:
    """Connect or refresh a Tyler Tech account using the user's real Chrome profile (default `mode='live'`, auto-spawning Chrome if closed), dedicated profile (`mode='dedicated'`), or imported Cookie header."""
    store, _, _, _, _ = _stores()
    mode_l = (mode or "live").strip().lower()
    if mode_l == "cookies":
        if not cookie_header.strip():
            raise ValueError("`cookie_header` is required when mode='cookies'.")
        prof = store.import_cookie_header(account, cookie_header, portal=portal, portal_url=portal_url, jwt=jwt)
        with TylerTechClient(store=store, alias=prof.alias, auto_refresh=False) as client:
            verified = client.verify_session()
        if not verified.get("authenticated"):
            store.remove_account(prof.alias)
            return {"mode": "cookies", "authenticated": False, "verified": verified, "error": "Imported cookies returned Unauthorized; account not saved."}
        return {"mode": "cookies", "authenticated": True, "verified": verified, "account": store.get_account(prof.alias).safe_dict()}
    return store.login_via_browser(
        account,
        portal=portal,
        portal_url=portal_url,
        browser_id=browser_id,
        mode="dedicated" if mode_l == "dedicated" else "live",
        headless=False,
        use_stored_credentials=bool(mode_l == "credentials"),
        timeout_seconds=timeout_seconds,
    )


@mcp.tool()
def open_account_setup(account: str = "default", portal: str = DEFAULT_PORTAL_CODE) -> dict[str, Any]:
    """Open the local Tyler Tech Account Access Setup UI so the user can connect privately outside AI chat."""
    return open_setup_window(account=account, portal=portal)


# --- 2. Docket Monitoring, Envelopes & Conformed-Copy Vault ---


@mcp.tool()
def sync_docket(
    account: str = "",
    page_size: int = 50,
    max_pages: int = 3,
    fetch_details: bool = True,
    download_conformed_docs: bool = True,
    download_originals: bool = False,
    sync_extras: bool = True,
) -> dict[str, Any]:
    """Sync envelopes, filings, clerk reviewer comments, drafts, templates, bookmarks, service contacts, payment accounts & SHA-256 conformed copies."""
    store, vault, policy_store, rule_store, _ = _stores()
    get_heartbeat_singleton().record_activity()
    return sync_and_evaluate_watches(
        store=store,
        vault=vault,
        policy_store=policy_store,
        rule_store=rule_store,
        account=account,
        page_size=page_size,
        max_pages=max_pages,
        fetch_details=fetch_details,
        download_conformed_docs=download_conformed_docs,
        download_originals=download_originals,
        sync_extras=sync_extras,
    )


@mcp.tool()
def list_envelopes(
    account: str = "",
    portal: str = "",
    status: str = "",
    case_number: str = "",
    location: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """List vaulted Tyler Tech envelopes with nested filings, clerk rejection comments, and Copy Envelope status."""
    _, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    rows = vault.list_envelopes(
        account_alias=account,
        portal_code=portal,
        status=status,
        case_number=case_number,
        location=location,
        limit=limit,
    )
    filtered = [
        policy.redact_obj(r)
        for r in rows
        if not policy.is_ignored(
            account=str(r.get("account_alias") or ""),
            portal=str(r.get("portal_code") or ""),
            case_number=str(r.get("case_number") or ""),
            envelope_id=str(r.get("envelope_id") or ""),
        )
    ]
    return {"count": len(filtered), "envelopes": filtered}


@mcp.tool()
def get_envelope_details(
    envelope_id: str,
    account: str = "",
    refresh_live: bool = False,
) -> dict[str, Any]:
    """Retrieve complete envelope details, filings, exact Court Clerk Reviewer Comments, eService recipients, status history, and vaulted documents."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    policy.assert_allowed(account=account, envelope_id=envelope_id)

    if refresh_live:
        alias = account or store.get_default_alias()
        with TylerTechClient(store=store, alias=alias) as client:
            det = client.get_envelope_details(envelope_id)
            vault.upsert_envelope(det, account_alias=alias)
    env = vault.get_envelope(envelope_id)
    if not env:
        return {"found": False, "envelope_id": envelope_id}
    policy.assert_allowed(
        account=str(env.get("account_alias") or ""),
        portal=str(env.get("portal_code") or ""),
        case_number=str(env.get("case_number") or ""),
        envelope_id=str(env.get("envelope_id") or ""),
    )
    return {"found": True, "envelope": policy.redact_obj(env)}


@mcp.tool()
def search_docket(query: str, limit: int = 25) -> dict[str, Any]:
    """Full-text SQLite FTS5 search across all vaulted Tyler Tech envelopes, filings, case titles, and clerk rejection comments."""
    _, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    hits = vault.search_docket(query, limit=limit)
    safe_hits = [
        policy.redact_obj(h)
        for h in hits
        if not policy.is_ignored(
            portal=str(h.get("portal_code") or ""),
            case_number=str(h.get("case_number") or ""),
            envelope_id=str(h.get("envelope_id") or ""),
        )
    ]
    return {"query": query, "count": len(safe_hits), "results": safe_hits}


@mcp.tool()
def download_envelope_documents(
    envelope_id: str,
    account: str = "",
    include_originals: bool = True,
) -> dict[str, Any]:
    """Download File-Stamped conformed copies (and optional Original documents) for an envelope with SHA-256 verification."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    alias = account or store.get_default_alias()
    policy.assert_allowed(account=alias, envelope_id=envelope_id)
    downloaded: list[dict[str, Any]] = []
    with TylerTechClient(store=store, alias=alias) as client:
        det = client.get_envelope_details(envelope_id)
        policy.assert_allowed(
            account=alias,
            portal=str(det.get("portal_code") or ""),
            case_number=str(det.get("case_number") or ""),
            envelope_id=envelope_id,
        )
        vault.upsert_envelope(det, account_alias=alias)
        cn = str(det.get("case_number") or "")
        for f in det.get("filings") or []:
            for doc in f.get("documents") or []:
                is_stamped = bool(doc.get("is_stamped"))
                if not is_stamped and not include_originals:
                    continue
                cat = "file_stamped" if is_stamped else "original"
                dest = vault.envelope_storage_dir(cn, envelope_id, subdir=cat)
                dl = client.download_document(
                    doc.get("download_payload") or {"documentId": doc.get("doc_id")},
                    dest,
                    fallback_filename=doc.get("filename") or f"{envelope_id}_{cat}.pdf",
                )
                vault.record_document(
                    envelope_id=envelope_id,
                    doc_id=str(doc.get("doc_id") or dl["filename"]),
                    category=cat,
                    title=str(doc.get("title") or f.get("description") or ""),
                    filename=dl["filename"],
                    doc_status=str(f.get("status") or det.get("status") or ""),
                    local_path=dl["local_path"],
                    sha256=dl["sha256"],
                    size_bytes=dl["size_bytes"],
                    content_type=dl["content_type"],
                    downloaded_at=dl["downloaded_at"],
                )
                downloaded.append({"category": cat, **dl})
    return {"envelope_id": envelope_id, "downloaded_count": len(downloaded), "documents": downloaded}


@mcp.tool()
def export_docket(fmt: str = "markdown", case_number: str = "") -> dict[str, Any]:
    """Export the local Tyler Tech docket to Markdown, CSV, or JSON under `~/TylerTechExports/`."""
    _, vault, policy_store, _, _ = _stores()
    if case_number:
        policy_store.load().assert_allowed(case_number=case_number)
    return vault.export_docket(fmt=fmt, case_number=case_number)


# --- 3. Cases, Bookmarks, Drafts, Templates, Service Contacts, Payment/Waiver Accounts & Court Rules ---


@mcp.tool()
def search_court_cases(
    location: str,
    case_number: str = "",
    first_name: str = "",
    last_name: str = "",
    business_name: str = "",
    is_entity: bool = False,
    account: str = "",
) -> dict[str, Any]:
    """Search live court cases via Tyler Tech's `POST /api/case/search` by case number or party name."""
    store, _, policy_store, _, _ = _stores()
    alias = account or store.get_default_alias()
    policy_store.load().assert_allowed(account=alias, case_number=case_number)
    with TylerTechClient(store=store, alias=alias) as client:
        return client.search_cases(
            location=location,
            case_number=case_number,
            first_name=first_name,
            last_name=last_name,
            business_name=business_name,
            is_entity=is_entity,
        )


@mcp.tool()
def list_cases_and_bookmarks(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List vaulted cases summary and Tyler Tech bookmarked cases."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    if refresh_live:
        alias = account or store.get_default_alias()
        with TylerTechClient(store=store, alias=alias) as client:
            bms = client.get_bookmarks()
            vault.upsert_bookmarks(bms, account_alias=alias, portal_code=client.profile.portal_code)
    cases = [c for c in vault.list_cases_summary() if not policy.is_ignored(case_number=str(c.get("case_number") or ""))]
    bookmarks = [b for b in vault.list_bookmarks() if not policy.is_ignored(case_number=str(b.get("case_number") or ""))]
    return {"cases": cases, "bookmarks": bookmarks}


@mcp.tool()
def list_drafts(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List active Tyler Tech filing drafts (synced locally or refreshed live from `/api/filinghistory/filing/drafts`)."""
    store, vault, _, _, _ = _stores()
    if refresh_live:
        alias = account or store.get_default_alias()
        with TylerTechClient(store=store, alias=alias) as client:
            res = client.get_drafts()
            vault.upsert_drafts(res.get("envelopes") or [], account_alias=alias, portal_code=client.profile.portal_code)
    drafts = vault.list_drafts(account_alias=account)
    return {"count": len(drafts), "drafts": drafts}


@mcp.tool()
def list_templates(account: str = "", favorites_only: bool = False, refresh_live: bool = False) -> dict[str, Any]:
    """List reusable Tyler Tech filing templates (and favorites)."""
    store, vault, _, _, _ = _stores()
    if refresh_live:
        alias = account or store.get_default_alias()
        with TylerTechClient(store=store, alias=alias) as client:
            items = client.get_templates(favorites_only=favorites_only)
            vault.upsert_templates(items, account_alias=alias, portal_code=client.profile.portal_code)
    items = vault.list_templates(favorites_only=favorites_only)
    return {"count": len(items), "templates": items}


@mcp.tool()
def list_service_contacts(
    query: str = "",
    account: str = "",
    refresh_live: bool = False,
) -> dict[str, Any]:
    """List firm & public Tyler Tech Service Contacts (eService & Mail Service eligibility)."""
    store, vault, _, _, _ = _stores()
    if refresh_live:
        alias = account or store.get_default_alias()
        with TylerTechClient(store=store, alias=alias) as client:
            items = client.get_service_contacts()
            vault.upsert_service_contacts(items, account_alias=alias, portal_code=client.profile.portal_code)
    items = vault.list_service_contacts(query=query)
    return {"count": len(items), "service_contacts": items}


@mcp.tool()
def list_payment_accounts(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List masked Payment Accounts and Fee Waiver accounts (NEVER returns raw card or bank numbers)."""
    store, vault, _, _, _ = _stores()
    if refresh_live:
        alias = account or store.get_default_alias()
        with TylerTechClient(store=store, alias=alias) as client:
            res = client.get_payment_accounts()
            vault.upsert_payment_accounts(res.get("accounts") or [], account_alias=alias, portal_code=client.profile.portal_code)
            return res
    accts = vault.list_payment_accounts()
    return {"count": len(accts), "waiver_count": sum(1 for a in accts if a.get("is_waiver")), "accounts": accts}


@mcp.tool()
def lookup_court_filing_rules(
    location_code: str = "",
    case_category: str = "",
    case_type_id: str = "",
    filing_code: str = "",
    is_initial: bool = False,
    service_codes: str = "",
    search: str = "",
    no_fee_only: bool = False,
    include_catalog: bool = True,
    initial_only: bool = False,
    account: str = "",
) -> dict[str, Any]:
    """Query live Tyler Tech court locations, extended rules (25MB/35MB limits, redaction, waivers, eService), case types, categories, Filing Codes (with Fee vs No-Fee flags), Document Types, Optional Services & Party Types."""
    store, _, _, _, _ = _stores()
    alias = account or store.get_default_alias()
    with TylerTechClient(store=store, alias=alias) as client:
        if not location_code.strip():
            locs = client.get_locations(initial_only=initial_only)
            return {"portal": client.profile.portal_code, "count": len(locs), "locations": locs}
        return client.get_location_rules(
            location_code,
            case_category=case_category,
            case_type_id=case_type_id,
            filing_code=filing_code,
            is_initial=is_initial,
            service_codes=service_codes,
            search=search,
            no_fee_only=no_fee_only,
            include_catalog=include_catalog,
        )


@mcp.tool()
def get_billing_summary(case_number: str = "") -> dict[str, Any]:
    """Summarize vaulted Tyler Tech filing fees, fee-waiver envelopes, and masked payment accounts."""
    _, vault, policy_store, _, _ = _stores()
    if case_number:
        policy_store.load().assert_allowed(case_number=case_number)
    return vault.billing_summary(case_number=case_number)


# --- 4. Draft-First Court Filing, eService & Copy-Envelope Refiling ---


@mcp.tool()
def create_filing_envelope(
    court_location: str,
    case_number: str = "",
    is_initial: bool = False,
    case_category: str = "",
    case_type: str = "",
    filings: list[dict[str, Any]] | None = None,
    filing_code: str = "",
    filing_type: str = "eFile and Serve",
    filing_description: str = "",
    lead_document_path: str = "",
    lead_document_description: str = "",
    lead_document_security: str = "Public",
    attachment_paths: list[str] | None = None,
    optional_services: list[dict[str, Any]] | None = None,
    service_recipient_emails: list[str] | None = None,
    mail_service: bool = False,
    administrative_copy_email: str = "",
    courtesy_copy_email: str = "",
    preliminary_copy_email: str = "",
    comments_to_court: str = "",
    client_ref: str = "",
    payment_account_name: str = "",
    party_responsible_for_fees: str = "",
    filing_attorney: str = "",
    use_fee_waiver: bool = False,
    fee_mode: str = "standard",
    fee_exemption_basis: str = "",
    estimated_fee_usd: float | None = None,
    accept_submission_agreements: bool = False,
    account: str = "",
    mode: str = "dry_run",
    dry_run: bool = True,
    confirm_submit: bool = False,
    headless: bool = False,
) -> dict[str, Any]:
    """Prepare, validate (`mode='dry_run'`), stage as a Tyler Tech draft (`mode='save_draft', dry_run=False`), or submit a multi-filing court envelope with full document labeling, security/confidentiality, and No-Fee/Waiver handling."""
    _, _, _, _, wizard = _stores()
    return wizard.create_filing_envelope(
        account=account,
        court_location=court_location,
        case_number=case_number,
        is_initial=is_initial,
        case_category=case_category,
        case_type=case_type,
        filings=filings,
        filing_code=filing_code,
        filing_type=filing_type,
        filing_description=filing_description,
        lead_document_path=lead_document_path,
        lead_document_description=lead_document_description,
        lead_document_security=lead_document_security,
        attachment_paths=attachment_paths,
        optional_services=optional_services,
        service_recipient_emails=service_recipient_emails,
        mail_service=mail_service,
        administrative_copy_email=administrative_copy_email,
        courtesy_copy_email=courtesy_copy_email,
        preliminary_copy_email=preliminary_copy_email,
        comments_to_court=comments_to_court,
        client_ref=client_ref,
        payment_account_name=payment_account_name,
        party_responsible_for_fees=party_responsible_for_fees,
        filing_attorney=filing_attorney,
        use_fee_waiver=use_fee_waiver,
        fee_mode=fee_mode,
        fee_exemption_basis=fee_exemption_basis,
        estimated_fee_usd=estimated_fee_usd,
        accept_submission_agreements=accept_submission_agreements,
        mode=mode,
        dry_run=dry_run,
        confirm_submit=confirm_submit,
        headless=headless,
    )


@mcp.tool()
def create_waiver_payment_account(
    account_name: str = "Fee Waiver",
    account: str = "",
    dry_run: bool = True,
    headless: bool = False,
) -> dict[str, Any]:
    """Create a Tyler Tech `Waiver` Payment Account under My Payment Account (required on Step 5 Fees for court fee waivers, concurrent FW-001/FW-003 filings, or statutory fee exemptions)."""
    _, _, _, _, wizard = _stores()
    return wizard.create_waiver_payment_account(
        account_name=account_name,
        account=account,
        dry_run=dry_run,
        headless=headless,
    )


@mcp.tool()
def create_eservice_envelope(
    court_location: str,
    case_number: str,
    lead_document_path: str,
    service_recipient_emails: list[str],
    filing_description: str = "Electronic Service",
    comments_to_court: str = "",
    account: str = "",
    mode: str = "dry_run",
    dry_run: bool = True,
    confirm_submit: bool = False,
    headless: bool = False,
) -> dict[str, Any]:
    """Prepare, validate, stage as Draft, or submit a standalone `Service Only` eService envelope."""
    _, _, _, _, wizard = _stores()
    return wizard.create_eservice_envelope(
        account=account,
        court_location=court_location,
        case_number=case_number,
        lead_document_path=lead_document_path,
        service_recipient_emails=service_recipient_emails,
        filing_description=filing_description,
        comments_to_court=comments_to_court,
        mode=mode,
        dry_run=dry_run,
        confirm_submit=confirm_submit,
        headless=headless,
    )


@mcp.tool()
def copy_rejected_envelope(
    envelope_id: str,
    replacement_document_paths: list[str] | None = None,
    comments_to_court: str = "",
    account: str = "",
    mode: str = "dry_run",
    dry_run: bool = True,
    confirm_submit: bool = False,
    headless: bool = False,
) -> dict[str, Any]:
    """Invoke Tyler Tech's native **Copy Envelope** workflow for a Rejected / Returned For Correction envelope."""
    _, _, _, _, wizard = _stores()
    return wizard.copy_rejected_envelope(
        envelope_id=envelope_id,
        account=account,
        replacement_document_paths=replacement_document_paths,
        comments_to_court=comments_to_court,
        mode=mode,
        dry_run=dry_run,
        confirm_submit=confirm_submit,
        headless=headless,
    )


# --- 5. Local Court PDF-to-Markdown OCR & Calibrated Decisions Search ---


@mcp.tool()
def download_and_convert_docket(
    account: str = "",
    case_number: str = "",
    envelope_ids: list[str] | None = None,
    include_filed: bool = True,
    include_returned: bool = True,
    download_missing: bool = False,
    convert_to_markdown: bool = True,
    engine: str = "auto",
    resource_profile: str = "balanced",
    limit_docs: int = 0,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Batch-convert vaulted Tyler Tech court PDFs into clean Markdown + page-level FTS5 index under strict CPU/RAM resource guardrails."""
    store, vault, policy_store, _, _ = _stores()
    client = None
    if download_missing:
        alias = account or store.get_default_alias()
        client = TylerTechClient(store=store, alias=alias)
    try:
        return download_and_convert_vault_documents(
            client=client,
            vault=vault,
            policy_store=policy_store,
            include_filed=include_filed,
            include_returned=include_returned,
            download_missing=download_missing,
            convert_to_markdown=convert_to_markdown,
            case_number=case_number,
            order_ids=envelope_ids,
            engine=engine,
            resource_profile=resource_profile,
            limit_docs=limit_docs,
            overwrite=overwrite,
        )
    finally:
        if client is not None:
            client.close()


@mcp.tool()
def convert_court_pdf(
    pdf_path: str,
    output_dir: str = "",
    engine: str = "auto",
    render_dpi: int = 200,
    ocr_all_pages: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Convert any local court PDF into clean Markdown with court stamp extraction & checkbox detection."""
    src = Path(pdf_path).expanduser().resolve()
    out = Path(output_dir).expanduser().resolve() if output_dir else src.parent
    cfg = ConversionConfig(engine=engine, render_dpi=render_dpi, ocr_all_pages=ocr_all_pages)
    return convert_pdf_to_markdown(src, out, config=cfg, overwrite=overwrite)


@mcp.tool()
def verify_markdown_vault(case_number: str = "", limit: int = 0) -> dict[str, Any]:
    """Audit coverage and fidelity of all converted court PDFs in the local Tyler Tech Markdown vault."""
    _, vault, _, _, _ = _stores()
    return verify_vault_markdown(vault, case_number=case_number, limit=limit)


@mcp.tool()
def decisions_search_documents(
    question: str,
    keyword_query: str = "",
    criteria: str = "",
    case_number: str = "",
    envelope_id: str = "",
    status: str = "",
    category: str = "",
    model: str = "",
    backend: str = "auto",
    max_candidates: int = 20,
    synthesize: bool = True,
) -> dict[str, Any]:
    """100% local calibrated Decisions-style search over all OCR'd Tyler Tech court filing pages (uses local open-weight Decision models via Model Manager / llama.cpp / vLLM / Ollama or BM25 fallback)."""
    _, vault, policy_store, _, _ = _stores()
    if case_number or envelope_id:
        policy_store.load().assert_allowed(case_number=case_number, envelope_id=envelope_id)
    return _decisions_search_impl(
        vault,
        question,
        keyword_query=keyword_query,
        criteria=criteria,
        case_number=case_number,
        order_id=envelope_id,
        order_status=status,
        category=category,
        model=model,
        backend=backend,
        max_candidates=max_candidates,
        synthesize=synthesize,
    )


# --- 6. Watch Rules, Policy, Heartbeat, Hosting & Dashboard PWA ---


@mcp.tool()
def manage_watch_rules(
    action: str = "list",
    rule_id: str = "",
    name: str = "",
    account: str = "",
    portal_filter: str = "",
    case_number_filter: str = "",
    location_filter: str = "",
    trigger_statuses: list[str] | None = None,
    notify_agent_board: bool = True,
    notify_speech: bool = False,
    webhook_url: str = "",
    enabled: bool = True,
    cadence: bool | dict[str, Any] = False,
    auto_star: bool = False,
    conversation_id: str = "",
    force_all: bool = False,
    fetch_details_for_changed: bool = False,
    page_size: int = 50,
    max_pages: int = 1,
) -> dict[str, Any]:
    """Manage automated court clerk watch rules (`list`, `add`, `remove`, `enable`, `disable`, `toggle`, `delta_probe`)."""
    store, vault, policy_store, rule_store, _ = _stores()
    act = (action or "list").strip().lower()
    if act == "list":
        rules = rule_store.list_rules()
        return {"count": len(rules), "rules": [r.to_dict() for r in rules]}
    if act == "add":
        kwargs: dict[str, Any] = {
            "name": name or "Clerk Watch Rule",
            "account": account,
            "portal_filter": portal_filter,
            "case_number_filter": case_number_filter,
            "location_filter": location_filter,
            "notify_agent_board": notify_agent_board,
            "notify_speech": notify_speech,
            "webhook_url": webhook_url,
            "enabled": enabled,
            "cadence": cadence,
            "auto_star": auto_star,
            "conversation_id": conversation_id or None,
        }
        if trigger_statuses is not None:
            kwargs["trigger_statuses"] = trigger_statuses
        r = rule_store.add_rule(**kwargs)
        return {"added": True, "rule": r.to_dict()}
    if act in ("remove", "delete"):
        return rule_store.remove_rule_with_meta(rule_id)
    if act in ("enable", "disable", "toggle"):
        target_enabled = (act == "enable") if act in ("enable", "disable") else bool(enabled)
        updated = rule_store.set_enabled(rule_id, target_enabled)
        out: dict[str, Any] = {"updated": updated is not None, "rule": updated.to_dict() if updated else None}
        if not target_enabled and rule_store.last_auto_unstar is not None:
            out["auto_unstar"] = rule_store.last_auto_unstar
        return out
    if act == "delta_probe":
        return delta_probe_envelopes(
            store=store,
            vault=vault,
            policy_store=policy_store,
            rule_store=rule_store,
            account=account,
            case_number=case_number_filter,
            portal=portal_filter,
            page_size=page_size,
            max_pages=max_pages,
            force_all=force_all,
            fetch_details_for_changed=fetch_details_for_changed,
        )
    raise ValueError(f"Unknown watch rule action: {action!r}")


@mcp.tool()
def manage_policy(
    action: str = "get",
    draft_only_mode: bool | None = None,
    max_envelope_fee_usd: float | None = None,
    ignore_case: str = "",
    ignore_envelope: str = "",
    ignore_account: str = "",
    ignore_portal: str = "",
) -> dict[str, Any]:
    """Inspect or update local Tyler Tech filing safety & sealed-case policy (cannot modify when CLI-locked)."""
    _, _, policy_store, _, _ = _stores()
    act = (action or "get").strip().lower()
    pol = policy_store.load()
    if act == "get":
        return pol.to_dict()
    if act == "update":
        if draft_only_mode is not None:
            pol.draft_only_mode = bool(draft_only_mode)
        if max_envelope_fee_usd is not None:
            pol.max_envelope_fee_usd = float(max_envelope_fee_usd)
        if ignore_case and ignore_case not in pol.ignored_case_numbers:
            pol.ignored_case_numbers.append(ignore_case)
        if ignore_envelope and ignore_envelope not in pol.ignored_envelope_ids:
            pol.ignored_envelope_ids.append(ignore_envelope)
        if ignore_account and ignore_account not in pol.ignored_accounts:
            pol.ignored_accounts.append(ignore_account)
        if ignore_portal and ignore_portal not in pol.ignored_portals:
            pol.ignored_portals.append(ignore_portal)
        return policy_store.save(pol, from_cli=False).to_dict()
    raise ValueError("Use action='get' or action='update'. Locking/unlocking is CLI-only (`roshi-tyler-tech-cli policy lock|unlock`).")


@mcp.tool()
def manage_heartbeat(
    action: str = "status",
    account: str = "",
    mode: str = "",
    interval_seconds: int | None = None,
    only_when_active: bool | None = None,
) -> dict[str, Any]:
    """Control activity-gated Tyler Tech session heartbeat (`status`, `start`, `stop`, `pulse`, `configure`, `cookies`)."""
    store, _, _, _, _ = _stores()
    hb = get_heartbeat_singleton()
    act = (action or "status").strip().lower()
    if act == "status":
        return hb.status()
    if act == "start":
        return hb.start()
    if act == "stop":
        return hb.stop()
    if act == "pulse":
        return hb.pulse_account(account) if account else hb.pulse_all()
    if act == "cookies":
        alias = account or store.get_default_alias()
        return {"account": alias, "cookies": inspect_cookie_metadata(store, alias)}
    if act == "configure":
        cfg = load_heartbeat_config(store.config_dir)
        if mode:
            cfg["mode"] = mode
        if interval_seconds is not None:
            cfg["interval_seconds"] = int(interval_seconds)
        if only_when_active is not None:
            cfg["only_when_active"] = bool(only_when_active)
        saved = save_heartbeat_config(cfg, store.config_dir)
        return {"configured": True, "config": saved, "status": hb.status()}
    raise ValueError(f"Unknown heartbeat action: {action!r}")


@mcp.tool()
def manage_hosting(action: str = "status", require_auth: bool = True) -> dict[str, Any]:
    """Manage Local-Only vs opt-in Intranet (LAN) hosting (`status`, `enable_intranet`, `disable_intranet`, `start`, `stop`, `rotate_token`)."""
    act = (action or "status").strip().lower().replace("-", "_")
    if act == "start":
        dash = get_dashboard_singleton()
        dash.port = DEFAULT_DASHBOARD_PORT
        return {"started": True, **dash.start(background=True)}
    if act == "stop":
        dash = get_dashboard_singleton()
        return {"stopped": True, **dash.stop()}
    return handle_hosting_action(
        action=act,
        require_auth=require_auth,
        state_dir=hosting_state_dir(),
        port=DEFAULT_DASHBOARD_PORT,
        local_hostname=CANONICAL_HOSTNAME,
    )


@mcp.tool()
def manage_dashboard(action: str = "status", port: int = DEFAULT_DASHBOARD_PORT) -> dict[str, Any]:
    """Start, stop, or inspect Roshi's Tyler Tech MCP Court-Clerk Dashboard (`https://roshi.tyler.local/`)."""
    dash = get_dashboard_singleton()
    act = (action or "status").strip().lower()
    if act == "start":
        dash.port = int(port)
        return dash.start(background=True)
    if act == "stop":
        return dash.stop()
    return dash.status()


@mcp.tool()
def open_dashboard(prefer_installed_app: bool = True) -> dict[str, Any]:
    """Open Roshi's Tyler Tech MCP Court-Clerk Sanctuary as a native desktop app / installed PWA at `https://roshi.tyler.local/`."""
    return open_dashboard_window(prefer_installed_app=prefer_installed_app, port=DEFAULT_DASHBOARD_PORT)


def main() -> None:
    try:
        from .process_identity import apply_current_process_identity
        apply_current_process_identity("roshi-tyler-tech-mcp", "Roshi's Tyler Tech MCP")
    except Exception:
        pass
    self_heal_registration_async(port=DEFAULT_DASHBOARD_PORT)
    mcp.run()


if __name__ == "__main__":
    main()
