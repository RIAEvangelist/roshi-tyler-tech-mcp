"""Standalone cross-platform CLI for Roshi's Tyler Tech MCP (`roshi-tyler-tech-cli`)."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from typing import Any

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .auth import AccountStore
from .client import TylerTechClient
from .config import DEFAULT_HOST, DEFAULT_PORT, DEFAULT_PORTAL_CODE, TYLER_PORTALS
from .dashboard import DashboardServer
from .decisions import decisions_search_documents
from .desktop_app import install_local_desktop_app, open_dashboard_window
from .heartbeat import get_heartbeat_singleton
from .hosting import default_state_dir as hosting_state_dir, handle_hosting_action
from .policy import PolicyStore
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import ensure_canonical_hostname_viable, self_heal_registration_async
from .setup_window import ensure_account_setup_if_needed, open_setup_window
from .vault import DocketVault
from .watcher import WatchRuleStore, delta_probe_envelopes, sync_and_evaluate_watches


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="roshi-tyler-tech-cli",
        description="Roshi's Tyler Tech MCP — Multi-State Odyssey File & Serve Court eFiling, eService & Vault CLI",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="Run full diagnostics")
    sub.add_parser("portals", help="List built-in Tyler Tech state portal presets")
    sub.add_parser("list-accounts", help="List configured Tyler Tech accounts")
    sub.add_parser("ensure-setup", help="Open Account Setup window if no accounts configured")

    p_add = sub.add_parser("add-account", help="Add a Tyler Tech account privately (browser or encrypted credentials)")
    p_add.add_argument("--account", default="default")
    p_add.add_argument("--portal", default=DEFAULT_PORTAL_CODE)
    p_add.add_argument("--portal-url", default="")
    p_add.add_argument("--email", default="")
    p_add.add_argument("--credentials", action="store_true", help="Prompt securely for password and encrypt locally via DPAPI/0600")
    p_add.add_argument("--verify", action="store_true")

    p_conn = sub.add_parser("connect", help="Interactive browser sign-in for a Tyler Tech account")
    p_conn.add_argument("--account", default="default")
    p_conn.add_argument("--portal", default="")
    p_conn.add_argument("--portal-url", default="")

    p_sync = sub.add_parser("sync", help="Sync envelopes, clerk comments, drafts, contacts & conformed copies")
    p_sync.add_argument("--account", default="")
    p_sync.add_argument("--download-docs", action="store_true", default=True)
    p_sync.add_argument("--download-originals", action="store_true", default=False)
    p_sync.add_argument("--max-pages", type=int, default=3)

    p_watch = sub.add_parser("watch", help="Watch rules & cheap read-only delta probe (Emissary-compatible JSON)")
    wt_sub = p_watch.add_subparsers(dest="watch_action", required=True)
    wt_sub.add_parser("list", help="List configured watch rules")
    wt_prb = wt_sub.add_parser("probe", help="Run cheap SHA-256 delta probe over Tyler Tech envelope summaries")
    wt_prb.add_argument("--account", default="")
    wt_prb.add_argument("--portal", default="")
    wt_prb.add_argument("--case", dest="case_number", default="")
    wt_prb.add_argument("--page-size", type=int, default=50)
    wt_prb.add_argument("--max-pages", type=int, default=1)
    wt_prb.add_argument("--force-all", action="store_true")
    wt_prb.add_argument("--fetch-details", action="store_true")
    wt_prb.add_argument("--snapshot-path", default="")
    wt_tog = wt_sub.add_parser("toggle", help="Enable or disable a watch rule")
    wt_tog.add_argument("rule_id")
    wt_tog_grp = wt_tog.add_mutually_exclusive_group(required=True)
    wt_tog_grp.add_argument("--enable", action="store_true")
    wt_tog_grp.add_argument("--disable", action="store_true")
    wt_del = wt_sub.add_parser("delete", help="Delete a watch rule")
    wt_del.add_argument("rule_id")

    p_env = sub.add_parser("envelopes", help="List vaulted envelopes")
    p_env.add_argument("--status", default="")
    p_env.add_argument("--case", default="")
    p_env.add_argument("--limit", type=int, default=50)

    p_exp = sub.add_parser("export", help="Export docket to Markdown, CSV, or JSON")
    p_exp.add_argument("--format", dest="fmt", default="markdown", choices=("markdown", "csv", "json"))
    p_exp.add_argument("--case", default="")

    p_dec = sub.add_parser("decisions", help="Run 100%% local calibrated Decisions search across converted court PDFs")
    p_dec.add_argument("question")
    p_dec.add_argument("--case", default="")

    p_pol = sub.add_parser("policy", help="CLI-lockable filing safety & sealed-case policy")
    pol_sub = p_pol.add_subparsers(dest="pol_cmd", required=True)
    pol_sub.add_parser("show")
    pol_sub.add_parser("lock")
    pol_sub.add_parser("unlock")
    pol_sub.add_parser("draft-only-on")
    pol_sub.add_parser("draft-only-off")
    p_cap = pol_sub.add_parser("set-cap")
    p_cap.add_argument("--max-fee", type=float, required=True)

    p_host = sub.add_parser("hosting", help="Local-Only / Opt-In Intranet (LAN) hosting controls")
    p_host.add_argument(
        "action",
        choices=("status", "enable-intranet", "disable-intranet", "start", "stop", "rotate-token", "open-dashboard", "install-app"),
    )

    p_heal = sub.add_parser("heal-host", help="Verify & self-heal Server Manager registration and roshi.tyler.local hostname sync")
    p_heal.add_argument("--elevate", action="store_true", help="Allow OS elevation prompt to write hosts entry if missing")

    p_dash = sub.add_parser("dashboard", help="Run the localhost Tyler Tech Court-Clerk Dashboard server")
    p_dash.add_argument("--host", default=DEFAULT_HOST)
    p_dash.add_argument("--port", type=int, default=DEFAULT_PORT)

    sub.add_parser("open-dashboard", help="Open native desktop app / installed PWA at https://roshi.tyler.local/")
    sub.add_parser("install-app", help="Install Roshi's Tyler Tech local desktop app shortcut")

    p_hb = sub.add_parser("heartbeat", help="Session keep-alive heartbeat")
    p_hb.add_argument("action", choices=("status", "pulse"))
    p_hb.add_argument("--account", default="")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = AccountStore()
    vault = DocketVault()
    policy_store = PolicyStore(store.config_dir)
    rule_store = WatchRuleStore(store.config_dir)

    if args.cmd == "doctor":
        from .server import tyler_tech_doctor

        _print_json(tyler_tech_doctor())
        return 0
    if args.cmd == "portals":
        _print_json({"count": len(TYLER_PORTALS), "portals": [p.to_dict() for p in TYLER_PORTALS.values()]})
        return 0
    if args.cmd == "list-accounts":
        _print_json({"default_account": store.get_default_alias(), "accounts": [a.safe_dict() for a in store.list_accounts()]})
        return 0
    if args.cmd == "ensure-setup":
        _print_json(ensure_account_setup_if_needed(store))
        return 0
    if args.cmd == "add-account":
        if args.credentials:
            email = args.email or input("Tyler Tech email: ").strip()
            pw = getpass.getpass("Tyler Tech password (hidden, encrypted locally): ")
            prof = store.save_credentials(args.account, email, pw, portal=args.portal, portal_url=args.portal_url)
            res: dict[str, Any] = {"stored": True, "account": prof.safe_dict()}
            if args.verify:
                res["login"] = store.login_via_browser(prof.alias, headless=False, use_stored_credentials=True)
            _print_json(res)
            return 0
        res = store.login_via_browser(args.account, portal=args.portal, portal_url=args.portal_url, headless=False)
        _print_json(res)
        return 0
    if args.cmd == "connect":
        _print_json(store.login_via_browser(args.account, portal=args.portal, portal_url=args.portal_url, headless=False))
        return 0
    if args.cmd == "sync":
        _print_json(
            sync_and_evaluate_watches(
                store=store,
                vault=vault,
                policy_store=policy_store,
                rule_store=rule_store,
                account=args.account,
                max_pages=args.max_pages,
                download_conformed_docs=args.download_docs,
                download_originals=args.download_originals,
            )
        )
        return 0
    if args.cmd == "watch":
        if args.watch_action == "list":
            _print_json({"count": len(rule_store.list_rules()), "rules": [r.to_dict() for r in rule_store.list_rules()]})
            return 0
        if args.watch_action == "probe":
            _print_json(
                delta_probe_envelopes(
                    store=store,
                    vault=vault,
                    policy_store=policy_store,
                    rule_store=rule_store,
                    account=args.account,
                    case_number=args.case_number,
                    portal=args.portal,
                    page_size=args.page_size,
                    max_pages=args.max_pages,
                    force_all=bool(args.force_all),
                    fetch_details_for_changed=bool(args.fetch_details),
                    snapshot_path=args.snapshot_path or None,
                )
            )
            return 0
        if args.watch_action == "toggle":
            updated = rule_store.set_enabled(args.rule_id, bool(args.enable))
            _print_json({"updated": updated is not None, "rule": updated.to_dict() if updated else None})
            return 0
        if args.watch_action == "delete":
            _print_json(rule_store.remove_rule_with_meta(args.rule_id))
            return 0
    if args.cmd == "envelopes":
        _print_json(vault.list_envelopes(status=args.status, case_number=args.case, limit=args.limit))
        return 0
    if args.cmd == "export":
        _print_json(vault.export_docket(fmt=args.fmt, case_number=args.case))
        return 0
    if args.cmd == "decisions":
        _print_json(decisions_search_documents(vault, args.question, case_number=args.case))
        return 0
    if args.cmd == "policy":
        pol = policy_store.load()
        if args.pol_cmd == "show":
            _print_json(pol.to_dict())
        elif args.pol_cmd == "lock":
            pol.locked = True
            _print_json(policy_store.save(pol, from_cli=True).to_dict())
        elif args.pol_cmd == "unlock":
            pol.locked = False
            _print_json(policy_store.save(pol, from_cli=True).to_dict())
        elif args.pol_cmd == "draft-only-on":
            pol.draft_only_mode = True
            _print_json(policy_store.save(pol, from_cli=True).to_dict())
        elif args.pol_cmd == "draft-only-off":
            pol.draft_only_mode = False
            _print_json(policy_store.save(pol, from_cli=True).to_dict())
        elif args.pol_cmd == "set-cap":
            pol.max_envelope_fee_usd = float(args.max_fee)
            _print_json(policy_store.save(pol, from_cli=True).to_dict())
        return 0
    if args.cmd == "heal-host":
        _print_json(ensure_canonical_hostname_viable(port=DEFAULT_DASHBOARD_PORT, allow_elevation=args.elevate))
        return 0
    if args.cmd == "hosting":
        if args.action == "open-dashboard":
            _print_json(open_dashboard_window(port=DEFAULT_DASHBOARD_PORT))
            return 0
        if args.action == "install-app":
            _print_json(install_local_desktop_app(port=DEFAULT_DASHBOARD_PORT))
            return 0
        if args.action == "start":
            from .auth import ensure_dashboard_daemon_running

            ok = ensure_dashboard_daemon_running(port=DEFAULT_DASHBOARD_PORT)
            _print_json({"started": ok, "canonical_url": f"https://{CANONICAL_HOSTNAME}/", "port": DEFAULT_DASHBOARD_PORT})
            return 0
        if args.action == "stop":
            _print_json({"stopped": True, "canonical_url": f"https://{CANONICAL_HOSTNAME}/"})
            return 0
        _print_json(
            handle_hosting_action(
                action=args.action,
                state_dir=hosting_state_dir(),
                port=DEFAULT_DASHBOARD_PORT,
                local_hostname=CANONICAL_HOSTNAME,
            )
        )
        return 0
    if args.cmd == "dashboard":
        try:
            apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
        except Exception:
            pass
        self_heal_registration_async(port=args.port)
        srv = DashboardServer(host=args.host, port=args.port, store=store, vault=vault)
        print(f"[{SERVICE_ID} v{__version__}] Serving {SERVICE_NAME} at https://{CANONICAL_HOSTNAME}/")
        srv.start(background=False)
        return 0
    if args.cmd == "open-dashboard":
        _print_json(open_dashboard_window(port=DEFAULT_DASHBOARD_PORT))
        return 0
    if args.cmd == "install-app":
        _print_json(install_local_desktop_app(port=DEFAULT_DASHBOARD_PORT))
        return 0
    if args.cmd == "heartbeat":
        hb = get_heartbeat_singleton()
        if args.action == "pulse":
            _print_json(hb.pulse_account(args.account) if args.account else hb.pulse_all())
        else:
            _print_json(hb.status())
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
