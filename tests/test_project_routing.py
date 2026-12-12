"""Real shared-folder files, independent execution and original RCH recovery.

Only workspace resource bindings exist; SourceRoot/Role/action-route objects and
adoption/fallback behavior have no positive compatibility tests.
"""
from __future__ import annotations

from contextlib import closing
import json
import sys
import uuid

from hub.store import Store
from shared.util import atomic_json
from tests.routing_support import routing_stack  # noqa: F401
from tests.test_workspace_http import web  # noqa: F401


def source_settings(r, **changes):
    return {'pool_id':r.pool['id'],'name':r.folder['name'],'source_kind':'storage',
        'mapping_ids':[m['id'] for m in r.mappings.values()], 'subpath':'.','mode':'write','allow_tasks':True,
        'files':{'mode':'inherit'},'shell':{'mode':'inherit'},
        'expected_version':r.folder['version'],'idempotency_key':uuid.uuid4().hex,**changes}


def test_shared_project_files_git_rch_and_safe_disable(routing_stack):
    r=routing_stack
    p=next(p for p in r.get('/api/projects')['projects'] if p['id']==r.project['id'])
    assert p['source_id']==r.folder['id'] and p['root']=='/storage/shared-test/Imago'
    with closing(Store(r.s.hubdir)) as store:
        logical=store.one('SELECT * FROM projects WHERE id=?',(p['id'],))
        assert not {'device_id','root','routing_managed','source_root_id'} & logical.keys()
    options=r.s.call('get_execution_options',{'project':p['id'],'action':'git'})
    assert options['default_device_id']==r.s.device
    written=r.call('write',{'path':'new.txt','content':'uncommitted-shared-bytes',
        'expected_sha256':'new','idempotency_key':uuid.uuid4().hex})
    if written.get('id'):assert written['device_id']==r.builtin
    assert written.get('sha256') or written.get('state')=='succeeded',written
    git=r.exec(['git','status','--porcelain'],action='git')
    assert git['device_id']==r.s.device and git['state']=='succeeded',git
    assert 'new.txt' in git['result']['data']['output']
    key=uuid.uuid4().hex
    argv=[sys.executable,'-c','from pathlib import Path; assert Path("new.txt").read_text()=="uncommitted-shared-bytes"; print("RCH fixture verified")']
    outcome=r.exec(argv,key=key)
    assert outcome['state']=='succeeded' and outcome['device_id']==r.s.device,outcome
    assert outcome['result']['data']['provider']=='rch'
    assert outcome['result']['data']['rch']['terminal_acknowledged'] is True
    assert r.exec(argv,key=key)['id']==outcome['id']
    assert r.fake.with_suffix('.count').read_text().splitlines()==['exec']
    for values,project in zip(r.project_requests,r.projects):
        assert r.post(r.space_path+'/projects',values)['id']==project['id']
    # Disabling a workspace source does not delete its Project, global pool or
    # physical bytes. There is no detached legacy device/root fallback.
    r.put(r.space_path+'/sources/'+r.folder['id'],source_settings(r,enabled=False))
    after=next(p for p in r.get('/api/projects')['projects'] if p['id']==r.project['id'])
    assert after['source_id']==r.folder['id']
    assert after['source_bound'] is False and not after.get('device_id')
    assert after['source_error']=='PROJECT_SOURCE_UNAVAILABLE'
    assert (r.s.imago/'new.txt').read_text()=='uncommitted-shared-bytes'
    assert any(p['id']==r.pool['id'] for p in r.get('/api/storage-pools')['pools'])
    denied=r.s.call('read',{'project':p['id'],'path':'new.txt'},raw=True)
    assert denied.status_code==409 and denied.json()['error']['code']=='PROJECT_SOURCE_UNAVAILABLE'


def test_space_recipes_hooks_and_unknown_rch_recovery(routing_stack):
    r=routing_stack
    r.put(r.space_path+'/execution',{'expected_version':r.execution['version'],
        'idempotency_key':uuid.uuid4().hex,'settings':{
            'hooks':[{'name':'remote-tests','actions':['test'],'handler':'require_rch'}],
            'tests':[{'name':'unit','argv':[sys.executable,'-c','print("configured space test")']}]
        }})
    result=r.exec(task='unit')
    assert result['state']=='succeeded',result
    assert 'configured space test' in result['result']['data']['output']
    uncertain=r.exec([sys.executable,'-c','import time; time.sleep(20)'],timeout_seconds=1)
    assert uncertain['state']=='needs_review',uncertain
    observed=r.call('process',{'operation':'rch_job','idempotency_key':uuid.uuid4().hex,
        'options':{'original_operation_id':uncertain['id'],'action':'observe','timeout_seconds':3}})
    assert observed['id'] != uncertain['id']
    assert observed['result']['data']['original_operation_id'] == uncertain['id']
    assert not observed['result']['data']['rch']['terminal_acknowledged']
    assert not r.get('/api/operations/'+uncertain['id'])['source_lock_released']
    control=r.call('process',{'operation':'rch_job','idempotency_key':uuid.uuid4().hex,
        'options':{'original_operation_id':uncertain['id'],'action':'recover','timeout_seconds':3}})
    assert control['state']=='succeeded',control
    assert control['result']['data']['command_replayed'] is False
    assert control['result']['data']['rch']['terminal_acknowledged']
    assert r.fake.with_suffix('.count').read_text().splitlines()==['exec','exec']
    assert r.get('/api/operations/'+uncertain['id'])['source_lock_released']==1
    r.put('/api/projects/'+r.project['id']+'/execution',{'expected_version':0,
        'idempotency_key':uuid.uuid4().hex,'settings':{'hooks':[
            {'name':'stop','actions':['test'],'handler':'deny','reason':'fixture policy'}]}})
    denied=r.s.call('exec',{'project':r.project['id'],'action':'test','argv':['echo','no'],
        'idempotency_key':uuid.uuid4().hex},raw=True)
    assert denied.status_code==403 and denied.json()['error']['code']=='EXECUTION_HOOK_DENIED'


def test_subfolder_traversal_symlink_and_disabled_project_shell(routing_stack):
    r=routing_stack
    r.s.nexus.joinpath('secret.txt').write_text('sibling')
    path=r.space_path+'/projects'
    invalid={'alias':'escape','source_id':r.folder['id'],'subpath':'../outside','idempotency_key':uuid.uuid4().hex}
    assert r.client.post(path,json=invalid).status_code==422
    r.s.root.joinpath('link').symlink_to(r.s.nexus,target_is_directory=True)
    invalid.update(alias='link',subpath='link',idempotency_key=uuid.uuid4().hex)
    response=r.client.post(path,json=invalid)
    if response.status_code==409 and response.json()['error']['code']=='VALIDATION_PENDING':
        op=r.s.poll(response.json()['error']['operation_id'],timeout=30)
        assert op['state']=='failed',op
        response=r.client.post(path,json=invalid)
    assert response.status_code==409,response.text
    assert not any(p['alias'] in {'escape','link'} for p in r.get('/api/projects')['projects'])
    r.put('/api/projects/'+r.project['id']+'/shell',{'expected_version':0,
        'idempotency_key':uuid.uuid4().hex,'settings':{'mode':'disabled'}})
    denied=r.s.call('exec',{'project':r.project['id'],'action':'git','argv':['git','status'],
        'idempotency_key':uuid.uuid4().hex},raw=True)
    assert denied.status_code==403 and denied.json()['error']['code']=='SHELL_DISABLED'


def test_fixed_connection_source_snapshot_never_follows_a_rebound_folder(routing_stack):
    r=routing_stack
    profile=r.s.create_profile({'project_rules':[{'projects':[r.project['id']],
        'actions':['read','write','execute']}]})
    connection=r.s.create_connection(profile)
    result=r.s.mcp('get_execution_options',{'project':r.project['id']},token_value=connection['token'])
    assert not result.get('isError'),result
    assert result['structuredContent']['default_device_id']==r.s.device
    # Deliberately rebind the same Project into another existing subdirectory
    # using reviewed source validation. A fixed Connection cannot follow it.
    r.put('/api/projects/'+r.project['id'],{'alias':r.project['alias'],'source_id':r.folder['id'],
        'subpath':'Nexus','expected_version':r.project['version'],'idempotency_key':uuid.uuid4().hex})
    denied=r.s.mcp('exec',{'project':r.project['id'],'action':'test','argv':['echo','denied'],
        'idempotency_key':uuid.uuid4().hex},token_value=connection['token'])
    assert denied.get('isError') and 'CONNECTION_TARGET_CHANGED' in json.dumps(denied),denied
    assert not r.fake.with_suffix('.count').exists()


def test_missing_local_rch_has_no_fallback(routing_stack):
    r=routing_stack
    r.s.stop_agent();r.s.config['rch']['enabled']=False
    atomic_json(r.s.config_path,r.s.config);r.s.start_agent()
    result=r.exec([sys.executable,'-c','from pathlib import Path; Path("should-not-exist").write_text("bad")'])
    assert result['state']=='failed',result
    assert result['result']['error']['code']=='RCH_LOCAL_DISABLED'
    assert not r.s.imago.joinpath('should-not-exist').exists()


def test_hub_rechecks_legacy_rch_success_against_the_original_plan(web):
    _, app = web
    store = app.state.store
    for fields, expected in [
        ({'provider': 'rch', 'rch': {'identity': {'remote_build_id': 42},
          'terminal_acknowledged': True, 'exit_code': 23}}, 'failed'),
        ({}, 'needs_review'),
    ]:
        identifier = uuid.uuid4().hex
        store.execute("""INSERT INTO operations
            (id,actor,tool,args_summary,fingerprint,state,created,updated,space_id,owner_user_id,authorization_context)
            VALUES (?, 'panel:alice','routed_exec','{}','hash','running',0,0,'alice','alice',?)""",
            (identifier, json.dumps({'_execution_plan': {'provider': 'rch'}})))
        app.state.runtime.complete({'id': identifier}, {'ok': True, 'data': {
            'exit_code': 0, 'command_ok': True, 'rch_outcome': 'passed', **fields}})
        row = store.one('SELECT state,result FROM operations WHERE id=?', (identifier,))
        data = json.loads(row['result'])['data']
        assert row['state'] == expected and data['command_ok'] is False
        assert data['rch_outcome'] == ('failed' if fields else 'uncertain')


def test_empty_workspace_validates_future_test_policy_on_preview_and_save(web):
    client, app = web
    space = client.post('/api/spaces', json={'label': 'Empty', 'idempotency_key': uuid.uuid4().hex}).json()
    url = '/api/spaces/' + space['id'] + '/execution'
    before = client.get(url + '?details=true').json()
    assert before['version'] == 0 and before['routes'] == []
    first = {'name': 'first', 'actions': ['test'], 'handler': 'require_rch', 'rch': {'worker': 'one'}}
    second = {**first, 'name': 'second', 'rch': {'worker': 'two'}}
    deny = {'name': 'maintenance', 'actions': ['test'], 'handler': 'deny'}
    for hooks in ([first, second], [deny, first, second]):
        body = {'expected_version': 0, 'settings': {'hooks': hooks}}
        for response in (client.post(url + '/preview', json=body),
                         client.put(url, json={**body, 'idempotency_key': uuid.uuid4().hex})):
            assert response.status_code == 409 and response.json()['error']['code'] == 'EXECUTION_HOOK_CONFLICT'
        assert client.get(url + '?details=true').json() == before
    # A previously saved conflict must remain accessible for repair.
    app.state.store.execute('INSERT INTO space_execution_settings(space_id,settings) VALUES(?,?)',
        (space['id'], json.dumps({'hooks': [first, second], 'tests': []})))
    current = client.get(url + '?details=true').json()
    assert current['settings']['hooks'] == [first, second]
    for hooks in ([first, {**first, 'name': 'same'}], [deny]):
        body = {'expected_version': current['version'], 'settings': {'hooks': hooks}}
        assert client.post(url + '/preview', json=body).json() == {'routes': []}
        saved = client.put(url, json={**body, 'idempotency_key': uuid.uuid4().hex})
        assert saved.status_code == 200, saved.text
        current = saved.json()


def test_workspace_preview_conflict_inheritance_and_new_projects(routing_stack):
    r = routing_stack
    url = r.space_path+'/execution'
    first, second = r.projects
    local = '/api/projects/'+first['id']+'/execution'
    def discover(p):
        return r.call('project_query', {'operation': 'tests', 'project': p['id']})
    def save(path, version, settings):
        return r.put(path, {'expected_version': version, 'settings': settings, 'idempotency_key': uuid.uuid4().hex})
    blank = save(url, r.execution['version'], {})
    assert {discover(p)['provider'] for p in r.projects} == {'device'}
    other = r.post('/api/spaces', {'label': 'Independent', 'idempotency_key': uuid.uuid4().hex})
    separate = '/api/spaces/'+other['id']+'/execution'
    before = r.get(separate)
    hook = {'name': 'remote-tests', 'actions': ['test'], 'handler': 'require_rch'}
    recipe = {'name': 'unit', 'argv': [sys.executable, '-c', 'print("workspace")']}
    changes = {'hooks': [hook], 'tests': [recipe]}
    preview = r.post(url+'/preview', {'expected_version': blank['version'], 'settings': changes})
    assert all(p['provider'] == 'rch' and p['device_id'] == r.s.device for p in preview['routes'])
    assert r.get(url)['version'] == blank['version']
    save(url, blank['version'], changes)
    third = r.post(r.space_path+'/projects', {'alias': 'Later', 'source_id': r.folder['id'],
        'subpath': 'Lumen', 'idempotency_key': uuid.uuid4().hex})
    assert {discover(p)['provider'] for p in [first, second, third]} == {'rch'}
    assert r.get(separate) == before
    conflict = {'hooks': [{**hook, 'rch': {'worker': 'conflicting'}}]}
    assert r.post(local+'/preview', {'expected_version': 0, 'settings': conflict})['routes'][0]['provider'] == 'conflict'
    rejected = r.client.put(local, json={'settings': conflict, 'expected_version': 0, 'idempotency_key': uuid.uuid4().hex})
    assert rejected.status_code == 409 and rejected.json()['error']['code'] == 'EXECUTION_HOOK_CONFLICT'
    assert not r.fake.with_suffix('.count').exists()
    project = save(local, 0, {'hooks': [hook], 'tests': [{**recipe, 'argv': [sys.executable, '-c',
        'import os;print(os.path.basename(os.getcwd()));raise SystemExit(19)'], 'cwd': 'src', 'timeout_seconds': 20}]})
    assert discover(first)['tests'][0]['cwd'] == 'src' and discover(second)['tests'][0]['cwd'] == '.'
    args = {'project': first['id'], 'task': 'unit', 'yield_seconds': 0, 'idempotency_key': uuid.uuid4().hex}
    discovery = discover(first)
    for key in ('invocation', 'direct'):
        assert discovery[key]['action'] == 'test' and 'type' not in discovery[key]
    rejected = r.s.call('exec', {**args, 'type': 'test'}, raw=True)
    assert rejected.json()['error']['code'] == 'INVALID_ARGUMENTS'
    assert not r.fake.with_suffix('.count').exists()
    pending = r.s.call('exec', {**args, 'action': 'test'})
    result = r.s.poll(pending['operation_id'], timeout=45)
    assert result['state'] == 'failed' and result['result']['data']['exit_code'] == 19
    assert 'src' in result['output'] and result['result']['data']['rch']['terminal_acknowledged']
    assert r.s.call('exec', {**args, 'action': 'test'})['operation_id'] == result['id']
    assert r.fake.with_suffix('.count').read_text().splitlines() == ['exec']
    save(local, project['version'], {})
    assert discover(first)['provider'] == 'rch' and discover(first)['tests'][0]['cwd'] == '.'


def test_shared_mode_compatibility_probes_and_argument_boundaries(routing_stack):
    r = routing_stack
    r.s.stop_agent()
    r.s.config['rch']['workspace'] = 'shared'
    atomic_json(r.s.config_path, r.s.config)
    r.s.start_agent()
    assert r.get(r.space_path+'/execution?details=true')['routes'][0]['readiness'] == 'incompatible'
    assert r.exec(['echo', 'never'])['result']['error']['code'] == 'RCH_INCOMPATIBLE'
    assert not r.fake.with_suffix('.count').exists()
    r.fake.write_text(r.fake.read_text().replace("if args[:1] == ['capabilities']:",
        "if args == ['exec', '--help']:\n    print('--workspace shared --job');sys.exit(0)\nif args[:1] == ['capabilities']:").replace(
        "if args[0] == 'exec':", "if args[0] == 'exec':\n    assert args[1:5] == ['--workspace','shared','--job','--']"))
    argv = [sys.executable, '-c', 'import sys;print(repr(sys.argv[1:]))', 'test script', '', '$ARG']
    result = r.exec(argv)
    assert result['state'] == 'succeeded' and repr(argv[3:]) in result['output']
    assert result['result']['data']['rch_workspace'] == 'shared'
    assert r.fake.with_suffix('.count').read_text().splitlines() == ['exec']


def test_preview_and_verification_require_resource_management_and_execution(web):
    client, app = web
    store = app.state.store
    url = '/api/projects/project/execution'
    verify = {'idempotency_key': uuid.uuid4().hex}
    preview = {'expected_version': 0, 'settings': {}}
    assert client.post(url+'/verify', json=verify).json()['error']['code'] == 'RCH_REQUIRED'
    for policy in ({'manage': ['resources']}, {'project_rules': [{'all_projects': True, 'actions': ['read', 'execute']}]}):
        store.execute("UPDATE memberships SET policy=? WHERE space_id='alice' AND user_id='alice'", (json.dumps(policy),))
        assert client.post(url+'/verify', json=verify).status_code == 403
        if policy.get('manage'):
            assert client.post(url+'/preview', json=preview).status_code == 200
        else:
            assert client.get(url+'?details=true').status_code == 403
            assert client.post(url+'/preview', json=preview).status_code == 403
            assert client.put(url, json={**preview, **verify}).status_code == 403
    assert not store.one("SELECT id FROM operations WHERE tool='routed_exec'")
