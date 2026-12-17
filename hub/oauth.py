"""Space-bound multi-user OAuth authorization code + S256 PKCE, DCR and rotating refresh tokens.

Public clients and confidential clients using client_secret_post. Explicit
per-authorization consent, resource-bound grants and exact registered redirects.
"""
from __future__ import annotations
from hub.db_worker import database_endpoint
from shared.config import env_bool, env_csv
import base64
import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from hub.auth import Auth
from hub.auth_policy import REFRESH_TOMBSTONE_SECONDS
from hub.access_profiles import effective_grant
from hub.runtime import Runtime
from shared.crypto import digest, token
from shared.util import DevError, valid_json_value
from shared.mcp_protocol import DEFAULT_OAUTH_REDIRECT_HOSTS
from shared.workspace_contracts import ADMIN_SCOPE, WORKSPACE_SCOPE
from hub import iam


# One OAuth delegation scope; resource actions are selected in workspace Profiles.
OAUTH_SCOPES = [WORKSPACE_SCOPE]
ADMIN_OAUTH_SCOPES = [ADMIN_SCOPE]
CLIENT_AUTH_METHODS = ["none", "client_secret_post"]
DCR_CLIENT_LIMIT = 4096
LOGGER = logging.getLogger("uvicorn.error")
GEMINI_REDIRECT = re.compile(
    r"https://oauth-redirect(?:-sandbox|-test)?\.googleusercontent\.com/[ar]/[A-Za-z0-9_-][A-Za-z0-9._~-]*"
)


class OAuth:
    def __init__(self, auth: Auth, runtime: Runtime, public_url):
        self.auth, self.runtime, self.store = auth, runtime, auth.store
        self.public_url = public_url
        self.auth.resource = self.resource
        self.auth.admin_resource = self.admin_resource
        self.store.oauth_resource = self.resource
        self.store.admin_oauth_resource = self.admin_resource
        self.redirect_hosts = {host.lower() for host in env_csv("OAUTH_REDIRECT_HOSTS", DEFAULT_OAUTH_REDIRECT_HOSTS)}
        self.redirect_uris = frozenset(env_csv("OAUTH_REDIRECT_URIS"))
        self.allow_gemini_redirects = env_bool("OAUTH_ALLOW_GEMINI_REDIRECTS", True)
        self.router = APIRouter()
        self.routes()

    def resource(self):
        return self.public_url() + "/mcp"

    def admin_resource(self):
        return self.public_url() + "/admin/mcp"

    def throttle(self, request: Request):
        ip = "oauth:" + (request.client.host if request.client else "unknown")
        now = time.time()
        self.store.execute("DELETE FROM login_attempts WHERE at<?", (now - 900,))
        count = self.store.one("SELECT count(*) AS n FROM login_attempts WHERE ip=? AND at>?", (ip, now - 60))["n"]
        if count >= 30:
            raise DevError("OAUTH_THROTTLED", "授权请求过多，请稍后重试", 429)
        self.store.execute("INSERT INTO login_attempts VALUES (?,?)", (ip, now))
        with self.store.lock, self.store.db:
            self.store.db.execute("DELETE FROM oauth_requests WHERE expires<=? OR used=1", (now,))
            self.store.db.execute("DELETE FROM oauth_codes WHERE expires<=?", (now,))
            self.store.db.execute("DELETE FROM oauth_refresh_receipts WHERE expires<=?", (now,))
            self.store.db.execute("DELETE FROM tokens WHERE expires<=?", (now,))
            self.store.db.execute("DELETE FROM admin_oauth_refresh_receipts WHERE expires<=?", (now,))
            self.store.db.execute("DELETE FROM admin_mcp_tokens WHERE expires<=?", (now,))

    def validate_redirect(self, value: str):
        try:
            if not isinstance(value, str) or not valid_json_value(value) or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\#*" for c in value):
                raise ValueError()
            u = urlsplit(value)
            if not u.hostname or u.username is not None or u.password is not None or u.fragment:
                raise ValueError()
            if u.scheme != "https" and not (u.scheme == "http" and u.hostname in {"127.0.0.1", "localhost", "::1"}):
                raise ValueError()
            if u.port is not None and not 1 <= u.port <= 65535:
                raise ValueError()
            exact_https = u.scheme == "https" and value in self.redirect_uris
            gemini_https = self.allow_gemini_redirects and GEMINI_REDIRECT.fullmatch(value)
            if u.hostname not in self.redirect_hosts and not exact_https and not gemini_https:
                raise ValueError()
            if "iss" in parse_qs(u.query, keep_blank_values=True):
                raise ValueError()
        except (ValueError, TypeError) as exc:
            raise DevError("INVALID_REDIRECT", "请使用允许的完整 HTTPS 回调地址（本机回调可用 HTTP），且不含通配符或 iss 参数") from exc
        return value

    def client_secret_matches(self, form):
        client = self.store.one("SELECT secret_hash FROM oauth_clients WHERE id=?", (form.get("client_id", ""),))
        if not client or client['secret_hash'] is None:
            # The grant-specific checks verify the client ID for public clients too.
            return True
        return hmac.compare_digest(client['secret_hash'], digest(form.get('client_secret', '')))

    def auth_request(self, params, *, validate_only: bool = False):
        client_id = params.get("client_id", "")
        client = self.store.one("SELECT * FROM oauth_clients WHERE id=?", (client_id,))
        if not client:
            raise DevError("INVALID_CLIENT", "未知 OAuth 客户端")
        redirect = params.get("redirect_uri")
        if not isinstance(redirect, str) or not redirect:
            raise DevError("INVALID_REDIRECT", "缺少回调地址 redirect_uri；请从原客户端重新发起连接")
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\#*" for c in redirect):
            raise DevError("INVALID_REDIRECT", "回调地址格式损坏（含空白、控制字符或非法分隔符）；请从原客户端重新发起连接")
        if redirect not in json.loads(client["redirects"]):
            raise DevError("INVALID_REDIRECT", "回调地址与客户端登记地址不一致；请从原客户端重新发起连接")
        self.validate_redirect(redirect)
        if params.get("response_type") != "code":
            raise DevError("UNSUPPORTED_RESPONSE_TYPE", "仅支持授权码流程")
        challenge = params.get("code_challenge", "")
        if params.get("code_challenge_method") != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge):
            raise DevError("INVALID_PKCE", "必须使用 S256 PKCE")
        resource = params.get("resource", self.resource())
        if resource == self.admin_resource():
            scopes = params.get("scope", ADMIN_SCOPE).split()
            if scopes != [ADMIN_SCOPE]:
                raise DevError("INVALID_SCOPE", "Only codepier.admin is supported for Hub Admin MCP")
        elif resource == self.resource():
            scopes = params.get("scope", WORKSPACE_SCOPE).split()
            if scopes != [WORKSPACE_SCOPE]:
                raise DevError("INVALID_SCOPE", "Only codepier.workspace is supported; choose resource permissions at workspace/Profile consent")
        else:
            raise DevError("INVALID_TARGET", "资源标识不匹配")
        state = params.get("state", "")
        if len(state) > 2048:
            raise DevError("INVALID_STATE", "state 过长")
        if validate_only:
            return None
        id = token(24)
        self.store.execute("INSERT INTO oauth_requests(id,client_id,redirect_uri,challenge,state,scopes,resource,expires,used) VALUES (?,?,?,?,?,?,?,?,0)",
             (id, client_id, redirect, challenge, state, json.dumps(sorted(set(scopes))), resource, time.time() + 600))
        return id

    def recover_authorization_link(self, params: dict) -> str | None:
        """Restart one observed damaged Antigravity callback link on-origin; never authorize it directly."""
        broken = "h ttps://antigravity.google/oauth-callback"
        canonical = "https://antigravity.google/oauth-callback"
        if params.get("redirect_uri") != broken:
            return None
        supported = {"client_id", "redirect_uri", "response_type", "code_challenge", "code_challenge_method", "resource", "scope", "state"}
        if set(params) - supported:
            return None
        client = self.store.one("SELECT redirects FROM oauth_clients WHERE id=?", (params.get("client_id", ""),))
        if not client or json.loads(client["redirects"]) != [canonical]:
            return None
        corrected = {**params, "redirect_uri": canonical}
        self.auth_request(corrected, validate_only=True)
        return "/oauth/authorize?" + urlencode(corrected)

    def get_request(self, id):
        row = self.store.one("SELECT r.*,c.name AS client_name FROM oauth_requests r JOIN oauth_clients c ON c.id=r.client_id WHERE r.id=? AND r.used=0 AND r.expires>?", (id, time.time()))
        if not row:
            raise DevError("AUTH_REQUEST_EXPIRED", "授权请求已过期或已经处理，请从 MCP 客户端重新连接", 410)
        return row

    def bound_request(self, identifier, request, principal, *, select_space=False, expected_version=None):
        session = self.auth.session(request)
        row = self.get_request(identifier)
        if row['bound_user_id'] is not None and (row['bound_user_id'] != principal.user_id or row['bound_session_hash'] != session['id_hash']):
            raise DevError('CONSENT_IDENTITY_CHANGED', 'This consent request belongs to another login session', 403)
        if row['bound_user_id'] is None:
            self.store.db.execute('UPDATE oauth_requests SET bound_user_id=?,bound_session_hash=? WHERE id=? AND used=0',
                                  (principal.user_id, session['id_hash'], identifier))
            row.update(bound_user_id=principal.user_id, bound_session_hash=session['id_hash'])
        if select_space:
            if type(expected_version) is not int or expected_version != row['selection_version']:
                raise DevError('CONSENT_SELECTION_CHANGED', 'The workspace selection changed in another page; reload consent', 409)
            iam.membership(self.store, principal.user_id, principal.space_id)
            self.store.db.execute('UPDATE oauth_requests SET space_id=?,selection_version=selection_version+1 WHERE id=? AND used=0',
                                  (principal.space_id, identifier))
            row.update(space_id=principal.space_id, selection_version=row['selection_version']+1)
        return row

    def redirect(self, row, **params):
        u = urlsplit(self.validate_redirect(row['redirect_uri']))
        # The saved resource identifies the issuer that began this authorization.
        extra = urlencode({**params, 'state': row['state'], 'iss': row['resource'].removesuffix('/mcp')})
        return urlunsplit((u.scheme, u.netloc, u.path, u.query + ("&" if u.query else "") + extra, ""))

    def renewal_scopes(self, grant):
        # Refresh preserves a valid credential through transient IdP synchronization
        # failures. Explicit account, membership and connection revocation still wins.
        if not grant or grant['revoked'] or not grant.get('space_id') or not grant.get('profile_id'):
            raise DevError('INVALID_TOKEN', 'Connection is revoked or lacks a workspace/Profile binding', 401)
        user = iam.user_security(self.store, grant['user_id'])
        if user['epoch'] != grant['user_epoch']:
            raise DevError('INVALID_TOKEN', 'Account credentials were revoked', 401)
        identity = iam.check_identity(self.store, grant.get('identity_id'), require_fresh=False)
        if identity and identity['user_id'] != grant['user_id']:
            raise DevError('INVALID_TOKEN', 'External identity does not belong to this connection', 401)
        iam.membership(self.store, grant['user_id'], grant['space_id'])
        profile = self.store.one('SELECT id FROM access_profiles WHERE id=? AND space_id=?',
                                (grant['profile_id'], grant['space_id']))
        if not profile or grant['consent_mode'] not in {'fixed', 'live'}:
            raise DevError('INVALID_TOKEN', 'The bound workspace Profile no longer exists', 401)
        return {WORKSPACE_SCOPE}

    def renewal_admin_scopes(self, grant, *, require_fresh=False):
        if not grant or grant['revoked']:
            raise DevError('INVALID_TOKEN', 'Admin MCP grant is revoked', 401)
        user = iam.user_security(self.store, grant['user_id'])
        if user['epoch'] != grant['user_epoch']:
            raise DevError('INVALID_TOKEN', 'Account credentials were revoked', 401)
        if not user['instance_admin']:
            raise DevError('INVALID_TOKEN', 'Account is no longer an instance administrator', 401)
        identity = iam.check_identity(self.store, grant.get('identity_id'), require_fresh=require_fresh)
        if identity and identity['user_id'] != grant['user_id']:
            raise DevError('INVALID_TOKEN', 'External identity does not belong to this connection', 401)
        return {ADMIN_SCOPE}

    def new_admin_tokens(self, grant_id: str, *, renewal=False):
        self.store.require_transaction()
        grant = self.store.one("SELECT * FROM admin_mcp_grants WHERE id=?", (grant_id,))
        self.renewal_admin_scopes(grant, require_fresh=not renewal)
        now = time.time()
        policy = self.auth.policy
        access, refresh = "rdaa_" + token(), "rdar_" + token()
        self.store.db.execute("INSERT INTO admin_mcp_tokens VALUES (?,?,?,'access',?,?)",
                              ('admt_' + token(16), digest(access), grant_id, now + policy.access_seconds, now))
        self.store.db.execute("INSERT INTO admin_mcp_tokens VALUES (?,?,?,'refresh',?,?)",
                              ('admt_' + token(16), digest(refresh), grant_id, policy.refresh_deadline(now), now))
        return {"access_token": access, "token_type": "Bearer", "expires_in": policy.access_seconds,
                "refresh_token": refresh, "scope": ADMIN_SCOPE}

    def refresh_admin_tokens(self, form):
        def rejected(error='invalid_grant'):
            return JSONResponse({'error': error}, status_code=400,
                                headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})
        with self.store.transaction():
            expected_resource = self.admin_resource()
            if form.get('resource') is not None and form['resource'] != expected_resource:
                return rejected('invalid_target')
            now = time.time()
            row = self.store.one(
                "SELECT t.*,g.client_id,g.revoked,g.resource FROM admin_mcp_tokens t "
                "JOIN admin_mcp_grants g ON g.id=t.grant_id WHERE t.hash=? AND t.kind IN ('refresh','refresh_used')",
                (digest(form.get('refresh_token', '')),),
            )
            if (not row or row['revoked'] or row['expires'] <= now
                    or row['client_id'] != form.get('client_id') or row['resource'] != expected_resource):
                return rejected()
            grant = self.store.one('SELECT * FROM admin_mcp_grants WHERE id=?', (row['grant_id'],))
            if form.get('scope') is not None and set(form['scope'].split()) != {ADMIN_SCOPE}:
                return rejected('invalid_scope')
            self.renewal_admin_scopes(grant)
            actor = 'oauth:' + row['client_id']
            if row['kind'] == 'refresh_used':
                receipt = self.store.one(
                    'SELECT * FROM admin_oauth_refresh_receipts WHERE predecessor_hash=? AND grant_id=? AND expires>?',
                    (row['hash'], row['grant_id'], now),
                )
                if receipt and self.auth.policy.refresh_retry_seconds:
                    successor = self.store.one(
                        "SELECT 1 FROM admin_mcp_tokens WHERE hash=? AND grant_id=? AND kind='refresh' AND expires>?",
                        (receipt['successor_hash'], row['grant_id'], now),
                    )
                    if not successor:
                        return rejected()
                    result = json.loads(self.store.decrypt(receipt['response']))
                    access = self.store.one(
                        "SELECT expires FROM admin_mcp_tokens WHERE hash=? AND grant_id=? AND kind='access'",
                        (digest(result['access_token']), row['grant_id']),
                    )
                    if not access or access['expires'] <= now:
                        return rejected()
                    result['expires_in'] = min(result['expires_in'], math.ceil(access['expires'] - now))
                    self.store.audit(actor, 'oauth.admin_refresh_retry', row['grant_id'],
                                     detail={'rotation_reused': True}, commit=False)
                    return JSONResponse(result, headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})
                self.store.db.execute('UPDATE admin_mcp_grants SET revoked=1 WHERE id=?', (row['grant_id'],))
                self.store.db.execute('DELETE FROM admin_oauth_refresh_receipts WHERE grant_id=?', (row['grant_id'],))
                self.store.audit(actor, 'oauth.admin_refresh_reuse', row['grant_id'], 'revoked',
                                 {'reason': 'outside_retry_window'}, commit=False)
                return rejected()
            self.store.db.execute(
                "UPDATE admin_mcp_tokens SET kind='refresh_used',expires=? WHERE hash=? AND kind='refresh'",
                (now + REFRESH_TOMBSTONE_SECONDS, row['hash']),
            )
            result = self.new_admin_tokens(row['grant_id'], renewal=True)
            grace = self.auth.policy.refresh_retry_seconds
            if grace:
                self.store.db.execute(
                    'INSERT INTO admin_oauth_refresh_receipts VALUES(?,?,?,?,?)',
                    (row['hash'], row['grant_id'], digest(result['refresh_token']),
                     self.store.encrypt(json.dumps(result)), now + grace),
                )
            self.store.audit(actor, 'oauth.admin_refresh', row['grant_id'], detail={'retry_window_seconds': grace}, commit=False)
            return JSONResponse(result, headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})

    def new_tokens(self, grant_id: str, *, renewal=False):
        self.store.require_transaction()
        grant = self.store.one("SELECT * FROM grants WHERE id=?", (grant_id,))
        scopes = self.renewal_scopes(grant) if renewal else effective_grant(self.store, grant)[0]
        scopes = {WORKSPACE_SCOPE}  # Stable delegation scope, not flattened resource capabilities.
        now = time.time()
        policy = self.auth.policy
        access, refresh = "rda_" + token(), "rdr_" + token()
        self.store.db.execute("INSERT INTO tokens VALUES (?,?,?,'access',?,?)", (token(16), digest(access), grant_id, now + policy.access_seconds, now))
        self.store.db.execute("INSERT INTO tokens VALUES (?,?,?,'refresh',?,?)", (token(16), digest(refresh), grant_id, policy.refresh_deadline(now), now))
        return {"access_token": access, "token_type": "Bearer", "expires_in": policy.access_seconds,
                "refresh_token": refresh, "scope": " ".join(sorted(scopes))}

    def refresh_tokens(self, form):
        """Atomically rotate once; bounded retries return the identical pair.

        Receipts are encrypted and survive a response loss or Hub restart. The
        grace deadline never slides. A predecessor cannot roll a client back
        after its successor has rotated, nor mint an independent token branch.
        """
        def rejected(error='invalid_grant'):
            return JSONResponse({'error': error}, status_code=400,
                                headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})
        with self.store.transaction():
            if form.get('resource', self.resource()) != self.resource():
                return rejected('invalid_target')
            now = time.time()
            row = self.store.one("SELECT t.*,g.client_id,g.revoked,g.resource FROM tokens t JOIN grants g ON g.id=t.grant_id WHERE t.hash=? AND t.kind IN ('refresh','refresh_used')",
                                 (digest(form.get('refresh_token', '')),))
            if (not row or row['revoked'] or row['expires'] <= now
                    or row['client_id'] != form.get('client_id') or row['resource'] != self.resource()):
                return rejected()
            grant = self.store.one('SELECT * FROM grants WHERE id=?', (row['grant_id'],))
            # Invalid client/resource/scope requests must never poison the family.
            if form.get('scope') is not None and set(form['scope'].split()) != {WORKSPACE_SCOPE}:
                return rejected('invalid_scope')
            self.renewal_scopes(grant)
            actor = 'oauth:' + row['client_id']
            if row['kind'] == 'refresh_used':
                receipt = self.store.one('SELECT * FROM oauth_refresh_receipts WHERE predecessor_hash=? AND grant_id=? AND expires>?',
                                         (row['hash'], row['grant_id'], now))
                if receipt and self.auth.policy.refresh_retry_seconds:
                    successor = self.store.one("SELECT 1 FROM tokens WHERE hash=? AND grant_id=? AND kind='refresh' AND expires>?",
                                               (receipt['successor_hash'], row['grant_id'], now))
                    if not successor:
                        # A delayed in-window request is not evidence of theft,
                        # but returning an already-used successor would be unsafe.
                        return rejected()
                    result = json.loads(self.store.decrypt(receipt['response']))
                    access = self.store.one("SELECT expires FROM tokens WHERE hash=? AND grant_id=? AND kind='access'",
                                            (digest(result['access_token']), row['grant_id']))
                    if not access or access['expires'] <= now:
                        return rejected()
                    # Replaying a receipt never restarts the access-token clock.
                    result['expires_in'] = min(result['expires_in'], math.ceil(access['expires'] - now))
                    self.store.audit(actor, 'oauth.refresh_retry', row['grant_id'],
                                     detail={'rotation_reused': True}, commit=False)
                    return JSONResponse(result, headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})
                self.store.db.execute('UPDATE grants SET revoked=1 WHERE id=?', (row['grant_id'],))
                self.store.db.execute('DELETE FROM oauth_refresh_receipts WHERE grant_id=?', (row['grant_id'],))
                self.store.audit(actor, 'oauth.refresh_reuse', row['grant_id'], 'revoked',
                                 {'reason': 'outside_retry_window'}, commit=False)
                return rejected()
            self.store.db.execute("UPDATE tokens SET kind='refresh_used',expires=? WHERE hash=? AND kind='refresh'",
                                  (now + REFRESH_TOMBSTONE_SECONDS, row['hash']))
            result = self.new_tokens(row['grant_id'], renewal=True)
            grace = self.auth.policy.refresh_retry_seconds
            if grace:
                self.store.db.execute('INSERT INTO oauth_refresh_receipts VALUES(?,?,?,?,?)',
                                      (row['hash'], row['grant_id'], digest(result['refresh_token']),
                                       self.store.encrypt(json.dumps(result)), now + grace))
            self.store.audit(actor, 'oauth.refresh', row['grant_id'], detail={'retry_window_seconds': grace}, commit=False)
            return JSONResponse(result, headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})

    @staticmethod
    async def json_object(request: Request):
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise DevError("INVALID_REQUEST", "Expected a JSON object") from exc
        if not isinstance(body, dict) or not valid_json_value(body):
            raise DevError("INVALID_REQUEST", "Expected a JSON object")
        return body

    async def form(self, request: Request):
        raw = await request.body()
        if len(raw) > 16384:
            raise DevError("BODY_TOO_LARGE", "请求过大", 413)
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            raise DevError("INVALID_REQUEST", "Token endpoint requires form encoding")
        try:
            values = parse_qs(raw.decode(), keep_blank_values=True, max_num_fields=30, errors="strict")
        except (UnicodeError, ValueError) as exc:
            raise DevError("INVALID_REQUEST", "无效表单") from exc
        if any(len(v) != 1 for v in values.values()):
            raise DevError("INVALID_REQUEST", "参数不能重复")
        return {k: v[0] for k, v in values.items()}

    def routes(self):
        router = self.router

        @router.get("/.well-known/oauth-protected-resource")
        @router.get("/.well-known/oauth-protected-resource/mcp")
        @database_endpoint(self.store)
        def protected_metadata(request: Request):
            if request.query_params.get('authorization') is not None:
                raise DevError('INVALID_REQUEST', 'Authorization mode URL selectors are not supported')
            return JSONResponse({'resource': self.resource(), 'authorization_servers': [self.public_url()],
                'scopes_supported': OAUTH_SCOPES, 'bearer_methods_supported': ['header'],
                'resource_name': 'CodePier'}, headers={'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store'})

        @router.get("/.well-known/oauth-protected-resource/admin/mcp")
        @database_endpoint(self.store)
        def admin_protected_metadata(request: Request):
            if request.query_params.get('authorization') is not None:
                raise DevError('INVALID_REQUEST', 'Authorization mode URL selectors are not supported')
            return JSONResponse({'resource': self.admin_resource(), 'authorization_servers': [self.public_url() + '/admin'],
                'scopes_supported': ADMIN_OAUTH_SCOPES, 'bearer_methods_supported': ['header'],
                'resource_name': 'CodePier Hub Admin'}, headers={'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store'})

        @router.get("/.well-known/oauth-authorization-server")
        @database_endpoint(self.store)
        def server_metadata():
            base = self.public_url()
            return JSONResponse({"issuer": base, "authorization_endpoint": base + "/oauth/authorize", "token_endpoint": base + "/oauth/token",
                "registration_endpoint": base + "/oauth/register", "revocation_endpoint": base + "/oauth/revoke",
                "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": CLIENT_AUTH_METHODS,
                "revocation_endpoint_auth_methods_supported": CLIENT_AUTH_METHODS,
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
                # RFC 8414 permits omitting supported scopes from this list.
                # Resource-use policies are not encoded as global OAuth action scopes.
                "scopes_supported": OAUTH_SCOPES}, headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

        @router.get("/.well-known/oauth-authorization-server/admin")
        @router.get("/admin/.well-known/oauth-authorization-server")
        @database_endpoint(self.store)
        def admin_server_metadata():
            base = self.public_url()
            return JSONResponse({"issuer": base + "/admin", "authorization_endpoint": base + "/oauth/authorize", "token_endpoint": base + "/oauth/token",
                "registration_endpoint": base + "/oauth/register", "revocation_endpoint": base + "/oauth/revoke",
                "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": CLIENT_AUTH_METHODS,
                "revocation_endpoint_auth_methods_supported": CLIENT_AUTH_METHODS,
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
                "scopes_supported": ADMIN_OAUTH_SCOPES}, headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

        @router.post("/oauth/register")
        async def register(request: Request):
            await self.store.run(self.throttle, request)
            def finish(body):
                name = body.get("client_name", "MCP client")
                redirects = body.get("redirect_uris", [])
                if not isinstance(name, str) or not 1 <= len(name) <= 100:
                    raise DevError("INVALID_CLIENT_METADATA", "client_name 长度应为 1–100")
                if not isinstance(redirects, list) or not 1 <= len(redirects) <= 8:
                    raise DevError("INVALID_CLIENT_METADATA", "必须登记 1–8 个精确回调地址")
                for redirect in redirects:
                    if not isinstance(redirect, str) or len(redirect) > 2048:
                        raise DevError("INVALID_REDIRECT", "无效回调地址")
                    self.validate_redirect(redirect)
                if self.store.one("SELECT count(*) AS n FROM oauth_clients")["n"] >= DCR_CLIENT_LIMIT:
                    raise DevError("DCR_LIMIT_REACHED", "动态客户端登记数量已达上限", 429)
                method = body.get("token_endpoint_auth_method", "none")
                if method not in CLIENT_AUTH_METHODS:
                    raise DevError("INVALID_CLIENT_METADATA", "Use token_endpoint_auth_method=none or client_secret_post")
                client_id = token(24)
                secret = token() if method == 'client_secret_post' else None
                self.store.execute("INSERT INTO oauth_clients(id,name,redirects,created,secret_hash) VALUES (?,?,?,?,?)",
                                   (client_id, name, json.dumps(redirects), time.time(), digest(secret) if secret else None))
                result = {"client_id": client_id, "client_name": name, "redirect_uris": redirects,
                          "token_endpoint_auth_method": method, "grant_types": ["authorization_code", "refresh_token"],
                          "response_types": ["code"]}
                if secret:
                    result.update(client_secret=secret, client_secret_expires_at=0)
                return JSONResponse(result, status_code=201, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

            try:
                return await self.store.run(finish, await self.json_object(request))
            except DevError as exc:
                if exc.code == 'INVALID_REDIRECT':
                    return JSONResponse({"error": "invalid_redirect_uri", "error_description": "Use an allowed exact redirect URI"}, status_code=400)
                if exc.code in {'INVALID_CLIENT_METADATA', 'INVALID_REQUEST'}:
                    return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
                raise

        @router.get("/oauth/authorize")
        @database_endpoint(self.store)
        def authorize(request: Request):
            self.throttle(request)
            params = dict(request.query_params)
            if len(request.query_params.multi_items()) != len(params):
                raise DevError("INVALID_REQUEST", "授权参数不能重复")
            recovered = self.recover_authorization_link(params)
            if recovered is not None:
                return RedirectResponse(recovered, status_code=303)
            id = self.auth_request(params)
            return RedirectResponse("/?authorize=" + id, status_code=303)

        @router.get("/api/oauth/requests/{id}")
        @database_endpoint(self.store)
        def auth_details(id: str, request: Request):
            with self.store.transaction():
                principal = self.auth.panel(request)
                row = self.bound_request(id, request, principal)
                is_admin = row['resource'] == self.admin_resource()
                from hub.iam_api import spaces_for
                spaces = [] if is_admin else spaces_for(self.store, principal.user_id)
            return {'id': id, 'kind': 'admin' if is_admin else 'workspace',
                    'instance_admin': principal.instance_admin,
                    'scopes': json.loads(row['scopes']),
                    'selected_space_id': row['space_id'], 'selection_version': row['selection_version'],
                    'spaces': spaces, 'client_name': row['client_name'], 'client_id': row['client_id'],
                    'redirect_uri': row['redirect_uri'], 'resource': row['resource'], 'expires': row['expires']}

        @router.post('/api/oauth/requests/{id}/select-space')
        async def select_space(id: str, request: Request):
            await self.store.run(self.auth.session_write, request)
            body = await self.json_object(request)
            if set(body) != {'space_id', 'selection_version'} or not isinstance(body['space_id'], str):
                raise DevError('INVALID_REQUEST', 'Select a workspace with the current consent selection version')
            def finish():
                with self.store.transaction():
                    account = self.auth.panel(request, True)
                    req_row = self.bound_request(id, request, account)
                    if req_row['resource'] == self.admin_resource():
                        raise DevError('INVALID_REQUEST', 'Admin OAuth consent does not select a workspace')
                    principal = self.auth.panel(request, True, space_id=body['space_id'])
                    row = self.bound_request(id, request, principal, select_space=True, expected_version=body['selection_version'])
                    from hub.access_profiles import public_profile
                    profiles = [public_profile(p) for p in self.store.all('SELECT * FROM access_profiles WHERE space_id=? AND enabled=1 ORDER BY label_key,id', (principal.space_id,))]
                    return {'selected_space_id': principal.space_id, 'selection_version': row['selection_version'], 'profiles': profiles}
            return await self.store.run(finish)

        @router.post("/api/oauth/requests/{id}/decide")
        async def decide(id: str, request: Request):
            await self.store.run(self.auth.session_write, request)
            body = await self.json_object(request)
            allowed = {'allow', 'space_id', 'selection_version', 'profile_id', 'profile_version', 'consent_mode',
                       'confirm_live_profile', 'confirm_external_mcp', 'confirm_admin_access'}
            if not set(body) <= allowed or type(body.get('allow')) is not bool:
                raise DevError('INVALID_REQUEST', 'Use workspace/Profile consent fields and an explicit allow decision')
            def finish():
                with self.store.transaction():
                    account = self.auth.panel(request, True)
                    row = self.bound_request(id, request, account)
                    if type(body.get('selection_version')) is not int or body['selection_version'] != row['selection_version']:
                        raise DevError('CONSENT_SELECTION_CHANGED', 'The consent selection changed; reload it before confirming', 409)
                    if row['resource'] == self.admin_resource():
                        if not body['allow']:
                            self.store.db.execute('UPDATE oauth_requests SET used=1 WHERE id=? AND used=0', (id,))
                            iam.audit(self.store, account, 'oauth.admin_consent_denied', id)
                            return {'redirect': self.redirect(row, error='access_denied')}
                        if not account.instance_admin:
                            raise DevError('INSTANCE_ADMIN_REQUIRED', '只有实例管理员可以授权 Hub 管理 MCP', 403)
                        if body.get('confirm_admin_access') is not True:
                            raise DevError('ADMIN_CONSENT_REQUIRED', '请明确确认授予完整 Hub 实例管理权限')
                        result = self.auth.issue_admin_grant(account, row['client_name'], client_id=row['client_id'], issue_token=False)
                        used = self.store.db.execute('UPDATE oauth_requests SET used=1 WHERE id=? AND used=0 AND expires>?', (id, time.time())).rowcount
                        if not used:
                            raise DevError('AUTH_REQUEST_EXPIRED', 'This consent request has already been handled', 410)
                        code = token()
                        self.store.db.execute('INSERT INTO oauth_codes VALUES(?,?,?,?,?,?,?)',
                            (digest(code), row['client_id'], row['redirect_uri'], row['challenge'], row['resource'], result['grant_id'], time.time() + 300))
                        return {'redirect': self.redirect(row, code=code)}
                    if not body['allow']:
                        self.store.db.execute('UPDATE oauth_requests SET used=1 WHERE id=? AND used=0', (id,))
                        iam.audit(self.store, account, 'oauth.consent_denied', id)
                        return {'redirect': self.redirect(row, error='access_denied')}
                    if not row['space_id'] or body.get('space_id') != row['space_id']:
                        raise DevError('CONSENT_WORKSPACE_REQUIRED', 'Select the workspace before choosing its Profile', 409)
                    principal = self.auth.panel(request, True, space_id=row['space_id'])
                    if row['resource'] != self.resource():
                        raise DevError('INVALID_TARGET', 'The resource audience changed; start a new authorization request')
                    result = self.auth.issue_connection(principal, row['client_name'], body.get('profile_id'), body.get('profile_version'),
                        client_id=row['client_id'], consent_mode=body.get('consent_mode', 'fixed'),
                        confirm_live_profile=body.get('confirm_live_profile', False),
                        confirm_external_mcp=body.get('confirm_external_mcp', False), issue_token=False)
                    used = self.store.db.execute('UPDATE oauth_requests SET used=1 WHERE id=? AND used=0 AND expires>?', (id, time.time())).rowcount
                    if not used:
                        raise DevError('AUTH_REQUEST_EXPIRED', 'This consent request has already been handled', 410)
                    code = token()
                    self.store.db.execute('INSERT INTO oauth_codes VALUES(?,?,?,?,?,?,?)',
                        (digest(code),row['client_id'],row['redirect_uri'],row['challenge'],row['resource'],result['grant_id'],time.time()+300))
                    return {'redirect': self.redirect(row, code=code)}
            return await self.store.run(finish)

        @router.post("/oauth/token")
        async def exchange(request: Request):
            await self.store.run(self.throttle, request)
            try:
                form = await self.form(request)
                def exchange_form():
                    if not self.client_secret_matches(form):
                        return JSONResponse({"error": "invalid_client"}, status_code=400)
                    explicit_resource = form.get("resource")
                    valid_resources = {self.resource(), self.admin_resource()}
                    if explicit_resource is not None and explicit_resource not in valid_resources:
                        return JSONResponse({"error": "invalid_target"}, status_code=400)
                    if form.get("grant_type") == "authorization_code":
                        verifier = form.get("code_verifier", "")
                        if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
                            return JSONResponse({"error": "invalid_grant"}, status_code=400)
                        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                        with self.store.lock, self.store.db:
                            code_row = self.store.db.execute("SELECT * FROM oauth_codes WHERE hash=?", (digest(form.get("code", "")),)).fetchone()
                            if not code_row:
                                return JSONResponse({"error": "invalid_grant"}, status_code=400)
                            if code_row["resource"] == self.admin_resource():
                                if explicit_resource is not None and explicit_resource != self.admin_resource():
                                    return JSONResponse({"error": "invalid_target"}, status_code=400)
                                grant = self.store.db.execute("SELECT revoked FROM admin_mcp_grants WHERE id=?", (code_row["grant_id"],)).fetchone()
                                if (not grant or grant["revoked"] or code_row["expires"] <= time.time()
                                        or code_row["client_id"] != form.get("client_id")
                                        or code_row["redirect_uri"] != form.get("redirect_uri")
                                        or not hmac.compare_digest(code_row["challenge"], challenge)):
                                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                                self.store.db.execute("DELETE FROM oauth_codes WHERE hash=?", (code_row["hash"],))
                                result = self.new_admin_tokens(code_row["grant_id"])
                            else:
                                expected_res = self.resource()
                                if explicit_resource is not None and explicit_resource != expected_res:
                                    return JSONResponse({"error": "invalid_target"}, status_code=400)
                                grant = self.store.db.execute("SELECT revoked FROM grants WHERE id=?", (code_row["grant_id"],)).fetchone()
                                if (not grant or grant["revoked"] or code_row["expires"] <= time.time()
                                        or code_row["client_id"] != form.get("client_id")
                                        or code_row["redirect_uri"] != form.get("redirect_uri")
                                        or code_row["resource"] != expected_res
                                        or not hmac.compare_digest(code_row["challenge"], challenge)):
                                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                                self.store.db.execute("DELETE FROM oauth_codes WHERE hash=?", (code_row["hash"],))
                                result = self.new_tokens(code_row["grant_id"])
                    elif form.get("grant_type") == "refresh_token":
                        if explicit_resource == self.admin_resource():
                            return self.refresh_admin_tokens(form)
                        if explicit_resource == self.resource():
                            return self.refresh_tokens(form)
                        # Resource omitted on refresh: dispatch by which table owns the refresh token hash.
                        rt_hash = digest(form.get('refresh_token', ''))
                        if self.store.one("SELECT 1 AS ok FROM admin_mcp_tokens WHERE hash=? AND kind IN ('refresh','refresh_used')", (rt_hash,)):
                            return self.refresh_admin_tokens(form)
                        return self.refresh_tokens(form)
                    else:
                        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
                    return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

                flow = str(form.get("grant_type", "unknown"))[:32]
                response = await self.store.run(exchange_form)
            except DevError as exc:
                flow = "error"
                response = JSONResponse({"error": "invalid_grant" if exc.code == "INVALID_TOKEN" else "invalid_request", "error_description": exc.message}, status_code=400 if exc.code == "INVALID_TOKEN" else exc.status)
            except Exception:
                LOGGER.info("oauth.token outcome=exchange_exception")
                raise
            outcome = "ok" if response.status_code == 200 else "rejected"
            LOGGER.info("oauth.token flow=%s status=%s outcome=%s", flow, response.status_code, outcome)
            return response

        @router.post("/oauth/revoke")
        async def revoke(request: Request):
            await self.store.run(self.throttle, request)
            form = await self.form(request)
            def finish():
                supplied_client_id = form.get("client_id")
                if supplied_client_id is not None and not self.client_secret_matches(form):
                    return JSONResponse({"error": "invalid_client"}, status_code=400)
                row = self.store.one(
                    "SELECT t.grant_id, g.client_id, c.secret_hash FROM tokens t "
                    "JOIN grants g ON g.id=t.grant_id "
                    "LEFT JOIN oauth_clients c ON c.id=g.client_id "
                    "WHERE t.hash=?",
                    (digest(form.get("token", "")),),
                )
                if row:
                    if row["secret_hash"] is not None:
                        if supplied_client_id != row["client_id"] or not self.client_secret_matches(form):
                            return JSONResponse({"error": "invalid_client"}, status_code=400)
                    elif supplied_client_id is not None and supplied_client_id != row["client_id"]:
                        return JSONResponse({})
                    self.store.execute("UPDATE grants SET revoked=1 WHERE id=?", (row["grant_id"],))
                    self.store.audit("oauth:" + str(row["client_id"]), "oauth.revoke", row["grant_id"], target_kind="grant")
                    return JSONResponse({})
                admin_row = self.store.one(
                    "SELECT t.grant_id, g.client_id, c.secret_hash FROM admin_mcp_tokens t "
                    "JOIN admin_mcp_grants g ON g.id=t.grant_id "
                    "LEFT JOIN oauth_clients c ON c.id=g.client_id "
                    "WHERE t.hash=?",
                    (digest(form.get("token", "")),),
                )
                if admin_row:
                    if admin_row["secret_hash"] is not None:
                        if supplied_client_id != admin_row["client_id"] or not self.client_secret_matches(form):
                            return JSONResponse({"error": "invalid_client"}, status_code=400)
                    elif supplied_client_id is not None and supplied_client_id != admin_row["client_id"]:
                        return JSONResponse({})
                    self.store.execute("UPDATE admin_mcp_grants SET revoked=1 WHERE id=?", (admin_row["grant_id"],))
                    self.store.audit("oauth:" + str(admin_row["client_id"]), "oauth.admin_revoke", admin_row["grant_id"])
                return JSONResponse({})

            return await self.store.run(finish)
