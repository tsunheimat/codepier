"""Browser launch and authentication helpers for Playwright UI verification."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def should_save_evidence() -> bool:
    if os.getenv('CODEPIER_SAVE_EVIDENCE') == '1':
        return True
    if os.getenv('CODEPIER_SKIP_EVIDENCE_SCREENSHOTS') == '1' or os.getenv('CI') == 'true':
        return False
    return True


def maybe_screenshot(page, path, **kwargs):
    if not should_save_evidence():
        return None
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    return page.screenshot(path=str(target), **kwargs)


def auth_context(browser, stack, **context_kwargs):
    """Create an isolated browser context pre-authenticated with the stack's session cookie."""
    context = browser.new_context(**context_kwargs)
    context.add_cookies([
        {'name': cookie.name, 'value': cookie.value, 'url': stack.url,
         'httpOnly': True, 'sameSite': 'Lax'}
        for cookie in stack.client.cookies.jar
    ])
    return context


@contextlib.contextmanager
def open_browser(kind: str = 'chromium'):
    """Launch a fresh Playwright browser engine and close it cleanly on exit."""
    with sync_playwright() as pw:
        launch_kwargs = {}
        if kind == 'chromium':
            executable = os.getenv('CODEPIER_TEST_CHROMIUM_EXECUTABLE')
            if executable:
                launch_kwargs['executable_path'] = executable
            if sys.platform == 'linux':
                launch_kwargs['args'] = ['--disable-dev-shm-usage']
        browser = getattr(pw, kind).launch(**launch_kwargs)
        try:
            yield browser
        finally:
            if browser.is_connected():
                browser.close()
