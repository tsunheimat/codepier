"""Only workspace Connection OAuth is advertised or accepted after cutoff."""
import base64
import hashlib
import json
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

import pytest

from hub.store import Store
from shared.crypto import digest
from shared.workspace_contracts import WORKSPACE_SCOPE
from shared.util import DevError
from tests.test_audit_api import api, rpc  # noqa: F401


LOOPBACK_REDIRECT = 'http://localhost:12345/oauth/callback'
GEMINI_REDIRECTS = [
    f'https://oauth-redirect{environment}.googleusercontent.com/{path}/user_bound_custom-mcp-0123456789abcdef01234567'
    for path in ('r', 'a') for environment in ('-sandbox', '-test', '')
]
VERIFIER = 'v' * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b'=').decode()


def authorize(client, scopes, *, redirect=LOOPBACK_REDIRECT, client_id=None,
              resource='http://testserver/mcp', state='fixture-state'):
    if client_id is None:
        registration = client.post('/oauth/register', json={'redirect_uris': [redirect]})
        assert registration.status_code == 201, registration.text
        client_id = registration.json()['client_id']
    return client.get('/oauth/authorize',params={
        'response_type':'code','client_id':client_id,
        'redirect_uri':redirect,'scope':' '.join(scopes),'state':state,
        'code_challenge':CHALLENGE,'code_challenge_method':'S256','resource':resource},
        follow_redirects=False)


@pytest.fixture
def agent_oauth_api(monkeypatch, request):
    monkeypatch.delenv('OAUTH_REDIRECT_HOSTS', raising=False)
    monkeypatch.delenv('OAUTH_REDIRECT_URIS', raising=False)
    monkeypatch.delenv('OAUTH_ALLOW_GEMINI_REDIRECTS', raising=False)
    app, client, _ = request.getfixturevalue('api')
    issuer = 'https://codepier.example'
    settings = client.put('/api/settings', json={'public_url': issuer})
    assert settings.status_code == 200, settings.text
    return app, client, issuer


@pytest.mark.parametrize('redirect', [GEMINI_REDIRECTS[2], LOOPBACK_REDIRECT])
def test_agent_oauth_discovers_and_authorizes_workspace_tools(agent_oauth_api, redirect):
    app, client, issuer = agent_oauth_api
    is_gemini = redirect in GEMINI_REDIRECTS
    method = 'client_secret_post' if is_gemini else 'none'
    probe = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
    assert probe.status_code == 401
    metadata_url = re.search(r'resource_metadata="([^"]+)"', probe.headers['WWW-Authenticate']).group(1)
    resource = metadata_response(client, metadata_url)
    assert resource['resource'] == issuer + '/mcp'
    assert resource['authorization_servers'] == [issuer]
    metadata = metadata_response(client, issuer + '/.well-known/oauth-authorization-server')
    assert metadata['issuer'] == issuer
    assert metadata['authorization_response_iss_parameter_supported'] is True
    assert method in metadata['token_endpoint_auth_methods_supported']
    registered = client.post(metadata['registration_endpoint'], json={
        'client_name': 'Google' if is_gemini else 'Gemini CLI', 'token_endpoint_auth_method': method,
        'redirect_uris': GEMINI_REDIRECTS if is_gemini else [redirect],
        'grant_types': ['authorization_code', 'refresh_token'], 'response_types': ['code'],
    })
    assert registered.status_code == 201, registered.text
    registration = registered.json()
    assert registration['token_endpoint_auth_method'] == method
    client_id = registration['client_id']
    credentials = {'client_id': client_id}
    secret_hash = app.state.store.one('SELECT secret_hash FROM oauth_clients WHERE id=?', (client_id,))['secret_hash']
    if is_gemini:
        assert registration['client_secret_expires_at'] == 0
        assert secret_hash == digest(registration['client_secret'])
        assert registered.headers['cache-control'] == 'no-store'
        credentials['client_secret'] = registration['client_secret']
        # Google callbacks can register distinct clients, but consent can only
        # redirect to one of the six full URIs registered for this client.
        changed = authorize(client, [WORKSPACE_SCOPE], redirect=redirect + '-other', client_id=client_id,
                            resource=resource['resource'])
        assert changed.json()['error']['code'] == 'INVALID_REDIRECT'
    else:
        assert 'client_secret' not in registration
        assert secret_hash is None

    start = authorize(client, resource['scopes_supported'], redirect=redirect,
                      client_id=client_id, resource=resource['resource'])
    assert start.status_code == 303, start.text
    request_id = parse_qs(urlsplit(start.headers['location']).query)['authorize'][0]
    pending = '/api/oauth/requests/' + request_id
    details = client.get(pending)
    assert details.status_code == 200, details.text
    selected = client.post(pending + '/select-space', json={
        'space_id': 'audit-space', 'selection_version': details.json()['selection_version'],
    })
    assert selected.status_code == 200, selected.text
    profile = next(p for p in selected.json()['profiles'] if p['label'] == 'Audit access')
    decision = client.post(pending + '/decide', json={
        'allow': True, 'space_id': 'audit-space', 'selection_version': selected.json()['selection_version'],
        'profile_id': profile['id'], 'profile_version': profile['version'],
    })
    assert decision.status_code == 200, decision.text
    target = urlsplit(decision.json()['redirect'])
    assert target._replace(query='').geturl() == redirect
    callback = parse_qs(target.query)
    assert callback['iss'] == [issuer]
    assert callback['state'] == ['fixture-state']

    request = {**credentials, 'grant_type': 'authorization_code', 'code': callback['code'][0],
               'redirect_uri': redirect, 'resource': resource['resource'], 'code_verifier': VERIFIER}
    if is_gemini:
        missing_secret = {k: v for k, v in request.items() if k != 'client_secret'}
        assert client.post(metadata['token_endpoint'], data=missing_secret).json()['error'] == 'invalid_client'
    wrong_verifier = client.post(metadata['token_endpoint'], data={**request, 'code_verifier': 'x' * 64})
    assert wrong_verifier.json()['error'] == 'invalid_grant'
    exchange = client.post(metadata['token_endpoint'], data=request)
    assert exchange.status_code == 200, exchange.text
    tokens = exchange.json()
    refresh_request = {
        **credentials, 'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token'],
        'resource': resource['resource'],
    }
    if is_gemini:
        wrong = client.post(metadata['token_endpoint'], data={**refresh_request, 'client_secret': 'wrong'})
        assert wrong.json()['error'] == 'invalid_client'
    refresh = client.post(metadata['token_endpoint'], data=refresh_request)
    assert refresh.status_code == 200, refresh.text
    fresh = refresh.json()
    assert fresh['refresh_token'] != tokens['refresh_token']
    list_tools = {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}
    assert rpc(client, fresh['access_token'], list_tools).json()['result']['tools']
    if is_gemini:
        denied = client.post(metadata['revocation_endpoint'], data={'client_id': client_id, 'token': fresh['refresh_token']})
        assert denied.json()['error'] == 'invalid_client'
        assert rpc(client, fresh['access_token'], list_tools).status_code == 200
    revoked = client.post(metadata['revocation_endpoint'], data={**credentials, 'token': fresh['refresh_token']})
    assert revoked.status_code == 200
    assert rpc(client, fresh['access_token'], list_tools).status_code == 401


def test_agent_oauth_denial_returns_issuer_and_preserves_callback_query(agent_oauth_api):
    _, client, issuer = agent_oauth_api
    redirect = LOOPBACK_REDIRECT + '?view=setup'
    response = authorize(client, [WORKSPACE_SCOPE], redirect=redirect, resource=issuer + '/mcp')
    assert response.status_code == 303, response.text
    request_id = parse_qs(urlsplit(response.headers['location']).query)['authorize'][0]
    denied = client.post('/api/oauth/requests/' + request_id + '/decide', json={
        'allow': False, 'selection_version': 1,
    })
    assert denied.status_code == 200, denied.text
    assert parse_qs(urlsplit(denied.json()['redirect']).query) == {
        'view': ['setup'], 'iss': [issuer], 'state': ['fixture-state'], 'error': ['access_denied'],
    }


@pytest.mark.parametrize('redirect', [
    GEMINI_REDIRECTS[0] + '?view=setup',
    GEMINI_REDIRECTS[0].replace('/r/', '/other/'),
    GEMINI_REDIRECTS[0].replace('googleusercontent.com', 'googleusercontent.com.example'),
    GEMINI_REDIRECTS[0].replace('https://', 'http://'),
    LOOPBACK_REDIRECT + '?%69ss=other',
])
def test_agent_registration_rejects_unlisted_callback_or_reserved_issuer(agent_oauth_api, redirect):
    _, client, _ = agent_oauth_api
    result = client.post('/oauth/register', json={'redirect_uris': [redirect]})
    assert result.status_code == 400, result.text
    assert result.json()['error'] == 'invalid_redirect_uri'


def test_gemini_callback_default_can_be_disabled_and_an_exact_url_explicitly_allowed(monkeypatch, request):
    monkeypatch.delenv('OAUTH_REDIRECT_HOSTS', raising=False)
    monkeypatch.setenv('OAUTH_ALLOW_GEMINI_REDIRECTS', 'false')
    monkeypatch.setenv('OAUTH_REDIRECT_URIS', GEMINI_REDIRECTS[0])
    _, client, _ = request.getfixturevalue('api')
    registration = {'token_endpoint_auth_method': 'client_secret_post'}
    assert client.post('/oauth/register', json={**registration, 'redirect_uris': GEMINI_REDIRECTS}).status_code == 400
    assert client.post('/oauth/register', json={**registration, 'redirect_uris': GEMINI_REDIRECTS[:1]}).status_code == 201


def test_client_secret_schema_upgrade_preserves_existing_public_registration(tmp_path):
    directory = tmp_path / 'hub'
    Store(directory).close()
    with sqlite3.connect(directory / 'hub.sqlite3') as db:
        db.execute('ALTER TABLE oauth_clients DROP COLUMN secret_hash')
        db.execute('INSERT INTO oauth_clients VALUES (?,?,?,?)', ('existing', 'Local client', json.dumps([LOOPBACK_REDIRECT]), 1))
    store = Store(directory)
    try:
        assert store.one('SELECT * FROM oauth_clients WHERE id=?', ('existing',)) == {
            'id': 'existing', 'name': 'Local client', 'redirects': json.dumps([LOOPBACK_REDIRECT]),
            'created': 1, 'secret_hash': None,
        }
    finally:
        store.close()


def metadata_response(client, path, **kwargs):
    response=client.get(path,**kwargs)
    assert response.status_code==200,response.text
    assert response.headers['access-control-allow-origin']=='*'
    assert response.headers['cache-control']=='no-store'
    return response.json()


@pytest.mark.parametrize('path',[
    '/.well-known/oauth-protected-resource',
    '/.well-known/oauth-protected-resource/mcp',
    '/.well-known/oauth-authorization-server',
])
def test_all_advertised_scopes_form_one_valid_workspace_request(api, path):
    app,client,_=api
    metadata=metadata_response(client,path)
    assert metadata['scopes_supported']==[WORKSPACE_SCOPE]
    before=app.state.store.one('SELECT count(*) AS n FROM grants')['n']
    response=authorize(client,metadata['scopes_supported'])
    assert response.status_code==303,response.text
    identifier=parse_qs(urlsplit(response.headers['location']).query)['authorize'][0]
    row=app.state.store.one('SELECT * FROM oauth_requests WHERE id=?',(identifier,))
    assert json.loads(row['scopes'])==[WORKSPACE_SCOPE]
    detail=client.get('/api/oauth/requests/'+identifier)
    assert detail.status_code==200,detail.text
    assert detail.json()['selected_space_id'] is None
    assert not app.state.store.all('SELECT * FROM oauth_codes')
    assert app.state.store.one('SELECT count(*) AS n FROM grants')['n']==before


@pytest.mark.parametrize('path',[
    '/.well-known/oauth-protected-resource',
    '/.well-known/oauth-protected-resource/mcp',
])
@pytest.mark.parametrize('mode',['fixed','role','invalid',''])
def test_removed_authorization_mode_discovery_does_not_redirect_or_fall_back(api, path, mode):
    _,client,_=api
    response=client.get(path,params={'authorization':mode},follow_redirects=False)
    assert response.status_code==400,response.text
    assert response.json()['error']['code']=='INVALID_REQUEST'
    assert 'location' not in response.headers


def test_unauthenticated_challenge_advertises_only_canonical_workspace_metadata(api):
    _,client,_=api
    response=client.post('/mcp',json={})
    assert response.status_code==401
    challenge=response.headers['WWW-Authenticate']
    metadata_url=re.search(r'resource_metadata="([^"]+)"',challenge).group(1)
    scopes=re.search(r'scope="([^"]+)"',challenge).group(1).split()
    assert scopes==[WORKSPACE_SCOPE]
    assert not parse_qs(urlsplit(metadata_url).query)
    metadata=metadata_response(client,metadata_url)
    assert metadata['scopes_supported']==[WORKSPACE_SCOPE]
    assert metadata['resource']=='http://testserver/mcp'
    assert authorize(client,metadata['scopes_supported']).status_code==303


@pytest.mark.parametrize('selector,value',[
    ('authorization','fixed'),('authorization','role'),('role','arbitrary'),
    ('space','another-space'),('profile','another-profile'),
])
@pytest.mark.parametrize('authenticated',[False,True])
def test_mcp_entry_has_no_account_or_authorization_selector(api, selector, value, authenticated):
    app,client,token=api
    headers={'Accept':'application/json, text/event-stream'}
    if authenticated: headers['Authorization']='Bearer '+token
    response=client.post('/mcp',params={selector:value},headers=headers,
        json={'jsonrpc':'2.0','id':1,'method':'ping'})
    assert response.status_code==400,response.text
    assert 'result' not in response.json()
    assert not app.state.store.all('SELECT id FROM operations')


def test_read_only_connection_cannot_flatten_workspace_scope_into_execute(api):
    app,client,token=api
    response=rpc(client,token,{'jsonrpc':'2.0','id':1,'method':'tools/call',
        'params':{'name':'exec','arguments':{'project':'project','command':'must-not-run',
            'idempotency_key':'workspace-discovery-no-execution','yield_seconds':0}}})
    assert response.status_code==200,response.text
    result=response.json()['result']
    assert result['isError']
    assert result['structuredContent']['error']['code']=='WORKSPACE_POLICY_DENIED'
    assert not app.state.store.all('SELECT id FROM operations')


def test_step_up_challenge_cannot_reintroduce_role_or_action_oauth_scopes(api, monkeypatch):
    app,client,token=api
    async def insufficient(*args,**kwargs):
        raise DevError('INSUFFICIENT_SCOPE','Additional consent required',403)
    monkeypatch.setattr(app.state.runtime,'invoke',insufficient)
    response=rpc(client,token,{'jsonrpc':'2.0','id':1,'method':'tools/call',
        'params':{'name':'get_access_context','arguments':{}}})
    result=response.json()['result']
    assert result['isError']
    challenge=result['_meta']['mcp/www_authenticate'][0]
    metadata_url=re.search(r'resource_metadata="([^"]+)"',challenge).group(1)
    assert not parse_qs(urlsplit(metadata_url).query)
    assert re.search(r'scope="([^"]+)"',challenge).group(1)==WORKSPACE_SCOPE
    assert metadata_response(client,metadata_url)['scopes_supported']==[WORKSPACE_SCOPE]
    assert not app.state.store.all('SELECT id FROM operations')


@pytest.mark.parametrize('scopes',[
    ['read'],['read','write','execute','computer'],['codepier.role_access'],
    [WORKSPACE_SCOPE,'read'],[WORKSPACE_SCOPE,'codepier.role_access'],
    ['write'],['read','unknown'],[],[WORKSPACE_SCOPE,WORKSPACE_SCOPE],
])
def test_invalid_or_retired_scopes_create_no_authority(api, scopes):
    app,client,_=api
    before={table:app.state.store.one(f'SELECT count(*) AS n FROM {table}')['n']
        for table in ('oauth_requests','oauth_codes','grants','tokens')}
    response=authorize(client,scopes)
    assert response.status_code==400
    assert response.json()['error']['code']=='INVALID_SCOPE'
    assert {table:app.state.store.one(f'SELECT count(*) AS n FROM {table}')['n'] for table in before}==before


def test_invalid_scope_response_is_readable_utf8_without_a_legacy_upgrade_instruction(api):
    _,client,_=api
    response=authorize(client,['read','codepier.role_access'])
    assert response.headers['content-type'].split(';',1)[0]=='application/json'
    assert json.loads(response.content.decode('utf-8'))['error']['message']==(
        'Only codepier.workspace is supported; choose resource permissions at workspace/Profile consent')
    assert '�' not in response.text
