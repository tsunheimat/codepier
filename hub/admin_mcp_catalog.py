"""Domain-grouped tool catalog and route mapping for CodePier Hub Admin MCP (/admin/mcp).

Every Web UI setting and administration endpoint is mapped cleanly to a typed
domain tool action. All validation, authorization, optimistic concurrency,
idempotency, SSE publishing, and auditing execute through the Hub's real
FastAPI endpoints.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from shared.util import DevError
from shared.workspace_contracts import ADMIN_SCOPE


ADMIN_MCP_INSTRUCTIONS = (
    "CodePier Hub Admin MCP (/admin/mcp). Authenticated as an active Hub instance administrator. "
    "Use domain-grouped tools to inspect and manage every Hub Web UI setting: system settings, "
    "admin MCP tokens, panel updates, IAM users/sessions, OIDC providers & mappings, devices, "
    "builtin roots, remote runner settings, folders, storage pools & mappings, VPS inventory & "
    "bindings, workspaces/members/invites/execution, sources, projects, access profiles & client "
    "connections, MCP gateway connectors/accounts/bindings, external plugins, approvals, audit logs, "
    "and operations. Call hub_admin_help(action='tool', tool_name=...) to inspect exact payload and "
    "query schemas for any tool or action. Always read current state first to obtain expected_version "
    "or expected_revision before mutating, and supply unique idempotency_key values where required."
)


@dataclass(frozen=True)
class ActionSpec:
    method: str
    path: str
    summary: str
    path_params: tuple[str, ...] = ()
    optional_path_params: tuple[str, ...] = ()
    alt_path: str | None = None
    query_hints: tuple[str, ...] = ()
    payload_hint: str = ""
    read_only: bool = False


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    actions: dict[str, ActionSpec]
    param_names: tuple[str, ...] = ()
    has_query: bool = False
    has_payload: bool = False
    has_expected_version: bool = False
    read_only: bool = False


ADMIN_TOOLS_CATALOG: dict[str, ToolSpec] = {
    "hub_admin_help": ToolSpec(
        name="hub_admin_help",
        description=(
            "Discover Hub Admin MCP tools, inspect exact action payload/query schemas, "
            "or check the authenticated admin identity."
        ),
        actions={
            "overview": ActionSpec("LOCAL", "overview", "List all Admin MCP tools and their actions.", read_only=True),
            "tool": ActionSpec("LOCAL", "tool", "Inspect detailed endpoint, path, query, and payload docs for a tool.", read_only=True),
            "whoami": ActionSpec("LOCAL", "whoami", "Return current admin user (/api/iam/me) and Hub settings summary.", read_only=True),
        },
        read_only=True,
    ),
    "hub_settings": ToolSpec(
        name="hub_settings",
        description="Manage Hub instance settings (public_url), system overview/health, and Admin MCP access tokens.",
        param_names=("token_id",),
        has_payload=True,
        actions={
            "get": ActionSpec("GET", "/api/settings", "Read Hub settings, public_url, mcp_url, admin_mcp_url, and service metadata.", read_only=True),
            "update": ActionSpec("PUT", "/api/settings", "Update Hub public_url.", payload_hint="{public_url: string}"),
            "overview": ActionSpec("GET", "/api/overview", "Read Hub dashboard overview (devices, projects, operations, audit).", read_only=True),
            "health": ActionSpec("GET", "/healthz", "Read Hub health and diagnostics status.", read_only=True),
            "list_admin_tokens": ActionSpec("GET", "/api/admin-mcp/tokens", "List Admin MCP tokens and OAuth grants.", read_only=True),
            "create_admin_token": ActionSpec("POST", "/api/admin-mcp/tokens", "Create a new Admin MCP bearer token (shown once).", payload_hint="{label: string, days?: int (1..365, default 90)}"),
            "revoke_admin_token": ActionSpec("POST", "/api/admin-mcp/tokens/{token_id}/revoke", "Revoke an Admin MCP token or OAuth grant.", path_params=("token_id",)),
        },
    ),
    "hub_panel_update": ToolSpec(
        name="hub_panel_update",
        description="Check Hub host panel updater status, check for updates, or apply a verified release update.",
        has_query=True,
        has_payload=True,
        actions={
            "status": ActionSpec("GET", "/api/panel-update/status", "Get host panel updater status.", query_hints=("request_key",), read_only=True),
            "check": ActionSpec("POST", "/api/panel-update/check", "Check for available Hub updates.", payload_hint="{idempotency_key: string}"),
            "apply": ActionSpec("POST", "/api/panel-update/apply", "Apply a checked Hub release update.", payload_hint="{version: string, release_id: int, sha256: string, confirmation: string, idempotency_key: string}"),
        },
    ),
    "hub_users": ToolSpec(
        name="hub_users",
        description="Manage IAM users, instance_admin/active flags, own panel sessions, external identity unlinking, invitations, and password.",
        param_names=("user_id", "session_id", "identity_id"),
        has_payload=True,
        actions={
            "me": ActionSpec("GET", "/api/iam/me", "Read current authenticated admin account details and spaces.", read_only=True),
            "list": ActionSpec("GET", "/api/iam/users", "List all Hub user accounts.", read_only=True),
            "update": ActionSpec("PUT", "/api/iam/users/{user_id}", "Enable/disable a user or grant/revoke instance_admin.", path_params=("user_id",), payload_hint="{active: bool, instance_admin: bool, expected_version: int}"),
            "list_sessions": ActionSpec("GET", "/api/iam/sessions", "List active browser sessions for the current account.", read_only=True),
            "revoke_session": ActionSpec("DELETE", "/api/iam/sessions/{session_id}", "Revoke a browser session by session_id.", path_params=("session_id",)),
            "unlink_identity": ActionSpec("DELETE", "/api/iam/identities/{identity_id}", "Unlink an external OIDC identity from the current account.", path_params=("identity_id",)),
            "accept_invite": ActionSpec("POST", "/api/iam/invites/accept", "Accept a workspace invitation token.", payload_hint="{invitation: string}"),
            "change_password": ActionSpec("POST", "/api/account/password", "Change the current local admin password (revokes all sessions and tokens).", payload_hint="{current_password: string, new_password: string (min 12 chars)}"),
        },
    ),
    "hub_oidc": ToolSpec(
        name="hub_oidc",
        description="Configure OIDC identity providers, test provider discovery, manage group-to-workspace mappings, and run reconciliation.",
        param_names=("provider_id", "mapping_id"),
        has_payload=True,
        actions={
            "list_providers": ActionSpec("GET", "/api/iam/oidc/providers", "List configured OIDC providers.", read_only=True),
            "create_provider": ActionSpec("POST", "/api/iam/oidc/providers", "Create an OIDC provider.", payload_hint="{label, issuer, client_id, client_secret, discovery_url, enabled?, admission? ('closed'|'jit'), group_claim?, required_group?, scopes?, endpoint_origins?, freshness_seconds?}"),
            "update_provider": ActionSpec("PUT", "/api/iam/oidc/providers/{provider_id}", "Update an OIDC provider.", path_params=("provider_id",), payload_hint="{label, issuer, client_id, client_secret?, discovery_url, enabled, admission, group_claim, required_group, scopes, endpoint_origins, freshness_seconds, expected_version}"),
            "check_provider": ActionSpec("POST", "/api/iam/oidc/providers/{provider_id}/check", "Fetch and validate OIDC discovery metadata and JWKS.", path_params=("provider_id",)),
            "list_targets": ActionSpec("GET", "/api/iam/oidc/targets", "List active workspaces eligible for OIDC group mapping.", read_only=True),
            "list_mappings": ActionSpec("GET", "/api/iam/oidc/providers/{provider_id}/mappings", "List group mappings for an OIDC provider.", path_params=("provider_id",), read_only=True),
            "create_mapping": ActionSpec("POST", "/api/iam/oidc/providers/{provider_id}/mappings", "Create an OIDC group-to-workspace policy mapping.", path_params=("provider_id",), payload_hint="{group_name: string, space_id: string, policy: AccessPolicy}"),
            "delete_mapping": ActionSpec("DELETE", "/api/iam/oidc/mappings/{mapping_id}", "Delete an OIDC group mapping.", path_params=("mapping_id",)),
            "reconcile": ActionSpec("POST", "/api/iam/oidc/reconcile", "Trigger OIDC entitlement reconciliation."),
        },
    ),
    "hub_devices": ToolSpec(
        name="hub_devices",
        description="Manage Agent devices, rotate keys, configure builtin agent roots, issue install tickets, and trigger remote agent update/restart/uninstall.",
        param_names=("device_id",),
        has_payload=True,
        actions={
            "list": ActionSpec("GET", "/api/devices", "List visible devices and agent status.", read_only=True),
            "create": ActionSpec("POST", "/api/devices", "Create a new device pairing credential (secret shown once).", payload_hint="{name: string, hub_url: string}"),
            "update": ActionSpec("PATCH", "/api/devices/{device_id}", "Rename or enable/disable a device.", path_params=("device_id",), payload_hint="{name?: string, enabled?: bool}"),
            "rotate": ActionSpec("POST", "/api/devices/{device_id}/rotate", "Rotate a device secret and disconnect active agent.", path_params=("device_id",)),
            "delete": ActionSpec("DELETE", "/api/devices/{device_id}", "Delete an unbound device.", path_params=("device_id",)),
            "get_roots": ActionSpec("GET", "/api/devices/{device_id}/roots", "Get builtin agent allowed roots.", path_params=("device_id",), read_only=True),
            "set_roots": ActionSpec("PUT", "/api/devices/{device_id}/roots", "Update builtin agent allowed roots.", path_params=("device_id",), payload_hint="{roots: [{path: string, writable: bool}], revision: int}"),
            "install_ticket": ActionSpec("POST", "/api/devices/{device_id}/install-ticket", "Generate a one-time agent install command.", path_params=("device_id",), payload_hint="{hub_url: string, platform: 'posix'|'windows', allow_root: string, enable_execution?: bool}"),
            "agent_commands": ActionSpec("POST", "/api/devices/{device_id}/agent-commands", "Generate agent upgrade/uninstall commands.", path_params=("device_id",), payload_hint="{hub_url: string, platform: 'posix'|'windows', install_dir?: string}"),
            "agent_update": ActionSpec("POST", "/api/devices/{device_id}/agent-update", "Dispatch remote agent update.", path_params=("device_id",), payload_hint="{idempotency_key: string}"),
            "agent_restart": ActionSpec("POST", "/api/devices/{device_id}/agent-restart", "Dispatch remote agent restart.", path_params=("device_id",), payload_hint="{idempotency_key: string}"),
            "agent_uninstall": ActionSpec("POST", "/api/devices/{device_id}/agent-uninstall", "Dispatch remote agent uninstall (confirmation must match device name).", path_params=("device_id",), payload_hint="{idempotency_key: string, confirmation: string}"),
        },
    ),
    "hub_runner_settings": ToolSpec(
        name="hub_runner_settings",
        description="Inspect and modify remote Runner / Agent runtime settings and discover SSH hosts on external devices.",
        param_names=("device_id",),
        has_payload=True,
        actions={
            "get": ActionSpec("GET", "/api/devices/{device_id}/settings", "Read live or cached Runner settings snapshot.", path_params=("device_id",), read_only=True),
            "change": ActionSpec("POST", "/api/devices/{device_id}/settings", "Dispatch a Runner settings operation (update, probe, discover, snapshot, etc.).", path_params=("device_id",), payload_hint="RunnerSettingsRequest: {operation, idempotency_key, expected_revision?, changes?, host_alias?, ...}"),
            "ssh_hosts": ActionSpec("GET", "/api/devices/{device_id}/ssh-hosts", "Discover configured SSH hosts on the device.", path_params=("device_id",), read_only=True),
        },
    ),
    "hub_folders": ToolSpec(
        name="hub_folders",
        description="Manage global Folder inventory resources bound to devices.",
        param_names=("folder_id",),
        has_query=True,
        has_payload=True,
        has_expected_version=True,
        actions={
            "list": ActionSpec("GET", "/api/folders", "List global Folder inventory.", read_only=True),
            "create": ActionSpec("POST", "/api/folders", "Create a validated Folder resource.", payload_hint="{name, device_id, device_path, mode ('read'|'write'), allow_tasks: bool, enabled?: bool, expected_version?: 0, idempotency_key}"),
            "update": ActionSpec("PUT", "/api/folders/{folder_id}", "Update a Folder resource.", path_params=("folder_id",), payload_hint="{name, device_id, device_path, mode, allow_tasks, enabled?, expected_version: int, idempotency_key}"),
            "delete": ActionSpec("DELETE", "/api/folders/{folder_id}", "Delete an unused Folder resource.", path_params=("folder_id",), query_hints=("expected_version",)),
        },
    ),
    "hub_storage": ToolSpec(
        name="hub_storage",
        description="Manage global Storage Pools and per-device Storage Mappings.",
        param_names=("pool_id", "mapping_id"),
        has_query=True,
        has_payload=True,
        has_expected_version=True,
        actions={
            "list_pools": ActionSpec("GET", "/api/storage-pools", "List storage pools.", read_only=True),
            "create_pool": ActionSpec("POST", "/api/storage-pools", "Create a storage pool with initial mappings.", payload_hint="{name, abstract_base, enabled?, default_fs_device_id, default_shell_device_id, shell_allowed_device_ids?, mappings: [...], confirmed_same_storage: true, expected_version?: 0, idempotency_key}"),
            "update_pool": ActionSpec("PUT", "/api/storage-pools/{pool_id}", "Update storage pool defaults and settings.", path_params=("pool_id",), payload_hint="{name, abstract_base, enabled?, default_fs_device_id, default_shell_device_id, shell_allowed_device_ids?, expected_version: int, idempotency_key}"),
            "delete_pool": ActionSpec("DELETE", "/api/storage-pools/{pool_id}", "Delete an unused storage pool.", path_params=("pool_id",), query_hints=("expected_version",)),
            "list_mappings": ActionSpec("GET", "/api/storage-pools/{pool_id}/mappings", "List device mappings in a storage pool.", path_params=("pool_id",), read_only=True),
            "create_mapping": ActionSpec("POST", "/api/storage-pools/{pool_id}/mappings", "Add a validated device mapping to a storage pool.", path_params=("pool_id",), payload_hint="{device_id, path, enabled?, writable?, allow_tasks?, confirmed_same_storage: true, expected_version?: 0, idempotency_key}"),
            "update_mapping": ActionSpec("PUT", "/api/storage-pools/{pool_id}/mappings/{mapping_id}", "Update a storage mapping.", path_params=("pool_id", "mapping_id"), payload_hint="{device_id, path, enabled?, writable?, allow_tasks?, confirmed_same_storage: true, expected_version: int, idempotency_key}"),
            "delete_mapping": ActionSpec("DELETE", "/api/storage-pools/{pool_id}/mappings/{mapping_id}", "Delete an unused storage mapping.", path_params=("pool_id", "mapping_id"), query_hints=("expected_version",)),
        },
    ),
    "hub_vps": ToolSpec(
        name="hub_vps",
        description="Manage global VPS inventory metadata and workspace VPS bindings or atomic workspace VPS selection.",
        param_names=("vps_id", "space_id", "binding_id"),
        has_query=True,
        has_payload=True,
        has_expected_version=True,
        actions={
            "list_inventory": ActionSpec("GET", "/api/vps", "List discovered VPS inventory resources.", read_only=True),
            "update_inventory": ActionSpec("PUT", "/api/vps/{vps_id}", "Update VPS inventory metadata (name, description, enabled).", path_params=("vps_id",), payload_hint="{name, description?, enabled?, expected_version: int, idempotency_key}"),
            "delete_inventory": ActionSpec("DELETE", "/api/vps/{vps_id}", "Delete an unbound VPS inventory resource.", path_params=("vps_id",), query_hints=("expected_version",)),
            "list_space": ActionSpec("GET", "/api/spaces/{space_id}/vps", "List VPS bindings in a workspace.", path_params=("space_id",), read_only=True),
            "bind_space": ActionSpec("POST", "/api/spaces/{space_id}/vps", "Bind an inventory VPS into a workspace.", path_params=("space_id",), payload_hint="{resource_id, name, description?, display_mode? ('top_level'|'project_only'|'both'), projects?: [project_id], enabled?: bool, expected_version?: 0, idempotency_key}"),
            "update_binding": ActionSpec("PUT", "/api/spaces/{space_id}/vps/{binding_id}", "Update a workspace VPS binding.", path_params=("space_id", "binding_id"), payload_hint="{resource_id, name, description?, display_mode?, projects?, enabled?, expected_version: int, idempotency_key}"),
            "delete_binding": ActionSpec("DELETE", "/api/spaces/{space_id}/vps/{binding_id}", "Remove a workspace VPS binding.", path_params=("space_id", "binding_id"), query_hints=("expected_version",)),
            "get_selection": ActionSpec("GET", "/api/spaces/{space_id}/vps-selection", "Read workspace VPS selection snapshot and revision.", path_params=("space_id",), read_only=True),
            "set_selection": ActionSpec("PUT", "/api/spaces/{space_id}/vps-selection", "Atomically save workspace VPS selection.", path_params=("space_id",), payload_hint="{expected_revision: sha256, idempotency_key, items: [VPSBindingInput]}"),
        },
    ),
    "hub_spaces": ToolSpec(
        name="hub_spaces",
        description="Manage Workspaces (spaces), members, suspensions, invitations, workspace device bindings/selections, execution settings, resource details, and artifact sharing.",
        param_names=("space_id", "user_id", "invite_id", "device_id", "kind", "resource_id", "artifact_id"),
        has_query=True,
        has_payload=True,
        actions={
            "list": ActionSpec("GET", "/api/spaces", "List workspaces for the authenticated account.", read_only=True),
            "get": ActionSpec("GET", "/api/spaces/{space_id}", "Get workspace details and management capabilities.", path_params=("space_id",), read_only=True),
            "create": ActionSpec("POST", "/api/spaces", "Create a new workspace.", payload_hint="{label: string, idempotency_key: string}"),
            "update": ActionSpec("PUT", "/api/spaces/{space_id}", "Update workspace label or active flag.", path_params=("space_id",), payload_hint="{label: string, active?: bool, expected_version: int, idempotency_key: string}"),
            "restore": ActionSpec("POST", "/api/spaces/{space_id}/restore", "Restore a disabled workspace.", path_params=("space_id",), payload_hint="{label: string, active?: bool, expected_version: int, idempotency_key: string}"),
            "list_members": ActionSpec("GET", "/api/spaces/{space_id}/members", "List workspace members and policies.", path_params=("space_id",), read_only=True),
            "set_member": ActionSpec("PUT", "/api/spaces/{space_id}/members/{user_id}", "Set a member's direct workspace AccessPolicy.", path_params=("space_id", "user_id"), payload_hint="{policy: AccessPolicy, active?: bool, expected_version?: int, idempotency_key: string}"),
            "set_member_suspension": ActionSpec("PUT", "/api/spaces/{space_id}/members/{user_id}/suspension", "Suspend or unsuspend a workspace member.", path_params=("space_id", "user_id"), payload_hint="{blocked: bool}"),
            "list_invites": ActionSpec("GET", "/api/spaces/{space_id}/invites", "List workspace invitations.", path_params=("space_id",), read_only=True),
            "create_invite": ActionSpec("POST", "/api/spaces/{space_id}/invites", "Create a workspace invitation token.", path_params=("space_id",), payload_hint="{policy: AccessPolicy, days?: int (1..30)}"),
            "revoke_invite": ActionSpec("DELETE", "/api/spaces/{space_id}/invites/{invite_id}", "Revoke a workspace invitation.", path_params=("space_id", "invite_id")),
            "list_devices": ActionSpec("GET", "/api/spaces/{space_id}/devices", "List devices bound into a workspace.", path_params=("space_id",), read_only=True),
            "bind_device": ActionSpec("PUT", "/api/spaces/{space_id}/devices/{device_id}", "Bind or toggle a single device in a workspace.", path_params=("space_id", "device_id"), payload_hint="{enabled?: bool, expected_version?: int, idempotency_key: string}"),
            "get_device_selection": ActionSpec("GET", "/api/spaces/{space_id}/device-selection", "Read workspace device selection snapshot and revision.", path_params=("space_id",), read_only=True),
            "set_device_selection": ActionSpec("PUT", "/api/spaces/{space_id}/device-selection", "Atomically save workspace device selection and aliases.", path_params=("space_id",), payload_hint="{expected_revision: sha256, idempotency_key: string, items: [{device_id, alias?}]}"),
            "get_execution": ActionSpec("GET", "/api/spaces/{space_id}/execution", "Read workspace execution routing settings.", path_params=("space_id",), query_hints=("details",), read_only=True),
            "set_execution": ActionSpec("PUT", "/api/spaces/{space_id}/execution", "Update workspace execution routing settings.", path_params=("space_id",), payload_hint="{settings: SpaceExecutionSettings, expected_version?: int, idempotency_key: string}"),
            "preview_execution": ActionSpec("POST", "/api/spaces/{space_id}/execution/preview", "Preview workspace execution routing resolution.", path_params=("space_id",), payload_hint="{settings: SpaceExecutionSettings, expected_version: int}"),
            "resource_detail": ActionSpec("GET", "/api/spaces/{space_id}/resources/{kind}/{resource_id}", "Inspect a workspace resource ('project'|'vps'|'mcp') configuration, profiles, and records.", path_params=("space_id", "kind", "resource_id"), read_only=True),
            "share_artifact": ActionSpec("PUT", "/api/spaces/{space_id}/share/artifact/{artifact_id}", "Update artifact sharing visibility ('private'|'space').", path_params=("space_id", "artifact_id"), payload_hint="{visibility: 'private'|'space'}"),
        },
    ),
    "hub_sources": ToolSpec(
        name="hub_sources",
        description="Manage workspace Sources (folder and storage pool imports) and browse directories inside a source.",
        param_names=("space_id", "source_id"),
        has_query=True,
        has_payload=True,
        has_expected_version=True,
        actions={
            "list": ActionSpec("GET", "/api/spaces/{space_id}/sources", "List sources in a workspace.", path_params=("space_id",), read_only=True),
            "create": ActionSpec("POST", "/api/spaces/{space_id}/sources", "Import a folder or storage pool into a workspace.", path_params=("space_id",), payload_hint="{name, source_kind ('folder'|'storage'), folder_resource_id?/pool_id?, subpath?, mode ('read'|'write'), allow_tasks: bool, files?, shell?, enabled?, mapping_ids?, expected_version?: 0, idempotency_key}"),
            "update": ActionSpec("PUT", "/api/spaces/{space_id}/sources/{source_id}", "Update a workspace source.", path_params=("space_id", "source_id"), payload_hint="{..., expected_version: int, idempotency_key}"),
            "delete": ActionSpec("DELETE", "/api/spaces/{space_id}/sources/{source_id}", "Delete an unused workspace source.", path_params=("space_id", "source_id"), query_hints=("expected_version",)),
            "browse": ActionSpec("GET", "/api/spaces/{space_id}/sources/{source_id}/browse", "Browse directories within a workspace source.", path_params=("space_id", "source_id"), query_hints=("path", "offset"), read_only=True),
        },
    ),
    "hub_projects": ToolSpec(
        name="hub_projects",
        description="Manage Projects, project shell settings, execution routing settings, verification, MCP service associations, and project VPS listings.",
        param_names=("space_id", "project_id"),
        has_query=True,
        has_payload=True,
        has_expected_version=True,
        actions={
            "list": ActionSpec("GET", "/api/projects", "List projects (optionally filtered to one space_id).", optional_path_params=("space_id",), alt_path="/api/spaces/{space_id}/projects", read_only=True),
            "get": ActionSpec("GET", "/api/projects/{project_id}", "Get project details.", path_params=("project_id",), read_only=True),
            "create": ActionSpec("POST", "/api/spaces/{space_id}/projects", "Create a project in a workspace.", path_params=("space_id",), payload_hint="{alias, source_id, subpath?, description?, expected_version?: 0, idempotency_key}"),
            "update": ActionSpec("PUT", "/api/projects/{project_id}", "Update a project.", path_params=("project_id",), payload_hint="{alias, source_id, subpath?, description?, expected_version: int, idempotency_key}"),
            "delete": ActionSpec("DELETE", "/api/projects/{project_id}", "Delete a project (files on disk are not deleted).", path_params=("project_id",), query_hints=("expected_version",)),
            "get_shell": ActionSpec("GET", "/api/projects/{project_id}/shell", "Read project shell settings and resolved shell device.", path_params=("project_id",), read_only=True),
            "set_shell": ActionSpec("PUT", "/api/projects/{project_id}/shell", "Update project shell settings.", path_params=("project_id",), payload_hint="{settings: ShellSettings, expected_version?: int, idempotency_key}"),
            "get_execution": ActionSpec("GET", "/api/projects/{project_id}/execution", "Read project execution settings.", path_params=("project_id",), query_hints=("details",), read_only=True),
            "set_execution": ActionSpec("PUT", "/api/projects/{project_id}/execution", "Update project execution settings.", path_params=("project_id",), payload_hint="{settings: SpaceExecutionSettings, expected_version?: int, idempotency_key}"),
            "preview_execution": ActionSpec("POST", "/api/projects/{project_id}/execution/preview", "Preview project execution routing.", path_params=("project_id",), payload_hint="{settings: SpaceExecutionSettings, expected_version: int}"),
            "verify_execution": ActionSpec("POST", "/api/projects/{project_id}/execution/verify", "Run a verification check on project execution routing.", path_params=("project_id",), payload_hint="{idempotency_key: string}"),
            "set_mcp_services": ActionSpec("PUT", "/api/projects/{project_id}/mcp-services", "Associate workspace MCP gateway bindings with a project.", path_params=("project_id",), payload_hint="{binding_ids: [string], expected_binding_ids: [string]}"),
            "list_vps": ActionSpec("GET", "/api/projects/{project_id}/vps", "List VPS entries categorized under a project.", path_params=("project_id",), read_only=True),
        },
    ),
    "hub_profiles": ToolSpec(
        name="hub_profiles",
        description="Manage workspace Access Profiles (including builtin_tools & tool_descriptions modes) and workspace MCP Client Connections.",
        param_names=("space_id", "profile_id", "connection_id"),
        has_payload=True,
        actions={
            "list_profiles": ActionSpec("GET", "/api/spaces/{space_id}/profiles", "List Access Profiles in a workspace.", path_params=("space_id",), read_only=True),
            "get_profile": ActionSpec("GET", "/api/spaces/{space_id}/profiles/{profile_id}", "Get one Access Profile.", path_params=("space_id", "profile_id"), read_only=True),
            "create_profile": ActionSpec("POST", "/api/spaces/{space_id}/profiles", "Create an Access Profile.", path_params=("space_id",), payload_hint="{label, policy: AccessPolicy, enabled?: bool, builtin_tools?: 'all'|'compact', tool_descriptions?: 'full'|'short', idempotency_key}"),
            "update_profile": ActionSpec("PUT", "/api/spaces/{space_id}/profiles/{profile_id}", "Update an Access Profile.", path_params=("space_id", "profile_id"), payload_hint="{label, policy: AccessPolicy, enabled?: bool, builtin_tools?: 'all'|'compact', tool_descriptions?: 'full'|'short', expected_version: int, idempotency_key}"),
            "list_connections": ActionSpec("GET", "/api/spaces/{space_id}/connections", "List MCP client connections in a workspace.", path_params=("space_id",), read_only=True),
            "create_connection": ActionSpec("POST", "/api/spaces/{space_id}/connections", "Issue a workspace MCP client connection token (shown once).", path_params=("space_id",), payload_hint="{name, profile_id, profile_version: int, consent_mode?: 'fixed'|'live', confirm_live_profile?: bool, confirm_external_mcp?: bool, days?: int (1..365), idempotency_key}"),
            "revoke_connection": ActionSpec("POST", "/api/spaces/{space_id}/connections/{connection_id}/revoke", "Revoke a workspace MCP client connection.", path_params=("space_id", "connection_id")),
        },
    ),
    "hub_mcp_gateway": ToolSpec(
        name="hub_mcp_gateway",
        description="Manage MCP Gateway connectors, workspace service accounts, remote tool discovery, published bindings, and connection consents.",
        param_names=("space_id", "connector_id", "account_id", "binding_id", "grant_id"),
        has_payload=True,
        actions={
            "list_connectors": ActionSpec("GET", "/api/mcp-gateway/connectors", "List global MCP Gateway connectors.", read_only=True),
            "create_connector": ActionSpec("POST", "/api/mcp-gateway/connectors", "Create a global MCP Gateway connector.", payload_hint="{label, endpoint, protocol ('streamable_http'|'stateless_http'), networks: [string], allow_http?: bool}"),
            "toggle_connector": ActionSpec("PATCH", "/api/mcp-gateway/connectors/{connector_id}", "Enable or disable a connector.", path_params=("connector_id",), payload_hint="{enabled: bool, expected_version: int}"),
            "space_overview": ActionSpec("GET", "/api/spaces/{space_id}/mcp-gateway", "Read workspace MCP Gateway connectors, accounts, bindings, grants, and calls.", path_params=("space_id",), read_only=True),
            "create_account": ActionSpec("POST", "/api/spaces/{space_id}/mcp-gateway/accounts", "Create a gateway service account in a workspace.", path_params=("space_id",), payload_hint="{connector_id, label, sharing ('private'|'space'), auth_type? ('bearer'|'api_key'|'basic'|'none'), auth_header?, token?, extra_headers?}"),
            "update_account": ActionSpec("PATCH", "/api/spaces/{space_id}/mcp-gateway/accounts/{account_id}", "Enable/disable or rotate credentials on a gateway account.", path_params=("space_id", "account_id"), payload_hint="{enabled: bool, expected_version: int, token?, auth_type?, auth_header?, extra_headers?}"),
            "discover_account": ActionSpec("POST", "/api/spaces/{space_id}/mcp-gateway/accounts/{account_id}/discover", "Discover tools from the upstream MCP server for an account.", path_params=("space_id", "account_id")),
            "create_binding": ActionSpec("POST", "/api/spaces/{space_id}/mcp-gateway/bindings", "Create a published tool binding for a gateway account.", path_params=("space_id",), payload_hint="{account_id, alias, tools: [string], catalog_hash: string}"),
            "publish_binding": ActionSpec("POST", "/api/spaces/{space_id}/mcp-gateway/bindings/{binding_id}/publish", "Update published tools on a gateway binding.", path_params=("space_id", "binding_id"), payload_hint="{tools: [string], catalog_hash: string, expected_version: int}"),
            "toggle_binding": ActionSpec("PATCH", "/api/spaces/{space_id}/mcp-gateway/bindings/{binding_id}", "Enable or disable a gateway binding.", path_params=("space_id", "binding_id"), payload_hint="{enabled: bool, expected_version: int}"),
            "grant_consent": ActionSpec("POST", "/api/spaces/{space_id}/mcp-gateway/grants/{grant_id}/consent", "Consent to external MCP tools for a workspace client grant.", path_params=("space_id", "grant_id"), payload_hint="{expected_profile_version: int}"),
            "revoke_consent": ActionSpec("DELETE", "/api/spaces/{space_id}/mcp-gateway/grants/{grant_id}/consent", "Revoke external MCP consent for a workspace client grant.", path_params=("space_id", "grant_id")),
        },
    ),
    "hub_external_plugins": ToolSpec(
        name="hub_external_plugins",
        description="Inspect installed external plugins and manage workspace integrations, project attachments, and grant consents.",
        param_names=("space_id", "alias", "integration_id", "project_id", "grant_id"),
        has_query=True,
        has_payload=True,
        has_expected_version=True,
        actions={
            "catalog": ActionSpec("GET", "/api/external-plugins", "List installed deployment-owned external plugins.", read_only=True),
            "list": ActionSpec("GET", "/api/spaces/{space_id}/external-integrations", "List external plugin integrations in a workspace.", path_params=("space_id",), read_only=True),
            "save": ActionSpec("PUT", "/api/spaces/{space_id}/external-integrations/{alias}", "Create or update a workspace external integration.", path_params=("space_id", "alias"), payload_hint="{plugin_id, manifest_hash, backends: {role: binding_id}, config: object, expected_version?: int}"),
            "toggle": ActionSpec("PATCH", "/api/spaces/{space_id}/external-integrations/{integration_id}", "Enable or disable an external integration.", path_params=("space_id", "integration_id"), payload_hint="{enabled: bool, expected_version: int}"),
            "list_attachments": ActionSpec("GET", "/api/spaces/{space_id}/external-integrations/{integration_id}/projects", "List project attachments for an integration.", path_params=("space_id", "integration_id"), read_only=True),
            "attach_project": ActionSpec("PUT", "/api/spaces/{space_id}/external-integrations/{integration_id}/projects/{project_id}", "Attach an integration to a project.", path_params=("space_id", "integration_id", "project_id"), payload_hint="{config: object, expected_version?: int}"),
            "detach_project": ActionSpec("DELETE", "/api/spaces/{space_id}/external-integrations/{integration_id}/projects/{project_id}", "Detach an integration from a project.", path_params=("space_id", "integration_id", "project_id"), query_hints=("expected_version",)),
            "preview_consent": ActionSpec("GET", "/api/spaces/{space_id}/external-integrations/grants/{grant_id}/consent", "Preview external plugin actions requiring consent for a grant.", path_params=("space_id", "grant_id"), read_only=True),
            "grant_consent": ActionSpec("POST", "/api/spaces/{space_id}/external-integrations/grants/{grant_id}/consent", "Approve external plugin actions for a grant.", path_params=("space_id", "grant_id"), payload_hint="{expected_profile_version: int, review_hash: string}"),
            "revoke_consent": ActionSpec("DELETE", "/api/spaces/{space_id}/external-integrations/grants/{grant_id}/consent", "Revoke external plugin consent for a grant.", path_params=("space_id", "grant_id")),
        },
    ),
    "hub_audit": ToolSpec(
        name="hub_audit",
        description="Inspect audit logs, operations, call logs, audit sessions, conversations, source-lock release, and computer-use approvals.",
        param_names=("operation_id", "identifier", "conversation_id", "approval_id"),
        has_query=True,
        has_payload=True,
        actions={
            "audit_list": ActionSpec("GET", "/api/audit", "Query audit events.", query_hints=("limit", "offset", "q", "status", "source"), read_only=True),
            "operations_list": ActionSpec("GET", "/api/operations", "List recent operations.", query_hints=("limit", "offset", "status", "project", "source"), read_only=True),
            "operation_get": ActionSpec("GET", "/api/operations/{operation_id}", "Get one operation detail.", path_params=("operation_id",), read_only=True),
            "operation_release_source": ActionSpec("POST", "/api/operations/{operation_id}/release-source", "Release a source lock on a needs_review operation.", path_params=("operation_id",), payload_hint="{confirmed_remote_stopped: true, expected_state: 'needs_review'}"),
            "call_log_list": ActionSpec("GET", "/api/call-log", "Query MCP/panel call log.", query_hints=("limit", "cursor", "q", "source", "status", "project", "tool", "session", "correlation", "include_filters"), read_only=True),
            "call_log_detail": ActionSpec("GET", "/api/call-log/{identifier}", "Get one call log entry detail.", path_params=("identifier",), read_only=True),
            "audit_sessions": ActionSpec("GET", "/api/audit/sessions", "List audited activity sessions.", query_hints=("limit", "offset", "q", "state", "project", "tool"), read_only=True),
            "conversations_list": ActionSpec("GET", "/api/conversations", "List tracked conversations.", query_hints=("limit", "offset", "resource_type", "resource_id", "platform", "query"), read_only=True),
            "conversation_get": ActionSpec("GET", "/api/conversations/{conversation_id}", "Get conversation details.", path_params=("conversation_id",), read_only=True),
            "conversation_associate": ActionSpec("POST", "/api/conversations", "Associate a conversation with resources.", payload_hint="Conversations associate payload"),
            "conversation_update": ActionSpec("PUT", "/api/conversations/{conversation_id}", "Update conversation label or URL.", path_params=("conversation_id",), payload_hint="{label?, original_url?}"),
            "approvals_list": ActionSpec("GET", "/api/computer/approvals", "List pending computer-use approval requests.", read_only=True),
            "approval_decide": ActionSpec("POST", "/api/computer/approvals/{approval_id}", "Accept, decline, or cancel a pending computer-use approval.", path_params=("approval_id",), payload_hint="{action: 'accept'|'decline'|'cancel'}"),
        },
    ),
}


def safe_segment(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 200:
        raise DevError("INVALID_ARGUMENTS", f"Parameter '{name}' must be a non-empty string")
    if any(ch in value for ch in ("/", "\\", "?", "#", "%")) or ".." in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise DevError("INVALID_ARGUMENTS", f"Parameter '{name}' contains invalid path characters")
    return quote(value, safe="")


def tool_input_schema(spec: ToolSpec) -> dict[str, Any]:
    if spec.name == "hub_admin_help":
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": list(spec.actions.keys())},
                "tool_name": {"type": "string", "description": "Target Admin MCP tool name when action='tool'."},
                "action_name": {"type": "string", "description": "Optional specific action name when action='tool'."},
            },
        }
    props: dict[str, Any] = {
        "action": {
            "type": "string",
            "enum": list(spec.actions.keys()),
            "description": "Operation to perform: " + ", ".join(spec.actions.keys()),
        }
    }
    for param in spec.param_names:
        props[param] = {"type": "string", "description": f"Path identifier '{param}' when required by the action."}
    if spec.has_expected_version:
        props["expected_version"] = {
            "type": "integer",
            "minimum": 1,
            "description": "Optimistic concurrency version (automatically forwarded as query param on delete actions).",
        }
    if spec.has_payload:
        props["idempotency_key"] = {
            "type": "string",
            "description": "Optional idempotency key (merged into payload if not already set inside payload).",
        }
        props["payload"] = {
            "type": "object",
            "description": "JSON request body for mutating actions. Use hub_admin_help(action='tool', tool_name=...) to inspect fields.",
        }
    if spec.has_query:
        props["query"] = {
            "type": "object",
            "description": "Query parameters for list/filter/delete actions.",
        }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["action"],
        "properties": props,
    }


def list_admin_tools() -> list[dict[str, Any]]:
    items = []
    for spec in ADMIN_TOOLS_CATALOG.values():
        items.append({
            "name": spec.name,
            "description": spec.description,
            "inputSchema": tool_input_schema(spec),
            "annotations": {
                "readOnlyHint": spec.read_only,
                "destructiveHint": not spec.read_only,
                "openWorldHint": False,
            },
            "_meta": {"securitySchemes": [{"type": "oauth2", "scopes": [ADMIN_SCOPE]}]},
        })
    return items


def describe_overview() -> dict[str, Any]:
    return {
        "endpoint": "/admin/mcp",
        "scope": ADMIN_SCOPE,
        "tool_count": len(ADMIN_TOOLS_CATALOG),
        "tools": [
            {
                "name": spec.name,
                "description": spec.description,
                "actions": list(spec.actions.keys()),
            }
            for spec in ADMIN_TOOLS_CATALOG.values()
        ],
        "tip": "Call hub_admin_help(action='tool', tool_name='<name>') for exact HTTP routes, required IDs, query params, and payload fields.",
    }


def describe_tool(tool_name: str, action_name: str | None = None) -> dict[str, Any]:
    spec = ADMIN_TOOLS_CATALOG.get(tool_name)
    if not spec:
        raise DevError("UNKNOWN_TOOL", f"Unknown Admin MCP tool: {tool_name}", 404)
    actions = spec.actions
    if action_name:
        if action_name not in actions:
            raise DevError("INVALID_ARGUMENTS", f"Unknown action '{action_name}' for tool '{tool_name}'")
        actions = {action_name: actions[action_name]}
    return {
        "tool": spec.name,
        "description": spec.description,
        "actions": {
            name: {
                "method": act.method,
                "path": act.path,
                **({"alt_path": act.alt_path} if act.alt_path else {}),
                "summary": act.summary,
                "required_params": list(act.path_params),
                **({"optional_params": list(act.optional_path_params)} if act.optional_path_params else {}),
                **({"query_params": list(act.query_hints)} if act.query_hints else {}),
                **({"payload": act.payload_hint} if act.payload_hint else {}),
                "read_only": act.read_only,
            }
            for name, act in actions.items()
        },
    }


def resolve_call(tool_name: str, arguments: dict[str, Any]) -> tuple[str, str, dict[str, Any], dict[str, Any] | None]:
    spec = ADMIN_TOOLS_CATALOG.get(tool_name)
    if not spec:
        raise DevError("UNKNOWN_TOOL", f"Unknown Admin MCP tool: {tool_name}", 404)
    if not isinstance(arguments, dict):
        raise DevError("INVALID_ARGUMENTS", "arguments must be an object")
    allowed_keys = {"action", *spec.param_names}
    if spec.has_query:
        allowed_keys.add("query")
    if spec.has_payload:
        allowed_keys.update({"payload", "idempotency_key"})
    if spec.has_expected_version:
        allowed_keys.add("expected_version")
    extra = set(arguments) - allowed_keys
    if extra:
        raise DevError("INVALID_ARGUMENTS", "Unexpected arguments: " + ", ".join(sorted(extra)))
    action_name = arguments.get("action")
    if not isinstance(action_name, str) or action_name not in spec.actions:
        raise DevError(
            "INVALID_ARGUMENTS",
            f"action must be one of: {', '.join(spec.actions.keys())}",
        )
    act = spec.actions[action_name]
    params: dict[str, str] = {}
    for pname in act.path_params:
        params[pname] = safe_segment(arguments.get(pname), pname)
    template = act.path
    if act.alt_path and act.optional_path_params:
        provided_opt = {p: arguments.get(p) for p in act.optional_path_params if arguments.get(p) not in (None, "")}
        if len(provided_opt) == len(act.optional_path_params):
            for pname, val in provided_opt.items():
                params[pname] = safe_segment(val, pname)
            template = act.alt_path
    path = template.format(**params)

    query: dict[str, Any] = {}
    if "query" in arguments and arguments["query"] is not None:
        if not isinstance(arguments["query"], dict):
            raise DevError("INVALID_ARGUMENTS", "query must be an object")
        query.update(arguments["query"])
    if "expected_version" in arguments and arguments["expected_version"] is not None and act.method == "DELETE":
        ev = arguments["expected_version"]
        if type(ev) is not int or ev < 1:
            raise DevError("INVALID_ARGUMENTS", "expected_version must be a positive integer")
        query.setdefault("expected_version", ev)

    payload: dict[str, Any] | None = None
    if act.method in {"POST", "PUT", "PATCH"}:
        if "payload" in arguments and arguments["payload"] is not None:
            if not isinstance(arguments["payload"], dict):
                raise DevError("INVALID_ARGUMENTS", "payload must be an object")
            payload = dict(arguments["payload"])
        if "idempotency_key" in arguments and arguments["idempotency_key"] is not None:
            if not isinstance(arguments["idempotency_key"], str) or not arguments["idempotency_key"]:
                raise DevError("INVALID_ARGUMENTS", "idempotency_key must be a non-empty string")
            payload = dict(payload or {})
            payload.setdefault("idempotency_key", arguments["idempotency_key"])
        if payload is None and act.payload_hint:
            payload = {}
    elif "payload" in arguments and arguments["payload"] is not None:
        raise DevError("INVALID_ARGUMENTS", f"action '{action_name}' does not accept a payload body")

    return act.method, path, query, payload
