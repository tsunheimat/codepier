"""WebUI v3 panel asset & explicit-API contract tests (no ambient workspace, no retired scripts)."""
from pathlib import Path
import subprocess
import sys

from tests.test_workspace_http import web  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_workspace_endpoints_provide_explicit_http_projections(web):
    client, _ = web
    endpoints = [
        '/api/settings', '/api/spaces', '/api/spaces/alice', '/api/iam/me',
        '/api/projects', '/api/devices', '/api/vps', '/api/storage-pools',
        '/api/spaces/alice/mcp-gateway', '/api/spaces/alice/external-integrations',
        '/api/external-plugins',
    ]
    endpoints += [
        '/api/spaces/alice/' + tab
        for tab in ['projects', 'sources', 'devices', 'vps', 'profiles', 'connections', 'members', 'invites', 'vps-selection', 'device-selection']
    ]
    for url in endpoints:
        response = client.get(url)
        assert response.is_success, (url, response.text)
    assert client.get('/api/folders').status_code == 404


def test_panel_has_no_ambient_workspace_or_retired_access_scripts():
    source = (ROOT / 'web/index.source.html').read_text(encoding='utf-8')
    for name in ['roles.js', 'access-profiles.js', 'access.js', 'project-routing.js', 'vps.js', 'app.js', 'chat.js', 'terminal.js', 'computer.js']:
        assert f'/{name}' not in source
        assert not (ROOT / 'web' / name).exists()
    for ts_file in (ROOT / 'web/src').rglob('*.ts*'):
        text = ts_file.read_text(encoding='utf-8')
        assert 'X-CodePier-Space' not in text, ts_file
        assert 'iam-active-space' not in text, ts_file
        assert 'switchSpace' not in text, ts_file
    generated = subprocess.run(
        [sys.executable, 'scripts/build_web_assets.py', '--check'],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert generated.returncode == 0, generated.stdout + generated.stderr
