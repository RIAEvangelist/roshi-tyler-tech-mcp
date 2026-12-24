"""Zero-PII unit tests for Tyler Tech cheap delta probing, Emissary cadence & auto_star."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from tyler_tech_mcp import roshi_ecosystem as eco
from tyler_tech_mcp import server as mcp_server
from tyler_tech_mcp import watch_delta
from tyler_tech_mcp.auth import AccountStore
from tyler_tech_mcp.cli import build_parser
from tyler_tech_mcp.policy import PolicyStore
from tyler_tech_mcp.vault import DocketVault
from tyler_tech_mcp.watcher import WatchRuleStore, delta_probe_envelopes


class _FakeTylerClient:
    def __init__(self, envelopes: list[dict[str, Any]], details_map: dict[str, dict[str, Any]] | None = None, *, fail_list: bool = False, fail_detail_ids: set[str] | None = None) -> None:
        self.envelopes = envelopes
        self.details_map = details_map or {}
        self.fail_list = fail_list
        self.fail_detail_ids = fail_detail_ids or set()
        self.list_calls = 0
        self.detail_calls: list[str] = []

    def get_filing_history(self, **kwargs: Any) -> dict[str, Any]:
        self.list_calls += 1
        if self.fail_list:
            raise RuntimeError("tyler portal offline")
        return {"envelopes": list(self.envelopes), "total_rows": len(self.envelopes)}

    def get_envelope_details(self, envelope_id: str, *, envelope_key: str = "") -> dict[str, Any]:
        self.detail_calls.append(envelope_id)
        if envelope_id in self.fail_detail_ids:
            raise RuntimeError("details endpoint error")
        return dict(self.details_map.get(envelope_id) or {"envelope_id": envelope_id, "status": "Accepted"})


def test_delta_hash_determinism_and_diffing(tmp_path: Path) -> None:
    e1 = {
        "envelope_id": "TY-3001",
        "status": "Under Review",
        "submission_date": "2026-12-01T09:00:00Z",
        "case_number": "26FL000123",
        "filing_count": 1,
        "is_copy_enabled": False,
        "details_hash": "abc123",
        "filings": [{"documents": [{"doc_id": "D1"}]}],
    }
    e1_copy = dict(e1, case_number=" 26FL000123 ")
    h1 = watch_delta.compute_item_delta_hash(watch_delta.build_envelope_summary_tuple(e1))
    h1_copy = watch_delta.compute_item_delta_hash(watch_delta.build_envelope_summary_tuple(e1_copy))
    assert h1 == h1_copy and len(h1) == 16

    changed, skipped, snaps, _ = watch_delta.diff_delta_snapshots(
        {"TY-OLD": {"hash": "aaaabbbbccccdddd", "status": "Accepted"}},
        [e1],
        key_fn=lambda e: str(e["envelope_id"]),
        hash_fn=lambda e: watch_delta.compute_item_delta_hash(watch_delta.build_envelope_summary_tuple(e)),
    )
    assert [x["envelope_id"] for x in changed] == ["TY-3001"]
    assert skipped == []
    assert "TY-OLD" in snaps

    changed2, skipped2, _, _ = watch_delta.diff_delta_snapshots(
        snaps,
        [e1_copy],
        key_fn=lambda e: str(e["envelope_id"]),
        hash_fn=lambda e: watch_delta.compute_item_delta_hash(watch_delta.build_envelope_summary_tuple(e)),
    )
    assert changed2 == []
    assert [x["envelope_id"] for x in skipped2] == ["TY-3001"]

    # Document count change triggers delta even without status change
    e1_doc = dict(e1, filings=[{"documents": [{"doc_id": "D1"}, {"doc_id": "D2"}]}])
    changed3, _, snaps3, _ = watch_delta.diff_delta_snapshots(
        snaps,
        [e1_doc],
        key_fn=lambda e: str(e["envelope_id"]),
        hash_fn=lambda e: watch_delta.compute_item_delta_hash(watch_delta.build_envelope_summary_tuple(e)),
    )
    assert [x["envelope_id"] for x in changed3] == ["TY-3001"]
    assert watch_delta.rollback_failed_snapshot_ids(snaps, snaps3, ["TY-3001"])["TY-3001"]["hash"] == h1

    snap_file = tmp_path / "snaps.json"
    watch_delta.save_delta_snapshots(snap_file, snaps, account="default", portal="california")
    assert watch_delta.load_delta_snapshots(snap_file) == snaps


def test_delta_probe_skips_unchanged_redacts_and_rolls_back(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    store = AccountStore(config_dir=cfg)
    store.save_credentials("default", "jane.doe@example.com", "SyntheticPass!1", portal="california")
    vault = DocketVault(vault_dir=tmp_path / "vault")
    pol_store = PolicyStore(config_dir=cfg)
    pol = pol_store.load()
    pol.ignored_case_numbers.append("26FL999999")
    pol_store.save(pol, from_cli=True)
    rule_store = WatchRuleStore(config_dir=cfg)

    envelopes = [
        {"envelope_id": "TY-3001", "envelope_key": "k-1", "case_number": "26FL000123", "status": "Under Review", "submission_date": "2026-12-01T08:00:00Z", "filings": []},
        {"envelope_id": "TY-3002", "envelope_key": "k-2", "case_number": "26FL999999", "status": "Accepted", "submission_date": "2026-12-01T08:00:00Z", "filings": []},
    ]
    client = _FakeTylerClient(envelopes)
    r1 = delta_probe_envelopes(store=store, vault=vault, policy_store=pol_store, rule_store=rule_store, client=client)
    assert r1["status"] == "ok"
    assert r1["checked_items"] == ["TY-3001"]
    assert r1["changed_items"] == ["TY-3001"]
    assert r1["unseen_ids"] == ["TY-3001"]
    assert r1["any_changed"] is True and r1["new_activity"] is True
    assert client.detail_calls == []
    assert "26FL999999" not in json.dumps(r1)

    r2 = delta_probe_envelopes(store=store, vault=vault, policy_store=pol_store, rule_store=rule_store, client=client)
    assert r2["skipped_items"] == ["TY-3001"]
    assert r2["changed_items"] == []
    assert r2["any_changed"] is False and r2["new_activity"] is False
    assert client.detail_calls == []

    # Detail fetch failure rolls back snapshot hash
    envelopes[0] = dict(envelopes[0], status="Rejected", details_hash="h-2")
    c_fail = _FakeTylerClient(envelopes, fail_detail_ids={"TY-3001"})
    r3 = delta_probe_envelopes(
        store=store, vault=vault, policy_store=pol_store, rule_store=rule_store,
        fetch_details_for_changed=True, client=c_fail,
    )
    assert r3["status"] == "partial" and len(r3["errors"]) == 1

    c_ok = _FakeTylerClient(
        envelopes,
        details_map={"TY-3001": {"envelope_id": "TY-3001", "status": "Rejected", "reject_reason": "Jane Doe SSN 123-45-6789"}},
    )
    r4 = delta_probe_envelopes(
        store=store, vault=vault, policy_store=pol_store, rule_store=rule_store,
        fetch_details_for_changed=True, client=c_ok,
    )
    assert r4["status"] == "ok" and r4["changed_items"] == ["TY-3001"]
    assert "123-45-6789" not in r4["unseen_incoming"][0]["summary"]
    assert "[REDACTED-SSN]" in r4["unseen_incoming"][0]["summary"]

    err_res = delta_probe_envelopes(
        store=store, vault=vault, policy_store=pol_store, rule_store=rule_store,
        client=_FakeTylerClient([], fail_list=True),
    )
    assert err_res["status"] == "error" and err_res["errors"]


def test_emissary_registration_online_and_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    assert eco.EMISSARY_URL == "https://roshi.emissary.local"
    assert eco._INTERNAL_FALLBACK_PORTS["roshi.emissary.local"] == 8810
    assert eco.CANONICAL_HOSTNAMES["roshi-emissary-mcp"] == "roshi.emissary.local"

    monkeypatch.setattr(eco, "is_emissary_running", lambda: False)
    off = eco.register_emissary_cadence_channel(channel="tylertech", label="Tyler Tech Test")
    assert off["registered"] is False and off["emissary_online"] is False and off["opted_out_ok"] is True

    captured: list[dict[str, Any]] = []

    def fake_http(method: str, url: str, payload: dict[str, Any] | None = None, timeout: float = 0.6) -> dict[str, Any]:
        if url.endswith("/api/v1/health"):
            return {"status": "ok"}
        captured.append({"method": method, "url": url, "payload": payload})
        return {"status": "configured", "channel": payload["channel"], "emancipated_agent": True, "polling_allowed": True}

    monkeypatch.setattr(eco, "_http_json", fake_http)
    monkeypatch.setattr(eco, "is_emissary_running", lambda: True)
    reg = watch_delta.maybe_register_emissary_cadence(True, account="default", portal="california", case_number="26FL000123", rule_name="CA Envelope")
    assert reg["requested"] is True and reg["registered"] is True
    assert reg["baseline_seconds"] == watch_delta.DEFAULT_COURT_BASELINE_SECONDS
    assert reg["probe_command"][1:5] == ["-m", "tyler_tech_mcp.cli", "watch", "probe"]
    assert captured[0]["payload"]["channel"] == "tylertech"


def test_auto_star_refcount_and_legacy_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "cfg"
    cfg.mkdir(parents=True)
    (cfg / "watch_rules.json").write_text(
        json.dumps({"rules": [{"rule_id": "wr_legacy", "name": "Legacy Tyler", "enabled": True}]}),
        encoding="utf-8",
    )
    store = WatchRuleStore(config_dir=cfg)
    loaded = store.list_rules()
    assert len(loaded) == 1 and loaded[0].rule_id == "wr_legacy"
    assert loaded[0].cadence == {} and loaded[0].auto_star == {}

    star_events: list[tuple[str, bool]] = []
    pre_starred = {"conv-pre": True, "conv-shared": False}

    def fake_star(cid: str | None = None, *, starred: bool = True, **_: Any) -> dict[str, Any]:
        assert cid
        star_events.append((cid, starred))
        if starred:
            was = pre_starred.get(cid, False)
            pre_starred[cid] = True
            return {"status": "starred", "conversation_id": cid, "was_already_starred": was, "changed": not was}
        pre_starred[cid] = False
        return {"status": "unstarred", "conversation_id": cid, "changed": True}

    monkeypatch.setattr("tyler_tech_mcp.watcher.maybe_star_conversation", fake_star)
    monkeypatch.setattr("tyler_tech_mcp.watcher.maybe_register_emissary_cadence", lambda *a, **k: {"requested": True, "registered": False})

    r_pre = store.add_rule(name="PreStar", auto_star=True, conversation_id="conv-pre")
    assert r_pre.auto_star["wasAlreadyStarred"] is True and r_pre.auto_star["autoStarred"] is False
    store.set_enabled(r_pre.rule_id, False)
    assert store.remove_rule(r_pre.rule_id) is True
    assert ("conv-pre", False) not in star_events

    r_a = store.add_rule(name="Rule A", auto_star=True, conversation_id="conv-shared", cadence=True)
    r_b = store.add_rule(name="Rule B", auto_star=True, conversation_id="conv-shared")
    raw = json.loads((cfg / "watch_rules.json").read_text(encoding="utf-8"))
    for row in raw["rules"]:
        if row["rule_id"] in (r_a.rule_id, r_b.rule_id):
            row["autoStar"]["wasAlreadyStarred"] = False
            row["autoStar"]["autoStarred"] = True
    (cfg / "watch_rules.json").write_text(json.dumps(raw), encoding="utf-8")

    store.toggle_rule(r_a.rule_id, False)
    assert ("conv-shared", False) not in star_events

    store.set_enabled(r_b.rule_id, False)
    assert ("conv-shared", False) in star_events
    reloaded = {r.rule_id: r for r in store.list_rules()}
    assert reloaded[r_b.rule_id].auto_star["status"] == "unstarred"
    assert reloaded[r_b.rule_id].auto_star["autoStarred"] is False

    store.toggle_rule(r_b.rule_id, True)
    reloaded2 = {r.rule_id: r for r in store.list_rules()}
    assert reloaded2[r_b.rule_id].auto_star["status"] == "starred"
    assert reloaded2[r_b.rule_id].auto_star["autoStarred"] is True

    meta = store.remove_rule_with_meta(r_b.rule_id)
    assert meta["removed"] is True and meta["auto_unstar"]["status"] == "unstarred"


def test_mcp_signature_and_cli_parsing() -> None:
    sig = inspect.signature(mcp_server.manage_watch_rules)
    for param in ("cadence", "auto_star", "conversation_id", "force_all", "fetch_details_for_changed"):
        assert param in sig.parameters

    parser = build_parser()
    ns_probe = parser.parse_args(["watch", "probe", "--account", "default", "--portal", "california", "--case", "26FL000123", "--force-all"])
    assert ns_probe.cmd == "watch" and ns_probe.watch_action == "probe" and ns_probe.portal == "california"
    assert parser.parse_args(["watch", "list"]).watch_action == "list"
    assert parser.parse_args(["watch", "toggle", "wr_1", "--disable"]).disable is True
    assert parser.parse_args(["watch", "delete", "wr_1"]).rule_id == "wr_1"
