"""Minimal host metadata for native MCP results, never an execution sandbox.

Apply on copies at the MCP boundary only. Source, diffs, command output, native
media, caller arguments and upstream MCP results are not rewritten. The panel,
Agent protocol and durable receipts keep their original data. Explicit skill
reads retain executable resource locations; summaries use skill IDs instead.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import re


_HOME = re.compile(r'(?<![\w])(?:/(?:Users|home)/[^/\r\n\'"<>:]+|[A-Za-z]:[\\/]Users[\\/][^\\/\r\n\'"<>:]+)(?=[\\/\r\n\'"<>:]|$)')
_OPAQUE = frozenset({'content', 'preview', 'text', 'output', 'diff', 'old_text',
    'new_text', 'arguments', 'args', 'options', 'inputSchema', 'outputSchema',
    '_media_content', 'elements', 'resources'})
_IDENTITY = frozenset({'platform', 'user', 'uid', 'credential_environment_present', 'tool_lookup'})
_SHELL = frozenset({'enabled', 'configured_enabled', 'denial', 'executable_available',
    'max_timeout_seconds', 'interactive', 'caller_permitted', 'effective_ready', 'next', 'executable'})
_EXECUTION = frozenset({'operation_id', 'pending', 'state', 'next', 'next_call',
    'retry_after_seconds', 'deadline', 'elapsed_seconds', 'execution_policy',
    'shell', 'tools', 'ssh', 'authorization'})
TOOL_NAMES = ('git', 'ssh', 'gh', 'docker', 'python3', 'uv', 'node', 'npm', 'pnpm')


def sanitize_shell_capabilities(raw):
    if not isinstance(raw, dict):
        return None
    enabled = raw.get('enabled')
    if type(enabled) is not bool:
        return None
    projects = raw.get('projects', [])
    if not isinstance(projects, list) or len(projects) > 256 or any(not isinstance(p, str) or len(p) > 100 for p in projects):
        projects = []
    executable = raw.get('executable')
    executable = re.split(r'[\\/]', executable)[-1][:64] if isinstance(executable, str) and executable.strip() else 'sh'
    timeout = raw.get('max_timeout_seconds')
    if type(timeout) is not int or not 1 <= timeout <= 86400:
        timeout = 86400
    raw_tools = raw.get('tools')
    tools = {name: bool(raw_tools[name]) for name in TOOL_NAMES if name in raw_tools} if isinstance(raw_tools, dict) else {}
    tasks = []
    raw_tasks = raw.get('tasks', [])
    if isinstance(raw_tasks, list):
        for item in raw_tasks[:64]:
            if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not item['name']:
                continue
            item_projects = item.get('projects', [])
            if not isinstance(item_projects, list):
                continue
            tasks.append({
                'name': item['name'][:100],
                'description': str(item.get('description', ''))[:300],
                'projects': [p[:100] for p in item_projects[:256] if isinstance(p, str)],
            })
    return {
        'enabled': enabled,
        'projects': list(projects),
        'executable': executable,
        'executable_available': bool(raw.get('executable_available', True)),
        'max_timeout_seconds': timeout,
        'tools': tools,
        'tasks': tasks,
    }


def compact_bootstrap_execution(value):
    """Build a concise, host-scrubbed execution summary for Turn-1 workspace bootstrap."""
    shell = value.get('shell') or {}
    enabled = bool(shell.get('enabled'))
    command = shell.get('command')
    executable = shell.get('executable')
    if not executable and isinstance(command, list) and command and isinstance(command[0], str):
        executable = re.split(r'[\\/]', command[0])[-1]
    denial = error_view(shell.get('denial')) if shell.get('denial') else None
    compact_shell = {
        'enabled': enabled,
        'configured_enabled': bool(shell.get('configured_enabled', False)),
        'caller_permitted': bool(shell.get('caller_permitted', enabled)),
        'effective_ready': bool(shell.get('effective_ready', enabled)),
        'denial': denial,
    }
    if not enabled:
        return {'shell': compact_shell}
    compact_shell.update(
        executable=executable or 'sh',
        executable_available=bool(shell.get('executable_available', True)),
        max_timeout_seconds=shell.get('max_timeout_seconds', 86400),
        next=shell.get('next', 'shell_exec'),
    )
    result = {'shell': compact_shell}
    tools = value.get('tools')
    if isinstance(tools, dict) and tools:
        result['tools'] = {name: bool(path) for name, path in tools.items()}
    ssh = value.get('ssh')
    if isinstance(ssh, dict):
        result['ssh'] = {
            'enabled': bool(ssh.get('enabled')),
            'target': ssh.get('target', 'vps:<saved-binding-id>'),
        }
    return result


def node_label(identifier):
    return 'node-' + hashlib.sha256(str(identifier).encode()).hexdigest()[:12]


def error_view(value):
    """Remove account home prefixes from error metadata, retaining codes/details.

    This is deliberately not a generic path scrubber or a source/log filter.
    Arbitrary command output and explicit source reads can disclose host data.
    """
    if isinstance(value, str):
        return _HOME.sub('[account-home]', value)
    if isinstance(value, list):
        return [error_view(item) for item in value]
    if isinstance(value, dict):
        return {key: deepcopy(item) if key in _OPAQUE else error_view(item)
                for key, item in value.items()}
    return value


def _execution(value):
    result = {key: deepcopy(item) for key, item in value.items() if key in _EXECUTION}
    result['project_root'] = '.'
    shell = value.get('shell', {})
    result['shell'] = {key: deepcopy(item) for key, item in shell.items() if key in _SHELL}
    command = shell.get('command')
    if isinstance(command, list) and command and isinstance(command[0], str):
        result['shell']['executable'] = re.split(r'[\\/]', command[0])[-1]
    result['shell']['filesystem_scope'] = 'Execution account permissions; not restricted to the project directory.'
    if isinstance(value.get('tools'), dict):
        result['tools'] = {name: bool(path) for name, path in value['tools'].items()}
    result['note'] = ('Commands run on the workspace execution node with its account permissions. '
        'This is not an OS sandbox. File tools enforce their own project path rules. '
        'No automatic command backup or rollback. One-shot exec is noninteractive; '
        'use session for a persistent Shell or interactive PTY when locally enabled.')
    return result


def _view(value):
    if isinstance(value, list):
        return [_view(item) for item in value]
    if not isinstance(value, dict):
        return value
    if isinstance(value.get('shell'), dict) and ('platform' in value or 'execution_policy' in value):
        value = _execution(value)
    if 'project_root' in value:
        value['project_root'] = '.'
    if 'root' in value and ('alias' in value or 'project' in value or 'project_id' in value):
        if value['root'] is not None:
            value['root'] = '.'
    if 'device_name' in value:
        value['device_name'] = node_label(value['device_id']) if value.get('device_id') else 'execution-node'
    if 'exit_code' in value and 'output' in value:
        # These repeat the runner's host paths/launcher argv, not its outcome.
        for key in ('cwd', 'shell', 'command'):
            value.pop(key, None)
    if 'runtime' in value and 'source_verified' in value and isinstance(value['runtime'], dict):
        value['runtime'].pop('pid', None)
    if 'id' in value and 'tool' in value and 'state' in value:
        # Command/resource summaries are redundant host metadata. Original
        # arguments remain in the panel audit.
        summary = value.get('args_summary')
        if isinstance(summary, dict):
            value['args_summary'] = {key: item for key, item in summary.items()
                if key in {'project', 'task', 'target', 'timeout_seconds'}}
    devices = value.get('devices')
    if isinstance(devices, list):
        names = {}
        for device in devices:
            if not isinstance(device, dict) or 'id' not in device:
                continue
            label = node_label(device['id'])
            if isinstance(device.get('name'), str) and device['name']:
                names[device['name']] = label
            device['name'] = label
            for key in ('platform', 'hostname', 'python', 'roots'):
                device.pop(key, None)
        if names and isinstance(value.get('warnings'), list):
            pattern = re.compile('|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True)))
            value['warnings'] = [pattern.sub(lambda match: names[match[0]], item)
                                 if isinstance(item, str) else item for item in value['warnings']]
    if 'tasks' in value and isinstance(value['tasks'], list):
        for task in value['tasks']:
            if isinstance(task, dict) and 'name' in task:
                for key in ('command', 'environment_keys'):
                    task.pop(key, None)
    result = {}
    for key, item in value.items():
        if key in _OPAQUE:
            result[key] = item
        elif key == 'route' and isinstance(item,dict) and ('source_key' in item or 'view_hash' in item):
            # Source-lock keys and mapping hashes belong to Hub admission, not
            # routine model discovery. Device-source subpaths may be absolute.
            # Keep the executed action/runner receipt; never mutate its stored
            # route or rewrite any source, command output or call arguments.
            result[key] = {field:deepcopy(item[field]) for field in ('family','device_id') if field in item}
        elif key in {'route_context','_source_boundary','_original_source_boundary'}:
            continue
        elif key in {'error', 'errors', 'warnings', 'denial', 'transport_error', 'scan_error'}:
            result[key] = error_view(item)
        else:
            result[key] = _view(item)
    return result


def present(name, arguments, value):
    # Account identity is intentionally returned by the profile tool. VPS
    # connection identities likewise remain usable; only nested projects change.
    if name in {'get_profile', 'get_access_context', 'get_execution_options'}:
        return deepcopy(value)
    return _view(deepcopy(value))


def output_schema(name, schema):
    """Reflect the MCP projection without changing the internal Agent contract."""
    if name not in {'workspace', 'project_query'}:
        return deepcopy(schema)

    def visit(node):
        if isinstance(node, list):
            return [visit(child) for child in node]
        if not isinstance(node, dict):
            return node
        result = {key: visit(child) for key, child in node.items()}
        properties = result.get('properties')
        if isinstance(properties, dict):
            for key in _IDENTITY:
                properties.pop(key, None)
            def availability(tools):
                item = tools.get('additionalProperties', {})
                if isinstance(item, dict) and any(choice.get('type') == 'string' for choice in item.get('anyOf', [])):
                    tools['additionalProperties'] = {'type': 'boolean'}
                for choice in tools.get('anyOf', []):
                    availability(choice)
            availability(properties.get('tools', {}))
        if isinstance(result.get('required'), list):
            result['required'] = [key for key in result['required'] if key not in _IDENTITY]
        return result

    return visit(schema)
