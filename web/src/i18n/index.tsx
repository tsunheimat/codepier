import { createContext } from 'preact';
import { useContext } from 'preact/hooks';
import { zhHant, type MessageKey } from './zh-Hant';
import { en } from './en';
import type { Locale } from '../core/preferences';

const DICTS = { 'zh-Hant': zhHant, en } as const;

export interface I18nContextValue {
  locale: Locale;
  setLocale: (locale: Locale) => void;
  t: (key: MessageKey) => string;
}

export const I18nContext = createContext<I18nContextValue>({
  locale: 'zh-Hant',
  setLocale: () => {},
  t: (key) => zhHant[key],
});

export function translate(locale: Locale, key: MessageKey): string {
  return DICTS[locale][key] ?? zhHant[key];
}

export function useI18n() {
  return useContext(I18nContext);
}
