"""Tests for version-tag full-CI gate and CI/image workflow safety invariants."""
from __future__ import annotations

from pathlib import Path
import yaml

from scripts.check_tag_ci_gate import REQUIRED_FULL_CI_JOBS, run_satisfies_full_ci, verify_tag_ci

ROOT = Path(__file__).resolve().parents[1]


def _full_ci_jobs(override: dict[str, tuple[str, str]] | None = None) -> list[dict]:
    overrides = override or {}
    jobs = []
    for name in sorted(REQUIRED_FULL_CI_JOBS):
        status, conclusion = overrides.get(name, ('completed', 'success'))
        jobs.append({'name': name, 'status': status, 'conclusion': conclusion})
    return jobs


def test_tag_ci_gate_accepts_exact_commit_passing_full_ci():
    sha = 'a' * 40
    run = {'id': 101, 'head_sha': sha, 'status': 'completed', 'conclusion': 'success', 'html_url': 'https://example/runs/101'}
    ok, reasons = run_satisfies_full_ci(run, _full_ci_jobs(), expected_sha=sha)
    assert ok is True and reasons == []

    def fetcher(url, token):
        if '/runs?' in url:
            return {'workflow_runs': [run]}
        return {'jobs': _full_ci_jobs()}

    result = verify_tag_ci(repo='owner/codepier', sha=sha, fetcher=fetcher)
    assert result['verified'] is True and result['run_id'] == 101


def test_tag_ci_gate_rejects_fast_tier_run_where_full_jobs_were_skipped():
    sha = 'b' * 40
    run = {'id': 202, 'head_sha': sha, 'status': 'completed', 'conclusion': 'success'}
    fast_jobs = _full_ci_jobs({
        'Windows core, bootstrap and background recovery': ('completed', 'skipped'),
        'Complete evidence ubuntu-24.04': ('completed', 'skipped'),
        'Complete evidence macos-15': ('completed', 'skipped'),
    })
    ok, reasons = run_satisfies_full_ci(run, fast_jobs, expected_sha=sha)
    assert ok is False
    assert any('did not succeed' in r for r in reasons)

    def fetcher(url, token):
        return {'workflow_runs': [run]} if '/runs?' in url else {'jobs': fast_jobs}

    result = verify_tag_ci(repo='owner/codepier', sha=sha, fetcher=fetcher)
    assert result['verified'] is False


def test_tag_ci_gate_rejects_in_progress_or_wrong_sha_runs():
    sha = 'c' * 40
    runs = [
        {'id': 301, 'head_sha': 'd' * 40, 'status': 'completed', 'conclusion': 'success'},
        {'id': 302, 'head_sha': sha, 'status': 'in_progress', 'conclusion': None, 'html_url': 'https://example/runs/302'},
    ]
    result = verify_tag_ci(
        repo='owner/codepier',
        sha=sha,
        fetcher=lambda url, token: {'workflow_runs': runs},
    )
    assert result['verified'] is False
    assert [r['id'] for r in result['in_progress_runs']] == [302]


def test_required_full_ci_job_names_match_ci_workflow_definition():
    ci = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8'))
    jobs = ci['jobs']
    declared: set[str] = set()
    for job in jobs.values():
        name = job.get('name', '')
        matrix = job.get('strategy', {}).get('matrix', {})
        if '${{ matrix.os }}' in name and '${{ matrix.shard }}' in name:
            for os_name in matrix['os']:
                for shard in matrix['shard']:
                    declared.add(name.replace('${{ matrix.os }}', str(os_name)).replace('${{ matrix.shard }}', str(shard)))
        elif '${{ matrix.os }}' in name:
            for os_name in matrix['os']:
                declared.add(name.replace('${{ matrix.os }}', str(os_name)))
        else:
            declared.add(name)
    assert REQUIRED_FULL_CI_JOBS <= declared


def test_ci_workflow_invariants_for_review_fixes():
    """Verify CI-01, CI-05, CI-06 in .github/workflows/ci.yml."""
    ci_text = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    ci = yaml.safe_load(ci_text)
    on_block = ci.get('on') or ci.get(True)

    # CI-06: PR trigger includes 'labeled' so adding ci:full starts a run.
    assert 'labeled' in on_block['pull_request']['types']

    # CI-05: Full runs (schedule/tag/dispatch full) use a separate concurrency group from main pushes.
    conc_group = str(ci['concurrency']['group'])
    assert 'full-' in conc_group and 'schedule' in conc_group and 'noop-label-' in conc_group

    # CI-01: Dependency advisories must not run on docs-only pushes where .venv was skipped.
    preflight_steps = {step.get('name', ''): step for step in ci['jobs']['preflight']['steps']}
    audit_step = next(v for k, v in preflight_steps.items() if k.startswith('Dependency advisories'))
    audit_if = str(audit_step['if'])
    assert 'code_changed' in audit_if and 'web_changed' in audit_if


def test_image_workflow_invariants_for_tag_gate_and_multiarch():
    """Verify CI-03 and CI-04 in .github/workflows/image.yml."""
    image_text = (ROOT / '.github/workflows/image.yml').read_text(encoding='utf-8')
    image = yaml.safe_load(image_text)

    # CI-03: Both candidate and merge have actions: read and invoke check_tag_ci_gate.py on tags.
    assert image['jobs']['candidate']['permissions']['actions'] == 'read'
    assert image['jobs']['merge']['permissions']['actions'] == 'read'
    assert image_text.count('scripts/check_tag_ci_gate.py') >= 2

    # CI-04: Explicit per-arch digest artifacts with 14-day retention and explicit platform checks.
    assert 'retention-days: 14' in image_text
    assert 'retention-days: 1\n' not in image_text
    assert 'name: digests-amd64-${{ github.run_id }}' in image_text
    assert 'name: digests-arm64-${{ github.run_id }}' in image_text
    assert 'pattern: digests-*' not in image_text
    assert "('linux', 'amd64'), ('linux', 'arm64')" in image_text
