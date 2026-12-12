"""Crash boundaries: persist source identity before dispatch, retain uncertain RCH jobs."""
from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import routed_execution
from hub.store import Store
from shared.rch_result import rch_test_status
from shared.routing_contracts import RoutedExecution
from shared.util import DevError
from tests.routing_support import routing_stack


def test_route_identity_is_present_in_the_original_operation_insert(routing_stack):
    r = routing_stack
    store = Store(r.s.hubdir)
    try:
        # A subsequent UPDATE cannot satisfy this BEFORE INSERT invariant.
        store.execute("""CREATE TRIGGER fixture_route_is_atomic BEFORE INSERT ON operations
            WHEN NEW.tool='routed_exec' AND NEW.route_context IS NULL BEGIN
            SELECT RAISE(ABORT, 'routed call missing atomic source identity'); END""")
        result = r.exec([sys.executable, '-c', 'print("atomic routing")'])
        assert result['state'] == 'succeeded', result
        context = json.loads(result['route_context'])
        assert context['source_key']=='pool:'+r.pool['id']
        assert len(context['view_hash'])==64 and len(context['plan_hash'])==64
        assert result['project_id']==r.project['id']
        assert context['subpath']=='Imago'
        assert context['device_id'] == r.s.device
    finally:
        store.close()


@pytest.mark.asyncio
async def test_local_output_error_after_rch_launch_is_not_a_safe_retry(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir()
    project = {'id': 'p', 'alias': 'P', 'root': str(root), 'mode': 'write', 'allow_tasks': True,
        '_integration_owner': 'grant:test', '_route_context': {'source_key':'pool:original','source_id':'source-folder','device_id':'launcher'},
        '_execution_plan': {'hook_protocol': 1, 'provider': 'rch', 'rch': {}}}
    agent = SimpleNamespace(
        state_dir=tmp_path, cancelled=set(), stop_event=asyncio.Event(),
        config={'shell': {'enabled': True, 'projects': ['p'], 'env': {},
                         'inherit_env': False, 'max_timeout_seconds': 60}},
        engine=SimpleNamespace(root=lambda *a: (root, {'writable': True, 'allow_tasks': True}),
                               path=lambda *a: root),
        journal=SimpleNamespace(is_cancelled=lambda _: False),
        phase=lambda *a, **k: None,
        run_process=AsyncMock(side_effect=OSError('fixture output journal failure')))
    monkeypatch.setattr(routed_execution, 'local_rch', lambda _: '/deployment/rch')
    monkeypatch.setattr(routed_execution, 'probe_rch', AsyncMock())
    monkeypatch.setattr('shared.execution_policy.enforce_argv', lambda *a: None)
    args = RoutedExecution(project='p', action='test', argv=['python3', '-m', 'pytest'],
        timeout_seconds=30, idempotency_key='original-launch-id').model_dump()
    identifier = 'a' * 32
    with pytest.raises(DevError) as failure:
        await routed_execution.execute(agent, identifier, project, args)
    assert failure.value.code == 'RCH_EXECUTION_UNCERTAIN'
    assert agent.run_process.await_count == 1
    retained = json.loads((tmp_path / 'rch-operations' / identifier / 'codepier.json').read_text())
    assert retained['owner'] == 'grant:test'
    assert retained['route'] == {'source_key':'pool:original','source_id':'source-folder','device_id':'launcher'}
    # Re-entering the same launch is refused even without a wrapper result.
    with pytest.raises(DevError) as repeated:
        await routed_execution.execute(agent, identifier, project, args)
    assert repeated.value.code == 'RCH_ALREADY_SUBMITTED'
    assert agent.run_process.await_count == 1


def test_routed_commands_preserve_source_and_declared_service_claims(tmp_path):
    from agent.resource_queue import Claim, claims_for, canonical_path
    engine = SimpleNamespace(config={})
    claims = claims_for(engine, 'routed_exec', {}, {'cwd': '.', 'resources': [
        {'kind': 'service', 'name': 'shared-test-database', 'mode': 'write'},
        {'kind': 'path', 'name': 'fixtures', 'mode': 'read'}]}, tmp_path)
    assert claims == [Claim('agent', 'path', canonical_path(tmp_path), True, 'process'),
        Claim('agent', 'service', 'shared-test-database', True, 'process'),
        Claim('agent', 'path', canonical_path(tmp_path / 'fixtures'), False, 'process')]


@pytest.mark.asyncio
async def test_routed_execution_waits_for_another_projects_service(tmp_path):
    from agent.resource_queue import ResourceQueue, Claim
    from agent.runner import Agent
    blocked, entered = asyncio.Event(), asyncio.Event()
    def phase(identifier, stage, **detail):
        if stage == 'waiting_resource' and detail.get('blocked_by'):
            blocked.set()
    instance = SimpleNamespace(engine=SimpleNamespace(config={}), resources=ResourceQueue(),
        semaphore=asyncio.Semaphore(1), read_semaphore=asyncio.Semaphore(1), phase=phase)
    args = {'cwd': '.', 'resources': [{'kind': 'service', 'name': 'shared-db', 'mode': 'write'}]}
    async def invoke():
        async with Agent.execution_slot(instance, 'routed', 'routed_exec', {}, args, tmp_path, True, None):
            entered.set()
    async with instance.resources.slot('another-project', [Claim('agent', 'service', 'shared-db', True)], lambda blockers: None):
        task = asyncio.create_task(invoke())
        try:
            await asyncio.wait_for(blocked.wait(), 2)
            assert not entered.is_set()
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
    await asyncio.wait_for(task, 2)
    assert entered.is_set()


def test_cancel_after_policy_rollback_only_controls_original_job(routing_stack):
    import uuid
    r = routing_stack
    uncertain = r.exec([sys.executable, '-c', 'import time; time.sleep(20)'], timeout_seconds=1)
    assert uncertain['state'] == 'needs_review' and not uncertain['source_lock_released']
    r.put(r.space_path+'/execution', {'expected_version': r.execution['version'],
        'settings': {}, 'idempotency_key': uuid.uuid4().hex})
    control = r.call('process', {'operation': 'rch_job', 'idempotency_key': uuid.uuid4().hex,
        'options': {'original_operation_id': uncertain['id'], 'action': 'cancel'}})
    data = control['result']['data'] if 'result' in control else control
    assert data['rch']['terminal_acknowledged'] and data['command_replayed'] is False
    assert r.get('/api/operations/'+uncertain['id'])['source_lock_released'] == 1
    assert r.fake.with_suffix('.count').read_text().splitlines() == ['exec']


@pytest.mark.parametrize('client,remote,ack,state,outcome', [
    (0, 0, True, 'succeeded', 'passed'),
    (0, 23, True, 'failed', 'failed'),
    (1, 0, True, 'failed', 'failed'),
    (0, 0, False, 'needs_review', 'uncertain'),
    (0, None, True, 'needs_review', 'uncertain'),
])
def test_rch_operation_checks_both_exit_codes_and_ack(routing_stack, client, remote, ack, state, outcome):
    r = routing_stack
    r.fake.write_text(r.fake.read_text().replace('terminal_acknowledged=True', f'terminal_acknowledged={ack!r}')
        .replace('exit_code=result.returncode', f'exit_code={remote!r}')
        .replace('sys.exit(result.returncode)', f'sys.exit({client})'))
    # A real test can print RCH diagnostics without changing its own outcome.
    result = r.exec([sys.executable, '-c', 'print("[RCH-I003] in test output")'])
    data = result['result']['data']
    assert result['state'] == state and data['rch_outcome'] == outcome
    assert data['command_ok'] is (state == 'succeeded')
    assert data['remote_execution_uncertain'] is (state == 'needs_review')
    assert data['exit_code'] == client and data['rch']['exit_code'] == remote
    if state == 'failed':
        assert f'客户端退出码 {client}' in result['error'] and f'远程测试退出码 {remote}' in result['error']
    if state == 'needs_review':
        assert not result['source_lock_released']
    assert 'in test output' in result['output']
    assert data['local_fallback'] is False
    assert r.fake.with_suffix('.count').read_text().splitlines() == ['exec']


@pytest.mark.parametrize('job', [
    None, {}, {'identity': {}}, {'identity': {'remote_build_id': True}},
    {'exit_code': False}, {'exit_code': '0'}, {'terminal_acknowledged': 1},
])
def test_optimistic_runner_status_cannot_replace_a_confirmed_rch_result(job):
    receipt = {'identity': {'remote_build_id': 42}, 'terminal_acknowledged': True, 'exit_code': 0}
    if job:
        job = {**receipt, **job}
    data = {'exit_code': 0, 'rch': job, 'command_ok': True, 'rch_outcome': 'passed'}
    assert rch_test_status(data) == {
        'rch_outcome': 'uncertain', 'command_ok': False, 'remote_execution_uncertain': True}


@pytest.mark.parametrize('diagnostic,outcome,message', [
    ('no eligible worker', 'worker_unavailable', 'No eligible RCH worker'),
    ('[RCH-I001] requested worker set [missing] refused', 'worker_unavailable', 'No eligible RCH worker'),
    ('{"reason_code":"RCH-I003","message":"no worker has slots"}', 'insufficient_capacity', 'insufficient free worker slots'),
    ('[RCH-I003] requested worker set [busy] refused', 'insufficient_capacity', 'insufficient free worker slots'),
    ('[RCH-I015] ambiguous queue', 'uncertain', 'unconfirmed'),
])
def test_unavailable_worker_never_runs_test_or_releases_uncertain_hold(routing_stack, diagnostic, outcome, message):
    r = routing_stack
    r.fake.write_text(r.fake.read_text().replace("if args[0] == 'exec':",
        f"if args[0] == 'exec':\n    print({diagnostic!r}); sys.exit(101)"))
    result = r.exec([sys.executable, '-c', 'open("must-not-run","w").close()'])
    assert result['state'] == 'needs_review' and not result['source_lock_released']
    assert result['result']['data']['rch_outcome'] == outcome and message in result['error']
    assert result['result']['data']['local_fallback'] is False
    assert not r.s.imago.joinpath('must-not-run').exists()
    assert not r.fake.with_suffix('.count').exists()
