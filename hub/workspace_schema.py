"""Initialize only the workspace schema; refuse incompatible databases intact."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 'workspace-2'
VPS_SCHEMA_VERSION = 'runner-inventory-2'
SCHEMA = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')

# These are rejection signatures, never migration inputs or supported tables.
# Changing only a schema marker must not admit a mixed old/new runtime model.
RETIRED_TABLES = frozenset({'access_roles', 'role_assignments', 'role_grants',
    'source_roots', 'source_mounts', 'action_routes', 'space_route_defaults',
    'project_action_routes', 'space_folders', 'space_storage', 'space_storage_mappings', 'space_shell_settings', 'workflows', 'workflow_events', 'workflow_replays'})
RETIRED_COLUMNS = {
    'projects': frozenset({'device_id', 'root', 'routing_managed', 'source_root_id', 'folder_id'}),
    'access_profiles': frozenset({'role_id', 'user_id', 'scopes', 'projects'}),
    'grants': frozenset({'role_id', 'authorization_mode', 'scopes', 'projects'}),
    'memberships': frozenset({'level', 'role_id'}),
    'sessions': frozenset({'space_id', 'current_space_id', 'active_space_id'}),
}


def require_current_model(db, tables):
    vps_marker = db.execute("SELECT value FROM meta WHERE key='vps_schema'").fetchone()
    retired_vps = {'runner_device_id', 'connection_ref'} & {row[1] for row in db.execute('PRAGMA table_info(space_vps)')}
    resource_columns = {row[1] for row in db.execute('PRAGMA table_info(vps_connections)')}
    invalid_resource = (bool({'host', 'provider', 'region', 'system', 'notes', 'execution_project_id'} & resource_columns)
                        or not {'runner_device_id', 'host_alias', 'connection_ref', 'target_fingerprint', 'target_version', 'source_status', 'source_error', 'observed_at'} <= resource_columns)
    invalid_devices = 'alias' not in {row[1] for row in db.execute('PRAGMA table_info(space_devices)')}
    if retired_vps or invalid_resource or invalid_devices or not vps_marker or vps_marker[0] != VPS_SCHEMA_VERSION:
        raise RuntimeError('VPS_CUTOFF_REQUIRED: old VPS data is not supported. Stop the Hub, resolve old remote processes, '
                           'then run python -m hub.vps_cutoff --data-dir <HUB_DATA_DIR> to preview the VPS-only reset. '
                           'No existing data was changed. Project files and unrelated workspace data are preserved.')
    if tables & RETIRED_TABLES:
        raise RuntimeError('WORKSPACE_DATABASE_REQUIRED: retired model tables are not supported; '
                           'use a separate empty HUB_DATA_DIR. The database was not modified.')
    for table, retired in RETIRED_COLUMNS.items():
        # Only source-controlled identifiers enter this PRAGMA.
        if table in tables and retired & {row[1] for row in db.execute(f'PRAGMA table_info({table})')}:
            raise RuntimeError('WORKSPACE_DATABASE_REQUIRED: retired model columns are not supported; '
                               'use a separate empty HUB_DATA_DIR. The database was not modified.')


def initialize(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    if tables:
        marker = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone() if 'meta' in tables else None
        if not marker or marker[0] != SCHEMA_VERSION:
            raise RuntimeError('WORKSPACE_DATABASE_REQUIRED: this build requires a new workspace database. '
                               'The existing database was not migrated or deleted. Back it up with its key '
                               'and configure a separate empty HUB_DATA_DIR; project files are not affected.')
        # Validate unrelated model boundaries before any destructive/shape cutoff.
        if tables & RETIRED_TABLES or any(
                table in tables and retired & {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
                for table, retired in RETIRED_COLUMNS.items()):
            raise RuntimeError('WORKSPACE_DATABASE_REQUIRED: incompatible workspace model; database not changed')
        from hub.vps_model_upgrade import upgrade
        upgrade(db)
        require_current_model(db, tables)
        if 'secret_hash' not in {row[1] for row in db.execute('PRAGMA table_info(oauth_clients)')}:
            db.execute('ALTER TABLE oauth_clients ADD COLUMN secret_hash TEXT')
        from hub.operation_output import migrate as migrate_operation_output
        migrate_operation_output(db)
        return
    statement = ''
    for line in SCHEMA.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ''
    if statement.strip():
        raise RuntimeError('Incomplete workspace schema statement')
    db.execute("INSERT INTO meta(key,value) VALUES('schema',?)", (SCHEMA_VERSION,))
    db.execute("INSERT INTO meta(key,value) VALUES('vps_schema',?)", (VPS_SCHEMA_VERSION,))
