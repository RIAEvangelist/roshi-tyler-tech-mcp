"""Localhost Tyler Tech Court-Clerk Dashboard, REST API, PWA & Hosting Control Server.

Served locally on loopback `127.0.0.1:8798` behind `https://roshi.tyler.local/` (opt-in Intranet
LAN mode binds `0.0.0.0` with mandatory `rsh_...` Bearer token auth). Includes:
  - Zen Mokugyo & Mallet animated loader (`/assets/mokugyo.png`, `/assets/mokugyo-mallet.png`)
  - Real PWA manifest (`/manifest.webmanifest`), Service Worker (`/sw.js`), and canonical-origin
    guarded Local Desktop App Install Modal (`GET /api/v1/app/status`, `POST /api/v1/app/install`)
  - Multi-state Envelopes, Filings, Clerk Reviewer Comments, Drafts, Templates, Service Contacts,
    Bookmarks, Masked Payment & Fee Waiver Accounts, Batch PDF OCR with Pause/Stop, Calibrated
    Decisions Search, Multi-State Account Setup, Heartbeat, Policy & Hosting controls.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .auth import AccountStore
from .client import TylerTechClient
from .config import DEFAULT_HOST, DEFAULT_PORT, TYLER_PORTALS
from .converter import download_and_convert_vault_documents, verify_vault_markdown
from .decisions import decisions_search_documents
from .desktop_app import (
    dismiss_app_install_prompt,
    get_app_status,
    install_local_desktop_app,
    open_dashboard_window,
)
from .heartbeat import get_heartbeat_singleton, load_heartbeat_config, save_heartbeat_config
from .hosting import (
    default_state_dir as hosting_state_dir,
    get_effective_bearer_token,
    get_hosting_info,
    handle_hosting_action,
    is_loopback_request,
    reveal_bearer_token,
    verify_bearer_token,
)
from .live_browser import (
    bring_browser_window_to_front,
    discover_system_browsers,
    open_remote_debugging_setup,
    save_preferred_browser,
)
from .policy import PolicyStore
from .resources import normalize_profile, resolve_resource_budget, resource_snapshot
from .roshi_ecosystem import ecosystem_status, register_async, self_heal_registration_async
from .vault import DocketVault
from .watcher import WatchRuleStore, sync_and_evaluate_watches

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

_SERVICE_WORKER_JS = """
self.addEventListener('install', (e) => { self.skipWaiting(); });
self.addEventListener('activate', (e) => { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', (e) => { /* Pass-through local network strategy */ });
"""


def _build_manifest_json() -> dict[str, Any]:
    return {
        "name": "Roshi's Tyler Tech MCP — Court-Clerk Sanctuary",
        "short_name": "Roshi Tyler Tech",
        "description": "Multi-state Tyler Technologies Odyssey File & Serve court eFiling, eService, clerk rejection monitoring & SHA-256 conformed-copy vault.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#08101c",
        "theme_color": "#08101c",
        "icons": [
            {"src": "/assets/logo.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Roshi's Tyler Tech MCP — Court-Clerk Sanctuary</title>
  <link rel="manifest" href="/manifest.webmanifest" />
  <link rel="icon" type="image/png" href="/assets/logo.png" />
  <meta name="theme-color" content="#08101c" />
  <style>
    :root {
      --bg: #08101c;
      --panel: #0e1829;
      --panel-2: #122036;
      --border: rgba(212,168,83,0.22);
      --gold: #d4a853;
      --cyan: #38bdf8;
      --text: #e8eef7;
      --muted: #94a3b8;
      --danger: #f87171;
      --warn: #fbbf24;
      --ok: #34d399;
    }
    * { box-sizing: border-box; }
    :focus-visible { outline: 2px solid var(--cyan); outline-offset: 2px; }
    .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
    .skip-link {
      position: fixed; inset-inline-start: 14px; top: -60px; z-index: 9999;
      padding: 8px 14px; border-radius: 9px; font-size: 12px; font-weight: 700;
      background: var(--gold); color: #08101c; text-decoration: none;
    }
    .skip-link:focus, .skip-link:focus-visible { top: 10px; }
    body {
      margin: 0; font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at top right, rgba(56,189,248,0.09), transparent 40%), var(--bg);
      color: var(--text); min-height: 100vh;
    }
    header {
      display: flex; align-items: center; justify-content: space-between; gap: 16px;
      padding: 14px 22px; background: rgba(14,24,41,0.92); border-bottom: 1px solid var(--border);
      position: sticky; top: 0; z-index: 20; backdrop-filter: blur(10px);
    }
    .brand { display: flex; align-items: center; gap: 12px; }
    .brand img { width: 40px; height: 40px; object-fit: contain; }
    .brand h1 { margin: 0; font-size: 18px; color: var(--gold); letter-spacing: 0.3px; }
    .brand p { margin: 2px 0 0; font-size: 12px; color: var(--muted); }
    .hdr-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .pill {
      display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 999px;
      font-size: 12px; font-weight: 600; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
    }
    .pill.ok { border-color: rgba(52,211,153,0.45); color: var(--ok); }
    .pill.warn { border-color: rgba(251,191,36,0.5); color: var(--warn); }
    .pill.danger { border-color: rgba(248,113,113,0.5); color: var(--danger); }
    button, .btn {
      background: linear-gradient(135deg, rgba(212,168,83,0.22), rgba(56,189,248,0.16));
      color: var(--text); border: 1px solid var(--border); border-radius: 8px;
      padding: 8px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
    }
    button:hover { border-color: var(--gold); }
    button.primary { background: linear-gradient(135deg, #d4a853, #b58932); color: #08101c; border-color: #d4a853; }
    button.danger { border-color: rgba(248,113,113,0.55); color: var(--danger); }
    nav.tabs {
      display: flex; gap: 6px; padding: 10px 22px; border-bottom: 1px solid rgba(148,163,184,0.14);
      overflow-x: auto; background: rgba(8,16,28,0.85);
    }
    nav.tabs button { background: transparent; border-color: transparent; color: var(--muted); }
    nav.tabs button.active { background: var(--panel-2); border-color: var(--border); color: var(--gold); }
    main { max-width: 1380px; margin: 0 auto; padding: 20px 22px 60px; }
    .stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 18px; }
    .stat-card {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px;
    }
    .stat-card .lbl { font-size: 11px; text-transform: uppercase; letter-spacing: 0.7px; color: var(--muted); }
    .stat-card .val { font-size: 26px; font-weight: 700; margin-top: 6px; color: var(--gold); }
    .stat-card.urgent .val { color: var(--danger); }
    .stat-card.cyan .val { color: var(--cyan); }
    .card {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 16px;
      overflow-x: auto; max-width: 100%;
    }
    .card h2 { margin: 0 0 12px; font-size: 16px; color: var(--gold); display: flex; justify-content: space-between; align-items: center; }
    .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin-bottom: 12px; }
    input, select, textarea {
      background: #091322; color: var(--text); border: 1px solid rgba(148,163,184,0.3);
      border-radius: 8px; padding: 8px 11px; font-size: 13px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid rgba(148,163,184,0.12); vertical-align: top; }
    th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; }
    .status-badge { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 11px; font-weight: 700; }
    .st-ok { background: rgba(52,211,153,0.16); color: var(--ok); }
    .st-urgent { background: rgba(248,113,113,0.18); color: var(--danger); }
    .st-pending { background: rgba(56,189,248,0.16); color: var(--cyan); }
    .clerk-box {
      margin-top: 6px; padding: 8px 10px; border-radius: 8px;
      background: rgba(248,113,113,0.12); border: 1px solid rgba(248,113,113,0.35); color: #fecaca; font-size: 12px;
    }
    .hidden { display: none !important; }
    /* Zen Mokugyo & Mallet Loader */
    .mokugyo-loader {
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      padding: 24px 16px; gap: 10px; text-align: center;
    }
    .mokugyo-stage {
      position: relative; width: 136px; height: 112px;
      display: flex; align-items: flex-end; justify-content: center;
    }
    .mokugyo-body {
      width: 92px; height: auto; object-fit: contain;
      transform-origin: center bottom; position: relative; z-index: 2;
      animation: mokuResonate 1.35s ease-in-out infinite;
    }
    .mokugyo-mallet {
      position: absolute; top: 8px; right: -2px; width: 74px; height: auto; object-fit: contain;
      transform-origin: 85% 65%; z-index: 3;
      animation: malletTap 1.35s ease-in-out infinite;
    }
    .mokugyo-ripple {
      position: absolute; top: 34px; left: 50%; width: 54px; height: 22px; margin-left: -27px;
      border-radius: 50%; border: 2px solid var(--gold); opacity: 0; pointer-events: none; z-index: 1;
      animation: mokuRipple 1.35s ease-out infinite;
    }
    .mokugyo-ripple.r2 { border-color: var(--cyan); animation-delay: 0.14s; }
    @keyframes malletTap {
      0%, 100% { transform: rotate(22deg); }
      44% { transform: rotate(-14deg); }
      56% { transform: rotate(10deg); }
    }
    @keyframes mokuResonate {
      0%, 40%, 100% { transform: scale(1); }
      48% { transform: scale(1.045, 0.96); }
      62% { transform: scale(0.99, 1.015); }
    }
    @keyframes mokuRipple {
      0%, 42% { opacity: 0; transform: scale(0.5); }
      48% { opacity: 0.85; }
      100% { opacity: 0; transform: scale(2.1); }
    }
    .progress-track {
      width: 100%; max-width: 520px; height: 8px; border-radius: 999px;
      background: rgba(148,163,184,0.16); overflow: hidden; margin-top: 4px;
    }
    .progress-fill {
      height: 100%; border-radius: 999px; width: 0%;
      background: linear-gradient(90deg, var(--gold), var(--cyan));
      transition: width 0.35s ease;
    }
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(3,8,18,0.78); display: flex;
      align-items: center; justify-content: center; z-index: 60; padding: 18px;
    }
    .modal {
      max-width: 520px; width: 100%; background: var(--panel); border: 1px solid var(--gold);
      border-radius: 14px; padding: 22px; box-shadow: 0 24px 60px rgba(0,0,0,0.6);
    }
    a { color: var(--cyan); text-decoration: none; }
    a:hover { text-decoration: underline; }
    pre.code { background: #060d18; border: 1px solid rgba(148,163,184,0.18); padding: 10px; border-radius: 8px; overflow-x: auto; font-size: 12px; }
    @media (max-width: 640px) {
      header { flex-wrap: wrap; padding: 12px 14px; }
      nav.tabs { padding: 8px 12px; }
      main { padding: 16px 14px 48px; }
    }
  </style>
</head>
<body>
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header>
    <div class="brand">
      <img src="/assets/logo.png" alt="Roshi's Tyler Tech MCP" />
      <div>
        <h1>Roshi's Tyler Tech MCP</h1>
        <p>Multi-State Odyssey File &amp; Serve · Clerk Rejection Monitor · SHA-256 Conformed Vault · Local OCR &amp; Decisions</p>
      </div>
    </div>
    <div class="hdr-actions">
      <span id="hostingBadge" class="pill ok">LOCAL ONLY</span>
      <button id="installAppBtn" class="hidden" onclick="installDesktopApp()">Install App</button>
      <button class="primary" onclick="triggerSync()">Sync Docket</button>
    </div>
  </header>

  <nav class="tabs" aria-label="Dashboard Sections">
    <button class="active" aria-current="page" data-tab="docket" onclick="switchTab('docket')">Docket &amp; Envelopes</button>
    <button data-tab="drafts" onclick="switchTab('drafts')">Drafts &amp; Templates</button>
    <button data-tab="contacts" onclick="switchTab('contacts')">Service Contacts &amp; Payments</button>
    <button data-tab="decisions" onclick="switchTab('decisions')">Decisions Search &amp; OCR</button>
    <button data-tab="accounts" onclick="switchTab('accounts')">Accounts, Policy &amp; Hosting</button>
  </nav>

  <main id="main-content" tabindex="-1">
    <div id="globalLoader" class="card hidden">
      <div class="mokugyo-loader">
        <div class="mokugyo-stage">
          <div class="mokugyo-ripple"></div>
          <div class="mokugyo-ripple r2"></div>
          <img class="mokugyo-body" src="/assets/mokugyo.png" alt="Mokugyo" />
          <img class="mokugyo-mallet" src="/assets/mokugyo-mallet.png" alt="Mallet" />
        </div>
        <div id="loaderText" style="color:var(--gold);font-weight:600;">Syncing Tyler Tech docket...</div>
        <div id="loaderProgressWrap" class="hidden" style="width:100%;display:flex;flex-direction:column;align-items:center;gap:8px;">
          <div class="progress-track"><div id="loaderProgressBar" class="progress-fill"></div></div>
          <div id="loaderStats" class="row" style="justify-content:center;margin:0;"></div>
        </div>
      </div>
    </div>
    <div id="syncFeedback" class="hidden" style="margin-bottom:14px;"></div>

    <section class="stats-grid" id="statsGrid"></section>

    <section id="tab-docket">
      <div class="card">
        <h2>Envelopes &amp; Filings <span style="font-size:12px;color:var(--muted)" id="docketCount"></span></h2>
        <div class="row">
          <input id="searchQuery" placeholder="Search case #, envelope #, clerk comments..." style="flex:1;min-width:220px;" onkeydown="if(event.key==='Enter')loadDocket()" />
          <select id="statusFilter" onchange="loadDocket()">
            <option value="">All Statuses</option>
            <option value="Rejected">Rejected</option>
            <option value="Returned For Correction">Returned For Correction</option>
            <option value="Submission Failed">Submission Failed</option>
            <option value="Submitted">Submitted</option>
            <option value="Under Review">Under Review</option>
            <option value="Accepted">Accepted</option>
            <option value="Receipted">Receipted</option>
            <option value="Served">Served</option>
            <option value="Cancelled">Cancelled</option>
          </select>
          <button onclick="loadDocket()">Filter</button>
        </div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Envelope #</th><th>Portal / Court</th><th>Case</th><th>Status</th><th>Submitted</th><th>Fees / Docs</th>
              </tr>
            </thead>
            <tbody id="envelopesBody"></tbody>
          </table>
        </div>
      </div>
    </section>

    <section id="tab-drafts" class="hidden">
      <div class="card">
        <h2>Active Tyler Tech Drafts</h2>
        <table>
          <thead><tr><th>Draft #</th><th>Portal</th><th>Court</th><th>Case #</th><th>Case Style</th><th>Started</th></tr></thead>
          <tbody id="draftsBody"></tbody>
        </table>
      </div>
      <div class="card">
        <h2>Filing Templates &amp; Bookmarks</h2>
        <table>
          <thead><tr><th>Template Name</th><th>Favorite</th><th>Court</th><th>Category / Type</th></tr></thead>
          <tbody id="templatesBody"></tbody>
        </table>
      </div>
    </section>

    <section id="tab-contacts" class="hidden">
      <div class="card">
        <h2>Firm &amp; Public Service Contacts</h2>
        <table>
          <thead><tr><th>Name</th><th>Email</th><th>Firm</th><th>Service Mode</th></tr></thead>
          <tbody id="contactsBody"></tbody>
        </table>
      </div>
      <div class="card">
        <h2>Payment &amp; Fee Waiver Accounts (Masked)</h2>
        <table>
          <thead><tr><th>Account Name</th><th>Type</th><th>Details</th><th>Status</th></tr></thead>
          <tbody id="paymentsBody"></tbody>
        </table>
      </div>
    </section>

    <section id="tab-decisions" class="hidden">
      <div class="card">
        <h2>100% Local Calibrated Decisions Search</h2>
        <div class="row">
          <input id="decQuery" placeholder="Ask a litigation question across every OCR'd filing page..." style="flex:1;min-width:260px;" onkeydown="if(event.key==='Enter')runDecisionsSearch()" />
          <input id="decCase" placeholder="Case # filter (optional)" style="width:180px;" />
          <button class="primary" onclick="runDecisionsSearch()">Run Decisions Search</button>
        </div>
        <div id="decResults"></div>
      </div>
      <div class="card">
        <h2>Local Court PDF-to-Markdown OCR Vault</h2>
        <div class="row">
          <select id="ocrProfile">
            <option value="gentle">Gentle (&le;25% cores)</option>
            <option value="balanced" selected>Balanced (&le;50% cores, default)</option>
            <option value="max">Max (&le;80% cores)</option>
          </select>
          <button class="primary" onclick="startBatchOcr()">Convert Pending Court PDFs</button>
          <button class="danger" onclick="cancelBatchOcr()">Stop / Pause OCR</button>
          <span id="ocrStatus" style="font-size:12px;color:var(--muted);"></span>
        </div>
      </div>
    </section>

    <section id="tab-accounts" class="hidden">
      <div class="card">
        <h2>Connect Multi-State Tyler Tech Account (Your Real Browser Profile)</h2>
        <fieldset id="browserCards" style="border:none;padding:0;margin:0 0 14px;display:flex;gap:10px;flex-wrap:wrap;"></fieldset>
        <div id="browserCallout" class="card" style="background:var(--panel-2);margin-bottom:12px;font-size:13px;"></div>
        <div class="row">
          <input id="accAlias" value="default" placeholder="Alias (e.g. ca-main)" style="width:140px;" />
          <select id="accPortal"></select>
          <button id="connectLiveBtn" class="primary" onclick="connectBrowserAccount('live')">Connect via Live Google Chrome</button>
          <button onclick="connectBrowserAccount('dedicated')" style="font-size:12px;opacity:0.85;">Use Dedicated Profile (Advanced)</button>
        </div>
        <details style="margin:8px 0 14px;">
          <summary style="cursor:pointer;color:var(--muted);font-size:12px;">Optional: Store Encrypted Credentials (DPAPI / 0600 Vault)</summary>
          <div class="row" style="margin-top:10px;">
            <input id="accEmail" placeholder="Email" style="width:220px;" />
            <input id="accPassword" type="password" placeholder="Password (encrypted locally)" style="width:220px;" />
            <button onclick="savePrivateCredentials()">Store Encrypted Credentials</button>
          </div>
        </details>
        <div id="connectFeedback" style="font-size:13px;margin-bottom:10px;"></div>
        <div id="accountsList"></div>
      </div>
      <div class="card">
        <h2>Hosting &amp; Intranet (LAN) Access</h2>
        <div id="hostingPanel"></div>
      </div>
      <div class="card">
        <h2>Safety Policy &amp; Session Heartbeat</h2>
        <div id="policyPanel"></div>
      </div>
    </section>
  </main>

  <div id="installModal" class="modal-backdrop hidden" role="dialog" aria-modal="true" aria-labelledby="installModalTitle">
    <div class="modal">
      <h2 id="installModalTitle" style="margin-top:0;color:var(--gold);">Install Roshi's Tyler Tech as a Local Desktop App</h2>
      <p style="color:var(--muted);font-size:13px;line-height:1.5;">
        Create a native chromeless desktop shortcut for <strong>https://roshi.tyler.local/</strong> so your Court-Clerk Sanctuary launches directly with one click.
      </p>
      <div class="row" style="justify-content:flex-end;margin-top:16px;">
        <button onclick="dismissInstallModal()">Not now</button>
        <button class="primary" onclick="installDesktopApp()">Install Desktop App</button>
      </div>
    </div>
  </div>

  <script>
    let deferredPrompt = null;
    const isCanonicalOrigin = () => window.location.protocol === 'https:' && window.location.hostname.toLowerCase() === 'roshi.tyler.local';

    if ('serviceWorker' in navigator && isCanonicalOrigin()) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
    window.addEventListener('beforeinstallprompt', (e) => {
      if (!isCanonicalOrigin()) return;
      e.preventDefault();
      deferredPrompt = e;
      document.getElementById('installAppBtn').classList.remove('hidden');
    });

    function showLoader(msg, progressObj) {
      document.getElementById('loaderText').textContent = msg || 'Working...';
      const wrap = document.getElementById('loaderProgressWrap');
      if (progressObj) {
        wrap.classList.remove('hidden');
        const tot = Number(progressObj.envelopes_total || 0);
        const cur = Number(progressObj.envelopes_synced || 0);
        const pct = tot > 0 ? Math.min(100, Math.round((cur / tot) * 100)) : (progressObj.phase === 'extras' ? 92 : 12);
        document.getElementById('loaderProgressBar').style.width = pct + '%';
        const phaseLabel = {
          history: 'Step 1/4: Case History',
          details: 'Step 2/4: Envelope Details & Clerk Comments',
          documents: 'Step 3/4: Downloading File-Stamped PDFs',
          extras: 'Step 4/4: Drafts, Payments & Templates',
        }[progressObj.phase] || 'Syncing';
        document.getElementById('loaderStats').innerHTML = [
          `<span class="pill">${esc(phaseLabel)}</span>`,
          `<span class="pill">Envelopes: ${esc(cur)}${tot ? ' / ' + esc(tot) : ''}</span>`,
          `<span class="pill">Details: ${esc(progressObj.details_fetched || 0)}</span>`,
          `<span class="pill ok">PDFs Downloaded: ${esc(progressObj.documents_downloaded || 0)}</span>`,
          progressObj.documents_cached ? `<span class="pill">Already Vaulted: ${esc(progressObj.documents_cached)}</span>` : '',
        ].join('');
      } else {
        wrap.classList.add('hidden');
      }
      document.getElementById('globalLoader').classList.remove('hidden');
    }
    function hideLoader() {
      document.getElementById('globalLoader').classList.add('hidden');
      document.getElementById('loaderProgressWrap').classList.add('hidden');
    }
    let activeTab = 'docket';
    function switchTab(name) {
      activeTab = name;
      document.querySelectorAll('nav.tabs button').forEach(b => {
        const on = b.dataset.tab === name;
        b.classList.toggle('active', on);
        if (on) { b.setAttribute('aria-current', 'page'); } else { b.removeAttribute('aria-current'); }
      });
      ['docket','drafts','contacts','decisions','accounts'].forEach(t => {
        document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
      });
      if (name === 'accounts') {
        loadSummary().catch(() => {});
        loadBrowsers().catch(() => {});
      }
    }
    function esc(s) {
      return String(s == null ? '' : s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
    }
    function statusClass(st) {
      const l = (st || '').toLowerCase();
      if (l.includes('reject') || l.includes('return') || l.includes('fail')) return 'st-urgent';
      if (l.includes('accept') || l.includes('receipt') || l.includes('served') || l.includes('review')) return 'st-ok';
      return 'st-pending';
    }

    async function api(path, opts) {
      const r = await fetch(path, opts);
      const txt = await r.text();
      try {
        return JSON.parse(txt);
      } catch (e) {
        return { ok: false, error: `HTTP ${r.status}: ${txt.slice(0, 180)}` };
      }
    }

    async function loadSummary() {
      const d = await api('/api/v1/summary');
      const s = d.vault_stats || {};
      const cards = [
        ['Envelopes', s.envelopes || 0, ''],
        ['Urgent / Rejected', s.urgent_envelopes || 0, 'urgent'],
        ['Accepted / Served', s.accepted_envelopes || 0, ''],
        ['Drafts', s.drafts || 0, 'cyan'],
        ['Conformed Docs', s.documents || 0, 'cyan'],
        ['OCR Pages Indexed', s.indexed_pages || 0, ''],
        ['Service Contacts', s.service_contacts || 0, ''],
        ['Templates', s.templates || 0, ''],
      ];
      document.getElementById('statsGrid').innerHTML = cards.map(([l,v,c]) =>
        `<div class="stat-card ${c}"><div class="lbl">${esc(l)}</div><div class="val">${esc(v)}</div></div>`
      ).join('');

      const portalsSel = document.getElementById('accPortal');
      if (portalsSel.options.length === 0 && d.portals) {
        d.portals.forEach(p => {
          const opt = document.createElement('option');
          opt.value = p.code;
          opt.textContent = `${p.state} — ${p.name}`;
          portalsSel.appendChild(opt);
        });
      }

      const h = d.hosting || {};
      const badge = document.getElementById('hostingBadge');
      badge.textContent = h.intranet_enabled ? 'INTRANET (LAN)' : 'LOCAL ONLY';
      badge.className = 'pill ' + (h.intranet_enabled ? 'warn' : 'ok');

      const cs = d.connect_state || {};
      const acctRows = (d.accounts || []).slice();
      const pendingAlias = cs.running ? (cs.alias || 'default') : '';
      const hasPendingInList = pendingAlias && acctRows.some(a => a.alias === pendingAlias);
      const renderedRows = acctRows.map(a => {
        const isConnecting = cs.running && a.alias === pendingAlias;
        const sessPill = isConnecting
          ? '<span class="pill warn">Waiting for Sign-In…</span>'
          : ((a.has_cookies && (a.user_id || a.email || a.has_jwt))
            ? '<span class="pill ok">Verified Session</span>'
            : '<span class="pill warn">Needs Sign-In</span>');
        const userDetail = isConnecting
          ? `<span style="color:var(--gold);">${esc(cs.stage || 'Waiting for Tyler Tech sign-in in your browser…')}</span>`
          : `${esc(a.full_name || a.email || '—')}<br><span style="color:var(--muted);font-size:11px;">${esc(a.firm_name || '')}</span>`;
        return `<tr><td><strong>${esc(a.alias)}</strong></td><td>${esc(a.portal_name || a.portal_code)}</td><td>${userDetail}</td><td>${sessPill}</td><td>${a.research_url ? `<a href="${esc(a.research_url)}" target="_blank">Open re:Search</a>` : '—'}</td><td><button class="danger" style="padding:4px 9px;font-size:11px;" onclick="removeAccount('${esc(a.alias)}')">Remove</button></td></tr>`;
      });
      if (cs.running && !hasPendingInList) {
        renderedRows.unshift(
          `<tr style="background:rgba(212,168,83,0.08);"><td><strong>${esc(pendingAlias)}</strong></td><td>${esc(cs.portal_name || cs.portal || 'california')}</td><td><span style="color:var(--gold);">${esc(cs.stage || 'Waiting for Tyler Tech sign-in in your browser…')}</span></td><td><span class="pill warn">Waiting for Sign-In…</span></td><td>—</td><td><span style="color:var(--muted);font-size:11px;">Connecting…</span></td></tr>`
        );
      }
      document.getElementById('accountsList').innerHTML = renderedRows.length
        ? '<table><thead><tr><th>Alias</th><th>Portal</th><th>User / Firm</th><th>Session</th><th>re:Search</th><th>Actions</th></tr></thead><tbody>' +
          renderedRows.join('') + '</tbody></table>'
        : '<p style="color:var(--muted);font-size:13px;">No Tyler Tech accounts connected yet. Select your browser &amp; state portal above and click <strong>Connect via Live Google Chrome</strong>.</p>';

      if (cs.running && !connectPollTimer) {
        showLoader(cs.stage || 'Waiting for Tyler Tech sign-in in your browser...');
        connectPollTimer = setInterval(pollConnectJob, 1500);
      }
      const ss = d.sync_state || {};
      if (ss.running && !syncPollTimer) {
        showLoader(ss.stage || 'Syncing Tyler Tech docket...', ss);
        syncPollTimer = setInterval(pollSyncJob, 1200);
      }

      document.getElementById('hostingPanel').innerHTML = `
        <p style="font-size:13px;color:var(--muted);margin-top:0;">${esc((h.connect_instructions || {}).summary || '')}</p>
        <div class="row">
          <span class="pill">Canonical: ${esc(h.canonical_url || 'https://roshi.tyler.local/')}</span>
          <span class="pill">Token: ${esc(h.token_preview || 'Not generated')}</span>
          <button onclick="toggleHosting('${h.intranet_enabled ? 'disable_intranet' : 'enable_intranet'}')">${h.intranet_enabled ? 'Switch to Local Only' : 'Enable Intranet (LAN)'}</button>
          <button onclick="toggleHosting('rotate_token')">Rotate Bearer Token</button>
        </div>`;

      const pol = d.policy || {};
      const hb = d.heartbeat || {};
      document.getElementById('policyPanel').innerHTML = `
        <div class="row">
          <span class="pill ${pol.locked ? 'warn' : 'ok'}">Policy: ${pol.locked ? 'CLI LOCKED' : 'Unlocked'}</span>
          <span class="pill ${pol.draft_only_mode ? 'warn' : ''}">Draft-Only Mode: ${pol.draft_only_mode ? 'ON' : 'OFF'}</span>
          <span class="pill">Max Envelope Fee Cap: $${esc(pol.max_envelope_fee_usd)}</span>
          <span class="pill">Heartbeat: ${hb.running ? 'Running' : 'Idle'} (${esc((hb.config || {}).mode || 'http_with_playwright_fallback')})</span>
        </div>`;
    }

    async function loadDocket() {
      const q = encodeURIComponent(document.getElementById('searchQuery').value || '');
      const st = encodeURIComponent(document.getElementById('statusFilter').value || '');
      const d = await api(`/api/v1/envelopes?q=${q}&status=${st}`);
      const rows = d.envelopes || [];
      document.getElementById('docketCount').textContent = `${rows.length} shown`;
      document.getElementById('envelopesBody').innerHTML = rows.length ? rows.map(e => `
        <tr>
          <td><strong>#${esc(e.envelope_id)}</strong>${e.is_copy_enabled ? '<br><span class="pill warn" style="font-size:10px;padding:1px 6px;">Copy Refile Ready</span>' : ''}</td>
          <td><strong>${esc((e.portal_code || '').toUpperCase())}</strong><br><span style="color:var(--muted);font-size:12px;">${esc(e.location_description || e.location)}</span></td>
          <td><strong>${esc(e.case_number || 'Initial Filing')}</strong><br><span style="color:var(--muted);font-size:12px;">${esc(e.case_style || '')}</span>${e.reject_reason ? `<div class="clerk-box"><strong>Clerk / Reviewer Comment:</strong> ${esc(e.reject_reason)}</div>` : ''}</td>
          <td><span class="status-badge ${statusClass(e.status)}">${esc(e.status)}</span></td>
          <td>${esc(e.submission_date || e.created_at || '—')}</td>
          <td>${e.waiver_selected ? '<span class="pill ok">Waiver</span>' : (e.fees_total != null ? '$' + Number(e.fees_total).toFixed(2) : '—')}<br><span style="color:var(--muted);font-size:11px;">${esc(e.document_count || 0)} vaulted docs</span></td>
        </tr>`).join('') : '<tr><td colspan="6" style="color:var(--muted);text-align:center;padding:24px;">No envelopes vaulted yet. Connect an account and click <strong>Sync Docket</strong>.</td></tr>';
    }

    async function loadExtras() {
      const d = await api('/api/v1/extras');
      document.getElementById('draftsBody').innerHTML = (d.drafts || []).map(x =>
        `<tr><td>#${esc(x.draft_id)}</td><td>${esc(x.portal_code)}</td><td>${esc(x.location_description)}</td><td>${esc(x.case_number)}</td><td>${esc(x.case_style)}</td><td>${esc(x.created_at)}</td></tr>`
      ).join('') || '<tr><td colspan="6" style="color:var(--muted);">No drafts synced.</td></tr>';
      document.getElementById('templatesBody').innerHTML = (d.templates || []).map(x =>
        `<tr><td><strong>${esc(x.name)}</strong></td><td>${x.is_favorite ? '★' : ''}</td><td>${esc(x.location_description)}</td><td>${esc(x.case_category_description)} / ${esc(x.case_type_description)}</td></tr>`
      ).join('') || '<tr><td colspan="4" style="color:var(--muted);">No templates synced.</td></tr>';
      document.getElementById('contactsBody').innerHTML = (d.service_contacts || []).map(x =>
        `<tr><td>${esc(x.formatted_name)}</td><td>${esc(x.email)}</td><td>${esc(x.firm_name)}</td><td>${x.ineligible_for_electronic_service ? 'Mail Only' : 'eService Eligible'}</td></tr>`
      ).join('') || '<tr><td colspan="4" style="color:var(--muted);">No service contacts synced.</td></tr>';
      document.getElementById('paymentsBody').innerHTML = (d.payment_accounts || []).map(x =>
        `<tr><td><strong>${esc(x.name)}</strong></td><td>${x.is_waiver ? 'Fee Waiver' : esc(x.type)}</td><td>${x.card_last4 ? '**** ' + esc(x.card_last4) : esc(x.waiver_type || '—')}</td><td>${x.is_active ? 'Active' : 'Inactive'}</td></tr>`
      ).join('') || '<tr><td colspan="4" style="color:var(--muted);">No payment accounts synced.</td></tr>';
    }

    let syncPollTimer = null;
    let syncPollTicks = 0;

    function showSyncBanner(html) {
      const el = document.getElementById('syncFeedback');
      el.innerHTML = html;
      el.classList.remove('hidden');
    }

    async function pollSyncJob() {
      syncPollTicks += 1;
      try {
        const st = await api('/api/v1/sync/status');
        if (st.running) {
          showLoader(st.stage || 'Syncing Tyler Tech docket...', st);
          if (syncPollTicks % 2 === 0) {
            await Promise.all([loadSummary(), loadDocket()]);
          }
          return;
        }
        if (syncPollTimer) { clearInterval(syncPollTimer); syncPollTimer = null; }
        hideLoader();
        const res = st.result || {};
        if (st.status === 'error' || st.error || res.error) {
          const msg = st.error || res.error || 'Unknown sync error';
          showSyncBanner(`<div class="clerk-box" style="display:flex;justify-content:space-between;align-items:center;gap:12px;"><div><strong>Docket Sync Failed:</strong> ${esc(msg)}</div><button style="padding:4px 9px;font-size:11px;" onclick="document.getElementById('syncFeedback').classList.add('hidden')">Dismiss</button></div>`);
        } else {
          const ex = res.extras_synced || {};
          showSyncBanner(`<div class="card" style="margin:0;padding:12px 14px;border-color:rgba(52,211,153,0.45);background:rgba(52,211,153,0.08);display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;"><div><strong style="color:var(--ok);">Docket Sync Complete:</strong> ${esc(res.envelopes_synced || 0)} envelopes (${esc(res.details_fetched || 0)} with clerk details) · ${esc(res.documents_downloaded || 0)} new file-stamped PDFs downloaded${res.documents_cached ? ' (' + esc(res.documents_cached) + ' already vaulted)' : ''} · ${esc(ex.drafts || 0)} drafts · ${esc(ex.payment_accounts || 0)} payment/waiver accounts · ${esc(ex.templates || 0)} templates.</div><button style="padding:4px 9px;font-size:11px;" onclick="document.getElementById('syncFeedback').classList.add('hidden')">Dismiss</button></div>`);
        }
        await Promise.all([loadSummary(), loadDocket(), loadExtras()]);
      } catch (e) {
        // Keep retrying briefly on transient fetch blip
      }
    }

    async function triggerSync() {
      document.getElementById('syncFeedback').classList.add('hidden');
      syncPollTicks = 0;
      showLoader('Starting Tyler Tech case history & file-stamped PDF sync...', { phase: 'history', envelopes_synced: 0, envelopes_total: 0, details_fetched: 0, documents_downloaded: 0 });
      try {
        const res = await api('/api/v1/sync', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ async: true }) });
        if (res.running || res.status === 'running') {
          if (syncPollTimer) clearInterval(syncPollTimer);
          syncPollTimer = setInterval(pollSyncJob, 1200);
          return;
        }
        hideLoader();
        if (res.error) {
          showSyncBanner(`<div class="clerk-box"><strong>Docket Sync Failed:</strong> ${esc(res.error)}</div>`);
        }
        await Promise.all([loadSummary(), loadDocket(), loadExtras()]);
      } catch (e) {
        hideLoader();
        showSyncBanner(`<div class="clerk-box"><strong>Docket Sync Failed:</strong> ${esc(e && e.message ? e.message : e)}</div>`);
      }
    }
    let browserState = { browsers: [], preferred_browser: 'chrome', effective_browser: 'chrome' };
    let pollTimer = null;

    function renderBrowserCards() {
      const container = document.getElementById('browserCards');
      const callout = document.getElementById('browserCallout');
      const btn = document.getElementById('connectLiveBtn');
      const list = browserState.browsers || [];
      const activeId = browserState.effective_browser || 'chrome';
      const activeObj = list.find(b => b.id === activeId) || list[0] || { id: 'chrome', name: 'Google Chrome', live_attach_ready: false, running: false, remote_debugging_url: 'chrome://inspect/#remote-debugging' };

      btn.textContent = `Connect via Live ${activeObj.name}`;
      container.innerHTML = list.map(b => {
        const isAct = b.id === activeObj.id;
        return `<label onclick="selectBrowser('${esc(b.id)}')" style="cursor:pointer;display:flex;flex-direction:column;gap:4px;padding:10px 14px;border-radius:10px;min-width:190px;background:${isAct ? 'rgba(212,168,83,0.14)' : 'var(--panel-2)'};border:1px solid ${isAct ? 'var(--gold)' : 'rgba(148,163,184,0.22)'};">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <strong>${esc(b.name)}</strong>
            ${isAct ? '<span class="pill" style="padding:1px 7px;font-size:10px;border-color:var(--gold);color:var(--gold);">✓ Active</span>' : ''}
          </div>
          <div style="font-size:11px;color:${b.live_attach_ready ? 'var(--ok)' : 'var(--muted)'};">
            ${b.live_attach_ready ? '● Live Profile Ready' : (b.running ? '○ Open — Enable Remote Debugging' : '○ Closed — Will Auto-Spawn')}
          </div>
        </label>`;
      }).join('');

      if (activeObj.live_attach_ready) {
        callout.innerHTML = `<strong style="color:var(--ok);">Live ${esc(activeObj.name)} Ready:</strong> Click <strong>Connect via Live ${esc(activeObj.name)}</strong> to attach directly to your signed-in profile (approve Chrome's native Allow dialog once).`;
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      } else {
        callout.innerHTML = `<div><strong>Using your real ${esc(activeObj.name)} profile:</strong> If ${esc(activeObj.name)} is closed, clicking Connect will automatically spawn it onto your Tyler Tech portal. To allow direct profile attachment, toggle Remote Debugging on <code>${esc(activeObj.remote_debugging_url)}</code>:</div>
          <div class="row" style="margin:8px 0 0;">
            <button onclick="openRemoteDebug('${esc(activeObj.id)}')">Open ${esc(activeObj.remote_debugging_url)} in ${esc(activeObj.name)}</button>
            <button onclick="navigator.clipboard && navigator.clipboard.writeText('${esc(activeObj.remote_debugging_url)}')">Copy URL</button>
            <button onclick="loadBrowsers()">Check Again</button>
          </div>`;
        if (!pollTimer) { pollTimer = setInterval(loadBrowsers, 2000); }
      }
    }

    function selectBrowser(bid) {
      browserState.preferred_browser = bid;
      browserState.effective_browser = bid;
      renderBrowserCards(); // Synchronous 0ms update!
      api('/api/v1/auth/browser', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ browser: bid }) }).catch(() => {});
    }

    async function loadBrowsers() {
      try {
        browserState = await api('/api/v1/auth/browsers');
        renderBrowserCards();
      } catch (e) {}
    }

    async function openRemoteDebug(bid) {
      await api('/api/v1/auth/open-remote-debugging', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ browser: bid, force_open: true }) });
      setTimeout(loadBrowsers, 1200);
    }

    async function removeAccount(alias) {
      if (!confirm(`Remove local Tyler Tech account "${alias}"? (Your vaulted court PDFs are never deleted.)`)) return;
      await api('/api/v1/accounts/remove', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ account: alias }) });
      await loadSummary();
    }

    let connectPollTimer = null;

    async function pollConnectJob() {
      const fb = document.getElementById('connectFeedback');
      try {
        const st = await api('/api/v1/accounts/connect/status');
        if (st.running) {
          showLoader(st.stage || 'Waiting for Tyler Tech sign-in in your browser...');
          await loadSummary();
          return;
        }
        if (connectPollTimer) { clearInterval(connectPollTimer); connectPollTimer = null; }
        hideLoader();
        const res = st.result || {};
        if (res.authenticated) {
          fb.innerHTML = `<span class="pill ok">Connected &amp; verified: ${esc((res.account || {}).full_name || (res.account || {}).email || res.alias)}</span>`;
        } else if (res.message || res.error) {
          fb.innerHTML = `<div class="clerk-box"><strong>Sign-In Not Completed:</strong> ${esc(res.message || res.error)}</div>`;
        }
        await Promise.all([loadSummary(), loadBrowsers()]);
      } catch (e) {
        await loadSummary();
      }
    }

    async function connectBrowserAccount(mode) {
      const bid = browserState.effective_browser || 'chrome';
      const fb = document.getElementById('connectFeedback');
      fb.innerHTML = '';
      showLoader(mode === 'dedicated'
        ? 'Opening dedicated browser sign-in window...'
        : `Attaching to your live ${bid} profile (spawning browser if closed)...`);
      try {
        const startRes = await api('/api/v1/accounts/connect', {
          method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify({
            account: document.getElementById('accAlias').value || 'default',
            portal: document.getElementById('accPortal').value || 'california',
            browser_id: bid,
            mode: mode || 'live',
            async: true,
          })
        });
        if (startRes.running || startRes.status === 'running') {
          if (connectPollTimer) clearInterval(connectPollTimer);
          connectPollTimer = setInterval(pollConnectJob, 1500);
          await loadSummary(); // Immediately show the live "Waiting for Sign-In..." row on the Accounts table!
          return;
        }
        hideLoader();
        if (startRes.authenticated) {
          fb.innerHTML = `<span class="pill ok">Connected &amp; verified: ${esc((startRes.account || {}).full_name || (startRes.account || {}).email || startRes.alias)}</span>`;
        } else {
          fb.innerHTML = `<div class="clerk-box"><strong>Sign-In Not Completed:</strong> ${esc(startRes.message || startRes.error || 'Unauthorized — no account was added.')}</div>`;
        }
        await Promise.all([loadSummary(), loadBrowsers()]);
      } catch (e) {
        hideLoader();
        await loadSummary();
      }
    }
    async function savePrivateCredentials() {
      const res = await api('/api/v1/accounts/credentials', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({
          account: document.getElementById('accAlias').value || 'default',
          portal: document.getElementById('accPortal').value || 'california',
          email: document.getElementById('accEmail').value || '',
          password: document.getElementById('accPassword').value || '',
        })
      });
      document.getElementById('accPassword').value = '';
      alert(res.ok ? 'Credentials encrypted locally with DPAPI / 0600 vault.' : (res.error || 'Failed.'));
      await loadSummary();
    }
    async function toggleHosting(action) {
      await api('/api/v1/hosting', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action }) });
      await loadSummary();
    }
    async function runDecisionsSearch() {
      const q = document.getElementById('decQuery').value.trim();
      if (!q) return;
      showLoader('Running local calibrated Decisions search across converted court pages...');
      try {
        const d = await api('/api/v1/decisions', {
          method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify({ query: q, case_number: document.getElementById('decCase').value.trim() })
        });
        const hits = d.results || d.matches || [];
        document.getElementById('decResults').innerHTML = hits.length
          ? hits.map(h => `<div class="card" style="background:var(--panel-2);"><strong>Case ${esc(h.case_number)} · Envelope #${esc(h.envelope_id || h.order_id)} · Page ${esc(h.page_number)}</strong><p style="font-size:13px;margin:6px 0 0;">${esc(h.evidence || h.snippet || '')}</p></div>`).join('')
          : `<p style="color:var(--muted);font-size:13px;">${esc(d.message || 'No matching pages indexed yet. Run PDF-to-Markdown OCR first.')}</p>`;
      } finally { hideLoader(); }
    }
    async function startBatchOcr() {
      const profile = document.getElementById('ocrProfile').value;
      const res = await api('/api/v1/ocr/start', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ resource_profile: profile }) });
      document.getElementById('ocrStatus').textContent = res.status || 'started';
    }
    async function cancelBatchOcr() {
      const res = await api('/api/v1/ocr/cancel', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
      document.getElementById('ocrStatus').textContent = res.status || 'cancelled';
    }
    async function checkAppInstall() {
      if (!isCanonicalOrigin()) return;
      const st = await api('/api/v1/app/status');
      if (!st.installed && !st.dismissed) {
        document.getElementById('installModal').classList.remove('hidden');
        document.getElementById('installAppBtn').classList.remove('hidden');
      }
    }
    async function installDesktopApp() {
      if (deferredPrompt) { deferredPrompt.prompt(); deferredPrompt = null; }
      await api('/api/v1/app/install', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
      document.getElementById('installModal').classList.add('hidden');
      document.getElementById('installAppBtn').classList.add('hidden');
    }
    async function dismissInstallModal() {
      await api('/api/v1/app/dismiss-install', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
      document.getElementById('installModal').classList.add('hidden');
    }

    (function syncDashboardDocumentLocale() {
      try {
        const raw = (Array.isArray(navigator.languages) && navigator.languages[0]) || navigator.language || 'en';
        const base = (typeof Intl !== 'undefined' && Intl.Locale) ? new Intl.Locale(raw).language : String(raw).split('-')[0];
        const clean = (base || 'en').toLowerCase();
        document.documentElement.lang = clean;
        document.documentElement.dir = (clean === 'ar' || clean === 'he') ? 'rtl' : 'ltr';
      } catch (_) {}
    })();

    (async () => {
      await Promise.all([loadSummary(), loadDocket(), loadExtras(), loadBrowsers(), checkAppInstall()]);
      // Keep Accounts & live connect state fresh automatically (even while waiting or connecting from CLI/MCP)
      const st = await api('/api/v1/accounts/connect/status').catch(() => ({}));
      if (st && st.running) {
        connectPollTimer = setInterval(pollConnectJob, 1500);
        pollConnectJob();
      }
      setInterval(() => {
        if (!document.hidden && !connectPollTimer) {
          loadSummary().catch(() => {});
        }
      }, 2500);
    })();
  </script>
</body>
</html>
"""


class DashboardServer:
    """Thread-safe local HTTP server for Roshi's Tyler Tech MCP Court-Clerk Dashboard."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        store: AccountStore | None = None,
        vault: DocketVault | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.store = store or AccountStore()
        self.vault = vault or DocketVault()
        self.policy_store = PolicyStore(self.store.config_dir)
        self.rule_store = WatchRuleStore(self.store.config_dir)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._ocr_cancel = threading.Event()
        self._ocr_state: dict[str, Any] = {"running": False}
        self._connect_state: dict[str, Any] = {"running": False, "stage": "", "result": None}
        self._sync_state: dict[str, Any] = {
            "running": False,
            "status": "idle",
            "phase": "",
            "stage": "",
            "envelopes_total": 0,
            "envelopes_synced": 0,
            "details_fetched": 0,
            "documents_downloaded": 0,
            "documents_cached": 0,
            "result": None,
            "error": "",
        }

    def is_running(self) -> bool:
        return bool(self._httpd is not None and self._thread is not None and self._thread.is_alive())

    def status(self) -> dict[str, Any]:
        return {
            "running": self.is_running(),
            "canonical_url": f"{CANONICAL_URL}/",
            "canonical_hostname": CANONICAL_HOSTNAME,
            "port": self.port,
            "hosting": get_hosting_info(self.store.config_dir, port=self.port),
            "ocr": dict(self._ocr_state),
        }

    def start(self, *, background: bool = True) -> dict[str, Any]:
        if self.is_running():
            return self.status()
        hosting = get_hosting_info(self.store.config_dir, port=self.port)
        bind_host = "0.0.0.0" if hosting["intranet_enabled"] else self.host
        dash = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send_json(self, obj: Any, code: int = 200) -> None:
                raw = json.dumps(obj, default=str).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_bytes(self, data: bytes, ctype: str, code: int = 200) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _check_auth(self) -> bool:
                client_ip = self.client_address[0] if self.client_address else ""
                if is_loopback_request(client_ip, self.headers):
                    return True
                hinfo = get_hosting_info(dash.store.config_dir, port=dash.port)
                if not hinfo["intranet_enabled"]:
                    self._send_json({"error": "Local-only mode active; LAN requests blocked."}, 403)
                    return False
                if hinfo["auth_required"]:
                    expected = get_effective_bearer_token(dash.store.config_dir)
                    if not verify_bearer_token(self.headers.get("Authorization", ""), expected):
                        self._send_json({"error": "Unauthorized — Bearer token required for LAN access."}, 401)
                        return False
                return True

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    val = json.loads(raw.decode("utf-8"))
                    return val if isinstance(val, dict) else {}
                except Exception:
                    return {}

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/api/v1/health":
                    self._send_json({"status": "ok", "service": SERVICE_ID, "version": __version__, "canonical_url": f"{CANONICAL_URL}/"})
                    return
                if not self._check_auth():
                    return

                get_heartbeat_singleton().record_activity()

                if path == "/" or path == "/index.html":
                    self._send_bytes(DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if path == "/manifest.webmanifest":
                    self._send_json(_build_manifest_json())
                    return
                if path == "/sw.js":
                    self._send_bytes(_SERVICE_WORKER_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                    return
                if path.startswith("/assets/"):
                    fname = Path(path[len("/assets/"):]).name
                    fpath = ASSETS_DIR / fname
                    if fpath.is_file():
                        ctype, _ = mimetypes.guess_type(str(fpath))
                        self._send_bytes(fpath.read_bytes(), ctype or "application/octet-stream")
                        return
                    self._send_json({"error": "Asset not found"}, 404)
                    return
                if path == "/api/v1/summary":
                    self._send_json(
                        {
                            "service": SERVICE_ID,
                            "name": SERVICE_NAME,
                            "version": __version__,
                            "canonical_url": f"{CANONICAL_URL}/",
                            "accounts": [a.safe_dict() for a in dash.store.list_accounts()],
                            "connect_state": dict(dash._connect_state),
                            "sync_state": dict(dash._sync_state),
                            "portals": [p.to_dict() for p in TYLER_PORTALS.values()],
                            "vault_stats": dash.vault.stats(),
                            "policy": dash.policy_store.load().to_dict(),
                            "hosting": get_hosting_info(dash.store.config_dir, port=dash.port),
                            "heartbeat": get_heartbeat_singleton().status(),
                            "ecosystem": ecosystem_status(),
                            "resources": resource_snapshot(),
                        }
                    )
                    return
                if path == "/api/v1/envelopes":
                    q = (qs.get("q") or [""])[0].strip()
                    st = (qs.get("status") or [""])[0].strip()
                    if q:
                        rows = dash.vault.search_docket(q, limit=100)
                    else:
                        rows = dash.vault.list_envelopes(status=st, limit=150)
                    self._send_json({"envelopes": rows})
                    return
                if path == "/api/v1/extras":
                    self._send_json(
                        {
                            "drafts": dash.vault.list_drafts(),
                            "templates": dash.vault.list_templates(),
                            "bookmarks": dash.vault.list_bookmarks(),
                            "service_contacts": dash.vault.list_service_contacts(),
                            "payment_accounts": dash.vault.list_payment_accounts(),
                        }
                    )
                    return
                if path == "/api/v1/hosting":
                    self._send_json(get_hosting_info(dash.store.config_dir, port=dash.port))
                    return
                if path == "/api/v1/auth/browsers":
                    self._send_json(discover_system_browsers(dash.store.config_dir))
                    return
                if path == "/api/v1/accounts/connect/status":
                    self._send_json(dict(dash._connect_state))
                    return
                if path == "/api/v1/sync/status":
                    self._send_json(dict(dash._sync_state))
                    return
                if path == "/api/v1/app/status":
                    self._send_json(get_app_status(state_dir=dash.store.config_dir))
                    return
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                body = self._read_json()
                client_ip = self.client_address[0] if self.client_address else ""
                is_local = is_loopback_request(client_ip, self.headers)

                get_heartbeat_singleton().record_activity()

                if path == "/api/v1/hosting":
                    try:
                        res = handle_hosting_action(
                            action=str(body.get("action") or "status"),
                            require_auth=bool(body.get("require_auth", True)),
                            state_dir=dash.store.config_dir,
                            port=dash.port,
                        )
                        self._send_json(res)
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, 400)
                    return
                if path == "/api/v1/hosting/reveal-token":
                    try:
                        self._send_json(reveal_bearer_token(dash.store.config_dir, client_ip=client_ip, headers=self.headers, port=dash.port))
                    except PermissionError as exc:
                        self._send_json({"error": str(exc)}, 403)
                    return
                if path == "/api/v1/app/install":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    self._send_json(install_local_desktop_app(state_dir=dash.store.config_dir, port=dash.port))
                    return
                if path == "/api/v1/app/dismiss-install":
                    self._send_json(dismiss_app_install_prompt(state_dir=dash.store.config_dir))
                    return
                if path == "/api/v1/app/open":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    self._send_json(open_dashboard_window(state_dir=dash.store.config_dir, port=dash.port))
                    return
                if path == "/api/v1/accounts/credentials":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    email = str(body.get("email") or "").strip()
                    password = str(body.get("password") or "")
                    if not email or not password:
                        self._send_json({"ok": False, "error": "Email and password required."}, 400)
                        return
                    prof = dash.store.save_credentials(
                        str(body.get("account") or "default"),
                        email,
                        password,
                        portal=str(body.get("portal") or "california"),
                    )
                    self._send_json({"ok": True, "account": prof.safe_dict()})
                    return
                if path == "/api/v1/auth/browser":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    try:
                        saved = save_preferred_browser(str(body.get("browser") or "chrome"), dash.store.config_dir)
                        self._send_json({"ok": True, "preferred_browser": saved, **discover_system_browsers(dash.store.config_dir)})
                    except Exception as exc:
                        self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                if path == "/api/v1/auth/open-remote-debugging":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    bid = str(body.get("browser") or "chrome")
                    self._send_json(open_remote_debugging_setup(bid, force_open=bool(body.get("force_open", False))))
                    return
                if path == "/api/v1/auth/focus-browser":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    bid = str(body.get("browser") or "chrome")
                    self._send_json({"focused": bring_browser_window_to_front(bid), "browser": bid})
                    return
                if path == "/api/v1/bridge/execute":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    act = str(body.get("action") or "connect")
                    if act == "connect":
                        res = dash.store.login_via_browser(
                            str(body.get("account") or "default"),
                            portal=str(body.get("portal") or "california"),
                            portal_url=str(body.get("portal_url") or ""),
                            browser_id=str(body.get("browser_id") or ""),
                            mode=str(body.get("mode") or "live"),
                        )
                        self._send_json(res)
                    else:
                        self._send_json({"error": f"Unknown bridge action: {act!r}"}, 400)
                    return
                if path == "/api/v1/accounts/remove":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    alias = str(body.get("account") or "").strip()
                    if not alias:
                        self._send_json({"ok": False, "error": "account required"}, 400)
                        return
                    self._send_json({"ok": dash.store.remove_account(alias), "account": alias})
                    return
                if path == "/api/v1/accounts/connect":
                    if not is_local:
                        self._send_json({"error": "Local loopback only"}, 403)
                        return
                    if bool(body.get("async", False)):
                        if dash._connect_state.get("running"):
                            self._send_json(dict(dash._connect_state))
                            return
                        acc = str(body.get("account") or "default")
                        portal_arg = str(body.get("portal") or "california")
                        preset = TYLER_PORTALS.get(portal_arg.lower())
                        portal_label = f"{preset.state} — {preset.name}" if preset else portal_arg
                        bid_arg = str(body.get("browser_id") or "")
                        mode_arg = str(body.get("mode") or "live")
                        use_creds = bool(body.get("use_stored_credentials", False))
                        dash._connect_state = {
                            "running": True,
                            "status": "running",
                            "alias": acc,
                            "portal": portal_arg,
                            "portal_name": portal_label,
                            "browser_id": bid_arg or "chrome",
                            "stage": f"Waiting for Tyler Tech sign-in in {bid_arg or 'Google Chrome'}…",
                            "result": None,
                        }

                        def _run_connect() -> None:
                            try:
                                r = dash.store.login_via_browser(
                                    acc,
                                    portal=portal_arg,
                                    browser_id=bid_arg,
                                    mode=mode_arg,
                                    headless=False,
                                    use_stored_credentials=use_creds,
                                )
                                dash._connect_state = {
                                    "running": False,
                                    "status": "done",
                                    "alias": acc,
                                    "portal": portal_arg,
                                    "portal_name": portal_label,
                                    "browser_id": bid_arg or "chrome",
                                    "stage": "",
                                    "result": r,
                                }
                            except Exception as exc:
                                dash._connect_state = {
                                    "running": False,
                                    "status": "error",
                                    "alias": acc,
                                    "portal": portal_arg,
                                    "portal_name": portal_label,
                                    "browser_id": bid_arg or "chrome",
                                    "stage": "",
                                    "result": {"authenticated": False, "error": str(exc)},
                                }

                        threading.Thread(target=_run_connect, name="roshi-tyler-connect", daemon=True).start()
                        self._send_json(dict(dash._connect_state))
                        return
                    try:
                        res = dash.store.login_via_browser(
                            str(body.get("account") or "default"),
                            portal=str(body.get("portal") or "california"),
                            browser_id=str(body.get("browser_id") or ""),
                            mode=str(body.get("mode") or "live"),
                            headless=False,
                            use_stored_credentials=bool(body.get("use_stored_credentials", False)),
                        )
                        self._send_json(res)
                    except Exception as exc:
                        self._send_json({"authenticated": False, "error": str(exc)}, 500)
                    return
                if path == "/api/v1/sync":
                    acct_arg = str(body.get("account") or "")
                    if bool(body.get("async", False)):
                        if dash._sync_state.get("running"):
                            self._send_json(dict(dash._sync_state))
                            return
                        dash._sync_state = {
                            "running": True,
                            "status": "running",
                            "phase": "history",
                            "stage": "Connecting to Tyler Tech & fetching case history...",
                            "envelopes_total": 0,
                            "envelopes_synced": 0,
                            "details_fetched": 0,
                            "documents_downloaded": 0,
                            "documents_cached": 0,
                            "result": None,
                            "error": "",
                        }

                        def _on_sync_progress(prog: dict[str, Any]) -> None:
                            dash._sync_state.update(
                                {
                                    "running": True,
                                    "status": "running",
                                    "phase": prog.get("phase", ""),
                                    "stage": prog.get("stage", ""),
                                    "envelopes_total": prog.get("envelopes_total", 0),
                                    "envelopes_synced": prog.get("envelopes_synced", 0),
                                    "details_fetched": prog.get("details_fetched", 0),
                                    "documents_downloaded": prog.get("documents_downloaded", 0),
                                    "documents_cached": prog.get("documents_cached", 0),
                                }
                            )

                        def _run_sync() -> None:
                            try:
                                r = sync_and_evaluate_watches(
                                    store=dash.store,
                                    vault=dash.vault,
                                    policy_store=dash.policy_store,
                                    rule_store=dash.rule_store,
                                    account=acct_arg,
                                    progress_cb=_on_sync_progress,
                                )
                                dash._sync_state = {
                                    "running": False,
                                    "status": "done",
                                    "phase": "done",
                                    "stage": "Sync complete",
                                    "envelopes_total": r.get("envelopes_synced", 0),
                                    "envelopes_synced": r.get("envelopes_synced", 0),
                                    "details_fetched": r.get("details_fetched", 0),
                                    "documents_downloaded": r.get("documents_downloaded", 0),
                                    "documents_cached": r.get("documents_cached", 0),
                                    "result": r,
                                    "error": "",
                                }
                            except Exception as exc:
                                dash._sync_state = {
                                    "running": False,
                                    "status": "error",
                                    "phase": "error",
                                    "stage": "",
                                    "envelopes_total": dash._sync_state.get("envelopes_total", 0),
                                    "envelopes_synced": dash._sync_state.get("envelopes_synced", 0),
                                    "details_fetched": dash._sync_state.get("details_fetched", 0),
                                    "documents_downloaded": dash._sync_state.get("documents_downloaded", 0),
                                    "documents_cached": dash._sync_state.get("documents_cached", 0),
                                    "result": None,
                                    "error": str(exc),
                                }

                        threading.Thread(target=_run_sync, name="roshi-tyler-sync", daemon=True).start()
                        self._send_json(dict(dash._sync_state))
                        return
                    try:
                        res = sync_and_evaluate_watches(
                            store=dash.store,
                            vault=dash.vault,
                            policy_store=dash.policy_store,
                            rule_store=dash.rule_store,
                            account=acct_arg,
                        )
                        self._send_json(res)
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, 500)
                    return
                if path == "/api/v1/decisions":
                    try:
                        res = decisions_search_documents(
                            dash.vault,
                            str(body.get("query") or ""),
                            case_number=str(body.get("case_number") or ""),
                        )
                        self._send_json(res)
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, 500)
                    return
                if path == "/api/v1/ocr/start":
                    if dash._ocr_state.get("running"):
                        self._send_json({"status": "already_running", "ocr": dash._ocr_state})
                        return
                    prof_name = normalize_profile(str(body.get("resource_profile") or "balanced"))
                    dash._ocr_cancel.clear()
                    dash._ocr_state = {"running": True, "profile": prof_name}

                    def _run_ocr() -> None:
                        try:
                            res = download_and_convert_vault_documents(
                                client=None,
                                vault=dash.vault,
                                policy_store=dash.policy_store,
                                download_missing=False,
                                convert_to_markdown=True,
                                resource_profile=prof_name,
                                cancel_event=dash._ocr_cancel,
                            )
                            dash._ocr_state = {"running": False, "profile": prof_name, "result": res}
                        except Exception as exc:
                            dash._ocr_state = {"running": False, "profile": prof_name, "error": str(exc)}

                    threading.Thread(target=_run_ocr, name="roshi-tyler-ocr", daemon=True).start()
                    self._send_json({"status": "started", "profile": prof_name, "budget": resolve_resource_budget(prof_name).to_dict()})
                    return
                if path == "/api/v1/ocr/cancel":
                    dash._ocr_cancel.set()
                    self._send_json({"status": "cancel_requested"})
                    return
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        from .hosting import LOCAL_HOSTNAME as _LAN_CANON_HOST, get_effective_bearer_token, load_hosting_config
        from .lan_share import wrap_handler_with_lan_share

        def _lan_state(_h: Any) -> dict[str, Any]:
            hc = load_hosting_config(self.store.config_dir)
            tok = str(get_effective_bearer_token(self.store.config_dir) or hc.get("bearer_token") or "").strip()
            return {
                "intranet_enabled": str(hc.get("mode") or "local_only") == "intranet" or bind_host in ("0.0.0.0", "::"),
                "require_auth": bool(hc.get("require_auth", True)),
                "bearer_token": tok,
                "port": int(self.port),
            }

        wrapped_handler = wrap_handler_with_lan_share(
            Handler,
            service_name="Roshi's Tyler Tech",
            local_hostname=_LAN_CANON_HOST,
            get_state_fn=_lan_state,
        )
        from .lan_share import bind_http_server_with_fallback

        self._httpd, actual_port, _fell_back = bind_http_server_with_fallback(
            ThreadingHTTPServer, bind_host, self.port, wrapped_handler
        )
        self.port = actual_port
        register_async(port=self.port, bind_host=bind_host, expected_exposure="intranet" if hosting["intranet_enabled"] else "local_only")
        self_heal_registration_async(port=self.port)
        if background:
            self._thread = threading.Thread(target=self._httpd.serve_forever, name="roshi-tyler-dashboard", daemon=True)
            self._thread.start()
            return self.status()
        self._httpd.serve_forever()
        return self.status()

    def stop(self) -> dict[str, Any]:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
            self._thread = None
        return self.status()


_DASHBOARD_SINGLETON: DashboardServer | None = None


def get_dashboard_singleton() -> DashboardServer:
    global _DASHBOARD_SINGLETON
    if _DASHBOARD_SINGLETON is None:
        _DASHBOARD_SINGLETON = DashboardServer()
    return _DASHBOARD_SINGLETON
