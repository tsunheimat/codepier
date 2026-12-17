from __future__ import annotations
import asyncio
import json
import time
from fastapi import Request
from hub.principal import Principal
from hub.store import Store
from hub.access_profiles import effective_grant, validate_profile_consent
from shared.crypto import digest, token, password_verify
from shared.util import DevError
from shared.workspace_contracts import ADMIN_SCOPE, WORKSPACE_SCOPE
from hub import iam

from hub.auth_policy import AuthPolicy

ADMIN_MCP_SCOPE_KEY = 'codepier._admin_mcp_context'


class Auth:
    def __init__(self, store: Store, *, policy: AuthPolicy | None = None):
        self.store = store
        self.policy = policy or AuthPolicy()
        self.store.auth_policy = self.policy
        # Unknown users still pay password verification cost.
        from shared.crypto import password_hash
        self.dummy = password_hash(token())
        self.login_inflight = 0
        self.resource = None
        self.admin_resource = None
        self._admin_mcp_sentinel = object()

    def make_admin_mcp_scope(self, token_hash: str):
        return (self._admin_mcp_sentinel, token_hash)

    def _admin_mcp_context(self, request: Request):
        ctx = request.scope.get(ADMIN_MCP_SCOPE_KEY)
        if isinstance(ctx, tuple) and len(ctx) == 2 and ctx[0] is self._admin_mcp_sentinel and isinstance(ctx[1], str) and ctx[1]:
            return ctx[1]
        return None

    def _validate_admin_token_hash(self, token_hash: str):
        now = time.time()
        row = self.store.one(
            "SELECT g.*,t.kind AS token_kind,t.expires AS token_expires FROM admin_mcp_tokens t "
            "JOIN admin_mcp_grants g ON g.id=t.grant_id "
            "WHERE t.hash=? AND t.kind IN ('access','pat') AND t.expires>? AND g.revoked=0",
            (token_hash, now),
        )
        if not row or (row['token_kind'] == 'access' and self.admin_resource and row['resource'] != self.admin_resource()):
            raise DevError('INVALID_TOKEN', 'Admin MCP credential expired or revoked', 401)
        user = iam.user_security(self.store, row['user_id'])
        if user['epoch'] != row['user_epoch']:
            raise DevError('INVALID_TOKEN', 'Admin MCP account credentials were revoked', 401)
        if not user['instance_admin']:
            raise DevError('INSTANCE_ADMIN_REQUIRED', 'Admin MCP requires an active instance administrator', 403)
        identity = iam.check_identity(self.store, row.get('identity_id'), require_fresh=True)
        if identity and identity['user_id'] != row['user_id']:
            raise DevError('INVALID_TOKEN', 'External identity does not belong to this credential', 401)
        actor = 'admin_mcp:' + row['id'] + ':' + row['label']
        return row, user, actor

    def admin_bearer(self, request: Request):
        scheme, separator, value = request.headers.get('authorization', '').partition(' ')
        if not separator or scheme.lower() != 'bearer':
            raise DevError('TOKEN_REQUIRED', 'An Admin MCP Bearer credential is required', 401)
        value = value.strip()
        if not value or len(value) > 500:
            raise DevError('INVALID_TOKEN', 'Invalid credential', 401)
        token_hash = digest(value)
        row, user, actor = self._validate_admin_token_hash(token_hash)
        iam.audit_context.set((self.store, actor, None, user['id']))
        return Principal(
            actor, user['id'], {'read'}, [],
            grant_id=None, admin=False, profile_id=None, space_id=None,
            instance_admin=True, user_epoch=user['epoch'], identity_id=row.get('identity_id'),
            session_hash='', token_hash='', admin_token_hash=token_hash,
        )

    def session(self, request: Request):
        admin_hash = self._admin_mcp_context(request)
        if admin_hash:
            row, user, actor = self._validate_admin_token_hash(admin_hash)
            return {
                'id_hash': '',
                'user_id': user['id'],
                'username': user['username'],
                'csrf': '',
                'expires': row['token_expires'],
                'identity_id': row.get('identity_id'),
                'user_epoch': user['epoch'],
                'instance_admin': True,
                'authenticated_at': row['created'],
                'admin_mcp_actor': actor,
                'admin_mcp_token_hash': admin_hash,
            }
        cookie = request.cookies.get("rd_session", "")
        if not cookie:
            raise DevError("LOGIN_REQUIRED", "请先登录面板", 401)
        session = self.store.one("SELECT s.*,u.username FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id_hash=? AND s.expires>?", (digest(cookie), time.time()))
        if not session:
            raise DevError("LOGIN_REQUIRED", "登录已过期，请重新登录", 401)
        user = iam.user_security(self.store, session['user_id'])
        security = self.store.one('SELECT * FROM session_security WHERE session_hash=?', (session['id_hash'],))
        if not security or security['epoch'] != user['epoch']:
            raise DevError('LOGIN_REQUIRED', '会话已撤销', 401)
        session.update(identity_id=security['identity_id'] if security else None,
                       user_epoch=user['epoch'], instance_admin=bool(user['instance_admin']),
                       authenticated_at=security['authenticated_at'] if security else 0)
        iam.check_identity(self.store, session['identity_id'], require_fresh=False)
        if (self.policy.session_max_seconds and
                session['authenticated_at'] + self.policy.session_max_seconds <= time.time()):
            raise DevError('LOGIN_REQUIRED', '登录已达到配置的最长有效期', 401)
        # This is a request-local observation, not authority. Session maintenance
        # rechecks the database after the handler and never revives expired rows.
        request.scope['codepier.panel_session'] = session['id_hash']
        return session

    def set_session_cookie(self, response, secret, *, secure):
        now = time.time()
        # Browser retention is separate from server-side idle expiry. Ordinary
        # API responses must not re-set this cookie: a late response from an old
        # tab/login could overwrite a newer account's cookie. Only explicit
        # login/callback responses set credentials. Browser retention is finite.
        from hub.auth_policy import UNTIL_REVOKED
        deadline = now + self.policy.session_max_seconds if self.policy.session_max_seconds else UNTIL_REVOKED
        response.set_cookie('rd_session', secret, httponly=True, samesite='lax',
                            secure=secure, max_age=self.policy.cookie_age(deadline, now), path='/')

    def maintain_session(self, request: Request):
        """Renew a verified session after a successful same-origin API response.

        Existing *valid* sessions adopt the configured lifetime on use. Expired,
        deleted, disabled and epoch-revoked sessions are never resurrected. This
        runs on the DB worker, outside authorization's read-only decision scope.
        """
        observed = request.scope.get('codepier.panel_session')
        if not observed:
            return None
        try:
            self.check_origin(request)
            with self.store.transaction():
                session = self.session(request)
                if session['id_hash'] != observed:
                    return None
                now = time.time()
                expires = self.policy.session_deadline(now, session['authenticated_at'])
                # Throttle writes; an absolute limit may also shorten an old row.
                interval = min(60, max(1, self.policy.session_idle_seconds / 4))
                if expires < session['expires'] or expires - session['expires'] >= interval:
                    self.store.db.execute('UPDATE sessions SET expires=? WHERE id_hash=? AND expires>?',
                                          (expires, observed, now))
                return expires
        except DevError:
            return None

    @staticmethod
    def check_origin(request: Request):
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        if origin and origin != expected:
            raise DevError("ORIGIN_REJECTED", "不接受跨站面板请求", 403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise DevError("ORIGIN_REJECTED", "不接受跨站面板请求", 403)

    @staticmethod
    def check_websocket_origin(websocket):
        from urllib.parse import urlsplit
        if websocket.headers.get("sec-fetch-site") == "cross-site":
            raise DevError("ORIGIN_REJECTED", "不接受跨站面板请求", 403)
        origin = websocket.headers.get("origin")
        if origin is None:
            return
        parsed = urlsplit(origin)
        scheme = {"ws": "http", "wss": "https"}.get(websocket.url.scheme, websocket.url.scheme)
        expected = urlsplit(f"{scheme}://{websocket.url.netloc}")
        def _norm(u):
            return (
                u.scheme.lower(),
                (u.hostname or "").lower(),
                u.port or (443 if u.scheme.lower() == "https" else 80),
            )
        valid = (
            origin != "null"
            and parsed.scheme.lower() in {"http", "https"}
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and _norm(parsed) == _norm(expected)
        )
        if not valid:
            raise DevError("ORIGIN_REJECTED", "不接受跨站面板请求", 403)

    def panel_websocket(self, websocket):
        self.check_websocket_origin(websocket)
        session = self.session(websocket)
        principal = Principal(
            "panel:" + session["username"],
            session["user_id"],
            {"read"},
            [],
            space_id=None,
            identity_id=session["identity_id"],
            user_epoch=session["user_epoch"],
            session_hash=session["id_hash"],
        )
        principal = iam.live_principal(self.store, principal)
        iam.audit_context.set((self.store, principal.actor, principal.space_id, principal.user_id))
        return principal

    def session_write(self, request: Request):
        # Account-local logout/revocation/linking must remain possible when
        # Space membership or periodic entitlement freshness has expired.
        if self._admin_mcp_context(request):
            return self.session(request)
        session = self.session(request)
        self.check_origin(request)
        if not __import__('hmac').compare_digest(request.headers.get("x-rd-csrf", "").encode("utf-8"), session["csrf"].encode("utf-8")):
            raise DevError("CSRF_REJECTED", "页面会话已变化，请刷新后重试", 403)
        return session

    def panel(self, request: Request, write=False, *, space_id=None):
        session = self.session_write(request) if write else self.session(request)
        if request.headers.get('x-codepier-space'):
            raise DevError('WORKSPACE_PATH_REQUIRED', 'Use explicit workspace resource URLs, not an ambient workspace header', 400)
        route_space = request.path_params.get('space_id')
        if route_space and space_id and route_space != space_id:
            raise DevError('WORKSPACE_MISMATCH', 'The resource URL and requested workspace differ', 403)
        space_id = route_space or space_id
        if space_id is None:
            # A concrete resource ID carries its own workspace. No default, cookie,
            # account preference or current-space query can choose one.
            for key, table in (('project_id','projects'),('operation_id','operations'),
                               ('profile_id','access_profiles'),('grant_id','grants')):
                identifier = request.path_params.get(key)
                if identifier:
                    row = self.store.one('SELECT space_id FROM '+table+' WHERE id=?', (identifier,))
                    if not row:
                        raise DevError('RESOURCE_NOT_FOUND', 'Resource not found', 404)
                    space_id = row['space_id']
                    break
        if session.get('admin_mcp_actor'):
            principal = Principal(session['admin_mcp_actor'], session['user_id'], {'read'}, [],
                                  space_id=space_id, identity_id=session['identity_id'],
                                  user_epoch=session['user_epoch'], session_hash='',
                                  admin_token_hash=session['admin_mcp_token_hash'])
        else:
            principal = Principal('panel:'+session['username'], session['user_id'], {'read'}, [],
                                  space_id=space_id, identity_id=session['identity_id'],
                                  user_epoch=session['user_epoch'], session_hash=session['id_hash'])
        principal = iam.live_principal(self.store, principal)
        from hub.resource_context import in_resource, project_context
        path = request.url.path
        if principal.space_id is None:
            resource = None
            if path.startswith('/api/operations/'):
                resource = ('operations', request.path_params.get('id') or request.path_params.get('operation_id'))
            elif path.startswith('/api/artifacts/'):
                resource = ('artifacts', request.path_params.get('identifier'))
            elif path.startswith('/api/native/sessions/'):
                resource = ('native_ownership', request.path_params.get('sid'))
            if resource and resource[1]:
                principal = in_resource(self.store, principal, *resource)
            elif request.query_params.get('project'):
                principal = project_context(self.store, principal, request.query_params['project'])
        iam.audit_context.set((self.store, principal.actor, principal.space_id, principal.user_id))
        return principal

    def admin(self, request: Request, write=False):
        principal = self.panel(request, write)
        if not principal.admin:
            raise DevError('SPACE_ADMIN_REQUIRED', '此操作需要空间管理员权限', 403)
        return principal

    def instance(self, request: Request, write=False):
        principal = self.panel(request, write)
        if not principal.instance_admin:
            raise DevError('INSTANCE_ADMIN_REQUIRED', '此操作需要实例管理员权限', 403)
        return principal

    def new_session(self, user_id, *, identity_id=None, provider_sid=None):
        user = iam.user_security(self.store, user_id)
        secret, csrf, now = token(), token(), time.time()
        self.store.db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (digest(secret), user_id, csrf, self.policy.session_deadline(now, now)))
        self.store.db.execute('INSERT INTO session_security(session_hash,epoch,authenticated_at,identity_id,provider_sid) VALUES (?,?,?,?,?)',
                              (digest(secret), user['epoch'], now, identity_id, provider_sid))
        return {'cookie': secret, 'csrf': csrf, 'username': user['username'], 'user_id': user_id}

    def bearer(self, request: Request):
        scheme, separator, value = request.headers.get('authorization','').partition(' ')
        if not separator or scheme.lower() != 'bearer':
            raise DevError('TOKEN_REQUIRED', 'An MCP Bearer credential is required', 401)
        value = value.strip()
        if not value or len(value) > 500:
            raise DevError('INVALID_TOKEN', 'Invalid credential', 401)
        row = self.store.one("SELECT g.*,t.kind AS token_kind FROM tokens t JOIN grants g ON g.id=t.grant_id WHERE t.hash=? AND t.kind IN ('access','pat') AND t.expires>? AND g.revoked=0", (digest(value),time.time()))
        if not row or (row['token_kind']=='access' and self.resource and row['resource']!=self.resource()):
            raise DevError('INVALID_TOKEN', 'Credential expired or revoked', 401)
        scopes, projects, _ = effective_grant(self.store,row)
        actor = 'mcp:'+row['id']+':'+row['label']
        iam.audit_context.set((self.store,actor,row['space_id'],row['user_id']))
        return Principal(actor,row['user_id'],scopes,projects,grant_id=row['id'],profile_id=row['profile_id'],
                         space_id=row['space_id'],identity_id=row['identity_id'],user_epoch=row['user_epoch'],token_hash=digest(value))

    def _login_attempt(self, request, username):
        ip = request.client.host if request.client else "unknown"
        now = time.time()
        with self.store.lock, self.store.db:
            self.store.execute("DELETE FROM login_attempts WHERE at<?", (now - 900,))
            count = self.store.one("SELECT count(*) AS n FROM login_attempts WHERE ip=? AND at>?", (ip, now - 300))["n"]
            if count >= 8:
                raise DevError("LOGIN_THROTTLED", "登录尝试过多，5 分钟后重试", 429)
            self.store.execute("INSERT INTO login_attempts VALUES (?,?)", (ip, now))
            return ip, self.store.one("SELECT u.*,s.local_login FROM users u JOIN iam_users s ON s.user_id=u.id WHERE username=?", (username,))


    def _login_session(self, user, ip, username):
        secret, csrf, now = token(), token(), time.time()
        with self.store.lock, self.store.db:
            current = self.store.db.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
            if not current or current["password_hash"] != user["password_hash"]:
                raise DevError("LOGIN_FAILED", "密码已变化，请重新登录", 401)
            self.store.db.execute("DELETE FROM login_attempts WHERE ip=?", (ip,))
            self.store.db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            security = iam.user_security(self.store, user['id'])
            if not security['local_login']:
                raise DevError('LOGIN_FAILED', '此账号仅允许身份提供者登录', 401)
            value = self.new_session(user['id'])
            self.store.audit("panel:" + username, "auth.login", status="ok", detail={"ip": ip})
        return value


    async def login(self, request: Request, username: str, password: str):
        self.check_origin(request)
        if self.login_inflight >= 4:
            raise DevError("LOGIN_THROTTLED", "登录服务繁忙，请稍后重试", 429)
        # Reserve BEFORE the first await. Cancellation of scrypt retains capacity
        # until the actual worker finishes, not until its HTTP waiter disappears.
        self.login_inflight += 1
        hash_owns_slot = False
        try:
            ip, user = await self.store.run(self._login_attempt, request, username)
            verification = asyncio.create_task(asyncio.to_thread(password_verify, password, user["password_hash"] if user and user["local_login"] else self.dummy))
            def finished(task):
                self.login_inflight -= 1
                if not task.cancelled():
                    task.exception()
            verification.add_done_callback(finished)
            hash_owns_slot = True
            valid = await asyncio.shield(verification)
            if not user or not valid:
                await self.store.run(self.store.audit, "anonymous", "auth.login", username[:80], "failed", {"ip": ip})
                raise DevError("LOGIN_FAILED", "用户名或密码不正确", 401)
            return await self.store.run(self._login_session, user, ip, username)
        finally:
            if not hash_owns_slot:
                self.login_inflight -= 1


    def issue_connection(self, principal: Principal, label: str, profile_id: str, profile_version: int,
                         days: int = 30, client_id=None, *, consent_mode='fixed',
                         confirm_live_profile=False, confirm_external_mcp=False, issue_token=True):
        if consent_mode not in {'fixed','live'} or type(days) is not int or not 1<=days<=365:
            raise DevError('INVALID_CONSENT', 'Invalid connection consent or lifetime')
        if consent_mode=='live' and confirm_live_profile is not True:
            raise DevError('LIVE_CONSENT_REQUIRED', 'Explicitly consent to future Profile resource/action changes')
        if type(confirm_external_mcp) is not bool:
            raise DevError('INVALID_CONSENT', 'External MCP consent must be boolean')
        from hub.permissions import _policy, member_policy, intersect_policies
        from hub.workspace_mutations import label_key
        label,_ = label_key(label)
        gid,tid,secret = token(16),token(16),'rd_'+token()
        now=time.time()
        with self.store.transaction():
            principal=iam.live_principal(self.store,principal)
            profile=validate_profile_consent(self.store,principal,profile_id,profile_version)
            policy=intersect_policies(self.store,principal.space_id,member_policy(self.store,principal.user_id,principal.space_id),_policy(profile))
            from hub.workspace_sources import consent_targets
            snapshots=consent_targets(self.store,principal.space_id,policy)
            self.store.db.execute('INSERT INTO grants(id,user_id,owner_user_id,space_id,profile_id,label,client_id,consent_mode,resource_policy,target_snapshots,profile_version,created,identity_id,user_epoch) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (gid,principal.user_id,principal.user_id,principal.space_id,profile_id,label,client_id,consent_mode,
                 policy.model_dump_json(),json.dumps(snapshots,sort_keys=True),profile['version'],now,principal.identity_id,principal.user_epoch))
            if client_id is not None:
                self.store.db.execute('UPDATE grants SET resource=? WHERE id=?', (self.resource(), gid))
            from hub.gateway.catalog import fingerprint as tool_fingerprint
            ceiling = {}
            for rule in policy.connector_rules:
                binding = self.store.one('SELECT tools FROM gateway_bindings WHERE id=? AND space_id=?', (rule.binding_id, principal.space_id))
                ceiling[rule.binding_id] = {t['name']: tool_fingerprint(t) for t in json.loads(binding['tools']) if t['name'] in rule.tools}
            self.store.db.execute('UPDATE grants SET connector_ceiling=? WHERE id=?', (json.dumps(ceiling, sort_keys=True), gid))
            if issue_token:
                self.store.db.execute("INSERT INTO tokens VALUES(?,?,?,'pat',?,?)",(tid,digest(secret),gid,now+days*86400,now))
            if confirm_external_mcp:
                from hub.gateway.policy import consent_grant
                consent_grant(self.store,principal,gid,profile['version'])
            iam.audit(self.store,principal,'connection.consent',gid,detail={'profile_id':profile_id,'profile_version':profile['version'],
                'consent_mode':consent_mode,'policy':policy.model_dump(),'external_mcp':confirm_external_mcp})
        result = {'grant_id':gid,'connection_id':gid}
        if issue_token:
            result.update(token=secret, expires=now+days*86400)
        return result

    def issue_admin_grant(self, principal: Principal, label: str, days: int = 90,
                          client_id=None, *, issue_token=True):
        if type(days) is not int or not 1 <= days <= 365:
            raise DevError('INVALID_ARGUMENTS', 'Token lifetime must be between 1 and 365 days')
        from hub.workspace_mutations import label_key
        label, _ = label_key(label)
        gid, tid, secret = 'admg_' + token(16), 'admt_' + token(16), 'rdadm_' + token()
        now = time.time()
        with self.store.transaction():
            principal = iam.live_principal(self.store, principal)
            if principal.grant_id or not principal.instance_admin:
                raise DevError('INSTANCE_ADMIN_REQUIRED', '此操作需要实例管理员权限', 403)
            resource = self.admin_resource() if (client_id is not None and self.admin_resource) else None
            self.store.db.execute(
                'INSERT INTO admin_mcp_grants(id,user_id,label,client_id,resource,revoked,created,identity_id,user_epoch) '
                'VALUES(?,?,?,?,?,0,?,?,?)',
                (gid, principal.user_id, label, client_id, resource, now, principal.identity_id, principal.user_epoch),
            )
            if issue_token:
                self.store.db.execute(
                    "INSERT INTO admin_mcp_tokens(id,hash,grant_id,kind,expires,created) VALUES(?,?,?,'pat',?,?)",
                    (tid, digest(secret), gid, now + days * 86400, now),
                )
            self.store.audit(
                principal.actor,
                'admin_mcp.oauth_consent' if client_id is not None else 'admin_mcp.token_created',
                gid,
                detail={'label': label, 'client_id': client_id, 'days': days if issue_token else None},
                commit=False,
            )
        result = {'grant_id': gid, 'id': gid, 'label': label, 'created': now}
        if issue_token:
            result.update(token=secret, expires=now + days * 86400)
        return result
