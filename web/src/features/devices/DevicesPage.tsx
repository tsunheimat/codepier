import { useEffect, useState } from 'preact/hooks';
import { devicesApi, settingsApi, type DeviceItem } from '../../domains/api';
import { useI18n } from '../../i18n';
import { useSession } from '../../core/session';
import { useSafeMutation } from '../../core/mutations';
import { CopyBar, Drawer, Modal, MutationAlert, StatusDot, formatTime } from '../../ui/components';

export function DevicesPage({ deviceId }: { deviceId?: string }) {
  const { t } = useI18n();
  const { toast, revision } = useSession();
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [publicUrl, setPublicUrl] = useState(window.location.origin);
  const [loading, setLoading] = useState(true);
  const mutation = useSafeMutation();

  // Pair new runner modal
  const [pairOpen, setPairOpen] = useState(false);
  const [pairName, setPairName] = useState('');
  const [pairResult, setPairResult] = useState<{
    id: string;
    secret: string;
    pairing: Record<string, unknown>;
  } | null>(null);

  // Install ticket modal
  const [ticketDevice, setTicketDevice] = useState<DeviceItem | null>(null);
  const [ticketPlatform, setTicketPlatform] = useState<'posix' | 'windows'>('posix');
  const [ticketRoot, setTicketRoot] = useState('/srv/projects');
  const [ticketExec, setTicketExec] = useState(true);
  const [ticketCmd, setTicketCmd] = useState<string | null>(null);

  // Inspector drawer (roots / runner settings / ssh hosts)
  const [inspector, setInspector] = useState<{
    device: DeviceItem;
    mode: 'roots' | 'settings' | 'ssh';
  } | null>(null);
  const [rootsData, setRootsData] = useState<{
    roots: Array<{ path: string; writable: boolean }>;
    revision: number;
  } | null>(null);
  const [newRootPath, setNewRootPath] = useState('');
  const [newRootWritable, setNewRootWritable] = useState(false);
  const [settingsSnapshot, setSettingsSnapshot] = useState<Record<string, unknown> | null>(null);
  const [sshHosts, setSshHosts] = useState<Array<Record<string, unknown>>>([]);

  const load = async () => {
    try {
      const [dRes, sRes] = await Promise.all([
        devicesApi.list(),
        settingsApi
          .instanceSettings()
          .catch(() => ({ public_url: window.location.origin, mcp_url: '', version: '' })),
      ]);
      const list = dRes.devices || [];
      setDevices(list);
      if (sRes.public_url) setPublicUrl(sRes.public_url);
      if (deviceId) {
        const match = list.find((d) => d.id === deviceId);
        if (match && !inspector) {
          void openInspector(match, match.can_configure_roots ? 'roots' : 'settings');
        }
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [revision, deviceId]);

  const openInspector = async (device: DeviceItem, mode: 'roots' | 'settings' | 'ssh') => {
    mutation.reset();
    setInspector({ device, mode });
    if (mode === 'roots') {
      const data = await devicesApi.roots(device.id);
      setRootsData(data);
    } else if (mode === 'settings') {
      const data = await devicesApi.settings(device.id);
      setSettingsSnapshot(data);
    } else {
      const data = await devicesApi.sshHosts(device.id);
      setSshHosts(data.hosts || []);
    }
  };

  const onPair = async (e: Event) => {
    e.preventDefault();
    const res = await mutation.run(() => devicesApi.create(pairName.trim(), publicUrl));
    if (res) {
      setPairResult(res);
      await load();
    }
  };

  const onGenerateTicket = async (e: Event) => {
    e.preventDefault();
    if (!ticketDevice) return;
    const res = await mutation.run(() =>
      devicesApi.installTicket(ticketDevice.id, {
        hub_url: publicUrl,
        platform: ticketPlatform,
        allow_root: ticketRoot.trim(),
        enable_execution: ticketExec,
      }),
    );
    if (res) setTicketCmd(res.command);
  };

  const onSaveRoots = async (nextRoots: Array<{ path: string; writable: boolean }>) => {
    if (!inspector || !rootsData) return;
    const ok = await mutation.run(() =>
      devicesApi.saveRoots(inspector.device.id, nextRoots, rootsData.revision),
    );
    if (ok) {
      toast(t('save'), 'ok');
      const fresh = await devicesApi.roots(inspector.device.id);
      setRootsData(fresh);
    }
  };

  return (
    <div class="form-stack">
      <div class="page-header">
        <div>
          <h1 class="page-title">{t('devicesTitle')}</h1>
          <p class="page-subtitle">{t('devicesSubtitle')}</p>
        </div>
        <div class="page-actions">
          <button
            type="button"
            class="btn btn-primary"
            onClick={() => {
              mutation.reset();
              setPairResult(null);
              setPairName('');
              setPairOpen(true);
            }}
          >
            {t('devicesCreate')}
          </button>
        </div>
      </div>

      <MutationAlert state={mutation} />

      <div class="panel">
        <div class="table-wrap">
          {loading ? (
            <div class="empty-state">{t('loading')}</div>
          ) : devices.length === 0 ? (
            <div class="empty-state">{t('noData')}</div>
          ) : (
            <table class="data-table">
              <thead>
                <tr>
                  <th>Runner</th>
                  <th>版本 / 平台</th>
                  <th>專案數</th>
                  <th>{t('status')}</th>
                  <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                </tr>
              </thead>
              <tbody>
                {devices.map((d) => (
                  <tr key={d.id}>
                    <td>
                      <div class="flex-row">
                        <strong>{d.name}</strong>
                        {d.builtin && <span class="tag">{t('devicesBuiltinTag')}</span>}
                      </div>
                      <div class="mono muted" style={{ fontSize: '12px' }}>
                        {d.id}
                      </div>
                    </td>
                    <td>
                      <div class="mono">{d.agent?.version || '—'}</div>
                      <div class="muted" style={{ fontSize: '12px' }}>
                        {String(d.info?.platform || '—')} · {formatTime(d.last_seen)}
                      </div>
                    </td>
                    <td class="tabular">{d.project_count ?? 0}</td>
                    <td>
                      <StatusDot
                        tone={!d.enabled ? 'muted' : d.online ? 'ok' : 'warn'}
                        label={!d.enabled ? t('disabled') : d.online ? t('online') : t('offline')}
                      />
                    </td>
                    <td>
                      <div class="row-actions">
                        {d.can_configure_roots && (
                          <button
                            type="button"
                            class="btn btn-sm"
                            onClick={() => void openInspector(d, 'roots')}
                          >
                            {t('devicesRoots')}
                          </button>
                        )}
                        {!d.builtin && d.can_manage && (
                          <>
                            <button
                              type="button"
                              class="btn btn-sm"
                              onClick={() => {
                                mutation.reset();
                                setTicketCmd(null);
                                setTicketDevice(d);
                              }}
                            >
                              {t('devicesInstallTicket')}
                            </button>
                            <button
                              type="button"
                              class="btn btn-sm"
                              onClick={() => void openInspector(d, 'settings')}
                            >
                              {t('devicesSettings')}
                            </button>
                            <button
                              type="button"
                              class="btn btn-sm"
                              onClick={() => void openInspector(d, 'ssh')}
                            >
                              {t('devicesSshHosts')}
                            </button>
                            {d.agent?.can_update && (
                              <button
                                type="button"
                                class="btn btn-sm"
                                onClick={async () => {
                                  const ok = await mutation.run((key) =>
                                    devicesApi.agentUpdate(d.id, key),
                                  );
                                  if (ok) toast(t('devicesUpdate'), 'ok');
                                }}
                              >
                                {t('devicesUpdate')}
                              </button>
                            )}
                            {d.agent?.can_restart && (
                              <button
                                type="button"
                                class="btn btn-sm"
                                onClick={async () => {
                                  const ok = await mutation.run((key) =>
                                    devicesApi.agentRestart(d.id, key),
                                  );
                                  if (ok) toast(t('devicesRestart'), 'ok');
                                }}
                              >
                                {t('devicesRestart')}
                              </button>
                            )}
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {pairOpen && (
        <Modal
          title={t('devicesCreate')}
          onClose={() => {
            setPairResult(null);
            setPairOpen(false);
          }}
          footer={
            pairResult ? (
              <button
                type="button"
                class="btn btn-primary"
                onClick={() => {
                  setPairResult(null);
                  setPairOpen(false);
                }}
              >
                {t('close')}
              </button>
            ) : (
              <>
                <button type="button" class="btn" onClick={() => setPairOpen(false)}>
                  {t('cancel')}
                </button>
                <button
                  type="submit"
                  form="pair-form"
                  class="btn btn-primary"
                  disabled={mutation.busy || !pairName.trim()}
                >
                  {t('create')}
                </button>
              </>
            )
          }
        >
          {pairResult ? (
            <div class="form-stack">
              <div class="callout warn">{t('connectionsTokenOnce')}</div>
              <CopyBar value={JSON.stringify(pairResult.pairing, null, 2)} label="Pairing JSON" />
            </div>
          ) : (
            <form id="pair-form" class="form-stack" onSubmit={onPair}>
              <MutationAlert state={mutation} />
              <div class="field">
                <label>Runner 名稱</label>
                <input
                  class="input"
                  required
                  value={pairName}
                  onInput={(e) => setPairName((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
              <div class="field">
                <label>Hub URL</label>
                <input
                  class="input mono"
                  value={publicUrl}
                  onInput={(e) => setPublicUrl((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
            </form>
          )}
        </Modal>
      )}

      {ticketDevice && (
        <Modal
          title={`${t('devicesInstallTicket')} — ${ticketDevice.name}`}
          onClose={() => {
            setTicketCmd(null);
            setTicketDevice(null);
          }}
          footer={
            ticketCmd ? (
              <button
                type="button"
                class="btn btn-primary"
                onClick={() => {
                  setTicketCmd(null);
                  setTicketDevice(null);
                }}
              >
                {t('close')}
              </button>
            ) : (
              <>
                <button type="button" class="btn" onClick={() => setTicketDevice(null)}>
                  {t('cancel')}
                </button>
                <button
                  type="submit"
                  form="ticket-form"
                  class="btn btn-primary"
                  disabled={mutation.busy}
                >
                  產生安裝指令
                </button>
              </>
            )
          }
        >
          {ticketCmd ? (
            <div class="form-stack">
              <div class="callout warn">{t('connectionsTokenOnce')}</div>
              <pre class="code-block">{ticketCmd}</pre>
              <CopyBar value={ticketCmd} />
            </div>
          ) : (
            <form id="ticket-form" class="form-stack" onSubmit={onGenerateTicket}>
              <MutationAlert state={mutation} />
              <div class="field">
                <label>平台</label>
                <select
                  class="select"
                  value={ticketPlatform}
                  onChange={(e) =>
                    setTicketPlatform(
                      (e.currentTarget as HTMLSelectElement).value as 'posix' | 'windows',
                    )
                  }
                >
                  <option value="posix">Linux / macOS (POSIX)</option>
                  <option value="windows">Windows (PowerShell)</option>
                </select>
              </div>
              <div class="field">
                <label>初始授權根目錄 (allow_root)</label>
                <input
                  class="input mono"
                  required
                  value={ticketRoot}
                  onInput={(e) => setTicketRoot((e.currentTarget as HTMLInputElement).value)}
                />
              </div>
              <label class="check-row">
                <input
                  type="checkbox"
                  checked={ticketExec}
                  onChange={(e) => setTicketExec((e.currentTarget as HTMLInputElement).checked)}
                />
                <span>啟用本機 Shell 與任務執行</span>
              </label>
            </form>
          )}
        </Modal>
      )}

      {inspector && (
        <Drawer
          title={`${inspector.device.name} — ${
            inspector.mode === 'roots'
              ? t('devicesRoots')
              : inspector.mode === 'settings'
                ? t('devicesSettings')
                : t('devicesSshHosts')
          }`}
          onClose={() => setInspector(null)}
        >
          <div class="form-stack">
            <MutationAlert state={mutation} />
            {inspector.mode === 'roots' && rootsData && (
              <>
                <div class="panel">
                  <div class="table-wrap">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>路徑</th>
                          <th>可寫</th>
                          <th style={{ textAlign: 'right' }}>{t('actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rootsData.roots.map((r, i) => (
                          <tr key={r.path}>
                            <td class="mono">{r.path}</td>
                            <td>{r.writable ? 'write' : 'read'}</td>
                            <td style={{ textAlign: 'right' }}>
                              <button
                                type="button"
                                class="btn btn-sm btn-danger"
                                onClick={() =>
                                  void onSaveRoots(rootsData.roots.filter((_, idx) => idx !== i))
                                }
                              >
                                {t('delete')}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
                <div class="form-stack">
                  <div class="field">
                    <label>新增授權絕對路徑</label>
                    <input
                      class="input mono"
                      placeholder="/srv/repos"
                      value={newRootPath}
                      onInput={(e) => setNewRootPath((e.currentTarget as HTMLInputElement).value)}
                    />
                  </div>
                  <label class="check-row">
                    <input
                      type="checkbox"
                      checked={newRootWritable}
                      onChange={(e) =>
                        setNewRootWritable((e.currentTarget as HTMLInputElement).checked)
                      }
                    />
                    <span>允許寫入 (writable)</span>
                  </label>
                  <div>
                    <button
                      type="button"
                      class="btn btn-primary btn-sm"
                      disabled={mutation.busy || !newRootPath.trim()}
                      onClick={async () => {
                        await onSaveRoots([
                          ...rootsData.roots,
                          { path: newRootPath.trim(), writable: newRootWritable },
                        ]);
                        setNewRootPath('');
                      }}
                    >
                      新增根目錄
                    </button>
                  </div>
                </div>
              </>
            )}

            {inspector.mode === 'settings' && (
              <div class="form-stack">
                <p class="field-hint">
                  僅包含已修剪的 Runner
                  核心設定（allowed_roots、tasks、shell、ssh、sessions、rch、mcp_policy）。
                </p>
                <pre class="code-block">{JSON.stringify(settingsSnapshot || {}, null, 2)}</pre>
              </div>
            )}

            {inspector.mode === 'ssh' && (
              <div class="form-stack">
                <p class="field-hint">
                  由 Runner 靜態解析 ~/.ssh/config（不執行 Match exec / ProxyCommand）。
                </p>
                {sshHosts.length === 0 ? (
                  <div class="empty-state">{t('noData')}</div>
                ) : (
                  <div class="panel">
                    <div class="table-wrap">
                      <table class="data-table">
                        <thead>
                          <tr>
                            <th>Host Alias</th>
                            <th>主機 / 使用者</th>
                            <th>核准狀態</th>
                          </tr>
                        </thead>
                        <tbody>
                          {sshHosts.map((h, idx) => (
                            <tr key={idx}>
                              <td class="mono">{String(h.host_alias || h.alias || '—')}</td>
                              <td class="mono muted">
                                {String(h.hostname || '—')} ({String(h.user || '—')})
                              </td>
                              <td>
                                <StatusDot
                                  tone={h.approved ? 'ok' : 'muted'}
                                  label={h.approved ? '已核准' : '未核准'}
                                />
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
          </div>
        </Drawer>
      )}
    </div>
  );
}
