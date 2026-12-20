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
    'project_action_routes', 'space_folders', 'space_storage', 'space_storage_mappings', 'space_shell_settings',
    'workflows', 'workflow_events', 'workflow_replays',
    'folders', 'artifacts', 'native_ownership', 'native_upload_ownership'})
RETIRED_COLUMNS = {
    'projects': frozenset({'device_id', 'root', 'routing_managed', 'source_root_id', 'folder_id'}),
    'access_profiles': frozenset({'role_id', 'user_id', 'scopes', 'projects'}),
    'grants': frozenset({'role_id', 'authorization_mode', 'scopes', 'projects'}),
    'memberships': frozenset({'level', 'role_id'}),
    'sessions': frozenset({'space_id', 'current_space_id', 'active_space_id'}),
    'space_sources': frozenset({'source_kind', 'folder_resource_id'}),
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
        migrate_mcp_and_profile_options(db)
        migrate_admin_mcp(db)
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


def _migrate_policy_connector_loading(db):
    import json
    targets = (
        ('access_profiles', 'id', 'policy'),
        ('memberships', 'rowid', 'policy'),
        ('grants', 'id', 'resource_policy'),
        ('space_invites', 'hash', 'policy'),
        ('group_mappings', 'id', 'policy'),
    )
    for table, pk, col in targets:
        for row_id, raw in db.execute(f"SELECT {pk}, {col} FROM {table} WHERE {col} LIKE '%exposure%'").fetchall():
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(parsed, dict) or not isinstance(parsed.get('connector_rules'), list):
                continue
            changed = False
            for rule in parsed['connector_rules']:
                if isinstance(rule, dict) and 'exposure' in rule:
                    exp = rule.pop('exposure')
                    if exp in ('lazy', 'on_demand'):
                        rule['loading'] = 'on_demand'
                    changed = True
            if changed:
                db.execute(f'UPDATE {table} SET {col}=? WHERE {pk}=?', (json.dumps(parsed), row_id))


def migrate_mcp_and_profile_options(db):
    profile_cols = {row[1] for row in db.execute('PRAGMA table_info(access_profiles)')}
    if 'builtin_tools' not in profile_cols:
        db.execute("ALTER TABLE access_profiles ADD COLUMN builtin_tools TEXT NOT NULL DEFAULT 'all' CHECK(builtin_tools IN ('all','compact'))")
        if 'catalog_mode' in profile_cols:
            db.execute("UPDATE access_profiles SET builtin_tools=CASE WHEN catalog_mode IN ('unified','compact') THEN 'compact' ELSE 'all' END")
    if 'tool_descriptions' not in profile_cols:
        db.execute("ALTER TABLE access_profiles ADD COLUMN tool_descriptions TEXT NOT NULL DEFAULT 'full' CHECK(tool_descriptions IN ('full','short'))")
        if 'schema_mode' in profile_cols:
            db.execute("UPDATE access_profiles SET tool_descriptions=CASE WHEN schema_mode IN ('lean','short') THEN 'short' ELSE 'full' END")
    account_cols = {row[1] for row in db.execute('PRAGMA table_info(gateway_accounts)')}
    if 'auth_type' not in account_cols:
        db.execute("ALTER TABLE gateway_accounts ADD COLUMN auth_type TEXT NOT NULL DEFAULT 'bearer' CHECK(auth_type IN ('bearer','api_key','basic','none'))")
    if 'auth_header' not in account_cols:
        db.execute("ALTER TABLE gateway_accounts ADD COLUMN auth_header TEXT NOT NULL DEFAULT 'Authorization'")
    if 'extra_header_names' not in account_cols:
        db.execute("ALTER TABLE gateway_accounts ADD COLUMN extra_header_names TEXT NOT NULL DEFAULT '[]'")
    connector_cols = {row[1] for row in db.execute('PRAGMA table_info(gateway_connectors)')}
    if 'negotiated_protocol' not in connector_cols:
        db.execute("ALTER TABLE gateway_connectors ADD COLUMN negotiated_protocol TEXT NOT NULL DEFAULT ''")
    db.execute("UPDATE gateway_connectors SET protocol='streamable_http' WHERE protocol='legacy'")
    db.execute("UPDATE gateway_connectors SET protocol='stateless_http' WHERE protocol='modern'")
    db.execute("UPDATE gateway_connectors SET negotiated_protocol='streamable_http' WHERE negotiated_protocol='legacy'")
    db.execute("UPDATE gateway_connectors SET negotiated_protocol='stateless_http' WHERE negotiated_protocol='modern'")
    _migrate_policy_connector_loading(db)


def migrate_admin_mcp(db):
    db.execute("""CREATE TABLE IF NOT EXISTS admin_mcp_grants (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id),
        label TEXT NOT NULL,
        client_id TEXT,
        resource TEXT,
        revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)),
        created REAL NOT NULL,
        identity_id TEXT REFERENCES external_identities(id),
        user_epoch INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS admin_mcp_tokens (
        id TEXT PRIMARY KEY,
        hash TEXT UNIQUE NOT NULL,
        grant_id TEXT NOT NULL REFERENCES admin_mcp_grants(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('pat','access','refresh','refresh_used')),
        expires REAL NOT NULL,
        created REAL NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS admin_oauth_refresh_receipts (
        predecessor_hash TEXT PRIMARY KEY REFERENCES admin_mcp_tokens(hash) ON DELETE CASCADE,
        grant_id TEXT NOT NULL REFERENCES admin_mcp_grants(id) ON DELETE CASCADE,
        successor_hash TEXT NOT NULL,
        response TEXT NOT NULL,
        expires REAL NOT NULL
    )""")
    db.execute('CREATE INDEX IF NOT EXISTS admin_mcp_grants_user ON admin_mcp_grants(user_id, created DESC)')
    db.execute('CREATE INDEX IF NOT EXISTS admin_mcp_tokens_grant ON admin_mcp_tokens(grant_id, kind)')
    db.execute('CREATE INDEX IF NOT EXISTS admin_oauth_refresh_receipts_expiry ON admin_oauth_refresh_receipts(expires)')

