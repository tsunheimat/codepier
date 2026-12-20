# CodePier (碼頭) v3 — WebUI Rewrite & Full-Stack Hard-Cutoff Handoff

> **Status at Handoff (`2026-12-19`):** Repository `HEAD` is clean (`e94c442` on `main`); zero source files have been modified yet.  
> **Design Directive:** Earlier external UI mockups (Stitch) were **rejected and discarded**. Design and build the v3 WebUI **directly in code** with high-craft, restrained developer-tool ergonomics (clean hierarchy, generous breathing room, crisp tables/master-detail views, zero badge-soup clutter).

---

## 1. Confirmed Product & Engineering Decisions

1. **Frontend Tech Stack:** **`TypeScript + Preact (JSX / Hooks) + esbuild + CSS Custom Properties (Design Tokens)`**
   - Extend the existing `web/mcp-apps/` Node 24 + `esbuild` toolchain (`preact` + `typescript`, zero bloated transitive UI dependencies, `npm audit` clean).
   - `Dockerfile` copies `COPY web ./web` without running `npm`; compiled JS/CSS bundles, `web/index.html`, and `web/assets-manifest.json` **must** remain deterministically generated and checked into `web/`.
2. **Colour Schemes & Localisation:**
   - **Themes:** Full **Light (`light`)**, **Dark (`dark`)**, and **System (`system` via `prefers-color-scheme`)** colour schemes applied synchronously at boot (`<html data-theme="light|dark">`) with zero FOUC.
   - **Language:** **Traditional Chinese (`繁體中文`, `zh-Hant`)** as the default UI language (`<html lang="zh-Hant">`), backed by a compile-time type-checked `i18n` dictionary (`zh-Hant` + `en` toggle). Keep technical identifiers (`MCP`, `Runner`, `VPS`, `OpenSSH`, `OAuth 2.1`, `OIDC`, `RCH`, `Profile`, `query`, `act`, paths, IDs) in crisp English / monospace.
3. **Migration Strategy:** **Full-stack hard cutoff (`migrate all`)** across `web/`, `hub/`, `agent/`, `shared/`, `deploy/`, `scripts/`, `docs/`, and `tests/`. No legacy dual-track UI or deprecated backend shims.
4. **Five Subsystems to Remove End-to-End (`web` + `hub` + `agent` + `shared` + `MCP` + `schema` + `tests`):**
   - **Web SSH (`tmux` WebSocket browser terminal & `xterm.js`)** — *Keep* MCP `vps`, one-shot SSH `exec`, stateful SSH `session` (`persistent_shell` / `pty`), and `vps_artifact_stage` SFTP staging.
   - **CLI Sessions (`Native CLI` — Pi / Codex / Claude web chat)** — *Keep* `/api/conversations` & `audit_activity` tracking for external `/mcp` AI clients.
   - **Computer Use (Desktop/GUI automation & approval queue)** — *Keep* `read`, `write`, `execute` project rules and Runner root/shell policies.
   - **Project Workbench + Devtools / Integrations / Browser Bridge / Skills / Worktrees / LSP + Artifacts** — *Keep* all core MCP coding, file, Git, search, knowledge, shell, SSH, RCH test, Gateway, External Plugin, and `ui://codepier/changes-v1.html` MCP App tools.
   - **`Infrastructure` wrapper & standalone `Folders` inventory** — Unify all single-device folders and multi-device shared NFS/SMB mounts onto **`Storage Pools` (`storage_pools`)**, where a single-device folder is simply a 1-mount `StoragePool` with a 1-step creation flow.

---

## 2. Core Domain Invariants (Never Violate These)

### 2.1 Workspace Isolation & Explicit Routing (No Ambient `Current Space`)
- **Never** introduce an ambient global "Current Workspace" dropdown or store active workspace state in cookies/account globals. `#iam-active-space` must **not** exist (`check_oidc_authentik.py` explicitly asserts `expect(page.locator('#iam-active-space')).to_have_count(0)`).
- Every workspace view is explicitly addressed by URL hash (`/ #spaces/:spaceId/:tab`) or specific resource ID so two browser tabs open on different workspaces never interfere with each other.
- External AI agents **never** choose `Space`. Every `/mcp` Connection (`grants` table) binds `(user_id, space_id, profile_id)` immutably via **2-step OAuth 2.1 consent (`1. Select Workspace -> 2. Select Access Profile`)** or PAT.

### 2.2 5-Way Live Authorization Intersection
Every `/mcp` tool call and panel resource action is authorized by the live intersection of:
1. **Account & OIDC State** (`users.disabled`, active `oidc_identities`, session validity)
2. **Workspace Membership** (`space_members` status, expiry, role/admin flags, and JSON `policy` ceiling)
3. **Access Profile (`access_profiles`)** (`project_rules` `[read, write, execute]`, `vps_rules`, `allow_device_read`, `allow_project_create`, `gateway_rules`, `external_integrations`)
4. **Connection Consent Ceiling (`grants`)** (`consent_mode: 'live'` tracks current Profile within member ceiling; `'fixed'` freezes `frozen_policy_json` at `consented_profile_version`; Gateway & External Plugin calls require explicit `mcp_gateway_consents` / `external_plugin_consents`)
5. **Runner Local Security Config** (`allowed_roots`, `shell.enabled`, `ssh.targets` local opt-in)

### 2.3 Unified `Storage Pools` & Project Routing (Zero Silent Failover)
- `storage_pools` defines `abstract_base`, `default_fs_device_id`, `default_shell_device_id`, `shell_allowed_device_ids`, and per-Runner `storage_mappings` (`device_id -> local_root_path`).
- **Folder -> Storage Pool Unification:** Retire the `folders` table, `/api/folders`, `hub_folders`, and `space_sources.source_kind='folder'` / `folder_resource_id`. Every `space_sources` row binds a `pool_id` with workspace-level `files` (`inherit | custom`) and `shell` (`inherit | custom | disabled`).
- **1-Step Single-Device Folder UX:** In both `/#storage-pools` and Workspace "Add Source", provide a **"單機目錄池 (Single-Device Folder)"** default mode (`Name + Runner + Path`, with directory browser over Runner `allowed_roots`, auto-creating a 1-mapping `StoragePool` and optionally importing it into the workspace in one flow) alongside **"多機共享掛載 (Multi-Device Shared Mount)"**. Any 1-device pool can later gain additional Runner mappings without migrating Projects.
- **Project Binding:** Each Project binds `source_id + subpath` (`read_only` Reference Library vs writable Dev Project), optional `shell` Runner override (`Project override -> Workspace Source override -> Pool default`), `knowledge_enabled`, RCH `test_policy` (`auto | prefer_remote | local_only | disabled`), and associated project VPS targets. **If a resolved FS or Shell Runner is offline, surface an explicit offline state—never silently fail over to another Runner.**

### 2.4 VPS `runner-inventory-2` Model
- Hub stores **zero SSH private keys**. Runners statically parse `~/.ssh/config` (`Match exec` and `ProxyCommand` are never executed during discovery).
- Only host aliases explicitly approved in Runner Settings (`ssh.targets`) are published to Hub as `vps_connections` (`upstream_status`: `unconfigured | configured | verified | error | withdrawn | runner_offline`).
- Workspaces import VPS entries (`placement: 'top_level' | 'project_only' | 'both'`). Granting a VPS in an Access Profile grants **whole-machine SSH Shell** (there is no read-only VPS scope; `all_vps: true` wildcard is preserved even on `fixed` Connections when ceilings permit all VPS).

### 2.5 Profile-Bound MCP Surface & Dual MCP Control Planes
- `access_profiles` owns MCP token-budget controls:
  - `builtin_tools`: `'all'` (full core tool catalog) vs `'compact'` (2 unified tools: `query` + `act`)
  - `tool_descriptions`: `'full'` vs `'short'`
  - External MCP Gateway per-binding `loading`: `'always'` vs `'on_demand'` (discovered/invoked via `mcp_discover` / `mcp_call`)
- `/mcp` rejects URL query overrides (`?tools=compact`, `?space=...`).
- `/admin/mcp` (`codepier.admin` scope, `admin_mcp_grants` table, `/api/admin-mcp/tokens`) is strictly isolated from `/mcp`.

### 2.6 Browser Security, Session Fencing & Mutation Safety
- **Zero Secrets in `localStorage`:** Never store tokens, passwords, CSRF values, prompts, or API responses in `localStorage`. Only store non-sensitive UI enums (`codepier.theme = 'light' | 'dark' | 'system'`, `codepier.locale = 'zh-Hant' | 'en'`). Newly minted PATs / Admin MCP tokens / Runner install tickets are held in component memory only and cleared on modal close.
- **CSRF & Session Generation Fencing:** Send `X-RD-CSRF` (from `/api/session`) on all cookie-authenticated writes. Maintain a monotonic `sessionGeneration` counter incremented on `401` or SSE `access_changed`; discard any in-flight response from an older generation.
- **Idempotency, Concurrency & `NETWORK_UNCERTAIN`:**
  - Every write sends a fresh `idempotency_key` (`crypto.randomUUID()`) and `expected_version` / `expected_revision` where supported.
  - Handle `202` / `VALIDATION_PENDING` by tracking async Runner verification via `/api/operations/{id}` + SSE `/api/events`.
  - On `408` / `502` / `503` / `504` / dropped connection (`NETWORK_UNCERTAIN` / `needs_review`), **never auto-replay** a non-idempotent write with a new key; lock the form and link directly to the operation receipt in `/#activity`.

---

## 3. Target WebUI Information Architecture & Design Guidelines

### 3.1 Visual & UX Direction (Direct-in-Code)
- **Restrained Engineering Clarity:** Design like a fast, native-feeling infrastructure control plane (Linear / Vercel / GitHub Primer discipline):
  - **No badge soup:** Maximum 1–2 high-signal status indicators per table row or list item. Use clean typography, alignment, and muted secondary text instead of wrapping every field in a colored pill.
  - **Clean Master-Detail & Tables over Giant Card Grids:** Prefer crisp, scannable tables/lists with inline quick actions and a clean right-hand **Slide-Over Inspector/Drawer (`480px–600px`)** or dedicated sub-view for deep forms (Access Profile editor, Runner Settings, Storage Pool mappings, Operation Trace receipt).
  - **Typography:** `Inter, "Noto Sans TC", "PingFang TC", system-ui, sans-serif` for UI; `JetBrains Mono, ui-monospace, monospace` with `font-variant-numeric: tabular-nums` for paths, Runner IDs, SSH aliases, MCP tool names, versions, and latencies.
  - **Dual Theme Tokens (`tokens.css`):** Crisp neutral slate surfaces in Light mode (`#f8fafc` canvas, `#ffffff` surface, `#e2e8f0` hairline borders, `#0f172a` ink, `#2563eb` primary) and deep slate in Dark mode (`#0b0f17` canvas, `#111827` surface, `#1f2937` hairline borders, `#f1f5f9` ink, `#3b82f6` primary).

### 3.2 Navigation & Canonical Hash Routes (6 Flat Sections)

| Sidebar Item (`zh-Hant` / `en`) | Canonical Hash Route | Responsibilities |
| :--- | :--- | :--- |
| **工作空間** (`Workspaces`) | `/#spaces`<br>`/#spaces/:spaceId/:tab` | Workspace directory (`#workspace-page`), create/restore workspace, and 5 explicit workspace tabs:<br>1. `projects` (**專案與儲存來源**): Imported Storage Pool sources (`files`/`shell` mode), directory browser, Dev & Read-Only Reference Projects, RCH test policy, project VPS links.<br>2. `access` (**存取設定檔與 MCP 連線**): `/mcp` endpoint copy bar, Access Profiles (`all` vs `compact: query+act`, `full` vs `short`, `read/write/execute` rules, whole-VPS SSH, Gateway `always`/`on_demand`), active OAuth/PAT Connections (`live` vs `fixed`, revoke).<br>3. `routing` (**VPS 與遠端測試路由**): Workspace Runner selection (`/device-selection`), Workspace VPS import & placement (`top_level | project_only | both`), workspace default RCH execution config & preview.<br>4. `mcp` (**外部 MCP 閘道與插件**): Encrypted upstream MCP service accounts, schema discovery & review, `alias__tool` bindings, and declarative HTTP plugins (`ext.<alias>.<action>`).<br>5. `members` (**成員與邀請**): Members, visual `PolicyEditor` ceilings, suspension, and single-use invite links. |
| **設備與 Runner** (`Devices & Runners`) | `/#devices`<br>`/#devices/:deviceId` | Built-in Hub Pipe Agent + external Runners, 1-click install ticket / pairing wizard, allowed roots (`/roots`), lifecycle actions (`update`, `restart`, `uninstall`, `rotate`), trimmed Runner Settings inspector, and static `~/.ssh/config` host discovery & approval (`/ssh-hosts`). |
| **儲存池** (`Storage Pools`) | `/#storage-pools` | Unified filesystem inventory: 1-step Single-Device Folder creation + Multi-Device Shared Mount (`abstract_base`, `default_fs_device_id`, `default_shell_device_id`, `shell_allowed_device_ids`, per-Runner mappings). |
| **VPS** (`VPS`) | `/#vps` | Auto-derived OpenSSH targets from Runners (`runner-inventory-2`), target summary/fingerprint, SSH probe status, display rename, enable/disable, cleanup withdrawn entries. |
| **活動與審計** (`Activity & Audit`) | `/#activity` | 3 sub-tabs: **呼叫日誌** (`/api/call-log` + Operation Receipt & RCH stage timeline drawer), **AI 對話紀錄** (`/api/conversations` & `/api/audit/sessions`), **安全審計事件** (`/api/audit` + `/api/audit-export` CSV). |
| **帳號與設定** (`Account & Settings`) | `/#settings` | 4 sub-tabs: **個人偏好與安全** (Theme `淺色/深色/跟隨系統`, Language `繁體中文/English`, password, linked OIDC identities, active browser sessions), **使用者與 OIDC 單一登入** (users, OIDC providers, group-to-workspace mappings, reconcile), **實例與管理端 MCP** (`public_url`, `/admin/mcp` tokens), **系統診斷與面板更新** (`/api/overview`, `/api/panel-update/*`). |

- **Standalone Auth & Consent Views:**
  - **Login View:** Local username/password form + OIDC provider buttons inside `#oidc-login-buttons` (`#oidc-login-buttons a`).
  - **OAuth 2.1 Consent View (`?authorize=<request_id>`):** Supports `/admin/mcp` admin consent and 2-step `/mcp` consent (`[name="consent_space"]` -> `[name="consent_profile"]` -> `[name="consent_mode"]` (`live` / `fixed`) + `[name="confirm_live_profile"]` + Gateway/Plugin consent checkboxes + `[data-consent-allow]`).
  - **Legacy Hash Redirects:** Redirect old bookmarks (`#overview` -> `#spaces`, `#folders` / `#infrastructure` -> `#storage-pools`, `#audit` -> `#activity`, `#workbench` / `#cli` / `#computer` -> `#spaces`) cleanly without blank screens.

### 3.3 Target `web/` Source Layout
```text
web/
├── index.source.html          # <html lang="zh-Hant"> shell referencing /static/app.css and /static/core/bundle.js
├── index.html                 # Generated by scripts/build_web_assets.py (checked in)
├── assets-manifest.json       # Generated SHA-256 asset manifest (checked in)
├── app.css                    # Compiled CSS bundle from esbuild (checked in)
├── core/
│   └── bundle.js              # Compiled Preact+TS bundle from esbuild (checked in)
├── mcp-apps/                  # Node 24 + esbuild + prettier + preact + typescript
│   ├── package.json
│   ├── tsconfig.json
│   ├── build-webui.mjs        # Bundles ../src/main.tsx -> ../core/bundle.js & ../app.css
│   ├── build.mjs              # Existing MCP App builder (ui://codepier/changes-v1.html — KEEP!)
│   └── ...
└── src/
    ├── main.tsx
    ├── i18n/                  # zh-Hant.ts (default), en.ts, index.tsx
    ├── core/                  # http.ts, session.tsx, events.ts, mutations.ts, preferences.ts
    ├── domains/               # Typed API clients matching Section 4 below
    ├── ui/                    # tokens.css, base.css, Shell, Drawer, Modal, Table, Tabs, PolicyEditor, DirectoryPicker
    └── features/              # auth/, workspaces/, devices/, storage-pools/, vps/, activity/, settings/
```

---

## 4. Complete Backend API & SSE Map

### 4.1 Retained Endpoints Consumed by WebUI v3
- **Session, Auth & OIDC (`hub/api/accounts.py`, `hub/oidc.py`, `hub/oauth.py`):**
  - `GET /api/session`, `POST /api/login`, `POST /api/logout`, `POST /api/account/password`
  - `GET /api/auth/providers`, `GET /auth/oidc/{id}/start`, `GET /auth/oidc/callback`, `POST /api/iam/oidc/{id}/link`, `DELETE /api/iam/identities/{id}`
  - `GET /api/iam/oidc/providers`, `POST /api/iam/oidc/providers`, `PUT /api/iam/oidc/providers/{id}`, `POST /api/iam/oidc/providers/{id}/check`, `GET /api/iam/oidc/targets`, `GET /api/iam/oidc/providers/{id}/mappings`, `POST /api/iam/oidc/providers/{id}/mappings`, `DELETE /api/iam/oidc/mappings/{id}`, `POST /api/iam/oidc/reconcile`
  - `GET /api/oauth/requests/{id}`, `POST /api/oauth/requests/{id}/select-space`, `POST /api/oauth/requests/{id}/decide`
- **IAM & Workspaces (`hub/iam_api.py`):**
  - `GET /api/iam/me`, `GET /api/iam/users`, `PUT /api/iam/users/{user_id}`, `GET /api/iam/sessions`, `DELETE /api/iam/sessions/{id}`
  - `GET /api/spaces`, `POST /api/spaces`, `GET /api/spaces/{space_id}`, `PUT /api/spaces/{space_id}`, `POST /api/spaces/{space_id}/restore`
  - `GET /api/spaces/{space_id}/members`, `PUT /api/spaces/{space_id}/members/{user_id}`, `PUT /api/spaces/{space_id}/members/{user_id}/suspension`
  - `GET /api/spaces/{space_id}/invites`, `POST /api/spaces/{space_id}/invites`, `DELETE /api/spaces/{space_id}/invites/{id}`, `POST /api/iam/invites/accept`
  - `PUT /api/spaces/{space_id}/share/{kind}/{id}` *(remove `'artifact'` kind; keep `'conversation'` / supported kinds)*
- **Storage Pools, Workspace Sources, Projects & RCH Execution (`hub/workspace_api.py`, `hub/api/projects.py`, `hub/workspace_selections.py`, `hub/resources.py`):**
  - `GET /api/storage-pools`, `POST /api/storage-pools`, `PUT /api/storage-pools/{pool_id}`, `DELETE /api/storage-pools/{pool_id}`
  - `GET /api/storage-pools/{pool_id}/mappings`, `POST /api/storage-pools/{pool_id}/mappings`, `PUT /api/storage-pools/{pool_id}/mappings/{mapping_id}`, `DELETE /api/storage-pools/{pool_id}/mappings/{mapping_id}`
  - `GET /api/spaces/{space_id}/sources`, `POST /api/spaces/{space_id}/sources`, `PUT /api/spaces/{space_id}/sources/{source_id}`, `DELETE /api/spaces/{space_id}/sources/{source_id}`, `GET /api/spaces/{space_id}/sources/{source_id}/browse`
  - `GET /api/projects`, `GET /api/spaces/{space_id}/projects`, `POST /api/spaces/{space_id}/projects`, `GET /api/projects/{project_id}`, `PUT /api/projects/{project_id}`, `DELETE /api/projects/{project_id}`
  - `GET /api/projects/{project_id}/shell`, `PUT /api/projects/{project_id}/shell`, `PUT /api/projects/{project_id}/mcp-services`
  - `GET /api/spaces/{space_id}/execution`, `PUT /api/spaces/{space_id}/execution`, `POST /api/spaces/{space_id}/execution/preview`
  - `GET /api/projects/{project_id}/execution`, `PUT /api/projects/{project_id}/execution`, `POST /api/projects/{project_id}/execution/preview`, `POST /api/projects/{project_id}/execution/verify`
  - `GET /api/spaces/{space_id}/device-selection`, `PUT /api/spaces/{space_id}/device-selection`, `GET /api/spaces/{space_id}/devices`, `PUT /api/spaces/{space_id}/devices/{device_id}`
  - `GET /api/spaces/{space_id}/vps-selection`, `PUT /api/spaces/{space_id}/vps-selection`
  - `GET /api/spaces/{space_id}/resources/{kind}/{id}`, `POST /api/operations/{operation_id}/release-source`
- **Access Profiles & MCP Client Connections (`hub/access_profiles.py`, `hub/client_connections.py`):**
  - `GET /api/spaces/{space_id}/profiles`, `POST /api/spaces/{space_id}/profiles`, `GET /api/spaces/{space_id}/profiles/{profile_id}`, `PUT /api/spaces/{space_id}/profiles/{profile_id}`
  - `GET /api/spaces/{space_id}/connections`, `POST /api/spaces/{space_id}/connections`, `POST /api/spaces/{space_id}/connections/{connection_id}/revoke`
- **External MCP Gateway & Declarative Plugins (`hub/gateway/registry.py`, `hub/external_plugins/registry.py`):**
  - `GET /api/spaces/{space_id}/mcp-gateway`, `GET /api/mcp-gateway/connectors`, `POST /api/mcp-gateway/connectors`, `PATCH /api/mcp-gateway/connectors/{id}`
  - `POST /api/spaces/{space_id}/mcp-gateway/accounts`, `PATCH /api/spaces/{space_id}/mcp-gateway/accounts/{id}`, `POST /api/spaces/{space_id}/mcp-gateway/accounts/{id}/discover`
  - `POST /api/spaces/{space_id}/mcp-gateway/bindings`, `PATCH /api/spaces/{space_id}/mcp-gateway/bindings/{id}`, `POST /api/spaces/{space_id}/mcp-gateway/bindings/{id}/publish`
  - `POST /api/spaces/{space_id}/mcp-gateway/grants/{id}/consent`, `DELETE /api/spaces/{space_id}/mcp-gateway/grants/{id}/consent`
  - `GET /api/external-plugins`, `GET /api/spaces/{space_id}/external-integrations`, `PUT /api/spaces/{space_id}/external-integrations/{alias}`, `PATCH /api/spaces/{space_id}/external-integrations/{id}`
  - `GET /api/spaces/{space_id}/external-integrations/{id}/projects`, `PUT /api/spaces/{space_id}/external-integrations/{id}/projects/{project_id}`, `DELETE /api/spaces/{space_id}/external-integrations/{id}/projects/{project_id}`
  - `GET|POST|DELETE /api/spaces/{space_id}/external-integrations/grants/{id}/consent`
- **Devices / Runners, Installers & Runner Settings (`hub/api/devices.py`, `hub/agent_install.py`, `hub/runner_settings.py`):**
  - `GET /api/devices`, `POST /api/devices`, `PATCH /api/devices/{id}`, `POST /api/devices/{id}/rotate`, `DELETE /api/devices/{id}`
  - `GET /api/devices/{id}/roots`, `PUT /api/devices/{id}/roots`
  - `POST /api/devices/{device_id}/install-ticket`, `POST /api/devices/{device_id}/agent-commands`, `POST /api/devices/{device_id}/agent-update`, `POST /api/devices/{device_id}/agent-restart`, `POST /api/devices/{device_id}/agent-uninstall`
  - `GET /api/devices/{device_id}/settings`, `POST /api/devices/{device_id}/settings`, `GET /api/devices/{device_id}/ssh-hosts`
- **VPS Inventory (`hub/vps.py`):**
  - `GET /api/vps`, `PUT /api/vps/{id}`, `DELETE /api/vps/{id}`
  - `GET /api/spaces/{space_id}/vps`, `POST /api/spaces/{space_id}/vps`, `PUT /api/spaces/{space_id}/vps/{id}`, `DELETE /api/spaces/{space_id}/vps/{id}`, `GET /api/projects/{project_id}/vps`
- **Activity, Call Log, Conversations & SSE (`hub/api/activity.py`, `hub/call_log.py`, `hub/conversations.py`):**
  - `GET /api/events` (Server-Sent Events live invalidation stream)
  - `GET /api/call-log`, `GET /api/call-log/{id}`, `GET /api/audit/sessions`
  - `GET /api/conversations`, `GET /api/conversations/{id}`, `PUT /api/conversations/{id}`
  - `GET /api/operations`, `GET /api/operations/{id}`, `GET /api/audit`, `GET /api/audit-export`
- **System, Instance Settings, Admin MCP & Panel Updater (`hub/api/settings.py`, `hub/admin_mcp.py`, `hub/panel_update.py`, `hub/api/system.py`):**
  - `GET /api/settings`, `PUT /api/settings`, `GET /api/overview`, `POST /api/tools/call` (used for Runner SSH probes / bounded admin actions if needed)
  - `GET /api/admin-mcp/tokens`, `POST /api/admin-mcp/tokens`, `POST /api/admin-mcp/tokens/{token_id}/revoke`
  - `GET /api/panel-update/status`, `POST /api/panel-update/check`, `POST /api/panel-update/apply`

### 4.2 Endpoints to Delete (Hard Cutoff)
- `/api/spaces/{space_id}/vps/{binding_id}/terminal/*` & `/api/vps-terminal/*` (`hub/vps_terminal.py`)
- `/api/native/*` (`hub/native_cli.py`)
- `/api/computer/approvals*` (`hub/api/system.py` + `hub/computer_approvals.py`)
- `/api/integrations/*` (`hub/integrations.py`)
- `/api/artifacts/*` (`hub/artifacts.py`)
- `/api/folders*` (`hub/workspace_api.py` + `hub/workspace_resources.py`)

---

## 5. Exact Full-Stack Hard-Cutoff File Matrix

### 5.1 Files & Directories to Delete
- **Web SSH (`tmux` terminal):**
  - `hub/vps_terminal.py`, `agent/ssh_terminal_tmux.py`
  - `web/vendor/xterm-5.5.0/`, `web/vendor/addon-fit-0.10.0/`, `web/vendor/addon-web-links-0.11.0/`
- **CLI Sessions (`Native CLI` — Pi / Codex / Claude):**
  - `hub/native_cli.py`, `shared/native_cli.py`
  - `agent/native_pi_bridge.py`, `agent/native_windows.py`, `agent/native_worker.py`, `agent/claude_cli.py`, `agent/claude_protocol.py`, `agent/chat_catalog.py`, `agent/chat_worker.py`
  - `docs/CLI_SESSIONS.md`, `docs/CLAUDE_CLI.md`, `docs/CLI-GLOBAL-FLOW-20260918.md`
- **Computer Use:**
  - `hub/computer_approvals.py`, `shared/computer_actions.py`, `shared/computer_contracts.py` (verify exact `shared/computer*` & `agent/computer*` filenames via `glob`)
  - `agent/computer*.py`, `scripts/check_computer_use.py`, `docs/COMPUTER_USE.md`
- **Workbench + Devtools / Integrations / Browser / Skills / Worktrees / LSP + Artifacts:**
  - `hub/integrations.py`, `shared/integration_contracts.py`
  - `agent/integrations.py`, `agent/integration_control.py`, `agent/integration_local.py`, `agent/integration_state.py`, `agent/setup_integrations.py`
  - `agent/background_browser.py`, `agent/codepier_browser_host.py`, `agent/codepier_control.py`, `agent/relay_control.py`, `agent/install_browser_bridge.py`
  - `agent/lsp_navigation.py`, `agent/workspaces.py`, `agent/skills.py`, `agent/incoming_artifacts.py`
  - `hub/artifacts.py`, `agent/artifacts.py`, `scripts/download_artifact.py` (if present), `scripts/build_integration_assets.py`
  - `deploy/browser-extension/`, `web/browser-extension.zip`, `web/integration-assets.json`, `web/integration-guide.md`
  - `docs/DEVTOOLS-FLOW-20260918.md`, `docs/INTEGRATIONS-20260917.md`, `docs/FILE_IMPORT.md` (if `write(import)` / incoming_artifacts is retired; or update if partial)
- **Legacy `web/` Vanilla JS & CSS (Replaced by `web/src/` Preact + TypeScript):**
  - All legacy `web/*.js`, `web/*.css`, and `web/core/*.mjs` (except generated `web/core/bundle.js`, `web/app.css`, `web/index.source.html`, `web/index.html`, `web/assets-manifest.json`, static icons/SVGs, and **`web/mcp-apps/`**!).

### 5.2 Backend, Schema & Agent Files to Modify
1. **`hub/schema.sql` & `hub/workspace_schema.py`:**
   - Drop retired tables: `folders`, `artifacts`, `native_ownership`, `native_upload_ownership`, and any `computer_approvals` table.
   - Simplify `space_sources`: remove `source_kind` (`'folder'` vs `'pool'`) and `folder_resource_id`; every row binds `pool_id TEXT NOT NULL REFERENCES storage_pools(id)`.
   - Update `hub/workspace_schema.py` schema-cutoff validator so legacy DBs with `folders` / `source_kind` fail closed cleanly or fresh DBs initialize cleanly per cutoff rules.
2. **`hub/workspace_resources.py`, `hub/workspace_sources.py`, `hub/workspace_api.py`, `shared/workspace_contracts.py`:**
   - Remove `Folder` CRUD and `source_kind == 'folder'` branching; route all source resolution, validation, and directory browsing through `storage_pools`.
   - Support optional 1-step `StoragePool` creation + workspace source import helper (or clean atomic composition from UI/API).
3. **`shared/access_profile_contracts.py`, `hub/access_profiles.py`, `hub/iam_policy.py`:**
   - Remove `'computer'` from allowed `ProjectRule` actions (leaving `('read', 'write', 'execute')`).
4. **`shared/contracts.py`, `shared/core_contracts.py`, `shared/unified_contracts.py`, `hub/tool_router.py`, `hub/core_tools.py`, `hub/unified_tools.py`, `hub/admin_mcp_catalog.py`:**
   - Remove `computer_*`, `act(action="gui", ...)`, `vps_tmux_probe`, `artifacts_*`, `browser`, `skills_*`, `worktree_*`, `lsp`, `write(import)`, `hub_folders`, `hub_audit(approvals_*)`, and `hub_spaces(share_artifact)`.
   - Verify remaining `/mcp` core tools (`project_query`, `read`, `write`, `edit`, `exec`, `session`, `process`, `task_query`, `vps`, `sources_list`, `get_execution_options`, `projects_create`, `conversations`, `get_profile`, `get_access_context`, `project_knowledge_*`, `mcp_discover`, `mcp_call`) and `/admin/mcp` tools (`hub_*`) have valid JSON schemas and descriptions in both `all` and `compact` (`query` + `act`) modes.
5. **`agent/runner.py`, `agent/config.py`, `shared/runner_settings.py`, `hub/runner_settings.py`:**
   - Remove `computer`, `integrations`, `skills`, `native_cli`, `ssh_terminal_tmux`, and `artifacts` dispatchers and Runner setting groups.
6. **`hub/app.py` & `hub/api/system.py`:**
   - Unmount `make_artifact_router`, `make_native_router`, `make_vps_terminal_router`, `make_integrations_router`, and `/api/computer/approvals*`.

---

## 6. Critical CI, Packaging & Release Traps (Read Before Coding!)

1. **DO NOT Confuse Windows Shell `session` Execution with Retired `Native CLI` Chat!**
   - **KEEP** `agent/execution_sessions.py`, `tests/test_execution_windows.py`, `scripts/check_native_execution.py`, and `scripts/regression_platform.py`! Those implement and verify core MCP Windows `powershell`/`pwsh`/`cmd`/ConPTY `session` execution (`WINDOWS_MODULE = 'tests/test_execution_windows.py'`).
   - **DELETE** `agent/native_windows.py`, `agent/native_worker.py`, `agent/native_pi_bridge.py`, `hub/native_cli.py`, `shared/native_cli.py`, and `tests/test_native_windows.py` / `tests/test_native_cli*.py`.
   - **UPDATE `tests/classification.py`:** Remove `'test_native_windows.py'` from `WINDOWS_CORE`, and remove all deleted test filenames (`'test_computer_lifecycle.py'`, `'test_native_cli.py'`, `'test_chat_*.py'`, `'test_background_browser.py'`, `'test_devtools_flow.py'`, etc.) from `REGRESSION_EXCLUSIVE`!
2. **`scripts/build_web_assets.py` & `hub/static_assets.py` Asset Contract:**
   - `scripts/build_web_assets.py` (line 61) explicitly checks `'core/bundle.js' in assets`! Have `esbuild` emit the WebUI JS bundle to `web/core/bundle.js` (and CSS to `web/app.css`) referenced in `web/index.source.html` as `/static/core/bundle.js` and `/static/app.css`, then run `.venv/bin/python scripts/build_web_assets.py` to generate `web/index.html` and `web/assets-manifest.json`.
   - `hub/static_assets.py` (`ReleaseAssets`) enforces `< 8 MiB` per asset and `< 16 MiB` total across all manifest assets, and `scripts/check_release.py` rejects any external CDN `<script>`/`<link>` tags! Everything must be local `/static/...`.
   - **No Font Binaries in `web/`:** `scripts/build_source_bundle.py` excludes `.woff`, `.woff2`, `.ttf`, `.otf`, `.ttc`. Use system + local CJK/monospace CSS font stacks only—never commit binary font files!
3. **Keep `web/mcp-apps/` `changes-v1.html` MCP App Intact:**
   - `hub/mcp_apps.py` serves `ui://codepier/changes-v1.html` from `web/mcp-apps/`. Keep `web/mcp-apps/build.mjs` and its outputs (`changes-v1.html`, `app.js`, `app.css`, `THIRD_PARTY_NOTICES.txt`), and chain `node build-webui.mjs && node build.mjs` in `web/mcp-apps/package.json` `"build"`. Update `"format"` / `"format:check"` globs in `web/mcp-apps/package.json` for `../src/**/*.{ts,tsx,css}`.
4. **`scripts/build_source_bundle.py`, `scripts/release_policy.py` & `.gitignore`:**
   - Update `REQUIRED_FILES` and `PUBLIC_DOCS` in `scripts/build_source_bundle.py` to remove deleted files/docs and register the new `web/` entrypoints.
   - Remove the `web/browser-extension.zip` special case in `scripts/build_source_bundle.py` (`include()`) and `!web/browser-extension.zip` in `.gitignore`.
   - `scripts/release_policy.py` (`check_public_links`) fails CI if **any** markdown link inside `README.md` or `PUBLIC_DOCS` points to a deleted or non-public `.md` file. Scrub links to retired docs across `README.md` and `docs/*.md`!
5. **`.github/workflows/ci.yml`, `scripts/run_fast_ci.py` & `scripts/ci_test_weights.json`:**
   - In `.github/workflows/ci.yml` (`preflight`), remove `.venv/bin/python scripts/build_integration_assets.py`.
   - In `scripts/run_fast_ci.py`, update `BROWSER_SMOKE_MODULES` so every listed browser test module exists and exercises the new v3 WebUI.
   - Clean up deleted test module keys in `scripts/ci_test_weights.json`.
6. **Real Authentik OIDC CI Gate (`scripts/check_oidc_authentik.py`):**
   - Preserve these exact semantic DOM hooks in the new Preact UI (or update `scripts/check_oidc_authentik.py` in tandem):
     - Login OIDC button container: `#oidc-login-buttons a`
     - Workspaces root container on `/#spaces`: `#workspace-page` (and **zero** `#iam-active-space`)
     - OAuth 2.1 consent form controls on `?authorize=`: `[name="consent_space"]` (disables `[name="consent_profile"]` until selected), `[name="consent_profile"]`, `[name="consent_mode"]` (`live` / `fixed`), `[name="confirm_live_profile"]`, and `[data-consent-allow]`.

---

## 7. Recommended Execution Order & Verification Gates

1. **Phase 1 — Backend, Agent, Schema & MCP Hard Cutoff:**
   - Delete retired Python modules/tables/routes, unify `folders` -> `storage_pools` in `schema.sql` + `workspace_*.py`, trim `/mcp` + `/admin/mcp` catalogs and Runner settings, update `build_source_bundle.py` + `docs/`, and pass non-browser unit/integration tests + `ruff` + `mypy`.
2. **Phase 2 — Preact + TypeScript WebUI (`web/src/`):**
   - Install `preact` + `typescript` in `web/mcp-apps`, build core infrastructure (`http.ts`, `session.tsx`, `events.ts`, `mutations.ts`, `preferences.ts`, `i18n` `zh-Hant`/`en`, Light/Dark `tokens.css`), implement all 6 sections + 5 Workspace tabs + Login + 2-step OAuth Consent directly in clean TSX/CSS, run `npm --prefix web/mcp-apps run build` and `.venv/bin/python scripts/build_web_assets.py`.
3. **Phase 3 — Tests, Release Check & Playwright Verification:**
   - Delete obsolete tests, update `tests/classification.py` + `scripts/run_fast_ci.py` + `scripts/ci_test_weights.json`, rewrite/update Playwright UI suites (including Light/Dark toggle & Traditional Chinese UI assertions), and run full verification:

```bash
npm --prefix web/mcp-apps run format:check
npm --prefix web/mcp-apps run build
.venv/bin/python scripts/build_web_assets.py --check
.venv/bin/python -m ruff check agent hub shared scripts tests
.venv/bin/python -m mypy
.venv/bin/python scripts/check_release.py
.venv/bin/python scripts/run_fast_ci.py --tier unit --workers 4 --batch-size 16 --output .work/fast-unit
.venv/bin/python scripts/run_fast_ci.py --tier integration --workers 4 --batch-size 4 --output .work/fast-int
.venv/bin/python scripts/run_fast_ci.py --tier browser-smoke --workers 2 --batch-size 1 --output .work/fast-browser
```

---

## 8. Copy-Paste Kickoff Prompt for the New Session

```text
Read docs/WEBUI_V3_HANDOFF.md in full and execute the CodePier v3 full-stack hard cutoff and Preact + TypeScript WebUI rewrite directly in code.
Ignore any prior Stitch mockups—design a clean, restrained, high-craft developer control plane UI directly in TSX + CSS Design Tokens with Light/Dark/System themes and Traditional Chinese (zh-Hant, with English toggle).
Follow all domain invariants, retired-subsystem boundaries, storage_pools unification, and CI/release checks documented in docs/WEBUI_V3_HANDOFF.md.
```
