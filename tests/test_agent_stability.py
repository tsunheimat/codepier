"""Regression coverage for media cleanup and watchdog service identity."""
import json
import sqlite3

import pytest

from agent.service_watchdog import is_supervised
from shared.mcp_media import purge_database


@pytest.mark.parametrize('table', ['calls', 'operations'])
def test_cleanup_cost_does_not_grow_with_file_history(tmp_path, table):
    db = sqlite3.connect(tmp_path / 'history.sqlite')
    db.row_factory = sqlite3.Row
    try:
        db.execute(f'CREATE TABLE {table} (id TEXT PRIMARY KEY, tool TEXT, result TEXT)')
        file_result = json.dumps({'ok': True, 'data': {'text': 'file contents ' * 1000}})
        db.executemany(f'INSERT INTO {table} VALUES (?,?,?)',
                       [(str(i), 'read', file_result) for i in range(3000)])
        # The one-time index migration is allowed to scan legacy history.
        assert purge_database(db, table, now=10) == 0
        for name, tool, expiry in [('expired-a', 'read', 5), ('expired-b', 'read', 5),
                                   ('core', 'read', 5), ('future', 'read', 20)]:
            db.execute(f'INSERT INTO {table} VALUES (?,?,?)', (name, tool,
                json.dumps({'ok': True, 'data': {'text': 'private', 'computer_expires_at': expiry}})))
        ticks = 0
        def budget():
            nonlocal ticks
            ticks += 1
            return ticks > 10
        # Fail if a recurring sweep goes back to parsing/scanning file history.
        db.set_progress_handler(budget, 100)
        assert purge_database(db, table, now=10) == 3
        assert purge_database(db, table, now=10) == 0
        db.set_progress_handler(None, 0)
        assert db.execute(f'SELECT result FROM {table} WHERE id=?', ('0',)).fetchone()[0] == file_result
        for name in ['expired-a', 'expired-b', 'core']:
            data = json.loads(db.execute(f'SELECT result FROM {table} WHERE id=?', (name,)).fetchone()[0])['data']
            assert data['media_expired'] and 'text' not in data
        assert purge_database(db, table, now=21) == 1
    finally:
        db.close()


@pytest.mark.parametrize('service,enabled,expected', [
    ('com.codepier.agent', '', True), ('com.liangchanghua.remote-dev-agent', '', False),
    ('', '1', True), ('unrelated.app', '', False), ('', '', False),
])
def test_only_current_service_identity_enables_watchdog(monkeypatch, service, enabled, expected):
    monkeypatch.setenv('XPC_SERVICE_NAME', service)
    monkeypatch.setenv('CODEPIER_SUPERVISED', enabled)
    assert is_supervised() is expected
