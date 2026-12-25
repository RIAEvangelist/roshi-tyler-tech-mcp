<!-- mcp-name: io.github.RIAEvangelist/roshi-tyler-tech-mcp -->

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/"><img src="assets/roshi-tyler-tech-mcp-header.png" alt="Roshi's Tyler Tech MCP — Multi-State Odyssey File &amp; Serve Court eFiling, eService, Clerk Rejection Monitor &amp; SHA-256 Conformed Vault" width="100%" /></a>
</p>

<h1 align="center">Roshi's Tyler Tech MCP</h1>

<p align="center">
  <strong>Multi-State Odyssey File &amp; Serve (<code>OfsEfsp</code>) · Court eFiling · eService · Copy-Envelope Refiling · Case Search · Service Contacts · Templates &amp; Fee Waivers · Clerk Rejection Monitor · Local PDF OCR &amp; Decisions Search · SHA-256 Conformed Vault</strong><br/>
  First-class local MCP server, standalone CLI, and localhost Court-Clerk Dashboard PWA for <strong>Hermes</strong>, <strong>OpenClaw</strong>, <strong>goose</strong>, <strong>Cline</strong>, <strong>VS Code</strong>, <strong>Antigravity</strong>, <strong>Claude Code</strong>, <strong>OpenAI Codex</strong>, and open-source AI stacks.
</p>

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/"><strong>Documentation Site</strong></a>
  &nbsp;&middot;&nbsp;
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/filing.html">Filing &amp; eService</a>
  &nbsp;&middot;&nbsp;
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/monitoring.html">Clerk Monitoring &amp; OCR</a>
  &nbsp;&middot;&nbsp;
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/tools.html">MCP Tools</a>
  &nbsp;&middot;&nbsp;
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/cli.html">CLI &amp; Hosts</a>
  &nbsp;&middot;&nbsp;
  <a href="https://riaevangelist.github.io/roshi-tyler-tech-mcp/security.html">Credential Vault &amp; Safety</a>
  &nbsp;&middot;&nbsp;
  <a href="https://github.com/RIAEvangelist/roshi-tyler-tech-mcp"><strong>GitHub Repository</strong></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-v0.1.3-d4a853?style=flat-square" alt="Version v0.1.3" />
  <img src="https://img.shields.io/badge/python-%3E%3D3.10-38bdf8?style=flat-square" alt="Python >=3.10" />
  <img src="https://img.shields.io/badge/MCP-2.x%20stdio%20%2B%20HTTP-0ea5e9?style=flat-square" alt="MCP 2.x stdio + HTTP" />
  <img src="https://img.shields.io/badge/hosts-Hermes%20%7C%20Antigravity%20%7C%20Claude%20%7C%20Codex%20%7C%20VS%20Code-1e293b?style=flat-square" alt="Hermes | Antigravity | Claude | Codex | VS Code" />
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-34d399?style=flat-square" alt="Windows | macOS | Linux" />
  <img src="https://img.shields.io/badge/license-MIT-d4a853?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <strong>Directories &amp; Registries:</strong>
  <a href="https://github.com/RIAEvangelist/roshi-tyler-tech-mcp">GitHub Repository</a>
  &nbsp;&middot;&nbsp;
  <a href="https://github.com/RIAEvangelist/roshi-tyler-tech-mcp/releases">GitHub Releases</a>
  &nbsp;&middot;&nbsp;
  <a href="https://pypi.org/project/roshi-tyler-tech-mcp/">PyPI</a>
  &nbsp;&middot;&nbsp;
  <a href="https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.RIAEvangelist/roshi-tyler-tech-mcp">Official MCP Registry</a>
  &nbsp;&middot;&nbsp;
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-tyler-tech-mcp">Glama Directory</a>
</p>

<p align="center">
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-tyler-tech-mcp">
    <img width="380" height="200" src="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-tyler-tech-mcp/badge" alt="Roshi's Tyler Tech MCP on Glama" />
  </a>
</p>

> **100% Local-First Software:** Installed and run locally on **your own machine, device, or private server** — never a cloud SaaS. All data, vaults, and credentials remain on hardware you control (defaults to `local_only`; optional Bearer-authenticated Intranet/LAN hosting is opt-in).

---

## First-Class Open-Source & Local AI Support

Roshi's Tyler Tech MCP is built to be **100% host-agnostic and local-first** — never locked into any single proprietary tool. Every capability works cleanly across:
- **Open-Source & Local Agents**: **Hermes**, **OpenClaw**, **goose**, **Cline**, **Continue**, local **Ollama / llama.cpp / vLLM** agent loops, and custom Python/Node/shell scripts via standard MCP (`stdio`), standalone CLI (`roshi-tyler-tech-cli`), or the localhost REST API (`https://roshi.tyler.local/api/v1/*`).
- **Desktop & IDE Coding Agents**: **Antigravity**, **OpenAI Codex CLI**, **Claude Code**, **VS Code / GitHub Copilot**, **Cursor**, and **Windsurf**.

---

## Why Roshi's Tyler Tech MCP?

Tyler Technologies' **Odyssey File & Serve** (`https://<state>.tylertech.cloud/OfsEfsp`) powers statewide and county court eFiling & eService across **21+ U.S. jurisdictions** — including **eFile California**, **eFileTexas**, **eFileIL**, **eFileGA**, **eFileIN**, **eFileNV**, **eFileWA**, **eFileNC**, **Maryland MDEC**, **Minnesota eFS**, **eFileMA**, **MiFILE**, **eFileDC**, and more. **Roshi's Tyler Tech MCP** brings full local automation, clerk-rejection monitoring, OCR intelligence, and draft-first guardrails to every Tyler portal:

- **Multi-State Portal Registry + Custom Portal URLs**: Manage accounts across California (`california.tylertech.cloud`), Texas (`efiletx.tylertech.cloud`), Illinois (`efileil.tylertech.cloud`), and 18+ additional state presets — or pass any custom `OfsEfsp` URL — all unified inside one local SQLite FTS5 vault and Court-Clerk Dashboard (`https://roshi.tyler.local/`).
- **Direct Fast `OfsEfsp` JSON API + Encrypted Multi-Account Vault**: Authenticates cleanly via interactive WS-Federation / Okta / reCAPTCHA browser sign-in (or optional DPAPI / `0600` encrypted credentials), capturing OWIN cookies + live `/api/auth/claims` JWTs to query `/api/filinghistory/filing/history`, `/api/envelope/details`, `/api/document/download`, `/api/case/search`, `/api/serviceContact/firm-public/get/`, `/api/template/filter/get/`, `/api/bookmark/filter/get/`, `/api/paymentaccount/all`, and `/api/config/location/extendedconfig/*`.
- **Full One Legal MCP Parity + Tyler-Native Extras**:
  - **10 Native Filing Statuses**: `Submitted`, `Under Review`, `Reviewed`, `Accepted`, `Receipted`, `Served`, `Rejected`, `Returned For Correction`, `Cancelled`, `Submission Failed`
  - **File-Stamped + Original Conformed Vault**: SHA-256 verified archival under `~/RoshiTylerTech/cases/<case>/envelopes/<id>/`
  - **Live Case Search, Master Service Contacts, Filing Templates, Bookmarks, Payment & Fee Waiver Accounts** (strictly masked last4)
  - **Copy Envelope Refiling**: Native Tyler `Copy Envelope` workflow for rejected or returned envelopes
  - **re:Search Portal Linking**: Auto-discovers each state's linked `re:Search` portal (`researchca.tylerhost.net`, `research.txcourts.gov`, etc.)
- **Draft-First Legal & Financial Guardrails**: Every filing/service tool defaults strictly to `mode="dry_run"` (validates PDFs, SHA-256, Tyler's 25 MB attachment / 35 MB envelope limits, and policy caps). Use `mode="save_draft", dry_run=False` to stage complete envelopes via Tyler's 6-step wizard and click **Save Draft And Exit** (**zero fees charged**). Live submission requires `mode="submit"`, `dry_run=False`, AND `confirm_submit=True` — and can be completely disabled via a **CLI-locked `draft_only_mode`** policy.
- **Local Court PDF-to-Markdown OCR & Calibrated Decisions Search**: Resource-safe GPU/CPU-capped OCR (`gentle` / `balanced` / `max` with OS CPU affinity, ONNXRuntime thread/spin caps, and RAM headroom gates) + 100% local calibrated Decisions-style search via **Roshi Model Manager** (`https://roshi.models.local/`), `llama.cpp`, `vLLM`, `Ollama`, or zero-model BM25 fallback.
- **Zero Vendor Lock-In & Roshi/TWiN Native**: Works across **Hermes**, **OpenClaw**, **goose**, **Cline**, **Continue**, **VS Code**, **Antigravity**, **Claude Code**, **OpenAI Codex**, and custom scripts. Auto-registers on-demand (`auto_start=False`) with **`roshi-server-manager-mcp`** (`https://roshi.servers.local/`) at `https://roshi.tyler.local/`, publishes alerts to **`roshi-agent-board-mcp`** (`https://roshi.board.local/`), and speaks urgent clerk rejections via **`roshi-speech-mcp`** (`https://roshi.speech.local/`).

---

## Quick Start (All AI Hosts & Local Stacks)

### 1. Zero-Touch MCP Config (Hermes, OpenClaw, goose, Cline, Antigravity, Claude Code, Codex)

```json
{
  "mcpServers": {
    "roshi-tyler-tech-mcp": {
      "command": "python",
      "args": ["C:/path/to/roshi-tyler-tech-mcp/bootstrap_mcp.py"]
    }
  }
}
```

### 2. Local Editable Install & Standalone CLI

```powershell
# Windows PowerShell
.\setup.ps1
.\tylertech-tool.ps1 doctor
.\tylertech-tool.ps1 portals
.\tylertech-tool.ps1 connect --account ca-main --portal california
.\tylertech-tool.ps1 sync --download-docs
.\tylertech-tool.ps1 open-dashboard
```

```bash
# macOS / Linux
./setup.sh
roshi-tyler-tech-cli doctor
roshi-tyler-tech-cli connect --account ca-main --portal california
roshi-tyler-tech-cli sync --download-docs
roshi-tyler-tech-cli open-dashboard
```

---

## MCP Tool Catalog (36 Tools)

| Category | Tools |
|---|---|
| **Diagnostics, Portals & Accounts** | `tyler_tech_doctor`, `list_portals`, `list_accounts`, `add_account`, `remove_account`, `set_default_account`, `store_credentials`, `connect_account`, `open_account_setup` |
| **Docket Monitoring & Conformed Vault** | `sync_docket`, `list_envelopes`, `get_envelope_details`, `search_docket`, `download_envelope_documents`, `export_docket` |
| **Cases, Templates, Contacts, Waivers & Rules** | `search_court_cases`, `list_cases_and_bookmarks`, `list_drafts`, `list_templates`, `list_service_contacts`, `list_payment_accounts`, `lookup_court_filing_rules`, `get_billing_summary` |
| **Draft-First Court Filing, eService & Waivers** | `create_filing_envelope`, `create_eservice_envelope`, `create_waiver_payment_account`, `copy_rejected_envelope` |
| **Local PDF OCR & Decisions Search** | `download_and_convert_docket`, `convert_court_pdf`, `verify_markdown_vault`, `decisions_search_documents` |
| **Watch Rules, Policy, Heartbeat, Hosting & PWA** | `manage_watch_rules`, `manage_policy`, `manage_heartbeat`, `manage_hosting`, `manage_dashboard`, `open_dashboard` |

---

## Filing Safety & Privacy Policy (CLI-Lockable)

```bash
# Allow AI agents to prepare & SAVE DRAFTS in Tyler Tech, while blocking live paid submissions:
roshi-tyler-tech-cli policy draft-only-on
roshi-tyler-tech-cli policy set-cap --max-fee 250
roshi-tyler-tech-cli policy lock
```

All private state lives strictly outside source repositories:
- `~/.roshi-tyler-tech-mcp/` — DPAPI/0600 encrypted credentials, cookies, JWTs, browser profiles, watch rules, lockable policy, hosting config
- `~/RoshiTylerTech/` — SQLite FTS5 docket database (`vault.db`), SHA-256 file-stamped conformed copies, original filings, Markdown conversions, audit screenshots
- `~/TylerTechExports/` — Markdown, CSV, and JSON docket exports

## Local-Only & Opt-In Intranet (LAN) Hosting

- Defaults strictly to **`local_only`** (`https://roshi.tyler.local/`).
- Toggle **Intranet (LAN)** access from the dashboard's **Hosting & Intranet (LAN) Access** card, via `manage_hosting(...)`, `GET/POST /api/v1/hosting`, or the CLI:

```bash
roshi-tyler-tech-cli hosting status
roshi-tyler-tech-cli hosting start
roshi-tyler-tech-cli hosting stop
roshi-tyler-tech-cli hosting enable-intranet
roshi-tyler-tech-cli hosting rotate-token
roshi-tyler-tech-cli hosting disable-intranet
roshi-tyler-tech-cli heal-host --elevate
```

## Accessibility & Internationalization (WAI-ARIA 1.2 + 10 Locales)

The documentation site ([`site/app.js`](site/app.js)), local Tyler Tech Studio ([`tyler_tech_mcp/dashboard.py`](tyler_tech_mcp/dashboard.py)), and Intranet sign-in gate ([`tyler_tech_mcp/lan_share.py`](tyler_tech_mcp/lan_share.py)) support standards-based accessibility and localization:

- **WAI-ARIA 1.2 & Keyboard Ergonomics:** Semantic landmarks, skip-to-content navigation, accessible labels/live status announcements, and keyboard focus management.
- **10 Languages with RTL Support (`Intl.Locale`):** Browser auto-detection and switcher support for `en`, `es`, `fr`, `de`, `pt`, `ar` (RTL `dir="rtl"`), `zh`, `ja`, `hi`, and `vi`.

## The Wizard Nexus & Roshi Ecosystem

**Roshi's Tyler Tech MCP** is built by **RIAEvangelist (Roshi)** as part of **The Wizard Nexus (TWiN)** local-first AI & litigation transparency ecosystem:

- **The Wizard Nexus:** [https://thewizardnexus.com/](https://thewizardnexus.com/) · **Technology & Architecture:** [https://thewizardnexus.com/technology.html](https://thewizardnexus.com/technology.html)
- **Roshi MCP Environment & Storefront:** [https://roshi.thewizardnexus.com/](https://roshi.thewizardnexus.com/)
- **Companion TWiN Platforms:** **Redress** ([https://redress.thewizardnexus.com/](https://redress.thewizardnexus.com/)) · **Sentinel** ([https://sentinel.thewizardnexus.com/](https://sentinel.thewizardnexus.com/)) · **PreCrisis** ([https://precrisis.ai/](https://precrisis.ai/))
- **Documentation Site:** [https://riaevangelist.github.io/roshi-tyler-tech-mcp/](https://riaevangelist.github.io/roshi-tyler-tech-mcp/)

## License

MIT © 2026 RIAEvangelist (Roshi) — see [LICENSE](LICENSE). Commercial storefront & ecosystem information: [https://roshi.thewizardnexus.com/](https://roshi.thewizardnexus.com/).
