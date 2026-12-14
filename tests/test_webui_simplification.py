"""Verification tests for WebUI & workspace abstraction simplifications:
1. Direct single-device folder Source creation without pre-registering Resources -> Folder.
2. Project-linked VPS bindings, automatic display_mode transitions, and open_workspace project_vps authorization.
3. Panel human-readable policy badges, Read-Only Reference Project projection/filters, hidden Space -> Devices tab, and Workbench test routing contracts.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import uuid

import jsonschema
import pytest
from pydantic import ValidationError
from starlette.requests import Request

from shared.contracts import OUTPUT_SCHEMAS
from shared.util import DevError
from shared.workspace_contracts import ProjectInput, SourceInput
from tests.test_workspace_http import web  # noqa: F401
from tests.test_workspace_panel_contracts import NODE_RENDER
from tests.vps_fixtures import materialized_resource, observed_runner

ROOT = Path(__file__).resolve().parents[1]


def must(response):
    assert response.is_success, response.text
    return response.json()


def token_principal(app, connection):
    request = Request({
        'type': 'http',
        'method': 'POST',
        'path': '/mcp',
        'query_string': b'',
        'headers': [(b'authorization', ('Bearer ' + connection['token']).encode())],
    })
    return app.state.auth.bearer(request)


def stub_system_validate(monkeypatch, runtime):
    async def fake_dispatch(tool, args, project, principal):
        assert tool == 'system_validate'
        return {
            'root': project['root'],
            'writable': project.get('mode') == 'write',
            'allow_tasks': bool(project.get('allow_tasks')),
        }

    monkeypatch.setattr(runtime, 'dispatch', fake_dispatch)


def test_source_input_direct_folder_validation_rules():
    direct = SourceInput(name='Direct Repo Root', source_kind='folder', device_id='a', device_path='/srv/repos')
    assert direct.folder_resource_id is None
    assert direct.device_id == 'a'
    assert direct.device_path == '/srv/repos'

    with pytest.raises(ValidationError):
        SourceInput(name='Missing folder target', source_kind='folder')

    with pytest.raises(ValidationError):
        SourceInput(name='Partial direct target', source_kind='folder', device_id='a')

    with pytest.raises(ValidationError):
        SourceInput(
            name='Ambiguous folder target',
            source_kind='folder',
            folder_resource_id='fld_1',
            device_id='a',
            device_path='/srv/repos',
        )

    with pytest.raises(ValidationError):
        SourceInput(
            name='Storage with device_path',
            source_kind='storage',
            pool_id='pool',
            device_id='a',
            device_path='/srv/repos',
        )


def test_direct_single_device_source_and_reference_project_http_flow(web, monkeypatch):
    client, app = web
    stub_system_validate(monkeypatch, app.state.runtime)

    before_folders = must(client.get('/api/folders'))['folders']
    assert before_folders == []

    idem = 'direct-source-' + uuid.uuid4().hex
    payload = {
        'name': 'Knowledge Base Root',
        'source_kind': 'folder',
        'device_id': 'a',
        'device_path': '/srv/reference-docs',
        'subpath': '.',
        'mode': 'read',
        'allow_tasks': False,
        'idempotency_key': idem,
    }
    created = must(client.post('/api/spaces/alice/sources', json=payload))
    assert created['source_kind'] == 'folder'
    assert created['device_id'] == 'a'
    assert created['device_path'] == '/srv/reference-docs'
    assert created['folder_resource_id']
    assert created['mode'] == 'read'
    assert not created['allow_tasks']

    # Idempotent replay must not allocate a duplicate Folder inventory row.
    replayed = must(client.post('/api/spaces/alice/sources', json=payload))
    assert replayed['id'] == created['id']
    assert replayed['folder_resource_id'] == created['folder_resource_id']
    folders = must(client.get('/api/folders'))['folders']
    assert len(folders) == 1
    assert folders[0]['id'] == created['folder_resource_id']
    assert folders[0]['device_path'] == '/srv/reference-docs'

    # Create a Read-Only Reference Project under the direct source.
    ref_project = must(client.post('/api/spaces/alice/projects', json={
        'alias': 'arch-notes',
        'description': '唯读参考资料目录',
        'source_id': created['id'],
        'subpath': 'specs',
        'idempotency_key': 'ref-proj-' + uuid.uuid4().hex,
    }))
    listed = {p['alias']: p for p in must(client.get('/api/spaces/alice/projects'))['projects']}
    assert ref_project['id'] == listed['arch-notes']['id']
    assert listed['arch-notes']['mode'] == 'read'
    assert listed['arch-notes']['allow_tasks'] is False
    assert listed['arch-notes']['device_id'] == 'a'
    assert listed['arch-notes']['device_name'] == 'Runner a'

    # Non-owned device cannot be used by a non-admin user to create a direct folder source.
    app.state.store.execute("UPDATE iam_users SET instance_admin=0 WHERE user_id='alice'")
    app.state.store.execute("UPDATE devices SET owner_user_id='bob' WHERE id='c'")
    denied = client.post('/api/spaces/alice/sources', json={
        'name': 'Unauthorized Device Source',
        'source_kind': 'folder',
        'device_id': 'c',
        'device_path': '/srv/secret',
        'idempotency_key': 'unauth-src-' + uuid.uuid4().hex,
    })
    assert denied.status_code in {403, 404}, denied.text


def test_project_linked_vps_lifecycle_and_open_workspace_authorization(web, monkeypatch):
    client, app = web
    runtime = app.state.runtime
    stub_system_validate(monkeypatch, runtime)

    with observed_runner(runtime):
        resource = materialized_resource(runtime)

    binding = must(client.post('/api/spaces/alice/vps', json={
        'resource_id': resource['id'],
        'name': 'Prod API VPS',
        'display_mode': 'top_level',
        'projects': [],
        'idempotency_key': 'bind-prod-vps-' + uuid.uuid4().hex,
    }))
    assert binding['display_mode'] == 'top_level'

    project_before = must(client.get('/api/projects/project'))
    assert project_before['device_name'] == 'Runner b'
    assert project_before['vps_ids'] == []

    # Bind Prod API VPS directly from Project edit; display_mode promotes top_level -> both.
    updated = must(client.put('/api/projects/project', json={
        'alias': project_before['alias'],
        'description': 'Core service with dedicated production VPS',
        'source_id': project_before['source_id'],
        'subpath': project_before['subpath'],
        'vps_ids': [binding['id']],
        'expected_version': project_before['version'],
        'idempotency_key': 'link-vps-' + uuid.uuid4().hex,
    }))
    assert updated['version'] == project_before['version'] + 1

    project_after = must(client.get('/api/projects/project'))
    assert project_after['vps_ids'] == [binding['id']]
    assert len(project_after['linked_vps']) == 1
    assert project_after['linked_vps'][0]['id'] == binding['id']
    assert project_after['linked_vps'][0]['name'] == 'Prod API VPS'
    assert project_after['linked_vps'][0]['target'] == 'vps:' + binding['id']
    assert project_after['linked_vps'][0]['host_alias'] == 'fixture'
    assert project_after['linked_vps'][0]['can_execute'] is True
    vps_rows = {v['id']: v for v in must(client.get('/api/spaces/alice/vps'))['vps']}
    assert vps_rows[binding['id']]['display_mode'] == 'both'
    assert [p['id'] for p in vps_rows[binding['id']]['projects']] == ['project']

    # Reject unknown VPS IDs on project update.
    bad_vps = client.put('/api/projects/project', json={
        'alias': project_after['alias'],
        'description': project_after['description'],
        'source_id': project_after['source_id'],
        'subpath': project_after['subpath'],
        'vps_ids': ['missing_vps_id'],
        'expected_version': project_after['version'],
        'idempotency_key': 'bad-vps-' + uuid.uuid4().hex,
    })
    assert bad_vps.status_code == 404

    # Connection WITHOUT VPS permission must NOT see project_vps in open_workspace.
    prof_no_vps = must(client.post('/api/spaces/alice/profiles', json={
        'label': 'Project Only',
        'policy': {'project_rules': [{'projects': ['project'], 'actions': ['read', 'write', 'execute']}]},
        'idempotency_key': 'prof-no-vps-' + uuid.uuid4().hex,
    }))
    conn_no_vps = must(client.post('/api/spaces/alice/connections', json={
        'name': 'Agent Without VPS',
        'profile_id': prof_no_vps['id'],
        'profile_version': prof_no_vps['version'],
        'idempotency_key': 'conn-no-vps-' + uuid.uuid4().hex,
    }))
    p_no_vps = token_principal(app, conn_no_vps)

    # Connection WITH VPS permission MUST receive project_vps in open_workspace.
    prof_with_vps = must(client.post('/api/spaces/alice/profiles', json={
        'label': 'Project And Prod VPS',
        'policy': {
            'project_rules': [{'projects': ['project'], 'actions': ['read', 'write', 'execute']}],
            'vps_rules': [{'vps': [binding['id']]}],
        },
        'idempotency_key': 'prof-with-vps-' + uuid.uuid4().hex,
    }))
    conn_with_vps = must(client.post('/api/spaces/alice/connections', json={
        'name': 'Agent With Prod VPS',
        'profile_id': prof_with_vps['id'],
        'profile_version': prof_with_vps['version'],
        'idempotency_key': 'conn-with-vps-' + uuid.uuid4().hex,
    }))
    p_with_vps = token_principal(app, conn_with_vps)

    def simulate_open_workspace(mcp_principal):
        view = runtime.project('codepier', mcp_principal)
        op_id, _ = runtime._admit_operation('open_workspace', {'project': 'codepier'}, view, mcp_principal)
        agent_payload = {
            'ok': True,
            'data': {
                'context_id': 'a' * 64,
                'context_unchanged': False,
                'workspace': {'alias': 'codepier', 'root': view['root'], 'mode': view['mode']},
                'context': {'execution': {'shell_device_id': 'a'}},
            },
        }
        runtime.complete({'id': op_id}, agent_payload)
        direct = runtime.authorized_result(op_id, agent_payload, mcp_principal)
        stored = runtime.operation(op_id, mcp_principal)['result']['data']
        jsonschema.validate(direct, OUTPUT_SCHEMAS['open_workspace'])
        return direct, stored

    res_no_vps, stored_no_vps = simulate_open_workspace(p_no_vps)
    assert res_no_vps['project_vps'] == []
    assert res_no_vps['context']['execution']['project_vps'] == []
    assert stored_no_vps['project_vps'] == []

    res_with_vps, stored_with_vps = simulate_open_workspace(p_with_vps)
    assert len(res_with_vps['project_vps']) == 1
    assert res_with_vps['project_vps'][0]['id'] == binding['id']
    assert res_with_vps['project_vps'][0]['target'] == 'vps:' + binding['id']
    assert res_with_vps['project_vps'][0]['name'] == 'Prod API VPS'
    assert res_with_vps['context']['execution']['project_vps'] == res_with_vps['project_vps']
    assert stored_with_vps['project_vps'] == res_with_vps['project_vps']

    # MCP connections cannot assign or modify workspace VPS bindings on projects.
    with pytest.raises(DevError) as exc_info:
        runtime.workspace_resources._prepare_validation(
            'project',
            p_with_vps,
            {
                **ProjectInput(
                    alias='mcp-subproj',
                    source_id='folder',
                    subpath='sub',
                    vps_ids=[binding['id']],
                ).model_dump(),
                'expected_version': 0,
            },
            None,
        )
    assert exc_info.value.status == 403

    # Unlinking the last project transitions display_mode cleanly back to top_level.
    unlinked = must(client.put('/api/projects/project', json={
        'alias': project_after['alias'],
        'description': project_after['description'],
        'source_id': project_after['source_id'],
        'subpath': project_after['subpath'],
        'vps_ids': [],
        'expected_version': project_after['version'],
        'idempotency_key': 'unlink-vps-' + uuid.uuid4().hex,
    }))
    assert unlinked['version'] == project_after['version'] + 1
    assert must(client.get('/api/projects/project'))['vps_ids'] == []
    vps_after_unlink = {v['id']: v for v in must(client.get('/api/spaces/alice/vps'))['vps']}
    assert vps_after_unlink[binding['id']]['display_mode'] == 'top_level'
    assert vps_after_unlink[binding['id']]['projects'] == []


def test_panel_badges_reference_cards_and_navigation_contracts(web, monkeypatch):
    client, app = web
    runtime = app.state.runtime
    stub_system_validate(monkeypatch, runtime)

    with observed_runner(runtime):
        resource = materialized_resource(runtime)
    binding = must(client.post('/api/spaces/alice/vps', json={
        'resource_id': resource['id'],
        'name': 'Staging VPS',
        'display_mode': 'both',
        'projects': ['project'],
        'idempotency_key': 'bind-stg-vps-' + uuid.uuid4().hex,
    }))
    ref_source = must(client.post('/api/spaces/alice/sources', json={
        'name': 'Docs Vault',
        'source_kind': 'folder',
        'device_id': 'a',
        'device_path': '/srv/docs-vault',
        'mode': 'read',
        'allow_tasks': False,
        'idempotency_key': 'docs-vault-' + uuid.uuid4().hex,
    }))
    must(client.post('/api/spaces/alice/projects', json={
        'alias': 'papers-archive',
        'description': '学术与设计参考库',
        'source_id': ref_source['id'],
        'subpath': '.',
        'idempotency_key': 'papers-proj-' + uuid.uuid4().hex,
    }))
    prof = must(client.post('/api/spaces/alice/profiles', json={
        'label': 'Team Lead Profile',
        'policy': {
            'project_rules': [{'projects': ['project'], 'actions': ['read', 'write', 'execute']}],
            'vps_rules': [{'vps': [binding['id']]}],
        },
        'idempotency_key': 'lead-prof-' + uuid.uuid4().hex,
    }))
    must(client.post('/api/spaces/alice/connections', json={
        'name': 'Lead Claude Connection',
        'profile_id': prof['id'],
        'profile_version': prof['version'],
        'idempotency_key': 'lead-conn-' + uuid.uuid4().hex,
    }))

    endpoints = [
        '/api/settings', '/api/spaces', '/api/spaces/alice', '/api/iam/me', '/api/projects',
        '/api/devices', '/api/folders', '/api/vps', '/api/storage-pools',
        '/api/spaces/alice/mcp-gateway', '/api/spaces/alice/external-integrations', '/api/external-plugins',
    ]
    endpoints += [
        '/api/spaces/alice/' + tab
        for tab in ['projects', 'sources', 'devices', 'vps', 'profiles', 'connections', 'members', 'invites', 'vps-selection', 'device-selection']
    ]
    responses = {url: must(client.get(url)) for url in endpoints}
    node = shutil.which('node') or '/home/matthew/.nvm/versions/node/v24.18.0/bin/node'
    assert Path(node).exists() or shutil.which('node'), 'Node is required for panel contract tests'

    def render(route):
        payload = {
            'route': route,
            'responses': responses,
            'identity': responses['/api/iam/me'],
            'projects': responses['/api/projects']['projects'],
            'devices': responses['/api/devices']['devices'],
        }
        res = subprocess.run([node, '-e', NODE_RENDER], input=json.dumps(payload), text=True, capture_output=True, cwd=ROOT, timeout=20)
        assert res.returncode == 0, res.stderr
        return res.stdout

    projects_html = render('spaces/alice/projects')
    assert 'href="#spaces/alice/devices"' not in projects_html
    assert 'href="#spaces/alice/execution"' in projects_html
    assert 'REFERENCE · 唯读资料库' in projects_html
    assert 'data-project-kind-filter="reference"' in projects_html
    assert 'Runner b' in projects_html
    assert 'Runner a' in projects_html
    assert 'VPS · Staging VPS' in projects_html

    profiles_html = render('spaces/alice/profiles')
    assert 'ws-pill-list' in profiles_html
    assert 'codepier' in profiles_html
    assert 'Staging VPS' in profiles_html
    assert 'ws-raw-details' in profiles_html

    connections_html = render('spaces/alice/connections')
    assert 'ws-pill-list' in connections_html
    assert 'Staging VPS' in connections_html

    devices_deeplink_html = render('spaces/alice/devices')
    assert 'href="#spaces/alice/devices"' in devices_deeplink_html

    # Static frontend route & Workbench named-test contracts
    app_js = (ROOT / 'web/app.js').read_text(encoding='utf-8')
    assert 'data-nav="projects"' not in app_js
    assert 'data-nav="resources/projects"' in app_js
    assert "tool('project_tests_list'" in app_js
    assert "action: 'test'" in app_js
    assert 'workbench-test-config' in app_js

    product_js = (ROOT / 'web/product.js').read_text(encoding='utf-8')
    assert 'resources/folders' in product_js
