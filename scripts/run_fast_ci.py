#!/usr/bin/env python3
"""Zero-dependency parallel pytest runner for fast PR / branch CI tiers.

Derives tier membership directly from real `pytest --collect-only` markers
(including fixture-inferred markers such as `stack` and `chat_browser_pool`) so
mixed or fixture-backed modules are never silently omitted, and rejects pytest
exit code 5 (zero tests collected).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.regression_plan import available_workers

BROWSER_SMOKE_MODULES = frozenset({
    'tests/test_frontend_core.py',
    'tests/test_product_browser.py',
    'tests/test_workspace_browser.py',
    'tests/test_access_profiles_ui.py',
    'tests/test_mcp_gateway_ui.py',
    'tests/test_identity_navigation.py',
    'tests/test_ui_conversation_tokens.py',
})

COLLECTION_PLUGIN = '''import json, os
from pathlib import Path

def pytest_collection_finish(session):
    Path(os.environ['CODEPIER_FAST_COLLECTION']).write_text(
        json.dumps([item.nodeid for item in session.items]), encoding='utf-8'
    )
    Path(os.environ['CODEPIER_FAST_MARKERS']).write_text(
        json.dumps({item.nodeid: [m.name for m in item.iter_markers()] for item in session.items}),
        encoding='utf-8',
    )
'''


def collect_tests(output: Path, env: dict[str, str], *, timeout: int = 120) -> tuple[list[str], dict[str, list[str]]]:
    plugin_dir = output / 'instrumentation'
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / 'codepier_fast_collect.py').write_text(COLLECTION_PLUGIN, encoding='utf-8')
    collection_path = output / 'collection.json'
    markers_path = output / 'markers.json'
    collect_env = {
        **env,
        'PYTHONPATH': os.pathsep.join([str(plugin_dir), str(ROOT)]),
        'CODEPIER_FAST_COLLECTION': str(collection_path),
        'CODEPIER_FAST_MARKERS': str(markers_path),
    }
    cmd = [
        sys.executable, '-m', 'pytest',
        '-p', 'codepier_fast_collect',
        '--collect-only', '-q',
        '-o', f'cache_dir={output / "collect-cache"}',
        'tests',
    ]
    proc = subprocess.run(cmd, cwd=ROOT, env=collect_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f'pytest collection failed (exit {proc.returncode}):\n{proc.stdout[-4000:]}')
    nodeids = json.loads(collection_path.read_text(encoding='utf-8'))
    markers = json.loads(markers_path.read_text(encoding='utf-8'))
    return nodeids, markers


def node_in_tier(nodeid: str, marker_names: set[str], tier: str) -> bool:
    module = nodeid.split('::', 1)[0]
    if tier == 'unit':
        return not (marker_names & {'browser', 'integration', 'slow', 'serial_regression'})
    if tier == 'integration':
        return bool(marker_names & {'integration', 'slow'}) and not (marker_names & {'browser', 'serial_regression'})
    if tier == 'browser-smoke':
        return 'browser' in marker_names and module in BROWSER_SMOKE_MODULES and 'webkit' not in nodeid.lower()
    if tier == 'smoke':
        return 'smoke' in marker_names
    raise ValueError(f'Unknown tier: {tier}')


def plan_tier_groups(
    nodeids: list[str],
    markers: dict[str, list[str]],
    tier: str,
) -> list[dict[str, object]]:
    """Group selected nodeids by module, using whole-module selectors when safe."""
    by_module_all: dict[str, list[str]] = {}
    by_module_selected: dict[str, list[str]] = {}
    for nodeid in nodeids:
        module = nodeid.split('::', 1)[0]
        by_module_all.setdefault(module, []).append(nodeid)
        marker_set = set(markers.get(nodeid, []))
        if node_in_tier(nodeid, marker_set, tier):
            by_module_selected.setdefault(module, []).append(nodeid)

    groups: list[dict[str, object]] = []
    for module in sorted(by_module_selected):
        selected = by_module_selected[module]
        full = by_module_all[module]
        selectors = [module] if selected == full else selected
        groups.append({
            'module': module,
            'nodeids': selected,
            'selectors': selectors,
        })
    return groups


def load_weights(path: Path | None) -> dict[str, float]:
    if path is None or not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding='utf-8'))
    return {str(k): float(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def build_batches(
    groups: list[dict[str, object]],
    workers: int,
    weights: dict[str, float],
    *,
    max_per_batch: int,
) -> list[list[dict[str, object]]]:
    if not groups:
        return []
    bucket_count = max(workers, (len(groups) + max_per_batch - 1) // max_per_batch)
    bucket_count = min(bucket_count, len(groups))
    loads = [0.0] * bucket_count
    buckets: list[list[dict[str, object]]] = [[] for _ in range(bucket_count)]

    def weight_of(group: dict[str, object]) -> float:
        module = str(group['module'])
        stem = Path(module).stem
        return max(0.1, weights.get(stem, weights.get(module, 1.0)))

    for group in sorted(groups, key=lambda g: (-weight_of(g), str(g['module']))):
        idx = min(range(bucket_count), key=lambda i: (loads[i], len(buckets[i]), i))
        buckets[idx].append(group)
        loads[idx] += weight_of(group)
    return [sorted(b, key=lambda g: str(g['module'])) for b in buckets if b]


def batch_succeeded(exit_code: int, *, expect_empty: bool = False) -> bool:
    """Exit code 5 (no tests collected) is an error unless explicitly expected."""
    if expect_empty:
        return exit_code == 5
    return exit_code == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tier', choices=['unit', 'integration', 'browser-smoke', 'smoke'], required=True)
    parser.add_argument('--workers', type=int, default=available_workers())
    parser.add_argument('--shard-index', type=int, default=0)
    parser.add_argument('--shard-count', type=int, default=1)
    parser.add_argument('--batch-size', type=int, default=20)
    parser.add_argument('--weights', type=Path, default=ROOT / 'scripts/ci_test_weights.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/fast-ci')
    parser.add_argument('--timeout', type=int, default=600)
    args = parser.parse_args()

    if not 1 <= args.shard_count <= 32 or not 0 <= args.shard_index < args.shard_count:
        parser.error('Require 1 <= --shard-count <= 32 and 0 <= --shard-index < --shard-count')
    if args.batch_size < 1:
        parser.error('--batch-size must be >= 1')
    workers = max(1, min(args.workers, available_workers()))
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    weights = load_weights(args.weights)

    env = {
        **os.environ,
        'PYTHONUNBUFFERED': '1',
        'PYTEST_ADDOPTS': '',
        'CODEPIER_SKIP_EVIDENCE_SCREENSHOTS': '1',
    }
    compat = ROOT / ('.venv-compat/Scripts/python.exe' if os.name == 'nt' else '.venv-compat/bin/python')
    if 'MCP_COMPAT_PYTHON' not in env and compat.is_file():
        env['MCP_COMPAT_PYTHON'] = str(compat)

    started = time.monotonic()
    nodeids, markers = collect_tests(output, env)
    all_groups = plan_tier_groups(nodeids, markers, args.tier)
    if not all_groups:
        raise SystemExit(f'Tier {args.tier!r} selected 0 tests from {len(nodeids)} collected cases')

    if args.shard_count > 1:
        shards = build_batches(all_groups, args.shard_count, weights, max_per_batch=len(all_groups))
        groups = shards[args.shard_index] if args.shard_index < len(shards) else []
    else:
        groups = all_groups

    batches = build_batches(groups, workers, weights, max_per_batch=args.batch_size)
    selected_count = sum(len(g['nodeids']) for g in groups)  # type: ignore[arg-type]
    print(
        f'Fast CI tier={args.tier} shard={args.shard_index}/{args.shard_count}: '
        f'{selected_count} tests across {len(groups)} modules in {len(batches)} batches (workers={workers})',
        flush=True,
    )

    def run_batch(index: int, batch: list[dict[str, object]]) -> dict[str, object]:
        batch_dir = output / f'{args.tier}-batch-{index:02d}'
        batch_dir.mkdir(parents=True, exist_ok=True)
        selectors = [sel for group in batch for sel in group['selectors']]  # type: ignore[attr-defined]
        expected_tests = sum(len(group['nodeids']) for group in batch)  # type: ignore[arg-type]
        cmd = [
            sys.executable, '-m', 'pytest', '-q', '--strict-markers', '--tb=short',
            '-o', f'cache_dir={batch_dir / "cache"}',
            f'--basetemp={batch_dir / "tmp"}',
            f'--junitxml={batch_dir / "results.xml"}',
            *selectors,
        ]
        begin = time.monotonic()
        proc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=args.timeout)
        elapsed = round(time.monotonic() - begin, 2)
        (batch_dir / 'output.log').write_text(proc.stdout, encoding='utf-8')
        ok = batch_succeeded(proc.returncode, expect_empty=False)
        rec = {
            'batch': index,
            'modules': len(batch),
            'expected_tests': expected_tests,
            'exit_code': proc.returncode,
            'ok': ok,
            'seconds': elapsed,
        }
        print(json.dumps(rec), flush=True)
        if not ok:
            mods = ', '.join(str(g['module']) for g in batch)
            print(f'=== FAILURE batch {index} ({mods}) ===\n{proc.stdout[-8000:]}', flush=True)
        return rec

    records: list[dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run_batch, idx, batch) for idx, batch in enumerate(batches)]
        for fut in as_completed(futures):
            records.append(fut.result())

    failed = [r for r in records if not r['ok']]
    summary = {
        'tier': args.tier,
        'shard': {'index': args.shard_index, 'count': args.shard_count},
        'modules': len(groups),
        'selected_tests': selected_count,
        'batches': len(batches),
        'failed_batches': len(failed),
        'seconds': round(time.monotonic() - started, 2),
        'passed': not failed,
    }
    (output / f'{args.tier}-summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
