---
name: roshi-tyler-tech-mcp
description: >-
  Manage multi-state Tyler Technologies Odyssey File & Serve (OfsEfsp) court eFiling, eService,
  Mail Service, Copy Envelope refiling, Case Search, Service Contacts, Filing Templates,
  Bookmarks, Payment & Fee Waiver Accounts, real-time court clerk status monitoring,
  encrypted credential storage, local court PDF-to-Markdown OCR, calibrated Decisions search,
  and a SHA-256 conformed-copy SQLite FTS5 vault. Use when the user asks to connect a Tyler Tech
  portal (eFileCA, eFileTX, eFileIL, eFileGA, etc.), monitor court envelopes or rejections,
  download file-stamped copies, search court cases or litigation dockets, or prepare/draft/submit
  court filing or eService envelopes.
---

# Roshi's Tyler Tech MCP

## Core Workflow

1. **Authenticate safely (multi-state portals)**:
   - Check status with `tyler_tech_doctor`, `list_portals`, or `list_accounts`.
   - Choose a state portal preset (`california`, `texas`, `illinois`, `georgia`, `indiana`, `nevada`, `washington`, `north_carolina`, `maryland`, `minnesota`, `maine`, `massachusetts`, `michigan`, `missouri`, `dc`, `north_dakota`, `south_dakota`, `vermont`, `pennsylvania`, `alaska`, `idaho`, or a custom `https://<host>/OfsEfsp` URL).
   - For interactive WS-Federation / Okta / reCAPTCHA sign-in (recommended): call `connect_account(account=..., portal="california", mode="browser")` or `open_account_setup(...)`.
   - For optional encrypted credential storage: use `store_credentials(...)` (Windows DPAPI on Windows, 0600 encrypted vault on POSIX). Never bypass CAPTCHAs.
2. **Monitor dockets, clerk rejections & download file-stamped copies**:
   - Call `sync_docket(download_conformed_docs=True)` to sync envelopes, individual filings, clerk reviewer comments (`rejectReason`), eService recipient delivery statuses, drafts, templates, bookmarks, service contacts, and payment/waiver accounts, archiving both **File-Stamped** conformed copies and **Original** documents with SHA-256 verification under `~/RoshiTylerTech/cases/<case_number>/envelopes/<envelope_id>/`.
   - Use `list_envelopes(status="Rejected")` or `get_envelope_details(envelope_id)` to read the exact **Reviewer Comments** and check `is_copy_enabled`.
   - Configure `manage_watch_rules(action="add", ...)` to publish urgent rejections (`Rejected`, `Returned For Correction`, `Submission Failed`) and `Accepted`/`Receipted`/`Served` arrivals to **Roshi's Agent Board** (`https://roshi.board.local/`) and **Roshi's Speech MCP** (`https://roshi.speech.local/`).
3. **Inspect courts, cases, contacts, templates & fee waivers**:
   - Query live locations, extended court configs (attachment limits, redaction rules, fee waiver rules, eService consent), case categories, case types, and filing/service codes via `lookup_court_filing_rules(...)`.
   - Search live court cases via `search_court_cases(...)`, inspect master service contacts via `list_service_contacts(...)`, inspect reusable templates via `list_templates(...)`, and check masked payment/fee-waiver accounts via `list_payment_accounts(...)`.
4. **Prepare & stage filing/eService envelopes safely**:
   - Always start with `mode="dry_run"` (validates local PDFs, SHA-256, Tyler's 25 MB attachment / 35 MB envelope size limits, and policy caps) or `mode="save_draft", dry_run=False` (stages the envelope via Tyler's 6-step wizard and clicks **Save Draft And Exit** — zero fees charged, zero court submission).
   - Use `copy_rejected_envelope(...)` for Tyler's native **Copy Envelope** refiling workflow.
   - Only pass `mode="submit", dry_run=False, confirm_submit=True` after explicit user confirmation of the exact portal, court, case, documents, service recipients, payment/waiver account, and fees.
5. **Local PDF-to-Markdown OCR & Calibrated Decisions Search**:
   - Use `download_and_convert_docket(...)`, `convert_court_pdf(...)`, and `verify_markdown_vault(...)` (with `resource_profile="balanced"` default, OS CPU affinity, RAM headroom guardrails, and local GPU OCR via Model Manager when available).
   - Run calibrated local searches across every court filing page via `decisions_search_documents(...)`.
6. **Local Court-Clerk Dashboard PWA & Opt-In Intranet (LAN) Hosting**:
   - Launch `open_dashboard()` or `manage_dashboard(action="start")` to open `https://roshi.tyler.local/`.
   - Defaults strictly to `local_only`. Use `manage_hosting(action="status"|"enable_intranet"|"disable_intranet"|"rotate_token")` (or the dashboard Hosting card / `roshi-tyler-tech-cli hosting ...`) to toggle opt-in LAN access with mandatory Bearer token auth and `https://roshi.servers.local/` sync.
