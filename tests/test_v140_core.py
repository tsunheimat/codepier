import asyncio
import base64
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

import pytest
from agent.searches import Searches
from agent.symbols import analyze
from shared.build_info import BuildIdentity,source_identity
from shared.contracts import TOOLS
from shared.util import DevError, VERSION
from tests.test_audit_agent import local_agent
from tests.operation_fixture import env,operation,call,restrict,other_connection


def args(name,**values):
    return TOOLS[name].model.model_validate({'project':'fixture',**values}).model_dump()


def project(root):
    return {'id':'p','alias':'fixture','root':str(root),'mode':'write','allow_tasks':True}


def test_build_identity_separates_loaded_code_from_disk(tmp_path,monkeypatch):
    import shared.build_info as module
    (tmp_path/'shared').mkdir();(tmp_path/'agent').mkdir()
    version=tmp_path/'shared/util.py';version.write_text(f'VERSION = "{VERSION}"\n')
    code=tmp_path/'agent/main.py';code.write_text('value = 1\n')
    monkeypatch.setattr(module,'source_identity',lambda component:source_identity(component,tmp_path))
    build=BuildIdentity('agent');first=build.describe()
    assert not first['restart_required']
    code.write_text('value = 2\n')
    changed=build.describe()
    assert changed['restart_required'] and changed['runtime']==first['runtime']
    assert changed['disk']['source_sha256']!=first['disk']['source_sha256']


@pytest.mark.parametrize('path,source,names',[
    ('x.py','class C:\n async def run(self):\n  def inner(): return work()\n  return inner()\n',['C','C.run','C.run.inner']),
    ('x.js','export function go(){return true} class C { run(){return go()} }',['go','C','C.run']),
    ('x.ts','interface Person { name: string }; const go = (x: number) => x; class C { run(){return go(1)} }',['Person','go','C','C.run']),
    ('x.tsx','export const App = () => <div>Hello</div>;',['App'])])
def test_symbols_use_real_parsers(path,source,names):
    result=analyze(path,source.encode())
    assert [s['qualified_name'] for s in result['symbols']]==names
    assert all(s['end_line']>=s['line'] for s in result['symbols'])
    assert 'no cross-file type resolution' in result['precision']


@pytest.mark.parametrize('path,source',[('x.py','def broken('),('x.ts','function {'),('x.txt','hello')])
def test_symbols_do_not_fabricate_unparsed_results(path,source):
    with pytest.raises(DevError):analyze(path,source.encode())


def test_search_pages_survive_restart_without_rescanning_and_mark_stale(local_agent):
    agent,root=local_agent
    for i in range(5):(root/f'{i}.py').write_text('def needle():\n return 1\n')
    identifier=uuid.uuid4().hex;p=project(root)
    agent.searches.start(identifier,p,args('searches_start',query='needle',mode='symbols'))
    page=agent.searches.get(p,args('searches_get',search_id=identifier,limit=2))
    assert len(page['results'])==2 and page['has_more'] and not any(x['stale'] for x in page['results'])
    captured=page['results'][0];(root/captured['path']).write_text('changed')
    restored=Searches(agent.engine)
    again=restored.get(p,args('searches_get',search_id=identifier,limit=2))
    assert again['results'][0]['stale'] and again['results'][0]['sha256']==captured['sha256']
    next_page=restored.get(p,args('searches_get',search_id=identifier,cursor=page['cursor'],limit=3))
    assert len(next_page['results'])==3 and not next_page['has_more']
    assert not set(x['seq'] for x in page['results'])&set(x['seq'] for x in next_page['results'])


def test_search_cancel_budget_and_scoped_root(local_agent,tmp_path):
    agent,root=local_agent;(root/'hit.txt').write_text('needle\n'*20);p=project(root)
    identifier=uuid.uuid4().hex
    agent.searches.start(identifier,p,args('searches_start',query='needle',max_results=3))
    result=agent.searches.get(p,args('searches_get',search_id=identifier))
    assert result['result_count']==3 and result['truncated']
    identifier=uuid.uuid4().hex
    agent.searches.start(identifier,p,args('searches_start',query='needle'))
    assert agent.searches.cancel(p,{'search_id':identifier})['state']=='cancelled'
    assert agent.searches.get(p,args('searches_get',search_id=identifier))['scanned_files']==0
    other=dict(p,id='other')
    with pytest.raises(DevError):agent.searches.get(other,args('searches_get',search_id=identifier))


def test_diagnostics_filter_devices_and_blocking_operation_ids(env):
    runtime,owner=env
    visible=operation(env,finish=False)
    hidden=operation(other_connection(env),finish=False)
    runtime.diagnostics.ingest(visible,[{'seq':1,'stage':'waiting_project','elapsed_ms':100,'detail':{'blocked_by':[hidden]}}])
    trace=call(env,'operations_trace',operation_id=visible)
    assert trace['events'][0]['blocked_by']==[]
    unknown=call(env,'diagnostics_get')
    assert unknown['client_catalog']['matches'] is None and len(unknown['devices'])==1
    match=call(env,'diagnostics_get',client_catalog_sha256=unknown['hub']['catalog_sha256'])
    assert match['client_catalog']['matches'] is True
    no_access=restrict(env,projects=[])
    assert call(no_access,'diagnostics_get')['devices']==[]
    restrict(env,projects=['p','p2'],actions=['read','write','execute'])
    runtime.complete({'id':visible},{'ok':True,'data':{'exit_code':0},'trace':[{'seq':2,'stage':'executing','elapsed_ms':101,'detail':{'blocked_by':[hidden]}}]})
    assert hidden not in json.dumps(call(env,'operations_get',operation_id=visible))


def test_trace_duplicate_events_and_untrusted_stage_input(env):
    runtime,owner=env;identifier=operation(env,finish=False)
    event={'seq':1,'stage':'executing','elapsed_ms':10,'detail':{}}
    runtime.diagnostics.ingest(identifier,[event,event,{'stage':[], 'seq':2},{'stage':'executing','seq':True,'elapsed_ms':2}])
    trace=call(env,'operations_trace',operation_id=identifier)
    assert len(trace['events'])==1


def test_search_manifest_has_explicit_quota_and_expiration(local_agent,monkeypatch):
    import agent.searches as module
    agent,root=local_agent
    for i in range(20):(root/f'file{i}.txt').write_text('needle')
    monkeypatch.setattr(module,'MAX_STORAGE',500)
    identifier=uuid.uuid4().hex;p=project(root)
    started=agent.searches.start(identifier,p,args('searches_start',query='needle'))
    assert started['truncated'] and started['file_count']<20
    with agent.journal.lock,agent.journal.db:
        agent.journal.db.execute('UPDATE search_sessions SET expires=1 WHERE id=?',(identifier,))
    with pytest.raises(DevError) as exc:agent.searches.get(p,args('searches_get',search_id=identifier))
    assert exc.value.code=='SEARCH_EXPIRED'


def test_symbol_metadata_budget_is_controlled(monkeypatch):
    import agent.symbols as module
    monkeypatch.setattr(module,'MAX_METADATA_BYTES',100)
    with pytest.raises(DevError) as exc:analyze('x.py',b'def function_with_name():\n return other_name\n')
    assert exc.value.code=='CODE_ANALYSIS_LIMIT'


def test_search_rejects_cursor_that_skips_unsaved_results(local_agent):
    agent,root=local_agent;(root/'file.py').write_text('needle');identifier=uuid.uuid4().hex;p=project(root)
    agent.searches.start(identifier,p,args('searches_start',query='needle'))
    with pytest.raises(DevError) as exc:agent.searches.get(p,args('searches_get',search_id=identifier,cursor=999))
    assert exc.value.code=='INVALID_SEARCH_CURSOR'


def test_new_tool_reports_agent_upgrade_before_dispatch(env,monkeypatch):
    runtime,_=env
    runtime.store.execute("UPDATE devices SET info=? WHERE id='d'",(json.dumps({'capabilities':['fs_read']}),))
    monkeypatch.setattr(runtime,'online',lambda _:True)
    with pytest.raises(DevError) as exc:call(env,'code_symbols',project='P',path='x.py')
    assert exc.value.code=='AGENT_UPGRADE_REQUIRED'
    assert runtime.store.one('SELECT COUNT(*) n FROM operations')['n']==0


def test_fixture_health_uses_direct_client_and_validates_response(monkeypatch):
    from types import SimpleNamespace
    import httpx
    import tests.support as support
    real_client=httpx.Client;observed=[];calls=[]
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200,json={'status':'ok'}) if len(calls)>1 else httpx.Response(200,text='<html>not the hub</html>')
    def factory(**kwargs):
        observed.append(kwargs)
        return real_client(**kwargs,transport=httpx.MockTransport(handler))
    monkeypatch.setattr(support.httpx,'Client',factory)
    support.wait_for_hub(SimpleNamespace(poll=lambda:None),'http://127.0.0.1:12345')
    assert observed[0]['trust_env'] is False and len(calls)==2


def test_fixture_health_reports_child_exit_without_waiting(monkeypatch):
    from types import SimpleNamespace
    from tests.support import wait_for_hub
    with pytest.raises(AssertionError,match='exited with code 7'):
        wait_for_hub(SimpleNamespace(poll=lambda:7),'http://127.0.0.1:12345')
