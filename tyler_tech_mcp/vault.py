"""Non-destructive SQLite FTS5 Legal Docket & SHA-256 Conformed-Copy Vault for Tyler Tech.

Stores:
  - Synced envelopes, individual filings, drafts, templates, bookmarks, service contacts, and
    masked payment/waiver accounts under `~/RoshiTylerTech/vault.db`
  - Append-only `envelope_status_history` preserving every status transition and Court Clerk
    Reviewer Comment (`reject_reason`) for full litigation chain-of-custody
  - `envelope_documents` tracking SHA-256 hashes of every downloaded File-Stamped conformed copy,
    Original submitted document, and receipt PDF, plus converted Markdown & OCR metadata
  - `eserve_events` recording every eService / Mail Service recipient delivery / open status
  - `document_pages` + `document_pages_fts` for page-level court OCR & calibrated Decisions search
  - `docket_fts` for millisecond full-text search across envelopes, filings & clerk comments
  - Export generator writing Markdown, CSV, or JSON docket bundles to `~/TylerTechExports/`
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import DEFAULT_EXPORTS_DIR, DEFAULT_VAULT_DIR


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _safe_slug(val: str, fallback: str = "unassigned") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (val or "").strip()).strip("_.")
    return cleaned[:96] or fallback


class DocketVault:
    """SQLite FTS5 vault + organized file store for multi-state Tyler Tech dockets & conformed copies."""

    def __init__(self, vault_dir: Path | None = None) -> None:
        self.vault_dir = Path(vault_dir or DEFAULT_VAULT_DIR)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.vault_dir / "vault.db"
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS envelopes (
                    envelope_id TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'california',
                    efm_envelope_id TEXT DEFAULT '',
                    internal_envelope_id TEXT DEFAULT '',
                    envelope_key TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    validation_status TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    location_description TEXT DEFAULT '',
                    case_category TEXT DEFAULT '',
                    case_category_description TEXT DEFAULT '',
                    case_type TEXT DEFAULT '',
                    case_type_description TEXT DEFAULT '',
                    efm_case_key TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    case_style TEXT DEFAULT '',
                    case_judge TEXT DEFAULT '',
                    filing_attorney_name TEXT DEFAULT '',
                    user_name TEXT DEFAULT '',
                    reject_reason TEXT DEFAULT '',
                    filer_comments TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    fees_total REAL,
                    waiver_selected INTEGER DEFAULT 0,
                    payment_account_key TEXT DEFAULT '',
                    order_id TEXT DEFAULT '',
                    transaction_id TEXT DEFAULT '',
                    is_copy_enabled INTEGER DEFAULT 0,
                    copied_from_envelope_id TEXT DEFAULT '',
                    grace_period_expiration_date TEXT DEFAULT '',
                    submission_date TEXT DEFAULT '',
                    status_date TEXT DEFAULT '',
                    created_at TEXT DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS filings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    envelope_id TEXT NOT NULL,
                    efm_filing_id TEXT DEFAULT '',
                    filing_key TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    filing_code TEXT DEFAULT '',
                    filing_code_description TEXT DEFAULT '',
                    filing_type TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    client_ref TEXT DEFAULT '',
                    submitted_date TEXT DEFAULT '',
                    review_date TEXT DEFAULT '',
                    comments_to_court TEXT DEFAULT '',
                    reviewer_comments TEXT DEFAULT '',
                    courtesy_copy_email TEXT DEFAULT '',
                    preliminary_copy_email TEXT DEFAULT '',
                    can_cancel INTEGER DEFAULT 0,
                    can_file_subsequent INTEGER DEFAULT 0,
                    can_file_appeal INTEGER DEFAULT 0,
                    raw_json TEXT DEFAULT '{}',
                    UNIQUE(envelope_id, efm_filing_id, filing_code, description)
                );

                CREATE TABLE IF NOT EXISTS envelope_status_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    envelope_id TEXT NOT NULL,
                    account_alias TEXT NOT NULL,
                    portal_code TEXT DEFAULT '',
                    previous_status TEXT DEFAULT '',
                    new_status TEXT NOT NULL,
                    reject_reason TEXT DEFAULT '',
                    observed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS envelope_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    envelope_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'file_stamped',
                    title TEXT DEFAULT '',
                    filename TEXT DEFAULT '',
                    doc_status TEXT DEFAULT '',
                    local_path TEXT DEFAULT '',
                    sha256 TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    content_type TEXT DEFAULT '',
                    downloaded_at TEXT DEFAULT '',
                    markdown_path TEXT DEFAULT '',
                    manifest_path TEXT DEFAULT '',
                    markdown_sha256 TEXT DEFAULT '',
                    page_count INTEGER DEFAULT 0,
                    stamp_summary TEXT DEFAULT '',
                    checkbox_count INTEGER DEFAULT 0,
                    checked_count INTEGER DEFAULT 0,
                    converter_engine TEXT DEFAULT '',
                    converted_at TEXT DEFAULT '',
                    UNIQUE(envelope_id, doc_id, category)
                );

                CREATE TABLE IF NOT EXISTS eserve_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    envelope_id TEXT NOT NULL,
                    recipient_name TEXT DEFAULT '',
                    recipient_email TEXT NOT NULL,
                    associated_party TEXT DEFAULT '',
                    service_method TEXT DEFAULT '',
                    filing_code TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    sent_at TEXT DEFAULT '',
                    opened_at TEXT DEFAULT '',
                    is_opened INTEGER DEFAULT 0,
                    administrative_copy TEXT DEFAULT '',
                    observed_at TEXT NOT NULL,
                    UNIQUE(envelope_id, recipient_email, service_method, filing_code)
                );

                CREATE TABLE IF NOT EXISTS drafts (
                    draft_id TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'california',
                    envelope_key TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    case_style TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    location_description TEXT DEFAULT '',
                    case_category TEXT DEFAULT '',
                    case_type TEXT DEFAULT '',
                    case_judge TEXT DEFAULT '',
                    user_name TEXT DEFAULT '',
                    created_at TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS service_contacts (
                    contact_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'california',
                    service_contact_id TEXT DEFAULT '',
                    efm_key TEXT DEFAULT '',
                    formatted_name TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    secondary_email TEXT DEFAULT '',
                    firm_name TEXT DEFAULT '',
                    phone_number TEXT DEFAULT '',
                    is_public INTEGER DEFAULT 0,
                    is_in_firm_master_list INTEGER DEFAULT 0,
                    is_mail_service_contact INTEGER DEFAULT 0,
                    ineligible_for_electronic_service INTEGER DEFAULT 0,
                    address TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS templates (
                    template_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'california',
                    template_id TEXT DEFAULT '',
                    template_key TEXT DEFAULT '',
                    name TEXT DEFAULT '',
                    is_favorite INTEGER DEFAULT 0,
                    is_initial INTEGER DEFAULT 0,
                    location_description TEXT DEFAULT '',
                    case_category_description TEXT DEFAULT '',
                    case_type_description TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bookmarks (
                    bookmark_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'california',
                    case_number TEXT DEFAULT '',
                    case_style TEXT DEFAULT '',
                    location TEXT DEFAULT '',
                    location_description TEXT DEFAULT '',
                    efm_case_key TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS payment_accounts (
                    account_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'california',
                    identifier TEXT DEFAULT '',
                    name TEXT DEFAULT '',
                    type TEXT DEFAULT '',
                    is_waiver INTEGER DEFAULT 0,
                    waiver_type TEXT DEFAULT '',
                    card_type TEXT DEFAULT '',
                    card_last4 TEXT DEFAULT '',
                    is_active INTEGER DEFAULT 1,
                    last_synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS document_pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    envelope_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    case_number TEXT DEFAULT '',
                    doc_title TEXT DEFAULT '',
                    markdown_path TEXT DEFAULT '',
                    rendered_png_path TEXT DEFAULT '',
                    text_source TEXT DEFAULT '',
                    is_pleading_layout INTEGER DEFAULT 0,
                    is_scanned INTEGER DEFAULT 0,
                    checkbox_count INTEGER DEFAULT 0,
                    checked_count INTEGER DEFAULT 0,
                    checkboxes_json TEXT DEFAULT '[]',
                    stamp_text TEXT DEFAULT '',
                    vlm_model TEXT DEFAULT '',
                    warnings_json TEXT DEFAULT '[]',
                    text TEXT DEFAULT '',
                    indexed_at TEXT NOT NULL,
                    UNIQUE(envelope_id, doc_id, category, page_number)
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS document_pages_fts USING fts5(
                    envelope_id,
                    doc_id,
                    case_number,
                    doc_title,
                    stamp_text,
                    checkbox_labels,
                    text,
                    tokenize='porter unicode61'
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS docket_fts USING fts5(
                    envelope_id,
                    portal_code,
                    case_number,
                    case_style,
                    location_description,
                    status,
                    reject_reason,
                    filings_text,
                    doc_titles,
                    tokenize='porter unicode61'
                );
                """
            )

    def envelope_storage_dir(self, case_number: str, envelope_id: str, subdir: str = "file_stamped") -> Path:
        """Canonical local folder: `~/RoshiTylerTech/cases/<case_number>/envelopes/<envelope_id>/<subdir>/`."""
        d = (
            self.vault_dir
            / "cases"
            / _safe_slug(case_number, "no_case_number")
            / "envelopes"
            / _safe_slug(str(envelope_id), "envelope")
            / _safe_slug(subdir, "docs")
        )
        d.mkdir(parents=True, exist_ok=True)
        return d

    # Alias for converter.py compatibility
    def order_storage_dir(self, case_number: str, order_id: str, subdir: str = "returned") -> Path:
        mapped = "file_stamped" if subdir == "returned" else ("original" if subdir == "your_files" else subdir)
        return self.envelope_storage_dir(case_number, order_id, subdir=mapped)

    def _refresh_fts_row(self, conn: sqlite3.Connection, envelope_id: str) -> None:
        row = conn.execute("SELECT * FROM envelopes WHERE envelope_id = ?", (envelope_id,)).fetchone()
        conn.execute("DELETE FROM docket_fts WHERE envelope_id = ?", (envelope_id,))
        if not row:
            return
        f_rows = conn.execute(
            "SELECT filing_code, filing_code_description, description, filing_type, reviewer_comments, comments_to_court, client_ref FROM filings WHERE envelope_id = ?",
            (envelope_id,),
        ).fetchall()
        filings_text = " ".join(
            " ".join(str(r[k] or "") for k in r.keys()) for r in f_rows
        ).strip()
        d_rows = conn.execute(
            "SELECT title, filename, stamp_summary FROM envelope_documents WHERE envelope_id = ?",
            (envelope_id,),
        ).fetchall()
        doc_titles = " ".join(
            f"{r['title'] or ''} {r['filename'] or ''} {r['stamp_summary'] or ''}" for r in d_rows
        ).strip()
        conn.execute(
            """
            INSERT INTO docket_fts (
                envelope_id, portal_code, case_number, case_style, location_description,
                status, reject_reason, filings_text, doc_titles
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                envelope_id,
                row["portal_code"] or "",
                row["case_number"] or "",
                row["case_style"] or "",
                row["location_description"] or "",
                row["status"] or "",
                row["reject_reason"] or "",
                filings_text,
                doc_titles,
            ),
        )

    def upsert_envelope(
        self,
        envelope: dict[str, Any],
        *,
        account_alias: str = "default",
    ) -> dict[str, Any]:
        """Upsert an envelope + nested filings + eService recipients, recording append-only status transitions."""
        eid = str(envelope.get("envelope_id") or envelope.get("efm_envelope_id") or envelope.get("envelope_key") or "")
        if not eid:
            raise ValueError("Envelope missing envelope_id")
        now = _now_iso()
        new_status = str(envelope.get("status") or "")
        new_reject = str(envelope.get("reject_reason") or "")
        portal_code = str(envelope.get("portal_code") or "california")

        with self._connect() as conn:
            prev = conn.execute(
                "SELECT status, reject_reason, first_seen_at FROM envelopes WHERE envelope_id = ?",
                (eid,),
            ).fetchone()
            prev_status = prev["status"] if prev else ""
            prev_reject = prev["reject_reason"] if prev else ""
            first_seen = prev["first_seen_at"] if prev else now
            is_new = prev is None
            status_changed = bool(not is_new and new_status and new_status != prev_status)
            clerk_msg_changed = bool(new_reject and new_reject != prev_reject)

            conn.execute(
                """
                INSERT INTO envelopes (
                    envelope_id, account_alias, portal_code, efm_envelope_id, internal_envelope_id,
                    envelope_key, status, validation_status, location, location_description,
                    case_category, case_category_description, case_type, case_type_description,
                    efm_case_key, case_number, case_style, case_judge, filing_attorney_name,
                    user_name, reject_reason, filer_comments, notes, fees_total, waiver_selected,
                    payment_account_key, order_id, transaction_id, is_copy_enabled,
                    copied_from_envelope_id, grace_period_expiration_date, submission_date,
                    status_date, created_at, first_seen_at, last_synced_at, raw_json
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(envelope_id) DO UPDATE SET
                    account_alias = excluded.account_alias,
                    portal_code = COALESCE(NULLIF(excluded.portal_code, ''), envelopes.portal_code),
                    efm_envelope_id = COALESCE(NULLIF(excluded.efm_envelope_id, ''), envelopes.efm_envelope_id),
                    internal_envelope_id = COALESCE(NULLIF(excluded.internal_envelope_id, ''), envelopes.internal_envelope_id),
                    envelope_key = COALESCE(NULLIF(excluded.envelope_key, ''), envelopes.envelope_key),
                    status = COALESCE(NULLIF(excluded.status, ''), envelopes.status),
                    validation_status = COALESCE(NULLIF(excluded.validation_status, ''), envelopes.validation_status),
                    location = COALESCE(NULLIF(excluded.location, ''), envelopes.location),
                    location_description = COALESCE(NULLIF(excluded.location_description, ''), envelopes.location_description),
                    case_category = COALESCE(NULLIF(excluded.case_category, ''), envelopes.case_category),
                    case_category_description = COALESCE(NULLIF(excluded.case_category_description, ''), envelopes.case_category_description),
                    case_type = COALESCE(NULLIF(excluded.case_type, ''), envelopes.case_type),
                    case_type_description = COALESCE(NULLIF(excluded.case_type_description, ''), envelopes.case_type_description),
                    efm_case_key = COALESCE(NULLIF(excluded.efm_case_key, ''), envelopes.efm_case_key),
                    case_number = COALESCE(NULLIF(excluded.case_number, ''), envelopes.case_number),
                    case_style = COALESCE(NULLIF(excluded.case_style, ''), envelopes.case_style),
                    case_judge = COALESCE(NULLIF(excluded.case_judge, ''), envelopes.case_judge),
                    filing_attorney_name = COALESCE(NULLIF(excluded.filing_attorney_name, ''), envelopes.filing_attorney_name),
                    user_name = COALESCE(NULLIF(excluded.user_name, ''), envelopes.user_name),
                    reject_reason = COALESCE(NULLIF(excluded.reject_reason, ''), envelopes.reject_reason),
                    filer_comments = COALESCE(NULLIF(excluded.filer_comments, ''), envelopes.filer_comments),
                    notes = COALESCE(NULLIF(excluded.notes, ''), envelopes.notes),
                    fees_total = COALESCE(excluded.fees_total, envelopes.fees_total),
                    waiver_selected = CASE WHEN excluded.waiver_selected = 1 THEN 1 ELSE envelopes.waiver_selected END,
                    payment_account_key = COALESCE(NULLIF(excluded.payment_account_key, ''), envelopes.payment_account_key),
                    order_id = COALESCE(NULLIF(excluded.order_id, ''), envelopes.order_id),
                    transaction_id = COALESCE(NULLIF(excluded.transaction_id, ''), envelopes.transaction_id),
                    is_copy_enabled = excluded.is_copy_enabled,
                    copied_from_envelope_id = COALESCE(NULLIF(excluded.copied_from_envelope_id, ''), envelopes.copied_from_envelope_id),
                    grace_period_expiration_date = COALESCE(NULLIF(excluded.grace_period_expiration_date, ''), envelopes.grace_period_expiration_date),
                    submission_date = COALESCE(NULLIF(excluded.submission_date, ''), envelopes.submission_date),
                    status_date = COALESCE(NULLIF(excluded.status_date, ''), envelopes.status_date),
                    created_at = COALESCE(NULLIF(excluded.created_at, ''), envelopes.created_at),
                    last_synced_at = excluded.last_synced_at,
                    raw_json = excluded.raw_json
                """,
                (
                    eid,
                    account_alias,
                    portal_code,
                    str(envelope.get("efm_envelope_id") or ""),
                    str(envelope.get("internal_envelope_id") or ""),
                    str(envelope.get("envelope_key") or ""),
                    new_status,
                    str(envelope.get("validation_status") or ""),
                    str(envelope.get("location") or ""),
                    str(envelope.get("location_description") or ""),
                    str(envelope.get("case_category") or ""),
                    str(envelope.get("case_category_description") or ""),
                    str(envelope.get("case_type") or ""),
                    str(envelope.get("case_type_description") or ""),
                    str(envelope.get("efm_case_key") or ""),
                    str(envelope.get("case_number") or ""),
                    str(envelope.get("case_style") or ""),
                    str(envelope.get("case_judge") or ""),
                    str(envelope.get("filing_attorney_name") or ""),
                    str(envelope.get("user_name") or ""),
                    new_reject,
                    str(envelope.get("filer_comments") or ""),
                    str(envelope.get("notes") or ""),
                    envelope.get("fees_total"),
                    1 if envelope.get("waiver_selected") else 0,
                    str(envelope.get("payment_account_key") or ""),
                    str(envelope.get("order_id") or ""),
                    str(envelope.get("transaction_id") or ""),
                    1 if envelope.get("is_copy_enabled") else 0,
                    str(envelope.get("copied_from_envelope_id") or ""),
                    str(envelope.get("grace_period_expiration_date") or ""),
                    str(envelope.get("submission_date") or ""),
                    str(envelope.get("status_date") or ""),
                    str(envelope.get("created_at") or ""),
                    first_seen,
                    now,
                    json.dumps(envelope.get("raw") or envelope, default=str),
                ),
            )

            if is_new or status_changed or clerk_msg_changed:
                conn.execute(
                    """
                    INSERT INTO envelope_status_history (
                        envelope_id, account_alias, portal_code, previous_status,
                        new_status, reject_reason, observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (eid, account_alias, portal_code, prev_status, new_status or prev_status, new_reject, now),
                )

            for f in envelope.get("filings") or []:
                conn.execute(
                    """
                    INSERT INTO filings (
                        envelope_id, efm_filing_id, filing_key, status, filing_code,
                        filing_code_description, filing_type, description, client_ref,
                        submitted_date, review_date, comments_to_court, reviewer_comments,
                        courtesy_copy_email, preliminary_copy_email, can_cancel,
                        can_file_subsequent, can_file_appeal, raw_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(envelope_id, efm_filing_id, filing_code, description) DO UPDATE SET
                        status = COALESCE(NULLIF(excluded.status, ''), filings.status),
                        filing_code_description = COALESCE(NULLIF(excluded.filing_code_description, ''), filings.filing_code_description),
                        filing_type = COALESCE(NULLIF(excluded.filing_type, ''), filings.filing_type),
                        review_date = COALESCE(NULLIF(excluded.review_date, ''), filings.review_date),
                        comments_to_court = COALESCE(NULLIF(excluded.comments_to_court, ''), filings.comments_to_court),
                        reviewer_comments = COALESCE(NULLIF(excluded.reviewer_comments, ''), filings.reviewer_comments),
                        courtesy_copy_email = COALESCE(NULLIF(excluded.courtesy_copy_email, ''), filings.courtesy_copy_email),
                        preliminary_copy_email = COALESCE(NULLIF(excluded.preliminary_copy_email, ''), filings.preliminary_copy_email),
                        can_cancel = excluded.can_cancel,
                        can_file_subsequent = excluded.can_file_subsequent,
                        can_file_appeal = excluded.can_file_appeal,
                        raw_json = excluded.raw_json
                    """,
                    (
                        eid,
                        str(f.get("efm_filing_id") or ""),
                        str(f.get("filing_key") or ""),
                        str(f.get("status") or ""),
                        str(f.get("filing_code") or ""),
                        str(f.get("filing_code_description") or ""),
                        str(f.get("filing_type") or ""),
                        str(f.get("description") or ""),
                        str(f.get("client_ref") or ""),
                        str(f.get("submitted_date") or ""),
                        str(f.get("review_date") or ""),
                        str(f.get("comments_to_court") or ""),
                        str(f.get("reviewer_comments") or ""),
                        str(f.get("courtesy_copy_email") or ""),
                        str(f.get("preliminary_copy_email") or ""),
                        1 if f.get("can_cancel") else 0,
                        1 if f.get("can_file_subsequent") else 0,
                        1 if f.get("can_file_appeal") else 0,
                        json.dumps(f.get("raw") or f, default=str),
                    ),
                )

            new_eserve_opens: list[dict[str, Any]] = []
            for s in envelope.get("service_recipients") or []:
                rec_email = str(s.get("recipient_email") or "")
                if not rec_email:
                    continue
                prev_s = conn.execute(
                    "SELECT is_opened FROM eserve_events WHERE envelope_id = ? AND recipient_email = ? AND service_method = ? AND filing_code = ?",
                    (eid, rec_email, str(s.get("service_method") or ""), str(s.get("filing_code") or "")),
                ).fetchone()
                is_opened = 1 if s.get("is_opened") else 0
                if is_opened and (not prev_s or not prev_s["is_opened"]):
                    new_eserve_opens.append(s)
                conn.execute(
                    """
                    INSERT INTO eserve_events (
                        envelope_id, recipient_name, recipient_email, associated_party,
                        service_method, filing_code, status, sent_at, opened_at, is_opened,
                        administrative_copy, observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(envelope_id, recipient_email, service_method, filing_code) DO UPDATE SET
                        recipient_name = COALESCE(NULLIF(excluded.recipient_name, ''), eserve_events.recipient_name),
                        status = COALESCE(NULLIF(excluded.status, ''), eserve_events.status),
                        sent_at = COALESCE(NULLIF(excluded.sent_at, ''), eserve_events.sent_at),
                        opened_at = COALESCE(NULLIF(excluded.opened_at, ''), eserve_events.opened_at),
                        is_opened = MAX(eserve_events.is_opened, excluded.is_opened),
                        observed_at = excluded.observed_at
                    """,
                    (
                        eid,
                        str(s.get("recipient_name") or ""),
                        rec_email,
                        str(s.get("associated_party") or ""),
                        str(s.get("service_method") or ""),
                        str(s.get("filing_code") or ""),
                        str(s.get("status") or ""),
                        str(s.get("sent_at") or ""),
                        str(s.get("opened_at") or ""),
                        is_opened,
                        str(s.get("administrative_copy") or ""),
                        now,
                    ),
                )

            self._refresh_fts_row(conn, eid)

        return {
            "envelope_id": eid,
            "is_new": is_new,
            "status_changed": status_changed,
            "previous_status": prev_status,
            "new_status": new_status,
            "clerk_message_changed": clerk_msg_changed,
            "new_eserve_opens": new_eserve_opens,
        }

    def upsert_drafts(self, drafts: list[dict[str, Any]], *, account_alias: str = "default", portal_code: str = "california") -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for d in drafts:
                did = str(d.get("envelope_id") or d.get("internal_envelope_id") or d.get("envelope_key") or "")
                if not did:
                    continue
                conn.execute(
                    """
                    INSERT INTO drafts (
                        draft_id, account_alias, portal_code, envelope_key, case_number,
                        case_style, location, location_description, case_category, case_type,
                        case_judge, user_name, created_at, last_synced_at, raw_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(draft_id) DO UPDATE SET
                        case_number = excluded.case_number,
                        case_style = excluded.case_style,
                        location_description = excluded.location_description,
                        last_synced_at = excluded.last_synced_at,
                        raw_json = excluded.raw_json
                    """,
                    (
                        did,
                        account_alias,
                        portal_code,
                        str(d.get("envelope_key") or ""),
                        str(d.get("case_number") or ""),
                        str(d.get("case_style") or ""),
                        str(d.get("location") or ""),
                        str(d.get("location_description") or ""),
                        str(d.get("case_category_description") or d.get("case_category") or ""),
                        str(d.get("case_type_description") or d.get("case_type") or ""),
                        str(d.get("case_judge") or ""),
                        str(d.get("user_name") or ""),
                        str(d.get("created_at") or ""),
                        now,
                        json.dumps(d.get("raw") or d, default=str),
                    ),
                )
                count += 1
        return count

    def upsert_service_contacts(self, contacts: list[dict[str, Any]], *, account_alias: str = "default", portal_code: str = "california") -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for c in contacts:
                cid = str(c.get("service_contact_id") or c.get("efm_key") or c.get("email") or "")
                if not cid:
                    continue
                uid = f"{account_alias}:{portal_code}:{cid}"
                conn.execute(
                    """
                    INSERT INTO service_contacts (
                        contact_uid, account_alias, portal_code, service_contact_id, efm_key,
                        formatted_name, email, secondary_email, firm_name, phone_number,
                        is_public, is_in_firm_master_list, is_mail_service_contact,
                        ineligible_for_electronic_service, address, last_synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(contact_uid) DO UPDATE SET
                        formatted_name = excluded.formatted_name,
                        email = excluded.email,
                        firm_name = excluded.firm_name,
                        phone_number = excluded.phone_number,
                        ineligible_for_electronic_service = excluded.ineligible_for_electronic_service,
                        last_synced_at = excluded.last_synced_at
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        str(c.get("service_contact_id") or ""),
                        str(c.get("efm_key") or ""),
                        str(c.get("formatted_name") or ""),
                        str(c.get("email") or ""),
                        str(c.get("secondary_email") or ""),
                        str(c.get("firm_name") or ""),
                        str(c.get("phone_number") or ""),
                        1 if c.get("is_public") else 0,
                        1 if c.get("is_in_firm_master_list") else 0,
                        1 if c.get("is_mail_service_contact") else 0,
                        1 if c.get("ineligible_for_electronic_service") else 0,
                        str(c.get("address") or ""),
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_templates(self, templates: list[dict[str, Any]], *, account_alias: str = "default", portal_code: str = "california") -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for t in templates:
                tid = str(t.get("template_id") or t.get("template_key") or t.get("name") or "")
                if not tid:
                    continue
                uid = f"{account_alias}:{portal_code}:{tid}"
                conn.execute(
                    """
                    INSERT INTO templates (
                        template_uid, account_alias, portal_code, template_id, template_key,
                        name, is_favorite, is_initial, location_description,
                        case_category_description, case_type_description, last_synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(template_uid) DO UPDATE SET
                        name = excluded.name,
                        is_favorite = excluded.is_favorite,
                        location_description = excluded.location_description,
                        last_synced_at = excluded.last_synced_at
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        str(t.get("template_id") or ""),
                        str(t.get("template_key") or ""),
                        str(t.get("name") or ""),
                        1 if t.get("is_favorite") else 0,
                        1 if t.get("is_initial") else 0,
                        str(t.get("location_description") or ""),
                        str(t.get("case_category_description") or ""),
                        str(t.get("case_type_description") or ""),
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_bookmarks(self, bookmarks: list[dict[str, Any]], *, account_alias: str = "default", portal_code: str = "california") -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for b in bookmarks:
                bid = str(b.get("bookmark_id") or b.get("case_number") or "")
                if not bid:
                    continue
                uid = f"{account_alias}:{portal_code}:{bid}"
                conn.execute(
                    """
                    INSERT INTO bookmarks (
                        bookmark_uid, account_alias, portal_code, case_number, case_style,
                        location, location_description, efm_case_key, last_synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(bookmark_uid) DO UPDATE SET
                        case_style = excluded.case_style,
                        location_description = excluded.location_description,
                        last_synced_at = excluded.last_synced_at
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        str(b.get("case_number") or ""),
                        str(b.get("case_style") or ""),
                        str(b.get("location") or ""),
                        str(b.get("location_description") or ""),
                        str(b.get("efm_case_key") or ""),
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_payment_accounts(self, accounts: list[dict[str, Any]], *, account_alias: str = "default", portal_code: str = "california") -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for a in accounts:
                aid = str(a.get("identifier") or a.get("name") or "")
                if not aid:
                    continue
                uid = f"{account_alias}:{portal_code}:{aid}"
                conn.execute(
                    """
                    INSERT INTO payment_accounts (
                        account_uid, account_alias, portal_code, identifier, name, type,
                        is_waiver, waiver_type, card_type, card_last4, is_active, last_synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_uid) DO UPDATE SET
                        name = excluded.name,
                        is_active = excluded.is_active,
                        last_synced_at = excluded.last_synced_at
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        str(a.get("identifier") or ""),
                        str(a.get("name") or ""),
                        str(a.get("type") or ""),
                        1 if a.get("is_waiver") else 0,
                        str(a.get("waiver_type") or ""),
                        str(a.get("card_type") or ""),
                        str(a.get("card_last4") or ""),
                        1 if a.get("is_active", True) else 0,
                        now,
                    ),
                )
                count += 1
        return count

    # --- Documents, Markdown Conversion & Page-Level FTS5 ---

    def record_document(
        self,
        *,
        order_id: str = "",
        envelope_id: str = "",
        doc_id: str,
        category: str = "file_stamped",
        title: str = "",
        filename: str = "",
        doc_status: str = "",
        local_path: str = "",
        sha256: str = "",
        size_bytes: int = 0,
        content_type: str = "",
        downloaded_at: str = "",
    ) -> None:
        eid = str(envelope_id or order_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO envelope_documents (
                    envelope_id, doc_id, category, title, filename, doc_status,
                    local_path, sha256, size_bytes, content_type, downloaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(envelope_id, doc_id, category) DO UPDATE SET
                    title = COALESCE(NULLIF(excluded.title, ''), envelope_documents.title),
                    filename = COALESCE(NULLIF(excluded.filename, ''), envelope_documents.filename),
                    doc_status = COALESCE(NULLIF(excluded.doc_status, ''), envelope_documents.doc_status),
                    local_path = COALESCE(NULLIF(excluded.local_path, ''), envelope_documents.local_path),
                    sha256 = COALESCE(NULLIF(excluded.sha256, ''), envelope_documents.sha256),
                    size_bytes = CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE envelope_documents.size_bytes END,
                    content_type = COALESCE(NULLIF(excluded.content_type, ''), envelope_documents.content_type),
                    downloaded_at = COALESCE(NULLIF(excluded.downloaded_at, ''), envelope_documents.downloaded_at)
                """,
                (
                    eid,
                    str(doc_id),
                    category,
                    title,
                    filename,
                    doc_status,
                    local_path,
                    sha256,
                    int(size_bytes or 0),
                    content_type,
                    downloaded_at or _now_iso(),
                ),
            )
            self._refresh_fts_row(conn, eid)

    def record_document_markdown(
        self,
        *,
        order_id: str = "",
        envelope_id: str = "",
        doc_id: str,
        category: str = "file_stamped",
        markdown_path: str = "",
        manifest_path: str = "",
        markdown_sha256: str = "",
        page_count: int = 0,
        stamp_summary: str = "",
        checkbox_count: int = 0,
        checked_count: int = 0,
        converter_engine: str = "",
        converted_at: str = "",
    ) -> None:
        eid = str(envelope_id or order_id)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE envelope_documents SET
                    markdown_path = ?,
                    manifest_path = ?,
                    markdown_sha256 = ?,
                    page_count = ?,
                    stamp_summary = ?,
                    checkbox_count = ?,
                    checked_count = ?,
                    converter_engine = ?,
                    converted_at = ?
                WHERE envelope_id = ? AND doc_id = ? AND category = ?
                """,
                (
                    markdown_path,
                    manifest_path,
                    markdown_sha256,
                    int(page_count or 0),
                    stamp_summary,
                    int(checkbox_count or 0),
                    int(checked_count or 0),
                    converter_engine,
                    converted_at or _now_iso(),
                    eid,
                    str(doc_id),
                    category,
                ),
            )
            self._refresh_fts_row(conn, eid)

    def record_document_pages(
        self,
        *,
        order_id: str = "",
        envelope_id: str = "",
        doc_id: str,
        category: str,
        case_number: str,
        doc_title: str,
        markdown_path: str,
        pages: list[dict[str, Any]],
    ) -> int:
        now = _now_iso()
        eid = str(envelope_id or order_id)
        did = str(doc_id)
        written = 0
        with self._connect() as conn:
            existing_ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM document_pages WHERE envelope_id = ? AND doc_id = ? AND category = ?",
                    (eid, did, category),
                ).fetchall()
            ]
            for row_id in existing_ids:
                conn.execute("DELETE FROM document_pages_fts WHERE rowid = ?", (row_id,))
            conn.execute(
                "DELETE FROM document_pages WHERE envelope_id = ? AND doc_id = ? AND category = ?",
                (eid, did, category),
            )
            for pr in pages:
                pnum = int(pr.get("page_number") or 0)
                if pnum <= 0:
                    continue
                cbs = pr.get("checkboxes") or []
                cb_labels = " ; ".join(
                    f"[{'X' if cb.get('checked') else ' '}] {cb.get('label') or ''}"
                    for cb in cbs
                    if cb.get("label")
                )
                stamp_txt = str(pr.get("stamp_text") or "")
                body_txt = str(pr.get("text") or "")
                cur = conn.execute(
                    """
                    INSERT INTO document_pages (
                        envelope_id, doc_id, category, page_number, case_number, doc_title,
                        markdown_path, rendered_png_path, text_source, is_pleading_layout,
                        is_scanned, checkbox_count, checked_count, checkboxes_json,
                        stamp_text, vlm_model, warnings_json, text, indexed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        eid,
                        did,
                        category,
                        pnum,
                        case_number,
                        doc_title,
                        markdown_path,
                        str(pr.get("rendered_png_path") or ""),
                        str(pr.get("text_source") or ""),
                        1 if pr.get("is_pleading_layout") else 0,
                        1 if pr.get("is_scanned") else 0,
                        int(pr.get("checkbox_count") or len(cbs)),
                        int(pr.get("checked_count") or sum(1 for c in cbs if c.get("checked"))),
                        json.dumps(cbs, default=str),
                        stamp_txt,
                        str(pr.get("vlm_model") or ""),
                        json.dumps(pr.get("warnings") or [], default=str),
                        body_txt,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO document_pages_fts (
                        rowid, envelope_id, doc_id, case_number, doc_title,
                        stamp_text, checkbox_labels, text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cur.lastrowid, eid, did, case_number, doc_title, stamp_txt, cb_labels, body_txt),
                )
                written += 1
        return written

    def list_documents_for_processing(
        self,
        *,
        categories: list[str] | None = None,
        case_number: str = "",
        order_ids: list[str] | None = None,
        envelope_ids: list[str] | None = None,
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if categories:
            mapped = []
            for c in categories:
                mapped.append(c)
                if c == "returned":
                    mapped.append("file_stamped")
                elif c == "your_files":
                    mapped.append("original")
            ph = ",".join("?" for _ in mapped)
            clauses.append(f"d.category IN ({ph})")
            params.extend(mapped)
        if case_number:
            clauses.append("LOWER(e.case_number) LIKE LOWER(?)")
            params.append(f"%{case_number}%")
        ids = envelope_ids or order_ids
        if ids:
            ph = ",".join("?" for _ in ids)
            clauses.append(f"d.envelope_id IN ({ph})")
            params.extend(str(x) for x in ids)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        lim_sql = " LIMIT ?" if limit and int(limit) > 0 else ""
        if lim_sql:
            params.append(int(limit))
        sql = f"""
            SELECT d.*, d.envelope_id AS order_id, e.account_alias, e.portal_code, e.case_number,
                   e.case_style AS case_title, e.location_description AS court,
                   e.status AS order_status, e.submission_date AS filed_at, e.created_at
            FROM envelope_documents d
            JOIN envelopes e ON e.envelope_id = d.envelope_id
            {where}
            ORDER BY e.submission_date DESC, e.created_at DESC, d.category, d.id
            {lim_sql}
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def count_indexed_pages(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM document_pages").fetchone()[0])

    def search_document_pages(
        self,
        *,
        query: str = "",
        case_number: str = "",
        order_id: str = "",
        envelope_id: str = "",
        order_status: str = "",
        category: str = "",
        doc_status: str = "",
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        eid = envelope_id or order_id
        if case_number:
            clauses.append("LOWER(p.case_number) LIKE LOWER(?)")
            params.append(f"%{case_number}%")
        if eid:
            clauses.append("p.envelope_id = ?")
            params.append(str(eid))
        if order_status:
            clauses.append("LOWER(e.status) LIKE LOWER(?)")
            params.append(f"%{order_status}%")
        if category:
            c_low = category.strip().lower()
            if c_low in ("filed", "your_files", "original"):
                clauses.append("p.category IN ('original', 'your_files', 'lead')")
            else:
                clauses.append("p.category IN ('file_stamped', 'returned')")
        if doc_status:
            clauses.append("LOWER(d.doc_status) LIKE LOWER(?)")
            params.append(f"%{doc_status}%")

        q = (query or "").strip()
        with self._connect() as conn:
            if q:
                if " OR " in q:
                    parts = [re.findall(r"[A-Za-z0-9_.-]+", seg) for seg in q.split(" OR ")]
                    fts_terms = [" ".join(f'"{t}"*' for t in grp) for grp in parts if grp]
                    fts_expr = " OR ".join(fts_terms)
                else:
                    toks = re.findall(r"[A-Za-z0-9_.-]+", q)
                    fts_expr = " ".join(f'"{t}"*' for t in toks)
                if not fts_expr:
                    return []
                where_extra = (" AND " + " AND ".join(clauses)) if clauses else ""
                sql = f"""
                    SELECT p.*, p.envelope_id AS order_id, e.status AS order_status, e.portal_code,
                           e.location_description AS court, e.submission_date AS filed_at,
                           d.filename, d.local_path, d.doc_status,
                           bm25(document_pages_fts) AS bm25_score,
                           snippet(document_pages_fts, 6, '[', ']', ' ... ', 28) AS snippet
                    FROM document_pages_fts f
                    JOIN document_pages p ON p.id = f.rowid
                    LEFT JOIN envelopes e ON e.envelope_id = p.envelope_id
                    LEFT JOIN envelope_documents d ON d.envelope_id = p.envelope_id AND d.doc_id = p.doc_id AND d.category = p.category
                    WHERE document_pages_fts MATCH ? {where_extra}
                    ORDER BY bm25_score ASC
                    LIMIT ?
                """
                rows = conn.execute(sql, [fts_expr, *params, max(1, int(limit))]).fetchall()
            else:
                where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
                sql = f"""
                    SELECT p.*, p.envelope_id AS order_id, e.status AS order_status, e.portal_code,
                           e.location_description AS court, e.submission_date AS filed_at,
                           d.filename, d.local_path, d.doc_status,
                           0.0 AS bm25_score,
                           substr(p.text, 1, 240) AS snippet
                    FROM document_pages p
                    LEFT JOIN envelopes e ON e.envelope_id = p.envelope_id
                    LEFT JOIN envelope_documents d ON d.envelope_id = p.envelope_id AND d.doc_id = p.doc_id AND d.category = p.category
                    {where}
                    ORDER BY e.submission_date DESC, p.page_number ASC
                    LIMIT ?
                """
                rows = conn.execute(sql, [*params, max(1, int(limit))]).fetchall()
            return [dict(r) for r in rows]

    # --- Queries, Filters & Exports ---

    def list_envelopes(
        self,
        *,
        account_alias: str = "",
        portal_code: str = "",
        status: str = "",
        case_number: str = "",
        location: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if account_alias:
            clauses.append("LOWER(account_alias) = LOWER(?)")
            params.append(account_alias)
        if portal_code:
            clauses.append("LOWER(portal_code) = LOWER(?)")
            params.append(portal_code)
        if status:
            clauses.append("LOWER(status) LIKE LOWER(?)")
            params.append(f"%{status}%")
        if case_number:
            clauses.append("LOWER(case_number) LIKE LOWER(?)")
            params.append(f"%{case_number}%")
        if location:
            clauses.append("(LOWER(location) LIKE LOWER(?) OR LOWER(location_description) LIKE LOWER(?))")
            params.extend([f"%{location}%", f"%{location}%"])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT * FROM envelopes {where}
            ORDER BY COALESCE(NULLIF(submission_date, ''), created_at, last_synced_at) DESC
            LIMIT ?
        """
        params.append(max(1, min(500, int(limit))))
        with self._connect() as conn:
            out: list[dict[str, Any]] = []
            for r in conn.execute(sql, params).fetchall():
                d = dict(r)
                d.pop("raw_json", None)
                d["filings"] = [
                    {k: v for k, v in dict(fr).items() if k != "raw_json"}
                    for fr in conn.execute("SELECT * FROM filings WHERE envelope_id = ?", (d["envelope_id"],)).fetchall()
                ]
                d["document_count"] = int(
                    conn.execute("SELECT COUNT(*) FROM envelope_documents WHERE envelope_id = ?", (d["envelope_id"],)).fetchone()[0]
                )
                out.append(d)
            return out

    def get_envelope(self, envelope_id: str) -> dict[str, Any] | None:
        eid = str(envelope_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM envelopes WHERE envelope_id = ? OR efm_envelope_id = ? OR envelope_key = ?",
                (eid, eid, eid),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d.pop("raw_json", None)
            actual_id = d["envelope_id"]
            d["filings"] = [
                {k: v for k, v in dict(fr).items() if k != "raw_json"}
                for fr in conn.execute("SELECT * FROM filings WHERE envelope_id = ?", (actual_id,)).fetchall()
            ]
            d["documents"] = [
                dict(dr) for dr in conn.execute("SELECT * FROM envelope_documents WHERE envelope_id = ?", (actual_id,)).fetchall()
            ]
            d["eserve_events"] = [
                dict(er) for er in conn.execute("SELECT * FROM eserve_events WHERE envelope_id = ?", (actual_id,)).fetchall()
            ]
            d["status_history"] = [
                dict(hr)
                for hr in conn.execute(
                    "SELECT * FROM envelope_status_history WHERE envelope_id = ? ORDER BY observed_at DESC",
                    (actual_id,),
                ).fetchall()
            ]
            return d

    def search_docket(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        toks = re.findall(r"[A-Za-z0-9_.-]+", (query or "").strip())
        if not toks:
            return []
        fts_expr = " ".join(f'"{t}"*' for t in toks)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.envelope_id, e.portal_code, e.case_number, e.case_style,
                       e.location_description, e.status, e.reject_reason, e.submission_date,
                       e.is_copy_enabled, e.fees_total, e.waiver_selected,
                       bm25(docket_fts) AS rank
                FROM docket_fts f
                JOIN envelopes e ON e.envelope_id = f.envelope_id
                WHERE docket_fts MATCH ?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_expr, max(1, int(limit))),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_drafts(self, *, account_alias: str = "", limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if account_alias:
                rows = conn.execute(
                    "SELECT * FROM drafts WHERE LOWER(account_alias) = LOWER(?) ORDER BY last_synced_at DESC LIMIT ?",
                    (account_alias, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM drafts ORDER BY last_synced_at DESC LIMIT ?", (limit,)).fetchall()
            return [{k: v for k, v in dict(r).items() if k != "raw_json"} for r in rows]

    def list_service_contacts(self, *, query: str = "", limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if query:
                like = f"%{query}%"
                rows = conn.execute(
                    """
                    SELECT * FROM service_contacts
                    WHERE LOWER(formatted_name) LIKE LOWER(?) OR LOWER(email) LIKE LOWER(?) OR LOWER(firm_name) LIKE LOWER(?)
                    ORDER BY formatted_name ASC LIMIT ?
                    """,
                    (like, like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM service_contacts ORDER BY formatted_name ASC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def list_templates(self, *, favorites_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if favorites_only:
                rows = conn.execute("SELECT * FROM templates WHERE is_favorite = 1 ORDER BY name ASC LIMIT ?", (limit,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM templates ORDER BY is_favorite DESC, name ASC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def list_bookmarks(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM bookmarks ORDER BY case_number ASC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def list_payment_accounts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM payment_accounts ORDER BY is_active DESC, name ASC").fetchall()
            return [dict(r) for r in rows]

    def list_cases_summary(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT case_number, case_style, portal_code, location_description, case_judge,
                       COUNT(*) AS envelope_count,
                       SUM(CASE WHEN status IN ('Rejected', 'Returned For Correction', 'Submission Failed') THEN 1 ELSE 0 END) AS urgent_count,
                       MAX(COALESCE(NULLIF(submission_date, ''), created_at)) AS latest_activity
                FROM envelopes
                WHERE case_number != ''
                GROUP BY case_number, portal_code
                ORDER BY latest_activity DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def billing_summary(self, *, case_number: str = "") -> dict[str, Any]:
        with self._connect() as conn:
            where = "WHERE LOWER(case_number) LIKE LOWER(?)" if case_number else ""
            params = [f"%{case_number}%"] if case_number else []
            rows = conn.execute(
                f"SELECT envelope_id, portal_code, case_number, status, fees_total, waiver_selected, submission_date FROM envelopes {where}",
                params,
            ).fetchall()
            total_fees = sum(float(r["fees_total"] or 0.0) for r in rows)
            waiver_count = sum(1 for r in rows if r["waiver_selected"])
            return {
                "envelope_count": len(rows),
                "total_fees_usd": round(total_fees, 2),
                "waiver_envelopes": waiver_count,
                "payment_accounts": self.list_payment_accounts(),
            }

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            def _cnt(sql: str) -> int:
                return int(conn.execute(sql).fetchone()[0])

            return {
                "db_path": str(self.db_path),
                "vault_dir": str(self.vault_dir),
                "envelopes": _cnt("SELECT COUNT(*) FROM envelopes"),
                "filings": _cnt("SELECT COUNT(*) FROM filings"),
                "urgent_envelopes": _cnt("SELECT COUNT(*) FROM envelopes WHERE status IN ('Rejected', 'Returned For Correction', 'Submission Failed')"),
                "accepted_envelopes": _cnt("SELECT COUNT(*) FROM envelopes WHERE status IN ('Accepted', 'Receipted', 'Served', 'Reviewed')"),
                "drafts": _cnt("SELECT COUNT(*) FROM drafts"),
                "documents": _cnt("SELECT COUNT(*) FROM envelope_documents"),
                "converted_documents": _cnt("SELECT COUNT(*) FROM envelope_documents WHERE markdown_path != ''"),
                "indexed_pages": _cnt("SELECT COUNT(*) FROM document_pages"),
                "eserve_events": _cnt("SELECT COUNT(*) FROM eserve_events"),
                "service_contacts": _cnt("SELECT COUNT(*) FROM service_contacts"),
                "templates": _cnt("SELECT COUNT(*) FROM templates"),
                "bookmarks": _cnt("SELECT COUNT(*) FROM bookmarks"),
                "payment_accounts": _cnt("SELECT COUNT(*) FROM payment_accounts"),
            }

    def export_docket(
        self,
        *,
        fmt: str = "markdown",
        case_number: str = "",
        output_dir: Path | None = None,
    ) -> dict[str, Any]:
        out_dir = Path(output_dir or DEFAULT_EXPORTS_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        envelopes = self.list_envelopes(case_number=case_number, limit=500)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        slug = _safe_slug(case_number, "all_cases")
        fmt_l = (fmt or "markdown").strip().lower()

        if fmt_l == "json":
            path = out_dir / f"tyler_docket_{slug}_{stamp}.json"
            path.write_text(json.dumps({"exported_at": _now_iso(), "count": len(envelopes), "envelopes": envelopes}, indent=2), encoding="utf-8")
        elif fmt_l == "csv":
            path = out_dir / f"tyler_docket_{slug}_{stamp}.csv"
            fields = ["envelope_id", "portal_code", "case_number", "case_style", "location_description", "status", "submission_date", "fees_total", "waiver_selected", "reject_reason"]
            with path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                for e in envelopes:
                    writer.writerow(e)
        else:
            path = out_dir / f"tyler_docket_{slug}_{stamp}.md"
            lines = [
                f"# Tyler Tech Litigation Docket Export ({case_number or 'All Cases'})",
                f"_Exported: {_now_iso()} · Envelopes: {len(envelopes)}_",
                "",
                "| Envelope # | Portal | Case # | Court | Status | Submitted | Fees | Clerk / Rejection Notes |",
                "|---|---|---|---|---|---|---:|---|",
            ]
            for e in envelopes:
                fees = f"${float(e['fees_total']):.2f}" if e.get("fees_total") is not None else ("Waiver" if e.get("waiver_selected") else "—")
                rej = (e.get("reject_reason") or "").replace("|", "/").replace("\n", " ")[:180]
                lines.append(
                    f"| {e.get('envelope_id')} | {e.get('portal_code')} | {e.get('case_number')} | "
                    f"{e.get('location_description')} | {e.get('status')} | {e.get('submission_date')} | {fees} | {rej} |"
                )
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {
            "format": fmt_l,
            "path": str(path),
            "envelope_count": len(envelopes),
        }
