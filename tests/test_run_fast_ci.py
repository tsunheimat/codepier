"""Regression tests for scripts/run_fast_ci.py (CI-07)."""
from __future__ import annotations

import os

from scripts.run_fast_ci import (
    batch_succeeded,
    build_batches,
    collect_tests,
    plan_tier_groups,
)


def test_batch_succeeded_rejects_exit_code_5_by_default():
    assert batch_succeeded(0) is True
    assert batch_succeeded(1) is False
    assert batch_succeeded(5) is False
    assert batch_succeeded(5, expect_empty=True) is True
    assert batch_succeeded(0, expect_empty=True) is False


def test_mixed_module_splits_by_resolved_markers_without_omissions_or_duplicates():
    nodeids = [
        'tests/test_mixed.py::test_pure_unit',
        'tests/test_mixed.py::test_with_stack',
        'tests/test_mixed.py::test_with_browser',
        'tests/test_only_unit.py::test_fast',
        'tests/test_smoke.py::test_golden_path',
        'tests/test_ui_conversation_tokens.py::test_tokens',
        'tests/test_ui_conversation_tokens.py::test_tokens_webkit[webkit]',
    ]
    markers = {
        'tests/test_mixed.py::test_pure_unit': [],
        'tests/test_mixed.py::test_with_stack': ['integration', 'slow'],
        'tests/test_mixed.py::test_with_browser': ['browser'],
        'tests/test_only_unit.py::test_fast': [],
        'tests/test_smoke.py::test_golden_path': ['smoke', 'integration', 'slow'],
        'tests/test_ui_conversation_tokens.py::test_tokens': ['browser'],
        'tests/test_ui_conversation_tokens.py::test_tokens_webkit[webkit]': ['browser'],
    }

    unit_groups = plan_tier_groups(nodeids, markers, 'unit')
    integ_groups = plan_tier_groups(nodeids, markers, 'integration')
    browser_groups = plan_tier_groups(nodeids, markers, 'browser-smoke')

    unit_nodes = {n for g in unit_groups for n in g['nodeids']}
    integ_nodes = {n for g in integ_groups for n in g['nodeids']}
    browser_nodes = {n for g in browser_groups for n in g['nodeids']}

    assert unit_nodes == {'tests/test_mixed.py::test_pure_unit', 'tests/test_only_unit.py::test_fast'}
    assert integ_nodes == {'tests/test_mixed.py::test_with_stack', 'tests/test_smoke.py::test_golden_path'}
    assert browser_nodes == {'tests/test_ui_conversation_tokens.py::test_tokens'}
    assert not (unit_nodes & integ_nodes)

    # Whole-module selector used only when every test in the module belongs to the tier.
    by_mod_unit = {g['module']: g['selectors'] for g in unit_groups}
    assert by_mod_unit['tests/test_only_unit.py'] == ['tests/test_only_unit.py']
    assert by_mod_unit['tests/test_mixed.py'] == ['tests/test_mixed.py::test_pure_unit']


def test_real_collection_routes_all_fixture_backed_tests_without_silent_omissions(tmp_path):
    """CI-07: Real pytest collection must cover stack- and chat_browser_pool-backed tests."""
    env = {**os.environ, 'PYTEST_ADDOPTS': ''}
    nodeids, markers = collect_tests(tmp_path, env)

    unit_groups = plan_tier_groups(nodeids, markers, 'unit')
    integ_groups = plan_tier_groups(nodeids, markers, 'integration')
    browser_groups = plan_tier_groups(nodeids, markers, 'browser-smoke')

    unit_nodes = {n for g in unit_groups for n in g['nodeids']}
    integ_nodes = {n for g in integ_groups for n in g['nodeids']}
    browser_nodes = {n for g in browser_groups for n in g['nodeids']}

    # Exact disjoint partition of every non-browser, non-serial_regression test in the repo.
    expected_non_browser = {
        n for n in nodeids
        if not (set(markers.get(n, [])) & {'browser', 'serial_regression'})
    }
    assert not (unit_nodes & integ_nodes)
    assert (unit_nodes | integ_nodes) == expected_non_browser

    # Every stack-backed module previously missed by AST-only routing must be in integration.
    integ_modules = {str(g['module']) for g in integ_groups}
    for required_mod in (
        'tests/test_smoke.py',
        'tests/test_recovery_integration.py',
        'tests/test_agentdock_integration.py',
        'tests/test_execution_policy_integration.py',
        'tests/test_mcp_presentation.py',
    ):
        assert required_mod in integ_modules, required_mod

    # Mixed module test_mcp_presentation.py has unit tests in unit AND stack test in integration.
    unit_modules = {str(g['module']) for g in unit_groups}
    assert 'tests/test_mcp_presentation.py' in unit_modules

    # Browser-backed CSS token tests must not be silently dropped.
    browser_modules = {str(g['module']) for g in browser_groups}
    assert 'tests/test_ui_conversation_tokens.py' in browser_modules
    assert not any(n.startswith('tests/test_ui_conversation_tokens.py::') for n in unit_nodes)

    # Sharding integration across 2 shards covers every integration test exactly once.
    shards = build_batches(integ_groups, 2, {}, max_per_batch=len(integ_groups))
    sharded_nodes = [n for shard in shards for g in shard for n in g['nodeids']]
    assert sorted(sharded_nodes) == sorted(integ_nodes)
    assert len(sharded_nodes) == len(set(sharded_nodes))
