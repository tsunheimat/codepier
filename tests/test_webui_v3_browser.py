"""End-to-end Playwright verification of the CodePier v3 Preact + TypeScript WebUI."""
from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from playwright.sync_api import expect

from shared.workspace_contracts import WORKSPACE_SCOPE
from tests.browser_support import open_browser
from tests.support import running_stack


def _login_ui(page, hub_url: str, password: str) -> None:
    page.goto(hub_url)
    expect(page.locator('html')).to_have_attribute('lang', 'zh-Hant')
    expect(page.locator('#login-username')).to_be_visible(timeout=15000)
    page.fill('#login-username', 'admin')
    page.fill('#login-password', password)
    page.locator('button[type="submit"]').click()
    expect(page.locator('#workspace-page')).to_be_visible(timeout=15000)


@pytest.mark.browser
def test_webui_v3_navigation_themes_i18n_and_storage_hygiene(tmp_path):
    with running_stack(tmp_path) as stack, open_browser() as browser:
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(15000)

        _login_ui(page, stack.url, stack.password)

        # Invariant: #workspace-page visible and ZERO #iam-active-space ambient selector.
        expect(page.locator('#workspace-page')).to_be_visible()
        expect(page.locator('#iam-active-space')).to_have_count(0)

        # Traditional Chinese default headings & sidebar labels.
        expect(page.locator('.nav-list')).to_contain_text('工作空間')
        expect(page.locator('.nav-list')).to_contain_text('設備與 Runner')
        expect(page.locator('.nav-list')).to_contain_text('儲存池')
        expect(page.locator('.nav-list')).to_contain_text('VPS')
        expect(page.locator('.nav-list')).to_contain_text('活動與審計')
        expect(page.locator('.nav-list')).to_contain_text('帳號與設定')

        # Language toggle zh-Hant <-> en
        page.locator('[data-locale-toggle]').click()
        expect(page.locator('html')).to_have_attribute('lang', 'en')
        expect(page.locator('.nav-list')).to_contain_text('Workspaces')
        expect(page.locator('.nav-list')).to_contain_text('Storage Pools')
        page.locator('[data-locale-toggle]').click()
        expect(page.locator('html')).to_have_attribute('lang', 'zh-Hant')

        # Light / Dark / System theme toggle in Settings
        page.goto(stack.url + '/#settings')
        page.locator('[data-set-theme="dark"]').click()
        expect(page.locator('html')).to_have_attribute('data-theme', 'dark')
        page.locator('[data-set-theme="light"]').click()
        expect(page.locator('html')).to_have_attribute('data-theme', 'light')

        # Verify zero secrets in localStorage — only UI preference enums.
        keys = page.evaluate('() => Object.keys(window.localStorage)')
        assert set(keys) <= {'codepier.theme', 'codepier.locale'}

        # Navigate all 6 canonical sections + legacy redirects.
        for hash_path, expected_text in [
            ('#devices', '設備與 Runner'),
            ('#storage-pools', '儲存池'),
            ('#vps', 'VPS'),
            ('#activity', '活動與審計'),
            ('#settings', '帳號與設定'),
            ('#folders', '儲存池'),
            ('#infrastructure', '儲存池'),
            ('#audit', '活動與審計'),
            ('#overview', '工作空間'),
        ]:
            page.goto(stack.url + '/' + hash_path)
            expect(page.locator('.page-title')).to_contain_text(expected_text)

        context.close()


@pytest.mark.browser
def test_webui_v3_workspace_flow_and_two_step_oauth_consent(tmp_path):
    with running_stack(tmp_path) as stack, open_browser() as browser:
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(15000)

        _login_ui(page, stack.url, stack.password)

        # Create a new Workspace via UI
        page.locator('[data-create-space]').click()
        page.fill('#new-space-label', '團隊開發空間')
        page.locator('button[form="create-space-form"]').click()
        expect(page.locator('.page-title')).to_contain_text('團隊開發空間')

        space_id = page.url.split('#spaces/')[1].split('/')[0]

        # Switch to Access Profiles & MCP tab and create a compact profile
        page.goto(f'{stack.url}/#spaces/{space_id}/access')
        page.locator('[data-create-profile]').click()
        page.locator('#profile-editor-form input.input').first.fill('開發者設定檔')
        page.locator('#profile-editor-form select.select').first.select_option('compact')
        page.locator('button[form="profile-editor-form"]').click()
        expect(page.locator('table.data-table')).to_contain_text('開發者設定檔')

        # Trigger a real OAuth 2.1 authorization request and verify 2-step consent DOM hooks
        cookies = {c['name']: c['value'] for c in context.cookies(stack.url)}
        with httpx.Client(base_url=stack.url, cookies=cookies, timeout=15) as client:
            sess = client.get('/api/session').json()
            client.headers['X-RD-CSRF'] = sess['csrf']
            profiles = client.get(f'/api/spaces/{space_id}/profiles').json()['profiles']
            profile_id = profiles[0]['id']
            reg = client.post('/oauth/register', json={'redirect_uris': ['http://localhost:19877/cb']}).json()
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
            auth_resp = client.get(
                '/oauth/authorize',
                params={
                    'response_type': 'code',
                    'client_id': reg['client_id'],
                    'redirect_uri': 'http://localhost:19877/cb',
                    'scope': WORKSPACE_SCOPE,
                    'resource': stack.url + '/mcp',
                    'code_challenge_method': 'S256',
                    'code_challenge': challenge,
                },
            )
            assert auth_resp.status_code == 303
            auth_path = auth_resp.headers['location']

        page.route('http://localhost:19877/cb*', lambda route: route.fulfill(body='OK'))
        page.goto(stack.url + auth_path)
        expect(page.locator('[name="consent_profile"]')).to_be_disabled()
        page.select_option('[name="consent_space"]', space_id)
        expect(page.locator('[name="consent_profile"]')).to_be_enabled()
        page.select_option('[name="consent_profile"]', profile_id)
        page.select_option('[name="consent_mode"]', 'live')
        confirm_box = page.locator('[name="confirm_live_profile"]')
        expect(confirm_box).not_to_be_checked()
        confirm_box.check()
        page.locator('[data-consent-allow]').click()
        page.wait_for_url('http://localhost:19877/cb*')
        assert 'code' in parse_qs(urlsplit(page.url).query)

        context.close()
