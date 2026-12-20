// Strictly non-sensitive UI preferences persisted in localStorage.
// Never store tokens, CSRF values, passwords, or API responses here.

export type ThemeMode = 'light' | 'dark' | 'system';
export type ResolvedTheme = 'light' | 'dark';
export type Locale = 'zh-Hant' | 'en';

const THEME_KEY = 'codepier.theme';
const LOCALE_KEY = 'codepier.locale';

export function readThemeMode(): ThemeMode {
  try {
    const v = window.localStorage.getItem(THEME_KEY);
    if (v === 'light' || v === 'dark' || v === 'system') return v;
  } catch {
    // ignore storage errors
  }
  return 'system';
}

export function resolveTheme(mode: ThemeMode): ResolvedTheme {
  if (mode === 'light' || mode === 'dark') return mode;
  const dark =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches;
  return dark ? 'dark' : 'light';
}

export function applyTheme(mode: ThemeMode): ResolvedTheme {
  const resolved = resolveTheme(mode);
  document.documentElement.dataset.theme = resolved;
  document.documentElement.dataset.themeMode = mode;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute('content', resolved === 'dark' ? '#0b0f17' : '#f8fafc');
  }
  try {
    window.localStorage.setItem(THEME_KEY, mode);
  } catch {
    // ignore
  }
  return resolved;
}

export function readLocale(): Locale {
  try {
    const v = window.localStorage.getItem(LOCALE_KEY);
    if (v === 'en' || v === 'zh-Hant') return v;
  } catch {
    // ignore
  }
  return 'zh-Hant';
}

export function applyLocale(locale: Locale): void {
  document.documentElement.lang = locale;
  try {
    window.localStorage.setItem(LOCALE_KEY, locale);
  } catch {
    // ignore
  }
}
