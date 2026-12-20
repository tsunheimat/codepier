"""Central test tiers; infer browser requirements from imports, never filenames alone."""
from __future__ import annotations
import ast
from functools import lru_cache
from pathlib import Path

WINDOWS_CORE = {
    'test_windows_service.py', 'test_optimization_store.py',
    'test_regression_plan.py', 'test_smoke.py', 'test_protocol_negotiation.py',
    'test_local_transport.py', 'test_agent_local_transport.py', 'test_builtin_agent_integration.py',
}

# These modules deliberately assert short local timing, subprocess startup,
# parser-worker failure semantics, or browser/service restart recovery.
REGRESSION_EXCLUSIVE = {
    'test_audit_agent.py', 'test_audit_bridge_deploy.py',
    'test_panel_update_autoreload.py', 'test_parser_recovery_integration.py',
    'test_reliability.py', 'test_symbol_parser_stability.py',
    'test_bridge.py', 'test_webui_v3_browser.py',
}

@lru_cache(maxsize=None)
def module_tiers(filename):
    path = Path(filename)
    tree = ast.parse(path.read_text(encoding='utf-8'))
    imports = set()
    shared_stack = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
            if (node.module == 'tests.support' and any(alias.name in {'running_stack', 'Stack'} for alias in node.names)
                    or node.module == 'tests.workspace_stack' and any(alias.name in {'workspace_stack', 'WorkspaceStack'} for alias in node.names)
                    or node.module == 'tests.routing_support' and any(alias.name in {'routing_stack', 'RoutingFixture'} for alias in node.names)):
                shared_stack = True
        elif isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
    browser = any(name.startswith('playwright') or name == 'tests.browser_support' for name in imports)
    integration = browser or shared_stack or bool(imports & {'subprocess', 'multiprocessing'})
    return browser, integration
