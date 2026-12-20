// Cookie-authenticated HTTP client with X-RD-CSRF, monotonic session generation fencing,
// and explicit NETWORK_UNCERTAIN classification on ambiguous transport errors.

export class ApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;
  uncertain: boolean;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {},
    uncertain = false,
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
    this.uncertain = uncertain;
  }
}

let csrfToken = '';
let sessionGeneration = 0;
let onUnauthorized: (() => void) | null = null;

export function setCsrfToken(token: string) {
  csrfToken = token;
}

export function getSessionGeneration(): number {
  return sessionGeneration;
}

export function bumpSessionGeneration(): number {
  sessionGeneration += 1;
  return sessionGeneration;
}

export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

const UNCERTAIN_STATUSES = new Set([408, 502, 503, 504]);

export async function request<T = unknown>(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  body?: unknown,
  opts: { allowStale?: boolean; signal?: AbortSignal } = {},
): Promise<T> {
  const gen = sessionGeneration;
  const headers: Record<string, string> = { Accept: 'application/json' };
  const isWrite = method !== 'GET';
  if (isWrite && csrfToken) {
    headers['X-RD-CSRF'] = csrfToken;
  }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }

  let response: Response;
  try {
    response = await fetch(path, {
      method,
      credentials: 'same-origin',
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: opts.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw err;
    }
    throw new ApiError(
      0,
      isWrite ? 'NETWORK_UNCERTAIN' : 'NETWORK_ERROR',
      isWrite
        ? '網路連線中斷，伺服器狀態未確認，請至活動與審計核對。'
        : '無法連線至 CodePier Hub。',
      {},
      isWrite,
    );
  }

  if (!opts.allowStale && gen !== sessionGeneration) {
    throw new ApiError(0, 'STALE_SESSION', '工作階段已變更，已捨棄過期回應。');
  }

  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (response.status === 401) {
    bumpSessionGeneration();
    csrfToken = '';
    onUnauthorized?.();
  }

  if (!response.ok) {
    const errObj =
      parsed && typeof parsed === 'object' && 'error' in parsed
        ? (parsed as { error: Record<string, unknown> }).error
        : null;
    const code =
      errObj && typeof errObj.code === 'string'
        ? errObj.code
        : isWrite && UNCERTAIN_STATUSES.has(response.status)
          ? 'NETWORK_UNCERTAIN'
          : `HTTP_${response.status}`;
    const message =
      errObj && typeof errObj.message === 'string' ? errObj.message : `HTTP ${response.status}`;
    const uncertain =
      isWrite && (UNCERTAIN_STATUSES.has(response.status) || code === 'NETWORK_UNCERTAIN');
    throw new ApiError(response.status, code, message, errObj || {}, uncertain);
  }

  return (parsed ?? {}) as T;
}

export const api = {
  get: <T = unknown>(path: string, signal?: AbortSignal) =>
    request<T>('GET', path, undefined, { signal }),
  post: <T = unknown>(path: string, body?: unknown) => request<T>('POST', path, body),
  put: <T = unknown>(path: string, body?: unknown) => request<T>('PUT', path, body),
  patch: <T = unknown>(path: string, body?: unknown) => request<T>('PATCH', path, body),
  del: <T = unknown>(path: string) => request<T>('DELETE', path),
};

export function freshIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return 'cp-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
}
