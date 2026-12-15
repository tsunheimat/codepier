"""Transport safety, bounded schema validation and response envelope regression."""
import asyncio
import json
import pytest
import httpx

from hub.gateway.registry import (
    SECRET_ENVELOPE_KEY,
    account_request_headers,
    decode_account_secret,
    normalize_account_credentials,
)
from hub.gateway.remote import Session, BackendError, RemotePool
from hub.gateway.service import result_value
from hub.gateway.validation import Validator
from shared.util import DevError
from tests.test_mcp_gateway import Backend, public_dns, TOOLS

CONFIG = {'endpoint': 'https://mcp.example/mcp', 'protocol': 'auto', 'networks': '[]', 'allow_http': 0}


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [401, 403, 429, 500, 503, 302])
async def test_failed_probe_does_not_retry_with_legacy_or_leak_challenges(status):
    requests = []
    async def handle(request):
        requests.append(request)
        return httpx.Response(status, headers={'Location': 'https://unapproved.example', 'WWW-Authenticate': 'SECRET'}, request=request)
    session = Session(CONFIG, 'backend-only', resolver=public_dns, transport=httpx.MockTransport(handle))
    try:
        with pytest.raises(DevError) as error:
            await session.tools()
        assert 'SECRET' not in str(error.value)
        assert len(requests) == 1
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_expired_legacy_session_is_not_replayed():
    backend = Backend(modern=False)
    calls = []
    async def handle(request):
        body = json.loads(request.content)
        if body['method'] == 'tools/call':
            calls.append(body)
            return httpx.Response(404, request=request)
        return await backend.handle(request)
    session = Session(CONFIG, '', resolver=public_dns, transport=httpx.MockTransport(handle))
    try:
        with pytest.raises(BackendError, match='过期'):
            await session.call('run', {}, lambda: None)
        assert len(calls) == 1 and session.session_id is None and session.version is None
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_pool_does_not_share_active_credentials_or_evict_active_client():
    pool = RemotePool(limit=1)
    session = await pool.get(('grant-A',), CONFIG, 'a')
    assert await pool.get(('grant-A',), CONFIG, 'a') is session
    await pool.release(('grant-A',))
    with pytest.raises(DevError, match='上限'):
        await pool.get(('grant-B',), CONFIG, 'b')
    await pool.release(('grant-A',))
    assert await pool.get(('grant-B',), CONFIG, 'b') is not session
    await pool.release(('grant-B',))
    await pool.close()


@pytest.mark.parametrize('raw', [
    {'resultType': 'input_required', 'content': []},
    {'content': [{'type': 'resource_link', 'uri': 'https://private.example'}]},
    {'content': [{'type': 'image', 'data': 'not base64', 'mimeType': 'image/png'}]},
    {'content': [], 'structuredContent': 'bad'},
])
def test_unsupported_results_fail_closed_without_fake_conversion(raw):
    with pytest.raises(DevError):
        result_value(raw, TOOLS[0])


@pytest.mark.asyncio
async def test_pathological_schema_worker_is_bounded_and_capacity_recovers():
    validator = Validator(timeout=2)
    schema = {'type': 'object', 'properties': {'text': {'type': 'string', 'pattern': '^(a+)+$'}}}
    with pytest.raises(DevError):
        await validator.validate(schema, {'text': 'a' * 1000 + '!'})
    assert validator.active == 0
    # Independent normal validation must not inherit the exhausted worker.
    validator.timeout = 8
    await validator.validate({'type': 'object'}, {})
    assert validator.active == 0


@pytest.mark.asyncio
async def test_cancelled_schema_worker_is_reaped_and_capacity_recovers(monkeypatch):
    # Wait for actual IPC admission, not a machine-speed-dependent sleep.
    validator = Validator(timeout=8)
    entered = asyncio.Event()
    real_spawn = asyncio.create_subprocess_exec
    workers = []
    async def spawn(*args, **kwargs):
        process = await real_spawn(*args, **kwargs)
        workers.append(process)
        communicate = process.communicate
        async def observed(data):
            entered.set()
            return await communicate(data)
        process.communicate = observed
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    schema = {'type': 'object', 'properties': {'text': {'type': 'string', 'pattern': '^(a+)+$'}}}
    task = asyncio.create_task(validator.validate(schema, {'text': 'a' * 1000 + '!'}))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert validator.active == 0
    assert len(workers) == 1 and workers[0].returncode is not None


@pytest.mark.asyncio
async def test_structured_auth_headers_and_reserved_header_guardrails():
    # Plain bearer without extra_headers preserves raw string format for keyring compatibility.
    auth_type, header, plain, names = normalize_account_credentials('bearer', 'Authorization', 'plain-tok', {})
    assert (auth_type, header, plain, names) == ('bearer', 'Authorization', 'plain-tok', [])
    assert decode_account_secret(plain) == ('plain-tok', {})

    # Custom API key + extra_headers uses encrypted envelope and never leaks Authorization.
    auth_type, header, env_secret, names = normalize_account_credentials(
        'api_key', 'X-Goog-Api-Key', 'stitch-secret-123', {'X-Goog-User-Project': 'proj-alpha'}
    )
    assert auth_type == 'api_key' and header == 'X-Goog-Api-Key'
    assert names == ['X-Goog-User-Project']
    assert env_secret.startswith('{"' + SECRET_ENVELOPE_KEY + '":')
    built = account_request_headers({'auth_type': auth_type, 'auth_header': header}, env_secret)
    assert built == {'X-Goog-Api-Key': 'stitch-secret-123', 'X-Goog-User-Project': 'proj-alpha'}

    # Basic auth auto-encodes user:password; none mode supports extra headers only.
    _, _, basic_sec, _ = normalize_account_credentials('basic', 'Authorization', 'dev:secret', {})
    assert account_request_headers({'auth_type': 'basic', 'auth_header': 'Authorization'}, basic_sec) == {
        'Authorization': 'Basic ZGV2OnNlY3JldA=='
    }
    _, _, none_sec, _ = normalize_account_credentials('none', 'Authorization', '', {'X-Tenant': 't1'})
    assert account_request_headers({'auth_type': 'none', 'auth_header': 'Authorization'}, none_sec) == {
        'X-Tenant': 't1'
    }
    with pytest.raises(DevError):
        normalize_account_credentials('none', 'Authorization', 'unexpected-token', {})

    for bad_header in ('Host', 'Cookie', 'Mcp-Session-Id', 'MCP-Protocol-Version', 'Content-Length', 'Bad Header'):
        with pytest.raises(DevError):
            normalize_account_credentials('api_key', bad_header, 'secret', {})
        with pytest.raises(DevError):
            normalize_account_credentials('bearer', 'Authorization', 'secret', {bad_header: 'v'})
    with pytest.raises(DevError):
        normalize_account_credentials('api_key', 'X-Goog-Api-Key', 'secret', {'x-goog-api-key': 'dup'})
    with pytest.raises(DevError):
        normalize_account_credentials('api_key', 'X-Goog-Api-Key', 'bad\r\nvalue', {})

    seen_headers = []
    backend = Backend(modern=False)
    async def handle(request):
        seen_headers.append(dict(request.headers))
        return await backend.handle(request)
    session = Session(CONFIG, env_secret, resolver=public_dns, transport=httpx.MockTransport(handle), auth_headers=built)
    try:
        await session.tools()
        assert seen_headers[-1]['x-goog-api-key'] == 'stitch-secret-123'
        assert seen_headers[-1]['x-goog-user-project'] == 'proj-alpha'
        assert 'authorization' not in seen_headers[-1]
        assert seen_headers[-1]['host'] == 'mcp.example'
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_auto_protocol_caches_streamable_http_hint_and_accepts_2024_11_05_with_self_healing():
    methods = []
    allow_stateless = False

    async def handle(request):
        body = json.loads(request.content)
        method = body['method']
        methods.append(method)
        rid = body.get('id')
        if method == 'server/discover':
            if not allow_stateless:
                return httpx.Response(404, json={'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32601, 'message': 'not found'}}, request=request)
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rid, 'result': {
                'resultType': 'complete', 'supportedVersions': ['2026-07-28'], 'capabilities': {'tools': {}}
            }}, request=request)
        if method == 'initialize':
            if allow_stateless:
                return httpx.Response(400, json={'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32601, 'message': 'stateless only'}}, request=request)
            return httpx.Response(200, headers={'Mcp-Session-Id': 'streamable-2024'}, json={'jsonrpc': '2.0', 'id': rid, 'result': {
                'protocolVersion': '2024-11-05', 'serverInfo': {'name': 'stitch-like', 'version': '1'}, 'capabilities': {'tools': {}}
            }}, request=request)
        if method == 'notifications/initialized':
            return httpx.Response(202, request=request)
        if method == 'tools/list':
            res = {'tools': TOOLS}
            if allow_stateless:
                res['resultType'] = 'complete'
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rid, 'result': res}, request=request)
        raise AssertionError(method)

    connector_cfg = {'id': 'gwc_stitch', 'version': 1, **CONFIG}
    pool = RemotePool(resolver=public_dns, transport=httpx.MockTransport(handle))
    try:
        s1 = await pool.get(('grant-1',), connector_cfg, '')
        await s1.tools()
        await pool.release(('grant-1',))
        assert s1.version == '2024-11-05'
        assert pool.protocol_hints[('gwc_stitch', 1)] == 'streamable_http'
        assert methods == ['server/discover', 'initialize', 'notifications/initialized', 'tools/list']

        # Second independent session reuses cached 'streamable_http' hint without a failing server/discover round-trip.
        methods.clear()
        s2 = await pool.get(('grant-2',), connector_cfg, '')
        await s2.tools()
        await pool.release(('grant-2',))
        assert methods == ['initialize', 'notifications/initialized', 'tools/list']

        # Self-healing fallback when upstream upgrades to stateless 2026-07-28 only.
        allow_stateless = True
        methods.clear()
        s3 = await pool.get(('grant-3',), connector_cfg, '')
        await s3.tools()
        await pool.release(('grant-3',))
        assert methods == ['initialize', 'server/discover', 'tools/list']
        assert pool.protocol_hints[('gwc_stitch', 1)] == 'stateless_http'
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_expired_streamable_session_reconnects_for_readonly_tools_discovery_only():
    backend = Backend(modern=False)
    expire_next_list = False

    async def handle(request):
        nonlocal expire_next_list
        body = json.loads(request.content)
        if body['method'] == 'tools/list' and expire_next_list:
            expire_next_list = False
            return httpx.Response(404, request=request)
        return await backend.handle(request)

    session = Session({**CONFIG, 'protocol': 'streamable_http'}, '', resolver=public_dns, transport=httpx.MockTransport(handle))
    try:
        first = await session.tools()
        assert len(first) == 2 and session.session_id == 'sid-1'
        expire_next_list = True
        second = await session.tools()
        assert len(second) == 2 and session.session_id == 'sid-2'
        assert backend.initializations == 2
    finally:
        await session.close()
