import inspect
import os
import sys
import pytest
from tests.support import running_stack


_ACTIVE_SYNC_POOLS = []


def _is_async_item(item):
    return bool(
        item.get_closest_marker('asyncio')
        or item.get_closest_marker('anyio')
        or inspect.iscoroutinefunction(getattr(item, 'obj', None))
    )


def _close_active_sync_pools():
    while _ACTIVE_SYNC_POOLS:
        close_fn = _ACTIVE_SYNC_POOLS.pop()
        close_fn()


@pytest.fixture(scope='session', autouse=True)
def isolated_builtin_agent_default():
    # TestClient has no listener. Dedicated built-in tests explicitly restore the
    # production default; ordinary fixtures must not spawn extra retrying Agents.
    with pytest.MonkeyPatch.context() as env:
        env.setenv('HUB_BUILTIN_AGENT_ENABLED', 'false')
        yield

@pytest.fixture(scope='module')
def stack(tmp_path_factory):
    with running_stack(tmp_path_factory.mktemp('real-hub-agent')) as s:
        yield s


def pytest_addoption(parser):
    parser.addoption('--chat-browser-reuse', action='store_true', default=False,
                     help='Reuse engines in a synchronous UI-only batch; contexts remain isolated.')


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    from tests.classification import REGRESSION_EXCLUSIVE, WINDOWS_CORE, module_tiers
    for item in items:
        browser, integration = module_tiers(str(item.path))
        browser = browser or 'chat_browser_pool' in item.fixturenames
        integration = integration or 'stack' in item.fixturenames
        if browser:
            item.add_marker(pytest.mark.browser)
        if integration:
            item.add_marker(pytest.mark.integration)
            item.add_marker(pytest.mark.slow)
        if item.path.name in WINDOWS_CORE:
            item.add_marker(pytest.mark.windows_core)
        if item.path.name in REGRESSION_EXCLUSIVE:
            item.add_marker(pytest.mark.serial_regression)
    if config.getoption('--chat-browser-reuse'):
        if any(_is_async_item(item) for item in items):
            raise pytest.UsageError('--chat-browser-reuse is only for synchronous UI batches; run async tests separately.')


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    # Playwright's sync driver holds an internal event loop while active. Close
    # any lazy module-scoped pool before an async test runs so mixed suites stay safe.
    if _ACTIVE_SYNC_POOLS and _is_async_item(item):
        _close_active_sync_pools()


def _chat_browser_scope(fixture_name, config):
    return 'session' if config.getoption('--chat-browser-reuse') else 'module'


@pytest.fixture(scope=_chat_browser_scope)
def chat_browser_pool():
    """Fresh contexts per test; lazily reuse browser engines within each module.

    The sync Playwright driver is started on first use and closed automatically
    before any async test in a mixed module, preserving isolation while avoiding
    repeated browser process cold-starts.
    """
    from playwright.sync_api import sync_playwright
    state = {'cm': None, 'pw': None, 'browsers': {}}

    def close_pool():
        browsers = state['browsers']
        for browser in list(browsers.values()):
            try:
                if browser.is_connected():
                    browser.close()
            except Exception:
                pass
        browsers.clear()
        cm = state['cm']
        state['cm'] = None
        state['pw'] = None
        if cm is not None:
            cm.__exit__(None, None, None)

    def get_browser(kind):
        if state['pw'] is None:
            cm = sync_playwright()
            state['cm'] = cm
            state['pw'] = cm.__enter__()
            if close_pool not in _ACTIVE_SYNC_POOLS:
                _ACTIVE_SYNC_POOLS.append(close_pool)
        browsers = state['browsers']
        if kind not in browsers or not browsers[kind].is_connected():
            executable = os.getenv('CODEPIER_TEST_CHROMIUM_EXECUTABLE') if kind == 'chromium' else None
            launch_kwargs = {}
            if executable:
                launch_kwargs['executable_path'] = executable
            if kind == 'chromium' and sys.platform == 'linux':
                launch_kwargs['args'] = ['--disable-dev-shm-usage']
            browsers[kind] = getattr(state['pw'], kind).launch(**launch_kwargs)
        return browsers[kind]

    try:
        yield get_browser
    finally:
        if close_pool in _ACTIVE_SYNC_POOLS:
            _ACTIVE_SYNC_POOLS.remove(close_pool)
        close_pool()
