"""Dual-era authenticated Hub Admin MCP over a dedicated stateless HTTP endpoint (/admin/mcp).

Strictly isolated from workspace /mcp credentials:
- Only dedicated Admin MCP PATs (rdadm_...) and Admin OAuth tokens (rdaa_... bound
  to resource <public_url>/admin/mcp and scope codepier.admin) are accepted.
- Workspace /mcp grants and tokens are never accepted on /admin/mcp, and Admin MCP
  credentials are never accepted on /mcp.
- Every tool call executes through the Hub's real FastAPI endpoints in-process using
  a live-verified instance administrator identity, preserving all Pydantic validation,
  optimistic concurrency, idempotency, audit logging, and SSE updates.
"""
from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from hub.admin_mcp_catalog import (
    ADMIN_MCP_INSTRUCTIONS,
    ADMIN_TOOLS_CATALOG,
    describe_overview,
    describe_tool,
    list_admin_tools,
    resolve_call,
)
from hub.auth import ADMIN_MCP_SCOPE_KEY, Auth
from hub.db_worker import database_endpoint
from hub.mcp_request_audit import mark, request_id
from hub.runtime import Runtime
from shared.config import env_csv
from shared.mcp_presentation import error_view
from shared.mcp_protocol import (
    LEGACY,
    PREFIX,
    SUPPORTED,
    ProtocolError,
    is_modern,
    validate_modern,
)
from shared.util import DevError, VERSION, valid_json_value
from shared.workspace_contracts import ADMIN_SCOPE

ADMIN_SERVER_INFO = {
    "name": "codepier-hub-admin",
    "version": VERSION,
    "title": "CodePier Hub Admin",
}

MAX_INTERNAL_RESPONSE_BYTES = 4 * 1024 * 1024


class AdminTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str = Field(min_length=1, max_length=80)
    days: int = Field(default=90, ge=1, le=365)


def _admin_capabilities() -> dict[str, Any]:
    return {"tools": {}, "resources": {}, "prompts": {}, "extensions": {}}


def _complete_admin(result: dict[str, Any]) -> dict[str, Any]:
    return {
        **result,
        "resultType": "complete",
        "_meta": {**result.get("_meta", {}), PREFIX + "serverInfo": dict(ADMIN_SERVER_INFO)},
    }


def _query_pairs(query: dict[str, Any]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key, value in query.items():
        if value is None:
            continue
        if isinstance(value, bool):
            pairs.append((str(key), "true" if value else "false"))
        elif isinstance(value, (list, tuple)):
            for item in value:
                if item is not None:
                    pairs.append((str(key), "true" if item is True else "false" if item is False else str(item)))
        else:
            pairs.append((str(key), str(value)))
    return pairs


async def call_internal_api(
    app,
    auth: Auth,
    token_hash: str,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    client_host: str = "127.0.0.1",
) -> tuple[int, Any]:
    """Invoke a Hub FastAPI endpoint in-process under a verified Admin MCP token."""
    query_string = urlencode(_query_pairs(query or {})).encode("ascii") if query else b""
    body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else b""
    headers: list[tuple[bytes, bytes]] = [
        (b"host", b"internal.codepier.local"),
        (b"accept", b"application/json"),
    ]
    if json_body is not None:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body_bytes)).encode("ascii")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("ascii"),
        "root_path": "",
        "query_string": query_string,
        "headers": headers,
        "client": (client_host, 0),
        "server": ("internal.codepier.local", 443),
        "state": {},
        ADMIN_MCP_SCOPE_KEY: auth.make_admin_mcp_scope(token_hash),
    }

    sent_request = False

    async def receive():
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 500
    response_headers: dict[str, str] = {}
    chunks = bytearray()

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(message["status"])
            for k, v in message.get("headers", []):
                response_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif message["type"] == "http.response.body":
            part = message.get("body", b"")
            if len(chunks) + len(part) > MAX_INTERNAL_RESPONSE_BYTES:
                raise DevError("RESPONSE_TOO_LARGE", "Internal API response exceeded size limit", 502)
            chunks.extend(part)

    await app(scope, receive, send)
    raw = bytes(chunks)
    if not raw:
        return status_code, {"ok": 200 <= status_code < 300}
    content_type = response_headers.get("content-type", "")
    if "application/json" in content_type or raw[:1] in (b"{", b"["):
        try:
            return status_code, json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            pass
    return status_code, {"text": raw.decode("utf-8", errors="replace")}


def _tool_success(value: Any) -> dict[str, Any]:
    structured = value if isinstance(value, dict) else {"result": value}
    return {
        "content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False)}],
        "structuredContent": structured,
        "isError": False,
    }


def _tool_error(code: str, message: str, *, status: int | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if status is not None:
        err["status"] = status
    if details:
        for k, v in details.items():
            if k not in err:
                err[k] = v
    body = {"error": error_view(err)}
    return {
        "content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
        "structuredContent": body,
        "isError": True,
    }


def make_admin_mcp_router(auth: Auth, runtime: Runtime, public_url):
    router = APIRouter()
    store = runtime.store

    def public_admin_grant(row: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        expires = row.get("expires")
        if row["revoked"]:
            status = "revoked"
        elif expires and expires <= now:
            status = "expired"
        elif not expires:
            status = "pending"
        else:
            status = "active"
        return {
            "id": row["id"],
            "label": row["label"],
            "kind": "oauth" if row["client_id"] else "pat",
            "client_id": row["client_id"],
            "owner_user_id": row["user_id"],
            "owner_username": row.get("username") or "",
            "status": status,
            "created": row["created"],
            "expires": expires,
        }

    # --- Panel / Admin API for managing Admin MCP tokens & OAuth grants ---

    @router.get("/api/admin-mcp/tokens")
    @database_endpoint(store)
    def list_admin_tokens(request: Request):
        auth.instance(request)
        rows = store.all(
            """SELECT g.*, u.username,
                      (SELECT max(expires) FROM admin_mcp_tokens t
                       WHERE t.grant_id=g.id AND t.kind IN ('pat','access','refresh')) AS expires
               FROM admin_mcp_grants g
               JOIN users u ON u.id=g.user_id
               ORDER BY g.created DESC, g.id"""
        )
        return {
            "endpoint": public_url() + "/admin/mcp",
            "scope": ADMIN_SCOPE,
            "tokens": [public_admin_grant(r) for r in rows],
        }

    @router.post("/api/admin-mcp/tokens", status_code=201)
    @database_endpoint(store)
    def create_admin_token(request: Request, body: AdminTokenCreate):
        principal = auth.instance(request, True)
        result = auth.issue_admin_grant(principal, body.label, body.days)
        return {
            **result,
            "endpoint": public_url() + "/admin/mcp",
            "scope": ADMIN_SCOPE,
            "note": "此管理员凭据仅本次显示，具有完整 Hub 实例管理权限，请妥善保存。",
        }

    @router.post("/api/admin-mcp/tokens/{token_id}/revoke")
    @database_endpoint(store)
    def revoke_admin_token(token_id: str, request: Request):
        principal = auth.instance(request, True)
        with store.transaction():
            row = store.one("SELECT * FROM admin_mcp_grants WHERE id=?", (token_id,))
            if not row:
                raise DevError("ADMIN_TOKEN_NOT_FOUND", "找不到该管理员 MCP 凭据", 404)
            store.db.execute("UPDATE admin_mcp_grants SET revoked=1 WHERE id=?", (token_id,))
            store.db.execute("DELETE FROM admin_oauth_refresh_receipts WHERE grant_id=?", (token_id,))
            store.audit(
                principal.actor,
                "admin_mcp.token_revoked",
                token_id,
                detail={"label": row["label"], "owner_user_id": row["user_id"]},
                commit=False,
            )
        return {"id": token_id, "revoked": True}

    # --- Stateless Dual-Era HTTP MCP Endpoint at /admin/mcp ---

    def failure(identifier, code, message, status=200, data=None, headers=None):
        mark("rejected", error_code=code, outcome="protocol_error")
        error = {"code": code, "message": error_view(message)}
        if data is not None:
            error["data"] = error_view(data)
        return JSONResponse(
            {"jsonrpc": "2.0", "id": identifier, "error": error},
            status_code=status,
            headers={
                "Cache-Control": "no-store",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Expose-Headers": "WWW-Authenticate, Retry-After",
                **(headers or {}),
            },
        )

    def origin_allowed(request: Request) -> bool:
        origin = request.headers.get("origin")
        allowed = {f"{request.url.scheme}://{request.url.netloc}", public_url(), "https://chatgpt.com"}
        allowed.update(v for v in env_csv("MCP_ALLOWED_ORIGINS") if v)
        return not origin or origin in allowed

    @router.options("/admin/mcp")
    @database_endpoint(store)
    def admin_mcp_options(request: Request):
        if not origin_allowed(request):
            return failure(None, -32000, "Origin not allowed", 403)
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": request.headers.get("origin", "*"),
                "Access-Control-Allow-Methods": "POST,GET,DELETE,OPTIONS",
                "Access-Control-Allow-Headers": "Authorization,Content-Type,Accept,MCP-Protocol-Version,Mcp-Method,Mcp-Name",
                "Access-Control-Max-Age": "600",
            },
        )

    @router.api_route("/admin/mcp", methods=["GET", "DELETE"])
    @database_endpoint(store)
    def admin_mcp_unused(request: Request):
        if not origin_allowed(request):
            return failure(None, -32000, "Origin not allowed", 403)
        return Response(status_code=405, headers={"Allow": "POST, OPTIONS"})

    @router.post("/admin/mcp")
    async def admin_mcp(request: Request):
        if not await store.run(origin_allowed, request):
            return failure(None, -32000, "Origin not allowed", 403)
        origin = request.headers.get("origin")
        public_base = await store.run(public_url)
        if any(key in request.query_params for key in ("authorization", "role", "space", "profile", "catalog", "schemas")):
            return failure(None, -32602, "Admin MCP does not accept URL authorization selectors", 400)
        mark("authenticate")
        try:
            principal = await store.run(auth.admin_bearer, request)
        except DevError as exc:
            metadata_url = public_base + "/.well-known/oauth-protected-resource/admin/mcp"
            headers = {"WWW-Authenticate": f'Bearer resource_metadata="{metadata_url}", scope="{ADMIN_SCOPE}"'}
            if exc.code in {"ENTITLEMENTS_STALE", "ENTITLEMENTS_UNAVAILABLE"}:
                headers = {"Retry-After": "10"} if exc.status == 503 else {}
            return failure(
                None,
                -32001,
                exc.message,
                exc.status,
                data={"code": exc.code, **exc.details},
                headers=headers,
            )
        mark("authenticated")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return failure(None, -32600, "Content-Type must be application/json", 415)
        accept = request.headers.get("accept", "").lower()
        if "application/json" not in accept or "text/event-stream" not in accept:
            return failure(None, -32600, "Accept must include application/json and text/event-stream", 406)
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            return failure(None, -32700, "Parse error", 400)
        if not valid_json_value(body):
            return failure(None, -32600, "Invalid JSON values or excessive nesting", 400)
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
            return failure(None, -32600, "Expected one JSON-RPC request; batches are not supported", 400)
        identifier = body.get("id")
        if "id" in body and (isinstance(identifier, bool) or not isinstance(identifier, (str, int))):
            return failure(None, -32600, "Invalid request ID", 400)
        modern = is_modern(body, request.headers)
        method = body["method"]
        params = body.get("params", {})
        mark("parsed", method=method)
        if not isinstance(params, dict):
            return failure(identifier, -32602, "params must be an object", 400 if modern else 200)
        metadata = params.get("_meta", {})
        if not isinstance(metadata, dict):
            return failure(identifier, -32602, "_meta must be an object", 400 if modern else 200)

        if modern:
            if "id" not in body:
                return failure(None, -32601, "No HTTP client notifications are implemented for 2026-07-28", 404)
            try:
                for header in ("mcp-protocol-version", "mcp-method", "mcp-name"):
                    if len(request.headers.getlist(header)) > 1:
                        raise ProtocolError(-32020, "Duplicate request metadata headers")
                validate_modern(body, request.headers)
            except ProtocolError as exc:
                return failure(identifier, exc.code, exc.message, 400, exc.data)
        else:
            version = request.headers.get("mcp-protocol-version")
            if version and version not in LEGACY:
                return failure(identifier, -32600, "Unsupported MCP-Protocol-Version", 400)
        mark("protocol_validated", protocol="modern" if modern else "legacy")
        if "id" not in body:
            return Response(status_code=202)

        client_host = request.client.host if request.client else "127.0.0.1"

        async def internal(http_method: str, path: str, query=None, payload=None):
            return await call_internal_api(
                request.app,
                auth,
                principal.admin_token_hash,
                http_method,
                path,
                query=query,
                json_body=payload,
                client_host=client_host,
            )

        try:
            if method == "initialize" and not modern:
                offered = params.get("protocolVersion", "")
                if not isinstance(offered, str):
                    return failure(identifier, -32602, "protocolVersion must be a string")
                result = {
                    "protocolVersion": offered if offered in LEGACY else "2025-11-25",
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": dict(ADMIN_SERVER_INFO),
                    "instructions": ADMIN_MCP_INSTRUCTIONS,
                }
            elif method == "ping" and not modern:
                result = {}
            elif method == "server/discover" and modern:
                if set(params) - {"_meta"}:
                    return failure(identifier, -32602, "Discovery accepts only standard metadata", 400)
                result = {
                    "supportedVersions": SUPPORTED,
                    "capabilities": _admin_capabilities(),
                    "instructions": ADMIN_MCP_INSTRUCTIONS,
                    "ttlMs": 0,
                    "cacheScope": "private",
                }
            elif method == "tools/list":
                result = {"tools": list_admin_tools()}
            elif method == "tools/call":
                name = params.get("name")
                arguments = params.get("arguments", {})
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    return failure(identifier, -32602, "Expected tool name and arguments object", 400 if modern else 200)
                if name not in ADMIN_TOOLS_CATALOG:
                    mark("tool_error", error_code="UNKNOWN_TOOL", outcome="tool_error")
                    if modern:
                        return failure(identifier, -32602, "Unknown tool", 400)
                    result = _tool_error("UNKNOWN_TOOL", f"Unknown Admin MCP tool: {name}", status=404)
                else:
                    mark("route_resolved", tool=name)
                    try:
                        mark("invoke_started")
                        if name == "hub_admin_help":
                            extra = set(arguments) - {"action", "tool_name", "action_name"}
                            if extra:
                                raise DevError("INVALID_ARGUMENTS", "Unexpected arguments: " + ", ".join(sorted(extra)))
                            action = arguments.get("action")
                            if action == "overview":
                                result = _tool_success(describe_overview())
                            elif action == "tool":
                                tname = arguments.get("tool_name")
                                aname = arguments.get("action_name")
                                if not isinstance(tname, str) or not tname:
                                    raise DevError("INVALID_ARGUMENTS", "tool_name is required when action='tool'")
                                if aname is not None and not isinstance(aname, str):
                                    raise DevError("INVALID_ARGUMENTS", "action_name must be a string")
                                result = _tool_success(describe_tool(tname, aname))
                            elif action == "whoami":
                                s_me, me_data = await internal("GET", "/api/iam/me")
                                s_set, set_data = await internal("GET", "/api/settings")
                                if s_me >= 400:
                                    err = me_data.get("error", {}) if isinstance(me_data, dict) else {}
                                    result = _tool_error(str(err.get("code", "ERROR")), str(err.get("message", "Request failed")), status=s_me, details=err)
                                else:
                                    result = _tool_success({
                                        "actor": principal.actor,
                                        "account": me_data,
                                        "settings": set_data if s_set < 400 else {},
                                    })
                            else:
                                raise DevError("INVALID_ARGUMENTS", "action must be one of: overview, tool, whoami")
                        else:
                            http_method, path, query, payload = resolve_call(name, arguments)
                            status_code, data = await internal(http_method, path, query=query, payload=payload)
                            if status_code >= 400:
                                err = data.get("error", {}) if isinstance(data, dict) else {}
                                code = str(err.get("code") or f"HTTP_{status_code}")
                                msg = str(err.get("message") or f"Hub API returned status {status_code}")
                                details = {k: v for k, v in err.items() if k not in {"code", "message"}} if isinstance(err, dict) else {}
                                result = _tool_error(code, msg, status=status_code, details=details)
                            else:
                                result = _tool_success(data)
                        mark("tool_returned", outcome="tool_error" if result.get("isError") else "complete")
                    except DevError as exc:
                        mark("tool_error", error_code=exc.code, outcome="tool_error")
                        result = _tool_error(exc.code, exc.message, status=exc.status, details=exc.details)
            elif method == "resources/list":
                result = {
                    "resources": [
                        {
                            "uri": "codepier-admin://settings",
                            "name": "Hub Instance Settings",
                            "mimeType": "application/json",
                        },
                        {
                            "uri": "codepier-admin://guide",
                            "name": "Hub Admin MCP Tool Guide",
                            "mimeType": "application/json",
                        },
                    ]
                }
            elif method == "resources/templates/list":
                result = {"resourceTemplates": []}
            elif method == "resources/read":
                uri = params.get("uri")
                if uri == "codepier-admin://settings":
                    status_code, data = await internal("GET", "/api/settings")
                    if status_code >= 400:
                        return failure(identifier, -32000, "Failed to read settings", status_code if modern else 200)
                    item = {"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}
                elif uri == "codepier-admin://guide":
                    item = {"uri": uri, "mimeType": "application/json", "text": json.dumps(describe_overview(), ensure_ascii=False)}
                else:
                    return failure(identifier, -32602 if modern else -32002, "Resource not found", 404 if modern else 200)
                await store.run(store.audit, principal.actor, "admin_mcp.resources_read", uri)
                result = {"contents": [item]}
            elif method == "prompts/list":
                result = {
                    "prompts": [
                        {
                            "name": "audit_hub_configuration",
                            "description": "Inspect CodePier Hub settings, spaces, devices, profiles, and OIDC configuration before making changes",
                            "arguments": [],
                        }
                    ]
                }
            elif method == "prompts/get":
                if params.get("name") != "audit_hub_configuration":
                    return failure(identifier, -32602, "Unknown prompt", 400 if modern else 200)
                result = {
                    "description": "Read-first Hub administration workflow",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": (
                                    "Inspect current Hub settings (hub_settings action=get), workspaces "
                                    "(hub_spaces action=list), devices (hub_devices action=list), and users "
                                    "(hub_users action=list) first. Use hub_admin_help(action='tool', tool_name=...) "
                                    "to check exact fields and expected_version / idempotency_key requirements before "
                                    "applying any changes."
                                ),
                            },
                        }
                    ],
                }
            else:
                return failure(
                    identifier,
                    -32601,
                    "Method not found",
                    404 if modern else 200,
                    {"supported": SUPPORTED} if method == "initialize" else None,
                )

            if modern:
                if method in {"server/discover", "tools/list", "prompts/list", "resources/list", "resources/read", "resources/templates/list"}:
                    result = {**result, "ttlMs": 0, "cacheScope": "private"}
                result = _complete_admin(result)
            correlation = request_id()
            if modern and correlation:
                result = {**result, "_meta": {**result.get("_meta", {}), "com.codepier/requestId": correlation}}
            return JSONResponse(
                {"jsonrpc": "2.0", "id": identifier, "result": result},
                headers={
                    "Cache-Control": "no-store",
                    "Access-Control-Allow-Origin": origin or "*",
                    "Vary": "Authorization, MCP-Protocol-Version",
                },
            )
        except ProtocolError as exc:
            return failure(identifier, exc.code, exc.message, 400, exc.data)
        except DevError as exc:
            return failure(identifier, -32000, error_view(exc.message), exc.status if modern else 200, {"code": exc.code})

    return router
