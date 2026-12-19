#!/usr/bin/env python3
"""Fail-closed release gate: verify full CodePier CI passed for an exact commit.

Used by `.github/workflows/image.yml` before publishing version tags (`v*.*.*`)
to GHCR so a version tag can never publish ahead of full cross-platform CI.
Standard library only so it runs on the host Python without installing `.venv`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

REQUIRED_FULL_CI_JOBS = frozenset({
    'Preflight lint, assets, release check & routing',
    'Windows core, bootstrap and background recovery',
    'Regression ubuntu-24.04 shard 0 of 4',
    'Regression ubuntu-24.04 shard 1 of 4',
    'Regression ubuntu-24.04 shard 2 of 4',
    'Regression ubuntu-24.04 shard 3 of 4',
    'Regression macos-15 shard 0 of 4',
    'Regression macos-15 shard 1 of 4',
    'Regression macos-15 shard 2 of 4',
    'Regression macos-15 shard 3 of 4',
    'Complete evidence ubuntu-24.04',
    'Complete evidence macos-15',
    'Real Authentik OIDC acceptance',
    'CI Gate',
})


def _api_get(url: str, token: str) -> dict:
    headers = {
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'codepier-tag-ci-gate',
    }
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode('utf-8'))


def run_satisfies_full_ci(
    run: dict,
    jobs: list[dict],
    *,
    expected_sha: str,
    required_jobs: frozenset[str] = REQUIRED_FULL_CI_JOBS,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if run.get('head_sha') != expected_sha:
        reasons.append(f"head_sha mismatch: {run.get('head_sha')!r} != {expected_sha!r}")
    if run.get('status') != 'completed' or run.get('conclusion') != 'success':
        reasons.append(f"run not successful: status={run.get('status')!r}, conclusion={run.get('conclusion')!r}")

    by_name: dict[str, list[dict]] = {}
    for job in jobs:
        name = str(job.get('name') or '')
        by_name.setdefault(name, []).append(job)
        conclusion = job.get('conclusion')
        if job.get('status') != 'completed' or conclusion not in {'success', 'skipped'}:
            reasons.append(f"job {name!r} did not pass (status={job.get('status')!r}, conclusion={conclusion!r})")

    missing = []
    not_succeeded = []
    for required in sorted(required_jobs):
        matches = by_name.get(required, [])
        if not matches:
            missing.append(required)
        elif not any(j.get('status') == 'completed' and j.get('conclusion') == 'success' for j in matches):
            conclusions = [j.get('conclusion') for j in matches]
            not_succeeded.append(f'{required} ({conclusions})')

    if missing:
        reasons.append('missing required full-CI jobs: ' + ', '.join(missing))
    if not_succeeded:
        reasons.append('required full-CI jobs did not succeed: ' + ', '.join(not_succeeded))

    return (not reasons), reasons


def verify_tag_ci(
    *,
    repo: str,
    sha: str,
    workflow: str = 'ci.yml',
    api_url: str = 'https://api.github.com',
    token: str = '',
    fetcher=_api_get,
) -> dict:
    if not re.fullmatch(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+', repo):
        raise ValueError(f'Invalid repository slug: {repo!r}')
    if not re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', sha):
        raise ValueError(f'Invalid commit SHA: {sha!r}')

    base = api_url.rstrip('/')
    wf_encoded = urllib.parse.quote(workflow, safe='')
    runs_url = f'{base}/repos/{repo}/actions/workflows/{wf_encoded}/runs?head_sha={sha}&per_page=100'
    runs_payload = fetcher(runs_url, token)
    runs = runs_payload.get('workflow_runs', []) if isinstance(runs_payload, dict) else []

    in_progress = []
    checked = []
    for run in runs:
        if run.get('head_sha') != sha:
            continue
        run_id = run.get('id')
        status = run.get('status')
        conclusion = run.get('conclusion')
        if status != 'completed':
            in_progress.append({'id': run_id, 'status': status, 'html_url': run.get('html_url')})
            continue
        if conclusion != 'success':
            checked.append({'id': run_id, 'conclusion': conclusion, 'reasons': ['workflow run did not succeed']})
            continue

        jobs: list[dict] = []
        page = 1
        while True:
            jobs_url = f'{base}/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100&page={page}'
            jobs_payload = fetcher(jobs_url, token)
            batch = jobs_payload.get('jobs', []) if isinstance(jobs_payload, dict) else []
            jobs.extend(batch)
            if len(batch) < 100:
                break
            page += 1

        ok, reasons = run_satisfies_full_ci(run, jobs, expected_sha=sha)
        if ok:
            return {
                'verified': True,
                'repo': repo,
                'sha': sha,
                'workflow': workflow,
                'run_id': run_id,
                'html_url': run.get('html_url'),
                'required_jobs': len(REQUIRED_FULL_CI_JOBS),
            }
        checked.append({'id': run_id, 'conclusion': conclusion, 'reasons': reasons})

    return {
        'verified': False,
        'repo': repo,
        'sha': sha,
        'workflow': workflow,
        'in_progress_runs': in_progress,
        'checked_completed_runs': checked,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', default=os.getenv('GITHUB_REPOSITORY', ''))
    parser.add_argument('--sha', default=os.getenv('GITHUB_SHA', ''))
    parser.add_argument('--workflow', default='ci.yml')
    parser.add_argument('--api-url', default=os.getenv('GITHUB_API_URL', 'https://api.github.com'))
    parser.add_argument('--token-env', default='GITHUB_TOKEN')
    args = parser.parse_args()

    token = os.getenv(args.token_env, '')
    try:
        result = verify_tag_ci(
            repo=args.repo,
            sha=args.sha,
            workflow=args.workflow,
            api_url=args.api_url,
            token=token,
        )
    except (ValueError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f'::error::Failed to verify full CodePier CI for commit {args.sha}: {exc}', file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2), flush=True)
    if not result['verified']:
        print(
            f'::error::Refusing to publish version tag for commit {args.sha}: '
            f'no completed passing full CodePier CI run (all Linux/macOS/Windows/OIDC acceptance jobs) '
            f'was found for this exact commit. Wait for full CodePier CI to succeed and rerun.',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
