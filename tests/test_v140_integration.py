"""Real Hub + Agent search, symbols, diagnostics and grant isolation tests."""
import uuid

from shared.util import VERSION


def resolved(stack, tool, **args):
    data = stack.fs(tool, **args)
    if data.get('pending'):
        op = stack.poll(data['operation_id'], timeout=20)
        assert op['state'] == 'succeeded', op
        return {'operation_id': op['id'], **op['result']['data']}
    return data


def test_true_agent_search_sessions_diagnostics_and_restart(stack):
    filename = 'symbols-' + uuid.uuid4().hex + '.ts'
    (stack.imago / filename).write_text(
        'export function searchTarget(){ return 1; }\nexport const caller = () => searchTarget();\n'
    )
    found = resolved(stack, 'code_symbols', path=filename)
    assert [s['name'] for s in found['symbols']] == ['searchTarget', 'caller']
    search = resolved(stack, 'searches_start', query='searchTarget', mode='references', file_glob=filename)
    page = resolved(stack, 'searches_get', search_id=search['search_id'])
    assert len(page['results']) == 1 and page['results'][0]['line'] == 2
    stack.stop_agent()
    stack.start_agent()
    (stack.imago / filename).write_text('export const changed = 1;')
    stale = resolved(stack, 'searches_get', search_id=search['search_id'])
    assert stale['results'][0]['stale']
    info = stack.call('diagnostics_get', {'project': stack.project['id']})
    assert info['hub']['runtime']['version'] == VERSION
    assert info['devices'][0]['reported_version'] == VERSION
    assert info['devices'][0]['missing_tools'] == []
    trace = stack.call('operations_trace', {'operation_id': found['operation_id']})
    assert any(e['stage'] == 'executing' for e in trace['events'])
    assert any(e['stage'] == 'hub_completed' for e in trace['events'])


def test_search_does_not_cross_grants(stack):
    name = 'scope-' + uuid.uuid4().hex + '.txt'
    (stack.imago / name).write_text('needle')
    issued = stack.create_connection(
        stack.create_profile({'project_rules': [{'projects': [stack.project['id']], 'actions': ['read', 'write']}]})
    )
    search = stack.mcp(
        'process',
        {'project': 'Imago', 'operation': 'search_start', 'options': {'query': 'needle', 'file_glob': name}},
    )['structuredContent']
    if search.get('pending'):
        op = stack.poll(search['operation_id'])
        search = op['result']['data']
    other = stack.mcp(
        'process',
        {'project': 'Imago', 'operation': 'search_get', 'options': {'search_id': search['search_id']}},
        token_value=issued['token'],
    )
    assert other['isError'] and other['structuredContent']['error']['code'] == 'NOT_FOUND'
    stack.client.post(f'/api/spaces/{stack.space_id}/connections/' + issued['connection_id'] + '/revoke')
