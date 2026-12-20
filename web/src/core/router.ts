import { useEffect, useState } from 'preact/hooks';

export type WorkspaceTab = 'projects' | 'access' | 'routing' | 'mcp' | 'members';

export type Route =
  | { section: 'spaces'; spaceId?: string; tab: WorkspaceTab }
  | { section: 'devices'; deviceId?: string }
  | { section: 'storage-pools' }
  | { section: 'vps' }
  | { section: 'activity' }
  | { section: 'settings' };

const WORKSPACE_TABS = new Set<WorkspaceTab>(['projects', 'access', 'routing', 'mcp', 'members']);

export function parseHash(rawHash: string): Route {
  const cleaned = rawHash.replace(/^#\/?/, '').replace(/^\/+/, '');
  if (!cleaned) return { section: 'spaces', tab: 'projects' };
  const parts = cleaned
    .split('/')
    .filter(Boolean)
    .map((p) => {
      try {
        return decodeURIComponent(p);
      } catch {
        return p;
      }
    });
  const head = parts[0];

  // Legacy redirects
  if (
    head === 'overview' ||
    head === 'workbench' ||
    head === 'cli' ||
    head === 'computer' ||
    head === 'projects'
  ) {
    return { section: 'spaces', tab: 'projects' };
  }
  if (head === 'folders' || head === 'infrastructure') {
    return { section: 'storage-pools' };
  }
  if (head === 'audit' || head === 'call-log' || head === 'operations') {
    return { section: 'activity' };
  }
  if (head === 'identity' || head === 'account' || head === 'admin') {
    return { section: 'settings' };
  }

  if (head === 'spaces') {
    const spaceId = parts[1];
    const tabCandidate = parts[2] as WorkspaceTab | undefined;
    const tab: WorkspaceTab =
      tabCandidate && WORKSPACE_TABS.has(tabCandidate) ? tabCandidate : 'projects';
    return { section: 'spaces', spaceId, tab };
  }
  if (head === 'devices') {
    return { section: 'devices', deviceId: parts[1] };
  }
  if (head === 'storage-pools') {
    return { section: 'storage-pools' };
  }
  if (head === 'vps') {
    return { section: 'vps' };
  }
  if (head === 'activity') {
    return { section: 'activity' };
  }
  if (head === 'settings') {
    return { section: 'settings' };
  }
  return { section: 'spaces', tab: 'projects' };
}

export function navigate(hash: string) {
  const target = hash.startsWith('#') ? hash : '#' + hash;
  if (window.location.hash === target) return;
  window.location.hash = target;
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));

  useEffect(() => {
    const onChange = () => {
      const parsed = parseHash(window.location.hash);
      setRoute(parsed);
    };
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);

  return route;
}
