import type { ComponentChildren } from 'preact';
import { useEffect, useState } from 'preact/hooks';
import { useI18n } from '../i18n';
import type { MutationState } from '../core/mutations';

export function StatusDot({
  tone = 'muted',
  label,
}: {
  tone?: 'ok' | 'warn' | 'danger' | 'accent' | 'muted';
  label: string;
}) {
  return <span class={`status-dot ${tone === 'muted' ? '' : tone}`}>{label}</span>;
}

export function CopyBar({ value, label }: { value: string; label?: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);

  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // clipboard unavailable
    }
  };

  return (
    <div class="field">
      {label && <label>{label}</label>}
      <div class="copy-bar">
        <code title={value}>{value}</code>
        <button type="button" class="btn btn-sm" onClick={onCopy}>
          {copied ? t('copied') : t('copy')}
        </button>
      </div>
    </div>
  );
}

export function Drawer({
  title,
  onClose,
  footer,
  children,
}: {
  title: string;
  onClose: () => void;
  footer?: ComponentChildren;
  children: ComponentChildren;
}) {
  const { t } = useI18n();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div
      class="overlay-backdrop"
      role="dialog"
      aria-modal="true"
      onClick={(e) => e.target === e.currentTarget && onClose()}
    >
      <div class="drawer">
        <div class="overlay-header">
          <h2 class="overlay-title">{title}</h2>
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            onClick={onClose}
            aria-label={t('close')}
          >
            ✕
          </button>
        </div>
        <div class="overlay-body">{children}</div>
        {footer && <div class="overlay-footer">{footer}</div>}
      </div>
    </div>
  );
}

export function Modal({
  title,
  onClose,
  footer,
  children,
}: {
  title: string;
  onClose: () => void;
  footer?: ComponentChildren;
  children: ComponentChildren;
}) {
  const { t } = useI18n();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div
      class="overlay-backdrop center"
      role="dialog"
      aria-modal="true"
      onClick={(e) => e.target === e.currentTarget && onClose()}
    >
      <div class="modal">
        <div class="overlay-header">
          <h2 class="overlay-title">{title}</h2>
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            onClick={onClose}
            aria-label={t('close')}
          >
            ✕
          </button>
        </div>
        <div class="overlay-body">{children}</div>
        {footer && <div class="overlay-footer">{footer}</div>}
      </div>
    </div>
  );
}

export function MutationAlert({ state }: { state: MutationState }) {
  const { t } = useI18n();
  if (state.errorCode === 'VALIDATION_PENDING') {
    return <div class="callout accent">{t('validationPending')}</div>;
  }
  if (state.uncertain) {
    return (
      <div class="callout warn" role="alert">
        <strong>{t('networkUncertainTitle')}</strong>
        <span>{t('networkUncertainBody')}</span>
        <div>
          <a class="btn btn-sm" href="#activity">
            {t('goToActivity')}
          </a>
        </div>
      </div>
    );
  }
  if (state.error) {
    return (
      <div class="callout danger" role="alert">
        <span>{state.error}</span>
      </div>
    );
  }
  return null;
}

export function formatTime(epoch?: number | null): string {
  if (!epoch) return '—';
  try {
    return new Date(epoch * 1000).toLocaleString();
  } catch {
    return '—';
  }
}
