import './ui/tokens.css';
import './ui/base.css';

import { render } from 'preact';
import { useCallback, useEffect, useState } from 'preact/hooks';
import {
  applyLocale,
  applyTheme,
  readLocale,
  readThemeMode,
  type Locale,
  type ThemeMode,
} from './core/preferences';
import { I18nContext, translate } from './i18n';
import type { MessageKey } from './i18n/zh-Hant';
import { SessionProvider, useSession } from './core/session';
import { useRoute } from './core/router';
import { Shell } from './ui/Shell';
import { LoginView } from './features/auth/LoginView';
import { ConsentView } from './features/auth/ConsentView';
import { WorkspacesPage } from './features/workspaces/WorkspacesPage';
import { WorkspaceDetail } from './features/workspaces/WorkspaceDetail';
import { DevicesPage } from './features/devices/DevicesPage';
import { StoragePoolsPage } from './features/storage-pools/StoragePoolsPage';
import { VpsPage } from './features/vps/VpsPage';
import { ActivityPage } from './features/activity/ActivityPage';
import { SettingsPage } from './features/settings/SettingsPage';

function AppContent({
  themeMode,
  onThemeChange,
}: {
  themeMode: ThemeMode;
  onThemeChange: (mode: ThemeMode) => void;
}) {
  const { session, loading } = useSession();
  const route = useRoute();
  const authorizeId = new URLSearchParams(window.location.search).get('authorize');

  if (loading || !session) {
    return (
      <div class="boot-screen">
        <div class="boot-mark" aria-hidden="true">
          C
        </div>
        <p class="boot-text">正在連線至 CodePier…</p>
      </div>
    );
  }

  if (!session.authenticated) {
    return (
      <LoginView
        configured={session.configured}
        themeMode={themeMode}
        onThemeChange={onThemeChange}
      />
    );
  }

  if (authorizeId) {
    return <ConsentView requestId={authorizeId} />;
  }

  return (
    <Shell route={route} themeMode={themeMode} onThemeChange={onThemeChange}>
      {route.section === 'spaces' &&
        (route.spaceId ? (
          <WorkspaceDetail spaceId={route.spaceId} tab={route.tab} />
        ) : (
          <WorkspacesPage />
        ))}
      {route.section === 'devices' && <DevicesPage deviceId={route.deviceId} />}
      {route.section === 'storage-pools' && <StoragePoolsPage />}
      {route.section === 'vps' && <VpsPage />}
      {route.section === 'activity' && <ActivityPage />}
      {route.section === 'settings' && (
        <SettingsPage themeMode={themeMode} onThemeChange={onThemeChange} />
      )}
    </Shell>
  );
}

function Root() {
  const [themeMode, setThemeMode] = useState<ThemeMode>(() => readThemeMode());
  const [locale, setLocaleState] = useState<Locale>(() => readLocale());

  const onThemeChange = useCallback((mode: ThemeMode) => {
    setThemeMode(mode);
    applyTheme(mode);
  }, []);

  const setLocale = useCallback((next: Locale) => {
    setLocaleState(next);
    applyLocale(next);
  }, []);

  useEffect(() => {
    applyTheme(themeMode);
    if (typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onMediaChange = () => {
      if (themeMode === 'system') applyTheme('system');
    };
    mq.addEventListener?.('change', onMediaChange);
    return () => mq.removeEventListener?.('change', onMediaChange);
  }, [themeMode]);

  useEffect(() => {
    applyLocale(locale);
  }, [locale]);

  const t = useCallback((key: MessageKey) => translate(locale, key), [locale]);

  return (
    <I18nContext.Provider value={{ locale, setLocale, t }}>
      <SessionProvider>
        <AppContent themeMode={themeMode} onThemeChange={onThemeChange} />
      </SessionProvider>
    </I18nContext.Provider>
  );
}

const mount = document.getElementById('app');
if (mount) {
  render(<Root />, mount);
}
