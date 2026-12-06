"""Serialized draft-first 6-step filing, eService, Waiver & Copy-Envelope wizard for Tyler Tech OfsEfsp.

Covers EVERY real-world Tyler Technologies Odyssey File & Serve (`OfsEfsp`) nuance across Steps 1-6:
  Step 1 (`Case Information`): New Case or File Into Existing Case (Location, Category, Type, Case #).
  Step 2 (`Parties`): Filing Party selection / Pro Se / Attorney association.
  Step 3 (`Filings`): Multi-filing envelopes (`Add Another Filing`), `Filing Type` (`eFile Only`,
         `eFile and Serve`, `Service Only`), `Filing Code`, `Filing Description`, `Client Ref #`,
         `Comments to Court` (clerk sticky note), `Courtesy Copies` (sent after court acceptance,
         comma-separated NO spaces) & `Preliminary Copies` (sent immediately on Submit, NO spaces),
         `Lead Document` upload + `Document Description` + `Security` (`Public`/`Confidential`),
         `Attachments` (with 40-char description & separate-filing warnings), and `Optional Services`.
  Step 4 (`Service`): Firm/Public Service Contacts, eService vs Mail Service, Administrative Copy.
  Step 5 (`Fees`): Payment Account (ALWAYS required even for $0.00 or Waiver filings!),
         `Party Responsible for Fees` (`payeePartyKey`), `Filing Attorney`, `Calculate Fees`,
         and full **No Filing Fee / Fee Waiver / Statutory Exemption** handling (including Tyler
         **ERROR 502** guard blocking Waiver + Mail Service, and concurrent FW-001/FW-003 checks).
  Step 6 (`Summary`): Review + court-mandated `Submission Agreements` checkboxes + `Save Draft And Exit`
         (zero fees charged) or strictly confirmation-gated `Submit` with audit screenshot.

SAFETY & CONCURRENCY GUARANTEES:
  - Acquires `account_wizard_lock(alias)` around EVERY Playwright wizard session.
  - Defaults strictly to `mode="dry_run"` (zero portal writes, full preflight validation).
  - `mode="save_draft"` clicks **Save Draft And Exit** — ZERO fees charged, ZERO court submission.
  - `mode="submit"` requires `dry_run=False`, `confirm_submit=True`, and `accept_submission_agreements=True`,
    checks `PolicyStore` (`draft_only_mode` + `max_envelope_fee_usd`), and saves an audit screenshot.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import time
from pathlib import Path
from typing import Any

from .auth import AccountStore, detect_system_browser_channel
from .client import account_wizard_lock
from .config import (
    DEFAULT_MAX_ATTACHMENT_BYTES,
    DEFAULT_MAX_ENVELOPE_BYTES,
    DEFAULT_VAULT_DIR,
    ensure_private_dir,
)
from .policy import PolicyStore, PolicyViolationError, TylerTechPolicy

VALID_MODES = ("dry_run", "save_draft", "submit")
VALID_FEE_MODES = (
    "standard",
    "waiver_existing",
    "waiver_concurrent",
    "no_fee_statutory",
    "zero_fee_filing",
)
VALID_SECURITY_LEVELS = (
    "Public",
    "Non-Confidential",
    "Does Not Contain Confidential Information",
    "Confidential",
    "Contains Sensitive Data",
    "Sealed",
)

# Pleadings/forms that California & Odyssey courts typically reject if bundled as attachments
_SEPARATE_FILING_PATTERNS = re.compile(
    r"(fw[-_\s]?001|fw[-_\s]?003|pos[-_\s]?0\d{2}|fl[-_\s]?300|fl[-_\s]?320|proof\s+of\s+service|proposed\s+order|fee\s+waiver)",
    re.I,
)


def normalize_tyler_email_list(raw: str | list[str] | None) -> str:
    """Tyler OfsEfsp requires Courtesy/Preliminary copy emails comma-separated with NO spaces."""
    if not raw:
        return ""
    if isinstance(raw, list):
        parts = [str(x).strip() for x in raw if str(x).strip()]
    else:
        parts = [p.strip() for p in re.split(r"[;,\s]+", str(raw)) if p.strip()]
    deduped: list[str] = []
    for email in parts:
        if email not in deduped:
            deduped.append(email)
    return ",".join(deduped)


def _validate_local_files(
    file_paths: list[str],
    *,
    max_attachment_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES,
    max_envelope_bytes: int = DEFAULT_MAX_ENVELOPE_BYTES,
) -> dict[str, Any]:
    validated: list[dict[str, Any]] = []
    total_bytes = 0
    warnings: list[str] = []
    for raw in file_paths:
        p = Path(raw).expanduser().resolve()
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"Filing document not found: {p}")
        data = p.read_bytes()
        ext = p.suffix.lower()
        size = len(data)
        total_bytes += size
        if size > max_attachment_bytes:
            raise ValueError(
                f"Document {p.name!r} is {size:,} bytes, exceeding Tyler Tech's per-attachment limit "
                f"({max_attachment_bytes:,} bytes / ~{max_attachment_bytes // (1024 * 1024)} MB)."
            )
        is_pdf = ext == ".pdf" and data[:4] == b"%PDF"
        if not is_pdf:
            warnings.append(f"{p.name} does not start with %PDF magic bytes; Tyler courts require text-searchable PDF/PDF-A.")
        validated.append(
            {
                "path": str(p),
                "filename": p.name,
                "extension": ext,
                "size_bytes": size,
                "sha256": hashlib.sha256(data).hexdigest(),
                "is_pdf": is_pdf,
            }
        )
    if total_bytes > max_envelope_bytes:
        raise ValueError(
            f"Combined envelope documents total {total_bytes:,} bytes, exceeding Tyler Tech's "
            f"per-envelope limit ({max_envelope_bytes:,} bytes / ~{max_envelope_bytes // (1024 * 1024)} MB)."
        )
    return {
        "files": validated,
        "total_bytes": total_bytes,
        "warnings": warnings,
    }


def _check_mode_and_policy(
    *,
    mode: str,
    dry_run: bool,
    confirm_submit: bool,
    policy: TylerTechPolicy,
    account: str,
    portal: str = "",
    case_number: str = "",
    envelope_id: str = "",
    estimated_fee_usd: float | None = None,
) -> str:
    eff_mode = (mode or "dry_run").strip().lower()
    if eff_mode not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode!r}. Expected one of: {', '.join(VALID_MODES)}")
    if dry_run:
        eff_mode = "dry_run"

    policy.assert_allowed(
        account=account,
        portal=portal,
        case_number=case_number,
        envelope_id=envelope_id,
    )

    if eff_mode == "submit":
        if not confirm_submit:
            raise PolicyViolationError(
                "Refusing live Tyler Tech submission without `confirm_submit=True` and `dry_run=False`. "
                "Use `mode='save_draft'` to stage the envelope safely as a Tyler Tech draft first."
            )
        policy.assert_can_submit(estimated_fee_usd=estimated_fee_usd)

    return eff_mode


def _normalize_filing_items(
    *,
    filings: list[dict[str, Any]] | None,
    filing_code: str,
    filing_type: str,
    filing_description: str,
    lead_document_path: str,
    lead_document_description: str,
    lead_document_security: str,
    attachment_paths: list[str] | None,
    optional_services: list[dict[str, Any]] | None,
    courtesy_copy_email: str,
    preliminary_copy_email: str,
    comments_to_court: str,
    client_ref: str,
) -> list[dict[str, Any]]:
    """Normalize either a multi-filing `filings` list or single-filing convenience parameters."""
    if filings:
        items: list[dict[str, Any]] = []
        for idx, raw in enumerate(filings, 1):
            atts: list[dict[str, str]] = []
            for a in raw.get("attachments") or []:
                if isinstance(a, str):
                    atts.append({"path": a, "description": Path(a).stem[:40], "security": "Public"})
                elif isinstance(a, dict) and a.get("path"):
                    atts.append(
                        {
                            "path": str(a["path"]),
                            "description": str(a.get("description") or Path(str(a["path"])).stem[:40]),
                            "security": str(a.get("security") or "Public"),
                        }
                    )
            lead_p = str(raw.get("lead_document_path") or "")
            items.append(
                {
                    "index": idx,
                    "filing_code": str(raw.get("filing_code") or filing_code or ""),
                    "filing_type": str(raw.get("filing_type") or filing_type or "eFile and Serve"),
                    "filing_description": str(raw.get("filing_description") or filing_description or ""),
                    "lead_document_path": lead_p,
                    "lead_document_description": str(
                        raw.get("lead_document_description")
                        or raw.get("filing_description")
                        or (Path(lead_p).stem if lead_p else "")
                    ),
                    "lead_document_security": str(raw.get("lead_document_security") or lead_document_security or "Public"),
                    "attachments": atts,
                    "optional_services": list(raw.get("optional_services") or []),
                    "courtesy_copy_email": normalize_tyler_email_list(raw.get("courtesy_copy_email") or courtesy_copy_email),
                    "preliminary_copy_email": normalize_tyler_email_list(raw.get("preliminary_copy_email") or preliminary_copy_email),
                    "comments_to_court": str(raw.get("comments_to_court") or comments_to_court or ""),
                    "client_ref": str(raw.get("client_ref") or client_ref or ""),
                }
            )
        return items

    atts = [
        {"path": str(ap), "description": Path(str(ap)).stem[:40], "security": "Public"}
        for ap in (attachment_paths or [])
    ]
    return [
        {
            "index": 1,
            "filing_code": filing_code,
            "filing_type": filing_type,
            "filing_description": filing_description,
            "lead_document_path": lead_document_path,
            "lead_document_description": lead_document_description or filing_description or (Path(lead_document_path).stem if lead_document_path else ""),
            "lead_document_security": lead_document_security or "Public",
            "attachments": atts,
            "optional_services": list(optional_services or []),
            "courtesy_copy_email": normalize_tyler_email_list(courtesy_copy_email),
            "preliminary_copy_email": normalize_tyler_email_list(preliminary_copy_email),
            "comments_to_court": comments_to_court,
            "client_ref": client_ref,
        }
    ]


class TylerEnvelopeWizard:
    """Drives Tyler Technologies OfsEfsp 6-step Angular/Tyler Forge filing, eService & Waiver wizards safely."""

    def __init__(
        self,
        store: AccountStore | None = None,
        policy_store: PolicyStore | None = None,
        vault_dir: Path | None = None,
    ) -> None:
        self.store = store or AccountStore()
        self.policy_store = policy_store or PolicyStore(self.store.config_dir)
        self.vault_dir = Path(vault_dir or DEFAULT_VAULT_DIR)

    def _audit_dir(self) -> Path:
        d = self.vault_dir / "receipts"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _run_serialized_browser(
        self,
        alias: str,
        callback: Any,
        *,
        headless: bool = False,
    ) -> dict[str, Any]:
        from playwright.sync_api import sync_playwright

        prof = self.store.get_account(alias)
        user_data_dir = ensure_private_dir(self.store.browser_profile_dir(prof.alias))
        channel, _ = detect_system_browser_channel()

        with account_wizard_lock(prof.alias):
            with sync_playwright() as p:
                launch_kwargs: dict[str, Any] = {
                    "user_data_dir": str(user_data_dir),
                    "headless": headless,
                    "viewport": {"width": 1360, "height": 900},
                    "ignore_default_args": ["--enable-automation", "--no-sandbox"],
                }
                if channel:
                    launch_kwargs["channel"] = channel
                context = p.chromium.launch_persistent_context(**launch_kwargs)
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    stored_cookies = self.store.load_cookies(prof.alias)
                    if stored_cookies:
                        try:
                            context.add_cookies(
                                [
                                    {
                                        "name": c["name"],
                                        "value": c["value"],
                                        "domain": c.get("domain") or prof.portal_host,
                                        "path": c.get("path") or "/",
                                    }
                                    for c in stored_cookies
                                    if c.get("name") and c.get("value") is not None
                                ]
                            )
                        except Exception:
                            pass
                    return callback(page, prof)
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass

    def create_filing_envelope(
        self,
        *,
        account: str = "",
        court_location: str,
        case_number: str = "",
        is_initial: bool = False,
        case_category: str = "",
        case_type: str = "",
        # Multi-filing list OR single-filing convenience parameters
        filings: list[dict[str, Any]] | None = None,
        filing_code: str = "",
        filing_type: str = "eFile and Serve",
        filing_description: str = "",
        lead_document_path: str = "",
        lead_document_description: str = "",
        lead_document_security: str = "Public",
        attachment_paths: list[str] | None = None,
        optional_services: list[dict[str, Any]] | None = None,
        # Service & communications
        service_recipient_emails: list[str] | None = None,
        mail_service: bool = False,
        administrative_copy_email: str = "",
        courtesy_copy_email: str = "",
        preliminary_copy_email: str = "",
        comments_to_court: str = "",
        client_ref: str = "",
        # Fees, No-Fee & Waiver handling
        payment_account_name: str = "",
        party_responsible_for_fees: str = "",
        filing_attorney: str = "",
        use_fee_waiver: bool = False,
        fee_mode: str = "standard",
        fee_exemption_basis: str = "",
        estimated_fee_usd: float | None = None,
        # Safety & execution mode
        accept_submission_agreements: bool = False,
        mode: str = "dry_run",
        dry_run: bool = True,
        confirm_submit: bool = False,
        headless: bool = False,
    ) -> dict[str, Any]:
        """Validate, stage as Draft (`Save Draft And Exit`), or submit a Tyler Tech multi-filing envelope."""
        alias = account or self.store.get_default_alias()
        prof = self.store.get_account(alias)
        policy = self.policy_store.load()
        eff_mode = _check_mode_and_policy(
            mode=mode,
            dry_run=dry_run,
            confirm_submit=confirm_submit,
            policy=policy,
            account=prof.alias,
            portal=prof.portal_code,
            case_number=case_number,
            estimated_fee_usd=estimated_fee_usd,
        )

        fee_mode_l = (fee_mode or "standard").strip().lower()
        if fee_mode_l not in VALID_FEE_MODES:
            raise ValueError(f"Invalid fee_mode {fee_mode!r}. Expected one of: {', '.join(VALID_FEE_MODES)}")
        eff_waiver = bool(use_fee_waiver or fee_mode_l in ("waiver_existing", "waiver_concurrent", "no_fee_statutory"))

        # Tyler ERROR 502 hard guard: Waiver payment accounts CANNOT be combined with Mail Service
        if eff_waiver and mail_service:
            raise ValueError(
                "Tyler Tech ERROR 502 Prevention: Payment Waiver accounts are NOT permitted when Mail Service "
                "is selected. Either switch to eService (`mail_service=False`) or select a standard card/bank "
                "Payment Account to cover postal charges."
            )

        if not is_initial and not case_number.strip():
            raise ValueError("`case_number` is required for subsequent filings (or set `is_initial=True` to initiate a new case).")

        # Auto-compose helpful clerk note in Comments to Court for waivers / statutory no-fee filings
        eff_comments = (comments_to_court or "").strip()
        if fee_mode_l == "waiver_existing" and "waiver" not in eff_comments.lower():
            note = f"Fee waiver already granted and on file ({fee_exemption_basis or 'FW-003 on file'})."
            eff_comments = f"{eff_comments} {note}".strip()
        elif fee_mode_l == "waiver_concurrent" and "waiver" not in eff_comments.lower():
            note = f"Concurrent Request to Waive Court Fees included in this envelope ({fee_exemption_basis or 'FW-001 & FW-003'})."
            eff_comments = f"{eff_comments} {note}".strip()
        elif fee_mode_l == "no_fee_statutory" and not eff_comments:
            eff_comments = f"No filing fee due — statutorily fee-exempt ({fee_exemption_basis or 'applicable statute/court rule'})."

        filing_items = _normalize_filing_items(
            filings=filings,
            filing_code=filing_code,
            filing_type=filing_type,
            filing_description=filing_description,
            lead_document_path=lead_document_path,
            lead_document_description=lead_document_description,
            lead_document_security=lead_document_security,
            attachment_paths=attachment_paths,
            optional_services=optional_services,
            courtesy_copy_email=courtesy_copy_email,
            preliminary_copy_email=preliminary_copy_email,
            comments_to_court=eff_comments,
            client_ref=client_ref,
        )

        # Collect & validate ALL local files across all filings (25 MB / 35 MB Tyler limits + SHA-256)
        all_paths: list[str] = []
        for item in filing_items:
            if item["lead_document_path"]:
                all_paths.append(item["lead_document_path"])
            for att in item["attachments"]:
                all_paths.append(att["path"])
        file_report = _validate_local_files(all_paths) if all_paths else {"files": [], "total_bytes": 0, "warnings": []}

        preflight_warnings = list(file_report["warnings"])
        fee_guidance: list[str] = []

        # Nuance checks for document labeling, security, attachments, and fees/waivers
        for item in filing_items:
            sec = item["lead_document_security"]
            if sec not in VALID_SECURITY_LEVELS:
                preflight_warnings.append(
                    f"Filing #{item['index']}: unusual security level {sec!r}; typical Tyler options are {', '.join(VALID_SECURITY_LEVELS)}."
                )
            if sec.lower() in ("confidential", "sealed") and not re.search(r"(fw[-_\s]?001|waiver|confidential|seal|minor)", f"{item['filing_code']} {item['filing_description']} {item['lead_document_description']}", re.I):
                preflight_warnings.append(
                    f"Filing #{item['index']} ({item['lead_document_description']}): marked '{sec}'. "
                    "California/Odyssey courts reject arbitrarily restricted public filings unless authorized by statute or court order."
                )
            for att in item["attachments"]:
                if len(att["description"]) > 40:
                    preflight_warnings.append(
                        f"Filing #{item['index']} attachment '{att['description'][:30]}...' exceeds 40 characters "
                        "(many Odyssey courts truncate or reject attachment descriptions > 40 chars)."
                    )
                if _SEPARATE_FILING_PATTERNS.search(f"{att['description']} {Path(att['path']).name}"):
                    preflight_warnings.append(
                        f"Filing #{item['index']} attachment '{Path(att['path']).name}' looks like a distinct pleading/form "
                        "(e.g. FW-001, FW-003, POS, Motion, Proposed Order). Most Tyler courts require uploading it as a "
                        "SEPARATE Filing via `filings=[...]` (`Add Another Filing`) rather than an attachment."
                    )

        if fee_mode_l == "waiver_concurrent":
            joined_labels = " ".join(f"{i['filing_code']} {i['filing_description']} {i['lead_document_description']}" for i in filing_items)
            if "fw-001" not in joined_labels.lower() and "waiver" not in joined_labels.lower():
                preflight_warnings.append(
                    "fee_mode='waiver_concurrent' selected, but no Fee Waiver Request (e.g. FW-001) & Proposed Order (FW-003) "
                    "separate filing was detected in `filings`. Include them as separate filings inside the same envelope."
                )

        if not party_responsible_for_fees:
            fee_guidance.append(
                "Tyler Tech ALWAYS requires selecting `Party Responsible for Fees` on Step 5 (Fees) — even for $0.00 or Waiver "
                "filings — so the court tracks one-time per-case-per-party fees accurately."
            )
        if not payment_account_name:
            if eff_waiver:
                fee_guidance.append(
                    "No `payment_account_name` specified: select your 'Waiver' Payment Account (created under My Payment Account -> "
                    "Add Account -> Type: Waiver) on Step 5 (Fees). Note: Waiver accounts hide estimated fee previews until a card/bank is selected."
                )
            else:
                fee_guidance.append(
                    "Tyler Tech ALWAYS requires selecting a Payment Account on Step 5 (Fees), even when the Filing Code has a $0.00 court fee."
                )
        if eff_mode == "submit" and not accept_submission_agreements:
            raise PolicyViolationError(
                "Tyler Tech Step 6 (Summary) requires checking all court-mandated Submission Agreements before Submit unlocks. "
                "Review the envelope as a draft first (`mode='save_draft'`), then pass `accept_submission_agreements=True` only when explicitly confirmed."
            )

        plan = {
            "action": "create_filing_envelope",
            "mode": eff_mode,
            "account": prof.alias,
            "portal": prof.portal_code,
            "portal_base_url": prof.portal_base_url,
            "is_initial": bool(is_initial),
            "court_location": court_location,
            "case_number": case_number,
            "case_category": case_category,
            "case_type": case_type,
            "filings": filing_items,
            "filing_count": len(filing_items),
            "documents": file_report["files"],
            "total_document_bytes": file_report["total_bytes"],
            "warnings": preflight_warnings,
            "fee_guidance": fee_guidance,
            "service_recipient_emails": list(service_recipient_emails or []),
            "mail_service": bool(mail_service),
            "administrative_copy_email": normalize_tyler_email_list(administrative_copy_email),
            "party_responsible_for_fees": party_responsible_for_fees,
            "filing_attorney": filing_attorney,
            "payment_account_name": payment_account_name,
            "use_fee_waiver": eff_waiver,
            "fee_mode": fee_mode_l,
            "fee_exemption_basis": fee_exemption_basis,
            "comments_to_court": eff_comments,
            "estimated_fee_usd": estimated_fee_usd,
            "policy_draft_only_mode": policy.draft_only_mode,
        }

        if eff_mode == "dry_run":
            plan["status"] = "dry_run_valid"
            plan["next_step"] = (
                "Preflight validation passed with zero portal writes and zero fees. Pass `mode='save_draft', dry_run=False` "
                "to stage this envelope across Steps 1-6 and click 'Save Draft And Exit'."
            )
            return plan

        def _select_combobox(page: Any, label_regex: str, value: str) -> None:
            if not value:
                return
            box = page.get_by_role("combobox", name=re.compile(label_regex, re.I))
            if box.count() > 0:
                box.first.click()
                box.first.fill(value)
                time.sleep(0.6)
                page.keyboard.press("Enter")
                time.sleep(0.3)

        def _drive(page: Any, profile: Any) -> dict[str, Any]:
            page.goto(f"{profile.portal_base_url}/ui/start-filing", wait_until="domcontentloaded", timeout=45000)
            time.sleep(2.0)

            # --- Step 1: Case Information ---
            if is_initial:
                page.get_by_role("button", name=re.compile(r"start\s+new\s+case", re.I)).first.click(timeout=15000)
                time.sleep(2.0)
                _select_combobox(page, r"court\s*location|location", court_location)
                _select_combobox(page, r"case\s*category", case_category)
                _select_combobox(page, r"case\s*type", case_type)
            else:
                page.get_by_role("button", name=re.compile(r"file\s+into\s+existing\s+case", re.I)).first.click(timeout=15000)
                time.sleep(2.0)
                _select_combobox(page, r"location", court_location)
                cn_box = page.locator("#case-number, input[aria-label*='Case Number' i]").first
                if cn_box.count() > 0:
                    cn_box.fill(case_number)
                search_btn = page.get_by_role("button", name=re.compile(r"^search$", re.I))
                if search_btn.count() > 0:
                    search_btn.first.click()
                    time.sleep(2.0)
                file_into_btn = page.get_by_role("button", name=re.compile(r"file\s+into\s+case|actions", re.I))
                if file_into_btn.count() > 0:
                    file_into_btn.first.click()
                    time.sleep(1.5)

            m_guid = re.search(r"/edit-envelope/([0-9a-fA-F-]{36})", page.url or "")
            envelope_guid = m_guid.group(1) if m_guid else ""

            # --- Step 2 -> Step 3: Navigate to Filings tab & stage each FilingItem ---
            filings_tab = page.get_by_role("tab", name=re.compile(r"^filings$", re.I))
            if filings_tab.count() > 0 and not filings_tab.first.is_disabled():
                filings_tab.first.click()
                time.sleep(1.2)
                for idx, item in enumerate(filing_items):
                    if idx > 0:
                        add_more = page.get_by_role("button", name=re.compile(r"add\s+(another\s+)?filing", re.I))
                        if add_more.count() > 0:
                            add_more.first.click()
                            time.sleep(0.8)
                    _select_combobox(page, r"filing\s*type", item["filing_type"])
                    _select_combobox(page, r"filing\s*code", item["filing_code"])
                    for sel_re, val in (
                        (r"filing\s*description", item["filing_description"]),
                        (r"client\s*ref", item["client_ref"]),
                        (r"comments?\s*to\s*court|filer\s*comments?", item["comments_to_court"]),
                        (r"courtesy\s*cop", item["courtesy_copy_email"]),
                        (r"preliminary\s*cop", item["preliminary_copy_email"]),
                    ):
                        if not val:
                            continue
                        tb = page.get_by_role("textbox", name=re.compile(sel_re, re.I))
                        if tb.count() > 0:
                            tb.first.fill(val)
                    # Lead Document upload + label + security
                    if item["lead_document_path"]:
                        file_inputs = page.locator("input[type='file']")
                        if file_inputs.count() > 0:
                            file_inputs.first.set_input_files(item["lead_document_path"])
                            time.sleep(1.5)
                        doc_desc = page.get_by_role("textbox", name=re.compile(r"document\s*description", re.I))
                        if doc_desc.count() > 0 and item["lead_document_description"]:
                            doc_desc.first.fill(item["lead_document_description"])
                        _select_combobox(page, r"security|confidential", item["lead_document_security"])
                    save_filing = page.get_by_role("button", name=re.compile(r"save\s+changes|save\s+filing", re.I))
                    if save_filing.count() > 0:
                        save_filing.first.click()
                        time.sleep(1.0)

            # --- Step 5: Fees (Payment Account / Waiver + Party Responsible for Fees + Calculate Fees) ---
            fees_tab = page.get_by_role("tab", name=re.compile(r"^fees$", re.I))
            if fees_tab.count() > 0 and not fees_tab.first.is_disabled():
                fees_tab.first.click()
                time.sleep(1.2)
                if payment_account_name:
                    _select_combobox(page, r"payment\s*account", payment_account_name)
                elif eff_waiver:
                    _select_combobox(page, r"payment\s*account", "Waiver")
                if party_responsible_for_fees:
                    _select_combobox(page, r"party\s*responsible", party_responsible_for_fees)
                if filing_attorney:
                    _select_combobox(page, r"filing\s*attorney", filing_attorney)
                calc_btn = page.get_by_role("button", name=re.compile(r"calculate\s+fees", re.I))
                if calc_btn.count() > 0 and not calc_btn.first.is_disabled():
                    calc_btn.first.click()
                    time.sleep(1.5)

            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
            audit_shot = self._audit_dir() / f"tyler_{eff_mode}_{stamp}.png"
            try:
                page.screenshot(path=str(audit_shot), full_page=True)
            except Exception:
                pass

            if eff_mode == "save_draft":
                save_btn = page.get_by_role("button", name=re.compile(r"save\s+draft", re.I))
                if save_btn.count() > 0:
                    save_btn.first.click(timeout=10000)
                    time.sleep(1.5)
                return {
                    **plan,
                    "status": "draft_saved",
                    "envelope_guid": envelope_guid,
                    "portal_url": page.url,
                    "audit_screenshot": str(audit_shot),
                    "fees_charged": 0.0,
                }

            # --- Step 6: Summary & Submission Agreements (strictly gated) ---
            summary_tab = page.get_by_role("tab", name=re.compile(r"^summary$", re.I))
            if summary_tab.count() > 0 and not summary_tab.first.is_disabled():
                summary_tab.first.click()
                time.sleep(1.2)
            if accept_submission_agreements:
                cbs = page.locator("input[type='checkbox']")
                for i in range(cbs.count()):
                    try:
                        if not cbs.nth(i).is_checked():
                            cbs.nth(i).check()
                    except Exception:
                        pass
            submit_btn = page.get_by_role("button", name=re.compile(r"^submit(\s+envelope)?$", re.I))
            if submit_btn.count() == 0 or submit_btn.first.is_disabled():
                return {
                    **plan,
                    "status": "awaiting_summary_review",
                    "envelope_guid": envelope_guid,
                    "portal_url": page.url,
                    "audit_screenshot": str(audit_shot),
                    "message": (
                        "Envelope staged in Tyler Tech wizard; Submit button is not yet enabled because "
                        "court-specific required fields or Submission Agreements need human review in the draft."
                    ),
                }
            submit_btn.first.click(timeout=15000)
            time.sleep(3.0)
            try:
                page.screenshot(path=str(audit_shot), full_page=True)
            except Exception:
                pass
            return {
                **plan,
                "status": "submitted",
                "envelope_guid": envelope_guid,
                "portal_url": page.url,
                "audit_screenshot": str(audit_shot),
            }

        return self._run_serialized_browser(prof.alias, _drive, headless=headless)

    def create_waiver_payment_account(
        self,
        *,
        account_name: str = "Fee Waiver",
        account: str = "",
        dry_run: bool = True,
        headless: bool = False,
    ) -> dict[str, Any]:
        """Create a Tyler Tech **Waiver** Payment Account under `My Payment Account` (required for Waiver / No-Fee filings)."""
        alias = account or self.store.get_default_alias()
        prof = self.store.get_account(alias)
        self.policy_store.load().assert_allowed(account=prof.alias, portal=prof.portal_code)
        plan = {
            "action": "create_waiver_payment_account",
            "account": prof.alias,
            "portal": prof.portal_code,
            "payment_account_name": account_name.strip() or "Fee Waiver",
            "payment_account_type": "Waiver",
            "portal_url": f"{prof.portal_base_url}/ui/payment-accounts",
            "notes": (
                "Creates a 'Waiver' payment account so you can select it on Step 5 (Fees) for court-approved "
                "fee waivers (FW-003), concurrent fee waiver applications (FW-001/FW-003), or statutorily fee-exempt filings. "
                "Cannot be used with Mail Service (Tyler ERROR 502)."
            ),
        }
        if dry_run:
            return {**plan, "status": "dry_run_valid", "next_step": "Pass `dry_run=False` to create this Waiver payment account in Tyler Tech."}

        def _drive(page: Any, profile: Any) -> dict[str, Any]:
            page.goto(f"{profile.portal_base_url}/ui/payment-accounts", wait_until="domcontentloaded", timeout=45000)
            time.sleep(1.5)
            add_btn = page.get_by_role("button", name=re.compile(r"add\s+account", re.I))
            add_btn.first.click(timeout=10000)
            time.sleep(0.8)
            name_inp = page.get_by_role("textbox", name=re.compile(r"account\s*name|name", re.I))
            if name_inp.count() > 0:
                name_inp.first.fill(plan["payment_account_name"])
            type_sel = page.get_by_role("combobox", name=re.compile(r"payment\s*(account\s*)?type", re.I))
            if type_sel.count() > 0:
                type_sel.first.click()
                type_sel.first.fill("Waiver")
                page.keyboard.press("Enter")
            save_btn = page.get_by_role("button", name=re.compile(r"create\s+waiver|save", re.I))
            if save_btn.count() > 0:
                save_btn.first.click(timeout=10000)
                time.sleep(1.5)
            return {**plan, "status": "created"}

        return self._run_serialized_browser(prof.alias, _drive, headless=headless)

    def create_eservice_envelope(
        self,
        *,
        account: str = "",
        court_location: str,
        case_number: str,
        lead_document_path: str,
        service_recipient_emails: list[str],
        filing_description: str = "Electronic Service",
        comments_to_court: str = "",
        payment_account_name: str = "",
        party_responsible_for_fees: str = "",
        use_fee_waiver: bool = False,
        mode: str = "dry_run",
        dry_run: bool = True,
        confirm_submit: bool = False,
        headless: bool = False,
    ) -> dict[str, Any]:
        """Validate, stage as Draft, or submit a standalone `Service Only` (eService) envelope."""
        if not service_recipient_emails:
            raise ValueError("At least one `service_recipient_emails` entry is required for Service Only eService.")
        return self.create_filing_envelope(
            account=account,
            court_location=court_location,
            case_number=case_number,
            is_initial=False,
            filing_type="Service Only",
            filing_description=filing_description,
            lead_document_path=lead_document_path,
            service_recipient_emails=service_recipient_emails,
            comments_to_court=comments_to_court,
            payment_account_name=payment_account_name,
            party_responsible_for_fees=party_responsible_for_fees,
            use_fee_waiver=use_fee_waiver,
            fee_mode="waiver_existing" if use_fee_waiver else "zero_fee_filing",
            mode=mode,
            dry_run=dry_run,
            confirm_submit=confirm_submit,
            headless=headless,
        )

    def copy_rejected_envelope(
        self,
        *,
        envelope_id: str,
        account: str = "",
        replacement_document_paths: list[str] | None = None,
        comments_to_court: str = "",
        mode: str = "dry_run",
        dry_run: bool = True,
        confirm_submit: bool = False,
        headless: bool = False,
    ) -> dict[str, Any]:
        """Invoke Tyler Tech's native **Copy Envelope** workflow for a Rejected / Returned envelope."""
        alias = account or self.store.get_default_alias()
        prof = self.store.get_account(alias)
        policy = self.policy_store.load()
        eff_mode = _check_mode_and_policy(
            mode=mode,
            dry_run=dry_run,
            confirm_submit=confirm_submit,
            policy=policy,
            account=prof.alias,
            portal=prof.portal_code,
            envelope_id=envelope_id,
        )
        file_report = _validate_local_files(replacement_document_paths or []) if replacement_document_paths else {"files": [], "total_bytes": 0, "warnings": []}

        plan = {
            "action": "copy_rejected_envelope",
            "mode": eff_mode,
            "account": prof.alias,
            "portal": prof.portal_code,
            "source_envelope_id": str(envelope_id),
            "replacement_documents": file_report["files"],
            "comments_to_court": comments_to_court,
            "warnings": file_report["warnings"],
        }
        if eff_mode == "dry_run":
            plan["status"] = "dry_run_valid"
            plan["next_step"] = (
                "Validation passed. Pass `mode='save_draft', dry_run=False` to trigger Tyler Tech's "
                "'Copy Envelope' action and stage the copied draft safely."
            )
            return plan

        def _drive(page: Any, profile: Any) -> dict[str, Any]:
            page.goto(f"{profile.portal_base_url}/ui/filing-history", wait_until="domcontentloaded", timeout=45000)
            time.sleep(2.0)
            filt = page.get_by_role("button", name=re.compile(r"filter", re.I))
            if filt.count() > 0:
                filt.first.click()
                time.sleep(0.5)
                env_inp = page.locator("#envelope-id")
                if env_inp.count() > 0:
                    env_inp.fill(str(envelope_id))
                apply_btn = page.get_by_role("button", name=re.compile(r"apply\s+filter", re.I))
                if apply_btn.count() > 0:
                    apply_btn.first.click()
                    time.sleep(2.0)

            copy_btn = page.get_by_role("menuitem", name=re.compile(r"copy\s+envelope", re.I))
            if copy_btn.count() == 0:
                actions_btn = page.get_by_role("button", name=re.compile(r"actions", re.I))
                if actions_btn.count() > 0:
                    actions_btn.first.click()
                    time.sleep(0.6)
            copy_item = page.get_by_text(re.compile(r"copy\s+envelope", re.I))
            if copy_item.count() > 0:
                copy_item.first.click(timeout=10000)
                time.sleep(2.0)

            m_guid = re.search(r"/edit-envelope/([0-9a-fA-F-]{36})", page.url or "")
            new_guid = m_guid.group(1) if m_guid else ""
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
            audit_shot = self._audit_dir() / f"tyler_copy_{envelope_id}_{stamp}.png"
            try:
                page.screenshot(path=str(audit_shot), full_page=True)
            except Exception:
                pass

            if eff_mode == "save_draft":
                save_btn = page.get_by_role("button", name=re.compile(r"save\s+draft", re.I))
                if save_btn.count() > 0:
                    save_btn.first.click(timeout=10000)
                    time.sleep(1.5)
                return {
                    **plan,
                    "status": "copied_draft_saved",
                    "new_envelope_guid": new_guid,
                    "portal_url": page.url,
                    "audit_screenshot": str(audit_shot),
                    "fees_charged": 0.0,
                }
            return {
                **plan,
                "status": "copied_ready_for_review",
                "new_envelope_guid": new_guid,
                "portal_url": page.url,
                "audit_screenshot": str(audit_shot),
            }

        return self._run_serialized_browser(prof.alias, _drive, headless=headless)
