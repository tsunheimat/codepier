import { useEffect, useState } from 'preact/hooks';
import { authApi, settingsApi } from '../../domains/api';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import type { ThemeMode } from '../../core/preferences';
import { CopyBar, Modal, MutationAlert, StatusDot, formatTime } from '../../ui/components';

type SubTab = 'personal' | 'users-oidc' | 'instance' | 'system';

export function SettingsPage({
  themeMode,
  onThemeChange,
}: {
  themeMode: ThemeMode;
  onThemeChange: (mode: ThemeMode) => void;
}) {
  const { t, locale, setLocale } = useI18n();
  const { session, toast, refreshSession } = useSession();
  const isAdmin = Boolean(session?.instance_admin);
  const [subTab, setSubTab] = useState<SubTab>('personal');
  const mutation = useSafeMutation();

  // Personal
  const [me, setMe] = useState<Record<string, unknown> | null>(null);
  const [sessions, setSessions] = useState<Array<Record<string, unknown>>>([]);
  const [curPw, setCurPw] = useState('');
  const [newPw, setNewPw] = useState('');

  // Users & OIDC
  const [users, setUsers] = useState<Array<Record<string, unknown>>>([]);
  const [providers, setProviders] = useState<Array<Record<string, unknown>>>([]);
  const [providerModal, setProviderModal] = useState(false);
  const [provLabel, setProvLabel] = useState('');
  const [provIssuer, setProvIssuer] = useState('');
  const [provClientId, setProvClientId] = useState('');
  const [provClientSecret, setProvClientSecret] = useState('');
  const [provDiscovery, setProvDiscovery] = useState('');

  // Instance & Admin MCP
  const [publicUrl, setPublicUrl] = useState('');
  const [adminMcpUrl, setAdminMcpUrl] = useState('');
  const [adminTokens, setAdminTokens] = useState<Array<Record<string, unknown>>>([]);
  const [newTokenLabel, setNewTokenLabel] = useState('');
  const [newTokenDays, setNewTokenDays] = useState(90);
  const [mintedAdminToken, setMintedAdminToken] = useState<string | null>(null);

  // System & Panel Update
  const [overview, setOverview] = useState<Record<string, unknown> | null>(null);
  const [updateStatus, setUpdateStatus] = useState<Record<string, unknown> | null>(null);

  const loadTab = async () => {
    if (subTab === 'personal') {
      const [m, s] = await Promise.all([
        settingsApi.me().catch(() => null),
        settingsApi.sessions().catch(() => ({ sessions: [] })),
      ]);
      setMe(m);
      setSessions(s.sessions || []);
    } else if (subTab === 'users-oidc' && isAdmin) {
      const [u, p] = await Promise.all([
        settingsApi.users().catch(() => ({ users: [] })),
        settingsApi.oidcProviders().catch(() => ({ providers: [] })),
      ]);
      setUsers(u.users || []);
      setProviders(p.providers || []);
    } else if (subTab === 'instance' && isAdmin) {
      const [inst, tok] = await Promise.all([
        settingsApi
          .instanceSettings()
          .catch(() => ({ public_url: '', mcp_url: '', admin_mcp_url: '', version: '' })),
        settingsApi.adminTokens().catch(() => ({ tokens: [] })),
      ]);
      setPublicUrl(inst.public_url || '');
      setAdminMcpUrl(
        inst.admin_mcp_url ||
          (inst.public_url
            ? inst.public_url + '/admin/mcp'
            : window.location.origin + '/admin/mcp'),
      );
      setAdminTokens(tok.tokens || []);
    } else if (subTab === 'system') {
      const [ov, pu] = await Promise.all([
        settingsApi.overview().catch(() => null),
        isAdmin ? settingsApi.panelUpdateStatus().catch(() => null) : Promise.resolve(null),
      ]);
      setOverview(ov);
      setUpdateStatus(pu);
    }
  };

  useEffect(() => {
    void loadTab();
  }, [subTab, isAdmin]);

  const onChangePassword = async (e: Event) => {
    e.preventDefault();
    const ok = await mutation.run(() => authApi.changePassword(curPw, newPw));
    setCurPw('');
    setNewPw('');
    if (ok) {
      toast('密碼已更新，請重新登入', 'ok');
      await refreshSession();
    }
  };

  return (
    <div class="form-stack">
      <div class="page-header">
        <div>
          <h1 class="page-title">{t('settingsTitle')}</h1>
          <p class="page-subtitle">{t('settingsSubtitle')}</p>
        </div>
      </div>

      <nav class="tabs" role="tablist">
        <button
          type="button"
          class={`tab ${subTab === 'personal' ? 'active' : ''}`}
          onClick={() => setSubTab('personal')}
        >
          {t('settingsTabPersonal')}
        </button>
        {isAdmin && (
          <button
            type="button"
            class={`tab ${subTab === 'users-oidc' ? 'active' : ''}`}
            onClick={() => setSubTab('users-oidc')}
          >
            {t('settingsTabUsersOidc')}
          </button>
        )}
        {isAdmin && (
          <button
            type="button"
            class={`tab ${subTab === 'instance' ? 'active' : ''}`}
            onClick={() => setSubTab('instance')}
          >
            {t('settingsTabInstance')}
          </button>
        )}
        <button
          type="button"
          class={`tab ${subTab === 'system' ? 'active' : ''}`}
          onClick={() => setSubTab('system')}
        >
          {t('settingsTabSystem')}
        </button>
      </nav>

      <MutationAlert state={mutation} />

      {/* SUB-TAB 1: PERSONAL PREFERENCES & SECURITY */}
      {subTab === 'personal' && (
        <div class="form-stack">
          <div class="panel">
            <div class="panel-header">
              <h2 class="panel-title">介面偏好</h2>
            </div>
            <div class="panel-body form-grid">
              <div class="field">
                <label>{t('settingsThemeLabel')}</label>
                <div class="segmented" role="group">
                  {(['light', 'dark', 'system'] as ThemeMode[]).map((m) => (
                    <button
                      key={m}
                      type="button"
                      data-set-theme={m}
                      class={themeMode === m ? 'active' : ''}
                      onClick={() => onThemeChange(m)}
                    >
                      {m === 'light'
                        ? t('themeLight')
                        : m === 'dark'
                          ? t('themeDark')
                          : t('themeSystem')}
                    </button>
                  ))}
                </div>
              </div>
              <div class="field">
                <label>{t('settingsLanguageLabel')}</label>
                <div class="segmented" role="group">
                  <button
                    type="button"
                    data-set-locale="zh-Hant"
                    class={locale === 'zh-Hant' ? 'active' : ''}
                    onClick={() => setLocale('zh-Hant')}
                  >
                    {t('languageZhHant')}
                  </button>
                  <button
                    type="button"
                    data-set-locale="en"
                    class={locale === 'en' ? 'active' : ''}
                    onClick={() => setLocale('en')}
                  >
                    {t('languageEn')}
                  </button>
                </div>
              </div>
            </div>
          </div>

          {me?.local_login !== false && (
            <form class="panel" onSubmit={onChangePassword}>
              <div class="panel-header">
                <h2 class="panel-title">{t('settingsPasswordTitle')}</h2>
              </div>
              <div class="panel-body form-stack">
                <span class="field-hint">{t('settingsPasswordHint')}</span>
                <div class="form-grid">
                  <div class="field">
                    <label>目前密碼</label>
                    <input
                      class="input"
                      type="password"
                      required
                      value={curPw}
                      onInput={(e) => setCurPw((e.currentTarget as HTMLInputElement).value)}
                    />
                  </div>
                  <div class="field">
                    <label>新密碼（至少 12 字元）</label>
                    <input
                      class="input"
                      type="password"
                      required
                      minLength={12}
                      value={newPw}
                      onInput={(e) => setNewPw((e.currentTarget as HTMLInputElement).value)}
                    />
                  </div>
                </div>
                <div>
                  <button type="submit" class="btn btn-primary btn-sm" disabled={mutation.busy}>
                    {t('save')}
                  </button>
                </div>
              </div>
            </form>
          )}

          <div class="panel">
            <div class="panel-header">
              <h2 class="panel-title">{t('settingsSessionsTitle')}</h2>
            </div>
            <div class="table-wrap">
              {sessions.length === 0 ? (
                <div class="empty-state">{t('noData')}</div>
              ) : (
                <table class="data-table">
                  <thead>
                    <tr>
                      <th>工作階段</th>
                      <th>到期時間</th>
                      <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sessions.map((s) => (
                      <tr key={String(s.id)}>
                        <td class="mono">
                          {String(s.id).slice(0, 14)}…{' '}
                          {s.current ? <span class="tag">目前</span> : null}
                        </td>
                        <td class="tabular muted">{formatTime(Number(s.expires || 0))}</td>
                        <td style={{ textAlign: 'right' }}>
                          {!s.current && (
                            <button
                              type="button"
                              class="btn btn-sm btn-danger"
                              onClick={async () => {
                                await mutation.run(() => settingsApi.revokeSession(String(s.id)));
                                await loadTab();
                              }}
                            >
                              撤銷
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>

          {Array.isArray(me?.identities) &&
            (me.identities as Array<Record<string, unknown>>).length > 0 && (
              <div class="panel">
                <div class="panel-header">
                  <h2 class="panel-title">{t('settingsIdentitiesTitle')}</h2>
                </div>
                <div class="table-wrap">
                  <table class="data-table">
                    <thead>
                      <tr>
                        <th>Issuer</th>
                        <th>Subject</th>
                        <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(me.identities as Array<Record<string, unknown>>).map((idRow) => (
                        <tr key={String(idRow.id)}>
                          <td class="mono">{String(idRow.issuer)}</td>
                          <td class="mono muted">{String(idRow.subject)}</td>
                          <td style={{ textAlign: 'right' }}>
                            <button
                              type="button"
                              class="btn btn-sm btn-danger"
                              onClick={async () => {
                                await mutation.run(() =>
                                  settingsApi.unlinkIdentity(String(idRow.id)),
                                );
                                await loadTab();
                              }}
                            >
                              解除綁定
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
        </div>
      )}

      {/* SUB-TAB 2: USERS & OIDC */}
      {subTab === 'users-oidc' && isAdmin && (
        <div class="form-stack">
          <div class="panel">
            <div class="panel-header">
              <h2 class="panel-title">使用者帳號</h2>
            </div>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>使用者</th>
                    <th>角色</th>
                    <th>{t('status')}</th>
                    <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((u) => (
                    <tr key={String(u.id)}>
                      <td>
                        <strong>{String(u.username)}</strong>
                      </td>
                      <td class="secondary">{u.instance_admin ? 'Instance Admin' : 'Member'}</td>
                      <td>
                        <StatusDot
                          tone={u.active ? 'ok' : 'danger'}
                          label={u.active ? t('enabled') : t('disabled')}
                        />
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <button
                          type="button"
                          class="btn btn-sm"
                          onClick={async () => {
                            await mutation.run(() =>
                              settingsApi.updateUser(String(u.id), {
                                active: !u.active,
                                instance_admin: Boolean(u.instance_admin),
                                expected_version: Number(u.version || 1),
                              }),
                            );
                            await loadTab();
                          }}
                        >
                          {u.active ? t('disabled') : t('enabled')}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h2 class="panel-title">OIDC 身分提供者</h2>
              <div class="flex-row">
                <button
                  type="button"
                  class="btn btn-sm"
                  onClick={async () => {
                    const ok = await mutation.run(() => settingsApi.reconcileOidc());
                    if (ok) toast('已完成 OIDC 權限同步', 'ok');
                  }}
                >
                  立即同步權限
                </button>
                <button
                  type="button"
                  class="btn btn-sm btn-primary"
                  onClick={() => setProviderModal(true)}
                >
                  新增 OIDC 提供者
                </button>
              </div>
            </div>
            <div class="table-wrap">
              {providers.length === 0 ? (
                <div class="empty-state">{t('noData')}</div>
              ) : (
                <table class="data-table">
                  <thead>
                    <tr>
                      <th>{t('name')}</th>
                      <th>Issuer</th>
                      <th>{t('status')}</th>
                      <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {providers.map((p) => (
                      <tr key={String(p.id)}>
                        <td>
                          <strong>{String(p.label)}</strong>
                        </td>
                        <td class="mono muted">{String(p.issuer)}</td>
                        <td>
                          <StatusDot
                            tone={p.enabled ? 'ok' : 'muted'}
                            label={p.enabled ? t('enabled') : t('disabled')}
                          />
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <button
                            type="button"
                            class="btn btn-sm"
                            onClick={async () => {
                              const ok = await mutation.run(() =>
                                settingsApi.checkOidcProvider(String(p.id)),
                              );
                              if (ok) toast('OIDC Discovery 與 JWKS 驗證通過', 'ok');
                            }}
                          >
                            驗證連線
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}

      {/* SUB-TAB 3: INSTANCE & ADMIN MCP */}
      {subTab === 'instance' && isAdmin && (
        <div class="form-stack">
          <div class="panel">
            <div class="panel-header">
              <h2 class="panel-title">{t('settingsPublicUrl')}</h2>
            </div>
            <div class="panel-body form-stack">
              <div class="flex-row">
                <input
                  class="input mono"
                  style={{ flex: 1 }}
                  value={publicUrl}
                  onInput={(e) => setPublicUrl((e.currentTarget as HTMLInputElement).value)}
                />
                <button
                  type="button"
                  class="btn btn-primary"
                  disabled={mutation.busy}
                  onClick={async () => {
                    const ok = await mutation.run(() =>
                      settingsApi.saveInstanceSettings(publicUrl.trim()),
                    );
                    if (ok) toast(t('save'), 'ok');
                  }}
                >
                  {t('save')}
                </button>
              </div>
              <CopyBar value={adminMcpUrl} label="Admin MCP Endpoint (/admin/mcp)" />
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h2 class="panel-title">{t('settingsAdminMcpTitle')}</h2>
            </div>
            <div class="panel-body form-stack">
              <div class="flex-row">
                <input
                  class="input"
                  style={{ flex: 1 }}
                  placeholder="權杖標籤（例如 CI / Ops）"
                  value={newTokenLabel}
                  onInput={(e) => setNewTokenLabel((e.currentTarget as HTMLInputElement).value)}
                />
                <input
                  class="input tabular"
                  style={{ width: '90px' }}
                  type="number"
                  min={1}
                  max={365}
                  value={newTokenDays}
                  onInput={(e) =>
                    setNewTokenDays(Number((e.currentTarget as HTMLInputElement).value) || 90)
                  }
                />
                <button
                  type="button"
                  class="btn btn-primary"
                  disabled={mutation.busy || !newTokenLabel.trim()}
                  onClick={async () => {
                    const res = await mutation.run(() =>
                      settingsApi.createAdminToken(newTokenLabel.trim(), newTokenDays),
                    );
                    if (res) {
                      setMintedAdminToken(res.token);
                      setNewTokenLabel('');
                      await loadTab();
                    }
                  }}
                >
                  {t('settingsAdminMcpCreate')}
                </button>
              </div>

              {mintedAdminToken && (
                <div class="callout warn">
                  <span>{t('connectionsTokenOnce')}</span>
                  <CopyBar value={mintedAdminToken} label="Admin MCP Bearer Token" />
                  <div>
                    <button
                      type="button"
                      class="btn btn-sm"
                      onClick={() => setMintedAdminToken(null)}
                    >
                      清除顯示
                    </button>
                  </div>
                </div>
              )}

              <div class="table-wrap">
                {adminTokens.length === 0 ? (
                  <div class="empty-state">{t('noData')}</div>
                ) : (
                  <table class="data-table">
                    <thead>
                      <tr>
                        <th>{t('name')}</th>
                        <th>建立時間</th>
                        <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {adminTokens.map((tok) => (
                        <tr key={String(tok.id)}>
                          <td>
                            <strong>{String(tok.label)}</strong>
                          </td>
                          <td class="tabular muted">{formatTime(Number(tok.created || 0))}</td>
                          <td style={{ textAlign: 'right' }}>
                            <button
                              type="button"
                              class="btn btn-sm btn-danger"
                              onClick={async () => {
                                await mutation.run(() =>
                                  settingsApi.revokeAdminToken(String(tok.id)),
                                );
                                await loadTab();
                              }}
                            >
                              撤銷
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* SUB-TAB 4: SYSTEM DIAGNOSTICS & PANEL UPDATE */}
      {subTab === 'system' && (
        <div class="form-stack">
          {overview && (
            <div class="metric-grid">
              <div class="metric-card">
                <div class="metric-label">Hub 版本</div>
                <div class="metric-value mono">{String(overview.version || '—')}</div>
              </div>
              <div class="metric-card">
                <div class="metric-label">線上 Runner</div>
                <div class="metric-value">{String(overview.online_devices ?? 0)}</div>
              </div>
              <div class="metric-card">
                <div class="metric-label">今日操作</div>
                <div class="metric-value">{String(overview.today_operations ?? 0)}</div>
              </div>
              <div class="metric-card">
                <div class="metric-label">MCP 工具數</div>
                <div class="metric-value">{String(overview.tool_count ?? 0)}</div>
              </div>
            </div>
          )}

          {isAdmin && (
            <div class="panel">
              <div class="panel-header">
                <h2 class="panel-title">面板更新 (Panel Updater)</h2>
                <button
                  type="button"
                  class="btn btn-sm"
                  disabled={mutation.busy}
                  onClick={async () => {
                    const res = await mutation.run((key) => settingsApi.panelUpdateCheck(key));
                    if (res) {
                      setUpdateStatus(res);
                      toast(t('settingsPanelUpdateCheck'), 'ok');
                    }
                  }}
                >
                  {t('settingsPanelUpdateCheck')}
                </button>
              </div>
              <div class="panel-body">
                <pre class="code-block">
                  {JSON.stringify(updateStatus || { status: 'not_configured' }, null, 2)}
                </pre>
              </div>
            </div>
          )}
        </div>
      )}

      {providerModal && (
        <Modal
          title="新增 OIDC 身分提供者"
          onClose={() => setProviderModal(false)}
          footer={
            <>
              <button type="button" class="btn" onClick={() => setProviderModal(false)}>
                {t('cancel')}
              </button>
              <button
                type="button"
                class="btn btn-primary"
                disabled={mutation.busy || !provLabel.trim() || !provIssuer.trim()}
                onClick={async () => {
                  const ok = await mutation.run(() =>
                    settingsApi.createOidcProvider({
                      label: provLabel.trim(),
                      issuer: provIssuer.trim(),
                      client_id: provClientId.trim(),
                      client_secret: provClientSecret,
                      discovery_url:
                        provDiscovery.trim() ||
                        provIssuer.trim().replace(/\/?$/, '/.well-known/openid-configuration'),
                      enabled: true,
                      admission: 'jit',
                    }),
                  );
                  setProvClientSecret('');
                  if (ok) {
                    toast(t('create'), 'ok');
                    setProviderModal(false);
                    await loadTab();
                  }
                }}
              >
                {t('create')}
              </button>
            </>
          }
        >
          <div class="form-stack">
            <MutationAlert state={mutation} />
            <div class="field">
              <label>顯示名稱</label>
              <input
                class="input"
                value={provLabel}
                onInput={(e) => setProvLabel((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="field">
              <label>Issuer URL</label>
              <input
                class="input mono"
                value={provIssuer}
                onInput={(e) => setProvIssuer((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
            <div class="form-grid">
              <div class="field">
                <label>Client ID</label>
                <input
                  class="input mono"
                  value={provClientId}
                  onInput={(e) => setProvClientId((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
              <div class="field">
                <label>Client Secret</label>
                <input
                  class="input mono"
                  type="password"
                  value={provClientSecret}
                  onInput={(e) => setProvClientSecret((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
            </div>
            <div class="field">
              <label>Discovery URL（可留空自動推導）</label>
              <input
                class="input mono"
                value={provDiscovery}
                onInput={(e) => setProvDiscovery((e.currentTarget as HTMLInputElement).value)}
              />
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}
