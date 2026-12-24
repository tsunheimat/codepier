"""Mechanical architecture, hygiene, and contract invariants.

Fast static/introspection guards enforcing module DAG boundaries, Admin MCP to
FastAPI route parity, SQLite DB-worker isolation, WebUI v3 static hygiene,
personal-path cleanliness, and AGENTS.md path validity.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re

from hub.admin_mcp_catalog import ADMIN_TOOLS_CATALOG
from hub.app import create_app
from scripts.release_policy import check_public_links
from shared.session_contracts import (
    SESSION_CONTROL_OPERATIONS,
    SESSION_READONLY_OPERATIONS,
    SESSION_TERMINAL_OPERATIONS,
)

BASE = Path(__file__).resolve().parents[1]

HTTP_ROUTE_DECORATORS = frozenset({
    'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'api_route', 'websocket',
})
DIRECT_STORE_ATTRS = frozenset({'db', 'one', 'all', 'execute', 'transaction'})

LOCALSTORAGE_ALLOWLIST = frozenset({
    'web/src/core/preferences.ts',
    'web/src/theme-init.ts',
})

SYNTHETIC_PATH_ALLOWLIST = frozenset({
    'me', 'test', 'alice', 'bob', 'user', 'example', 'private-account',
    'a', 'b', 'data', 'shared', 'storage', 'pool', 'projects', 'tmp',
    'YOUR_USER',
})
PERSONAL_PATH_RE = re.compile(r'(?<![A-Za-z0-9_.-])/(?:home|Users|mnt)/([A-Za-z0-9._-]+)')
PERSONAL_PATH_SCAN_DIRS = (
    'agent', 'hub', 'shared', 'scripts', 'tests', 'deploy', '.github', 'web/src', 'web/mcp-apps',
)
PERSONAL_PATH_TEXT_SUFFIXES = frozenset({
    '.py', '.ts', '.tsx', '.js', '.mjs', '.cjs', '.sh', '.ps1',
    '.yml', '.yaml', '.toml', '.json', '.sql', '.html', '.css',
})

REPO_PATH_PREFIXES = ('hub/', 'agent/', 'shared/', 'web/', 'scripts/', 'tests/')
BACKTICK_SPAN_RE = re.compile(r'`([^`\n]+)`')
REPO_PATH_TOKEN_RE = re.compile(
    r'(?:^|[\s(\["\'])((?:hub|agent|shared|web|scripts|tests)/[A-Za-z0-9_./*?{}-]+)'
)


def _iter_python_imports(tree: ast.AST) -> list[tuple[int, str]]:
    """Return (lineno, target) pairs for every import statement in an AST."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            prefix = '.' * node.level
            module = node.module or ''
            if module:
                found.append((node.lineno, prefix + module))
            for alias in node.names:
                if module:
                    found.append((node.lineno, f'{prefix}{module}.{alias.name}'))
                else:
                    found.append((node.lineno, f'{prefix}{alias.name}'))
    return found


def test_shared_never_imports_hub_or_agent():
    violations: list[str] = []
    for path in sorted((BASE / 'shared').rglob('*.py')):
        rel = path.relative_to(BASE).as_posix()
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=rel)
        for lineno, target in _iter_python_imports(tree):
            top = target.lstrip('.').split('.', 1)[0]
            if top in {'hub', 'agent'}:
                violations.append(f'{rel}:{lineno} imports {target}')
    assert not violations, 'shared/ must not import hub or agent:\n' + '\n'.join(violations)


def test_hub_principal_never_imports_hub_runtime():
    path = BASE / 'hub' / 'principal.py'
    tree = ast.parse(path.read_text(encoding='utf-8'), filename='hub/principal.py')
    violations: list[str] = []
    for lineno, target in _iter_python_imports(tree):
        if (
            target == 'hub.runtime'
            or target.startswith('hub.runtime.')
            or target == '.runtime'
            or target.startswith('.runtime.')
        ):
            violations.append(f'hub/principal.py:{lineno} imports {target}')
    assert not violations, 'hub/principal.py must not import hub.runtime:\n' + '\n'.join(violations)


def _unwrap_fastapi_routes(routes, prefix: str = '') -> list[tuple[str, str]]:
    """Recursively unwrap FastAPI routes including _IncludedRouter wrappers."""
    discovered: list[tuple[str, str]] = []
    for route in routes:
        if hasattr(route, 'original_router') and hasattr(route, 'include_context'):
            ctx_prefix = getattr(route.include_context, 'prefix', '') or ''
            discovered.extend(_unwrap_fastapi_routes(route.original_router.routes, prefix + ctx_prefix))
        elif hasattr(route, 'routes') and not hasattr(route, 'methods'):
            sub_prefix = getattr(route, 'path', '') or ''
            discovered.extend(_unwrap_fastapi_routes(route.routes, prefix + sub_prefix))
        elif hasattr(route, 'methods') and hasattr(route, 'path'):
            full_path = prefix + route.path
            for method in route.methods:
                discovered.append((method, full_path))
    return discovered


def _normalize_route_path(path: str) -> str:
    return re.sub(r'\{[^}]+\}', '{}', path)


def test_admin_mcp_catalog_matches_live_fastapi_routes(tmp_path):
    app = create_app(str(tmp_path / 'hub-data'))
    try:
        live_routes = _unwrap_fastapi_routes(app.routes)
    finally:
        app.state.store.close()
    assert len(live_routes) > 50, f'Expected unwrapped routes, got only {len(live_routes)}'
    live_normalized = {(method, _normalize_route_path(path)) for method, path in live_routes}

    missing: list[str] = []
    checked = 0
    for tool_name, spec in ADMIN_TOOLS_CATALOG.items():
        for action_name, action in spec.actions.items():
            if action.method == 'LOCAL':
                continue
            candidate_paths = [action.path]
            if action.alt_path:
                candidate_paths.append(action.alt_path)
            for candidate in candidate_paths:
                checked += 1
                if (action.method, _normalize_route_path(candidate)) not in live_normalized:
                    missing.append(f'{tool_name}.{action_name}: {action.method} {candidate}')
    assert checked > 100
    assert not missing, 'Admin MCP catalog entries missing from live FastAPI routes:\n' + '\n'.join(missing)


def _is_fastapi_route_decorator(decorator: ast.expr) -> bool:
    return (
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in HTTP_ROUTE_DECORATORS
    )


def _find_direct_store_accesses_in_async_routes(source: str, filename: str = '<memory>') -> list[tuple[str, int, str]]:
    """Find direct store.{db,one,all,execute,transaction} uses in async route bodies.

    Nested closures (def/async def/lambda) are skipped because handlers pass
    sync closures into store.run(...) / run_db(...) to execute on the DB worker.
    """
    tree = ast.parse(source, filename=filename)
    violations: list[tuple[str, int, str]] = []

    def walk_body(node: ast.AST, root: ast.AsyncFunctionDef) -> None:
        if node is not root and isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef),
        ):
            return
        if isinstance(node, ast.Attribute) and node.attr in DIRECT_STORE_ATTRS:
            owner = node.value
            if (
                (isinstance(owner, ast.Name) and owner.id == 'store')
                or (isinstance(owner, ast.Attribute) and owner.attr == 'store')
            ):
                violations.append((root.name, node.lineno, ast.unparse(node)))
        for child in ast.iter_child_nodes(node):
            walk_body(child, root)

    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and any(
            _is_fastapi_route_decorator(dec) for dec in node.decorator_list
        ):
            walk_body(node, node)
    return violations


def test_async_fastapi_routes_respect_sqlite_db_worker_boundary():
    violations: list[str] = []
    for path in sorted((BASE / 'hub').rglob('*.py')):
        rel = path.relative_to(BASE).as_posix()
        for fn_name, lineno, expr in _find_direct_store_accesses_in_async_routes(
            path.read_text(encoding='utf-8'), rel,
        ):
            violations.append(f'{rel}:{lineno} in async route {fn_name}: {expr}')
    assert not violations, (
        'Async FastAPI routes must offload SQLite work via store.run(...) or @database_endpoint:\n'
        + '\n'.join(violations)
    )


def test_db_worker_ast_detector_catches_direct_and_allows_nested_closures():
    sample = '''
@router.get("/bad")
async def bad_route():
    return store.one("SELECT 1")

@router.get("/bad-attr")
async def bad_attr_route(ctx):
    return ctx.store.execute("DELETE FROM t")

@router.get("/good")
async def good_route():
    def work():
        return store.one("SELECT 1")
    return await store.run(work)
'''
    found = _find_direct_store_accesses_in_async_routes(sample)
    assert [(name, expr) for name, _, expr in found] == [
        ('bad_route', 'store.one'),
        ('bad_attr_route', 'ctx.store.execute'),
    ]


def test_webui_v3_static_hygiene():
    web_src = BASE / 'web' / 'src'
    assert web_src.is_dir()
    localstorage_violations: list[str] = []
    danger_violations: list[str] = []
    iam_space_violations: list[str] = []
    for path in sorted(web_src.rglob('*')):
        if not path.is_file() or path.suffix not in {'.ts', '.tsx', '.js', '.jsx'}:
            continue
        rel = path.relative_to(BASE).as_posix()
        text = path.read_text(encoding='utf-8')
        if re.search(r'\blocalStorage\b', text) and rel not in LOCALSTORAGE_ALLOWLIST:
            localstorage_violations.append(rel)
        if 'dangerouslySetInnerHTML' in text:
            danger_violations.append(rel)
        if '#iam-active-space' in text:
            iam_space_violations.append(rel)
    assert not localstorage_violations, f'Unexpected localStorage usage outside allowlist: {localstorage_violations}'
    assert not danger_violations, f'dangerouslySetInnerHTML is forbidden in WebUI v3: {danger_violations}'
    assert not iam_space_violations, f'Retired #iam-active-space selector found: {iam_space_violations}'


def _find_personal_paths(text: str) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in PERSONAL_PATH_RE.finditer(line):
            segment = match.group(1)
            if segment not in SYNTHETIC_PATH_ALLOWLIST:
                hits.append((lineno, match.group(0)))
    return hits


PERSONAL_PATH_EXCLUDED_DIRS = frozenset({
    '.git', '.venv', '.venv-compat', '.work', 'node_modules', '__pycache__',
    '.mypy_cache', '.pytest_cache', '.ruff_cache', 'dist', 'build',
})


def _iter_repo_markdown_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for path in sorted(root.rglob('*.md')):
        rel = path.relative_to(root)
        if any(part in PERSONAL_PATH_EXCLUDED_DIRS or part.startswith('.venv') for part in rel.parts):
            continue
        if rel.parts[:2] == ('docs', 'evidence'):
            continue
        if path.is_file():
            found.append(path)
    return found


def test_no_hardcoded_personal_paths_in_code_or_tests():
    violations: list[str] = []
    for dirname in PERSONAL_PATH_SCAN_DIRS:
        root = BASE / dirname
        if not root.exists():
            continue
        for path in sorted(root.rglob('*')):
            if (
                not path.is_file()
                or 'node_modules' in path.parts
                or '__pycache__' in path.parts
                or path.suffix not in PERSONAL_PATH_TEXT_SUFFIXES
            ):
                continue
            rel = path.relative_to(BASE).as_posix()
            text = path.read_text(encoding='utf-8', errors='replace')
            for lineno, found in _find_personal_paths(text):
                violations.append(f'{rel}:{lineno}: {found}')
    for path in _iter_repo_markdown_files(BASE):
        rel = path.relative_to(BASE).as_posix()
        text = path.read_text(encoding='utf-8', errors='replace')
        for lineno, found in _find_personal_paths(text):
            violations.append(f'{rel}:{lineno}: {found}')
    assert not violations, 'Hardcoded personal/host paths detected:\n' + '\n'.join(violations)


def test_personal_path_detector_handles_allowlist_and_non_allowlisted_paths():
    clean = 'root = "/home/alice/projects"\nalt = "/Users/private-account/a"\npool = "/mnt/shared/data"\n'
    assert _find_personal_paths(clean) == []
    sample_mnt = '/' + 'mnt/' + 'workstation-share'
    sample_home = '/' + 'home/' + 'developer'
    sample_user = '/' + 'Users/' + 'jdoe'
    bad = (
        f'a = "{sample_mnt}/repo"\n'
        f'b = "{sample_home}/dev"\n'
        f'c = "{sample_user}/secret"\n'
    )
    found = _find_personal_paths(bad)
    assert any(sample_mnt in item for _, item in found)
    assert any(sample_home in item for _, item in found)
    assert any(sample_user in item for _, item in found)


def _extract_backticked_repo_paths(markdown: str) -> list[str]:
    paths: list[str] = []
    for span in BACKTICK_SPAN_RE.findall(markdown):
        for match in REPO_PATH_TOKEN_RE.finditer(span):
            raw = match.group(1)
            # Strip ::symbol or :line[-line] suffixes and trailing punctuation.
            cleaned = raw.split('::', 1)[0].split(':', 1)[0].rstrip('.,;:')
            if cleaned and cleaned not in paths:
                paths.append(cleaned)
    return paths


def _missing_repo_paths(root: Path, markdown: str) -> list[str]:
    missing: list[str] = []
    for rel in _extract_backticked_repo_paths(markdown):
        if any(ch in rel for ch in '*?['):
            if not any(root.glob(rel)):
                missing.append(rel)
        elif '{' in rel and '}' in rel:
            # Brace-expanded notation such as hub/{a,b}.py
            prefix, rest = rel.split('{', 1)
            body, suffix = rest.split('}', 1)
            for option in body.split(','):
                candidate = prefix + option.strip() + suffix
                if not (root / candidate).exists():
                    missing.append(candidate)
        else:
            if not (root / rel).exists():
                missing.append(rel)
    return missing


def test_active_markdown_backticked_repo_paths_and_links_exist():
    md_files = _iter_repo_markdown_files(BASE)
    assert any(p.relative_to(BASE).as_posix() == 'AGENTS.md' for p in md_files)
    all_repo_files = {
        p.relative_to(BASE).as_posix()
        for p in BASE.rglob('*')
        if p.is_file()
        and not any(part in PERSONAL_PATH_EXCLUDED_DIRS or part.startswith('.venv') for part in p.relative_to(BASE).parts)
    }
    check_public_links(BASE, all_repo_files)

    missing_by_file: list[str] = []
    for path in md_files:
        rel = path.relative_to(BASE).as_posix()
        if rel == 'CHANGELOG.md':
            continue
        missing = _missing_repo_paths(BASE, path.read_text(encoding='utf-8'))
        for item in missing:
            missing_by_file.append(f'{rel}: {item}')
    assert not missing_by_file, 'Active markdown files reference non-existent repository paths:\n' + '\n'.join(missing_by_file)


def test_agents_md_path_hygiene_detector(tmp_path):
    (tmp_path / 'hub').mkdir()
    (tmp_path / 'hub' / 'app.py').write_text('# ok\n', encoding='utf-8')
    doc = 'See `hub/app.py:12`, `hub/app.py::create_app`, and `hub/deleted_module.py`.'
    assert _missing_repo_paths(tmp_path, doc) == ['hub/deleted_module.py']


def test_release_json_referenced_paths_exist():
    data = json.loads((BASE / 'RELEASE.json').read_text(encoding='utf-8'))
    assert 'release_notes' in data
    for key in ('release_notes', 'release_checklist'):
        if key in data:
            target = BASE / str(data[key])
            assert target.is_file(), f'RELEASE.json {key!r} points to missing file: {data[key]}'


def test_session_operation_sets_are_canonical_and_shared():
    assert SESSION_READONLY_OPERATIONS < SESSION_TERMINAL_OPERATIONS < SESSION_CONTROL_OPERATIONS
    routing_src = (BASE / 'hub' / 'project_routing.py').read_text(encoding='utf-8')
    sessions_src = (BASE / 'hub' / 'execution_sessions.py').read_text(encoding='utf-8')
    assert 'SESSION_CONTROL_OPERATIONS' in routing_src
    assert 'SESSION_TERMINAL_OPERATIONS' in sessions_src
    assert "{'read','status','close','signal'}" not in routing_src
    assert "{'read','status','close'}" not in sessions_src
