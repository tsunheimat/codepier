"""Real HTTP/encrypted Agent/process/desktop transport for the compact catalog."""
import json
import os
import sys
import uuid
from pathlib import Path

import pytest
from tests.catalog_assertions import NATIVE_CATALOG
from tests.support import running_stack, wait_for
from shared.util import atomic_json
from shared.core_contracts import CORE_TOOLS
from shared.query_contracts import QUERY_TOOLS

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.name == 'nt', reason='POSIX shell fixture')]


@pytest.fixture(scope='module')
def core_stack(tmp_path_factory):
    with running_stack(tmp_path_factory.mktemp('core-stack')) as stack:
        stack.stop_agent()
        config = json.loads(stack.config_path.read_text())
        config['shell'] = {'enabled': True, 'projects': ['Imago'], 'command': ['/bin/sh', '-c']}
        atomic_json(stack.config_path, config)
        stack.start_agent()
        yield stack


def call(stack, name, args=None, token=None):
    arguments = {'project': 'Imago', **(args or {})} if name not in {'process'} else args
    response = stack.mcp(name, arguments, token)
    assert not response.get('isError'), response
    return response['structuredContent'], response


def finish(stack, receipt, token=None):
    result, response = call(stack, 'process', {'operation': 'wait', 'operation_ids': [receipt['operation_id']], 'wait_seconds': 5}, token)
    operation = result['operations'][0]
    assert not operation.get('pending'), operation
    assert operation['state']=='succeeded',json.dumps({'id':operation['id'],'state':operation['state'],'result':operation.get('result'),'error':operation.get('error')})
    return operation['result']['data'], response


def test_default_catalog_and_removed_aliases(core_stack):
    stack = core_stack
    catalog = {t['name']: t['inputSchema']['properties'] for t in stack.rpc('tools/list').json()['result']['tools']}
    assert set(catalog) == NATIVE_CATALOG
    assert catalog['exec']['yield_seconds']['default'] == 1
    for tool in ('workspace', 'project_query'):
        assert 'routes' not in catalog[tool]['operation']['enum']
    for retired in ['fs_read', 'shell_exec', 'operations_get', 'browser_status', 'computer_apps', 'vps_list', 'vps_exec']:
        response = stack.mcp(retired, {'project': 'Imago'})
        assert response['isError']
    full = stack.client.post('/mcp?profile=full', headers={'Accept': 'application/json, text/event-stream',
        'Authorization': 'Bearer ' + stack.pat}, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    assert full.status_code==400 and full.json()['error']['code']==-32602
    assert 'result' not in full.json()


def test_short_exec_and_files_during_another_command(core_stack):
    stack = core_stack
    long, _ = call(stack, 'exec', {'command': 'printf started; while [ ! -f release-core ]; do sleep .1; done',
        'yield_seconds': 0, 'timeout_seconds': 45, 'idempotency_key': uuid.uuid4().hex})
    try:
        wait_for(lambda: stack.client.get('/api/operations/' + long['operation_id']).json().get('output'), 5)
        args = {'command': 'printf independent', 'yield_seconds': 1, 'idempotency_key': uuid.uuid4().hex}
        short, _ = call(stack, 'exec', args)
        outcome, _ = finish(stack, short)
        assert outcome['output'] == 'independent'
        duplicate, _ = call(stack, 'exec', args)
        assert duplicate['operation_id'] == short['operation_id']
        live, _ = call(stack, 'process', {'operation': 'agent', 'project': 'Imago'})
        if live.get('pending'):
            live, _ = finish(stack, live)
        assert live['build']['runtime']['version'] and live['running_jobs'] >= 1
        diagnostics, _ = call(stack, 'process', {'operation': 'diagnostics', 'project': 'Imago'})
        assert diagnostics['tool_count']==len(NATIVE_CATALOG)
        assert diagnostics['native_core_tool_count'] == 8
        created, _ = call(stack, 'write', {'path': 'nested/new.txt', 'content': 'alpha\nbeta\n', 'expected_sha256': 'new', 'idempotency_key': uuid.uuid4().hex})
        read, _ = call(stack, 'read', {'path': 'nested/new.txt'})
        edited, _ = call(stack, 'edit', {'path': 'nested/new.txt', 'expected_sha256': read['sha256'],
            'edits': [{'old_text': 'alpha', 'new_text': 'beta'}, {'old_text': 'beta', 'new_text': 'alpha'}], 'idempotency_key': uuid.uuid4().hex})
        assert created['backup_id'] and edited['backup_id']
        assert (stack.imago / 'nested/new.txt').read_text() == 'beta\nalpha\n'
        status = stack.client.get('/api/operations/' + long['operation_id']).json()
        assert status['pending']
    finally:
        (stack.imago / 'release-core').touch()
        finish(stack, long)


def test_declared_parent_resource_blocks_only_overlapping_write(core_stack):
    stack = core_stack
    command, _ = call(stack, 'exec', {'command': 'printf hold; while [ ! -f release-lock ]; do sleep .1; done',
        'resources': [{'name': 'nested', 'mode': 'read'}], 'yield_seconds': 0,
        'timeout_seconds': 45, 'idempotency_key': uuid.uuid4().hex})
    try:
        wait_for(lambda: stack.client.get('/api/operations/' + command['operation_id']).json().get('output'), 5)
        # Panel dispatch has a shorter reply wait than the long command. It must
        # return a durable receipt for this conflict while other paths proceed.
        write, _ = call(stack, 'write', {'path': 'nested/blocked.txt', 'content': 'later', 'expected_sha256': 'new', 'idempotency_key': uuid.uuid4().hex})
        assert write.get('pending') and not (stack.imago / 'nested/blocked.txt').exists()
        read, _ = call(stack, 'read', {'path': 'README.md'})
        assert '# Imago' in read['content']
    finally:
        (stack.imago / 'release-lock').touch()
        finish(stack, command)
    finish(stack, write)


def test_configured_task_and_nonzero_exit(core_stack):
    stack = core_stack
    receipt, _ = call(stack, 'exec', {'task': 'smoke', 'yield_seconds': 0, 'idempotency_key': uuid.uuid4().hex})
    data, _ = finish(stack, receipt)
    assert data['exit_code'] == 0 and 'PASS' in data['output']
    result = stack.mcp('exec', {'project': 'Imago', 'command': 'exit 7', 'yield_seconds': 2, 'idempotency_key': uuid.uuid4().hex})
    assert result['isError']
    assert result['structuredContent']['state'] == 'failed'


def test_advanced_review_backup_search_and_removed_workflow(core_stack):
    stack = core_stack
    help, _ = call(stack, 'workspace', {'operation': 'help', 'tool': 'process', 'action': 'wait'})
    assert help['scope'] == 'read'
    opened, _ = call(stack, 'workspace', {'operation': 'open', 'capture_baseline': True})
    patched, _ = call(stack, 'edit', {'changes': [{'action': 'write', 'path': 'core-batch.txt', 'content': 'searchable-fixture\n', 'expected_sha256': 'new'}], 'idempotency_key': uuid.uuid4().hex})
    assert patched['success']
    changes, _ = call(stack, 'read', {'operation': 'changes', 'options': {'baseline_ref': opened['baseline_ref']}})
    assert any(item['path'] == 'core-batch.txt' for item in changes['files'])
    history, _ = call(stack, 'read', {'operation': 'history', 'options': {'path': 'core-batch.txt'}})
    assert history
    retired=stack.mcp('workspace',{'project':'Imago','operation':'workflow_create','options':{'title':'Retired','goal':'No tracking'},'idempotency_key':uuid.uuid4().hex})
    assert retired['isError'] and retired['structuredContent']['error']['code']=='INVALID_ARGUMENTS'
    search, _ = call(stack, 'process', {'operation': 'search_start', 'project': 'Imago', 'options': {'query': 'searchable-fixture'}, 'idempotency_key': uuid.uuid4().hex})
    search_data, _ = finish(stack, search)
    assert search_data['search_id']
