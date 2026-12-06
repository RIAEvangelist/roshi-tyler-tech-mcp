"""Envelope status watcher, file-stamped conformed-copy auto-downloader, and Roshi ecosystem alerting.

Polls Tyler Tech OfsEfsp via `TylerTechClient`, diffs envelope & eService state against `DocketVault`,
coalesces duplicate alerts per envelope, and triggers configured actions:
  - `auto_download_conformed`: downloads File-Stamped conformed copies (+ optional Originals) with SHA-256
  - `notify_agent_board`: publishes structured court clerk alerts to `roshi-agent-board-mcp`
  - `notify_speech`: sends concise spoken alerts to `roshi-speech-mcp`
  - `webhook_url`: POSTs JSON event payload to a user-configured URL
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .auth import AccountStore
from .client import TylerTechClient
from .config import DEFAULT_CONFIG_DIR, URGENT_STATUSES, ensure_private_dir, tighten_file_permissions
from .policy import PolicyStore
from .roshi_ecosystem import get_local_opener, notify_speech_daemon, publish_agent_board_event
from .vault import DocketVault


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


@dataclass
class WatchRule:
    rule_id: str
    name: str
    enabled: bool = True
    account: str = ""
    portal_filter: str = ""
    case_number_filter: str = ""
    location_filter: str = ""
    trigger_statuses: list[str] = field(
        default_factory=lambda: [
            "Accepted",
            "Receipted",
            "Served",
            "Reviewed",
            "Rejected",
            "Returned For Correction",
            "Submission Failed",
        ]
    )
    watch_eserve_opens: bool = True
    auto_download_conformed: bool = True
    auto_download_originals: bool = False
    notify_agent_board: bool = True
    notify_speech: bool = False
    webhook_url: str = ""
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "enabled": self.enabled,
            "account": self.account,
            "portal_filter": self.portal_filter,
            "case_number_filter": self.case_number_filter,
            "location_filter": self.location_filter,
            "trigger_statuses": list(self.trigger_statuses),
            "watch_eserve_opens": self.watch_eserve_opens,
            "auto_download_conformed": self.auto_download_conformed,
            "auto_download_originals": self.auto_download_originals,
            "notify_agent_board": self.notify_agent_board,
            "notify_speech": self.notify_speech,
            "webhook_url": self.webhook_url,
            "created_at": self.created_at,
        }

    def matches_envelope(self, env: dict[str, Any], account_alias: str) -> bool:
        if not self.enabled:
            return False
        if self.account and self.account.lower() != account_alias.lower():
            return False
        if self.portal_filter and self.portal_filter.lower() != (env.get("portal_code") or "").lower():
            return False
        if self.case_number_filter and self.case_number_filter.lower() not in (env.get("case_number") or "").lower():
            return False
        if self.location_filter and self.location_filter.lower() not in (env.get("location_description") or env.get("location") or "").lower():
            return False
        return True


class WatchRuleStore:
    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
        self.path = self.config_dir / "watch_rules.json"

    def list_rules(self) -> list[WatchRule]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return [WatchRule(**item) for item in raw.get("rules", [])]
        except Exception:
            return []

    def _save_rules(self, rules: list[WatchRule]) -> None:
        ensure_private_dir(self.config_dir)
        self.path.write_text(
            json.dumps({"rules": [r.to_dict() for r in rules]}, indent=2) + "\n",
            encoding="utf-8",
        )
        tighten_file_permissions(self.path)

    def add_rule(self, **kwargs: Any) -> WatchRule:
        rules = self.list_rules()
        rid = kwargs.pop("rule_id", None) or f"wr_{secrets.token_hex(4)}"
        rule = WatchRule(rule_id=rid, **kwargs)
        rules.append(rule)
        self._save_rules(rules)
        return rule

    def remove_rule(self, rule_id: str) -> bool:
        rules = self.list_rules()
        kept = [r for r in rules if r.rule_id != rule_id]
        if len(kept) == len(rules):
            return False
        self._save_rules(kept)
        return True

    def set_enabled(self, rule_id: str, enabled: bool) -> WatchRule | None:
        rules = self.list_rules()
        found = None
        for r in rules:
            if r.rule_id == rule_id:
                r.enabled = bool(enabled)
                found = r
                break
        if found is not None:
            self._save_rules(rules)
        return found


def _post_webhook(url: str, payload: dict[str, Any]) -> bool:
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "RoshiTylerTechMCP/0.1"},
            method="POST",
        )
        with get_local_opener().open(req, timeout=4.0) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def sync_and_evaluate_watches(
    *,
    store: AccountStore,
    vault: DocketVault,
    policy_store: PolicyStore,
    rule_store: WatchRuleStore,
    account: str = "",
    page_size: int = 50,
    max_pages: int = 3,
    fetch_details: bool = True,
    download_conformed_docs: bool = True,
    download_originals: bool = False,
    sync_extras: bool = True,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Incremental docket sync + SHA-256 conformed-copy archival + watch rule alerting."""
    alias = account or store.get_default_alias()
    prof = store.get_account(alias)
    policy = policy_store.load()
    policy.assert_allowed(account=prof.alias, portal=prof.portal_code)
    rules = rule_store.list_rules()

    synced_count = 0
    total_envelopes_hint = 0
    details_fetched = 0
    docs_downloaded = 0
    docs_skipped_existing = 0
    events: list[dict[str, Any]] = []
    alerts_sent: list[dict[str, Any]] = []
    extras_summary: dict[str, int] = {}

    def _emit(phase: str, stage: str) -> None:
        if callable(progress_cb):
            try:
                progress_cb(
                    {
                        "phase": phase,
                        "stage": stage,
                        "account": prof.alias,
                        "portal": prof.portal_code,
                        "envelopes_total": total_envelopes_hint,
                        "envelopes_synced": synced_count,
                        "details_fetched": details_fetched,
                        "documents_downloaded": docs_downloaded,
                        "documents_cached": docs_skipped_existing,
                        "extras_synced": dict(extras_summary),
                    }
                )
            except Exception:
                pass

    _emit("history", f"Connecting to {prof.portal_name or prof.portal_code} & fetching filing history...")

    with TylerTechClient(store=store, alias=prof.alias) as client:
        for page_num in range(1, max(1, int(max_pages)) + 1):
            _emit("history", f"Fetching case & filing history (page {page_num} of up to {max_pages})...")
            hist = client.get_filing_history(page=page_num, page_size=page_size)
            envelopes = hist.get("envelopes") or []
            if hist.get("total_rows") and not total_envelopes_hint:
                total_envelopes_hint = min(int(hist["total_rows"]), max_pages * page_size)
            if not envelopes:
                break

            for env in envelopes:
                eid = str(env.get("envelope_id") or "")
                cn = str(env.get("case_number") or "")
                if policy.is_ignored(account=prof.alias, portal=prof.portal_code, case_number=cn, envelope_id=eid):
                    continue

                full_env = env
                if fetch_details and eid:
                    _emit(
                        "details",
                        f"Syncing envelope {synced_count + 1}/{total_envelopes_hint or '?'} (#{eid}) — fetching clerk comments, fees & document list...",
                    )
                    try:
                        det = client.get_envelope_details(eid, envelope_key=str(env.get("envelope_key") or ""))
                        # Preserve history card metadata where details omits descriptions
                        for k in ("location_description", "case_category_description", "case_type_description", "submission_date", "is_copy_enabled"):
                            if not det.get(k) and env.get(k):
                                det[k] = env[k]
                        # Preserve history status if details had no filings
                        if not det.get("filings") and env.get("filings"):
                            det["filings"] = env["filings"]
                            det["status"] = env["status"]
                        full_env = det
                        details_fetched += 1
                    except Exception:
                        full_env = env

                diff = vault.upsert_envelope(full_env, account_alias=prof.alias)
                synced_count += 1

                # Download file-stamped conformed copies (& optional originals), skipping already vaulted docs
                if download_conformed_docs or download_originals:
                    existing_env = vault.get_envelope(eid) or {}
                    existing_doc_ids = {str(d.get("doc_id") or "") for d in (existing_env.get("documents") or []) if d.get("local_path")}
                    for f in full_env.get("filings") or []:
                        for doc in f.get("documents") or []:
                            is_stamped = bool(doc.get("is_stamped"))
                            if is_stamped and not download_conformed_docs:
                                continue
                            if not is_stamped and not download_originals:
                                continue
                            did = str(doc.get("doc_id") or doc.get("filename") or "")
                            if did and did in existing_doc_ids:
                                docs_skipped_existing += 1
                                continue
                            cat = "file_stamped" if is_stamped else "original"
                            dest = vault.envelope_storage_dir(cn, eid, subdir=cat)
                            _emit(
                                "documents",
                                f"Downloading file-stamped court PDF for envelope #{eid} ({docs_downloaded + 1} downloaded, {synced_count}/{total_envelopes_hint or '?'} envelopes)...",
                            )
                            try:
                                dl = client.download_document(
                                    doc.get("download_payload") or {"documentId": doc.get("doc_id")},
                                    dest,
                                    fallback_filename=doc.get("filename") or f"{eid}_{cat}.pdf",
                                )
                                vault.record_document(
                                    envelope_id=eid,
                                    doc_id=did or dl["filename"],
                                    category=cat,
                                    title=str(doc.get("title") or f.get("description") or ""),
                                    filename=dl["filename"],
                                    doc_status=str(f.get("status") or full_env.get("status") or ""),
                                    local_path=dl["local_path"],
                                    sha256=dl["sha256"],
                                    size_bytes=dl["size_bytes"],
                                    content_type=dl["content_type"],
                                    downloaded_at=dl["downloaded_at"],
                                )
                                docs_downloaded += 1
                                existing_doc_ids.add(did or dl["filename"])
                            except Exception:
                                pass

                # Evaluate watch rules on meaningful transitions
                st = str(full_env.get("status") or "")
                changed = diff["is_new"] or diff["status_changed"] or diff["clerk_message_changed"]
                if changed or diff["new_eserve_opens"]:
                    ev = {
                        "envelope_id": eid,
                        "portal": prof.portal_code,
                        "case_number": cn,
                        "status": st,
                        "previous_status": diff["previous_status"],
                        "reject_reason": policy.redact_text(str(full_env.get("reject_reason") or "")),
                        "is_urgent": st in URGENT_STATUSES,
                        "is_copy_enabled": bool(full_env.get("is_copy_enabled")),
                        "new_eserve_opens": len(diff["new_eserve_opens"]),
                    }
                    events.append(ev)

                    notified_board = False
                    notified_speech = False
                    for rule in rules:
                        if not rule.matches_envelope(full_env, prof.alias):
                            continue
                        status_match = changed and (not rule.trigger_statuses or st in rule.trigger_statuses)
                        eserve_match = bool(rule.watch_eserve_opens and diff["new_eserve_opens"])
                        if not (status_match or eserve_match):
                            continue

                        prio = "urgent" if st in URGENT_STATUSES else "normal"
                        subj = f"[Tyler Tech {prof.portal_code.upper()}] Envelope #{eid} ({cn or 'New Case'}): {st}"
                        body = f"Case {cn} at {full_env.get('location_description') or full_env.get('location')} transitioned to {st}."
                        if ev["reject_reason"]:
                            body += f" Clerk Reviewer Comment: {ev['reject_reason']}"
                        if ev["is_copy_enabled"]:
                            body += " (Copy Envelope refiling available.)"

                        if rule.notify_agent_board and not notified_board:
                            res_ab = publish_agent_board_event(subject=subj, body=body, priority=prio)
                            alerts_sent.append({"channel": "agent_board", "envelope_id": eid, "result": res_ab})
                            notified_board = True
                        if rule.notify_speech and not notified_speech:
                            res_sp = notify_speech_daemon(body[:220], priority=prio)
                            alerts_sent.append({"channel": "speech", "envelope_id": eid, "result": res_sp})
                            notified_speech = True
                        if rule.webhook_url:
                            ok_wh = _post_webhook(rule.webhook_url, ev)
                            alerts_sent.append({"channel": "webhook", "envelope_id": eid, "ok": ok_wh})

            if len(envelopes) < page_size:
                break

        # Sync Tyler-native extras (Drafts, Service Contacts, Templates, Bookmarks, Payment/Waiver Accounts)
        if sync_extras:
            _emit("extras", "Syncing drafts, payment/waiver accounts, templates & service contacts...")
            for key, fn, upserter in (
                ("drafts", lambda: client.get_drafts(page=1, page_size=50).get("envelopes", []), vault.upsert_drafts),
                ("service_contacts", lambda: client.get_service_contacts(), vault.upsert_service_contacts),
                ("templates", lambda: client.get_templates(), vault.upsert_templates),
                ("bookmarks", lambda: client.get_bookmarks(), vault.upsert_bookmarks),
                ("payment_accounts", lambda: client.get_payment_accounts().get("accounts", []), vault.upsert_payment_accounts),
            ):
                try:
                    items = fn()
                    extras_summary[key] = upserter(items, account_alias=prof.alias, portal_code=prof.portal_code)
                except Exception:
                    extras_summary[key] = 0

    _emit(
        "done",
        f"Sync complete — {synced_count} envelopes, {docs_downloaded} new PDFs ({docs_skipped_existing} already vaulted), {extras_summary.get('drafts', 0)} drafts.",
    )

    return {
        "account": prof.alias,
        "portal": prof.portal_code,
        "envelopes_synced": synced_count,
        "details_fetched": details_fetched,
        "documents_downloaded": docs_downloaded,
        "documents_cached": docs_skipped_existing,
        "events": events,
        "alerts_sent": alerts_sent,
        "extras_synced": extras_summary,
        "vault_stats": vault.stats(),
    }
