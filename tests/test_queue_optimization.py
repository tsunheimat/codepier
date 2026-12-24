"""Metadata stays responsive under load without changing file ordering or receipts."""
import asyncio
import json
import time
from dataclasses import replace

import pytest
from tests.test_reliability import Peer, runtime
from tests.test_audit_agent import local_agent


@pytest.mark.asyncio
async def test_tasks_list_bypasses_project_and_worker_locks(local_agent):
    agent, root = local_agent
    agent.semaphore = asyncio.Semaphore(0)
    agent.config['tasks'] = {'check': {'command': ['python3'], 'projects': ['fixture'], 'env': {'PRIVATE': 'hidden'}}}
    async with agent.project_slot(root, write=True, operation_id='long-test'):
        await asyncio.wait_for(agent.handle({
            'id': 'metadata', 'tool': 'tasks_list', 'tool_contract_version': 1,
            'project': {'root': str(root), 'alias': 'fixture', 'allow_tasks': True},
            'args': {'project': 'fixture'},
        }), 1)
        result = agent.journal.status('metadata')['result']
        assert result['ok'] and result['data']['enabled']
        assert result['data']['tasks'][0]['environment_keys'] == ['PRIVATE']
        assert 'hidden' not in str(result)
        assert agent._active_slots
    assert not agent._active_slots


@pytest.mark.asyncio
async def test_tasks_list_fast_path_preserves_root_authorization(local_agent):
    agent, root = local_agent
    await agent.handle({'id': 'denied', "tool_contract_version": 1, 'tool': 'tasks_list',
        'project': {'root': str(root.parent), 'alias': 'fixture', 'allow_tasks': True},
        'args': {'project': 'fixture'}})
    assert agent.journal.status('denied')['result']['ok'] is False


@pytest.mark.asyncio
async def test_unkeyed_metadata_queries_share_one_receipt_under_concurrent_load(runtime):
    r, p = runtime
    receipts = await asyncio.gather(*(r.invoke('tasks_list', {'project': 'Imago' if i % 2 else 'imago'}, p)
                                      for i in range(80)))
    assert len({x['operation_id'] for x in receipts}) == 1
    assert r.store.one('SELECT count(*) n FROM operations')['n'] == 1
    original = receipts[0]['operation_id']
    # Even at admission capacity an existing receipt remains recoverable.
    for i in range(63):
        await r.invoke('fs_read', {'project': 'Imago', 'path': f'{i}.py'}, p)
    assert (await r.invoke('tasks_list', {'project': 'Imago'}, p))['operation_id'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['completed', 'expired', 'cancelled', 'actor', 'grant', 'root', 'explicit'])
async def test_metadata_coalescing_respects_receipt_boundaries(runtime, change):
    r, p = runtime
    args = {'project': 'Imago'}
    first = await r.invoke('tasks_list', args, p)
    identifier = first['operation_id']
    if change == 'completed':
        r.complete(r.store.one('SELECT * FROM operations WHERE id=?', (identifier,)), {'ok': True, 'data': {'tasks': []}})
    elif change == 'expired':
        r.store.execute('UPDATE operations SET deadline=? WHERE id=?', (time.time()-1, identifier))
    elif change == 'cancelled':
        r.store.execute('UPDATE operations SET cancel_requested=1 WHERE id=?', (identifier,))
    elif change == 'actor':
        p = replace(p, actor='different-owner')
    elif change == 'grant':
        from tests.current_model import CurrentModel
        model=CurrentModel(r.store)
        profile=model.profile(space=p.space_id,creator=p.user_id,policy={
            'project_rules':[{'projects':['proj'],'actions':['read']}]})
        _,p=model.connection(user=p.user_id,space=p.space_id,profile=profile)
    elif change == 'root':
        r.store.execute("UPDATE storage_mappings SET path='/tmp/other',version=version+1 WHERE id='map_test-folder'")
    elif change == 'explicit':
        args['idempotency_key'] = 'intentional-new-query'
    second = await r.invoke('tasks_list', args, p)
    assert second['operation_id'] != identifier
    if change == 'explicit':
        assert (await r.invoke('tasks_list', args, p))['operation_id'] == second['operation_id']
        assert (await r.invoke('tasks_list', {'project': 'Imago'}, p))['operation_id'] == identifier


@pytest.mark.asyncio
async def test_file_reads_keep_distinct_receipts(runtime):
    r, p = runtime
    args = {'project': 'Imago', 'path': 'source.py'}
    first = await r.invoke('fs_read', args, p)
    second = await r.invoke('fs_read', args, p)
    assert first['operation_id'] != second['operation_id']


async def review_hold(service, principal):
    original = await service.invoke('read', {'project': 'Imago', 'path': 'foo'}, principal)
    identifier = original['operation_id']
    service.complete({'id': identifier}, {'ok': False, 'error': {'code': 'INTERRUPTED', 'message': 'fixture'}})
    return identifier


@pytest.mark.asyncio
async def test_previous_exec_wait_default_recovers_only_the_original_command(runtime):
    from shared.util import DevError
    service, principal = runtime
    await review_hold(service, principal)
    args = {'project': 'Imago', 'command': 'echo hello', 'idempotency_key': 'previous-default'}
    before = await service.invoke('exec', {**args, 'yield_seconds': 4}, principal)
    retry = await service.invoke('exec', args, principal)
    assert retry['operation_id'] == before['operation_id']
    with pytest.raises(DevError) as caught:
        await service.invoke('exec', {**args, 'command': 'echo different'}, principal)
    assert caught.value.code == 'IDEMPOTENCY_CONFLICT'


@pytest.mark.asyncio
@pytest.mark.parametrize('tool,arguments', [
    ('read', {'path': 'hello.txt'}),
    ('exec', {'command': 'echo hello', 'yield_seconds': 10}),
])
async def test_source_hold_reports_immediately_and_expires_unsent(runtime, tool, arguments):
    service, principal = runtime
    original = await review_hold(service, principal)
    service.connections['dev'] = peer = Peer()
    service.wait_seconds = 8
    service.queue_seconds = 5
    args = {'project': 'Imago', 'idempotency_key': 'held-operation', **arguments}
    receipt = await asyncio.wait_for(service.invoke(tool, args, principal), 2)
    identifier = receipt['operation_id']
    assert receipt['pending'] and receipt['wait_reason'] == 'source_needs_review'
    assert 'needs_review' in receipt['transport_error'] and original not in json.dumps(receipt)
    assert receipt['next_call']['arguments']['operation_id'] == identifier
    replay = await asyncio.wait_for(service.invoke(tool, args, principal), 2)
    assert replay['operation_id'] == identifier and replay['deadline'] == receipt['deadline']
    row = service.operation(identifier, principal)
    assert row['next_attempt'] == row['deadline'] and row['wait_reason'] == receipt['wait_reason']
    service.store.execute('UPDATE operations SET deadline=? WHERE id=?', (time.time()-1, identifier))
    await service.deliver(identifier)
    expired = service.operation(identifier, principal)
    assert expired['state'] == 'failed' and expired['result']['error']['code'] == 'QUEUE_EXPIRED'
    assert not expired['pending'] and expired['attempts'] == 0 and not peer.packets
    assert 'wait_reason' not in expired and not service.operation(original, principal)['source_lock_released']


@pytest.mark.asyncio
async def test_release_only_wakes_affected_source_and_preserves_other_retries(runtime):
    from tests.current_model import CurrentModel
    service, principal = runtime
    model = CurrentModel(service.store)
    service.store.execute("UPDATE projects SET subpath='first' WHERE id='proj'")
    model.project('second', space='test-workspace', folder='test-folder', owner='owner',
                  alias='Nexus', subpath='second')
    first = await review_hold(service, principal)
    other = await service.invoke('read', {'project': 'Nexus', 'path': 'other'}, principal)
    service.complete({'id': other['operation_id']}, {'ok': False, 'error': {'code': 'INTERRUPTED'}})
    async def read(project):
        return (await service.invoke('read', {'project': project, 'path': 'a'}, principal))['operation_id']
    waiting, sibling, offline = await read('Imago'), await read('Nexus'), await read('Imago')
    service.store.execute("UPDATE operations SET transport_error=NULL WHERE id=?", (offline,))
    before = {i: service.operation(i, principal)['next_attempt'] for i in (waiting, sibling, offline)}
    assert all(t > 0 for t in before.values())
    service.routing.release_source(first)
    assert service.operation(waiting, principal)['next_attempt'] == 0
    assert service.operation(waiting, principal)['transport_error'] is None
    for i in (sibling, offline):
        assert service.operation(i, principal)['next_attempt'] == before[i]
    service.connections['dev'] = peer = Peer()
    await service.deliver(waiting)
    assert [(p['type'], p['id']) for p in peer.packets] == [('call', waiting)]
    assert 'wait_reason' not in service.operation(waiting, principal)
