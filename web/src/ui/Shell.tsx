import type { ComponentChildren } from 'preact';
import { useState } from 'preact/hooks';
import type { Route } from '../core/router';
import { useI18n } from '../i18n';
import { useSession } from '../core/session';
import type { ThemeMode } from '../core/preferences';

export function Shell({
  route,
  themeMode,
  onThemeChange,
  children,
}: {
  route: Route;
  themeMode: ThemeMode;
  onThemeChange: (mode: ThemeMode) => void;
  children: ComponentChildren;
}) {
  const { t, locale, setLocale } = useI18n();
  const { session, logout, toasts, dismissToast } = useSession();
  const [drawerOpen, setDrawerOpen] = useState(false);

  const navItems: Array<{ section: Route['section']; href: string; label: string }> = [
    { section: 'spaces', href: '#spaces', label: t('navWorkspaces') },
    { section: 'devices', href: '#devices', label: t('navDevices') },
    { section: 'storage-pools', href: '#storage-pools', label: t('navStoragePools') },
    { section: 'vps', href: '#vps', label: t('navVps') },
    { section: 'activity', href: '#activity', label: t('navActivity') },
    { section: 'settings', href: '#settings', label: t('navSettings') },
  ];

  const cycleTheme = () => {
    const order: ThemeMode[] = ['light', 'dark', 'system'];
    const next = order[(order.indexOf(themeMode) + 1) % order.length];
    onThemeChange(next);
  };

  const themeLabel =
    themeMode === 'light'
      ? t('themeLight')
      : themeMode === 'dark'
        ? t('themeDark')
        : t('themeSystem');

  return (
    <div class="shell">
      {drawerOpen && (
        <div
          class="overlay-backdrop"
          style={{ zIndex: 45 }}
          onClick={() => setDrawerOpen(false)}
          aria-hidden="true"
        />
      )}
      <aside class={`sidebar ${drawerOpen ? 'open' : ''}`} aria-label="主導覽">
        <a class="brand" href="#spaces" onClick={() => setDrawerOpen(false)}>
          <span class="brand-icon" aria-hidden="true">
            C
          </span>
          <span>
            <span class="brand-name">{t('appName')}</span>
            <span class="brand-sub">{t('appSubtitle')}</span>
          </span>
        </a>

        <nav class="nav-list">
          {navItems.map((item) => (
            <a
              key={item.section}
              href={item.href}
              class={`nav-item ${route.section === item.section ? 'active' : ''}`}
              aria-current={route.section === item.section ? 'page' : undefined}
              onClick={() => setDrawerOpen(false)}
            >
              <span>{item.label}</span>
            </a>
          ))}
        </nav>

        <div class="sidebar-footer">
          <div class="sidebar-prefs">
            <button
              type="button"
              class="btn btn-sm"
              data-theme-toggle
              onClick={cycleTheme}
              style={{ flex: 1 }}
            >
              {themeLabel}
            </button>
            <button
              type="button"
              class="btn btn-sm"
              data-locale-toggle
              onClick={() => setLocale(locale === 'zh-Hant' ? 'en' : 'zh-Hant')}
              style={{ flex: 1 }}
            >
              {locale === 'zh-Hant' ? 'EN' : '繁中'}
            </button>
          </div>
          <div class="sidebar-account">
            <span class="sidebar-user" title={session?.username}>
              {session?.username || '—'}
            </span>
            <button type="button" class="btn btn-ghost btn-sm" onClick={() => void logout()}>
              {t('logout')}
            </button>
          </div>
        </div>
      </aside>

      <div class="main-area">
        <header class="mobile-bar">
          <button type="button" class="btn btn-sm" onClick={() => setDrawerOpen(true)}>
            {t('menu')}
          </button>
          <span class="brand-name">
            {t('appName')} · {t('appSubtitle')}
          </span>
          <button type="button" class="btn btn-sm" onClick={cycleTheme}>
            {themeLabel}
          </button>
        </header>
        <main class="page-wrap">{children}</main>
      </div>

      <div class="toast-region" role="region" aria-label="通知">
        {toasts.map((item) => (
          <div key={item.id} class={`toast ${item.kind}`}>
            <span>{item.message}</span>
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              onClick={() => dismissToast(item.id)}
            >
              ✕
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
