"""Human-managed connectors, accounts, reviewed exports and explicit delegation."""
from __future__ import annotations
from hub.db_worker import database_endpoint

import base64
import json
import re
import sqlite3
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field, SecretStr

from hub import iam
from dataclasses import replace
from hub.workspace_resources import owned_resource
from hub.access import AccessModel
from hub.gateway import catalog, network, policy
from shared.util import DevError

ID = r'^[A-Za-z0-9_-]{1,100}$'
HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}$")
RESERVED_HEADERS = frozenset({
    'host', 'content-length', 'content-type', 'transfer-encoding', 'connection',
    'keep-alive', 'upgrade', 'te', 'trailer', 'proxy-authorization', 'proxy-authenticate',
    'cookie', 'set-cookie', 'origin', 'accept', 'accept-encoding',
    'mcp-protocol-version', 'mcp-session-id', 'mcp-method', 'mcp-name',
})
SECRET_ENVELOPE_KEY = '__cp_gw_auth__'


class ConnectorCreate(AccessModel):
    label: str = Field(min_length=1, max_length=80)
    endpoint: str = Field(min_length=1, max_length=2048)
    protocol: Literal['auto', 'streamable_http', 'stateless_http'] = 'auto'
    networks: list[str] = Field(default_factory=list, max_length=16)
    allow_http: bool = False


class Toggle(AccessModel):
    expected_version: int = Field(ge=1)
    enabled: bool


class AccountCreate(AccessModel):
    connector_id: str = Field(pattern=ID)
    label: str = Field(min_length=1, max_length=80)
    token: SecretStr = SecretStr('')
    auth_type: Literal['bearer', 'api_key', 'basic', 'none'] = 'bearer'
    auth_header: str = Field(default='Authorization', min_length=1, max_length=128)
    extra_headers: dict[str, SecretStr] = Field(default_factory=dict, max_length=16)
    sharing: Literal['private', 'space'] = 'private'


class AccountUpdate(AccessModel):
    expected_version: int = Field(ge=1)
    enabled: bool
    token: SecretStr | None = None
    auth_type: Literal['bearer', 'api_key', 'basic', 'none'] | None = None
    auth_header: str | None = Field(default=None, min_length=1, max_length=128)
    extra_headers: dict[str, SecretStr] | None = Field(default=None, max_length=16)


class Publish(AccessModel):
    catalog_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    tools: list[str] = Field(min_length=1, max_length=catalog.MAX_TOOLS)
    confirmed: Literal[True]


class BindingCreate(Publish):
    account_id: str = Field(pattern=ID)
    alias: str = Field(pattern=catalog.ALIAS.pattern)


class BindingPublish(Publish):
    expected_version: int = Field(ge=1)


class Consent(AccessModel):
    expected_profile_version: int = Field(ge=1)
    confirmed: Literal[True]


def token_value(value):
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    if not isinstance(raw, str) or len(raw) > 8192 or any(not 33 <= ord(char) <= 126 for char in raw):
        raise DevError('GATEWAY_TOKEN_INVALID', 'Bearer 凭据必须是不含空白的 ASCII 字符，最多 8192 字符')
    return raw


def validate_header_name(name: str, *, allow_authorization: bool = False) -> str:
    if not isinstance(name, str) or not HEADER_NAME.fullmatch(name):
        raise DevError('GATEWAY_HEADER_INVALID', 'HTTP 标头名称格式无效')
    lower = name.lower()
    if lower in RESERVED_HEADERS or (lower == 'authorization' and not allow_authorization):
        raise DevError('GATEWAY_HEADER_INVALID', '不允许覆盖受保护的 HTTP 或 MCP 协议控制标头')
    return name


def validate_header_value(raw: str, *, max_len: int = 8192) -> str:
    if (not isinstance(raw, str) or not raw or len(raw) > max_len or raw != raw.strip()
            or any(c != '\t' and not 32 <= ord(c) <= 126 for c in raw)):
        raise DevError('GATEWAY_TOKEN_INVALID', '认证凭据与标头值必须是非空、无首尾空白与控制字符的 ASCII 字符')
    return raw


def decode_account_secret(raw_decrypted: str) -> tuple[str, dict[str, str]]:
    if isinstance(raw_decrypted, str) and raw_decrypted.startswith('{"' + SECRET_ENVELOPE_KEY + '":'):
        parsed = json.loads(raw_decrypted)
        if isinstance(parsed, dict):
            return str(parsed.get('token') or ''), dict(parsed.get('headers') or {})
    return str(raw_decrypted or ''), {}


def normalize_account_credentials(auth_type: str, auth_header: str, raw_token: str, raw_extra) -> tuple[str, str, str, list[str]]:
    if auth_type == 'bearer':
        norm_header = 'Authorization'
        tok = token_value(raw_token)
    elif auth_type == 'api_key':
        norm_header = validate_header_name(auth_header, allow_authorization=True)
        tok = validate_header_value(raw_token, max_len=8192)
    elif auth_type == 'basic':
        norm_header = 'Authorization'
        checked = validate_header_value(raw_token, max_len=8192)
        if ':' in checked:
            tok = base64.b64encode(checked.encode('utf-8')).decode('ascii')
        else:
            try:
                base64.b64decode(checked, validate=True)
            except (ValueError, TypeError) as exc:
                raise DevError('GATEWAY_TOKEN_INVALID', 'Basic 凭据必须是 user:password 或有效 Base64') from exc
            tok = checked
    elif auth_type == 'none':
        norm_header = 'Authorization'
        if raw_token:
            raise DevError('GATEWAY_TOKEN_INVALID', '无认证模式不能同时提交主凭据 token')
        tok = ''
    else:
        raise DevError('GATEWAY_TOKEN_INVALID', '不支持的认证类型')

    if raw_extra is not None and (not isinstance(raw_extra, dict) or len(raw_extra) > 16):
        raise DevError('GATEWAY_HEADER_INVALID', '附加 HTTP 标头最多支持 16 项')
    primary_lower = norm_header.lower() if (auth_type != 'none' and tok) else ''
    seen_lowers = {primary_lower} if primary_lower else set()
    clean_extra: dict[str, str] = {}
    for key, val in (raw_extra or {}).items():
        val_str = val.get_secret_value() if isinstance(val, SecretStr) else val
        clean_name = validate_header_name(key, allow_authorization=(primary_lower != 'authorization'))
        lower = clean_name.lower()
        if lower in seen_lowers:
            raise DevError('GATEWAY_HEADER_INVALID', '附加 HTTP 标头名称重复或与主认证标头冲突')
        seen_lowers.add(lower)
        clean_extra[clean_name] = validate_header_value(val_str, max_len=4096)
    if not clean_extra and not tok.startswith('{"' + SECRET_ENVELOPE_KEY + '":'):
        encoded_secret = tok
    else:
        encoded_secret = catalog.encoded({SECRET_ENVELOPE_KEY: 1, 'token': tok, 'headers': clean_extra})
    return auth_type, norm_header, encoded_secret, sorted(clean_extra.keys())


def account_request_headers(account: dict, raw_decrypted: str) -> dict[str, str]:
    tok, extra = decode_account_secret(raw_decrypted)
    headers = dict(extra)
    auth_type = account.get('auth_type') or 'bearer'
    auth_header = account.get('auth_header') or 'Authorization'
    if auth_type == 'bearer' and tok:
        headers['Authorization'] = 'Bearer ' + tok
    elif auth_type == 'api_key' and tok:
        headers[auth_header] = tok
    elif auth_type == 'basic' and tok:
        headers['Authorization'] = 'Basic ' + tok
    return headers


def managed_account(store, principal, identifier):
    row = store.one('SELECT * FROM gateway_accounts WHERE id=? AND space_id=?', (identifier, principal.space_id))
    if not row or (row['owner_user_id'] != principal.user_id and not (row['sharing'] == 'space' and principal.admin)):
        raise DevError('GATEWAY_ACCOUNT_NOT_FOUND', '找不到可管理的后端帐户', 404)
    return row


def public_account(row):
    return ({key: row[key] for key in ('id', 'connector_id', 'label', 'sharing', 'owner_user_id', 'enabled', 'version', 'catalog_hash')}
            | {'auth_type': row.get('auth_type') or 'bearer',
               'auth_header': row.get('auth_header') or 'Authorization',
               'extra_header_names': json.loads(row.get('extra_header_names') or '[]')})


def public_binding(row):
    return {**{key: row[key] for key in ('id', 'account_id', 'alias', 'enabled', 'version', 'catalog_hash')},
            'tools': [tool['name'] for tool in json.loads(row['tools'])]}


def selected_tools(account, body):
    if account['catalog_hash'] != body.catalog_hash:
        raise DevError('GATEWAY_CATALOG_CHANGED', '发现目录已改变；请重新阅读工具定义后批准', 409)
    tools = json.loads(account['catalog'])
    names = set(body.tools)
    if len(names) != len(body.tools) or not names <= {tool['name'] for tool in tools}:
        raise DevError('GATEWAY_TOOL_INVALID', '只能发布当前已发现且不重复的工具名称')
    return [tool for tool in tools if tool['name'] in names]


def limit(store, table, space_id, maximum):
    # Table is always a fixed internal constant, never an HTTP input.
    if store.one(f'SELECT count(*) AS n FROM {table} WHERE space_id=?', (space_id,))['n'] >= maximum:
        raise DevError('GATEWAY_CONFIG_LIMIT', '此空间的 MCP 配置数量达到上限', 409)


def make_router(auth, runtime):
    gateway, store = runtime.gateway, runtime.store
    router = APIRouter()

    def actor(request, write=False, instance=False):
        gateway.require_enabled()
        return auth.instance(request, write) if instance else auth.panel(request, write)

    def owned_grant(principal, identifier):
        row = store.one('SELECT * FROM grants WHERE id=? AND user_id=? AND space_id=?', (identifier, principal.user_id, principal.space_id))
        if not row:
            raise DevError('GATEWAY_GRANT_NOT_FOUND', '找不到此账号的连接授权', 404)
        return row

    @router.get('/api/spaces/{space_id}/mcp-gateway')
    @database_endpoint(store)
    def overview(request: Request):
        principal = auth.panel(request)
        if not gateway.enabled:
            return {'enabled': False, 'connectors': [], 'accounts': [], 'bindings': [], 'grants': [], 'calls': []}
        connectors = store.all('SELECT * FROM gateway_connectors WHERE owner_user_id=? OR EXISTS(SELECT 1 FROM gateway_accounts a WHERE a.connector_id=gateway_connectors.id AND a.space_id=?) ORDER BY created,id', (principal.user_id,principal.space_id))
        accounts = [r for r in store.all('SELECT * FROM gateway_accounts WHERE space_id=? ORDER BY created,id', (principal.space_id,)) if policy.accessible(r, principal)]
        allowed = {r['id'] for r in accounts}
        bindings = [public_binding(r) for r in store.all('SELECT * FROM gateway_bindings WHERE space_id=? ORDER BY alias,id', (principal.space_id,)) if r['account_id'] in allowed]
        by_binding: dict[str, list[dict]] = {}
        for prow in store.all('SELECT id,label,enabled,policy FROM access_profiles WHERE space_id=? ORDER BY label_key,id', (principal.space_id,)):
            try:
                rules = json.loads(prow['policy']).get('connector_rules', [])
            except (ValueError, TypeError, AttributeError):
                rules = []
            for rule in rules:
                if isinstance(rule, dict) and rule.get('binding_id') and isinstance(rule.get('tools'), list) and rule['tools']:
                    by_binding.setdefault(rule['binding_id'], []).append({
                        'profile_id': prow['id'],
                        'label': prow['label'],
                        'enabled': bool(prow['enabled']),
                        'loading': 'on_demand' if rule.get('loading') == 'on_demand' else 'always',
                        'tool_count': len(rule['tools']),
                    })
        for item in bindings:
            item['profiles'] = by_binding.get(item['id'], [])
        grants = store.all("""SELECT g.id,g.label,g.profile_id,g.consent_mode,g.resource_policy,p.version AS profile_version,c.consent_version
            FROM grants g JOIN access_profiles p ON p.id=g.profile_id AND p.space_id=g.space_id
            LEFT JOIN gateway_consents c ON c.grant_id=g.id
            WHERE g.space_id=? AND g.user_id=? AND g.revoked=0 ORDER BY g.created DESC LIMIT 200""", (principal.space_id,principal.user_id))
        for grant in grants:
            snapshot = grant.pop('resource_policy')
            try:
                grant['fixed_tools'] = json.loads(snapshot).get('connector_rules', []) if snapshot else []
            except (ValueError, TypeError, AttributeError):
                grant['fixed_tools'] = []
        calls = store.all('''SELECT id,binding_id,tool,state,error_code,created,updated FROM gateway_calls
            WHERE space_id=? AND user_id=? ORDER BY created DESC,id DESC LIMIT 50''', (principal.space_id, principal.user_id))
        return {'enabled': True, 'instance_admin': principal.instance_admin, 'space_admin': principal.admin,
                'user_id': principal.user_id, 'connectors': connectors, 'accounts': [public_account(r) for r in accounts],
                'bindings': bindings, 'grants': grants, 'calls': calls}

    @router.get('/api/mcp-gateway/connectors')
    @database_endpoint(store)
    def connector_inventory(request: Request):
        principal=actor(request)
        return {'connectors':store.all('SELECT * FROM gateway_connectors'+(' ORDER BY created,id' if principal.instance_admin else ' WHERE owner_user_id=? ORDER BY created,id'),
                                      () if principal.instance_admin else (principal.user_id,))}

    @router.post('/api/mcp-gateway/connectors', status_code=201)
    @database_endpoint(store)
    def create_connector(request: Request, body: ConnectorCreate):
        principal = actor(request, True, instance=True)
        endpoint = network.endpoint(body.endpoint, body.networks, body.allow_http)
        identifier = 'gwc_' + uuid.uuid4().hex
        with store.transaction():
            if store.one('SELECT count(*) AS n FROM gateway_connectors WHERE owner_user_id=?',(principal.user_id,))['n']>=64:
                raise DevError('GATEWAY_CONFIG_LIMIT','The account connector limit was reached',409)
            store.db.execute('''INSERT INTO gateway_connectors(id,owner_user_id,label,endpoint,protocol,networks,allow_http,created)
                VALUES(?,?,?,?,?,?,?,?)''', (identifier, principal.user_id, body.label, endpoint, body.protocol,
                                             json.dumps(body.networks), int(body.allow_http), time.time()))
            store.audit(principal.actor, 'gateway.connector_created', identifier, detail={'protocol': body.protocol}, commit=False)
        return store.one('SELECT * FROM gateway_connectors WHERE id=?', (identifier,))

    @router.patch('/api/mcp-gateway/connectors/{identifier}')
    @database_endpoint(store)
    def toggle_connector(identifier: str, request: Request, body: Toggle):
        principal = actor(request, True, instance=True)
        with store.transaction():
            owned_resource(store,principal,'gateway_connectors',identifier)
            changed = store.db.execute('UPDATE gateway_connectors SET enabled=?,version=version+1 WHERE id=? AND version=?',
                                      (int(body.enabled),identifier,body.expected_version)).rowcount
            if not changed:
                raise DevError('GATEWAY_CONFIG_CHANGED', '连接不存在或版本已变化', 409)
            store.audit(principal.actor, 'gateway.connector_changed', identifier, detail={'enabled': body.enabled}, commit=False)
        return {'ok': True}

    @router.post('/api/spaces/{space_id}/mcp-gateway/accounts', status_code=201)
    @database_endpoint(store)
    def create_account(request: Request, body: AccountCreate):
        principal = actor(request, True)
        if body.sharing == 'space' and not principal.admin:
            raise DevError('SPACE_ADMIN_REQUIRED', '共享服务帐户必须由空间管理员建立', 403)
        iam.require_space_capability(store,principal,'resources')
        connector=owned_resource(store,replace(principal,space_id=None),'gateway_connectors',body.connector_id)
        if not connector['enabled']:
            raise DevError('GATEWAY_CONNECTOR_NOT_FOUND', '找不到可用的 MCP 连接', 404)
        norm_type, norm_header, plain_secret, extra_names = normalize_account_credentials(
            body.auth_type, body.auth_header, body.token.get_secret_value(), body.extra_headers)
        secret = store.encrypt(plain_secret)
        identifier = 'gwa_' + uuid.uuid4().hex
        with store.transaction():
            limit(store, 'gateway_accounts', principal.space_id, 128)
            store.db.execute('''INSERT INTO gateway_accounts(id,connector_id,space_id,owner_user_id,label,sharing,secret,auth_type,auth_header,extra_header_names,created)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''', (identifier, body.connector_id, principal.space_id, principal.user_id, body.label, body.sharing, secret, norm_type, norm_header, json.dumps(extra_names), time.time()))
            store.audit(principal.actor, 'gateway.account_created', identifier, detail={'sharing': body.sharing, 'auth_type': norm_type}, commit=False)
        return public_account(store.one('SELECT * FROM gateway_accounts WHERE id=?', (identifier,)))

    @router.patch('/api/spaces/{space_id}/mcp-gateway/accounts/{identifier}')
    @database_endpoint(store)
    def update_account(identifier: str, request: Request, body: AccountUpdate):
        principal = actor(request, True)
        with store.transaction():
            row = managed_account(store, principal, identifier)
            if row['version'] != body.expected_version:
                raise DevError('GATEWAY_CONFIG_CHANGED', '帐户已被修改', 409)
            rotating = any(x is not None for x in (body.token, body.auth_type, body.auth_header, body.extra_headers))
            if rotating:
                old_tok, old_extra = decode_account_secret(store.decrypt(row['secret']))
                next_type = body.auth_type if body.auth_type is not None else (row.get('auth_type') or 'bearer')
                next_header = body.auth_header if body.auth_header is not None else (row.get('auth_header') or 'Authorization')
                if next_type == 'none' and body.token is None:
                    next_tok = ''
                else:
                    next_tok = body.token.get_secret_value() if body.token is not None else old_tok
                next_extra = body.extra_headers if body.extra_headers is not None else old_extra
                norm_type, norm_header, plain_secret, extra_names = normalize_account_credentials(
                    next_type, next_header, next_tok, next_extra)
                secret = store.encrypt(plain_secret)
                extra_names_json = json.dumps(extra_names)
            else:
                secret = row['secret']
                norm_type = row.get('auth_type') or 'bearer'
                norm_header = row.get('auth_header') or 'Authorization'
                extra_names_json = row.get('extra_header_names') or '[]'
            store.db.execute('UPDATE gateway_accounts SET enabled=?,secret=?,auth_type=?,auth_header=?,extra_header_names=?,version=version+1 WHERE id=?',
                             (int(body.enabled), secret, norm_type, norm_header, extra_names_json, identifier))
            if rotating:
                store.db.execute("UPDATE gateway_accounts SET catalog='[]',catalog_hash='' WHERE id=?", (identifier,))
            store.audit(principal.actor, 'gateway.account_changed', identifier, detail={'enabled': body.enabled, 'credential_rotated': rotating, 'auth_type': norm_type}, commit=False)
        return public_account(store.one('SELECT * FROM gateway_accounts WHERE id=?', (identifier,)))

    @router.post('/api/spaces/{space_id}/mcp-gateway/accounts/{identifier}/discover')
    async def discover(identifier: str, request: Request):
        principal = await store.run(actor, request, True)
        return await gateway.discover(principal, identifier, lambda: actor(request, True))

    @router.post('/api/spaces/{space_id}/mcp-gateway/bindings', status_code=201)
    @database_endpoint(store)
    def create_binding(request: Request, body: BindingCreate):
        principal = iam.require_space_capability(store,actor(request,True),'resources')
        with store.transaction():
            account = managed_account(store, principal, body.account_id)
            tools = selected_tools(account, body)
            limit(store, 'gateway_bindings', principal.space_id, 128)
            identifier = 'gwb_' + uuid.uuid4().hex
            try:
                store.db.execute('''INSERT INTO gateway_bindings(id,account_id,space_id,alias,tools,catalog_hash,created)
                    VALUES(?,?,?,?,?,?,?)''', (identifier, account['id'], principal.space_id, body.alias,
                                                 catalog.encoded(tools), catalog.fingerprint(tools), time.time()))
            except sqlite3.IntegrityError as exc:
                raise DevError('GATEWAY_ALIAS_EXISTS', '此空间已有相同命名空间；停用后也不会重新分配旧名称', 409) from exc
            store.audit(principal.actor, 'gateway.tools_published', identifier, detail={'tools': body.tools}, commit=False)
        return public_binding(store.one('SELECT * FROM gateway_bindings WHERE id=?', (identifier,)))

    @router.post('/api/spaces/{space_id}/mcp-gateway/bindings/{identifier}/publish')
    @database_endpoint(store)
    def publish_binding(identifier: str, request: Request, body: BindingPublish):
        principal = iam.require_space_capability(store,actor(request,True),'resources')
        with store.transaction():
            binding, _, _ = policy.binding_rows(store, identifier, principal.space_id)
            account = managed_account(store, principal, binding['account_id'])
            if binding['version'] != body.expected_version:
                raise DevError('GATEWAY_CONFIG_CHANGED', '工具发布已被修改', 409)
            tools = selected_tools(account, body)
            store.db.execute('UPDATE gateway_bindings SET tools=?,catalog_hash=?,version=version+1 WHERE id=?', (catalog.encoded(tools), catalog.fingerprint(tools), identifier))
            store.audit(principal.actor, 'gateway.tools_published', identifier, detail={'tools': body.tools}, commit=False)
        return public_binding(store.one('SELECT * FROM gateway_bindings WHERE id=?', (identifier,)))

    @router.patch('/api/spaces/{space_id}/mcp-gateway/bindings/{identifier}')
    @database_endpoint(store)
    def toggle_binding(identifier: str, request: Request, body: Toggle):
        principal = iam.require_space_capability(store,actor(request,True),'resources')
        with store.transaction():
            binding, _, _ = policy.binding_rows(store, identifier, principal.space_id)
            managed_account(store, principal, binding['account_id'])
            if binding['version'] != body.expected_version:
                raise DevError('GATEWAY_CONFIG_CHANGED', '工具发布已被修改', 409)
            store.db.execute('UPDATE gateway_bindings SET enabled=?,version=version+1 WHERE id=?', (int(body.enabled), identifier))
            store.audit(principal.actor, 'gateway.binding_changed', identifier, detail={'enabled': body.enabled}, commit=False)
        return {'ok': True}

    @router.post('/api/spaces/{space_id}/mcp-gateway/grants/{identifier}/consent')
    @database_endpoint(store)
    def consent(identifier: str, request: Request, body: Consent):
        principal = actor(request, True)
        with store.transaction():
            grant = owned_grant(principal, identifier)
            policy.consent_grant(store, principal, identifier, body.expected_profile_version)
        return {'ok': True, 'consent_version': 1}

    @router.delete('/api/spaces/{space_id}/mcp-gateway/grants/{identifier}/consent')
    @database_endpoint(store)
    def revoke_consent(identifier: str, request: Request):
        principal = actor(request, True)
        with store.transaction():
            owned_grant(principal, identifier)
            store.db.execute('DELETE FROM gateway_consents WHERE grant_id=?', (identifier,))
            store.audit(principal.actor, 'gateway.delegation_revoked', identifier, commit=False)
        return {'ok': True}

    return router
