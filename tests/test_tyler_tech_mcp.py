"""Comprehensive unit & integration tests for Roshi's Tyler Tech MCP."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from tyler_tech_mcp.auth import AccountStore, parse_cookie_header_string
from tyler_tech_mcp.config import TYLER_PORTALS, resolve_portal
from tyler_tech_mcp.crypto import decrypt_json_secret, encrypt_json_secret, read_encrypted_file, write_encrypted_file
from tyler_tech_mcp.dashboard import DashboardServer
from tyler_tech_mcp.parsers import (
    aggregate_envelope_status,
    parse_case_search_response,
    parse_envelope_details,
    parse_history_response,
    parse_location_extended_config,
    parse_payment_accounts,
    parse_service_contacts,
    parse_templates,
)
from tyler_tech_mcp.policy import PolicyLockedError, PolicyStore, PolicyViolationError, TylerTechPolicy
from tyler_tech_mcp.vault import DocketVault
from tyler_tech_mcp.watcher import WatchRuleStore
from tyler_tech_mcp.wizard import TylerEnvelopeWizard


def test_multi_state_portal_resolution() -> None:
    assert len(TYLER_PORTALS) >= 20
    ca = resolve_portal("ca")
    assert ca.code == "california"
    assert ca.base_url == "https://california.tylertech.cloud/OfsEfsp"
    assert ca.api_base == "https://california.tylertech.cloud/OfsEfsp/api"

    tx = resolve_portal("efiletx")
    assert tx.code == "texas"
    assert tx.origin == "https://efiletx.tylertech.cloud"

    custom = resolve_portal(custom_url="https://customcounty.tylertech.cloud/OfsEfsp/ui/dashboard")
    assert custom.base_url == "https://customcounty.tylertech.cloud/OfsEfsp"
    assert custom.state == "CUSTOM"

    with pytest.raises(ValueError):
        resolve_portal("unknown_state_xyz")


def test_crypto_roundtrip(tmp_path: Path) -> None:
    secret = {"email": "counsel@example.com", "password": "s3cr3t-password!"}
    env = encrypt_json_secret(secret, config_dir=tmp_path)
    assert "s3cr3t-password!" not in json.dumps(env)
    assert decrypt_json_secret(env, config_dir=tmp_path) == secret

    p = tmp_path / "creds.enc"
    scheme = write_encrypted_file(p, secret, config_dir=tmp_path)
    assert scheme in ("win32-dpapi-v1", "hmac-ctr-sha256-v1")
    assert read_encrypted_file(p, config_dir=tmp_path) == secret


def test_account_store_safe_metadata(tmp_path: Path) -> None:
    store = AccountStore(config_dir=tmp_path)
    prof = store.save_credentials("ca-main", "attorney@firm.test", "UltraSecret99!", portal="california")
    assert prof.portal_code == "california"
    assert prof.has_stored_credentials is True
    safe = prof.safe_dict()
    assert "UltraSecret99!" not in json.dumps(safe)
    assert store.load_credentials("ca-main") == ("attorney@firm.test", "UltraSecret99!")

    cookies = parse_cookie_header_string(".AspNet.Cookies=abc123; OwinSess=xyz", domain="california.tylertech.cloud")
    assert len(cookies) == 2
    store.save_session_bundle("ca-main", cookies=cookies, jwt="eyJhbGciOiJIUzI1NiJ9.test")
    assert store.load_jwt("ca-main") == "eyJhbGciOiJIUzI1NiJ9.test"
    assert "eyJhbGciOiJIUzI1NiJ9.test" not in json.dumps(store.get_account("ca-main").safe_dict())


def test_parsers_live_ofsefsp_schemas() -> None:
    hist_raw = {
        "totalRowsInQuery": 2,
        "data": [
            {
                "efmEnvelopeId": "88123456",
                "envelopeKey": "11111111-1111-1111-1111-111111111111",
                "location": "samplecounty:main",
                "locationDescription": "Sample County Superior Court",
                "caseCategory": "210",
                "caseCategoryDescription": "Family Law",
                "caseType": "2101",
                "caseTypeDescription": "Dissolution",
                "caseNumber": "26FL000123",
                "caseStyle": "In Re Marriage of Example",
                "caseJudge": "Hon. Sample Judge",
                "isCopyEnabled": True,
                "submissionDate": "2026-11-15T18:22:00Z",
                "filings": [
                    {
                        "efmFilingId": "99001",
                        "status": "Rejected",
                        "code": "FL-300",
                        "codeDescription": "Request for Order",
                        "type": "EfileAndServe",
                        "description": "RFO Modification",
                        "reviewerComments": "Missing Proof of Electronic Service (POS-050).",
                        "canCancel": False,
                    }
                ],
            }
        ],
    }
    parsed = parse_history_response(hist_raw, portal_code="california")
    assert parsed["total_rows"] == 2
    assert parsed["count"] == 1
    env = parsed["envelopes"][0]
    assert env["envelope_id"] == "88123456"
    assert env["status"] == "Rejected"
    assert env["is_urgent"] is True
    assert env["is_copy_enabled"] is True
    assert "POS-050" in env["reject_reason"]
    assert env["filings"][0]["filing_type"] == "eFile and Serve"

    assert aggregate_envelope_status([{"status": "Accepted"}, {"status": "Returned For Correction"}]) == "Returned For Correction"

    details = parse_envelope_details(
        {
            "envelope": {
                "efmEnvelopeId": "88123456",
                "envelopeKey": "11111111-1111-1111-1111-111111111111",
                "location": "samplecounty:main",
                "caseNumber": "26FL000123",
                "name": "In Re Marriage of Example",
                "feesTotal": 60.0,
                "rejectReason": "Missing POS-050",
            },
            "filings": [
                {
                    "efmFilingId": "99001",
                    "status": "Accepted",
                    "code": "FL-300",
                    "type": "EfileAndServe",
                    "stampedDocuments": [{"documentId": "doc-stamped-1", "fileName": "FL300_Stamped.pdf", "isFileStamped": True}],
                }
            ],
            "serviceRecipients": [
                {"recipientName": "Opposing Counsel", "email": "opp@law.test", "serviceMethod": "eService", "status": "Sent", "isOpened": True}
            ],
        },
        portal_code="california",
    )
    assert details["fees_total"] == 60.0
    assert details["service_recipients"][0]["is_opened"] is True
    assert details["filings"][0]["documents"][0]["is_stamped"] is True

    contacts = parse_service_contacts({"data": [{"serviceContactId": "sc-1", "formattedName": "Jane Doe", "email": "jane@firm.test", "isPublic": True}]})
    assert contacts[0]["email"] == "jane@firm.test"

    payments = parse_payment_accounts([{"identifier": "p-1", "name": "Fee Waiver", "type": "Waiver", "waiverType": "FW-001", "isActive": True}])
    assert payments[0]["is_waiver"] is True

    templates = parse_templates({"data": [{"templateId": "t-1", "name": "Sample Family RFO", "isFavorite": True}]})
    assert templates[0]["is_favorite"] is True

    rules = parse_location_extended_config(
        {"courtIdentifier": "samplecounty:main", "allowRedaction": True, "partialWaiverAvailableWaiverPercentages": [50, 100]},
        {"data": {"maximumAllowedAttachmentSize": 26214400, "maximumAllowedMessageSize": 36700160, "version": "2025.4.1"}},
    )
    assert rules["max_attachment_bytes"] == 26214400
    assert rules["allow_redaction"] is True

    cs = parse_case_search_response({"data": [{"caseNumber": "26FL000123", "caseStyle": "Example"}], "response": {"responseCode": "0"}})
    assert cs["count"] == 1


def test_vault_upsert_fts_and_export(tmp_path: Path) -> None:
    vault = DocketVault(vault_dir=tmp_path / "vault")
    diff1 = vault.upsert_envelope(
        {
            "envelope_id": "88123456",
            "portal_code": "california",
            "case_number": "26FL000123",
            "case_style": "In Re Marriage of Example",
            "location": "samplecounty:main",
            "location_description": "Sample County Superior Court",
            "status": "Submitted",
            "fees_total": 60.0,
            "filings": [{"efm_filing_id": "f1", "filing_code": "FL-300", "description": "Request for Order", "status": "Submitted"}],
            "service_recipients": [{"recipient_email": "opp@law.test", "service_method": "eService", "filing_code": "FL-300", "status": "Sent", "is_opened": False}],
        },
        account_alias="ca-main",
    )
    assert diff1["is_new"] is True

    diff2 = vault.upsert_envelope(
        {
            "envelope_id": "88123456",
            "portal_code": "california",
            "case_number": "26FL000123",
            "status": "Rejected",
            "reject_reason": "Please attach POS-050 proof of electronic service.",
            "is_copy_enabled": True,
            "service_recipients": [{"recipient_email": "opp@law.test", "service_method": "eService", "filing_code": "FL-300", "status": "Opened", "is_opened": True}],
        },
        account_alias="ca-main",
    )
    assert diff2["status_changed"] is True
    assert diff2["previous_status"] == "Submitted"
    assert diff2["new_status"] == "Rejected"
    assert len(diff2["new_eserve_opens"]) == 1

    hits = vault.search_docket("POS-050")
    assert len(hits) == 1
    assert hits[0]["envelope_id"] == "88123456"

    full = vault.get_envelope("88123456")
    assert full is not None
    assert len(full["status_history"]) == 2

    exp = vault.export_docket(fmt="markdown", output_dir=tmp_path / "exports")
    assert Path(exp["path"]).is_file()
    assert "88123456" in Path(exp["path"]).read_text(encoding="utf-8")


def test_policy_lock_and_wizard_dry_run(tmp_path: Path) -> None:
    store = AccountStore(config_dir=tmp_path / "cfg")
    store.get_or_create_account("ca-main", portal="california")
    pstore = PolicyStore(tmp_path / "cfg")
    pol = TylerTechPolicy(locked=True, draft_only_mode=True, max_envelope_fee_usd=100.0, ignored_case_numbers=["SEALED-001"])
    pstore.save(pol, from_cli=True)

    # MCP cannot modify a CLI-locked policy
    with pytest.raises(PolicyLockedError):
        pstore.save(TylerTechPolicy(locked=False), from_cli=False)

    pdf = tmp_path / "motion.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%Sample court motion\n")

    wiz = TylerEnvelopeWizard(store=store, policy_store=pstore, vault_dir=tmp_path / "vault")
    res = wiz.create_filing_envelope(
        account="ca-main",
        court_location="samplecounty:main",
        case_number="26FL000123",
        filing_code="FL-300",
        lead_document_path=str(pdf),
        mode="dry_run",
        dry_run=True,
    )
    assert res["status"] == "dry_run_valid"
    assert res["documents"][0]["is_pdf"] is True

    # Blocked by sealed case policy
    with pytest.raises(PolicyViolationError):
        wiz.create_filing_envelope(
            account="ca-main",
            court_location="samplecounty:main",
            case_number="SEALED-001",
            lead_document_path=str(pdf),
        )

    # Blocked by draft_only_mode on submit
    with pytest.raises(PolicyViolationError):
        wiz.create_filing_envelope(
            account="ca-main",
            court_location="samplecounty:main",
            case_number="26FL000123",
            lead_document_path=str(pdf),
            mode="submit",
            dry_run=False,
            confirm_submit=True,
        )


def test_watch_rules_and_dashboard_http(tmp_path: Path) -> None:
    rules = WatchRuleStore(tmp_path / "cfg")
    r = rules.add_rule(name="Sample Rejections", portal_filter="california", case_number_filter="26FL")
    assert len(rules.list_rules()) == 1
    assert r.matches_envelope({"portal_code": "california", "case_number": "26FL000123"}, "ca-main") is True

    store = AccountStore(config_dir=tmp_path / "cfg")
    vault = DocketVault(vault_dir=tmp_path / "vault")
    srv = DashboardServer(host="127.0.0.1", port=0, store=store, vault=vault)
    # Use ephemeral port by binding then inspecting server_address
    srv.start(background=True)
    try:
        actual_port = srv._httpd.server_address[1]  # type: ignore[union-attr]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{actual_port}/api/v1/health", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "ok"
            assert data["service"] == "roshi-tyler-tech-mcp"
        with opener.open(f"http://127.0.0.1:{actual_port}/manifest.webmanifest", timeout=2) as resp:
            man = json.loads(resp.read().decode("utf-8"))
            assert "Tyler Tech" in man["name"]
    finally:
        srv.stop()


def test_server_module_and_cli_smoke(capsys: pytest.CaptureFixture[str]) -> None:
    from tyler_tech_mcp import cli, server

    assert server.mcp is not None
    assert callable(server.tyler_tech_doctor)
    assert callable(server.create_filing_envelope)
    assert callable(server.copy_rejected_envelope)
    assert callable(server.decisions_search_documents)

    rc = cli.main(["portals"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["count"] >= 20


def test_tyler_filing_nuances_labeling_and_waivers(tmp_path: Path) -> None:
    from tyler_tech_mcp.wizard import normalize_tyler_email_list

    assert normalize_tyler_email_list("a@firm.com, b@firm.com; c@firm.com") == "a@firm.com,b@firm.com,c@firm.com"

    store = AccountStore(config_dir=tmp_path / "cfg")
    store.get_or_create_account("ca-main", portal="california")
    pstore = PolicyStore(tmp_path / "cfg")
    wiz = TylerEnvelopeWizard(store=store, policy_store=pstore, vault_dir=tmp_path / "vault")

    motion = tmp_path / "FL300_Motion.pdf"
    fw001 = tmp_path / "FW-001_Fee_Waiver.pdf"
    fw003 = tmp_path / "FW-003_Order.pdf"
    for p in (motion, fw001, fw003):
        p.write_bytes(b"%PDF-1.7\n%Sample\n")

    # 1. ERROR 502 guard: Waiver + Mail Service MUST be blocked immediately
    with pytest.raises(ValueError, match="ERROR 502"):
        wiz.create_filing_envelope(
            account="ca-main",
            court_location="samplecounty:main",
            case_number="26FL000123",
            lead_document_path=str(motion),
            use_fee_waiver=True,
            mail_service=True,
        )

    # 2. Multi-filing envelope with concurrent FW-001 (Confidential) + FW-003 + Motion + existing waiver comment
    res = wiz.create_filing_envelope(
        account="ca-main",
        court_location="samplecounty:main",
        case_number="26FL000123",
        filings=[
            {
                "filing_code": "FL-300",
                "filing_description": "Request for Order",
                "lead_document_path": str(motion),
                "lead_document_description": "Request for Order (FL-300)",
                "lead_document_security": "Public",
            },
            {
                "filing_code": "FW-001",
                "filing_description": "Request to Waive Court Fees",
                "lead_document_path": str(fw001),
                "lead_document_description": "FW-001 Request to Waive Court Fees",
                "lead_document_security": "Confidential",
            },
            {
                "filing_code": "FW-003",
                "filing_description": "Order on Court Fee Waiver",
                "lead_document_path": str(fw003),
                "lead_document_description": "FW-003 Proposed Order",
                "lead_document_security": "Public",
            },
        ],
        courtesy_copy_email="a@firm.com, b@firm.com",
        payment_account_name="Fee Waiver",
        party_responsible_for_fees="Petitioner",
        fee_mode="waiver_concurrent",
        mode="dry_run",
        dry_run=True,
    )
    assert res["status"] == "dry_run_valid"
    assert res["filing_count"] == 3
    assert res["use_fee_waiver"] is True
    assert "FW-001" in res["comments_to_court"]
    assert res["filings"][0]["courtesy_copy_email"] == "a@firm.com,b@firm.com"

    # 3. Bundling FW-001 as an attachment instead of separate filing triggers explicit preflight warning
    res_warn = wiz.create_filing_envelope(
        account="ca-main",
        court_location="samplecounty:main",
        case_number="26FL000123",
        lead_document_path=str(motion),
        attachment_paths=[str(fw001)],
        fee_mode="waiver_existing",
        mode="dry_run",
        dry_run=True,
    )
    assert any("SEPARATE Filing" in w for w in res_warn["warnings"])
    assert "FW-003 on file" in res_warn["comments_to_court"]

    # 4. Waiver payment account creator dry-run
    wa = wiz.create_waiver_payment_account(account="ca-main", account_name="My Fee Waiver", dry_run=True)
    assert wa["status"] == "dry_run_valid"
    assert wa["payment_account_type"] == "Waiver"


def test_parse_filing_codes_and_config_catalogs() -> None:
    from tyler_tech_mcp.parsers import parse_config_items, parse_filing_codes

    raw_codes = [
        {"code": "FL-300", "name": "Request for Order", "fee": 60.0},
        {"code": "POS-050", "name": "Proof of Electronic Service (No Fee)", "fee": 0.0},
        {"code": "FW-001", "name": "Request to Waive Court Fees", "fee": 0.0, "isConfidential": True},
        {"code": "DECL", "name": "Declaration - No Fee", "fee": None},
    ]
    all_codes = parse_filing_codes(raw_codes)
    assert len(all_codes) == 4
    assert all_codes[0]["is_no_fee"] is False
    assert all_codes[1]["is_no_fee"] is True
    assert all_codes[2]["is_waiver_form"] is True
    assert all_codes[2]["is_confidential_default"] is True
    assert all_codes[3]["is_no_fee"] is True

    no_fee_only = parse_filing_codes(raw_codes, no_fee_only=True)
    assert [c["code"] for c in no_fee_only] == ["POS-050", "FW-001", "DECL"]

    filtered = parse_filing_codes(raw_codes, search="waive")
    assert [c["code"] for c in filtered] == ["FW-001"]

    opt_svcs = parse_config_items([{"code": "CERT", "name": "Certified Copy", "fee": 40.0, "hasMultiplier": True}])
    assert opt_svcs[0]["fee_usd"] == 40.0
    assert opt_svcs[0]["has_multiplier"] is True


def test_live_browser_autospawn_and_loopback_guards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tyler_tech_mcp import live_browser

    # 1. Browser discovery never exposes ws_url and maps accurate inspect URLs
    info = live_browser.discover_system_browsers(config_dir=tmp_path)
    raw = json.dumps(info)
    assert "ws_url" not in raw
    assert "ws_path" not in raw
    assert live_browser.get_remote_debugging_url("chrome") == "chrome://inspect/#remote-debugging"
    assert live_browser.get_remote_debugging_url("msedge") == "edge://inspect/#remote-debugging"

    # 2. Auto-spawn Chrome onto target URL when no browser is running (NEVER throws 'no Chrome open')
    spawned_calls: list[tuple[str, str]] = []
    detect_calls = {"n": 0}

    def _fake_detect(bid: str = "chrome") -> dict[str, object] | None:
        detect_calls["n"] += 1
        if detect_calls["n"] >= 2:
            return {"browser_id": bid, "port": 9222, "ws_path": "/devtools/browser/test", "ws_url": "ws://127.0.0.1:9222/devtools/browser/test"}
        return None

    def _fake_open(url: str, *, browser_id: str = "chrome") -> dict[str, object]:
        spawned_calls.append((browser_id, url))
        return {"launched": True, "browser_id": browser_id, "url": url}

    monkeypatch.setattr(live_browser, "detect_live_browser_cdp", _fake_detect)
    monkeypatch.setattr(live_browser, "is_browser_running", lambda bid="chrome": False)
    monkeypatch.setattr(live_browser, "open_url_in_user_browser", _fake_open)

    prep = live_browser.ensure_browser_ready_for_cdp(
        browser_id="chrome",
        target_url="https://california.tylertech.cloud/OfsEfsp/ui/dashboard",
        wait_seconds=2.0,
    )
    assert prep["browser_spawned"] is True
    assert prep["live_cdp"] is not None
    assert spawned_calls == [("chrome", "https://california.tylertech.cloud/OfsEfsp/ui/dashboard")]

    # 3. Dashboard loopback-only 403 enforcement on auth & bridge POST routes
    store = AccountStore(config_dir=tmp_path / "cfg")
    vault = DocketVault(vault_dir=tmp_path / "vault")
    srv = DashboardServer(host="127.0.0.1", port=0, store=store, vault=vault)
    srv.start(background=True)
    try:
        actual_port = srv._httpd.server_address[1]  # type: ignore[union-attr]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{actual_port}/api/v1/auth/browsers", timeout=2) as resp:
            bdata = json.loads(resp.read().decode("utf-8"))
            assert "ws_url" not in json.dumps(bdata)
        for endpoint in ("/api/v1/auth/browser", "/api/v1/auth/open-remote-debugging", "/api/v1/auth/focus-browser", "/api/v1/bridge/execute"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{actual_port}{endpoint}",
                data=b"{}",
                headers={"Content-Type": "application/json", "X-Forwarded-For": "192.168.1.99"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                opener.open(req, timeout=2)
            assert excinfo.value.code == 403
    finally:
        srv.stop()


def test_integer_filing_status_enums_and_async_connect_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import time
    from tyler_tech_mcp.parsers import normalize_status

    # Verify Tyler OfsEfsp live integer status enum mapping (including falsy 0 = Draft)
    assert normalize_status(0) == "Draft"
    assert normalize_status(1) == "Submitted"
    assert normalize_status(2) == "Accepted"
    assert normalize_status(3) == "Rejected"
    assert normalize_status(4) == "Submission Failed"
    assert normalize_status(12) == "Served"
    assert normalize_status(13) == "Under Review"
    assert normalize_status(22) == "Returned For Correction"

    raw_int_hist = {
        "totalRowsInQuery": 2,
        "data": [
            {"efmEnvelopeId": "1001", "filings": [{"efmFilingId": "f1", "status": 2, "type": "EFileAndServe"}]},
            {"efmEnvelopeId": "1002", "filings": [{"efmFilingId": "f2", "status": 3, "type": "EFile"}]},
        ],
    }
    parsed = parse_history_response(raw_int_hist, portal_code="california")
    assert [e["status"] for e in parsed["envelopes"]] == ["Accepted", "Rejected"]
    assert parsed["envelopes"][1]["is_urgent"] is True

    draft_empty = parse_history_response({"totalRowsInQuery": 1, "data": [{"efmEnvelopeId": "d1", "filings": []}]}, default_status="Draft")
    assert draft_empty["envelopes"][0]["status"] == "Draft"

    # Verify async connect job + live connect_state inside /api/v1/summary & /api/v1/accounts/connect/status
    store = AccountStore(config_dir=tmp_path / "cfg")
    vault = DocketVault(vault_dir=tmp_path / "vault")

    def _fake_login(alias: str, **kwargs: object) -> dict[str, object]:
        time.sleep(0.15)
        return {"authenticated": True, "alias": alias, "account": {"alias": alias, "email": "user@example.com"}}

    monkeypatch.setattr(store, "login_via_browser", _fake_login)
    srv = DashboardServer(host="127.0.0.1", port=0, store=store, vault=vault)
    srv.start(background=True)
    try:
        actual_port = srv._httpd.server_address[1]  # type: ignore[union-attr]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            f"http://127.0.0.1:{actual_port}/api/v1/accounts/connect",
            data=json.dumps({"account": "default", "portal": "california", "async": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=2) as resp:
            start_data = json.loads(resp.read().decode("utf-8"))
            assert start_data["running"] is True
            assert start_data["alias"] == "default"

        with opener.open(f"http://127.0.0.1:{actual_port}/api/v1/summary", timeout=2) as resp:
            summary = json.loads(resp.read().decode("utf-8"))
            assert "connect_state" in summary
            assert summary["connect_state"]["alias"] == "default"

        for _ in range(20):
            with opener.open(f"http://127.0.0.1:{actual_port}/api/v1/accounts/connect/status", timeout=2) as resp:
                st = json.loads(resp.read().decode("utf-8"))
                if not st["running"]:
                    assert st["status"] == "done"
                    assert st["result"]["authenticated"] is True
                    break
            time.sleep(0.05)
        else:
            pytest.fail("Async connect job did not finish in time")

        with opener.open(f"http://127.0.0.1:{actual_port}/api/v1/sync/status", timeout=2) as resp:
            sync_st = json.loads(resp.read().decode("utf-8"))
            assert sync_st["running"] is False
            assert "envelopes_synced" in sync_st
    finally:
        srv.stop()

    # Verify live Tyler transmittedHash / originalHash document extraction + top-level feesTotal
    live_det = parse_envelope_details(
        {
            "feesTotal": 3.5,
            "isFullyWaived": False,
            "envelope": {
                "efmEnvelopeId": "22130359",
                "envelopeKey": "00000000-0000-0000-0000-000000000000",
                "filings": [
                    {
                        "filingId": 101,
                        "filingStatus": 2,
                        "code": "FL-300",
                        "type": "EFileAndServe",
                        "reviewComments": "Accepted as filed",
                        "documents": [
                            {
                                "documentId": 5001,
                                "originalFileName": "Motion.pdf",
                                "description": "Request for Order",
                                "transmittedHash": "hash-stamped-abc",
                                "originalHash": "hash-orig-xyz",
                            }
                        ],
                    }
                ],
            },
        },
        portal_code="california",
    )
    assert live_det["status"] == "Accepted"
    assert live_det["fees_total"] == 3.5
    docs = live_det["filings"][0]["documents"]
    assert len(docs) == 2
    assert docs[0]["is_stamped"] is True and docs[0]["download_payload"] == "hash-stamped-abc"
    assert docs[1]["is_stamped"] is False and docs[1]["download_payload"] == "hash-orig-xyz"


def test_tyler_twin_bridge_silent_hydration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    import tyler_tech_mcp.twin_bridge_client as tb_mod

    store = AccountStore(config_dir=tmp_path / "cfg")
    monkeypatch.setattr(
        tb_mod,
        "ensure_twin_bridge_session",
        lambda url, **kw: {"session_id": "sess-tyler", "browser_id": "chrome", "profile_directory": "Default"},
    )

    class _FakeBridgeClient:
        def __init__(self, **kw: object) -> None:
            self.kw = kw

        def get_cookies(self, **kw: object) -> list[dict[str, object]]:
            return [{"name": ".AspNet.Cookies", "value": "owin-tok", "domain": ".tylertech.cloud", "path": "/", "secure": True}]

    class _FakeResp:
        def __init__(self, payload: dict[str, object]) -> None:
            self.status_code = 200
            self._payload = payload

        def json(self) -> dict[str, object]:
            return self._payload

    class _FakeHttpxClient:
        def __init__(self, **kw: object) -> None:
            pass

        def __enter__(self) -> "_FakeHttpxClient":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResp:
            if url.endswith("/auth/claims"):
                return _FakeResp({"jwt": "jwt-123", "efspSession": "sess-abc"})
            if url.endswith("/user/current"):
                return _FakeResp({"data": {"userID": "u-1", "email": "jane.doe@example.com", "firstName": "Jane", "lastName": "Doe"}})
            if url.endswith("/firmdetails/get"):
                return _FakeResp({"data": {"firmID": "f-1", "firmName": "Example Legal"}})
            return _FakeResp({})

    monkeypatch.setattr(tb_mod, "TwinBridgeClient", _FakeBridgeClient)
    monkeypatch.setattr(httpx, "Client", _FakeHttpxClient)

    res = store.login_via_browser(alias="jane", portal="california", headless=True, use_stored_credentials=False)
    assert res["authenticated"] is True
    assert res["browser_mode"] == "twin_bridge_silent"
    assert res["account"]["email"] == "jane.doe@example.com"
    assert res["cookie_count"] >= 1
