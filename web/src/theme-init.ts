// Synchronous boot script: zero-FOUC theme & locale application before first paint.
// Strictly non-sensitive UI enums only — zero secrets or tokens in localStorage.
(() => {
  try {
    const rawTheme = window.localStorage.getItem('codepier.theme');
    const mode =
      rawTheme === 'light' || rawTheme === 'dark' || rawTheme === 'system' ? rawTheme : 'system';
    const prefersDark =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-color-scheme: dark)').matches;
    const resolved = mode === 'system' ? (prefersDark ? 'dark' : 'light') : mode;
    document.documentElement.dataset.theme = resolved;
    document.documentElement.dataset.themeMode = mode;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute('content', resolved === 'dark' ? '#0b0f17' : '#f8fafc');
    }
    const rawLocale = window.localStorage.getItem('codepier.locale');
    const locale = rawLocale === 'en' ? 'en' : 'zh-Hant';
    document.documentElement.lang = locale;
  } catch {
    document.documentElement.dataset.theme = 'light';
    document.documentElement.lang = 'zh-Hant';
  }
})();
