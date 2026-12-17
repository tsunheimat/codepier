"""Comprehensive tests for the dedicated Hub Admin MCP endpoint (/admin/mcp)."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import time
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest

from hub.admin_mcp_catalog import ADMIN_TOOLS_CATALOG
from hub.store import Store
from shared.crypto import password_hash
from shared.mcp_protocol import MODERN, PREFIX, request_headers
from shared.workspace_contracts import ADMIN_SCOPE, WORKSPACE_SCOPE
from tests.test_audit_api import api  # noqa: F401


LOOPBACK_REDIRECT = "http://localhost:18765/oauth/callback"
VERIFIER = "a" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


def admin_rpc(client, token: str, method: str, params=None, *, req_id=1, modern: bool = False):
    body = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        body["id"] = req_id
    p = dict(params or {})
    if modern:
        p["_meta"] = {
            **p.get("_meta", {}),
            PREFIX + "protocolVersion": MODERN,
            PREFIX + "clientCapabilities": {},
        }
    if p or modern:
        body["params"] = p
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if modern:
        headers.update(request_headers(body))
    else:
        headers["MCP-Protocol-Version"] = "2025-11-25"
    return client.post("/admin/mcp", json=body, headers=headers)


def call_tool(client, token: str, name: str, arguments: dict, *, modern: bool = False):
    resp = admin_rpc(client, token, "tools/call", {"name": name, "arguments": arguments}, modern=modern)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "result" in payload, payload
    return payload["result"]


def create_admin_token(client, label="Admin Test Token", days=30):
    resp = client.post("/api/admin-mcp/tokens", json={"label": label, "days": days})
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_regular_user(app, username="regular-user", password="regular-password-1234"):
    uid = "usr_" + uuid.uuid4().hex
    now = time.time()
    store = app.state.store
    with store.transaction():
        store.db.execute(
            "INSERT INTO users(id,username,password_hash,created) VALUES(?,?,?,?)",
            (uid, username, password_hash(password), now),
        )
        store.db.execute(
            "INSERT OR IGNORE INTO iam_users(user_id,active,instance_admin,local_login,display_name) VALUES(?,1,0,1,?)",
            (uid, username),
        )
    return uid, username, password


def login_as(client, username, password):
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-rd-csrf"] = r.json()["csrf"]
    return r.json()


def test_admin_mcp_discovery_cors_and_unauthenticated_challenge(api):
    _, client, _ = api

    # Unauthenticated request returns 401 with admin resource metadata challenge
    unauth = client.post("/admin/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert unauth.status_code == 401
    challenge = unauth.headers["WWW-Authenticate"]
    metadata_url = re.search(r'resource_metadata="([^"]+)"', challenge).group(1)
    assert metadata_url == "http://testserver/.well-known/oauth-protected-resource/admin/mcp"
    assert re.search(r'scope="([^"]+)"', challenge).group(1) == ADMIN_SCOPE

    # Protected resource metadata for /admin/mcp
    pr = client.get("/.well-known/oauth-protected-resource/admin/mcp")
    assert pr.status_code == 200
    pr_json = pr.json()
    assert pr_json["resource"] == "http://testserver/admin/mcp"
    assert pr_json["authorization_servers"] == ["http://testserver/admin"]
    assert pr_json["scopes_supported"] == [ADMIN_SCOPE]

    # Authorization server metadata for /admin issuer (both RFC 8414 path insertion & suffix)
    for path in ("/.well-known/oauth-authorization-server/admin", "/admin/.well-known/oauth-authorization-server"):
        as_meta = client.get(path)
        assert as_meta.status_code == 200, path
        data = as_meta.json()
        assert data["issuer"] == "http://testserver/admin"
        assert data["scopes_supported"] == [ADMIN_SCOPE]
        assert data["authorization_endpoint"] == "http://testserver/oauth/authorize"
        assert data["token_endpoint"] == "http://testserver/oauth/token"

    # Workspace /mcp discovery remains completely untouched
    ws_pr = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert ws_pr["resource"] == "http://testserver/mcp"
    assert ws_pr["scopes_supported"] == [WORKSPACE_SCOPE]

    # HTTP methods & query selector guard
    assert client.options("/admin/mcp").status_code == 204
    assert client.get("/admin/mcp").status_code == 405
    assert client.delete("/admin/mcp").status_code == 405
    bad_qs = client.post("/admin/mcp?role=admin", json={})
    assert bad_qs.status_code == 400

    # Settings API exposes admin_mcp_url
    settings = client.get("/api/settings").json()
    assert settings["admin_mcp_url"] == "http://testserver/admin/mcp"


def test_admin_mcp_dual_era_protocol_legacy_and_modern(api):
    _, client, _ = api
    tok = create_admin_token(client)["token"]

    # Legacy 2025 initialize, ping, notifications, tools/list, resources, prompts
    init = admin_rpc(client, tok, "initialize", {"protocolVersion": "2025-11-25"})
    assert init.status_code == 200, init.text
    res = init.json()["result"]
    assert res["protocolVersion"] == "2025-11-25"
    assert res["serverInfo"]["name"] == "codepier-hub-admin"
    assert "/admin/mcp" in res["instructions"]

    assert admin_rpc(client, tok, "ping").json()["result"] == {}
    assert admin_rpc(client, tok, "notifications/initialized", req_id=None).status_code == 202

    listed = admin_rpc(client, tok, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in listed}
    assert names == set(ADMIN_TOOLS_CATALOG.keys())
    assert len(names) == 17

    resources = admin_rpc(client, tok, "resources/list").json()["result"]["resources"]
    assert {r["uri"] for r in resources} == {"codepier-admin://settings", "codepier-admin://guide"}
    read_settings = admin_rpc(client, tok, "resources/read", {"uri": "codepier-admin://settings"}).json()["result"]
    assert json.loads(read_settings["contents"][0]["text"])["admin_mcp_url"] == "http://testserver/admin/mcp"

    prompts = admin_rpc(client, tok, "prompts/list").json()["result"]["prompts"]
    assert prompts[0]["name"] == "audit_hub_configuration"
    prompt_body = admin_rpc(client, tok, "prompts/get", {"name": "audit_hub_configuration"}).json()["result"]
    assert prompt_body["messages"]

    # Modern 2026-07-28 server/discover, tools/list, tools/call
    disc = admin_rpc(client, tok, "server/discover", modern=True)
    assert disc.status_code == 200, disc.text
    dres = disc.json()["result"]
    assert dres["resultType"] == "complete"
    assert dres["cacheScope"] == "private"
    assert dres["_meta"][PREFIX + "serverInfo"]["name"] == "codepier-hub-admin"
    assert "com.codepier/requestId" in dres["_meta"]

    modern_call = call_tool(client, tok, "hub_settings", {"action": "get"}, modern=True)
    assert modern_call["resultType"] == "complete"
    assert modern_call["isError"] is False
    assert modern_call["structuredContent"]["admin_mcp_url"] == "http://testserver/admin/mcp"


def test_strict_token_isolation_and_revocation(api):
    app, client, workspace_token = api
    admin_created = create_admin_token(client, label="Isolated Admin")
    admin_tok = admin_created["token"]
    admin_id = admin_created["id"]

    # Workspace /mcp token CANNOT access /admin/mcp
    r1 = admin_rpc(client, workspace_token, "tools/list")
    assert r1.status_code == 401

    # Admin /admin/mcp token CANNOT access workspace /mcp
    r2 = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Authorization": f"Bearer {admin_tok}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert r2.status_code == 401

    # Path traversal in tool path parameter is rejected cleanly
    traversal = call_tool(client, admin_tok, "hub_devices", {"action": "update", "device_id": "../settings", "payload": {"enabled": False}})
    assert traversal["isError"] is True
    assert traversal["structuredContent"]["error"]["code"] == "INVALID_ARGUMENTS"

    # Revoking admin token immediately blocks subsequent /admin/mcp calls
    rev = client.post(f"/api/admin-mcp/tokens/{admin_id}/revoke")
    assert rev.status_code == 200
    assert admin_rpc(client, admin_tok, "tools/list").status_code == 401

    # Non-instance-admin user cannot manage admin tokens
    _, reg_user, reg_pw = create_regular_user(app)
    login_as(client, reg_user, reg_pw)
    assert client.get("/api/admin-mcp/tokens").status_code == 403
    assert client.post("/api/admin-mcp/tokens", json={"label": "Sneaky", "days": 10}).status_code == 403


def test_admin_oauth_full_lifecycle_and_isolation(api):
    app, client, _ = api

    reg = client.post("/oauth/register", json={"client_name": "Admin MCP Client", "redirect_uris": [LOOPBACK_REDIRECT]})
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]

    # Cross-scope rejection
    bad_scope = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": LOOPBACK_REDIRECT,
            "scope": WORKSPACE_SCOPE,
            "state": "s1",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "resource": "http://testserver/admin/mcp",
        },
        follow_redirects=False,
    )
    assert bad_scope.status_code == 400

    bad_scope2 = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": LOOPBACK_REDIRECT,
            "scope": ADMIN_SCOPE,
            "state": "s2",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "resource": "http://testserver/mcp",
        },
        follow_redirects=False,
    )
    assert bad_scope2.status_code == 400

    # Valid admin OAuth authorize request
    authz = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": LOOPBACK_REDIRECT,
            "scope": ADMIN_SCOPE,
            "state": "admin-state-1",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "resource": "http://testserver/admin/mcp",
        },
        follow_redirects=False,
    )
    assert authz.status_code == 303
    req_id = parse_qs(urlsplit(authz.headers["location"]).query)["authorize"][0]

    details = client.get(f"/api/oauth/requests/{req_id}")
    assert details.status_code == 200
    djson = details.json()
    assert djson["kind"] == "admin"
    assert djson["instance_admin"] is True
    assert djson["scopes"] == [ADMIN_SCOPE]

    # select-space is rejected for admin OAuth requests
    sel = client.post(
        f"/api/oauth/requests/{req_id}/select-space",
        json={"space_id": "sp_dummy", "selection_version": djson["selection_version"]},
    )
    assert sel.status_code == 400

    # Approving without explicit confirm_admin_access is rejected
    no_confirm = client.post(
        f"/api/oauth/requests/{req_id}/decide",
        json={"allow": True, "selection_version": djson["selection_version"]},
    )
    assert no_confirm.status_code == 400

    # Approve with explicit confirm_admin_access=True
    approved = client.post(
        f"/api/oauth/requests/{req_id}/decide",
        json={"allow": True, "selection_version": djson["selection_version"], "confirm_admin_access": True},
    )
    assert approved.status_code == 200, approved.text
    redirect_q = parse_qs(urlsplit(approved.json()["redirect"]).query)
    assert redirect_q["state"] == ["admin-state-1"]
    assert redirect_q["iss"] == ["http://testserver/admin"]
    code = redirect_q["code"][0]

    # Attempting to exchange admin code for workspace /mcp resource fails
    wrong_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": LOOPBACK_REDIRECT,
            "code_verifier": VERIFIER,
            "resource": "http://testserver/mcp",
        },
    )
    assert wrong_res.status_code == 400
    assert wrong_res.json()["error"] == "invalid_target"

    # Exchange admin code for /admin/mcp tokens
    exchanged = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": LOOPBACK_REDIRECT,
            "code_verifier": VERIFIER,
            "resource": "http://testserver/admin/mcp",
        },
    )
    assert exchanged.status_code == 200, exchanged.text
    tok_data = exchanged.json()
    assert tok_data["access_token"].startswith("rdaa_")
    assert tok_data["refresh_token"].startswith("rdar_")
    assert tok_data["scope"] == ADMIN_SCOPE

    # Admin OAuth token works on /admin/mcp and fails on /mcp
    ok = call_tool(client, tok_data["access_token"], "hub_settings", {"action": "get"})
    assert ok["isError"] is False
    assert ok["structuredContent"]["public_url"] == "http://testserver"

    ws_reject = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Authorization": f"Bearer {tok_data['access_token']}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert ws_reject.status_code == 401

    # Refresh token rotation works and returns new admin tokens
    refreshed = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tok_data["refresh_token"],
            "client_id": client_id,
            "resource": "http://testserver/admin/mcp",
        },
    )
    assert refreshed.status_code == 200, refreshed.text
    ref_data = refreshed.json()
    assert ref_data["access_token"].startswith("rdaa_")
    assert ref_data["refresh_token"] != tok_data["refresh_token"]
    assert call_tool(client, ref_data["access_token"], "hub_settings", {"action": "health"})["isError"] is False

    # OAuth revocation revokes the admin OAuth grant
    rev = client.post("/oauth/revoke", data={"token": ref_data["refresh_token"], "client_id": client_id})
    assert rev.status_code == 200
    assert admin_rpc(client, ref_data["access_token"], "tools/list").status_code == 401


def test_admin_mcp_end_to_end_webui_settings_coverage(api):
    app, client, _ = api
    tok = create_admin_token(client, label="Full Admin")["token"]

    # 1. Help & Discovery
    ov = call_tool(client, tok, "hub_admin_help", {"action": "overview"})
    assert ov["isError"] is False
    assert ov["structuredContent"]["tool_count"] == 17

    tool_doc = call_tool(client, tok, "hub_admin_help", {"action": "tool", "tool_name": "hub_spaces", "action_name": "create"})
    assert tool_doc["isError"] is False
    assert tool_doc["structuredContent"]["actions"]["create"]["path"] == "/api/spaces"

    me = call_tool(client, tok, "hub_admin_help", {"action": "whoami"})
    assert me["isError"] is False
    assert me["structuredContent"]["account"]["instance_admin"] is True

    # 2. System Settings & Admin Tokens
    upd_settings = call_tool(client, tok, "hub_settings", {"action": "update", "payload": {"public_url": "https://hub.example.org"}})
    assert upd_settings["isError"] is False
    assert upd_settings["structuredContent"]["public_url"] == "https://hub.example.org"
    assert call_tool(client, tok, "hub_settings", {"action": "get"})["structuredContent"]["public_url"] == "https://hub.example.org"
    # Restore public_url for subsequent URL checks
    call_tool(client, tok, "hub_settings", {"action": "update", "payload": {"public_url": "http://testserver"}})

    sub_tok = call_tool(client, tok, "hub_settings", {"action": "create_admin_token", "payload": {"label": "Sub Token", "days": 7}})
    assert sub_tok["isError"] is False
    sub_id = sub_tok["structuredContent"]["id"]
    listed_toks = call_tool(client, tok, "hub_settings", {"action": "list_admin_tokens"})
    assert any(t["id"] == sub_id and t["status"] == "active" for t in listed_toks["structuredContent"]["tokens"])
    rev_sub = call_tool(client, tok, "hub_settings", {"action": "revoke_admin_token", "token_id": sub_id})
    assert rev_sub["isError"] is False and rev_sub["structuredContent"]["revoked"] is True

    # 3. Users & OIDC
    users = call_tool(client, tok, "hub_users", {"action": "list"})
    assert users["isError"] is False and len(users["structuredContent"]["users"]) >= 1
    assert call_tool(client, tok, "hub_users", {"action": "list_sessions"})["isError"] is False

    oidc_created = call_tool(
        client,
        tok,
        "hub_oidc",
        {
            "action": "create_provider",
            "payload": {
                "label": "Corp IdP",
                "issuer": "https://idp.example.org/realms/main",
                "client_id": "codepier-client",
                "client_secret": "super-secret-value-1234",
                "discovery_url": "https://idp.example.org/realms/main/.well-known/openid-configuration",
                "enabled": False,
                "admission": "closed",
            },
        },
    )
    assert oidc_created["isError"] is False, oidc_created
    idp_id = oidc_created["structuredContent"]["id"]
    providers = call_tool(client, tok, "hub_oidc", {"action": "list_providers"})
    assert any(p["id"] == idp_id for p in providers["structuredContent"]["providers"])
    assert call_tool(client, tok, "hub_oidc", {"action": "list_targets"})["isError"] is False

    # 4. Devices (create, list, update, rotate, install_ticket, agent_commands, delete)
    dev_created = call_tool(
        client,
        tok,
        "hub_devices",
        {"action": "create", "payload": {"name": "MCP-Created-Device", "hub_url": "http://testserver"}},
    )
    assert dev_created["isError"] is False, dev_created
    dev_id = dev_created["structuredContent"]["pairing"]["device_id"]

    dev_upd = call_tool(client, tok, "hub_devices", {"action": "update", "device_id": dev_id, "payload": {"name": "Renamed-Device", "enabled": True}})
    assert dev_upd["isError"] is False

    ticket = call_tool(
        client,
        tok,
        "hub_devices",
        {
            "action": "install_ticket",
            "device_id": dev_id,
            "payload": {"hub_url": "http://testserver", "platform": "posix", "allow_root": "/tmp"},
        },
    )
    assert ticket["isError"] is False, ticket
    assert "command" in ticket["structuredContent"]

    rot = call_tool(client, tok, "hub_devices", {"action": "rotate", "device_id": dev_id})
    assert rot["isError"] is False and "pairing" in rot["structuredContent"]

    # Runner settings cached/offline read
    rs = call_tool(client, tok, "hub_runner_settings", {"action": "get", "device_id": dev_id})
    assert rs["isError"] is False

    dev_del = call_tool(client, tok, "hub_devices", {"action": "delete", "device_id": dev_id})
    assert dev_del["isError"] is False

    # 5. Workspaces (Spaces), Members, Invites, Execution, Profiles, Connections
    sp = call_tool(
        client,
        tok,
        "hub_spaces",
        {"action": "create", "payload": {"label": "Admin Managed Space"}, "idempotency_key": "idem-space-create-0001"},
    )
    assert sp["isError"] is False, sp
    space_id = sp["structuredContent"]["id"]

    sp_get = call_tool(client, tok, "hub_spaces", {"action": "get", "space_id": space_id})
    assert sp_get["isError"] is False and sp_get["structuredContent"]["label"] == "Admin Managed Space"

    sp_upd = call_tool(
        client,
        tok,
        "hub_spaces",
        {
            "action": "update",
            "space_id": space_id,
            "idempotency_key": "idem-space-update-0001",
            "payload": {"label": "Renamed Admin Space", "active": True, "expected_version": sp_get["structuredContent"]["version"]},
        },
    )
    assert sp_upd["isError"] is False and sp_upd["structuredContent"]["label"] == "Renamed Admin Space"

    # Members & Invites
    assert call_tool(client, tok, "hub_spaces", {"action": "list_members", "space_id": space_id})["isError"] is False
    inv = call_tool(
        client,
        tok,
        "hub_spaces",
        {"action": "create_invite", "space_id": space_id, "payload": {"policy": {}, "days": 3}},
    )
    assert inv["isError"] is False, inv
    invs = call_tool(client, tok, "hub_spaces", {"action": "list_invites", "space_id": space_id})
    assert len(invs["structuredContent"]["invitations"]) == 1
    inv_id = invs["structuredContent"]["invitations"][0]["id"]
    assert call_tool(client, tok, "hub_spaces", {"action": "revoke_invite", "space_id": space_id, "invite_id": inv_id})["isError"] is False

    # Workspace device selection & execution settings
    assert call_tool(client, tok, "hub_spaces", {"action": "get_device_selection", "space_id": space_id})["isError"] is False
    assert call_tool(client, tok, "hub_spaces", {"action": "get_execution", "space_id": space_id, "query": {"details": True}})["isError"] is False

    # OIDC group mapping to the newly created workspace
    mapping = call_tool(
        client,
        tok,
        "hub_oidc",
        {
            "action": "create_mapping",
            "provider_id": idp_id,
            "payload": {"group_name": "devs", "space_id": space_id, "policy": {}},
        },
    )
    assert mapping["isError"] is False, mapping
    map_id = mapping["structuredContent"]["id"]
    assert call_tool(client, tok, "hub_oidc", {"action": "delete_mapping", "mapping_id": map_id})["isError"] is False

    # Access Profiles & Workspace Client Connections
    prof = call_tool(
        client,
        tok,
        "hub_profiles",
        {
            "action": "create_profile",
            "space_id": space_id,
            "idempotency_key": "idem-profile-create-0001",
            "payload": {
                "label": "Compact Reader",
                "policy": {},
                "enabled": True,
                "builtin_tools": "compact",
                "tool_descriptions": "short",
            },
        },
    )
    assert prof["isError"] is False, prof
    prof_id = prof["structuredContent"]["id"]
    assert prof["structuredContent"]["builtin_tools"] == "compact"

    conn = call_tool(
        client,
        tok,
        "hub_profiles",
        {
            "action": "create_connection",
            "space_id": space_id,
            "idempotency_key": "idem-conn-create-0001",
            "payload": {"name": "CI Client", "profile_id": prof_id, "profile_version": 1, "days": 7},
        },
    )
    assert conn["isError"] is False, conn
    conn_id = conn["structuredContent"]["connection_id"]
    assert call_tool(client, tok, "hub_profiles", {"action": "revoke_connection", "space_id": space_id, "connection_id": conn_id})["isError"] is False

    # 6. Inventory & Workspace Listings + Audit + Panel Update
    assert call_tool(client, tok, "hub_folders", {"action": "list"})["isError"] is False
    assert call_tool(client, tok, "hub_storage", {"action": "list_pools"})["isError"] is False
    assert call_tool(client, tok, "hub_vps", {"action": "list_inventory"})["isError"] is False
    assert call_tool(client, tok, "hub_vps", {"action": "list_space", "space_id": space_id})["isError"] is False
    assert call_tool(client, tok, "hub_vps", {"action": "get_selection", "space_id": space_id})["isError"] is False
    assert call_tool(client, tok, "hub_sources", {"action": "list", "space_id": space_id})["isError"] is False
    assert call_tool(client, tok, "hub_projects", {"action": "list"})["isError"] is False
    assert call_tool(client, tok, "hub_projects", {"action": "list", "space_id": space_id})["isError"] is False
    assert call_tool(client, tok, "hub_mcp_gateway", {"action": "space_overview", "space_id": space_id})["isError"] is False
    assert call_tool(client, tok, "hub_external_plugins", {"action": "catalog"})["isError"] is False
    assert call_tool(client, tok, "hub_panel_update", {"action": "status"})["isError"] is False

    # Audit log captures admin_mcp actor
    audit = call_tool(client, tok, "hub_audit", {"action": "audit_list", "query": {"source": "admin_mcp", "limit": 20}})
    assert audit["isError"] is False
    assert any(ev["actor"].startswith("admin_mcp:") for ev in audit["structuredContent"]["events"])
    assert call_tool(client, tok, "hub_audit", {"action": "operations_list"})["isError"] is False
    assert call_tool(client, tok, "hub_audit", {"action": "call_log_list"})["isError"] is False
    assert call_tool(client, tok, "hub_audit", {"action": "audit_sessions"})["isError"] is False
    assert call_tool(client, tok, "hub_audit", {"action": "conversations_list"})["isError"] is False
    assert call_tool(client, tok, "hub_audit", {"action": "approvals_list"})["isError"] is False


def test_admin_mcp_demotion_password_change_and_non_admin_oauth_denied(api):
    app, client, _ = api
    # Create a second instance admin so we can demote them without hitting LAST_ADMIN
    uid2, user2, pw2 = create_regular_user(app, username="second-admin", password="second-admin-password-1234")
    app.state.store.execute("UPDATE iam_users SET instance_admin=1 WHERE user_id=?", (uid2,))

    # Login as second-admin and create an admin MCP token
    login_as(client, user2, pw2)
    tok2 = create_admin_token(client, label="Second Admin Token")["token"]
    assert call_tool(client, tok2, "hub_settings", {"action": "get"})["isError"] is False

    # Change second-admin's password via hub_users -> immediately revokes tok2
    pw_res = call_tool(
        client,
        tok2,
        "hub_users",
        {"action": "change_password", "payload": {"current_password": pw2, "new_password": "new-second-password-5678"}},
    )
    assert pw_res["isError"] is False
    assert pw_res["structuredContent"]["relogin_required"] is True
    assert admin_rpc(client, tok2, "tools/list").status_code == 401

    # Re-login as second-admin, create a new token, then demote via first admin
    login_as(client, user2, "new-second-password-5678")
    tok2b = create_admin_token(client, label="Before Demote")["token"]
    assert admin_rpc(client, tok2b, "tools/list").status_code == 200

    # Demote second-admin using tok2b? No, check via DB/first-admin or self-demote (first admin still active!)
    users = call_tool(client, tok2b, "hub_users", {"action": "list"})["structuredContent"]["users"]
    u2_row = next(u for u in users if u["id"] == uid2)
    demote = call_tool(
        client,
        tok2b,
        "hub_users",
        {"action": "update", "user_id": uid2, "payload": {"active": True, "instance_admin": False, "expected_version": u2_row["version"]}},
    )
    assert demote["isError"] is False
    assert admin_rpc(client, tok2b, "tools/list").status_code == 401

    # Regular (demoted) user cannot approve Admin OAuth consent
    login_as(client, user2, "new-second-password-5678")
    reg = client.post("/oauth/register", json={"client_name": "Sneaky Client", "redirect_uris": [LOOPBACK_REDIRECT]})
    cid = reg.json()["client_id"]
    authz = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": LOOPBACK_REDIRECT,
            "scope": ADMIN_SCOPE,
            "state": "sneaky",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "resource": "http://testserver/admin/mcp",
        },
        follow_redirects=False,
    )
    req_id = parse_qs(urlsplit(authz.headers["location"]).query)["authorize"][0]
    detail = client.get(f"/api/oauth/requests/{req_id}").json()
    assert detail["kind"] == "admin"
    assert detail["instance_admin"] is False
    denied = client.post(
        f"/api/oauth/requests/{req_id}/decide",
        json={"allow": True, "selection_version": detail["selection_version"], "confirm_admin_access": True},
    )
    assert denied.status_code == 403


def test_admin_mcp_schema_migration_on_existing_database(tmp_path):
    directory = tmp_path / "hub"
    Store(directory).close()
    with sqlite3.connect(directory / "hub.sqlite3") as db:
        db.execute("DROP TABLE admin_oauth_refresh_receipts")
        db.execute("DROP TABLE admin_mcp_tokens")
        db.execute("DROP TABLE admin_mcp_grants")
    store = Store(directory)
    try:
        tables = {r["name"] for r in store.all("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"admin_mcp_grants", "admin_mcp_tokens", "admin_oauth_refresh_receipts"} <= tables
    finally:
        store.close()
