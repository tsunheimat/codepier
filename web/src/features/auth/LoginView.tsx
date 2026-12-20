import { useEffect, useState } from 'preact/hooks';
import { authApi } from '../../domains/api';
import { ApiError } from '../../core/http';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import type { ThemeMode } from '../../core/preferences';

export function LoginView({
  configured,
  themeMode,
  onThemeChange,
}: {
  configured: boolean;
  themeMode: ThemeMode;
  onThemeChange: (mode: ThemeMode) => void;
}) {
  const { t, locale, setLocale } = useI18n();
  const { refreshSession } = useSession();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [providers, setProviders] = useState<Array<{ id: string; label: string }>>([]);

  useEffect(() => {
    authApi
      .providers()
      .then((res) => setProviders(res.providers || []))
      .catch(() => setProviders([]));
  }, []);

  const onSubmit = async (e: Event) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await authApi.login(username.trim(), password);
      setPassword('');
      await refreshSession();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('loginFailed'));
    } finally {
      setBusy(false);
    }
  };

  const returnTo = encodeURIComponent(
    window.location.pathname + window.location.search + window.location.hash,
  );

  return (
    <div class="auth-page">
      <div class="auth-card">
        <div class="space-between">
          <div class="flex-row">
            <span class="brand-icon" aria-hidden="true">
              C
            </span>
            <div>
              <h1 class="page-title" style={{ fontSize: '18px' }}>
                {t('loginTitle')}
              </h1>
              <p class="page-subtitle" style={{ margin: 0, fontSize: '12.5px' }}>
                {t('loginSubtitle')}
              </p>
            </div>
          </div>
        </div>

        {!configured && <div class="callout warn">{t('loginNotConfigured')}</div>}
        {error && (
          <div class="callout danger" role="alert">
            {error}
          </div>
        )}

        <form class="form-stack" onSubmit={onSubmit}>
          <div class="field">
            <label for="login-username">{t('loginUsername')}</label>
            <input
              id="login-username"
              name="username"
              class="input"
              type="text"
              autoComplete="username"
              required
              value={username}
              onInput={(e) => setUsername((e.currentTarget as HTMLInputElement).value)}
              disabled={busy || !configured}
            />
          </div>
          <div class="field">
            <label for="login-password">{t('loginPassword')}</label>
            <input
              id="login-password"
              name="password"
              class="input"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onInput={(e) => setPassword((e.currentTarget as HTMLInputElement).value)}
              disabled={busy || !configured}
            />
          </div>
          <button type="submit" class="btn btn-primary" disabled={busy || !configured}>
            {busy ? t('loading') : t('loginSubmit')}
          </button>
        </form>

        {providers.length > 0 && (
          <>
            <div class="divider">{t('loginOidcDivider')}</div>
            <div id="oidc-login-buttons" class="form-stack">
              {providers.map((p) => (
                <a
                  key={p.id}
                  class="btn"
                  href={`/auth/oidc/${encodeURIComponent(p.id)}/start?return_to=${returnTo}`}
                >
                  {p.label}
                </a>
              ))}
            </div>
          </>
        )}

        <div
          class="space-between"
          style={{ paddingTop: '6px', borderTop: '1px solid var(--border-subtle)' }}
        >
          <div class="segmented" role="group" aria-label={t('settingsThemeLabel')}>
            {(['light', 'dark', 'system'] as ThemeMode[]).map((m) => (
              <button
                key={m}
                type="button"
                class={themeMode === m ? 'active' : ''}
                onClick={() => onThemeChange(m)}
              >
                {m === 'light' ? t('themeLight') : m === 'dark' ? t('themeDark') : t('themeSystem')}
              </button>
            ))}
          </div>
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            onClick={() => setLocale(locale === 'zh-Hant' ? 'en' : 'zh-Hant')}
          >
            {locale === 'zh-Hant' ? 'English' : '繁體中文'}
          </button>
        </div>
      </div>
    </div>
  );
}
