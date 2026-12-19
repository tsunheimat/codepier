"""Tests for deterministic CI path filtering, git diff fail-safes, and tier routing."""
from __future__ import annotations

from pathlib import Path
import subprocess

from scripts.ci_path_filter import classify_paths, detect_changed_paths


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ['git', *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q')
    _git(repo, 'config', 'user.name', 'CI Fixture')
    _git(repo, 'config', 'user.email', 'ci@example.invalid')
    _git(repo, 'config', 'commit.gpgsign', 'false')
    (repo / 'hub').mkdir()
    (repo / 'docs').mkdir()
    (repo / 'hub/app.py').write_text('value = 1\n', encoding='utf-8')
    (repo / 'README.md').write_text('# CodePier\n', encoding='utf-8')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'initial')
    return repo


def test_docs_only_change_skips_heavy_code_tiers():
    flags = classify_paths(['README.md', 'docs/DEVELOPMENT.md', 'skills/review-and-verify/SKILL.md'], event='pull_request')
    assert flags['full_acceptance'] is False
    assert flags['code_changed'] is False
    assert flags['web_changed'] is False
    assert flags['oidc_changed'] is False
    assert flags['windows_changed'] is False
    assert flags['docker_changed'] is False


def test_web_only_change_enables_code_and_web_not_oidc_or_windows():
    flags = classify_paths(['web/app.js', 'web/styles.css'], event='pull_request')
    assert flags['code_changed'] is True
    assert flags['web_changed'] is True
    assert flags['docker_changed'] is True
    assert flags['oidc_changed'] is False
    assert flags['windows_changed'] is False


def test_oidc_change_enables_oidc_acceptance():
    flags = classify_paths(['hub/oidc.py'], event='pull_request')
    assert flags['code_changed'] is True
    assert flags['oidc_changed'] is True
    assert flags['web_changed'] is False


def test_windows_service_change_triggers_windows_and_service_recovery():
    flags = classify_paths(['agent/service_watchdog.py'], event='pull_request')
    assert flags['windows_changed'] is True
    assert flags['windows_service_changed'] is True


def test_schedule_tag_dispatch_and_label_trigger_full_acceptance():
    for kwargs in (
        {'event': 'schedule'},
        {'event': 'push', 'ref_type': 'tag'},
        {'event': 'workflow_dispatch', 'dispatch_mode': 'full'},
        {'event': 'pull_request', 'pr_labels': ['ci:full']},
    ):
        flags = classify_paths(['README.md'], **kwargs)
        assert flags['full_acceptance'] is True
        assert flags['code_changed'] is True


def test_missing_diff_fails_safe_to_running_code_checks():
    flags = classify_paths(None, event='pull_request')
    assert flags['full_acceptance'] is False
    assert flags['code_changed'] is True
    assert flags['web_changed'] is True
    assert flags['oidc_changed'] is True
    assert flags['windows_changed'] is True


def test_unavailable_push_base_never_falls_back_to_last_commit_only(tmp_path):
    """CI-02: Multi-commit push with unavailable base must not inspect only final README commit."""
    repo = _init_repo(tmp_path)
    (repo / 'hub/app.py').write_text('value = 2\n', encoding='utf-8')
    _git(repo, 'add', 'hub/app.py')
    _git(repo, 'commit', '-qm', 'code change')
    (repo / 'README.md').write_text('# CodePier updated\n', encoding='utf-8')
    _git(repo, 'add', 'README.md')
    _git(repo, 'commit', '-qm', 'docs follow-up')

    missing_sha = 'deadbeef' * 5
    assert detect_changed_paths(repo, event='push', before=missing_sha) is None
    assert detect_changed_paths(repo, event='push', before='0' * 40) is None
    assert detect_changed_paths(repo, event='push', before='') is None

    flags = classify_paths(detect_changed_paths(repo, event='push', before=missing_sha), event='push')
    assert flags['code_changed'] is True
    assert flags['docker_changed'] is True


def test_rename_from_python_to_markdown_keeps_code_change_visible(tmp_path):
    """CI-02: Renaming a Python file to Markdown must report both sides of the rename."""
    repo = _init_repo(tmp_path)
    before = _git(repo, 'rev-parse', 'HEAD')
    (repo / 'hub/legacy.py').write_text('"""Exact same content moved to docs."""\n' * 10, encoding='utf-8')
    _git(repo, 'add', 'hub/legacy.py')
    _git(repo, 'commit', '-qm', 'add legacy module')
    before = _git(repo, 'rev-parse', 'HEAD')

    _git(repo, 'mv', 'hub/legacy.py', 'docs/legacy.md')
    _git(repo, 'commit', '-qm', 'rename python module to markdown')

    paths = detect_changed_paths(repo, event='push', before=before)
    assert paths is not None
    assert 'hub/legacy.py' in paths
    assert 'docs/legacy.md' in paths
    flags = classify_paths(paths, event='push')
    assert flags['code_changed'] is True
    assert flags['docker_changed'] is True


def test_pull_request_diff_requires_merge_parent_and_handles_renames(tmp_path):
    repo = _init_repo(tmp_path)
    # Non-merge commit fails safe to None for pull_request event.
    assert detect_changed_paths(repo, event='pull_request') is None

    _git(repo, 'checkout', '-qb', 'feature')
    _git(repo, 'mv', 'hub/app.py', 'docs/app.md')
    _git(repo, 'commit', '-qm', 'rename app to docs')
    _git(repo, 'checkout', '-q', '-')
    _git(repo, 'merge', '--no-ff', '-qm', 'synthetic PR merge', 'feature')

    paths = detect_changed_paths(repo, event='pull_request')
    assert paths is not None
    assert 'hub/app.py' in paths and 'docs/app.md' in paths
    assert classify_paths(paths, event='pull_request')['code_changed'] is True
