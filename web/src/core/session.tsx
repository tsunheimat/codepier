import { createContext, type ComponentChildren } from 'preact';
import { useCallback, useContext, useEffect, useState } from 'preact/hooks';
import { api, bumpSessionGeneration, setCsrfToken, setUnauthorizedHandler } from './http';
import { eventBus } from './events';

export interface SpaceSummary {
  id: string;
  label: string;
  kind: 'personal' | 'workspace';
  active: number | boolean;
  owner_user_id: string;
  version?: number;
  manage?: string[];
  admin?: boolean;
}

export interface SessionInfo {
  authenticated: boolean;
  configured: boolean;
  username?: string;
  user_id?: string;
  csrf?: string;
  version?: string;
  instance_admin?: boolean;
  spaces?: SpaceSummary[];
}

export interface ToastItem {
  id: string;
  kind: 'info' | 'ok' | 'error';
  message: string;
}

export interface SessionContextValue {
  session: SessionInfo | null;
  loading: boolean;
  refreshSession: () => Promise<void>;
  logout: () => Promise<void>;
  toast: (message: string, kind?: 'info' | 'ok' | 'error') => void;
  toasts: ToastItem[];
  dismissToast: (id: string) => void;
  revision: number;
}

const SessionContext = createContext<SessionContextValue>({
  session: null,
  loading: true,
  refreshSession: async () => {},
  logout: async () => {},
  toast: () => {},
  toasts: [],
  dismissToast: () => {},
  revision: 0,
});

export function SessionProvider({ children }: { children: ComponentChildren }) {
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [revision, setRevision] = useState(0);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const toast = useCallback((message: string, kind: 'info' | 'ok' | 'error' = 'info') => {
    const id = Math.random().toString(36).slice(2);
    setToasts((prev) => [...prev.slice(-4), { id, kind, message }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((item) => item.id !== id));
    }, 4500);
  }, []);

  const refreshSession = useCallback(async () => {
    try {
      const data = await api.get<SessionInfo>('/api/session');
      setCsrfToken(data.authenticated && data.csrf ? data.csrf : '');
      setSession(data);
      if (data.authenticated) {
        eventBus.start();
      } else {
        eventBus.stop();
      }
    } catch {
      setSession({ authenticated: false, configured: true });
      eventBus.stop();
    } finally {
      setLoading(false);
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.post('/api/logout');
    } catch {
      // clear local state regardless
    }
    bumpSessionGeneration();
    setCsrfToken('');
    eventBus.stop();
    await refreshSession();
  }, [refreshSession]);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      eventBus.stop();
      setSession((prev) =>
        prev ? { ...prev, authenticated: false } : { authenticated: false, configured: true },
      );
    });
    void refreshSession();
    const unsub = eventBus.subscribe((ev) => {
      if (ev.type === 'access_changed' || ev.type === 'iam') {
        void refreshSession();
      }
      setRevision((r) => r + 1);
    });
    return () => {
      unsub();
      setUnauthorizedHandler(null);
      eventBus.stop();
    };
  }, [refreshSession]);

  return (
    <SessionContext.Provider
      value={{ session, loading, refreshSession, logout, toast, toasts, dismissToast, revision }}
    >
      {children}
    </SessionContext.Provider>
  );
}

export function useSession() {
  return useContext(SessionContext);
}
