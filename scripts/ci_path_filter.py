#!/usr/bin/env python3
"""Classify changed files into fast CI routing flags using stdlib + git only.

Fail-safe: if a diff base cannot be resolved, all code flags default to true so
tests are never silently skipped.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

DOCS_ONLY_PATTERNS = (
    'docs/*',
    'docs/**',
    'skills/*',
    'skills/**',
    '*.md',
    'LICENSE',
    'RELEASE.json',
    '.gitignore',
    '.gitattributes',
    '.github/pull_request_template.md',
    '.github/dependabot.yml',
)

WEB_PATTERNS = (
    'web/*',
    'web/**',
    '.prettierrc.json',
    'scripts/build_web_assets.py',
    'scripts/build_integration_assets.py',
    'tests/browser_support.py',
    'tests/conftest.py',
    'tests/test_*ui*.py',
    'tests/test_*browser*.py',
)

OIDC_PATTERNS = (
    'hub/iam*',
    'hub/oidc*',
    'hub/auth*',
    'hub/principal.py',
    'hub/http.py',
    'hub/app.py',
    'hub/schema.sql',
    'tests/fixtures/oidc-authentik/*',
    'tests/fixtures/oidc-authentik/**',
    'tests/test_oidc*.py',
    'tests/test_iam*.py',
    'tests/test_oauth*.py',
    'scripts/check_oidc_authentik.py',
    'requirements.txt',
    'requirements.in',
    'requirements-dev.txt',
    'requirements-dev.in',
)

WINDOWS_PATTERNS = (
    'agent/*',
    'agent/**',
    'shared/*',
    'shared/**',
    'deploy/*.ps1',
    'deploy/*.cmd',
    'codepier.ps1',
    'scripts/check_native_execution.py',
    'scripts/check_windows_*.py',
    'scripts/install_agent.py',
    'scripts/agent_lifecycle.py',
    'scripts/regression_platform.py',
    'tests/test_*windows*.py',
    'tests/test_local_transport.py',
    'tests/test_agent_local_transport.py',
    'requirements*.txt',
    'requirements*.in',
)

WINDOWS_SERVICE_PATTERNS = (
    'agent/service_watchdog.py',
    'scripts/install_agent.py',
    'scripts/agent_lifecycle.py',
    'scripts/check_windows_service.py',
    'deploy/*.ps1',
    'deploy/*.cmd',
)

DEPS_PATTERNS = (
    'requirements*.txt',
    'requirements*.in',
    'web/mcp-apps/package.json',
    'web/mcp-apps/package-lock.json',
    '.github/workflows/ci.yml',
)

DOCKER_PATTERNS = (
    'Dockerfile',
    '.dockerignore',
    'compose.yml',
    'deploy/*',
    'deploy/**',
    'hub/*',
    'hub/**',
    'shared/*',
    'shared/**',
    'agent/*',
    'agent/**',
    'web/*',
    'web/**',
    'scripts/*',
    'scripts/**',
    'requirements.txt',
    'requirements-agent.txt',
    'LICENSE',
    '.github/workflows/image.yml',
)


def _matches_any(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in patterns)


def classify_paths(
    paths: list[str] | None,
    *,
    event: str = '',
    ref_type: str = '',
    dispatch_mode: str = 'auto',
    pr_labels: list[str] | None = None,
) -> dict[str, bool]:
    labels = {label.strip().lower() for label in (pr_labels or []) if label.strip()}
    full_acceptance = (
        event == 'schedule'
        or ref_type == 'tag'
        or (event == 'workflow_dispatch' and dispatch_mode == 'full')
        or 'ci:full' in labels
    )
    if full_acceptance or paths is None:
        return {
            'full_acceptance': full_acceptance,
            'code_changed': True,
            'web_changed': True,
            'oidc_changed': True,
            'windows_changed': True,
            'windows_service_changed': True,
            'deps_changed': True,
            'docker_changed': True,
        }

    code_changed = any(not _matches_any(p, DOCS_ONLY_PATTERNS) for p in paths)
    web_changed = any(_matches_any(p, WEB_PATTERNS) for p in paths)
    oidc_changed = any(_matches_any(p, OIDC_PATTERNS) for p in paths)
    windows_changed = any(_matches_any(p, WINDOWS_PATTERNS) for p in paths)
    windows_service_changed = any(_matches_any(p, WINDOWS_SERVICE_PATTERNS) for p in paths)
    deps_changed = any(_matches_any(p, DEPS_PATTERNS) for p in paths)
    docker_changed = any(_matches_any(p, DOCKER_PATTERNS) for p in paths)

    return {
        'full_acceptance': False,
        'code_changed': code_changed,
        'web_changed': web_changed,
        'oidc_changed': oidc_changed,
        'windows_changed': windows_changed,
        'windows_service_changed': windows_service_changed,
        'deps_changed': deps_changed,
        'docker_changed': docker_changed,
    }


def detect_changed_paths(root: Path, *, event: str, before: str = '') -> list[str] | None:
    """Resolve changed file paths for the triggering event; return None to fail safe.

    Uses ``--no-renames`` so a rename from code to docs (e.g. ``hub/a.py`` ->
    ``docs/a.md``) reports both the deleted code path and the added docs path.
    Never falls back to ``HEAD^..HEAD`` when the event's diff base is unavailable,
    because multi-commit pushes could otherwise hide earlier code commits behind
    a final docs-only commit.
    """
    def run_git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(['git', *args], cwd=root, capture_output=True, text=True, timeout=30)

    def diff_paths(base: str, head: str = 'HEAD') -> list[str] | None:
        diff = run_git('diff', '--no-renames', '--name-only', '-z', base, head)
        if diff.returncode != 0:
            return None
        return [entry for entry in diff.stdout.split('\0') if entry]

    if event == 'pull_request':
        # GitHub Actions checks out a synthetic merge commit whose first parent
        # is the PR base commit and second parent is the PR head.
        if run_git('rev-parse', '--verify', '-q', 'HEAD^2').returncode != 0:
            return None
        return diff_paths('HEAD^1', 'HEAD')

    if event == 'push':
        if not before or all(ch == '0' for ch in before):
            return None
        if run_git('cat-file', '-e', f'{before}^{{commit}}').returncode != 0:
            fetched = run_git('fetch', '--no-tags', '--depth=1', 'origin', before)
            if fetched.returncode != 0:
                return None
        return diff_paths(before, 'HEAD')

    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--event', default=os.getenv('GITHUB_EVENT_NAME', ''))
    parser.add_argument('--ref-type', default=os.getenv('GITHUB_REF_TYPE', ''))
    parser.add_argument('--before', default='')
    parser.add_argument('--dispatch-mode', default='auto')
    parser.add_argument('--pr-labels', default='')
    parser.add_argument('--github-output', type=Path, default=None)
    args = parser.parse_args()

    labels = [item for item in args.pr_labels.split(',') if item.strip()]
    changed = detect_changed_paths(ROOT, event=args.event, before=args.before)
    flags = classify_paths(
        changed,
        event=args.event,
        ref_type=args.ref_type,
        dispatch_mode=args.dispatch_mode,
        pr_labels=labels,
    )
    payload = {'changed_count': len(changed) if changed is not None else -1, 'flags': flags}
    print(json.dumps(payload, indent=2), flush=True)

    output_path = args.github_output or (Path(os.environ['GITHUB_OUTPUT']) if os.getenv('GITHUB_OUTPUT') else None)
    if output_path is not None:
        with output_path.open('a', encoding='utf-8') as stream:
            for key, value in flags.items():
                stream.write(f'{key}={"true" if value else "false"}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
